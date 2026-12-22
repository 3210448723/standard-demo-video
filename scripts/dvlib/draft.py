from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw

from .common import (
    GateError,
    SKILL_ROOT,
    export_background_offset,
    inside,
    load_master_style,
    load_state,
    load_tokens,
    read_json,
    require_master_font,
    save_state,
    sha256_file,
    write_json,
)
from .config import get_value
from .master_style import (
    assert_master_visual_baseline,
    heading_kind,
    text_clip_settings,
    verify_master_visual_baseline,
)
from .media import extract_frame, media_summary
from .project import get_release


def _import_jianying() -> Any:
    vendor = SKILL_ROOT / "scripts" / "vendor"
    if str(vendor) not in sys.path:
        sys.path.insert(0, str(vendor))
    try:
        import pyJianYingDraft as j  # type: ignore
    except Exception as exc:
        raise GateError(
            "无法加载内置剪映草稿库。请先运行 scripts/bootstrap.ps1 安装 requirements.txt 依赖。"
        ) from exc
    return j


def _default_user_data() -> Path:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    return local / "JianyingPro" / "User Data"


def default_draft_root() -> Path:
    configured = get_value("DV_JIANYING_DRAFTS")
    if configured:
        return Path(configured).expanduser()
    standard = _default_user_data() / "Projects" / "com.lveditor.draft"
    if standard.is_dir():
        return standard
    return Path.home() / "Videos" / "demo-video-projects"


def _us(seconds: float) -> int:
    return round(seconds * 1_000_000)


def _timerange(j: Any, start_seconds: float, duration_seconds: float) -> Any:
    if hasattr(j, "trange_seconds"):
        return j.trange_seconds(start_seconds, duration=duration_seconds)
    return j.Timerange(_us(start_seconds), _us(duration_seconds))


def _span(j: Any, start_seconds: float, end_seconds: float) -> Any:
    if hasattr(j, "trange_seconds"):
        return j.trange_seconds(start_seconds, end=end_seconds)
    start_us = _us(start_seconds)
    return j.Timerange(start_us, _us(end_seconds) - start_us)


def _text_style(j: Any, role: dict[str, Any]) -> Any:
    rgb = tuple(channel / 255 for channel in ImageColor.getrgb(role["text_color"]))
    return j.TextStyle(
        size=float(role["font_size"]),
        bold=bool(role["has_bold_width"]),
        italic=bool(role.get("italic_degree", 0)),
        underline=bool(role["has_underline"]),
        color=rgb,
        alpha=float(role["text_alpha"]),
        align=int(role["alignment"]),
        letter_spacing=float(role["letter_spacing"]) / 0.05,
        line_spacing=(float(role["line_spacing"]) - 0.02) / 0.05,
    )


def _enrich_text_materials(
    content: dict[str, Any],
    master: dict[str, Any],
    tokens: dict[str, Any],
    master_font: Path,
    role_by_material_id: dict[str, str] | None = None,
) -> None:
    """Mirror the locked master preset fields onto type=text materials.

    Jianying's native text materials carry UI-facing copies of font and color
    fields in addition to the nested content JSON.  The bundled writer only
    emits those fields for subtitle-group materials, so write the exact master
    values here as well; otherwise the editor panel can show defaults even when
    the canvas style is right.
    """
    text_materials = {
        str(item.get("id")): item
        for item in (content.get("materials", {}).get("texts") or [])
        if isinstance(item, dict) and item.get("id")
    }
    tracks = {
        str(track.get("name")): track
        for track in (content.get("tracks") or [])
        if isinstance(track, dict)
    }
    font_posix = master_font.resolve().as_posix()
    role_by_material_id = role_by_material_id or {}
    for track_key, role_name in (("T1", "subtitle"), ("T2", "chapter"), ("T3", "review")):
        track = tracks.get(tokens["tracks"][track_key])
        if not isinstance(track, dict):
            continue
        for segment in track.get("segments") or []:
            material_id = str(segment.get("material_id") or "")
            material = text_materials.get(material_id)
            if material is None:
                continue
            actual_role_name = role_by_material_id.get(material_id, role_name)
            role = master["roles"][actual_role_name]
            material.update({
                "font_path": font_posix,
                "font_name": str(master["font"]["family"]),
                "font_size": float(role["font_size"]),
                "text_size": int(round(float(role["font_size"]) * 6)),
                "text_color": str(role["text_color"]),
                "text_alpha": float(role["text_alpha"]),
                "underline": bool(role["has_underline"]),
                "italic_degree": int(role.get("italic_degree", 0)),
                "fixed_height": -1.0,
                "fixed_width": -1.0,
                "has_shadow": False,
                "initial_scale": 1.0,
                "is_rich_text": False,
                "layer_weight": 1,
                "style_name": "",
            })


def _resource_root(draft_dir: Path) -> Path:
    resources = draft_dir / "Resources"
    resources.mkdir(parents=True, exist_ok=True)
    return resources


def _ensure_test_user_data(user_data: Path) -> None:
    # The bundled library only registers when root_meta_info.json exists. Tests can pass their own root.
    draft_dir = user_data / "Projects" / "com.lveditor.draft"
    draft_dir.mkdir(parents=True, exist_ok=True)
    root_meta = draft_dir / "root_meta_info.json"
    if not root_meta.exists():
        write_json(
            root_meta,
            {"all_draft_store": [], "draft_ids": [], "root_path": str(draft_dir)},
            compact=True,
        )


