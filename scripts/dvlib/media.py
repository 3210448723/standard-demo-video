from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import wave
from array import array
from pathlib import Path
from typing import Any

from PIL import Image

from .common import DVError
from .environment import find_ffmpeg


def ffmpeg_exe() -> str:
    path = find_ffmpeg()
    if not path:
        raise DVError(
            "找不到 FFmpeg。请先运行 scripts/bootstrap.ps1，或设置 DV_FFMPEG 指向 ffmpeg.exe。"
        )
    return str(path)


def run_ffmpeg(args: list[str], *, timeout: int = 600, check: bool = True) -> subprocess.CompletedProcess[str]:
    command = [ffmpeg_exe(), "-hide_banner", "-nostdin", *args]
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creation,
    )
    if check and result.returncode != 0:
        tail = (result.stderr or result.stdout)[-2500:]
        raise DVError(f"FFmpeg 执行失败：\n{tail}")
    return result


def normalize_wav(source: Path, target: Path, *, sample_rate: int = 48000, channels: int = 2) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg([
        "-y",
        "-i",
        str(source),
        "-ar",
        str(sample_rate),
        "-ac",
        str(channels),
        "-c:a",
        "pcm_s16le",
        str(target),
    ])


def wav_info(path: Path) -> dict[str, int | float]:
    with wave.open(str(path), "rb") as handle:
        frames = handle.getnframes()
        rate = handle.getframerate()
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        duration = frames / rate if rate else 0.0
    return {
        "frames": frames,
        "sample_rate": rate,
        "channels": channels,
        "sample_width": width,
        "duration": duration,
    }


def wav_dynamics(path: Path) -> dict[str, float | bool | None]:
    """Measure peak/RMS without external tools; catches a silent per-segment take."""
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        frames = handle.getnframes()
        raw = handle.readframes(frames)
    if frames <= 0 or channels <= 0:
        return {"samples": 0, "peak_db": None, "rms_db": None, "silent": True}
    if width == 2:
        values = array("h")
        values.frombytes(raw)
        if sys.byteorder != "little":
            values.byteswap()
        peak = max((abs(v) for v in values), default=0) / 32768.0
        if values:
            rms = math.sqrt(sum(v * v for v in values) / len(values)) / 32768.0
        else:
            rms = 0.0
    elif width == 1:
        peak = max(((v - 128) / 128.0 for v in raw), default=0.0)
        rms = math.sqrt(sum(((v - 128) / 128.0) ** 2 for v in raw) / len(raw))
    else:
        return {"samples": frames, "peak_db": None, "rms_db": None, "silent": None}
    peak_db = 20.0 * math.log10(max(peak, 1e-9))
    rms_db = 20.0 * math.log10(max(rms, 1e-9))
    return {
        "samples": frames,
        "peak_db": round(peak_db, 2),
        "rms_db": round(rms_db, 2),
        "silent": peak_db < -45.0 or rms_db < -55.0,
    }


def pad_wav_exact(
    source: Path,
    target: Path,
    *,
    lead_seconds: float,
    total_seconds: float,
    sample_rate: int = 48000,
    channels: int = 2,
    sample_width: int = 2,
) -> None:
    with wave.open(str(source), "rb") as src:
        if (src.getframerate(), src.getnchannels(), src.getsampwidth()) != (
            sample_rate,
            channels,
            sample_width,
        ):
            raise DVError(f"配音 WAV 参数不符合标准：{source}")
        data = src.readframes(src.getnframes())
    bytes_per_frame = channels * sample_width
    total_frames = round(total_seconds * sample_rate)
    lead_frames = round(lead_seconds * sample_rate)
    src_frames = len(data) // bytes_per_frame
    if lead_frames + src_frames > total_frames:
        # This should have been prevented by timeline duration calculation.
        raise DVError(
            f"语音超出片段长度：source={source.name} lead={lead_frames} source_frames={src_frames} total={total_frames}"
        )
    padded = b"\x00" * (lead_frames * bytes_per_frame) + data
    padded += b"\x00" * ((total_frames * bytes_per_frame) - len(padded))
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(sample_width)
        out.setframerate(sample_rate)
        out.writeframes(padded)


