from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .common import (
    ASSETS,
    DVError,
    EnvironmentDriftError,
    GateError,
    SKILL_ROOT,
    load_master_style,
    now_utc,
    resolve_master_font,
    stable_hash,
)
from .config import describe_config, get_value
from .tts_windows import list_voices, select_voice


def _version_from_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    escaped = str(path).replace("'", "''")
    script = (
        f"(Get-Item -LiteralPath '{escaped}').VersionInfo.ProductVersion"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        value = result.stdout.strip()
        return value or None
    except Exception:
        return None


def find_chrome() -> Path | None:
    candidates: list[Path] = []
    configured = get_value("DV_CHROME")
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.extend(
        [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
    )
    for path in candidates:
        if str(path) and path.is_file():
            return path
    which = shutil.which("chrome") or shutil.which("msedge")
    return Path(which) if which else None


def find_obs() -> Path | None:
    candidates: list[Path] = []
    configured = get_value("DV_OBS")
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.extend(
        [
            Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
            Path(r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"),
        ]
    )
    for path in candidates:
        if str(path) and path.is_file():
            return path
    which = shutil.which("obs64")
    return Path(which) if which else None


def find_jianying() -> Path | None:
    candidates: list[Path] = []
    configured = get_value("DV_JIANYING")
    if configured:
        candidates.append(Path(configured).expanduser())
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "JianyingPro/Apps/JianyingPro.exe",
                Path(local) / "JianyingPro/Apps/JianyingPro/JianyingPro.exe",
            ]
        )
    for base in (
        Path(r"C:\Program Files\JianyingPro"),
        Path(r"C:\Program Files (x86)\JianyingPro"),
    ):
        candidates.append(base / "JianyingPro.exe")
    for path in candidates:
        if path.is_file():
            return path
    app_roots = []
    if local:
        apps = Path(local) / "JianyingPro/Apps"
        if apps.is_dir():
            app_roots = sorted(apps.glob("*/JianyingPro.exe"))
    return app_roots[-1] if app_roots else None


def find_ffmpeg() -> Path | None:
    configured = get_value("DV_FFMPEG")
    if configured and Path(configured).expanduser().is_file():
        return Path(configured).expanduser()
    try:
        import imageio_ffmpeg

        exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if exe.is_file():
            return exe
    except Exception:
        pass
    bundled = ASSETS / "tools" / "ffmpeg.exe"
    if bundled.is_file():
        return bundled
    which = shutil.which("ffmpeg")
    return Path(which) if which else None


def detect_dependencies() -> dict[str, bool]:
    result: dict[str, bool] = {}
    for name in ("PIL", "yaml", "playwright", "imageio_ffmpeg"):
        try:
            __import__(name)
            result[name] = True
        except Exception:
            result[name] = False
    result["pyJianYingDraft-vendored"] = (
        SKILL_ROOT / "scripts" / "vendor" / "pyJianYingDraft"
    ).is_dir()
    return result


def probe_app_url(
    project: dict[str, Any],
    *,
    chrome: Path | None,
) -> dict[str, Any]:
    """Probe the approved entry page with strict TLS, or an explicit origin SPKI pin."""
    env = project.get("environment", {}) or {}
    route = env.get("capture_route", "browser")
    url = str(env.get("app_url") or "").strip()
    auth_expected = bool(env.get("auth_expected"))
    if route not in {"browser", "auto"} or not url or not chrome:
        return {"checked": False, "ok": True, "reason": "当前项目不需要或无法执行页面探测"}
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {"checked": False, "ok": False, "error": f"Playwright 未安装：{exc}"}

    from .media import compare_theme, theme_signature

    reference_sig = None
    if env.get("reference_image"):
        ref = Path(str(env["reference_image"]))
        if not ref.is_absolute():
            ref = Path(project["_root"]) / ref
        if ref.is_file():
            reference_sig = theme_signature(ref)

    from .tls_pin import browser_launch_args, ensure_pinned_origin, pinned_origin

    pin_configured = pinned_origin(project) is not None
    launch_args = [
        "--no-first-run",
        "--disable-default-apps",
        "--disable-features=Translate,MediaRouter",
        "--force-device-scale-factor=1",
    ]
    probe: dict[str, Any] = {
        "checked": True,
        "ok": False,
        "url": url,
        "final_url": None,
        "status": None,
        "title": None,
        "content_type": None,
        "body_length": 0,
        "body_sha256": None,
        "ready_text_seen": None,
        "forbidden_text_hits": [],
        "auth_expected": auth_expected,
        "auth_deferred": False,
        "theme": {"reference": reference_sig, "captured": None, "consistent": None, "reasons": []},
        "tls": {"mode": "spki_pin" if pin_configured else "strict", "ok": None},
        "error": None,
    }
    try:
        if pin_configured:
            launch_args.extend(browser_launch_args(project))
            probe["tls"]["ok"] = True
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=launch_args,
            )
            context = browser.new_context(
                viewport={"width": 1920, "height": 1080},
                device_scale_factor=1,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                ignore_https_errors=False,
            )
            page = context.new_page()
            page.set_default_timeout(15000)
            try:
                response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
                ensure_pinned_origin(project, page.url)
                try:
                    page.wait_for_function(
                        "() => ((document.body && document.body.innerText) || '').trim().length > 0",
                        timeout=6000,
                    )
                except PlaywrightError:
                    # 空白页仍由下方 body_length 门控判为失败。
                    pass
                body = page.locator("body").inner_text(timeout=15000)
                probe.update(
                    {
                        "final_url": page.url,
                        "status": response.status if response is not None else 0,
                        "title": page.title(),
                        "content_type": response.headers.get("content-type") if response is not None else None,
                        "body_length": len(body.strip()),
                        "body_sha256": stable_hash(" ".join(body.split()))[:24],
                    }
                )
                body_compact = "".join(body.split())
                hits = [
                    term
                    for term in env.get("forbidden_text", [])
                    if term and "".join(term.split()) in body_compact
                ]
                probe["forbidden_text_hits"] = hits
                ready = env.get("app_ready_text")
                probe["ready_text_seen"] = (
                    ("".join(ready.split()) in body_compact) if ready else None
                )
                if reference_sig is not None and not auth_expected:
                    with tempfile.TemporaryDirectory(prefix="dv_preflight_") as td:
                        shot = Path(td) / "page.png"
                        page.screenshot(path=str(shot), full_page=False, animations="disabled")
                        captured_sig = theme_signature(shot)
                    compared = compare_theme(reference_sig, captured_sig, env.get("theme"))
                    probe["theme"] = {
                        "reference": reference_sig,
                        "captured": captured_sig,
                        "consistent": compared["ok"],
                        "reasons": compared["reasons"],
                    }
                status = probe["status"]
                auth_status = auth_expected and status in {401, 403}
                if status and status >= 400 and not auth_status:
                    probe["error"] = f"HTTP {status}"
                elif not probe["body_length"] and not auth_status:
                    probe["error"] = "页面主体为空"
                elif auth_expected:
                    # 未登录的预检上下文无法核对登录后的主体；这里仍强制可达性、状态码和证书。
                    probe["auth_deferred"] = True
                    probe["ok"] = True
                else:
                    if hits:
                        probe["error"] = "出现禁止文字：" + "、".join(hits)
                    elif ready and probe["ready_text_seen"] is False:
                        probe["error"] = (
                            f"页面主体未出现批准的 app_ready_text：“{ready}”。"
                            "请检查登录态、入口路由和被测版本。"
                        )
                    elif probe["theme"]["consistent"] is False:
                        probe["error"] = "页面主题与批准参考不一致：" + "；".join(probe["theme"]["reasons"])
                    else:
                        probe["ok"] = True
            finally:
                context.close()
                browser.close()
    except EnvironmentDriftError as exc:
        probe["tls"]["ok"] = False
        probe["error"] = str(exc)
    except GateError as exc:
        probe["tls"]["ok"] = False
        probe["error"] = str(exc)
    except PlaywrightError as exc:
        probe["error"] = str(exc)
    except Exception as exc:
        probe["error"] = f"{type(exc).__name__}: {exc}"
    return probe