def _load_current_render(
    contract: dict[str, Any],
    state: dict[str, Any],
    release_dir: Path,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    render_dir_raw = state.get("render_dir")
    if not render_dir_raw:
        raise GateError("尚未渲染当前版本。请先执行 render")
    render_dir = Path(render_dir_raw)
    if not render_dir.is_dir():
        raise GateError(f"渲染目录不存在：{render_dir}")
    if not inside(render_dir, release_dir):
        raise GateError("当前 state.render_dir 不属于活动发布版本，请重新执行 render")
    render_meta_path = render_dir / "render.json"
    if not render_meta_path.is_file():
        raise GateError(f"缺少渲染清单：{render_meta_path}")
    render_meta = read_json(render_meta_path)
    if render_meta.get("release_id") != contract["release_id"]:
        raise GateError("渲染版本与当前冻结版本不一致，请重新执行 render")
    if render_meta.get("project_hash") != contract["project_hash"]:
        raise GateError("项目书哈希与渲染时不一致，请重新执行 render")
    if render_meta.get("style_hash") != contract["style_hash"]:
        raise GateError("样式哈希与渲染时不一致，请重新执行 render")
    output = Path(str(render_meta.get("output_mp4") or ""))
    if not output.is_file():
        raise GateError(f"成片不存在：{output}")
    if render_meta.get("output_sha256") and sha256_file(output) != render_meta["output_sha256"]:
        raise GateError("成片文件与 render.json 记录的哈希不一致，拒绝基于被改动的成片生成草稿")
    timeline_path = render_dir / "timeline.json"
    if not timeline_path.is_file():
        raise GateError(f"缺少时间线文件：{timeline_path}")
    return render_dir, render_meta, read_json(timeline_path)


def _make_v2_combo_png(
    rects: list[list[int]],
    cursor: list[float] | dict[str, float] | None,
    target: Path,
) -> None:
    tokens = load_tokens()
    image = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    focus = tokens["focus"]
    for x, y, w, h in rects:
        draw.rounded_rectangle(
            (x + 2, y + 2, x + w - 3, y + h - 3),
            radius=focus["radius"],
            outline=focus["color"],
            width=focus["width"],
        )
    if cursor is not None:
        cursor_tokens = tokens["cursor"]
        if isinstance(cursor, dict):
            cx, cy = int(cursor.get("x", 960)), int(cursor.get("y", 540))
        else:
            cx, cy = int(cursor[0]), int(cursor[1])
        sx = float(cursor_tokens.get("width", 44)) / 44.0
        sy = float(cursor_tokens.get("height", 44)) / 44.0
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
            (cx + round(px * sx), cy + round(py * sy)) for px, py in raw_polygon
        ]
        draw.polygon(
            polygon,
            fill=cursor_tokens.get("color", "#FFFFFF"),
            outline=cursor_tokens.get("outline", "#111827"),
            width=3,
        )
    image.save(target)


