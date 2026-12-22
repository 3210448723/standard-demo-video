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
from .project import get_release, resolve_titles, text_units
from .tts_windows import select_voice, synthesize_raw


def voice_overrides_path(project: dict[str, Any]) -> Path:
    return Path(project["_root"]) / ".demo-video" / "voice_overrides.json"


def voice_overrides_hash(project: dict[str, Any]) -> str | None:
    path = voice_overrides_path(project)
    return sha256_file(path) if path.is_file() else None


def _voice_overrides(project: dict[str, Any]) -> dict[str, Any]:
    path = voice_overrides_path(project)
    if not path.is_file():
        return {}
    payload = read_json(path)
    if isinstance(payload, dict) and isinstance(payload.get("segments"), dict):
        return payload["segments"]
    if isinstance(payload, dict):
        return payload
    return {}


def _reuse_prior_voice(
    canonical: Path,
    release_dir: Path,
    *,
    text_hash: str,
    provider: str,
    voice_name: str,
    rate: int,
    volume: int,
) -> bool:
    """Reuse an identical TTS cache from an older release without trusting stale metadata."""
    for candidate in sorted(release_dir.parent.glob(f"r*/voice/{canonical.name}")):
        if candidate.resolve() == canonical.resolve() or not candidate.is_file():
            continue
        meta_path = candidate.with_suffix(".json")
        if not meta_path.is_file():
            continue
        try:
            meta = read_json(meta_path)
        except Exception:
            continue
        if meta.get("text_sha256") != text_hash:
            continue
        if (
            meta.get("source") != "windows"
            or meta.get("provider") != provider
            or meta.get("name") != voice_name
            or int(meta.get("rate", -999)) != rate
            or int(meta.get("volume", -1)) != volume
        ):
            continue
        digest = sha256_file(candidate)
        if meta.get("wav_sha256") != digest:
            continue
        canonical.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidate, canonical)
        return True
    return False


