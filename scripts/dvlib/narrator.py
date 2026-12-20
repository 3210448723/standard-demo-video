from __future__ import annotations

import hashlib
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .common import (
    GateError,
    load_project,
    load_tokens,
    now_utc,
    read_json,
    sha256_file,
    stable_hash,
    write_json,
)
from .media import normalize_wav, pad_wav_exact, wav_dynamics, wav_info
from .project import get_release, text_units
from .tts_windows import select_voice, synthesize_raw


def voice_overrides_path(project: dict[str, Any]) -> Path:
    return Path(project["_root"]) / ".demo-video" / "voice_overrides.json"


def voice_overrides_hash(project: dict[str, Any]) -> str | None:
    path = voice_overrides_path(project)
    return sha256_file(path) if path.is_file() else None


def segment_duration_seconds(
    narration: str,
    *,
    audio_duration: float,
    units: float,
    hold_seconds: float,
    tokens: dict[str, Any],
    visual_duration_seconds: float = 0.0,
) -> float:
    audio = tokens["audio"]
    reading_floor = units / audio["units_per_second"] + audio["readability_overhead_seconds"]
    complete_audio = audio_duration + audio["pre_pad_seconds"] + audio["post_pad_seconds"]
    return max(reading_floor, complete_audio, float(visual_duration_seconds)) + hold_seconds


def generate_voice(project_value: str | Path, release_id: str | None = None) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value, release_id)
    tokens = load_tokens()
    root = Path(project["_root"])
    voice_cfg = project.get("voice", {})
    selected = select_voice(
        voice_cfg.get("voice_name"),
        tokens["audio"]["preferred_zh_cn_voices"],
    )
    rate = int(voice_cfg.get("rate", 0))
    volume = int(voice_cfg.get("volume", 100))
    sample_rate = tokens["audio"]["sample_rate"]
    channels = tokens["audio"]["channels"]
    sample_width = tokens["audio"]["sample_width_bytes"]

    voice_dir = release_dir / "voice"
    voice_dir.mkdir(exist_ok=True)
    manifest_segments: list[dict[str, Any]] = []
    overrides_path = voice_overrides_path(project)
    overrides = read_json(overrides_path) if overrides_path.is_file() else {}

    for chapter in project["chapters"]:
        for segment in chapter["segments"]:
            sid = segment["id"]
            text_hash = hashlib.sha256(segment["narration"].encode("utf-8")).hexdigest()
            key_payload = {
                "text": segment["narration"],
                "provider": "windows",
                "voice": selected["name"],
                "rate": rate,
                "volume": volume,
            }
            key = stable_hash(key_payload)[:20]
            canonical = voice_dir / f"{sid}__{key}.wav"
            meta_path = voice_dir / f"{sid}__{key}.json"
            imported = overrides.get(sid)
            if imported:
                if not isinstance(imported, dict) or not imported.get("path"):
                    raise GateError(
                        f"{sid} 的配音覆盖记录格式错误；请重新执行 import-voice，或移除该记录。"
                    )
                source_wav = Path(imported["path"])
                if not source_wav.is_file():
                    raise GateError(
                        f"导入配音文件已丢失：{source_wav}。请重新执行 import-voice 或移除覆盖记录。"
                    )
                if imported.get("text_sha256") != text_hash:
                    raise GateError(
                        f"{sid} 的导入配音对应旧台词，不能用在新版本中。"
                        "请重新执行 import-voice，或移除 .demo-video/voice_overrides.json 中该段覆盖。"
                    )
                actual_hash = sha256_file(source_wav)
                recorded_norm = imported.get("normalized_sha256")
                if not recorded_norm or recorded_norm != actual_hash:
                    raise GateError(
                        f"{sid} 的导入配音文件与覆盖记录哈希不一致：{source_wav}。请重新导入。"
                    )
                actual = {
                    "name": imported.get("voice_name", "用户导入"),
                    "provider": "imported",
                    "rate": 0,
                    "volume": 100,
                }
                canonical = source_wav
                if not meta_path.is_file():
                    write_json(
                        meta_path,
                        {
                            "segment": sid,
                            "source": "import",
                            "text_sha256": text_hash,
                            "wav_sha256": actual_hash,
                            **actual,
                            "wav": str(canonical),
                        },
                    )
            else:
                actual = {
                    "name": selected["name"],
                    "provider": "windows",
                    "rate": rate,
                    "volume": volume,
                }
                if not canonical.is_file():
                    with tempfile.TemporaryDirectory(prefix="dv_voice_") as td:
                        raw = Path(td) / "raw.wav"
                        synthesize_raw(
                            segment["narration"],
                            raw,
                            voice_name=selected["name"],
                            rate=rate,
                            volume=volume,
                        )
                        normalize_wav(raw, canonical, sample_rate=sample_rate, channels=channels)
                actual_hash = sha256_file(canonical)
                if meta_path.is_file():
                    meta = read_json(meta_path)
                    recorded = meta.get("wav_sha256")
                    if recorded and recorded != actual_hash:
                        raise GateError(
                            f"缓存 TTS 配音文件被改动，拒绝静默复用：{canonical}。"
                            "请保留旧发布版本并新建项目版本，或移除受影响缓存后重新生成。"
                        )
                write_json(
                    meta_path,
                    {
                        "segment": sid,
                        "text": segment["narration"],
                        "text_sha256": text_hash,
                        "wav_sha256": actual_hash,
                        "source": "windows",
                        "wav": str(canonical),
                        **actual,
                    },
                )
            info = wav_info(canonical)
            if info["duration"] <= 0.05:
                raise GateError(f"配音文件异常或过短：{canonical}")
            dynamics = wav_dynamics(canonical)
            if dynamics.get("silent") is not False:
                raise GateError(
                    f"{sid} 的配音疑似静音或无法分析：peak={dynamics.get('peak_db')} dBFS，"
                    f"rms={dynamics.get('rms_db')} dBFS，文件={canonical}"
                )
            manifest_segments.append(
                {
                    "id": sid,
                    "key": key,
                    "wav": str(canonical),
                    "wav_sha256": actual_hash,
                    "text_sha256": text_hash,
                    "duration": info["duration"],
                    "peak_db": dynamics.get("peak_db"),
                    "rms_db": dynamics.get("rms_db"),
                    "audio": actual,
                }
            )

    manifest = {
        "schema": 1,
        "release_id": contract["release_id"],
        "created_at": now_utc(),
        "overrides_sha256": voice_overrides_hash(project),
        "voice": {
            "requested": voice_cfg.get("voice_name"),
            "actual": selected,
            "rate": rate,
            "volume": volume,
            "final_voice": voice_cfg.get("final_voice", "windows"),
        },
        "sample_rate": sample_rate,
        "channels": channels,
        "sample_width": sample_width,
        "segments": manifest_segments,
    }
    write_json(voice_dir / "manifest.json", manifest)
    return manifest