def make_draft(
    project_value: str | Path,
    release_id: str | None = None,
    *,
    draft_root: str | Path | None = None,
    user_data: str | Path | None = None,
) -> dict[str, Any]:
    contract, project, release_dir = get_release(project_value, release_id)
    state = load_state(project_value)
    render_dir, render_meta, timeline = _load_current_render(contract, state, release_dir)
    assert_master_visual_baseline()
    tokens = load_tokens()
    master = load_master_style()
    j = _import_jianying()
    master_font = require_master_font()

    root = Path(draft_root).expanduser().resolve() if draft_root else default_draft_root().resolve()
    root.mkdir(parents=True, exist_ok=True)
    base = f"{project['delivery_name']}_{contract['release_id']}"
    existing = []
    for p in root.iterdir():
        if p.is_dir() and p.name.startswith(base + "_v"):
            m = re.search(r"_v(\d+)$", p.name)
            if m:
                existing.append(int(m.group(1)))
    version = max(existing, default=0) + 1
    draft_name = f"{base}_v{version}"
    draft_dir = root / draft_name
    if draft_dir.exists():
        raise GateError(f"草稿目录已存在，拒绝覆盖：{draft_dir}")

    ud = Path(user_data).expanduser().resolve() if user_data else _default_user_data()
    if str(ud) != str(_default_user_data()):
        _ensure_test_user_data(ud)
    elif not ud.exists():
        raise GateError(f"剪映用户数据目录不存在：{ud}")

    script = j.DraftFolder(str(root), user_data_path=str(ud)).create_draft(
        draft_name, 1920, 1080, 30, allow_replace=False
    )
    # Jianying Pro 11.x reads draft_content.json. Explicitly bind it before the first save.
    script.save_path = str(draft_dir / "draft_content.json")
    script.content["name"] = draft_name
    resources = _resource_root(draft_dir)

    track_types = [
        ("V1", "video"),
        ("V2", "video"),
        ("T1", "text"),
        ("T2", "text"),
        ("T3", "text"),
        ("A1", "audio"),
    ]
    tracks = {
        key: script.append_track(j.TrackSpec(getattr(j.TrackType, track_type), tokens["tracks"][key]))
        for key, track_type in track_types
    }

    def add(segment: Any, key: str) -> None:
        script.add_segment(segment, tracks[key])

    role_by_material_id: dict[str, str] = {}

    def add_text(text: str, kind: str, start: float, duration: float) -> None:
        palette = tokens[kind]
        role = master["roles"][palette["master_role"]]
        style = _text_style(j, role)
        clip_values = text_clip_settings(text, kind)
        clip = j.ClipSettings(
            scale_x=float(clip_values["scale_x"]),
            scale_y=float(clip_values["scale_y"]),
            transform_x=float(clip_values["transform_x"]),
            transform_y=float(clip_values["transform_y"]),
        )
        bg = j.TextBackground(
            color=role["background"],
            style=int(role["background_style"]),
            alpha=float(role["background_alpha"]),
            round_radius=float(role["background_round_radius"]),
            height=float(role["frame_height"]),
            width=float(role["frame_width"]),
            horizontal_offset=float(role["frame_horizontal_offset_ui"]),
            vertical_offset=float(role["frame_vertical_offset_ui"]),
        )
        segment = j.TextSegment(
            text,
            _timerange(j, start, duration),
            font_path=str(master_font),
            style=style,
            clip_settings=clip,
            background=bg,
        )
        add(
            segment,
            {
                "subtitle": "T1",
                "heading_1": "T2",
                "chapter": "T2",
                "heading_3": "T2",
                "review": "T3",
            }[kind],
        )
        if getattr(segment, "material_id", None):
            role_by_material_id[str(segment.material_id)] = str(palette["master_role"])

    first_cover_set = False
    accepted_root = Path(project["_root"]) / ".demo-video" / "accepted"
    segment_meta_by_id = {
        row["id"]: row for row in render_meta.get("segments", []) if isinstance(row, dict)
    }
    v1_assets: list[dict[str, Any]] = []
    v2_assets: list[dict[str, Any]] = []
    v2_reframe_count = 0
    v2_combo_count = 0
    t3_count = 0

    for item in timeline["segments"]:
        sid = item["id"]
        start = float(item["start_seconds"])
        duration = float(item["duration_seconds"])
        fps = float(tokens["canvas"]["fps"])
        seg_meta = segment_meta_by_id.get(sid) or {}
        clean_video = Path(str(seg_meta.get("clean_video") or ""))
        if not clean_video.is_file():
            raise GateError(f"缺少干净底轨素材：{clean_video}")
        target_video = resources / f"v1_{sid}.mp4"
        shutil.copy2(clean_video, target_video)
        material = j.VideoMaterial(str(target_video))
        material.duration = max(material.duration, _us(duration) + 5_000)
        add(
            j.VideoSegment(
                material,
                _timerange(j, start, duration),
                source_timerange=_timerange(j, 0, duration),
                volume=0,
            ),
            "V1",
        )
        v1_assets.append({
            "segment_id": sid,
            "clean_source": str(clean_video),
            "clean_sha256": sha256_file(clean_video),
            "resource": str(target_video),
            "resource_sha256": sha256_file(target_video),
        })

        add_text(item["narration"], "subtitle", start, duration)
        for title_item in item.get("titles") or []:
            level = int(title_item["level"])
            title_kind = heading_kind(level)
            title_duration = float(
                title_item.get(
                    "duration_frames",
                    tokens["headings"]["duration_frames"],
                )
            ) / fps
            if title_duration > duration + 1e-6:
                raise GateError(
                    f"{sid} 的 {level} 级标题需要 {title_duration:.3f}s，"
                    f"超过片段时长 {duration:.3f}s；不允许静默截断标题"
                )
            add_text(
                str(title_item["text"]),
                title_kind,
                start,
                title_duration,
            )
        if item.get("titles") and not first_cover_set:
            pointer = read_json(accepted_root / sid / "current.json")
            take = read_json(Path(pointer["take_dir"]) / "take.json")
            cover_source = next(
                (Path(m["path"]) for m in take.get("media", []) if Path(str(m.get("path") or "")).is_file()),
                None,
            )
            if cover_source is not None:
                cover_tmp = draft_dir / "_cover_source.jpg"
                if cover_source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    Image.open(cover_source).convert("RGB").resize((960, 540)).save(
                        draft_dir / "draft_cover.jpg", quality=92
                    )
                else:
                    probe = media_summary(cover_source)
                    midpoint = max(0.0, float(probe.get("duration") or 0.0) / 2.0)
                    extract_frame(cover_source, midpoint, cover_tmp)
                    Image.open(cover_tmp).convert("RGB").resize((960, 540)).save(
                        draft_dir / "draft_cover.jpg", quality=92
                    )
                    cover_tmp.unlink(missing_ok=True)
            first_cover_set = True
        review_note = item.get("review_note")
        if isinstance(review_note, str) and review_note.strip():
            add_text(review_note.strip(), "review", start, duration)
            t3_count += 1

        reframes = seg_meta.get("reframes", [])
        for ri, reframe in enumerate(reframes, 1):
            source = Path(str(reframe["asset"]))
            if not source.is_file():
                raise GateError(f"缺少再取景素材：{source}")
            target = resources / f"v2_{sid}_reframe_{ri}.mp4"
            shutil.copy2(source, target)
            material = j.VideoMaterial(str(target))
            r_duration = float(reframe["duration_seconds"])
            material.duration = max(material.duration, _us(r_duration) + 5_000)
            r_start = float(reframe["start_seconds"])
            add(
                j.VideoSegment(
                    material,
                    _span(j, start + r_start, start + r_start + r_duration),
                    source_timerange=_timerange(j, 0, r_duration),
                    volume=0,
                ),
                "V2",
            )
            v2_reframe_count += 1
            v2_assets.append({
                "segment_id": sid,
                "kind": "reframe",
                "index": ri,
                "source": str(source),
                "resource": str(target),
                "sha256": sha256_file(target),
                "target_start_seconds": start + r_start,
                "duration_seconds": r_duration,
            })

        annotations = [
            {
                "rect": ann["rect"],
                "start_seconds": float(ann["start_seconds"]),
                "duration_seconds": float(ann["duration_seconds"]),
            }
            for ann in item.get("annotations", [])
            if isinstance(ann, dict)
        ]
        annotation_ends = [
            min(duration, ann["start_seconds"] + ann["duration_seconds"])
            for ann in annotations
        ]
        reframe_ranges = [
            (
                float(r["start_seconds"]),
                min(duration, float(r["start_seconds"]) + float(r["duration_seconds"])),
            )
            for r in reframes
        ]
        cursor = item.get("cursor")
        boundaries = {0.0, duration}
        for ann, end in zip(annotations, annotation_ends):
            boundaries.add(max(0.0, min(duration, ann["start_seconds"])))
            boundaries.add(max(0.0, min(duration, end)))
        for r_start, r_end in reframe_ranges:
            boundaries.add(max(0.0, min(duration, r_start)))
            boundaries.add(max(0.0, min(duration, r_end)))
        ordered = sorted(boundaries)
        combo_index = 0
        for a, b in zip(ordered, ordered[1:]):
            if b - a <= 0.025:
                continue
            mid = (a + b) / 2.0
            if any(r_start <= mid < r_end for r_start, r_end in reframe_ranges):
                continue
            active_rects = [
                ann["rect"]
                for ann, end in zip(annotations, annotation_ends)
                if ann["start_seconds"] <= mid < end
            ]
            has_cursor = cursor is not None
            if not active_rects and not has_cursor:
                continue
            combo_index += 1
            png = resources / f"v2_{sid}_overlay_{combo_index}.png"
            _make_v2_combo_png(active_rects, cursor, png)
            material = j.VideoMaterial(str(png))
            add(
                j.VideoSegment(
                    material,
                    _span(j, start + a, start + b),
                    source_timerange=_timerange(j, 0, b - a),
                    volume=0,
                ),
                "V2",
            )
            v2_combo_count += 1
            v2_assets.append({
                "segment_id": sid,
                "kind": "combo",
                "rect_count": len(active_rects),
                "cursor": has_cursor,
                "resource": str(png),
                "sha256": sha256_file(png),
                "target_start_seconds": start + a,
                "duration_seconds": b - a,
            })

        padded_audio = render_dir / "work" / f"{sid}_padded.wav"
        target_audio = resources / f"a1_{sid}.wav"
        shutil.copy2(padded_audio, target_audio)
        audio_mat = j.AudioMaterial(str(target_audio))
        audio_mat.duration = max(audio_mat.duration, _us(duration) + 5_000)
        add(j.AudioSegment(audio_mat, _timerange(j, start, duration)), "A1")

    script.save()

    content_path = draft_dir / "draft_content.json"
    meta_path = draft_dir / "draft_meta_info.json"
    if meta_path.is_file() and content_path.is_file():
        try:
            meta = read_json(meta_path)
            content = read_json(content_path)
            now_us = int(time.time() * 1_000_000)
            meta.update({
                "draft_name": draft_name,
                "draft_root_path": root.as_posix(),
                "draft_fold_path": draft_dir.as_posix(),
                "draft_cover": "draft_cover.jpg",
                "tm_draft_create": now_us,
                "tm_draft_modified": now_us,
            })
            write_json(meta_path, meta)
            content.setdefault("name", draft_name)
            _enrich_text_materials(
                content,
                master,
                tokens,
                master_font,
                role_by_material_id=role_by_material_id,
            )
            write_json(content_path, content)
        except UnicodeDecodeError:
            raise GateError("草稿在保存时被剪映加密，无法进行明文后处理；请关闭剪映后重新生成。")

    expected_clean = {
        Path(row["resource"]).name: row["resource_sha256"] for row in v1_assets
    }
    expected_counts = {
        "V1": len(timeline["segments"]),
        "V2": v2_reframe_count + v2_combo_count,
        "T1": len(timeline["segments"]),
        "T2": sum(len(s.get("titles") or []) for s in timeline["segments"]),
        "T3": t3_count,
        "A1": len(timeline["segments"]),
    }
    if expected_counts["T2"] < 1:
        raise GateError(
            "成片至少需要一个显式或默认片头标题（T2），"
            f"实际解析到 {expected_counts['T2']} 个"
        )
    heading_text_roles = [
        {
            "text": str(title.get("text") or ""),
            "role": str(title.get("role") or title.get("kind") or ""),
        }
        for item in timeline["segments"]
        for title in (item.get("titles") or [])
    ]
    report = verify_draft_structure(
        draft_dir,
        content_path,
        expected_clean=expected_clean,
        expected_counts=expected_counts,
        expected_reframes=v2_reframe_count,
        verify_master_style=True,
        heading_text_roles=heading_text_roles,
    )
    report.update({
        "schema": 2,
        "release_id": contract["release_id"],
        "project_hash": contract["project_hash"],
        "style_hash": contract["style_hash"],
        "render_dir": str(render_dir),
        "render_name": render_meta.get("render_name"),
        "render_report": str(render_dir / "render.json"),
        "render_report_sha256": sha256_file(render_dir / "render.json"),
        "draft_name": draft_name,
        "draft_dir": str(draft_dir),
        "draft_root": str(root),
        "registered_user_data": str(ud),
        "mode": "jianying-native-save-required",
        "v1_clean_verified": True,
        "expected_track_counts": expected_counts,
        "v1_clean_assets": v1_assets,
        "v2_overlay_assets": v2_assets,
        "master_style_verification": report.get("master_style"),
        "master_visual_baseline_verification": report.get("master_visual_baseline"),
        "native_open_validation": {
            "required": True,
            "verified": False,
            "note": "尚未由剪映 GUI 实际打开、播放、手动对齐音视频与字幕并原生保存；须由人工完成并记录。",
        },
    })
    write_json(draft_dir / "demo_video_draft_manifest.json", report)
    state["draft_dir"] = str(draft_dir)
    state["draft_name"] = draft_name
    state["draft_manifest"] = str(draft_dir / "demo_video_draft_manifest.json")
    state["accepted_dir"] = str(accepted_root)
    if project.get("voice", {}).get("final_voice") == "jianying":
        if not state.get("voice_confirmation"):
            state["status"] = "awaiting_voice_replacement"
    else:
        state["status"] = "drafted"
    save_state(project_value, state, f"draft:{draft_name}")
    return report


