from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .common import ASSETS, GateError, load_tokens, now_utc, print_json, write_json
from .environment import find_obs


PROFILE_NAME = "Team_Demo_1080p30"
SCENE_NAME = "Team_Demo_1080p30"
SCENE_DISPLAY_NAME = "演示画面"


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPositionX", wintypes.LONG),
        ("dmPositionY", wintypes.LONG),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", wintypes.SHORT),
        ("dmDuplex", wintypes.SHORT),
        ("dmYResolution", wintypes.SHORT),
        ("dmTTOption", wintypes.SHORT),
        ("dmCollate", wintypes.SHORT),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


def enumerate_monitors() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    monitors: list[dict[str, Any]] = []
    index = 0
    while True:
        device = DISPLAY_DEVICEW()
        device.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        index += 1
        if not (device.StateFlags & 0x1):  # attached
            continue
        mode = DEVMODEW()
        mode.dmSize = ctypes.sizeof(DEVMODEW)
        if not user32.EnumDisplaySettingsW(device.DeviceName, -1, ctypes.byref(mode)):
            continue
        monitor_device = DISPLAY_DEVICEW()
        monitor_device.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        # EDD_GET_DEVICE_INTERFACE_NAME makes DeviceID match OBS monitor_capture IDs.
        if user32.EnumDisplayDevicesW(device.DeviceName, 0, ctypes.byref(monitor_device), 1):
            human_name = monitor_device.DeviceString.strip() or device.DeviceString.strip()
            monitor_id = monitor_device.DeviceID.strip()
        else:
            human_name = device.DeviceString.strip()
            monitor_id = device.DeviceID.strip()
        monitors.append({
            "index": len(monitors),
            "name": human_name,
            "device_name": device.DeviceName.strip(),
            "monitor_id": monitor_id,
            "primary": bool(device.StateFlags & 0x4),
            "width": int(mode.dmPelsWidth),
            "height": int(mode.dmPelsHeight),
            "position_x": int(mode.dmPositionX),
            "position_y": int(mode.dmPositionY),
        })
    return monitors


def _fit_transform(width: int, height: int) -> tuple[float, float, float]:
    scale = min(1920.0 / width, 1080.0 / height)
    pos_x = (1920.0 - width * scale) / 2.0
    pos_y = (1080.0 - height * scale) / 2.0
    return scale, pos_x, pos_y


def render_obs_files(output_dir: Path, *, monitor: dict[str, Any], output_recording_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_recording_dir.mkdir(parents=True, exist_ok=True)
    profile_src = ASSETS / "obs" / "profile"
    target_profile = output_dir / "profile"
    target_scene = output_dir / "scene.json"
    target_profile.mkdir(parents=True, exist_ok=True)
    basic = (profile_src / "basic.ini").read_text(encoding="utf-8")
    basic = basic.replace("{{OUTPUT_DIR}}", str(output_recording_dir).replace("\\", "\\\\"))
    (target_profile / "basic.ini").write_text(basic, encoding="utf-8")
    shutil.copy2(profile_src / "recordEncoder.json", target_profile / "recordEncoder.json")

    scene_text = (ASSETS / "obs" / "scene_template.json").read_text(encoding="utf-8")
    scale, pos_x, pos_y = _fit_transform(int(monitor["width"]), int(monitor["height"]))
    replacements = {
        "{{MONITOR_ID}}": json.dumps(monitor["monitor_id"], ensure_ascii=False)[1:-1],
        "{{SCALE_X}}": f"{scale:.8f}",
        "{{SCALE_Y}}": f"{scale:.8f}",
        "{{POS_X}}": f"{pos_x:.4f}",
        "{{POS_Y}}": f"{pos_y:.4f}",
    }
    for key, value in replacements.items():
        scene_text = scene_text.replace(key, value)
    scene = json.loads(scene_text)
    target_scene.write_text(json.dumps(scene, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "profile_dir": str(target_profile),
        "scene_file": str(target_scene),
        "monitor": monitor,
        "transform": {"scale": scale, "x": pos_x, "y": pos_y},
        "canvas": {"width": 1920, "height": 1080, "fps": 30},
        "audio_sources": [],
        "recordings": str(output_recording_dir),
        "launch_args": [
            "--profile",
            PROFILE_NAME,
            "--collection",
            SCENE_NAME,
            "--scene",
            SCENE_DISPLAY_NAME,
        ],
    }


def setup_obs(
    output_dir: str | Path,
    *,
    monitor_index: int | None = None,
    recording_dir: str | Path | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    monitors = enumerate_monitors()
    if not monitors:
        raise GateError("未检测到活动显示器；无法生成 OBS 画面变换。")
    if monitor_index is None:
        selected = next((m for m in monitors if m["primary"]), monitors[0])
    else:
        if not 0 <= monitor_index < len(monitors):
            raise GateError(f"显示器序号超界。可用序号：0..{len(monitors)-1}")
        selected = monitors[monitor_index]
    out = Path(output_dir).expanduser().resolve()
    rec = Path(recording_dir).expanduser().resolve() if recording_dir else out / "recordings"
    report = render_obs_files(out, monitor=selected, output_recording_dir=rec)
    report["generated_at"] = now_utc()
    write_json(out / "obs_setup.json", report)

    if apply:
        obs = find_obs()
        if not obs:
            raise GateError("未找到 OBS Studio，无法应用配置。请先安装 OBS。")
        running = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "(Get-Process obs64 -ErrorAction SilentlyContinue).Count"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if running.stdout.strip() not in {"", "0"}:
            raise GateError("OBS 正在运行。请先保存工作并关闭 OBS，再执行应用配置；不会强制结束进程。")
        appdata = Path(os.environ["APPDATA"])
        profiles_root = appdata / "obs-studio" / "basic" / "profiles"
        scenes_root = appdata / "obs-studio" / "basic" / "scenes"
        target_profile = profiles_root / PROFILE_NAME
        profile_backup = None
        if target_profile.exists():
            profile_backup = target_profile.with_name(
                f"{PROFILE_NAME}.backup-{now_utc().replace(':', '-')}"
            )
            suffix = 1
            while profile_backup.exists():
                profile_backup = target_profile.with_name(
                    f"{PROFILE_NAME}.backup-{now_utc().replace(':', '-')}-{suffix}"
                )
                suffix += 1
            shutil.copytree(target_profile, profile_backup)
        target_profile.mkdir(parents=True, exist_ok=True)
        for filename in ("basic.ini", "recordEncoder.json"):
            shutil.copy2(out / "profile" / filename, target_profile / filename)
        scenes_root.mkdir(parents=True, exist_ok=True)
        target_scene = scenes_root / f"{SCENE_NAME}.json"
        scene_backup = None
        if target_scene.exists():
            scene_backup = target_scene.with_name(
                f"{SCENE_NAME}.backup-{now_utc().replace(':', '-')}.json"
            )
            suffix = 1
            while scene_backup.exists():
                scene_backup = target_scene.with_name(
                    f"{SCENE_NAME}.backup-{now_utc().replace(':', '-')}-{suffix}.json"
                )
                suffix += 1
            shutil.copy2(target_scene, scene_backup)
        shutil.copy2(out / "scene.json", target_scene)
        report["applied"] = {
            "profile": str(target_profile),
            "profile_backup": str(profile_backup) if profile_backup else None,
            "scene": str(target_scene),
            "scene_backup": str(scene_backup) if scene_backup else None,
        }
        write_json(out / "obs_setup.json", report)
    return report
