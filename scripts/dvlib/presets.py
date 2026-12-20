from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageFont

from .common import ASSETS, GateError, load_tokens, now_utc, read_json, write_json


PRESET_NAMES = {
    "T1": ("subtitle", "T1_主字幕", "主字幕示例：请把讲解内容和字幕同步展示"),
    "T2": ("chapter", "T2_章节标题", "3.1  标准任务分派"),
    "T3": ("review", "T3_审校备注", "审校备注：不得进入正式导出"),
}


def _cover(palette: dict[str, Any], text: str, target: Path, *, top: bool = False) -> None:
    image = Image.new("RGB", (520, 220), ImageColor.getrgb(palette["background"]))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(ASSETS / "fonts" / load_tokens()["font"]["bold"]), 30 if top else 24)
    box = draw.textbbox((0, 0), text, font=font)
    while box[2] - box[0] > 460:
        text = text[:-2] + "…"
        box = draw.textbbox((0, 0), text, font=font)
    x = (520 - (box[2] - box[0])) // 2
    y = 48 if top else (220 - (box[3] - box[1])) // 2
    draw.rounded_rectangle((x - 18, y - 12, x + (box[2] - box[0]) + 18, y + (box[3] - box[1]) + 12), radius=12, fill=ImageColor.getrgb(palette["background"]), outline="#546A8C")
    draw.text((x, y), text, font=font, fill=palette["text_color"])
    image.save(target, quality=92)


def _payload(
    key: str,
    palette: dict[str, Any],
    name: str,
    text: str,
    cover_name: str,
    *,
    font_family: str,
) -> dict[str, Any]:
    # This mirrors Jianying 11.9 Text_V2 preset version 6 without machine-specific absolute paths.
    color = palette["text_color"]
    rgb = [v / 255 for v in ImageColor.getrgb(color)]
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
            "alignment": 1,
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
            "font_size": palette["jianying_font_size"],
            "frame_alpha": palette["background_alpha"],
            "frame_angle": min(1.0, palette["radius"] / 40.0),
            "frame_color": palette["background"],
            "frame_height": palette["jianying_frame_height"],
            "frame_horizontal_offset": 0.0,
            "frame_item_checked": True,
            "frame_style": 1,
            "frame_vertical_offset": palette["jianying_frame_vertical_offset"],
            "frame_width": palette["jianying_frame_width"],
            "global_alpha": 1.0,
            "has_bold_width": key == "chapter",
            "has_underline": False,
            "italic_degree": 0,
            "letter_spacing": 0.0,
            "line_spacing": 0.02,
            "position_size_checked": True,
            "rotation": 0.0,
            "scale_x": palette["jianying_scale"],
            "scale_y": palette["jianying_scale"],
            "shadow_checked": False,
            "text_alpha": 1.0,
            "transform_x": 0.0,
            "transform_y": palette.get("jianying_transform_y", 0.0),
            "type_setting": 0,
            "uniform_scale_enabled": True,
        },
        "type": 1,
        "version": 6,
    }


def build_asset_presets(root: Path | None = None) -> dict[str, Any]:
    tokens = load_tokens()
    target_root = Path(root) if root is not None else ASSETS / "jianying" / "presets"
    target_root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schema": 1,
        "format": "JianyingPro Text_V2 version 6 (validated on 11.9.3.14945)",
        "font": tokens["font"]["family"],
        "presets": [],
    }
    for key, (palette_name, name, sample) in PRESET_NAMES.items():
        palette = tokens[palette_name]
        cover = target_root / f"{name}_cover.jpg"
        _cover(palette, sample, cover, top=(key == "T2"))
        preset = target_root / f"{name}.textpreset"
        payload = _payload(
            palette_name,
            palette,
            name,
            sample,
            cover.name,
            font_family=tokens["font"]["family"],
        )
        preset.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        manifest["presets"].append({
            "key": key,
            "name": name,
            "file": preset.name,
            "cover": cover.name,
            "font": tokens["font"]["family"],
        })
    write_json(target_root / "manifest.json", manifest)
    return manifest


def install_presets(*, backup: bool = True) -> dict[str, Any]:
    build_asset_presets()
    src = ASSETS / "jianying" / "presets"
    local_value = os.environ.get("LOCALAPPDATA")
    if not local_value:
        raise GateError("缺少 LOCALAPPDATA，无法定位剪映预设目录。")
    local = Path(local_value)
    target = local / "JianyingPro" / "User Data" / "Presets" / "Text_V2"
    target.mkdir(parents=True, exist_ok=True)
    backup_dir = None
    if backup and target.exists():
        backup_dir = target.with_name(f"Text_V2.backup-{now_utc().replace(':', '-')}")
        shutil.copytree(target, backup_dir)
    installed = []
    for preset in src.glob("*.textpreset"):
        payload = read_json(preset)
        cover_name = Path(payload["cover_image_path"]).name
        target_cover = target / cover_name
        shutil.copy2(src / cover_name, target_cover)
        payload["cover_image_path"] = target_cover.as_posix()
        (target / preset.name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        installed.append(str(target / preset.name))
    return {
        "target": str(target),
        "backup": str(backup_dir) if backup_dir else None,
        "installed": installed,
        "note": "预设不使用加密草稿，也不会绕过剪映功能。首次使用前先退出并重开剪映。",
    }
