#!/usr/bin/env python3
"""High-level service layer for BazaarSkinLite (custom hero retargeting, 1 skin per hero)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import platform

_SPINE_PREVIEW_LOCK = threading.Lock()

from adapter_registry import AdapterRecord, AdapterRegistry
from app_logging import get_logger, translate_runtime_warning
from bazaar_skin_manager import (
    DEFAULT_RUNTIME,
    DEFAULT_SPINE_TRIGGER_DLL,
    SCENE_PLACEMENT_KEYS,
    SPINE_TRIGGER_CONFIG_FILENAME,
    GameInstall,
    IncrementalFallbackError,
    atomic_write_text,
    bepinex_status,
    bootstrap_owned_skin_sync,
    build_spine_trigger_config_text,
    detect_installs,
    existing_install_record,
    explicit_install,
    fingerprint,
    inspect_external_manager,
    installation_diagnostics,
    native_patch_specs,
    native_patch_target,
    normalize_scene_placements,
    owned_skin_sync_runtime_ready,
    preferred_game_install,
    restore_external_manager,
    serialized_json,
    sha256_file,
    uninstall,
    validate_pack,
)
from mod_studio_core import (
    StudioWorkspace,
    _audio_template,
    _retarget_audio_manifest_payload,
    _safe_extract,
    _single_pack_root,
    compute_slot_input_sha256,
)
from native_skins import (
    NativeSkinEntry,
    base_hero_adapter_id,
    discover_hero_native_skins,
    is_default_adapter_id,
    native_skin_thumb_path,
    owned_skins_snapshot_path,
    parse_dynamic_adapter_id,
    skin_label_for_adapter_id,
)
from paths import (
    adapters_dir,
    app_log_path,
    data_root,
    hero_catalog_path,
    manager_root,
    mods_root,
    settings_path,
    workspaces_root,
)
from voice_catalog import (
    VOICE_SLOT_META_BY_ID,
    VOICE_SLOT_ORDER,
    VoiceItem,
    VoiceSlotMeta,
    count_pack_voices,
    discover_pack_voices,
    ensure_runtime_compatible_wav,
)


HERO_DISPLAY_NAMES = {
    "vanessa": "Vanessa-瓦内莎（海盗）",
    "dooley": "Dooley-杜利（机宝）",
    "jules": "Jules-朱尔斯（厨师）",
    "karnok": "Karnok-卡洛克（猎人）",
    "mak": "Mak-马克",
    "pygmalien": "Pygmalien-皮格马利翁（猪猪）",
    "stelle": "Stelle-斯黛尔（黑妹）",
    "hero8": "The Dragons（Rin&Jin）-双龙",
}

HERO_DISPLAY_ORDER = (
    "vanessa",
    "dooley",
    "jules",
    "karnok",
    "mak",
    "pygmalien",
    "stelle",
    "hero8",
)

THUMBNAIL_PRIORITY = (
    "portrait_small",
    "portrait_gameplay",
    "standing_overlay",
    "hero_select",
    "store_image",
    "collection_list",
)


@dataclass(frozen=True)
class HeroOption:
    adapter_id: str
    hero: str
    display_name: str
    skin: str


@dataclass(frozen=True)
class HeroSkinSlot:
    adapter_id: str
    base_adapter_id: str
    hero: str
    skin: str
    skin_label: str
    is_default: bool
    assigned_pack_id: str | None = None
    thumbnail_path: Path | None = None


@dataclass(frozen=True)
class PackInfo:
    pack_id: str
    name: str
    version: str
    source_hero: str
    source_hero_display: str
    source_skin: str
    assigned_adapter_id: str | None
    assigned_hero: str | None
    assigned_hero_display: str | None
    visual_slot_count: int
    has_spine: bool
    audio_route_count: int
    thumbnail_path: Path | None
    workspace_dir: Path
    voice_file_count: int = 0
    deployed: bool = False
    deployed_hero_display: str | None = None
    settings_dirty: bool = False
    assigned_adapter_ids: tuple[str, ...] = ()
    assigned_slots_display: tuple[str, ...] = ()
    deployed_adapter_ids: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        return bool(self.assigned_adapter_ids) or self.assigned_adapter_id is not None


@dataclass(frozen=True)
class GameStatus:
    found: bool
    game_dir: Path | None
    build_id: str | None
    bepinex_ready: bool
    bepinex_version: str | None
    deployed: bool
    deployed_pack_ids: tuple[str, ...] = ()
    deployed_pack_names: tuple[str, ...] = ()
    deployed_adapter_ids: tuple[str, ...] = ()
    deployed_game_dir_changed: bool = False
    external_manager_conflict: bool = False
    game_update_detected: bool = False
    error: str | None = None


@dataclass(frozen=True)
class DeployPlan:
    total_slots: int
    incremental: bool
    to_install: tuple[tuple[str, str], ...] = ()
    to_skip: tuple[tuple[str, str], ...] = ()
    removed_adapter_ids: tuple[str, ...] = ()
    co_resident_adapter_ids: tuple[str, ...] = ()
    full_reinstall_reason: str | None = None
    outdated_plugins: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeployResult:
    deployed_packs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    bepinex_installed_now: bool = False
    bepinex_version: str | None = None
    updated_packs: list[str] = field(default_factory=list)
    skipped_packs: list[str] = field(default_factory=list)
    removed_count: int = 0
    incremental: bool = False
    updated_plugins: list[str] = field(default_factory=list)


def is_game_running() -> bool:
    """Return True if TheBazaar.exe is currently running on Windows."""
    if os.name != "nt":
        return False
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq TheBazaar.exe", "/NH"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "thebazaar.exe" in (proc.stdout or "").lower()
    except (OSError, subprocess.SubprocessError):
        return False


def _sanitize_folder_name(pack_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", pack_id.strip()).strip("._-")
    return cleaned or "skin_pack"


def _read_zip_manifest(archive: Path) -> dict:
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            manifests = [
                name
                for name in zf.namelist()
                if Path(name.replace("\\", "/")).name.casefold() == "mod.json"
            ]
            if len(manifests) == 0:
                raise ValueError(
                    "压缩包内未找到 mod.json，请导入标准完整皮肤包 ZIP。"
                )
            if len(manifests) > 1:
                raise ValueError("压缩包内包含多个 mod.json，无法识别。")
            raw = zf.read(manifests[0]).decode("utf-8-sig")
            payload = json.loads(raw)
    except zipfile.BadZipFile as err:
        raise ValueError("不是有效的 ZIP 压缩包。") from err
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError(f"mod.json 解析失败：{err}") from err
    if not isinstance(payload, dict):
        raise ValueError("mod.json 根节点必须是 JSON 对象。")
    return payload


def _verify_extracted_pack_hashes(pack_root: Path) -> None:
    """Verify asset-index.json integrity and path safety on an extracted pack."""
    index_path = pack_root / "asset-index.json"
    if not index_path.is_file():
        return
    try:
        index = json.loads(index_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError(f"asset-index.json 解析失败：{err}") from err

    root_resolved = pack_root.resolve()
    for relative, expected in (index.get("files") or {}).items():
        norm = str(relative).replace("\\", "/")
        candidate = (pack_root / norm).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError as err:
            raise ValueError(f"皮肤包包含非法路径：{relative}") from err
        if not candidate.is_file():
            raise ValueError(f"皮肤包缺少索引声明的文件：{relative}")
        expected_sha = str((expected or {}).get("sha256") or "").strip().lower()
        if expected_sha and sha256_file(candidate).lower() != expected_sha:
            raise ValueError(f"皮肤包文件校验和不一致：{relative}")


class LiteSkinService:
    """Manages isolated skin library, custom hero retargeting (8 defaults), deploy & restore."""

    def __init__(self) -> None:
        self._registry = AdapterRegistry.load(adapters_dir())
        self._hero_display = self._load_hero_display_names()
        self._settings: dict = {"game_dir": None, "enabled_packs": {}}
        self.load_settings()

    def _load_hero_display_names(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        catalog_file = hero_catalog_path()
        if catalog_file.is_file():
            try:
                catalog = json.loads(catalog_file.read_text(encoding="utf-8"))
                for hero in catalog.get("heroes") or []:
                    hid = str(hero.get("id") or "").strip()
                    dname = str(hero.get("display_name") or hid).strip()
                    if hid:
                        mapping[hid.casefold()] = dname
            except (OSError, json.JSONDecodeError):
                pass
        mapping.update(HERO_DISPLAY_NAMES)
        return mapping

    def hero_display_name(self, hero_id: str) -> str:
        return self._hero_display.get(hero_id.casefold(), hero_id)

    def supported_adapters(self) -> tuple[AdapterRecord, ...]:
        return self._registry.records

    def hero_options(self) -> list[HeroOption]:
        """Return the 8 selectable default-skin hero targets in stable display order."""
        order_index = {h: idx for idx, h in enumerate(HERO_DISPLAY_ORDER)}
        options = [
            HeroOption(
                adapter_id=rec.adapter_id,
                hero=rec.hero,
                display_name=self.hero_display_name(rec.hero),
                skin=rec.skin,
            )
            for rec in self._registry.records
        ]
        options.sort(
            key=lambda o: (
                order_index.get(o.hero.casefold(), 99),
                o.display_name.casefold(),
            )
        )
        return options

    def find_default_adapter_for_hero(self, hero: str) -> AdapterRecord | None:
        hero_key = hero.strip().casefold()
        if not hero_key:
            return None
        for rec in self._registry.records:
            if rec.hero.casefold() == hero_key:
                return rec
            if self.hero_display_name(rec.hero).casefold() == hero_key:
                return rec
        return None

    # ---- Settings --------------------------------------------------------

    def load_settings(self) -> dict:
        path = settings_path()
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw_enabled = dict(loaded.get("enabled_packs") or {})
                    # Valid adapter_id -> single pack_id; same pack_id may bind to multiple slots!
                    clean_enabled: dict[str, str] = {}
                    for adapter_id, pid in raw_enabled.items():
                        aid = str(adapter_id or "").strip()
                        pid_str = str(pid or "").strip()
                        if aid and pid_str and self._registry.find_by_id(aid) is not None:
                            clean_enabled[aid] = pid_str
                    raw_custom_slots = list(loaded.get("custom_skin_slots") or [])
                    clean_custom_slots: list[str] = []
                    seen_custom: set[str] = set()
                    for aid in [*raw_custom_slots, *clean_enabled.keys()]:
                        aid_s = str(aid or "").strip()
                        if (
                            aid_s
                            and not is_default_adapter_id(aid_s)
                            and aid_s.casefold() not in seen_custom
                            and self._registry.find_by_id(aid_s) is not None
                        ):
                            clean_custom_slots.append(aid_s)
                            seen_custom.add(aid_s.casefold())
                    self._settings = {
                        "game_dir": loaded.get("game_dir") or None,
                        "enabled_packs": clean_enabled,
                        "custom_skin_slots": clean_custom_slots,
                        "pvp_player_only": bool(loaded.get("pvp_player_only", False)),
                        "scene_auto_normalize": bool(loaded.get("scene_auto_normalize", True)),
                        "live_portrait_enabled": bool(loaded.get("live_portrait_enabled", True)),
                        "store_use_mirror": bool(loaded.get("store_use_mirror", True)),
                        "store_catalog_url": str(loaded.get("store_catalog_url") or "").strip(),
                    }
                    return self._settings
            except (OSError, json.JSONDecodeError):
                pass
        self._settings = {
            "game_dir": None,
            "enabled_packs": {},
            "custom_skin_slots": [],
            "pvp_player_only": False,
            "scene_auto_normalize": True,
            "live_portrait_enabled": True,
            "store_use_mirror": True,
            "store_catalog_url": "",
        }
        return self._settings

    def save_settings(self) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self._settings, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    @property
    def pvp_player_only(self) -> bool:
        return bool(self._settings.get("pvp_player_only", False))

    def set_pvp_player_only(self, enabled: bool) -> None:
        self._settings["pvp_player_only"] = bool(enabled)
        self.save_settings()
        self.sync_live_trigger_config()

    @property
    def store_use_mirror(self) -> bool:
        return bool(self._settings.get("store_use_mirror", True))

    def set_store_use_mirror(self, enabled: bool) -> None:
        self._settings["store_use_mirror"] = bool(enabled)
        self.save_settings()

    @property
    def store_catalog_url(self) -> str:
        return str(self._settings.get("store_catalog_url") or "").strip()

    def set_store_catalog_url(self, url: str) -> None:
        self._settings["store_catalog_url"] = str(url or "").strip()
        self.save_settings()

    @property
    def scene_auto_normalize(self) -> bool:
        return bool(self._settings.get("scene_auto_normalize", True))

    def set_scene_auto_normalize(self, enabled: bool) -> bool:
        self._settings["scene_auto_normalize"] = bool(enabled)
        self.save_settings()
        return self.sync_live_trigger_config()

    @property
    def live_portrait_enabled(self) -> bool:
        return True

    @property
    def game_dir_override(self) -> Path | None:
        raw = self._settings.get("game_dir")
        if not raw:
            return None
        return Path(str(raw))

    def set_game_dir(self, path: Path | None) -> GameStatus:
        if path is None:
            self._settings["game_dir"] = None
            self.save_settings()
            return self.get_game_status()
        install = explicit_install(path)
        if not install.complete:
            raise ValueError(
                f"所选目录不是完整的《The Bazaar》安装目录：{path}\n"
                "请选择包含 TheBazaar.exe 与 TheBazaar_Data 的游戏根目录。"
            )
        self._settings["game_dir"] = str(install.game_dir)
        self.save_settings()
        return self.get_game_status()

    # ---- Game & Deployment Status ----------------------------------------

    def resolve_game(self) -> GameInstall | None:
        override = self.game_dir_override
        if override is not None:
            candidate = explicit_install(override)
            if candidate.complete:
                return candidate
        try:
            return preferred_game_install(None)
        except RuntimeError:
            installs = [item for item in detect_installs() if item.complete]
            return installs[0] if installs else None

    def _deployed_pack_map(
        self,
    ) -> tuple[dict[str, str], list[str], dict[str, tuple[str, ...]]]:
        """Return (pack_id_lower -> deployed_hero_display, deployed_display_labels, pack_id_lower -> deployed_adapter_ids)."""
        record = existing_install_record()
        if not record:
            return {}, [], {}
        deployed_by_id: dict[str, str] = {}
        adapters_acc: dict[str, list[str]] = {}
        labels: list[str] = []
        for entry in record.get("packs") or []:
            src = entry.get("source_pack") or {}
            src_id = str(src.get("id") or "").strip()
            entry_id = str(entry.get("id") or "").strip()
            tgt = entry.get("target") or {}
            target_hero = str(tgt.get("hero") or "").strip()
            target_skin = str(tgt.get("skin") or "").strip()
            hero_disp = self.hero_display_name(target_hero) if target_hero else ""
            rec = (
                self._registry.find(target_hero, target_skin)
                if target_hero and target_skin
                else None
            )
            aid = rec.adapter_id if rec is not None else ""
            for key_id in (src_id, entry_id):
                if not key_id:
                    continue
                kcf = key_id.casefold()
                deployed_by_id.setdefault(kcf, hero_disp)
                if aid:
                    bucket = adapters_acc.setdefault(kcf, [])
                    if all(x.casefold() != aid.casefold() for x in bucket):
                        bucket.append(aid)
            pack_name = str(src.get("name") or src_id or entry_id).strip()
            if pack_name:
                slot_disp = self.slot_display_name(aid) if aid else hero_disp
                labels.append(f"{slot_disp}: {pack_name}" if slot_disp else pack_name)
        deployed_adapters = {k: tuple(v) for k, v in adapters_acc.items()}
        return deployed_by_id, labels, deployed_adapters

    def get_game_status(self, *, deep_verify: bool = False) -> GameStatus:
        game = self.resolve_game()
        diagnostics = installation_diagnostics(
            deep_verify=deep_verify,
            game=game,
        )
        deployed = bool(diagnostics.get("installed"))
        deployed_map, deployed_names, deployed_adapters = self._deployed_pack_map()
        all_deployed_aids_seen: set[str] = set()
        all_deployed_aids: list[str] = []
        for aid_tuple in deployed_adapters.values():
            for aid_val in aid_tuple:
                if aid_val and aid_val.casefold() not in all_deployed_aids_seen:
                    all_deployed_aids_seen.add(aid_val.casefold())
                    all_deployed_aids.append(aid_val)
        prev_rec = existing_install_record() if deployed else None
        prev_rec_dir = str(((prev_rec or {}).get("game") or {}).get("game_dir") or "").strip()

        if game is None:
            return GameStatus(
                found=False,
                game_dir=self.game_dir_override,
                build_id=None,
                bepinex_ready=False,
                bepinex_version=None,
                deployed=deployed,
                deployed_pack_ids=tuple(sorted(deployed_map.keys())),
                deployed_pack_names=tuple(deployed_names),
                deployed_adapter_ids=tuple(all_deployed_aids),
                error="未自动检测到 Steam 版《The Bazaar》，请点击「更改目录」手动选择游戏文件夹。",
            )

        diag_bep = (diagnostics.get("components") or {}).get("bepinex")
        if (
            isinstance(diag_bep, dict)
            and "ready" in diag_bep
            and str(diag_bep.get("game_dir") or "").casefold()
            == str(game.game_dir.resolve()).casefold()
        ):
            loader = diag_bep
        else:
            loader = bepinex_status(game.game_dir)
        runtime_plugin = (
            game.game_dir
            / "BepInEx"
            / "plugins"
            / "BazaarSkinManagerRuntime"
            / "BazaarSkinManager.Runtime.dll"
        )
        spine_trigger_plugin = (
            game.game_dir
            / "BepInEx"
            / "plugins"
            / "BazaarSpineTrigger"
            / "BazaarSpineTrigger.dll"
        )
        own_sync_only = (
            (not deployed)
            and runtime_plugin.is_file()
            and (not spine_trigger_plugin.is_file())
            and owned_skin_sync_runtime_ready(game)
        )
        external_conflict = (
            (not deployed)
            and (runtime_plugin.is_file() or spine_trigger_plugin.is_file())
            and (not own_sync_only)
        )
        checks = diagnostics.get("checks") or {}
        game_update_detected = deployed and bool(
            diagnostics.get("update_required") or checks.get("game_update_detected")
        )

        game_dir_changed = bool(
            deployed
            and prev_rec_dir
            and str(Path(prev_rec_dir).resolve()).casefold()
            != str(game.game_dir.resolve()).casefold()
        )

        return GameStatus(
            found=True,
            game_dir=game.game_dir,
            build_id=game.build_id,
            bepinex_ready=bool(loader.get("ready")),
            bepinex_version=loader.get("version") or loader.get("bootstrap_version"),
            deployed=deployed,
            deployed_pack_ids=tuple(sorted(deployed_map.keys())),
            deployed_pack_names=tuple(deployed_names),
            deployed_adapter_ids=tuple(all_deployed_aids),
            deployed_game_dir_changed=game_dir_changed,
            external_manager_conflict=external_conflict,
            game_update_detected=game_update_detected,
        )

    # ---- Pack Library & Assignment ---------------------------------------

    def _assigned_adapters_for_pack(self, pack_id: str) -> list[AdapterRecord]:
        enabled_map = self._settings.get("enabled_packs") or {}
        found: list[AdapterRecord] = []
        for adapter_id, pid in enabled_map.items():
            if pid == pack_id:
                rec = self._registry.find_by_id(adapter_id)
                if rec is not None:
                    found.append(rec)
        return found

    def _assigned_adapter_for_pack(self, pack_id: str) -> AdapterRecord | None:
        adapters = self._assigned_adapters_for_pack(pack_id)
        return adapters[0] if adapters else None

    def slot_display_name(self, adapter_id: str) -> str:
        rec = self._registry.find_by_id(adapter_id)
        hero_disp = self.hero_display_name(rec.hero) if rec is not None else adapter_id
        if is_default_adapter_id(adapter_id):
            return f"{hero_disp} · 默认皮肤"
        slabel = skin_label_for_adapter_id(adapter_id)
        return f"{hero_disp} · {slabel}"

    def list_native_skins(
        self,
        hero: str,
        *,
        extract_thumbs: bool = False,
    ) -> tuple[list[NativeSkinEntry], bool]:
        game = self.resolve_game()
        game_dir = game.game_dir if game is not None else None
        return discover_hero_native_skins(
            hero,
            game_dir,
            extract_thumbs=extract_thumbs,
        )

    def owned_skin_sync_status(self) -> dict:
        """Report whether the lightweight owned-skin reader is deployed and whether a snapshot exists."""
        game = self.resolve_game()
        game_found = bool(game is not None and game.complete)
        runtime_ready = (
            owned_skin_sync_runtime_ready(game) if game_found and game is not None else False
        )
        snap = owned_skins_snapshot_path()
        snapshot_synced = False
        snapshot_mtime_ns = 0
        if snap.is_file():
            try:
                st = snap.stat()
                snapshot_mtime_ns = int(st.st_mtime_ns)
                snapshot_synced = st.st_size > 2
            except OSError:
                pass
        return {
            "game_found": game_found,
            "game_running": is_game_running(),
            "runtime_ready": runtime_ready,
            "snapshot_synced": snapshot_synced,
            "snapshot_mtime_ns": snapshot_mtime_ns,
            "snapshot_path": str(snap),
        }

    def enable_owned_skin_sync(self) -> dict:
        """Bootstrap ONLY BepInEx + BazaarSkinManager.Runtime.dll so the game exports
        owned-hero-skins.json on launch without requiring any custom skin pack installation."""
        game = self.resolve_game()
        if game is None or not game.complete:
            raise RuntimeError("未检测到完整的《The Bazaar》游戏目录，请先在主界面指定游戏目录。")
        if owned_skin_sync_runtime_ready(game):
            return {
                "already_ready": True,
                "game_running": is_game_running(),
                "snapshot_path": str(owned_skins_snapshot_path()),
            }
        if is_game_running():
            raise RuntimeError(
                "检测到《The Bazaar》正在运行，请先关闭游戏后再点击「一键启用读取」，部署完成后重启游戏即可自动同步。"
            )
        res = bootstrap_owned_skin_sync(game)
        res["already_ready"] = False
        res["game_running"] = False
        return res

    def inspect_external_manager_conflict(self) -> dict:
        """Inspect external skin-manager artifacts & backup availability in the game directory."""
        game = self.resolve_game()
        if game is None or not game.complete:
            raise RuntimeError("未检测到完整的《The Bazaar》游戏目录，请先在主界面指定游戏目录。")
        return inspect_external_manager(game)

    def restore_external_manager_skins(self) -> dict:
        """Restore game files backed up by an external manager and remove conflicting skin plugins."""
        game = self.resolve_game()
        if game is None or not game.complete:
            raise RuntimeError("未检测到完整的《The Bazaar》游戏目录，请先在主界面指定游戏目录。")
        if is_game_running():
            raise RuntimeError(
                "检测到《The Bazaar》正在运行，请先完全关闭游戏后再执行还原。"
            )
        return restore_external_manager(game)

    def list_hero_skin_slots(self, base_adapter_id: str) -> list[HeroSkinSlot]:
        """Return default skin slot + any added custom native skin slots for a hero."""
        base_rec = self._registry.find_by_id(base_adapter_id)
        if base_rec is None:
            return []
        enabled_map = self._settings.get("enabled_packs") or {}
        custom_slots = list(self._settings.get("custom_skin_slots") or [])
        slots: list[HeroSkinSlot] = [
            HeroSkinSlot(
                adapter_id=base_rec.adapter_id,
                base_adapter_id=base_rec.adapter_id,
                hero=base_rec.hero,
                skin=base_rec.skin,
                skin_label="默认皮肤",
                is_default=True,
                assigned_pack_id=enabled_map.get(base_rec.adapter_id) or None,
                thumbnail_path=None,
            )
        ]
        seen: set[str] = {base_rec.adapter_id.casefold()}
        for aid in [*custom_slots, *enabled_map.keys()]:
            aid_s = str(aid or "").strip()
            if not aid_s or aid_s.casefold() in seen:
                continue
            if base_hero_adapter_id(aid_s).casefold() != base_rec.adapter_id.casefold():
                continue
            rec = self._registry.find_by_id(aid_s)
            if rec is None:
                continue
            seen.add(aid_s.casefold())
            parsed = parse_dynamic_adapter_id(aid_s)
            thumb = None
            if parsed is not None:
                iname = f"Skin_{parsed[1]}_{parsed[2]}{parsed[3]}"
                tpath = native_skin_thumb_path(iname)
                if tpath.is_file():
                    thumb = tpath
            slots.append(
                HeroSkinSlot(
                    adapter_id=rec.adapter_id,
                    base_adapter_id=base_rec.adapter_id,
                    hero=rec.hero,
                    skin=rec.skin,
                    skin_label=skin_label_for_adapter_id(rec.adapter_id),
                    is_default=False,
                    assigned_pack_id=enabled_map.get(rec.adapter_id) or None,
                    thumbnail_path=thumb,
                )
            )
        return slots

    def add_custom_skin_slot(self, adapter_id: str) -> HeroSkinSlot:
        aid = str(adapter_id or "").strip()
        rec = self._registry.find_by_id(aid)
        if rec is None:
            raise ValueError(f"不支持的目标皮肤槽位：{aid}")
        aid = rec.adapter_id
        if not is_default_adapter_id(aid):
            custom_slots = list(self._settings.get("custom_skin_slots") or [])
            if all(s.casefold() != aid.casefold() for s in custom_slots):
                custom_slots.append(aid)
                self._settings["custom_skin_slots"] = custom_slots
                self.save_settings()
        base_id = base_hero_adapter_id(aid)
        for slot in self.list_hero_skin_slots(base_id):
            if slot.adapter_id.casefold() == aid.casefold():
                return slot
        raise ValueError(f"无法创建皮肤槽位：{aid}")

    def add_custom_skin_slots(self, adapter_ids: list[str]) -> list[str]:
        """Batch-add multiple custom skin slots in a single settings write."""
        custom_slots = list(self._settings.get("custom_skin_slots") or [])
        existing_cf = {str(s).casefold() for s in custom_slots}
        added: list[str] = []
        changed = False
        for raw_id in adapter_ids:
            aid = str(raw_id or "").strip()
            rec = self._registry.find_by_id(aid)
            if rec is None:
                continue
            aid = rec.adapter_id
            if is_default_adapter_id(aid):
                continue
            if aid.casefold() not in existing_cf:
                custom_slots.append(aid)
                existing_cf.add(aid.casefold())
                added.append(aid)
                changed = True
        if changed:
            self._settings["custom_skin_slots"] = custom_slots
            self.save_settings()
        return added

    def remove_custom_skin_slot(self, adapter_id: str) -> None:
        aid = str(adapter_id or "").strip()
        if is_default_adapter_id(aid):
            self.unassign_slot(aid)
            return
        enabled_map = self._settings.setdefault("enabled_packs", {})
        for k in list(enabled_map.keys()):
            if k.casefold() == aid.casefold():
                del enabled_map[k]
        custom_slots = [
            s
            for s in (self._settings.get("custom_skin_slots") or [])
            if str(s).casefold() != aid.casefold()
        ]
        self._settings["custom_skin_slots"] = custom_slots
        self.save_settings()

    def enabled_slot_assignments(self) -> list[tuple[str, str]]:
        """Return all active (adapter_id, pack_id) slot bindings."""
        enabled_map = self._settings.get("enabled_packs") or {}
        return [
            (str(aid), str(pid))
            for aid, pid in enabled_map.items()
            if aid and pid and self._registry.find_by_id(str(aid)) is not None
        ]

    def _build_pack_info(
        self,
        workspace: StudioWorkspace,
        deployed_map: dict[str, str],
        deployed_adapters_map: dict[str, tuple[str, ...]] | None = None,
    ) -> PackInfo | None:
        state = workspace.state or {}
        pack = state.get("pack") or {}
        target = state.get("target") or {}
        pack_id = str(pack.get("id") or "").strip()
        if not pack_id:
            return None

        source_hero = str(target.get("hero") or "").strip() or "未知"
        source_skin = str(target.get("skin") or "").strip() or ""

        visual_slots = state.get("visual_slots") or {}
        thumb: Path | None = None
        for slot in THUMBNAIL_PRIORITY:
            rel = visual_slots.get(slot)
            if rel:
                candidate = workspace.directory / str(rel)
                if candidate.is_file():
                    thumb = candidate
                    break
        if thumb is None:
            for rel in visual_slots.values():
                candidate = workspace.directory / str(rel)
                if candidate.is_file():
                    thumb = candidate
                    break

        anim = state.get("animation") or {}
        has_spine = anim.get("mode") == "spine" and bool(anim.get("files"))

        audio = workspace.audio_manifest() or {}
        audio_count = sum(1 for r in (audio.get("routes") or []) if r.get("variants"))
        voice_file_count = count_pack_voices(workspace.directory, audio)

        assigned_list = self._assigned_adapters_for_pack(pack_id)
        assigned = assigned_list[0] if assigned_list else None
        assigned_ids = tuple(a.adapter_id for a in assigned_list)
        assigned_slots_disp = tuple(
            self.slot_display_name(a.adapter_id) for a in assigned_list
        )
        deployed_hero = deployed_map.get(pack_id.casefold())
        deployed_aids = (
            (deployed_adapters_map or {}).get(pack_id.casefold(), ())
        )

        return PackInfo(
            pack_id=pack_id,
            name=str(pack.get("name") or pack_id).strip(),
            version=str(pack.get("version") or "1.0.0").strip(),
            source_hero=source_hero,
            source_hero_display=self.hero_display_name(source_hero),
            source_skin=source_skin,
            assigned_adapter_id=assigned.adapter_id if assigned else None,
            assigned_hero=assigned.hero if assigned else None,
            assigned_hero_display=(
                self.hero_display_name(assigned.hero) if assigned else None
            ),
            visual_slot_count=len(visual_slots),
            has_spine=has_spine,
            audio_route_count=audio_count,
            thumbnail_path=thumb,
            workspace_dir=workspace.directory,
            voice_file_count=voice_file_count,
            deployed=deployed_hero is not None,
            deployed_hero_display=deployed_hero or None,
            settings_dirty=bool(state.get("lite_settings_dirty", False)),
            assigned_adapter_ids=assigned_ids,
            assigned_slots_display=assigned_slots_disp,
            deployed_adapter_ids=deployed_aids,
        )

    def _load_workspaces(self) -> dict[str, StudioWorkspace]:
        root = workspaces_root()
        if not root.is_dir():
            return {}
        loaded: dict[str, StudioWorkspace] = {}
        for child in sorted(root.iterdir()):
            if not child.is_dir() or not (child / "studio.json").is_file():
                continue
            try:
                ws = StudioWorkspace.load(child)
                pack_id = str((ws.state.get("pack") or {}).get("id") or "").strip()
                if pack_id:
                    loaded[pack_id] = ws
            except Exception:
                continue
        return loaded

    def list_packs(self) -> list[PackInfo]:
        deployed_map, _, deployed_adapters = self._deployed_pack_map()
        packs: list[PackInfo] = []
        for ws in self._load_workspaces().values():
            info = self._build_pack_info(ws, deployed_map, deployed_adapters)
            if info is not None:
                packs.append(info)
        packs.sort(key=lambda p: (p.name.casefold(), p.pack_id.casefold()))
        return packs

    def _import_retargeted_tree(
        self,
        pack_root: Path,
        destination: Path,
        manifest: dict,
        storage_adapter: AdapterRecord,
    ) -> StudioWorkspace:
        """Import a pack whose original target isn't one of our 8 default adapters."""
        _verify_extracted_pack_hashes(pack_root)
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(pack_root, destination)

        state = StudioWorkspace._state_from_pack(destination)
        orig_hero = str((manifest.get("target") or {}).get("hero") or "")
        target_payload = dict(storage_adapter.payload.get("target") or {})
        state["target"] = target_payload
        ws = StudioWorkspace(destination, state)

        # Retarget audio manifest if original hero differs from storage adapter
        if orig_hero.casefold() != storage_adapter.hero.casefold():
            audio = ws.audio_manifest()
            if audio:
                remapped = _retarget_audio_manifest_payload(audio, target_payload)
                if remapped.get("routes"):
                    ws.audio_manifest_path().write_text(
                        json.dumps(remapped, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                else:
                    ws.state["audio_manifest"] = None

        ws.save()
        ws.build_pack()
        errors = validate_pack(ws.directory)
        if errors:
            raise ValueError("皮肤包校验失败：" + "; ".join(errors))
        return ws

    def _find_existing_workspace(
        self,
        workspaces: dict[str, StudioWorkspace],
        pack_id: str,
        name: str = "",
    ) -> StudioWorkspace | None:
        """Locate an existing workspace matching by exact pack_id or same display name."""
        ws = workspaces.get(pack_id)
        if ws is not None:
            return ws
        norm_name = str(name or "").strip().casefold()
        if not norm_name:
            return None
        for cand in workspaces.values():
            cand_name = str((cand.state.get("pack") or {}).get("name") or "").strip().casefold()
            if cand_name and cand_name == norm_name:
                return cand
        return None

    def inspect_zip_existing_pack(self, archive: Path) -> tuple[str, str] | None:
        """Return (existing_pack_id, existing_name) if the archive matches an existing pack by id or name."""
        try:
            manifest = _read_zip_manifest(Path(archive).resolve())
        except Exception:
            return None
        pack_id = str(manifest.get("id") or "").strip()
        name = str(manifest.get("name") or "").strip()
        if not pack_id and not name:
            return None
        existing = self._find_existing_workspace(self._load_workspaces(), pack_id, name)
        if existing is None:
            return None
        existing_id = str((existing.state.get("pack") or {}).get("id") or pack_id).strip()
        existing_name = str((existing.state.get("pack") or {}).get("name") or existing_id).strip()
        return existing_id, existing_name

    def import_zip(
        self,
        archive: Path,
        *,
        target_adapter_id: str | None = None,
        auto_assign: bool = False,
        preserve_user_settings: bool = True,
    ) -> tuple[PackInfo, str | None]:
        """One-click import of a skin pack ZIP, optionally assigning to a chosen hero.

        When re-importing a pack whose ``pack_id`` already exists and
        ``preserve_user_settings`` is True, previously tuned Spine placement,
        portrait/standing offsets, and custom voice slot bindings are preserved.

        Returns ``(PackInfo, replaced_pack_name_or_None)``.
        """
        archive = Path(archive).resolve()
        if not archive.is_file():
            raise FileNotFoundError(f"找不到皮肤包文件：{archive}")

        manifest = _read_zip_manifest(archive)
        pack_id = str(manifest.get("id") or "").strip()
        if not pack_id:
            raise ValueError("皮肤包 mod.json 缺少 id 字段。")
        name = str(manifest.get("name") or pack_id).strip()
        version = str(manifest.get("version") or "1.0.0").strip()

        # Snapshot existing user customizations before overwriting a matching pack (by id or same name)
        prev_custom_spine: dict | None = None
        prev_hero_placements: dict[str, dict] | None = None
        prev_scene_placements: dict[str, dict] | None = None
        prev_lite_transforms: dict | None = None
        prev_custom_voices: dict[str, list[str]] | None = None
        all_workspaces = self._load_workspaces()
        existing_ws = self._find_existing_workspace(all_workspaces, pack_id, name)
        existing_old_id = (
            str((existing_ws.state.get("pack") or {}).get("id") or "").strip()
            if existing_ws is not None
            else ""
        )
        existing_old_dir = existing_ws.directory if existing_ws is not None else None
        if preserve_user_settings and existing_ws is not None:
            prev_anim = existing_ws.state.get("animation") or {}
            if "default_placement" in prev_anim and isinstance(prev_anim.get("placement"), dict):
                prev_custom_spine = dict(prev_anim["placement"])
            if "default_scene_placements" in prev_anim and isinstance(prev_anim.get("scene_placements"), dict):
                prev_scene_placements = normalize_scene_placements(prev_anim.get("scene_placements"))
            if isinstance(prev_anim.get("hero_placements"), dict) and prev_anim["hero_placements"]:
                prev_hero_placements = {
                    str(k): dict(v)
                    for k, v in prev_anim["hero_placements"].items()
                    if isinstance(v, dict)
                }
            raw_tr = existing_ws.state.get("lite_transforms")
            if isinstance(raw_tr, dict) and raw_tr:
                prev_lite_transforms = dict(raw_tr)
            if "default_audio_routes" in existing_ws.state:
                prev_custom_voices = self._extract_slot_assignments(
                    existing_ws.audio_manifest()
                )

        # Pre-check animation files for unsupported binary-only .skel
        anim = manifest.get("animation") or {}
        if anim.get("mode") == "spine":
            anim_files = [str(f).lower() for f in (anim.get("files") or [])]
            has_json = any(f.endswith(".json") for f in anim_files)
            has_skel = any(f.endswith(".skel") for f in anim_files)
            if has_skel and not has_json:
                raise ValueError(
                    "皮肤包内的 Spine 动画仅包含二进制 .skel 文件，缺少 .json 骨骼文件，无法导入。"
                )

        # Determine requested target hero adapter
        assigned_adapter: AdapterRecord | None = None
        if target_adapter_id:
            assigned_adapter = self._registry.find_by_id(target_adapter_id)
            if assigned_adapter is None:
                raise ValueError(f"不支持的目标角色适配器：{target_adapter_id}")
        elif auto_assign:
            orig_hero = str((manifest.get("target") or {}).get("hero") or "").strip()
            assigned_adapter = self.find_default_adapter_for_hero(orig_hero)

        # Determine adapter for workspace storage (exact match if supported, else chosen/fallback)
        orig_target = manifest.get("target") or {}
        exact_adapter = self._registry.find(
            str(orig_target.get("hero") or ""),
            str(orig_target.get("skin") or ""),
        )
        storage_adapter = exact_adapter or assigned_adapter or self._registry.default()

        root = workspaces_root()
        root.mkdir(parents=True, exist_ok=True)
        folder_name = _sanitize_folder_name(pack_id)
        final_dir = root / folder_name

        if exact_adapter is not None:
            # Strict standard validation & import
            with tempfile.TemporaryDirectory() as tmp:
                validator = StudioWorkspace.create(
                    "import.validation",
                    root=Path(tmp),
                    hero=exact_adapter.hero,
                    skin=exact_adapter.skin,
                    skin_name_contains=exact_adapter.skin_name_contains,
                )
                validator.import_zip(archive)

            ws = StudioWorkspace.create(
                folder_name,
                root=root,
                name=name,
                version=version,
                hero=exact_adapter.hero,
                skin=exact_adapter.skin,
                skin_name_contains=exact_adapter.skin_name_contains,
            )
            ws.import_zip(archive)
            ws.set_metadata(
                pack_id=pack_id,
                name=name,
                version=version,
                hero=exact_adapter.hero,
                skin=exact_adapter.skin,
                skin_name_contains=exact_adapter.skin_name_contains,
            )
        else:
            # Community pack originally authored for a non-default skin or another target:
            # verify archive safety & hashes, then normalize into workspace.
            with tempfile.TemporaryDirectory() as tmp:
                extracted = Path(tmp) / "extracted"
                extracted.mkdir()
                _safe_extract(archive, extracted)
                pack_root = _single_pack_root(extracted)
                if pack_root is None:
                    raise ValueError("压缩包目录结构无效，请确认包含单个 mod.json。")
                staged_dir = Path(tmp) / "validated_ws"
                self._import_retargeted_tree(
                    pack_root, staged_dir, manifest, storage_adapter
                )
                if final_dir.exists():
                    shutil.rmtree(final_dir)
                shutil.copytree(staged_dir, final_dir)
            ws = StudioWorkspace.load(final_dir)

        # Re-apply preserved user customizations on re-import
        if existing_ws is not None and preserve_user_settings:
            changed = False
            if prev_custom_spine or prev_hero_placements or prev_scene_placements is not None:
                new_anim = dict(ws.state.get("animation") or {})
                if new_anim.get("mode") == "spine" and new_anim.get("files"):
                    new_anim["default_placement"] = dict(new_anim.get("placement") or {})
                    new_anim["default_scene_placements"] = normalize_scene_placements(
                        new_anim.get("scene_placements")
                    )
                    if prev_hero_placements:
                        merged_hp = dict(new_anim.get("hero_placements") or {})
                        merged_hp.update(prev_hero_placements)
                        new_anim["hero_placements"] = merged_hp
                    if prev_custom_spine:
                        merged = dict(new_anim.get("placement") or {})
                        for key in (
                            "animation",
                            "pvp_animation",
                            "root_x_offset",
                            "root_y_offset",
                            "scale_multiplier",
                        ):
                            if key in prev_custom_spine:
                                merged[key] = prev_custom_spine[key]
                        new_anim["placement"] = merged
                    if prev_scene_placements is not None:
                        new_anim["scene_placements"] = dict(prev_scene_placements)
                    ws.state["animation"] = new_anim
                    changed = True
            if prev_lite_transforms:
                ws.state["lite_transforms"] = dict(prev_lite_transforms)
                changed = True
            if changed:
                ws.save()
                self._sync_workspace_manifest_placement(ws)
            if prev_custom_voices is not None:
                available = {
                    v.file
                    for v in discover_pack_voices(ws.directory, ws.audio_manifest())
                }
                filtered_voices = {
                    slot: [f for f in files if f in available]
                    for slot, files in prev_custom_voices.items()
                }
                try:
                    self.save_skin_voices(pack_id, filtered_voices)
                    ws = StudioWorkspace.load(ws.directory)
                except Exception as exc:
                    get_logger().warning("Failed restoring voices on re-import of %s: %s", pack_id, exc)

        # If overwriting a same-name pack that had a different pack_id, clean up its old folder and migrate assignment
        if (
            existing_old_id
            and existing_old_id != pack_id
            and existing_old_dir is not None
            and existing_old_dir.resolve() != ws.directory.resolve()
        ):
            try:
                if existing_old_dir.is_dir():
                    shutil.rmtree(existing_old_dir)
            except Exception as exc:
                get_logger().warning("Failed removing superseded same-name workspace %s: %s", existing_old_dir, exc)
            enabled_map = self._settings.get("enabled_packs") or {}
            migrated = False
            for adapter_k, assigned_pid in list(enabled_map.items()):
                if assigned_pid == existing_old_id:
                    enabled_map[adapter_k] = pack_id
                    migrated = True
            if migrated:
                self.save_settings()

        ws.state["source_zip_sha256"] = sha256_file(archive).lower()
        deployed_map, _, deployed_adapters = self._deployed_pack_map()
        if (
            pack_id.casefold() in deployed_map
            or (existing_old_id and existing_old_id.casefold() in deployed_map)
        ):
            ws.state["lite_settings_dirty"] = True
        ws.save()

        replaced_name: str | None = None
        if assigned_adapter is not None:
            replaced_name = self.assign_pack(
                pack_id, assigned_adapter.adapter_id, allow_replace=True
            )

        info = self._build_pack_info(ws, deployed_map, deployed_adapters)
        if info is None:
            raise RuntimeError("导入后无法读取皮肤包信息。")
        get_logger().info("Imported skin pack %s (%s)", pack_id, name)
        return info, replaced_name

    def assign_pack(
        self,
        pack_id: str,
        adapter_id: str | None,
        *,
        allow_replace: bool = False,
        keep_existing_bindings: bool = False,
    ) -> str | None:
        """Assign a skin pack to a hero skin slot (or None to unassign from all slots).

        - Each individual native skin slot (``adapter_id``) holds at most 1 pack.
        - When ``keep_existing_bindings=True``, the same ``pack_id`` may be bound to
          multiple slots (multiple heroes or multiple skins of the same hero) at once.
        - When ``keep_existing_bindings=False`` (move semantics), existing bindings of
          ``pack_id`` are cleared before binding to ``adapter_id``.
        """
        workspaces = self._load_workspaces()
        if pack_id not in workspaces:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        enabled_map = self._settings.setdefault("enabled_packs", {})

        replaced_name: str | None = None
        if adapter_id is not None:
            if self._registry.find_by_id(adapter_id) is None:
                raise ValueError(f"不支持的目标角色：{adapter_id}")
            prev_pid = enabled_map.get(adapter_id)
            if prev_pid and prev_pid != pack_id and prev_pid in workspaces:
                if not allow_replace:
                    raise ValueError("一名角色只能安装一个皮肤")
                prev_ws = workspaces.get(prev_pid)
                replaced_name = (
                    str((prev_ws.state.get("pack") or {}).get("name") or prev_pid)
                    if prev_ws is not None
                    else prev_pid
                )

        if adapter_id is None or not keep_existing_bindings:
            for existing_adapter, existing_pid in list(enabled_map.items()):
                if existing_pid == pack_id:
                    del enabled_map[existing_adapter]

        if adapter_id is not None:
            rec = self._registry.find_by_id(adapter_id)
            if rec is not None:
                adapter_id = rec.adapter_id
            enabled_map[adapter_id] = pack_id
            if not is_default_adapter_id(adapter_id):
                custom_slots = list(self._settings.get("custom_skin_slots") or [])
                if all(s.casefold() != adapter_id.casefold() for s in custom_slots):
                    custom_slots.append(adapter_id)
                    self._settings["custom_skin_slots"] = custom_slots

        self.save_settings()
        return replaced_name

    def assign_pack_to_slot(
        self,
        pack_id: str,
        adapter_id: str,
        *,
        allow_replace: bool = True,
    ) -> str | None:
        """Bind *pack_id* onto *adapter_id* while keeping any other slots *pack_id* is bound to."""
        return self.assign_pack(
            pack_id,
            adapter_id,
            allow_replace=allow_replace,
            keep_existing_bindings=True,
        )

    def unassign_slot(self, adapter_id: str) -> str | None:
        """Unbind only the specified native skin slot, returning its previous pack_id."""
        enabled_map = self._settings.setdefault("enabled_packs", {})
        removed = enabled_map.pop(adapter_id, None)
        if removed is not None:
            self.save_settings()
        return str(removed) if removed else None

    def move_slot_binding(
        self,
        source_adapter_id: str,
        target_adapter_id: str,
        *,
        allow_replace: bool = True,
    ) -> str | None:
        """Move a pack binding from *source_adapter_id* to *target_adapter_id*."""
        if source_adapter_id == target_adapter_id:
            return None
        enabled_map = self._settings.setdefault("enabled_packs", {})
        pack_id = enabled_map.get(source_adapter_id)
        if not pack_id:
            return None
        replaced = self.assign_pack(
            pack_id,
            target_adapter_id,
            allow_replace=allow_replace,
            keep_existing_bindings=True,
        )
        enabled_map.pop(source_adapter_id, None)
        self.save_settings()
        return replaced

    def delete_pack(self, pack_id: str) -> None:
        self.delete_packs([pack_id])

    def delete_packs(self, pack_ids: list[str] | set[str]) -> int:
        """Delete one or more skin packs from the local library and clear their hero bindings."""
        targets = {str(pid).strip() for pid in (pack_ids or []) if str(pid).strip()}
        if not targets:
            return 0
        workspaces = self._load_workspaces()
        deleted = 0
        for pid in targets:
            ws = workspaces.get(pid)
            if ws is not None and ws.directory.is_dir():
                shutil.rmtree(ws.directory)
                deleted += 1
        enabled_map = self._settings.get("enabled_packs") or {}
        for adapter_id, pid in list(enabled_map.items()):
            if pid in targets:
                del enabled_map[adapter_id]
        self.save_settings()
        return deleted

    def unassign_all_packs(self) -> list[str]:
        """Unassign all skins from left-side hero slots while preserving added custom skin slots."""
        enabled_map = self._settings.get("enabled_packs") or {}
        removed_ids = [str(pid) for pid in enabled_map.values() if pid]
        if enabled_map:
            self._settings["enabled_packs"] = {}
            self.save_settings()
        return removed_ids

    # ---- Position & Scale Adjustments ------------------------------------

    def get_skin_placement(self, pack_id: str) -> dict:
        """Read current position/scale settings and available editable surfaces for a pack."""
        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        anim = ws.state.get("animation") or {}
        has_spine = anim.get("mode") == "spine" and bool(anim.get("files"))
        raw_placement = dict(anim.get("placement") or {})
        raw_default = dict(anim.get("default_placement") or raw_placement)

        def _norm_spine(rec: dict) -> dict:
            return {
                "animation": str(rec.get("animation") or "idle").strip() or "idle",
                "pvp_animation": str(rec.get("pvp_animation") or "").strip(),
                "root_x_offset": float(rec.get("root_x_offset", 0.0)),
                "root_y_offset": float(rec.get("root_y_offset", 300.0)),
                "scale_multiplier": float(rec.get("scale_multiplier", 1.0)),
            }

        def _expand_scenes(raw: dict | None) -> dict[str, dict[str, float]]:
            norm = normalize_scene_placements(raw)
            out: dict[str, dict[str, float]] = {}
            for sk in SCENE_PLACEMENT_KEYS:
                item = norm.get(sk)
                out[sk] = (
                    dict(item)
                    if item is not None
                    else {"offset_x": 0.0, "offset_y": 0.0, "scale_multiplier": 1.0}
                )
            return out

        raw_scenes = anim.get("scene_placements")
        raw_scenes_default = (
            anim.get("default_scene_placements")
            if "default_scene_placements" in anim
            else raw_scenes
        )

        transforms = ws.state.get("lite_transforms") or {}
        p_cfg = transforms.get("portrait_gameplay") or {}
        s_cfg = transforms.get("standing_overlay") or {}

        portrait_path = ws.visual_path("portrait_gameplay")
        portrait_background_path = ws.visual_path("portrait_background")
        standing_path = ws.visual_path("standing_overlay")

        portrait_anim_meta: dict | None = None
        portrait_anim_path: Path | None = None
        raw_pa = ws.state.get("portrait_animation")
        if isinstance(raw_pa, dict) and raw_pa.get("file"):
            cand = (ws.directory / str(raw_pa["file"])).resolve()
            if cand.is_file():
                portrait_anim_path = cand
                portrait_anim_meta = {
                    "file": str(raw_pa["file"]),
                    "cols": max(1, int(raw_pa.get("cols", 1))),
                    "rows": max(1, int(raw_pa.get("rows", 1))),
                    "frames": max(1, int(raw_pa.get("frames", 1))),
                    "fps": max(1.0, float(raw_pa.get("fps", 12.0))),
                }

        portrait_auto_pop_out = False
        if portrait_path is not None and portrait_path.is_file():
            try:
                from PIL import Image
                from portrait_frame import has_transparent_portrait_backdrop

                with Image.open(portrait_path) as _pim:
                    portrait_auto_pop_out = has_transparent_portrait_backdrop(_pim)
            except Exception:
                portrait_auto_pop_out = False
        portrait_pop_out = (
            bool(p_cfg["pop_out_top"])
            if "pop_out_top" in p_cfg and p_cfg["pop_out_top"] is not None
            else portrait_auto_pop_out
        )

        return {
            "pack_id": pack_id,
            "has_spine": has_spine,
            "spine": _norm_spine(raw_placement),
            "spine_default": _norm_spine(raw_default),
            "scene_placements": _expand_scenes(raw_scenes),
            "scene_placements_default": _expand_scenes(raw_scenes_default),
            "scene_auto_normalize": self.scene_auto_normalize,
            "live_portrait_enabled": self.live_portrait_enabled,
            "has_portrait": portrait_path is not None,
            "portrait_path": portrait_path,
            "portrait_background_path": portrait_background_path,
            "portrait_animation": portrait_anim_meta,
            "portrait_anim_path": portrait_anim_path,
            "portrait": {
                "offset_x": float(p_cfg.get("offset_x", 0.0)),
                "offset_y": float(p_cfg.get("offset_y", 0.0)),
                "scale": float(p_cfg.get("scale", 1.0)),
                "pop_out_top": portrait_pop_out,
                "default_pop_out_top": portrait_auto_pop_out,
            },
            "has_standing": standing_path is not None,
            "standing_path": standing_path,
            "standing": {
                "offset_x": float(s_cfg.get("offset_x", 0.0)),
                "offset_y": float(s_cfg.get("offset_y", 0.0)),
                "scale": float(s_cfg.get("scale", 1.0)),
            },
        }

    @staticmethod
    def _sync_workspace_manifest_placement(ws: StudioWorkspace) -> None:
        """Keep workspace/mod.json animation.placement & scene_placements in sync with studio.json."""
        manifest_path = ws.directory / "mod.json"
        if not manifest_path.is_file():
            return
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return
        anim = ws.state.get("animation") or {}
        if anim.get("mode") == "spine" and isinstance(manifest.get("animation"), dict):
            if isinstance(anim.get("placement"), dict):
                manifest["animation"]["placement"] = dict(anim["placement"])
            norm_scenes = normalize_scene_placements(anim.get("scene_placements"))
            if norm_scenes:
                manifest["animation"]["scene_placements"] = norm_scenes
            else:
                manifest["animation"].pop("scene_placements", None)
            if isinstance(anim.get("hero_placements"), dict) and anim["hero_placements"]:
                manifest["animation"]["hero_placements"] = {
                    str(k): dict(v)
                    for k, v in anim["hero_placements"].items()
                    if isinstance(v, dict)
                }
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    def sync_live_trigger_config(self) -> bool:
        """Hot-sync bazaar-spine-triggers.cfg for currently deployed Spine skins.

        Returns True when the live game config was updated AND the deployed
        BazaarSpineTrigger.dll is up to date (hot-reloads within ~1s in-game).
        """
        record = existing_install_record()
        if not isinstance(record, dict):
            return False
        game_info = record.get("game") or {}
        raw_dir = str(game_info.get("game_dir") or "").strip()
        if not raw_dir:
            return False
        game_dir = Path(raw_dir)
        if not game_dir.is_dir():
            return False

        plugin_dest = (
            game_dir
            / "BepInEx"
            / "plugins"
            / "BazaarSkinManagerRuntime"
            / DEFAULT_SPINE_TRIGGER_DLL.name
        )
        config_dest = (
            game_dir / "BepInEx" / "config" / SPINE_TRIGGER_CONFIG_FILENAME
        )

        workspaces = self._load_workspaces()
        ws_by_id = {pid.casefold(): ws for pid, ws in workspaces.items()}

        rules: dict[str, str] = {}
        scene_rules: dict[tuple[str, str], dict[str, float]] = {}
        portrait_anim_rules: dict[str, dict] = {}
        live_portrait_rules: dict[str, dict] = {}
        active_prefixes: set[str] = set()

        # Map deployed adapter_id -> prefix from spine_replacements record
        from bazaar_skin_manager import spine_record_adapter_id, spine_record_prefix

        adapter_to_prefix: dict[str, str] = {}
        for sr in record.get("spine_replacements") or []:
            aid = spine_record_adapter_id(sr)
            pfx = spine_record_prefix(sr)
            if pfx:
                active_prefixes.add(pfx)
                if aid:
                    adapter_to_prefix[aid.casefold()] = pfx
                pvp = str(sr.get("pvp_animation") or "").strip()
                if pvp and pvp != "idle":
                    rules[pfx] = pvp
                for sk, scfg in normalize_scene_placements(sr.get("scene_placements")).items():
                    scene_rules[(pfx, sk)] = scfg

        # Overlay latest workspace settings for every deployed pack
        for p in record.get("packs") or []:
            src = p.get("source_pack") or {}
            pid = str(src.get("id") or p.get("id") or "").strip()
            ws = ws_by_id.get(pid.casefold()) if pid else None
            if ws is None:
                continue
            anim = ws.state.get("animation") or {}
            if anim.get("mode") != "spine" or not anim.get("files"):
                continue
            tgt = p.get("target") or {}
            adapter = self._registry.find(
                str(tgt.get("hero") or ""),
                str(tgt.get("skin") or ""),
            )
            pfx = ""
            if adapter is not None:
                pfx = adapter_to_prefix.get(adapter.adapter_id.casefold(), "")
                if not pfx:
                    tok = adapter.skin_name_contains
                    pfx = tok if tok.startswith("Skin_") else "Skin_" + tok
            if not pfx:
                continue
            active_prefixes.add(pfx)
            placement = anim.get("placement") or {}
            pvp = str(placement.get("pvp_animation") or "").strip()
            if pvp and pvp != "idle":
                rules[pfx] = pvp
            else:
                rules.pop(pfx, None)
            # Clear stale scene rules for this prefix before applying latest workspace values
            for k in [k for k in scene_rules if k[0].casefold() == pfx.casefold()]:
                del scene_rules[k]
            for sk, scfg in normalize_scene_placements(anim.get("scene_placements")).items():
                scene_rules[(pfx, sk)] = scfg
            deployed_dir = Path(str(p.get("path") or ""))
            pa = ws.state.get("portrait_animation")
            has_pa = isinstance(pa, dict) and bool(pa.get("file"))
            # Legacy low-FPS sprite-sheet portraits (@portrait_anim) are retired in v3.1.0;
            # dynamic Spine 4.x skins always render full-FPS HD live portraits (@live_portrait).
            if deployed_dir.is_dir():
                anim_dir = deployed_dir / "animation"
                if anim_dir.is_dir():
                    try:
                        from portrait_3d_generator import compute_live_portrait_rule
                    except ImportError:
                        from core.portrait_3d_generator import compute_live_portrait_rule
                    p_cfg = (ws.state.get("lite_transforms") or {}).get("portrait_gameplay") or {}
                    ws_orig_pg = ws.visual_path("portrait_gameplay")
                    lp_rule = compute_live_portrait_rule(
                        anim_dir,
                        offset_x=float(p_cfg.get("offset_x", 0.0)),
                        offset_y=float(p_cfg.get("offset_y", 0.0)),
                        scale=float(p_cfg.get("scale", 1.0)),
                        has_portrait_anim=has_pa,
                        portrait_png_path=ws_orig_pg,
                    )
                    if lp_rule is not None:
                        live_portrait_rules[pfx] = lp_rule

        if not active_prefixes and not portrait_anim_rules and not live_portrait_rules:
            return False

        # Ensure trigger DLL is up to date when game is closed
        plugin_current = False
        if DEFAULT_SPINE_TRIGGER_DLL.is_file():
            bundled_sha = sha256_file(DEFAULT_SPINE_TRIGGER_DLL)
            if plugin_dest.is_file() and sha256_file(plugin_dest) == bundled_sha:
                plugin_current = True
            elif not is_game_running():
                try:
                    plugin_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(DEFAULT_SPINE_TRIGGER_DLL, plugin_dest)
                    plugin_current = True
                except OSError as exc:
                    get_logger().warning("Could not refresh BazaarSpineTrigger.dll live: %s", exc)

        orig_dir = (mods_root() / "_orig_spine").resolve()
        cfg_text = build_spine_trigger_config_text(
            pvp_player_only=self.pvp_player_only,
            scene_auto_normalize=self.scene_auto_normalize,
            orig_dir=orig_dir,
            active_prefixes=active_prefixes,
            rules=rules,
            scene_rules=scene_rules,
            portrait_anim_rules=portrait_anim_rules,
            live_portrait_enabled=self.live_portrait_enabled,
            live_portrait_rules=live_portrait_rules,
        )
        try:
            config_dest.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(config_dest, cfg_text)
        except OSError as exc:
            get_logger().warning("Could not live-sync bazaar-spine-triggers.cfg: %s", exc)
            return False

        # Persist live-synced pvp_animation & scene_placements back into
        # install-manifest.json so subsequent incremental deploys keep them.
        try:
            manifest_path = manager_root() / "install-manifest.json"
            if manifest_path.is_file() and isinstance(record.get("spine_replacements"), list):
                manifest_dirty = False
                for sr in record["spine_replacements"]:
                    sr_pfx = spine_record_prefix(sr)
                    if not sr_pfx:
                        continue
                    new_pvp = rules.get(sr_pfx, "")
                    if str(sr.get("pvp_animation") or "") != new_pvp:
                        if new_pvp:
                            sr["pvp_animation"] = new_pvp
                        else:
                            sr.pop("pvp_animation", None)
                        manifest_dirty = True
                    new_scenes = {
                        sk: scfg
                        for (rpfx, sk), scfg in scene_rules.items()
                        if rpfx.casefold() == sr_pfx.casefold()
                    }
                    old_scenes = normalize_scene_placements(sr.get("scene_placements"))
                    if old_scenes != new_scenes:
                        if new_scenes:
                            sr["scene_placements"] = new_scenes
                        else:
                            sr.pop("scene_placements", None)
                        manifest_dirty = True
                if manifest_dirty:
                    atomic_write_text(manifest_path, serialized_json(record))
        except Exception as exc:
            get_logger().warning(
                "Could not persist live-synced spine rules to install-manifest.json: %s",
                exc,
            )

        get_logger().info(
            "Live-synced bazaar-spine-triggers.cfg (prefixes=%d, scene_rules=%d, live_portraits=%d, plugin_current=%s)",
            len(active_prefixes),
            len(scene_rules),
            len(live_portrait_rules),
            plugin_current,
        )
        return plugin_current

    def save_skin_placement(
        self,
        pack_id: str,
        *,
        spine: dict | None = None,
        scene_placements: dict | None = None,
        portrait: dict | None = None,
        standing: dict | None = None,
    ) -> dict:
        """Persist position/scale adjustments non-destructively into the pack workspace."""
        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        base_changed = False
        runtime_changed = False

        if spine is not None or scene_placements is not None:
            anim = dict(ws.state.get("animation") or {})
            if anim.get("mode") == "spine" and anim.get("files"):
                if spine is not None:
                    if "default_placement" not in anim:
                        anim["default_placement"] = dict(anim.get("placement") or {})
                    scale = float(spine.get("scale_multiplier", 1.0))
                    if not (0.1 <= scale <= 4.0):
                        raise ValueError("Spine 缩放比例必须在 0.1 到 4.0 之间。")
                    rx = max(-500.0, min(500.0, float(spine.get("root_x_offset", 0.0))))
                    ry = max(-500.0, min(500.0, float(spine.get("root_y_offset", 300.0))))
                    anim_name = str(spine.get("animation") or "idle").strip() or "idle"
                    pvp_anim_name = str(spine.get("pvp_animation") or "").strip()
                    existing_placement = dict(anim.get("placement") or {})
                    prev_base = (
                        str(existing_placement.get("animation") or "idle").strip() or "idle",
                        round(float(existing_placement.get("root_x_offset", 0.0)), 1),
                        round(float(existing_placement.get("root_y_offset", 300.0)), 1),
                        round(float(existing_placement.get("scale_multiplier", 1.0)), 3),
                    )
                    new_base = (anim_name, round(rx, 1), round(ry, 1), round(scale, 3))
                    if prev_base != new_base:
                        base_changed = True
                    if str(existing_placement.get("pvp_animation") or "").strip() != pvp_anim_name:
                        runtime_changed = True
                    existing_placement.update(
                        {
                            "animation": anim_name,
                            "pvp_animation": pvp_anim_name,
                            "root_x_offset": round(rx, 1),
                            "root_y_offset": round(ry, 1),
                            "scale_multiplier": round(scale, 3),
                        }
                    )
                    anim["placement"] = existing_placement
                    assigned = self._assigned_adapter_for_pack(pack_id)
                    if assigned is not None:
                        hero_placements = dict(anim.get("hero_placements") or {})
                        hero_placements[assigned.adapter_id] = dict(existing_placement)
                        anim["hero_placements"] = hero_placements

                if scene_placements is not None:
                    if "default_scene_placements" not in anim:
                        anim["default_scene_placements"] = normalize_scene_placements(
                            anim.get("scene_placements")
                        )
                    prev_scenes = normalize_scene_placements(anim.get("scene_placements"))
                    new_scenes = normalize_scene_placements(scene_placements)
                    if prev_scenes != new_scenes:
                        runtime_changed = True
                    if new_scenes:
                        anim["scene_placements"] = new_scenes
                    else:
                        anim.pop("scene_placements", None)

                ws.state["animation"] = anim

        transforms = dict(ws.state.get("lite_transforms") or {})
        is_spine_pack = (ws.state.get("animation") or {}).get("mode") == "spine"
        portrait_changed = False
        if portrait is not None:
            p_scale = float(portrait.get("scale", 1.0))
            if not (0.2 <= p_scale <= 3.5):
                raise ValueError("头像缩放比例必须在 0.2 到 3.5 之间。")
            new_portrait = {
                "offset_x": round(max(-600.0, min(600.0, float(portrait.get("offset_x", 0.0)))), 1),
                "offset_y": round(max(-600.0, min(600.0, float(portrait.get("offset_y", 0.0)))), 1),
                "scale": round(p_scale, 3),
            }
            if "pop_out_top" in portrait and portrait["pop_out_top"] is not None:
                new_portrait["pop_out_top"] = bool(portrait["pop_out_top"])
            elif "pop_out_top" in (transforms.get("portrait_gameplay") or {}):
                new_portrait["pop_out_top"] = bool(
                    (transforms.get("portrait_gameplay") or {})["pop_out_top"]
                )
            if transforms.get("portrait_gameplay") != new_portrait:
                portrait_changed = True
                if is_spine_pack:
                    # Live Spine 4.x portrait offset/scale hot-syncs directly via trigger cfg
                    runtime_changed = True
                else:
                    base_changed = True
            transforms["portrait_gameplay"] = new_portrait
        if standing is not None:
            s_scale = float(standing.get("scale", 1.0))
            if not (0.2 <= s_scale <= 3.5):
                raise ValueError("立绘缩放比例必须在 0.2 到 3.5 之间。")
            new_standing = {
                "offset_x": round(max(-600.0, min(600.0, float(standing.get("offset_x", 0.0)))), 1),
                "offset_y": round(max(-600.0, min(600.0, float(standing.get("offset_y", 0.0)))), 1),
                "scale": round(s_scale, 3),
            }
            if transforms.get("standing_overlay") != new_standing:
                base_changed = True
            transforms["standing_overlay"] = new_standing
        ws.state["lite_transforms"] = transforms

        ws.save()
        self._sync_workspace_manifest_placement(ws)

        deployed_map, _, _ = self._deployed_pack_map()
        is_deployed = pack_id.casefold() in deployed_map
        portrait_live_applicable = bool(portrait_changed and is_spine_pack)
        live_synced = (
            self.sync_live_trigger_config()
            if (is_deployed and (runtime_changed or scene_placements is not None or portrait_live_applicable))
            else False
        )

        requires_reinstall = bool(base_changed or (runtime_changed and not live_synced))
        if requires_reinstall:
            ws.state["lite_settings_dirty"] = True
            ws.save()

        result = self.get_skin_placement(pack_id)
        result["live_synced"] = live_synced
        result["requires_reinstall"] = requires_reinstall
        return result

    def save_portrait_background(self, pack_id: str, source_image: Path) -> Path:
        """Replace or set a skin's portrait_background.png (center-cropped to 1024x1024 PNG)."""
        from PIL import Image

        ws = self._load_workspaces().get(pack_id)
        if ws is None or not ws.directory.is_dir():
            raise FileNotFoundError(f"找不到皮肤工作区：{pack_id}")
        ws_dir = ws.directory
        src = Path(source_image)
        if not src.is_file():
            raise FileNotFoundError(f"找不到背景图片：{src}")

        with Image.open(src) as raw:
            im = raw.convert("RGB")
            w, h = im.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            cropped = im.crop((left, top, left + side, top + side)).resize(
                (1024, 1024), Image.Resampling.LANCZOS
            )

        dest = ws_dir / "assets" / "portrait_background.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        cropped.save(dest, format="PNG")

        ws = StudioWorkspace.load(ws_dir)
        visual_slots = dict(ws.state.get("visual_slots") or {})
        visual_slots["portrait_background"] = "assets/portrait_background.png"
        ws.state["visual_slots"] = visual_slots
        ws.state.pop("sources", None)
        ws.state["lite_settings_dirty"] = True
        ws.save()
        ws.build_pack()
        return dest

    def generate_3d_animated_portrait(
        self,
        pack_id: str,
        *,
        animation: str | None = None,
        progress_callback=None,
    ) -> dict:
        """Auto-generate 1024x1024 3D open-top portrait, scenic backdrop, and 256px animated sheet from Spine."""
        from portrait_3d_generator import generate_3d_portrait_assets
        from spine_manager_core import import_spine_package

        ws = self._load_workspaces().get(pack_id)
        if ws is None or not ws.directory.is_dir():
            raise FileNotFoundError(f"找不到皮肤工作区：{pack_id}")
        ws_dir = ws.directory
        anim = ws.state.get("animation") or {}
        if anim.get("mode") != "spine" or not anim.get("files"):
            raise ValueError("该皮肤包不包含动态 Spine 模型，无法自动生成 3D 动态头像。")

        out_portrait = ws_dir / "assets" / "portrait_gameplay.png"
        out_bg = ws_dir / "assets" / "portrait_background.png"
        out_anim = ws_dir / "assets" / "portrait_gameplay_anim.png"

        with _SPINE_PREVIEW_LOCK:
            package = import_spine_package(
                ws_dir / "animation",
                workspace=ws_dir / "animation-preview",
            )
            meta = generate_3d_portrait_assets(
                package.json_path,
                package.atlas_path,
                package.texture_path,
                out_portrait_path=out_portrait,
                out_background_path=out_bg,
                out_anim_sheet_path=out_anim,
                animation=animation or (anim.get("placement") or {}).get("animation"),
                cell_size=256,
                target_fps=12.0,
                progress_callback=progress_callback,
            )

        # Update workspace state (studio.json) & rebuild mod.json / asset-index.json cleanly
        visual_slots = dict(ws.state.get("visual_slots") or {})
        visual_slots["portrait_gameplay"] = "assets/portrait_gameplay.png"
        visual_slots["portrait_background"] = "assets/portrait_background.png"
        ws.state["visual_slots"] = visual_slots
        ws.state.pop("sources", None)
        ws.state["portrait_animation"] = {
            "file": "assets/portrait_gameplay_anim.png",
            "cols": int(meta["cols"]),
            "rows": int(meta["rows"]),
            "frames": int(meta["frames"]),
            "fps": float(meta["fps"]),
        }
        transforms = dict(ws.state.get("lite_transforms") or {})
        transforms["portrait_gameplay"] = {
            "offset_x": 0.0,
            "offset_y": 0.0,
            "scale": 1.0,
            "pop_out_top": True,
        }
        ws.state["lite_transforms"] = transforms
        ws.state["lite_settings_dirty"] = True
        ws.save()
        ws.build_pack()

        get_logger().info(
            "Generated 3D animated portrait for %s (%dx%d=%d frames @ %.2ffps, scenic_bg=%s)",
            pack_id,
            meta["cols"],
            meta["rows"],
            meta["frames"],
            meta["fps"],
            meta["has_scenic_bg"],
        )
        return meta

    def prepare_spine_preview(
        self,
        pack_id: str,
        *,
        render_static_pose: bool = True,
    ) -> dict:
        """Load Spine runtime, preloaded atlas images, and real-game scale metrics."""
        from PIL import Image
        from spine_manager_core import import_spine_package, targets as spine_targets
        from spine_runtime import SpineSkeletonRuntime
        from spine_static_preview import (
            calculate_preview_metrics,
            default_preview_animation,
            fallback_preview_metrics,
            render_setup_pose,
        )

        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")
        anim = ws.state.get("animation") or {}
        if anim.get("mode") != "spine" or not anim.get("files"):
            raise ValueError("该皮肤包不包含动态 Spine 资产。")

        package = None
        with _SPINE_PREVIEW_LOCK:
            package = import_spine_package(
                ws.directory / "animation",
                workspace=ws.directory / "animation-preview",
            )
        runtime = SpineSkeletonRuntime(
            package.json_path,
            package.atlas_path,
            fallback_texture=package.texture_path,
        )
        page_images: list[Image.Image] = []
        for page in runtime.pages:
            if page.path.is_file():
                with Image.open(page.path) as loaded:
                    page_images.append(loaded.convert("RGBA"))

        pose = render_setup_pose(package) if render_static_pose else None

        assigned = self._assigned_adapter_for_pack(pack_id)
        has_assigned_hero = assigned is not None
        if assigned is None:
            orig_hero = str((ws.state.get("target") or {}).get("hero") or "")
            assigned = self.find_default_adapter_for_hero(orig_hero) or self._registry.default()

        # Universal cross-hero normalized scale: preview matches patch_bundle() 1:1 on all 8 heroes.
        metrics = fallback_preview_metrics(package)
        used_game_metrics = True
        metrics_warning: str | None = None

        live_portrait_rule: dict | None = None
        try:
            try:
                from portrait_3d_generator import compute_live_portrait_rule
            except ImportError:
                from core.portrait_3d_generator import compute_live_portrait_rule
            pa_meta = ws.state.get("portrait_animation")
            has_pa = isinstance(pa_meta, dict) and bool(pa_meta.get("file"))
            live_portrait_rule = compute_live_portrait_rule(
                ws.directory / "animation",
                offset_x=0.0,
                offset_y=0.0,
                scale=1.0,
                has_portrait_anim=has_pa,
                portrait_png_path=ws.visual_path("portrait_gameplay"),
            )
        except Exception as exc:
            get_logger().warning("Could not compute live portrait rule for preview (%s): %s", pack_id, exc)
            live_portrait_rule = None

        return {
            "package": package,
            "runtime": runtime,
            "page_images": page_images,
            "pose": pose,
            "metrics": metrics,
            "animations": list(package.animations),
            "default_animation": default_preview_animation(list(package.animations)),
            "target_hero_display": self.hero_display_name(assigned.hero),
            "has_assigned_hero": has_assigned_hero,
            "used_game_metrics": used_game_metrics,
            "metrics_warning": metrics_warning,
            "live_portrait_rule": live_portrait_rule,
        }

    def export_pack_zip(self, pack_id: str, destination: Path) -> Path:
        """Export a self-contained ZIP baking current Spine placement, voices, and full voice bank."""
        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        ws.build_pack()
        self._sync_workspace_manifest_placement(ws)

        index_path = ws.directory / "asset-index.json"
        asset_index = json.loads(index_path.read_text(encoding="utf-8"))
        files_map = asset_index.setdefault("files", {})
        all_relatives = set(files_map.keys()) | {"mod.json", "asset-index.json"}

        # Preserve full audio voice bank (voice-catalog.json, silence.wav, all cn_*.wav)
        audio_dir = ws.directory / "audio"
        if audio_dir.is_dir():
            for p in sorted(audio_dir.iterdir()):
                if p.is_file():
                    rel = f"audio/{p.name}"
                    files_map[rel] = {
                        "sha256": sha256_file(p),
                        "bytes": p.stat().st_size,
                    }
                    all_relatives.add(rel)

        # Refresh hashes of all indexed payload files
        for rel in list(files_map.keys()):
            fp = ws.directory / rel
            if fp.is_file():
                files_map[rel] = {
                    "sha256": sha256_file(fp),
                    "bytes": fp.stat().st_size,
                }

        index_path.write_text(
            json.dumps(asset_index, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        errors = validate_pack(ws.directory)
        if errors:
            raise ValueError("导出前皮肤包校验失败：" + "; ".join(errors))

        dest = Path(destination).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(dest.name + ".staging")
        if staged.exists():
            staged.unlink()
        try:
            with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                for rel in sorted(all_relatives):
                    src = ws.directory / rel
                    if not src.is_file():
                        continue
                    info = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = 0o100644 << 16
                    zf.writestr(info, src.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            os.replace(staged, dest)
        finally:
            if staged.exists():
                staged.unlink()
        get_logger().info("Exported skin pack %s -> %s", pack_id, dest)
        return dest

    # ---- Voice Library & Slot Assignments --------------------------------

    @staticmethod
    def _extract_slot_assignments(audio_manifest: dict | None) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        if not isinstance(audio_manifest, dict):
            return mapping
        for route in audio_manifest.get("routes") or []:
            slot = str(route.get("logical_slot") or "").strip()
            if not slot:
                continue
            files: list[str] = []
            for variant in route.get("variants") or []:
                rel = str(
                    variant.get("source_file") or variant.get("file") or ""
                ).replace("\\", "/").lstrip("./")
                if rel and rel not in files:
                    files.append(rel)
            if files:
                mapping[slot] = files
        return mapping

    def get_skin_voices(self, pack_id: str) -> dict:
        """Return all voice files in the pack plus current & default game voice slot bindings."""
        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        audio = ws.audio_manifest()
        voices: list[VoiceItem] = discover_pack_voices(ws.directory, audio)
        available_set = {v.file for v in voices}

        current_map = self._extract_slot_assignments(audio)
        raw_default = ws.state.get("default_audio_routes")
        if isinstance(raw_default, dict):
            default_map = {
                str(k): [str(f) for f in (v or []) if str(f) in available_set]
                for k, v in raw_default.items()
            }
        else:
            default_map = {k: list(v) for k, v in current_map.items()}

        # Build ordered slot list from catalog template + any extra slots in manifest
        slot_metas: list[VoiceSlotMeta] = list(VOICE_SLOT_ORDER)
        known_ids = {m.logical_slot for m in slot_metas}
        for slot_id in sorted(set(current_map.keys()) | set(default_map.keys())):
            if slot_id not in known_ids:
                slot_metas.append(VoiceSlotMeta(slot_id, slot_id, slot_id, "其他"))

        slots = [
            {
                "logical_slot": meta.logical_slot,
                "display_name": meta.display_name,
                "description": meta.description,
                "group": meta.group,
                "assigned_files": [
                    f for f in current_map.get(meta.logical_slot, []) if f in available_set
                ],
                "default_files": [
                    f for f in default_map.get(meta.logical_slot, []) if f in available_set
                ],
            }
            for meta in slot_metas
        ]

        return {
            "pack_id": pack_id,
            "voices": voices,
            "slots": slots,
        }

    def save_skin_voices(
        self,
        pack_id: str,
        slot_assignments: dict[str, list[str]],
    ) -> dict:
        """Persist custom per-slot voice assignments non-destructively into the pack workspace."""
        ws = self._load_workspaces().get(pack_id)
        if ws is None:
            raise ValueError(f"皮肤包不存在：{pack_id}")

        existing_audio = ws.audio_manifest()
        if "default_audio_routes" not in ws.state:
            ws.state["default_audio_routes"] = self._extract_slot_assignments(existing_audio)

        template = _audio_template(ws.state["target"])
        template_by_slot = {
            str(r.get("logical_slot") or ""): r
            for r in (template.get("routes") or [])
            if r.get("logical_slot")
        }
        # Preserve any non-standard slot route metadata from existing manifest
        existing_by_slot = {
            str(r.get("logical_slot") or ""): r
            for r in ((existing_audio or {}).get("routes") or [])
            if r.get("logical_slot")
        }

        new_routes: list[dict] = []
        ordered_slot_ids = [
            str(r["logical_slot"]) for r in (template.get("routes") or []) if r.get("logical_slot")
        ]
        for extra_slot in slot_assignments.keys():
            if extra_slot not in template_by_slot and extra_slot in existing_by_slot:
                ordered_slot_ids.append(extra_slot)

        for slot_id in ordered_slot_ids:
            chosen = slot_assignments.get(slot_id) or []
            if not chosen:
                continue
            route_proto = template_by_slot.get(slot_id) or existing_by_slot.get(slot_id)
            if route_proto is None:
                continue

            variants: list[dict] = []
            seen_rel: set[str] = set()
            for raw_rel in chosen:
                rel = str(raw_rel or "").replace("\\", "/").lstrip("./")
                if not rel or rel.casefold() in seen_rel:
                    continue
                src_path = (ws.directory / rel).resolve()
                try:
                    src_path.relative_to(ws.directory)
                except ValueError as err:
                    raise ValueError(f"语音文件路径越界：{rel}") from err
                if not src_path.is_file():
                    raise FileNotFoundError(f"找不到语音文件：{rel}")
                seen_rel.add(rel.casefold())

                runtime_wav = ensure_runtime_compatible_wav(src_path, ws.directory)
                runtime_rel = runtime_wav.relative_to(ws.directory).as_posix()
                variant: dict = {
                    "file": runtime_rel,
                    "sha256": sha256_file(runtime_wav),
                    "weight": 1,
                    "sample_name": src_path.stem,
                }
                if runtime_rel != rel:
                    variant["source_file"] = rel
                variants.append(variant)

            if variants:
                new_routes.append(
                    {
                        "logical_slot": slot_id,
                        "category": route_proto["category"],
                        "event_guid": route_proto["event_guid"],
                        "event_path": route_proto["event_path"],
                        "selectors": list(route_proto.get("selectors") or []),
                        "variants": variants,
                    }
                )

        new_manifest: dict = {
            "schema_version": 1,
            "enabled": True,
            "target": dict(template["target"]),
            "fallback": "original",
            "audio_format": dict(template["audio_format"]),
            "playback": dict(
                (existing_audio or {}).get("playback")
                or template.get("playback")
                or {"gain": 0.8, "single_dialogue_channel": True}
            ),
            "routes": new_routes,
        }
        # Preserve optional embedded voice_library / catalog metadata from original manifest
        if isinstance(existing_audio, dict):
            for extra_key in ("voice_library", "library", "catalog", "source_package"):
                if extra_key in existing_audio:
                    new_manifest[extra_key] = existing_audio[extra_key]

        manifest_path = ws.directory / "audio-manifest.json"
        manifest_path.write_text(
            json.dumps(new_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        ws.state["audio_manifest"] = "audio-manifest.json"
        ws.state["lite_settings_dirty"] = True
        ws.save()
        ws.build_pack()
        return self.get_skin_voices(pack_id)

    # ---- Deploy & Restore ------------------------------------------------

    def _adapter_id_from_pack_record(self, entry: dict) -> str:
        tgt = entry.get("target") or {}
        hero = str(tgt.get("hero") or "").strip()
        skin = str(tgt.get("skin") or "").strip()
        if hero and skin:
            rec = self._registry.find(hero, skin)
            if rec is not None:
                return rec.adapter_id
        pack_dir = Path(str(entry.get("path") or ""))
        mpath = pack_dir / "mod.json"
        if mpath.is_file():
            try:
                manifest = json.loads(mpath.read_text(encoding="utf-8-sig"))
                aid = str((manifest.get("adapter") or {}).get("id") or "").strip()
                if aid:
                    return aid
            except (OSError, json.JSONDecodeError):
                pass
        return ""

    def _bundles_for_slot(
        self,
        adapter_id: str,
        adapter: AdapterRecord | None,
        ws: StudioWorkspace | None,
        installed_pack_dir: Path | None,
        prev_spine: dict | None,
        game: GameInstall,
    ) -> set[str]:
        """Return casefolded resolved paths of all Unity bundles touched by this slot."""
        import spine_manager_core as smc

        bundles: set[str] = set()
        if prev_spine:
            for item in prev_spine.get("deployed_bundles") or []:
                t = str(item.get("target") or "").strip()
                if t:
                    bundles.add(str(Path(t).resolve()).casefold())

        ws_has_spine = False
        if ws is not None:
            anim = ws.state.get("animation") or {}
            ws_has_spine = (
                anim.get("mode") == "spine"
                and bool(anim.get("files"))
                and smc.target_for_adapter_id(adapter_id) is not None
            )

        spine_target = smc.target_for_adapter_id(adapter_id) if (ws_has_spine or prev_spine) else None
        suppressed_slots: set[str] = set()
        if prev_spine:
            suppressed_slots.update(
                str(s) for s in (prev_spine.get("suppress_visual_slots") or ()) if s
            )
        if spine_target is not None:
            for contract in smc._bundle_contracts(spine_target):
                try:
                    bpath = smc._bundle_path(game, contract)
                    bundles.add(str(bpath.resolve()).casefold())
                except Exception:
                    pass
            suppressed_slots.update(
                str(s) for s in (getattr(spine_target, "suppress_visual_slots", ()) or ()) if s
            )
        if installed_pack_dir is not None and (installed_pack_dir / "mod.json").is_file():
            try:
                im = json.loads((installed_pack_dir / "mod.json").read_text(encoding="utf-8-sig"))
                suppressed_slots.update(
                    str(s) for s in ((im.get("animation") or {}).get("suppress_visual_slots") or ()) if s
                )
            except (OSError, json.JSONDecodeError):
                pass

        if installed_pack_dir is not None and (installed_pack_dir / "mod.json").is_file():
            try:
                for spec in native_patch_specs(installed_pack_dir):
                    if str(spec.get("slot") or "") in suppressed_slots:
                        continue
                    tpath = native_patch_target(game, spec["deployment"])
                    bundles.add(str(tpath.resolve()).casefold())
            except Exception:
                pass

        if adapter is not None and (ws is not None or installed_pack_dir is None):
            ws_visuals = (ws.state.get("visual_slots") or {}) if ws is not None else None
            for vr in (adapter.payload.get("visual_replacements") or []):
                slot = str(vr.get("slot") or "")
                if not slot or slot in suppressed_slots:
                    continue
                # If ws is None and installed_pack_dir is None (removed slot whose
                # installed dir is missing), conservatively include every bundle
                # declared by the adapter so shared bundles are never left dirty.
                if ws_visuals is not None and slot not in ws_visuals:
                    continue
                dep_candidates = []
                dep = vr.get("deployment")
                if isinstance(dep, dict) and dep.get("target"):
                    dep_candidates.append(dep)
                for extra_dep in (vr.get("additional_deployments") or ()):
                    if isinstance(extra_dep, dict) and extra_dep.get("target"):
                        dep_candidates.append(extra_dep)
                for d_item in dep_candidates:
                    try:
                        tpath = native_patch_target(game, d_item)
                        bundles.add(str(tpath.resolve()).casefold())
                    except Exception:
                        pass
        return bundles

    def _compute_deploy_plan(
        self,
        slot_assignments: list[tuple[str, str]],
        *,
        game: GameInstall | None = None,
        workspaces: dict[str, StudioWorkspace] | None = None,
    ) -> tuple[DeployPlan, dict | None]:
        """Compute incremental deploy plan and optional incremental_state for install_many.

        Only unchanged, already-deployed slots whose installed files, backups, and
        shared Unity bundles are clean will be skipped. Any slot sharing a Unity
        bundle with a changed/added/removed slot is automatically promoted so
        shared bundles are always patched consistently from their pristine backup.
        """
        import spine_manager_core as smc

        if workspaces is None:
            workspaces = self._load_workspaces()
        if game is None:
            game = self.resolve_game()

        desired: list[tuple[str, str, StudioWorkspace | None, AdapterRecord | None]] = []
        seen: set[str] = set()
        for aid_raw, pid_raw in slot_assignments:
            aid = str(aid_raw or "").strip()
            pid = str(pid_raw or "").strip()
            if not aid or not pid or aid.casefold() in seen:
                continue
            seen.add(aid.casefold())
            desired.append((aid, pid, workspaces.get(pid), self._registry.find_by_id(aid)))

        all_pairs = tuple((aid, pid) for aid, pid, _, _ in desired)
        if not desired:
            return DeployPlan(total_slots=0, incremental=False), None

        def _full(reason: str) -> tuple[DeployPlan, None]:
            return (
                DeployPlan(
                    total_slots=len(desired),
                    incremental=False,
                    to_install=all_pairs,
                    to_skip=(),
                    full_reinstall_reason=reason,
                ),
                None,
            )

        previous_record = existing_install_record()
        if not previous_record:
            return _full("首次安装")
        if game is None or not game.complete:
            return _full("游戏目录未就绪")
        if previous_record.get("schema_version") != 4:
            return _full("旧版安装记录需重建")
        rec_dir = str((previous_record.get("game") or {}).get("game_dir") or "").strip()
        if not rec_dir or str(Path(rec_dir).resolve()).casefold() != str(game.game_dir.resolve()).casefold():
            return _full("游戏目录已变更")
        prev_fp = previous_record.get("game_fingerprint") or {}
        cur_fp = fingerprint(game)
        if (
            prev_fp.get("build_id") != cur_fp.get("build_id")
            or (prev_fp.get("files") or {}) != (cur_fp.get("files") or {})
        ):
            return _full("检测到游戏版本已更新")
        if not bepinex_status(game.game_dir).get("ready"):
            return _full("需初始化 BepInEx")

        prev_catalog = previous_record.get("native_catalog_patch")
        if prev_catalog:
            c_tgt = Path(str(prev_catalog.get("target") or ""))
            c_bak = Path(str(prev_catalog.get("backup") or ""))
            if not c_tgt.is_file() or not c_bak.is_file():
                return _full("Addressables catalog 备份缺失")
            # Fast detection if Steam Verify Integrity reset catalog.bin back to original
            c_patched = str(prev_catalog.get("patched_sha256") or "").strip().lower()
            if c_patched and sha256_file(c_tgt).lower() != c_patched:
                return _full("检测到游戏 catalog.bin 已被外部重置（可能经过 Steam 校验）")

        prev_packs_by_aid: dict[str, dict] = {}
        for entry in previous_record.get("packs") or []:
            aid = self._adapter_id_from_pack_record(entry)
            if aid:
                prev_packs_by_aid[aid.casefold()] = entry
            else:
                return _full("存在无法识别槽位的旧安装记录")

        prev_spines_by_aid: dict[str, dict] = {}
        for sp in previous_record.get("spine_replacements") or []:
            aid = str(sp.get("adapter_id") or "").strip()
            if aid:
                prev_spines_by_aid[aid.casefold()] = sp

        prev_np_by_target: dict[str, dict] = {}
        for np_item in previous_record.get("native_patches") or []:
            t = str(np_item.get("target") or "").strip()
            if t:
                # Ensure legacy manifests carry required catalog fields
                if not all(
                    np_item.get(k)
                    for k in ("original_crc32", "patched_crc32", "original_sha256", "patched_sha256")
                ):
                    return _full("旧版安装记录缺少校验元数据，需重新安装")
                prev_np_by_target[str(Path(t).resolve()).casefold()] = np_item

        # Step 1: classify each desired slot as candidate-reusable vs dirty
        reusable_aids: set[str] = set()
        dirty_aids: set[str] = set()
        desired_by_aid: dict[str, tuple[str, str, StudioWorkspace | None, AdapterRecord | None]] = {}
        slot_bundles: dict[str, set[str]] = {}

        for aid, pid, ws, adapter in desired:
            aid_cf = aid.casefold()
            desired_by_aid[aid_cf] = (aid, pid, ws, adapter)
            prev_pack = prev_packs_by_aid.get(aid_cf)
            prev_spine = prev_spines_by_aid.get(aid_cf)
            prev_pack_dir = Path(str(prev_pack.get("path") or "")) if prev_pack else None

            slot_bundles[aid_cf] = self._bundles_for_slot(
                aid, adapter, ws, prev_pack_dir, prev_spine, game
            )

            if ws is None or adapter is None or prev_pack is None:
                dirty_aids.add(aid_cf)
                continue
            if ws.state.get("lite_settings_dirty", False):
                dirty_aids.add(aid_cf)
                continue
            src_pack = prev_pack.get("source_pack") or {}
            prev_src_id = str(src_pack.get("id") or prev_pack.get("id") or "").strip()
            if prev_src_id.casefold() != pid.casefold():
                dirty_aids.add(aid_cf)
                continue
            prev_zip_sha = str(src_pack.get("source_zip_sha256") or "").strip().lower()
            ws_zip_sha = str(ws.state.get("source_zip_sha256") or "").strip().lower()
            if prev_zip_sha and ws_zip_sha and prev_zip_sha != ws_zip_sha:
                dirty_aids.add(aid_cf)
                continue
            prev_slot_sha = str(src_pack.get("slot_input_sha256") or "").strip().lower()
            if prev_slot_sha:
                cur_slot_sha = compute_slot_input_sha256(ws, adapter).lower()
                if prev_slot_sha != cur_slot_sha:
                    dirty_aids.add(aid_cf)
                    continue
            if prev_pack_dir is None or not prev_pack_dir.is_dir() or not (prev_pack_dir / "mod.json").is_file():
                dirty_aids.add(aid_cf)
                continue

            anim = ws.state.get("animation") or {}
            ws_wants_spine = (
                anim.get("mode") == "spine"
                and bool(anim.get("files"))
                and smc.target_for_adapter_id(aid) is not None
            )
            if ws_wants_spine and prev_spine is None:
                dirty_aids.add(aid_cf)
                continue
            if not ws_wants_spine and prev_spine is not None:
                dirty_aids.add(aid_cf)
                continue

            # Ensure every deployed Spine bundle & previously patched bundle for this slot is intact
            required_bundles: set[str] = set()
            if prev_spine:
                for item in prev_spine.get("deployed_bundles") or []:
                    t = str(item.get("target") or "").strip()
                    if t:
                        required_bundles.add(str(Path(t).resolve()).casefold())
            for bkey in slot_bundles[aid_cf]:
                if bkey in prev_np_by_target:
                    required_bundles.add(bkey)

            bundles_ok = True
            for bkey in required_bundles:
                np_item = prev_np_by_target.get(bkey)
                if np_item is None:
                    bundles_ok = False
                    break
                t_file = Path(str(np_item.get("target") or ""))
                b_file = Path(str(np_item.get("backup") or ""))
                if not t_file.is_file() or not b_file.is_file():
                    bundles_ok = False
                    break
                rec_patched_sz = np_item.get("patched_size")
                rec_orig_sz = np_item.get("original_size")
                try:
                    if rec_patched_sz is not None and t_file.stat().st_size != int(rec_patched_sz):
                        bundles_ok = False
                        break
                    if rec_orig_sz is not None and b_file.stat().st_size != int(rec_orig_sz):
                        bundles_ok = False
                        break
                except (OSError, TypeError, ValueError):
                    bundles_ok = False
                    break
            if not bundles_ok:
                dirty_aids.add(aid_cf)
                continue

            reusable_aids.add(aid_cf)

        # Step 2: collect dirty bundles from removed slots, dirty slots, and unclaimed previous patches
        removed_aids = [aid_cf for aid_cf in prev_packs_by_aid if aid_cf not in desired_by_aid]
        dirty_bundles: set[str] = set()
        for r_aid in removed_aids:
            rp = prev_packs_by_aid[r_aid]
            rp_dir = Path(str(rp.get("path") or ""))
            dirty_bundles |= self._bundles_for_slot(
                r_aid,
                self._registry.find_by_id(r_aid),
                None,
                rp_dir if rp_dir.is_dir() else None,
                prev_spines_by_aid.get(r_aid),
                game,
            )
        for d_aid in dirty_aids:
            dirty_bundles |= slot_bundles.get(d_aid, set())

        # Fixed-point closure: any reusable slot sharing a bundle with dirty_bundles must also rebuild
        co_resident_aids: list[str] = []
        changed = True
        while changed:
            changed = False
            for aid_cf in list(reusable_aids):
                if slot_bundles.get(aid_cf, set()) & dirty_bundles:
                    reusable_aids.remove(aid_cf)
                    dirty_aids.add(aid_cf)
                    co_resident_aids.append(desired_by_aid[aid_cf][0])
                    dirty_bundles |= slot_bundles.get(aid_cf, set())
                    changed = True

        # Any previous native patch not owned by any reusable slot must be restored/reconciled
        reusable_bundles: set[str] = set()
        for aid_cf in reusable_aids:
            reusable_bundles |= slot_bundles.get(aid_cf, set())
        for bkey in prev_np_by_target:
            if bkey not in reusable_bundles:
                dirty_bundles.add(bkey)

        if not reusable_aids:
            return _full("所有绑定槽位均需重新安装")

        to_install_pairs = tuple(
            (aid, pid) for aid, pid, _, _ in desired if aid.casefold() in dirty_aids
        )
        to_skip_pairs = tuple(
            (aid, pid) for aid, pid, _, _ in desired if aid.casefold() in reusable_aids
        )
        kept_pack_records = [
            prev_packs_by_aid[aid.casefold()] for aid, _ in to_skip_pairs
        ]
        kept_spine_replacements: list[dict] = []
        for aid, _ in to_skip_pairs:
            aid_cf = aid.casefold()
            if aid_cf not in prev_spines_by_aid:
                continue
            sp_copy = json.loads(json.dumps(prev_spines_by_aid[aid_cf]))
            _, _, ws_cur, _ = desired_by_aid[aid_cf]
            if ws_cur is not None:
                anim_cur = ws_cur.state.get("animation") or {}
                plc_cur = anim_cur.get("placement") or {}
                pvp_cur = str(plc_cur.get("pvp_animation") or "").strip()
                if pvp_cur and pvp_cur != "idle":
                    sp_copy["pvp_animation"] = pvp_cur
                else:
                    sp_copy.pop("pvp_animation", None)
                scenes_cur = normalize_scene_placements(anim_cur.get("scene_placements"))
                if scenes_cur:
                    sp_copy["scene_placements"] = scenes_cur
                else:
                    sp_copy.pop("scene_placements", None)
            kept_spine_replacements.append(sp_copy)
        kept_native_patches = [
            np_item
            for bkey, np_item in prev_np_by_target.items()
            if bkey not in dirty_bundles
        ]
        dirty_native_patches = [
            np_item
            for bkey, np_item in prev_np_by_target.items()
            if bkey in dirty_bundles
        ]
        removed_pack_paths = [
            str(entry.get("path") or "")
            for aid_cf, entry in prev_packs_by_aid.items()
            if aid_cf not in reusable_aids and entry.get("path")
        ]
        removed_display_aids = tuple(
            self._adapter_id_from_pack_record(prev_packs_by_aid[aid_cf]) or aid_cf
            for aid_cf in removed_aids
        )

        outdated_plugins = self.outdated_deployed_plugins(
            game=game,
            previous_record=previous_record,
        )
        plan = DeployPlan(
            total_slots=len(desired),
            incremental=True,
            to_install=to_install_pairs,
            to_skip=to_skip_pairs,
            removed_adapter_ids=removed_display_aids,
            co_resident_adapter_ids=tuple(co_resident_aids),
            outdated_plugins=outdated_plugins,
        )
        incremental_state = {
            "kept_pack_records": kept_pack_records,
            "kept_spine_replacements": kept_spine_replacements,
            "kept_native_patches": kept_native_patches,
            "dirty_native_patches": dirty_native_patches,
            "removed_pack_paths": removed_pack_paths,
            "previous_catalog_patch": prev_catalog,
        }
        return plan, incremental_state

    def outdated_deployed_plugins(
        self,
        *,
        game: GameInstall | None = None,
        previous_record: dict | None = None,
    ) -> tuple[str, ...]:
        """Return filenames of deployed core BepInEx plugins that differ from bundled DLLs.

        Used to catch manual / netdisk EXE upgrades where the user launched a newer
        manager binary without running One-Click Install yet, leaving an older
        BazaarSkinManager.Runtime.dll or BazaarSpineTrigger.dll in the game directory.
        """
        record = previous_record if previous_record is not None else existing_install_record()
        if not record:
            return ()
        if not (record.get("packs") or record.get("spine_replacements")):
            return ()
        resolved_game = game if game is not None else self.resolve_game()
        if resolved_game is None or not resolved_game.complete:
            return ()
        rec_dir = str((record.get("game") or {}).get("game_dir") or "").strip()
        if not rec_dir:
            return ()
        try:
            if (
                str(Path(rec_dir).resolve()).casefold()
                != str(resolved_game.game_dir.resolve()).casefold()
            ):
                return ()
        except OSError:
            return ()

        plugin_dir = (
            resolved_game.game_dir
            / "BepInEx"
            / "plugins"
            / "BazaarSkinManagerRuntime"
        )

        def _is_outdated(src: Path, dst: Path) -> bool:
            if not src.is_file():
                return False
            if not dst.is_file():
                return True
            try:
                return sha256_file(src).lower() != sha256_file(dst).lower()
            except OSError:
                return True

        outdated: list[str] = []
        if _is_outdated(DEFAULT_RUNTIME, plugin_dir / DEFAULT_RUNTIME.name):
            outdated.append(DEFAULT_RUNTIME.name)

        spine_dst = plugin_dir / DEFAULT_SPINE_TRIGGER_DLL.name
        if (bool(record.get("spine_trigger_plugin")) or spine_dst.is_file()) and _is_outdated(
            DEFAULT_SPINE_TRIGGER_DLL, spine_dst
        ):
            outdated.append(DEFAULT_SPINE_TRIGGER_DLL.name)

        return tuple(outdated)

    def plan_deploy_slots(
        self, slot_assignments: list[tuple[str, str]]
    ) -> DeployPlan:
        """Preview which slots will be installed/reinstalled vs skipped as already installed."""
        plan, _ = self._compute_deploy_plan(slot_assignments)
        return plan

    def _format_pack_record_label(self, entry: dict) -> str:
        src = entry.get("source_pack") or {}
        tgt = entry.get("target") or {}
        hero = str(tgt.get("hero") or "")
        skin = str(tgt.get("skin") or "")
        rec = self._registry.find(hero, skin) if hero and skin else None
        slot_disp = (
            self.slot_display_name(rec.adapter_id)
            if rec is not None
            else (self.hero_display_name(hero) if hero else "")
        )
        pname = str(src.get("name") or entry.get("id") or "")
        return f"{slot_disp} ← {pname}" if slot_disp else pname

    def deploy_slots(
        self, slot_assignments: list[tuple[str, str]]
    ) -> DeployResult:
        """Deploy explicit (adapter_id, pack_id) slot bindings.

        Supports both multiple native skins on the same hero AND the same skin pack
        bound to multiple heroes or multiple skins simultaneously. When an existing
        healthy deployment is present, already-installed clean slots are skipped and
        only slots needing install/reinstall (plus co-resident shared-bundle slots)
        are deployed.
        """
        if is_game_running():
            raise RuntimeError("检测到《The Bazaar》正在运行，请先完全关闭游戏后再安装。")

        game = self.resolve_game()
        if game is None or not game.complete:
            raise RuntimeError("未定位到有效的《The Bazaar》游戏目录，请先选择游戏文件夹。")

        workspaces = self._load_workspaces()
        assignments_by_aid: dict[str, tuple[StudioWorkspace, dict]] = {}
        all_assignments: list[tuple[StudioWorkspace, dict]] = []
        seen_adapters: set[str] = set()

        for adapter_id, pack_id in slot_assignments:
            aid = str(adapter_id or "").strip()
            pid = str(pack_id or "").strip()
            if not aid or not pid:
                continue
            ws = workspaces.get(pid)
            if ws is None:
                raise RuntimeError(f"找不到皮肤包：{pid}")
            adapter = self._registry.find_by_id(aid)
            if adapter is None:
                raise RuntimeError(f"不支持的目标角色适配器：{aid}")
            if aid.casefold() in seen_adapters:
                raise RuntimeError(
                    f"同一皮肤槽位「{self.slot_display_name(aid)}」仅允许同时安装 1 套皮肤。"
                )
            seen_adapters.add(aid.casefold())
            target_payload = dict(adapter.payload.get("target") or {})
            pair = (ws, target_payload)
            assignments_by_aid[aid.casefold()] = pair
            all_assignments.append(pair)

        if not all_assignments:
            raise RuntimeError("请先为至少一个角色皮肤槽位绑定皮肤。")

        portrait_transforms: dict[str, dict] = {}
        for aid_cf, (ws_item, _tgt_payload) in assignments_by_aid.items():
            p_tr = (ws_item.state.get("lite_transforms") or {}).get("portrait_gameplay") or {}
            ws_orig_pg = ws_item.visual_path("portrait_gameplay")
            entry: dict[str, object] = {
                "offset_x": float(p_tr.get("offset_x", 0.0)),
                "offset_y": float(p_tr.get("offset_y", 0.0)),
                "scale": float(p_tr.get("scale", 1.0)),
            }
            if ws_orig_pg is not None and ws_orig_pg.is_file():
                entry["orig_portrait_path"] = str(ws_orig_pg.resolve())
            portrait_transforms[aid_cf] = entry

        plan, incremental_state = self._compute_deploy_plan(
            slot_assignments, game=game, workspaces=workspaces
        )
        used_incremental = False
        if plan.incremental and incremental_state is not None:
            dirty_assignments = [
                assignments_by_aid[aid.casefold()]
                for aid, _pid in plan.to_install
                if aid.casefold() in assignments_by_aid
            ]
            try:
                result = StudioWorkspace.deploy_assignments(
                    dirty_assignments,
                    game_dir=game.game_dir,
                    pvp_player_only=self.pvp_player_only,
                    scene_auto_normalize=self.scene_auto_normalize,
                    live_portrait_enabled=self.live_portrait_enabled,
                    portrait_transforms=portrait_transforms,
                    incremental_state=incremental_state,
                )
                used_incremental = True
            except IncrementalFallbackError as exc:
                get_logger().warning(
                    "Incremental deploy precondition failed (%s); falling back to full install.",
                    exc,
                )
                result = StudioWorkspace.deploy_assignments(
                    all_assignments,
                    game_dir=game.game_dir,
                    pvp_player_only=self.pvp_player_only,
                    scene_auto_normalize=self.scene_auto_normalize,
                    live_portrait_enabled=self.live_portrait_enabled,
                    portrait_transforms=portrait_transforms,
                )
        else:
            result = StudioWorkspace.deploy_assignments(
                all_assignments,
                game_dir=game.game_dir,
                pvp_player_only=self.pvp_player_only,
                scene_auto_normalize=self.scene_auto_normalize,
                live_portrait_enabled=self.live_portrait_enabled,
                portrait_transforms=portrait_transforms,
            )

        # Clear pending-reinstall dirty markers only for workspaces whose slots
        # actually succeeded without native/Spine deployment failure warnings.
        raw_warnings = [str(w or "") for w in (result.get("deployment_warnings") or [])]
        failed_hints_lower = [
            w.lower()
            for w in raw_warnings
            if any(
                k in w
                for k in (
                    "kept their current visuals",
                    "kept their originals",
                    "Prepared native slots were skipped",
                    "Previous native transaction was kept",
                )
            )
        ]
        cleaned_ws: set[int] = set()
        for ws, target_payload in all_assignments:
            if id(ws) in cleaned_ws:
                continue
            cleaned_ws.add(id(ws))
            if not ws.state.get("lite_settings_dirty"):
                continue
            hero_tok = str(target_payload.get("hero") or "").strip().lower()
            skin_tok = str(target_payload.get("skin_name_contains") or "").strip().lower()
            had_failure = any(
                "prepared native slots were skipped" in w
                or "previous native transaction was kept" in w
                or (hero_tok and f"({hero_tok})" in w)
                or (skin_tok and skin_tok in w)
                for w in failed_hints_lower
            )
            if not had_failure:
                ws.state["lite_settings_dirty"] = False
                ws.save()
        bep = result.get("bepinex") or {}
        deployed_names = [
            self._format_pack_record_label(p) for p in (result.get("packs") or [])
        ]
        if used_incremental:
            skipped_aids = {aid.casefold() for aid, _ in plan.to_skip}
            updated_names: list[str] = []
            skipped_names: list[str] = []
            for p, lbl in zip(result.get("packs") or [], deployed_names):
                aid_cf = self._adapter_id_from_pack_record(p).casefold()
                if aid_cf in skipped_aids:
                    skipped_names.append(lbl)
                else:
                    updated_names.append(lbl)
            removed_count = len(plan.removed_adapter_ids)
        else:
            updated_names = list(deployed_names)
            skipped_names = []
            removed_count = 0

        translated_warnings = [
            translate_runtime_warning(w)
            for w in (result.get("deployment_warnings") or [])
            if str(w or "").strip()
        ]
        get_logger().info(
            "Installed %d skin pack(s) [incremental=%s updated=%d skipped=%d removed=%d]: %s (warnings=%d)",
            len(deployed_names),
            used_incremental,
            len(updated_names),
            len(skipped_names),
            removed_count,
            ", ".join(updated_names if used_incremental else deployed_names),
            len(translated_warnings),
        )
        return DeployResult(
            deployed_packs=deployed_names,
            warnings=translated_warnings,
            bepinex_installed_now=bool(bep.get("installed_by_manager")),
            bepinex_version=bep.get("version"),
            updated_packs=updated_names,
            skipped_packs=skipped_names,
            removed_count=removed_count,
            incremental=used_incremental,
            updated_plugins=list(plan.outdated_plugins),
        )

    def deploy_packs(self, pack_ids: list[str]) -> DeployResult:
        requested = [str(pid).strip() for pid in pack_ids if str(pid).strip()]
        if not requested:
            raise RuntimeError("请先勾选要安装的皮肤。")
        requested_set = set(requested)
        enabled_map = self._settings.get("enabled_packs") or {}
        slot_pairs: list[tuple[str, str]] = [
            (str(aid), str(pid))
            for aid, pid in enabled_map.items()
            if aid and pid in requested_set
        ]
        if not slot_pairs:
            workspaces = self._load_workspaces()
            first = requested[0]
            ws = workspaces.get(first)
            pack_name = str((ws.state.get("pack") or {}).get("name") or first) if ws else first
            raise RuntimeError(f"皮肤「{pack_name}」尚未选择替换角色，请先在列表中指定角色。")
        return self.deploy_slots(slot_pairs)

    def deploy_enabled(self) -> DeployResult:
        slot_pairs = self.enabled_slot_assignments()
        if not slot_pairs:
            raise RuntimeError("当前没有为任何角色分配皮肤，请先导入皮肤并选择要替换的角色。")
        return self.deploy_slots(slot_pairs)

    def undeploy_all(self) -> list[str]:
        if is_game_running():
            raise RuntimeError("检测到《The Bazaar》正在运行，请先完全关闭游戏后再还原。")
        diagnostics = installation_diagnostics(deep_verify=False)
        self.last_undeploy_warnings: list[str] = []
        removed = uninstall() if diagnostics.get("installed") else []
        warn_file = manager_root() / "last-uninstall-warnings.json"
        if warn_file.is_file():
            try:
                raw = json.loads(warn_file.read_text(encoding="utf-8-sig"))
                if isinstance(raw, list):
                    self.last_undeploy_warnings = [str(x) for x in raw if str(x).strip()]
                elif isinstance(raw, dict):
                    items = raw.get("warnings") or []
                    self.last_undeploy_warnings = [str(x) for x in items if str(x).strip()]
            except (OSError, json.JSONDecodeError):
                pass
        # Unequip all left-side hero slots back to the right-side skin library
        self.unassign_all_packs()
        return removed

    def data_directory(self) -> Path:
        root = data_root()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def get_local_pack_hashes(self) -> dict[str, str]:
        """Return {pack_id.casefold(): source_zip_sha256} for all locally imported packs."""
        out: dict[str, str] = {}
        for pid, ws in self._load_workspaces().items():
            out[pid.casefold()] = str(ws.state.get("source_zip_sha256") or "").strip().lower()
        return out

    def download_and_import_store_skin(
        self,
        item,
        *,
        use_mirror: bool | None = None,
        progress_cb=None,
        cancel_event: threading.Event | None = None,
        preserve_user_settings: bool = True,
    ) -> PackInfo:
        """Download a verified skin ZIP from the online skin catalog and import into local library."""
        from skin_store import download_skin_zip

        mirror = self.store_use_mirror if use_mirror is None else bool(use_mirror)
        with tempfile.TemporaryDirectory(prefix="bazaar-store-dl-") as td:
            dl_path = Path(td) / (item.asset_name or f"{item.slug}.zip")
            download_skin_zip(
                item,
                dl_path,
                use_mirror=mirror,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
            info, _ = self.import_zip(
                dl_path,
                auto_assign=False,
                preserve_user_settings=bool(preserve_user_settings),
            )
            return info

    def export_diagnostics_zip(self, dest_path: Path) -> Path:
        """Bundle manager + BepInEx logs/configs and environment summary into a ZIP."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        try:
            from updater import APP_VERSION as _app_version
        except Exception:
            _app_version = "unknown"

        status = self.get_game_status()
        packs = self.list_packs()
        game = self.resolve_game()

        file_candidates: list[tuple[str, Path]] = [
            ("app/app.log", app_log_path()),
            ("app/settings.json", settings_path()),
            ("app/install-manifest.json", manager_root() / "install-manifest.json"),
        ]

        plugin_files_info: dict[str, dict] = {}
        if game is not None and game.game_dir.is_dir():
            bep_dir = game.game_dir / "BepInEx"
            file_candidates.extend([
                ("bepinex/LogOutput.log", bep_dir / "LogOutput.log"),
                ("bepinex/BepInEx.cfg", bep_dir / "config" / "BepInEx.cfg"),
                (
                    "bepinex/bazaar-spine-triggers.cfg",
                    bep_dir / "config" / SPINE_TRIGGER_CONFIG_FILENAME,
                ),
                (
                    "bepinex/bazaar-skin-manager.the-bazaar.runtime.cfg",
                    bep_dir / "config" / "bazaar-skin-manager.the-bazaar.runtime.cfg",
                ),
            ])
            for label, candidates in (
                (
                    "BazaarSkinManager.Runtime.dll",
                    (bep_dir / "plugins" / "BazaarSkinManagerRuntime" / "BazaarSkinManager.Runtime.dll",),
                ),
                (
                    "BazaarSpineTrigger.dll",
                    (
                        bep_dir / "plugins" / "BazaarSkinManagerRuntime" / "BazaarSpineTrigger.dll",
                        bep_dir / "plugins" / "BazaarSpineTrigger" / "BazaarSpineTrigger.dll",
                    ),
                ),
                (
                    "winhttp.dll",
                    (game.game_dir / "winhttp.dll",),
                ),
                (
                    "doorstop_config.ini",
                    (game.game_dir / "doorstop_config.ini",),
                ),
            ):
                found_path = next((p for p in candidates if p.is_file()), None)
                if found_path is not None:
                    st = found_path.stat()
                    plugin_files_info[label] = {
                        "exists": True,
                        "path": str(found_path),
                        "size": st.st_size,
                        "sha256": sha256_file(found_path),
                        "mtime_utc": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                    }
                else:
                    plugin_files_info[label] = {"exists": False}

        # Unity Player.log captures unhandled Awake() exceptions that BepInEx may not mirror
        local_low = Path(os.environ.get("USERPROFILE") or Path.home()) / "AppData" / "LocalLow"
        for company_dir in ("Tempo Storm", "Tempo"):
            plog = local_low / company_dir / "The Bazaar" / "Player.log"
            if plog.is_file():
                file_candidates.append(("unity/Player.log", plog))
                break

        included_files: list[str] = []
        summary = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "app_version": _app_version,
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "pvp_player_only": self.pvp_player_only,
            "scene_auto_normalize": self.scene_auto_normalize,
            "live_portrait_enabled": self.live_portrait_enabled,
            "game": {
                "found": status.found,
                "game_dir": str(status.game_dir) if status.game_dir else "",
                "build_id": status.build_id,
                "bepinex_ready": status.bepinex_ready,
                "bepinex_version": status.bepinex_version,
                "deployed": status.deployed,
                "deployed_count": len(status.deployed_pack_ids),
                "external_manager_conflict": status.external_manager_conflict,
                "game_update_detected": status.game_update_detected,
            },
            "plugins": plugin_files_info,
            "packs": [
                {
                    "pack_id": p.pack_id,
                    "name": p.name,
                    "has_spine": p.has_spine,
                    "assigned_hero": p.assigned_hero_display,
                    "deployed": p.deployed,
                    "settings_dirty": p.settings_dirty,
                    "voice_file_count": p.voice_file_count,
                }
                for p in packs
            ],
            "included_files": included_files,
        }

        tmp_zip = dest.with_name(f".{dest.name}.tmp")
        try:
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for arcname, src in file_candidates:
                    if src.is_file():
                        try:
                            zf.write(src, arcname=arcname)
                            included_files.append(arcname)
                        except OSError:
                            pass
                zf.writestr(
                    "diagnostics-summary.json",
                    json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                )
            os.replace(tmp_zip, dest)
        finally:
            if tmp_zip.exists():
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass
        get_logger().info("Exported diagnostics bundle to %s (%d files)", dest, len(included_files) + 1)
        return dest
