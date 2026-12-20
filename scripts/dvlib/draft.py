from __future__ import annotations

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
    inside,
    load_state,
    load_tokens,
    read_json,
    save_state,
    sha256_file,
    write_json,
)
from .config import get_value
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


def _text_style(j: Any, palette: dict[str, Any], *, font_size: float) -> Any:
    rgb = tuple(channel / 255 for channel in ImageColor.getrgb(palette["text_color"]))
    return j.TextStyle(size=font_size, color=rgb, align=1)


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
    tokens = load_tokens()
    j = _import_jianying()
    installed_font_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"
    regular_font = installed_font_dir / tokens["font"]["regular"]
    bold_font = installed_font_dir / tokens["font"]["bold"]
    if not (regular_font.is_file() and bold_font.is_file()):
        raise GateError(
            "剪映所需字体尚未安装。请先运行 scripts/install_font.ps1，并完全退出后重开剪映；"
            "不能只依赖 Skill 渲染器中的字体文件。"
        )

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

    def add_text(text: str, kind: str, start: float, duration: float) -> None:
        palette = tokens[kind]
        style = _text_style(j, palette, font_size=palette["jianying_font_size"])
        style.bold = kind == "chapter"
        transform_y = palette.get(
            "jianying_transform_y",
            -0.72 if kind == "subtitle" else (0.78 if kind == "chapter" else 0.52),
        )
        clip = j.ClipSettings(
            scale_x=palette["jianying_scale"],
            scale_y=palette["jianying_scale"],
            transform_x=0.0,
            transform_y=transform_y,
        )
        frame_w = palette["jianying_frame_width"]
        frame_h = palette["jianying_frame_height"]
        vertical_offset = palette["jianying_frame_vertical_offset"]
        bg = j.TextBackground(
            color=palette["background"],
            alpha=palette["background_alpha"],
            round_radius=min(1.0, palette["radius"] / 100.0),
            height=frame_h,
            width=frame_w,
            vertical_offset=vertical_offset,
        )
        segment = j.TextSegment(
            text,
            _timerange(j, start, duration),
            font_path=str(bold_font if kind == "chapter" else regular_font),
            style=style,
            clip_settings=clip,
            background=bg,
        )
        add(segment, {"subtitle": "T1", "chapter": "T2", "review": "T3"}[kind])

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
        if item.get("chapter_first"):
            chapter_duration = min(
                duration,
                float(item.get("title_frames", tokens["chapter"]["duration_frames"])) / fps,
            )
            add_text(
                item["chapter_title"],
                "chapter",
                start,
                chapter_duration,
            )
            if not first_cover_set:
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
        "T2": len({s["chapter_id"] for s in timeline["segments"]}),
        "T3": t3_count,
        "A1": len(timeline["segments"]),
    }
    report = verify_draft_structure(
        draft_dir,
        content_path,
        expected_clean=expected_clean,
        expected_counts=expected_counts,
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
        "native_open_validation": {
            "required": True,
            "verified": False,
            "note": "尚未由剪映 GUI 实际打开、播放并原生保存；须由人工完成并记录。",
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
    materials = content.get("materials", {})
    for kind, items in materials.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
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
        "note": "剪映首次打开并保存后会把部分 JSON 变为密文，这是正常现象；此后不要直接修改密文。",
    }
