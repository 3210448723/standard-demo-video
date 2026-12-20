from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageFont

from .capture import _take_media_intact
from .common import (
    ASSETS,
    DVError,
    GateError,
    load_state,
    load_tokens,
    now_utc,
    read_json,
    save_state,
    sha256_file,
    write_json,
)
from .media import concat_wavs, loudness_r128, pad_wav_exact, run_ffmpeg
from .narrator import build_timeline, generate_voice, voice_overrides_hash
from .project import capture_fingerprint, get_release, render_fingerprint, wrapped_lines


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    tokens = load_tokens()
    name = tokens["font"]["bold" if bold else "regular"]
    return ImageFont.truetype(str(ASSETS / "fonts" / name), size)


def _color_filter(tokens: dict[str, Any]) -> str:
    canvas = tokens["canvas"]
    return (
        f"setparams=range={canvas['color_range']}:colorspace={canvas['color_space']}:"
        f"color_primaries={canvas['color_space']}:color_trc={canvas['color_space']}"
    )


def _color_encode_args(tokens: dict[str, Any]) -> list[str]:
    canvas = tokens["canvas"]
    return [
        "-color_range",
        str(canvas["color_range"]),
        "-colorspace",
        str(canvas["color_space"]),
        "-color_primaries",
        str(canvas["color_space"]),
        "-color_trc",
        str(canvas["color_space"]),
    ]


def _frame_count(seconds: float, fps: int) -> int:
    return max(1, int(round(float(seconds) * fps)))


def _rounded_text_overlay(
    text: str,
    *,
    size: int,
    bold: bool,
    text_color: str,
    bg_color: str,
    bg_alpha: float,
    radius: int,
    pad_x: int,
    pad_y: int,
    max_width: int,
    max_units: float | None,
    target: Path,
) -> None:
    font = _font(size, bold)
    lines = wrapped_lines(text, max_units) if max_units else [text]
    line_gap = 10
    line_sizes = []
    for line in lines:
        bbox = ImageDraw.Draw(Image.new("RGBA", (1, 1))).textbbox((0, 0), line, font=font)
        line_sizes.append((bbox[2] - bbox[0], bbox[3] - bbox[1]))
    text_w = min(max_width - pad_x * 2, max(w for w, _ in line_sizes))
    line_h = max(h for _, h in line_sizes)
    box_w = text_w + pad_x * 2
    box_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap + pad_y * 2
    overlay = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    rgb = ImageColor.getrgb(bg_color)
    draw.rounded_rectangle(
        (0, 0, box_w - 1, box_h - 1),
        radius=radius,
        fill=(*rgb, round(bg_alpha * 255)),
    )
    y = pad_y
    for line, (w, _) in zip(lines, line_sizes):
        draw.text(((box_w - w) / 2, y), line, font=font, fill=text_color)
        y += line_h + line_gap
    overlay.save(target)


def _place_overlay(
    canvas: Path,
    layer: Image.Image,
    *,
    top: int | None = None,
    bottom: int | None = None,
    x: int | None = None,
) -> None:
    base = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    layer_box = layer.getbbox()
    if layer_box is None:
        base.save(canvas)
        return
    crop = layer.crop(layer_box)
    left = x if x is not None else (1920 - crop.width) // 2
    y = top if top is not None else (1080 - bottom - crop.height)
    base.alpha_composite(crop, (int(left), int(y)))
    base.save(canvas)


def make_caption_png(text: str, target: Path) -> None:
    tokens = load_tokens()
    s = tokens["subtitle"]
    raw = Path(str(target) + ".raw.png")
    _rounded_text_overlay(
        text,
        size=s["pixel_size"],
        bold=False,
        text_color=s["text_color"],
        bg_color=s["background"],
        bg_alpha=s["background_alpha"],
        radius=s["radius"],
        pad_x=s["padding_x"],
        pad_y=s["padding_y"],
        max_width=s["max_width"],
        max_units=s["max_line_units"],
        target=raw,
    )
    with Image.open(raw).convert("RGBA") as layer:
        _place_overlay(target, layer, bottom=s["bottom_margin"])
    raw.unlink(missing_ok=True)


