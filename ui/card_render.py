#!/usr/bin/env python3
"""Supersampled PIL renderers with complete antialiased rounded borders and hover-lift states."""

from __future__ import annotations

import math
import re
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageEnhance

from ui.theme import (
    ACCENT_BLUE,
    BG_CARD,
    BG_DROP,
    BG_DROP_ACTIVE,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    pil_font,
)

SKIN_TILE_W = 136
SKIN_TILE_H = 146
SKIN_TILE_RADIUS = 13
TILE_CANVAS_PAD = 4  # Breathing room around tile for crisp border + smooth hover lift
HERO_SLOT_THUMB_SIZE = 38
DRAG_GHOST_W = 116
DRAG_GHOST_H = 124

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PAREN_TAIL_RE = re.compile(r"[（(]([^()（）]+)[）)]\s*$")


def hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 6:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)
    return (30, 41, 59, alpha)


def lerp_hex(color_a: str, color_b: str, t: float) -> str:
    """Linearly interpolate between two #RRGGBB hex colors."""
    t = max(0.0, min(1.0, float(t)))
    ra, ga, ba, _ = hex_to_rgba(color_a)
    rb, gb, bb, _ = hex_to_rgba(color_b)
    r = round(ra + (rb - ra) * t)
    g = round(ga + (gb - ga) * t)
    b = round(ba + (bb - ba) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def skin_card_title(name: str) -> str:
    """Prefer concise Chinese subtitle when a pack name uses 'English（中文）' format."""
    raw = str(name or "").strip()
    if not raw:
        return "未命名皮肤"
    match = _PAREN_TAIL_RE.search(raw)
    if match:
        inner = match.group(1).strip()
        if inner and _CJK_RE.search(inner):
            return inner
    return raw


def short_hero_label(display_name: str) -> str:
    """Format hero display name concisely for the 1/4 left roster panel."""
    raw = str(display_name or "").strip()
    if not raw:
        return ""
    if raw.startswith("The Dragons"):
        return "双龙 · The Dragons"
    if "-" in raw:
        eng, cn = raw.split("-", 1)
        eng = eng.strip()
        cn_clean = re.sub(r"[（(][^()（）]*[）)]", "", cn).strip()
        if eng and cn_clean:
            return f"{eng} · {cn_clean}"
    return raw


def _crop_head_closeup(src: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Crop an illustration with head-focused framing (upper-center bias for bust portraits)."""
    rgba = src.convert("RGBA")
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return Image.new("RGBA", (target_w, target_h), (24, 31, 44, 255))

    src_ratio = w / h
    dst_ratio = target_w / max(target_h, 1)

    if 0.78 <= src_ratio <= 1.28:
        zoom = 1.26
        base_scale = max(target_w / w, target_h / h)
        crop_w = min(float(w), target_w / (base_scale * zoom))
        crop_h = min(float(h), target_h / (base_scale * zoom))
        cx = w * 0.50
        cy = h * 0.465
        left = max(0.0, min(w - crop_w, cx - crop_w * 0.5))
        top = max(0.0, min(h - crop_h, cy - crop_h * 0.5))
    elif src_ratio < 0.78:
        crop_w = float(w) * 0.82
        crop_h = crop_w / dst_ratio
        if crop_h > h:
            crop_h = float(h)
            crop_w = min(float(w), crop_h * dst_ratio)
        left = (w - crop_w) * 0.5
        top = max(0.0, min(h - crop_h, h * 0.04))
    else:
        crop_h = float(h) * 0.88
        crop_w = crop_h * dst_ratio
        if crop_w > w:
            crop_w = float(w)
            crop_h = min(float(h), crop_w / dst_ratio)
        left = (w - crop_w) * 0.5
        top = max(0.0, min(h - crop_h, h * 0.44 - crop_h * 0.5))

    box = (
        int(round(left)),
        int(round(top)),
        max(int(round(left)) + 1, int(round(left + crop_w))),
        max(int(round(top)) + 1, int(round(top + crop_h))),
    )
    cropped = rgba.crop(box)
    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return max(0, bbox[2] - bbox[0]), max(0, bbox[3] - bbox[1])


def _wrap_two_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    max_width: int,
) -> list[str]:
    """Wrap text into at most 2 crisp lines with ellipsis if it overflows."""
    s = str(text or "").strip()
    if not s:
        return [""]
    w, _ = _measure_text(draw, s, font)
    if w <= max_width:
        return [s]

    line1_end = 0
    for idx in range(1, len(s) + 1):
        cw, _ = _measure_text(draw, s[:idx], font)
        if cw <= max_width:
            line1_end = idx
        else:
            break
    line1_end = max(1, line1_end)

    split_at = line1_end
    for sep in (" - ", " ", "·", "-"):
        pos = s.rfind(sep, max(1, line1_end - 6), line1_end + 1)
        if pos > 0:
            split_at = pos + (len(sep) if sep == "-" else 0)
            break

    line1 = s[:split_at].strip()
    rem = s[split_at:].lstrip(" -·")
    if not rem:
        return [line1]

    rw, _ = _measure_text(draw, rem, font)
    if rw <= max_width:
        return [line1, rem]

    ell = "…"
    cut = len(rem)
    while cut > 1:
        tw, _ = _measure_text(draw, rem[:cut].rstrip() + ell, font)
        if tw <= max_width:
            break
        cut -= 1
    line2 = rem[:cut].rstrip() + ell
    return [line1, line2]


def _apply_rounded_mask(img: Image.Image, radius: int) -> Image.Image:
    w, h = img.size
    mask = Image.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def render_skin_tile_core_pil(
    path: Path | None,
    display_title: str,
    *,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    status_badge: tuple[str, str, str] | None = None,
    scale_factor: int = 2,
) -> Image.Image:
    """Render the inner rounded artwork + title bar + status pill (2x supersampled)."""
    W = width * scale_factor
    H = height * scale_factor
    R = radius * scale_factor

    canvas = Image.new("RGBA", (W, H), (24, 31, 44, 255))
    loaded_ok = False
    if path is not None and path.is_file():
        try:
            with Image.open(path) as loaded:
                art = _crop_head_closeup(loaded, W, H)
                canvas.alpha_composite(art)
                loaded_ok = True
        except Exception:
            loaded_ok = False

    if not loaded_ok:
        draw_bg = ImageDraw.Draw(canvas)
        draw_bg.rectangle([0, 0, W, H], fill=(28, 37, 52, 255))
        letter = (display_title[:1] or "S").upper()
        f_mono = pil_font(44 * scale_factor // 2)
        lw, lh = _measure_text(draw_bg, letter, f_mono)
        draw_bg.text(
            ((W - lw) // 2, int(H * 0.28) - lh // 2),
            letter,
            font=f_mono,
            fill=(147, 197, 253, 255),
        )

    # Bottom translucent gradient overlay for crisp legibility
    grad_top = int(H * 0.50)
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    span = max(1, H - grad_top)
    for y in range(grad_top, H):
        t = (y - grad_top) / span
        alpha = int(round(235 * (t ** 1.45)))
        gdraw.line([(0, y), (W, y)], fill=(10, 14, 22, alpha))
    canvas.alpha_composite(grad)

    draw = ImageDraw.Draw(canvas)

    # Title text at bottom
    pad_x = 10 * scale_factor
    pad_bottom = 9 * scale_factor
    font_title = pil_font(12 * scale_factor)
    lines = _wrap_two_lines(draw, display_title, font_title, W - pad_x * 2)
    line_heights = [_measure_text(draw, ln, font_title)[1] for ln in lines]
    line_gap = 3 * scale_factor
    total_h = sum(line_heights) + line_gap * (len(lines) - 1)
    y_cursor = H - pad_bottom - total_h - (2 * scale_factor)
    for ln, lh in zip(lines, line_heights):
        draw.text((pad_x, y_cursor + scale_factor), ln, font=font_title, fill=(0, 0, 0, 190))
        draw.text((pad_x, y_cursor), ln, font=font_title, fill=(244, 246, 250, 255))
        y_cursor += lh + line_gap

    # Optional top-right status badge ("已安装" / "需重装")
    if status_badge is not None:
        b_text, b_bg, b_fg = status_badge
        font_badge = pil_font(10 * scale_factor)
        bw, bh = _measure_text(draw, b_text, font_badge)
        bp_x = 7 * scale_factor
        bp_y = 3 * scale_factor
        pill_w = bw + bp_x * 2
        pill_h = bh + bp_y * 2 + scale_factor
        margin = 8 * scale_factor
        x1 = W - margin - pill_w
        y1 = margin
        x2 = W - margin
        y2 = y1 + pill_h
        pill_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        pdraw = ImageDraw.Draw(pill_layer)
        pdraw.rounded_rectangle(
            [x1, y1, x2, y2],
            radius=pill_h // 2,
            fill=hex_to_rgba(b_bg, 232),
            outline=hex_to_rgba(b_fg, 120),
            width=max(1, scale_factor),
        )
        pdraw.text(
            (x1 + bp_x, y1 + bp_y - scale_factor // 2),
            b_text,
            font=font_badge,
            fill=hex_to_rgba(b_fg, 255),
        )
        canvas.alpha_composite(pill_layer)

    return _apply_rounded_mask(canvas, R)


def compose_framed_skin_tile(
    core_2x: Image.Image,
    *,
    hover_progress: float = 0.0,
    border_hex: str | None = None,
    matte_hex: str = BG_CARD,
    phys_scale: float = 1.0,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    pad: int = TILE_CANVAS_PAD,
    selection_mode: bool = False,
    selected: bool = False,
) -> Image.Image:
    """Compose a complete, never-clipped rounded tile with crisp border & hover lift at exact physical px."""
    t = max(0.0, min(1.0, float(hover_progress)))
    sf = 2
    cw = (width + pad * 2) * sf
    ch = (height + pad * 2) * sf
    canvas = Image.new("RGBA", (cw, ch), hex_to_rgba(matte_hex, 255))

    # Subtle upward lift on hover (0..3 logical px) inside the padding area -> zero layout shift!
    lift_2x = int(round(3.0 * sf * t))
    ox = pad * sf
    oy = pad * sf - lift_2x
    card_w = width * sf
    card_h = height * sf
    r_2x = radius * sf

    # Soft drop shadow underneath when lifted
    if t > 0.05:
        shadow_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_layer)
        sh_alpha = int(round(95 * t))
        sdraw.rounded_rectangle(
            [ox + 2, oy + 4 + lift_2x, ox + card_w - 2, oy + card_h + 4 + lift_2x],
            radius=r_2x,
            fill=(0, 0, 0, sh_alpha),
        )
        canvas.alpha_composite(shadow_layer)

    # Slight crisp brightness pop on hover
    art = core_2x
    if t > 0.05:
        art = ImageEnhance.Brightness(core_2x).enhance(1.0 + 0.06 * t)

    canvas.alpha_composite(art, (ox, oy))

    # Crisp complete rounded border drawn ON TOP of the rounded card (all 4 sides + corners 100% intact)
    if selected:
        b_col_hex = "#EF4444"
        b_width = int(round(2.8 * sf))
    else:
        b_col_hex = border_hex or lerp_hex("#313D52", "#60A5FA", t)
        b_width = int(round((1.6 + 0.8 * t) * sf))
    border_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border_layer)
    if selected:
        # Subtle red-tinted highlight veil so selected cards stand out unmistakably
        veil = Image.new("RGBA", (card_w, card_h), (239, 68, 68, 42))
        veil_rounded = _apply_rounded_mask(veil, r_2x)
        canvas.alpha_composite(veil_rounded, (ox, oy))
    bdraw.rounded_rectangle(
        [ox, oy, ox + card_w - 1, oy + card_h - 1],
        radius=r_2x,
        outline=hex_to_rgba(b_col_hex, 255),
        width=b_width,
    )
    # Subtle outer halo ring on hover or selection
    if selected:
        bdraw.rounded_rectangle(
            [ox - sf, oy - sf, ox + card_w - 1 + sf, oy + card_h - 1 + sf],
            radius=r_2x + sf,
            outline=(239, 68, 68, 125),
            width=sf,
        )
    elif t > 0.15:
        halo_alpha = int(round(85 * t))
        bdraw.rounded_rectangle(
            [ox - sf, oy - sf, ox + card_w - 1 + sf, oy + card_h - 1 + sf],
            radius=r_2x + sf,
            outline=hex_to_rgba(BORDER_ACCENT, halo_alpha),
            width=sf,
        )

    # Top-left selection checkbox overlay in multi-select mode
    if selection_mode:
        cb_size = 20 * sf
        cb_x = ox + 7 * sf
        cb_y = oy + 7 * sf
        if selected:
            bdraw.ellipse(
                [cb_x, cb_y, cb_x + cb_size, cb_y + cb_size],
                fill=(239, 68, 68, 245),
                outline=(255, 255, 255, 240),
                width=int(round(1.6 * sf)),
            )
            # Crisp white checkmark
            bdraw.line(
                [
                    (cb_x + int(cb_size * 0.26), cb_y + int(cb_size * 0.52)),
                    (cb_x + int(cb_size * 0.44), cb_y + int(cb_size * 0.70)),
                    (cb_x + int(cb_size * 0.75), cb_y + int(cb_size * 0.32)),
                ],
                fill=(255, 255, 255, 255),
                width=int(round(2.2 * sf)),
                joint="curve",
            )
        else:
            bdraw.ellipse(
                [cb_x, cb_y, cb_x + cb_size, cb_y + cb_size],
                fill=(15, 23, 42, 185),
                outline=(203, 213, 225, 220),
                width=int(round(1.6 * sf)),
            )
    canvas.alpha_composite(border_layer)

    out_w = max(1, round((width + pad * 2) * phys_scale))
    out_h = max(1, round((height + pad * 2) * phys_scale))
    return canvas.resize((out_w, out_h), Image.Resampling.LANCZOS)


def render_skin_tile_pil(
    path: Path | None,
    display_title: str,
    *,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    status_badge: tuple[str, str, str] | None = None,
    scale_factor: int = 2,
) -> Image.Image:
    """Render a standalone rounded skin tile with crisp border (used by previews/ghosts)."""
    core = render_skin_tile_core_pil(
        path,
        display_title,
        width=width,
        height=height,
        radius=radius,
        status_badge=status_badge,
        scale_factor=scale_factor,
    )
    draw = ImageDraw.Draw(core)
    draw.rounded_rectangle(
        [0, 0, core.width - 1, core.height - 1],
        radius=radius * scale_factor,
        outline=hex_to_rgba("#313D52", 255),
        width=max(2, int(round(1.5 * scale_factor))),
    )
    return core


def render_skin_tile(
    path: Path | None,
    display_title: str,
    *,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    status_badge: tuple[str, str, str] | None = None,
) -> ctk.CTkImage:
    pil_img = render_skin_tile_pil(
        path,
        display_title,
        width=width,
        height=height,
        radius=radius,
        status_badge=status_badge,
        scale_factor=2,
    )
    return ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(width, height))


def render_slot_thumb(
    path: Path | None,
    fallback_text: str,
    *,
    size: int = HERO_SLOT_THUMB_SIZE,
    radius: int = 8,
) -> ctk.CTkImage:
    """Render a crisp 2x supersampled head-closeup square thumbnail for hero slots."""
    S = size * 2
    R = radius * 2
    canvas = Image.new("RGBA", (S, S), (28, 35, 48, 255))
    loaded_ok = False
    if path is not None and path.is_file():
        try:
            with Image.open(path) as loaded:
                art = _crop_head_closeup(loaded, S, S)
                canvas.alpha_composite(art)
                loaded_ok = True
        except Exception:
            loaded_ok = False
    if not loaded_ok:
        draw = ImageDraw.Draw(canvas)
        letter = (fallback_text[:1] or "S").upper()
        f = pil_font(20 * 2)
        lw, lh = _measure_text(draw, letter, f)
        draw.text(((S - lw) // 2, (S - lh) // 2 - 2), letter, font=f, fill=(147, 197, 253, 255))

    rounded = _apply_rounded_mask(canvas, R)
    draw = ImageDraw.Draw(rounded)
    draw.rounded_rectangle(
        [0, 0, S - 1, S - 1],
        radius=R,
        outline=(255, 255, 255, 36),
        width=2,
    )
    return ctk.CTkImage(light_image=rounded, dark_image=rounded, size=(size, size))


def _draw_dashed_rounded_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    radius: int,
    color: tuple[int, int, int, int],
    width: int = 2,
    dash: int = 10,
    gap: int = 8,
) -> None:
    """Draw a clean dashed border along the straight edges and rounded corners."""
    x1, y1, x2, y2 = box
    r = min(radius, (x2 - x1) // 2, (y2 - y1) // 2)

    def _dashed_line(ax: int, ay: int, bx: int, by: int) -> None:
        dist = math.hypot(bx - ax, by - ay)
        if dist <= 0:
            return
        step = dash + gap
        pos = 0.0
        while pos < dist:
            seg_end = min(dist, pos + dash)
            t0 = pos / dist
            t1 = seg_end / dist
            draw.line(
                [
                    (ax + (bx - ax) * t0, ay + (by - ay) * t0),
                    (ax + (bx - ax) * t1, ay + (by - ay) * t1),
                ],
                fill=color,
                width=width,
            )
            pos += step

    _dashed_line(x1 + r, y1, x2 - r, y1)
    _dashed_line(x2, y1 + r, x2, y2 - r)
    _dashed_line(x2 - r, y2, x1 + r, y2)
    _dashed_line(x1, y2 - r, x1, y1 + r)
    draw.arc([x1, y1, x1 + 2 * r, y1 + 2 * r], 180, 270, fill=color, width=width)
    draw.arc([x2 - 2 * r, y1, x2, y1 + 2 * r], 270, 360, fill=color, width=width)
    draw.arc([x2 - 2 * r, y2 - 2 * r, x2, y2], 0, 90, fill=color, width=width)
    draw.arc([x1, y2 - 2 * r, x1 + 2 * r, y2], 90, 180, fill=color, width=width)


def render_import_tile_pil(
    *,
    hover_progress: float = 0.0,
    matte_hex: str = BG_CARD,
    phys_scale: float = 1.0,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    pad: int = TILE_CANVAS_PAD,
) -> Image.Image:
    """Render the '+ 导入皮肤包' rounded tile with complete dashed border & smooth hover lift."""
    t = max(0.0, min(1.0, float(hover_progress)))
    sf = 2
    cw = (width + pad * 2) * sf
    ch = (height + pad * 2) * sf
    canvas = Image.new("RGBA", (cw, ch), hex_to_rgba(matte_hex, 255))

    lift_2x = int(round(3.0 * sf * t))
    ox = pad * sf
    oy = pad * sf - lift_2x
    W, H, R = width * sf, height * sf, radius * sf

    card = Image.new("RGBA", (W, H), hex_to_rgba(lerp_hex(BG_DROP, BG_DROP_ACTIVE, t), 255))
    draw = ImageDraw.Draw(card)

    inset = 4 * sf
    border_col = hex_to_rgba(lerp_hex("#3E4C66", "#60A5FA", t), 245)
    _draw_dashed_rounded_rect(
        draw,
        (inset, inset, W - inset - 1, H - inset - 1),
        radius=max(8, R - inset // 2),
        color=border_col,
        width=int(round((1.6 + 0.5 * t) * sf)),
        dash=10 * sf // 2 + 2,
        gap=7 * sf // 2 + 2,
    )

    cx, cy = W // 2, int(H * 0.40)
    cr = 21 * sf
    circle_fill = hex_to_rgba(lerp_hex("#1E293B", ACCENT_BLUE, t), 255)
    circle_outline = hex_to_rgba(lerp_hex(BORDER_SUBTLE, "#93C5FD", t), 220)
    draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=circle_fill, outline=circle_outline, width=2)

    arm = 9 * sf
    plus_col = hex_to_rgba(lerp_hex("#93C5FD", "#FFFFFF", t), 255)
    draw.line([(cx - arm, cy), (cx + arm, cy)], fill=plus_col, width=3 * sf // 2 + 1)
    draw.line([(cx, cy - arm), (cx, cy + arm)], fill=plus_col, width=3 * sf // 2 + 1)

    f_main = pil_font(12 * sf)
    f_sub = pil_font(10 * sf)
    main_txt = "导入皮肤包"
    sub_txt = "点击或拖入 .zip"
    mw, mh = _measure_text(draw, main_txt, f_main)
    sw, _ = _measure_text(draw, sub_txt, f_sub)
    draw.text(
        ((W - mw) // 2, cy + cr + 13 * sf),
        main_txt,
        font=f_main,
        fill=hex_to_rgba(lerp_hex(TEXT_SECONDARY, TEXT_PRIMARY, t), 255),
    )
    draw.text(
        ((W - sw) // 2, cy + cr + 13 * sf + mh + 5 * sf),
        sub_txt,
        font=f_sub,
        fill=hex_to_rgba(lerp_hex(TEXT_MUTED, TEXT_SECONDARY, t), 255),
    )

    rounded_card = _apply_rounded_mask(card, R)
    canvas.alpha_composite(rounded_card, (ox, oy))

    out_w = max(1, round((width + pad * 2) * phys_scale))
    out_h = max(1, round((height + pad * 2) * phys_scale))
    return canvas.resize((out_w, out_h), Image.Resampling.LANCZOS)


def render_import_tile(
    *,
    width: int = SKIN_TILE_W,
    height: int = SKIN_TILE_H,
    radius: int = SKIN_TILE_RADIUS,
    hovered: bool = False,
) -> ctk.CTkImage:
    pil_img = render_import_tile_pil(
        hover_progress=1.0 if hovered else 0.0,
        phys_scale=2.0,
        width=width,
        height=height,
        radius=radius,
    )
    return ctk.CTkImage(
        light_image=pil_img,
        dark_image=pil_img,
        size=(width + TILE_CANVAS_PAD * 2, height + TILE_CANVAS_PAD * 2),
    )


def render_drag_ghost_pil(
    path: Path | None,
    display_title: str,
    *,
    width: int = DRAG_GHOST_W,
    height: int = DRAG_GHOST_H,
) -> Image.Image:
    """Render a 1x crisp rounded floating preview card for drag-and-drop."""
    img_2x = render_skin_tile_core_pil(
        path,
        display_title,
        width=width,
        height=height,
        radius=12,
        status_badge=None,
        scale_factor=2,
    )
    draw = ImageDraw.Draw(img_2x)
    draw.rounded_rectangle(
        [1, 1, img_2x.width - 2, img_2x.height - 2],
        radius=23,
        outline=hex_to_rgba("#60A5FA", 255),
        width=4,
    )
    return img_2x.resize((width, height), Image.Resampling.LANCZOS)


def render_hero_badge_avatar(
    path: Path,
    *,
    size: int = 24,
    ring_color: tuple[int, int, int, int] = (56, 76, 110, 255),
    bg_color: tuple[int, int, int, int] = (22, 31, 48, 255),
) -> ctk.CTkImage:
    """Render a crisp 2x HiDPI circular hero badge avatar with subtle dark-slate ring."""
    ss = 4
    s = size * ss
    with Image.open(path) as raw:
        im = raw.convert("RGBA")
        w, h = im.size
        if w != h:
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            im = im.crop((left, top, left + side, top + side))
        im = im.resize((s, s), Image.Resampling.LANCZOS)
    disc = Image.new("RGBA", (s, s), bg_color)
    disc.alpha_composite(im)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, s - 1, s - 1), fill=255)
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    out.paste(disc, (0, 0), mask)
    rw = max(2, int(round(1.5 * ss)))
    ImageDraw.Draw(out).ellipse(
        (rw // 2, rw // 2, s - 1 - rw // 2, s - 1 - rw // 2),
        outline=ring_color,
        width=rw,
    )
    img_2x = out.resize((size * 2, size * 2), Image.Resampling.LANCZOS)
    return ctk.CTkImage(light_image=img_2x, dark_image=img_2x, size=(size, size))


def render_hero_slot_watermark(
    path: Path,
    *,
    width: int = 92,
    height: int = 64,
    bg_hex: str = "#0F141D",
    border_hex: str = "#3B4C66",
    outer_bg_hex: str = "#131822",
    border_width: int = 2,
    corner_radius: int = 9,
    max_alpha: float = 0.42,
) -> ctk.CTkImage:
    """Render a border-flush, full-height hero avatar watermark seamlessly matching CTkFrame's right cap."""
    from PIL import ImageChops

    # Render at 4x supersampling then downsample to 2x for razor-sharp rounded border & portrait edges.
    # CustomTkinter draws border_width=2 slightly thinner (~1.75 logical px at 125% DPI due to round(2.5)=2);
    # matching that exact visual stroke eliminates any 1px step where the right cap joins slot_frame.
    ss = 4
    cw, ch = width * ss, height * ss
    bw = max(ss, int(round((border_width - 0.25) * ss)))
    r_out = corner_radius * ss
    r_in = max(1, r_out - bw)
    inner_h = max(1, ch - bw * 2)

    # 1. Outer card matte (matches BG_DROP behind slot_frame so outer corners never notch!)
    canvas = Image.new("RGBA", (cw, ch), hex_to_rgba(outer_bg_hex, 255))
    draw = ImageDraw.Draw(canvas)

    # 2. Outer border cap (left side extends past x=0 so only right corners are rounded)
    draw.rounded_rectangle(
        (-r_out * 2, 0, cw - 1, ch - 1),
        radius=r_out,
        fill=hex_to_rgba(border_hex, 255),
    )

    # 3. Inner slot background cap inset by exact border_width on top, right, and bottom
    inner_right = cw - 1 - bw
    inner_bottom = ch - 1 - bw
    draw.rounded_rectangle(
        (-r_in * 2, bw, inner_right, inner_bottom),
        radius=r_in,
        fill=hex_to_rgba(bg_hex, 255),
    )

    # 4. Full 1:1 character portrait flush against top/bottom/right inner edges (zero vertical crop)
    sq = inner_h
    with Image.open(path) as raw:
        src_rgba = raw.convert("RGBA")
        sw, sh = src_rgba.size
        if sw != sh:
            side = min(sw, sh)
            left = (sw - side) // 2
            top = (sh - side) // 2
            src_rgba = src_rgba.crop((left, top, left + side, top + side))
        avatar = src_rgba.resize((sq, sq), Image.Resampling.LANCZOS)

    layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ox = (cw - bw) - sq
    layer.paste(avatar, (ox, bw))

    # Smooth horizontal fade from left edge of portrait (0%) into full subtle watermark (max_alpha)
    grad = Image.new("L", (cw, ch), 0)
    gp = grad.load()
    fade_start = max(0, ox)
    fade_end = min(cw - bw, ox + int(sq * 0.46))
    span = max(1, fade_end - fade_start)
    for x in range(fade_start, cw - bw + 1):
        t = min(1.0, (x - fade_start) / span)
        t = t * t * (3.0 - 2.0 * t)
        a = int(round(255 * max_alpha * t))
        for y in range(bw, ch - bw):
            gp[x, y] = a

    # Clip strictly to the inner rounded-right slot shape AND preserve portrait's own alpha
    # (essential for transparent-background native skin cutouts!)
    inner_mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(inner_mask).rounded_rectangle(
        (-r_in * 2, bw, inner_right, inner_bottom),
        radius=r_in,
        fill=255,
    )
    combined_mask = ImageChops.multiply(layer.getchannel("A"), ImageChops.multiply(grad, inner_mask))
    layer.putalpha(combined_mask)
    canvas.alpha_composite(layer)

    # Re-stroke exact crisp right-side border arc on top for subpixel anti-aliased perfection
    border_ring = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(border_ring).rounded_rectangle(
        (-r_out * 2, 0, cw - 1, ch - 1),
        radius=r_out,
        fill=255,
    )
    ImageDraw.Draw(border_ring).rounded_rectangle(
        (-r_in * 2, bw, inner_right, inner_bottom),
        radius=r_in,
        fill=0,
    )
    border_layer = Image.new("RGBA", (cw, ch), hex_to_rgba(border_hex, 255))
    canvas.paste(border_layer, (0, 0), border_ring)

    img_2x = canvas.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
    return ctk.CTkImage(light_image=img_2x, dark_image=img_2x, size=(width, height))