def detect_environment(project: dict[str, Any]) -> dict[str, Any]:
    from .project import validate_project

    chrome = find_chrome()
    obs = find_obs()
    jianying = find_jianying()
    ffmpeg = find_ffmpeg()
    deps = detect_dependencies()
    token_path = ASSETS / "styles" / "tokens.json"
    tokens = json.loads(token_path.read_text(encoding="utf-8"))
    master = load_master_style()
    master_font = resolve_master_font()
    fonts = ASSETS / "fonts"
    bundled = tokens["font"].get("bundled_reference_only", {})
    font_regular = fonts / str(bundled.get("regular") or "")
    font_bold = fonts / str(bundled.get("bold") or "")

    voices: list[dict[str, str]] = []
    voice_error = None
    selected_voice = None
    try:
        voices = list_voices()
        voice_cfg = project.get("voice", {})
        selected_voice = select_voice(
            voice_cfg.get("voice_name"),
            tokens["audio"]["preferred_zh_cn_voices"],
        )
    except Exception as exc:
        voice_error = str(exc)

    route = project.get("environment", {}).get("capture_route", "browser")
    adapters = {
        str(s.get("adapter")) for c in project.get("chapters", []) for s in c.get("segments", [])
    }
    needs_browser = route in {"browser", "auto"} or bool(adapters & {"fixture.render", "browser.steps"})
    project_errors = validate_project(project)
    app_probe = probe_app_url(project, chrome=chrome) if needs_browser else {
        "checked": False,
        "ok": True,
        "reason": "非浏览器路线",
    }

    missing: list[dict[str, str]] = []
    if project_errors:
        missing.append({
            "item": "项目书校验",
            "why": "项目书存在未完成或相互冲突的字段：" + "；".join(project_errors[:6]),
            "fix": "按 references/project-authoring.md 修正 project.yaml，并先运行 `dv validate <项目>`。",
        })
    if platform.system() != "Windows":
        missing.append({
            "item": "Windows 10/11 x64",
            "why": "Windows TTS、OBS 和剪映适配只在此平台验证",
            "fix": "请切换到 Windows 10/11 x64 机器运行，或手工制作并通过导入接口进入后续流程。",
        })
    if sys.version_info < (3, 11):
        missing.append({
            "item": "Python 3.11+",
            "why": f"当前为 {sys.version.split()[0]}",
            "fix": "安装 Python 3.11 或 3.12，并重新运行 scripts/bootstrap.ps1。",
        })
    bad_deps = [name for name, ok in deps.items() if not ok]
    if bad_deps:
        missing.append({
            "item": "Skill Python 依赖：" + ", ".join(bad_deps),
            "why": "默认录制和渲染程序无法启动",
            "fix": "在 PowerShell 运行 <Skill目录>\\scripts\\bootstrap.ps1，完成后重新检查。",
        })
    if not ffmpeg:
        missing.append({
            "item": "FFmpeg",
            "why": "用于归一化、合成、验证和生成视频",
            "fix": "在 Skill 根目录运行 scripts/bootstrap.ps1，让 imageio-ffmpeg 自动提供 FFmpeg；也可在 .env 设置 DV_FFMPEG 指向本机 ffmpeg.exe。",
        })
    if master_font is None or master_font.name not in {
        master["font"]["resource"],
        master["font"]["fallback_resource"],
    }:
        missing.append({
            "item": "母版所用系统中文字体",
            "why": "母版和原生剪映预设使用系统字体（剪映 zh-hans.ttf 或微软雅黑），不能静默替换为 Noto",
            "fix": "安装剪映专业版或 Windows 中文字体（微软雅黑）；不要用 Noto 覆盖母版字体。",
        })
    if voice_error:
        missing.append({
            "item": "中文 Windows TTS 语音",
            "why": voice_error,
            "fix": (
                "打开 Windows 设置 → 时间和语言 → 语音 → 添加语音，安装“中文（简体）”；"
                "或者运行 `dv preflight <项目> --list-voices` 查看已安装音色。"
            ),
        })
    if needs_browser and not chrome:
        missing.append({
            "item": "Google Chrome 或 Microsoft Edge",
            "why": "后台浏览器录制需要本机 Chromium 内核浏览器",
            "fix": "安装 Chrome：https://www.google.com/chrome/ ，或在 .env 设置 DV_CHROME 指向 chrome.exe。",
        })
    if app_probe.get("checked") and not app_probe.get("ok"):
        error = str(app_probe.get("error") or "页面探测失败")
        fix = "检查主机、端口、网络与 DNS、HTTPS 证书和页面主体是否属于批准版本；不要通过忽略证书强行继续。"
        if "ERR_CERT" in error or "certificate" in error.lower():
            fix = "目标站点的 HTTPS 证书未被系统信任。请修复证书/信任链或改用正确的受信任地址，不要绕过证书校验。"
        elif "HTTP 401" in error or "HTTP 403" in error:
            fix = "入口页面要求先登录。请确认入口 URL 能打开登录页，或在可公开访问的入口上配置 app_ready_text；不要在 preflight 中写入凭据。"
        missing.append({
            "item": "目标页面预检",
            "why": error,
            "fix": fix,
        })
    if route == "obs":
        if not obs:
            missing.append({
                "item": "OBS Studio",
                "why": "项目选择 OBS 人工录制路线",
                "fix": "从 https://obsproject.com/download 安装 OBS Studio，或在 .env 设置 DV_OBS 指向 obs64.exe。",
            })
    if not jianying:
        missing.append({
            "item": "剪映专业版",
            "why": "需要生成并验证可继续编辑的本地草稿",
            "fix": "从剪映官网安装 Windows 专业版；安装后运行 `dv preflight <项目>` 重新定位，或在 .env 设置 DV_JIANYING。",
        })
    local_env = os.environ.get("LOCALAPPDATA")
    local_base = Path(local_env) if local_env else None
    preset_dir = local_base / "JianyingPro/User Data/Presets/Text_V2" if local_base else None
    preset_installed = False
    if preset_dir:
        names = (
            "T1_主字幕.textpreset",
            "H1_一级标题.textpreset",
            "T2_章节标题.textpreset",
            "H3_三级标题.textpreset",
            "T3_审校备注.textpreset",
        )
        if all((preset_dir / name).is_file() for name in names):
            try:
                preset_installed = all(
                    json.loads((preset_dir / name).read_text(encoding="utf-8"))["style"]["font_name"]
                    == master["font"]["family"]
                    for name in names
                )
            except Exception:
                preset_installed = False

    warnings: list[dict[str, str]] = []
    if app_probe.get("checked") and app_probe.get("auth_deferred"):
        warnings.append({
            "item": "目标页面登录后复核",
            "why": "项目声明 auth_expected=true，预检只确认入口可达与证书有效；未登录上下文无法核对登录后的主体和主题。",
            "fix": "按批准步骤在隔离或持久会话中完成登录；录制 take 会强制核对 app_ready_text、forbidden_text、主题和 must_show。",
        })
    if not preset_installed:
        warnings.append({
            "item": "Skill 同名文本预设",
            "why": "不影响草稿生成；母版样式已内置于草稿，且不会自动覆盖用户的原生预设。",
            "fix": "原生预设与母版草稿均只读；`dv presets --install` 已禁用，草稿直接写入锁定母版样式。",
        })

    from .draft import default_draft_root

    draft_root_path = default_draft_root()
    draft_root_configured = bool(get_value("DV_JIANYING_DRAFTS"))

    return {
        "checked_at": now_utc(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "skill_root": str(SKILL_ROOT),
        "config": describe_config(),
        "dependencies": deps,
        "ffmpeg": {"path": str(ffmpeg) if ffmpeg else None},
        "chrome": {
            "path": str(chrome) if chrome else None,
            "version": _version_from_file(chrome) if chrome else None,
        },
        "obs": {
            "path": str(obs) if obs else None,
            "version": _version_from_file(obs) if obs else None,
        },
        "jianying": {
            "path": str(jianying) if jianying else None,
            "version": _version_from_file(jianying) if jianying else None,
            "draft_root": (
                str(draft_root_path)
                if draft_root_configured or draft_root_path.is_dir()
                else None
            ),
        },
        "fonts": {
            "regular": str(font_regular),
            "bold": str(font_bold),
            "bundled_reference_only_ok": font_regular.is_file() and font_bold.is_file(),
            "master_font": str(master_font) if master_font else None,
            "master_font_family": master["font"]["family"],
            "master_font_ok": master_font is not None
            and master_font.name in {
                master["font"]["resource"],
                master["font"]["fallback_resource"],
            },
        },
        "jianying_presets_installed": preset_installed,
        "warnings": warnings,
        "voices": voices,
        "selected_voice": selected_voice,
        "route": route,
        "required": {
            "browser": needs_browser,
            "obs": route == "obs",
            "jianying": True,
        },
        "project_errors": project_errors,
        "app_probe": app_probe,
        "missing": missing,
        "ready": not missing,
    }


def format_preflight(report: dict[str, Any]) -> str:
    config = report.get("config") or {}
    if config.get("exists"):
        config_line = (
            f"本地配置：{config.get('env_file')}（从 .env 加载 {len(config.get('loaded_keys') or [])} 项，值不写入报告）"
        )
    else:
        config_line = "本地配置：未找到 .env（使用自动探测；可复制 .env.example 为 .env）"
    lines = [
        f"环境检查：{'通过' if report['ready'] else '未通过'}",
        f"Windows / Python：{report['platform']} / {report['python']}",
        config_line,
        f"FFmpeg：{report['ffmpeg']['path'] or '未找到'}",
        f"Chrome/Edge：{report['chrome']['path'] or '未找到'}"
        + (f" ({report['chrome']['version']})" if report["chrome"]["version"] else ""),
        f"OBS：{report['obs']['path'] or '未找到'}"
        + (f" ({report['obs']['version']})" if report["obs"]["version"] else ""),
        f"剪映：{report['jianying']['path'] or '未找到'}"
        + (f" ({report['jianying']['version']})" if report["jianying"]["version"] else ""),
        f"Windows TTS：{(report['selected_voice'] or {}).get('name', '未选定')}",
        f"已检测到 {len(report['voices'])} 个 Windows 语音",
        f"Skill 同名剪映预设：{'存在' if report['jianying_presets_installed'] else '未安装（不影响草稿；原生预设只读，不覆盖）'}",
    ]
    probe = report.get("app_probe") or {}
    if probe.get("checked"):
        if probe.get("ok"):
            theme = probe.get("theme") or {}
            theme_note = ""
            if theme.get("consistent") is not None:
                theme_note = f"，主题一致={theme.get('consistent')}"
            lines.append(
                f"目标页面预检：通过（HTTP {probe.get('status')}，正文 {probe.get('body_length')} 字{theme_note}）"
            )
        else:
            lines.append(f"目标页面预检：失败（{probe.get('error')}）")
    if report["missing"]:
        lines.append("")
        lines.append("缺少的环境与配置方法：")
        for i, item in enumerate(report["missing"], 1):
            lines.append(f"{i}. {item['item']}")
            lines.append(f"   原因：{item['why']}")
            lines.append(f"   配置：{item['fix']}")
    if report.get("warnings"):
        lines.append("")
        lines.append("非阻断提示：")
        for i, item in enumerate(report["warnings"], 1):
            lines.append(f"{i}. {item['item']}")
            lines.append(f"   原因：{item['why']}")
            lines.append(f"   配置：{item['fix']}")
    return "\n".join(lines)