def segment_duration_seconds(
    narration: str,
    *,
    audio_duration: float,
    units: float,
    hold_seconds: float,
    tokens: dict[str, Any],
    visual_duration_seconds: float = 0.0,
    timing_source: str = "reading_floor",
    lead_seconds: float | None = None,
    tail_seconds: float | None = None,
) -> float:
    audio = tokens["audio"]
    reading_floor = units / audio["units_per_second"] + audio["readability_overhead_seconds"]
    if lead_seconds is None:
        lead_seconds = float(audio["pre_pad_seconds"])
    if tail_seconds is None:
        tail_seconds = float(audio["post_pad_seconds"])
    complete_audio = audio_duration + float(lead_seconds) + float(tail_seconds)
    if timing_source == "actual_audio":
        return max(complete_audio, float(visual_duration_seconds)) + hold_seconds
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
    overrides = _voice_overrides(project)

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
                actual["timing_source"] = "actual_audio"
                # 终版剪映音色：不保留前导静音，避免字幕与配音起始错位；
                # 停顿全部放在尾部，使片段时长严格由音频长度 + 停顿决定。
                actual["lead_seconds"] = 0.0
                actual["tail_seconds"] = float(tokens["audio"]["final_voice_pause_seconds"])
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
                actual["timing_source"] = "reading_floor"
                actual["lead_seconds"] = float(tokens["audio"]["pre_pad_seconds"])
                actual["tail_seconds"] = float(tokens["audio"]["post_pad_seconds"])
                if not canonical.is_file():
                    reused = _reuse_prior_voice(
                        canonical,
                        release_dir,
                        text_hash=text_hash,
                        provider="windows",
                        voice_name=selected["name"],
                        rate=rate,
                        volume=volume,
                    )
                    if not reused:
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
                    "timing_source": actual["timing_source"],
                    "lead_seconds": actual["lead_seconds"],
                    "tail_seconds": actual["tail_seconds"],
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
    titles_by_segment: dict[str, list[dict[str, Any]]] = {}
    for title_item in resolve_titles(project):
        sid = str(title_item.get("segment_id") or "")
        if not sid:
            raise GateError(f"标题 {title_item.get('text')!r} 缺少 segment_id")
        titles_by_segment.setdefault(sid, []).append(title_item)
    title_frames = int(tokens["headings"]["duration_frames"])

    for chapter in project["chapters"]:
        chapter_start = frame_cursor
        title = f"{chapter['id']}  {chapter['title']}"
        first_in_chapter = True
        for segment in chapter["segments"]:
            sid = segment["id"]
            voice = voice_by_id.get(sid)
            if not voice:
                raise GateError(f"缺少 segment 配音：{sid}")
            units = text_units(segment["narration"])
            timing_source = str(voice.get("timing_source") or "reading_floor")
            lead_seconds = float(
                voice.get("lead_seconds", tokens["audio"]["pre_pad_seconds"])
            )
            tail_seconds = float(
                voice.get("tail_seconds", tokens["audio"]["post_pad_seconds"])
            )
            raw_titles = titles_by_segment.get(sid, [])
            if len(raw_titles) > 1:
                raise GateError(
                    f"{sid} 被指定了 {len(raw_titles)} 个标题；同一段起点最多承载一个标题，"
                    "请改用后续 segment 承载下一级标题，避免 T2 片段重叠"
                )
            segment_titles = [
                {
                    **item,
                    "start_frame": 0,
                    "start_seconds": 0.0,
                    "duration_seconds": title_frames / fps,
                }
                for item in raw_titles
            ]
            opening_title = bool(segment_titles) and frame_cursor == 0
            title_floor = (title_frames / fps) if segment_titles else 0.0
            if timing_source == "actual_audio":
                # 终版剪映音色以音频实际长度为准，裁掉超出音频的多余画面，
                # 仅保留标题所需下限，避免字幕/视频拖长导致与配音错位。
                visual_floor = title_floor
            else:
                visual_floor = max(float(visual_seconds_by_segment.get(sid, 0.0)), title_floor)
            seconds = segment_duration_seconds(
                segment["narration"],
                audio_duration=float(voice["duration"]),
                units=units,
                hold_seconds=float(segment.get("hold_seconds", 0)),
                tokens=tokens,
                visual_duration_seconds=visual_floor,
                timing_source=timing_source,
                lead_seconds=lead_seconds,
                tail_seconds=tail_seconds,
            )
            frames = math.ceil(seconds * fps - 1e-9)
            # Guarantee audio plus its actual lead/tail fit in quantized frames.
            audio_margin = lead_seconds + tail_seconds
            while frames / fps < float(voice["duration"]) + audio_margin:
                frames += 1
            if segment_titles and frames < title_frames:
                raise GateError(
                    f"{sid} 的标题需要 {title_frames} 帧，但片段仅有 {frames} 帧"
                )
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
            if segment.get("reframes") and project.get("reframe_enabled") is not True:
                raise GateError(
                    f"{sid} 使用了再取景，但项目未显式设置 reframe_enabled: true；"
                    "再取景默认关闭，请改回原尺寸 V1 和短时重点框"
                )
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
                if (
                    tokens["reframe"].get("reject_full_segment", True)
                    and start <= 0.5
                    and duration >= segment_seconds - 0.5
                ):
                    raise GateError(
                        f"{sid} 的再取景从 {start:.2f}s 开始并覆盖整段，属于已禁止的批量全屏再取景；"
                        "请保留完整原尺寸画面，改用短时重点框"
                    )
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
                "has_title": bool(segment_titles),
                "opening_title": opening_title,
                "titles": segment_titles,
                "chapter_start_frame": chapter_start,
                "start_frame": frame_cursor,
                "start_seconds": frame_cursor / fps,
                "duration_frames": frames,
                "duration_seconds": frames / fps,
                "visual_floor_seconds": round(visual_floor, 6),
                **({"title_frames": title_frames} if segment_titles else {}),
                "narration": segment["narration"],
                "voice_wav": voice["wav"],
                "voice_duration": float(voice["duration"]),
                "timing_source": timing_source,
                "lead_seconds": lead_seconds,
                "tail_seconds": tail_seconds,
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
    overrides = _voice_overrides(project)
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
    write_json(
        overrides_path,
        {
            "schema": 1,
            "mapping_sha256": None,
            "approved_by": None,
            "applied_at": None,
            "segments": overrides,
        },
    )
    return {
        "segment": segment_id,
        "wav": str(target),
        "duration": info["duration"],
        "text_sha256": overrides[segment_id]["text_sha256"],
        "note": "下次 render 会按新音频重新计算该段时长与后续字幕时间，不需要重新录制画面。",
    }