def build_timeline(
    project: dict[str, Any],
    voice_manifest: dict[str, Any],
    release_id: str,
    *,
    visual_seconds_by_segment: dict[str, float] | None = None,
) -> dict[str, Any]:
    tokens = load_tokens()
    fps = tokens["canvas"]["fps"]
    voice_by_id = {item["id"]: item for item in voice_manifest["segments"]}
    visual_seconds_by_segment = visual_seconds_by_segment or {}
    timeline_segments: list[dict[str, Any]] = []
    frame_cursor = 0

    for chapter in project["chapters"]:
        chapter_start = frame_cursor
        title = f"{chapter['id']}  {chapter['title']}"
        first_in_chapter = True
        title_frames = tokens["chapter"]["duration_frames"]
        for segment in chapter["segments"]:
            sid = segment["id"]
            voice = voice_by_id.get(sid)
            if not voice:
                raise GateError(f"缺少 segment 配音：{sid}")
            units = text_units(segment["narration"])
            title_floor = (title_frames / fps) if first_in_chapter else 0.0
            visual_floor = max(float(visual_seconds_by_segment.get(sid, 0.0)), title_floor)
            seconds = segment_duration_seconds(
                segment["narration"],
                audio_duration=float(voice["duration"]),
                units=units,
                hold_seconds=float(segment.get("hold_seconds", 0)),
                tokens=tokens,
                visual_duration_seconds=visual_floor,
            )
            frames = math.ceil(seconds * fps - 1e-9)
            # Guarantee audio plus pads fit in quantized frames.
            audio_margin = tokens["audio"]["pre_pad_seconds"] + tokens["audio"]["post_pad_seconds"]
            while frames / fps < float(voice["duration"]) + audio_margin:
                frames += 1
            annotations = []
            segment_seconds = frames / fps
            for raw in segment.get("annotations", []):
                start = float(raw.get("start_seconds", tokens["focus"]["default_delay_seconds"]))
                duration = float(raw.get("duration_seconds", tokens["focus"]["default_duration_seconds"]))
                minimum = float(tokens["focus"]["minimum_duration_seconds"])
                if start >= segment_seconds - 0.05:
                    raise GateError(
                        f"{sid} 的重点框开始时间 {start:.2f}s 超出片段实际时长 {segment_seconds:.2f}s；"
                        "请调整 start_seconds、台词或拆成新的 segment"
                    )
                duration = min(duration, segment_seconds - start)
                if duration + 1e-3 < minimum:
                    raise GateError(
                        f"{sid} 的重点框剩余可显示时长 {duration:.2f}s 小于最短门限 {minimum:.2f}s；"
                        "请提前 start_seconds 或延长该段"
                    )
                duration = max(duration, min(minimum, segment_seconds - start))
                annotations.append({
                    "target": raw.get("target"),
                    "rect": [int(v) for v in raw["rect"]],
                    "start_seconds": round(start, 6),
                    "duration_seconds": round(duration, 6),
                })
            reframes = []
            for raw in segment.get("reframes", []):
                start = float(raw["start_seconds"])
                duration = float(raw["duration_seconds"])
                minimum = float(tokens["reframe"]["minimum_duration_seconds"])
                if start >= segment_seconds - 0.05:
                    raise GateError(
                        f"{sid} 的再取景开始时间 {start:.2f}s 超出片段实际时长 {segment_seconds:.2f}s；"
                        "请调整 start_seconds、台词或拆成新的 segment"
                    )
                duration = min(duration, segment_seconds - start)
                if duration + 1e-3 < minimum:
                    raise GateError(
                        f"{sid} 的再取景剩余可显示时长 {duration:.2f}s 小于最短门限 {minimum:.2f}s；"
                        "请提前 start_seconds 或延长该段"
                    )
                duration = max(duration, min(minimum, segment_seconds - start))
                reframes.append({
                    "center": [float(raw["center"][0]), float(raw["center"][1])],
                    "scale": float(raw["scale"]),
                    "start_seconds": round(start, 6),
                    "duration_seconds": round(duration, 6),
                })
            timeline_segments.append({
                "id": sid,
                "chapter_id": chapter["id"],
                "chapter_title": title,
                "chapter_first": first_in_chapter,
                "chapter_start_frame": chapter_start,
                "start_frame": frame_cursor,
                "start_seconds": frame_cursor / fps,
                "duration_frames": frames,
                "duration_seconds": frames / fps,
                "visual_floor_seconds": round(visual_floor, 6),
                **({"title_frames": title_frames} if first_in_chapter else {}),
                "narration": segment["narration"],
                "voice_wav": voice["wav"],
                "voice_duration": float(voice["duration"]),
                "hold_seconds": float(segment.get("hold_seconds", 0)),
                "annotations": annotations,
                "reframes": reframes,
                "cursor": segment.get("cursor"),
                "review_note": segment.get("review_note"),
                "must_say": segment.get("must_say", []),
                "must_show": segment.get("must_show", []),
                "adapter": segment.get("adapter"),
            })
            first_in_chapter = False
            frame_cursor += frames

    return {
        "schema": 1,
        "release_id": release_id,
        "fps": fps,
        "total_frames": frame_cursor,
        "total_seconds": frame_cursor / fps,
        "segments": timeline_segments,
    }


