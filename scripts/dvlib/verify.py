from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .capture import _take_media_intact
from .common import (
    DVError,
    GateError,
    inside,
    load_project,
    load_state,
    load_tokens,
    now_utc,
    read_json,
    require_master_font,
    save_state,
    sha256_file,
    write_json,
)
from .draft import verify_draft_structure
from .master_style import verify_heading_png_anchor
from .media import (
    black_intervals,
    decode_check,
    extract_frame,
    loudness_r128,
    media_summary,
    run_ffmpeg,
    silence_intervals,
    static_intervals,
    vfr_info,
    video_frame_count,
    wav_dynamics,
    wav_info,
)
from .narrator import voice_overrides_hash
from .project import capture_fingerprint, get_release, render_fingerprint


def _timeline_title_entries(timeline: dict[str, Any], tokens: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten configured heading entries, including legacy single-H2 timelines."""
    default_frames = int(tokens["headings"]["duration_frames"])
    entries: list[dict[str, Any]] = []
    for row in timeline.get("segments") or []:
        raw_titles = row.get("titles")
        if isinstance(raw_titles, list) and raw_titles:
            for item in raw_titles:
                if not isinstance(item, dict):
                    continue
                level = int(item.get("level") or 2)
                kind = str(item.get("kind") or item.get("role") or {1: "heading_1", 2: "chapter", 3: "heading_3"}.get(level, "chapter"))
                entries.append({
                    **item,
                    "level": level,
                    "kind": kind,
                    "role": kind,
                    "segment_id": row.get("id"),
                    "start_seconds": float(row.get("start_seconds", 0.0))
                    + float(item.get("start_frame", 0)) / float(tokens["canvas"]["fps"]),
                    "duration_frames": int(item.get("duration_frames", default_frames)),
                })
        elif row.get("opening_title") and row.get("chapter_title"):
            entries.append({
                "level": 2,
                "kind": "chapter",
                "role": "chapter",
                "text": str(row.get("chapter_title") or ""),
                "segment_id": row.get("id"),
                "start_seconds": float(row.get("start_seconds", 0.0)),
                "duration_frames": int(row.get("title_frames", default_frames)),
            })
    return entries


def _timeline_title_count(timeline: dict[str, Any], tokens: dict[str, Any]) -> int:
    return len(_timeline_title_entries(timeline, tokens))


def _loudness(path: Path) -> dict[str, Any]:
    result = run_ffmpeg(["-i", str(path), "-af", "volumedetect", "-f", "null", "-"], check=False)
    text = result.stderr or result.stdout
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", text)
    peak = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", text)
    return {
        "mean_db": float(mean.group(1)) if mean else None,
        "peak_db": float(peak.group(1)) if peak else None,
    }


def _format_timestamp(seconds: float) -> str:
    minutes = int(seconds // 60)
    rest = seconds - minutes * 60
    return f"{minutes:02d}:{rest:05.2f}"


def _voice_confirmation_valid(
    state: dict[str, Any],
    release_id: str,
    render_dir: Path,
    draft_dir: Path | None,
    draft_manifest_path: Path | None,
) -> bool:
    confirmation = state.get("voice_confirmation")
    if not isinstance(confirmation, dict) or draft_dir is None or draft_manifest_path is None:
        return False
    if not draft_manifest_path.is_file() or not draft_dir.is_dir():
        return False
    return (
        confirmation.get("release_id") == release_id
        and confirmation.get("render_dir") == str(render_dir)
        and confirmation.get("draft_dir") == str(draft_dir)
        and confirmation.get("draft_manifest_sha256") == sha256_file(draft_manifest_path)
        and confirmation.get("alignment_confirmed") is True
    )


def _file_record(project_root: Path, role: str, path: Path | None) -> dict[str, Any]:
    if path is None:
        return {"role": role, "path": None, "exists": False, "bytes": 0, "sha256": None}
    resolved = path.resolve() if path.exists() else path
    exists = path.is_file()
    try:
        relative = resolved.relative_to(project_root.resolve()).as_posix()
    except ValueError:
        relative = str(resolved)
    return {
        "role": role,
        "path": str(resolved),
        "relative_path": relative,
        "exists": exists,
        "bytes": path.stat().st_size if exists else 0,
        "sha256": sha256_file(path) if exists else None,
    }


def _build_contact_sheet(
    frames: list[dict[str, Any]],
    output_path: Path,
    frames_dir: Path,
) -> dict[str, Any]:
    tokens = load_tokens()
    frames_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []
    for index, frame in enumerate(frames, 1):
        target = frames_dir / f"frame_{index:03d}.jpg"
        extract_frame(Path(frame["video"]), float(frame["seconds"]), target)
        extracted.append({**frame, "frame_path": str(target)})
    if not extracted:
        raise DVError("没有可抽取的审片帧")
    cols = 4
    rows = math.ceil(len(extracted) / cols)
    cell_w, cell_h = 480, 270
    label_h = 42
    canvas = Image.new("RGB", (cols * cell_w, rows * (cell_h + label_h)), (20, 27, 41))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype(str(require_master_font()), 20)
    for i, item in enumerate(extracted):
        row, col = divmod(i, cols)
        x = col * cell_w
        y = row * (cell_h + label_h)
        with Image.open(item["frame_path"]) as image:
            thumb = image.convert("RGB").resize((cell_w, cell_h))
            canvas.paste(thumb, (x, y))
        label = (
            f"{_format_timestamp(item['seconds'])} | {item['segment_id']} | "
            f"{item['reason']}"
        )
        if len(label) > 29:
            label = label[:28] + "…"
        draw.text((x + 10, y + cell_h + 8), label, font=font, fill=(247, 213, 138))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=92)
    return {
        "contact_sheet": str(output_path),
        "frames_dir": str(frames_dir),
        "frame_count": len(extracted),
        "frames": extracted,
    }


def _sample_frames(
    timeline: dict[str, Any],
    render_meta: dict[str, Any],
    *,
    max_frames: int,
) -> list[dict[str, Any]]:
    segment_meta = {
        row["id"]: row for row in render_meta.get("segments", []) if isinstance(row, dict)
    }
    candidates: list[dict[str, Any]] = []

    def add_candidate(
        segment_id: str,
        seconds: float,
        reason: str,
        priority: int,
        video: str,
    ) -> None:
        if seconds < 0 or seconds >= float(timeline["total_seconds"]) - 0.03:
            return
        candidates.append(
            {
                "segment_id": segment_id,
                "seconds": round(float(seconds), 3),
                "reason": reason,
                "priority": priority,
                "video": video,
            }
        )

    for item in timeline["segments"]:
        sid = item["id"]
        start = float(item["start_seconds"])
        duration = float(item["duration_seconds"])
        # Sample from the complete cut so every timestamp is in one continuous timeline.
        video = str(render_meta["output_mp4"])
        if item.get("titles") or item.get("opening_title"):
            add_candidate(
                sid,
                start + min(0.8, max(0.1, duration * 0.12)),
                "章节标题",
                1,
                video,
            )
        for ri, reframe in enumerate(item.get("reframes", []), 1):
            reframe_start = start + float(reframe["start_seconds"])
            reframe_duration = float(reframe["duration_seconds"])
            add_candidate(
                sid,
                reframe_start + reframe_duration / 2.0,
                f"再取景{ri}",
                2,
                video,
            )
            if reframe_duration >= 1.2:
                add_candidate(sid, reframe_start + 0.15, f"再取景{ri}入点", 6, video)
                add_candidate(
                    sid,
                    reframe_start + reframe_duration - 0.15,
                    f"再取景{ri}出点",
                    6,
                    video,
                )
        windows = segment_meta.get(sid, {}).get("capture_windows") or []
        for term_index, term in enumerate(item.get("must_show", []), 1):
            matched_window = next(
                (
                    w
                    for w in windows
                    if term in (w.get("matched_must_show") or [])
                ),
                None,
            )
            if matched_window:
                seconds = (
                    start
                    + float(matched_window["start_seconds"])
                    + float(matched_window["duration_seconds"]) / 2.0
                )
            else:
                seconds = start + duration / 2.0
            add_candidate(sid, seconds, f"必看{term_index}:{term}", 3, video)
        add_candidate(sid, start + duration / 2.0, "片段中点", 4, video)
        for ai, ann in enumerate(item.get("annotations", []), 1):
            ann_start = start + float(ann["start_seconds"])
            ann_duration = float(ann["duration_seconds"])
            add_candidate(
                sid,
                ann_start + min(ann_duration / 2.0, 1.5),
                f"重点框{ai}",
                5,
                video,
            )
            if ann_duration >= 0.9:
                add_candidate(sid, ann_start + 0.15, f"重点框{ai}入点", 6, video)
                add_candidate(
                    sid,
                    ann_start + ann_duration - 0.15,
                    f"重点框{ai}出点",
                    6,
                    video,
                )

    # Deduplicate near-identical timestamps while keeping the highest-priority label.
    deduped: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda c: (c["priority"], c["seconds"])):
        if any(
            existing["segment_id"] == candidate["segment_id"]
            and abs(existing["seconds"] - candidate["seconds"]) < 0.25
            for existing in deduped
        ):
            continue
        deduped.append(candidate)
    if len(deduped) <= max_frames:
        return sorted(deduped, key=lambda c: c["seconds"])

    # Keep proof frames (chapter, reframe, must_show, midpoint, annotations) before
    # spending the remaining budget on overlay entry/exit boundaries.
    chosen: list[dict[str, Any]] = []
    for priority in sorted({c["priority"] for c in deduped}):
        group = sorted(
            [c for c in deduped if c["priority"] == priority],
            key=lambda c: c["seconds"],
        )
        slots = max_frames - len(chosen)
        if slots <= 0:
            break
        if len(group) <= slots:
            chosen.extend(group)
        else:
            step = len(group) / slots
            chosen.extend(
                group[min(len(group) - 1, int(i * step))] for i in range(slots)
            )
    return sorted(chosen, key=lambda c: c["seconds"])


def _manual_checklist(
    project: dict[str, Any],
    timeline: dict[str, Any],
    render_meta: dict[str, Any],
    *,
    legacy_sheet: Path,
    checklist_path: Path,
    quality_advisory: dict[str, Any] | None = None,
) -> str:
    lines = [
        f"# {project['title']} 人工验收清单",
        "",
        f"- 发布版本：`{render_meta['release_id']}`",
        f"- 正式成片：`{render_meta['output_mp4']}`",
        f"- 审片联络表：`{legacy_sheet}`",
        f"- 剪映草稿：`{render_meta.get('draft_dir', '请在状态中查看')}`",
        "",
        "## 审阅方法与判定顺序",
        "",
        "- [ ] 冷启动观看：不借助说明，能从开头说出用户任务、关键变化/结果、可见证据细节和下一步。",
        "- [ ] 静音观看：只看画面与字幕仍能重建“起始状态 → 操作 → 结果 → 验证”。",
        "- [ ] 原速完整观看，并在片段切点、重点框与再取景入出点附近抽查；核对无截字、突停、爆音或文字遮挡证据。",
        "- [ ] 在观众实际播放尺寸检查小字可读性；按最早失效环节下结论：重规划 → 重录 → 重剪 → 可交付。",
        "- [ ] 自动扫描只覆盖已实现规则；0 命中不等于业务、构图或表达正确，必须人工通看。",
        "",
        "## 通用门控（必须逐项实际核对）",
        "",
        "- [ ] 从头到尾实际通看成片，无漏讲、误讲、错别字、截断或业务误导。",
        "- [ ] 字幕与配音逐句一致，没有桌面声音、麦克风或游戏杂音。",
        "- [ ] 所有重点框、再取景和合成光标都落在当前画面的正确目标上。",
        "- [ ] 在目标版本剪映中实际打开草稿、播放、检查六条轨道并原生保存。",
        "- [ ] 确认 V1 是干净底轨，字幕/标题/重点框/再取景/光标均在独立叠加轨，A1 可独立替换。",
        "- [ ] 正式导出不包含 T3 审校备注，不包含任何制作规范或修复过程说明。",
        "",
    ]
    advisories = (quality_advisory or {}).get("advisories") or []
    scan_errors = (quality_advisory or {}).get("scan_errors") or []
    if advisories or scan_errors:
        lines.extend([
            "## 自动扫描提示（非阻断，需人工判断）",
            "",
        ])
        for item in advisories:
            lines.append(f"- [ ] {item.get('message') or item.get('code')}")
        for error in scan_errors:
            lines.append(f"- [ ] 自动扫描未完成（非阻断，需人工补看）：{error}")
        lines.extend([
            "",
            "以上提示来自静止、长静音或覆盖矩阵扫描；合理阅读停留可以直接通过，漏操作或空档必须返修。",
            "",
        ])
    lines.extend([
        "## 逐段核对",
        "",
    ])
    render_segments = {
        row["id"]: row for row in render_meta.get("segments", []) if isinstance(row, dict)
    }
    for item in timeline["segments"]:
        stamp = _format_timestamp(float(item["start_seconds"]))
        end_stamp = _format_timestamp(
            float(item["start_seconds"]) + float(item["duration_seconds"])
        )
        lines.append(
            f"### [ ] `{stamp}–{end_stamp}` `{item['id']}` "
            f"({item['chapter_id']} {item['chapter_title'].split('  ', 1)[-1]})"
        )
        lines.append("")
        lines.append(f"- 讲解：{item['narration']}")
        if item.get("must_say"):
            lines.append(f"- 必讲术语：{'、'.join(item['must_say'])}")
        windows = (render_segments.get(item["id"]) or {}).get("capture_windows") or []
        for term in item.get("must_show", []):
            matched = next(
                (
                    w
                    for w in windows
                    if term in (w.get("matched_must_show") or [])
                ),
                None,
            )
            if matched:
                w_start = float(item["start_seconds"]) + float(matched["start_seconds"])
                w_end = w_start + float(matched["duration_seconds"])
                lines.append(
                    f"- [ ] 画面必看：`{term}`（约 `{_format_timestamp(w_start)}–"
                    f"{_format_timestamp(w_end)}`，状态 `{matched.get('label')}`）"
                )
            else:
                lines.append(
                    f"- [ ] 画面必看：`{term}`（录像/人工路线无机器文本窗口，"
                    f"请在该段 `{stamp}–{end_stamp}` 内人工核对）"
                )
        for ai, ann in enumerate(item.get("annotations", []), 1):
            lines.append(
                f"- [ ] 重点框 {ai}：目标 `{ann.get('target') or '未命名'}`，"
                f"开始 `{ann['start_seconds']:.2f}s`，持续 `{ann['duration_seconds']:.2f}s`，"
                f"矩形 `{ann['rect']}`"
            )
        for ri, reframe in enumerate(item.get("reframes", []), 1):
            lines.append(
                f"- [ ] 再取景 {ri}：中心 `{reframe['center']}`，倍率 `{reframe['scale']}x`，"
                f"开始 `{reframe['start_seconds']:.2f}s`，持续 `{reframe['duration_seconds']:.2f}s`"
            )
        if item.get("cursor"):
            lines.append(f"- [ ] 合成光标位置：`{item['cursor']}`")
        if item.get("review_note"):
            lines.append(f"- T3 审校备注（仅编辑参考，不进入成片）：{item['review_note']}")
        lines.append("- [ ] 本段配音清晰、节奏自然，与画面操作同步。")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    checklist_path.write_text(text, encoding="utf-8")
    return text


def _quality_advisory(
    project: dict[str, Any],
    timeline: dict[str, Any],
    mp4: Path,
    verification: dict[str, Any],
) -> dict[str, Any]:
    """Collect non-blocking review hints; never turn them into automatic pass/fail."""
    scan_errors: list[str] = []
    static: list[dict[str, float]] = []
    silence: list[dict[str, float]] = []
    static_min = float(verification.get("static_hint_seconds", 5.0))
    silence_min = float(verification.get("silence_hint_seconds", 5.0))
    try:
        static = static_intervals(mp4, minimum_duration=static_min)
    except Exception as exc:
        scan_errors.append(f"static: {type(exc).__name__}: {exc}")
    try:
        silence = silence_intervals(mp4, minimum_duration=silence_min)
    except Exception as exc:
        scan_errors.append(f"silence: {type(exc).__name__}: {exc}")

    advisories: list[dict[str, Any]] = []
    for item in static:
        advisories.append({
            "code": "long_static_hold",
            "start": item["start"],
            "end": item["end"],
            "duration": item["duration"],
            "message": (
                f"画面连续静止约 {item['duration']:.1f}s"
                f"（{_format_timestamp(item['start'])}–{_format_timestamp(item['end'])}）；"
                "确认是合理阅读停留而非漏操作或卡住。"
            ),
        })
    for item in silence:
        advisories.append({
            "code": "long_silence_gap",
            "start": item["start"],
            "end": item["end"],
            "duration": item["duration"],
            "message": (
                f"音频连续静音约 {item['duration']:.1f}s"
                f"（{_format_timestamp(item['start'])}–{_format_timestamp(item['end'])}）；"
                "确认是有意保留的阅读空档而非漏配、断音或死气。"
            ),
        })
    linked_segments = {
        str(sid)
        for item in project.get("coverage", [])
        if isinstance(item, dict)
        for sid in (item.get("segments") or [])
    }
    for segment in timeline.get("segments", []):
        sid = str(segment.get("id") or "")
        if sid and sid not in linked_segments:
            advisories.append({
                "code": "unmapped_segment",
                "segment_id": sid,
                "message": (
                    f"片段 {sid} 未出现在 coverage 覆盖矩阵中；"
                    "确认它只是纯画面补充，否则补充大纲要求映射。"
                ),
            })
    return {
        "blocking": False,
        "static_min_seconds": static_min,
        "silence_min_seconds": silence_min,
        "static_intervals": static,
        "silence_intervals": silence,
        "advisories": advisories,
        "scan_errors": scan_errors,
        "limit": (
            "自动扫描只报告命中当前规则的现象；画面静止、长静音或 0 命中均不能替代人工判断。"
        ),
    }


def verify_release(project_value: str | Path, release_id: str | None = None) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value, release_id)
    tokens = load_tokens()
    state = load_state(project_value)
    render_dir_raw = state.get("render_dir")
    if not render_dir_raw or not (Path(render_dir_raw) / "render.json").is_file():
        raise GateError("没有可验证的渲染结果，请先执行 render")
    render_dir = Path(render_dir_raw)
    render_meta = read_json(render_dir / "render.json")
    timeline = read_json(render_dir / "timeline.json")
    voice_manifest = read_json(render_dir / "voice_manifest.json")

    mp4 = Path(str(render_meta.get("output_mp4") or ""))
    wav = Path(str(render_meta.get("full_wav") or ""))
    srt = Path(str(render_meta.get("srt") or ""))
    if not mp4.is_file():
        raise GateError(f"成片不存在：{mp4}")
    if not wav.is_file():
        raise GateError(f"完整 WAV 不存在：{wav}")
    if not srt.is_file():
        raise GateError(f"SRT 不存在：{srt}")

    errors: list[str] = []
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    timeline_path = render_dir / "timeline.json"
    voice_manifest_path = render_dir / "voice_manifest.json"
    project_root = Path(project["_root"])
    check(
        "渲染产物路径与哈希清单完整",
        inside(mp4, project_root)
        and inside(wav, render_dir)
        and inside(srt, render_dir)
        and inside(timeline_path, render_dir)
        and inside(voice_manifest_path, render_dir)
        and render_meta.get("timeline_sha256")
        == sha256_file(timeline_path)
        and render_meta.get("voice_manifest_sha256")
        == sha256_file(voice_manifest_path),
        {
            "output_in_project": inside(mp4, project_root),
            "features_in_render_dir": all(
                inside(p, render_dir) for p in (wav, srt, timeline_path, voice_manifest_path)
            ),
            "timeline_hash_match": render_meta.get("timeline_sha256")
            == sha256_file(timeline_path),
            "voice_manifest_hash_match": render_meta.get("voice_manifest_sha256")
            == sha256_file(voice_manifest_path),
        },
    )

    project_segments: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for chapter in project.get("chapters", []):
        for segment in chapter.get("segments", []):
            project_segments.append((chapter, segment))
    timeline_segments = timeline.get("segments") or []
    order_ok = [row.get("id") for row in timeline_segments] == [
        seg.get("id") for _, seg in project_segments
    ]
    content_ok = order_ok
    if order_ok:
        for row, (chapter, segment) in zip(timeline_segments, project_segments):
            if (
                row.get("narration") != segment.get("narration")
                or row.get("chapter_id") != chapter.get("id")
                or row.get("chapter_title") != f"{chapter.get('id')}  {chapter.get('title')}"
            ):
                content_ok = False
                break
    frame_sum = sum(int(row.get("duration_frames", 0)) for row in timeline_segments)
    fps = float(tokens["canvas"]["fps"])
    timeline_frames_ok = (
        timeline.get("release_id") == contract["release_id"]
        and timeline.get("fps") == tokens["canvas"]["fps"]
        and int(timeline.get("total_frames", -1)) == frame_sum
        and abs(float(timeline.get("total_seconds", -1)) - frame_sum / fps) < 1e-6
    )
    check(
        "时间线与冻结项目一致",
        bool(order_ok and content_ok and timeline_frames_ok),
        {
            "segment_order_match": order_ok,
            "narration_and_chapter_match": content_ok,
            "release_match": timeline.get("release_id") == contract["release_id"],
            "fps_match": timeline.get("fps") == tokens["canvas"]["fps"],
            "total_frames": timeline.get("total_frames"),
            "sum_segment_frames": frame_sum,
            "total_seconds": timeline.get("total_seconds"),
        },
    )
    expected_title_entries = _timeline_title_entries(timeline, tokens)
    title_frames_default = int(tokens["headings"]["duration_frames"])
    title_seconds = float(title_frames_default) / float(tokens["canvas"]["fps"])
    max_heading_level = int(tokens["headings"]["max_level"])
    title_segments = [
        row for row in timeline_segments if row.get("titles") or row.get("opening_title")
    ]
    title_schedule_errors: list[str] = []
    title_levels = [int(entry.get("level", 0)) for entry in expected_title_entries]
    if not expected_title_entries:
        title_schedule_errors.append("冻结时间线没有任何标题（T2）")
    if any(level < 1 or level > max_heading_level for level in title_levels):
        title_schedule_errors.append(
            f"标题级别必须为 1 到 {max_heading_level}，实际为 {title_levels}"
        )
    expected_by_segment: dict[str, list[dict[str, Any]]] = {}
    for entry in expected_title_entries:
        expected_by_segment.setdefault(str(entry.get("segment_id") or ""), []).append(entry)
    render_rows_by_id = {
        str(row.get("id")): row
        for row in render_meta.get("segments", [])
        if isinstance(row, dict)
    }
    title_overlay_summary: list[dict[str, Any]] = []
    for row in timeline_segments:
        sid = str(row.get("id") or "")
        raw_titles = row.get("titles") or []
        if len(raw_titles) > 1:
            title_schedule_errors.append(f"{sid} 同时声明了多个标题，T2 会重叠")
        for title_item in raw_titles:
            if int(title_item.get("start_frame", -1)) != 0:
                title_schedule_errors.append(f"{sid} 的标题必须从该段第 0 帧开始")
            if int(title_item.get("duration_frames", -1)) != title_frames_default:
                title_schedule_errors.append(
                    f"{sid} 的标题时长必须固定为 {title_frames_default} 帧"
                )
        expected_for_segment = expected_by_segment.get(sid, [])
        render_row = render_rows_by_id.get(sid) or {}
        actual_overlays = [
            overlay
            for overlay in (render_row.get("overlays") or [])
            if isinstance(overlay, dict) and overlay.get("type") in {"heading", "chapter"}
        ]
        if len(actual_overlays) != len(expected_for_segment):
            title_schedule_errors.append(
                f"{sid} 渲染标题叠加层应为 {len(expected_for_segment)} 个，"
                f"实际为 {len(actual_overlays)} 个"
            )
        for overlay, entry in zip(actual_overlays, expected_for_segment):
            overlay_level = int(overlay.get("level") or 2)
            if overlay_level != int(entry.get("level") or 0):
                title_schedule_errors.append(
                    f"{sid} 渲染标题级别应为 {entry.get('level')}，实际为 {overlay_level}"
                )
            if abs(float(overlay.get("start", -1))) > 1e-6:
                title_schedule_errors.append(f"{sid} 的标题叠加层不是从片段第 0 秒开始")
            if (
                abs(float(overlay.get("end", -1)) - title_seconds) > 1e-3
                or float(overlay.get("end", -1)) > float(row.get("duration_seconds", 0)) + 1e-3
            ):
                title_schedule_errors.append(
                    f"{sid} 的标题叠加层应持续 {title_seconds:.3f}s 且不得超出片段"
                )
            title_overlay_summary.append(
                {
                    "segment_id": sid,
                    "level": overlay_level,
                    "start": float(row.get("start_seconds", 0.0)) + float(overlay.get("start", 0.0)),
                    "end": float(row.get("start_seconds", 0.0)) + float(overlay.get("end", 0.0)),
                }
            )
    intervals = sorted(
        (
            float(entry.get("start_seconds", 0.0)),
            float(entry.get("start_seconds", 0.0))
            + float(entry.get("duration_frames", 0)) / float(tokens["canvas"]["fps"]),
        )
        for entry in expected_title_entries
    )
    for previous, current in zip(intervals, intervals[1:]):
        if current[0] < previous[1] - 1e-6:
            title_schedule_errors.append(
                f"T2 标题时段重叠：{previous} 与 {current}"
            )
    opening_schedule_ok = (
        not title_schedule_errors
        and len(title_overlay_summary) == len(expected_title_entries)
        and len(title_segments) > 0
    )
    check(
        "标题层级、固定时长与显示时段符合规定",
        opening_schedule_ok,
        {
            "title_segments": [row.get("id") for row in title_segments],
            "titles": expected_title_entries,
            "expected_duration_seconds": title_seconds,
            "title_overlays": title_overlay_summary,
            "schedule_errors": title_schedule_errors,
        },
    )
    rendered_title_records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in render_meta.get("segments", []):
        if not isinstance(row, dict):
            continue
        raw_records = row.get("title_overlays")
        if isinstance(raw_records, list) and raw_records:
            for record in raw_records:
                if isinstance(record, dict):
                    rendered_title_records.append((row, record))
        elif row.get("chapter_title_asset"):
            legacy_entry = next(
                (
                    entry
                    for entry in expected_title_entries
                    if entry.get("segment_id") == row.get("id")
                    and int(entry.get("level", 0)) == 2
                ),
                None,
            )
            rendered_title_records.append((
                row,
                {
                    "level": 2,
                    "text": (
                        legacy_entry.get("text")
                        if legacy_entry
                        else row.get("chapter_title")
                    ),
                    "asset": row.get("chapter_title_asset"),
                    "anchor": row.get("chapter_title_anchor"),
                },
            ))
    title_anchor_reports: list[dict[str, Any]] = []
    matched_title_keys: set[tuple[str, int, str]] = set()
    for row, record in rendered_title_records:
        level = int(record.get("level") or 2)
        text = str(record.get("text") or "")
        asset = Path(str(record.get("asset") or ""))
        report = verify_heading_png_anchor(text, level, asset)
        report["segment_id"] = row.get("id")
        report["text"] = text
        stored_anchor = record.get("anchor")
        if isinstance(stored_anchor, dict) and stored_anchor.get("ok") is not True:
            report["ok"] = False
            report.setdefault("errors", []).append("生成时记录的标题锚点报告未通过")
        title_anchor_reports.append(report)
        matched_title_keys.add((str(row.get("id") or ""), level, text))
    expected_title_keys = {
        (str(entry.get("segment_id") or ""), int(entry.get("level") or 0), str(entry.get("text") or ""))
        for entry in expected_title_entries
    }
    check(
        "各级标题贴合固定锚点",
        bool(
            rendered_title_records
            and len(rendered_title_records) == len(expected_title_entries)
            and len(title_anchor_reports) == len(expected_title_entries)
            and all(report.get("ok") is True for report in title_anchor_reports)
            and matched_title_keys == expected_title_keys
        ),
        {
            "rendered_title_segments": [row.get("id") for row, _ in rendered_title_records],
            "expected": expected_title_entries,
            "reports": title_anchor_reports,
        },
    )

    voice_segments_by_id = {
        row.get("id"): row for row in voice_manifest.get("segments", []) if isinstance(row, dict)
    }
    voice_links_ok = voice_manifest.get("release_id") == contract["release_id"]
    voice_rows: list[dict[str, Any]] = []
    for row in timeline_segments:
        v = voice_segments_by_id.get(row.get("id"))
        if not v:
            voice_links_ok = False
            voice_rows.append({"segment": row.get("id"), "ok": False, "reason": "配音清单缺少该段"})
            continue
        wav_path = Path(str(v.get("wav") or ""))
        exists = wav_path.is_file()
        hash_ok = bool(v.get("wav_sha256")) and exists and sha256_file(wav_path) == v.get("wav_sha256")
        link_ok = (
            row.get("voice_wav") == str(wav_path)
            and abs(float(row.get("voice_duration", -1)) - float(v.get("duration", -2))) < 1e-6
            and hash_ok
        )
        if not link_ok:
            voice_links_ok = False
        voice_rows.append(
            {
                "segment": row.get("id"),
                "ok": link_ok,
                "wav": str(wav_path),
                "exists": exists,
                "hash_ok": hash_ok,
            }
        )
    check("配音清单与时间线素材哈希一致", voice_links_ok, voice_rows)
    check(
        "配音覆盖状态与渲染一致",
        render_meta.get("voice_overrides_sha256") == voice_overrides_hash(project),
        {
            "render_recorded": render_meta.get("voice_overrides_sha256"),
            "current": voice_overrides_hash(project),
        },
    )

    check(
        "渲染归属活动版本",
        state.get("active_release") == contract["release_id"],
        {
            "active_release": state.get("active_release"),
            "verified_release": contract["release_id"],
        },
    )
    check(
        "渲染清单与冻结版本一致",
        render_meta.get("release_id") == contract["release_id"]
        and render_meta.get("project_hash") == contract["project_hash"]
        and render_meta.get("style_hash") == contract["style_hash"],
        {
            "render_release": render_meta.get("release_id"),
            "expected_release": contract["release_id"],
            "project_hash_match": render_meta.get("project_hash") == contract["project_hash"],
            "style_hash_match": render_meta.get("style_hash") == contract["style_hash"],
        },
    )
    check(
        "渲染目录归属当前发布版本",
        inside(render_dir, release_dir),
        {"render_dir": str(render_dir), "release_dir": str(release_dir)},
    )
    recorded_output_hash = render_meta.get("output_sha256")
    actual_output_hash = sha256_file(mp4)
    check(
        "成片哈希一致",
        bool(recorded_output_hash) and actual_output_hash == recorded_output_hash,
        {"recorded": recorded_output_hash, "actual": actual_output_hash},
    )
    wav_hash = render_meta.get("full_wav_sha256")
    check(
        "完整 WAV 哈希一致",
        bool(wav_hash) and sha256_file(wav) == wav_hash,
        {"recorded": wav_hash, "actual": sha256_file(wav)},
    )
    srt_hash = render_meta.get("srt_sha256")
    check(
        "SRT 哈希一致",
        bool(srt_hash) and sha256_file(srt) == srt_hash,
        {"recorded": srt_hash, "actual": sha256_file(srt)},
    )

    summary = media_summary(mp4)
    canvas = tokens["canvas"]
    verification = tokens["verification"]
    check(
        "输出分辨率",
        summary["width"] == canvas["width"] and summary["height"] == canvas["height"],
        f"{summary['width']}×{summary['height']}",
    )
    check(
        "输出帧率",
        summary["fps"] is not None and abs(summary["fps"] - float(canvas["fps"])) < 0.05,
        summary["fps"],
    )
    check("视频编码", summary["video_codec"] == "h264", summary["video_codec"])
    check("像素格式", summary["pix_fmt"] == "yuv420p", summary["pix_fmt"])
    check("色彩范围", summary["color_range"] == canvas["color_range"], summary["color_range"])
    check("色彩空间", summary["color_space"] == canvas["color_space"], summary["color_space"])
    check("画面旋转", abs(float(summary.get("rotation") or 0.0)) < 0.01, summary.get("rotation"))
    check("音频编码", summary["audio_codec"] is not None and "aac" in summary["audio_codec"], summary["audio_codec"])
    check(
        "视频音频参数",
        summary["sample_rate"] == 48000 and str(summary.get("audio_channels") or "").lower() == "stereo",
        {
            "sample_rate": summary.get("sample_rate"),
            "audio_channels": summary.get("audio_channels"),
        },
    )
    check(
        "流结构为单视频单音频",
        summary.get("video_streams") == 1
        and summary.get("audio_streams") == 1
        and summary.get("subtitle_streams") == 0
        and summary.get("other_streams") == 0,
        {
            "video_streams": summary.get("video_streams"),
            "audio_streams": summary.get("audio_streams"),
            "subtitle_streams": summary.get("subtitle_streams"),
            "other_streams": summary.get("other_streams"),
        },
    )
    expected_duration = float(timeline["total_seconds"])
    check(
        "成片时长",
        summary["duration"] is not None and abs(summary["duration"] - expected_duration) <= 0.25,
        {"actual": summary["duration"], "expected": expected_duration},
    )
    actual_frames = video_frame_count(mp4)
    check(
        "总帧数精确匹配",
        actual_frames is not None and actual_frames == int(timeline["total_frames"]),
        {"actual_frames": actual_frames, "expected_frames": timeline["total_frames"]},
    )
    target_duration = project.get("target_duration_seconds")
    if target_duration is not None:
        tolerance = float(tokens["delivery"]["duration_tolerance_ratio"])
        lower = float(target_duration) * (1 - tolerance)
        upper = float(target_duration) * (1 + tolerance)
        check(
            "目标总时长",
            lower <= expected_duration <= upper,
            {
                "target_seconds": target_duration,
                "allowed_range": [round(lower, 2), round(upper, 2)],
                "actual_seconds": round(expected_duration, 2),
            },
        )
    try:
        decode_check(mp4)
        check("完整解码", True, "FFmpeg 全片解码无错误")
    except Exception as exc:
        check("完整解码", False, str(exc))

    vfr = vfr_info(mp4)
    check(
        "恒定帧率（CFR）",
        vfr.get("variable") is False and vfr.get("ratio") is not None,
        vfr,
    )
    black = black_intervals(mp4, minimum_duration=float(verification["black_duration_seconds"]))
    check(
        "无异常黑屏区间",
        len(black) == 0,
        black or "未检测到超过门限的黑屏区间",
    )

    wav_meta = wav_info(wav)
    audio = tokens["audio"]
    check(
        "WAV 参数",
        wav_meta["sample_rate"] == audio["sample_rate"]
        and wav_meta["channels"] == audio["channels"]
        and wav_meta["sample_width"] == audio["sample_width_bytes"],
        wav_meta,
    )
    check("WAV 时长", abs(float(wav_meta["duration"]) - expected_duration) <= 0.05, wav_meta["duration"])
    loud_legacy = _loudness(wav)
    check(
        "配音非静音且不削波",
        loud_legacy["mean_db"] is not None
        and loud_legacy["mean_db"] > -45
        and loud_legacy["peak_db"] is not None
        and loud_legacy["peak_db"] <= -0.1,
        loud_legacy,
    )
    r128_wav = loudness_r128(wav)
    r128_mp4 = loudness_r128(mp4)
    min_lufs = float(verification["audio_min_lufs"])
    max_lufs = float(verification["audio_max_lufs"])
    max_tp = float(verification["audio_max_true_peak_db"])
    check(
        "R128 响度范围（WAV）",
        r128_wav["integrated_lufs"] is not None
        and min_lufs <= r128_wav["integrated_lufs"] <= max_lufs,
        {"value": r128_wav["integrated_lufs"], "allowed": [min_lufs, max_lufs]},
    )
    check(
        "R128 真峰值（WAV）",
        r128_wav["true_peak_db"] is not None and r128_wav["true_peak_db"] <= max_tp,
        {"value": r128_wav["true_peak_db"], "allowed_max": max_tp},
    )
    check(
        "R128 响度范围（成片 AAC）",
        r128_mp4["integrated_lufs"] is not None
        and min_lufs <= r128_mp4["integrated_lufs"] <= max_lufs,
        {"value": r128_mp4["integrated_lufs"], "allowed": [min_lufs, max_lufs]},
    )
    check(
        "R128 真峰值（成片 AAC）",
        r128_mp4["true_peak_db"] is not None and r128_mp4["true_peak_db"] <= max_tp,
        {"value": r128_mp4["true_peak_db"], "allowed_max": max_tp},
    )
    silent_segments = []
    for row in timeline_segments:
        v = voice_segments_by_id.get(row.get("id")) or {}
        wav_path = Path(str(v.get("wav") or ""))
        if not wav_path.is_file():
            silent_segments.append({"segment": row.get("id"), "reason": "WAV 不存在"})
            continue
        dynamics = wav_dynamics(wav_path)
        if dynamics.get("silent") is not False:
            silent_segments.append({"segment": row.get("id"), **dynamics})
    check(
        "各段配音非静音",
        not silent_segments,
        silent_segments or "全部 segment 的 WAV 均有正常语音信号",
    )

    segments_by_id = {s["id"]: s for s in timeline["segments"]}
    coverage_rows = []
    for item in project.get("coverage", []):
        matched_ids = [
            sid
            for sid in item["segments"]
            if sid in segments_by_id and item["keyword"] in segments_by_id[sid]["narration"]
        ]
        coverage_rows.append(
            {
                "topic": item["topic"],
                "keyword": item["keyword"],
                "segments": item["segments"],
                "matched_segments": matched_ids,
                "ok": bool(matched_ids),
            }
        )
    check("大纲覆盖矩阵", all(r["ok"] for r in coverage_rows), coverage_rows)
    must_say_failures = []
    for item in timeline["segments"]:
        for term in item.get("must_say", []):
            if term not in item["narration"]:
                must_say_failures.append({"segment": item["id"], "term": term})
    check("必讲术语", not must_say_failures, must_say_failures or "全部命中")

    provenance = []
    root = Path(project["_root"])
    clean_segments_dir = Path(str(render_meta.get("clean_segments_dir") or ""))
    render_segments = {
        row["id"]: row for row in render_meta.get("segments", []) if isinstance(row, dict)
    }
    segment_videos = [Path(str(p)) for p in (render_meta.get("segment_videos") or [])]
    expected_final_paths = [
        Path(str(render_segments.get(s["id"], {}).get("final_video") or ""))
        for chapter in project["chapters"]
        for s in chapter["segments"]
    ]
    check(
        "合成段清单与顺序一致",
        len(segment_videos) == len(expected_final_paths)
        and all(
            path.is_file() and inside(path, render_dir) and p == expected
            for path, expected in zip(segment_videos, expected_final_paths)
            for p in [path.resolve()]
        ),
        {
            "declared": [str(p) for p in segment_videos],
            "expected": [str(p) for p in expected_final_paths],
        },
    )
    clean_checks = []
    fingerprint_checks = []
    for chapter in project["chapters"]:
        for segment in chapter["segments"]:
            sid = segment["id"]
            voice_row = voice_segments_by_id.get(sid) or {}
            timeline_row = segments_by_id.get(sid) or {}
            expected_render_fp = render_fingerprint(
                project,
                {**segment, "_chapter": chapter},
                {
                    **(voice_row.get("audio") or {}),
                    "duration": voice_row.get("duration"),
                    "wav_sha256": voice_row.get("wav_sha256"),
                },
            )
            fingerprint_checks.append(
                {
                    "segment": sid,
                    "ok": timeline_row.get("voice_fingerprint") == expected_render_fp,
                    "recorded": timeline_row.get("voice_fingerprint"),
                    "expected": expected_render_fp,
                }
            )
            pointer_path = root / ".demo-video" / "accepted" / sid / "current.json"
            if not pointer_path.is_file():
                provenance.append({"segment": sid, "ok": False, "reason": "缺少 accepted take"})
                continue
            pointer = read_json(pointer_path)
            take_path = Path(pointer["take_dir"]) / "take.json"
            take = read_json(take_path) if take_path.is_file() else {}
            intact = _take_media_intact(take) if take else False
            ok = (
                take.get("status") == "accepted"
                and take.get("capture_fingerprint") == capture_fingerprint(project, segment)
                and intact
            )
            provenance.append(
                {
                    "segment": sid,
                    "ok": ok,
                    "take_id": take.get("take_id"),
                    "take_dir": pointer.get("take_dir"),
                    "media_intact": intact,
                }
            )
            seg_meta = render_segments.get(sid)
            if not seg_meta:
                clean_checks.append({"segment": sid, "ok": False, "reason": "render.json 缺少该段"})
                continue
            clean_path = Path(str(seg_meta.get("clean_video") or ""))
            final_path = Path(str(seg_meta.get("final_video") or ""))
            clean_hash = sha256_file(clean_path) if clean_path.is_file() else None
            final_hash = sha256_file(final_path) if final_path.is_file() else None
            clean_ok = (
                clean_path.is_file()
                and final_path.is_file()
                and clean_segments_dir.is_dir()
                and inside(clean_path, clean_segments_dir)
                and inside(clean_path, render_dir)
                and clean_hash != final_hash
                and seg_meta.get("clean_sha256") == clean_hash
                and seg_meta.get("final_sha256") == final_hash
            )
            clean_checks.append(
                {
                    "segment": sid,
                    "ok": clean_ok,
                    "clean_video": str(clean_path),
                    "clean_sha256": clean_hash,
                    "final_video": str(final_path),
                    "final_sha256": final_hash,
                    "final_differs_from_clean": (
                        clean_path.is_file()
                        and final_path.is_file()
                        and sha256_file(clean_path) != sha256_file(final_path)
                    ),
                }
            )
    check("素材来源与版本匹配", all(p["ok"] for p in provenance), provenance)
    check(
        "时间线渲染指纹与当前项目一致",
        all(c["ok"] for c in fingerprint_checks),
        fingerprint_checks,
    )
    check("干净底轨与合成段分层", all(c["ok"] for c in clean_checks), clean_checks)

    draft_summary = None
    draft_manifest_sha = None
    draft_checks: list[dict[str, Any]] = []
    draft_dir_raw = state.get("draft_dir")
    draft_dir = Path(draft_dir_raw) if draft_dir_raw else None
    draft_manifest_path = (
        draft_dir / "demo_video_draft_manifest.json"
        if draft_dir is not None
        else None
    )
    if draft_dir is None or not draft_dir.is_dir() or draft_manifest_path is None or not draft_manifest_path.is_file():
        check("剪映草稿门控", False, "尚未生成剪映草稿，或草稿目录/manifest 不存在；请先执行 draft")
    else:
        try:
            draft_summary = read_json(draft_manifest_path)
        except Exception as exc:
            check("剪映草稿 manifest 可读", False, str(exc))
            draft_summary = None
        if draft_summary is not None:
            draft_manifest_sha = sha256_file(draft_manifest_path)
            check(
                "剪映草稿版本与渲染匹配",
                draft_summary.get("release_id") == contract["release_id"]
                and draft_summary.get("project_hash") == contract["project_hash"]
                and draft_summary.get("style_hash") == contract["style_hash"]
                and draft_summary.get("render_dir") == str(render_dir)
                and draft_summary.get("render_report_sha256")
                == sha256_file(render_dir / "render.json"),
                {
                    "draft_release": draft_summary.get("release_id"),
                    "draft_render_dir": draft_summary.get("render_dir"),
                    "render_dir": str(render_dir),
                },
            )
            manifest_counts = {
                str(t.get("name")): int(t.get("segments", 0))
                for t in (draft_summary.get("tracks") or [])
                if isinstance(t, dict)
            }
            track_names = tokens["tracks"]
            fixed_counts = {
                "V1": len(timeline["segments"]),
                "T1": len(timeline["segments"]),
                "T2": _timeline_title_count(timeline, tokens),
                "T3": sum(1 for s in timeline["segments"] if s.get("review_note")),
                "A1": len(timeline["segments"]),
            }
            fixed_ok = all(
                manifest_counts.get(track_names[key]) == expected
                for key, expected in fixed_counts.items()
            )
            reframe_total = sum(
                len((render_segments.get(s["id"]) or {}).get("reframes") or [])
                for s in timeline["segments"]
            )
            v2_min = reframe_total + sum(
                1
                for s in timeline["segments"]
                if s.get("annotations") or s.get("cursor")
            )
            v2_assets = draft_summary.get("v2_overlay_assets") or []
            reframe_assets_ok = (
                sum(1 for row in v2_assets if row.get("kind") == "reframe") == reframe_total
            )
            check(
                "剪映草稿轨道数量与时间线一致",
                fixed_ok
                and manifest_counts.get(track_names["V2"], 0) >= v2_min
                and reframe_assets_ok,
                {
                    "expected_fixed": fixed_counts,
                    "manifest_counts": manifest_counts,
                    "minimum_v2": v2_min,
                    "reframe_assets_expected": reframe_total,
                    "track_names": track_names,
                },
            )
            reframe_policy_errors: list[str] = []
            min_scale = float(tokens["reframe"]["minimum_scale"])
            max_scale = float(tokens["reframe"]["maximum_scale"])
            max_duration = float(tokens["reframe"]["maximum_duration_seconds"])
            project_segments = {
                str(segment.get("id")): segment
                for chapter in project.get("chapters", [])
                for segment in chapter.get("segments", [])
            }
            if reframe_total > 0 and project.get("reframe_enabled") is not True:
                reframe_policy_errors.append(
                    "时间线包含再取景，但项目未显式设置 reframe_enabled: true"
                )
            reframed_segment_count = 0
            for s in timeline["segments"]:
                source_segment = project_segments.get(str(s["id"]), {})
                if (source_segment.get("reframes") or []):
                    reframed_segment_count += 1
                for ri, row in enumerate((render_segments.get(s["id"]) or {}).get("reframes") or [], 1):
                    scale = float(row.get("scale", 0))
                    if scale > max_scale + 1e-9 or scale < min_scale - 1e-9:
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景 {ri} 倍率 {row.get('scale')} 不在 "
                            f"{min_scale} 到 {max_scale} 之间"
                        )
                    if float(row.get("duration_seconds", 0)) > max_duration + 1e-9:
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景 {ri} 时长 {row.get('duration_seconds')} 超过 {max_duration}s"
                        )
                    target_type = str(source_segment.get("reframe_target_type") or "").lower()
                    if (
                        target_type in set(tokens["reframe"]["forbidden_target_types"])
                        or target_type not in set(tokens["reframe"]["allowed_target_types"])
                    ):
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景 {ri} 的目标类型 {target_type!r} 被禁止或未批准"
                        )
                    context_rect = source_segment.get("reframe_context_rect")
                    crop = row.get("crop") or {}
                    if not (
                        isinstance(context_rect, list)
                        and len(context_rect) == 4
                        and all(isinstance(v, (int, float)) for v in context_rect)
                    ):
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景 {ri} 缺少 reframe_context_rect"
                        )
                    elif not all(k in crop for k in ("x", "y", "width", "height")):
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景 {ri} 的渲染记录缺少裁切区域"
                        )
                    else:
                        cx, cy, cw, ch = (float(v) for v in context_rect)
                        crop_x = float(crop["x"])
                        crop_y = float(crop["y"])
                        crop_w = float(crop["width"])
                        crop_h = float(crop["height"])
                        if not (
                            cx >= crop_x
                            and cy >= crop_y
                            and cx + cw <= crop_x + crop_w
                            and cy + ch <= crop_y + crop_h
                        ):
                            reframe_policy_errors.append(
                                f"{s['id']} 再取景 {ri} 将必要上下文裁出画面"
                            )
                if s.get("reframes"):
                    if float(s.get("duration_seconds", 0)) > 0 and any(
                        float(r.get("start_seconds", 99)) <= 0.5
                        and float(r.get("duration_seconds", 0)) >= float(s["duration_seconds"]) - 0.5
                        for r in s["reframes"]
                    ):
                        reframe_policy_errors.append(
                            f"{s['id']} 再取景从 0.5s 内开始并覆盖整段"
                        )
            max_ratio = float(tokens["reframe"].get("max_project_segment_ratio", 0.25))
            if timeline["segments"] and reframed_segment_count / len(timeline["segments"]) > max_ratio + 1e-9:
                reframe_policy_errors.append(
                    f"再取景覆盖 {reframed_segment_count}/{len(timeline['segments'])} 段，超过项目比例上限 {max_ratio:.0%}"
                )
            if reframe_total == 0:
                bad_v2_reframe = [
                    row.get("resource")
                    for row in v2_assets
                    if row.get("kind") == "reframe" or "reframe" in Path(str(row.get("resource") or "")).name
                ]
                if bad_v2_reframe:
                    reframe_policy_errors.append(f"时间线无再取景但 V2 含 reframe 素材：{bad_v2_reframe}")
            check(
                "再取景策略与上下文门控",
                not reframe_policy_errors,
                reframe_policy_errors or {
                    "reframe_total": reframe_total,
                    "maximum_scale": max_scale,
                    "maximum_duration_seconds": max_duration,
                },
            )
            check(
                "剪映草稿素材均在草稿目录且存在",
                draft_summary.get("all_materials_inside_and_exist") is True,
                {
                    "materials": draft_summary.get("materials"),
                    "tracks": draft_summary.get("tracks"),
                },
            )
            check(
                "V1 使用干净底轨而非烧录成片",
                draft_summary.get("v1_clean_verified") is True,
                draft_summary.get("v1_clean_assets"),
            )
            v1_assets = draft_summary.get("v1_clean_assets") or []
            expected_clean: dict[str, str] = {}
            for row in v1_assets:
                resource = Path(str(row.get("resource") or ""))
                clean_source = Path(str(row.get("clean_source") or ""))
                ok = (
                    resource.is_file()
                    and clean_source.is_file()
                    and inside(resource, draft_dir)
                    and row.get("resource_sha256") == sha256_file(resource)
                    and row.get("clean_sha256") == sha256_file(clean_source)
                    and sha256_file(resource) == sha256_file(clean_source)
                )
                draft_checks.append(
                    {
                        "segment": row.get("segment_id"),
                        "role": "v1_clean",
                        "ok": ok,
                        "resource": str(resource),
                        "clean_source": str(clean_source),
                    }
                )
                expected_clean[resource.name] = row.get("clean_sha256")
            for row in draft_summary.get("v2_overlay_assets") or []:
                resource = Path(str(row.get("resource") or ""))
                ok = (
                    resource.is_file()
                    and inside(resource, draft_dir)
                    and row.get("sha256") == sha256_file(resource)
                )
                draft_checks.append(
                    {
                        "segment": row.get("segment_id"),
                        "role": f"v2_{row.get('kind')}",
                        "ok": ok,
                        "resource": str(resource),
                    }
                )
            check("剪映草稿全部资源哈希与位置", all(r["ok"] for r in draft_checks), draft_checks)

            structural = None
            encrypted = False
            structural_error = None
            expected_counts = draft_summary.get("expected_track_counts")
            if not isinstance(expected_counts, dict) or not expected_counts:
                expected_counts = {
                    "V1": len(timeline["segments"]),
                    "V2": manifest_counts.get(track_names["V2"], 0),
                    "T1": len(timeline["segments"]),
                    "T2": _timeline_title_count(timeline, tokens),
                    "T3": fixed_counts["T3"],
                    "A1": len(timeline["segments"]),
                }
            heading_text_roles = {
                str(entry.get("text") or ""): str(entry.get("role") or entry.get("kind") or "")
                for entry in expected_title_entries
            }
            try:
                structural = verify_draft_structure(
                    draft_dir,
                    expected_clean=expected_clean,
                    expected_counts=expected_counts,
                    expected_reframes=reframe_total,
                    verify_master_style=True,
                    heading_text_roles=heading_text_roles,
                )
            except (UnicodeDecodeError, json.JSONDecodeError):
                encrypted = True
            except GateError as exc:
                structural_error = str(exc)
            if structural_error:
                check("剪映草稿六轨与素材结构", False, structural_error)
            elif encrypted:
                check(
                    "剪映草稿六轨与素材结构",
                    True,
                    "草稿已被剪映加密保存；沿用生成时 manifest 的结构校验，仅复核资源仍在草稿目录内",
                )
            else:
                check(
                    "剪映草稿六轨与素材结构",
                    structural is not None and structural.get("all_materials_inside_and_exist") is True,
                    structural,
                )
            master_style_summary = (
                (structural or {}).get("master_style")
                or draft_summary.get("master_style_verification")
            )
            master_roles = (master_style_summary or {}).get("roles") or {}
            expected_title_count = _timeline_title_count(timeline, tokens)
            heading_checked = sum(
                int((master_roles.get(role_name) or {}).get("checked_segments", 0))
                for role_name in ("heading_1", "chapter", "heading_3")
            )
            heading_roles_ok = all(
                (master_roles.get(role_name) or {}).get("ok") is True
                for role_name in ("heading_1", "chapter", "heading_3")
            )
            master_style_ok = (
                isinstance(master_style_summary, dict)
                and master_style_summary.get("ok") is True
                and (master_roles.get("subtitle") or {}).get("checked_segments", 0) > 0
                and heading_roles_ok
                and heading_checked == expected_title_count
            )
            check(
                "剪映草稿继承锁定母版样式",
                master_style_ok,
                {
                    "profile": (master_style_summary or {}).get("profile"),
                    "roles": master_roles,
                    "errors": (master_style_summary or {}).get("errors"),
                },
            )
            draft_summary = {
                **(draft_summary or {}),
                "encrypted_after_native_save": encrypted,
                "structure_recheck": "manifest_only" if encrypted else "full",
            }

    final_voice = project.get("voice", {}).get("final_voice", "windows")
    voice_actual_names = sorted(
        {v.get("audio", {}).get("name", "") for v in voice_manifest.get("segments", [])}
    )
    windows_voice_segments = [
        v.get("id")
        for v in voice_manifest.get("segments", [])
        if (v.get("audio") or {}).get("provider") == "windows"
    ]
    actual_audio_segments = [
        v.get("id")
        for v in voice_manifest.get("segments", [])
        if v.get("timing_source") == "actual_audio"
    ]
    programmatic_final_video_provisional = False
    if final_voice == "jianying":
        confirmed = _voice_confirmation_valid(
            state,
            contract["release_id"],
            render_dir,
            draft_dir,
            draft_manifest_path,
        )
        programmatic_final_video_provisional = confirmed and bool(windows_voice_segments)
        # Check timing_source: only when voice bridge was actually used (mapping exists).
        overrides_path = root / ".demo-video" / "voice_overrides.json"
        mapping_path = root / ".demo-video" / "voice_mapping.json"
        mapping_sha = None
        overrides_sha = voice_overrides_hash(project)
        bridge_used = mapping_path.is_file()
        non_actual: list[str | str] = []
        if bridge_used:
            non_actual = [
                v.get("id")
                for v in voice_manifest.get("segments", [])
                if v.get("timing_source") != "actual_audio"
            ]
            mapping_sha = sha256_file(mapping_path)
            if overrides_path.is_file():
                overrides_payload = read_json(overrides_path)
                if overrides_payload.get("mapping_sha256") != mapping_sha:
                    non_actual.append(
                        "映射哈希不一致（overrides.mapping_sha256 != voice_mapping.json）"
                    )
        voice_gate = {
            "required": "剪映内指定音色",
            "provisional_voice": voice_actual_names,
            "manual_confirmation_required": True,
            "confirmed": confirmed,
            "confirmation": state.get("voice_confirmation"),
            "windows_voice_segments_remaining": windows_voice_segments,
            "actual_audio_segments": actual_audio_segments,
            "non_actual_audio_segments": non_actual,
            "mapping_sha256": mapping_sha,
            "overrides_sha256": overrides_sha,
            "programmatic_final_video_provisional": programmatic_final_video_provisional,
            "final_export_note": (
                "程序化成片仍是默认 TTS 参考骨架；音视频与字幕最终对齐，"
                "须在剪映中手动完成并从剪映草稿导出（导出前禁用 T3）。"
                if programmatic_final_video_provisional
                else "程序化成片已使用导入后的终版配音，但音视频与字幕"
                "最终对齐仍须在剪映中手动完成并确认。"
            ),
        }
        if bridge_used:
            check(
                "剪映音色已导入",
                not non_actual,
                f"仍有 {len(non_actual)} 段不是 actual_audio 计时："
                f"{', '.join(non_actual[:5])}"
                if non_actual
                else "全部段均使用导入的剪映终版音色，按实际音频时长计时",
            )
        check(
            "终版音色门控",
            confirmed or (bridge_used and not non_actual),
            "当前 A1 是 Windows 默认音色；须由用户在剪映手动替换、保存并执行 native-voice-confirm"
            if not (confirmed or (bridge_used and not non_actual))
            else (
                "用户已确认在当前草稿替换、保存并手动对齐；程序化 MP4 仍为预览，"
                "终版须从剪映导出并手动核对对齐"
                if programmatic_final_video_provisional
                else "用户已确认替换、保存与手动对齐，程序化成片已使用"
                "导入的终版配音，但最终对齐仍以剪映手动核对为准"
            ),
        )
    else:
        voice_gate = {
            "required": "Windows 内置 TTS",
            "actual": voice_actual_names,
            "manual_confirmation_required": False,
            "confirmed": all(voice_actual_names),
        }
        check("终版音色门控", all(voice_actual_names), voice_actual_names)

    quality_advisory = _quality_advisory(project, timeline, mp4, verification)

    report_dir = release_dir / "verification"
    report_dir.mkdir(exist_ok=True)
    report_index = len(list(report_dir.glob("verify-*.json"))) + 1
    report_path = report_dir / f"verify-{report_index:02d}.json"
    contact_sheet_path = report_dir / f"contact_sheet-{report_index:02d}.jpg"
    contact_sheet_latest = report_dir / "contact_sheet.jpg"
    checklist_versioned = report_dir / f"人工验收清单-{report_index:02d}.md"
    checklist_latest = report_dir / "人工验收清单.md"
    frames_dir = report_dir / f"frames-{report_index:02d}"

    contact_info = None
    try:
        sampled = _sample_frames(
            timeline,
            render_meta,
            max_frames=int(verification["contact_sheet_max_frames"]),
        )
        contact_info = _build_contact_sheet(sampled, contact_sheet_path, frames_dir)
        contact_sheet_latest.write_bytes(contact_sheet_path.read_bytes())
        check("审片联络表", contact_sheet_path.is_file(), contact_info)
    except Exception as exc:
        check("审片联络表", False, str(exc))

    render_meta_with_draft = {**render_meta, "draft_dir": str(draft_dir) if draft_dir else None}
    checklist_text = _manual_checklist(
        project,
        timeline,
        render_meta_with_draft,
        legacy_sheet=contact_sheet_latest,
        checklist_path=checklist_versioned,
        quality_advisory=quality_advisory,
    )
    checklist_latest.write_text(checklist_text, encoding="utf-8")

    report = {
        "schema": 2,
        "release_id": contract["release_id"],
        "verified_at": now_utc(),
        "automated_pass": not errors,
        "errors": errors,
        "checks": checks,
        "coverage": coverage_rows,
        "provenance": provenance,
        "voice_gate": voice_gate,
        "media": summary,
        "vfr": vfr,
        "black_intervals": black,
        "static_intervals": quality_advisory["static_intervals"],
        "silence_intervals": quality_advisory["silence_intervals"],
        "quality_advisories": quality_advisory["advisories"],
        "quality_advisory": quality_advisory,
        "loudness": {
            "volumedetect": loud_legacy,
            "r128_wav": r128_wav,
            "r128_mp4": r128_mp4,
        },
        "render": {
            "render_dir": str(render_dir),
            "render_name": render_meta.get("render_name"),
            "output_mp4": str(mp4),
            "output_sha256": actual_output_hash,
            "clean_segments_dir": str(clean_segments_dir),
        },
        "draft": draft_summary,
        "draft_manifest_sha256": draft_manifest_sha,
        "programmatic_final_video_provisional": programmatic_final_video_provisional,
        "contact_sheet": str(contact_sheet_path) if contact_sheet_path.is_file() else None,
        "contact_sheet_latest": str(contact_sheet_latest) if contact_sheet_latest.is_file() else None,
        "checklist_path": str(checklist_latest),
        "checklist_versioned": str(checklist_versioned),
        "manual_review_required": True,
        "manual_review_note": (
            "自动报告只验证媒体规格、时序、术语映射、素材/版本来源、草稿分层和音色门控。"
            "自动扫描 0 命中不等于内容正确；必须由审阅人冷启动、静音、原速通看联络表/成片，"
            "并在目标版本剪映中实际打开、播放、手动对齐音视频与字幕、原生保存草稿后，"
            "才能执行 approve-final。"
        ),
    }
    report["report_path"] = str(report_path)
    write_json(report_path, report)

    if report["automated_pass"]:
        state["status"] = "verified_auto"
        state["last_verify"] = str(report_path)
        state["last_contact_sheet"] = str(contact_sheet_latest)
        save_state(project_value, state, f"verify:pass:{report_path.name}")
    else:
        state["status"] = "verify_failed"
        state["last_verify"] = str(report_path)
        state["last_contact_sheet"] = str(contact_sheet_latest)
        save_state(project_value, state, f"verify:fail:{report_path.name}")
    return report


def confirm_native_voice(project_value: str | Path, confirmed_by: str) -> dict[str, Any]:
    contract, project, _release_dir = get_release(project_value)
    if project.get("voice", {}).get("final_voice") != "jianying":
        raise GateError("当前项目终版音色不是剪映音色，无需人工确认替换")
    state = load_state(project_value)
    if state.get("active_release") != contract["release_id"]:
        raise GateError("活动发布版本与项目状态不一致，不能确认音色替换")
    render_dir_raw = state.get("render_dir")
    if not render_dir_raw or not Path(render_dir_raw).is_dir():
        raise GateError("还没有当前版本的渲染结果")
    draft_dir_raw = state.get("draft_dir")
    if not draft_dir_raw or not Path(draft_dir_raw).is_dir():
        raise GateError("还没有生成可替换的剪映草稿")
    draft_dir = Path(draft_dir_raw)
    draft_manifest_path = draft_dir / "demo_video_draft_manifest.json"
    if not draft_manifest_path.is_file():
        raise GateError("剪映草稿 manifest 不存在，请先执行 draft")
    manifest = read_json(draft_manifest_path)
    if (
        manifest.get("release_id") != contract["release_id"]
        or manifest.get("render_dir") != str(render_dir_raw)
    ):
        raise GateError("当前草稿与活动渲染版本不匹配，请重新生成草稿后再替换音色")
    if not confirmed_by.strip():
        raise GateError("必须填写确认人")
    state["status"] = "native_voice_confirmed"
    state["voice_confirmation"] = {
        "confirmed_by": confirmed_by.strip(),
        "confirmed_at": now_utc(),
        "text": "用户确认已在剪映中手动将 A1 替换为项目批准的剪映音色，"
        "并手动对齐音视频与字幕，完成工程原生保存。",
        "alignment_confirmed": True,
        "release_id": contract["release_id"],
        "render_dir": str(render_dir_raw),
        "draft_dir": str(draft_dir),
        "draft_manifest_sha256": sha256_file(draft_manifest_path),
    }
    save_state(project_value, state, f"voice:confirmed:{confirmed_by.strip()}")
    return state["voice_confirmation"]


def approve_final(project_value: str | Path, approved_by: str) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value)
    state = load_state(project_value)
    if state.get("active_release") != contract["release_id"]:
        raise GateError("当前活动发布版本与项目状态不一致")
    if state.get("status") != "verified_auto":
        raise GateError(
            "最终交付门控未满足：必须先对当前版本运行 verify 并通过；"
            "剪映音色项目须先完成 native-voice-confirm，再重新运行 verify。"
        )
    verify_path = state.get("last_verify")
    if not verify_path or not Path(verify_path).is_file():
        raise GateError("找不到当前自动验收报告")
    report = read_json(Path(verify_path))
    if not report.get("automated_pass"):
        raise GateError("自动验收未通过，不能批准交付")
    if report.get("release_id") != contract["release_id"]:
        raise GateError("自动验收报告属于其他版本，不能批准当前版本")
    if report.get("render", {}).get("render_dir") != state.get("render_dir"):
        raise GateError("自动验收报告对应的渲染目录已被更新，请重新运行 verify")
    render_dir = Path(state["render_dir"])
    if not inside(render_dir, release_dir):
        raise GateError("当前渲染目录不属于活动发布版本，不能批准交付")
    render_meta = read_json(render_dir / "render.json")
    output_mp4 = Path(render_meta["output_mp4"])
    if not inside(output_mp4, Path(project["_root"])):
        raise GateError("成片路径不在项目目录内，拒绝批准交付")
    if (
        not output_mp4.is_file()
        or sha256_file(output_mp4) != render_meta.get("output_sha256")
        or report.get("render", {}).get("output_sha256") != sha256_file(output_mp4)
    ):
        raise GateError("成片在验收后发生变化，请重新运行 verify")
    draft_dir_raw = state.get("draft_dir")
    if not draft_dir_raw or not Path(draft_dir_raw).is_dir():
        raise GateError("剪映草稿不存在，不能批准交付")
    draft_dir = Path(draft_dir_raw)
    draft_manifest_path = draft_dir / "demo_video_draft_manifest.json"
    if not draft_manifest_path.is_file():
        raise GateError("剪映草稿 manifest 不存在，不能批准交付")
    draft_manifest = read_json(draft_manifest_path)
    if (
        draft_manifest.get("release_id") != contract["release_id"]
        or draft_manifest.get("render_dir") != state.get("render_dir")
        or draft_manifest.get("all_materials_inside_and_exist") is not True
        or draft_manifest.get("v1_clean_verified") is not True
        or draft_manifest.get("render_report_sha256") != sha256_file(render_dir / "render.json")
    ):
        raise GateError("剪映草稿与当前渲染版本不匹配，请重新生成草稿并验收")
    if report.get("draft_manifest_sha256") != sha256_file(draft_manifest_path):
        raise GateError("剪映草稿 manifest 在自动验收后发生变化，请重新运行 verify")
    if report.get("draft", {}).get("draft_dir") != str(draft_dir):
        raise GateError("自动验收报告中的草稿目录与当前草稿不一致")
    if project.get("voice", {}).get("final_voice") == "jianying":
        if not _voice_confirmation_valid(
            state,
            contract["release_id"],
            render_dir,
            draft_dir,
            draft_manifest_path,
        ):
            raise GateError(
                "剪映音色项目尚未对当前草稿完成人工音色确认，"
                "且未确认已手动对齐音视频与字幕"
            )
    if not approved_by.strip():
        raise GateError("必须填写最终审阅人")

    approved_at = now_utc()
    approval_path = Path(project["_root"]) / "交付" / "最终验收确认.json"
    approval = {
        "release_id": contract["release_id"],
        "project_hash": contract["project_hash"],
        "style_hash": contract["style_hash"],
        "approved_by": approved_by.strip(),
        "approved_at": approved_at,
        "statement": (
            "审阅人已通看/抽查成片，确认内容覆盖、业务表述、画面与声音符合批准的项目书；"
            "并已在目标版本剪映中实际打开、播放、检查轨道、手动对齐音视频与字幕"
            "并原生保存草稿。"
        ),
        "verify_report": verify_path,
        "verify_report_sha256": sha256_file(Path(verify_path)),
        "draft_dir": str(draft_dir),
        "draft_manifest": str(draft_manifest_path),
        "draft_manifest_sha256": sha256_file(draft_manifest_path),
        "contact_sheet": state.get("last_contact_sheet"),
    }
    write_json(approval_path, approval)

    project_root = Path(project["_root"])
    contact_sheet = state.get("last_contact_sheet")
    draft_content_candidates = [
        draft_dir / "draft_content.json",
        draft_dir / "draft_info.json",
    ]
    draft_content = next((p for p in draft_content_candidates if p.is_file()), None)
    provisional = bool(report.get("programmatic_final_video_provisional"))
    output_role = (
        "程序化预览成片（默认TTS，非终版音色）" if provisional else "程序化参考成片"
    )
    artifacts = [
        _file_record(project_root, output_role, output_mp4),
        _file_record(project_root, "完整配音 WAV", Path(render_meta["full_wav"])),
        _file_record(project_root, "字幕 SRT", Path(render_meta["srt"])),
        _file_record(project_root, "时间线 JSON", Path(render_meta["timeline"])),
        _file_record(project_root, "配音清单", Path(render_meta["voice_manifest"])),
        _file_record(project_root, "自动验收报告", Path(verify_path)),
        _file_record(project_root, "审片联络表", Path(contact_sheet) if contact_sheet else None),
        _file_record(
            project_root,
            "人工验收清单",
            Path(report["checklist_path"]) if report.get("checklist_path") else None,
        ),
        _file_record(project_root, "剪映草稿 manifest", draft_manifest_path),
        _file_record(project_root, "剪映草稿主文件", draft_content),
        _file_record(project_root, "最终验收确认", approval_path),
    ]
    key_artifacts = [
        a
        for a in artifacts
        if a["role"] in {output_role, "完整配音 WAV", "字幕 SRT", "自动验收报告", "剪映草稿 manifest"}
    ]
    missing_artifacts = [a["role"] for a in key_artifacts if not a["exists"]]
    if missing_artifacts:
        raise GateError(f"交付关键文件缺失：{'、'.join(missing_artifacts)}")

    delivery_manifest = {
        "schema": 1,
        "generated_at": now_utc(),
        "release_id": contract["release_id"],
        "project_title": project["title"],
        "delivery_name": project["delivery_name"],
        "project_hash": contract["project_hash"],
        "style_hash": contract["style_hash"],
        "approved_by": approved_by.strip(),
        "approved_at": approved_at,
        "final_voice": project.get("voice", {}).get("final_voice", "windows"),
        "voice_confirmation": state.get("voice_confirmation"),
        "programmatic_final_video_provisional": provisional,
        "final_video_export_note": (
            "程序化 MP4 仅为默认 TTS 参考骨架；终版须从剪映草稿导出，"
            "音视频与字幕最终对齐须在剪映手动完成，导出前禁用 T3 审校轨。"
            if provisional
            else "程序化 MP4 仅为参考骨架，音视频与字幕最终对齐须在剪映手动完成。"
        ),
        "render_dir": str(render_dir),
        "draft": {
            "name": draft_manifest.get("draft_name"),
            "dir": str(draft_dir),
            "manifest": str(draft_manifest_path),
            "manifest_sha256": sha256_file(draft_manifest_path),
            "tracks": draft_manifest.get("tracks"),
            "materials": draft_manifest.get("materials"),
            "v1_clean_verified": draft_manifest.get("v1_clean_verified"),
            "v2_overlay_assets": len(draft_manifest.get("v2_overlay_assets") or []),
            "native_open_validation": draft_manifest.get("native_open_validation"),
        },
        "media": report.get("media"),
        "loudness": report.get("loudness"),
        "artifacts": artifacts,
        "final_approval": approval,
        "delivery_policy": {
            "zip": False,
            "note": "直接交付目录与可编辑草稿，不压缩为 ZIP，不绕过剪映授权。",
        },
    }
    delivery_dir = project_root / "交付"
    delivery_manifest_path = delivery_dir / "交付清单.json"
    write_json(delivery_manifest_path, delivery_manifest)

    md_lines = [
        f"# {project['title']} 交付清单",
        "",
        f"- 发布版本：`{contract['release_id']}`",
        f"- 项目哈希：`{contract['project_hash']}`",
        f"- 样式哈希：`{contract['style_hash']}`",
        f"- 最终审阅人：{approved_by.strip()}",
        f"- 批准时间：{approved_at}",
        f"- 终版音色：{project.get('voice', {}).get('final_voice', 'windows')}",
        f"- 程序化成片状态：{'默认 TTS 预览，终版需从剪映导出' if provisional else '参考骨架，对齐需剪映手动完成'}",
        "",
        "## 核心文件",
        "",
    ]
    for artifact in artifacts:
        status = "存在" if artifact["exists"] else "缺失"
        md_lines.append(f"- **{artifact['role']}**（{status}）：`{artifact['path']}`")
        if artifact["sha256"]:
            md_lines.append(f"  - SHA-256: `{artifact['sha256']}`")
    md_lines.extend(
        [
            "",
            "## 交付边界",
            "",
            "- 本轮没有压缩 ZIP。",
            "- 剪映草稿必须在目标版本剪映里实际打开、播放并原生保存；自动验证不能替代人工通看。",
            "- 音视频与字幕的最终对齐须由审阅人在剪映中手动完成，Skill 不自动保证逐句对齐。",
            *(
                ["- 程序化 MP4 为默认 TTS 预览，不是剪映人工替换音色后的终版；终版请从剪映草稿导出并禁用 T3。"]
                if provisional
                else []
            ),
            "- 剪映授权/会员操作不绕过；如剪映将草稿加密保存，之后不得直接改写密文。",
            "",
        ]
    )
    delivery_md = delivery_manifest_path.with_name("交付清单.md")
    delivery_md.write_text("\n".join(md_lines), encoding="utf-8")

    state["status"] = "delivered"
    state["final_approval"] = approval
    state["delivery_manifest"] = str(delivery_manifest_path)
    save_state(project_value, state, f"approve-final:{approved_by.strip()}")
    return {
        **approval,
        "delivery_manifest": str(delivery_manifest_path),
        "delivery_manifest_md": str(delivery_md),
        "artifact_count": len(artifacts),
    }
