#!/usr/bin/env python3
"""Built-in 1-click 3D open-top animated portrait & scenic backdrop generator from Spine 4.2."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from portrait_frame import build_open_top_portrait_mask
from spine_runtime import SpineSkeletonRuntime

_BG_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s\d])("
    r"bg|background|beijing|bj|sky|cloud|moon|sun|star|floor|ground|wall|"
    r"window|door|curtain|stage|room|scene|env|sea|ocean|water|wave|lake|"
    r"mountain|hill|tree|leaf|leaves|grass|bush|flower|petal|stone|rock|"
    r"pillar|arch|chair|sofa|bench|table|desk|bed|fence|rail|stair|frame|"
    r"border|vignette|shadow_bg|back_light|back_fx|back_effect|smoke_bg|"
    r"rain|snow|fog|mist|building|city|castle|ruin|bridge"
    r")(?:$|[_\-\s\d])",
    re.IGNORECASE,
)

_FG_PROTECT_RE = re.compile(
    r"(?:^|[_\-\s\d])("
    r"head|face|eye|brow|mouth|lip|nose|ear|horn|hair|bang|ahoge|neck|"
    r"body|chest|torso|waist|hip|hips|pelvis|spine|shoulder|arm|elbow|"
    r"forearm|hand|finger|wrist|leg|thigh|knee|calf|foot|feet|shoe|boot|"
    r"cloth|coat|jacket|shirt|dress|skirt|cape|cloak|scarf|ribbon|tie|"
    r"wing|tail|halo|hat|cap|helmet|crown|mask|glasses|weapon|sword|blade|"
    r"gun|rifle|staff|wand|shield|spear|bow|char|hero|yh|ren|body\d+"
    r")(?:$|[_\-\s\d])",
    re.IGNORECASE,
)

_HEAD_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s\d])(head|face|tou|lian|eye|neck|hair)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)


def classify_foreground_background_slots(
    runtime: SpineSkeletonRuntime,
) -> tuple[set[str], set[str]]:
    """Split Spine slots into (fg_slots, bg_slots) using bone hierarchy & naming heuristics."""
    bones = runtime.bones
    # Build full ancestor name chain for each bone
    bone_chains: list[list[str]] = []
    for idx, bone in enumerate(bones):
        chain: list[str] = []
        cur = idx
        seen: set[int] = set()
        while 0 <= cur < len(bones) and cur not in seen:
            seen.add(cur)
            chain.append(bones[cur].name)
            cur = bones[cur].parent
        bone_chains.append(chain)

    fg_slots: set[str] = set()
    bg_slots: set[str] = set()
    for sidx, slot in enumerate(runtime.slots_setup):
        sname = str(slot.get("name") or "")
        if not sname:
            continue
        bidx = runtime.slot_bone_idx[sidx]
        chain = bone_chains[bidx] if 0 <= bidx < len(bone_chains) else []
        tokens_to_check = [sname] + chain

        is_protected_fg = any(_FG_PROTECT_RE.search(tok) for tok in tokens_to_check)
        is_bg = (not is_protected_fg) and any(_BG_TOKEN_RE.search(tok) for tok in tokens_to_check)
        if is_bg:
            bg_slots.add(sname)
        else:
            fg_slots.add(sname)

    total = len(fg_slots) + len(bg_slots)
    # Sanity guard: if heuristic classified almost everything as BG, fall back to full skeleton
    if not bg_slots or total == 0 or len(fg_slots) < max(3, int(total * 0.25)):
        return set(fg_slots | bg_slots), set()
    return fg_slots, bg_slots


def _compute_portrait_camera(
    runtime: SpineSkeletonRuntime,
    animation: str,
    fg_slots: set[str],
    canvas_size: int,
) -> tuple[float, float, float]:
    """Compute (root_screen_x, root_screen_y, ppu) framing upper torso + head with 3D top pop-out."""
    frame = runtime.evaluate_frame(animation, 0.0, loop=True, allowed_slots=fg_slots)
    min_x, max_x = frame.min_x, frame.max_x
    min_y, max_y = frame.min_y, frame.max_y
    span_w = max(40.0, max_x - min_x)
    span_h = max(40.0, max_y - min_y)

    # Locate head bone world coordinates if available for centered bust-to-head framing
    head_xs: list[float] = []
    head_ys: list[float] = []
    for bone in runtime.bones:
        if _HEAD_TOKEN_RE.search(bone.name):
            if min_x - 50 <= bone.wx <= max_x + 50 and min_y - 50 <= bone.wy <= max_y + 50:
                head_xs.append(bone.wx)
                head_ys.append(bone.wy)

    body_cx = (min_x + max_x) * 0.5
    if head_xs and head_ys:
        head_x = sum(head_xs) / len(head_xs)
        head_y = max(head_ys)
        # Keep subject body centered while gently pulling toward head X
        focus_cx = body_cx * 0.35 + head_x * 0.65
        # Frame from slightly above top of character down through upper chest/midriff
        top_world_y = max(max_y, head_y + span_h * 0.14)
        crop_h = max(span_h * 0.42, (top_world_y - head_y) * 3.1, span_w * 0.45)
        crop_h = min(crop_h, span_h * 0.85)
    else:
        focus_cx = body_cx
        top_world_y = max_y
        crop_h = min(span_h * 0.52, max(span_h * 0.40, span_w * 0.55))

    # Map top_world_y near y = 4% of canvas (so hair/horns cleanly break above arch peak ~16.4%)
    # and bottom of crop near y = 94% (arch inner bottom).
    usable_h = canvas_size * 0.92
    ppu = usable_h / max(crop_h, 40.0)
    top_margin_px = canvas_size * 0.04
    root_screen_x = canvas_size * 0.5 - focus_cx * ppu
    root_screen_y = top_margin_px + top_world_y * ppu
    return root_screen_x, root_screen_y, ppu


def _extract_palette(image: Image.Image) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Extract (deep_bg_rgb, accent_rgb) from visible pixels of an RGBA image."""
    small = image.convert("RGBA").resize((48, 48), Image.Resampling.BILINEAR)
    px = list(small.get_flattened_data()) if hasattr(small, "get_flattened_data") else list(small.getdata())
    r_sum = g_sum = b_sum = w_sum = 0.0
    best_sat = -1.0
    accent = (92, 128, 188)
    for r, g, b, a in px:
        if a < 40:
            continue
        w = a / 255.0
        r_sum += r * w
        g_sum += g * w
        b_sum += b * w
        w_sum += w
        hi = max(r, g, b)
        lo = min(r, g, b)
        sat = (hi - lo) / 255.0 * (hi / 255.0)
        if sat > best_sat and hi > 55:
            best_sat = sat
            accent = (r, g, b)
    if w_sum <= 1e-3:
        return (20, 26, 38), (82, 118, 178)
    avg_r = int(r_sum / w_sum)
    avg_g = int(g_sum / w_sum)
    avg_b = int(b_sum / w_sum)
    deep = (
        max(12, min(72, int(avg_r * 0.34))),
        max(14, min(78, int(avg_g * 0.34))),
        max(20, min(92, int(avg_b * 0.38))),
    )
    return deep, accent


