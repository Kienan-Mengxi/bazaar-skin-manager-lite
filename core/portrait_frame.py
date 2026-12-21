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


def build_open_top_portrait_mask(
    size: tuple[int, int],
    *,
    supersample: int = 4,
) -> Image.Image:
    """Return an antialiased L-mode mask clipped on left/bottom/right with the top arch left open (3D pop-out)."""
    width, height = size
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid portrait image size: {size}")
    w = float(width * supersample)
    h = float(height * supersample)
    sx = w / REF_SIZE
    sy = h / REF_SIZE
    left = INNER_LEFT * sx
    right = INNER_RIGHT * sx
    bottom = INNER_BOTTOM * sy
    r_bot = BOTTOM_CORNER_RADIUS * min(sx, sy)

    pts: list[tuple[float, float]] = [
        (left, 0.0),
        (right, 0.0),
        (right, bottom - r_bot),
    ]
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
    pts.append((left, 0.0))

    mask = Image.new("L", (int(w), int(h)), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def has_transparent_portrait_backdrop(source: Image.Image) -> bool:
    """Detect whether a portrait image is a transparent cutout suitable for 3D open-top pop-out."""
    rgba = source.convert("RGBA")
    w, h = rgba.size
    if w < 16 or h < 16:
        return False
    alpha = rgba.getchannel("A")
    # Sample top corners & top edge band: cutouts have transparent upper corners/sky
    band_h = max(4, int(h * 0.10))
    samples = [
        alpha.getpixel((2, 2)),
        alpha.getpixel((w - 3, 2)),
        alpha.getpixel((int(w * 0.12), 2)),
        alpha.getpixel((int(w * 0.88), 2)),
        alpha.getpixel((2, band_h)),
        alpha.getpixel((w - 3, band_h)),
        alpha.getpixel((int(w * 0.12), band_h)),
        alpha.getpixel((int(w * 0.88), band_h)),
    ]
    transparent_count = sum(1 for a in samples if a < 24)
    return transparent_count >= 6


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


def apply_arched_portrait_mask(
    source: Image.Image,
    *,
    pop_out_top: bool = False,
) -> Image.Image:
    """Clip an RGBA image to the in-match portrait frame (closed arch or open-top 3D pop-out)."""
    image = source.convert("RGBA")
    mask = (
        build_open_top_portrait_mask(image.size)
        if pop_out_top
        else build_arched_portrait_mask(image.size)
    )
    image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    return image


def apply_portrait_transform_and_clip(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    pop_out_top: bool = False,
) -> Image.Image:
    """Apply user position/scale transform then clip cleanly to the portrait frame."""
    transformed = transform_image_on_canvas(
        source,
        offset_x=offset_x,
        offset_y=offset_y,
        scale=scale,
        anchor=(0.5, 0.5),
    )
    return apply_arched_portrait_mask(transformed, pop_out_top=pop_out_top)


def build_portrait_frame_layers(
    preview_size: int = 360,
    *,
    pop_out_top: bool = True,
    background_image: Image.Image | None = None,
) -> tuple[Image.Image, Image.Image, Image.Image | None]:
    """Build reusable preview layers for live Spine portrait rendering.

    Returns ``(underlay_rgba, clip_mask_L, overlay_frame_rgba_or_None)`` where:
    - ``underlay_rgba`` is an opaque (preview_size, preview_size) dark checkerboard
      with optional arch-clipped ``background_image`` and (when ``pop_out_top`` is True)
      the gold arch frame drawn behind the character.
    - ``clip_mask_L`` is the open-top or closed-arch clip mask matching in-game geometry.
    - ``overlay_frame`` is ``None`` for open-top mode, or the gold arch frame on
      transparent RGBA to composite on top in closed-arch mode.
    """
    underlay = Image.new("RGBA", (preview_size, preview_size), (19, 24, 34, 255))
    draw = ImageDraw.Draw(underlay, "RGBA")
    tile = 16
    for y in range(0, preview_size, tile):
        for x in range(0, preview_size, tile):
            if ((x // tile) + (y // tile)) % 2:
                draw.rectangle([x, y, x + tile, y + tile], fill=(24, 30, 42, 255))

    arch_mask = build_arched_portrait_mask((preview_size, preview_size), supersample=2)
    if background_image is not None:
        bg_resized = background_image.convert("RGBA").resize(
            (preview_size, preview_size), Image.Resampling.LANCZOS
        )
        bg_resized.putalpha(ImageChops.multiply(bg_resized.getchannel("A"), arch_mask))
        underlay.alpha_composite(bg_resized)

    pts = _arch_outline_points(float(preview_size), float(preview_size))
    pts.append(pts[0])

    if pop_out_top:
        fdraw = ImageDraw.Draw(underlay, "RGBA")
        fdraw.line(pts, fill=(180, 108, 12, 235), width=7)
        fdraw.line(pts, fill=(245, 168, 28, 245), width=3)
        clip_mask = build_open_top_portrait_mask((preview_size, preview_size), supersample=2)
        return underlay, clip_mask, None

    overlay = Image.new("RGBA", (preview_size, preview_size), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay, "RGBA")
    odraw.line(pts, fill=(245, 158, 11, 230), width=3)
    return underlay, arch_mask, overlay


def render_portrait_preview_with_frame(
    source: Image.Image,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    preview_size: int = 360,
    pop_out_top: bool = False,
    background_image: Image.Image | None = None,
) -> Image.Image:
    """Render an interactive dark-theme preview showing the clipped portrait + arch guide.

    When ``pop_out_top`` is True, draws the optional ``background_image`` inside the
    closed arch, then the gold arch frame, and finally the open-top character ON TOP
    of the arch to faithfully preview the in-game 3D pop-out layering.
    """
    canvas = Image.new("RGBA", (preview_size, preview_size), (19, 24, 34, 255))
    # Subtle dark checkerboard inside the preview area
    draw = ImageDraw.Draw(canvas, "RGBA")
    tile = 16
    for y in range(0, preview_size, tile):
        for x in range(0, preview_size, tile):
            if ((x // tile) + (y // tile)) % 2:
                draw.rectangle([x, y, x + tile, y + tile], fill=(24, 30, 42, 255))

    arch_mask = build_arched_portrait_mask((preview_size, preview_size), supersample=2)

    # Layer 1: Optional portrait_background clipped to the closed inner arch
    if background_image is not None:
        bg_resized = background_image.convert("RGBA").resize(
            (preview_size, preview_size), Image.Resampling.LANCZOS
        )
        bg_resized.putalpha(ImageChops.multiply(bg_resized.getchannel("A"), arch_mask))
        canvas.alpha_composite(bg_resized)

    # Transform foreground portrait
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

    pts = _arch_outline_points(float(preview_size), float(preview_size))
    pts.append(pts[0])

    if pop_out_top:
        # Layer 2 (behind character): Gold-orange arch frame
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.line(pts, fill=(180, 108, 12, 235), width=7)
        draw.line(pts, fill=(245, 168, 28, 245), width=3)

        # Layer 3 (in front of arch): Open-top 3D pop-out character
        fg_mask = build_open_top_portrait_mask((preview_size, preview_size), supersample=2)
        clipped = transformed.copy()
        clipped.putalpha(ImageChops.multiply(clipped.getchannel("A"), fg_mask))
        canvas.alpha_composite(clipped)
    else:
        # Standard closed-arch clip with frame drawn on top
        clipped = transformed.copy()
        clipped.putalpha(ImageChops.multiply(clipped.getchannel("A"), arch_mask))
        canvas.alpha_composite(clipped)
        draw = ImageDraw.Draw(canvas, "RGBA")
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
    pop_out_top: bool | None = None,
) -> bool:
    """Apply optional position/scale transform and arched/open-top clipping to a PNG file in place."""
    if not path.is_file():
        return False
    with Image.open(path) as loaded:
        use_pop_out = (
            has_transparent_portrait_backdrop(loaded)
            if pop_out_top is None
            else bool(pop_out_top)
        )
        clipped = apply_portrait_transform_and_clip(
            loaded,
            offset_x=offset_x,
            offset_y=offset_y,
            scale=scale,
            pop_out_top=use_pop_out,
        )
    clipped.save(path, format="PNG")
    return True


def clip_portrait_sheet_in_place(
    path: Path,
    *,
    cols: int,
    rows: int,
    frames: int,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    pop_out_top: bool | None = True,
) -> bool:
    """Apply optional user transform & clip to every cell of an animated portrait sprite sheet."""
    if not path.is_file() or cols <= 0 or rows <= 0 or frames <= 0:
        return False
    use_pop_out = True if pop_out_top is None else bool(pop_out_top)
    # Fast path: pre-clipped open-top sheet with identity transform needs no reprocessing
    if (
        use_pop_out
        and abs(offset_x) < 1e-4
        and abs(offset_y) < 1e-4
        and abs(scale - 1.0) < 1e-4
    ):
        return False
    with Image.open(path) as loaded:
        sheet = loaded.convert("RGBA")
        sw, sh = sheet.size
        cell_w = sw // cols
        cell_h = sh // rows
        if cell_w < 16 or cell_h < 16:
            return False
        mask = (
            build_open_top_portrait_mask((cell_w, cell_h), supersample=2)
            if use_pop_out
            else build_arched_portrait_mask((cell_w, cell_h), supersample=2)
        )
        out = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        total = min(frames, cols * rows)
        for i in range(total):
            c = i % cols
            r = i // cols
            box = (c * cell_w, r * cell_h, (c + 1) * cell_w, (r + 1) * cell_h)
            cell = sheet.crop(box)
            transformed = transform_image_on_canvas(
                cell,
                offset_x=offset_x,
                offset_y=offset_y,
                scale=scale,
                anchor=(0.5, 0.5),
            )
            transformed.putalpha(ImageChops.multiply(transformed.getchannel("A"), mask))
            out.paste(transformed, (c * cell_w, r * cell_h))
    out.save(path, format="PNG")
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
