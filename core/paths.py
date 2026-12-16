#!/usr/bin/env python3
"""Path resolution for BazaarSkinLite (isolated portable data + bundled resources)."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def bundle_root() -> Path:
    """Read-only root containing bundled resources (PyInstaller _MEIPASS or repo dir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parents[1]


def app_dir() -> Path:
    """Writable directory beside the EXE (or project root during development)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resources_root() -> Path:
    return bundle_root() / "resources"


def data_root() -> Path:
    """Isolated data root: honors BAZAAR_SKIN_LITE_DATA_DIR, else <app_dir>/data."""
    override = os.environ.get("BAZAAR_SKIN_LITE_DATA_DIR")
    if override and override.strip():
        return Path(override.strip()).expanduser().resolve()
    return app_dir() / "data"


def mods_root() -> Path:
    return data_root() / "mods"


def manager_root() -> Path:
    return data_root() / "manager"


def workspaces_root() -> Path:
    return data_root() / "workspaces"


def settings_path() -> Path:
    return data_root() / "settings.json"


def logs_dir() -> Path:
    return data_root() / "logs"


def app_log_path() -> Path:
    return logs_dir() / "app.log"


def app_icon_path() -> Path:
    return resources_root() / "app.ico"


def hero_avatar_path(adapter_id: str) -> Path | None:
    slug = str(adapter_id or "").strip().lower()
    if not slug:
        return None
    candidate = resources_root() / "hero-avatars" / f"{slug}.png"
    return candidate if candidate.is_file() else None


def runtime_dll_path() -> Path:
    return resources_root() / "runtime" / "BazaarSkinManager.Runtime.dll"


def runtime_metadata_path() -> Path:
    return resources_root() / "runtime" / "runtime-build.json"


def spine_trigger_dll_path() -> Path:
    return resources_root() / "runtime" / "BazaarSpineTrigger.dll"


def bepinex_archive_path() -> Path:
    return resources_root() / "bepinex" / "BepInEx_win_x64_5.4.23.5.zip"


def adapters_dir() -> Path:
    return resources_root() / "adapters"


def hero_catalog_path() -> Path:
    return resources_root() / "hero-catalog.json"


def audio_route_catalog_path() -> Path:
    return resources_root() / "audio-route-catalog.json"


def spine_converter_path() -> Path:
    return resources_root() / "spine-converter" / "SpineSkeletonDataConverter.exe"


def spine_preview_background_path() -> Path:
    return resources_root() / "spine-preview" / "hero-select-background.jpg"
