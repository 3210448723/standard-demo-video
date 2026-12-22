from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageFont

from .common import (
    DVError,
    GateError,
    load_master_style,
    load_tokens,
    require_master_font,
    style_hash,
)


HEADING_KINDS = frozenset({"heading_1", "chapter", "heading_3"})


def heading_kind(level: int) -> str:
    tokens = load_tokens()
    key = str(int(level))
    levels = (tokens.get("headings") or {}).get("levels") or {}
    kind = levels.get(key)
    if not isinstance(kind, str) or kind not in HEADING_KINDS:
        raise GateError(f"标题级别必须是 1 到 3，实际为 {level!r}")
    return kind


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(require_master_font()), int(size))


def _text_layout(text: str, kind: str) -> dict[str, Any]:
    """Build one text layer and resolve its exact clip transforms from the master snapshot."""
    master = load_master_style()
    tokens = load_tokens()
    palette = tokens[kind]
    role = master["roles"][palette["master_role"]]
    if kind == "subtitle":
        from .project import wrapped_lines

        lines = wrapped_lines(text, palette["max_line_units"])
        line_gap = int(palette["line_spacing"])
    else:
        lines = [text]
        line_gap = 0

    font = _font(int(palette["pixel_size"]))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    line_sizes: list[tuple[int, int]] = []
    for line in lines:
        bbox = probe.textbbox((0, 0), line, font=font)
        line_sizes.append((bbox[2] - bbox[0], bbox[3] - bbox[1]))
    pad_x = int(palette["padding_x"])
    pad_y = int(palette["padding_y"])
    max_width = int(palette.get("max_width", tokens["canvas"]["width"]))
    text_w = min(max_width - pad_x * 2, max(w for w, _ in line_sizes))
    line_h = max(h for _, h in line_sizes)
    box_w = text_w + pad_x * 2
    box_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap + pad_y * 2

    raw = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(raw)
    bg_rgb = ImageColor.getrgb(role["background"])
    draw.rounded_rectangle(
        (0, 0, box_w - 1, box_h - 1),
        radius=int(palette["radius"]),
        fill=(*bg_rgb, round(float(role["background_alpha"]) * 255)),
    )
    y = pad_y
    for line, (w, _) in zip(lines, line_sizes):
        draw.text(
            ((box_w - w) / 2.0, y),
            line,
            font=font,
            fill=role["text_color"],
        )
        y += line_h + line_gap

    canvas_w = int(tokens["canvas"]["width"])
    canvas_h = int(tokens["canvas"]["height"])
    placement = role.get("placement")
    placement_mode = placement.get("mode") if isinstance(placement, dict) else None
    anchor: dict[str, Any] | None = None
    if placement_mode == "left_top":
        # A native preset stores the sample title's center, not a reusable left margin.
        # Anchor every heading to its declared fixed edge and derive this instance's
        # transform from its own measured text box.
        left = int(round(float(placement["left_px"])))
        top = int(round(float(placement["top_px"])))
        anchor = {
            "mode": "left_top",
            "left_px": left,
            "top_px": top,
        }
    elif placement_mode == "top_center":
        anchor_center_x = float(placement["center_x_px"])
        left = int(round(anchor_center_x - raw.width / 2.0))
        top = int(round(float(placement["top_px"])))
        anchor = {
            "mode": "top_center",
            "center_x_px": anchor_center_x,
            "top_px": top,
        }
    elif placement_mode is not None:
        raise GateError(f"不支持的母版固定锚点模式：{placement_mode!r}")
    else:
        center_x = canvas_w / 2.0 + float(role["transform_x"]) * canvas_w / 2.0
        center_y = canvas_h / 2.0 - float(role["transform_y"]) * canvas_h / 2.0
        left = int(round(center_x - raw.width / 2.0))
        top = int(round(center_y - raw.height / 2.0))
        transform_x = float(role["transform_x"])
        transform_y = float(role["transform_y"])
    if placement_mode is not None:
        if left < 0 or top < 0 or left + raw.width > canvas_w or top + raw.height > canvas_h:
            raise GateError(
                f"{kind} 按固定锚点 {anchor} 渲染后超出画布："
                f"box={[left, top, left + raw.width, top + raw.height]}"
            )
        center_x = left + raw.width / 2.0
        center_y = top + raw.height / 2.0
        transform_x = (center_x - canvas_w / 2.0) / (canvas_w / 2.0)
        transform_y = (canvas_h / 2.0 - center_y) / (canvas_h / 2.0)
    else:
        left = max(0, min(canvas_w - raw.width, left))
        top = max(0, min(canvas_h - raw.height, top))
    return {
        "raw": raw,
        "canvas_width": canvas_w,
        "canvas_height": canvas_h,
        "box": [left, top, left + raw.width, top + raw.height],
        "left": left,
        "top": top,
        "width": raw.width,
        "height": raw.height,
        "transform_x": transform_x,
        "transform_y": transform_y,
        "role": role,
        "anchor": anchor,
        "placement_mode": placement_mode,
    }


