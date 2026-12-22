#!/usr/bin/env python3
"""Reversible runtime and external skin-pack manager for The Bazaar."""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable


from paths import (
    adapters_dir as _lite_adapters_dir,
    bepinex_archive_path as _lite_bepinex_archive_path,
    bundle_root as _lite_bundle_root,
    manager_root as _lite_manager_root,
    mods_root as _lite_mods_root,
    runtime_dll_path as _lite_runtime_dll_path,
    runtime_metadata_path as _lite_runtime_metadata_path,
    spine_trigger_dll_path as _lite_spine_trigger_dll_path,
)


APP_ID = "1617400"
MANAGER_VERSION = "1.6.1-lite"
PROJECT_ROOT = _lite_bundle_root()
DEFAULT_RUNTIME = _lite_runtime_dll_path()
DEFAULT_RUNTIME_METADATA = _lite_runtime_metadata_path()
DEFAULT_SPINE_TRIGGER_DLL = _lite_spine_trigger_dll_path()
SPINE_TRIGGER_CONFIG_FILENAME = "bazaar-spine-triggers.cfg"
PRELOAD_TEXTURE_MODE = "preload_unity_texture2d"
RUNTIME_CONFIG_FILENAME = "bazaar-skin-manager.the-bazaar.runtime.cfg"
BEPINEX_VERSION = "5.4.23.5"
BEPINEX_ARCHIVE_FILENAME = f"BepInEx_win_x64_{BEPINEX_VERSION}.zip"
DEFAULT_BEPINEX_ARCHIVE = _lite_bepinex_archive_path()
BEPINEX_ARCHIVE_SHA256 = (
    "82f9878551030f54657792c0740d9d51a09500eeae1fba21106b0c441e6732c4"
)
BEPINEX_CORE_SHA256 = (
    "8255b28902886085c578b9e427d3073c97002db85176d2090cdeda90ef14ce70"
)
BEPINEX_REQUIRED_PATHS = (
    "doorstop_config.ini",
    "winhttp.dll",
    "BepInEx/core/BepInEx.dll",
    "BepInEx/core/BepInEx.Preloader.dll",
)


def _load_bundle_patcher():
    try:
        from unity_bundle_texture_patch import patch_texture_bundle_many

        return patch_texture_bundle_many
    except ModuleNotFoundError:
        module_path = Path(__file__).resolve().with_name(
            "unity_bundle_texture_patch.py"
        )
        if not module_path.is_file():
            raise
        specification = importlib.util.spec_from_file_location(
            "unity_bundle_texture_patch",
            module_path,
        )
        if specification is None or specification.loader is None:
            raise RuntimeError(f"Cannot load Unity bundle patcher: {module_path}")
        module = importlib.util.module_from_spec(specification)
        sys.modules[specification.name] = module
        specification.loader.exec_module(module)
        return module.patch_texture_bundle_many


def _load_adapter_registry():
    from adapter_registry import AdapterRegistry

    return AdapterRegistry.load(_lite_adapters_dir())


SCENE_PLACEMENT_KEYS = (
    "MainMenu",
    "PvpScreen",
    "EndOfDayScreen",
    "EndOfGameScreen",
    "CollectionsScreen",
)
VALID_SCENE_PLACEMENT_KEYS = SCENE_PLACEMENT_KEYS


def normalize_scene_placements(raw: dict | None) -> dict[str, dict[str, float]]:
    """Normalize per-scene relative Spine offsets, omitting identity entries."""
    result: dict[str, dict[str, float]] = {}
    if not isinstance(raw, dict):
        return result
    for key, entry in raw.items():
        scene_name = str(key or "").strip()
        if scene_name not in VALID_SCENE_PLACEMENT_KEYS or not isinstance(entry, dict):
            continue
        try:
            dx = round(max(-500.0, min(500.0, float(entry.get("offset_x", 0.0)))), 1)
            dy = round(max(-500.0, min(500.0, float(entry.get("offset_y", 0.0)))), 1)
            sc = round(max(0.15, min(3.5, float(entry.get("scale_multiplier", 1.0)))), 3)
        except (TypeError, ValueError):
            continue
        if abs(dx) < 0.05 and abs(dy) < 0.05 and abs(sc - 1.0) < 0.001:
            continue
        result[scene_name] = {
            "offset_x": dx,
            "offset_y": dy,
            "scale_multiplier": sc,
        }
    return result


def build_spine_trigger_config_text(
    *,
    pvp_player_only: bool,
    scene_auto_normalize: bool,
    orig_dir: Path,
    active_prefixes: set[str] | list[str],
    rules: dict[str, str],
    scene_rules: dict[tuple[str, str], dict[str, float]],
    portrait_anim_rules: dict[str, dict] | None = None,
    live_portrait_enabled: bool = True,
    live_portrait_rules: dict[str, dict] | None = None,
) -> str:
    """Render bazaar-spine-triggers.cfg content."""
    lines = [
        "# BazaarSpineTrigger runtime config",
        f"@pvp_player_only={'1' if pvp_player_only else '0'}",
        f"@scene_auto_normalize={'1' if scene_auto_normalize else '0'}",
        f"@live_portrait_enabled={'1' if live_portrait_enabled else '0'}",
    ]
    sorted_prefixes = sorted({str(p).strip() for p in active_prefixes if str(p).strip()})
    if sorted_prefixes:
        lines.append(f"@active_prefixes={','.join(sorted_prefixes)}")
    lines.append(f"@orig_dir={orig_dir}")
    for prefix in sorted(rules):
        lines.append(f"{prefix}={rules[prefix]}")
    for prefix, scene_name in sorted(scene_rules):
        entry = scene_rules[(prefix, scene_name)]
        dx = float(entry.get("offset_x", 0.0))
        dy = float(entry.get("offset_y", 0.0))
        sc = float(entry.get("scale_multiplier", 1.0))
        lines.append(f"@scene.{prefix}.{scene_name}={dx:.1f},{dy:.1f},{sc:.3f}")
    for prefix in sorted(portrait_anim_rules or {}):
        pa = (portrait_anim_rules or {})[prefix]
        fpath = str(pa.get("file") or "").strip()
        cols = int(pa.get("cols", 0))
        rows = int(pa.get("rows", 0))
        frames = int(pa.get("frames", 0))
        fps = float(pa.get("fps", 0.0))
        if fpath and cols > 0 and rows > 0 and frames > 0 and fps > 0.1:
            lines.append(f"@portrait_anim.{prefix}={fpath}|{cols}|{rows}|{frames}|{fps:.2f}")
    for prefix in sorted(live_portrait_rules or {}):
        lp = (live_portrait_rules or {})[prefix]
        skel_dir = str(lp.get("skel_dir") or "").strip()
        anim = str(lp.get("animation") or "Idle").strip() or "Idle"
        rx_norm = float(lp.get("rx_norm", 0.5))
        ry_norm = float(lp.get("ry_norm", 1.0))
        ppu_norm = float(lp.get("ppu_norm", 0.0))
        ox = float(lp.get("offset_x", 0.0))
        oy = float(lp.get("offset_y", 0.0))
        sc = float(lp.get("scale", 1.0))
        hide_list = [str(s).strip() for s in (lp.get("hide_slots") or []) if str(s).strip()]
        hide_csv = ",".join(hide_list)
        if skel_dir and ppu_norm > 1e-6:
            lines.append(
                f"@live_portrait.{prefix}={skel_dir}|{anim}|{rx_norm:.6f}|{ry_norm:.6f}|{ppu_norm:.8f}|{ox:.1f}|{oy:.1f}|{sc:.3f}|{hide_csv}"
            )
    return "\n".join(lines) + "\n"


def spine_record_adapter_id(item: dict) -> str:
    """Single source of truth for reading adapter_id from a spine_replacements record."""
    if not isinstance(item, dict):
        return ""
    top = str(item.get("adapter_id") or "").strip()
    if top:
        return top
    target = item.get("target") or {}
    return str(target.get("adapter_id") or "").strip() if isinstance(target, dict) else ""


def spine_record_prefix(item: dict) -> str:
    """Single source of truth for reading resolved Spine prefix from a spine_replacements record."""
    if not isinstance(item, dict):
        return ""
    for bundle_list_key in ("deployed_bundles", "bundles"):
        for b in item.get(bundle_list_key) or []:
            if isinstance(b, dict) and str(b.get("prefix") or "").strip():
                return str(b["prefix"]).strip()
    target = item.get("target") or {}
    return str(target.get("prefix") or "").strip() if isinstance(target, dict) else ""


def sync_spine_trigger_plugin(
    game: "GameInstall",
    spine_requests: list[dict],
    *,
    pvp_player_only: bool = False,
    scene_auto_normalize: bool = True,
    has_audio_packs: bool = False,
    portrait_anim_rules: dict[str, dict] | None = None,
    live_portrait_enabled: bool = True,
    live_portrait_rules: dict[str, dict] | None = None,
) -> dict | None:
    """Install or remove the lightweight PvP Spine animation, scene placement, animated/live portrait, opponent-restore & AudioListener plugin."""
    plugin_dest = (
        game.game_dir
        / "BepInEx"
        / "plugins"
        / "BazaarSkinManagerRuntime"
        / DEFAULT_SPINE_TRIGGER_DLL.name
    )
    config_dest = (
        game.game_dir / "BepInEx" / "config" / SPINE_TRIGGER_CONFIG_FILENAME
    )
    rules: dict[str, str] = {}
    scene_rules: dict[tuple[str, str], dict[str, float]] = {}
    active_prefixes: set[str] = set()
    clean_portrait_anims: dict[str, dict] = {}
    for pfx, pa in (portrait_anim_rules or {}).items():
        if isinstance(pa, dict) and str(pa.get("file") or "").strip():
            clean_portrait_anims[str(pfx).strip()] = dict(pa)
    clean_live_portraits: dict[str, dict] = {}
    for pfx, lp in (live_portrait_rules or {}).items():
        if isinstance(lp, dict) and str(lp.get("skel_dir") or "").strip():
            clean_live_portraits[str(pfx).strip()] = dict(lp)
    for item in spine_requests or []:
        prefix = spine_record_prefix(item)
        if prefix:
            active_prefixes.add(prefix)
        pvp_anim = str(item.get("pvp_animation") or "").strip()
        if prefix and pvp_anim and pvp_anim != "idle":
            rules[prefix] = pvp_anim
        norm_scenes = normalize_scene_placements(item.get("scene_placements"))
        if prefix:
            for scene_name, cfg in norm_scenes.items():
                scene_rules[(prefix, scene_name)] = cfg

    need_plugin = (
        bool(rules)
        or bool(scene_rules)
        or bool(clean_portrait_anims)
        or bool(clean_live_portraits)
        or ((pvp_player_only or scene_auto_normalize) and bool(active_prefixes))
        or bool(has_audio_packs)
    )
    if not need_plugin:
        if plugin_dest.is_file():
            plugin_dest.unlink()
        if config_dest.is_file():
            config_dest.unlink()
        return None

    if not DEFAULT_SPINE_TRIGGER_DLL.is_file():
        return None

    orig_dir = (mods_root() / "_orig_spine").resolve()
    plugin_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DEFAULT_SPINE_TRIGGER_DLL, plugin_dest)
    cfg_text = build_spine_trigger_config_text(
        pvp_player_only=pvp_player_only,
        scene_auto_normalize=scene_auto_normalize,
        orig_dir=orig_dir,
        active_prefixes=active_prefixes,
        rules=rules,
        scene_rules=scene_rules,
        portrait_anim_rules=clean_portrait_anims,
        live_portrait_enabled=live_portrait_enabled,
        live_portrait_rules=clean_live_portraits,
    )
    atomic_write_text(config_dest, cfg_text)
    return {
        "plugin": str(plugin_dest),
        "config": str(config_dest),
        "orig_dir": str(orig_dir),
        "pvp_player_only": bool(pvp_player_only),
        "scene_auto_normalize": bool(scene_auto_normalize),
        "live_portrait_enabled": bool(live_portrait_enabled),
        "active_prefixes": sorted(active_prefixes),
        "rules": rules,
        "scene_rules": {
            f"{p}.{s}": v for (p, s), v in sorted(scene_rules.items())
        },
        "portrait_anim_rules": clean_portrait_anims,
        "live_portrait_rules": {
            pfx: {
                "skel_dir": str(v.get("skel_dir") or ""),
                "animation": str(v.get("animation") or "Idle"),
                "offset_x": float(v.get("offset_x", 0.0)),
                "offset_y": float(v.get("offset_y", 0.0)),
                "scale": float(v.get("scale", 1.0)),
                "hide_slots_count": len(v.get("hide_slots") or []),
            }
            for pfx, v in sorted(clean_live_portraits.items())
        },
    }


def configure_runtime_mods_root(game: "GameInstall") -> Path:
    """Persist the manager-owned pack root for the Unity/BepInEx runtime.

    Unity's implementation of SpecialFolder.LocalApplicationData is not
    reliable enough to serve as an implicit cross-process contract. Preserve
    all existing BepInEx settings and update only General.ModsRoot.
    """
    config_path = (
        game.game_dir / "BepInEx" / "config" / RUNTIME_CONFIG_FILENAME
    )
    root_value = str(mods_root().resolve())
    if config_path.is_file():
        text = config_path.read_text(encoding="utf-8-sig")
        enabled_pattern = re.compile(r"(?im)^Enabled\s*=.*$")
        if enabled_pattern.search(text):
            text = enabled_pattern.sub("Enabled = true", text, count=1)
        pattern = re.compile(r"(?m)^ModsRoot\s*=.*$")
        if pattern.search(text):
            text = pattern.sub(
                lambda _match: f"ModsRoot = {root_value}",
                text,
                count=1,
            )
        else:
            separator = "" if text.endswith(("\n", "\r")) else "\n"
            text += f"{separator}\n[General]\nModsRoot = {root_value}\n"
    else:
        text = (
            "[General]\n\n"
            "Enabled = true\n"
            f"ModsRoot = {root_value}\n"
            "UiRescanSeconds = 2\n"
        )
    atomic_write_text(config_path, text)
    return config_path


