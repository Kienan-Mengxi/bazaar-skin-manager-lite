#!/usr/bin/env python3
"""Built-in 1-click 3D open-top animated portrait & scenic backdrop generator from Spine 4.2."""

from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from portrait_frame import (
    INNER_BOTTOM,
    INNER_LEFT,
    INNER_RIGHT,
    build_open_top_portrait_mask,
    has_transparent_portrait_backdrop,
)
from spine_runtime import SpineSkeletonRuntime

_EXPLICIT_BG_PREFIX_RE = re.compile(
    r"^(?:bg|background|beijing|bj)(?:[_\-\s\d]|$)",
    re.IGNORECASE,
)

# Unambiguous companion creature / mech / drone / crowd / oversized back-cloak subtrees
# that should default to hidden in close-up hero portraits (still toggleable in Coord Studio).
_EXPLICIT_COMPANION_BG_RE = re.compile(
    r"^(?:"
    r"fish_all|bush_all|lion_all|d_all|monster_body(?:[_\-\s\d]|$)|monster_suitacse|"
    r"bird(?:[_\-\s\d]|$)|jijia|mecha(?:[_\-\s\d]|$)|soldier[a-z\d]*|knight\d+|"
    r"leopard(?:[_\-\s\d]|$)|soul(?:[_\-\s\d]|$)|long(?:[_\-\s\d]|$)|"
    r"walkingstick_ball|yh_back_cloak|t_cape(?:[_\-\s\d]|$)|yhdt(?:[_\-\s\d]|$)"
    r")",
    re.IGNORECASE,
)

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

_CORE_HEAD_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s\d])(head|face|tou|lian|eye|neck)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)

_HAIR_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s\d])(hair)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)