def make_chapter_png(text: str, target: Path) -> None:
    tokens = load_tokens()
    s = tokens["chapter"]
    raw = Path(str(target) + ".raw.png")
    _rounded_text_overlay(
        text,
        size=s["pixel_size"],
        bold=True,
        text_color=s["text_color"],
        bg_color=s["background"],
        bg_alpha=s["background_alpha"],
        radius=s["radius"],
        pad_x=s["padding_x"],
        pad_y=s["padding_y"],
        max_width=1740,
        max_units=None,
        target=raw,
    )
    with Image.open(raw).convert("RGBA") as layer:
        _place_overlay(target, layer, top=s["top_margin"])
    raw.unlink(missing_ok=True)


def make_focus_png(rects: list[list[int]], target: Path) -> None:
    tokens = load_tokens()
    f = tokens["focus"]
    image = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for x, y, w, h in rects:
        draw.rounded_rectangle(
            (x + 2, y + 2, x + w - 3, y + h - 3),
            radius=f["radius"],
            outline=f["color"],
            width=f["width"],
        )
    image.save(target)


def make_cursor_png(point: list[float] | dict[str, float], target: Path) -> None:
    tokens = load_tokens()
    cursor = tokens["cursor"]
    if isinstance(point, dict):
        x, y = int(point.get("x", 960)), int(point.get("y", 540))
    else:
        x, y = int(point[0]), int(point[1])
    image = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    sx = float(cursor.get("width", 44)) / 44.0
    sy = float(cursor.get("height", 44)) / 44.0
    raw_polygon = [
        (0, 0),
        (5, 39),
        (14, 30),
        (22, 48),
        (30, 44),
        (22, 26),
        (35, 24),
    ]
    polygon = [
        (x + round(px * sx), y + round(py * sy)) for px, py in raw_polygon
    ]
    draw.polygon(
        polygon,
        fill=cursor.get("color", "#FFFFFF"),
        outline=cursor.get("outline", "#111827"),
        width=3,
    )
    image.save(target)


def _normalize_video(source: Path, target: Path, duration: float, tokens: dict[str, Any]) -> None:
    w, h, fps = tokens["canvas"]["width"], tokens["canvas"]["height"], tokens["canvas"]["fps"]
    bg = tokens["canvas"]["background"].replace("#", "0x")
    frames = _frame_count(duration, fps)
    pad_seconds = max(duration, frames / fps) + 1.0 / fps
    vf = (
        f"setpts=PTS-STARTPTS,fps={fps},"
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={bg},"
        f"tpad=stop_mode=clone:stop_duration={pad_seconds:.6f},"
        f"trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p,"
        f"{_color_filter(tokens)}"
    )
    run_ffmpeg(
        [
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(source),
            "-vf",
            vf,
            "-frames:v",
            str(frames),
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            "-r",
            str(fps),
            "-pix_fmt",
            "yuv420p",
            *_color_encode_args(tokens),
            str(target),
        ]
    )


def _image_frame_counts(
    media: list[dict[str, Any]],
    duration: float,
    fps: int,
) -> list[int]:
    total_frames = _frame_count(duration, fps)
    counts: list[int] = []
    remaining = total_frames
    for i, item in enumerate(media):
        if i == len(media) - 1:
            counts.append(remaining)
            remaining = 0
            break
        desired = max(0.04, float(item.get("seconds", 2.0)))
        count = max(1, int(round(desired * fps)))
        if count >= remaining:
            raise DVError(
                f"片段时长 {duration:.2f}s 不足以展示全部 {len(media)} 个页面状态；"
                "时间线应已包含画面序列下限，请检查接受 take 与时间线是否匹配"
            )
        counts.append(count)
        remaining -= count
    return counts