def concat_wavs(sources: list[Path], target: Path) -> None:
    if not sources:
        raise DVError("没有可拼接的 WAV")
    params = None
    chunks: list[bytes] = []
    for source in sources:
        with wave.open(str(source), "rb") as handle:
            current = (
                handle.getnchannels(),
                handle.getsampwidth(),
                handle.getframerate(),
            )
            if params is None:
                params = current
            elif current != params:
                raise DVError(f"WAV 参数不一致：{source}")
            chunks.append(handle.readframes(handle.getnframes()))
    assert params is not None
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(params[0])
        out.setsampwidth(params[1])
        out.setframerate(params[2])
        for chunk in chunks:
            out.writeframes(chunk)


def decode_check(path: Path, *, timeout: int = 600) -> None:
    run_ffmpeg(["-v", "error", "-i", str(path), "-f", "null", "-"], timeout=timeout)


def media_summary(path: Path) -> dict[str, Any]:
    result = run_ffmpeg(["-i", str(path)], check=False)
    text = result.stderr or result.stdout
    video_line = next((line for line in text.splitlines() if "Video:" in line), "")
    audio_line = next((line for line in text.splitlines() if "Audio:" in line), "")
    stream_lines = [line for line in text.splitlines() if "Stream #" in line]
    video_streams = sum(1 for line in stream_lines if "Video:" in line)
    audio_streams = sum(1 for line in stream_lines if "Audio:" in line)
    subtitle_streams = sum(1 for line in stream_lines if "Subtitle:" in line)
    other_streams = max(0, len(stream_lines) - video_streams - audio_streams - subtitle_streams)
    video_codec_match = re.search(r"Video:\s*([^,\s]+)", video_line)
    size_match = re.search(r"(\d{2,5})x(\d{2,5})", video_line)
    fps_match = re.search(r"([\d.]+)\s*fps", video_line)
    pix_match = re.search(
        r"\b(nv\d+|yuv[a-z0-9]+|gbr[a-z0-9]+|rgb[a-z0-9]+|gray[a-z0-9]*)\b",
        video_line,
        re.I,
    )
    # FFmpeg prints color tags after the pixel format, e.g.
    # "yuv420p(tv, bt709, progressive)". Do not parse an earlier codec
    # parenthetical such as "(High)" instead.
    color_paren = re.search(
        r"(?:nv\d+|yuv\w+|gbr\w+|rgb\w+|gray\w*)\(([^)]*)\)",
        video_line,
        re.I,
    )
    color_tags = (
        [part.strip() for part in color_paren.group(1).split(",")]
        if color_paren
        else []
    )
    color_range = next((x for x in color_tags if x in {"tv", "pc"}), None)
    color_space = next(
        (x for x in color_tags if re.fullmatch(r"bt\d+(?:nc|m)?", x)),
        None,
    )
    audio_codec_match = re.search(r"Audio:\s*([^,\s]+)", audio_line)
    sample_rate_match = re.search(r"(\d+)\s*Hz", audio_line)
    channels_match = re.search(r"Hz,\s*([^,]+)", audio_line)
    rotation_match = re.search(r"rotation of\s*(-?[\d.]+)\s*degrees", text, re.I)
    duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    duration = None
    if duration_match:
        duration = (
            int(duration_match.group(1)) * 3600
            + int(duration_match.group(2)) * 60
            + float(duration_match.group(3))
        )
    return {
        "path": str(path),
        "bytes": path.stat().st_size if path.is_file() else 0,
        "duration": duration,
        "video_codec": video_codec_match.group(1).lower() if video_codec_match else None,
        "width": int(size_match.group(1)) if size_match else None,
        "height": int(size_match.group(2)) if size_match else None,
        "fps": float(fps_match.group(1)) if fps_match else None,
        "pix_fmt": pix_match.group(1).lower() if pix_match else None,
        "color_range": color_range,
        "color_space": color_space,
        "rotation": float(rotation_match.group(1)) if rotation_match else 0.0,
        "audio_codec": audio_codec_match.group(1).lower() if audio_codec_match else None,
        "sample_rate": int(sample_rate_match.group(1)) if sample_rate_match else None,
        "audio_channels": channels_match.group(1).strip() if channels_match else None,
        "video_streams": video_streams,
        "audio_streams": audio_streams,
        "subtitle_streams": subtitle_streams,
        "other_streams": other_streams,
    }