def owned_skin_sync_runtime_ready(
    game: "GameInstall",
    runtime_dll: Path | None = None,
) -> bool:
    """Return True if BepInEx + BazaarSkinManager.Runtime.dll + ModsRoot config are ready
    to export owned-hero-skins.json on next game launch (even with zero skin packs installed)."""
    if game is None or not game.complete:
        return False
    if not bepinex_status(game.game_dir).get("ready"):
        return False
    runtime = (runtime_dll or DEFAULT_RUNTIME).resolve()
    plugin_dest = (
        game.game_dir
        / "BepInEx"
        / "plugins"
        / "BazaarSkinManagerRuntime"
        / runtime.name
    )
    if not plugin_dest.is_file():
        return False
    if runtime.is_file():
        try:
            if plugin_dest.stat().st_size != runtime.stat().st_size:
                return False
            if sha256_file(plugin_dest) != sha256_file(runtime):
                return False
        except OSError:
            return False
    config_path = game.game_dir / "BepInEx" / "config" / RUNTIME_CONFIG_FILENAME
    if not config_path.is_file():
        return False
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except OSError:
        return False
    enabled_match = re.search(r"(?im)^\s*Enabled\s*=\s*(.+?)\s*$", text)
    if enabled_match and enabled_match.group(1).strip().casefold() != "true":
        return False
    mods_match = re.search(r"(?im)^\s*ModsRoot\s*=\s*(.+?)\s*$", text)
    if not mods_match:
        return False
    configured_root = mods_match.group(1).strip().strip('"')
    if not configured_root:
        return False
    try:
        return (
            Path(configured_root).resolve().as_posix().casefold()
            == mods_root().resolve().as_posix().casefold()
        )
    except OSError:
        return configured_root.casefold() == str(mods_root().resolve()).casefold()


def bootstrap_owned_skin_sync(
    game: "GameInstall",
    runtime_dll: Path | None = None,
) -> dict:
    """Deploy ONLY BepInEx + BazaarSkinManager.Runtime.dll + runtime config so the game
    exports owned-hero-skins.json on launch without installing any custom skin pack or
    modifying any game .bundle / catalog.bin file."""
    if not game.complete:
        raise FileNotFoundError(
            f"The Bazaar install is incomplete: {game.game_dir}"
        )
    runtime = (runtime_dll or DEFAULT_RUNTIME).resolve()
    if not runtime.is_file():
        raise FileNotFoundError(f"Runtime plugin not found: {runtime}")

    bepinex = ensure_bepinex(game.game_dir)
    mods_root().mkdir(parents=True, exist_ok=True)
    manager_root().mkdir(parents=True, exist_ok=True)
    repair_inherited_acl(mods_root())
    repair_inherited_acl(manager_root())

    plugin_dir = game.game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_dest = plugin_dir / runtime.name
    need_copy = True
    if plugin_dest.is_file():
        try:
            need_copy = sha256_file(plugin_dest) != sha256_file(runtime)
        except OSError:
            need_copy = True
    if need_copy:
        shutil.copy2(runtime, plugin_dest)

    runtime_config = configure_runtime_mods_root(game)
    compat_path = runtime_compatibility_path()
    atomic_write_text(compat_path, serialized_json(runtime_compatibility_payload(game)))

    return {
        "bepinex": bepinex,
        "plugin": str(plugin_dest),
        "runtime_config": str(runtime_config),
        "compatibility": str(compat_path),
        "snapshot_path": str(manager_root() / "owned-hero-skins.json"),
    }


def _read_runtime_cfg_mods_root(game_dir: Path) -> Path | None:
    config_path = game_dir / "BepInEx" / "config" / RUNTIME_CONFIG_FILENAME
    if not config_path.is_file():
        return None
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    match = re.search(r"(?im)^\s*ModsRoot\s*=\s*(.+?)\s*$", text)
    if not match:
        return None
    raw = match.group(1).strip().strip('"')
    if not raw:
        return None
    try:
        return Path(os.path.expandvars(raw)).expanduser()
    except OSError:
        return None


def _path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError):
        return False


def _manifest_matches_game(record: dict, game_dir: Path) -> bool:
    try:
        game_resolved = game_dir.resolve().as_posix().casefold()
    except OSError:
        game_resolved = str(game_dir).casefold()
    rec_game_dir = str((record.get("game") or {}).get("game_dir") or "").strip()
    if rec_game_dir:
        try:
            if Path(rec_game_dir).resolve().as_posix().casefold() == game_resolved:
                return True
        except OSError:
            if rec_game_dir.casefold() == str(game_dir).casefold():
                return True
    plugin_path = str((record.get("plugin") or {}).get("path") or "").strip()
    if plugin_path and _path_is_within(Path(plugin_path), game_dir):
        return True
    for item in record.get("native_patches") or []:
        tgt = str((item or {}).get("target") or "").strip()
        if tgt and _path_is_within(Path(tgt), game_dir):
            return True
    return False


def _find_external_manager_candidates(game: "GameInstall") -> list[tuple[Path, str]]:
    """Locate external skin-manager `manager/` directories (excluding our own) that may hold
    the original backups and install-manifest.json for ``game``."""
    own_mgr = manager_root().resolve().as_posix().casefold()
    candidates: list[tuple[Path, str]] = []
    seen: set[str] = {own_mgr}

    def _add(mgr_dir: Path, label: str) -> None:
        try:
            key = mgr_dir.resolve().as_posix().casefold()
        except OSError:
            return
        if key in seen:
            return
        seen.add(key)
        candidates.append((mgr_dir, label))

    cfg_mods = _read_runtime_cfg_mods_root(game.game_dir)
    if cfg_mods is not None:
        _add(cfg_mods.parent / "manager", "另一份大巴扎皮肤管理器")

    local_app = os.environ.get("LOCALAPPDATA")
    base_local = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
    _add(base_local / "BazaarSkinManager" / "manager", "原版 BazaarSkinManager")
    _add(base_local / "BazaarSkinManagerLite" / "manager", "旧版 BazaarSkinManagerLite")

    matched: list[tuple[Path, str]] = []
    for mgr_dir, label in candidates:
        manifest_path = mgr_dir / "install-manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            record = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict) and _manifest_matches_game(record, game.game_dir):
            matched.append((mgr_dir, label))
    return matched


def _external_plugin_artifacts(game_dir: Path) -> list[Path]:
    rel_paths = [
        Path("BepInEx") / "plugins" / "BazaarSkinManagerRuntime",
        Path("BepInEx") / "plugins" / "BazaarSpineTrigger",
        Path("BepInEx") / "plugins" / "_orig_spine",
        Path("BepInEx") / "config" / RUNTIME_CONFIG_FILENAME,
        Path("BepInEx") / "config" / SPINE_TRIGGER_CONFIG_FILENAME,
    ]
    found: list[Path] = []
    for rel in rel_paths:
        p = game_dir / rel
        if p.exists():
            found.append(p)
    return found


def inspect_external_manager(game: "GameInstall") -> dict:
    """Inspect external skin-manager installation artifacts & backup availability for ``game``."""
    artifacts = _external_plugin_artifacts(game.game_dir)
    artifact_rels = [
        p.relative_to(game.game_dir).as_posix() for p in artifacts
    ]
    matches = _find_external_manager_candidates(game)
    if not matches:
        return {
            "has_manifest": False,
            "source_label": "未找到原管理器备份（可能已删除或来自未知工具）",
            "external_manager_dir": None,
            "manifest_path": None,
            "restorable_bundles": 0,
            "missing_backup_bundles": [],
            "has_catalog_backup": False,
            "deployed_pack_names": [],
            "plugin_artifacts": artifact_rels,
        }

    ext_mgr, label = matches[0]
    manifest_path = ext_mgr / "install-manifest.json"
    record = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    restorable = 0
    missing_backups: list[str] = []
    for item in record.get("native_patches") or []:
        if not isinstance(item, dict):
            continue
        target = Path(str(item.get("target") or ""))
        backup = Path(str(item.get("backup") or ""))
        if backup.is_file():
            restorable += 1
        elif target.name:
            missing_backups.append(target.name)

    catalog_patch = record.get("native_catalog_patch") or {}
    has_catalog_backup = bool(
        isinstance(catalog_patch, dict)
        and catalog_patch.get("backup")
        and Path(str(catalog_patch["backup"])).is_file()
    )
    pack_names = [
        str(p.get("id") or Path(str(p.get("path") or "")).name)
        for p in (record.get("packs") or [])
        if isinstance(p, dict)
    ]
    return {
        "has_manifest": True,
        "source_label": label,
        "external_manager_dir": str(ext_mgr),
        "manifest_path": str(manifest_path),
        "restorable_bundles": restorable,
        "missing_backup_bundles": missing_backups,
        "has_catalog_backup": has_catalog_backup,
        "deployed_pack_names": pack_names,
        "plugin_artifacts": artifact_rels,
    }


def _scan_stale_modded_default_heroes(game: "GameInstall") -> list[str]:
    """Quick read-only scan of the 8 default hero Spine bundles to detect modded bundles
    whose original .skel was replaced by .json without an available backup."""
    default_targets = (
        ("Vanessa（瓦内莎）", "skin_van_01_assets_all.bundle", "Skin_VAN_01a"),
        ("Pygmalien（猪猪）", "skin_pyg_01_assets_all.bundle", "Skin_PYG_01a"),
        ("Dooley（机宝）", "skin_doo_01_assets_all.bundle", "Skin_DOO_01a"),
        ("Mak（马克）", "skin_mak_01_assets_all.bundle", "Skin_MAK_01a"),
        ("Stelle（斯黛尔）", "skin_ste_01_assets_all.bundle", "Skin_STE_01a"),
        ("Jules（厨师）", "skin_jul_01_assets_all.bundle", "Skin_JUL_01a"),
        ("Karnok（猎人）", "skin_kar_01_assets_all.bundle", "Skin_KAR_01a"),
        ("The Dragons（双龙）", "skin_dra_01_assets_all.bundle", "Skin_DRA_01a"),
    )
    aa_dir = game.game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "StandaloneWindows64"
    if not aa_dir.is_dir():
        return []
    try:
        import UnityPy
    except Exception:
        return []

    stale: list[str] = []
    for hero_label, bundle_name, prefix in default_targets:
        bundle_path = aa_dir / bundle_name
        if not bundle_path.is_file():
            continue
        try:
            env = UnityPy.load(bundle_path.read_bytes())
            names = {
                getattr(obj.read(), "m_Name", "")
                for obj in env.objects
                if obj.type.name == "TextAsset"
            }
            if f"{prefix}.skel" not in names and f"{prefix}.json" in names:
                stale.append(hero_label)
        except Exception:
            continue
    return stale


def restore_external_manager(game: "GameInstall") -> dict:
    """Restore original game files backed up by an external skin manager and clean its
    conflicting BepInEx skin plugins/configs without touching unrelated mods or BepInEx core."""
    if not game.complete:
        raise FileNotFoundError(f"The Bazaar install is incomplete: {game.game_dir}")

    matches = _find_external_manager_candidates(game)
    source_label = matches[0][1] if matches else "未知第三方管理器"
    restored_bundles: list[str] = []
    restored_catalog = False
    unrestored_files: list[str] = []
    cleaned_plugins: list[str] = []

    for ext_mgr, _label in matches:
        manifest_path = ext_mgr / "install-manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            record = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(record, dict):
            continue

        retained_backups: list[str] = []

        # 1. Restore Addressables catalog.bin if backed up
        catalog_patch = record.get("native_catalog_patch")
        if isinstance(catalog_patch, dict) and catalog_patch.get("target"):
            target = Path(str(catalog_patch["target"]))
            backup = Path(str(catalog_patch.get("backup") or ""))
            orig_sha = str(catalog_patch.get("original_sha256") or "")
            patched_sha = str(catalog_patch.get("patched_sha256") or "")
            cur_sha = sha256_file(target) if target.is_file() else None
            backup_ok = bool(backup.is_file() and orig_sha and sha256_file(backup) == orig_sha)
            if cur_sha == orig_sha:
                if backup.is_file():
                    backup.unlink(missing_ok=True)
            elif backup_ok and (cur_sha is None or cur_sha == patched_sha):
                atomic_copy_file(backup, target)
                backup.unlink(missing_ok=True)
                restored_catalog = True
            else:
                unrestored_files.append(target.name or "catalog.bin")
                if backup.is_file():
                    retained_backups.append(str(backup))

        # 2. Restore patched native .bundle files in reverse order
        for item in reversed(record.get("native_patches") or []):
            if not isinstance(item, dict) or not item.get("target"):
                continue
            target = Path(str(item["target"]))
            backup = Path(str(item.get("backup") or ""))
            orig_sha = str(item.get("original_sha256") or "")
            patched_sha = str(item.get("patched_sha256") or "")
            cur_sha = sha256_file(target) if target.is_file() else None
            backup_ok = bool(backup.is_file() and orig_sha and sha256_file(backup) == orig_sha)
            if cur_sha == orig_sha:
                if backup.is_file():
                    backup.unlink(missing_ok=True)
                continue
            if backup_ok and (cur_sha is None or cur_sha == patched_sha):
                atomic_copy_file(backup, target)
                backup.unlink(missing_ok=True)
                restored_bundles.append(target.name)
            else:
                unrestored_files.append(target.name)
                if backup.is_file():
                    retained_backups.append(str(backup))

        # 3. Clean external manager's own deployed pack folders (strictly inside its mods/ dir)
        ext_mods_dir = ext_mgr.parent / "mods"
        for pack_rec in record.get("packs") or []:
            if not isinstance(pack_rec, dict) or not pack_rec.get("path"):
                continue
            p = Path(str(pack_rec["path"]))
            if p.is_dir() and ext_mods_dir.is_dir() and _path_is_within(p, ext_mods_dir):
                shutil.rmtree(p, ignore_errors=True)

        # 4. Clean external manager manifest & compatibility file if no backups retained
        compat_file = ext_mgr / "runtime-compatibility.json"
        if compat_file.is_file():
            compat_file.unlink(missing_ok=True)
        if not retained_backups and manifest_path.is_file():
            manifest_path.unlink(missing_ok=True)

    # 5. Clean conflicting BepInEx skin plugins & configs in game_dir (leaving BepInEx core & other mods intact)
    for artifact in _external_plugin_artifacts(game.game_dir):
        rel = artifact.relative_to(game.game_dir).as_posix()
        try:
            if artifact.is_dir():
                shutil.rmtree(artifact)
            elif artifact.is_file():
                artifact.unlink()
            cleaned_plugins.append(rel)
        except OSError:
            pass

    stale_modded_heroes: list[str] = []
    if (not matches) or unrestored_files:
        stale_modded_heroes = _scan_stale_modded_default_heroes(game)

    needs_steam_verify = bool(unrestored_files or stale_modded_heroes)
    return {
        "has_manifest": bool(matches),
        "source_label": source_label,
        "restored_bundles": restored_bundles,
        "restored_catalog": restored_catalog,
        "cleaned_plugins": cleaned_plugins,
        "unrestored_files": unrestored_files,
        "stale_modded_heroes": stale_modded_heroes,
        "needs_steam_verify": needs_steam_verify,
    }


@dataclass
class GameInstall:
    game_dir: Path
    manifest: Path | None
    build_id: str | None
    complete: bool


