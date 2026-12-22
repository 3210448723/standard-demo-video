from __future__ import annotations

import hashlib
import importlib.util
import re
import shutil
import time
import traceback
from pathlib import Path
from typing import Any

from PIL import Image

from .common import (
    ASSETS,
    EnvironmentDriftError,
    GateError,
    ProductBugError,
    ScenarioMismatchError,
    TransientInfraError,
    inside,
    load_project,
    load_state,
    load_tokens,
    now_utc,
    project_lock,
    read_json,
    save_state,
    sha256_file,
    stamp_compact,
    write_bytes_atomic,
    write_json,
)
from .config import get_value
from .environment import find_chrome
from .media import compare_theme, extract_frame, media_summary, theme_signature, vfr_info
from .project import (
    _connector_script,
    _project_file,
    capture_fingerprint,
    get_release,
    resolve_session_config,
)
from .tls_pin import browser_launch_args, ensure_pinned_origin


SECRET_PREFIX = "${ENV:"


def _compact_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _text_contains(text: str, term: str) -> bool:
    needle = _compact_text(term)
    return bool(needle) and needle in _compact_text(text)


def _visible_text(page: Any) -> str:
    """Return text nodes intersecting the current screenshot viewport."""
    try:
        value = page.evaluate(
            """() => {
              const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              const chunks = [];
              const vw = window.innerWidth;
              const vh = window.innerHeight;
              let node;
              while ((node = walker.nextNode())) {
                const text = (node.nodeValue || '').trim();
                if (!text) continue;
                const parent = node.parentElement;
                if (!parent) continue;
                const style = window.getComputedStyle(parent);
                if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') <= 0.01) continue;
                const range = document.createRange();
                range.selectNodeContents(node);
                const rect = range.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                if (rect.bottom <= 0 || rect.right <= 0 || rect.top >= vh || rect.left >= vw) continue;
                chunks.push(text);
              }
              return chunks.join(' ');
            }"""
        )
        return str(value or "")
    except Exception:
        return page.locator("body").inner_text()


def _error_shot(page: Any, path: Path) -> None:
    try:
        _capture_page(page, path)
    except Exception:
        pass


def _check_forbidden_text(text: str, forbidden: list[str], *, context: str) -> None:
    hits = [term for term in forbidden if term and _text_contains(text, term)]
    if hits:
        raise EnvironmentDriftError(
            f"{context}出现禁止文字：{'、'.join(hits)}。请清理自动化浮层、恢复页面提示或无关窗口后重录。"
        )


def _resolve_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(SECRET_PREFIX) and value.endswith("}"):
        env_name = value[len(SECRET_PREFIX):-1]
        resolved = get_value(env_name) if env_name else None
        if resolved is None:
            raise GateError(f"运行环境与 .env 均缺少凭据变量：{env_name}")
        return resolved
    return value


def _locator(page: Any, spec: dict[str, Any]) -> Any:
    if spec.get("selector"):
        return page.locator(spec["selector"])
    if spec.get("role"):
        options = {}
        if spec.get("name"):
            options["name"] = spec["name"]
        if spec.get("exact") is not None:
            options["exact"] = bool(spec["exact"])
        return page.get_by_role(spec["role"], **options)
    if spec.get("text"):
        return page.get_by_text(spec["text"], exact=bool(spec.get("exact", False)))
    if spec.get("label"):
        return page.get_by_label(spec["label"], exact=bool(spec.get("exact", False)))
    if spec.get("placeholder"):
        return page.get_by_placeholder(spec["placeholder"], exact=bool(spec.get("exact", False)))
    raise GateError(f"步骤缺少 selector/role/text/label/placeholder：{spec}")


def _capture_page(page: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(path), full_page=False, animations="disabled")