def vfr_info(path: Path) -> dict[str, Any]:
    result = run_ffmpeg(
        ["-i", str(path), "-map", "0:v:0", "-vf", "vfrdet", "-an", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    matches = re.findall(r"VFR:([^\s]+)\s+\((\d+)/(\d+)\)", text)
    if not matches:
        return {"ratio": None, "variable": None, "raw": None}
    raw, changed, total = matches[-1]
    try:
        ratio = float(raw)
    except ValueError:
        ratio = None
    return {
        "ratio": ratio,
        "variable": bool(ratio is not None and ratio > 0.01),
        "changed_frames": int(changed),
        "total_frames": int(total),
        "raw": raw,
    }


def video_frame_count(path: Path) -> int | None:
    """Count demuxed video packets without re-encoding; used for frame-exact checks."""
    result = run_ffmpeg(
        ["-i", str(path), "-map", "0:v:0", "-c", "copy", "-an", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    matches = re.findall(r"frame=\s*(\d+)", text)
    return int(matches[-1]) if matches else None


def black_intervals(path: Path, *, minimum_duration: float = 0.3) -> list[dict[str, float]]:
    vf = f"blackdetect=d={minimum_duration:.3f}:pix_th=0.03:pic_th=0.97"
    result = run_ffmpeg(
        ["-i", str(path), "-map", "0:v:0", "-vf", vf, "-an", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    intervals: list[dict[str, float]] = []
    pattern = re.compile(
        r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)"
    )
    for start, end, duration in pattern.findall(text):
        intervals.append(
            {
                "start": float(start),
                "end": float(end),
                "duration": float(duration),
            }
        )
    return intervals


def static_intervals(
    path: Path,
    *,
    noise_db: float = -60.0,
    minimum_duration: float = 5.0,
) -> list[dict[str, float]]:
    """List likely static holds; this is advisory telemetry, not a blocking defect."""
    vf = f"freezedetect=n={noise_db:.1f}dB:d={minimum_duration:.3f}"
    result = run_ffmpeg(
        ["-i", str(path), "-map", "0:v:0", "-vf", vf, "-an", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    media_duration = (
        int(duration_match.group(1)) * 3600
        + int(duration_match.group(2)) * 60
        + float(duration_match.group(3))
        if duration_match
        else None
    )
    intervals: list[dict[str, float]] = []
    start_value: float | None = None
    pending_duration: float | None = None

    def close_interval(end_value: float | None = None) -> None:
        nonlocal start_value, pending_duration
        if start_value is None:
            return
        if pending_duration is not None:
            duration = pending_duration
            end = start_value + duration
        elif end_value is not None:
            end = max(start_value, end_value)
            duration = end - start_value
        elif media_duration is not None:
            end = max(start_value, media_duration)
            duration = end - start_value
        else:
            return
        intervals.append(
            {
                "start": round(start_value, 3),
                "end": round(end, 3),
                "duration": round(duration, 3),
            }
        )
        start_value = None
        pending_duration = None

    for line in text.splitlines():
        start_match = re.search(r"freeze_start:\s*(-?[\d.]+)", line)
        if start_match:
            close_interval()
            start_value = float(start_match.group(1))
        duration_match = re.search(r"freeze_duration:\s*(-?[\d.]+)", line)
        if duration_match and start_value is not None:
            pending_duration = float(duration_match.group(1))
        end_match = re.search(r"freeze_end:\s*(-?[\d.]+)", line)
        if end_match and start_value is not None:
            close_interval(float(end_match.group(1)))
    # freezedetect emits freeze_end/freeze_duration only when motion resumes; if the
    # clip ends while still frozen, close the interval at the container duration.
    close_interval()
    return intervals


def silence_intervals(
    path: Path,
    *,
    noise_db: float = -55.0,
    minimum_duration: float = 5.0,
) -> list[dict[str, float]]:
    """List long audio gaps; intentional reading holds remain a human-review judgement."""
    af = f"silencedetect=noise={noise_db:.1f}dB:d={minimum_duration:.3f}"
    result = run_ffmpeg(
        ["-i", str(path), "-map", "0:a:0", "-af", af, "-vn", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    media_duration = (
        int(duration_match.group(1)) * 3600
        + int(duration_match.group(2)) * 60
        + float(duration_match.group(3))
        if duration_match
        else None
    )
    intervals: list[dict[str, float]] = []
    start_value: float | None = None
    for line in text.splitlines():
        start_match = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if start_match:
            start_value = max(0.0, float(start_match.group(1)))
        end_match = re.search(r"silence_end:\s*(-?[\d.]+)", line)
        if end_match and start_value is not None:
            end_value = max(0.0, float(end_match.group(1)))
            duration_match = re.search(r"silence_duration:\s*(-?[\d.]+)", line)
            duration = (
                float(duration_match.group(1))
                if duration_match
                else max(0.0, end_value - start_value)
            )
            intervals.append(
                {
                    "start": round(start_value, 3),
                    "end": round(end_value, 3),
                    "duration": round(duration, 3),
                }
            )
            start_value = None
    if start_value is not None and media_duration is not None:
        end_value = max(start_value, media_duration)
        intervals.append(
            {
                "start": round(start_value, 3),
                "end": round(end_value, 3),
                "duration": round(end_value - start_value, 3),
            }
        )
    return intervals


def loudness_r128(path: Path) -> dict[str, Any]:
    result = run_ffmpeg(
        ["-i", str(path), "-filter_complex", "ebur128=peak=true", "-f", "null", "-"],
        check=False,
    )
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    integrated = re.findall(r"\bI:\s*(-?[\d.]+)\s*LUFS", text)
    lra = re.findall(r"\bLRA:\s*(-?[\d.]+)\s*LU", text)
    peak = re.findall(r"\bPeak:\s*(-?[\d.]+|-inf)\s*dBFS", text)
    return {
        "integrated_lufs": float(integrated[-1]) if integrated else None,
        "loudness_range_lu": float(lra[-1]) if lra else None,
        "true_peak_db": float(peak[-1]) if peak and peak[-1] != "-inf" else None,
        "returncode": result.returncode,
    }


def extract_frame(path: Path, seconds: float, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() in {".jpg", ".jpeg"}:
        vf = "scale=out_range=pc,format=yuvj420p"
    else:
        vf = "scale=out_range=pc,format=rgb24"
    run_ffmpeg(
        [
            "-y",
            "-ss",
            f"{max(0.0, seconds):.6f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            vf,
            "-q:v",
            "2",
            str(target),
        ]
    )


def theme_signature(path: Path) -> dict[str, Any]:
    with Image.open(path) as source:
        image = source.convert("RGB").resize((160, 90))
        pixels = list(image.getdata())
    lumas = sorted(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in pixels)
    if not lumas:
        return {
            "mean_luma": None,
            "median_luma": None,
            "dark_fraction": None,
            "light_fraction": None,
            "class": "unknown",
        }
    count = len(lumas)
    dark_fraction = sum(1 for value in lumas if value < 64) / count
    light_fraction = sum(1 for value in lumas if value > 192) / count
    median = lumas[count // 2]
    if dark_fraction >= 0.55:
        classification = "dark"
    elif light_fraction >= 0.55:
        classification = "light"
    elif median <= 85:
        classification = "dark"
    elif median >= 170:
        classification = "light"
    else:
        classification = "mixed"
    return {
        "mean_luma": round(sum(lumas) / count, 2),
        "median_luma": round(median, 2),
        "dark_fraction": round(dark_fraction, 3),
        "light_fraction": round(light_fraction, 3),
        "class": classification,
    }


def compare_theme(
    reference: dict[str, Any] | None,
    captured: dict[str, Any],
    declared_theme: str | None,
) -> dict[str, Any]:
    reasons: list[str] = []
    if reference:
        ref_class = reference.get("class")
        cap_class = captured.get("class")
        if {ref_class, cap_class} == {"dark", "light"}:
            reasons.append(f"参考截图属于 {ref_class}，实际画面属于 {cap_class}")
    if declared_theme == "dark" and (
        captured.get("class") == "light"
        and (captured.get("light_fraction") or 0) >= 0.7
        and (captured.get("mean_luma") or 0) > 165
    ):
        reasons.append("项目声明 dark，但实际画面明显为浅色")
    if declared_theme == "light" and (
        captured.get("class") == "dark"
        and (captured.get("dark_fraction") or 0) >= 0.7
        and (captured.get("mean_luma") or 0) < 65
    ):
        reasons.append("项目声明 light，但实际画面明显为深色")
    return {"ok": not reasons, "reasons": reasons}