_PET_COMPANION_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s\d])("
    r"dragon|lion|pet|bird|pigeon|fish|cat|dog|wolf|horse|beast|monster|"
    r"doll|puppet|snake|fox|deer|bear|tiger|owl|crow|eagle|hawk|butterfly|"
    r"moth|ling_p"
    r")(?:$|[_\-\s\d])",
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

        # Explicit BG_ / Background_ prefix or unmistakable companion/mech/crowd subtrees
        # always mark portrait background, overriding _FG_PROTECT_RE.
        is_explicit_bg = any(
            _EXPLICIT_BG_PREFIX_RE.search(tok) or _EXPLICIT_COMPANION_BG_RE.search(tok)
            for tok in tokens_to_check
        )
        if is_explicit_bg:
            bg_slots.add(sname)
            continue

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

    # Locate core head/face bone coordinates (excluding BG_ & companion/pet bones) for stable framing
    head_x, head_y = _find_core_head_anchor(runtime, min_x, max_x, min_y, max_y)
    body_cx = (min_x + max_x) * 0.5
    if head_x is None or head_y is None:
        hair_xs: list[float] = []
        hair_ys: list[float] = []
        for bone in runtime.bones:
            if not (min_x - 30 <= bone.wx <= max_x + 30 and min_y - 30 <= bone.wy <= max_y + 30):
                continue
            if _EXPLICIT_BG_PREFIX_RE.search(bone.name) or _EXPLICIT_COMPANION_BG_RE.search(bone.name):
                continue
            if _HAIR_TOKEN_RE.search(bone.name):
                hair_xs.append(bone.wx)
                hair_ys.append(bone.wy)
        if hair_xs and hair_ys:
            head_x = statistics.median(hair_xs)
            head_y = statistics.median(hair_ys)

    if head_x is not None and head_y is not None:
        # Center primarily on the character's head/face rather than wide weapons or wings
        focus_cx = head_x * 0.80 + body_cx * 0.20
        head_to_top = max(span_h * 0.08, max_y - head_y)
        capped_headroom = min(head_to_top, span_h * 0.26)
        crop_h = max(span_h * 0.36, min(span_h * 0.62, capped_headroom * 3.1))
        # Never push top_world_y above actual visible max_y (prevents pushing head downward)
        if max_y - head_y <= crop_h * 0.42:
            top_world_y = max_y
        else:
            top_world_y = min(max_y, head_y + crop_h * 0.34)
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


_LIVE_PORTRAIT_META_CACHE: dict[tuple[str, int, str, int, str], dict] = {}
_LIVE_PORTRAIT_CACHE_SCHEMA = 5


def _find_core_head_anchor(
    runtime: SpineSkeletonRuntime,
    min_x: float,
    max_x: float,
    min_y: float,
    max_y: float,
) -> tuple[float | None, float | None]:
    """Return (head_x, head_y) of the character's own head/face bones, ignoring
    background figures and companion/pet heads (Siege2's Lion, Dusk's BubbleDragon,
    Yu's Dragon/Ling_P_Eye)."""
    span_x = max(100.0, max_x - min_x)
    mid_x = 0.5 * (min_x + max_x)
    pts: list[tuple[float, float]] = []
    fallback_pts: list[tuple[float, float]] = []
    for bone in runtime.bones:
        if not (min_x - 30 <= bone.wx <= max_x + 30 and min_y - 30 <= bone.wy <= max_y + 30):
            continue
        if _EXPLICIT_BG_PREFIX_RE.search(bone.name):
            continue
        if _CORE_HEAD_TOKEN_RE.search(bone.name) and not _HAIR_TOKEN_RE.search(bone.name):
            fallback_pts.append((bone.wx, bone.wy))
            if _PET_COMPANION_TOKEN_RE.search(bone.name):
                continue
            # Ignore far-corner Easter egg / companion bones outside central 70% width
            if abs(bone.wx - mid_x) > span_x * 0.36 and abs(bone.wx) > 260.0:
                continue
            pts.append((bone.wx, bone.wy))
    chosen = pts if pts else fallback_pts
    if not chosen:
        return None, None
    # Sort descending by world Y and take the upper 35% cluster so lower accessory bones never pull the anchor down
    chosen.sort(key=lambda p: p[1], reverse=True)
    top_n = max(1, (len(chosen) * 35 + 99) // 100)
    upper = chosen[:top_n]
    return statistics.median(p[0] for p in upper), statistics.median(p[1] for p in upper)


def _to_premul_rgb(im: Image.Image) -> Image.Image:
    rgba = im.convert("RGBA")
    black = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    return Image.alpha_composite(black, rgba).convert("RGB")


def _align_camera_to_portrait_png(
    runtime: SpineSkeletonRuntime,
    animation: str,
    fg_slots: set[str],
    bg_slots: set[str],
    portrait_png_path: Path,
    fallback_cam: tuple[float, float, float],
) -> tuple[float, float, float, set[str]]:
    """Align Spine Idle frame 0 to an existing transparent portrait_gameplay.png so live
    portraits preserve the exact original close-up scale, framing, and hidden props."""
    rx0, ry0, ppu0 = fallback_cam
    try:
        with Image.open(portrait_png_path) as loaded:
            if not has_transparent_portrait_backdrop(loaded):
                return rx0, ry0, ppu0, set()
            tgt_orig = loaded.convert("RGBA")
    except Exception:
        return rx0, ry0, ppu0, set()

    try:
        from spine_static_preview import _unpremultiply_rgba, render_pose_pil
    except ImportError:
        from core.spine_static_preview import _unpremultiply_rgba, render_pose_pil

    try:
        pages: list[Image.Image] = []
        for page in runtime.pages:
            with Image.open(page.path) as pim:
                im2 = pim.convert("RGBA")
            if page.pma:
                im2 = _unpremultiply_rgba(im2)
            pages.append(im2)

        fr = runtime.evaluate_frame(animation, 0.0, loop=True, allowed_slots=fg_slots)
        span = max(fr.max_x - fr.min_x, fr.max_y - fr.min_y, 100.0)
        base_ppu = 360.0 / span
        pose = render_pose_pil(
            runtime,
            animation=animation,
            time=0.0,
            pixels_per_spine_unit=base_ppu,
            allowed_slots=fg_slots,
            preloaded_pages_pil=pages,
        )
    except Exception:
        return rx0, ry0, ppu0, set()

    src_rgb = _to_premul_rgb(pose.image)
    src_a = pose.image.getchannel("A")
    pose_ppu = max(pose.pixels_per_spine_unit, 1e-6)

    s_dim = 64
    tgt_s = tgt_orig.resize((s_dim, s_dim), Image.Resampling.BILINEAR)
    tgt_a = tgt_s.getchannel("A")
    fg_mask = tgt_a.point(lambda v: 255 if v >= 40 else 0)
    fg_mask_rgb = fg_mask.convert("RGB")
    fg_area = max(0.05, ImageStat.Stat(fg_mask).mean[0] / 255.0)
    tgt_rgb_m = ImageChops.multiply(_to_premul_rgb(tgt_s), fg_mask_rgb)

    wx0 = (512.0 - rx0) / max(ppu0, 1e-6)
    wy0 = (ry0 - 360.0) / max(ppu0, 1e-6)
    ppu_min = max(0.35, ppu0 * 0.55)
    ppu_max = min(3.2, ppu0 * 2.6)
    head_wx, head_wy = _find_core_head_anchor(runtime, fr.min_x, fr.max_x, fr.min_y, fr.max_y)

    def _head_in_safe_zone(rx1024: float, ry1024: float, ppu1024: float) -> bool:
        if head_wx is None or head_wy is None:
            return True
        hu = (rx1024 + head_wx * ppu1024) / 1024.0
        hv = (ry1024 - head_wy * ppu1024) / 1024.0
        return (0.20 <= hu <= 0.80) and (0.14 <= hv <= 0.54)

    def _score_parts(rx1024: float, ry1024: float, ppu1024: float) -> tuple[float, float]:
        s = s_dim / 1024.0
        rx_s = rx1024 * s
        ry_s = ry1024 * s
        ppu_s = max(1e-5, ppu1024 * s)
        inv = pose_ppu / ppu_s
        c = (-rx_s * inv) - pose.min_x * pose_ppu
        f = (-ry_s * inv) + pose.max_y * pose_ppu
        mat = (inv, 0.0, c, 0.0, inv, f)
        w_rgb = ImageChops.multiply(
            src_rgb.transform((s_dim, s_dim), Image.Transform.AFFINE, mat, resample=Image.Resampling.BILINEAR),
            fg_mask_rgb,
        )
        w_a_raw = src_a.transform((s_dim, s_dim), Image.Transform.AFFINE, mat, resample=Image.Resampling.BILINEAR)
        w_a = ImageChops.multiply(w_a_raw, fg_mask)
        rgb_err = (sum(ImageStat.Stat(ImageChops.difference(w_rgb, tgt_rgb_m)).mean) / 3.0) / fg_area
        a_miss = ImageStat.Stat(ImageChops.subtract(fg_mask, w_a)).mean[0] / fg_area
        fg_err = rgb_err + a_miss * 0.7
        # Mild penalty on zoomed-in silhouettes spilling into transparent background of portrait_gameplay.png
        a_extra = ImageStat.Stat(ImageChops.subtract(w_a_raw, fg_mask)).mean[0] / fg_area
        return fg_err + a_extra * 0.16, fg_err

    def _score_at(rx1024: float, ry1024: float, ppu1024: float) -> float:
        return _score_parts(rx1024, ry1024, ppu1024)[0]

    base_err, base_fg_err = _score_parts(rx0, ry0, ppu0)
    best = (base_err, rx0, ry0, ppu0)
    for mult in (0.85, 1.05, 1.28, 1.55, 1.85, 2.20, 2.55):
        p = min(ppu_max, max(ppu_min, ppu0 * mult))
        brx = 512.0 - wx0 * p
        bry = 360.0 + wy0 * p
        for ox in (-240.0, -120.0, 0.0, 120.0, 240.0):
            for oy in (-240.0, -120.0, 0.0, 120.0, 240.0):
                crx, cry = brx + ox, bry + oy
                if not _head_in_safe_zone(crx, cry, p):
                    continue
                e = _score_at(crx, cry, p)
                if e < best[0]:
                    best = (e, crx, cry, p)

    err, rx, ry, ppu = best
    for step_sc, step_xy in ((0.12, 60.0), (0.05, 24.0), (0.02, 8.0), (0.008, 3.0)):
        for _ in range(12):
            improved = False
            cx_w = (512.0 - rx) / max(ppu, 1e-6)
            cy_w = (ry - 420.0) / max(ppu, 1e-6)
            for crx, cry, cp in (
                (rx + step_xy, ry, ppu),
                (rx - step_xy, ry, ppu),
                (rx, ry + step_xy, ppu),
                (rx, ry - step_xy, ppu),
                (512.0 - cx_w * ppu * (1.0 + step_sc), 420.0 + cy_w * ppu * (1.0 + step_sc), ppu * (1.0 + step_sc)),
                (512.0 - cx_w * ppu * (1.0 - step_sc), 420.0 + cy_w * ppu * (1.0 - step_sc), ppu * (1.0 - step_sc)),
            ):
                if cp < ppu_min or cp > ppu_max or not _head_in_safe_zone(crx, cry, cp):
                    continue
                e = _score_at(crx, cry, cp)
                if e < err - 0.05:
                    err, rx, ry, ppu = e, crx, cry, cp
                    improved = True
            if not improved:
                break

    # Reject poor matches (e.g. if user replaced portrait_gameplay.png with unrelated static art)
    _, fg_err = _score_parts(rx, ry, ppu)
    if fg_err > 65.0 and fg_err > base_fg_err * 0.85:
        rx, ry, ppu = rx0, ry0, ppu0
        fg_err = base_fg_err

    # Infer extra background/fog/prop slots hidden in original portrait_gameplay.png
    # (e.g. Amiya's cello case, Yu's giant white dragon fog Yu_Dragon_Air_A/B).
    extra_hide: set[str] = set()
    a256 = tgt_orig.resize((256, 256), Image.Resampling.BILINEAR).getchannel("A")
    dilated = a256.filter(ImageFilter.MaxFilter(5))
    dpix = dilated.load()
    sc256 = 256.0 / 1024.0
    strict_match = fg_err < 42.0
    for draw_item in fr.draw_items:
        sname = getattr(draw_item, "slot_name", "") or ""
        if not sname or sname in bg_slots or _FG_PROTECT_RE.search(sname):
            continue
        verts = draw_item.vertices
        if not verts or len(verts) < 6:
            continue
        sample_pts: list[tuple[float, float]] = [
            (verts[vi], verts[vi + 1]) for vi in range(0, len(verts) - 1, 2)
        ]
        tris = draw_item.triangles or []
        for ti in range(0, len(tris) - 2, 3):
            i0, i1, i2 = tris[ti] * 2, tris[ti + 1] * 2, tris[ti + 2] * 2
            if i0 + 1 < len(verts) and i1 + 1 < len(verts) and i2 + 1 < len(verts):
                sample_pts.append(
                    (
                        (verts[i0] + verts[i1] + verts[i2]) / 3.0,
                        (verts[i0 + 1] + verts[i1 + 1] + verts[i2 + 1]) / 3.0,
                    )
                )
        xs_px = [rx + vx * ppu for vx, _vy in sample_pts]
        ys_px = [ry - vy * ppu for _vx, vy in sample_pts]
        span_px_w = max(xs_px) - min(xs_px)
        span_px_h = max(ys_px) - min(ys_px)
        pts_in_frame = 0
        outside_hits = 0
        top_band_transparent_hits = 0
        for px, py in zip(xs_px, ys_px):
            if INNER_LEFT <= px <= INNER_RIGHT and 0.0 <= py <= INNER_BOTTOM:
                pts_in_frame += 1
                ix = max(0, min(255, int(px * sc256)))
                iy = max(0, min(255, int(py * sc256)))
                if dpix[ix, iy] < 12:
                    outside_hits += 1
                    if py <= 220.0:
                        top_band_transparent_hits += 1
        if strict_match and pts_in_frame >= 1 and (outside_hits / float(pts_in_frame) >= 0.38):
            extra_hide.add(sname)
        elif (
            (span_px_w >= 420.0 or span_px_h >= 420.0)
            and top_band_transparent_hits >= 2
            and pts_in_frame >= 2
            and (outside_hits / float(pts_in_frame) >= 0.25)
        ):
            # Giant atmospheric fog/cloud/backdrop mesh spilling into transparent upper corners
            extra_hide.add(sname)

    # Safety guard: never hide more than 75% of foreground slots
    if len(fg_slots - extra_hide) < max(3, int(len(fg_slots) * 0.25)):
        extra_hide.clear()

    return rx, ry, ppu, extra_hide


def _find_spine_files_in_dir(anim_dir: Path) -> tuple[Path | None, Path | None, Path | None]:
    """Locate (json_path, atlas_path, fallback_png) inside a deployed animation directory."""
    if not anim_dir.is_dir():
        return None, None, None
    json_path = anim_dir / "skeleton.json"
    if not json_path.is_file():
        jsons = sorted(anim_dir.glob("*.json"))
        json_path = jsons[0] if jsons else None
    atlas_path = anim_dir / "skeleton.atlas"
    if not atlas_path.is_file():
        atlases = sorted(anim_dir.glob("*.atlas")) + sorted(anim_dir.glob("*.atlas.txt"))
        atlas_path = atlases[0] if atlases else None
    png_path = anim_dir / "skeleton.png"
    if not png_path.is_file():
        pngs = sorted(anim_dir.glob("*.png"))
        png_path = pngs[0] if pngs else None
    return json_path, atlas_path, png_path


def _read_spine_major_minor(json_path: Path) -> str:
    """Fast header scan of skeleton.json to read the Spine editor version (e.g. '4.2.43')."""
    try:
        with json_path.open("r", encoding="utf-8-sig") as fh:
            head = fh.read(1024)
    except OSError:
        return ""
    m = re.search(r'"spine"\s*:\s*"([^"]+)"', head)
    return m.group(1).strip() if m else ""


def compute_live_portrait_rule(
    anim_dir: Path,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    scale: float = 1.0,
    animation: str | None = None,
    has_portrait_anim: bool = False,
    portrait_png_path: Path | None = None,
) -> dict | None:
    """Derive a @live_portrait runtime rule from a deployed Spine 4.2 animation folder.

    Returns None when the folder lacks Spine 4.x JSON+Atlas assets or only contains
    a 0-second static placeholder skeleton (so static packs keep their static PNG).
    """
    json_path, atlas_path, png_path = _find_spine_files_in_dir(anim_dir)
    if json_path is None or atlas_path is None:
        return None

    ver = _read_spine_major_minor(json_path)
    if not ver.startswith("4."):
        return None

    # Honor explicit author-calibrated portrait_camera written by Bazaar Coordinate Studio
    # in mod.json -> animation.portrait_camera so custom framings stay 100% drift-free.
    mod_json_path = anim_dir.parent / "mod.json"
    if mod_json_path.is_file():
        try:
            mod_obj = json.loads(mod_json_path.read_text(encoding="utf-8-sig"))
            anim_obj = mod_obj.get("animation") if isinstance(mod_obj, dict) else None
            pcam = anim_obj.get("portrait_camera") if isinstance(anim_obj, dict) else None
            if (
                isinstance(pcam, dict)
                and float(pcam.get("ppu_norm", 0.0)) > 1e-6
                and "rx_norm" in pcam
                and "ry_norm" in pcam
            ):
                cam_anim = str(animation or pcam.get("animation") or "Idle").strip() or "Idle"
                cam_hide = [str(s) for s in (pcam.get("hide_slots") or []) if str(s)]
                return {
                    "skel_dir": str(anim_dir.resolve()),
                    "animation": cam_anim,
                    "rx_norm": float(pcam["rx_norm"]),
                    "ry_norm": float(pcam["ry_norm"]),
                    "ppu_norm": float(pcam["ppu_norm"]),
                    "offset_x": float(offset_x),
                    "offset_y": float(offset_y),
                    "scale": max(0.2, min(3.5, float(scale))),
                    "hide_slots": cam_hide,
                }
        except (OSError, ValueError, TypeError, KeyError):
            pass

    try:
        mtime_ns = json_path.stat().st_mtime_ns
    except OSError:
        return None

    if portrait_png_path is None:
        auto_pg = anim_dir.parent / "assets" / "portrait_gameplay.png"
        if auto_pg.is_file():
            portrait_png_path = auto_pg
    pg_mtime_ns = 0
    pg_path_key = ""
    if portrait_png_path is not None and portrait_png_path.is_file():
        try:
            pg_mtime_ns = portrait_png_path.stat().st_mtime_ns
            pg_path_key = str(portrait_png_path.resolve()).casefold()
        except OSError:
            pg_mtime_ns = 0
            pg_path_key = ""

    req_anim = str(animation or "").strip()
    cache_key = (str(json_path.resolve()).casefold(), mtime_ns, pg_path_key, pg_mtime_ns, req_anim)
    base_meta = _LIVE_PORTRAIT_META_CACHE.get(cache_key)

    # Check persistent sidecar cache next to animation/ so repeated syncs are instantaneous
    disk_cache_path = anim_dir.parent / ".live_portrait_cam.json"
    if base_meta is None and disk_cache_path.is_file():
        try:
            cached_disk = json.loads(disk_cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached_disk, dict)
                and cached_disk.get("schema") == _LIVE_PORTRAIT_CACHE_SCHEMA
                and int(cached_disk.get("skel_mtime_ns", -1)) == mtime_ns
                and int(cached_disk.get("pg_mtime_ns", -1)) == pg_mtime_ns
                and str(cached_disk.get("pg_path_key") or "") == pg_path_key
                and str(cached_disk.get("req_anim") or "") == req_anim
                and float(cached_disk.get("ppu_norm", 0.0)) > 1e-6
            ):
                base_meta = {
                    "skel_dir": str(anim_dir.resolve()),
                    "animation": str(cached_disk.get("animation") or "Idle"),
                    "rx_norm": float(cached_disk["rx_norm"]),
                    "ry_norm": float(cached_disk["ry_norm"]),
                    "ppu_norm": float(cached_disk["ppu_norm"]),
                    "hide_slots": list(cached_disk.get("hide_slots") or []),
                }
                _LIVE_PORTRAIT_META_CACHE[cache_key] = base_meta
        except (OSError, ValueError, TypeError, KeyError):
            base_meta = None

    if base_meta is None:
        try:
            runtime = SpineSkeletonRuntime(
                json_path, atlas_path, fallback_texture=png_path
            )
        except Exception:
            return None

        anims = list(runtime.animation_names)
        if not anims:
            return None

        chosen_anim = ""
        if req_anim and req_anim in anims:
            chosen_anim = req_anim
        elif "Idle" in anims:
            # Prefer pure uppercase "Idle" loop (e.g. 8s stable loop vs 41s combined "idle")
            chosen_anim = "Idle"
        else:
            by_lower = {a.casefold(): a for a in anims}
            chosen_anim = by_lower.get("idle") or by_lower.get("relax") or anims[0]

        duration = runtime.animation_duration(chosen_anim)
        bone_count = len(runtime.bones)
        if not has_portrait_anim and (duration <= 0.1 or bone_count <= 3):
            # Static placeholder skeleton (e.g. 1-bone static PNG wrap) — keep static portrait
            return None

        fg_slots, bg_slots = classify_foreground_background_slots(runtime)
        rx_1024, ry_1024, ppu_1024 = _compute_portrait_camera(
            runtime, chosen_anim, fg_slots, 1024
        )
        extra_hide: set[str] = set()
        if portrait_png_path is not None and portrait_png_path.is_file():
            rx_1024, ry_1024, ppu_1024, extra_hide = _align_camera_to_portrait_png(
                runtime,
                chosen_anim,
                fg_slots,
                bg_slots,
                portrait_png_path,
                (rx_1024, ry_1024, ppu_1024),
            )
        all_hide_slots = sorted(bg_slots | extra_hide)
        base_meta = {
            "skel_dir": str(anim_dir.resolve()),
            "animation": chosen_anim,
            "rx_norm": round(rx_1024 / 1024.0, 6),
            "ry_norm": round(ry_1024 / 1024.0, 6),
            "ppu_norm": round(ppu_1024 / 1024.0, 8),
            "hide_slots": all_hide_slots,
        }
        _LIVE_PORTRAIT_META_CACHE[cache_key] = base_meta
        try:
            disk_cache_path.write_text(
                json.dumps(
                    {
                        "schema": _LIVE_PORTRAIT_CACHE_SCHEMA,
                        "skel_mtime_ns": mtime_ns,
                        "pg_path_key": pg_path_key,
                        "pg_mtime_ns": pg_mtime_ns,
                        "req_anim": req_anim,
                        "animation": base_meta["animation"],
                        "rx_norm": base_meta["rx_norm"],
                        "ry_norm": base_meta["ry_norm"],
                        "ppu_norm": base_meta["ppu_norm"],
                        "hide_slots": all_hide_slots,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    return {
        "skel_dir": base_meta["skel_dir"],
        "animation": base_meta["animation"],
        "rx_norm": base_meta["rx_norm"],
        "ry_norm": base_meta["ry_norm"],
        "ppu_norm": base_meta["ppu_norm"],
        "offset_x": round(float(offset_x), 1),
        "offset_y": round(float(offset_y), 1),
        "scale": round(max(0.1, min(4.0, float(scale))), 3),
        "hide_slots": list(base_meta["hide_slots"]),
    }