def _text_layer(text: str, kind: str) -> Image.Image:
    """Render one text layer from the locked master snapshot and matching tokens."""
    layout = _text_layout(text, kind)
    canvas_w = layout["canvas_width"]
    canvas_h = layout["canvas_height"]
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    canvas.alpha_composite(layout["raw"], (layout["left"], layout["top"]))
    return canvas


def text_clip_settings(text: str, kind: str) -> dict[str, float]:
    """Return clip scale/transform values for one real text instance."""
    layout = _text_layout(text, kind)
    role = layout["role"]
    return {
        "scale_x": float(role["scale_x"]),
        "scale_y": float(role["scale_y"]),
        "transform_x": float(layout["transform_x"]),
        "transform_y": float(layout["transform_y"]),
        "rotation": float(role["rotation"]),
    }


def make_caption_png(text: str, target: Path) -> None:
    _text_layer(text, "subtitle").save(target)


def make_chapter_png(text: str, target: Path) -> None:
    make_heading_png(text, 2, target)


def make_heading_png(text: str, level: int, target: Path) -> None:
    _text_layer(text, heading_kind(level)).save(target)


def heading_anchor_expected(text: str, level: int) -> dict[str, Any]:
    kind = heading_kind(level)
    layout = _text_layout(text, kind)
    expected = {
        "level": int(level),
        "kind": kind,
        "role": kind,
        "text": text,
        "box": layout["box"],
        "left_px": layout["left"],
        "top_px": layout["top"],
        "anchor_mode": layout["placement_mode"],
        "anchor": layout["anchor"],
        "transform_x": layout["transform_x"],
        "transform_y": layout["transform_y"],
    }
    if layout["anchor"] and layout["anchor"].get("mode") == "top_center":
        expected["center_x_px"] = layout["anchor"]["center_x_px"]
    return expected


def chapter_anchor_expected(text: str) -> dict[str, Any]:
    return heading_anchor_expected(text, 2)


def verify_heading_png_anchor(
    text: str,
    level: int,
    path: Path,
    tolerance_px: int | None = None,
) -> dict[str, Any]:
    """Verify a heading PNG against the fixed anchor of its heading level."""
    expected = heading_anchor_expected(text, level)
    master = load_master_style()
    baseline = master.get("visual_baseline") or {}
    tolerance = int(baseline.get("tolerance_px", 6)) if tolerance_px is None else int(tolerance_px)
    errors: list[str] = []
    actual_box = None
    anchor_mode = expected.get("anchor_mode")
    if not Path(path).is_file():
        errors.append(f"{level} 级标题叠加图不存在：{path}")
    else:
        image = Image.open(path).convert("RGBA")
        bbox = image.getchannel("A").getbbox()
        if bbox is None:
            errors.append(f"{level} 级标题叠加图为空：{path}")
        else:
            actual_box = list(bbox)
            expected_box = expected["box"]
            top_ok = abs(int(bbox[1]) - int(expected_box[1])) <= tolerance
            if anchor_mode == "left_top":
                horizontal_ok = abs(int(bbox[0]) - int(expected_box[0])) <= tolerance
                anchor_desc = (
                    f"left_top ({expected_box[0]}, {expected_box[1]})"
                )
            elif anchor_mode == "top_center":
                actual_center_x = (int(bbox[0]) + int(bbox[2])) / 2.0
                expected_center_x = (int(expected_box[0]) + int(expected_box[2])) / 2.0
                horizontal_ok = abs(actual_center_x - expected_center_x) <= tolerance
                anchor_desc = (
                    f"top_center ({expected_center_x:g}, {expected_box[1]})"
                )
            else:
                horizontal_ok = all(
                    abs(int(a) - int(b)) <= tolerance
                    for a, b in zip(bbox, expected_box)
                )
                top_ok = horizontal_ok
                anchor_desc = str(expected_box)
            if not (horizontal_ok and top_ok):
                errors.append(
                    f"{level} 级标题 {text!r} 实际边界 {actual_box} "
                    f"偏离固定锚点 {anchor_desc}，容差 {tolerance}px"
                )
    return {
        "ok": not errors,
        "level": int(level),
        "role": expected["role"],
        "text": text,
        "actual_box": actual_box,
        "expected_box": expected["box"],
        "anchor_mode": anchor_mode,
        "anchor": expected.get("anchor"),
        "transform_x": expected["transform_x"],
        "transform_y": expected["transform_y"],
        "tolerance_px": tolerance,
        "errors": errors,
    }


