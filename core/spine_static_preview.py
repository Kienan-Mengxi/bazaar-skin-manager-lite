#!/usr/bin/env python3
"""Offline Spine pose renderer and real-game scale metrics for placement preview."""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from bazaar_skin_manager import GameInstall, existing_install_record
from paths import mods_root
from spine_manager_core import (
    SpinePackage,
    SpineTarget,
    _binary_bounds,
    _named,
    _unitypy,
    atlas_scale,
    installation_manifest,
)
from spine_runtime import AtlasRegion, SpineSkeletonRuntime


REFERENCE_WIDTH = 3840
REFERENCE_HEIGHT = 2160
CANVAS_PIXELS_PER_UNIT = 100.0
HERO_PLACEHOLDER_SCALE = 0.44
HERO_ROOT_X = 1920.0
HERO_ROOT_Y = 350.0
READY_CENTER_X = 1920.0
READY_CENTER_Y = 200.0
READY_WIDTH = 700.0
READY_HEIGHT = 270.0


@dataclass(frozen=True)
class RenderedPose:
    image: Image.Image
    min_x: float
    min_y: float
    max_x: float
    max_y: float
    pixels_per_spine_unit: float


@dataclass(frozen=True)
class PreviewMetrics:
    skeleton_data_scale: float
    reference_pixels_per_spine_unit: float


def fallback_preview_metrics(
    package: SpinePackage,
    scale_multiplier: float = 1.0,
) -> PreviewMetrics:
    """Offline fallback metrics when game files are unavailable."""
    replacement = json.loads(package.json_path.read_text(encoding="utf-8-sig"))
    replacement_height = max(1.0, float(replacement.get("skeleton", {}).get("height") or 1800.0))
    # Median Bazaar hero skeleton height / atlas_scale (~3500 units)
    skeleton_data_scale = (
        0.01 * 3500.0 / (replacement_height / max(package.atlas_scale, 1e-4)) * scale_multiplier
    )
    return PreviewMetrics(
        skeleton_data_scale=skeleton_data_scale,
        reference_pixels_per_spine_unit=(
            skeleton_data_scale * CANVAS_PIXELS_PER_UNIT * HERO_PLACEHOLDER_SCALE
        ),
    )


def _raw_skel_bounds(script: bytes) -> tuple[float, float, float, float]:
    """Parse (x, y, width, height) from a raw Spine 4.x binary .skel payload."""
    if len(script) < 25:
        raise RuntimeError("Original Spine binary .skel payload is truncated.")
    version_length = script[8]
    if version_length & 0x80:
        raise RuntimeError("Unsupported original Spine binary header.")
    bounds_offset = 9 + version_length - 1
    if bounds_offset + 16 > len(script):
        raise RuntimeError("Original Spine binary .skel bounds out of range.")
    return struct.unpack_from(">ffff", script, bounds_offset)


def _load_exported_orig_spine_metrics(prefix: str) -> tuple[float, float] | None:
    """Read (original_height, original_atlas_scale) from mods/_orig_spine/<prefix>/ if present."""
    orig_dir = mods_root() / "_orig_spine" / prefix
    skel_path = orig_dir / "orig.skel"
    atlas_path = orig_dir / "orig.atlas"
    if not (skel_path.is_file() and atlas_path.is_file()):
        return None
    _x, _y, _width, original_height = _raw_skel_bounds(skel_path.read_bytes())
    original_atlas_scale = atlas_scale(atlas_path.read_text(encoding="utf-8-sig"))
    if original_height <= 0:
        return None
    return float(original_height), float(original_atlas_scale)


