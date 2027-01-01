"""Pillow renderer for vision-board wallpaper and social-story exports."""

from __future__ import annotations

import io
import math
import textwrap
from dataclasses import dataclass
from typing import Any, Callable

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps


@dataclass(frozen=True)
class RenderPreset:
    width: int
    height: int
    watermark: bool = True


PRESETS = {
    "lockscreen_9_16": RenderPreset(2160, 3840),
    "ig_story": RenderPreset(1080, 1920),
    "desktop_16_9": RenderPreset(3840, 2160),
}


class CutoutUnavailable(RuntimeError):
    pass


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ("DejaVuSans-Bold.ttf", "Arial Bold.ttf")
        if bold
        else ("DejaVuSans.ttf", "Arial.ttf")
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _load_image(key: str, asset_loader: Callable[[str], bytes]) -> Image.Image:
    content = asset_loader(key)
    with Image.open(io.BytesIO(content)) as source:
        return source.convert("RGBA")


def _cutout(image: Image.Image) -> Image.Image:
    try:
        from rembg import remove
    except ImportError as error:
        raise CutoutUnavailable(
            "Sticker background removal needs the optional 'cutout' dependency."
        ) from error
    result = remove(image)
    if not isinstance(result, Image.Image):
        raise ValueError("Sticker cutout returned an invalid image.")
    return result.convert("RGBA")


def render_board(
    board: dict[str, Any],
    preset_name: str,
    asset_loader: Callable[[str], bytes],
    *,
    show_manifested_badges: bool = True,
    watermark: bool | None = None,
) -> bytes:
    preset = PRESETS.get(preset_name)
    if preset is None:
        raise ValueError(f"Unknown render preset: {preset_name}")

    background = board.get("background_hex", "#211A2C")
    try:
        background_color = ImageColor.getcolor(background, "RGBA")
    except ValueError as error:
        raise ValueError("Board background_hex must be a valid color.") from error

    width, height = preset.width, preset.height
    base = Image.new("RGBA", (width, height), background_color)
    draw = ImageDraw.Draw(base)
    canvas_json = board.get("canvas_json") or {}
    canvas_size = canvas_json.get("canvas_size", {})
    source_width = max(1.0, float(canvas_size.get("width", 360)))
    source_height = max(1.0, float(canvas_size.get("height", 640)))
    x_scale = width / source_width
    y_scale = height / source_height

    for element in sorted(
        canvas_json.get("elements", []), key=lambda item: int(item.get("z_index", 0))
    ):
        x = float(element.get("x", 0)) * x_scale
        y = float(element.get("y", 0)) * y_scale
        caption = str(element.get("caption") or "")
        image_key = element.get("image_url")
        if image_key:
            image = _load_image(image_key, asset_loader)
            if element.get("is_sticker"):
                image = _cutout(image)
            item_width = max(
                1,
                round(
                    float(element.get("width", 160))
                    * float(element.get("scale", 1))
                    * x_scale
                ),
            )
            item_height = max(
                1,
                round(
                    float(element.get("height", 160))
                    * float(element.get("scale", 1))
                    * y_scale
                ),
            )
            image = ImageOps.contain(
                image,
                (item_width, item_height),
                method=Image.Resampling.LANCZOS,
            )
            rotation = max(-45.0, min(45.0, float(element.get("rotation", 0))))
            if rotation:
                original_width, original_height = image.size
                image = image.rotate(
                    -rotation, resample=Image.Resampling.BICUBIC, expand=True
                )
                x += (original_width - image.width) / 2
                y += (original_height - image.height) / 2
            base.alpha_composite(image, (round(x), round(y)))

        if caption:
            font_size = max(28, round(38 * y_scale))
            font = _font(font_size, bold=True)
            max_chars = max(10, round(28 * source_width / 360))
            wrapped = textwrap.fill(caption, width=max_chars)
            text_y = y + (float(element.get("height", 160)) * y_scale if image_key else 0)
            draw.multiline_text(
                (round(x), round(text_y)),
                wrapped,
                fill="#FFFFFF",
                font=font,
                spacing=max(4, round(font_size * 0.18)),
                stroke_width=max(1, font_size // 18),
                stroke_fill="#211A2C",
            )

        if show_manifested_badges and element.get("is_manifested"):
            badge_font = _font(max(24, round(28 * y_scale)), bold=True)
            badge_x = round(x)
            badge_y = round(y + min(0, float(element.get("height", 160)) * y_scale))
            text = "MANIFESTED"
            bounds = draw.textbbox((0, 0), text, font=badge_font)
            badge_width = bounds[2] - bounds[0] + max(20, round(32 * x_scale))
            badge_height = bounds[3] - bounds[1] + max(16, round(24 * y_scale))
            draw.rounded_rectangle(
                (badge_x, badge_y, badge_x + badge_width, badge_y + badge_height),
                radius=max(8, round(12 * x_scale)),
                fill="#D4AF37",
            )
            draw.text(
                (badge_x + 12, badge_y + 6),
                text,
                font=badge_font,
                fill="#211A2C",
            )

    use_watermark = preset.watermark if watermark is None else watermark
    if use_watermark:
        mark_font = _font(max(22, round(width * 0.018)))
        margin = max(24, round(width * 0.03))
        mark = "Nufold"
        bounds = draw.textbbox((0, 0), mark, font=mark_font)
        draw.text(
            (width - (bounds[2] - bounds[0]) - margin, height - bounds[3] - margin),
            mark,
            font=mark_font,
            fill=(255, 255, 255, 150),
        )

    output = io.BytesIO()
    base.save(output, format="PNG", optimize=True)
    return output.getvalue()


def render_wheel(scores: list[dict[str, Any]]) -> bytes:
    size = 520
    center = (size // 2, 250)
    radius = 158
    image = Image.new("RGBA", (size, size), "#FFFFFF")
    draw = ImageDraw.Draw(image)
    label_font = _font(14)
    points = []
    for level in (25, 50, 75, 100):
        ring = []
        for index in range(8):
            angle = -math.pi / 2 + index * 2 * math.pi / 8
            ring.append(
                (
                    center[0] + math.cos(angle) * radius * level / 100,
                    center[1] + math.sin(angle) * radius * level / 100,
                )
            )
        draw.line(ring + [ring[0]], fill="#D9D3E2", width=1)

    for index, aspect in enumerate(scores):
        angle = -math.pi / 2 + index * 2 * math.pi / 8
        outer = (
            center[0] + math.cos(angle) * radius,
            center[1] + math.sin(angle) * radius,
        )
        draw.line([center, outer], fill="#D9D3E2", width=1)
        distance = radius + 54
        label_x = center[0] + math.cos(angle) * distance
        label_y = center[1] + math.sin(angle) * distance
        label = aspect["name"].replace(" & ", "\n& ")
        bounds = draw.multiline_textbbox((0, 0), label, font=label_font, align="center")
        draw.multiline_text(
            (label_x - (bounds[2] - bounds[0]) / 2, label_y - 10),
            label,
            font=label_font,
            fill="#3A3342",
            align="center",
        )
        value = max(0, min(100, float(aspect["score"]))) / 100
        points.append(
            (
                center[0] + math.cos(angle) * radius * value,
                center[1] + math.sin(angle) * radius * value,
            )
        )

    if points:
        draw.polygon(points, fill=(124, 58, 237, 58), outline="#7C3AED")
        for point in points:
            draw.ellipse(
                (point[0] - 4, point[1] - 4, point[0] + 4, point[1] + 4),
                fill="#7C3AED",
            )

    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