def verify_chapter_png_anchor(text: str, path: Path, tolerance_px: int | None = None) -> dict[str, Any]:
    """Backward-compatible wrapper for the level-2 chapter title anchor."""
    return verify_heading_png_anchor(text, 2, path, tolerance_px=tolerance_px)


def _close_box(actual: tuple[int, int, int, int], expected: Any, tolerance: int) -> bool:
    if not (isinstance(expected, list) and len(expected) == 4):
        return False
    return all(abs(int(a) - int(b)) <= tolerance for a, b in zip(actual, expected))


def verify_master_visual_baseline() -> dict[str, Any]:
    """Compare the programmatic preview layer bounds against the locked master-cover baseline."""
    master = load_master_style()
    tokens = load_tokens()
    errors: list[str] = []
    baseline = master.get("visual_baseline")
    samples_report: dict[str, Any] = {}
    if not isinstance(baseline, dict):
        return {
            "ok": False,
            "profile": master.get("profile"),
            "style_hash": style_hash(),
            "errors": ["母版样式快照缺少 visual_baseline 视觉基准"],
            "samples": {},
        }
    canvas = baseline.get("canvas")
    expected_canvas = [tokens["canvas"]["width"], tokens["canvas"]["height"]]
    if canvas != expected_canvas:
        errors.append(f"母版视觉基准画布应为 {expected_canvas}，实际为 {canvas}")
    tolerance = int(baseline.get("tolerance_px", 6))
    if tolerance < 0 or tolerance > 12:
        errors.append("母版视觉基准 tolerance_px 必须在 0 到 12 之间")
    samples = baseline.get("samples")
    if not isinstance(samples, dict):
        samples = {}
    for role_name, renderer in (
        ("subtitle", make_caption_png),
        ("chapter", make_chapter_png),
    ):
        sample = samples.get(role_name)
        if not isinstance(sample, dict) or not isinstance(sample.get("text"), str):
            errors.append(f"母版视觉基准缺少 {role_name} 样例")
            continue
        layer = _text_layer(sample["text"], "subtitle" if role_name == "subtitle" else "chapter")
        actual_box = layer.getbbox()
        actual_glyph = layer.getchannel("A").point(
            lambda value: 255 if value >= 250 else 0
        ).getbbox()
        expected_box = sample.get("box")
        expected_glyph = sample.get("glyph_box")
        sample_errors: list[str] = []
        if actual_box is None or not _close_box(actual_box, expected_box, tolerance):
            sample_errors.append(
                f"{role_name} 文本框 {actual_box} 偏离母版封面基准 {expected_box}（容差 {tolerance}px）"
            )
        if actual_glyph is None or not _close_box(actual_glyph, expected_glyph, tolerance):
            sample_errors.append(
                f"{role_name} 文字墨迹 {actual_glyph} 偏离母版封面基准 {expected_glyph}（容差 {tolerance}px）"
            )
        if actual_box is not None:
            role = master["roles"][role_name]
            bg_rgb = ImageColor.getrgb(role["background"])
            expected_bg = (*bg_rgb, round(float(role["background_alpha"]) * 255))
            probe = (actual_box[0] + (actual_box[2] - actual_box[0]) // 2, actual_box[1] + 4)
            actual_bg = layer.getpixel(probe)
            if actual_bg != expected_bg:
                sample_errors.append(
                    f"{role_name} 背景像素 {actual_bg} 与母版 {expected_bg} 不一致"
                )
            text_rgb = ImageColor.getrgb(role["text_color"])
            region = layer.crop(actual_box)
            has_text_color = any(
                pixel[:3] == text_rgb and pixel[3] == 255
                for pixel in region.getdata()
            )
            if not has_text_color:
                sample_errors.append(f"{role_name} 未渲染出母版文字颜色 {role['text_color']}")
        errors.extend(sample_errors)
        samples_report[role_name] = {
            "ok": not sample_errors,
            "text": sample["text"],
            "actual_box": list(actual_box) if actual_box else None,
            "expected_box": expected_box,
            "actual_glyph_box": list(actual_glyph) if actual_glyph else None,
            "expected_glyph_box": expected_glyph,
            "tolerance_px": tolerance,
            "errors": sample_errors,
        }
    return {
        "ok": not errors,
        "profile": master.get("profile"),
        "style_hash": style_hash(),
        "source_cover_sha256": baseline.get("source_cover_sha256"),
        "errors": errors,
        "samples": samples_report,
    }


def master_consistency_errors() -> list[str]:
    try:
        report = verify_master_visual_baseline()
    except (DVError, OSError, ValueError) as exc:
        return [f"母版样式视觉基准校验失败：{exc}"]
    errors = [str(item) for item in report.get("errors") or []]
    try:
        master = load_master_style()
        tokens = load_tokens()
        canvas = tokens["canvas"]
        seen_anchors: dict[tuple[Any, ...], int] = {}
        for level in (1, 2, 3):
            try:
                kind = heading_kind(level)
            except DVError as exc:
                errors.append(str(exc))
                continue
            role = master["roles"][tokens[kind]["master_role"]]
            if int(role.get("heading_level") or 0) != level:
                errors.append(
                    f"母版 {level} 级标题角色的 heading_level 应为 {level}，"
                    f"实际为 {role.get('heading_level')!r}"
                )
            placement = role.get("placement") or {}
            mode = placement.get("mode")
            if mode not in {"left_top", "top_center"}:
                errors.append(f"母版 {level} 级标题必须声明固定锚点模式（left_top/top_center）")
                continue
            if mode == "left_top":
                left = float(placement.get("left_px", -1))
                top = float(placement.get("top_px", -1))
                if not (
                    0 <= left < int(canvas["width"])
                    and 0 <= top < int(canvas["height"])
                ):
                    errors.append(f"母版 {level} 级标题 left_top 锚点超出画布：({left}, {top})")
                signature = ("left_top", left, top)
            else:
                center_x = float(placement.get("center_x_px", -1))
                top = float(placement.get("top_px", -1))
                if not (
                    0 <= center_x <= int(canvas["width"])
                    and 0 <= top < int(canvas["height"])
                ):
                    errors.append(f"母版 {level} 级标题 top_center 锚点超出画布：({center_x}, {top})")
                signature = ("top_center", center_x, top)
            if signature in seen_anchors:
                errors.append(
                    f"母版 {level} 级标题与 {seen_anchors[signature]} 级标题使用了相同的固定锚点：{signature}"
                )
            else:
                seen_anchors[signature] = level
            if level == 2:
                baseline = (master.get("visual_baseline") or {}).get("samples", {}).get("chapter", {})
                expected_box = baseline.get("box")
                tolerance = int((master.get("visual_baseline") or {}).get("tolerance_px", 6))
                if mode != "left_top":
                    errors.append("母版二级标题必须沿用母版封面的 left_top 锚定模式")
                elif not (
                    isinstance(expected_box, list)
                    and len(expected_box) == 4
                    and abs(float(placement.get("left_px", -999)) - float(expected_box[0])) <= tolerance
                    and abs(float(placement.get("top_px", -999)) - float(expected_box[1])) <= tolerance
                ):
                    errors.append("母版二级标题 left_top 锚点与母版封面视觉基准不一致")
    except (DVError, OSError, KeyError, TypeError, ValueError) as exc:
        errors.append(f"母版标题锚点校验失败：{exc}")
    return errors


def assert_master_visual_baseline() -> dict[str, Any]:
    report = verify_master_visual_baseline()
    if not report.get("ok"):
        raise GateError("母版样式视觉基准校验失败：" + "；".join(report.get("errors") or []))
    return report