def calculate_preview_metrics(
    game: GameInstall,
    package: SpinePackage,
    target: SpineTarget,
    scale_multiplier: float = 1.0,
) -> PreviewMetrics:
    bundle = (game.game_dir / target.bundle_relative).resolve()
    source_bundle: Path | None = None
    unified = existing_install_record()
    if unified:
        for patch_entry in unified.get("native_patches") or []:
            rec_target = Path(str(patch_entry.get("target") or ""))
            if rec_target.name.casefold() == bundle.name.casefold():
                candidate = Path(str(patch_entry.get("backup") or ""))
                if candidate.is_file():
                    source_bundle = candidate
                    break
    if source_bundle is None:
        existing = installation_manifest()
        if existing:
            recorded_game = Path(existing.get("game_dir") or "")
            recorded_target = (existing.get("target") or {}).get("adapter_id")
            if recorded_game.resolve() == game.game_dir.resolve() and recorded_target == target.adapter_id:
                candidate = Path(existing.get("bundle_backup") or "")
                if candidate.is_file():
                    source_bundle = candidate

    original_height: float | None = None
    original_atlas_scale: float | None = None

    # Tier 1: verified original backup bundle (if hero is currently patched)
    # Tier 2: untouched live game bundle (freshest source after game updates)
    # Tier 3: exported original Spine files in mods/_orig_spine/<prefix>/
    candidate_bundles: list[Path] = []
    if source_bundle is not None:
        candidate_bundles.append(source_bundle)
    if bundle.is_file() and bundle not in candidate_bundles:
        candidate_bundles.append(bundle)

    last_error: Exception | None = None
    for cand in candidate_bundles:
        try:
            UnityPy = _unitypy(target.unity_version)
            environment = UnityPy.load(cand.read_bytes())
            _x, _y, _width, original_height = _binary_bounds(environment, target.prefix)
            _atlas_item, original_atlas = _named(environment, "TextAsset", target.prefix + ".atlas")
            original_atlas_scale = atlas_scale(original_atlas.m_Script)
            break
        except Exception as err:
            last_error = err

    if original_height is None or original_atlas_scale is None:
        exported = _load_exported_orig_spine_metrics(target.prefix)
        if exported is not None:
            original_height, original_atlas_scale = exported
        elif last_error is not None:
            raise last_error
        else:
            raise FileNotFoundError(f"Original Spine bundle not found: {bundle}")

    replacement = json.loads(package.json_path.read_text(encoding="utf-8-sig"))
    replacement_height = float(replacement["skeleton"]["height"])
    skeleton_data_scale = (
        0.01
        * (original_height / original_atlas_scale)
        / (replacement_height / package.atlas_scale)
        * scale_multiplier
    )
    return PreviewMetrics(
        skeleton_data_scale=skeleton_data_scale,
        reference_pixels_per_spine_unit=(
            skeleton_data_scale * CANVAS_PIXELS_PER_UNIT * HERO_PLACEHOLDER_SCALE
        ),
    )


def _unpremultiply_rgba(image: Image.Image) -> Image.Image:
    """Convert premultiplied-alpha RGBA page into straight-alpha RGBA for PIL compositing."""
    r, g, b, a = image.split()
    a_bytes = a.tobytes()
    r_bytes = bytearray(r.tobytes())
    g_bytes = bytearray(g.tobytes())
    b_bytes = bytearray(b.tobytes())
    for i, av in enumerate(a_bytes):
        if 0 < av < 255:
            rv = (r_bytes[i] * 255) // av
            gv = (g_bytes[i] * 255) // av
            bv = (b_bytes[i] * 255) // av
            r_bytes[i] = 255 if rv > 255 else rv
            g_bytes[i] = 255 if gv > 255 else gv
            b_bytes[i] = 255 if bv > 255 else bv
    return Image.merge(
        "RGBA",
        (
            Image.frombytes("L", image.size, bytes(r_bytes)),
            Image.frombytes("L", image.size, bytes(g_bytes)),
            Image.frombytes("L", image.size, bytes(b_bytes)),
            a,
        ),
    )


def _atlas_region_image(page: Image.Image, region: AtlasRegion) -> Image.Image:
    x, y, width, height = region.bounds
    packed_width, packed_height = (
        (height, width) if region.rotate in {90, 270} else (width, height)
    )
    cropped = page.crop((x, y, x + packed_width, y + packed_height)).convert("RGBA")
    # Spine atlas rotate=90 stores region rotated 90 deg CCW -> restore upright via ROTATE_270 (90 deg CW).
    if region.rotate == 90:
        cropped = cropped.transpose(Image.Transpose.ROTATE_270)
    elif region.rotate == 180:
        cropped = cropped.transpose(Image.Transpose.ROTATE_180)
    elif region.rotate == 270:
        cropped = cropped.transpose(Image.Transpose.ROTATE_90)
    if region.offsets:
        offset_x, offset_y, original_width, original_height = region.offsets
        restored = Image.new("RGBA", (original_width, original_height), (0, 0, 0, 0))
        top = original_height - offset_y - cropped.height
        restored.alpha_composite(cropped, (offset_x, top))
        return restored
    return cropped


