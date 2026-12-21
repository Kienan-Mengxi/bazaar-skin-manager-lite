#!/usr/bin/env python3
"""Complete offline Spine 3.8-4.2 runtime evaluator (bones, constraints, timelines)."""

from __future__ import annotations

import array
import bisect
import json
import math
from dataclasses import dataclass
from pathlib import Path

DEG_TO_RAD = math.pi / 180.0
RAD_TO_DEG = 180.0 / math.pi
TWO_PI = math.pi * 2.0


@dataclass(frozen=True)
class AtlasPage:
    name: str
    path: Path
    width: int
    height: int
    pma: bool


@dataclass(frozen=True)
class AtlasRegion:
    name: str
    page_index: int
    bounds: tuple[int, int, int, int]  # (x, y, width, height) in unrotated size
    rotate: int  # 0, 90, 180, 270
    offsets: tuple[int, int, int, int] | None  # (ox, oy_bottom, orig_w, orig_h)


def parse_atlas(atlas_path: Path, fallback_texture: Path | None = None) -> tuple[list[AtlasPage], dict[str, AtlasRegion]]:
    """Parse Spine 3.8 and 4.x single- or multi-page .atlas files."""
    text = atlas_path.read_text(encoding="utf-8-sig")
    lines = [line.rstrip("\r\n") for line in text.split("\n")]
    pages: list[AtlasPage] = []
    regions: dict[str, AtlasRegion] = {}

    i = 0
    n = len(lines)
    current_page = -1

    while i < n:
        line = lines[i].strip()
        if not line:
            i += 1
            continue

        # Detect start of a new page block: a non-indented line without ':' followed by page headers (size:/format:/filter:/pma:)
        is_page_header = False
        if ":" not in line and not lines[i].startswith((" ", "\t")):
            if current_page < 0:
                is_page_header = True
            else:
                # Look ahead to distinguish a new page filename from a region name
                j = i + 1
                while j < n and lines[j].strip() and ":" in lines[j]:
                    k = lines[j].split(":", 1)[0].strip().casefold()
                    if k in {"format", "filter", "repeat", "pma", "scale"}:
                        is_page_header = True
                        break
                    if k in {"bounds", "xy", "orig", "offset", "offsets", "rotate", "index"}:
                        is_page_header = False
                        break
                    j += 1
                if not is_page_header and line.casefold().endswith((".png", ".webp", ".jpg", ".jpeg")):
                    # Check previous line was blank (Spine separates pages with a blank line)
                    if i > 0 and not lines[i - 1].strip():
                        is_page_header = True

        if is_page_header:
            page_name = line
            i += 1
            meta: dict[str, str] = {}
            while i < n and lines[i].strip() and ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                meta[k.strip().casefold()] = v.strip()
                i += 1
            pw, ph = 0, 0
            if "size" in meta:
                parts = [int(x.strip()) for x in meta["size"].split(",") if x.strip()]
                if len(parts) >= 2:
                    pw, ph = parts[0], parts[1]
            pma = meta.get("pma", "false").casefold() in {"true", "1", "yes"}
            page_path = atlas_path.parent / page_name
            if not page_path.is_file() and fallback_texture is not None and fallback_texture.is_file():
                page_path = fallback_texture
            current_page = len(pages)
            pages.append(AtlasPage(page_name, page_path, pw, ph, pma))
            continue

        # Region entry
        reg_name = line
        i += 1
        vals: dict[str, str] = {}
        while i < n and lines[i].strip() and ":" in lines[i]:
            k, v = lines[i].split(":", 1)
            vals[k.strip().casefold()] = v.strip()
            i += 1

        if current_page < 0:
            continue

        bounds: tuple[int, int, int, int] | None = None
        offsets: tuple[int, int, int, int] | None = None
        if "bounds" in vals:
            b = [int(x.strip()) for x in vals["bounds"].split(",")]
            if len(b) == 4:
                bounds = (b[0], b[1], b[2], b[3])
            if "offsets" in vals:
                o = [int(x.strip()) for x in vals["offsets"].split(",")]
                if len(o) == 4:
                    offsets = (o[0], o[1], o[2], o[3])
        elif "xy" in vals and "size" in vals:
            xy = [int(x.strip()) for x in vals["xy"].split(",")]
            sz = [int(x.strip()) for x in vals["size"].split(",")]
            if len(xy) == 2 and len(sz) == 2:
                bounds = (xy[0], xy[1], sz[0], sz[1])
            if "orig" in vals and "offset" in vals:
                orig = [int(x.strip()) for x in vals["orig"].split(",")]
                off = [int(x.strip()) for x in vals["offset"].split(",")]
                if len(orig) == 2 and len(off) == 2:
                    offsets = (off[0], off[1], orig[0], orig[1])

        if bounds is None:
            continue

        rot_raw = vals.get("rotate", "0").casefold()
        if rot_raw == "true":
            rotate = 90
        elif rot_raw in {"false", ""}:
            rotate = 0
        else:
            try:
                rotate = int(rot_raw) % 360
            except ValueError:
                rotate = 0

        regions[reg_name] = AtlasRegion(
            name=reg_name,
            page_index=current_page,
            bounds=bounds,
            rotate=rotate,
            offsets=offsets,
        )

    return pages, regions


def map_region_uv_to_atlas(
    u: float,
    v: float,
    region: AtlasRegion,
    page_w: int,
    page_h: int,
) -> tuple[float, float]:
    """Map attachment-local (u, v) in [0, 1] (top-down) to normalized atlas (au, av)."""
    rx, ry, rw, rh = region.bounds
    if region.offsets:
        ox, oy, ow, oh = region.offsets
        top_pad = oh - oy - rh
        lx = u * ow - ox
        ly = v * oh - top_pad
    else:
        lx = u * rw
        ly = v * rh

    rot = region.rotate
    if rot == 90:
        ax = rx + ly
        ay = ry + (rw - lx)
    elif rot == 180:
        ax = rx + (rw - lx)
        ay = ry + (rh - ly)
    elif rot == 270:
        ax = rx + (rh - ly)
        ay = ry + lx
    else:
        ax = rx + lx
        ay = ry + ly

    return ax / max(page_w, 1), ay / max(page_h, 1)


def _num(val, default: float = 0.0) -> float:
    return default if val is None else float(val)


def _parse_rgba(hex_str: str | None) -> tuple[float, float, float, float]:
    if not hex_str:
        return (1.0, 1.0, 1.0, 1.0)
    s = hex_str.strip().lstrip("#")
    if len(s) == 8:
        return (
            int(s[0:2], 16) / 255.0,
            int(s[2:4], 16) / 255.0,
            int(s[4:6], 16) / 255.0,
            int(s[6:8], 16) / 255.0,
        )
    if len(s) == 6:
        return (
            int(s[0:2], 16) / 255.0,
            int(s[2:4], 16) / 255.0,
            int(s[4:6], 16) / 255.0,
            1.0,
        )
    return (1.0, 1.0, 1.0, 1.0)


def _eval_bezier_1d(
    t: float,
    t0: float,
    v0: float,
    cx1: float,
    cy1: float,
    cx2: float,
    cy2: float,
    t1: float,
    v1: float,
) -> float:
    """Evaluate a Spine 4.x cubic Bezier curve segment at absolute time `t`."""
    # Solve cubic x(s) = t via binary search + Newton-Raphson (monotone in Spine)
    lo, hi = 0.0, 1.0
    for _ in range(12):
        s = 0.5 * (lo + hi)
        inv = 1.0 - s
        x = (
            inv * inv * inv * t0
            + 3.0 * inv * inv * s * cx1
            + 3.0 * inv * s * s * cx2
            + s * s * s * t1
        )
        if x < t:
            lo = s
        else:
            hi = s
    s = 0.5 * (lo + hi)
    inv = 1.0 - s
    return (
        inv * inv * inv * v0
        + 3.0 * inv * inv * s * cy1
        + 3.0 * inv * s * s * cy2
        + s * s * s * v1
    )