def game_is_complete(game_dir: Path) -> bool:
    return (
        (game_dir / "TheBazaar.exe").is_file()
        and (game_dir / "TheBazaar_Data").is_dir()
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_release_info(runtime: Path) -> dict:
    digest = sha256_file(runtime)
    metadata_path = runtime.with_name("runtime-build.json")
    if not metadata_path.is_file() and runtime.resolve() == DEFAULT_RUNTIME.resolve():
        metadata_path = DEFAULT_RUNTIME_METADATA

    version = None
    if metadata_path.is_file():
        payload = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        expected_hash = payload.get("sha256")
        if expected_hash and expected_hash.casefold() != digest.casefold():
            raise RuntimeError(
                "runtime metadata SHA-256 does not match the selected DLL"
            )
        version = payload.get("version")

    return {
        "version": version,
        "source_path": str(runtime.resolve()),
        "sha256": digest,
    }


def local_app_data() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    if value:
        return Path(value)
    return Path.home() / "AppData" / "Local"


def mods_root() -> Path:
    return _lite_mods_root()


def manager_root() -> Path:
    return _lite_manager_root()


from bepinex_bootstrap import (
    bepinex_status as _bepinex_status_impl,
    doorstop_targets_bepinex as _doorstop_targets_bepinex,
    ensure_bepinex as _ensure_bepinex_impl,
    safe_bepinex_archive_entries as _safe_bepinex_archive_entries_impl,
)
from catalog_patcher import (
    addressables_catalog_path_for_dir as _addressables_catalog_path_for_dir,
    apply_native_catalog_patch,
    catalog_references_bundle_crc,
    prepare_native_catalog_patch as _prepare_native_catalog_patch_impl,
)


def bepinex_bootstrap_record_path() -> Path:
    return manager_root() / "bepinex-bootstrap.json"


def bepinex_status(game_dir: Path) -> dict:
    """Describe the shared BepInEx 5 bootstrap needed by our runtime."""
    return _bepinex_status_impl(
        game_dir,
        required_paths=BEPINEX_REQUIRED_PATHS,
        bepinex_version=BEPINEX_VERSION,
        core_sha256_expected=BEPINEX_CORE_SHA256,
    )


def _safe_bepinex_archive_entries(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    return _safe_bepinex_archive_entries_impl(
        archive,
        required_paths=BEPINEX_REQUIRED_PATHS,
    )


def ensure_bepinex(
    game_dir: Path,
    archive_path: Path = DEFAULT_BEPINEX_ARCHIVE,
) -> dict:
    """Install the pinned official BepInEx 5 payload when it is absent."""
    return _ensure_bepinex_impl(
        game_dir,
        archive_path,
        required_paths=BEPINEX_REQUIRED_PATHS,
        bepinex_version=BEPINEX_VERSION,
        core_sha256_expected=BEPINEX_CORE_SHA256,
        archive_sha256_expected=BEPINEX_ARCHIVE_SHA256,
        archive_filename=BEPINEX_ARCHIVE_FILENAME,
        manager_version=MANAGER_VERSION,
        record_path=bepinex_bootstrap_record_path(),
        status_fn=bepinex_status,
    )


def runtime_compatibility_path() -> Path:
    return manager_root() / "runtime-compatibility.json"


def logical_drive_roots() -> list[Path]:
    """Return mounted Windows drive roots without requiring WMI or PowerShell."""
    if sys.platform != "win32":
        return []
    try:
        import ctypes

        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []
    return [
        Path(f"{chr(ord('A') + index)}:\\")
        for index in range(26)
        if mask & (1 << index)
    ]


def common_steam_locations(
    drive_roots: Iterable[Path] | None = None,
) -> list[Path]:
    """Enumerate conventional Steam roots on every mounted drive."""
    locations: list[Path] = []
    for drive in drive_roots if drive_roots is not None else logical_drive_roots():
        locations.extend(
            [
                drive / "SteamLibrary",
                drive / "Steam",
                drive / "Program Files (x86)" / "Steam",
                drive / "Program Files" / "Steam",
            ]
        )
    return locations


def steam_roots() -> list[Path]:
    roots: list[Path] = []
    if sys.platform == "win32":
        try:
            import winreg

            for hive, key_path in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(hive, key_path) as key:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                roots.append(Path(winreg.QueryValueEx(key, name)[0]))
                            except OSError:
                                pass
                except OSError:
                    pass
        except ImportError:
            pass

    roots.extend(common_steam_locations())
    # Retain these paths when running detection in a non-Windows test host.
    roots.extend(
        (Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam"))
    )

    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def find_steam_executable(roots: Iterable[Path] | None = None) -> Path | None:
    for root in roots if roots is not None else steam_roots():
        executable = root / "steam.exe"
        if executable.is_file():
            return executable.resolve()
    return None


def parse_libraryfolders(text: str) -> list[Path]:
    libraries: list[Path] = []
    for match in re.finditer(r'"path"\s*"([^"]+)"', text, re.IGNORECASE):
        libraries.append(Path(match.group(1).replace(r"\\", "\\")))
    return libraries


def parse_manifest(text: str) -> tuple[str | None, str | None]:
    install_match = re.search(r'"installdir"\s*"([^"]+)"', text, re.IGNORECASE)
    build_match = re.search(r'"buildid"\s*"([^"]+)"', text, re.IGNORECASE)
    return (
        install_match.group(1) if install_match else None,
        build_match.group(1) if build_match else None,
    )


def library_roots(roots: Iterable[Path] | None = None) -> list[Path]:
    result: list[Path] = []
    for steam_root in roots or steam_roots():
        result.append(steam_root)
        vdf = steam_root / "steamapps" / "libraryfolders.vdf"
        try:
            if vdf.is_file():
                result.extend(parse_libraryfolders(vdf.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass

    unique: list[Path] = []
    seen: set[str] = set()
    for root in result:
        key = str(root).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def detect_installs(roots: Iterable[Path] | None = None) -> list[GameInstall]:
    installs: list[GameInstall] = []
    for library in library_roots(roots):
        manifest = library / "steamapps" / f"appmanifest_{APP_ID}.acf"
        build_id = None
        try:
            has_manifest = manifest.is_file()
        except OSError:
            continue
        if has_manifest:
            try:
                text = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            install_dir, build_id = parse_manifest(text)
            if not install_dir:
                continue
            game_dir = library / "steamapps" / "common" / install_dir
            manifest_value: Path | None = manifest
        else:
            # Steam can retain app 1617400 in libraryfolders.vdf while its
            # appmanifest is temporarily absent. Keep the known directory as
            # an incomplete candidate so diagnostics explain the real state.
            game_dir = library / "steamapps" / "common" / "The Bazaar"
            if not game_dir.exists():
                continue
            manifest_value = None
        installs.append(
            GameInstall(
                game_dir=game_dir,
                manifest=manifest_value,
                build_id=build_id,
                complete=game_is_complete(game_dir),
            )
        )

    unique: list[GameInstall] = []
    seen: set[str] = set()
    for install in installs:
        key = str(install.game_dir.resolve()).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(install)
    return unique


def explicit_install(game_dir: Path) -> GameInstall:
    game_dir = game_dir.resolve()
    steamapps = game_dir.parent.parent
    manifest = steamapps / f"appmanifest_{APP_ID}.acf"
    build_id = None
    if manifest.is_file():
        _, build_id = parse_manifest(
            manifest.read_text(encoding="utf-8", errors="replace")
        )
    return GameInstall(
        game_dir=game_dir,
        manifest=manifest if manifest.is_file() else None,
        build_id=build_id,
        complete=game_is_complete(game_dir),
    )


def recorded_install(record: dict) -> GameInstall:
    """Rehydrate an install record without discarding Steam build metadata."""
    game_record = record.get("game") or {}
    game_dir = Path(game_record["game_dir"]).resolve()

    for detected in detect_installs():
        if detected.game_dir.resolve() == game_dir:
            return detected

    manifest_value = game_record.get("manifest")
    manifest = Path(manifest_value) if manifest_value else None
    build_id = game_record.get("build_id")
    if manifest and manifest.is_file():
        _, current_build_id = parse_manifest(
            manifest.read_text(encoding="utf-8", errors="replace")
        )
        build_id = current_build_id

    return GameInstall(
        game_dir=game_dir,
        manifest=manifest if manifest and manifest.is_file() else None,
        build_id=build_id,
        complete=game_is_complete(game_dir),
    )


def validate_pack(pack_dir: Path) -> list[str]:
    errors: list[str] = []
    manifest_path = pack_dir / "mod.json"
    if not manifest_path.is_file():
        return [f"missing {manifest_path}"]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not manifest.get("id"):
        errors.append("id is required")
    target = manifest.get("target") or {}
    registry = _load_adapter_registry()
    adapter = registry.find(str(target.get("hero") or ""), str(target.get("skin") or ""))
    if adapter is None:
        errors.append(
            "no verified adapter for target: "
            f"{target.get('hero')} / {target.get('skin')}; "
            "update Skin Manager or choose a target supported by this build"
        )
    elif target.get("skin_name_contains") != adapter.skin_name_contains:
        errors.append(
            "target.skin_name_contains does not match verified adapter"
        )
    adapter_claim = manifest.get("adapter")
    if adapter_claim and adapter:
        if adapter_claim.get("id") != adapter.adapter_id:
            errors.append("manifest adapter.id does not match target adapter")
        if adapter_claim.get("version") != adapter.adapter_version:
            errors.append("manifest adapter.version does not match target adapter")

    verified_visuals = {
        item["slot"]: item
        for item in ((adapter.payload.get("visual_replacements") or []) if adapter else [])
    }

    pack_prefix = pack_dir.resolve()
    native_targets: dict[tuple[str, ...], tuple[str, tuple[str, ...]]] = {}
    native_assets: dict[tuple[tuple[str, ...], str], str] = {}
    for replacement in manifest.get("visual_replacements", []):
        slot = replacement.get("slot")
        verified = verified_visuals.get(slot)
        # A missing target adapter already produces the actionable error above.
        # Do not turn that single compatibility problem into one misleading
        # "slot is not declared" error for every asset in the pack.
        if adapter_claim and adapter is not None and verified is None:
            errors.append(f"slot is not declared by verified adapter: {slot}")
        elif adapter_claim and adapter is not None and verified is not None:
            for field in (
                "direct_only",
                "match_mode",
                "match_names",
                "pixels_per_unit",
                "scale_multiplier",
                "additional_deployments",
            ):
                if replacement.get(field) != verified.get(field):
                    errors.append(
                        f"slot {slot} field {field} does not match verified adapter"
                    )
            if replacement.get("deployment") != verified.get("deployment"):
                errors.append(
                    f"slot {slot} deployment does not match verified adapter"
                )
        relative = replacement.get("file", "")
        asset = (pack_dir / relative).resolve()
        try:
            asset.relative_to(pack_prefix)
        except ValueError:
            errors.append(f"asset escapes pack: {relative}")
            continue
        if not asset.is_file():
            errors.append(f"missing asset: {relative}")
        if not replacement.get("match_names") and not replacement.get("direct_only"):
            errors.append(f"missing match_names for {replacement.get('slot')}")
        deployments: list[dict] = []
        primary_deployment = replacement.get("deployment")
        if primary_deployment:
            deployments.append(primary_deployment)
        additional = replacement.get("additional_deployments")
        if additional is not None and not isinstance(additional, list):
            errors.append(f"additional_deployments must be a list for {slot}")
        elif additional:
            deployments.extend(additional)

        for deployment_index, deployment in enumerate(deployments):
            label = (
                slot
                if deployment_index == 0
                else f"{slot} additional deployment {deployment_index}"
            )
            if not isinstance(deployment, dict):
                errors.append(f"native patch deployment is invalid for {label}")
                continue
            if deployment.get("mode") != PRELOAD_TEXTURE_MODE:
                errors.append(f"unsupported deployment mode for {label}")
                continue
            deployment_targets = native_patch_target_candidates(deployment)
            declared_candidates = deployment.get("target_candidates")
            if declared_candidates is not None and (
                not isinstance(declared_candidates, list)
                or not declared_candidates
            ):
                errors.append(
                    f"native patch target_candidates is invalid for {label}"
                )
            for deployment_target in deployment_targets:
                target_parts = Path(deployment_target).parts
                if (
                    Path(deployment_target).is_absolute()
                    or ".." in target_parts
                    or ":" in deployment_target
                ):
                    errors.append(
                        f"unsafe native patch target for {label}: {deployment_target}"
                    )
            if not deployment_targets:
                errors.append(f"native patch target is missing for {label}")
            target_key = tuple(value.casefold() for value in deployment_targets)
            if not deployment.get("asset_name"):
                errors.append(f"native patch asset_name is required for {label}")
            if not deployment.get("unity_version"):
                errors.append(f"native patch unity_version is required for {label}")
            size = deployment.get("target_size")
            if (
                not isinstance(size, list)
                or len(size) != 2
                or any(not isinstance(value, int) or value <= 0 for value in size)
            ):
                errors.append(f"native patch target_size is invalid for {label}")
            supported = deployment.get("supported_original_sha256")
            if (
                not isinstance(supported, list)
                or any(
                    not isinstance(value, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", value)
                    for value in supported
                )
            ):
                errors.append(
                    "native patch supported_original_sha256 is invalid for "
                    f"{label}"
                )
            elif deployment_targets:
                unity_ver = str(deployment.get("unity_version"))
                supported_set = tuple(sorted(value.casefold() for value in supported))
                previous_signature = native_targets.get(target_key)
                if previous_signature is not None:
                    prev_ver, prev_supported = previous_signature
                    if prev_ver != unity_ver or (
                        prev_supported and supported_set and prev_supported != supported_set
                    ):
                        errors.append(
                            "inconsistent native patch target contract: "
                            f"{deployment_targets[0]}"
                        )
                    if not prev_supported and supported_set:
                        native_targets[target_key] = (unity_ver, supported_set)
                else:
                    native_targets[target_key] = (unity_ver, supported_set)

                asset_key = (
                    target_key,
                    str(deployment.get("asset_name")).casefold(),
                )
                asset_hash = sha256_file(asset) if asset.is_file() else ""
                previous_hash = native_assets.get(asset_key)
                if previous_hash is not None and previous_hash != asset_hash:
                    errors.append(
                        f"conflicting native patch images for "
                        f"{deployment.get('asset_name')}"
                    )
                native_assets[asset_key] = asset_hash

    audio_manifest_relative = manifest.get("audio_manifest")
    if audio_manifest_relative:
        audio_manifest_path = (pack_dir / audio_manifest_relative).resolve()
        try:
            audio_manifest_path.relative_to(pack_prefix)
        except ValueError:
            errors.append(f"audio manifest escapes pack: {audio_manifest_relative}")
        else:
            if not audio_manifest_path.is_file():
                errors.append(f"missing audio manifest: {audio_manifest_relative}")
            else:
                try:
                    audio_manifest = json.loads(
                        audio_manifest_path.read_text(encoding="utf-8")
                    )
                except (OSError, UnicodeError, json.JSONDecodeError) as exception:
                    errors.append(f"invalid audio manifest: {exception}")
                else:
                    if audio_manifest.get("schema_version") != 1:
                        errors.append("audio schema_version must be 1")
                    if audio_manifest.get("fallback") != "original":
                        errors.append("audio fallback must be original")
                    audio_target = audio_manifest.get("target") or {}
                    if audio_target.get("hero") != target.get("hero"):
                        errors.append("audio target.hero must match pack target.hero")
                    # Exact FMOD GUID/selectors fail open to original audio at
                    # runtime.  A stale informational Steam build must not
                    # invalidate an otherwise well-formed community pack.
                    identities: set[tuple] = set()
                    for route in audio_manifest.get("routes") or []:
                        selectors = tuple(
                            (
                                selector.get("parameter"),
                                selector.get("label"),
                            )
                            for selector in route.get("selectors") or []
                        )
                        identity = (route.get("event_guid"), selectors)
                        if identity in identities:
                            errors.append(
                                "duplicate audio route identity: "
                                f"{route.get('logical_slot')}"
                            )
                        identities.add(identity)
                        if not route.get("variants"):
                            errors.append(
                                "audio route has no variants: "
                                f"{route.get('logical_slot')}"
                            )
                        for variant in route.get("variants") or []:
                            relative = variant.get("file", "")
                            asset = (pack_dir / relative).resolve()
                            try:
                                asset.relative_to(pack_prefix)
                            except ValueError:
                                errors.append(f"audio asset escapes pack: {relative}")
                                continue
                            if not asset.is_file():
                                errors.append(f"missing audio asset: {relative}")
                            elif sha256_file(asset) != variant.get("sha256"):
                                errors.append(f"audio hash mismatch: {relative}")

    index_path = pack_dir / "asset-index.json"
    if not index_path.is_file():
        errors.append("missing asset-index.json")
    else:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        for relative, expected in (index.get("files") or {}).items():
            asset = (pack_dir / relative).resolve()
            try:
                asset.relative_to(pack_prefix)
            except ValueError:
                errors.append(f"indexed asset escapes pack: {relative}")
                continue
            if not asset.is_file():
                errors.append(f"missing indexed asset: {relative}")
            elif sha256_file(asset) != expected.get("sha256"):
                errors.append(f"hash mismatch: {relative}")
    return errors


def fingerprint(install: GameInstall) -> dict:
    result = {
        "app_id": APP_ID,
        "game_dir": str(install.game_dir),
        "build_id": install.build_id,
        "complete": install.complete,
        "files": {},
    }
    candidates = [
        install.game_dir / "TheBazaar.exe",
        install.game_dir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll",
        install.game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "catalog.hash",
    ]
    for path in candidates:
        if path.is_file():
            result["files"][str(path.relative_to(install.game_dir))] = sha256_file(path)
    return result


def runtime_compatibility_payload(install: GameInstall) -> dict:
    current = fingerprint(install)
    files = current.get("files") or {}
    if "TheBazaar.exe" not in files:
        raise RuntimeError(
            "TheBazaar.exe is missing; cannot authorize runtime startup"
        )
    return {
        "schema_version": 1,
        "app_id": APP_ID,
        "game_dir": str(install.game_dir.resolve()),
        "build_id": install.build_id,
        "files": [
            {
                "path": relative.replace("\\", "/"),
                "sha256": digest,
            }
            for relative, digest in sorted(files.items())
        ],
    }


def runtime_compatibility_errors(
    payload: dict,
    install: GameInstall,
    *,
    current_fingerprint: dict | None = None,
) -> list[str]:
    errors: list[str] = []
    if payload.get("schema_version") != 1:
        errors.append("unsupported runtime compatibility schema")
    if payload.get("app_id") != APP_ID:
        errors.append("runtime compatibility app_id mismatch")
    try:
        recorded_game_dir = Path(payload.get("game_dir", "")).resolve()
    except (OSError, TypeError):
        recorded_game_dir = Path()
    if str(recorded_game_dir).casefold() != str(
        install.game_dir.resolve()
    ).casefold():
        errors.append("runtime compatibility game directory mismatch")
    if payload.get("build_id") != install.build_id:
        errors.append("runtime compatibility Steam build mismatch")

    recorded_files: dict[str, str] = {}
    for item in payload.get("files") or []:
        if not isinstance(item, dict):
            errors.append("malformed runtime compatibility file entry")
            continue
        relative = str(item.get("path", "")).replace("\\", "/")
        digest = item.get("sha256")
        if not relative or not isinstance(digest, str):
            errors.append("malformed runtime compatibility file entry")
            continue
        if relative in recorded_files:
            errors.append(f"duplicate runtime compatibility file: {relative}")
            continue
        recorded_files[relative] = digest

    fp = current_fingerprint if current_fingerprint is not None else fingerprint(install)
    current_files = {
        relative.replace("\\", "/"): digest
        for relative, digest in (fp.get("files") or {}).items()
    }
    if "TheBazaar.exe" not in recorded_files:
        errors.append("runtime compatibility record lacks TheBazaar.exe")
    if recorded_files != current_files:
        errors.append("runtime compatibility file fingerprint mismatch")
    return errors


def serialized_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def atomic_write_text(path: Path, text: str) -> None:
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


def repair_inherited_acl(path: Path, *, recursive: bool = True) -> None:
    """Restore normal inherited Windows NTFS ACLs under *path* (best-effort).

    Python 3.12's ``tempfile.TemporaryDirectory`` creates directories with a
    protected ``0o700`` DACL (``OWNER RIGHTS`` only). If an older version of the
    manager was run elevated (as Administrator), moved pack directories kept an
    Administrator-only ACL that caused non-elevated ``TheBazaar.exe`` to fail
    with ``UnauthorizedAccessException`` when scanning ``data/mods``.
    """
    if os.name != "nt" or not path.exists():
        return
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = ["icacls", str(path), "/reset"]
        if recursive and path.is_dir():
            cmd.append("/T")
        cmd.extend(["/C", "/Q"])
        subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=flags,
        )
    except Exception:
        pass


def _copy_or_hardlink_readonly(src: str, dst: str) -> str:
    if src.lower().endswith(".wav"):
        try:
            os.link(src, dst)
            return dst
        except OSError:
            pass
    return shutil.copy2(src, dst)


def atomic_copy_tree(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Use a plain sibling directory (not tempfile.TemporaryDirectory) so Windows
    # preserves normal inherited NTFS ACLs even when the manager runs elevated.
    staging_root = (
        destination.parent / f".staging-{destination.name}-{uuid.uuid4().hex[:8]}"
    )
    staging_root.mkdir(parents=False, exist_ok=False)
    try:
        staged = staging_root / destination.name
        shutil.copytree(source, staged, copy_function=_copy_or_hardlink_readonly)
        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(staged), str(destination))
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def atomic_copy_file(source: Path, destination: Path) -> None:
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


def native_patch_specs(pack: Path) -> list[dict]:
    manifest = json.loads((pack / "mod.json").read_text(encoding="utf-8"))
    specs: list[dict] = []
    for replacement in manifest.get("visual_replacements") or []:
        deployments = []
        if replacement.get("deployment"):
            deployments.append(replacement["deployment"])
        deployments.extend(replacement.get("additional_deployments") or [])
        for deployment in deployments:
            if deployment.get("mode") != PRELOAD_TEXTURE_MODE:
                continue
            spec = dict(replacement)
            spec["deployment"] = deployment
            spec.pop("additional_deployments", None)
            specs.append(spec)
    return specs


def native_patch_target_candidates(deployment: dict) -> tuple[str, ...]:
    """Return ordered bundle paths for one deployment contract.

    Addressables may rename a bundle while retaining the exact Texture2D
    contract. Adapters keep the historical ``target`` for old packs and can
    add ``target_candidates`` in newest-first order. Resolution uses files
    that actually exist, so the same adapter supports both layouts.
    """

    raw = deployment.get("target_candidates")
    values = list(raw) if isinstance(raw, list) else []
    primary = str(deployment.get("target") or "").strip()
    if primary:
        values.append(primary)
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").replace("\\", "/").strip()
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            result.append(normalized)
    return tuple(result)


def native_patch_target(game: GameInstall, deployment: dict) -> Path:
    game_root = game.game_dir.resolve()
    resolved: list[Path] = []
    for relative in native_patch_target_candidates(deployment):
        target = (game.game_dir / relative.replace("/", os.sep)).resolve()
        try:
            target.relative_to(game_root)
        except ValueError as error:
            raise RuntimeError(
                f"Native patch target escapes the game directory: {relative}"
            ) from error
        resolved.append(target)
    if not resolved:
        raise RuntimeError("Native patch deployment has no bundle target.")
    return next((target for target in resolved if target.is_file()), resolved[0])


def addressables_catalog_path(game: GameInstall) -> Path:
    return _addressables_catalog_path_for_dir(game.game_dir)


def existing_install_record() -> dict | None:
    path = manager_root() / "install-manifest.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _spine_module():
    """Load the optional Spine compiler only when a deployment needs it."""
    import spine_manager_core

    return spine_manager_core


def spine_patch_plan_issues(requests: list[dict], game: GameInstall) -> list[str]:
    if not requests:
        return []
    return _spine_module().spine_patch_plan_issues(requests, game)


def native_patch_plan_issues(pack: Path, game: GameInstall) -> list[str]:
    issues: list[str] = []
    current_record = existing_install_record() or {}
    recorded_by_target = {
        str(item.get("target", "")).casefold(): item
        for item in current_record.get("native_patches") or []
    }
    grouped: dict[str, list[dict]] = {}
    for replacement in native_patch_specs(pack):
        deployment = replacement["deployment"]
        target = native_patch_target(game, deployment)
        grouped.setdefault(str(target).casefold(), []).append(replacement)
    if grouped and not addressables_catalog_path(game).is_file():
        issues.append(
            "Addressables catalog is missing for deploy-time bundle "
            f"replacement: {addressables_catalog_path(game)}"
        )
    for replacements in grouped.values():
        replacement = replacements[0]
        slot_names = ", ".join(item["slot"] for item in replacements)
        deployment = replacement["deployment"]
        target = native_patch_target(game, deployment)
        if not target.is_file():
            issues.append(
                f"native patch target is missing for {slot_names}: {target}"
            )
            continue
        current_hash = sha256_file(target)
        supported = {
            value.casefold()
            for value in deployment["supported_original_sha256"]
        }
        if current_hash.casefold() in supported:
            continue
        recorded = recorded_by_target.get(str(target).casefold())
        backup = Path(recorded.get("backup", "")) if recorded else None
        if (
            recorded
            and current_hash == recorded.get("patched_sha256")
            and backup is not None
            and backup.is_file()
            and sha256_file(backup) == recorded.get("original_sha256")
        ):
            continue
        issues.append(
            f"native patch target hash is unsupported for {slot_names}: "
            f"{current_hash}"
        )
    return issues


def _remove_managed_path(path: Path, removed: list[str]) -> None:
    if path.is_file():
        path.unlink()
        removed.append(str(path))
    elif path.is_dir():
        shutil.rmtree(path)
        removed.append(str(path))


def reconcile_catalog_reset_bundles(game: GameInstall) -> list[str]:
    """Restore verified originals when Steam resets only the catalog.

    Steam can publish a new catalog while leaving locally modified, otherwise
    unchanged bundles in place. The new catalog then requests each original
    bundle CRC and Unity rejects the still-patched files. Restore only when the
    live file is exactly our recorded patch, its backup is verified, and the
    current catalog explicitly references that backup's recorded CRC.
    """
    record_path = manager_root() / "install-manifest.json"
    if not record_path.is_file():
        return []
    record = json.loads(record_path.read_text(encoding="utf-8"))
    catalog_patch = record.get("native_catalog_patch")
    native_records = list(record.get("native_patches") or [])
    if not catalog_patch or not native_records:
        return []
    catalog = Path(catalog_patch["target"])
    if not catalog.is_file():
        return []
    catalog_hash = sha256_file(catalog)
    if catalog_hash in {
        catalog_patch.get("original_sha256"),
        catalog_patch.get("patched_sha256"),
    }:
        return []
    catalog_bytes = catalog.read_bytes()
    restore_records: list[dict] = []
    for item in native_records:
        target = Path(item["target"])
        backup = Path(item["backup"])
        if not target.is_file():
            # Steam may remove or rename one old target.  That target cannot
            # be repaired, but it must not prevent recovery of the remaining
            # exact Manager patches.
            continue
        current_hash = sha256_file(target)
        if current_hash == item.get("original_sha256"):
            continue
        elif current_hash == item.get("patched_sha256"):
            if (
                not backup.is_file()
                or sha256_file(backup) != item.get("original_sha256")
            ):
                continue
            if catalog_references_bundle_crc(
                catalog_bytes,
                target.name,
                str(item.get("original_crc32") or ""),
            ):
                restore_records.append(item)
        else:
            # Preserve Steam-updated or externally changed files. Recovery is
            # intentionally per target instead of all-or-nothing.
            continue
    if not restore_records:
        return []

    restored: list[str] = []
    with tempfile.TemporaryDirectory() as temp:
        rollback: list[tuple[Path, Path]] = []
        try:
            for index, item in enumerate(restore_records):
                target = Path(item["target"])
                backup = Path(item["backup"])
                patched_copy = Path(temp) / f"{index}-{target.name}"
                atomic_copy_file(target, patched_copy)
                rollback.append((target, patched_copy))
                atomic_copy_file(backup, target)
                if sha256_file(target) != item.get("original_sha256"):
                    raise RuntimeError(
                        f"Native catalog-reset recovery failed: {target}"
                    )
                restored.append(str(target))
        except Exception:
            for target, patched_copy in reversed(rollback):
                if patched_copy.is_file():
                    atomic_copy_file(patched_copy, target)
            raise
    return restored


def retire_rebased_deployment(
    game: GameInstall,
    _replacement_packs: list[Path],
) -> list[str]:
    """Retire a transaction that Steam has completely reset to verified files.

    Steam may replace both Manager-patched bundles and ``catalog.bin`` during
    an update or file verification.  Restoring the old backups over those new
    official files would be wrong, while the ordinary uninstall correctly
    refuses to discard an ambiguous mixed transaction.  Redeployment may
    retire the stale record only when none of the old patched files (including
    the catalog) remains live. Current Steam or externally supplied bytes are
    preserved instead of being overwritten with an obsolete backup.
    """

    record_path = manager_root() / "install-manifest.json"
    if not record_path.is_file():
        return []
    record = json.loads(record_path.read_text(encoding="utf-8"))
    previous = record.get("game_fingerprint") or {}
    current = fingerprint(game)
    if (
        previous.get("build_id") == current.get("build_id")
        and (previous.get("files") or {}) == (current.get("files") or {})
    ):
        return []

    native_records = list(record.get("native_patches") or [])
    if not native_records:
        return []

    rebased = False
    for item in native_records:
        target = Path(item["target"])
        if not target.is_file():
            rebased = True
            continue
        current_hash = sha256_file(target).casefold()
        if current_hash == str(item.get("patched_sha256") or "").casefold():
            # At least one Manager patch remains live, so this is not a fully
            # rebased transaction. Per-target catalog recovery gets the first
            # chance to remove eligible residual patches.
            return []
        # Once no live file equals our recorded patch, preserve whatever Steam
        # or another tool supplied.  Requiring the new bytes to appear in an
        # already-published whitelist would turn every content update into an
        # artificial outage.
        rebased = True

    catalog_patch = record.get("native_catalog_patch")
    if catalog_patch:
        catalog = Path(catalog_patch["target"])
        if not catalog.is_file():
            return []
        catalog_hash = sha256_file(catalog).casefold()
        if catalog_hash == str(catalog_patch.get("patched_sha256") or "").casefold():
            return []
        rebased = True
    if not rebased:
        return []

    removed: list[str] = []
    # Preserve live game bundles/catalog. Only stale Manager-owned payloads,
    # backups and authorization records are retired before the fresh install.
    for item in native_records:
        _remove_managed_path(Path(item["backup"]), removed)
    if catalog_patch:
        _remove_managed_path(Path(catalog_patch["backup"]), removed)
    pack_entries = record.get("packs") or (
        [record["pack"]] if record.get("pack") else []
    )
    for entry in [
        record.get("plugin"),
        record.get("runtime_compatibility"),
        *pack_entries,
    ]:
        if entry and entry.get("path"):
            _remove_managed_path(Path(entry["path"]), removed)
    record_path.unlink()
    removed.append(str(record_path))
    compatibility = runtime_compatibility_path()
    if compatibility.is_file():
        _remove_managed_path(compatibility, removed)
    return removed


def prepare_native_patches_many(
    packs: list[Path],
    game: GameInstall,
    staging: Path,
    excluded_slots_by_pack: dict[str, set[str]] | None = None,
    warnings: list[str] | None = None,
    source_override_by_target: dict[str, Path] | None = None,
) -> list[dict]:
    patch_texture_bundle_many = _load_bundle_patcher()
    prepared: list[dict] = []
    grouped: dict[str, list[dict]] = {}
    for pack in packs:
        excluded_slots = (excluded_slots_by_pack or {}).get(
            str(pack.resolve()).casefold(), set()
        )
        for replacement in native_patch_specs(pack):
            if str(replacement.get("slot") or "") in excluded_slots:
                continue
            target = native_patch_target(game, replacement["deployment"])
            item = dict(replacement)
            item["_pack"] = pack
            grouped.setdefault(str(target).casefold(), []).append(item)

    for replacements in grouped.values():
        replacement = replacements[0]
        slots = [item["slot"] for item in replacements]
        deployment = replacement["deployment"]
        try:
            for item in replacements[1:]:
                other = item["deployment"]
                if other.get("unity_version") != deployment.get("unity_version"):
                    raise RuntimeError(
                        "Conflicting native deployment contracts for "
                        f"{Path(deployment['target']).name}."
                    )
            target = native_patch_target(game, deployment)
            source_file = (
                (source_override_by_target or {}).get(
                    str(target.resolve()).casefold()
                )
                or (source_override_by_target or {}).get(str(target).casefold())
                or target
            )
            source_file = Path(source_file)
            if not source_file.is_file():
                raise RuntimeError(
                    f"Native patch target is missing for {', '.join(slots)}: "
                    f"{source_file}"
                )
            original_sha256 = sha256_file(source_file)
            # A hash outside the published evidence set enters compatibility mode.
            # The patcher below remains strict about the exact bundle path,
            # Texture2D name, type, dimensions, save round-trip and catalog CRC.
            # Those structural checks are sufficient to attempt a content-only
            # update without making the whole utility unavailable.

            output = staging / f"native-patch-{len(prepared):02d}-{target.name}"
            texture_replacements = []
            for item in replacements:
                item_deployment = item["deployment"]
                texture_replacements.append(
                    {
                        "replacement_image": (
                            Path(item["_pack"]) / item["file"]
                        ).resolve(),
                        "asset_name": item_deployment["asset_name"],
                        "target_size": tuple(
                            int(value)
                            for value in item_deployment["target_size"]
                        ),
                    }
                )
            result = patch_texture_bundle_many(
                source_file,
                output,
                texture_replacements,
                unity_version=deployment["unity_version"],
            )
            source_crc32 = str(result.get("source_crc32") or "").casefold()
            output_crc32 = str(result.get("output_crc32") or "").casefold()
            if not re.fullmatch(r"[0-9a-f]{8}", source_crc32):
                raise RuntimeError(
                    f"Bundle patcher did not return a valid source CRC for "
                    f"{target.name}."
                )
            if not re.fullmatch(r"[0-9a-f]{8}", output_crc32):
                raise RuntimeError(
                    f"Bundle patcher did not return a valid output CRC for "
                    f"{target.name}."
                )
            backup = (
                manager_root()
                / "native-backups"
                / original_sha256
                / target.name
            )
            prepared.append(
                {
                    "slot": slots[0],
                    "slots": slots,
                    "target": str(target),
                    "backup": str(backup),
                    "original_sha256": original_sha256,
                    "patched_sha256": result["output_sha256"],
                    "original_crc32": source_crc32,
                    "patched_crc32": output_crc32,
                    "original_size": source_file.stat().st_size,
                    "patched_size": output.stat().st_size,
                    "staged": str(output),
                    "asset_names": [
                        item["deployment"]["asset_name"]
                        for item in replacements
                    ],
                    "mode": PRELOAD_TEXTURE_MODE,
                }
            )
        except Exception as error:
            if warnings is None:
                raise
            bundle_label = Path(str(deployment.get("target") or "unknown")).name
            warnings.append(
                f"Native image slots ({', '.join(slots)}) in {bundle_label} "
                f"kept their originals: {error}"
            )
    return prepared


def prepare_native_patches(
    pack: Path,
    game: GameInstall,
    staging: Path,
) -> list[dict]:
    return prepare_native_patches_many([pack], game, staging)


def prepare_native_catalog_patch(
    prepared_patches: list[dict],
    game: GameInstall,
    staging: Path,
    *,
    source_catalog: Path | None = None,
) -> dict | None:
    return _prepare_native_catalog_patch_impl(
        prepared_patches,
        addressables_catalog_path(game),
        staging,
        manager_root() / "native-backups",
        source_catalog=source_catalog,
    )


def apply_native_patches(prepared: list[dict]) -> list[dict]:
    applied: list[dict] = []
    try:
        for item in prepared:
            target = Path(item["target"])
            backup = Path(item["backup"])
            staged = Path(item["staged"])
            if backup.is_file():
                if sha256_file(backup) != item["original_sha256"]:
                    raise RuntimeError(
                        f"Native backup hash mismatch: {backup}"
                    )
            else:
                atomic_copy_file(target, backup)
            if sha256_file(backup) != item["original_sha256"]:
                raise RuntimeError(
                    f"Native backup verification failed: {backup}"
                )
            atomic_copy_file(staged, target)
            if sha256_file(target) != item["patched_sha256"]:
                raise RuntimeError(
                    f"Native patch verification failed: {target}"
                )
            applied.append(item)
    except Exception:
        for item in reversed(applied):
            backup = Path(item["backup"])
            target = Path(item["target"])
            if backup.is_file():
                atomic_copy_file(backup, target)
        raise
    return [
        {key: value for key, value in item.items() if key != "staged"}
        for item in applied
    ]


def _pack_identity(pack: Path) -> tuple[dict, tuple[str, str]]:
    manifest = json.loads((pack / "mod.json").read_text(encoding="utf-8"))
    target = manifest.get("target") or {}
    identity = (
        str(target.get("hero") or "").casefold(),
        str(target.get("skin_name_contains") or "").casefold(),
    )
    return manifest, identity


class IncrementalFallbackError(RuntimeError):
    """Raised when an incremental deploy precondition fails before mutation and must fall back to full install."""


def install_many(
    runtime: Path,
    packs: list[Path],
    game: GameInstall,
    spine_requests: list[dict] | None = None,
    *,
    pvp_player_only: bool = False,
    scene_auto_normalize: bool = True,
    live_portrait_enabled: bool = True,
    portrait_transforms: dict[str, dict] | None = None,
    incremental_state: dict | None = None,
) -> dict:
    if not game.complete:
        raise RuntimeError(f"incomplete game installation: {game.game_dir}")
    if not runtime.is_file():
        raise RuntimeError(f"runtime DLL not built: {runtime}")
    previous_record = existing_install_record() or {}
    deployment_warnings: list[str] = []
    compatibility_notes: list[str] = []
    is_incremental = incremental_state is not None
    kept_pack_records: list[dict] = (
        list(incremental_state.get("kept_pack_records") or [])
        if is_incremental
        else []
    )
    kept_spine_replacements: list[dict] = (
        list(incremental_state.get("kept_spine_replacements") or [])
        if is_incremental
        else []
    )
    kept_native_patches: list[dict] = (
        list(incremental_state.get("kept_native_patches") or [])
        if is_incremental
        else []
    )
    dirty_native_patches: list[dict] = (
        list(incremental_state.get("dirty_native_patches") or [])
        if is_incremental
        else []
    )
    removed_pack_paths: list[str] = (
        list(incremental_state.get("removed_pack_paths") or [])
        if is_incremental
        else []
    )
    prev_catalog_patch: dict | None = (
        incremental_state.get("previous_catalog_patch")
        if is_incremental
        else None
    )
    if spine_requests is None:
        spine_requests = (
            []
            if is_incremental
            else list(previous_record.get("spine_replacements") or [])
        )
    else:
        spine_requests = list(spine_requests)
    if (
        not packs
        and not spine_requests
        and not kept_pack_records
        and not kept_spine_replacements
    ):
        raise RuntimeError("at least one skin pack or Spine replacement is required")
    resolved_packs = [Path(pack).resolve() for pack in packs]
    manifests: list[dict] = []
    pack_ids: set[str] = {
        str(entry.get("id") or "").casefold()
        for entry in kept_pack_records
        if entry.get("id")
    }
    targets: set[tuple[str, str]] = {
        (
            str((entry.get("target") or {}).get("hero") or "").casefold(),
            str((entry.get("target") or {}).get("skin_name_contains") or "").casefold(),
        )
        for entry in kept_pack_records
        if isinstance(entry.get("target"), dict)
    }
    for pack in resolved_packs:
        errors = validate_pack(pack)
        if errors:
            raise RuntimeError(
                f"invalid pack {pack}: " + "; ".join(errors)
            )
        manifest, identity = _pack_identity(pack)
        pack_id = str(manifest["id"]).casefold()
        if pack_id in pack_ids:
            raise RuntimeError(f"duplicate skin pack id: {manifest['id']}")
        if identity in targets:
            raise RuntimeError(
                "duplicate enabled skin target: "
                f"{manifest['target']['hero']} / "
                f"{manifest['target']['skin_name_contains']}"
            )
        pack_ids.add(pack_id)
        targets.add(identity)
        manifests.append(manifest)

    native_issues: list[str] = []
    for pack in resolved_packs:
        native_issues.extend(native_patch_plan_issues(pack, game))
    native_issues.extend(spine_patch_plan_issues(spine_requests, game))
    if native_issues:
        compatibility_notes.extend(
            "Compatibility probe: " + issue for issue in native_issues
        )

    suppressed_by_adapter: dict[str, set[str]] = {}
    for request in spine_requests:
        adapter_id = str(request.get("adapter_id") or "")
        slots = {
            str(slot)
            for slot in request.get("suppress_visual_slots") or []
            if str(slot)
        }
        if adapter_id and slots:
            suppressed_by_adapter.setdefault(adapter_id, set()).update(slots)
    excluded_slots_by_pack: dict[str, set[str]] = {}
    for pack, manifest in zip(resolved_packs, manifests):
        adapter_id = str((manifest.get("adapter") or {}).get("id") or "")
        slots = suppressed_by_adapter.get(adapter_id)
        if slots:
            excluded_slots_by_pack[str(pack.resolve()).casefold()] = set(slots)

    bepinex = ensure_bepinex(game.game_dir)

    preserved_transaction: dict | None = None
    need_catalog_repatch = not is_incremental or bool(
        dirty_native_patches or resolved_packs or spine_requests
    )
    dirty_backup_paths: list[Path] = []
    source_override_by_target: dict[str, Path] = {}
    if is_incremental:
        # Strict pre-validation BEFORE mutating a single live game or mod file.
        # If any live file or backup was reset/modified externally (e.g. Steam
        # Verify Integrity), fall back cleanly to a full install.
        if prev_catalog_patch:
            c_target = Path(prev_catalog_patch["target"])
            c_backup = Path(prev_catalog_patch["backup"])
            c_orig = prev_catalog_patch.get("original_sha256")
            c_patched = prev_catalog_patch.get("patched_sha256")
            if not c_backup.is_file() or sha256_file(c_backup) != c_orig:
                raise IncrementalFallbackError("Catalog backup verification failed")
            c_cur = sha256_file(c_target) if c_target.is_file() else None
            if not c_patched or c_cur != c_patched:
                raise IncrementalFallbackError(
                    "Catalog file changed or was reset outside Skin Manager"
                )
        for item in dirty_native_patches:
            t_path = Path(item["target"])
            b_path = Path(item["backup"])
            orig_h = item.get("original_sha256")
            patched_h = item.get("patched_sha256")
            if not b_path.is_file() or sha256_file(b_path) != orig_h:
                raise IncrementalFallbackError(
                    f"Dirty bundle backup verification failed: {t_path.name}"
                )
            cur_h = sha256_file(t_path) if t_path.is_file() else None
            if not patched_h or cur_h != patched_h:
                raise IncrementalFallbackError(
                    f"Dirty bundle changed or was reset outside Skin Manager: {t_path.name}"
                )
            dirty_backup_paths.append(b_path)
            source_override_by_target[str(t_path.resolve()).casefold()] = b_path
        for item in kept_native_patches:
            t_path = Path(item["target"])
            b_path = Path(item["backup"])
            orig_h = item.get("original_sha256")
            patched_h = item.get("patched_sha256")
            if not b_path.is_file() or sha256_file(b_path) != orig_h:
                raise IncrementalFallbackError(
                    f"Kept bundle backup verification failed: {t_path.name}"
                )
            if not t_path.is_file() or not patched_h or sha256_file(t_path) != patched_h:
                raise IncrementalFallbackError(
                    f"Kept bundle changed or was reset outside Skin Manager: {t_path.name}"
                )
        for entry in kept_pack_records:
            kp_dir = Path(str(entry.get("path") or ""))
            if not kp_dir.is_dir() or not (kp_dir / "mod.json").is_file():
                raise IncrementalFallbackError(
                    f"Kept installed pack missing: {entry.get('id')}"
                )
    elif (manager_root() / "install-manifest.json").is_file():
        try:
            reconcile_catalog_reset_bundles(game)
            retire_rebased_deployment(game, resolved_packs)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
            deployment_warnings.append(
                "Pre-deployment recovery could not be completed; the existing "
                "transaction will be preserved where necessary: " + str(error)
            )
        if (manager_root() / "install-manifest.json").is_file():
            try:
                uninstall()
            except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
                preserved_transaction = existing_install_record() or previous_record
                deployment_warnings.append(
                    "Previous native transaction was kept because some game "
                    "files changed independently. Runtime-safe replacements "
                    "continue; preload slots keep their current images: "
                    + str(error)
                )

    compatibility_path = runtime_compatibility_path()
    if not is_incremental and compatibility_path.exists():
        compatibility_path.unlink()

    plugin_dir = game.game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_dest = plugin_dir / runtime.name

    pack_records: list[dict] = []
    pack_destinations: list[Path] = []
    overwritten_pack_backups: list[tuple[Path, Path]] = []
    live_bundle_snapshots: list[tuple[Path, Path]] = []
    catalog_snapshot: tuple[Path, Path] | None = None
    applied_native_patches: list[dict] = []
    newly_applied_native_patches: list[dict] = []
    applied_catalog_patch: dict | None = None
    normalized_spine_requests: list[dict] = []
    spine_trigger_record: dict | None = None

    with tempfile.TemporaryDirectory() as temp:
        staging = Path(temp)
        prepared: list[dict] = []
        prepared_catalog: dict | None = None

        # ---- Phase 1: Stage & validate all patches BEFORE mutating live files (incremental) ----
        if preserved_transaction is not None:
            applied_native_patches = list(
                preserved_transaction.get("native_patches") or []
            )
            applied_catalog_patch = preserved_transaction.get(
                "native_catalog_patch"
            )
            normalized_spine_requests = list(
                preserved_transaction.get("spine_replacements") or []
            )
        else:
            if resolved_packs:
                try:
                    native_kwargs: dict = {
                        "excluded_slots_by_pack": excluded_slots_by_pack,
                        "warnings": deployment_warnings,
                    }
                    if source_override_by_target:
                        native_kwargs["source_override_by_target"] = source_override_by_target
                    prepared = prepare_native_patches_many(
                        resolved_packs,
                        game,
                        staging,
                        **native_kwargs,
                    )
                except Exception as error:
                    prepared = []
                    deployment_warnings.append(
                        "Native image slots kept their originals because the "
                        "current game structure could not be patched: "
                        + str(error)
                    )
            if spine_requests:
                normalized_spine_requests = []
                failed_spine_adapters: set[str] = set()
                for single_req in spine_requests:
                    snapshot = copy.deepcopy(prepared)
                    try:
                        spine_fn = _spine_module().prepare_spine_native_patches
                        if source_override_by_target:
                            prepared, single_norm = spine_fn(
                                [single_req],
                                game,
                                staging,
                                prepared,
                                source_override_by_target=source_override_by_target,
                            )
                        else:
                            prepared, single_norm = spine_fn(
                                [single_req],
                                game,
                                staging,
                                prepared,
                            )
                        normalized_spine_requests.extend(single_norm)
                    except Exception as error:
                        prepared = snapshot
                        adapter_id = str(single_req.get("adapter_id") or "")
                        if adapter_id:
                            failed_spine_adapters.add(adapter_id)
                        hero_name = str(
                            (single_req.get("target") or {}).get("hero")
                            or adapter_id
                            or "未知英雄"
                        )
                        deployment_warnings.append(
                            f"Spine slots kept their current visuals ({hero_name}); "
                            "other skin features continue: " + str(error)
                        )
                try:
                    _spine_module().prune_spine_bundle_cache(
                        min_entries=max(
                            32,
                            len(spine_requests) + len(kept_spine_replacements) + 16,
                        )
                    )
                except Exception:
                    pass
                if failed_spine_adapters and excluded_slots_by_pack:
                    failed_packs = [
                        pack
                        for pack, manifest in zip(resolved_packs, manifests)
                        if str((manifest.get("adapter") or {}).get("id") or "")
                        in failed_spine_adapters
                    ]
                    if failed_packs:
                        try:
                            fallback_staging = staging / "fallback"
                            fallback_staging.mkdir(parents=True, exist_ok=True)
                            fb_kwargs: dict = {"warnings": deployment_warnings}
                            if source_override_by_target:
                                fb_kwargs["source_override_by_target"] = source_override_by_target
                            fallback_prepared = prepare_native_patches_many(
                                failed_packs,
                                game,
                                fallback_staging,
                                **fb_kwargs,
                            )
                            existing_targets = {
                                str(item["target"]).casefold()
                                for item in prepared
                            }
                            for fb in fallback_prepared:
                                if (
                                    str(fb["target"]).casefold()
                                    not in existing_targets
                                ):
                                    prepared.append(fb)
                        except Exception as fallback_error:
                            deployment_warnings.append(
                                "Static visual fallback could not be "
                                "prepared; remaining compatible slots "
                                "continue: " + str(fallback_error)
                            )
            if need_catalog_repatch:
                catalog_patch_inputs = list(kept_native_patches) + list(prepared)
                if catalog_patch_inputs:
                    source_catalog = (
                        Path(prev_catalog_patch["backup"])
                        if (is_incremental and prev_catalog_patch)
                        else None
                    )
                    try:
                        if source_catalog is not None:
                            prepared_catalog = prepare_native_catalog_patch(
                                catalog_patch_inputs,
                                game,
                                staging,
                                source_catalog=source_catalog,
                            )
                        else:
                            prepared_catalog = prepare_native_catalog_patch(
                                catalog_patch_inputs,
                                game,
                                staging,
                            )
                    except Exception as error:
                        if is_incremental:
                            # No live files have been mutated yet: cleanly fall back to full install.
                            raise IncrementalFallbackError(
                                f"Incremental catalog patch preparation failed: {error}"
                            ) from error
                        prepared = []
                        prepared_catalog = None
                        normalized_spine_requests = []
                        deployment_warnings.append(
                            "Prepared native slots were skipped because the "
                            "Addressables catalog contract changed: " + str(error)
                        )
                else:
                    prepared_catalog = None

        # ---- Phase 2: Atomic Commit with exact rollback on any error ----
        try:
            shutil.copy2(runtime, plugin_dest)
            for pack, manifest in zip(resolved_packs, manifests):
                pack_dest = mods_root() / manifest["id"]
                if is_incremental and pack_dest.is_dir():
                    bak_dir = pack_dest.with_name(
                        f".{pack_dest.name}.incbak-{uuid.uuid4().hex[:6]}"
                    )
                    os.replace(pack_dest, bak_dir)
                    overwritten_pack_backups.append((bak_dir, pack_dest))
                atomic_copy_tree(pack, pack_dest)
                pack_destinations.append(pack_dest)
                pack_records.append(
                    {
                        "path": str(pack_dest),
                        "id": manifest["id"],
                        "version": manifest["version"],
                        "target": manifest.get("target"),
                        "source_pack": manifest.get("source_pack"),
                        "manifest_sha256": sha256_file(pack / "mod.json"),
                    }
                )
            if preserved_transaction is not None:
                active_destinations = {
                    str(path.resolve()).casefold() for path in pack_destinations
                }
                for old_entry in preserved_transaction.get("packs") or []:
                    old_path = Path(str(old_entry.get("path") or ""))
                    if (
                        old_path.is_dir()
                        and str(old_path.resolve()).casefold()
                        not in active_destinations
                    ):
                        shutil.rmtree(old_path)
            runtime_config = configure_runtime_mods_root(game)

            if preserved_transaction is None:
                if need_catalog_repatch:
                    if is_incremental:
                        prepared_target_keys = {
                            str(Path(item["target"]).resolve()).casefold()
                            for item in prepared
                        }
                        # Snapshot live dirty bundles that will be restored (removed-only)
                        for idx, item in enumerate(dirty_native_patches):
                            t_path = Path(item["target"])
                            t_key = str(t_path.resolve()).casefold()
                            if t_key in prepared_target_keys:
                                continue
                            if t_path.is_file():
                                snap = staging / f"live-snap-rem-{idx:02d}-{t_path.name}"
                                shutil.copy2(t_path, snap)
                                live_bundle_snapshots.append((snap, t_path))
                            atomic_copy_file(Path(item["backup"]), t_path)
                        # Snapshot live bundles that will be overwritten by prepared patches
                        for idx, item in enumerate(prepared):
                            t_path = Path(item["target"])
                            if t_path.is_file():
                                snap = staging / f"live-snap-upd-{idx:02d}-{t_path.name}"
                                shutil.copy2(t_path, snap)
                                live_bundle_snapshots.append((snap, t_path))
                    newly_applied_native_patches = apply_native_patches(prepared)
                    applied_native_patches = (
                        list(kept_native_patches) + newly_applied_native_patches
                    )
                    if is_incremental:
                        c_live_target = (
                            Path(prepared_catalog["target"])
                            if prepared_catalog is not None
                            else (
                                Path(prev_catalog_patch["target"])
                                if prev_catalog_patch is not None
                                else None
                            )
                        )
                        if c_live_target is not None and c_live_target.is_file():
                            c_snap = staging / "live-snap-catalog.bin"
                            shutil.copy2(c_live_target, c_snap)
                            catalog_snapshot = (c_snap, c_live_target)
                    if prepared_catalog is not None:
                        applied_catalog_patch = apply_native_catalog_patch(
                            prepared_catalog
                        )
                    elif is_incremental and prev_catalog_patch is not None:
                        atomic_copy_file(
                            Path(prev_catalog_patch["backup"]),
                            Path(prev_catalog_patch["target"]),
                        )
                        applied_catalog_patch = None
                    else:
                        applied_catalog_patch = None
                else:
                    newly_applied_native_patches = []
                    applied_native_patches = list(kept_native_patches)
                    applied_catalog_patch = prev_catalog_patch

            requested_spine_adapters = {
                str(item.get("adapter_id") or "") for item in spine_requests
            }
            successful_spine_adapters = {
                str(item.get("adapter_id") or "")
                for item in normalized_spine_requests
            }
            for pack_dest, pack_record, manifest in zip(
                pack_destinations, pack_records, manifests
            ):
                adapter_id = str((manifest.get("adapter") or {}).get("id") or "")
                if adapter_id not in requested_spine_adapters:
                    continue
                installed_manifest_path = pack_dest / "mod.json"
                installed_manifest = json.loads(
                    installed_manifest_path.read_text(encoding="utf-8")
                )
                animation = installed_manifest.get("animation") or {}
                animation["runtime_ready"] = adapter_id in successful_spine_adapters
                animation["suppress_visual_slots"] = sorted(
                    suppressed_by_adapter.get(adapter_id, set())
                )
                installed_manifest["animation"] = animation
                atomic_write_text(
                    installed_manifest_path,
                    serialized_json(installed_manifest),
                )
                pack_record["manifest_sha256"] = sha256_file(
                    installed_manifest_path
                )

            all_pack_records = list(kept_pack_records) + pack_records
            all_spine_replacements = (
                list(kept_spine_replacements) + normalized_spine_requests
            )

            portrait_anim_rules: dict[str, dict] = {}
            live_portrait_rules: dict[str, dict] = {}
            has_any_audio_packs = any(bool(m.get("audio_manifest")) for m in manifests)

            # Resolve exact Spine prefix per adapter_id (handles aliases like Skin_DOO_4a)
            adapter_prefix_map: dict[str, str] = {}
            for sr_item in all_spine_replacements:
                aid = spine_record_adapter_id(sr_item)
                spfx = spine_record_prefix(sr_item)
                if aid and spfx:
                    adapter_prefix_map[aid.casefold()] = spfx

            def _resolve_pack_prefix(manifest_obj: dict) -> str:
                aid = str((manifest_obj.get("adapter") or {}).get("id") or "").strip()
                if aid and aid.casefold() in adapter_prefix_map:
                    return adapter_prefix_map[aid.casefold()]
                tok = str((manifest_obj.get("target") or {}).get("skin_name_contains") or "").strip()
                if not tok:
                    return ""
                return tok if tok.startswith("Skin_") else "Skin_" + tok

            def _collect_pack_portrait_rules(pack_dir: Path, manifest_obj: dict) -> None:
                pfx = _resolve_pack_prefix(manifest_obj)
                if not pfx:
                    return
                pa = manifest_obj.get("portrait_animation")
                has_pa = isinstance(pa, dict) and bool(pa.get("file"))
                # Legacy low-FPS sprite-sheet portraits (@portrait_anim) are retired in v3.1.0;
                # dynamic Spine 4.x skins always use full-FPS HD live Spine portraits (@live_portrait).
                anim_cfg = manifest_obj.get("animation") or {}
                if anim_cfg.get("mode") == "spine":
                    anim_dir = pack_dir / "animation"
                    if anim_dir.is_dir():
                        try:
                            from portrait_3d_generator import compute_live_portrait_rule
                        except ImportError:
                            from core.portrait_3d_generator import compute_live_portrait_rule
                        aid_key = str((manifest_obj.get("adapter") or {}).get("id") or "").strip().casefold()
                        pid_key = str(manifest_obj.get("id") or "").strip().casefold()
                        p_tr = (
                            (portrait_transforms or {}).get(aid_key)
                            or (portrait_transforms or {}).get(pid_key)
                            or (portrait_transforms or {}).get(pfx.casefold())
                            or {}
                        )
                        # Prefer aligning against unbaked original workspace portrait_gameplay.png
                        # and applying user (offset_x, offset_y, scale) non-destructively.
                        orig_pg_raw = str(p_tr.get("orig_portrait_path") or "").strip()
                        orig_pg = Path(orig_pg_raw) if orig_pg_raw else None
                        deployed_pg = pack_dir / "assets" / "portrait_gameplay.png"
                        if orig_pg is not None and orig_pg.is_file():
                            lp_rule = compute_live_portrait_rule(
                                anim_dir,
                                offset_x=float(p_tr.get("offset_x", 0.0)),
                                offset_y=float(p_tr.get("offset_y", 0.0)),
                                scale=float(p_tr.get("scale", 1.0)),
                                has_portrait_anim=has_pa,
                                portrait_png_path=orig_pg,
                            )
                        elif deployed_pg.is_file():
                            lp_rule = compute_live_portrait_rule(
                                anim_dir,
                                offset_x=0.0,
                                offset_y=0.0,
                                scale=1.0,
                                has_portrait_anim=has_pa,
                                portrait_png_path=deployed_pg,
                            )
                        else:
                            lp_rule = compute_live_portrait_rule(
                                anim_dir,
                                offset_x=float(p_tr.get("offset_x", 0.0)),
                                offset_y=float(p_tr.get("offset_y", 0.0)),
                                scale=float(p_tr.get("scale", 1.0)),
                                has_portrait_anim=has_pa,
                            )
                        if lp_rule is not None:
                            live_portrait_rules[pfx] = lp_rule

            for entry in kept_pack_records:
                kp_dir = Path(str(entry.get("path") or ""))
                km_path = kp_dir / "mod.json"
                if not km_path.is_file():
                    continue
                try:
                    km = json.loads(km_path.read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError):
                    continue
                if km.get("audio_manifest"):
                    has_any_audio_packs = True
                _collect_pack_portrait_rules(kp_dir, km)
            for pack_dest, manifest in zip(pack_destinations, manifests):
                _collect_pack_portrait_rules(pack_dest, manifest)

            spine_trigger_record = sync_spine_trigger_plugin(
                game,
                all_spine_replacements,
                pvp_player_only=pvp_player_only,
                scene_auto_normalize=scene_auto_normalize,
                has_audio_packs=has_any_audio_packs,
                portrait_anim_rules=portrait_anim_rules,
                live_portrait_enabled=live_portrait_enabled,
                live_portrait_rules=live_portrait_rules,
            )

            compatibility = runtime_compatibility_payload(game)
            compatibility_text = serialized_json(compatibility)
            compatibility_sha256 = hashlib.sha256(
                compatibility_text.encode("utf-8")
            ).hexdigest()
            runtime_release = runtime_release_info(runtime)
            record = {
                "schema_version": 4,
                "manager": {
                    "version": MANAGER_VERSION,
                },
                "bepinex": {
                    "version": bepinex.get("version"),
                    "source": bepinex.get("source"),
                    "installed_by_manager": bool(bepinex.get("installed")),
                    "archive_sha256": bepinex.get("archive_sha256"),
                },
                "game": asdict(game),
                "game_fingerprint": fingerprint(game),
                "plugin": {
                    "path": str(plugin_dest),
                    "sha256": sha256_file(plugin_dest),
                },
                "spine_trigger": spine_trigger_record,
                "runtime": {
                    "version": runtime_release["version"],
                    "path": str(plugin_dest),
                    "source_path": runtime_release["source_path"],
                    "sha256": runtime_release["sha256"],
                },
                "packs": all_pack_records,
                # Compatibility alias for 1.0.x integrations. Multi-pack aware
                # callers must use ``packs``.
                "pack": all_pack_records[0] if all_pack_records else None,
                "spine_replacements": all_spine_replacements,
                "runtime_compatibility": {
                    "path": str(compatibility_path),
                    "sha256": compatibility_sha256,
                },
                "runtime_config": {
                    "path": str(runtime_config),
                    "mods_root": str(mods_root().resolve()),
                },
                "native_patches": applied_native_patches,
                "native_catalog_patch": applied_catalog_patch,
                "deployment_warnings": deployment_warnings,
                "compatibility_notes": compatibility_notes,
            }
            record["game"]["game_dir"] = str(record["game"]["game_dir"])
            record["game"]["manifest"] = (
                str(record["game"]["manifest"]) if record["game"]["manifest"] else None
            )
            manager_root().mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                manager_root() / "install-manifest.json",
                serialized_json(record),
            )
            atomic_write_text(compatibility_path, compatibility_text)
        except Exception:
            if is_incremental:
                # Exact rollback to pre-incremental live state
                if catalog_snapshot is not None:
                    snap_c, tgt_c = catalog_snapshot
                    if snap_c.is_file():
                        atomic_copy_file(snap_c, tgt_c)
                for snap_b, tgt_b in reversed(live_bundle_snapshots):
                    if snap_b.is_file():
                        atomic_copy_file(snap_b, tgt_b)
                for pack_dest in pack_destinations:
                    if pack_dest.is_dir():
                        shutil.rmtree(pack_dest, ignore_errors=True)
                for bak_dir, pack_dest in reversed(overwritten_pack_backups):
                    if bak_dir.is_dir():
                        if pack_dest.is_dir():
                            shutil.rmtree(pack_dest, ignore_errors=True)
                        os.replace(bak_dir, pack_dest)
            else:
                if applied_catalog_patch and preserved_transaction is None and need_catalog_repatch:
                    backup = Path(applied_catalog_patch["backup"])
                    target = Path(applied_catalog_patch["target"])
                    if backup.is_file():
                        atomic_copy_file(backup, target)
                rollback_patches = (
                    applied_native_patches if preserved_transaction is None else []
                )
                for item in reversed(rollback_patches):
                    backup = Path(item["backup"])
                    target = Path(item["target"])
                    if backup.is_file():
                        atomic_copy_file(backup, target)
                if spine_trigger_record:
                    for key in ("plugin", "config"):
                        p_str = str(spine_trigger_record.get(key) or "")
                        if p_str:
                            p_obj = Path(p_str)
                            if p_obj.is_file():
                                p_obj.unlink()
                if plugin_dest.is_file():
                    plugin_dest.unlink()
                for pack_dest in pack_destinations:
                    if pack_dest.is_dir():
                        shutil.rmtree(pack_dest, ignore_errors=True)
            raise

        # ---- Post-Commit Cleanup (only runs after install-manifest.json succeeded) ----
        for bak_dir, _ in overwritten_pack_backups:
            if bak_dir.is_dir():
                shutil.rmtree(bak_dir, ignore_errors=True)
        if is_incremental:
            active_dest_set = {
                str(Path(str(entry.get("path") or "")).resolve()).casefold()
                for entry in all_pack_records
                if entry.get("path")
            }
            for old_p in removed_pack_paths:
                old_path = Path(str(old_p or ""))
                if (
                    old_path.is_dir()
                    and str(old_path.resolve()).casefold() not in active_dest_set
                ):
                    shutil.rmtree(old_path, ignore_errors=True)
            active_backups = {
                str(Path(str(item.get("backup") or "")).resolve()).casefold()
                for item in applied_native_patches
                if item.get("backup")
            }
            if applied_catalog_patch and applied_catalog_patch.get("backup"):
                active_backups.add(
                    str(Path(str(applied_catalog_patch["backup"])).resolve()).casefold()
                )
            for b_path in dirty_backup_paths:
                if (
                    b_path.is_file()
                    and str(b_path.resolve()).casefold() not in active_backups
                ):
                    try:
                        b_path.unlink()
                    except OSError:
                        pass
            if (
                prev_catalog_patch
                and applied_catalog_patch is None
                and not applied_native_patches
                and prev_catalog_patch.get("backup")
            ):
                cb = Path(str(prev_catalog_patch["backup"]))
                if cb.is_file() and str(cb.resolve()).casefold() not in active_backups:
                    try:
                        cb.unlink()
                    except OSError:
                        pass
            # Prune orphan _orig_spine/<prefix> directories for retired Spine slots
            orig_spine_root = mods_root() / "_orig_spine"
            if orig_spine_root.is_dir():
                active_prefixes: set[str] = set()
                for sp in all_spine_replacements:
                    pfx = str((sp.get("target") or {}).get("prefix") or "").strip()
                    if pfx:
                        active_prefixes.add(pfx.casefold())
                    for db in sp.get("deployed_bundles") or []:
                        bpfx = str(db.get("prefix") or "").strip()
                        if bpfx:
                            active_prefixes.add(bpfx.casefold())
                for child in orig_spine_root.iterdir():
                    if child.is_dir() and child.name.casefold() not in active_prefixes:
                        shutil.rmtree(child, ignore_errors=True)

    # Scoped ACL repair: only touch newly written pack dirs & metadata files
    # (never recursively scan gigabytes of spine-bundle-cache or native-backups).
    repair_inherited_acl(mods_root(), recursive=False)
    for pack_dest in pack_destinations:
        repair_inherited_acl(pack_dest, recursive=True)
    if spine_requests and (mods_root() / "_orig_spine").is_dir():
        repair_inherited_acl(mods_root() / "_orig_spine", recursive=True)
    repair_inherited_acl(manager_root(), recursive=False)
    repair_inherited_acl(manager_root() / "install-manifest.json", recursive=False)
    repair_inherited_acl(compatibility_path, recursive=False)
    return record


def install(runtime: Path, pack: Path, game: GameInstall) -> dict:
    """Backward-compatible single-pack entry point."""
    return install_many(runtime, [pack], game)


def plan_install(runtime: Path, pack: Path, game: GameInstall) -> dict:
    issues: list[str] = []
    if not game.complete:
        missing = [
            str(path)
            for path in (
                game.game_dir / "TheBazaar.exe",
                game.game_dir / "TheBazaar_Data",
            )
            if not path.exists()
        ]
        issues.append("incomplete game installation; missing: " + ", ".join(missing))
    if not runtime.is_file():
        issues.append(f"runtime DLL not built: {runtime}")
    pack_errors = validate_pack(pack)
    issues.extend(f"invalid pack: {error}" for error in pack_errors)
    if game.complete and not pack_errors:
        issues.extend(native_patch_plan_issues(pack, game))
    bepinex = bepinex_status(game.game_dir)
    bootstrap_available = (
        DEFAULT_BEPINEX_ARCHIVE.is_file()
        and sha256_file(DEFAULT_BEPINEX_ARCHIVE).casefold()
        == BEPINEX_ARCHIVE_SHA256
    )
    if not bepinex["ready"] and not bootstrap_available:
        issues.append(
            "BepInEx is missing and the verified Skin Manager bootstrap payload "
            "is unavailable; reinstall Skin Manager"
        )

    manifest = None
    manifest_path = pack / "mod.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pack_id = (manifest or {}).get("id", "external.skin.pack")
    return {
        "ready": not issues,
        "issues": issues,
        "game": asdict(game),
        "source_runtime": str(runtime),
        "source_pack": str(pack),
        "bepinex": {
            **bepinex,
            "bootstrap_available": bootstrap_available,
            "action": "none" if bepinex["ready"] else "install_or_repair",
        },
        "compatibility_fingerprint": (
            runtime_compatibility_payload(game)
            if game.complete
            else None
        ),
        "destinations": {
            "plugin": str(
                game.game_dir
                / "BepInEx"
                / "plugins"
                / "BazaarSkinManagerRuntime"
                / runtime.name
            ),
            "pack": str(mods_root() / pack_id),
            "record": str(manager_root() / "install-manifest.json"),
            "runtime_compatibility": str(runtime_compatibility_path()),
            "native_patches": list(
                dict.fromkeys(
                    str(native_patch_target(game, item["deployment"]))
                    for item in native_patch_specs(pack)
                )
            )
            if game.complete and not pack_errors
            else [],
            "addressables_catalog": (
                str(addressables_catalog_path(game))
                if (
                    game.complete
                    and not pack_errors
                    and native_patch_specs(pack)
                )
                else None
            ),
        },
    }


def plan_uninstall() -> dict:
    record_path = manager_root() / "install-manifest.json"
    if not record_path.is_file():
        compatibility = runtime_compatibility_path()
        return {
            "installed": compatibility.is_file(),
            "record": str(record_path),
            "targets": [str(compatibility)] if compatibility.is_file() else [],
        }
    record = json.loads(record_path.read_text(encoding="utf-8"))
    pack_entries = record.get("packs") or (
        [record["pack"]] if record.get("pack") else []
    )
    targets = [
        entry["path"]
        for entry in (
            record.get("plugin"),
            record.get("runtime_compatibility"),
        )
        if entry and entry.get("path")
    ]
    targets.extend(
        entry["path"] for entry in pack_entries if entry.get("path")
    )
    targets.extend(
        item["target"]
        for item in record.get("native_patches") or []
        if item.get("target")
    )
    return {
        "installed": True,
        "record": str(record_path),
        "targets": targets,
    }


def installation_diagnostics(
    *,
    deep_verify: bool = True,
    game: GameInstall | None = None,
) -> dict:
    record_path = manager_root() / "install-manifest.json"
    if not record_path.is_file():
        return {
            "installed": False,
            "healthy": False,
            "deep_verified": bool(deep_verify),
            "reason": "manager install record not found",
        }

    record = json.loads(record_path.read_text(encoding="utf-8"))
    recorded_dir_str = str((record.get("game") or {}).get("game_dir") or "").strip()
    if (
        game is not None
        and recorded_dir_str
        and str(game.game_dir.resolve()).casefold()
        == str(Path(recorded_dir_str).resolve()).casefold()
    ):
        resolved_game = game
    else:
        resolved_game = recorded_install(record)
    game_dir = resolved_game.game_dir
    current = fingerprint(resolved_game)
    previous = record.get("game_fingerprint") or {}
    plugin = Path(record["plugin"]["path"])
    pack_entries = record.get("packs") or (
        [record["pack"]] if record.get("pack") else []
    )
    packs = [Path(entry["path"]) for entry in pack_entries]
    if deep_verify:
        plugin_hash_matches = (
            plugin.is_file()
            and sha256_file(plugin) == record["plugin"].get("sha256")
        )
    else:
        plugin_hash_matches = plugin.is_file()
    previous_files = previous.get("files") or {}
    current_files = current.get("files") or {}
    update_detected = (
        previous.get("build_id") != current.get("build_id")
        or previous_files != current_files
    )
    compatibility_entry = record.get("runtime_compatibility") or {}
    compatibility = Path(
        compatibility_entry.get("path") or runtime_compatibility_path()
    )
    if deep_verify:
        compatibility_hash_matches = (
            compatibility.is_file()
            and sha256_file(compatibility)
            == compatibility_entry.get("sha256")
        )
    else:
        compatibility_hash_matches = compatibility.is_file()
    compatibility_errors: list[str] = []
    if compatibility.is_file():
        try:
            compatibility_payload = json.loads(
                compatibility.read_text(encoding="utf-8")
            )
            compatibility_errors = runtime_compatibility_errors(
                compatibility_payload,
                resolved_game,
                current_fingerprint=current,
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            compatibility_errors = [
                f"runtime compatibility record is malformed: {error}"
            ]
    else:
        compatibility_errors = ["runtime compatibility record is missing"]
    native_patches = record.get("native_patches") or []
    catalog_patch = record.get("native_catalog_patch")
    if deep_verify:
        native_targets_patched = all(
            Path(item["target"]).is_file()
            and sha256_file(Path(item["target"])) == item.get("patched_sha256")
            for item in native_patches
        )
        native_backups_valid = all(
            Path(item["backup"]).is_file()
            and sha256_file(Path(item["backup"])) == item.get("original_sha256")
            for item in native_patches
        )
        catalog_target_patched = (
            not catalog_patch
            or (
                Path(catalog_patch["target"]).is_file()
                and sha256_file(Path(catalog_patch["target"]))
                == catalog_patch.get("patched_sha256")
            )
        )
        catalog_backup_valid = (
            not catalog_patch
            or (
                Path(catalog_patch["backup"]).is_file()
                and sha256_file(Path(catalog_patch["backup"]))
                == catalog_patch.get("original_sha256")
            )
        )
    else:
        native_targets_patched = all(
            Path(item["target"]).is_file() for item in native_patches
        )
        native_backups_valid = all(
            Path(item["backup"]).is_file() for item in native_patches
        )
        catalog_target_patched = (
            not catalog_patch or Path(catalog_patch["target"]).is_file()
        )
        catalog_backup_valid = (
            not catalog_patch or Path(catalog_patch["backup"]).is_file()
        )
    spine_replacements = record.get("spine_replacements") or []
    managed_payload_present = bool(pack_entries or spine_replacements)
    loader_status = bepinex_status(game_dir)
    packs_present = managed_payload_present and all(
        pack.is_dir() for pack in packs
    )
    if deep_verify:
        packs_valid = managed_payload_present and all(
            pack.is_dir() and not validate_pack(pack) for pack in packs
        )
    else:
        packs_valid = managed_payload_present and all(
            pack.is_dir() and (pack / "mod.json").is_file() for pack in packs
        )
    checks = {
        "game_complete": resolved_game.complete,
        "bepinex_present": loader_status["ready"],
        "plugin_present": plugin.is_file(),
        "plugin_hash_matches": plugin_hash_matches,
        "packs_present": packs_present,
        "packs_valid": packs_valid,
        "runtime_compatibility_present": compatibility.is_file(),
        "runtime_compatibility_hash_matches": compatibility_hash_matches,
        "runtime_compatibility_matches_current": not compatibility_errors,
        "native_patch_targets_patched": native_targets_patched,
        "native_patch_backups_valid": native_backups_valid,
        "addressables_catalog_patched": catalog_target_patched,
        "addressables_catalog_backup_valid": catalog_backup_valid,
        "game_update_detected": update_detected,
    }
    # Keep the original single-pack diagnostic keys for callers from 1.0.x.
    checks["pack_present"] = checks["packs_present"]
    checks["pack_valid"] = checks["packs_valid"]
    positive_checks = {
        key: value
        for key, value in checks.items()
        if key != "game_update_detected"
    }
    deployment_warnings = list(record.get("deployment_warnings") or [])
    healthy = (
        all(positive_checks.values())
        and not update_detected
        and not deployment_warnings
    )
    operational = all(
        checks[key]
        for key in (
            "game_complete",
            "bepinex_present",
            "plugin_present",
            "packs_present",
            "packs_valid",
        )
    )
    update_required = (
        update_detected
        or not checks["runtime_compatibility_matches_current"]
    )
    return {
        "installed": True,
        "healthy": healthy,
        "operational": operational,
        "deep_verified": bool(deep_verify),
        "components": {
            "manager": record.get("manager") or {"version": None},
            "bepinex": {
                **(record.get("bepinex") or {}),
                **loader_status,
            },
            "runtime": record.get("runtime") or {
                "version": None,
                "path": record["plugin"].get("path"),
                "sha256": record["plugin"].get("sha256"),
            },
            "packs": [
                {
                    "id": entry.get("id"),
                    "version": entry.get("version"),
                    "target": entry.get("target"),
                    "source_pack": entry.get("source_pack"),
                    "manifest_sha256": entry.get("manifest_sha256"),
                }
                for entry in pack_entries
            ],
            "spine_replacements": spine_replacements,
            "pack": {
                "id": pack_entries[0].get("id") if pack_entries else None,
                "version": (
                    pack_entries[0].get("version") if pack_entries else None
                ),
                "manifest_sha256": (
                    pack_entries[0].get("manifest_sha256")
                    if pack_entries
                    else None
                ),
            },
        },
        "state": (
            "healthy"
            if healthy
            else "degraded"
            if operational
            else "update_required"
            if update_required
            else "repair_required"
        ),
        "update_required": update_required,
        "checks": checks,
        "compatibility_errors": compatibility_errors,
        "deployment_warnings": deployment_warnings,
        "compatibility_notes": list(record.get("compatibility_notes") or []),
        "previous_fingerprint": previous,
        "current_fingerprint": current,
        "repair_command": (
            "python tools/bazaar_skin_manager.py plan-install"
            if update_required
            else "python tools/bazaar_skin_manager.py install"
            if not healthy
            else None
        ),
        "action_required": (
            "Game files differ from the last verified fingerprint. Runtime "
            "and structurally compatible slots continue in best-effort mode; "
            "re-deploy to refresh the compatibility evidence when convenient."
            if update_required
            else "Repair the owned runtime/pack files with install."
            if not healthy
            else None
        ),
    }


def uninstall() -> list[str]:
    record_path = manager_root() / "install-manifest.json"
    if not record_path.is_file():
        compatibility = runtime_compatibility_path()
        if compatibility.is_file():
            compatibility.unlink()
            return [str(compatibility)]
        return []
    record = json.loads(record_path.read_text(encoding="utf-8"))
    # Recover every file whose provenance is still exact. Independently
    # changed files are preserved instead of turning cancellation into a hard
    # stop; their verified backups are retained in a detached recovery report.
    native_restore_issues: list[str] = []
    native_records = []
    catalog_patch = record.get("native_catalog_patch")
    if catalog_patch:
        native_records.append(("Addressables catalog", catalog_patch))
    native_records.extend(
        (f"native bundle {Path(item['target']).name}", item)
        for item in reversed(record.get("native_patches") or [])
    )
    for label, item in native_records:
        target = Path(item["target"])
        backup = Path(item["backup"])
        current_hash = sha256_file(target) if target.is_file() else None
        original_hash = item.get("original_sha256")
        patched_hash = item.get("patched_sha256")
        backup_valid = (
            backup.is_file() and sha256_file(backup) == original_hash
        )
        if current_hash == original_hash:
            continue
        if current_hash == patched_hash or current_hash is None:
            if not backup_valid:
                native_restore_issues.append(
                    f"{label}: verified original backup is missing"
                )
            continue
        native_restore_issues.append(
            f"{label}: file changed outside Skin Manager"
        )
    removed: list[str] = []
    retained_backups: list[str] = []
    if catalog_patch:
        target = Path(catalog_patch["target"])
        backup = Path(catalog_patch["backup"])
        current_hash = sha256_file(target) if target.is_file() else None
        if (
            backup.is_file()
            and sha256_file(backup) == catalog_patch.get("original_sha256")
            and (
                current_hash is None
                or current_hash == catalog_patch.get("patched_sha256")
            )
        ):
            atomic_copy_file(backup, target)
            removed.append(str(target))
        if backup.is_file():
            backup_valid = (
                sha256_file(backup) == catalog_patch.get("original_sha256")
            )
            if current_hash == catalog_patch.get("original_sha256") or (
                backup_valid
                and current_hash in {None, catalog_patch.get("patched_sha256")}
            ):
                backup.unlink()
                removed.append(str(backup))
            else:
                retained_backups.append(str(backup))
    for item in reversed(record.get("native_patches") or []):
        target = Path(item["target"])
        backup = Path(item["backup"])
        current_hash = sha256_file(target) if target.is_file() else None
        if (
            backup.is_file()
            and sha256_file(backup) == item.get("original_sha256")
            and (
                current_hash is None
                or current_hash == item.get("patched_sha256")
            )
        ):
            atomic_copy_file(backup, target)
            removed.append(str(target))
        if backup.is_file():
            backup_valid = sha256_file(backup) == item.get("original_sha256")
            if current_hash == item.get("original_sha256") or (
                backup_valid
                and current_hash in {None, item.get("patched_sha256")}
            ):
                backup.unlink()
                removed.append(str(backup))
            else:
                retained_backups.append(str(backup))
    pack_entries = record.get("packs") or (
        [record["pack"]] if record.get("pack") else []
    )
    spine_trigger = record.get("spine_trigger") or {}
    trigger_cleanup_entries = [
        {"path": spine_trigger.get("plugin")},
        {"path": spine_trigger.get("config")},
        {"path": spine_trigger.get("orig_dir")},
    ]
    for entry in (
        [record.get("plugin"), record.get("runtime_compatibility")]
        + trigger_cleanup_entries
        + pack_entries
    ):
        if not entry or not entry.get("path"):
            continue
        path = Path(entry["path"])
        if path.is_file():
            path.unlink()
            removed.append(str(path))
        elif path.is_dir():
            shutil.rmtree(path)
            removed.append(str(path))
    record_path.unlink()
    compatibility = runtime_compatibility_path()
    if compatibility.is_file() and str(compatibility) not in removed:
        compatibility.unlink()
        removed.append(str(compatibility))
    warning_path = manager_root() / "last-uninstall-warnings.json"
    if native_restore_issues:
        atomic_write_text(
            warning_path,
            serialized_json(
                {
                    "schema_version": 1,
                    "message": (
                        "Cancellation completed in best-effort mode. Files "
                        "changed outside Skin Manager were preserved."
                    ),
                    "warnings": native_restore_issues,
                    "retained_backups": retained_backups,
                }
            ),
        )
        removed.append(str(warning_path))
    elif warning_path.is_file():
        warning_path.unlink()
    return removed


def choose_install(args: argparse.Namespace) -> GameInstall:
    if args.game_dir:
        return explicit_install(args.game_dir)
    installs = detect_installs()
    if not installs:
        raise RuntimeError("Steam appmanifest_1617400.acf was not found")
    complete = [item for item in installs if item.complete]
    return complete[0] if complete else installs[0]


def choose_pack(args: argparse.Namespace) -> Path:
    if args.pack is None:
        raise ValueError(
            "--pack is required for validate-pack, plan-install, and install."
        )
    return args.pack.resolve()


def preferred_game_install(game_dir: Path | None = None) -> GameInstall:
    if game_dir is not None:
        selected = explicit_install(game_dir)
        if not selected.complete:
            raise RuntimeError(f"Incomplete game installation: {selected.game_dir}")
        return selected

    record_path = manager_root() / "install-manifest.json"
    if record_path.is_file():
        try:
            selected = recorded_install(
                json.loads(record_path.read_text(encoding="utf-8"))
            )
            if selected.complete:
                return selected
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            pass

    complete = [item for item in detect_installs() if item.complete]
    if not complete:
        raise RuntimeError(
            "No complete Steam installation of The Bazaar was detected."
        )
    return complete[0]


def launch_game(game_dir: Path | None = None) -> dict:
    """Start The Bazaar through Steam so Steam authentication is preserved."""
    selected = preferred_game_install(game_dir)
    recovered: list[str] = []
    recovery_warning = None
    try:
        recovered = reconcile_catalog_reset_bundles(selected)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        # Launch availability wins: an unsuccessful repair attempt never
        # prevents Steam from starting the game. Runtime hooks independently
        # fall back to original assets when a route no longer matches.
        recovery_warning = str(error)
    steam = find_steam_executable()
    if steam:
        command = [str(steam), "-applaunch", APP_ID]
        subprocess.Popen(command, cwd=str(steam.parent))
        return {
            "launched": True,
            "method": "steam_executable",
            "game_dir": str(selected.game_dir),
            "command": command,
            "recovered_native_targets": recovered,
            "recovery_warning": recovery_warning,
        }

    if sys.platform != "win32" or not hasattr(os, "startfile"):
        raise RuntimeError(
            "Steam was not found. Start Steam once or select the game through Steam."
        )
    uri = f"steam://rungameid/{APP_ID}"
    os.startfile(uri)
    return {
        "launched": True,
        "method": "steam_protocol",
        "game_dir": str(selected.game_dir),
        "uri": uri,
        "recovered_native_targets": recovered,
        "recovery_warning": recovery_warning,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path)
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--pack", type=Path)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("detect")
    subparsers.add_parser("validate-pack")
    subparsers.add_parser("status")
    subparsers.add_parser("doctor")
    subparsers.add_parser("fingerprint")
    subparsers.add_parser("plan-install")
    subparsers.add_parser("install")
    subparsers.add_parser("plan-uninstall")
    subparsers.add_parser("uninstall")
    subparsers.add_parser("launch")
    args = parser.parse_args()

    try:
        if args.command == "detect":
            print(json.dumps([asdict(item) for item in detect_installs()], default=str, indent=2))
        elif args.command == "validate-pack":
            errors = validate_pack(choose_pack(args))
            print(json.dumps({"valid": not errors, "errors": errors}, indent=2))
            return 1 if errors else 0
        elif args.command == "status":
            record = manager_root() / "install-manifest.json"
            payload = {
                "installed": record.is_file(),
                "record": (
                    json.loads(record.read_text(encoding="utf-8"))
                    if record.is_file()
                    else None
                ),
                "detected": [asdict(item) for item in detect_installs()],
            }
            print(json.dumps(payload, default=str, indent=2))
        elif args.command == "doctor":
            print(json.dumps(installation_diagnostics(), default=str, indent=2))
        elif args.command == "fingerprint":
            print(json.dumps(fingerprint(choose_install(args)), indent=2))
        elif args.command == "plan-install":
            print(
                json.dumps(
                    plan_install(
                        args.runtime.resolve(),
                        choose_pack(args),
                        choose_install(args),
                    ),
                    default=str,
                    indent=2,
                )
            )
        elif args.command == "install":
            print(
                json.dumps(
                    install(args.runtime.resolve(), choose_pack(args), choose_install(args)),
                    indent=2,
                )
            )
        elif args.command == "plan-uninstall":
            print(json.dumps(plan_uninstall(), indent=2))
        elif args.command == "uninstall":
            print(json.dumps({"removed": uninstall()}, indent=2))
        elif args.command == "launch":
            print(
                json.dumps(
                    launch_game(args.game_dir.resolve() if args.game_dir else None),
                    indent=2,
                )
            )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
