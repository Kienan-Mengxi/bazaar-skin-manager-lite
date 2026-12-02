#!/usr/bin/env python3
"""Precision arched-frame clipping and position/scale transforms for portraits & standing art."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

# Calibrated against The Bazaar's in-match hero portrait frame and upper event icon frame
# on a 1024x1024 portrait_gameplay canvas.
REF_SIZE = 1024.0
INNER_LEFT = 62.0
INNER_RIGHT = 962.0
INNER_BOTTOM = 938.0
ARCH_SHOULDER_Y = 278.0
ARCH_PEAK_Y = 168.0
BOTTOM_CORNER_RADIUS = 18.0


def _arch_outline_points(width: float, height: float) -> list[tuple[float, float]]:
    sx = width / REF_SIZE
    sy = height / REF_SIZE

    left = INNER_LEFT * sx
    right = INNER_RIGHT * sx
    bottom = INNER_BOTTOM * sy
    shoulder = ARCH_SHOULDER_Y * sy
    peak = ARCH_PEAK_Y * sy
    r_bot = BOTTOM_CORNER_RADIUS * min(sx, sy)
    cx = (left + right) * 0.5
    half_w = (right - left) * 0.5

    pts: list[tuple[float, float]] = []

    arch_steps = 128
    for i in range(arch_steps + 1):
        u = left + (right - left) * (i / arch_steps)
        t = abs(u - cx) / half_w
        arch_ratio = 0.80 * (1.0 - t * t) + 0.20 * (1.0 - t)
        v = shoulder - (shoulder - peak) * arch_ratio
        pts.append((u, v))

    pts.append((right, bottom - r_bot))
    for i in range(1, 17):
        ang = (math.pi * 0.5) * (i / 16.0)
        pts.append(
            (
                right - r_bot + r_bot * math.cos(ang),
                bottom - r_bot + r_bot * math.sin(ang),
            )
        )

    pts.append((left + r_bot, bottom))
    for i in range(1, 17):
        ang = math.pi * 0.5 + (math.pi * 0.5) * (i / 16.0)
        pts.append(
            (
                left + r_bot + r_bot * math.cos(ang),
                bottom - r_bot + r_bot * math.sin(ang),
            )
        )

    pts.append((left, shoulder))
    return pts


def build_arched_portrait_mask(
    size: tuple[int, int],
    *,
    supersample: int = 4,
) -> Image.Image:
    """Return an antialiased L-mode mask matching The Bazaar's arched portrait inner frame."""
    width, height = size
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid portrait image size: {size}")
    w = width * supersample
    h = height * supersample
    pts = _arch_outline_points(float(w), float(h))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def transform_image_on_canvas(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    anchor: tuple[float, float] = (0.5, 0.5),
) -> Image.Image:
    """Non-destructively scale and translate an RGBA image within its original canvas size.

    ``offset_x`` (right positive) and ``offset_y`` (down positive) are normalized
    in 1024-px reference units so values remain consistent across image resolutions.
    """
    image = source.convert("RGBA")
    scale = max(0.1, min(4.0, float(scale)))
    if abs(scale - 1.0) < 1e-4 and abs(offset_x) < 1e-4 and abs(offset_y) < 1e-4:
        return image

    cw, ch = image.size
    new_w = max(1, round(cw * scale))
    new_h = max(1, round(ch * scale))
    scaled = image.resize((new_w, new_h), Image.Resampling.LANCZOS)

    ax, ay = anchor
    px = round(cw * ax - new_w * ax + float(offset_x) * (cw / REF_SIZE))
    py = round(ch * ay - new_h * ay + float(offset_y) * (ch / REF_SIZE))

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    canvas.paste(scaled, (px, py), scaled)
    return canvas


def apply_arched_portrait_mask(source: Image.Image) -> Image.Image:
    """Clip an RGBA image to the in-match arched portrait frame while preserving existing alpha."""
    image = source.convert("RGBA")
    mask = build_arched_portrait_mask(image.size)
    image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    return image


def apply_portrait_transform_and_clip(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
) -> Image.Image:
    """Apply user position/scale transform then clip cleanly to the arched inner frame."""
    transformed = transform_image_on_canvas(
        source,
        offset_x=offset_x,
        offset_y=offset_y,
        scale=scale,
        anchor=(0.5, 0.5),
    )
    return apply_arched_portrait_mask(transformed)