def _eval_curve_scalar(
    frames: list[dict],
    times: list[float],
    t: float,
    key: str,
    default_val: float,
    channel_idx: int = 0,
) -> float:
    """Evaluate a single scalar channel from a Spine 4.x/3.8 timeline."""
    n = len(frames)
    if n == 0:
        return default_val
    if t <= times[0]:
        return _num(frames[0].get(key), default_val)
    if t >= times[-1]:
        return _num(frames[-1].get(key), default_val)

    idx = bisect.bisect_right(times, t) - 1
    if idx < 0:
        idx = 0
    f0 = frames[idx]
    f1 = frames[idx + 1]
    t0 = times[idx]
    t1 = times[idx + 1]
    v0 = _num(f0.get(key), default_val)
    v1 = _num(f1.get(key), default_val)

    curve = f0.get("curve")
    if curve == "stepped":
        return v0
    if isinstance(curve, list):
        base = channel_idx * 4
        if len(curve) >= base + 4:
            return _eval_bezier_1d(
                t,
                t0,
                v0,
                float(curve[base]),
                float(curve[base + 1]),
                float(curve[base + 2]),
                float(curve[base + 3]),
                t1,
                v1,
            )
    dt = t1 - t0
    if dt <= 1e-8:
        return v0
    pct = (t - t0) / dt
    return v0 + (v1 - v0) * pct


class _BoneState:
    __slots__ = (
        "index",
        "name",
        "parent",
        "length",
        "setup_x",
        "setup_y",
        "setup_rot",
        "setup_sx",
        "setup_sy",
        "setup_shx",
        "setup_shy",
        "inherit",
        "x",
        "y",
        "rot",
        "sx",
        "sy",
        "shx",
        "shy",
        "a",
        "b",
        "c",
        "d",
        "wx",
        "wy",
    )

    def __init__(self, index: int, data: dict, parent: int) -> None:
        self.index = index
        self.name = str(data["name"])
        self.parent = parent
        self.length = _num(data.get("length"), 0.0)
        self.setup_x = _num(data.get("x"), 0.0)
        self.setup_y = _num(data.get("y"), 0.0)
        self.setup_rot = _num(data.get("rotation"), 0.0)
        self.setup_sx = _num(data.get("scaleX"), 1.0)
        self.setup_sy = _num(data.get("scaleY"), 1.0)
        self.setup_shx = _num(data.get("shearX"), 0.0)
        self.setup_shy = _num(data.get("shearY"), 0.0)
        self.inherit = str(data.get("inherit") or data.get("transform") or "normal")
        self.x = self.setup_x
        self.y = self.setup_y
        self.rot = self.setup_rot
        self.sx = self.setup_sx
        self.sy = self.setup_sy
        self.shx = self.setup_shx
        self.shy = self.setup_shy
        self.a = 1.0
        self.b = 0.0
        self.c = 0.0
        self.d = 1.0
        self.wx = 0.0
        self.wy = 0.0

    def reset(self) -> None:
        self.x = self.setup_x
        self.y = self.setup_y
        self.rot = self.setup_rot
        self.sx = self.setup_sx
        self.sy = self.setup_sy
        self.shx = self.setup_shx
        self.shy = self.setup_shy

    def update_world(self, bones: list[_BoneState]) -> None:
        rx = (self.rot + self.shx) * DEG_TO_RAD
        ry = (self.rot + 90.0 + self.shy) * DEG_TO_RAD
        la = math.cos(rx) * self.sx
        lc = math.sin(rx) * self.sx
        lb = math.cos(ry) * self.sy
        ld = math.sin(ry) * self.sy

        if self.parent < 0:
            self.wx = self.x
            self.wy = self.y
            self.a = la
            self.b = lb
            self.c = lc
            self.d = ld
            return

        p = bones[self.parent]
        pa, pb, pc, pd = p.a, p.b, p.c, p.d
        self.wx = pa * self.x + pb * self.y + p.wx
        self.wy = pc * self.x + pd * self.y + p.wy

        inh = self.inherit
        if inh == "normal":
            self.a = pa * la + pb * lc
            self.b = pa * lb + pb * ld
            self.c = pc * la + pd * lc
            self.d = pc * lb + pd * ld
        elif inh == "onlyTranslation":
            self.a = la
            self.b = lb
            self.c = lc
            self.d = ld
        elif inh == "noRotationOrReflection":
            s = pa * pa + pc * pc
            if s > 0.0001:
                s = abs(pa * pd - pb * pc) / s
                pb = pc * s
                pd = pa * s
                prx = math.atan2(pc, pa)
            else:
                pa = 0.0
                pc = 0.0
                prx = math.pi * 0.5 - math.atan2(pd, pb)
            rx2 = (self.rot + self.shx) * DEG_TO_RAD - prx
            ry2 = (self.rot + 90.0 + self.shy) * DEG_TO_RAD - prx
            la2 = math.cos(rx2) * self.sx
            lc2 = math.sin(rx2) * self.sx
            lb2 = math.cos(ry2) * self.sy
            ld2 = math.sin(ry2) * self.sy
            self.a = pa * la2 - pb * lc2
            self.b = pa * lb2 - pb * ld2
            self.c = pc * la2 + pd * lc2
            self.d = pc * lb2 + pd * ld2
        elif inh in {"noScale", "noScaleOrReflection"}:
            cos_r = math.cos(self.rot * DEG_TO_RAD)
            sin_r = math.sin(self.rot * DEG_TO_RAD)
            za = pa * cos_r + pb * sin_r
            zc = pc * cos_r + pd * sin_r
            s = math.hypot(za, zc)
            if s > 0.00001:
                s = 1.0 / s
            za *= s
            zc *= s
            s = math.hypot(za, zc)
            if inh == "noScale" and (pa * pd - pb * pc < 0):
                s = -s
            r = math.pi * 0.5 + math.atan2(zc, za)
            zb = math.cos(r) * s
            zd = math.sin(r) * s
            la2 = math.cos(self.shx * DEG_TO_RAD) * self.sx
            lc2 = math.sin(self.shx * DEG_TO_RAD) * self.sx
            lb2 = math.cos((90.0 + self.shy) * DEG_TO_RAD) * self.sy
            ld2 = math.sin((90.0 + self.shy) * DEG_TO_RAD) * self.sy
            self.a = za * la2 + zb * lc2
            self.b = za * lb2 + zb * ld2
            self.c = zc * la2 + zd * lc2
            self.d = zc * lb2 + zd * ld2
        else:
            self.a = pa * la + pb * lc
            self.b = pa * lb + pb * ld
            self.c = pc * la + pd * lc
            self.d = pc * lb + pd * ld


@dataclass
class DrawItem:
    kind: str  # "mesh", "clip_start", "clip_end"
    page_index: int = 0
    blend: str = "normal"  # "normal", "additive", "multiply", "screen"
    r: float = 1.0
    g: float = 1.0
    b: float = 1.0
    a: float = 1.0
    vertices: list[float] | None = None  # flat [x0, y0, x1, y1, ...]
    uvs: list[float] | None = None  # flat [u0, v0, u1, v1, ...] in normalized atlas UV
    uvs_arr: array.array | None = None  # pre-packed float32 array for zero-copy OpenGL
    triangles: list[int] | None = None  # triangle indices into vertices/uvs
    triangles_arr: array.array | None = None  # pre-packed uint32 array for zero-copy OpenGL
    region_name: str = ""
    raw_uvs: list[float] | None = None
    slot_name: str = ""  # attachment-local UVs for PIL fallback


@dataclass
class EvaluatedFrame:
    draw_items: list[DrawItem]
    min_x: float
    min_y: float
    max_x: float
    max_y: float