def _run_browser_steps(project: dict[str, Any], segment: dict[str, Any], take_dir: Path) -> dict[str, Any]:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise GateError("未安装 Playwright。请运行 scripts/bootstrap.ps1 后重试。") from exc

    chrome = find_chrome()
    if not chrome:
        raise GateError("未找到 Chrome/Edge。请安装后设置 DV_CHROME。")
    params = segment.get("params", {})
    steps = params.get("steps")
    if not isinstance(steps, list) or not steps:
        raise GateError(f"segment {segment['id']} 的 browser.steps 需要非空 params.steps")
    viewport = {"width": 1920, "height": 1080}
    frames_dir = take_dir / "frames"
    media: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    visible_text = ""
    page_errors: list[str] = []
    must_show = [str(term) for term in segment.get("must_show", [])]
    env = project.get("environment", {}) or {}
    forbidden = [str(term) for term in env.get("forbidden_text", []) if str(term).strip()]
    app_ready = str(env.get("app_ready_text") or "").strip() or None
    session = resolve_session_config(project, params)
    state_path: Path | None = session.get("state_path")
    if session["require_existing"] and (state_path is None or not state_path.is_file()):
        raise EnvironmentDriftError(
            f"session {session['name']} 配置为 reuse，但登录态文件不存在：{state_path}。"
            "请先用 persist 会话完成登录，或把该步骤改为独立的 isolated 会话。"
        )
    initial_state_hash = sha256_file(state_path) if state_path and state_path.is_file() else None
    pending_state: dict[str, str] | None = None
    current_action = "launch"

    with sync_playwright() as pw:
        pinned_args = browser_launch_args(project)
        launch_kwargs = {
            "headless": True,
            "executable_path": str(chrome),
            "args": [
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-default-apps",
                "--no-first-run",
                "--disable-session-crashed-bubble",
                "--force-device-scale-factor=1",
                "--disable-features=Translate,MediaRouter",
                *pinned_args,
            ],
        }
        context_kwargs: dict[str, Any] = {
            "viewport": viewport,
            "device_scale_factor": 1,
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai",
        }
        if session["load"] and state_path and state_path.is_file():
            context_kwargs["storage_state"] = str(state_path)
        browser = pw.chromium.launch(**launch_kwargs)
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.on("pageerror", lambda error: page_errors.append(str(error)) if len(page_errors) < 20 else None)
        page.set_default_timeout(int(params.get("timeout_ms", 45000)))
        try:
            for index, raw_step in enumerate(steps, 1):
                step = raw_step if isinstance(raw_step, dict) else {}
                action = step.get("action")
                current_action = str(action or "unknown")
                if action == "goto":
                    url = _resolve_value(step.get("url") or project.get("environment", {}).get("app_url"))
                    if not url:
                        raise GateError("goto 步骤没有 url，项目也未填写 environment.app_url")
                    response = page.goto(str(url), wait_until=step.get("wait_until", "domcontentloaded"))
                    ensure_pinned_origin(project, page.url)
                    if response is not None and response.status >= 500:
                        raise TransientInfraError(f"第 {index} 步打开页面返回 HTTP {response.status}")
                    if response is not None and response.status == 429:
                        raise TransientInfraError(f"第 {index} 步打开页面被限流（HTTP 429）")
                    if response is not None and response.status >= 400:
                        raise EnvironmentDriftError(
                            f"第 {index} 步打开批准 URL 返回 HTTP {response.status}；"
                            "请检查端口、路由、版本和登录态"
                        )
                elif action == "fill":
                    target = _locator(page, step)
                    value = _resolve_value(step.get("value", ""))
                    target.fill(str(value))
                    if step.get("press_enter"):
                        target.press("Enter")
                elif action == "click":
                    _locator(page, step).click()
                elif action == "press":
                    key = str(step.get("key", "Enter"))
                    target = _locator(page, step) if any(k in step for k in ("selector", "role", "text", "label", "placeholder")) else page
                    target.press(key)
                elif action == "select_option":
                    _locator(page, step).select_option(_resolve_value(step.get("value")))
                elif action == "wait_for":
                    _locator(page, step).wait_for(state=step.get("state", "visible"))
                elif action == "wait_ms":
                    page.wait_for_timeout(int(step.get("ms", 500)))
                elif action == "scroll_to":
                    _locator(page, step).scroll_into_view_if_needed()
                elif action == "assert_text":
                    expected = str(_resolve_value(step.get("text", "")))
                    body = page.locator("body").inner_text(timeout=int(params.get("timeout_ms", 45000)))
                    if not _text_contains(body, expected):
                        raise ScenarioMismatchError(f"页面未出现批准内容：{expected}")
                elif action == "assert_visible":
                    expected = str(_resolve_value(step.get("text", "")))
                    if not _text_contains(_visible_text(page), expected):
                        raise ScenarioMismatchError(f"当前视口未出现批准内容：{expected}")
                elif action == "assert_url":
                    expected = str(_resolve_value(step.get("contains", step.get("value", ""))))
                    if expected not in page.url:
                        raise ScenarioMismatchError(f"当前 URL 不符合批准值：{page.url} 不包含 {expected}")
                elif action == "assert_title":
                    expected = str(_resolve_value(step.get("contains", step.get("value", ""))))
                    if expected not in page.title():
                        raise ScenarioMismatchError(f"页面标题不符合批准值：{page.title()} 不包含 {expected}")
                elif action in {"screenshot", "capture"}:
                    frame_path = frames_dir / f"frame_{len(media)+1:03d}.png"
                    _capture_page(page, frame_path)
                    visible = _visible_text(page)
                    _check_forbidden_text(visible, forbidden, context=f"第 {index} 步画面")
                    label = step.get("label", f"state-{len(media)+1}")
                    matched = [term for term in must_show if _text_contains(visible, term)]
                    ready_matched = bool(app_ready and _text_contains(visible, app_ready))
                    observations.append({
                        "index": len(media) + 1,
                        "label": label,
                        "matched_must_show": matched,
                        "matched_app_ready_text": ready_matched,
                        "visible_text_sha256": hashlib.sha256(_compact_text(visible).encode("utf-8")).hexdigest(),
                        "visible_text_length": len(visible),
                        "visible_text_excerpt": visible[:1000],
                    })
                    media.append({
                        "kind": "image",
                        "path": str(frame_path),
                        "seconds": float(step.get("seconds", params.get("state_seconds", 2.0))),
                        "label": label,
                    })
                    visible_text = visible
                else:
                    raise GateError(f"不支持的 browser.steps 动作：{action!r}")
            if not media:
                frame_path = frames_dir / "frame_001.png"
                _capture_page(page, frame_path)
                visible = _visible_text(page)
                _check_forbidden_text(visible, forbidden, context="最终画面")
                label = "final"
                observations.append({
                    "index": 1,
                    "label": label,
                    "matched_must_show": [term for term in must_show if _text_contains(visible, term)],
                    "matched_app_ready_text": bool(app_ready and _text_contains(visible, app_ready)),
                    "visible_text_sha256": hashlib.sha256(_compact_text(visible).encode("utf-8")).hexdigest(),
                    "visible_text_length": len(visible),
                    "visible_text_excerpt": visible[:1000],
                })
                media.append({
                    "kind": "image",
                    "path": str(frame_path),
                    "seconds": float(params.get("state_seconds", 2.0)),
                    "label": label,
                })
                visible_text = visible
            seen_must_show = {
                term
                for observation in observations
                for term in observation.get("matched_must_show", [])
            }
            missing = [term for term in must_show if term not in seen_must_show]
            if missing:
                _error_shot(page, take_dir / "error.png")
                raise ScenarioMismatchError(
                    f"{segment['id']} 的录制画面视口内未出现批准内容："
                    + "、".join(missing)
                    + "；这属于业务结果差异，不自动改稿或继续抽卡"
                )
            if app_ready and not any(o.get("matched_app_ready_text") for o in observations):
                _error_shot(page, take_dir / "error.png")
                raise EnvironmentDriftError(
                    f"所有录制画面均未出现 environment.app_ready_text：“{app_ready}”。"
                    "请确认登录态、页面主体和版本是否正确。"
                )
            if session["save"] and state_path is not None:
                next_state = take_dir / "next_session_state.json"
                context.storage_state(path=str(next_state))
                pending_state = {
                    "path": str(next_state),
                    "target": str(state_path),
                }
        except PlaywrightTimeoutError as exc:
            _error_shot(page, take_dir / "error.png")
            if current_action == "goto":
                raise TransientInfraError(f"打开目标页面超时（第 {current_action} 步）：{exc}") from exc
            raise ScenarioMismatchError(
                f"批准步骤中的控件或结果未在超时内出现（{current_action}）：{exc}"
            ) from exc
        except PlaywrightError as exc:
            _error_shot(page, take_dir / "error.png")
            message = str(exc)
            if "ERR_CERT" in message or "ERR_SSL" in message:
                raise EnvironmentDriftError(f"HTTPS 证书或 TLS 校验失败：{message}") from exc
            if "ERR_" in message or "net::" in message or "Target page" in message:
                raise TransientInfraError(f"浏览器暂时故障：{message}") from exc
            raise ScenarioMismatchError(f"页面与批准操作清单不一致：{message}") from exc
        except (EnvironmentDriftError, ScenarioMismatchError, TransientInfraError, ProductBugError, GateError):
            _error_shot(page, take_dir / "error.png")
            raise
        finally:
            context.close()
            browser.close()
    result = {
        "media": media,
        "observations": observations,
        "visible_text_excerpt": visible_text[:5000],
        "adapter": "browser.steps",
        "page_errors": page_errors,
        "session": {
            "name": session["name"],
            "mode": session["mode"],
            "loaded": bool(session["load"] and state_path and state_path.is_file()),
            "initial_state_sha256": initial_state_hash,
        },
    }
    if pending_state:
        result["_pending_session_state"] = pending_state["path"]
        result["_session_state_target"] = pending_state["target"]
    return result