def _tinted_alpha(image: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 0.999:
        return image
    output = image.copy()
    channel = output.getchannel("A").point(lambda value: round(value * max(0.0, alpha)))
    output.putalpha(channel)
    return output


def _affine_from_triangles(
    destination: list[tuple[float, float]], source: list[tuple[float, float]]
) -> tuple[float, float, float, float, float, float] | None:
    x0, y0 = destination[0]
    x1, y1 = destination[1]
    x2, y2 = destination[2]
    determinant = x0 * (y1 - y2) + x1 * (y2 - y0) + x2 * (y0 - y1)
    if abs(determinant) < 1e-8:
        return None

    def solve(values: list[float]) -> tuple[float, float, float]:
        z0, z1, z2 = values
        a = (z0 * (y1 - y2) + z1 * (y2 - y0) + z2 * (y0 - y1)) / determinant
        b = (z0 * (x2 - x1) + z1 * (x0 - x2) + z2 * (x1 - x0)) / determinant
        c = (
            z0 * (x1 * y2 - x2 * y1)
            + z1 * (x2 * y0 - x0 * y2)
            + z2 * (x0 * y1 - x1 * y0)
        ) / determinant
        return a, b, c

    a, b, c = solve([point[0] for point in source])
    d, e, f = solve([point[1] for point in source])
    return a, b, c, d, e, f


def _draw_triangle(
    canvas: Image.Image,
    texture: Image.Image,
    destination: list[tuple[float, float]],
    source: list[tuple[float, float]],
) -> None:
    left = max(0, math.floor(min(point[0] for point in destination)))
    top = max(0, math.floor(min(point[1] for point in destination)))
    right = min(canvas.width, math.ceil(max(point[0] for point in destination)) + 1)
    bottom = min(canvas.height, math.ceil(max(point[1] for point in destination)) + 1)
    if right <= left or bottom <= top:
        return
    coefficients = _affine_from_triangles(destination, source)
    if coefficients is None:
        return
    a, b, c, d, e, f = coefficients
    local_coefficients = (a, b, a * left + b * top + c, d, e, d * left + e * top + f)
    patch = texture.transform(
        (right - left, bottom - top),
        Image.Transform.AFFINE,
        local_coefficients,
        resample=Image.Resampling.BILINEAR,
    )
    mask = Image.new("L", patch.size, 0)
    ImageDraw.Draw(mask).polygon(
        [(x - left, y - top) for x, y in destination],
        fill=255,
    )
    patch.putalpha(ImageChops.multiply(patch.getchannel("A"), mask))
    canvas.alpha_composite(patch, (left, top))


def default_preview_animation(animations: list[str]) -> str | None:
    for preferred in ("Idle", "idle"):
        if preferred in animations:
            return preferred
    return animations[0] if animations else None


def render_pose_pil(
    runtime: SpineSkeletonRuntime,
    *,
    animation: str | None = None,
    time: float = 0.0,
    pixels_per_spine_unit: float = 1.0,
) -> RenderedPose:
    """Accurate pure-PIL fallback renderer using SpineSkeletonRuntime."""
    anim = animation if animation is not None else default_preview_animation(runtime.animation_names)
    evaluated = runtime.evaluate_frame(anim, time, loop=True)
    if not evaluated.draw_items:
        raise RuntimeError("The Spine pose contains no renderable attachments.")

    # Load and unpremultiply atlas pages once
    pages_pil: list[Image.Image] = []
    for page in runtime.pages:
        with Image.open(page.path) as loaded:
            im = loaded.convert("RGBA")
        if page.pma:
            im = _unpremultiply_rgba(im)
        pages_pil.append(im)

    min_x, min_y, max_x, max_y = (
        evaluated.min_x,
        evaluated.min_y,
        evaluated.max_x,
        evaluated.max_y,
    )
    padding = 4
    maximum_dimension = 2048
    span_x = max_x - min_x
    span_y = max_y - min_y
    if span_x > 0 or span_y > 0:
        pixels_per_spine_unit = min(
            pixels_per_spine_unit,
            (maximum_dimension - padding * 2) / max(span_x, span_y),
        )
    width = max(1, math.ceil((max_x - min_x) * pixels_per_spine_unit) + padding * 2)
    height = max(1, math.ceil((max_y - min_y) * pixels_per_spine_unit) + padding * 2)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    def to_pixel(vx: float, vy: float) -> tuple[float, float]:
        return (
            (vx - min_x) * pixels_per_spine_unit + padding,
            (max_y - vy) * pixels_per_spine_unit + padding,
        )

    region_cache: dict[str, Image.Image] = {}
    for item in evaluated.draw_items:
        if item.kind != "mesh" or not item.vertices or not item.triangles or not item.raw_uvs:
            continue
        reg = runtime.regions.get(item.region_name)
        if reg is None or reg.page_index >= len(pages_pil):
            continue
        if item.region_name not in region_cache:
            region_cache[item.region_name] = _atlas_region_image(pages_pil[reg.page_index], reg)
        tex = _tinted_alpha(region_cache[item.region_name], item.a)
        verts = item.vertices
        raw_uvs = item.raw_uvs
        px_verts = [to_pixel(verts[i], verts[i + 1]) for i in range(0, len(verts), 2)]
        uv_pts = [
            (raw_uvs[i] * tex.width, raw_uvs[i + 1] * tex.height)
            for i in range(0, len(raw_uvs), 2)
        ]
        tris = item.triangles
        for i in range(0, len(tris), 3):
            idx = tris[i : i + 3]
            if len(idx) < 3 or max(idx) >= len(px_verts):
                continue
            _draw_triangle(
                canvas,
                tex,
                [px_verts[k] for k in idx],
                [uv_pts[k] for k in idx],
            )
    return RenderedPose(canvas, min_x, min_y, max_x, max_y, pixels_per_spine_unit)


def render_setup_pose(
    package: SpinePackage,
    pixels_per_spine_unit: float = 1.0,
    *,
    animation: str | None = None,
    time: float = 0.0,
) -> RenderedPose:
    """Render a clean static preview frame (prefers hardware OpenGL, falls back to PIL)."""
    runtime = SpineSkeletonRuntime(
        package.json_path,
        package.atlas_path,
        fallback_texture=package.texture_path,
    )
    anim = animation if animation is not None else default_preview_animation(runtime.animation_names)
    evaluated = runtime.evaluate_frame(anim, time, loop=True)
    if not evaluated.draw_items:
        raise RuntimeError("The Spine pose contains no renderable attachments.")

    # Try fast hardware OpenGL FBO first; fall back seamlessly to fixed PIL renderer
    try:
        from spine_gl_renderer import SpineGLRenderer

        min_x, min_y, max_x, max_y = (
            evaluated.min_x,
            evaluated.min_y,
            evaluated.max_x,
            evaluated.max_y,
        )
        padding = 4
        maximum_dimension = 2048
        span_x = max_x - min_x
        span_y = max_y - min_y
        ppu = pixels_per_spine_unit
        if span_x > 0 or span_y > 0:
            ppu = min(ppu, (maximum_dimension - padding * 2) / max(span_x, span_y))
        width = max(1, math.ceil((max_x - min_x) * ppu) + padding * 2)
        height = max(1, math.ceil((max_y - min_y) * ppu) + padding * 2)
        root_sx = padding - min_x * ppu
        root_sy = padding + max_y * ppu

        glr = SpineGLRenderer(runtime)
        try:
            img = glr.render_viewport(
                evaluated,
                width,
                height,
                root_screen_x=root_sx,
                root_screen_y=root_sy,
                pixels_per_spine_unit=ppu,
                bg_rect=None,
                clear_rgba=(0.0, 0.0, 0.0, 0.0),
            )
        finally:
            glr.close()
        if any(p.pma for p in runtime.pages):
            img = _unpremultiply_rgba(img)
        return RenderedPose(img, min_x, min_y, max_x, max_y, ppu)
    except Exception:
        return render_pose_pil(
            runtime,
            animation=anim,
            time=time,
            pixels_per_spine_unit=pixels_per_spine_unit,
        )