class SpineSkeletonRuntime:
    """Fast, complete Spine 3.8-4.2 skeleton + animation + constraint evaluator."""

    def __init__(
        self,
        json_path: Path,
        atlas_path: Path,
        fallback_texture: Path | None = None,
    ) -> None:
        self.json_path = json_path
        self.atlas_path = atlas_path
        self.payload = json.loads(json_path.read_text(encoding="utf-8-sig"))
        self.pages, self.regions = parse_atlas(atlas_path, fallback_texture)

        # Ensure page dimensions are populated from actual image sizes if missing in atlas
        from PIL import Image

        updated_pages: list[AtlasPage] = []
        for page in self.pages:
            if (page.width <= 0 or page.height <= 0) and page.path.is_file():
                with Image.open(page.path) as im:
                    pw, ph = im.size
                updated_pages.append(AtlasPage(page.name, page.path, pw, ph, page.pma))
            else:
                updated_pages.append(page)
        self.pages = updated_pages

        # Bones
        raw_bones = self.payload.get("bones") or []
        self.bone_index: dict[str, int] = {}
        self.bones: list[_BoneState] = []
        for idx, b in enumerate(raw_bones):
            name = str(b["name"])
            self.bone_index[name] = idx
            p_name = b.get("parent")
            p_idx = self.bone_index.get(str(p_name), -1) if p_name else -1
            self.bones.append(_BoneState(idx, b, p_idx))

        # Precompute children lists for constraint propagation
        self.bone_children: list[list[int]] = [[] for _ in self.bones]
        for b in self.bones:
            if b.parent >= 0:
                self.bone_children[b.parent].append(b.index)

        # Slots
        self.slots_setup: list[dict] = list(self.payload.get("slots") or [])
        self.slot_index: dict[str, int] = {
            str(s["name"]): idx for idx, s in enumerate(self.slots_setup)
        }
        self.slot_bone_idx: list[int] = [
            self.bone_index.get(str(s.get("bone") or ""), 0) for s in self.slots_setup
        ]
        self.slot_setup_rgba: list[tuple[float, float, float, float]] = [
            _parse_rgba(s.get("color")) for s in self.slots_setup
        ]
        self.slot_blend: list[str] = [
            str(s.get("blend") or "normal").casefold() for s in self.slots_setup
        ]

        # Skin attachments (merge default + any additional skins as fallback)
        self.attachments: dict[str, dict[str, dict]] = {}
        raw_skins = self.payload.get("skins") or []
        if isinstance(raw_skins, dict):
            # Spine 3.7/3.8 dict skin format
            default_skin = raw_skins.get("default") or {}
            for sname, atts in default_skin.items():
                self.attachments[str(sname)] = dict(atts or {})
        else:
            for sk in raw_skins:
                if sk.get("name") == "default":
                    for sname, atts in (sk.get("attachments") or {}).items():
                        self.attachments[str(sname)] = dict(atts or {})
            if not self.attachments and raw_skins:
                for sname, atts in (raw_skins[0].get("attachments") or {}).items():
                    self.attachments[str(sname)] = dict(atts or {})

        # Resolve linkedmesh attachments up-front
        for sname, atts in self.attachments.items():
            for aname, att in list(atts.items()):
                if isinstance(att, dict) and att.get("type") == "linkedmesh":
                    parent_name = str(att.get("parent") or "")
                    parent_att = atts.get(parent_name)
                    if isinstance(parent_att, dict):
                        merged = dict(parent_att)
                        merged["path"] = att.get("path") or aname
                        if "color" in att:
                            merged["color"] = att["color"]
                        merged["type"] = "mesh"
                        atts[aname] = merged

        # Precompute atlas UVs & parsed vertex structures for all attachments
        self._att_cache: dict[tuple[str, str], dict] = {}
        self._precompute_attachments()

        # Constraints sorted by order
        self.ik_data: list[dict] = list(self.payload.get("ik") or [])
        self.transform_data: list[dict] = list(self.payload.get("transform") or [])
        self.path_data: list[dict] = list(self.payload.get("path") or [])

        self.ik_index = {str(c["name"]): i for i, c in enumerate(self.ik_data)}
        self.transform_index = {str(c["name"]): i for i, c in enumerate(self.transform_data)}
        self.path_index = {str(c["name"]): i for i, c in enumerate(self.path_data)}

        self.ordered_constraints: list[tuple[int, str, int]] = []
        for idx, c in enumerate(self.ik_data):
            self.ordered_constraints.append((int(c.get("order", 0)), "ik", idx))
        for idx, c in enumerate(self.transform_data):
            self.ordered_constraints.append((int(c.get("order", 0)), "transform", idx))
        for idx, c in enumerate(self.path_data):
            self.ordered_constraints.append((int(c.get("order", 0)), "path", idx))
        self.ordered_constraints.sort(key=lambda item: item[0])

        # Animations + pre-extracted durations and timeline timestamp arrays
        self.raw_animations: dict[str, dict] = dict(self.payload.get("animations") or {})
        self.animation_names: list[str] = list(self.raw_animations.keys())
        self._anim_cache: dict[str, dict] = {}
        for aname in self.animation_names:
            self._anim_cache[aname] = self._compile_animation(self.raw_animations[aname])

        # Mutable per-frame state arrays
        n_slots = len(self.slots_setup)
        self._slot_att: list[str | None] = [None] * n_slots
        self._slot_rgba: list[tuple[float, float, float, float]] = [(1.0, 1.0, 1.0, 1.0)] * n_slots
        self._draw_order: list[int] = list(range(n_slots))
        self._deforms: dict[tuple[str, str], list[float]] = {}
        self._ik_state: list[dict] = []
        self._tr_state: list[dict] = []
        self._path_state: list[dict] = []

    def _find_region(self, attachment_name: str, attachment: dict) -> AtlasRegion | None:
        path_name = str(attachment.get("path") or attachment_name).replace("\\", "/")
        key = path_name.removesuffix(".png")
        return self.regions.get(key) or self.regions.get(Path(key).name)

    def _precompute_attachments(self) -> None:
        for sname, atts in self.attachments.items():
            for aname, att in atts.items():
                if not isinstance(att, dict):
                    continue
                atype = str(att.get("type") or "region")
                if atype == "region":
                    reg = self._find_region(aname, att)
                    if reg is None:
                        continue
                    page = self.pages[reg.page_index]
                    w = _num(att.get("width"), float(reg.bounds[2])) * _num(att.get("scaleX"), 1.0)
                    h = _num(att.get("height"), float(reg.bounds[3])) * _num(att.get("scaleY"), 1.0)
                    x = _num(att.get("x"), 0.0)
                    y = _num(att.get("y"), 0.0)
                    rot = _num(att.get("rotation"), 0.0) * DEG_TO_RAD
                    cos_r, sin_r = math.cos(rot), math.sin(rot)
                    corners = [
                        (-w * 0.5, h * 0.5),
                        (w * 0.5, h * 0.5),
                        (w * 0.5, -h * 0.5),
                        (-w * 0.5, -h * 0.5),
                    ]
                    local_pts = [
                        (px * cos_r - py * sin_r + x, px * sin_r + py * cos_r + y)
                        for px, py in corners
                    ]
                    raw_uvs = [0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0]
                    atlas_uvs: list[float] = []
                    for j in range(0, 8, 2):
                        au, av = map_region_uv_to_atlas(
                            raw_uvs[j], raw_uvs[j + 1], reg, page.width, page.height
                        )
                        atlas_uvs.extend((au, av))
                    tris_reg = [0, 1, 2, 2, 3, 0]
                    self._att_cache[(sname, aname)] = {
                        "type": "region",
                        "page_index": reg.page_index,
                        "region_name": reg.name,
                        "local_pts": local_pts,
                        "atlas_uvs": atlas_uvs,
                        "atlas_uvs_arr": array.array("f", atlas_uvs),
                        "raw_uvs": raw_uvs,
                        "triangles": tris_reg,
                        "triangles_arr": array.array("I", tris_reg),
                        "rgba": _parse_rgba(att.get("color")),
                    }
                elif atype == "mesh":
                    reg = self._find_region(aname, att)
                    if reg is None:
                        continue
                    page = self.pages[reg.page_index]
                    raw_uvs = [float(v) for v in (att.get("uvs") or [])]
                    verts = [float(v) for v in (att.get("vertices") or [])]
                    tris = [int(v) for v in (att.get("triangles") or [])]
                    vcount = len(raw_uvs) // 2
                    atlas_uvs = []
                    for j in range(0, len(raw_uvs), 2):
                        au, av = map_region_uv_to_atlas(
                            raw_uvs[j], raw_uvs[j + 1], reg, page.width, page.height
                        )
                        atlas_uvs.extend((au, av))
                    weighted = len(verts) > len(raw_uvs)
                    parsed_weights: list[list[tuple[int, float, float, float]]] | None = None
                    if weighted:
                        parsed_weights = []
                        cur = 0
                        vlen = len(verts)
                        while cur < vlen and len(parsed_weights) < vcount:
                            bc = int(verts[cur])
                            cur += 1
                            entry: list[tuple[int, float, float, float]] = []
                            for _ in range(bc):
                                if cur + 3 >= vlen:
                                    break
                                entry.append(
                                    (
                                        int(verts[cur]),
                                        verts[cur + 1],
                                        verts[cur + 2],
                                        verts[cur + 3],
                                    )
                                )
                                cur += 4
                            parsed_weights.append(entry)
                    self._att_cache[(sname, aname)] = {
                        "type": "mesh",
                        "page_index": reg.page_index,
                        "region_name": reg.name,
                        "weighted": weighted,
                        "vertices": verts,
                        "weights": parsed_weights,
                        "vcount": vcount,
                        "atlas_uvs": atlas_uvs,
                        "atlas_uvs_arr": array.array("f", atlas_uvs),
                        "raw_uvs": raw_uvs,
                        "triangles": tris,
                        "triangles_arr": array.array("I", tris),
                        "rgba": _parse_rgba(att.get("color")),
                    }
                elif atype in {"path", "clipping"}:
                    verts = [float(v) for v in (att.get("vertices") or [])]
                    vcount = int(att.get("vertexCount") or (len(verts) // 2))
                    weighted = len(verts) > vcount * 2
                    parsed_weights = None
                    if weighted:
                        parsed_weights = []
                        cur = 0
                        vlen = len(verts)
                        while cur < vlen and len(parsed_weights) < vcount:
                            bc = int(verts[cur])
                            cur += 1
                            entry = []
                            for _ in range(bc):
                                if cur + 3 >= vlen:
                                    break
                                entry.append(
                                    (
                                        int(verts[cur]),
                                        verts[cur + 1],
                                        verts[cur + 2],
                                        verts[cur + 3],
                                    )
                                )
                                cur += 4
                            parsed_weights.append(entry)
                    info = {
                        "type": atype,
                        "weighted": weighted,
                        "vertices": verts,
                        "weights": parsed_weights,
                        "vcount": vcount,
                    }
                    if atype == "path":
                        info["closed"] = bool(att.get("closed", False))
                        info["constantSpeed"] = bool(att.get("constantSpeed", True))
                        info["lengths"] = [float(x) for x in (att.get("lengths") or [])]
                    else:
                        end_name = att.get("end")
                        info["end_slot"] = self.slot_index.get(str(end_name), -1) if end_name else -1
                    self._att_cache[(sname, aname)] = info

    def _compile_animation(self, anim: dict) -> dict:
        duration = 0.0

        def _times(frames: list[dict]) -> list[float]:
            nonlocal duration
            ts = [_num(f.get("time"), 0.0) for f in frames]
            if ts and ts[-1] > duration:
                duration = ts[-1]
            return ts

        bones_compiled: list[tuple[int, str, list[dict], list[float]]] = []
        for bname, tracks in (anim.get("bones") or {}).items():
            bidx = self.bone_index.get(str(bname))
            if bidx is None:
                continue
            for tname, frames in (tracks or {}).items():
                if frames:
                    bones_compiled.append((bidx, str(tname).casefold(), frames, _times(frames)))

        slots_compiled: list[tuple[int, str, list[dict], list[float]]] = []
        for sname, tracks in (anim.get("slots") or {}).items():
            sidx = self.slot_index.get(str(sname))
            if sidx is None:
                continue
            for tname, frames in (tracks or {}).items():
                if frames:
                    slots_compiled.append((sidx, str(tname).casefold(), frames, _times(frames)))

        ik_compiled: list[tuple[int, list[dict], list[float]]] = []
        for cname, frames in (anim.get("ik") or {}).items():
            cidx = self.ik_index.get(str(cname))
            if cidx is not None and frames:
                ik_compiled.append((cidx, frames, _times(frames)))

        tr_compiled: list[tuple[int, list[dict], list[float]]] = []
        for cname, frames in (anim.get("transform") or {}).items():
            cidx = self.transform_index.get(str(cname))
            if cidx is not None and frames:
                tr_compiled.append((cidx, frames, _times(frames)))

        path_compiled: list[tuple[int, str, list[dict], list[float]]] = []
        for cname, tracks in (anim.get("path") or {}).items():
            cidx = self.path_index.get(str(cname))
            if cidx is None:
                continue
            for tname, frames in (tracks or {}).items():
                if frames:
                    path_compiled.append((cidx, str(tname).casefold(), frames, _times(frames)))

        deform_compiled: list[tuple[tuple[str, str], list[dict], list[float]]] = []
        # Spine 4.x format: attachments[skin][slot][att].deform
        for _sk, sl_map in (anim.get("attachments") or {}).items():
            for sn, att_map in (sl_map or {}).items():
                for an, tr_map in (att_map or {}).items():
                    frames = (tr_map or {}).get("deform")
                    if frames:
                        deform_compiled.append(((str(sn), str(an)), frames, _times(frames)))
        # Spine 3.8 format: deform[skin][slot][att]
        for _sk, sl_map in (anim.get("deform") or {}).items():
            for sn, att_map in (sl_map or {}).items():
                for an, frames in (att_map or {}).items():
                    if frames:
                        deform_compiled.append(((str(sn), str(an)), frames, _times(frames)))

        draw_order_frames = anim.get("drawOrder") or []
        draw_order_times = _times(draw_order_frames) if draw_order_frames else []

        return {
            "duration": duration,
            "bones": bones_compiled,
            "slots": slots_compiled,
            "ik": ik_compiled,
            "transform": tr_compiled,
            "path": path_compiled,
            "deform": deform_compiled,
            "drawOrder": (draw_order_frames, draw_order_times),
        }

    def animation_duration(self, anim_name: str | None) -> float:
        if not anim_name or anim_name not in self._anim_cache:
            return 0.0
        return float(self._anim_cache[anim_name]["duration"])

    def _reset_to_setup(self) -> None:
        for b in self.bones:
            b.reset()
        for i, s in enumerate(self.slots_setup):
            self._slot_att[i] = s.get("attachment")
            self._slot_rgba[i] = self.slot_setup_rgba[i]
            self._draw_order[i] = i
        self._deforms.clear()

        self._ik_state = [
            {
                "mix": _num(c.get("mix"), 1.0),
                "softness": _num(c.get("softness"), 0.0),
                "bend": 1 if c.get("bendPositive", True) else -1,
                "compress": bool(c.get("compress", False)),
                "stretch": bool(c.get("stretch", False)),
                "uniform": bool(c.get("uniform", False)),
            }
            for c in self.ik_data
        ]
        self._tr_state = []
        for c in self.transform_data:
            mx = _num(c.get("mixX"), 1.0)
            msx = _num(c.get("mixScaleX"), 1.0)
            self._tr_state.append(
                {
                    "mixRotate": _num(c.get("mixRotate"), 1.0),
                    "mixX": mx,
                    "mixY": _num(c.get("mixY"), mx),
                    "mixScaleX": msx,
                    "mixScaleY": _num(c.get("mixScaleY"), msx),
                    "mixShearY": _num(c.get("mixShearY"), 1.0),
                }
            )
        self._path_state = []
        for c in self.path_data:
            mx = _num(c.get("mixX"), 1.0)
            self._path_state.append(
                {
                    "position": _num(c.get("position"), 0.0),
                    "spacing": _num(c.get("spacing"), 0.0),
                    "mixRotate": _num(c.get("mixRotate"), 1.0),
                    "mixX": mx,
                    "mixY": _num(c.get("mixY"), mx),
                }
            )

    def _apply_animation(self, anim_name: str, time: float, loop: bool = True) -> None:
        compiled = self._anim_cache.get(anim_name)
        if compiled is None:
            return
        dur = compiled["duration"]
        if dur > 1e-6:
            t = (time % dur) if loop else max(0.0, min(time, dur))
        else:
            t = 0.0

        # Bone timelines
        bones = self.bones
        for bidx, tname, frames, times in compiled["bones"]:
            b = bones[bidx]
            if tname == "rotate":
                angle_key = "value" if "value" in frames[0] or "angle" not in frames[0] else "angle"
                b.rot = b.setup_rot + _eval_curve_scalar(frames, times, t, angle_key, 0.0, 0)
            elif tname == "translate":
                b.x = b.setup_x + _eval_curve_scalar(frames, times, t, "x", 0.0, 0)
                b.y = b.setup_y + _eval_curve_scalar(frames, times, t, "y", 0.0, 1)
            elif tname == "translatex":
                b.x = b.setup_x + _eval_curve_scalar(frames, times, t, "value", 0.0, 0)
            elif tname == "translatey":
                b.y = b.setup_y + _eval_curve_scalar(frames, times, t, "value", 0.0, 0)
            elif tname == "scale":
                b.sx = b.setup_sx * _eval_curve_scalar(frames, times, t, "x", 1.0, 0)
                b.sy = b.setup_sy * _eval_curve_scalar(frames, times, t, "y", 1.0, 1)
            elif tname == "scalex":
                b.sx = b.setup_sx * _eval_curve_scalar(frames, times, t, "value", 1.0, 0)
            elif tname == "scaley":
                b.sy = b.setup_sy * _eval_curve_scalar(frames, times, t, "value", 1.0, 0)
            elif tname == "shear":
                b.shx = b.setup_shx + _eval_curve_scalar(frames, times, t, "x", 0.0, 0)
                b.shy = b.setup_shy + _eval_curve_scalar(frames, times, t, "y", 0.0, 1)
            elif tname == "shearx":
                b.shx = b.setup_shx + _eval_curve_scalar(frames, times, t, "value", 0.0, 0)
            elif tname == "sheary":
                b.shy = b.setup_shy + _eval_curve_scalar(frames, times, t, "value", 0.0, 0)

        # Slot timelines
        for sidx, tname, frames, times in compiled["slots"]:
            if tname == "attachment":
                if t >= times[0]:
                    idx = bisect.bisect_right(times, t) - 1
                    self._slot_att[sidx] = frames[max(0, idx)].get("name")
            elif tname in {"rgba", "color"}:
                self._slot_rgba[sidx] = self._eval_color_track(frames, times, t, "color")
            elif tname == "rgb":
                r, g, b_c, _ = self._eval_color_track(frames, times, t, "color")
                _, _, _, a = self._slot_rgba[sidx]
                self._slot_rgba[sidx] = (r, g, b_c, a)
            elif tname == "rgba2":
                self._slot_rgba[sidx] = self._eval_color_track(frames, times, t, "light")
            elif tname == "alpha":
                r, g, b_c, _ = self._slot_rgba[sidx]
                a = _eval_curve_scalar(frames, times, t, "value", 1.0, 0)
                self._slot_rgba[sidx] = (r, g, b_c, max(0.0, min(1.0, a)))

        # IK timelines
        for cidx, frames, times in compiled["ik"]:
            st = self._ik_state[cidx]
            st["mix"] = _eval_curve_scalar(frames, times, t, "mix", 1.0, 0)
            st["softness"] = _eval_curve_scalar(frames, times, t, "softness", 0.0, 1)
            idx = max(0, bisect.bisect_right(times, t) - 1)
            f = frames[idx]
            if "bendPositive" in f:
                st["bend"] = 1 if f["bendPositive"] else -1
            if "compress" in f:
                st["compress"] = bool(f["compress"])
            if "stretch" in f:
                st["stretch"] = bool(f["stretch"])

        # Transform timelines
        for cidx, frames, times in compiled["transform"]:
            st = self._tr_state[cidx]
            st["mixRotate"] = _eval_curve_scalar(frames, times, t, "mixRotate", 1.0, 0)
            mx = _eval_curve_scalar(frames, times, t, "mixX", 1.0, 1)
            st["mixX"] = mx
            st["mixY"] = _eval_curve_scalar(frames, times, t, "mixY", mx, 2)
            msx = _eval_curve_scalar(frames, times, t, "mixScaleX", 1.0, 3)
            st["mixScaleX"] = msx
            st["mixScaleY"] = _eval_curve_scalar(frames, times, t, "mixScaleY", msx, 4)
            st["mixShearY"] = _eval_curve_scalar(frames, times, t, "mixShearY", 1.0, 5)

        # Path timelines
        for cidx, tname, frames, times in compiled["path"]:
            st = self._path_state[cidx]
            if tname == "position":
                st["position"] = _eval_curve_scalar(frames, times, t, "value", 0.0, 0)
            elif tname == "spacing":
                st["spacing"] = _eval_curve_scalar(frames, times, t, "value", 0.0, 0)
            elif tname == "mix":
                st["mixRotate"] = _eval_curve_scalar(frames, times, t, "mixRotate", 1.0, 0)
                mx = _eval_curve_scalar(frames, times, t, "mixX", 1.0, 1)
                st["mixX"] = mx
                st["mixY"] = _eval_curve_scalar(frames, times, t, "mixY", mx, 2)

        # Deform timelines
        for key, frames, times in compiled["deform"]:
            self._deforms[key] = self._eval_deform_track(frames, times, t, key)

        # Draw order timeline
        do_frames, do_times = compiled["drawOrder"]
        if do_frames and t >= do_times[0]:
            idx = max(0, bisect.bisect_right(do_times, t) - 1)
            offsets = do_frames[idx].get("offsets")
            if offsets:
                n = len(self.slots_setup)
                new_order: list[int | None] = [None] * n
                unchanged: list[int] = []
                orig_idx = 0
                for entry in offsets:
                    sidx = self.slot_index.get(str(entry["slot"]))
                    if sidx is None:
                        continue
                    while orig_idx < sidx:
                        unchanged.append(orig_idx)
                        orig_idx += 1
                    target = orig_idx + int(entry["offset"])
                    if 0 <= target < n:
                        new_order[target] = orig_idx
                    orig_idx += 1
                while orig_idx < n:
                    unchanged.append(orig_idx)
                    orig_idx += 1
                u_ptr = len(unchanged) - 1
                for k in range(n - 1, -1, -1):
                    if new_order[k] is None and u_ptr >= 0:
                        new_order[k] = unchanged[u_ptr]
                        u_ptr -= 1
                self._draw_order = [x if x is not None else i for i, x in enumerate(new_order)]

    def _eval_color_track(
        self, frames: list[dict], times: list[float], t: float, key: str
    ) -> tuple[float, float, float, float]:
        if t <= times[0]:
            return _parse_rgba(frames[0].get(key))
        if t >= times[-1]:
            return _parse_rgba(frames[-1].get(key))
        idx = max(0, bisect.bisect_right(times, t) - 1)
        f0 = frames[idx]
        f1 = frames[idx + 1]
        c0 = _parse_rgba(f0.get(key))
        if f0.get("curve") == "stepped":
            return c0
        c1 = _parse_rgba(f1.get(key))
        dt = times[idx + 1] - times[idx]
        pct = 0.0 if dt <= 1e-8 else (t - times[idx]) / dt
        return (
            c0[0] + (c1[0] - c0[0]) * pct,
            c0[1] + (c1[1] - c0[1]) * pct,
            c0[2] + (c1[2] - c0[2]) * pct,
            c0[3] + (c1[3] - c0[3]) * pct,
        )

    def _eval_deform_track(
        self, frames: list[dict], times: list[float], t: float, key: tuple[str, str]
    ) -> list[float]:
        info = self._att_cache.get(key)
        if not info:
            return []
        if info.get("weighted"):
            # Weighted deform offset length = sum(bone_count * 2)
            total = sum(len(w) * 2 for w in (info.get("weights") or []))
        else:
            total = info["vcount"] * 2
        if total <= 0:
            return []

        def _expand(frame: dict) -> list[float]:
            out = [0.0] * total
            vals = frame.get("vertices")
            if not vals:
                return out
            off = int(frame.get("offset", 0))
            end = min(total, off + len(vals))
            for k in range(off, end):
                out[k] = float(vals[k - off])
            return out

        if t <= times[0]:
            return _expand(frames[0])
        if t >= times[-1]:
            return _expand(frames[-1])
        idx = max(0, bisect.bisect_right(times, t) - 1)
        f0 = frames[idx]
        v0 = _expand(f0)
        if f0.get("curve") == "stepped":
            return v0
        v1 = _expand(frames[idx + 1])
        dt = times[idx + 1] - times[idx]
        pct = 0.0 if dt <= 1e-8 else (t - times[idx]) / dt
        return [a + (b - a) * pct for a, b in zip(v0, v1)]

    # ---- Constraint Solvers ----------------------------------------------

    def _update_subtree(self, bone_idx: int) -> None:
        bones = self.bones
        bones[bone_idx].update_world(bones)
        stack = list(self.bone_children[bone_idx])
        while stack:
            ci = stack.pop()
            bones[ci].update_world(bones)
            ch = self.bone_children[ci]
            if ch:
                stack.extend(ch)

    def _apply_transform_constraint(self, cidx: int) -> None:
        data = self.transform_data[cidx]
        st = self._tr_state[cidx]
        mix_rot = st["mixRotate"]
        mix_x = st["mixX"]
        mix_y = st["mixY"]
        mix_sx = st["mixScaleX"]
        mix_sy = st["mixScaleY"]
        mix_shy = st["mixShearY"]
        if not (mix_rot or mix_x or mix_y or mix_sx or mix_sy or mix_shy):
            return

        t_idx = self.bone_index.get(str(data["target"]))
        if t_idx is None:
            return
        target = self.bones[t_idx]
        local = bool(data.get("local", False))
        relative = bool(data.get("relative", False))
        off_rot = _num(data.get("rotation"), 0.0)
        off_x = _num(data.get("x"), 0.0)
        off_y = _num(data.get("y"), 0.0)
        off_sx = _num(data.get("scaleX"), 0.0)
        off_sy = _num(data.get("scaleY"), 0.0)
        off_shy = _num(data.get("shearY"), 0.0)

        ta, tb, tc, td = target.a, target.b, target.c, target.d
        deg_rad_reflect = DEG_TO_RAD if (ta * td - tb * tc > 0) else -DEG_TO_RAD
        off_rot_rad = off_rot * deg_rad_reflect
        off_shy_rad = off_shy * deg_rad_reflect

        for bname in data.get("bones") or []:
            bidx = self.bone_index.get(str(bname))
            if bidx is None:
                continue
            bone = self.bones[bidx]
            if local:
                if relative:
                    if mix_rot:
                        bone.rot += (target.rot + off_rot) * mix_rot
                    if mix_x:
                        bone.x += (target.x + off_x) * mix_x
                    if mix_y:
                        bone.y += (target.y + off_y) * mix_y
                    if mix_sx:
                        bone.sx *= ((target.sx - 1.0 + off_sx) * mix_sx) + 1.0
                    if mix_sy:
                        bone.sy *= ((target.sy - 1.0 + off_sy) * mix_sy) + 1.0
                    if mix_shy:
                        bone.shy += (target.shy + off_shy) * mix_shy
                else:
                    if mix_rot:
                        r = target.rot - bone.rot + off_rot
                        r -= (16384 - int(16384.499999999996 - r / 360.0)) * 360.0
                        bone.rot += r * mix_rot
                    if mix_x:
                        bone.x += (target.x - bone.x + off_x) * mix_x
                    if mix_y:
                        bone.y += (target.y - bone.y + off_y) * mix_y
                    if mix_sx:
                        bone.sx += (target.sx - bone.sx + off_sx) * mix_sx
                    if mix_sy:
                        bone.sy += (target.sy - bone.sy + off_sy) * mix_sy
                    if mix_shy:
                        bone.shy += (target.shy - bone.shy + off_shy) * mix_shy
                self._update_subtree(bidx)
            else:
                if mix_rot:
                    a, b_m, c, d = bone.a, bone.b, bone.c, bone.d
                    if relative:
                        r = math.atan2(tc, ta) + off_rot_rad
                    else:
                        r = math.atan2(tc, ta) - math.atan2(c, a) + off_rot_rad
                    if r > math.pi:
                        r -= TWO_PI
                    elif r < -math.pi:
                        r += TWO_PI
                    r *= mix_rot
                    cos_r, sin_r = math.cos(r), math.sin(r)
                    bone.a = cos_r * a - sin_r * c
                    bone.b = cos_r * b_m - sin_r * d
                    bone.c = sin_r * a + cos_r * c
                    bone.d = sin_r * b_m + cos_r * d

                if mix_x or mix_y:
                    tx = ta * off_x + tb * off_y + target.wx
                    ty = tc * off_x + td * off_y + target.wy
                    if relative:
                        bone.wx += tx * mix_x
                        bone.wy += ty * mix_y
                    else:
                        bone.wx += (tx - bone.wx) * mix_x
                        bone.wy += (ty - bone.wy) * mix_y

                if mix_sx:
                    s = math.hypot(bone.a, bone.c)
                    ts = math.hypot(ta, tc)
                    if relative:
                        s = (ts - 1.0 + off_sx) * mix_sx + 1.0
                    elif s > 0.00001:
                        s = (s + (ts - s + off_sx) * mix_sx) / s
                    else:
                        s = 1.0
                    bone.a *= s
                    bone.c *= s

                if mix_sy:
                    s = math.hypot(bone.b, bone.d)
                    ts = math.hypot(tb, td)
                    if relative:
                        s = (ts - 1.0 + off_sy) * mix_sy + 1.0
                    elif s > 0.00001:
                        s = (s + (ts - s + off_sy) * mix_sy) / s
                    else:
                        s = 1.0
                    bone.b *= s
                    bone.d *= s

                if mix_shy:
                    b_m, d = bone.b, bone.d
                    by = math.atan2(d, b_m)
                    if relative:
                        r = math.atan2(td, tb) - math.atan2(tc, ta)
                    else:
                        r = math.atan2(td, tb) - math.atan2(tc, ta) - (by - math.atan2(bone.c, bone.a))
                    if r > math.pi:
                        r -= TWO_PI
                    elif r < -math.pi:
                        r += TWO_PI
                    r = by + (r + off_shy_rad) * mix_shy
                    s = math.hypot(b_m, d)
                    bone.b = math.cos(r) * s
                    bone.d = math.sin(r) * s

                for ci in self.bone_children[bidx]:
                    self._update_subtree(ci)

    def _apply_ik_constraint(self, cidx: int) -> None:
        data = self.ik_data[cidx]
        st = self._ik_state[cidx]
        alpha = st["mix"]
        if alpha <= 0.0:
            return
        t_idx = self.bone_index.get(str(data["target"]))
        if t_idx is None:
            return
        target = self.bones[t_idx]
        bnames = data.get("bones") or []
        b_indices = [self.bone_index[str(n)] for n in bnames if str(n) in self.bone_index]
        if not b_indices:
            return

        if len(b_indices) == 1:
            bone = self.bones[b_indices[0]]
            pa = self.bones[bone.parent] if bone.parent >= 0 else None
            dx = target.wx - bone.wx
            dy = target.wy - bone.wy
            cur_len_scale = math.hypot(bone.a, bone.c)
            if cur_len_scale < 1e-8:
                return
            cur_ang = math.atan2(bone.c, bone.a)
            tgt_ang = math.atan2(dy, dx)
            sign = 1.0
            if pa is not None and bone.inherit in ("normal", "noScale"):
                if (pa.a * pa.d - pa.b * pa.c) < 0.0:
                    sign = -1.0
            rot_ik = (tgt_ang - cur_ang) * RAD_TO_DEG * sign
            rot_ik -= (16384 - int(16384.499999999996 - rot_ik / 360.0)) * 360.0
            bone.rot += rot_ik * alpha
            if (st["compress"] or st["stretch"]) and bone.length > 0.0001:
                dist = math.hypot(dx, dy)
                s = dist / (bone.length * cur_len_scale)
                if (st["compress"] and s < 1.0) or (st["stretch"] and s > 1.0):
                    factor = 1.0 + (s - 1.0) * alpha
                    bone.sx *= factor
                    if st["uniform"]:
                        bone.sy *= factor
            self._update_subtree(b_indices[0])
            return

        # 2-bone IK
        parent = self.bones[b_indices[0]]
        child = self.bones[b_indices[1]]
        bend = st["bend"]
        px, py = parent.x, parent.y
        cx, cy = child.x, child.y
        pp = self.bones[parent.parent] if parent.parent >= 0 else None
        if pp is not None:
            det = pp.a * pp.d - pp.b * pp.c
            if abs(det) < 1e-8:
                return
            inv = 1.0 / det
            tx = ((target.wx - pp.wx) * pp.d - (target.wy - pp.wy) * pp.b) * inv - px
            ty = ((target.wy - pp.wy) * pp.a - (target.wx - pp.wx) * pp.c) * inv - py
        else:
            tx = target.wx - px
            ty = target.wy - py

        l1 = math.hypot(cx * parent.sx, cy * parent.sy)
        l2 = child.length * child.sx
        if l1 < 1e-5 or l2 < 1e-5:
            return
        dd = tx * tx + ty * ty
        d = math.sqrt(dd)
        if d < 1e-5:
            return
        cos_a2 = (dd - l1 * l1 - l2 * l2) / (2.0 * l1 * l2)
        cos_a2 = max(-1.0, min(1.0, cos_a2))
        a2 = math.acos(cos_a2) * bend
        a1 = math.atan2(ty, tx) - math.atan2(l2 * math.sin(a2), l1 + l2 * math.cos(a2))

        id_a1 = math.atan2(cy, cx)
        r1 = (a1 - id_a1) * RAD_TO_DEG - parent.rot
        r1 -= (16384 - int(16384.499999999996 - r1 / 360.0)) * 360.0
        r2 = (a2 + id_a1) * RAD_TO_DEG - child.rot
        r2 -= (16384 - int(16384.499999999996 - r2 / 360.0)) * 360.0
        parent.rot += r1 * alpha
        child.rot += r2 * alpha
        self._update_subtree(b_indices[0])

    def _compute_world_vertices(
        self, info: dict, slot_bone: _BoneState, deform: list[float] | None
    ) -> list[float]:
        """Compute flat [x0, y0, x1, y1, ...] world coordinates for mesh/path/clipping."""
        bones = self.bones
        vcount = info["vcount"]
        if not info["weighted"]:
            raw = info["vertices"]
            a, b, c, d, wx, wy = (
                slot_bone.a,
                slot_bone.b,
                slot_bone.c,
                slot_bone.d,
                slot_bone.wx,
                slot_bone.wy,
            )
            out = [0.0] * (vcount * 2)
            if deform and len(deform) >= vcount * 2:
                for i in range(0, vcount * 2, 2):
                    vx = raw[i] + deform[i]
                    vy = raw[i + 1] + deform[i + 1]
                    out[i] = vx * a + vy * b + wx
                    out[i + 1] = vx * c + vy * d + wy
            else:
                for i in range(0, vcount * 2, 2):
                    vx = raw[i]
                    vy = raw[i + 1]
                    out[i] = vx * a + vy * b + wx
                    out[i + 1] = vx * c + vy * d + wy
            return out

        weights = info["weights"] or []
        out = [0.0] * (len(weights) * 2)
        if deform:
            d_idx = 0
            d_len = len(deform)
            for vi, entries in enumerate(weights):
                wx_sum = 0.0
                wy_sum = 0.0
                for bidx, lx, ly, w in entries:
                    if d_idx + 1 < d_len:
                        lx += deform[d_idx]
                        ly += deform[d_idx + 1]
                    d_idx += 2
                    bn = bones[bidx]
                    wx_sum += (lx * bn.a + ly * bn.b + bn.wx) * w
                    wy_sum += (lx * bn.c + ly * bn.d + bn.wy) * w
                out[vi * 2] = wx_sum
                out[vi * 2 + 1] = wy_sum
        else:
            for vi, entries in enumerate(weights):
                wx_sum = 0.0
                wy_sum = 0.0
                for bidx, lx, ly, w in entries:
                    bn = bones[bidx]
                    wx_sum += (lx * bn.a + ly * bn.b + bn.wx) * w
                    wy_sum += (lx * bn.c + ly * bn.d + bn.wy) * w
                out[vi * 2] = wx_sum
                out[vi * 2 + 1] = wy_sum
        return out

    def _apply_path_constraint(self, cidx: int) -> None:
        data = self.path_data[cidx]
        st = self._path_state[cidx]
        mix_rot = st["mixRotate"]
        mix_x = st["mixX"]
        mix_y = st["mixY"]
        if not (mix_rot or mix_x or mix_y):
            return
        t_slot_name = str(data.get("target") or "")
        t_sidx = self.slot_index.get(t_slot_name)
        if t_sidx is None:
            return
        att_name = self._slot_att[t_sidx]
        if not att_name:
            return
        info = self._att_cache.get((t_slot_name, att_name))
        if not info or info.get("type") != "path":
            return

        slot_bone = self.bones[self.slot_bone_idx[t_sidx]]
        world = self._compute_world_vertices(
            info, slot_bone, self._deforms.get((t_slot_name, att_name))
        )
        n_verts = len(world) // 2
        if n_verts < 4:
            return

        closed = bool(info.get("closed", False))
        # Build cubic Bezier segments from Spine path vertices:
        # Vertex layout: [in0, knot0, out0, in1, knot1, out1, ...]
        # Segment k goes from knot k (index 3k+1) -> out k (3k+2) -> in k+1 (3k+3) -> knot k+1 (3k+4)
        curve_count = n_verts // 3 if closed else (n_verts // 3) - 1
        if curve_count <= 0:
            return

        segments: list[tuple[float, float, float, float, float, float, float, float]] = []
        for k in range(curve_count):
            i0 = (k * 3 + 1) % n_verts
            i1 = (k * 3 + 2) % n_verts
            i2 = ((k + 1) * 3) % n_verts
            i3 = ((k + 1) * 3 + 1) % n_verts
            segments.append(
                (
                    world[i0 * 2],
                    world[i0 * 2 + 1],
                    world[i1 * 2],
                    world[i1 * 2 + 1],
                    world[i2 * 2],
                    world[i2 * 2 + 1],
                    world[i3 * 2],
                    world[i3 * 2 + 1],
                )
            )

        # Sample polyline along all segments for uniform arc-length lookup
        steps_per_seg = 12
        pts_x: list[float] = []
        pts_y: list[float] = []
        cum_len: list[float] = []
        total_len = 0.0
        for seg_idx, (x0, y0, x1, y1, x2, y2, x3, y3) in enumerate(segments):
            start_s = 0 if seg_idx == 0 else 1
            for s_i in range(start_s, steps_per_seg + 1):
                u = s_i / steps_per_seg
                inv = 1.0 - u
                px = (
                    inv * inv * inv * x0
                    + 3.0 * inv * inv * u * x1
                    + 3.0 * inv * u * u * x2
                    + u * u * u * x3
                )
                py = (
                    inv * inv * inv * y0
                    + 3.0 * inv * inv * u * y1
                    + 3.0 * inv * u * u * y2
                    + u * u * u * y3
                )
                if pts_x:
                    total_len += math.hypot(px - pts_x[-1], py - pts_y[-1])
                pts_x.append(px)
                pts_y.append(py)
                cum_len.append(total_len)

        if total_len < 1e-5:
            return

        def _sample_at_dist(dist: float) -> tuple[float, float, float]:
            if closed:
                dist = dist % total_len
            else:
                if dist <= 0.0:
                    ang = math.atan2(pts_y[1] - pts_y[0], pts_x[1] - pts_x[0])
                    return (
                        pts_x[0] + math.cos(ang) * dist,
                        pts_y[0] + math.sin(ang) * dist,
                        ang,
                    )
                if dist >= total_len:
                    ang = math.atan2(pts_y[-1] - pts_y[-2], pts_x[-1] - pts_x[-2])
                    extra = dist - total_len
                    return (
                        pts_x[-1] + math.cos(ang) * extra,
                        pts_y[-1] + math.sin(ang) * extra,
                        ang,
                    )
            idx = bisect.bisect_right(cum_len, dist) - 1
            idx = max(0, min(idx, len(cum_len) - 2))
            seg_d = cum_len[idx + 1] - cum_len[idx]
            frac = 0.0 if seg_d < 1e-8 else (dist - cum_len[idx]) / seg_d
            px = pts_x[idx] + (pts_x[idx + 1] - pts_x[idx]) * frac
            py = pts_y[idx] + (pts_y[idx + 1] - pts_y[idx]) * frac
            ang = math.atan2(pts_y[idx + 1] - pts_y[idx], pts_x[idx + 1] - pts_x[idx])
            return px, py, ang

        pos_mode = str(data.get("positionMode") or "percent").casefold()
        space_mode = str(data.get("spacingMode") or "length").casefold()
        rot_mode = str(data.get("rotateMode") or "tangent").casefold()
        off_rot = _num(data.get("rotation"), 0.0) * DEG_TO_RAD

        pos = st["position"] * total_len if pos_mode == "percent" else st["position"]
        spacing = st["spacing"]
        if space_mode == "percent":
            spacing *= total_len

        b_indices = [
            self.bone_index[str(n)]
            for n in (data.get("bones") or [])
            if str(n) in self.bone_index
        ]
        if not b_indices:
            return

        cur_dist = pos
        for bi, bidx in enumerate(b_indices):
            bone = self.bones[bidx]
            if bi > 0:
                if space_mode == "length":
                    prev_b = self.bones[b_indices[bi - 1]]
                    cur_dist += prev_b.length * math.hypot(prev_b.a, prev_b.c) + spacing
                else:
                    cur_dist += spacing
            px, py, ang = _sample_at_dist(cur_dist)
            bone.wx += (px - bone.wx) * mix_x
            bone.wy += (py - bone.wy) * mix_y
            if mix_rot:
                if rot_mode == "chain" or rot_mode == "chainscale":
                    blen = bone.length * math.hypot(bone.a, bone.c)
                    nx, ny, _ = _sample_at_dist(cur_dist + max(blen, 1.0))
                    ang = math.atan2(ny - py, nx - px)
                cur_ang = math.atan2(bone.c, bone.a)
                dr = ang + off_rot - cur_ang
                if dr > math.pi:
                    dr -= TWO_PI
                elif dr < -math.pi:
                    dr += TWO_PI
                dr *= mix_rot
                cos_r, sin_r = math.cos(dr), math.sin(dr)
                a, b_m, c, d = bone.a, bone.b, bone.c, bone.d
                bone.a = cos_r * a - sin_r * c
                bone.b = cos_r * b_m - sin_r * d
                bone.c = sin_r * a + cos_r * c
                bone.d = sin_r * b_m + cos_r * d
            for ci in self.bone_children[bidx]:
                self._update_subtree(ci)

    # ---- Frame Evaluation ------------------------------------------------

    def evaluate_frame(
        self,
        anim_name: str | None = None,
        time: float = 0.0,
        loop: bool = True,
        allowed_slots: set[str] | None = None,
    ) -> EvaluatedFrame:
        self._reset_to_setup()
        if anim_name and anim_name in self._anim_cache:
            self._apply_animation(anim_name, time, loop=loop)

        # Update bone world transforms in parent-before-child order
        bones = self.bones
        for b in bones:
            b.update_world(bones)

        # Apply constraints in Spine order
        for _order, kind, cidx in self.ordered_constraints:
            if kind == "ik":
                self._apply_ik_constraint(cidx)
            elif kind == "transform":
                self._apply_transform_constraint(cidx)
            elif kind == "path":
                self._apply_path_constraint(cidx)

        # Collect visible draw items in draw order
        draw_items: list[DrawItem] = []
        min_x = float("inf")
        min_y = float("inf")
        max_x = float("-inf")
        max_y = float("-inf")

        active_clip_end = -1
        for sidx in self._draw_order:
            sname = str(self.slots_setup[sidx]["name"])
            att_name = self._slot_att[sidx]
            if att_name:
                info = self._att_cache.get((sname, att_name))
                if info is not None:
                    itype = info["type"]
                    slot_bone = bones[self.slot_bone_idx[sidx]]
                    if itype == "clipping":
                        verts = self._compute_world_vertices(
                            info, slot_bone, self._deforms.get((sname, att_name))
                        )
                        if len(verts) >= 6:
                            draw_items.append(DrawItem(kind="clip_start", vertices=verts))
                            active_clip_end = info["end_slot"]
                    elif itype in {"region", "mesh"}:
                        if allowed_slots is not None and sname not in allowed_slots:
                            pass
                        else:
                            sr, sg, sb, sa = self._slot_rgba[sidx]
                            ar, ag, ab, aa = info["rgba"]
                            fa = sa * aa
                            if fa > 0.002:
                                fr, fg, fb = sr * ar, sg * ag, sb * ab
                                if itype == "region":
                                    a_m, b_m, c_m, d_m, wx, wy = (
                                        slot_bone.a,
                                        slot_bone.b,
                                        slot_bone.c,
                                        slot_bone.d,
                                        slot_bone.wx,
                                        slot_bone.wy,
                                    )
                                    verts = []
                                    for lx, ly in info["local_pts"]:
                                        vx = lx * a_m + ly * b_m + wx
                                        vy = lx * c_m + ly * d_m + wy
                                        verts.extend((vx, vy))
                                else:
                                    verts = self._compute_world_vertices(
                                        info, slot_bone, self._deforms.get((sname, att_name))
                                    )
                                if verts:
                                    for j in range(0, len(verts), 2):
                                        vx = verts[j]
                                        vy = verts[j + 1]
                                        if vx < min_x:
                                            min_x = vx
                                        if vx > max_x:
                                            max_x = vx
                                        if vy < min_y:
                                            min_y = vy
                                        if vy > max_y:
                                            max_y = vy
                                    draw_items.append(
                                        DrawItem(
                                            kind="mesh",
                                            page_index=info["page_index"],
                                            blend=self.slot_blend[sidx],
                                            r=fr,
                                            g=fg,
                                            b=fb,
                                            a=fa,
                                            vertices=verts,
                                            uvs=info["atlas_uvs"],
                                            uvs_arr=info["atlas_uvs_arr"],
                                            triangles=info["triangles"],
                                            triangles_arr=info["triangles_arr"],
                                            region_name=info["region_name"],
                                            raw_uvs=info["raw_uvs"],
                                            slot_name=sname,
                                        )
                                    )
            if active_clip_end == sidx:
                draw_items.append(DrawItem(kind="clip_end"))
                active_clip_end = -1

        if active_clip_end >= 0:
            draw_items.append(DrawItem(kind="clip_end"))

        if min_x > max_x:
            min_x = min_y = -100.0
            max_x = max_y = 100.0

        return EvaluatedFrame(
            draw_items=draw_items,
            min_x=min_x,
            min_y=min_y,
            max_x=max_x,
            max_y=max_y,
        )