def verify_draft_structure(
    draft_dir: Path,
    content_path: Path | None = None,
    *,
    expected_clean: dict[str, str] | None = None,
    expected_counts: dict[str, int] | None = None,
    expected_reframes: int | None = None,
    verify_master_style: bool = False,
    heading_text_roles: dict[str, str] | None = None,
) -> dict[str, Any]:
    content_path = content_path or draft_dir / "draft_content.json"
    if not content_path.is_file():
        alt = draft_dir / "draft_info.json"
        if alt.is_file():
            content_path = alt
        else:
            raise GateError(f"草稿主文件不存在：{draft_dir}")
    content = read_json(content_path)
    material_paths: list[str] = []
    missing: list[str] = []
    outside: list[str] = []
    v1_materials: list[dict[str, Any]] = []
    video_materials_by_id: dict[str, dict[str, Any]] = {}
    materials = content.get("materials", {})
    for kind, items in materials.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if kind == "videos" and item.get("id"):
                video_materials_by_id[str(item["id"])] = item
            raw = item.get("path")
            if not isinstance(raw, str) or not raw:
                continue
            p = Path(raw)
            material_paths.append(raw)
            if not p.is_file():
                missing.append(str(p))
            elif not inside(p, draft_dir):
                outside.append(str(p))
            elif kind == "videos" and p.name.startswith("v1_"):
                v1_materials.append(
                    {
                        "path": str(p),
                        "material_name": item.get("material_name"),
                        "sha256": sha256_file(p),
                    }
                )
    track_summary = [
        {
            "name": track.get("name"),
            "type": track.get("type"),
            "segments": len(track.get("segments", [])),
        }
        for track in content.get("tracks", [])
    ]
    tokens = load_tokens()
    expected_names = set(tokens["tracks"].values())
    actual_names = {str(t["name"]) for t in track_summary}
    expected_types = {
        tokens["tracks"]["V1"]: "video",
        tokens["tracks"]["V2"]: "video",
        tokens["tracks"]["T1"]: "text",
        tokens["tracks"]["T2"]: "text",
        tokens["tracks"]["T3"]: "text",
        tokens["tracks"]["A1"]: "audio",
    }
    errors = []
    meta_path = draft_dir / "draft_meta_info.json"
    if not meta_path.is_file():
        errors.append("缺少 draft_meta_info.json")
    if missing:
        errors.append(f"缺失素材 {len(missing)} 个")
    if outside:
        errors.append(f"引用草稿目录外素材 {len(outside)} 个")
    if not expected_names.issubset(actual_names):
        errors.append(f"缺少标准轨道：{sorted(expected_names - actual_names)}")
    for track in track_summary:
        name = str(track.get("name"))
        if name in expected_types and track.get("type") != expected_types[name]:
            errors.append(
                f"轨道 {name} 类型应为 {expected_types[name]}，实际为 {track.get('type')}"
            )
    track_counts = {str(t["name"]): int(t["segments"]) for t in track_summary}
    for key, minimum in {
        "V1": 1,
        "T1": 1,
        "T2": 1,
        "A1": 1,
    }.items():
        name = tokens["tracks"][key]
        if track_counts.get(name, 0) < minimum:
            errors.append(f"轨道 {name} 没有片段")
    for key, expected in (expected_counts or {}).items():
        name = tokens["tracks"][key]
        if track_counts.get(name, 0) != expected:
            errors.append(
                f"轨道 {name} 片段数应为 {expected}，实际为 {track_counts.get(name, 0)}"
            )
    if expected_reframes is not None:
        v2_name = tokens["tracks"]["V2"]
        v2_track = next(
            (track for track in content.get("tracks", []) if track.get("name") == v2_name),
            None,
        )
        v2_paths: list[str] = []
        for segment in (v2_track or {}).get("segments", []):
            material = video_materials_by_id.get(str(segment.get("material_id") or ""))
            raw = str((material or {}).get("path") or "")
            if raw:
                v2_paths.append(raw)
        actual_reframes = [
            path for path in v2_paths if "reframe" in Path(path).name.lower()
        ]
        if expected_reframes == 0:
            bad_v2 = [
                path
                for path in v2_paths
                if Path(path).suffix.lower() != ".png" or "reframe" in Path(path).name.lower()
            ]
            if bad_v2:
                errors.append(f"项目声明零再取景，但 V2 包含全屏再取景视频：{bad_v2}")
            stray_reframes = sorted(
                str(path)
                for path in draft_dir.rglob("v2_*reframe*")
                if path.is_file()
            )
            if stray_reframes:
                errors.append(f"草稿目录含不允许的再取景资源：{stray_reframes}")
        else:
            if len(actual_reframes) != expected_reframes:
                errors.append(
                    f"V2 再取景素材数应为 {expected_reframes}，实际为 {len(actual_reframes)}"
                )
            non_reframe_bad = [
                path
                for path in v2_paths
                if path not in actual_reframes and Path(path).suffix.lower() != ".png"
            ]
            if non_reframe_bad:
                errors.append(f"V2 非再取景叠加层必须是透明 PNG：{non_reframe_bad}")
        stray_v2_videos = sorted(
            str(path)
            for path in (draft_dir / "Resources").glob("v2_*.mp4")
            if expected_reframes == 0 or "reframe" not in path.name.lower()
        )
        if expected_reframes == 0 and stray_v2_videos:
            errors.append(f"草稿 Resources 含未声明的 V2 视频：{stray_v2_videos}")
    master_style_report = None
    visual_baseline_report = None
    if verify_master_style:
        master_style_report = verify_master_text_styles(
            content,
            heading_text_roles=heading_text_roles,
        )
        errors.extend(master_style_report["errors"])
        visual_baseline_report = verify_master_visual_baseline()
        errors.extend(visual_baseline_report["errors"])
    if expected_clean is not None:
        actual_by_name = {Path(row["path"]).name: row["sha256"] for row in v1_materials}
        for name, digest in expected_clean.items():
            if name not in actual_by_name:
                errors.append(f"V1 缺少干净底轨 {name}")
            elif actual_by_name[name] != digest:
                errors.append(f"V1 干净底轨 {name} 的哈希与渲染底轨不一致")
        extra = sorted(set(actual_by_name) - set(expected_clean))
        if extra:
            errors.append(f"V1 含未声明的素材：{extra}")
    if errors:
        raise GateError("草稿结构校验失败：" + "；".join(errors))
    return {
        "draft_dir": str(draft_dir),
        "content_json": str(content_path),
        "materials": len(material_paths),
        "all_materials_inside_and_exist": True,
        "tracks": track_summary,
        "v1_materials": v1_materials,
        "master_style": master_style_report,
        "master_visual_baseline": visual_baseline_report,
        "note": "剪映首次打开并保存后会把部分 JSON 变为密文，这是正常现象；此后不要直接修改密文。",
    }