def _run_fixture(project: dict[str, Any], segment: dict[str, Any], take_dir: Path) -> dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise GateError("未安装 Playwright。请运行 scripts/bootstrap.ps1 后重试。") from exc
    chrome = find_chrome()
    if not chrome:
        raise GateError("未找到 Chrome/Edge。请安装后设置 DV_CHROME。")
    params = segment.get("params", {})
    view = str(params.get("view", "overview"))
    fixture = ASSETS / "fixtures" / "smoke" / "index.html"
    url = fixture.as_uri() + f"?view={view}"
    frame_path = take_dir / "frames" / "frame_001.png"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=str(chrome), args=["--force-device-scale-factor=1"])
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        try:
            page.goto(url, wait_until="load")
            page.wait_for_selector("[data-ready='true']")
            _capture_page(page, frame_path)
            visible_text = page.locator("body").inner_text()
        finally:
            browser.close()
    seconds = float(params.get("seconds", 2.0))
    must_show = [str(term) for term in segment.get("must_show", [])]
    app_ready = str((project.get("environment") or {}).get("app_ready_text") or "").strip() or None
    observation = {
        "index": 1,
        "label": view,
        "matched_must_show": [term for term in must_show if _text_contains(visible_text, term)],
        "matched_app_ready_text": bool(app_ready and _text_contains(visible_text, app_ready)),
        "visible_text_sha256": hashlib.sha256(_compact_text(visible_text).encode("utf-8")).hexdigest(),
        "visible_text_length": len(visible_text),
        "visible_text_excerpt": visible_text[:1000],
    }
    return {
        "media": [{"kind": "image", "path": str(frame_path), "seconds": seconds, "label": view}],
        "observations": [observation],
        "visible_text_excerpt": visible_text[:5000],
        "adapter": "fixture.render",
    }