def _build_atmospheric_backdrop(
    size: int,
    deep_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
) -> Image.Image:
    """Create a crisp radial + vertical atmospheric backdrop matched to the character palette."""
    w = h = size
    # Render at 128x128 and upscale smoothly with Lanczos for fast zero-banding gradients
    g = 128
    img = Image.new("RGBA", (g, g))
    pix = img.load()
    dr, dg, db = deep_rgb
    ar, ag, ab = accent_rgb
    top_rgb = (
        min(255, int(dr * 0.75 + ar * 0.32)),
        min(255, int(dg * 0.75 + ag * 0.32)),
        min(255, int(db * 0.75 + ab * 0.32)),
    )
    bot_rgb = (
        max(8, int(dr * 0.55)),
        max(10, int(dg * 0.55)),
        max(14, int(db * 0.62)),
    )
    glow_cx = g * 0.5
    glow_cy = g * 0.36
    glow_rad = g * 0.65
    for y in range(g):
        vy = y / float(g - 1)
        base_r = top_rgb[0] * (1.0 - vy) + bot_rgb[0] * vy
        base_g = top_rgb[1] * (1.0 - vy) + bot_rgb[1] * vy
        base_b = top_rgb[2] * (1.0 - vy) + bot_rgb[2] * vy
        for x in range(g):
            dist = math.hypot(x - glow_cx, y - glow_cy) / glow_rad
            glow = max(0.0, 1.0 - dist * dist) ** 1.8 * 0.36
            edge_dist = math.hypot((x - g * 0.5) / (g * 0.55), (y - g * 0.5) / (g * 0.55))
            vig = max(0.58, 1.0 - max(0.0, edge_dist - 0.55) * 0.45)
            r = int(max(0, min(255, (base_r + ar * glow) * vig)))
            gr = int(max(0, min(255, (base_g + ag * glow) * vig)))
            b = int(max(0, min(255, (base_b + ab * glow) * vig)))
            pix[x, y] = (r, gr, b, 255)
    return img.resize((w, h), Image.Resampling.LANCZOS)


