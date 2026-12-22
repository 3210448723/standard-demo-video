from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont

from .common import (
    ASSETS,
    DVError,
    GateError,
    PROJECT_FILE,
    STATE_DIR,
    inside,
    load_project,
    load_state,
    load_tokens,
    require_master_font,
    now_utc,
    print_json,
    project_path,
    project_lock,
    read_json,
    save_state,
    sha256_file,
    stable_hash,
    style_hash,
    write_bytes_atomic,
    write_json,
)
from .master_style import heading_kind, master_consistency_errors


CAPTURE_ROUTES = {"auto", "browser", "obs", "manual"}
THEMES = {"light", "dark", "native", "mixed"}
FINAL_VOICES = {"windows", "jianying"}
ALLOWED_ADAPTERS = {"fixture.render", "browser.steps", "file.manual", "project.script"}
SESSION_MODES = {"isolated", "persist", "reuse"}
SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
ENV_VALUE_RE = re.compile(r"^\$\{ENV:[A-Za-z_][A-Za-z0-9_]*\}$")
BROWSER_ACTIONS = {
    "goto",
    "fill",
    "click",
    "press",
    "select_option",
    "wait_for",
    "wait_ms",
    "scroll_to",
    "assert_text",
    "assert_visible",
    "assert_url",
    "assert_title",
    "screenshot",
    "capture",
}
LOCATOR_KEYS = ("selector", "role", "text", "label", "placeholder")
SECRET_FIELD_RE = re.compile(r"(?i)(password|passwd|passcode|secret|token|密码|口令|令牌|密钥)")


def _project_file(project: dict[str, Any], raw: str | Path) -> Path:
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        path = Path(project["_root"]) / path
    return path.resolve()


def _measure_text_width(text: str, *, bold: bool, pixel_size: int) -> float:
    del bold  # Master snapshot uses the single system CJK face; never silently switch to Noto.
    font = ImageFont.truetype(str(require_master_font()), pixel_size)
    bbox = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), text, font=font)
    return float(bbox[2] - bbox[0])