def _run_manual_file(project: dict[str, Any], segment: dict[str, Any], take_dir: Path) -> dict[str, Any]:
    params = segment.get("params", {})
    raw = params.get("video")
    if not raw:
        raise GateError(f"{segment['id']} 的 file.manual 需要 params.video")
    source = Path(raw)
    if not source.is_absolute():
        source = Path(project["_root"]) / source
    if not source.is_file():
        raise GateError(f"人工录制的视频不存在：{source}")
    target = take_dir / "source.mp4"
    shutil.copy2(source, target)
    return {
        "media": [{"kind": "video", "path": str(target)}],
        "visible_text_excerpt": "",
        "adapter": "file.manual",
        "source_sha256": sha256_file(source),
        "source_path": str(source),
    }


def _run_project_script(project: dict[str, Any], segment: dict[str, Any], take_dir: Path) -> dict[str, Any]:
    params = segment.get("params", {}) or {}
    script = _connector_script(project, params)
    adapters_root = (Path(project["_root"]) / "adapters").resolve()
    if script is None or not inside(script, adapters_root):
        raise GateError(f"{segment['id']} 的 project.script 必须指向项目 adapters/ 目录内的 .py 文件")
    if not script.is_file():
        raise GateError(f"{segment['id']} 的项目适配器不存在：{script}")
    module_name = "dv_project_adapter_" + hashlib.sha256(str(script).encode("utf-8")).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(module_name, script)
    if spec is None or spec.loader is None:
        raise GateError(f"无法加载项目适配器：{script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function_name = str(params.get("function") or "capture")
    function = getattr(module, function_name, None)
    if not callable(function):
        raise GateError(f"项目适配器 {script} 缺少可调用函数 {function_name}")
    result = function(project, segment, take_dir)
    if not isinstance(result, dict):
        raise ProductBugError("项目适配器必须返回字典结果")
    media = result.get("media")
    if not isinstance(media, list) or not media:
        raise ProductBugError("项目适配器未返回任何媒体")
    project_root = Path(project["_root"]).resolve()
    normalized_media: list[dict[str, Any]] = []
    for raw_item in media:
        if not isinstance(raw_item, dict):
            raise ProductBugError("项目适配器媒体条目必须是映射")
        item = dict(raw_item)
        raw_path = item.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            raise ProductBugError("项目适配器媒体条目缺少 path")
        media_path = Path(raw_path).expanduser()
        if not media_path.is_absolute():
            media_path = project_root / media_path
        media_path = media_path.resolve()
        if not media_path.is_file():
            raise ProductBugError(f"项目适配器返回的媒体不存在：{media_path}")
        if not inside(media_path, project_root):
            raise GateError(
                f"项目适配器媒体必须位于项目目录内，拒绝引用目录外文件：{media_path}"
            )
        kind = item.get("kind")
        if kind not in {"image", "video"}:
            raise ProductBugError(f"项目适配器媒体 kind 必须是 image 或 video：{kind!r}")
        if kind == "image":
            seconds = item.get("seconds", 2.0)
            if not isinstance(seconds, (int, float)) or seconds <= 0:
                raise ProductBugError("图片媒体 seconds 必须是正数")
            item["seconds"] = float(seconds)
        item["path"] = str(media_path)
        normalized_media.append(item)
    videos = [item for item in normalized_media if item["kind"] == "video"]
    if videos and len(normalized_media) != 1:
        raise ProductBugError("项目适配器返回视频时，该段只能有一个 video 媒体条目")
    result["media"] = normalized_media
    result["adapter"] = "project.script"
    result["visible_text_excerpt"] = str(result.get("visible_text_excerpt") or "")[:5000]
    return result


def _validate_capture_theme(
    project: dict[str, Any],
    result: dict[str, Any],
    take_dir: Path,
) -> dict[str, Any]:
    env = project.get("environment", {}) or {}
    theme = str(env.get("theme") or "")
    reference_sig = None
    if env.get("reference_image"):
        ref = _project_file(project, env["reference_image"])
        if ref.is_file():
            reference_sig = theme_signature(ref)
    if reference_sig is None and theme not in {"light", "dark"}:
        return {"checked": False, "ok": True, "reason": "没有参考截图可核对主题"}
    image_paths: list[Path] = []
    for item in result.get("media", []):
        path = Path(str(item.get("path") or ""))
        if item.get("kind") == "image" and path.is_file():
            image_paths.append(path)
        elif item.get("kind") == "video" and path.is_file() and not image_paths:
            sample = take_dir / "theme_sample.jpg"
            duration = float(media_summary(path).get("duration") or 0.0)
            try:
                extract_frame(path, min(1.0, max(0.0, duration / 2.0)), sample)
            except Exception:
                continue
            if sample.is_file():
                image_paths.append(sample)
    if not image_paths:
        return {"checked": False, "ok": True, "reason": "没有可抽查的画面帧"}
    rows: list[dict[str, Any]] = []
    failures: list[str] = []
    for image_path in image_paths[:8]:
        signature = theme_signature(image_path)
        compared = compare_theme(reference_sig, signature, theme)
        rows.append({"path": str(image_path), **signature})
        if not compared["ok"]:
            failures.extend(compared["reasons"])
    if failures:
        raise EnvironmentDriftError(
            "录制画面主题与批准参考/项目声明不一致：" + "；".join(dict.fromkeys(failures))
        )
    return {
        "checked": True,
        "ok": True,
        "declared_theme": theme,
        "reference": reference_sig,
        "captures": rows,
    }


ADAPTERS = {
    "fixture.render": _run_fixture,
    "browser.steps": _run_browser_steps,
    "file.manual": _run_manual_file,
    "project.script": _run_project_script,
}


def _validate_capture_media(
    project: dict[str, Any],
    segment: dict[str, Any],
    result: dict[str, Any],
) -> None:
    """Enforce the same source-media contract for every adapter that returns raster media."""
    tokens = load_tokens()
    canvas = tokens["canvas"]
    width, height = int(canvas["width"]), int(canvas["height"])
    fps = float(canvas["fps"])
    for item in result.get("media", []):
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = Path(str(item["path"]))
        if item.get("kind") == "image":
            try:
                with Image.open(path) as image:
                    actual = image.size
            except Exception as exc:
                raise EnvironmentDriftError(f"录制画面无法解码：{path}（{exc}）") from exc
            if actual != (width, height):
                raise EnvironmentDriftError(
                    f"{segment['id']} 的画面必须为 {width}×{height}，实际为 "
                    f"{actual[0]}×{actual[1]}：{path}"
                )
        elif item.get("kind") == "video":
            summary = media_summary(path)
            vfr = vfr_info(path)
            errors: list[str] = []
            if (summary.get("width"), summary.get("height")) != (width, height):
                errors.append(
                    f"分辨率 {summary.get('width')}×{summary.get('height')}，要求 {width}×{height}"
                )
            if summary.get("rotation") not in (None, 0, 0.0):
                errors.append(f"旋转 {summary.get('rotation')}°，要求 0°")
            if summary.get("fps") is None or abs(float(summary["fps"]) - fps) > 0.05:
                errors.append(f"帧率 {summary.get('fps')}，要求恒定 {fps:g}fps")
            if vfr.get("variable"):
                errors.append(f"检测到可变帧率 VFR（{vfr.get('raw')}）")
            if summary.get("video_codec") != "h264":
                errors.append(f"视频编码 {summary.get('video_codec')}，要求 h264")
            if summary.get("pix_fmt") != "yuv420p":
                errors.append(f"像素格式 {summary.get('pix_fmt')}，要求 yuv420p")
            if summary.get("color_range") != canvas["color_range"]:
                errors.append(f"色彩范围 {summary.get('color_range')}，要求 {canvas['color_range']}")
            if summary.get("color_space") != canvas["color_space"]:
                errors.append(f"色彩空间 {summary.get('color_space')}，要求 {canvas['color_space']}")
            if summary.get("video_streams") != 1:
                errors.append(f"视频流数量 {summary.get('video_streams')}，要求 1")
            if summary.get("duration") is None or float(summary["duration"]) < 0.5:
                errors.append(f"时长 {summary.get('duration')}，要求不少于 0.5 秒")
            if errors:
                raise EnvironmentDriftError(
                    f"{segment['id']} 的视频素材不符合统一录制规格：" + "；".join(errors) + f"：{path}"
                )
            item["probe"] = summary
            item["vfr"] = vfr


def _validate_result(project: dict[str, Any], segment: dict[str, Any], result: dict[str, Any]) -> None:
    if not isinstance(result, dict):
        raise ProductBugError("适配器必须返回字典结果")
    if not result.get("media"):
        raise ProductBugError("适配器未返回任何媒体")
    page_errors = result.get("page_errors")
    if isinstance(page_errors, list) and page_errors:
        preview = "；".join(str(item) for item in page_errors[:3])
        raise ProductBugError(
            f"{segment['id']} 录制过程中页面抛出未捕获脚本错误（{len(page_errors)} 条）：{preview}"
        )
    if result.get("adapter") == "file.manual":
        return
    env = project.get("environment", {}) or {}
    forbidden = [str(term) for term in env.get("forbidden_text", []) if str(term).strip()]
    observations = result.get("observations")
    excerpts: list[str] = [str(result.get("visible_text_excerpt") or "")]
    if isinstance(observations, list):
        for observation in observations:
            if isinstance(observation, dict) and observation.get("visible_text_excerpt"):
                excerpts.append(str(observation["visible_text_excerpt"]))
    _check_forbidden_text(" ".join(excerpts), forbidden, context=f"{segment['id']} 的可见文本")
    app_ready = str(env.get("app_ready_text") or "").strip() or None
    if app_ready:
        ready_seen = any(
            isinstance(observation, dict) and observation.get("matched_app_ready_text")
            for observation in (observations if isinstance(observations, list) else [])
        ) or any(_text_contains(excerpt, app_ready) for excerpt in excerpts)
        if not ready_seen:
            raise EnvironmentDriftError(
                f"{segment['id']} 的录制画面未出现批准的 app_ready_text：“{app_ready}”。"
                "请确认登录态、入口路由和被测版本。"
            )
    must_show = [str(x) for x in segment.get("must_show", [])]
    if isinstance(observations, list) and observations:
        seen = {
            str(term)
            for observation in observations
            if isinstance(observation, dict)
            for term in observation.get("matched_must_show", [])
        }
        missing = [term for term in must_show if term not in seen]
    else:
        visible = str(result.get("visible_text_excerpt") or "")
        missing = [term for term in must_show if not _text_contains(visible, term)]
    if missing:
        raise ScenarioMismatchError(
            f"{segment['id']} 的录制画面未验证到批准内容：{'、'.join(missing)}；"
            "这属于业务结果差异，不自动改稿或继续抽卡"
        )


def _attach_media_integrity(result: dict[str, Any]) -> None:
    for item in result.get("media", []):
        if not isinstance(item, dict) or not item.get("path"):
            raise ProductBugError("适配器返回了缺少 path 的媒体条目")
        path = Path(str(item["path"]))
        if not path.is_file() or path.stat().st_size <= 0:
            raise ProductBugError(f"适配器返回的媒体不存在或为空：{path}")
        item["bytes"] = path.stat().st_size
        item["sha256"] = sha256_file(path)


def _take_media_intact(take: dict[str, Any]) -> bool:
    media = take.get("media")
    if not isinstance(media, list) or not media:
        return False
    for item in media:
        if not isinstance(item, dict) or not item.get("path") or not item.get("sha256"):
            return False
        path = Path(str(item["path"]))
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        if item.get("bytes") is not None and path.stat().st_size != int(item["bytes"]):
            return False
        recorded = item.get("sha256")
        if sha256_file(path) != recorded:
            return False
    return True


def _record_segment(
    project: dict[str, Any],
    segment: dict[str, Any],
    release_id: str,
    release_dir: Path,
    *,
    max_retries: int,
) -> dict[str, Any]:
    adapter_name = segment["adapter"]
    adapter = ADAPTERS[adapter_name]
    root = Path(project["_root"])
    seg_runs = root / "runs" / release_id / segment["id"]
    seg_runs.mkdir(parents=True, exist_ok=True)
    fp = capture_fingerprint(project, segment)
    accepted_dir = root / ".demo-video" / "accepted" / segment["id"]
    accepted_dir.mkdir(parents=True, exist_ok=True)

    for attempt in range(max_retries + 1):
        take_id = f"take-{stamp_compact()}-{attempt+1:02d}"
        take_dir = seg_runs / take_id
        if take_dir.exists():
            raise ProductBugError(f"take 目录碰撞，拒绝覆盖：{take_dir}")
        take_dir.mkdir(parents=True)
        record: dict[str, Any] = {
            "schema": 1,
            "take_id": take_id,
            "segment_id": segment["id"],
            "release_id": release_id,
            "capture_fingerprint": fp,
            "adapter": adapter_name,
            "started_at": now_utc(),
            "attempt": attempt + 1,
            "status": "running",
        }
        try:
            result = adapter(project, segment, take_dir)
            _validate_result(project, segment, result)
            _validate_capture_media(project, segment, result)
            theme_check = _validate_capture_theme(project, result, take_dir)
            _attach_media_integrity(result)
            pending_state = result.pop("_pending_session_state", None)
            session_target = result.pop("_session_state_target", None)
            if pending_state and session_target:
                pending_path = Path(str(pending_state))
                if pending_path.is_file():
                    data = pending_path.read_bytes()
                    write_bytes_atomic(Path(str(session_target)), data)
                    session_meta = dict(result.get("session") or {})
                    session_meta["state_saved"] = True
                    session_meta["state_sha256"] = hashlib.sha256(data).hexdigest()
                    result["session"] = session_meta
                    pending_path.unlink(missing_ok=True)
            record.update(result)
            record["theme_check"] = theme_check
            record["status"] = "accepted"
            record["finished_at"] = now_utc()
            write_json(take_dir / "take.json", record)
            pointer = {
                "segment_id": segment["id"],
                "release_id": release_id,
                "capture_fingerprint": fp,
                "take_dir": str(take_dir),
                "take_id": take_id,
                "accepted_at": now_utc(),
            }
            write_json(accepted_dir / "current.json", pointer)
            return record
        except TransientInfraError as exc:
            record.update(status="retryable_failed", error_type="TransientInfraError", error=str(exc), finished_at=now_utc())
            write_json(take_dir / "take.json", record)
            write_json(take_dir / "error.txt", traceback.format_exc())
            if attempt < max_retries:
                time.sleep(min(1.5 * (attempt + 1), 4.0))
                continue
            raise
        except Exception as exc:
            category = (
                "product_bug" if isinstance(exc, ProductBugError)
                else "environment_drift" if isinstance(exc, EnvironmentDriftError)
                else "scenario_mismatch" if isinstance(exc, ScenarioMismatchError)
                else "gate_error" if isinstance(exc, GateError)
                else "adapter_error"
            )
            blocked = category in {"product_bug", "environment_drift", "gate_error"}
            record.update(
                status="blocked" if blocked else "rejected",
                error_type=type(exc).__name__,
                error=str(exc),
                category=category,
                finished_at=now_utc(),
            )
            write_json(take_dir / "take.json", record)
            write_json(take_dir / "error.txt", traceback.format_exc())
            raise
    raise ProductBugError("重试循环异常结束")


def record_segments(
    project_value: str | Path,
    release_id: str | None = None,
    *,
    only: list[str] | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    with project_lock(project_value):
        contract, project, release_dir = get_release(project_value, release_id)
        tokens = load_tokens()
        root = Path(project["_root"])
        state = load_state(project_value)
        accepted: list[dict[str, Any]] = []
        requested = set(only or [])
        known_ids = {
            s["id"]
            for c in project["chapters"]
            for s in c["segments"]
        }
        unknown = requested - known_ids
        if unknown:
            raise GateError(f"未知 segment：{sorted(unknown)}")

        try:
            for chapter in project["chapters"]:
                for segment in chapter["segments"]:
                    sid = segment["id"]
                    if requested and sid not in requested:
                        continue
                    fp = capture_fingerprint(project, segment)
                    pointer_path = root / ".demo-video" / "accepted" / sid / "current.json"
                    if pointer_path.is_file() and not force:
                        pointer = read_json(pointer_path)
                        take_json = Path(pointer["take_dir"]) / "take.json"
                        if take_json.is_file():
                            existing = read_json(take_json)
                            if (
                                existing.get("status") == "accepted"
                                and existing.get("capture_fingerprint") == fp
                                and _take_media_intact(existing)
                            ):
                                accepted.append(existing)
                                continue
                    state["status"] = "recording"
                    save_state(project_value, state, f"record:start:{sid}")
                    record = _record_segment(
                        project,
                        segment,
                        contract["release_id"],
                        release_dir,
                        max_retries=int(tokens["delivery"]["max_auto_retries"]),
                    )
                    accepted.append(record)
                    save_state(project_value, state, f"record:accepted:{sid}:{record['take_id']}")

            all_current = True
            for chapter in project["chapters"]:
                for segment in chapter["segments"]:
                    sid = segment["id"]
                    pointer_path = root / ".demo-video" / "accepted" / sid / "current.json"
                    if not pointer_path.is_file():
                        all_current = False
                        break
                    take_json = Path(read_json(pointer_path)["take_dir"]) / "take.json"
                    if not take_json.is_file():
                        all_current = False
                        break
                    take = read_json(take_json)
                    if (
                        take.get("status") != "accepted"
                        or take.get("capture_fingerprint") != capture_fingerprint(project, segment)
                        or not _take_media_intact(take)
                    ):
                        all_current = False
                        break
                if not all_current:
                    break
            state["status"] = "recorded" if all_current else "frozen"
            save_state(
                project_value,
                state,
                "record:completed" if all_current else "record:partial",
            )
            return accepted
        except EnvironmentDriftError as exc:
            state["status"] = "blocked_environment"
            save_state(project_value, state, f"blocked:environment_drift:{exc}")
            raise
        except ScenarioMismatchError as exc:
            state["status"] = "revision_required"
            save_state(project_value, state, f"blocked:scenario_mismatch:{exc}")
            raise
        except TransientInfraError as exc:
            state["status"] = "blocked_retry_exhausted"
            save_state(project_value, state, f"blocked:retry_exhausted:{exc}")
            raise
        except ProductBugError as exc:
            state["status"] = "blocked_product_bug"
            save_state(project_value, state, f"blocked:product_bug:{exc}")
            raise
        except GateError as exc:
            state["status"] = "blocked_gate"
            save_state(project_value, state, f"blocked:gate:{exc}")
            raise
