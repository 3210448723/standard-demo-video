from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .common import DVError, SKILL_ROOT


PS_SCRIPT = SKILL_ROOT / "scripts" / "tts_windows.ps1"


def _powershell() -> str:
    return "powershell.exe"


def list_voices() -> list[dict[str, str]]:
    result = subprocess.run(
        [
            _powershell(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(PS_SCRIPT),
            "-Mode",
            "list",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if result.returncode != 0:
        raise DVError(f"无法读取 Windows 语音：{result.stderr.strip() or result.stdout.strip()}")
    raw = result.stdout.strip()
    if not raw:
        return []
    data = json.loads(raw)
    return data if isinstance(data, list) else [data]


def synthesize_raw(text: str, output_wav: Path, *, voice_name: str, rate: int, volume: int) -> None:
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dv_tts_") as td:
        text_file = Path(td) / "text.txt"
        text_file.write_text(text, encoding="utf-8")
        result = subprocess.run(
            [
                _powershell(),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(PS_SCRIPT),
                "-Mode",
                "synthesize",
                "-InputTextFile",
                str(text_file),
                "-OutputFile",
                str(output_wav),
                "-VoiceName",
                voice_name,
                "-Rate",
                str(rate),
                "-Volume",
                str(volume),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    if result.returncode != 0 or not output_wav.is_file() or output_wav.stat().st_size < 100:
        raise DVError(f"Windows TTS 合成失败：{result.stderr.strip() or result.stdout.strip()}")


def select_voice(preferred_name: str | None, preferred_zh: list[str]) -> dict[str, Any]:
    voices = list_voices()
    if preferred_name:
        for voice in voices:
            if voice["name"].lower() == preferred_name.lower():
                return voice
        raise DVError(
            f"指定的 Windows 语音未安装：{preferred_name}。"
            "请运行 `dv preflight <project>` 查看本机语音及安装指引。"
        )
    by_name = {v["name"]: v for v in voices}
    for name in preferred_zh:
        if name in by_name:
            return by_name[name]
    for voice in voices:
        if str(voice.get("culture", "")).lower().startswith("zh-cn"):
            return voice
    raise DVError(
        "本机没有可用中文 Windows TTS 语音。"
        "请打开 Windows 设置 → 时间和语言 → 语音，添加中文（简体）语音包后重试。"
    )
