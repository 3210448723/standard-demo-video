from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageFont

from .common import (
    ASSETS,
    GateError,
    export_background_offset,
    load_master_style,
    require_master_font,
    style_hash,
    write_json,
)


PRESET_NAMES = {
    "T1": ("subtitle", "T1_主字幕", "【主字幕示例】 点击此处提交当前订单审批", 24),
    "H1": ("heading_1", "H1_一级标题", "【一级标题示例】 智能调度演示系统", 25),
    "T2": ("chapter", "T2_章节标题", "【流程示例】 01 订单审批流程演示", 24),
    "H3": ("heading_3", "H3_三级标题", "【三级标题示例】 采场分配与溜井库存明细", 22),
    "T3": ("review", "T3_审校备注", "审校备注：不得进入正式导出", 18),
}


def _rgb_float(hex_color: str) -> list[float]:
    return [round(channel / 255.0, 12) for channel in ImageColor.getrgb(hex_color)]


def _cover(
    role: dict[str, Any],
    text: str,
    target: Path,
    *,
    key: str,
    font_px: int,
) -> None:
    image = Image.new("RGB", (520, 220), (244, 246, 250))
    draw = ImageDraw.Draw(image)
    font_file = require_master_font()
    font = ImageFont.truetype(str(font_file), int(font_px))
    box = draw.textbbox((0, 0), text, font=font)
    while box[2] - box[0] > 460:
        text = text[:-2] + "…"
        box = draw.textbbox((0, 0), text, font=font)
    text_w = box[2] - box[0]
    text_h = box[3] - box[1]
    placement = role.get("placement")
    placement_mode = placement.get("mode") if isinstance(placement, dict) else None
    if placement_mode == "left_top":
        x = int(round(float(placement["left_px"]) * 520.0 / 1920.0))
        y = int(round(float(placement["top_px"]) * 220.0 / 1080.0))
    elif placement_mode == "top_center":
        x, y = max(8, (520 - text_w) // 2), int(
            round(float(placement["top_px"]) * 220.0 / 1080.0)
        )
    elif key == "T3":
        x, y = max(8, 520 - text_w - 24), 220 - text_h - 30
    else:
        x, y = max(8, (520 - text_w) // 2), 220 - text_h - 30
    pad_x = max(8, int(round(font_px * 0.55)))
    pad_y = max(6, int(round(font_px * 0.42)))
    x = max(pad_x, min(520 - pad_x - text_w, x))
    y = max(pad_y, min(220 - pad_y - text_h, y))
    alpha = float(role["background_alpha"])
    bg = ImageColor.getrgb(role["background"])
    base = (244, 246, 250)
    fill = tuple(int(round(alpha * c + (1.0 - alpha) * b)) for c, b in zip(bg, base))
    draw.rounded_rectangle(
        (x - pad_x, y - pad_y, x + text_w + pad_x, y + text_h + pad_y),
        radius=10,
        fill=fill,
    )
    draw.text((x, y - box[1]), text, font=font, fill=role["text_color"])
    image.save(target, quality=92)


def _payload(
    role: dict[str, Any],
    font_family: str,
    name: str,
    text: str,
    cover_name: str,
) -> dict[str, Any]:
    # Mirrors Jianying 11.9 Text_V2 preset version 6 using the locked master style.
    color = role["text_color"]
    rgb = _rgb_float(color)
    vertical_offset = export_background_offset(float(role["frame_vertical_offset_ui"]))
    horizontal_offset = export_background_offset(float(role["frame_horizontal_offset_ui"]))
    return {
        "content": text + "\n",
        "cover_image_path": cover_name,
        "extra_info": {
            "app_version": "11.9.3.14945",
            "channel": "jianyingpro_0",
            "platform": "windows",
        },
        "name": name,
        "resources": [],
        "style": {
            "alignment": int(role["alignment"]),
            "arrange_checked": True,
            "border_color": "",
            "border_item_checked": False,
            "border_width": 0.0,
            "color": color,
            "fill_color": json.dumps({"render_type": "solid", "solid": {"alpha": 1.0, "color": rgb}}),
            "fixed_height": -1.0,
            "fixed_width": -1.0,
            "font_name": font_family,
            "font_resource_id": "",
            "font_size": role["font_size"],
            "frame_alpha": role["background_alpha"],
            "frame_angle": role["background_round_radius"],
            "frame_color": role["background"],
            "frame_height": role["frame_height"],
            "frame_horizontal_offset": horizontal_offset,
            "frame_item_checked": True,
            "frame_style": int(role["background_style"]),
            "frame_vertical_offset": vertical_offset,
            "frame_width": role["frame_width"],
            "global_alpha": role["global_alpha"],
            "has_bold_width": bool(role["has_bold_width"]),
            "has_underline": bool(role["has_underline"]),
            "italic_degree": role["italic_degree"],
            "letter_spacing": role["letter_spacing"],
            "line_spacing": role["line_spacing"],
            "position_size_checked": True,
            "rotation": role["rotation"],
            "scale_x": role["scale_x"],
            "scale_y": role["scale_y"],
            "shadow_checked": False,
            "text_alpha": role["text_alpha"],
            "transform_x": role["transform_x"],
            "transform_y": role["transform_y"],
            "type_setting": role["type_setting"],
            "uniform_scale_enabled": bool(role["uniform_scale_enabled"]),
        },
        "type": 1,
        "version": 6,
    }


def build_asset_presets(root: Path | None = None) -> dict[str, Any]:
    master = load_master_style()
    target_root = Path(root) if root is not None else ASSETS / "jianying" / "presets"
    target_root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schema": 3,
        "format": "JianyingPro Text_V2 version 6 (validated on 11.9.3.14945)",
        "style_profile": master["profile"],
        "style_hash": style_hash(),
        "font": master["font"]["family"],
        "heading_levels": {"1": "heading_1", "2": "chapter", "3": "heading_3"},
        "presets": [],
    }
    for key, (role_name, name, sample, font_px) in PRESET_NAMES.items():
        role = master["roles"][role_name]
        cover = target_root / f"{name}_cover.jpg"
        _cover(role, sample, cover, key=key, font_px=font_px)
        preset = target_root / f"{name}.textpreset"
        payload = _payload(
            role,
            master["font"]["family"],
            name,
            sample,
            cover.name,
        )
        preset.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        manifest["presets"].append({
            "key": key,
            "role": role_name,
            "name": name,
            "file": preset.name,
            "cover": cover.name,
            "font": master["font"]["family"],
            "heading_level": role.get("heading_level"),
            "anchor": role.get("placement"),
        })
    write_json(target_root / "manifest.json", manifest)
    return manifest


def install_presets(*, backup: bool = True) -> dict[str, Any]:
    raise GateError(
        "用户母版草稿与剪映原生预设为只读基准，禁止覆盖或重新安装。"
        "草稿生成时已直接写入锁定母版样式；如需导出随 Skill 分发的样式资产，"
        "请运行 `dv presets`（不带 --install）。"
    )