def _num_close(actual: Any, expected: Any, tolerance: float = 1e-6) -> bool:
    try:
        return abs(float(actual) - float(expected)) <= tolerance
    except (TypeError, ValueError):
        return False


def verify_master_text_styles(
    content: dict[str, Any],
    *,
    heading_text_roles: list[dict[str, str]] | dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify T1/T2/T3 material and clip fields against the locked master snapshot.

    T2 is the shared heading track for heading_1, chapter (level 2), and heading_3.
    The generator passes an ordered list of ``{text, role}`` entries so each T2
    segment is checked against the exact heading level frozen in the timeline.
    A text->role mapping remains supported for callers using the earlier API.
    When neither is supplied, each T2 segment is inferred against the three
    heading styles for isolated unit tests.
    """
    master = load_master_style()
    tokens = load_tokens()
    expected_font = require_master_font().resolve()
    track_by_name = {
        str(track.get("name")): track
        for track in content.get("tracks", [])
        if isinstance(track, dict)
    }
    materials = {
        str(item.get("id")): item
        for item in (content.get("materials", {}).get("texts") or [])
        if isinstance(item, dict) and item.get("id")
    }
    errors: list[str] = []
    role_reports: dict[str, Any] = {}
    heading_roles = ("heading_1", "chapter", "heading_3")

    def segment_text(segment: dict[str, Any]) -> str | None:
        material = materials.get(str(segment.get("material_id") or ""))
        if material is None:
            return None
        try:
            parsed = json.loads(str(material.get("content") or ""))
            return str(parsed.get("text") or "")
        except Exception:
            return None

    def check_role_segments(
        role_name: str,
        segments: list[tuple[str, dict[str, Any]]],
    ) -> list[str]:
        role = master["roles"][role_name]
        expected_rgb = [channel / 255.0 for channel in ImageColor.getrgb(role["text_color"])]
        expected_horizontal = export_background_offset(float(role["frame_horizontal_offset_ui"]))
        expected_vertical = export_background_offset(float(role["frame_vertical_offset_ui"]))
        role_errors: list[str] = []
        for label, segment in segments:
            material = materials.get(str(segment.get("material_id") or ""))
            if material is None:
                role_errors.append(f"{label} 找不到对应文本素材")
                continue
            try:
                material_content = json.loads(str(material.get("content") or ""))
                style_range = (material_content.get("styles") or [])[0]
                color = style_range["fill"]["content"]["solid"]["color"]
                material_text = str(material_content.get("text") or "")
            except Exception as exc:
                role_errors.append(f"{label} 文本 content 无法解析：{exc}")
                continue
            if not _num_close(style_range.get("size"), role["font_size"]):
                role_errors.append(
                    f"{label} 字号应为 {role['font_size']}，实际 {style_range.get('size')}"
                )
            if bool(style_range.get("bold")) != bool(role["has_bold_width"]):
                role_errors.append(
                    f"{label} 加粗应为 {role['has_bold_width']}，实际 {style_range.get('bold')}"
                )
            if bool(style_range.get("italic")) != bool(role.get("italic_degree", 0)):
                role_errors.append(
                    f"{label} 斜体应为 {bool(role.get('italic_degree', 0))}，实际 {style_range.get('italic')}"
                )
            if bool(style_range.get("underline")) != bool(role.get("has_underline")):
                role_errors.append(
                    f"{label} 下划线应为 {role['has_underline']}，实际 {style_range.get('underline')}"
                )
            fill_style = style_range.get("fill") or {}
            if not _num_close(fill_style.get("alpha"), role["text_alpha"]):
                role_errors.append(
                    f"{label} 文本透明度应为 {role['text_alpha']}，实际 {fill_style.get('alpha')}"
                )
            solid_alpha = (
                ((fill_style.get("content") or {}).get("solid") or {}).get("alpha")
            )
            if not _num_close(solid_alpha, role["text_alpha"]):
                role_errors.append(
                    f"{label} 文本实色透明度应为 {role['text_alpha']}，实际 {solid_alpha}"
                )
            if not (
                isinstance(color, list)
                and len(color) == 3
                and all(_num_close(a, b) for a, b in zip(color, expected_rgb))
            ):
                role_errors.append(f"{label} 字体颜色与母版不一致：{color}")
            if style_range.get("font"):
                role_errors.append(f"{label} 不应覆盖母版默认系统字体")
            if not _num_close(material.get("letter_spacing"), role["letter_spacing"]):
                role_errors.append(
                    f"{label} letter_spacing 应为 {role['letter_spacing']}，实际 {material.get('letter_spacing')}"
                )
            if not _num_close(material.get("line_spacing"), role["line_spacing"]):
                role_errors.append(
                    f"{label} line_spacing 应为 {role['line_spacing']}，实际 {material.get('line_spacing')}"
                )
            if int(material.get("alignment") or 0) != int(role["alignment"]):
                role_errors.append(
                    f"{label} 对齐方式应为 {role['alignment']}，实际 {material.get('alignment')}"
                )
            if not _num_close(material.get("global_alpha"), role["global_alpha"]):
                role_errors.append(
                    f"{label} global_alpha 应为 {role['global_alpha']}，实际 {material.get('global_alpha')}"
                )
            if int(material.get("background_style") or 0) != int(role["background_style"]):
                role_errors.append(
                    f"{label} 文本框样式应为 {role['background_style']}，实际 {material.get('background_style')}"
                )
            if str(material.get("background_color") or "").lower() != str(role["background"]).lower():
                role_errors.append(
                    f"{label} 文本框颜色应为 {role['background']}，实际 {material.get('background_color')}"
                )
            material_font_path = material.get("font_path")
            if not material_font_path:
                role_errors.append(f"{label} 缺少母版字体路径 font_path")
            else:
                try:
                    if Path(str(material_font_path)).resolve() != expected_font:
                        role_errors.append(
                            f"{label} 字体路径偏离母版系统字体：{material_font_path}"
                        )
                except OSError:
                    role_errors.append(f"{label} 字体路径无效：{material_font_path}")
            material_font_name = str(material.get("font_name") or "")
            if material_font_name not in {"系统", master["font"]["family"]}:
                role_errors.append(
                    f"{label} 字体族应为母版系统字体，实际 {material_font_name!r}"
                )
            if not _num_close(material.get("font_size"), role["font_size"]):
                role_errors.append(
                    f"{label} font_size 应为 {role['font_size']}，实际 {material.get('font_size')}"
                )
            expected_text_size = int(round(float(role["font_size"]) * 6))
            if int(material.get("text_size") or 0) != expected_text_size:
                role_errors.append(
                    f"{label} text_size 应为 {expected_text_size}，实际 {material.get('text_size')}"
                )
            if str(material.get("text_color") or "").lower() != str(role["text_color"]).lower():
                role_errors.append(
                    f"{label} text_color 应为 {role['text_color']}，实际 {material.get('text_color')}"
                )
            if not _num_close(material.get("text_alpha"), role["text_alpha"]):
                role_errors.append(
                    f"{label} text_alpha 应为 {role['text_alpha']}，实际 {material.get('text_alpha')}"
                )
            if bool(material.get("underline")) != bool(role["has_underline"]):
                role_errors.append(
                    f"{label} underline 应为 {bool(role['has_underline'])}，实际 {material.get('underline')}"
                )
            if int(material.get("italic_degree") or 0) != int(role.get("italic_degree", 0)):
                role_errors.append(
                    f"{label} italic_degree 应为 {int(role.get('italic_degree', 0))}，实际 {material.get('italic_degree')}"
                )
            bg_checks = (
                ("background_alpha", role["background_alpha"]),
                ("background_round_radius", role["background_round_radius"]),
                ("background_width", role["frame_width"]),
                ("background_height", role["frame_height"]),
                ("background_horizontal_offset", expected_horizontal),
                ("background_vertical_offset", expected_vertical),
            )
            for field, expected in bg_checks:
                if not _num_close(material.get(field), expected):
                    role_errors.append(
                        f"{label} {field} 应为 {expected}，实际 {material.get(field)}"
                    )
            clip = segment.get("clip") or {}
            transform = clip.get("transform") or {}
            scale = clip.get("scale") or {}
            expected_clip = text_clip_settings(material_text, role_name)
            clip_checks = (
                ("transform.x", transform.get("x"), expected_clip["transform_x"]),
                ("transform.y", transform.get("y"), expected_clip["transform_y"]),
                ("scale.x", scale.get("x"), expected_clip["scale_x"]),
                ("scale.y", scale.get("y"), expected_clip["scale_y"]),
                ("rotation", clip.get("rotation"), role["rotation"]),
                ("alpha", clip.get("alpha"), 1.0),
            )
            for field, actual, expected in clip_checks:
                if not _num_close(actual, expected):
                    role_errors.append(f"{label} {field} 应为 {expected}，实际 {actual}")
        return role_errors

    fixed_tracks: dict[str, str] = {"T1": "subtitle", "T3": "review"}
    for role_name in ("subtitle", "heading_1", "chapter", "heading_3", "review"):
        role_reports[role_name] = {"checked_segments": 0, "ok": True, "errors": []}

    for track_key, role_name in fixed_tracks.items():
        track_name = tokens["tracks"][track_key]
        track = track_by_name.get(track_name)
        segments = track.get("segments", []) if isinstance(track, dict) else []
        if track_key == "T1" and not segments:
            errors.append(f"{track_name} 缺少文本片段，无法核对母版样式")
            role_reports[role_name] = {
                "checked_segments": 0,
                "ok": False,
                "errors": [f"{track_name} 缺少文本片段"],
            }
            continue
        if track_key == "T3" and not segments:
            continue
        labelled = [(f"{track_name}[{i}]", seg) for i, seg in enumerate(segments, 1)]
        role_errors = check_role_segments(role_name, labelled)
        if role_errors:
            errors.extend(role_errors)
        role_reports[role_name] = {
            "checked_segments": len(segments),
            "ok": not role_errors,
            "errors": role_errors,
        }

    title_track_name = tokens["tracks"]["T2"]
    title_track = track_by_name.get(title_track_name)
    title_segments = title_track.get("segments", []) if isinstance(title_track, dict) else []
    if not title_segments:
        errors.append(f"{title_track_name} 缺少文本片段，无法核对母版样式")
        for role_name in heading_roles:
            role_reports[role_name] = {
                "checked_segments": 0,
                "ok": False,
                "errors": [f"{title_track_name} 缺少文本片段"],
            }
        if isinstance(heading_text_roles, list) and heading_text_roles:
            errors.append(
                f"{title_track_name} 应有 {len(heading_text_roles)} 个标题片段，"
                "实际为 0 个"
            )
    else:
        labelled_titles = [
            (f"{title_track_name}[{i}]", seg)
            for i, seg in enumerate(title_segments, 1)
        ]
        assigned: dict[str, list[tuple[str, dict[str, Any]]]] = {
            role_name: [] for role_name in heading_roles
        }
        if isinstance(heading_text_roles, list):
            if len(labelled_titles) != len(heading_text_roles):
                errors.append(
                    f"{title_track_name} 标题片段数应为 {len(heading_text_roles)}，"
                    f"实际为 {len(labelled_titles)}"
                )
            for index, (label, segment) in enumerate(labelled_titles):
                text = segment_text(segment)
                expected = (
                    heading_text_roles[index]
                    if index < len(heading_text_roles)
                    and isinstance(heading_text_roles[index], dict)
                    else {}
                )
                expected_text = str(expected.get("text") or "")
                expected_role = str(expected.get("role") or "")
                if text != expected_text:
                    errors.append(
                        f"{label} 标题文本 {text!r} 与冻结时间线第 {index + 1} 条标题"
                        f" {expected_text!r} 不一致"
                    )
                if expected_role in assigned:
                    assigned[expected_role].append((label, segment))
                else:
                    errors.append(
                        f"{label} 标题文本 {text!r} 未在冻结时间线的标题层级表中声明"
                    )
                    assigned["chapter"].append((label, segment))
        elif isinstance(heading_text_roles, dict):
            for label, segment in labelled_titles:
                text = segment_text(segment)
                expected_role = heading_text_roles.get(text or "")
                if expected_role in assigned:
                    assigned[expected_role].append((label, segment))
                else:
                    errors.append(
                        f"{label} 标题文本 {text!r} 未在冻结时间线的标题层级表中声明"
                    )
                    assigned["chapter"].append((label, segment))
        elif heading_text_roles is not None:
            errors.append(
                "heading_text_roles 必须是按时间线顺序排列的 {text, role} 列表或文本映射"
            )
            for label, segment in labelled_titles:
                assigned["chapter"].append((label, segment))
        else:
            for label, segment in labelled_titles:
                matched_role = None
                for role_name in heading_roles:
                    if not check_role_segments(role_name, [(label, segment)]):
                        matched_role = role_name
                        break
                assigned[matched_role or "chapter"].append((label, segment))
        for role_name in heading_roles:
            segments_for_role = assigned[role_name]
            role_errors = (
                check_role_segments(role_name, segments_for_role)
                if segments_for_role
                else []
            )
            if role_errors:
                errors.extend(role_errors)
            role_reports[role_name] = {
                "checked_segments": len(segments_for_role),
                "ok": not role_errors,
                "errors": role_errors,
            }

    return {
        "profile": master["profile"],
        "ok": not errors,
        "errors": errors,
        "roles": role_reports,
    }