def _make_base_from_images(
    media: list[dict[str, Any]],
    target: Path,
    duration: float,
    tokens: dict[str, Any],
    work_dir: Path,
) -> None:
    if not media:
        raise DVError("segment 没有画面素材")
    w, h, fps = tokens["canvas"]["width"], tokens["canvas"]["height"], tokens["canvas"]["fps"]
    bg = tokens["canvas"]["background"].replace("#", "0x")
    frame_counts = _image_frame_counts(media, duration, fps)
    clips_dir = work_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []
    for i, (item, frames) in enumerate(zip(media, frame_counts), 1):
        clip = clips_dir / f"image_{i:03d}.mp4"
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={bg},fps={fps},"
            f"trim=end_frame={frames},setpts=PTS-STARTPTS,"
            f"format=yuv420p,{_color_filter(tokens)}"
        )
        run_ffmpeg(
            [
                "-y",
                "-loop",
                "1",
                "-framerate",
                str(fps),
                "-i",
                item["path"],
                "-vf",
                vf,
                "-frames:v",
                str(frames),
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                *_color_encode_args(tokens),
                "-r",
                str(fps),
                str(clip),
            ]
        )
        clips.append(clip)
    list_file = work_dir / "image_clips.txt"
    list_file.write_text(
        "\n".join("file '" + str(p.resolve()).replace("'", "'\\''") + "'" for p in clips) + "\n",
        encoding="utf-8",
    )
    run_ffmpeg(
        [
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            str(target),
        ]
    )


def _make_reframe_clip(
    base: Path,
    target: Path,
    *,
    start: float,
    duration: float,
    center: list[float],
    scale: float,
    tokens: dict[str, Any],
) -> dict[str, Any]:
    w, h, fps = tokens["canvas"]["width"], tokens["canvas"]["height"], tokens["canvas"]["fps"]
    crop_w = max(2, min(w, int(round((w / scale) / 2.0)) * 2))
    crop_h = max(2, min(h, int(round((h / scale) / 2.0)) * 2))
    x = max(0, min(w - crop_w, int(round(float(center[0]) - crop_w / 2.0))))
    y = max(0, min(h - crop_h, int(round(float(center[1]) - crop_h / 2.0))))
    frames = _frame_count(duration, fps)
    pad_seconds = max(duration, frames / fps) + 1.0 / fps
    vf = (
        f"setpts=PTS-STARTPTS,crop={crop_w}:{crop_h}:{x}:{y},"
        f"scale={w}:{h}:flags=lanczos,fps={fps},"
        f"tpad=stop_mode=clone:stop_duration={pad_seconds:.6f},"
        f"trim=end_frame={frames},setpts=PTS-STARTPTS,"
        f"format=yuv420p,{_color_filter(tokens)}"
    )
    run_ffmpeg(
        [
            "-y",
            "-ss",
            f"{max(0.0, start):.6f}",
            "-i",
            str(base),
            "-vf",
            vf,
            "-frames:v",
            str(frames),
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-r",
            str(fps),
            "-pix_fmt",
            "yuv420p",
            *_color_encode_args(tokens),
            "-movflags",
            "+faststart",
            str(target),
        ]
    )
    return {
        "crop": {"width": crop_w, "height": crop_h, "x": x, "y": y},
        "scale": scale,
        "center": [float(center[0]), float(center[1])],
    }


def _apply_overlays(
    base: Path,
    overlays: list[dict[str, Any]],
    target: Path,
    duration: float,
    tokens: dict[str, Any],
) -> None:
    fps = tokens["canvas"]["fps"]
    if not overlays:
        shutil.copy2(base, target)
        return
    frames = _frame_count(duration, fps)
    args = ["-y", "-i", str(base)]
    for overlay in overlays:
        if overlay["kind"] == "video":
            args.extend(["-i", str(overlay["path"])])
        else:
            args.extend(
                [
                    "-loop",
                    "1",
                    "-framerate",
                    str(fps),
                    "-i",
                    str(overlay["path"]),
                ]
            )
    graph_parts = [f"[0:v]setpts=PTS-STARTPTS,fps={fps}[base]"]
    current = "base"
    for i, overlay in enumerate(overlays, 1):
        start = float(overlay["start"])
        end = float(overlay["end"])
        if overlay["kind"] == "video":
            graph_parts.append(
                f"[{i}:v]setpts=PTS-STARTPTS+{start:.6f}/TB,fps={fps}[ov{i}]"
            )
        else:
            graph_parts.append(f"[{i}:v]format=rgba,setpts=PTS-STARTPTS[ov{i}]")
        nxt = f"v{i}"
        graph_parts.append(
            f"[{current}][ov{i}]overlay=0:0:eof_action=pass:"
            f"enable='between(t,{start:.6f},{end:.6f})'[{nxt}]"
        )
        current = nxt
    graph_parts.append(
        f"[{current}]trim=end_frame={frames},setpts=PTS-STARTPTS,"
        f"format=yuv420p,{_color_filter(tokens)}[outv]"
    )
    args.extend(
        [
            "-filter_complex",
            ";".join(graph_parts),
            "-map",
            "[outv]",
            "-frames:v",
            str(frames),
            "-an",
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            *_color_encode_args(tokens),
            "-movflags",
            "+faststart",
            str(target),
        ]
    )
    run_ffmpeg(args)