def validate_session_config(params: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    raw = params.get("session")
    if raw is None:
        return errors
    if isinstance(raw, str):
        name, mode = raw, "persist"
    elif isinstance(raw, dict):
        name = str(raw.get("name") or "default")
        mode = str(raw.get("mode") or "persist")
    else:
        return ["params.session 必须是字符串或包含 name/mode 的映射"]
    if not SESSION_NAME_RE.fullmatch(name):
        errors.append("params.session.name 只能包含字母数字连字符下划线，长度 1-40")
    if mode not in SESSION_MODES:
        errors.append(f"params.session.mode 必须是 {sorted(SESSION_MODES)} 之一")
    return errors


def resolve_session_config(project: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """Resolve explicit per-segment browser session isolation semantics."""
    raw = params.get("session")
    if raw is None:
        legacy_load = bool(params.get("storage_state"))
        legacy_save = bool(params.get("save_storage_state"))
        if legacy_load or legacy_save:
            state_path = Path(project["_root"]) / ".demo-video" / "browser_state.json"
            return {
                "name": "legacy-default",
                "mode": "legacy",
                "load": legacy_load,
                "require_existing": False,
                "save": legacy_save,
                "state_path": state_path,
                "legacy": True,
            }
        return {
            "name": "default",
            "mode": "isolated",
            "load": False,
            "require_existing": False,
            "save": False,
            "state_path": None,
            "legacy": False,
        }
    if isinstance(raw, str):
        name, mode = raw, "persist"
    else:
        name = str(raw.get("name") or "default")
        mode = str(raw.get("mode") or "persist")
    if not SESSION_NAME_RE.fullmatch(name):
        raise GateError("params.session.name 只能包含字母数字连字符下划线，长度 1-40")
    if mode not in SESSION_MODES:
        raise GateError(f"params.session.mode 必须是 {sorted(SESSION_MODES)} 之一")
    state_path = Path(project["_root"]) / ".demo-video" / "sessions" / f"{name}.json"
    return {
        "name": name,
        "mode": mode,
        "load": mode in {"persist", "reuse"},
        "require_existing": mode == "reuse",
        "save": mode in {"persist", "reuse"},
        "state_path": state_path,
        "legacy": False,
    }


def _has_locator(spec: dict[str, Any]) -> bool:
    return any(key in spec for key in LOCATOR_KEYS)


def _validate_locator(spec: dict[str, Any], label: str, errors: list[str]) -> None:
    if not _has_locator(spec):
        errors.append(f"{label} 缺少定位方式（selector/role/text/label/placeholder）")
        return
    if "selector" in spec and (not isinstance(spec["selector"], str) or not spec["selector"].strip()):
        errors.append(f"{label}.selector 必须是非空字符串")
    if "role" in spec and (not isinstance(spec["role"], str) or not spec["role"].strip()):
        errors.append(f"{label}.role 必须是非空字符串")
    if "name" in spec and (not isinstance(spec["name"], str) or not spec["name"].strip()):
        errors.append(f"{label}.name 必须是非空字符串")
    for key in ("text", "label", "placeholder"):
        if key in spec and (not isinstance(spec[key], str) or not spec[key].strip()):
            errors.append(f"{label}.{key} 必须是非空字符串")
    if "exact" in spec and not isinstance(spec["exact"], bool):
        errors.append(f"{label}.exact 必须是布尔值")


def _looks_secret_step(step: dict[str, Any]) -> bool:
    for key in ("selector", "label", "placeholder", "text", "name"):
        value = step.get(key)
        if isinstance(value, str) and SECRET_FIELD_RE.search(value):
            return True
    return False


def _validate_browser_steps(
    params: dict[str, Any],
    label: str,
    errors: list[str],
    app_url: str,
) -> None:
    steps = params.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append(f"{label}.params.steps 必须是非空列表")
        return
    if "timeout_ms" in params and (
        not isinstance(params["timeout_ms"], int) or not 1000 <= params["timeout_ms"] <= 300000
    ):
        errors.append(f"{label}.params.timeout_ms 必须是 1000 到 300000 的整数")
    if "state_seconds" in params and (
        not isinstance(params["state_seconds"], (int, float)) or params["state_seconds"] <= 0
    ):
        errors.append(f"{label}.params.state_seconds 必须是正数")
    for index, raw in enumerate(steps, 1):
        step_label = f"{label}.params.steps[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{step_label} 必须是映射")
            continue
        action = raw.get("action")
        if action not in BROWSER_ACTIONS:
            errors.append(f"{step_label}.action 不受支持：{action!r}")
            continue
        if action == "goto":
            url = raw.get("url", app_url)
            if not isinstance(url, str) or not url.strip():
                errors.append(f"{step_label} 需要 url，或由 environment.app_url 提供")
            elif not ENV_VALUE_RE.fullmatch(url.strip()):
                parsed = urlparse(url.strip())
                if parsed.scheme not in {"http", "https", "file"}:
                    errors.append(f"{step_label}.url 只允许 http://、https://、file:// 或 ${{ENV:VAR}}")
                if parsed.username or parsed.password:
                    errors.append(f"{step_label}.url 不得内嵌用户名或密码")
        elif action == "fill":
            _validate_locator(raw, step_label, errors)
            if "value" not in raw:
                errors.append(f"{step_label} 缺少 value")
            else:
                value = raw.get("value")
                if not isinstance(value, (str, int, float)):
                    errors.append(f"{step_label}.value 必须是字符串或数字")
                elif _looks_secret_step(raw) and not (
                    isinstance(value, str) and ENV_VALUE_RE.fullmatch(value)
                ):
                    errors.append(
                        f"{step_label} 是密码/令牌字段，value 必须写成 ${{ENV:变量名}}，不得写明文"
                    )
        elif action in {"click", "wait_for", "scroll_to"}:
            _validate_locator(raw, step_label, errors)
            if action == "wait_for" and "state" in raw and raw["state"] not in {
                "attached",
                "detached",
                "visible",
                "hidden",
            }:
                errors.append(f"{step_label}.state 不是有效的 Playwright 等待状态")
        elif action == "select_option":
            _validate_locator(raw, step_label, errors)
            if "value" not in raw:
                errors.append(f"{step_label} 缺少 value")
        elif action == "press":
            if _has_locator(raw):
                _validate_locator(raw, step_label, errors)
            if "key" in raw and (not isinstance(raw["key"], str) or not raw["key"].strip()):
                errors.append(f"{step_label}.key 必须是非空字符串")
        elif action == "wait_ms":
            ms = raw.get("ms", 500)
            if not isinstance(ms, (int, float)) or not 0 <= ms <= 300000:
                errors.append(f"{step_label}.ms 必须在 0 到 300000 之间")
        elif action in {"assert_text", "assert_visible"}:
            text = raw.get("text")
            if not isinstance(text, str) or not text.strip():
                errors.append(f"{step_label}.text 必须是非空字符串")
        elif action in {"assert_url", "assert_title"}:
            expected = raw.get("contains", raw.get("value"))
            if not isinstance(expected, str) or not expected.strip():
                errors.append(f"{step_label} 需要非空的 contains 或 value")
        elif action in {"screenshot", "capture"}:
            if "seconds" in raw and (
                not isinstance(raw["seconds"], (int, float)) or raw["seconds"] <= 0
            ):
                errors.append(f"{step_label}.seconds 必须是正数")


def _connector_script(project: dict[str, Any], params: dict[str, Any]) -> Path | None:
    raw = params.get("script")
    if not raw:
        return None
    path = _project_file(project, raw)
    adapters_root = (Path(project["_root"]) / "adapters").resolve()
    return path if inside(path, adapters_root) else None


def release_dependency_hashes(project: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Hash external inputs that affect capture so a frozen release cannot drift silently."""
    dependencies: dict[str, dict[str, str]] = {}
    env = project.get("environment", {}) or {}
    if env.get("reference_image"):
        ref = _project_file(project, env["reference_image"])
        if ref.is_file():
            dependencies["reference_image"] = {
                "path": str(ref),
                "sha256": sha256_file(ref),
            }
    for chapter in project.get("chapters", []):
        for segment in chapter.get("segments", []):
            params = segment.get("params", {}) or {}
            adapter = segment.get("adapter")
            if adapter == "project.script":
                script = _connector_script(project, params)
                if script and script.is_file():
                    dependencies[f"adapter:{segment.get('id')}"] = {
                        "path": str(script),
                        "sha256": sha256_file(script),
                    }
            elif adapter == "file.manual" and params.get("video"):
                video = _project_file(project, params["video"])
                if video.is_file():
                    dependencies[f"manual:{segment.get('id')}"] = {
                        "path": str(video),
                        "sha256": sha256_file(video),
                    }
    return dependencies


def text_units(text: str) -> float:
    units = 0.0
    for ch in text:
        code = ord(ch)
        if ch.isspace():
            units += 0.35
        elif code < 128:
            if ch.isalnum():
                units += 0.55
            else:
                units += 0.4
        else:
            units += 1.0
    return units


def resolve_titles(project: dict[str, Any]) -> list[dict[str, Any]]:
    """Return explicit T2 titles, or the default single level-2 opening title.

    Each title is attached to one segment and starts at that segment's first
    frame. Keeping titles sequential on T2 avoids overlapping text clips and
    lets H1/H2/H3 appear where the author explicitly places them instead of
    auto-generating a chapter heading for every chapter.
    """
    tokens = load_tokens()
    duration_frames = int(tokens["headings"]["duration_frames"])
    raw = project.get("titles")
    if raw is None:
        chapters = project.get("chapters") or []
        if not chapters or not isinstance(chapters[0], dict):
            return []
        chapter = chapters[0]
        cid = str(chapter.get("id") or "").strip()
        title = str(chapter.get("title") or "").strip()
        if not cid or not title:
            return []
        chapter_segments = chapter.get("segments") or []
        if not chapter_segments or not isinstance(chapter_segments[0], dict):
            return []
        first_segment_id = str(chapter_segments[0].get("id") or "").strip()
        if not first_segment_id:
            return []
        return [
            {
                "level": 2,
                "kind": "chapter",
                "role": "chapter",
                "text": f"{cid}  {title}",
                "segment_id": first_segment_id,
                "duration_frames": duration_frames,
            }
        ]
    result: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return result
    for item in raw:
        if not isinstance(item, dict):
            continue
        level = item.get("level")
        if isinstance(level, bool) or not isinstance(level, int) or level not in {1, 2, 3}:
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        kind = heading_kind(level)
        result.append({
            "level": level,
            "kind": kind,
            "role": kind,
            "text": text,
            "segment_id": str(item.get("segment_id") or "").strip(),
            "duration_frames": duration_frames,
        })
    return result


def wrapped_lines(text: str, max_units: float) -> list[str]:
    """Width-aware wrapping that keeps punctuation with the preceding token."""
    lines: list[str] = []
    current = ""
    current_units = 0.0
    for ch in text:
        width = text_units(ch)
        if current and current_units + width > max_units and ch not in "，。！？；：、）》】”’":
            lines.append(current.rstrip())
            current = ch.lstrip()
            current_units = text_units(current)
        else:
            current += ch
            current_units += width
    if current or not lines:
        lines.append(current.rstrip())
    return lines


def _flatten_segments(project: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for chapter in project.get("chapters", []):
        for segment in chapter.get("segments", []):
            result.append({**segment, "_chapter": chapter})
    return result


def validate_project(project: dict[str, Any], *, require_approved: bool = False) -> list[str]:
    errors: list[str] = []
    tokens = load_tokens()
    allowed_themes = set(tokens["delivery"]["allowed_themes"])
    errors.extend(master_consistency_errors())

    if project.get("schema") != 1:
        errors.append("schema 必须为 1")
    if "reframe_enabled" in project and not isinstance(project.get("reframe_enabled"), bool):
        errors.append("reframe_enabled 必须是布尔值；再取景默认关闭")
    reframe_enabled = project.get("reframe_enabled") is True
    for key in ("title", "delivery_name"):
        if not isinstance(project.get(key), str) or not project[key].strip():
            errors.append(f"{key} 必须是非空字符串")
    target_duration = project.get("target_duration_seconds")
    if target_duration is not None and (
        not isinstance(target_duration, (int, float)) or target_duration <= 0
    ):
        errors.append("target_duration_seconds 必须为空或正数（秒）")
    if project.get("delivery_name") and re.search(r'[<>:"/\\|?*]', project["delivery_name"]):
        errors.append("delivery_name 不得包含 Windows 文件名非法字符")

    env = project.get("environment")
    if not isinstance(env, dict):
        errors.append("environment 必须是映射")
        env = {}
    route = env.get("capture_route")
    if route not in CAPTURE_ROUTES:
        errors.append(f"environment.capture_route 必须是 {sorted(CAPTURE_ROUTES)} 之一")
    theme = env.get("theme")
    if theme not in allowed_themes:
        errors.append(f"environment.theme 必须是 {sorted(allowed_themes)} 之一")
    if theme in {"dark", "mixed", "native"} and not env.get("reference_image"):
        errors.append("深色、原生或混合主题必须在 environment.reference_image 提供参考截图")
    elif env.get("reference_image"):
        ref = Path(str(env["reference_image"]))
        if not ref.is_absolute():
            ref = Path(project["_root"]) / ref
        if not ref.is_file():
            errors.append(f"参考截图不存在：{ref}")
    app_url = str(env.get("app_url") or "").strip()
    if app_url:
        parsed = urlparse(app_url)
        if parsed.scheme not in {"http", "https", "file"}:
            errors.append("environment.app_url 只允许 http://、https:// 或本机测试用 file://")
        if parsed.scheme in {"http", "https"} and not parsed.netloc:
            errors.append("environment.app_url 缺少主机名")
        if parsed.username or parsed.password:
            errors.append("environment.app_url 不得内嵌用户名或密码，请通过环境变量或登录步骤处理")
    if env.get("app_version") is not None:
        if not isinstance(env["app_version"], (str, int, float)) or not str(env["app_version"]).strip():
            errors.append("environment.app_version 必须是非空字符串、数字或 null")
    if env.get("app_ready_text") is not None:
        if not isinstance(env["app_ready_text"], str) or not env["app_ready_text"].strip():
            errors.append("environment.app_ready_text 必须是非空字符串或 null")
    if "auth_expected" in env and not isinstance(env.get("auth_expected"), bool):
        errors.append("environment.auth_expected 必须是布尔值")
    if env.get("tls_spki_sha256") is not None:
        from .tls_pin import validate_spki_config

        errors.extend(validate_spki_config(env.get("tls_spki_sha256"), app_url))
    forbidden = env.get("forbidden_text", [])
    if not isinstance(forbidden, list) or not all(isinstance(x, str) and x.strip() for x in forbidden):
        errors.append("environment.forbidden_text 必须是字符串列表")
    if route in {"browser", "auto"} and not app_url:
        # Built-in fixture is allowed to omit app_url.
        segments = _flatten_segments(project)
        if any(s.get("adapter") != "fixture.render" for s in segments):
            errors.append("browser/auto 路线必须填写 environment.app_url")

    voice = project.get("voice")
    if not isinstance(voice, dict):
        errors.append("voice 必须是映射")
        voice = {}
    if voice.get("provider", "windows") != "windows":
        errors.append("voice.provider 当前必须是 windows")
    if voice.get("final_voice") not in FINAL_VOICES:
        errors.append("voice.final_voice 必须是 windows 或 jianying")
    if voice.get("final_voice") == "jianying":
        fv_name = voice.get("final_voice_name")
        if fv_name is not None:
            if not isinstance(fv_name, str) or not fv_name.strip():
                errors.append("voice.final_voice_name 必须是削非空字符串（当 final_voice=jianying 时建议填写，如“新闻女声”）")
    rate = voice.get("rate", 0)
    if not isinstance(rate, int) or not -10 <= rate <= 10:
        errors.append("voice.rate 必须是 -10 到 10 的整数")
    volume = voice.get("volume", 100)
    if not isinstance(volume, int) or not 0 <= volume <= 100:
        errors.append("voice.volume 必须是 0 到 100 的整数")

    approval = project.get("approval")
    if not isinstance(approval, dict):
        errors.append("approval 必须是映射")
        approval = {}
    if approval.get("status") not in {"draft", "approved"}:
        errors.append("approval.status 必须是 draft 或 approved")
    if require_approved:
        if approval.get("status") != "approved":
            errors.append("approval.status 必须为 approved 才能冻结")
        if not str(approval.get("approved_by") or "").strip():
            errors.append("approval.approved_by 必须填写审阅人")

    chapters = project.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        errors.append("chapters 必须是非空列表")
        chapters = []
    seen_chapters: set[str] = set()
    seen_segments: set[str] = set()
    segments: list[dict[str, Any]] = []
    chapter_pattern = re.compile(tokens["delivery"]["chapter_id_pattern"])
    previous_chapter_order: tuple[int, ...] | None = None

    for ci, chapter in enumerate(chapters, 1):
        if not isinstance(chapter, dict):
            errors.append(f"chapters[{ci}] 必须是映射")
            continue
        cid = str(chapter.get("id") or "")
        if not chapter_pattern.fullmatch(cid):
            errors.append(f"chapters[{ci}].id 必须形如 3.1，不能补零：{cid!r}")
        else:
            chapter_order = tuple(int(part) for part in cid.split("."))
            if previous_chapter_order is not None and chapter_order <= previous_chapter_order:
                errors.append(f"章节编号必须严格递增：{cid} 位于 {previous_chapter_order} 之后")
            previous_chapter_order = chapter_order
        if cid in seen_chapters:
            errors.append(f"章节编号重复：{cid}")
        seen_chapters.add(cid)
        title = str(chapter.get("title") or "").strip()
        if not title:
            errors.append(f"章节 {cid or ci} 缺少 title")
        if re.match(r"^\d+[.、]\s*", title):
            errors.append(f"章节 title 不应重复填写编号：{title}")
        if cid and title:
            try:
                heading = f"{cid}  {title}"
                width = _measure_text_width(
                    heading,
                    bold=True,
                    pixel_size=int(tokens["chapter"]["pixel_size"]),
                )
                max_width = 1740 - int(tokens["chapter"]["padding_x"]) * 2
                if width > max_width + 0.5:
                    errors.append(
                        f"章节标题实际字宽 {width:.1f}px 超过可用宽度 {max_width}px：{heading}"
                    )
            except Exception as exc:
                errors.append(f"无法校验章节标题实际字宽：{exc}")
        chapter_segments = chapter.get("segments")
        if not isinstance(chapter_segments, list) or not chapter_segments:
            errors.append(f"章节 {cid or ci} 必须至少有一个 segment")
            continue
        for si, segment in enumerate(chapter_segments, 1):
            label = f"{cid}/segment[{si}]"
            if not isinstance(segment, dict):
                errors.append(f"{label} 必须是映射")
                continue
            seg = {**segment, "_chapter": chapter}
            segments.append(seg)
            sid = str(seg.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,47}", sid):
                errors.append(f"{label} 的 id 只能含字母数字连字符下划线，长度 2-48")
            if sid in seen_segments:
                errors.append(f"segment id 重复：{sid}")
            seen_segments.add(sid)
            text = str(seg.get("narration") or "").strip()
            if not text:
                errors.append(f"{label} 缺少 narration")
            else:
                lines = wrapped_lines(text, tokens["subtitle"]["max_line_units"])
                if len(lines) > tokens["subtitle"]["max_lines"]:
                    errors.append(
                        f"{label} 字幕需要 {len(lines)} 行，超过上限 {tokens['subtitle']['max_lines']}；"
                        "请断句或拆分为多个 segment"
                    )
                for line in lines:
                    if text_units(line) > tokens["subtitle"]["max_line_units"] + 0.01:
                        errors.append(f"{label} 单行超过 {tokens['subtitle']['max_line_units']} 全角宽度")
                    try:
                        actual_width = _measure_text_width(
                            line,
                            bold=False,
                            pixel_size=int(tokens["subtitle"]["pixel_size"]),
                        )
                        available_width = int(tokens["subtitle"]["max_width"]) - int(tokens["subtitle"]["padding_x"]) * 2
                        if actual_width > available_width + 0.5:
                            errors.append(
                                f"{label} 字幕实际字宽 {actual_width:.1f}px 超过可用宽度 {available_width}px"
                            )
                    except Exception as exc:
                        errors.append(f"{label} 无法校验字幕实际字宽：{exc}")
            adapter = seg.get("adapter")
            if adapter not in ALLOWED_ADAPTERS:
                errors.append(f"{label} adapter 必须是 {sorted(ALLOWED_ADAPTERS)} 之一")
            params = seg.get("params", {})
            if not isinstance(params, dict):
                errors.append(f"{label}.params 必须是映射")
                params = {}
            for session_error in validate_session_config(params):
                errors.append(f"{label}.{session_error}")
            if adapter == "project.script":
                raw_script = params.get("script")
                if not isinstance(raw_script, str) or not raw_script.strip():
                    errors.append(f"{label}.params.script 必须是项目 adapters/ 目录下的相对 .py 路径")
                else:
                    script_path = _project_file(project, raw_script)
                    adapters_root = (Path(project["_root"]) / "adapters").resolve()
                    if Path(raw_script).is_absolute() or not inside(script_path, adapters_root):
                        errors.append(f"{label}.params.script 必须位于项目 adapters/ 目录内：{raw_script}")
                    elif script_path.suffix.lower() != ".py":
                        errors.append(f"{label}.params.script 必须是 .py 文件：{raw_script}")
                    elif not script_path.is_file():
                        errors.append(f"{label}.params.script 不存在：{script_path}")
                function_name = str(params.get("function") or "capture")
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name):
                    errors.append(f"{label}.params.function 必须是合法 Python 函数名")
            elif adapter == "browser.steps":
                _validate_browser_steps(params, label, errors, app_url)
            elif adapter == "file.manual":
                raw_video = params.get("video")
                if not isinstance(raw_video, str) or not raw_video.strip():
                    errors.append(f"{label}.params.video 必须是已录制视频的文件路径")
                else:
                    video_path = _project_file(project, raw_video)
                    if not video_path.is_file():
                        errors.append(f"{label}.params.video 不存在：{video_path}")
            must_say = seg.get("must_say", [])
            if not isinstance(must_say, list) or not all(isinstance(x, str) and x for x in must_say):
                errors.append(f"{label}.must_say 必须是字符串列表")
            else:
                for term in must_say:
                    if term not in text:
                        errors.append(f"{label}.must_say 中的“{term}”没有出现在 narration 中")
            must_show = seg.get("must_show", [])
            if not isinstance(must_show, list) or not all(isinstance(x, str) and x for x in must_show):
                errors.append(f"{label}.must_show 必须是字符串列表")
            elif not must_show:
                errors.append(f"{label}.must_show 不能为空；每段至少填写一个必须出现在画面/人工核对清单中的事实")
            annotations = seg.get("annotations", [])
            if not isinstance(annotations, list):
                errors.append(f"{label}.annotations 必须是列表")
                annotations = []
            if len(annotations) > tokens["focus"]["max_per_segment"]:
                errors.append(f"{label} 重点框超过每段上限 {tokens['focus']['max_per_segment']}")
            annotation_ranges: list[tuple[float, float]] = []
            for ai, ann in enumerate(annotations, 1):
                if not isinstance(ann, dict):
                    errors.append(f"{label}.annotations[{ai}] 必须是映射")
                    continue
                rect = ann.get("rect")
                if not (isinstance(rect, list) and len(rect) == 4 and all(isinstance(v, (int, float)) for v in rect)):
                    errors.append(f"{label}.annotations[{ai}].rect 必须是 [x,y,w,h]")
                elif rect[0] < 0 or rect[1] < 0 or rect[2] <= 0 or rect[3] <= 0 or rect[0] + rect[2] > 1920 or rect[1] + rect[3] > 1080:
                    errors.append(f"{label}.annotations[{ai}].rect 超出 1920×1080")
                if "target" in ann and (not isinstance(ann["target"], str) or not ann["target"].strip()):
                    errors.append(f"{label}.annotations[{ai}].target 必须是非空字符串")
                for field in ("start_seconds", "duration_seconds"):
                    if field in ann and (not isinstance(ann[field], (int, float)) or ann[field] < 0):
                        errors.append(f"{label}.annotations[{ai}].{field} 必须是非负数")
                try:
                    start = float(ann.get("start_seconds", tokens["focus"]["default_delay_seconds"]))
                    duration = float(ann.get("duration_seconds", tokens["focus"]["default_duration_seconds"]))
                    if duration < float(tokens["focus"]["minimum_duration_seconds"]):
                        errors.append(
                            f"{label}.annotations[{ai}].duration_seconds 不得小于 "
                            f"{tokens['focus']['minimum_duration_seconds']} 秒"
                        )
                    annotation_ranges.append((start, start + max(duration, 0.0)))
                except (TypeError, ValueError):
                    pass
            reframes = seg.get("reframes", [])
            if not isinstance(reframes, list):
                errors.append(f"{label}.reframes 必须是列表")
                reframes = []
            if len(reframes) > tokens["reframe"]["max_per_segment"]:
                errors.append(f"{label} 再取景超过每段上限 {tokens['reframe']['max_per_segment']}")
            if reframes:
                if not reframe_enabled:
                    errors.append(
                        f"{label} 使用了再取景，但项目未显式设置 reframe_enabled: true；"
                        "再取景默认关闭，须经审批显式开启"
                    )
                target_type = str(seg.get("reframe_target_type") or "").strip().lower()
                forbidden = set(tokens["reframe"]["forbidden_target_types"])
                allowed = set(tokens["reframe"]["allowed_target_types"])
                if not target_type:
                    errors.append(f"{label} 启用再取景时必须填写 reframe_target_type")
                elif target_type in forbidden or target_type not in allowed:
                    errors.append(
                        f"{label}.reframe_target_type 不允许为 {target_type!r}；"
                        f"允许值为 {sorted(allowed)}，输入框/登录框等禁止全屏再取景"
                    )
                context_rect = seg.get("reframe_context_rect")
                if tokens["reframe"].get("require_context_rect", True) and not (
                    isinstance(context_rect, list)
                    and len(context_rect) == 4
                    and all(isinstance(v, (int, float)) for v in context_rect)
                ):
                    errors.append(
                        f"{label}.reframe_context_rect 必须是 [x,y,w,h]，用于校验标题或表头仍留在画面内"
                    )
                elif (
                    isinstance(context_rect, list)
                    and len(context_rect) == 4
                    and all(isinstance(v, (int, float)) for v in context_rect)
                ):
                    cx, cy, cw, ch = (float(v) for v in context_rect)
                    if cw <= 0 or ch <= 0 or cx < 0 or cy < 0 or cx + cw > 1920 or cy + ch > 1080:
                        errors.append(f"{label}.reframe_context_rect 超出 1920×1080")
            else:
                context_rect = None
            reframe_ranges: list[tuple[float, float]] = []
            for ri, reframe in enumerate(reframes, 1):
                if not isinstance(reframe, dict):
                    errors.append(f"{label}.reframes[{ri}] 必须是映射")
                    continue
                center = reframe.get("center")
                if not (isinstance(center, list) and len(center) == 2 and all(isinstance(v, (int, float)) for v in center)):
                    errors.append(f"{label}.reframes[{ri}].center 必须是 [x,y]")
                elif center[0] < 0 or center[0] > 1920 or center[1] < 0 or center[1] > 1080:
                    errors.append(f"{label}.reframes[{ri}].center 超出 1920×1080")
                scale = reframe.get("scale")
                if not isinstance(scale, (int, float)):
                    errors.append(f"{label}.reframes[{ri}].scale 必须是数字")
                elif not float(tokens["reframe"]["minimum_scale"]) <= float(scale) <= float(tokens["reframe"]["maximum_scale"]):
                    errors.append(
                        f"{label}.reframes[{ri}].scale 必须在 {tokens['reframe']['minimum_scale']} 到 "
                        f"{tokens['reframe']['maximum_scale']} 之间"
                    )
                start = reframe.get("start_seconds")
                duration = reframe.get("duration_seconds")
                if not isinstance(start, (int, float)) or start < 0:
                    errors.append(f"{label}.reframes[{ri}].start_seconds 必须是非负数")
                if not isinstance(duration, (int, float)) or duration <= 0:
                    errors.append(f"{label}.reframes[{ri}].duration_seconds 必须是正数")
                elif duration < float(tokens["reframe"]["minimum_duration_seconds"]):
                    errors.append(
                        f"{label}.reframes[{ri}].duration_seconds 不得小于 {tokens['reframe']['minimum_duration_seconds']} 秒"
                    )
                elif duration > float(tokens["reframe"]["maximum_duration_seconds"]):
                    errors.append(
                        f"{label}.reframes[{ri}].duration_seconds 不得超过 "
                        f"{tokens['reframe']['maximum_duration_seconds']} 秒"
                    )
                if (
                    isinstance(center, list)
                    and len(center) == 2
                    and all(isinstance(v, (int, float)) for v in center)
                    and isinstance(scale, (int, float))
                    and float(scale) > 0
                    and isinstance(context_rect, list)
                    and len(context_rect) == 4
                ):
                    canvas_w = int(tokens["canvas"]["width"])
                    canvas_h = int(tokens["canvas"]["height"])
                    crop_w = max(2, min(canvas_w, int(round((canvas_w / float(scale)) / 2.0)) * 2))
                    crop_h = max(2, min(canvas_h, int(round((canvas_h / float(scale)) / 2.0)) * 2))
                    crop_x = max(0, min(canvas_w - crop_w, int(round(float(center[0]) - crop_w / 2.0))))
                    crop_y = max(0, min(canvas_h - crop_h, int(round(float(center[1]) - crop_h / 2.0))))
                    cx, cy, cw, ch = (float(v) for v in context_rect)
                    if not (
                        cx >= crop_x
                        and cy >= crop_y
                        and cx + cw <= crop_x + crop_w
                        and cy + ch <= crop_y + crop_h
                    ):
                        errors.append(
                            f"{label}.reframes[{ri}] 会把必要上下文裁出画面；"
                            f"裁切区域为 [{crop_x},{crop_y},{crop_w},{crop_h}]，"
                            f"必须完整包含 reframe_context_rect={context_rect}"
                        )
                if isinstance(start, (int, float)) and isinstance(duration, (int, float)) and start >= 0 and duration > 0:
                    reframe_ranges.append((float(start), float(start + duration)))
            for first in range(len(reframe_ranges)):
                for second in range(first + 1, len(reframe_ranges)):
                    a_start, a_end = reframe_ranges[first]
                    b_start, b_end = reframe_ranges[second]
                    if a_start < b_end and b_start < a_end:
                        errors.append(
                            f"{label} 的再取景 {first + 1} 与再取景 {second + 1} 时间重叠；"
                            "同一轨道的全屏再取景不能交叠"
                        )
            for ai, (a_start, a_end) in enumerate(annotation_ranges, 1):
                for ri, (r_start, r_end) in enumerate(reframe_ranges, 1):
                    if a_start < r_end and r_start < a_end:
                        errors.append(
                            f"{label} 的重点框 {ai} 与再取景 {ri} 时间重叠；"
                            "请错开时间或拆成不同 segment，避免框线坐标基准不一致"
                        )
            cursor = seg.get("cursor")
            if cursor is not None:
                point: tuple[float, float] | None = None
                if (
                    isinstance(cursor, dict)
                    and all(k in cursor for k in ("x", "y"))
                    and isinstance(cursor.get("x"), (int, float))
                    and not isinstance(cursor.get("x"), bool)
                    and isinstance(cursor.get("y"), (int, float))
                    and not isinstance(cursor.get("y"), bool)
                ):
                    point = (float(cursor["x"]), float(cursor["y"]))
                elif isinstance(cursor, list) and len(cursor) == 2 and all(isinstance(v, (int, float)) for v in cursor):
                    point = (float(cursor[0]), float(cursor[1]))
                if point is None:
                    errors.append(f"{label}.cursor 必须是 [x,y] 或 {{x,y}}")
                elif not (0 <= point[0] <= 1920 and 0 <= point[1] <= 1080):
                    errors.append(f"{label}.cursor 超出 1920×1080")
                if reframes:
                    errors.append(f"{label}.cursor 与 reframes 不能同时设置；再取景后的光标位置会产生歧义")
            review_note = seg.get("review_note")
            if review_note is not None:
                if not isinstance(review_note, str) or not review_note.strip():
                    errors.append(f"{label}.review_note 必须是非空字符串或 null")
                elif len(review_note.strip()) > 80:
                    errors.append(f"{label}.review_note 不得超过 80 个字符；T3 审校轨只放短提示")
            hold = seg.get("hold_seconds", 0)
            if not isinstance(hold, (int, float)) or not 0 <= hold <= 30:
                errors.append(f"{label}.hold_seconds 必须在 0 到 30 秒")
            if "allow_variation" in seg and not isinstance(seg["allow_variation"], list):
                errors.append(f"{label}.allow_variation 必须是列表")
            elif "allow_variation" in seg and not all(isinstance(x, str) for x in seg["allow_variation"]):
                errors.append(f"{label}.allow_variation 必须是字符串列表")
            if "optional" in seg and not isinstance(seg["optional"], bool):
                errors.append(f"{label}.optional 必须是布尔值")

    segment_ids = {
        str(segment.get("id") or "")
        for segment in segments
        if str(segment.get("id") or "")
    }
    raw_titles = project.get("titles")
    if raw_titles is not None:
        if not isinstance(raw_titles, list) or not raw_titles:
            errors.append("titles 必须是非空列表；省略时沿用首个章节作为片头二级标题")
        else:
            used_title_segments: dict[str, int] = {}
            for ti, item in enumerate(raw_titles, 1):
                label = f"titles[{ti}]"
                if not isinstance(item, dict):
                    errors.append(f"{label} 必须是映射")
                    continue
                unknown = sorted(set(item) - {"level", "text", "segment_id"})
                if unknown:
                    errors.append(f"{label} 含未知字段：{', '.join(unknown)}")
                level = item.get("level")
                if (
                    isinstance(level, bool)
                    or not isinstance(level, int)
                    or level not in {1, 2, 3}
                ):
                    errors.append(f"{label}.level 必须是 1、2 或 3")
                    continue
                text = item.get("text")
                if not isinstance(text, str) or not text.strip():
                    errors.append(f"{label}.text 必须是非空字符串")
                    continue
                if "\n" in text or "\r" in text:
                    errors.append(f"{label}.text 必须是单行标题，不得换行")
                    continue
                text = text.strip()
                if level == 2:
                    chapter_pattern = (
                        rf"{tokens['delivery']['chapter_id_pattern'].strip('^$')}  \S.*"
                    )
                    if not re.fullmatch(chapter_pattern, text):
                        errors.append(
                            f"{label}.text 二级标题必须采用“<章>.<节>  标题”格式，"
                            "例如“3.1  发起调度”"
                        )
                kind = heading_kind(level)
                palette = tokens[kind]
                max_width = int(palette["max_width"]) - int(palette["padding_x"]) * 2
                try:
                    width = _measure_text_width(
                        text,
                        bold=False,
                        pixel_size=int(palette["pixel_size"]),
                    )
                    if width > max_width + 0.5:
                        errors.append(
                            f"{label}.text 实际字宽 {width:.1f}px 超过 {level} 级标题可用宽度 {max_width}px"
                        )
                except Exception as exc:
                    errors.append(f"{label} 无法校验标题字宽：{exc}")
                seg_id = item.get("segment_id")
                if not isinstance(seg_id, str) or not seg_id.strip():
                    errors.append(f"{label}.segment_id 必须是已存在的 segment id")
                elif seg_id.strip() not in segment_ids:
                    errors.append(f"{label}.segment_id 指向不存在的 segment：{seg_id!r}")
                else:
                    seg_id = seg_id.strip()
                    if seg_id in used_title_segments:
                        errors.append(
                            f"{label}.segment_id 与 titles[{used_title_segments[seg_id]}] 重复："
                            "同一段起点最多承载一个标题，避免 T2 片段重叠"
                        )
                    else:
                        used_title_segments[seg_id] = ti

    reframed_count = sum(
        1 for segment in segments if isinstance(segment.get("reframes"), list) and segment.get("reframes")
    )
    max_ratio = float(tokens["reframe"].get("max_project_segment_ratio", 0.25))
    if segments and reframed_count / len(segments) > max_ratio + 1e-9:
        errors.append(
            f"再取景覆盖 {reframed_count}/{len(segments)} 段，超过项目比例上限 {max_ratio:.0%}；"
            "拒绝批量全屏再取景，请改回原尺寸 V1 并优先使用重点框"
        )

    coverage = project.get("coverage", [])
    if not isinstance(coverage, list):
        errors.append("coverage 必须是列表")
        coverage = []
    elif not coverage:
        errors.append(
            "coverage 至少包含一项：把大纲要求映射到 topic、keyword 和关联 segment，"
            "不得用空覆盖矩阵跳过验真"
        )
    seg_by_id = {str(s.get("id")): s for s in segments}
    for ci, item in enumerate(coverage, 1):
        if not isinstance(item, dict):
            errors.append(f"coverage[{ci}] 必须是映射")
            continue
        topic = str(item.get("topic") or "").strip()
        keyword = str(item.get("keyword") or "").strip()
        ids = item.get("segments")
        if not topic or not keyword:
            errors.append(f"coverage[{ci}] 需要 topic 和 keyword")
            continue
        if not isinstance(ids, list) or not ids:
            errors.append(f"coverage[{ci}] 至少关联一个 segment")
            continue
        matched = False
        for sid in ids:
            seg = seg_by_id.get(str(sid))
            if seg is None:
                errors.append(f"coverage[{ci}] 引用了不存在的 segment：{sid}")
            elif keyword in str(seg.get("narration") or ""):
                matched = True
        if not matched:
            errors.append(f"coverage[{ci}] 的 keyword“{keyword}”未出现在关联台词中")

    raw = str(project)
    secret_patterns = [
        r"(?i)sk-[a-z0-9_-]{16,}",
        r"(?i)(?:password|passwd|密码|口令)\s*[:=：]\s*[^\s{}][^\s,，;；]{3,}",
        r"(?i)bearer\s+[a-z0-9._-]{20,}",
    ]
    for pattern in secret_patterns:
        if re.search(pattern, raw):
            errors.append("项目文件中检测到疑似明文凭据；请改为运行时环境变量引用，不要把密码写入项目书")
            break

    return errors


def require_valid(project: dict[str, Any], *, require_approved: bool = False) -> None:
    errors = validate_project(project, require_approved=require_approved)
    if errors:
        raise GateError("项目校验失败：\n- " + "\n- ".join(errors))


def init_project(target: str | Path, *, title: str | None = None) -> Path:
    root = Path(target).expanduser().resolve()
    project_file = root / PROJECT_FILE
    if project_file.exists():
        raise GateError(f"项目文件已存在，拒绝覆盖：{project_file}")
    root.mkdir(parents=True, exist_ok=True)
    template = (ASSETS / "project" / "project-template.yaml").read_text(encoding="utf-8")
    if title:
        template = template.replace('title: "请填写演示标题"', f'title: "{title.replace(chr(34), chr(39))}"')
    write_bytes_atomic(project_file, template.encode("utf-8"))
    state = root / STATE_DIR
    state.mkdir(exist_ok=True)
    write_json(state / "state.json", {"status": "draft", "active_release": None, "events": [], "updated_at": now_utc()})
    return project_file


def freeze_project(project_value: str | Path, approved_by: str) -> dict[str, Any]:
    with project_lock(project_value):
        project = load_project(project_value)
        require_valid(project, require_approved=True)
        if not approved_by.strip():
            raise GateError("--approved-by 不能为空")
        clean = {k: v for k, v in project.items() if not k.startswith("_")}
        root = project_path(project_value).parent
        releases = root / "releases"
        releases.mkdir(exist_ok=True)
        numbers = []
        for item in releases.iterdir():
            m = re.fullmatch(r"r(\d+)", item.name)
            if m and item.is_dir():
                numbers.append(int(m.group(1)))
        release_id = f"r{max(numbers, default=0) + 1:03d}"
        target = releases / release_id
        target.mkdir()
        project_hash = sha256_file(project_path(project_value))
        write_json(target / "project.snapshot.json", clean)
        contract = {
            "schema": 1,
            "release_id": release_id,
            "frozen_at": now_utc(),
            "approved_by": approved_by.strip(),
            "project_hash": project_hash,
            "project_snapshot": "project.snapshot.json",
            "style_hash": style_hash(),
            "dependency_hashes": release_dependency_hashes(project),
        }
        write_json(target / "contract.json", contract)
        state = load_state(project_value)
        state["active_release"] = release_id
        state["status"] = "frozen"
        save_state(project_value, state, f"freeze:{release_id}")
        return contract


def get_release(project_value: str | Path, release_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any], Path]:
    root = project_path(project_value).parent
    state = load_state(project_value)
    rid = release_id or state.get("active_release")
    if not rid:
        raise GateError("没有已冻结版本。请先完成审阅并执行 freeze")
    release_dir = root / "releases" / rid
    contract_path = release_dir / "contract.json"
    if not contract_path.is_file():
        raise GateError(f"找不到冻结版本：{rid}")
    contract = read_json(contract_path)
    snapshot = read_json(release_dir / contract["project_snapshot"])
    snapshot["_path"] = str(project_path(project_value))
    snapshot["_root"] = str(root)
    current_hash = sha256_file(project_path(project_value))
    if current_hash != contract["project_hash"]:
        raise GateError(
            "project.yaml 在冻结后发生了变化。请先重新审阅并 freeze 新版本；"
            "旧版本仍保留在 releases 中，不能被新改动悄悄污染。"
        )
    if style_hash() != contract["style_hash"]:
        raise GateError(
            "Skill 样式参数在冻结后发生变化。为保证版本可复现，请新建发布版本后再制作。"
        )
    for key, recorded in (contract.get("dependency_hashes") or {}).items():
        recorded_path = Path(recorded["path"])
        if not recorded_path.is_file():
            raise GateError(f"冻结版本依赖的文件已丢失：{key} -> {recorded_path}；请重新冻结新版本")
        if sha256_file(recorded_path) != recorded["sha256"]:
            raise GateError(
                f"冻结版本依赖的文件已变化：{key} -> {recorded_path}。"
                "请重新审阅并冻结新版本，不要用旧 take 混入新素材。"
            )
    return contract, snapshot, release_dir


def capture_fingerprint(project: dict[str, Any], segment: dict[str, Any]) -> str:
    env = project.get("environment", {})
    ref_hash = None
    if env.get("reference_image"):
        ref = Path(str(env["reference_image"]))
        if not ref.is_absolute():
            ref = Path(project["_root"]) / ref
        if ref.is_file():
            ref_hash = sha256_file(ref)
    params = segment.get("params", {}) or {}
    adapter_file_hash = None
    manual_source_hash = None
    if segment.get("adapter") == "project.script":
        script = _connector_script(project, params)
        if script and script.is_file():
            adapter_file_hash = sha256_file(script)
    if segment.get("adapter") == "file.manual" and params.get("video"):
        source = _project_file(project, params["video"])
        if source.is_file():
            manual_source_hash = sha256_file(source)
    payload = {
        "schema": 2,
        "environment": {
            "capture_route": env.get("capture_route"),
            "app_url": env.get("app_url"),
            "app_version": str(env.get("app_version")) if env.get("app_version") is not None else None,
            "app_ready_text": env.get("app_ready_text"),
            "forbidden_text": env.get("forbidden_text", []),
            "theme": env.get("theme"),
            "reference_hash": ref_hash,
        },
        "adapter": segment.get("adapter"),
        "adapter_file_hash": adapter_file_hash,
        "manual_source_hash": manual_source_hash,
        "params": params,
        "must_show": segment.get("must_show", []),
        "allow_variation": segment.get("allow_variation", []),
    }
    return stable_hash(payload)


def render_fingerprint(project: dict[str, Any], segment: dict[str, Any], voice_meta: dict[str, Any] | None) -> str:
    chapter = segment.get("_chapter") or {}
    if not chapter:
        for candidate in project.get("chapters", []):
            if any(s.get("id") == segment.get("id") for s in candidate.get("segments", [])):
                chapter = candidate
                break
    payload = {
        "style_hash": style_hash(),
        "chapter_id": chapter.get("id"),
        "chapter_title": chapter.get("title"),
        "titles": resolve_titles(project),
        "narration": segment.get("narration"),
        "annotations": segment.get("annotations", []),
        "reframes": segment.get("reframes", []),
        "cursor": segment.get("cursor"),
        "hold_seconds": segment.get("hold_seconds", 0),
        "voice": project.get("voice", {}),
        "actual_voice": {
            k: (voice_meta or {}).get(k)
            for k in ("name", "rate", "volume", "provider", "duration", "wav_sha256")
        },
    }
    return stable_hash(payload)


def command_status(project_value: str | Path) -> int:
    project = load_project(project_value)
    state = load_state(project_value)
    errors = validate_project(project)
    root = Path(project["_root"])
    release_id = state.get("active_release")

    render_summary = None
    render_dir_raw = state.get("render_dir")
    if render_dir_raw and (Path(render_dir_raw) / "render.json").is_file():
        try:
            render_meta = read_json(Path(render_dir_raw) / "render.json")
            output = Path(str(render_meta.get("output_mp4") or ""))
            render_summary = {
                "render_dir": str(render_dir_raw),
                "release_id": render_meta.get("release_id"),
                "output_mp4": str(output),
                "output_exists": output.is_file(),
                "output_bytes": output.stat().st_size if output.is_file() else 0,
                "total_seconds": render_meta.get("total_seconds"),
                "segment_videos": len(render_meta.get("segment_videos") or []),
            }
        except Exception as exc:
            render_summary = {"render_dir": str(render_dir_raw), "error": str(exc)}

    draft_summary = None
    draft_dir_raw = state.get("draft_dir")
    if draft_dir_raw and (Path(draft_dir_raw) / "demo_video_draft_manifest.json").is_file():
        try:
            manifest = read_json(Path(draft_dir_raw) / "demo_video_draft_manifest.json")
            draft_summary = {
                "draft_dir": str(draft_dir_raw),
                "release_id": manifest.get("release_id"),
                "draft_name": manifest.get("draft_name"),
                "materials_ok": manifest.get("all_materials_inside_and_exist"),
                "tracks": manifest.get("tracks"),
            }
        except Exception as exc:
            draft_summary = {"draft_dir": str(draft_dir_raw), "error": str(exc)}

    verify_summary = None
    verify_path_raw = state.get("last_verify")
    if verify_path_raw and Path(verify_path_raw).is_file():
        try:
            verify_meta = read_json(Path(verify_path_raw))
            verify_summary = {
                "report": str(verify_path_raw),
                "release_id": verify_meta.get("release_id"),
                "automated_pass": verify_meta.get("automated_pass"),
                "verified_at": verify_meta.get("verified_at"),
                "errors": verify_meta.get("errors", []),
            }
        except Exception as exc:
            verify_summary = {"report": str(verify_path_raw), "error": str(exc)}

    takes = []
    for chapter in project.get("chapters", []):
        for segment in chapter.get("segments", []):
            sid = str(segment.get("id"))
            pointer_path = root / STATE_DIR / "accepted" / sid / "current.json"
            accepted_take = None
            if pointer_path.is_file():
                try:
                    pointer = read_json(pointer_path)
                    take_path = Path(pointer["take_dir"]) / "take.json"
                    if take_path.is_file():
                        take = read_json(take_path)
                        accepted_take = {
                            "take_id": take.get("take_id"),
                            "status": take.get("status"),
                            "fingerprint_current": take.get("capture_fingerprint")
                            == capture_fingerprint(project, segment),
                        }
                except Exception as exc:
                    accepted_take = {"error": str(exc)}
            latest_take = None
            if release_id:
                runs = root / "runs" / str(release_id) / sid
                if runs.is_dir():
                    candidates = sorted(
                        (p for p in runs.iterdir() if p.is_dir() and (p / "take.json").is_file()),
                        key=lambda p: p.name,
                    )
                    if candidates:
                        try:
                            latest = read_json(candidates[-1] / "take.json")
                            latest_take = {
                                "take_id": latest.get("take_id"),
                                "status": latest.get("status"),
                                "category": latest.get("category"),
                                "error": latest.get("error"),
                            }
                        except Exception as exc:
                            latest_take = {"dir": str(candidates[-1]), "error": str(exc)}
            takes.append(
                {
                    "id": sid,
                    "accepted": accepted_take,
                    "latest_take": latest_take,
                }
            )

    print_json({
        "project": project["_path"],
        "title": project.get("title"),
        "status": state.get("status"),
        "active_release": state.get("active_release"),
        "validation_errors": errors,
        "render": render_summary,
        "draft": draft_summary,
        "verify": verify_summary,
        "accepted_dir": state.get("accepted_dir"),
        "takes": takes,
        "recent_events": state.get("events", [])[-8:],
    })
    return 0 if not errors else 2