def render_portrait_preview_with_frame(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    preview_size: int = 360,
) -> Image.Image:
    """Render an interactive dark-theme preview showing the clipped portrait + arch guide."""
    canvas = Image.new("RGBA", (preview_size, preview_size), (19, 24, 34, 255))
    # Subtle dark checkerboard inside the arched area
    draw = ImageDraw.Draw(canvas, "RGBA")
    tile = 16
    for y in range(0, preview_size, tile):
        for x in range(0, preview_size, tile):
            if ((x // tile) + (y // tile)) % 2:
                draw.rectangle([x, y, x + tile, y + tile], fill=(24, 30, 42, 255))

    # Draw dim ghost of unclipped image so user sees what lies outside the arch
    transformed = transform_image_on_canvas(
        source,
        offset_x=offset_x,
        offset_y=offset_y,
        scale=scale,
        anchor=(0.5, 0.5),
    ).resize((preview_size, preview_size), Image.Resampling.LANCZOS)
    ghost = transformed.copy()
    ghost.putalpha(ghost.getchannel("A").point(lambda a: int(a * 0.22)))
    canvas.alpha_composite(ghost)

    # Composite crisp arch-clipped portrait on top
    mask = build_arched_portrait_mask((preview_size, preview_size), supersample=2)
    clipped = transformed.copy()
    clipped.putalpha(ImageChops.multiply(clipped.getchannel("A"), mask))
    canvas.alpha_composite(clipped)

    # Draw warm gold-orange frame outline matching The Bazaar's in-match hero frame
    pts = _arch_outline_points(float(preview_size), float(preview_size))
    pts.append(pts[0])
    draw.line(pts, fill=(245, 158, 11, 230), width=3)
    return canvas


def render_standing_preview(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    preview_size: tuple[int, int] = (320, 400),
) -> Image.Image:
    """Render a dark-theme preview of standing_overlay anchored to bottom center."""
    pw, ph = preview_size
    canvas = Image.new("RGBA", (pw, ph), (19, 24, 34, 255))
    draw = ImageDraw.Draw(canvas, "RGBA")
    tile = 16
    for y in range(0, ph, tile):
        for x in range(0, pw, tile):
            if ((x // tile) + (y // tile)) % 2:
                draw.rectangle([x, y, x + tile, y + tile], fill=(24, 30, 42, 255))

    transformed = transform_image_on_canvas(
        source,
        offset_x=offset_x,
        offset_y=offset_y,
        scale=scale,
        anchor=(0.5, 1.0),
    )
    fitted = transformed.copy()
    fitted.thumbnail((pw - 16, ph - 16), Image.Resampling.LANCZOS)
    ox = (pw - fitted.width) // 2
    oy = (ph - fitted.height) // 2
    canvas.alpha_composite(fitted, (ox, oy))
    draw.rectangle(
        [ox, oy, ox + fitted.width - 1, oy + fitted.height - 1],
        outline=(59, 130, 246, 160),
        width=2,
    )
    return canvas


def clip_portrait_file_in_place(
    path: Path,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
) -> bool:
    """Apply optional position/scale transform and arched clipping to a PNG file in place."""
    if not path.is_file():
        return False
    with Image.open(path) as loaded:
        clipped = apply_portrait_transform_and_clip(
            loaded,
            offset_x=offset_x,
            offset_y=offset_y,
            scale=scale,
        )
    clipped.save(path, format="PNG")
    return True


def transform_standing_file_in_place(
    path: Path,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
) -> bool:
    """Apply position/scale transform (bottom-center anchored) to standing_overlay in place."""
    if not path.is_file():
        return False
    if abs(scale - 1.0) < 1e-4 and abs(offset_x) < 1e-4 and abs(offset_y) < 1e-4:
        return False
    with Image.open(path) as loaded:
        transformed = transform_image_on_canvas(
            loaded,
            offset_x=offset_x,
            offset_y=offset_y,
            scale=scale,
            anchor=(0.5, 1.0),
        )
    transformed.save(path, format="PNG")
    return True