def _srt_stamp(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return "%02d:%02d:%02d,%03d" % (
        ms // 3_600_000,
        ms // 60_000 % 60,
        ms // 1000 % 60,
        ms % 1000,
    )


def _accepted_take(project: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any]:
    root = Path(project["_root"])
    pointer_path = root / ".demo-video" / "accepted" / segment["id"] / "current.json"
    if not pointer_path.is_file():
        raise GateError(f"segment {segment['id']} 尚无成功 take，请先运行 record")
    pointer = read_json(pointer_path)
    take_path = Path(pointer["take_dir"]) / "take.json"
    if not take_path.is_file():
        raise GateError(f"segment {segment['id']} 的 accepted take 丢失：{take_path}")
    take = read_json(take_path)
    expected = capture_fingerprint(project, segment)
    if take.get("status") != "accepted":
        raise GateError(
            f"segment {segment['id']} 的 accepted 指针指向了非成功 take：{take.get('status')}"
        )
    if take.get("capture_fingerprint") != expected:
        raise GateError(
            f"segment {segment['id']} 的 accepted take 对应旧的内容或环境指纹；"
            "请只重录此 segment，不要复用不匹配素材"
        )
    if not _take_media_intact(take):
        raise GateError(
            f"segment {segment['id']} 的 accepted take 媒体文件缺失或已被改动；"
            "请重新录制该 segment，不能把被篡改素材合成进成片"
        )
    return take


def _capture_windows(take: dict[str, Any], duration: float) -> list[dict[str, Any]]:
    media = take.get("media") or []
    if not media or any(m.get("kind") != "image" for m in media):
        return []
    fps = load_tokens()["canvas"]["fps"]
    frame_counts = _image_frame_counts(media, duration, fps)
    observations = {
        int(o["index"]): o
        for o in take.get("observations", [])
        if isinstance(o, dict) and isinstance(o.get("index"), int)
    }
    rows: list[dict[str, Any]] = []
    cursor_frame = 0
    for i, (item, frames) in enumerate(zip(media, frame_counts)):
        obs = observations.get(i + 1, {})
        rows.append(
            {
                "index": i + 1,
                "label": obs.get("label") or item.get("label") or f"state-{i + 1}",
                "start_seconds": round(cursor_frame / fps, 6),
                "duration_seconds": round(frames / fps, 6),
                "matched_must_show": list(obs.get("matched_must_show") or []),
            }
        )
        cursor_frame += frames
    return rows


def _master_audio(
    full_wav: Path,
    padded_wavs: list[Path],
    tokens: dict[str, Any],
) -> dict[str, Any]:
    """Apply one shared linear gain so final WAV/AAC and draft A1 stay consistent."""
    audio = tokens["audio"]
    target_lufs = audio.get("normalize_lufs")
    target_tp = audio.get("normalize_true_peak_db")
    if target_lufs is None or target_tp is None:
        return {"applied": False, "reason": "未配置响度归一目标"}
    measured = loudness_r128(full_wav)
    integrated = measured.get("integrated_lufs")
    peak = measured.get("true_peak_db")
    if integrated is None or peak is None:
        return {"applied": False, "reason": "无法测量原始音频响度或真峰值", "measured": measured}
    gain_db = min(
        float(target_lufs) - float(integrated),
        float(target_tp) - float(peak),
    )
    max_gain = float(audio.get("max_gain_db", 6.0))
    if gain_db > max_gain:
        gain_db = max_gain
    if abs(gain_db) < 0.05:
        return {"applied": False, "reason": "已在目标范围内", "measured": measured, "gain_db": 0.0}
    for wav_path in [*padded_wavs, full_wav]:
        temp = wav_path.with_name(f".{wav_path.stem}.master.wav")
        run_ffmpeg(
            [
                "-y",
                "-i",
                str(wav_path),
                "-af",
                f"volume={gain_db:.4f}dB:precision=double",
                "-ar",
                str(audio["sample_rate"]),
                "-ac",
                str(audio["channels"]),
                "-c:a",
                "pcm_s16le",
                str(temp),
            ]
        )
        os.replace(temp, wav_path)
    after = loudness_r128(full_wav)
    return {
        "applied": True,
        "gain_db": round(gain_db, 4),
        "before": measured,
        "after": after,
    }


def render_release(project_value: str | Path, release_id: str | None = None) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value, release_id)
    tokens = load_tokens()
    voice_manifest = generate_voice(project_value, contract["release_id"])
    takes_by_id: dict[str, dict[str, Any]] = {}
    visual_seconds_by_segment: dict[str, float] = {}
    for chapter in project["chapters"]:
        for segment in chapter["segments"]:
            sid = segment["id"]
            take = _accepted_take(project, segment)
            takes_by_id[sid] = take
            media = take.get("media") or []
            if media and all(m.get("kind") == "image" for m in media):
                visual_seconds_by_segment[sid] = sum(
                    float(m.get("seconds", 2.0)) for m in media
                )
    timeline = build_timeline(
        project,
        voice_manifest,
        contract["release_id"],
        visual_seconds_by_segment=visual_seconds_by_segment,
    )
    fps = tokens["canvas"]["fps"]
    sample_rate = tokens["audio"]["sample_rate"]
    channels = tokens["audio"]["channels"]
    sample_width = tokens["audio"]["sample_width_bytes"]
    voice_by_id = {v["id"]: v for v in voice_manifest["segments"]}

    releases_render_root = release_dir / "renders"
    releases_render_root.mkdir(exist_ok=True)
    nums = []
    for item in releases_render_root.iterdir():
        if item.is_dir() and item.name.startswith("v"):
            try:
                nums.append(int(item.name[1:]))
            except ValueError:
                pass
    render_dir = releases_render_root / f"v{max(nums, default=0)+1:02d}"
    render_dir.mkdir()
    segments_dir = render_dir / "segments"
    clean_segments_dir = render_dir / "clean_segments"
    overlays_dir = render_dir / "overlays"
    reframes_dir = render_dir / "reframes"
    work_dir = render_dir / "work"
    for d in (
        segments_dir,
        clean_segments_dir,
        overlays_dir,
        reframes_dir,
        work_dir,
    ):
        d.mkdir()

    title_pngs: dict[str, Path] = {}
    output_segments: list[Path] = []
    padded_wavs: list[Path] = []
    srt_lines: list[str] = []
    segment_records: list[dict[str, Any]] = []

    for item in timeline["segments"]:
        sid = item["id"]
        chapter = next(c for c in project["chapters"] if c["id"] == item["chapter_id"])
        segment = next(s for s in chapter["segments"] if s["id"] == sid)
        take = takes_by_id[sid]
        duration = float(item["duration_seconds"])
        clean_video = clean_segments_dir / f"{sid}.mp4"
        media = take.get("media", [])
        if any(m.get("kind") == "video" for m in media):
            _normalize_video(Path(media[0]["path"]), clean_video, duration, tokens)
        else:
            _make_base_from_images(
                media,
                clean_video,
                duration,
                tokens,
                work_dir / f"{sid}_images",
            )

        overlays: list[dict[str, Any]] = []
        reframe_records: list[dict[str, Any]] = []
        for ri, reframe in enumerate(item.get("reframes", []), 1):
            asset = reframes_dir / f"{sid}_reframe_{ri}.mp4"
            start = float(reframe["start_seconds"])
            length = float(reframe["duration_seconds"])
            crop_info = _make_reframe_clip(
                clean_video,
                asset,
                start=start,
                duration=length,
                center=reframe["center"],
                scale=float(reframe["scale"]),
                tokens=tokens,
            )
            record = {
                "index": ri,
                "asset": str(asset),
                "start_seconds": start,
                "duration_seconds": length,
                "end_seconds": min(duration, start + length),
                **crop_info,
            }
            reframe_records.append(record)
            overlays.append(
                {
                    "kind": "video",
                    "type": "reframe",
                    "path": str(asset),
                    "start": start,
                    "end": min(duration, start + length),
                }
            )

        annotation_records: list[dict[str, Any]] = []
        for ai, ann in enumerate(item.get("annotations", []), 1):
            start = float(ann["start_seconds"])
            end = min(duration, start + float(ann["duration_seconds"]))
            if end <= start:
                continue
            focus = overlays_dir / f"{sid}_focus_{ai}.png"
            make_focus_png([ann["rect"]], focus)
            annotation_records.append(
                {
                    "index": ai,
                    "target": ann.get("target"),
                    "rect": ann["rect"],
                    "asset": str(focus),
                    "start_seconds": start,
                    "duration_seconds": end - start,
                    "end_seconds": end,
                }
            )
            overlays.append(
                {
                    "kind": "image",
                    "type": "annotation",
                    "path": str(focus),
                    "start": start,
                    "end": end,
                }
            )

        cursor_record = None
        if item.get("cursor"):
            cursor = overlays_dir / f"{sid}_cursor.png"
            make_cursor_png(item["cursor"], cursor)
            cursor_record = {
                "point": item["cursor"],
                "asset": str(cursor),
                "start_seconds": 0.0,
                "duration_seconds": duration,
            }
            overlays.append(
                {
                    "kind": "image",
                    "type": "cursor",
                    "path": str(cursor),
                    "start": 0.0,
                    "end": duration,
                }
            )

        title_png = None
        if item.get("chapter_first"):
            title = (
                Path(title_pngs[item["chapter_id"]])
                if item["chapter_id"] in title_pngs
                else overlays_dir / f"title_{item['chapter_id']}.png"
            )
            if not title.is_file():
                make_chapter_png(item["chapter_title"], title)
            title_pngs[item["chapter_id"]] = title
            title_seconds = min(
                duration,
                item.get("title_frames", tokens["chapter"]["duration_frames"]) / fps,
            )
            title_png = str(title)
            overlays.append(
                {
                    "kind": "image",
                    "type": "chapter",
                    "path": str(title),
                    "start": 0.0,
                    "end": title_seconds,
                }
            )

        caption = overlays_dir / f"{sid}_caption.png"
        make_caption_png(item["narration"], caption)
        overlays.append(
            {
                "kind": "image",
                "type": "caption",
                "path": str(caption),
                "start": 0.0,
                "end": duration,
            }
        )

        segment_out = segments_dir / f"{sid}.mp4"
        _apply_overlays(clean_video, overlays, segment_out, duration, tokens)
        output_segments.append(segment_out)

        segment_records.append(
            {
                "id": sid,
                "clean_video": str(clean_video),
                "clean_sha256": sha256_file(clean_video),
                "final_video": str(segment_out),
                "final_sha256": sha256_file(segment_out),
                "duration_seconds": duration,
                "overlays": overlays,
                "annotations": annotation_records,
                "reframes": reframe_records,
                "cursor": cursor_record,
                "chapter_title_asset": title_png,
                "caption_asset": str(caption),
                "capture_windows": _capture_windows(take, duration),
            }
        )

        start_s = item["start_frame"] / fps
        srt_lines.append(
            f"{len(srt_lines)+1}\n{_srt_stamp(start_s)} --> {_srt_stamp(start_s + duration)}\n{item['narration']}\n"
        )

        voice = voice_by_id[sid]
        padded = work_dir / f"{sid}_padded.wav"
        pad_wav_exact(
            Path(voice["wav"]),
            padded,
            lead_seconds=tokens["audio"]["pre_pad_seconds"],
            total_seconds=duration,
            sample_rate=sample_rate,
            channels=channels,
            sample_width=sample_width,
        )
        padded_wavs.append(padded)
        item["voice_fingerprint"] = render_fingerprint(
            project,
            {**segment, "_chapter": chapter},
            {
                **(voice.get("audio") or {}),
                "duration": voice.get("duration"),
                "wav_sha256": voice.get("wav_sha256"),
            },
        )

    video_list = work_dir / "segments.txt"
    video_list.write_text(
        "\n".join("file '" + str(p.resolve()).replace("'", "'\\''") + "'" for p in output_segments) + "\n",
        encoding="utf-8",
    )
    silent_video = work_dir / "silent.mp4"
    run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", str(video_list), "-c", "copy", str(silent_video)])
    full_wav = render_dir / "完整配音.wav"
    concat_wavs(padded_wavs, full_wav)
    audio_master = _master_audio(full_wav, padded_wavs, tokens)

    out_dir = Path(project["_root"]) / "01_正式成片"
    out_dir.mkdir(exist_ok=True)
    output_name = f"{project['delivery_name']}_{contract['release_id']}.mp4"
    output_mp4 = out_dir / output_name
    if output_mp4.exists():
        output_mp4 = out_dir / f"{project['delivery_name']}_{contract['release_id']}_{render_dir.name}.mp4"
    run_ffmpeg(
        [
            "-y",
            "-i",
            str(silent_video),
            "-i",
            str(full_wav),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(sample_rate),
            "-movflags",
            "+faststart",
            str(output_mp4),
        ]
    )
    srt_path = render_dir / "字幕.srt"
    srt_path.write_text("\n".join(srt_lines), encoding="utf-8-sig")
    timeline_path = render_dir / "timeline.json"
    write_json(timeline_path, timeline)
    voice_manifest_path = render_dir / "voice_manifest.json"
    write_json(voice_manifest_path, voice_manifest)

    render_meta = {
        "schema": 2,
        "release_id": contract["release_id"],
        "project_hash": contract["project_hash"],
        "style_hash": contract["style_hash"],
        "render_name": render_dir.name,
        "rendered_at": now_utc(),
        "output_mp4": str(output_mp4),
        "output_sha256": sha256_file(output_mp4),
        "output_bytes": output_mp4.stat().st_size,
        "full_wav": str(full_wav),
        "full_wav_sha256": sha256_file(full_wav),
        "srt": str(srt_path),
        "srt_sha256": sha256_file(srt_path),
        "timeline": str(timeline_path),
        "timeline_sha256": sha256_file(timeline_path),
        "voice_manifest": str(voice_manifest_path),
        "voice_manifest_sha256": sha256_file(voice_manifest_path),
        "voice_overrides_sha256": voice_overrides_hash(project),
        "total_frames": timeline["total_frames"],
        "total_seconds": timeline["total_seconds"],
        "clean_segments_dir": str(clean_segments_dir),
        "segments": segment_records,
        "segment_videos": [str(p) for p in output_segments],
        "final_voice_requirement": project.get("voice", {}).get("final_voice", "windows"),
        "audio_master": audio_master,
        "review_note_in_final": False,
    }
    render_meta_path = render_dir / "render.json"
    write_json(render_meta_path, render_meta)

    state = load_state(project_value)
    state["render_dir"] = str(render_dir)
    state["output_mp4"] = str(output_mp4)
    state["last_render"] = str(render_meta_path)
    if project.get("voice", {}).get("final_voice") == "jianying":
        state["status"] = "awaiting_voice_replacement"
        save_state(project_value, state, f"render:{render_dir.name}:awaiting_voice_replacement")
    else:
        state["status"] = "rendered"
        save_state(project_value, state, f"render:{render_dir.name}")
    return read_json(render_meta_path)
