#!/usr/bin/env python3
"""Import, preview, deploy, and restore external Spine character packages."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from PIL import Image, ImageChops

from adapter_registry import AdapterRecord, AdapterRegistry
from bazaar_skin_manager import (
    DEFAULT_RUNTIME,
    GameInstall,
    existing_install_record,
    install_many,
    manager_root,
    uninstall,
)


UNITY_VERSION = "6000.3.11f1"
STATE_ROOT = Path(
    os.environ.get(
        "BAZAAR_SPINE_MANAGER_HOME",
        str(manager_root().parent / "spine-manager"),
    )
)
WORKSPACE_ROOT = STATE_ROOT / "workspace"
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_EXTRACTED_BYTES = 512 * 1024 * 1024
LOGGER = logging.getLogger("bazaar_spine_manager.core")
ProgressCallback = Callable[[str], None]
TARGET_SPINE_VERSION = "4.2.43"
CONVERTIBLE_SPINE_VERSIONS = ("3.5", "3.6", "3.7", "3.8", "4.0", "4.1")
SPINE_CONVERTER_VERSION = "v3.8"
SPINE_CONVERTER_NAME = "SpineSkeletonDataConverter.exe"
SPINE_BUNDLE_CACHE_VERSION = "v6-orig-cache-prefix-fix"
SPINE_BUNDLE_CACHE_MAX_ENTRIES = 32
SPINE_BUNDLE_CACHE_MAX_BYTES = 3 * 1024 * 1024 * 1024
_ORIG_SPINE_FILES = ("orig.skel", "orig.atlas", "orig.png", "meta.json")


@contextmanager
def _stage(progress: ProgressCallback | None, label: str) -> Iterator[None]:
    started = time.perf_counter()
    stopped = threading.Event()

    def heartbeat() -> None:
        while not stopped.wait(15):
            LOGGER.info(
                "stage_heartbeat label=%s elapsed_seconds=%.3f",
                label,
                time.perf_counter() - started,
            )

    LOGGER.info("stage_start label=%s", label)
    if progress:
        progress(f"{label}…")
    threading.Thread(
        target=heartbeat,
        name="spine-manager-log-heartbeat",
        daemon=True,
    ).start()
    try:
        yield
    except Exception:
        stopped.set()
        LOGGER.exception(
            "stage_failed label=%s elapsed_seconds=%.3f",
            label,
            time.perf_counter() - started,
        )
        raise
    stopped.set()
    elapsed = time.perf_counter() - started
    LOGGER.info("stage_complete label=%s elapsed_seconds=%.3f", label, elapsed)
    if progress:
        progress(f"{label}完成（{elapsed:.1f} 秒）")


@dataclass(frozen=True)
class SpineBundleContract:
    bundle_relative: str
    unity_version: str
    supported_original_sha256: tuple[str, ...]
    prefix: str | None = None


@dataclass(frozen=True)
class SpineTarget:
    adapter_id: str
    hero: str
    skin: str
    prefix: str
    bundle_relative: str
    unity_version: str
    supported_original_sha256: tuple[str, ...]
    supported_builds: tuple[str, ...]
    additional_bundles: tuple[SpineBundleContract, ...] = ()


@dataclass(frozen=True)
class SpinePackage:
    root: Path
    json_path: Path
    atlas_path: Path
    texture_path: Path
    version: str
    animations: tuple[str, ...]
    skins: tuple[str, ...]
    atlas_scale: float
    width: int
    height: int
    source_version: str | None = None


@dataclass(frozen=True)
class SpinePlacement:
    animation: str
    root_x_offset: float = 0.0
    root_y_offset: float = 100.0
    scale_multiplier: float = 1.0
    preview_x: float = 0.0
    preview_y: float = -180.0
    preview_scale: float = 1.0


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bundle_crc32(environment) -> int:
    checksum = 0
    for node in environment.file.files.values():
        data = node.reader.bytes if hasattr(node, "reader") else node.bytes
        checksum = zlib.crc32(data, checksum)
    return checksum & 0xFFFFFFFF


def _single(items: list, description: str):
    if len(items) != 1:
        raise RuntimeError(f"Expected one {description}; found {len(items)}.")
    return items[0]


def _safe_extract(archive: Path, destination: Path) -> None:
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("Spine archive exceeds the compressed size limit.")
    declared = 0
    written_total = 0
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as source:
        entries: list[tuple[zipfile.ZipInfo, Path]] = []
        for info in source.infolist():
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ValueError(f"Archive contains a symlink entry: {info.filename}")
            declared += max(0, int(info.file_size))
            if declared > MAX_EXTRACTED_BYTES:
                raise ValueError("Spine archive exceeds the extraction size limit.")
            normalized = info.filename.replace("\\", "/")
            if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
                raise ValueError(f"Unsafe archive path: {info.filename}")
            target = (destination / normalized).resolve()
            if target != destination and destination not in target.parents:
                raise ValueError(f"Unsafe archive path: {info.filename}")
            entries.append((info, target))
        for info, target in entries:
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(info, "r") as src_f, target.open("wb") as dst_f:
                while True:
                    chunk = src_f.read(65536)
                    if not chunk:
                        break
                    written_total += len(chunk)
                    if written_total > MAX_EXTRACTED_BYTES:
                        raise ValueError("Spine archive exceeds the extraction size limit.")
                    dst_f.write(chunk)


def atlas_scale(text: str) -> float:
    for line in text.splitlines()[:12]:
        if line.startswith("scale:"):
            return float(line.split(":", 1)[1])
    return 1.0


from paths import spine_converter_path as _lite_spine_converter_path


def _spine_converter_path() -> Path:
    configured = os.environ.get("BAZAAR_SPINE_CONVERTER")
    if configured:
        candidate = Path(configured).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Spine converter does not exist: {candidate}")
    candidate = _lite_spine_converter_path()
    if candidate.is_file():
        return candidate
    raise RuntimeError(
        "缺少 Spine 旧版本转换模块。请使用完整发布版，或通过 "
        "BAZAAR_SPINE_CONVERTER 指定 SpineSkeletonDataConverter.exe。"
    )


def _convert_spine_json(source: Path, output: Path) -> dict:
    converter = _spine_converter_path()
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [str(converter), str(source), str(output), "-v", TARGET_SPINE_VERSION]
    LOGGER.info(
        "spine_conversion_start converter=%s source=%s output=%s target=%s",
        converter,
        source,
        output,
        TARGET_SPINE_VERSION,
    )
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Spine 旧版本转换超时。") from error
    output_text = "\n".join(
        item.strip() for item in (completed.stdout, completed.stderr) if item.strip()
    )
    if completed.returncode != 0 or not output.is_file():
        raise RuntimeError(
            f"Spine 旧版本转换失败（退出码 {completed.returncode}）。"
            + (f"\n{output_text}" if output_text else "")
        )
    if output.stat().st_size > MAX_EXTRACTED_BYTES:
        output.unlink(missing_ok=True)
        raise RuntimeError("Spine 转换结果超过安全大小限制。")
    try:
        payload = json.loads(output.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        output.unlink(missing_ok=True)
        raise RuntimeError("Spine 转换器输出的 JSON 无法读取。") from error
    converted_version = str((payload.get("skeleton") or {}).get("spine") or "")
    if not converted_version.startswith("4.2"):
        output.unlink(missing_ok=True)
        raise RuntimeError(
            f"Spine 转换器输出版本异常：{converted_version or '未知'}。"
        )
    LOGGER.info(
        "spine_conversion_complete target=%s output_bytes=%s details=%s",
        converted_version,
        output.stat().st_size,
        output_text,
    )
    return payload


@dataclass(frozen=True)
class _AtlasPage:
    name: str
    lines: tuple[str, ...]
    metadata_end: int


def _atlas_pages(text: str) -> tuple[_AtlasPage, ...]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("The Spine atlas is empty.")
    pages = []
    for block in re.split(r"\n[ \t]*\n+", normalized):
        lines = tuple(block.splitlines())
        if not lines or not lines[0].strip():
            continue
        metadata_end = 1
        while metadata_end < len(lines) and ":" in lines[metadata_end]:
            metadata_end += 1
        pages.append(_AtlasPage(lines[0].strip(), lines, metadata_end))
    if not pages:
        raise ValueError("The Spine atlas contains no texture pages.")
    return tuple(pages)


def _resolve_atlas_texture(atlas_path: Path, page_name: str) -> Path:
    page_root = atlas_path.parent.resolve()
    direct = (page_root / page_name.replace("\\", "/")).resolve()
    if direct != page_root and page_root not in direct.parents:
        raise ValueError(f"Unsafe atlas texture page path: {page_name}")
    if direct.is_file():
        return direct
    expected = page_name.replace("\\", "/").casefold()
    candidates = [
        path
        for path in atlas_path.parent.rglob("*.png")
        if path.relative_to(atlas_path.parent).as_posix().casefold() == expected
    ]
    if not candidates:
        candidates = [
            path
            for path in atlas_path.parent.rglob("*.png")
            if path.name.casefold() == Path(page_name).name.casefold()
        ]
    return _single(candidates, f"atlas texture page {page_name!r}")


def _normalize_atlas_pages(atlas_path: Path, destination: Path) -> tuple[Path, Path, str]:
    atlas_text = atlas_path.read_text(encoding="utf-8-sig")
    pages = _atlas_pages(atlas_text)
    textures = tuple(_resolve_atlas_texture(atlas_path, page.name) for page in pages)
    scales = tuple(atlas_scale("\n".join(page.lines)) for page in pages)
    if any(abs(scale - scales[0]) > 1e-9 for scale in scales[1:]):
        raise ValueError("All pages in a multi-page Spine atlas must use the same scale.")
    if len(pages) == 1:
        return atlas_path, textures[0], atlas_text

    images = []
    try:
        for texture in textures:
            with Image.open(texture) as source:
                images.append(source.convert("RGBA"))
        width = max(image.width for image in images)
        height = sum(image.height for image in images)
        if width > 8192 or height > 8192:
            raise ValueError(
                f"Merged Spine atlas would be {width}×{height}; the supported limit is 8192×8192."
            )
        merged = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        output_blocks = []
        y_offset = 0
        bounds_pattern = re.compile(
            r"^(?P<prefix>\s*bounds\s*:\s*)(?P<x>-?\d+)\s*,\s*(?P<y>-?\d+)\s*,\s*"
            r"(?P<width>\d+)\s*,\s*(?P<height>\d+)(?P<suffix>\s*)$"
        )
        for index, (page, image) in enumerate(zip(pages, images)):
            merged.paste(image, (0, y_offset))
            lines = list(page.lines)
            if index == 0:
                lines[0] = "atlas.png"
                size_index = next(
                    (
                        line_index
                        for line_index in range(1, page.metadata_end)
                        if lines[line_index].strip().casefold().startswith("size:")
                    ),
                    None,
                )
                if size_index is None:
                    lines.insert(1, f"size:{width},{height}")
                else:
                    lines[size_index] = f"size:{width},{height}"
                output_blocks.append(lines)
            else:
                output_blocks.append(list(lines[page.metadata_end :]))
            region_lines = output_blocks[-1]
            for line_index, line in enumerate(region_lines):
                match = bounds_pattern.match(line)
                if match:
                    region_lines[line_index] = (
                        f"{match.group('prefix')}{match.group('x')},"
                        f"{int(match.group('y')) + y_offset},"
                        f"{match.group('width')},{match.group('height')}{match.group('suffix')}"
                    )
            y_offset += image.height

        destination.mkdir(parents=True, exist_ok=True)
        normalized_texture = destination / "atlas.png"
        normalized_atlas = destination / "atlas.atlas"
        merged.save(normalized_texture)
        normalized_text = "\n".join(
            line for block in output_blocks for line in block
        ) + "\n"
        normalized_atlas.write_text(normalized_text, encoding="utf-8")
        LOGGER.info(
            "atlas_pages_merged pages=%s width=%s height=%s sources=%s",
            len(pages),
            width,
            height,
            [path.name for path in textures],
        )
        return normalized_atlas, normalized_texture, normalized_text
    finally:
        for image in images:
            image.close()


def import_spine_package(source: Path, workspace: Path = WORKSPACE_ROOT) -> SpinePackage:
    source = source.resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    workspace = workspace.resolve()
    staging = workspace.with_name(workspace.name + ".staging").resolve()
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    if source.is_file() and source.suffix.casefold() == ".zip":
        _safe_extract(source, staging)
    elif source.is_dir():
        shutil.copytree(source, staging, dirs_exist_ok=True)
    else:
        raise ValueError("Import a ZIP archive or extracted Spine directory.")

    json_paths = sorted(staging.rglob("*.json"))
    atlas_paths = sorted(staging.rglob("*.atlas"))
    json_path = _single(json_paths, "Spine JSON file")
    atlas_path = _single(atlas_paths, "Spine atlas file")
    payload = json.loads(json_path.read_text(encoding="utf-8-sig"))
    skeleton = payload.get("skeleton") or {}
    version = str(skeleton.get("spine") or "")
    source_version = None
    if version.startswith(CONVERTIBLE_SPINE_VERSIONS):
        source_version = version
        converted_path = staging / "normalized" / "skeleton.json"
        payload = _convert_spine_json(json_path, converted_path)
        json_path.unlink()
        json_path = converted_path
        version = str((payload.get("skeleton") or {}).get("spine") or "")
        LOGGER.info(
            "spine_package_converted source_version=%s target_version=%s",
            source_version,
            version,
        )
    elif not version.startswith("4.2"):
        raise ValueError(
            "版本不兼容，请使用 Spine 3.5–3.8、4.0、4.1 或 4.2 的资源"
            f"（检测到：{version or '未知'}）。"
        )
    skins = tuple(
        str(item.get("name"))
        for item in payload.get("skins") or []
        if isinstance(item, dict) and item.get("name")
    )
    if "default" not in skins:
        raise ValueError("The package must contain a default skin.")
    animations = tuple(str(name) for name in (payload.get("animations") or {}))
    if not animations:
        raise ValueError("The package contains no Spine animations.")
    atlas_path, texture_path, atlas_text = _normalize_atlas_pages(
        atlas_path, staging / "normalized"
    )
    with Image.open(texture_path) as image:
        width, height = image.size

    shutil.rmtree(workspace, ignore_errors=True)
    os.replace(staging, workspace)
    return SpinePackage(
        root=workspace,
        json_path=workspace / json_path.relative_to(staging),
        atlas_path=workspace / atlas_path.relative_to(staging),
        texture_path=workspace / texture_path.relative_to(staging),
        version=version,
        animations=animations,
        skins=skins,
        atlas_scale=atlas_scale(atlas_text),
        width=width,
        height=height,
        source_version=source_version,
    )


def targets(registry: AdapterRegistry | None = None) -> tuple[SpineTarget, ...]:
    records = (registry or AdapterRegistry.load()).records
    resolved = []
    for record in records:
        target = _target_from_adapter(record)
        if target is not None:
            resolved.append(target)
    return tuple(resolved)


def target_for_adapter_id(
    adapter_id: str,
    registry: AdapterRegistry | None = None,
) -> SpineTarget | None:
    reg = registry or AdapterRegistry.load()
    record = reg.find_by_id(str(adapter_id or "").strip())
    if record is None:
        return None
    return _target_from_adapter(record)


def _target_from_adapter(record: AdapterRecord) -> SpineTarget | None:
    primary_deployments = []
    all_deployments = []
    for slot in record.payload.get("visual_replacements") or []:
        deployment = slot.get("deployment") or {}
        target = str(deployment.get("target") or "")
        if Path(target).name.startswith("skin_") and target.endswith("_assets_all.bundle"):
            primary_deployments.append(deployment)
            all_deployments.append(deployment)
        for additional in slot.get("additional_deployments") or []:
            additional_target = str(additional.get("target") or "")
            if (
                Path(additional_target).name.startswith("skin_")
                and additional_target.endswith("_assets_all.bundle")
            ):
                all_deployments.append(additional)
    primary_unique = {
        str(item["target"]): item for item in primary_deployments
    }
    if len(primary_unique) != 1:
        return None
    deployment = next(iter(primary_unique.values()))
    all_unique = {str(item["target"]): item for item in all_deployments}
    prefix_token = record.skin_name_contains
    prefix = prefix_token if prefix_token.startswith("Skin_") else "Skin_" + prefix_token
    additional_bundles = tuple(
        SpineBundleContract(
            bundle_relative=str(item["target"]).replace("/", os.sep),
            unity_version=str(item.get("unity_version") or UNITY_VERSION),
            supported_original_sha256=tuple(
                str(value).casefold()
                for value in item.get("supported_original_sha256") or []
            ),
        )
        for key, item in sorted(all_unique.items())
        if key != str(deployment["target"])
    )
    return SpineTarget(
        adapter_id=record.adapter_id,
        hero=record.hero,
        skin=record.skin,
        prefix=prefix,
        bundle_relative=str(deployment["target"]).replace("/", os.sep),
        unity_version=str(deployment.get("unity_version") or UNITY_VERSION),
        supported_original_sha256=tuple(
            str(value).casefold()
            for value in deployment.get("supported_original_sha256") or []
        ),
        supported_builds=record.supported_builds,
        additional_bundles=additional_bundles,
    )


def _unitypy(version: str):
    stale_fmod = os.environ.get("PYFMODEX_DLL_PATH")
    meipass = getattr(sys, "_MEIPASS", None)
    if stale_fmod and (
        not os.path.isfile(stale_fmod)
        or (meipass and str(meipass).casefold() not in stale_fmod.casefold())
    ):
        os.environ.pop("PYFMODEX_DLL_PATH", None)
    import UnityPy

    UnityPy.config.FALLBACK_UNITY_VERSION = version
    return UnityPy


def _named(environment, type_name: str, object_name: str):
    matches = []
    for item in environment.objects:
        if item.type.name != type_name:
            continue
        data = item.read()
        if getattr(data, "m_Name", "") == object_name:
            matches.append((item, data))
    return _single(matches, f"{type_name} named {object_name!r}")


class StaleModdedBundleError(RuntimeError):
    """Raised when a target hero bundle already contains patched .json instead of original .skel."""


_HERO_CN_NAMES: dict[str, str] = {
    "Vanessa": "Vanessa（瓦内莎）",
    "Pygmalien": "Pygmalien（皮格马利翁）",
    "Dooley": "Dooley（多利）",
    "Mak": "Mak（马克）",
    "Stelle": "Stelle（斯黛拉）",
    "Jules": "Jules（朱尔斯）",
    "Karnok": "Karnok（卡洛克）",
    "Hero8": "The Dragons（双龙）",
}


def _find_original_skel_asset(environment, prefix: str, hero_label: str = ""):
    matches = []
    json_matches = []
    skel_name = prefix + ".skel"
    json_name = prefix + ".json"
    for item in environment.objects:
        if item.type.name != "TextAsset":
            continue
        data = item.read()
        name = getattr(data, "m_Name", "")
        if name == skel_name:
            matches.append((item, data))
        elif name == json_name:
            json_matches.append((item, data))
    if len(matches) == 1:
        return matches[0]
    if not matches and json_matches:
        label = _HERO_CN_NAMES.get(hero_label, hero_label) or prefix
        raise StaleModdedBundleError(
            f"STALE_MODDED_BUNDLE:{prefix}: "
            f"检测到游戏目录中 {label} 的动态立绘资源已被旧版或其他管理器修改过且缺少原版备份"
            f"（原版 {skel_name} 已被替换为 {json_name}），本次已跳过该英雄的动态立绘写入"
            f"（直接强行回退会导致静态贴图或位置偏下）。"
            f"请在 Steam 库右键《The Bazaar》→ 属性 → 已安装文件 →「验证游戏文件的完整性」，"
            f"修复完成后再重新点击「一键安装」。"
        )
    return _single(matches, f"TextAsset named {skel_name!r}")


def _binary_bounds(
    environment, prefix: str, hero_label: str = ""
) -> tuple[float, float, float, float]:
    item, _ = _find_original_skel_asset(environment, prefix, hero_label=hero_label)
    raw = item.get_raw_data()
    name_length = struct.unpack_from("<I", raw, 0)[0]
    cursor = (4 + name_length + 3) & ~3
    script_length = struct.unpack_from("<I", raw, cursor)[0]
    script = raw[cursor + 4 : cursor + 4 + script_length]
    version_length = script[8]
    if version_length & 0x80:
        raise RuntimeError("Unsupported original Spine binary header.")
    bounds_offset = 9 + version_length - 1
    return struct.unpack_from(">ffff", script, bounds_offset)


def _rewrite_atlas(text: str, page_name: str) -> str:
    lines = text.splitlines()
    if not lines:
        raise ValueError("The Spine atlas is empty.")
    lines[0] = page_name
    pma = next((index for index, line in enumerate(lines[:10]) if line.startswith("pma:")), None)
    if pma is None:
        filter_index = next(
            (index for index, line in enumerate(lines[:10]) if line.startswith("filter:")),
            2,
        )
        lines.insert(filter_index + 1, "pma:true")
    else:
        lines[pma] = "pma:true"
    return "\n".join(lines) + "\n"


def _premultiply(image: Image.Image) -> Image.Image:
    red, green, blue, alpha = image.convert("RGBA").split()
    return Image.merge(
        "RGBA",
        (
            ImageChops.multiply(red, alpha),
            ImageChops.multiply(green, alpha),
            ImageChops.multiply(blue, alpha),
            alpha,
        ),
    )


def _unpremultiply_once_to_pma(image: Image.Image) -> Image.Image:
    """Undo one redundant premultiplication pass (a^2 -> a), clamping RGB <= A."""
    rgba = image.convert("RGBA")
    src = rgba.tobytes()
    out = bytearray(len(src))
    for i in range(0, len(src), 4):
        a = src[i + 3]
        if a == 0:
            continue
        if a == 255:
            out[i] = src[i]
            out[i + 1] = src[i + 1]
            out[i + 2] = src[i + 2]
            out[i + 3] = 255
            continue
        r = (src[i] * 255 + (a >> 1)) // a
        g = (src[i + 1] * 255 + (a >> 1)) // a
        b = (src[i + 2] * 255 + (a >> 1)) // a
        out[i] = a if r > a else r
        out[i + 1] = a if g > a else g
        out[i + 2] = a if b > a else b
        out[i + 3] = a
    return Image.frombytes("RGBA", rgba.size, bytes(out))


def _ensure_single_pma(image: Image.Image, atlas_text: str = "") -> Image.Image:
    """Normalize any Spine atlas texture to clean single premultiplied alpha (RGB = C * A).

    - Straight-alpha PNGs (max(R,G,B) > A on semi-transparent pixels) are premultiplied once.
    - Already single-PMA PNGs (standard Arknights / Bazaar exports) are kept untouched to
      prevent double-premultiplication dark seam lines ("合模线").
    - Pre-corrupted double-PMA PNGs (where dividing by A once still keeps max(R,G,B) <= A)
      are unpremultiplied once back to clean single PMA.
    """
    rgba = image.convert("RGBA")
    data = rgba.tobytes()
    total_pixels = len(data) // 4
    # Sample ~120k pixels evenly across the texture for fast, accurate classification.
    pixel_stride = max(1, total_pixels // 120000)
    byte_step = pixel_stride * 4
    semi = 0
    orig_exceed = 0
    un1_exceed = 0
    for i in range(0, len(data), byte_step):
        a = data[i + 3]
        if 15 < a < 240:
            semi += 1
            r = data[i]
            g = data[i + 1]
            b = data[i + 2]
            mx = r if r >= g else g
            if b > mx:
                mx = b
            if mx > a + 3:
                orig_exceed += 1
            else:
                mx_un1 = (mx * 255 + (a >> 1)) // a
                if mx_un1 > a + 3:
                    un1_exceed += 1

    if semi < 32:
        # Essentially binary alpha; trust atlas pma flag.
        has_pma_flag = any(
            line.strip().lower() == "pma:true" for line in atlas_text.splitlines()[:10]
        )
        return rgba if has_pma_flag else _premultiply(rgba)

    orig_ratio = orig_exceed / float(semi)
    if orig_ratio > 0.05:
        LOGGER.info(
            "spine_texture_pma_normalize mode=straight_to_pma semi=%d orig_exceed=%.1f%%",
            semi,
            orig_ratio * 100.0,
        )
        return _premultiply(rgba)

    un1_ratio = un1_exceed / float(semi)
    if semi >= 500 and un1_ratio <= 0.05:
        LOGGER.info(
            "spine_texture_pma_normalize mode=double_pma_repaired semi=%d un1_exceed=%.1f%%",
            semi,
            un1_ratio * 100.0,
        )
        return _unpremultiply_once_to_pma(rgba)

    LOGGER.info(
        "spine_texture_pma_normalize mode=already_single_pma semi=%d un1_exceed=%.1f%%",
        semi,
        un1_ratio * 100.0,
    )
    return rgba


def _prefix_candidates(prefix: str) -> list[str]:
    """Return exact prefix plus Tempo Storm naming fallbacks (Skin_DOO_04a -> Skin_DOO_4a, Skin_PYG_18a -> Skin_PYG_18)."""
    from native_skins import skin_prefix_aliases

    return skin_prefix_aliases(prefix)


def _resolve_prefix_in_environment(environment, expected_prefix: str) -> str:
    """Resolve actual Spine asset prefix inside a loaded bundle (handling Skin_DOO_4a / Skin_PYG_18 / Skin_PYG_19)."""
    text_names: set[str] = set()
    sd_names: set[str] = set()
    for item in environment.objects:
        tname = item.type.name
        if tname not in ("TextAsset", "MonoBehaviour"):
            continue
        try:
            name = str(getattr(item.read(), "m_Name", "") or "")
        except Exception:
            continue
        if tname == "TextAsset":
            text_names.add(name)
        elif name.endswith("_SkeletonData"):
            sd_names.add(name)
    for cand in _prefix_candidates(expected_prefix):
        has_skel_or_json = (cand + ".skel") in text_names or (cand + ".json") in text_names
        if has_skel_or_json and (cand + ".atlas") in text_names and (cand + "_SkeletonData") in sd_names:
            return cand
    return expected_prefix


def _normalize_skeleton_component_animations(
    environment,
    skeleton_data_path_id: int,
) -> tuple[set[str], int]:
    """Rewrite non-'idle' animation names (e.g. 'idle_long', 'Idle_long', 'Idle', '') on
    SkeletonAnimation / SkeletonGraphic components bound to skeleton_data_path_id to 'idle',
    returning (original_non_idle_names, modified_component_count).
    """
    extra_aliases: set[str] = set()
    modified = 0
    for item in environment.objects:
        if item.type.name != "MonoBehaviour":
            continue
        try:
            mt = item.read_typetree()
        except Exception:
            continue
        sda = mt.get("skeletonDataAsset")
        if not isinstance(sda, dict) or sda.get("m_PathID") != skeleton_data_path_id:
            continue
        changed = False
        if "_animationName" in mt:
            orig = str(mt.get("_animationName") or "")
            if orig and orig != "idle":
                extra_aliases.add(orig)
                mt["_animationName"] = "idle"
                changed = True
            elif not orig:
                mt["_animationName"] = "idle"
                changed = True
            if "loop" in mt and not mt.get("loop"):
                mt["loop"] = True
                changed = True
        if "startingAnimation" in mt:
            orig = str(mt.get("startingAnimation") or "")
            if orig and orig != "idle":
                extra_aliases.add(orig)
                mt["startingAnimation"] = "idle"
                changed = True
            elif not orig:
                mt["startingAnimation"] = "idle"
                changed = True
            if "startingLoop" in mt and not mt.get("startingLoop"):
                mt["startingLoop"] = True
                changed = True
        if changed:
            item.save_typetree(mt)
            modified += 1
    return extra_aliases, modified


def _prepared_json(
    package: SpinePackage,
    placement: SpinePlacement,
    extra_idle_aliases: set[str] | None = None,
) -> tuple[str, dict]:
    payload = json.loads(package.json_path.read_text(encoding="utf-8-sig"))
    animations = payload.get("animations") or {}
    if placement.animation not in animations:
        raise ValueError(f"Animation does not exist: {placement.animation}")
    animations["idle"] = deepcopy(animations[placement.animation])
    for alias in extra_idle_aliases or ():
        if alias and alias not in animations:
            animations[alias] = deepcopy(animations[placement.animation])
    bones = payload.get("bones") or []
    if not bones:
        raise ValueError("Spine JSON contains no bones.")
    root = bones[0]
    root["x"] = float(root.get("x", 0.0)) + placement.root_x_offset
    root["y"] = float(root.get("y", 0.0)) + placement.root_y_offset
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")), payload


def _extract_raw_textasset_bytes(item) -> bytes:
    raw = item.get_raw_data()
    name_length = struct.unpack_from("<I", raw, 0)[0]
    cursor = (4 + name_length + 3) & ~3
    script_length = struct.unpack_from("<I", raw, cursor)[0]
    return bytes(raw[cursor + 4 : cursor + 4 + script_length])


# Universal cross-hero Spine reference height (matching median Bazaar hero / Vanessa baseline).
# Using a fixed reference instead of per-hero original_height ensures the exact same skin
# renders at the same screen scale and position across all 8 heroes.
UNIVERSAL_REFERENCE_HEIGHT = 3500.0

# Canonical MainMenu combined Transform localScale.y (Vanessa 0.2236 / Jules 0.2230 / Mak 0.2213 / Stelle 0.2188).
# Individual native skins vary widely (e.g. Skin_MAK_14a = 0.1178, Skin_STE_15a = 0.3318), so we measure
# the target bundle's MainMenu Transform scale for `target.prefix` and compensate SkeletonData.scale.
CANONICAL_MAINMENU_TRANSFORM_SCALE = 0.222


def _build_bundle_scene_graph(
    environment,
) -> tuple[dict, dict, dict, dict, dict, dict, dict]:
    """Collect GameObject & Transform hierarchy maps from a loaded UnityPy bundle."""
    by_pid = {item.path_id: item for item in environment.objects}
    go_objs: dict[int, object] = {}
    go_trees: dict[int, dict] = {}
    tr_to_go: dict[int, int] = {}
    tr_parent: dict[int, int] = {}
    tr_children: dict[int, list[int]] = {}
    tr_scale_y: dict[int, float] = {}

    for item in environment.objects:
        tname = item.type.name
        if tname == "GameObject":
            try:
                tree = item.read_typetree()
            except Exception:
                continue
            go_objs[item.path_id] = item
            go_trees[item.path_id] = tree
        elif tname in ("Transform", "RectTransform"):
            try:
                tt = item.read_typetree()
            except Exception:
                continue
            gpid = (tt.get("m_GameObject") or {}).get("m_PathID")
            if gpid is None:
                continue
            tr_to_go[item.path_id] = gpid
            tr_parent[item.path_id] = (tt.get("m_Father") or {}).get("m_PathID", 0)
            tr_children[item.path_id] = [
                ch.get("m_PathID", 0)
                for ch in (tt.get("m_Children") or [])
                if isinstance(ch, dict)
            ]
            sc = tt.get("m_LocalScale") or {}
            tr_scale_y[item.path_id] = abs(float(sc.get("y", 1.0)))

    return by_pid, go_objs, go_trees, tr_to_go, tr_parent, tr_children, tr_scale_y


def _find_matching_skeleton_transforms(
    by_pid: dict,
    go_trees: dict,
    tr_to_go: dict,
    skeleton_data_path_id: int,
) -> list[int]:
    """Return Transform path_ids of SkeletonAnimation GameObjects bound to skeleton_data_path_id."""
    matched: list[int] = []
    for tr_pid, gpid in tr_to_go.items():
        gt = go_trees.get(gpid)
        if not gt:
            continue
        for comp_ref in gt.get("m_Component") or []:
            cpid = (comp_ref.get("component") or {}).get("m_PathID")
            cobj = by_pid.get(cpid)
            if cobj is None or cobj.type.name != "MonoBehaviour":
                continue
            try:
                mt = cobj.read_typetree()
            except Exception:
                continue
            sda = mt.get("skeletonDataAsset")
            if isinstance(sda, dict) and sda.get("m_PathID") == skeleton_data_path_id:
                matched.append(tr_pid)
                break
    return matched


def _measure_mainmenu_transform_scale(
    environment,
    skeleton_data_path_id: int,
    *,
    scene_graph: tuple[dict, dict, dict, dict, dict, dict, dict] | None = None,
    skel_trs: list[int] | None = None,
) -> float | None:
    """Measure the combined localScale.y under MainMenu for a target SkeletonDataAsset."""
    try:
        by_pid, _go_objs, go_trees, tr_to_go, tr_parent, _tr_children, tr_scale_y = (
            scene_graph if scene_graph is not None else _build_bundle_scene_graph(environment)
        )
        if skel_trs is None:
            skel_trs = _find_matching_skeleton_transforms(
                by_pid, go_trees, tr_to_go, skeleton_data_path_id
            )
        for tr_pid in skel_trs:
            cur = tr_pid
            prod = 1.0
            in_main_menu = False
            hops = 0
            while cur and cur in tr_to_go and hops < 32:
                hops += 1
                gpid = tr_to_go[cur]
                name = str((go_trees.get(gpid) or {}).get("m_Name") or "")
                if name == "MainMenu":
                    in_main_menu = True
                    break
                prod *= tr_scale_y.get(cur, 1.0)
                cur = tr_parent.get(cur, 0)
            if in_main_menu and prod > 0.01:
                return prod
    except Exception as exc:
        LOGGER.warning("measure_mainmenu_scale_failed err=%s", exc)
    return None


def _disable_native_skin_vfx(
    environment,
    prefix: str,
    skeleton_data_path_id: int,
    *,
    scene_graph: tuple[dict, dict, dict, dict, dict, dict, dict] | None = None,
    skel_trs: list[int] | None = None,
) -> int:
    """Deactivate native skin particle/VFX child GameObjects for the replaced skin only.

    Leaves other skins sharing the same bundle, portrait UI SpriteRenderers, and Spine
    SkeletonPartsRenderer children untouched.
    """
    disabled = 0
    try:
        by_pid, go_objs, go_trees, tr_to_go, _tr_parent, tr_children, _tr_scale_y = (
            scene_graph if scene_graph is not None else _build_bundle_scene_graph(environment)
        )
        particle_gos: set[int] = set()
        for gpid, gt in go_trees.items():
            for comp_ref in gt.get("m_Component") or []:
                cpid = (comp_ref.get("component") or {}).get("m_PathID")
                cobj = by_pid.get(cpid)
                if cobj is not None and cobj.type.name in (
                    "ParticleSystem",
                    "ParticleSystemRenderer",
                    "VisualEffect",
                ):
                    particle_gos.add(gpid)
                    break

        memo_has_ps: dict[int, bool] = {}

        def _subtree_has_particle(tr_pid: int) -> bool:
            cached = memo_has_ps.get(tr_pid)
            if cached is not None:
                return cached
            memo_has_ps[tr_pid] = False  # cycle guard
            gpid = tr_to_go.get(tr_pid)
            if gpid in particle_gos:
                memo_has_ps[tr_pid] = True
                return True
            for ch in tr_children.get(tr_pid, ()):
                if _subtree_has_particle(ch):
                    memo_has_ps[tr_pid] = True
                    return True
            return False

        target_go_pids: set[int] = set()
        if skel_trs is None:
            skel_trs = _find_matching_skeleton_transforms(
                by_pid, go_trees, tr_to_go, skeleton_data_path_id
            )
        for spid in skel_trs:
            for ch_pid in tr_children.get(spid, ()):
                cgpid = tr_to_go.get(ch_pid)
                if cgpid is None:
                    continue
                cname = str((go_trees.get(cgpid) or {}).get("m_Name") or "").strip()
                cname_cf = cname.casefold()
                # Never touch Spine SkeletonPartsRenderer children ('0', '1', ...)
                if cname.isdigit():
                    continue
                is_vfx_name = (
                    cname_cf in {"trigger", "vfx", "fx root", "fx_root"}
                    or cname_cf.endswith(("_vfx", "_fx"))
                    or cname_cf.startswith("primary_frame_mask_ref")
                )
                if is_vfx_name or _subtree_has_particle(ch_pid):
                    target_go_pids.add(cgpid)

        # Standalone VFX root prefabs (e.g. Skin_MAK_02a_VFX, Skin_MAK_05a_VFX)
        standalone_vfx_name = f"{prefix}_VFX".casefold()
        for gpid, gt in go_trees.items():
            if str(gt.get("m_Name") or "").strip().casefold() == standalone_vfx_name:
                target_go_pids.add(gpid)

        # Recursively collect EVERY GameObject in each VFX subtree so even if the game's
        # SkinEditComponent.SetVFX() re-activates the top 'Trigger' node at runtime, all
        # child GameObjects, ParticleSystemRenderers, ParticleSystems, and BoneFollowers stay off.
        go_to_trs: dict[int, list[int]] = {}
        for tr_pid, gpid in tr_to_go.items():
            go_to_trs.setdefault(gpid, []).append(tr_pid)

        all_vfx_go_pids: set[int] = set()
        stack: list[int] = []
        for gpid in target_go_pids:
            all_vfx_go_pids.add(gpid)
            stack.extend(go_to_trs.get(gpid, ()))
        visited_trs: set[int] = set()
        while stack:
            cur_tr = stack.pop()
            if cur_tr in visited_trs:
                continue
            visited_trs.add(cur_tr)
            gpid = tr_to_go.get(cur_tr)
            if gpid is not None:
                all_vfx_go_pids.add(gpid)
            for ch in tr_children.get(cur_tr, ()):
                if ch not in visited_trs:
                    stack.append(ch)

        for gpid in all_vfx_go_pids:
            go_obj = go_objs.get(gpid)
            gt = go_trees.get(gpid)
            if go_obj is None or gt is None:
                continue
            if gt.get("m_IsActive", True):
                gt["m_IsActive"] = False
                go_obj.save_typetree(gt)
                disabled += 1
            for comp_ref in gt.get("m_Component") or []:
                cpid = (comp_ref.get("component") or {}).get("m_PathID")
                cobj = by_pid.get(cpid)
                if cobj is None:
                    continue
                ctype = cobj.type.name
                if ctype in (
                    "ParticleSystemRenderer",
                    "MeshRenderer",
                    "SpriteRenderer",
                    "LineRenderer",
                    "TrailRenderer",
                    "Animator",
                    "Animation",
                    "MonoBehaviour",
                ):
                    try:
                        ct = cobj.read_typetree()
                        if ct.get("m_Enabled", False):
                            ct["m_Enabled"] = False
                            cobj.save_typetree(ct)
                    except Exception:
                        pass
                elif ctype == "ParticleSystem":
                    try:
                        pt = cobj.read_typetree()
                        changed = False
                        if pt.get("playOnAwake", False):
                            pt["playOnAwake"] = False
                            changed = True
                        if pt.get("looping", False):
                            pt["looping"] = False
                            changed = True
                        em = pt.get("EmissionModule")
                        if isinstance(em, dict):
                            if em.get("enabled", False):
                                em["enabled"] = False
                                changed = True
                            rot = em.get("rateOverTime")
                            if isinstance(rot, dict) and rot.get("scalar", 0.0) != 0.0:
                                rot["scalar"] = 0.0
                                changed = True
                            rod = em.get("rateOverDistance")
                            if isinstance(rod, dict) and rod.get("scalar", 0.0) != 0.0:
                                rod["scalar"] = 0.0
                                changed = True
                            if em.get("m_BurstCount", 0) != 0 or em.get("m_Bursts"):
                                em["m_BurstCount"] = 0
                                em["m_Bursts"] = []
                                changed = True
                        if changed:
                            cobj.save_typetree(pt)
                    except Exception:
                        pass
    except Exception as exc:
        LOGGER.warning("disable_native_skin_vfx_failed prefix=%s err=%s", prefix, exc)
    return disabled


def _export_original_spine_assets(
    environment,
    prefix: str,
    destination: Path,
) -> dict | None:
    """Export the untouched original hero Spine assets for runtime opponent restoration."""
    try:
        skel_item, _ = _named(environment, "TextAsset", prefix + ".skel")
        _, atlas_asset = _named(environment, "TextAsset", prefix + ".atlas")
        _, texture = _named(environment, "Texture2D", prefix)
        skel_data_item, _ = _named(environment, "MonoBehaviour", prefix + "_SkeletonData")
        orig_scale = float(skel_data_item.read_typetree().get("scale", 0.01))
        skel_bytes = _extract_raw_textasset_bytes(skel_item)
        atlas_text = str(atlas_asset.m_Script or "")
        orig_image = texture.image.convert("RGBA")
    except Exception as exc:
        LOGGER.warning("Skipping original Spine export for %s: %s", prefix, exc)
        return None

    destination.mkdir(parents=True, exist_ok=True)
    (destination / "orig.skel").write_bytes(skel_bytes)
    (destination / "orig.atlas").write_text(atlas_text, encoding="utf-8")
    orig_image.save(destination / "orig.png", format="PNG")
    meta = {
        "prefix": prefix,
        "scale": orig_scale,
    }
    (destination / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return meta


def patch_bundle(
    source_bundle: Path,
    output_bundle: Path,
    package: SpinePackage,
    target: SpineTarget,
    placement: SpinePlacement,
    progress: ProgressCallback | None = None,
    orig_export_dir: Path | None = None,
) -> dict:
    LOGGER.info(
        "patch_bundle source=%s output=%s target=%s animation=%s root_x=%s root_y=%s scale=%s",
        source_bundle,
        output_bundle,
        target.adapter_id,
        placement.animation,
        placement.root_x_offset,
        placement.root_y_offset,
        placement.scale_multiplier,
    )
    with _stage(progress, "加载原始 Unity Bundle"):
        UnityPy = _unitypy(target.unity_version)
        environment = UnityPy.load(source_bundle.read_bytes())
        source_crc = bundle_crc32(environment)

    with _stage(progress, "计算 Spine 自动缩放"):
        actual_prefix = _resolve_prefix_in_environment(environment, target.prefix)
        if actual_prefix != target.prefix:
            LOGGER.info(
                "patch_bundle_prefix_alias target=%s requested=%s resolved=%s",
                target.adapter_id,
                target.prefix,
                actual_prefix,
            )
        if orig_export_dir is not None:
            _export_original_spine_assets(
                environment,
                actual_prefix,
                orig_export_dir / actual_prefix,
            )
        try:
            _x, _y, original_width, original_height = _binary_bounds(
                environment, actual_prefix, hero_label=target.hero or target.adapter_id
            )
        except StaleModdedBundleError:
            raise
        except Exception as bounds_err:
            LOGGER.warning(
                "Could not parse original .skel bounds for %s (%s); continuing with universal scale: %s",
                actual_prefix,
                target.adapter_id,
                bounds_err,
            )
            original_width, original_height = 0.0, 0.0
        _original_atlas_item, original_atlas = _named(
            environment, "TextAsset", actual_prefix + ".atlas"
        )
        replacement_height = float(
            json.loads(package.json_path.read_text(encoding="utf-8-sig"))["skeleton"]["height"]
        )
        skeleton_data_item, _ = _named(
            environment, "MonoBehaviour", actual_prefix + "_SkeletonData"
        )
        scene_graph = _build_bundle_scene_graph(environment)
        skel_trs = _find_matching_skeleton_transforms(
            scene_graph[0], scene_graph[2], scene_graph[3], skeleton_data_item.path_id
        )
        bundle_mm_scale = _measure_mainmenu_transform_scale(
            environment,
            skeleton_data_item.path_id,
            scene_graph=scene_graph,
            skel_trs=skel_trs,
        )
        mm_compensation = 1.0
        if bundle_mm_scale is not None and bundle_mm_scale > 0.01:
            mm_compensation = max(
                0.4, min(2.5, CANONICAL_MAINMENU_TRANSFORM_SCALE / bundle_mm_scale)
            )
        automatic_scale = (
            0.01
            * UNIVERSAL_REFERENCE_HEIGHT
            / (replacement_height / max(package.atlas_scale, 1e-4))
            * mm_compensation
        )
        final_scale = automatic_scale * placement.scale_multiplier
        extra_idle_aliases, normalized_anim_comps = _normalize_skeleton_component_animations(
            environment, skeleton_data_item.path_id
        )
        json_text, payload = _prepared_json(
            package, placement, extra_idle_aliases=extra_idle_aliases
        )

    with _stage(progress, "写入骨骼、Atlas 与纹理"):
        _, skeleton_text = _find_original_skel_asset(
            environment, actual_prefix, hero_label=target.hero or target.adapter_id
        )
        skeleton_text.m_Name = actual_prefix + ".json"
        skeleton_text.m_Script = json_text
        skeleton_text.save()

        raw_atlas_text = package.atlas_path.read_text(encoding="utf-8-sig")
        original_atlas.m_Script = _rewrite_atlas(
            raw_atlas_text, actual_prefix + ".png"
        )
        original_atlas.save()

        _, texture = _named(environment, "Texture2D", actual_prefix)
        with Image.open(package.texture_path) as source_image:
            expected = _ensure_single_pma(source_image, raw_atlas_text)
        texture.image = expected
        texture.save()

        tree = skeleton_data_item.read_typetree()
        tree["scale"] = final_scale
        skeleton_data_item.save_typetree(tree)

        vfx_disabled_count = _disable_native_skin_vfx(
            environment,
            actual_prefix,
            skeleton_data_item.path_id,
            scene_graph=scene_graph,
            skel_trs=skel_trs,
        )
        if vfx_disabled_count > 0 or normalized_anim_comps > 0 or abs(mm_compensation - 1.0) > 0.02:
            LOGGER.info(
                "patch_bundle_normalized target=%s prefix=%s mm_scale=%s mm_comp=%.4f vfx_disabled=%s anim_comps_fixed=%s extra_aliases=%s",
                target.adapter_id,
                actual_prefix,
                f"{bundle_mm_scale:.4f}" if bundle_mm_scale is not None else "none",
                mm_compensation,
                vfx_disabled_count,
                normalized_anim_comps,
                sorted(extra_idle_aliases),
            )

    with _stage(progress, "序列化新 Unity Bundle"):
        output_bundle.parent.mkdir(parents=True, exist_ok=True)
        output_bundle.write_bytes(environment.file.save())

    with _stage(progress, "重新加载并验证 Bundle"):
        verification = UnityPy.load(output_bundle.read_bytes())
        output_crc = bundle_crc32(verification)
    _, saved_json = _named(verification, "TextAsset", actual_prefix + ".json")
    saved_payload = json.loads(saved_json.m_Script)
    _, saved_atlas = _named(verification, "TextAsset", actual_prefix + ".atlas")
    _, saved_texture = _named(verification, "Texture2D", actual_prefix)
    saved_data, _ = _named(
        verification, "MonoBehaviour", actual_prefix + "_SkeletonData"
    )
    if "idle" not in saved_payload.get("animations", {}):
        raise RuntimeError("Saved Spine JSON is missing idle.")
    if saved_atlas.m_Script.splitlines()[0] != actual_prefix + ".png":
        raise RuntimeError("Saved atlas page does not match the target material.")
    if "pma:true" not in saved_atlas.m_Script.splitlines()[:10]:
        raise RuntimeError("Saved atlas is not marked as PMA.")
    if (saved_texture.m_Width, saved_texture.m_Height) != expected.size:
        raise RuntimeError("Saved Spine texture dimensions changed unexpectedly.")
    if abs(float(saved_data.read_typetree()["scale"]) - final_scale) > 1e-5:
        raise RuntimeError("Saved SkeletonData scale does not match the profile.")
    return {
        "resolved_prefix": actual_prefix,
        "source_crc32": source_crc,
        "output_crc32": output_crc,
        "automatic_scale": automatic_scale,
        "final_scale": final_scale,
        "original_bounds": [original_width, original_height],
        "replacement_bounds": [
            float(payload["skeleton"]["width"]),
            replacement_height,
        ],
        "output_sha256": sha256_file(output_bundle),
        "mainmenu_transform_scale": bundle_mm_scale,
        "mainmenu_scale_compensation": mm_compensation,
        "vfx_disabled_count": vfx_disabled_count,
        "normalized_anim_components": normalized_anim_comps,
    }


def _bundle_contracts(target: SpineTarget) -> tuple[SpineBundleContract, ...]:
    primary = SpineBundleContract(
        bundle_relative=target.bundle_relative,
        unity_version=target.unity_version,
        supported_original_sha256=target.supported_original_sha256,
        prefix=target.prefix,
    )
    return (primary,) + target.additional_bundles


def _bundle_path(game: GameInstall, contract: SpineBundleContract) -> Path:
    path = (game.game_dir / contract.bundle_relative).resolve()
    try:
        path.relative_to(game.game_dir.resolve())
    except ValueError as error:
        raise RuntimeError(
            f"Spine bundle target escapes the game directory: {contract.bundle_relative}"
        ) from error
    return path


def _resolve_contract_prefix(
    source_bundle: Path,
    contract: SpineBundleContract,
) -> str:
    if contract.prefix:
        return contract.prefix
    UnityPy = _unitypy(contract.unity_version)
    environment = UnityPy.load(source_bundle.read_bytes())
    text_names: set[str] = set()
    skeleton_data_names: set[str] = set()
    for item in environment.objects:
        if item.type.name not in {"TextAsset", "MonoBehaviour"}:
            continue
        try:
            name = str(getattr(item.read(), "m_Name", ""))
        except Exception:
            continue
        if item.type.name == "TextAsset":
            text_names.add(name)
        else:
            skeleton_data_names.add(name)
    candidates = sorted(
        name[:-5]
        for name in text_names
        if name.endswith(".skel")
        and name[:-5] + ".atlas" in text_names
        and name[:-5] + "_SkeletonData" in skeleton_data_names
    )
    if not candidates:
        stale_json = sorted(
            name[:-5]
            for name in text_names
            if name.endswith(".json")
            and name[:-5] + ".atlas" in text_names
            and name[:-5] + "_SkeletonData" in skeleton_data_names
        )
        if stale_json:
            prefix = stale_json[0]
            raise StaleModdedBundleError(
                f"STALE_MODDED_BUNDLE:{prefix}: "
                f"检测到游戏目录中 {source_bundle.name} 的动态立绘资源已被旧版或其他管理器修改过且缺少原版备份"
                f"（原版 {prefix}.skel 已被替换为 {prefix}.json）。"
                f"请在 Steam 库右键《The Bazaar》→ 属性 → 已安装文件 →「验证游戏文件的完整性」，"
                f"修复完成后再重新点击「一键安装」。"
            )
    return _single(candidates, f"Spine skeleton prefix in {source_bundle.name}")


def serialize_spine_request(
    package: SpinePackage,
    target: SpineTarget,
    placement: SpinePlacement,
) -> dict:
    return {
        "schema_version": 1,
        "adapter_id": target.adapter_id,
        "target": {
            "hero": target.hero,
            "skin": target.skin,
            "prefix": target.prefix,
        },
        "package": {
            "root": str(package.root.resolve()),
            "json_path": str(package.json_path.resolve()),
            "atlas_path": str(package.atlas_path.resolve()),
            "texture_path": str(package.texture_path.resolve()),
            "json_sha256": sha256_file(package.json_path),
            "atlas_sha256": sha256_file(package.atlas_path),
            "texture_sha256": sha256_file(package.texture_path),
            "source_version": package.source_version,
        },
        "placement": asdict(placement),
    }


def _load_spine_request(record: dict) -> tuple[SpinePackage, SpineTarget, SpinePlacement]:
    if int(record.get("schema_version") or 0) != 1:
        raise ValueError("Unsupported Spine deployment request schema.")
    target = target_for_adapter_id(str(record.get("adapter_id") or ""))
    if target is None:
        raise ValueError(f"Unknown Spine adapter: {record.get('adapter_id')}")
    package_record = record.get("package") or {}
    root = Path(package_record["root"]).resolve()
    paths = {
        "json": Path(package_record["json_path"]).resolve(),
        "atlas": Path(package_record["atlas_path"]).resolve(),
        "texture": Path(package_record["texture_path"]).resolve(),
    }
    for label, path in paths.items():
        try:
            path.relative_to(root)
        except ValueError as error:
            raise ValueError(f"Spine {label} file escapes its workspace: {path}") from error
        expected = str(package_record.get(f"{label}_sha256") or "").casefold()
        if not path.is_file() or sha256_file(path).casefold() != expected:
            raise ValueError(f"Spine {label} file is missing or changed: {path}")
    payload = json.loads(paths["json"].read_text(encoding="utf-8-sig"))
    skeleton = payload.get("skeleton") or {}
    version = str(skeleton.get("spine") or "")
    animations = tuple(str(name) for name in (payload.get("animations") or {}))
    skins = tuple(
        str(item.get("name"))
        for item in payload.get("skins") or []
        if isinstance(item, dict) and item.get("name")
    )
    with Image.open(paths["texture"]) as image:
        width, height = image.size
    package = SpinePackage(
        root=root,
        json_path=paths["json"],
        atlas_path=paths["atlas"],
        texture_path=paths["texture"],
        version=version,
        animations=animations,
        skins=skins,
        atlas_scale=atlas_scale(paths["atlas"].read_text(encoding="utf-8-sig")),
        width=width,
        height=height,
        source_version=package_record.get("source_version"),
    )
    placement = SpinePlacement(**(record.get("placement") or {}))
    if placement.animation not in package.animations:
        raise ValueError(f"Animation does not exist: {placement.animation}")
    return package, target, placement


def spine_patch_plan_issues(requests: list[dict], game: GameInstall) -> list[str]:
    issues: list[str] = []
    seen: set[str] = set()
    installed = existing_install_record() or {}
    recorded_by_target = {
        str(item.get("target") or "").casefold(): item
        for item in installed.get("native_patches") or []
    }
    for record in requests:
        try:
            package, target, _placement = _load_spine_request(record)
            if target.adapter_id in seen:
                raise ValueError(f"Duplicate Spine target: {target.adapter_id}")
            seen.add(target.adapter_id)
            if target.supported_builds and game.build_id not in target.supported_builds:
                raise ValueError(
                    f"Adapter {target.adapter_id} does not support Steam build "
                    f"{game.build_id or 'unknown'}."
                )
            if not package.animations:
                raise ValueError("Spine package contains no animations.")
            for contract in _bundle_contracts(target):
                path = _bundle_path(game, contract)
                if not path.is_file():
                    raise FileNotFoundError(path)
                current_hash = sha256_file(path).casefold()
                supported = set(contract.supported_original_sha256)
                if not supported or current_hash in supported:
                    continue
                recorded = recorded_by_target.get(str(path).casefold())
                backup = Path(recorded.get("backup", "")) if recorded else None
                if not (
                    recorded
                    and current_hash == str(recorded.get("patched_sha256") or "").casefold()
                    and backup is not None
                    and backup.is_file()
                    and sha256_file(backup).casefold() in supported
                ):
                    raise ValueError(
                        f"Spine bundle hash is unsupported: {path.name} ({current_hash})"
                    )
        except (KeyError, OSError, RuntimeError, ValueError) as error:
            issues.append(str(error))
    return issues


def _spine_bundle_cache_dir() -> Path:
    return manager_root() / "spine-bundle-cache"


def _compute_spine_bundle_cache_key(
    *,
    source_sha256: str,
    bundle_name: str,
    contract_prefix: str,
    unity_version: str,
    normalized: dict,
) -> str:
    pkg = normalized.get("package") or {}
    payload = {
        "cache_version": SPINE_BUNDLE_CACHE_VERSION,
        "source_sha256": str(source_sha256).casefold(),
        "bundle_name": str(bundle_name),
        "contract_prefix": str(contract_prefix or ""),
        "unity_version": str(unity_version or ""),
        "adapter_id": str(normalized.get("adapter_id") or ""),
        "json_sha256": str(pkg.get("json_sha256") or "").casefold(),
        "atlas_sha256": str(pkg.get("atlas_sha256") or "").casefold(),
        "texture_sha256": str(pkg.get("texture_sha256") or "").casefold(),
        "placement": normalized.get("placement") or {},
        "universal_reference_height": UNIVERSAL_REFERENCE_HEIGHT,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _orig_spine_complete(folder: Path) -> bool:
    return all((folder / name).is_file() for name in _ORIG_SPINE_FILES)


def _orig_spine_cache_dir(source_sha256: str, prefix: str) -> Path:
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", prefix)
    return _spine_bundle_cache_dir() / "orig" / source_sha256.casefold() / safe_prefix


def _copy_orig_spine_files(src: Path, dst: Path) -> bool:
    if not _orig_spine_complete(src):
        return False
    dst.mkdir(parents=True, exist_ok=True)
    for name in _ORIG_SPINE_FILES:
        shutil.copy2(src / name, dst / name)
    return True


def _try_load_cached_spine_bundle(
    cache_key: str,
    output: Path,
    orig_export_dir: Path | None,
    *,
    source_sha256: str = "",
) -> tuple[str, dict] | None:
    cache_dir = _spine_bundle_cache_dir()
    meta_path = cache_dir / f"{cache_key}.json"
    bundle_path = cache_dir / f"{cache_key}.bundle"
    if not meta_path.is_file() or not bundle_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        prefix = str(meta.get("prefix") or "").strip()
        expected_sha = str(meta.get("output_sha256") or "").casefold()
        if not prefix or not expected_sha:
            return None
        if orig_export_dir is not None:
            dest_orig = orig_export_dir / prefix
            if not _orig_spine_complete(dest_orig):
                cached_orig = (
                    _orig_spine_cache_dir(source_sha256, prefix)
                    if source_sha256
                    else None
                )
                if cached_orig is None or not _copy_orig_spine_files(cached_orig, dest_orig):
                    return None
        if sha256_file(bundle_path).casefold() != expected_sha:
            return None
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundle_path, output)
        now = time.time()
        try:
            os.utime(meta_path, (now, now))
            os.utime(bundle_path, (now, now))
        except OSError:
            pass
        result = {
            "source_crc32": int(meta["source_crc32"]),
            "output_crc32": int(meta["output_crc32"]),
            "output_sha256": expected_sha,
            "automatic_scale": float(meta["automatic_scale"]),
            "final_scale": float(meta["final_scale"]),
            "cache_hit": True,
        }
        return prefix, result
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _store_cached_spine_bundle(
    cache_key: str,
    prefix: str,
    output: Path,
    result: dict,
    *,
    source_sha256: str = "",
    orig_export_dir: Path | None = None,
) -> None:
    try:
        cache_dir = _spine_bundle_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_bundle = cache_dir / f".{cache_key}.bundle.tmp"
        bundle_path = cache_dir / f"{cache_key}.bundle"
        meta_path = cache_dir / f"{cache_key}.json"
        shutil.copy2(output, tmp_bundle)
        os.replace(tmp_bundle, bundle_path)
        meta = {
            "cache_version": SPINE_BUNDLE_CACHE_VERSION,
            "prefix": prefix,
            "source_crc32": int(result["source_crc32"]),
            "output_crc32": int(result["output_crc32"]),
            "output_sha256": str(result["output_sha256"]).casefold(),
            "automatic_scale": float(result["automatic_scale"]),
            "final_scale": float(result["final_scale"]),
        }
        tmp_meta = cache_dir / f".{cache_key}.json.tmp"
        tmp_meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_meta, meta_path)
        if orig_export_dir is not None and source_sha256:
            _copy_orig_spine_files(
                orig_export_dir / prefix,
                _orig_spine_cache_dir(source_sha256, prefix),
            )
    except OSError as exc:
        LOGGER.warning("spine_bundle_cache_store_failed key=%s err=%s", cache_key[:12], exc)


def prune_spine_bundle_cache(
    cache_dir: Path | None = None,
    *,
    min_entries: int = SPINE_BUNDLE_CACHE_MAX_ENTRIES,
    max_bytes: int = SPINE_BUNDLE_CACHE_MAX_BYTES,
) -> None:
    """Prune stale cached Spine bundles once after deployment completes.

    Keeps at least ``min_entries`` most recently used entries (never thrashing
    the active deployment's slots) while respecting the total disk budget.
    """
    target_dir = cache_dir if cache_dir is not None else _spine_bundle_cache_dir()
    if not target_dir.is_dir():
        return
    metas = sorted(
        target_dir.glob("*.json"),
        key=lambda p: p.stat().st_mtime if p.is_file() else 0.0,
        reverse=True,
    )
    keep_floor = max(SPINE_BUNDLE_CACHE_MAX_ENTRIES, int(min_entries))
    total_bytes = 0
    referenced_source_shas: set[str] = set()
    for idx, meta_path in enumerate(metas):
        bundle_path = meta_path.with_suffix(".bundle")
        entry_bytes = 0
        try:
            if bundle_path.is_file():
                entry_bytes += bundle_path.stat().st_size
            if meta_path.is_file():
                entry_bytes += meta_path.stat().st_size
        except OSError:
            pass
        if idx < keep_floor and (total_bytes + entry_bytes <= max_bytes or idx < min_entries):
            total_bytes += entry_bytes
            try:
                m_data = json.loads(meta_path.read_text(encoding="utf-8"))
                src_sha = str(m_data.get("source_sha256") or "").strip().lower()
                if src_sha:
                    referenced_source_shas.add(src_sha)
            except (OSError, json.JSONDecodeError):
                pass
            continue
        for candidate in (meta_path, bundle_path):
            try:
                if candidate.is_file():
                    candidate.unlink()
            except OSError:
                pass
    # Also prune orphan orig/<source_sha256>/ subdirectories not referenced by surviving entries
    orig_root = target_dir / "orig"
    if orig_root.is_dir():
        for child in orig_root.iterdir():
            if child.is_dir() and child.name.lower() not in referenced_source_shas:
                shutil.rmtree(child, ignore_errors=True)


def _prune_spine_bundle_cache(cache_dir: Path) -> None:
    prune_spine_bundle_cache(cache_dir)


def prepare_spine_native_patches(
    requests: list[dict],
    game: GameInstall,
    staging: Path,
    prepared: list[dict],
    source_override_by_target: dict[str, Path] | None = None,
) -> tuple[list[dict], list[dict]]:
    combined = list(prepared)
    by_target = {
        str(item["target"]).casefold(): item for item in combined
    }
    normalized_requests: list[dict] = []
    for request_index, request in enumerate(requests):
        package, target, placement = _load_spine_request(request)
        normalized = serialize_spine_request(package, target, placement)
        suppressed_slots = [
            str(slot)
            for slot in request.get("suppress_visual_slots") or []
            if str(slot)
        ]
        if suppressed_slots:
            normalized["suppress_visual_slots"] = suppressed_slots
        pvp_anim = str(request.get("pvp_animation") or "").strip()
        if pvp_anim:
            normalized["pvp_animation"] = pvp_anim
        scene_placements = request.get("scene_placements")
        if isinstance(scene_placements, dict) and scene_placements:
            normalized["scene_placements"] = deepcopy(scene_placements)
        deployed_bundles = []
        for bundle_index, contract in enumerate(_bundle_contracts(target)):
            target_path = _bundle_path(game, contract)
            key = str(target_path).casefold()
            current = by_target.get(key)
            if current is not None:
                source = Path(current["staged"])
                original_sha256 = str(current["original_sha256"])
                original_crc32 = str(current["original_crc32"])
                backup = Path(current["backup"])
            else:
                override_source = (
                    (source_override_by_target or {}).get(
                        str(target_path.resolve()).casefold()
                    )
                    or (source_override_by_target or {}).get(key)
                )
                source = Path(override_source) if override_source is not None else target_path
                original_sha256 = sha256_file(source)
                # Mirror prepare_native_patches_many compatibility mode: when
                # Steam updates the game to a newer build, bundle hashes change
                # even though the internal Spine TextAsset/Texture2D/SkeletonData
                # contract is intact. Proceed into patch_bundle(), which strictly
                # validates every internal object, round-trip reload, and catalog
                # CRC before touching the game directory.
                original_crc32 = ""
                backup = (
                    manager_root()
                    / "native-backups"
                    / original_sha256
                    / target_path.name
                )
            safe_adapter = re.sub(r"[^A-Za-z0-9_.-]+", "_", target.adapter_id)
            output = staging / (
                f"spine-{safe_adapter}-{request_index:02d}-{bundle_index:02d}-{uuid.uuid4().hex[:6]}-{target_path.name}"
            )
            orig_export_dir = (
                (manager_root().parent / "mods" / "_orig_spine")
                if bundle_index == 0
                else None
            )
            source_sha256 = (
                str(current["patched_sha256"])
                if current is not None
                else original_sha256
            )
            cache_key = _compute_spine_bundle_cache_key(
                source_sha256=source_sha256,
                bundle_name=target_path.name,
                contract_prefix=contract.prefix or "",
                unity_version=contract.unity_version,
                normalized=normalized,
            )
            cached = _try_load_cached_spine_bundle(
                cache_key,
                output,
                orig_export_dir,
                source_sha256=source_sha256,
            )
            if cached is not None:
                prefix, result = cached
                LOGGER.info(
                    "spine_bundle_cache_hit adapter=%s bundle=%s key=%s",
                    target.adapter_id,
                    target_path.name,
                    cache_key[:12],
                )
            else:
                prefix = _resolve_contract_prefix(source, contract)
                bundle_target = replace(
                    target,
                    prefix=prefix,
                    bundle_relative=contract.bundle_relative,
                    unity_version=contract.unity_version,
                    supported_original_sha256=contract.supported_original_sha256,
                    additional_bundles=(),
                )
                result = patch_bundle(
                    source,
                    output,
                    package,
                    bundle_target,
                    placement,
                    orig_export_dir=orig_export_dir,
                )
                prefix = str(result.get("resolved_prefix") or prefix)
                _store_cached_spine_bundle(
                    cache_key,
                    prefix,
                    output,
                    result,
                    source_sha256=source_sha256,
                    orig_export_dir=orig_export_dir,
                )
            if bundle_index == 0 and isinstance(normalized.get("target"), dict):
                normalized["target"]["prefix"] = prefix
            if not original_crc32:
                original_crc32 = f"{int(result['source_crc32']):08x}"
            patched_crc32 = f"{int(result['output_crc32']):08x}"
            spine_entry = {
                "adapter_id": target.adapter_id,
                "prefix": prefix,
                "automatic_scale": result["automatic_scale"],
                "final_scale": result["final_scale"],
            }
            if current is None:
                current = {
                    "slot": f"spine:{target.adapter_id}:{prefix}",
                    "slots": [f"spine:{target.adapter_id}:{prefix}"],
                    "target": str(target_path),
                    "backup": str(backup),
                    "original_sha256": original_sha256,
                    "patched_sha256": result["output_sha256"],
                    "original_crc32": original_crc32,
                    "patched_crc32": patched_crc32,
                    "original_size": source.stat().st_size,
                    "patched_size": output.stat().st_size,
                    "staged": str(output),
                    "asset_names": [prefix],
                    "mode": "spine_bundle",
                    "spine": [spine_entry],
                }
                combined.append(current)
                by_target[key] = current
            else:
                current["staged"] = str(output)
                current["patched_sha256"] = result["output_sha256"]
                current["patched_crc32"] = patched_crc32
                current["patched_size"] = output.stat().st_size
                current.setdefault("slots", []).append(
                    f"spine:{target.adapter_id}:{prefix}"
                )
                current.setdefault("asset_names", []).append(prefix)
                current.setdefault("spine", []).append(spine_entry)
                current["mode"] = "composed_native_bundle"
            deployed_bundles.append(
                {
                    "target": str(target_path),
                    "prefix": prefix,
                    "final_scale": result["final_scale"],
                }
            )
        normalized["deployed_bundles"] = deployed_bundles
        normalized_requests.append(normalized)
    return combined, normalized_requests


def _staged_existing_packs(record: dict, root: Path) -> list[Path]:
    staged: list[Path] = []
    for index, item in enumerate(record.get("packs") or []):
        source = Path(item.get("path") or "")
        if not source.is_dir():
            raise RuntimeError(f"Managed skin pack is missing: {source}")
        destination = root / f"pack-{index:02d}"
        shutil.copytree(source, destination)
        staged.append(destination)
    return staged


def _staged_runtime(record: dict, root: Path) -> Path:
    source = DEFAULT_RUNTIME
    if not source.is_file():
        source = Path((record.get("plugin") or {}).get("path") or "")
    if not source.is_file():
        raise RuntimeError("The managed runtime DLL is unavailable.")
    destination = root / "BazaarSkinManager.Runtime.dll"
    shutil.copy2(source, destination)
    metadata_source = source.with_name("runtime-build.json")
    if metadata_source.is_file():
        shutil.copy2(metadata_source, destination.with_name("runtime-build.json"))
    return destination


def deploy(
    game: GameInstall,
    package: SpinePackage,
    target: SpineTarget,
    placement: SpinePlacement,
    progress: ProgressCallback | None = None,
) -> dict:
    request = serialize_spine_request(package, target, placement)
    record = existing_install_record() or {}
    requests = [
        item
        for item in record.get("spine_replacements") or []
        if item.get("adapter_id") != target.adapter_id
    ]
    requests.append(request)
    with tempfile.TemporaryDirectory(prefix="bazaar-spine-deploy-") as temp:
        root = Path(temp)
        with _stage(progress, "保留当前皮肤管理器工作区"):
            packs = _staged_existing_packs(record, root)
            runtime = _staged_runtime(record, root)
        with _stage(progress, "通过皮肤管理器统一事务安装"):
            return install_many(runtime, packs, game, spine_requests=requests)


def installation_manifest() -> dict | None:
    record = existing_install_record() or {}
    requests = record.get("spine_replacements") or []
    if not requests:
        return None
    first = dict(requests[0])
    first["count"] = len(requests)
    return first


def restore(progress: ProgressCallback | None = None) -> list[str]:
    LOGGER.info("restore_start")
    record = existing_install_record() or {}
    if not record.get("spine_replacements"):
        LOGGER.info("restore_skipped reason=no_spine_replacements")
        return []
    game_dir = Path((record.get("game") or {}).get("game_dir") or "")
    from bazaar_skin_manager import explicit_install

    game = explicit_install(game_dir)
    with tempfile.TemporaryDirectory(prefix="bazaar-spine-restore-") as temp:
        root = Path(temp)
        with _stage(progress, "保留当前皮肤资产包"):
            packs = _staged_existing_packs(record, root)
            runtime = _staged_runtime(record, root)
        if packs:
            with _stage(progress, "移除 Spine 替换并重新安装皮肤资产"):
                install_many(runtime, packs, game, spine_requests=[])
        else:
            with _stage(progress, "恢复皮肤管理器托管的原始文件"):
                uninstall()
    LOGGER.info("restore_complete")
    return [str(item.get("target")) for item in record.get("native_patches") or []]
