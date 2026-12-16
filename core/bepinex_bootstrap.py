#!/usr/bin/env python3
"""BepInEx 5 detection, verification, and safe bootstrap installation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

from paths import manager_root as _default_manager_root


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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        delete=False,
    ) as stream:
        stream.write(text)
        temporary = Path(stream.name)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def doorstop_targets_bepinex(config_path: Path) -> bool:
    if not config_path.is_file():
        return False
    try:
        text = config_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    enabled = re.search(r"(?im)^\s*enabled\s*=\s*true\s*$", text) is not None
    target = re.search(
        r"(?im)^\s*target_?assembly\s*=\s*BepInEx[\\/]core[\\/]"
        r"BepInEx\.Preloader\.dll\s*$",
        text,
    ) is not None
    return enabled and target


def bepinex_status(
    game_dir: Path,
    *,
    required_paths: tuple[str, ...],
    bepinex_version: str,
    core_sha256_expected: str,
) -> dict:
    """Describe the shared BepInEx 5 bootstrap needed by the runtime."""
    game_dir = Path(game_dir).resolve()
    missing = [
        relative
        for relative in required_paths
        if not (game_dir / Path(relative)).is_file()
    ]
    doorstop_config = game_dir / "doorstop_config.ini"
    doorstop_ready = doorstop_targets_bepinex(doorstop_config)
    core = game_dir / "BepInEx" / "core" / "BepInEx.dll"
    core_sha256 = _sha256_file(core) if core.is_file() else None
    detected_version = (
        bepinex_version
        if core_sha256 and core_sha256.casefold() == core_sha256_expected
        else None
    )
    issues = [f"missing {relative}" for relative in missing]
    if doorstop_config.is_file() and not doorstop_ready:
        issues.append(
            "doorstop_config.ini does not enable the BepInEx 5 preloader"
        )
    return {
        "ready": not missing and doorstop_ready,
        "version": detected_version,
        "bootstrap_version": bepinex_version,
        "core_sha256": core_sha256,
        "game_dir": str(game_dir),
        "missing": missing,
        "doorstop_ready": doorstop_ready,
        "issues": issues,
    }


def safe_bepinex_archive_entries(
    archive: zipfile.ZipFile,
    *,
    required_paths: tuple[str, ...],
) -> list[zipfile.ZipInfo]:
    entries: list[zipfile.ZipInfo] = []
    names: set[str] = set()
    for entry in archive.infolist():
        normalized = entry.filename.replace("\\", "/")
        parts = Path(normalized).parts
        if (
            not normalized
            or normalized.startswith("/")
            or re.match(r"^[A-Za-z]:", normalized)
            or ".." in parts
        ):
            raise RuntimeError(
                f"unsafe path in bundled BepInEx archive: {entry.filename}"
            )
        if entry.is_dir():
            continue
        if normalized.casefold() in names:
            raise RuntimeError(
                f"duplicate path in bundled BepInEx archive: {entry.filename}"
            )
        names.add(normalized.casefold())
        entries.append(entry)
    missing = [
        relative
        for relative in required_paths
        if relative.casefold() not in names
    ]
    if missing:
        raise RuntimeError(
            "bundled BepInEx archive is incomplete: " + ", ".join(missing)
        )
    return entries


def ensure_bepinex(
    game_dir: Path,
    archive_path: Path,
    *,
    required_paths: tuple[str, ...],
    bepinex_version: str,
    core_sha256_expected: str,
    archive_sha256_expected: str,
    archive_filename: str,
    manager_version: str,
    record_path: Path | None = None,
    status_fn: Callable[[Path], dict] | None = None,
) -> dict:
    """Install the pinned official BepInEx 5 payload when it is absent."""
    game_dir = Path(game_dir).resolve()
    check_status = status_fn or (
        lambda d: bepinex_status(
            d,
            required_paths=required_paths,
            bepinex_version=bepinex_version,
            core_sha256_expected=core_sha256_expected,
        )
    )
    before = check_status(game_dir)
    if before["ready"]:
        return {
            **before,
            "installed": False,
            "source": "existing",
            "created_files": [],
        }
    archive_path = Path(archive_path).resolve()
    if not archive_path.is_file():
        raise RuntimeError(
            "BepInEx is required and the Skin Manager bootstrap payload is missing: "
            f"{archive_path}"
        )
    digest = _sha256_file(archive_path)
    if digest.casefold() != archive_sha256_expected:
        raise RuntimeError(
            "Bundled BepInEx SHA-256 verification failed; reinstall Skin Manager."
        )

    created: list[dict] = []
    with zipfile.ZipFile(archive_path, "r") as archive:
        entries = safe_bepinex_archive_entries(
            archive, required_paths=required_paths
        )
        with tempfile.TemporaryDirectory() as temp:
            staging = Path(temp)
            for entry in entries:
                relative = Path(entry.filename.replace("\\", "/"))
                staged = staging / relative
                staged.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry, "r") as source, staged.open("wb") as target:
                    shutil.copyfileobj(source, target)
            conflicts: list[str] = []
            for entry in entries:
                relative = Path(entry.filename.replace("\\", "/"))
                relative_text = relative.as_posix()
                target = game_dir / relative
                if not target.is_file():
                    continue
                is_loader_file = relative_text in {
                    "doorstop_config.ini",
                    "winhttp.dll",
                } or relative_text.startswith("BepInEx/core/")
                if (
                    is_loader_file
                    and _sha256_file(target) != _sha256_file(staging / relative)
                ):
                    conflicts.append(relative_text)
            if conflicts:
                raise RuntimeError(
                    "The selected game has a partial BepInEx installation with "
                    "conflicting loader files. Skin Manager did not overwrite it. "
                    "Back up or remove that incomplete loader, then deploy again. "
                    "Conflicts: "
                    + ", ".join(conflicts)
                )
            for entry in entries:
                relative = Path(entry.filename.replace("\\", "/"))
                target = game_dir / relative
                if target.exists():
                    continue
                staged = staging / relative
                _atomic_copy_file(staged, target)
                created.append(
                    {
                        "path": str(target),
                        "relative_path": relative.as_posix(),
                        "sha256": _sha256_file(target),
                    }
                )

    after = check_status(game_dir)
    if not after["ready"]:
        for item in reversed(created):
            Path(item["path"]).unlink(missing_ok=True)
        raise RuntimeError(
            "BepInEx bootstrap could not repair the selected game installation: "
            + "; ".join(after["issues"])
        )
    record = {
        "schema_version": 1,
        "manager_version": manager_version,
        "bepinex_version": bepinex_version,
        "archive": {
            "filename": archive_filename,
            "sha256": digest,
            "source": (
                "https://github.com/BepInEx/BepInEx/releases/download/"
                f"v{bepinex_version}/{archive_filename}"
            ),
        },
        "game_dir": str(game_dir),
        "created_files": created,
    }
    target_record_path = (
        record_path
        if record_path is not None
        else (_default_manager_root() / "bepinex-bootstrap.json")
    )
    _atomic_write_text(
        target_record_path,
        json.dumps(record, ensure_ascii=False, indent=2) + "\n",
    )
    return {
        **after,
        "installed": bool(created),
        "source": "skin-manager-bootstrap",
        "archive_sha256": digest,
        "created_files": created,
    }