def _apply_open_top_mask(img: Image.Image, mask: Image.Image) -> Image.Image:
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    clipped_a = ImageChops.multiply(a, mask)
    return Image.merge("RGBA", (r, g, b, clipped_a))


def _choose_grid(
    duration: float,
    cell_size: int,
    target_fps: float,
    max_sheet_side: int,
) -> tuple[int, int, int, float]:
    """Return (cols, rows, frame_count, fps) fitting inside max_sheet_side."""
    dur = max(1.0, float(duration))
    max_cols = max(1, max_sheet_side // cell_size)
    max_rows = max(1, max_sheet_side // cell_size)
    max_frames = min(96, max_cols * max_rows)

    raw_frames = int(round(dur * target_fps))
    frames = max(16, min(max_frames, raw_frames))
    fps = frames / dur
    # Clamp fps into a smooth visible range
    if fps < 6.0:
        fps = 6.0
    elif fps > 24.0:
        fps = 24.0

    # Pick near-square grid
    cols = min(max_cols, max(1, math.ceil(math.sqrt(frames))))
    rows = math.ceil(frames / cols)
    while rows > max_rows and cols < max_cols:
        cols += 1
        rows = math.ceil(frames / cols)
    frames = min(frames, cols * rows)
    return cols, rows, frames, round(fps, 3)


def generate_3d_portrait_assets(
    json_path: Path,
    atlas_path: Path,
    texture_path: Path | None,
    *,
    out_portrait_path: Path,
    out_background_path: Path,
    out_anim_sheet_path: Path,
    animation: str | None = None,
    cell_size: int = 256,
    target_fps: float = 12.0,
    max_sheet_side: int = 4096,
    progress_callback: Callable[[str], None] | None = None,
) -> dict:
    """Generate 1024x1024 3D portrait, 1024x1024 scenic backdrop, and 256px animated sheet."""

    def _emit(msg: str) -> None:
        if progress_callback is not None:
            try:
                progress_callback(msg)
            except Exception:
                pass

    _emit("正在解析 Spine 骨骼与图层…")
    runtime = SpineSkeletonRuntime(json_path, atlas_path, fallback_texture=texture_path)
    anims = list(runtime.animation_names)
    if not anims:
        raise ValueError("Spine 模型不含可用动画。")

    chosen_anim = ""
    if animation and animation in anims:
        chosen_anim = animation
    else:
        by_lower = {a.casefold(): a for a in anims}
        chosen_anim = by_lower.get("idle") or by_lower.get("relax") or anims[0]

    duration = runtime.animation_duration(chosen_anim)
    if duration <= 0.1:
        duration = 2.5

    fg_slots, bg_slots = classify_foreground_background_slots(runtime)
    rx_1024, ry_1024, ppu_1024 = _compute_portrait_camera(runtime, chosen_anim, fg_slots, 1024)

    gl_renderer = None
    try:
        from spine_gl_renderer import SpineGLRenderer

        gl_renderer = SpineGLRenderer(runtime, background_image=None)
    except Exception:
        gl_renderer = None

    from spine_static_preview import _unpremultiply_rgba, render_pose_pil

    pil_fallback_pages: list[Image.Image] | None = None

    def _render_frame_at(
        t: float,
        size: int,
        allowed: set[str] | None,
    ) -> Image.Image:
        nonlocal pil_fallback_pages
        scale_ratio = size / 1024.0
        rx = rx_1024 * scale_ratio
        ry = ry_1024 * scale_ratio
        ppu = ppu_1024 * scale_ratio
        if gl_renderer is not None:
            evaluated = runtime.evaluate_frame(chosen_anim, t, loop=True, allowed_slots=allowed)
            raw_img = gl_renderer.render_viewport(
                evaluated,
                size,
                size,
                root_screen_x=rx,
                root_screen_y=ry,
                pixels_per_spine_unit=ppu,
                clear_rgba=(0.0, 0.0, 0.0, 0.0),
            )
            # Transparent FBO blending (clear=(0,0,0,0), dst=(1-a)) always yields
            # premultiplied RGB; convert back to straight alpha for PIL & Unity Sprites/Default.
            return _unpremultiply_rgba(raw_img)
        # Software PIL fallback (works even headless / without GPU)
        if pil_fallback_pages is None:
            pil_fallback_pages = []
            for page in runtime.pages:
                with Image.open(page.path) as loaded:
                    pim = loaded.convert("RGBA")
                if page.pma:
                    pim = _unpremultiply_rgba(pim)
                pil_fallback_pages.append(pim)

        pose = render_pose_pil(
            runtime,
            animation=chosen_anim,
            time=t,
            pixels_per_spine_unit=max(0.25, ppu),
            allowed_slots=allowed,
            preloaded_pages_pil=pil_fallback_pages,
        )
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ratio = ppu / max(pose.pixels_per_spine_unit, 1e-6)
        pw = max(1, round(pose.image.width * ratio))
        ph = max(1, round(pose.image.height * ratio))
        scaled = pose.image.resize((pw, ph), Image.Resampling.LANCZOS)
        ix = round(rx + pose.min_x * ppu)
        iy = round(ry - pose.max_y * ppu)
        canvas.alpha_composite(scaled, (ix, iy))
        return canvas

    try:
        _emit("正在渲染 1024×1024 3D 破框静态头像…")
        mask_1024 = build_open_top_portrait_mask((1024, 1024))
        hero_1024 = _render_frame_at(0.0, 1024, fg_slots)
        portrait_1024 = _apply_open_top_mask(hero_1024, mask_1024)

        _emit("正在生成头像场景背景…")
        if bg_slots:
            bg_render = _render_frame_at(0.0, 1024, bg_slots)
            deep_rgb, accent_rgb = _extract_palette(bg_render)
            backdrop = _build_atmospheric_backdrop(1024, deep_rgb, accent_rgb)
            bg_soft = bg_render.filter(ImageFilter.GaussianBlur(radius=2.0))
            backdrop.alpha_composite(bg_soft)
            bg_final = backdrop.convert("RGB")
        else:
            deep_rgb, accent_rgb = _extract_palette(hero_1024)
            bg_final = _build_atmospheric_backdrop(1024, deep_rgb, accent_rgb).convert("RGB")

        cols, rows, frame_count, fps = _choose_grid(
            duration, cell_size, target_fps, max_sheet_side
        )
        sheet = Image.new("RGBA", (cols * cell_size, rows * cell_size), (0, 0, 0, 0))
        mask_cell = build_open_top_portrait_mask((cell_size, cell_size))

        for i in range(frame_count):
            if i == 0 or (i + 1) % 8 == 0 or i + 1 == frame_count:
                _emit(f"正在渲染动态头像帧 ({i + 1}/{frame_count})…")
            t = (i / float(frame_count)) * duration
            cell_raw = _render_frame_at(t, cell_size, fg_slots)
            cell_img = _apply_open_top_mask(cell_raw, mask_cell)
            col = i % cols
            row = i // cols
            sheet.paste(cell_img, (col * cell_size, row * cell_size))

        _emit("正在保存 3D 动态头像资源…")
        out_portrait_path.parent.mkdir(parents=True, exist_ok=True)
        out_background_path.parent.mkdir(parents=True, exist_ok=True)
        out_anim_sheet_path.parent.mkdir(parents=True, exist_ok=True)

        portrait_1024.save(out_portrait_path, format="PNG")
        bg_final.save(out_background_path, format="PNG")
        sheet.save(out_anim_sheet_path, format="PNG", optimize=True)
    finally:
        if gl_renderer is not None:
            try:
                gl_renderer.close()
            except Exception:
                pass

    return {
        "file": "assets/portrait_gameplay_anim.png",
        "cols": cols,
        "rows": rows,
        "frames": frame_count,
        "fps": fps,
        "cell_size": cell_size,
        "animation": chosen_anim,
        "duration": round(duration, 3),
        "has_scenic_bg": bool(bg_slots),
    }