def import_voice_segment(
    project_value: str | Path,
    segment_id: str,
    wav_path: str | Path,
    *,
    voice_name: str = "剪映导出音色",
) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value)
    root = Path(project["_root"])
    segments = {
        s["id"]: s for c in project["chapters"] for s in c["segments"]
    }
    if segment_id not in segments:
        raise GateError(f"未知 segment：{segment_id}")
    segment = segments[segment_id]
    source = Path(wav_path).expanduser().resolve()
    if not source.is_file():
        raise GateError(f"导入的音频不存在：{source}")
    tokens = load_tokens()
    source_hash = sha256_file(source)
    digest = source_hash[:16]
    target_dir = root / ".demo-video" / "imported_voice"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{segment_id}_{digest}.wav"
    if not target.is_file():
        normalize_wav(
            source,
            target,
            sample_rate=tokens["audio"]["sample_rate"],
            channels=tokens["audio"]["channels"],
        )
    info = wav_info(target)
    if info["duration"] <= 0.05:
        raise GateError(f"导入音频无法解码或过短：{source}")
    dynamics = wav_dynamics(target)
    if dynamics.get("silent") is not False:
        raise GateError(
            f"导入音频疑似静音或无法分析：peak={dynamics.get('peak_db')} dBFS，"
            f"rms={dynamics.get('rms_db')} dBFS：{source}"
        )
    normalized_hash = sha256_file(target)
    overrides_path = voice_overrides_path(project)
    overrides = read_json(overrides_path) if overrides_path.is_file() else {}
    overrides[segment_id] = {
        "path": str(target),
        "voice_name": voice_name,
        "imported_at": now_utc(),
        "project_hash": contract["project_hash"],
        "text_sha256": hashlib.sha256(segment["narration"].encode("utf-8")).hexdigest(),
        "source_sha256": source_hash,
        "normalized_sha256": normalized_hash,
        "duration": info["duration"],
    }
    write_json(overrides_path, overrides)
    return {
        "segment": segment_id,
        "wav": str(target),
        "duration": info["duration"],
        "text_sha256": overrides[segment_id]["text_sha256"],
        "note": "下次 render 会按新音频重新计算该段时长与后续字幕时间，不需要重新录制画面。",
    }