def apply_imported_voice_mapping(
    project_value: str | Path,
    mapping: dict[str, Any],
    *,
    approved_by: str,
    voice_name: str = "剪映导出音色",
) -> dict[str, Any]:
    contract, project, _ = get_release(project_value)
    root = Path(project["_root"])
    segments = {
        s["id"]: s for c in project["chapters"] for s in c["segments"]
    }
    rows = mapping.get("segments")
    if not isinstance(rows, list) or not rows:
        raise GateError("映射缺少 segments 列表，无法应用导入配音。")
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise GateError("映射条目必须是对象。")
        sid = str(row.get("segment_id") or "").strip()
        if sid not in segments:
            raise GateError(f"映射引用了不存在的 segment：{sid}")
        if sid in seen:
            raise GateError(f"映射中 segment 重复：{sid}")
        seen.add(sid)
    missing = sorted(set(segments) - seen)
    if missing:
        raise GateError(f"映射未覆盖全部 segment：{', '.join(missing)}")
    extra = sorted(seen - set(segments))
    if extra:
        raise GateError(f"映射包含项目外 segment：{', '.join(extra)}")

    overrides_path = voice_overrides_path(project)
    overrides = _voice_overrides(project)
    for row in rows:
        sid = str(row["segment_id"])
        segment = segments[sid]
        text_hash = hashlib.sha256(segment["narration"].encode("utf-8")).hexdigest()
        normalized = Path(str(row.get("candidate_path") or "")).expanduser().resolve()
        if not normalized.is_file():
            raise GateError(f"{sid} 的导入配音文件不存在：{normalized}")
        normalized_hash = sha256_file(normalized)
        if normalized_hash != row.get("normalized_sha256"):
            raise GateError(
                f"{sid} 的导入配音归一化哈希与映射不一致：{normalized}"
            )
        info = wav_info(normalized)
        if info["duration"] <= 0.05:
            raise GateError(f"{sid} 的导入配音无法解码或过短：{normalized}")
        dynamics = wav_dynamics(normalized)
        if dynamics.get("silent") is not False:
            raise GateError(
                f"{sid} 的导入配音疑似静音或无法分析："
                f"peak={dynamics.get('peak_db')} dBFS，rms={dynamics.get('rms_db')} dBFS"
            )
        overrides[sid] = {
            "path": str(normalized),
            "voice_name": voice_name,
            "imported_at": now_utc(),
            "project_hash": contract["project_hash"],
            "text_sha256": text_hash,
            "source_sha256": str(row.get("source_sha256") or ""),
            "normalized_sha256": normalized_hash,
            "duration": float(info["duration"]),
        }
    mapping_path = root / ".demo-video" / "voice_mapping.json"
    mapping = {
        **mapping,
        "schema": 2,
        "release_id": contract["release_id"],
        "voice_name": voice_name,
        "status": "approved",
        "approved_by": approved_by.strip(),
        "applied_at": now_utc(),
    }
    write_json(mapping_path, mapping)
    mapping_sha = sha256_file(mapping_path)
    overrides_payload = {
        "schema": 1,
        "mapping_sha256": mapping_sha,
        "approved_by": approved_by.strip(),
        "applied_at": now_utc(),
        "segments": overrides,
    }
    write_json(overrides_path, overrides_payload)
    return {
        "release_id": contract["release_id"],
        "segments": len(rows),
        "voice_name": voice_name,
        "mapping": str(mapping_path),
        "mapping_sha256": mapping_sha,
        "note": "已写入配音覆盖；下次 voice/render/draft/verify 会按真实音频时长重排。",
    }
