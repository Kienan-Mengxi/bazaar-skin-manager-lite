#!/usr/bin/env python3
"""Unity Addressables catalog.bin CRC32 / zero-CRC bundle size patcher."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import tempfile
from pathlib import Path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_copy_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=destination.parent,
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def addressables_catalog_path_for_dir(game_dir: Path) -> Path:
    return (
        Path(game_dir)
        / "TheBazaar_Data"
        / "StreamingAssets"
        / "aa"
        / "catalog.bin"
    )


def catalog_references_bundle_crc(
    catalog_bytes: bytes,
    bundle_name: str,
    crc32: str,
) -> bool:
    """Return whether one catalog entry binds a bundle to the given CRC."""
    if not re.fullmatch(r"[0-9a-fA-F]{8}", str(crc32 or "")):
        return False
    encoded_name = bundle_name.encode("utf-8")
    name_positions = [
        match.start()
        for match in re.finditer(re.escape(encoded_name), catalog_bytes)
    ]
    if len(name_positions) != 1:
        return False
    search_start = name_positions[0] + len(encoded_name)
    search_end = min(len(catalog_bytes), search_start + 128)
    encoded_crc = struct.pack("<I", int(crc32, 16))
    return catalog_bytes.find(encoded_crc, search_start, search_end) >= 0


def prepare_native_catalog_patch(
    prepared_patches: list[dict],
    catalog: Path,
    staging: Path,
    backups_root: Path,
    *,
    source_catalog: Path | None = None,
) -> dict | None:
    """Prepare a staged catalog.bin patch updating CRC32 or zero-CRC bundle sizes."""
    if not prepared_patches:
        return None
    read_catalog = Path(source_catalog) if source_catalog is not None else catalog
    if not read_catalog.is_file():
        raise RuntimeError(f"Addressables catalog is missing: {read_catalog}")

    original = read_catalog.read_bytes()
    patched = bytearray(original)
    entries: list[dict] = []
    for item in prepared_patches:
        bundle_name = Path(item["target"]).name
        encoded_name = bundle_name.encode("utf-8")
        name_positions = [
            match.start()
            for match in re.finditer(re.escape(encoded_name), original)
        ]
        if len(name_positions) != 1:
            raise RuntimeError(
                f"Expected exactly one catalog entry for {bundle_name}; "
                f"found {len(name_positions)}."
            )
        search_start = name_positions[0] + len(encoded_name)
        search_end = min(len(original), search_start + 128)
        original_crc = int(item["original_crc32"], 16)
        patched_crc = int(item["patched_crc32"], 16)
        encoded_crc = struct.pack("<I", original_crc)
        crc_positions = []
        cursor = search_start
        while True:
            position = original.find(encoded_crc, cursor, search_end)
            if position < 0:
                break
            crc_positions.append(position)
            cursor = position + 1
        if len(crc_positions) == 1:
            crc_position = crc_positions[0]
            patched[crc_position : crc_position + 4] = struct.pack(
                "<I",
                patched_crc,
            )
            entries.append(
                {
                    "bundle": bundle_name,
                    "offset": crc_position,
                    "original_crc32": item["original_crc32"],
                    "patched_crc32": item["patched_crc32"],
                }
            )
        elif len(crc_positions) == 0:
            # Build 26592248+ (1.0.13175+) sets m_Crc = 0 for local Addressables
            # bundles (disabling Unity CRC checks). Verify the exact
            # AssetBundleRequestOptions layout:
            #   [u32 hash_len][hash bytes][u32 type_off][u32 hash_off][u32 crc=0][u32 bundle_size]
            # and update m_BundleSize to match the patched bundle on disk.
            original_size = int(
                item.get("original_size")
                or (
                    Path(item["backup"]).stat().st_size
                    if item.get("backup") and Path(item["backup"]).is_file()
                    else Path(item["target"]).stat().st_size
                )
            )
            patched_size = int(
                item.get("patched_size")
                or (
                    Path(item["staged"]).stat().st_size
                    if item.get("staged") and Path(item["staged"]).is_file()
                    else Path(item["target"]).stat().st_size
                )
            )
            size_offset: int | None = None
            if search_start + 4 <= len(original):
                hash_len = struct.unpack_from("<I", original, search_start)[0]
                options_offset = search_start + 4 + hash_len
                if (
                    1 <= hash_len <= 128
                    and options_offset + 16 <= len(original)
                ):
                    _type_off, _hash_off, crc_val, size_val = struct.unpack_from(
                        "<4I", original, options_offset
                    )
                    if crc_val == 0 and size_val == original_size:
                        size_offset = options_offset + 12
            if size_offset is None:
                raise RuntimeError(
                    f"Expected one CRC field near catalog entry {bundle_name}; "
                    f"found 0."
                )
            patched[size_offset : size_offset + 4] = struct.pack(
                "<I",
                patched_size,
            )
            entries.append(
                {
                    "bundle": bundle_name,
                    "offset": size_offset,
                    "mode": "zero_crc_bundle_size",
                    "original_size": original_size,
                    "patched_size": patched_size,
                }
            )
        else:
            raise RuntimeError(
                f"Expected one CRC field near catalog entry {bundle_name}; "
                f"found {len(crc_positions)}."
            )

    staged = staging / "catalog.bin"
    staged.write_bytes(patched)
    original_sha256 = hashlib.sha256(original).hexdigest()
    patched_sha256 = hashlib.sha256(patched).hexdigest()
    backup = backups_root / original_sha256 / "catalog.bin"
    return {
        "target": str(catalog),
        "backup": str(backup),
        "original_sha256": original_sha256,
        "patched_sha256": patched_sha256,
        "staged": str(staged),
        "entries": entries,
    }


def apply_native_catalog_patch(prepared: dict | None) -> dict | None:
    """Atomically back up, apply, and verify a staged catalog.bin patch."""
    if prepared is None:
        return None
    target = Path(prepared["target"])
    backup = Path(prepared["backup"])
    staged = Path(prepared["staged"])
    if backup.is_file():
        if _sha256_file(backup) != prepared["original_sha256"]:
            raise RuntimeError(
                f"Addressables catalog backup hash mismatch: {backup}"
            )
    else:
        _atomic_copy_file(target, backup)
    if _sha256_file(backup) != prepared["original_sha256"]:
        raise RuntimeError(
            f"Addressables catalog backup verification failed: {backup}"
        )
    try:
        _atomic_copy_file(staged, target)
        if _sha256_file(target) != prepared["patched_sha256"]:
            raise RuntimeError(
                f"Addressables catalog patch verification failed: {target}"
            )
    except Exception:
        _atomic_copy_file(backup, target)
        raise
    return {
        key: value
        for key, value in prepared.items()
        if key != "staged"
    }
