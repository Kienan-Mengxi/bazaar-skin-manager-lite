#!/usr/bin/env python3
"""Native hero skin discovery, official zh-CN localization, thumbnail caching, and owned-skin sync."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from paths import data_root, manager_root

LOGGER = logging.getLogger("bazaar_skin_lite.native_skins")
_HERO_SCAN_LOCKS_GUARD = threading.Lock()
_HERO_SCAN_LOCKS: dict[str, threading.Lock] = {}


def _hero_scan_lock(hero_code: str) -> threading.Lock:
    key = hero_code.casefold()
    with _HERO_SCAN_LOCKS_GUARD:
        lk = _HERO_SCAN_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _HERO_SCAN_LOCKS[key] = lk
        return lk


def _open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    uri_base = path.resolve().as_uri()
    try:
        return sqlite3.connect(uri_base + "?mode=ro", uri=True, timeout=2.0)
    except sqlite3.OperationalError:
        return sqlite3.connect(uri_base + "?mode=ro&immutable=1", uri=True, timeout=2.0)
_GAMEDATA_CACHE_KEY: tuple[str, int, str, int] | None = None
_GAMEDATA_CACHE_VALUE: dict[str, dict] = {}

DYNAMIC_ADAPTER_RE = re.compile(
    r"^([a-z0-9_-]+)-skin_([a-z]{3})_(\d{2})([a-z])$",
    re.IGNORECASE,
)
SKIN_KEY_RE = re.compile(
    r"^Skin_([A-Z]{3})_(\d{1,2})/([A-Z])$",
    re.IGNORECASE,
)
INTERNAL_SKIN_RE = re.compile(
    r"^(?:Skin_)?([A-Z]{3})[_\s]+(\d{1,2})([a-z]?)$",
    re.IGNORECASE,
)
_NATIVE_SKIN_CACHE_SCHEMA_VERSION = 2

HERO_META_BY_CODE: dict[str, tuple[str, str]] = {
    "VAN": ("Vanessa", "vanessa"),
    "PYG": ("Pygmalien", "pygmalien"),
    "DOO": ("Dooley", "dooley"),
    "MAK": ("Mak", "mak"),
    "STE": ("Stelle", "stelle"),
    "JUL": ("Jules", "jules"),
    "KAR": ("Karnok", "karnok"),
    "DRA": ("Hero8", "the-dragons"),
}

HERO_CODE_BY_NAME: dict[str, str] = {
    name.casefold(): code for code, (name, _slug) in HERO_META_BY_CODE.items()
}
HERO_CODE_BY_NAME.update(
    {
        "dragons": "DRA",
        "the dragons": "DRA",
        "the-dragons": "DRA",
    }
)
HERO_CODE_BY_SLUG: dict[str, str] = {
    slug.casefold(): code for code, (_name, slug) in HERO_META_BY_CODE.items()
}


@dataclass(frozen=True)
class NativeSkinEntry:
    adapter_id: str
    base_adapter_id: str
    hero: str
    hero_code: str
    internal_name: str
    skin_key: str
    skin_name_contains: str
    bundle_name: str
    display_name_zh: str
    display_name_en: str
    collectible_id: str = ""
    rarity: str = "Default"
    is_default: bool = False
    owned: bool | None = None
    equipped: bool = False
    thumbnail_path: Path | None = None

    @property
    def label(self) -> str:
        if self.is_default:
            return "默认皮肤"
        return self.display_name_zh or self.display_name_en or self.internal_name


def owned_skins_snapshot_path() -> Path:
    return manager_root() / "owned-hero-skins.json"


def native_skins_cache_dir() -> Path:
    path = data_root() / "cache" / "native-skins"
    path.mkdir(parents=True, exist_ok=True)
    return path


def native_skin_thumb_path(internal_name: str) -> Path:
    thumbs = native_skins_cache_dir() / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", internal_name)
    return thumbs / f"{safe}.png"


def parse_dynamic_adapter_id(adapter_id: str) -> tuple[str, str, str, str] | None:
    """Parse '<hero_slug>-skin_<code3>_<nn><var>' -> (hero_slug, CODE3, nn, var_lower)."""
    m = DYNAMIC_ADAPTER_RE.match(str(adapter_id or "").strip())
    if not m:
        return None
    slug = m.group(1).lower()
    code = m.group(2).upper()
    num = m.group(3)
    var = m.group(4).lower()
    if code not in HERO_META_BY_CODE:
        return None
    return slug, code, num, var


def parse_skin_key(skin: str) -> tuple[str, str, str] | None:
    """Parse 'Skin_VAN_02/A' -> ('VAN', '02', 'a')."""
    m = SKIN_KEY_RE.match(str(skin or "").strip())
    if not m:
        return None
    return m.group(1).upper(), f"{int(m.group(2)):02d}", m.group(3).lower()


def parse_internal_name(internal_name: str) -> tuple[str, str, str] | None:
    """Parse 'Skin_VAN_02a' / 'Skin_DOO_4a' / 'Skin_PYG_19' / 'DOO 06a' -> ('VAN', '02', 'a')."""
    m = INTERNAL_SKIN_RE.match(str(internal_name or "").strip())
    if not m:
        return None
    code = m.group(1).upper()
    if code not in HERO_META_BY_CODE:
        return None
    num = f"{int(m.group(2)):02d}"
    var = (m.group(3) or "a").lower()
    return code, num, var


def canonical_internal_name(raw: str) -> str | None:
    parsed = parse_internal_name(raw)
    if parsed is None:
        return None
    code, num, var = parsed
    return f"Skin_{code}_{num}{var}"


def skin_prefix_aliases(prefix: str) -> list[str]:
    """Return exact prefix plus canonical/non-standard naming aliases in priority order.

    Examples:
      Skin_DOO_04a -> ['Skin_DOO_04a', 'Skin_DOO_4a', 'Skin_DOO_04', 'Skin_DOO_4']
      Skin_PYG_18a -> ['Skin_PYG_18a', 'Skin_PYG_18']
      Skin_PYG_19  -> ['Skin_PYG_19', 'Skin_PYG_19a']
    """
    raw = str(prefix or "").strip()
    if not raw:
        return []
    aliases: list[str] = [raw]
    parsed = parse_internal_name(raw)
    if parsed is None:
        return aliases
    code, num, var = parsed
    unpadded = str(int(num))
    candidates = [
        f"Skin_{code}_{num}{var}",
        f"Skin_{code}_{unpadded}{var}",
    ]
    if var == "a":
        candidates.append(f"Skin_{code}_{num}")
        candidates.append(f"Skin_{code}_{unpadded}")
    seen = {raw.casefold()}
    for cand in candidates:
        cf = cand.casefold()
        if cf not in seen:
            seen.add(cf)
            aliases.append(cand)
    return aliases


def is_default_adapter_id(adapter_id: str) -> bool:
    return str(adapter_id or "").strip().casefold().endswith("-default")


def base_hero_adapter_id(adapter_id: str) -> str:
    raw = str(adapter_id or "").strip()
    if raw.casefold().endswith("-default"):
        return raw
    parsed = parse_dynamic_adapter_id(raw)
    if parsed is not None:
        slug, code, _num, _var = parsed
        expected_slug = HERO_META_BY_CODE[code][1]
        return f"{expected_slug}-default"
    return raw


def adapter_id_for_internal_name(hero: str, internal_name: str) -> str | None:
    parsed = parse_internal_name(internal_name)
    if parsed is None:
        return None
    code, num, var = parsed
    meta = HERO_META_BY_CODE.get(code)
    if meta is None:
        return None
    slug = meta[1]
    if num == "01" and var == "a":
        return f"{slug}-default"
    return f"{slug}-skin_{code.lower()}_{num}{var}"


def _game_cache_dir() -> Path | None:
    user_profile = os.environ.get("USERPROFILE") or str(Path.home())
    local_low = Path(user_profile) / "AppData" / "LocalLow"
    for company in ("Tempo Storm", "Tempo"):
        cand = local_low / company / "The Bazaar" / "prod" / "cache"
        if cand.is_dir():
            return cand
    return None


def _load_gamedata_hero_skins(
    cache_dir: Path | None = None,
) -> dict[str, dict]:
    """Read official hero_skin metadata + zh-CN localized names from game cache."""
    global _GAMEDATA_CACHE_KEY, _GAMEDATA_CACHE_VALUE
    base = cache_dir if cache_dir is not None else _game_cache_dir()
    if base is None:
        return {}
    db_path = base / "GameData.db"
    if not db_path.is_file():
        return {}
    zh_path = base / "translations" / "zh-CN.bytes"
    try:
        db_mtime = db_path.stat().st_mtime_ns
        zh_mtime = zh_path.stat().st_mtime_ns if zh_path.is_file() else 0
    except OSError:
        db_mtime = 0
        zh_mtime = 0
    cache_key = (str(db_path.resolve()), db_mtime, str(zh_path.resolve()), zh_mtime)
    if _GAMEDATA_CACHE_KEY == cache_key:
        return _GAMEDATA_CACHE_VALUE

    zh_map: dict[str, str] = {}
    if zh_path.is_file():
        try:
            con_zh = _open_sqlite_readonly(zh_path)
            try:
                zh_map = dict(con_zh.execute("SELECT hash, text FROM translation").fetchall())
            finally:
                con_zh.close()
        except Exception as exc:
            LOGGER.warning("Failed reading zh-CN.bytes translations: %s", exc)
            zh_map = {}

    result: dict[str, dict] = {}
    try:
        con = _open_sqlite_readonly(db_path)
        try:
            row = con.execute(
                "SELECT Data FROM collectibles WHERE Id='hero_skin'"
            ).fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            return {}
        raw = row[0]
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        entries = json.loads(raw)
        for item in entries:
            iname = str(item.get("InternalName") or "").strip()
            if not iname:
                continue
            en_raw = str(item.get("Name") or "").strip()
            zh_raw = ""
            if en_raw and zh_map:
                digest = hashlib.md5(en_raw.encode("utf-8")).hexdigest()
                zh_raw = str(zh_map.get(digest) or "").strip()
            en_name = re.sub(r"\s*<br\s*/?>\s*", " ", en_raw, flags=re.IGNORECASE).strip()
            zh_name = re.sub(r"\s*<br\s*/?>\s*", "", zh_raw, flags=re.IGNORECASE).strip()
            entry = {
                "internal_name": iname,
                "id": str(item.get("Id") or "").strip(),
                "name_en": en_name,
                "name_zh": zh_name,
                "rarity": str(item.get("Rarity") or "").strip(),
                "hero": str(item.get("HeroId") or "").strip(),
            }
            result[iname.casefold()] = entry
            canon = canonical_internal_name(iname)
            if canon and canon.casefold() not in result:
                result[canon.casefold()] = entry
    except Exception as exc:
        LOGGER.warning("Failed reading GameData.db hero_skin table: %s", exc)
        return {}
    _GAMEDATA_CACHE_KEY = cache_key
    _GAMEDATA_CACHE_VALUE = result
    return result


def load_owned_skins_snapshot(
    snapshot_path: Path | None = None,
) -> tuple[bool, set[str], set[str], set[str], set[str]]:
    """Return (synced, owned_item_ids_cf, owned_internal_names_cf, equipped_ids_cf, equipped_names_cf)."""
    path = snapshot_path if snapshot_path is not None else owned_skins_snapshot_path()
    if not path.is_file():
        return False, set(), set(), set(), set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return False, set(), set(), set(), set()

    owned_ids: set[str] = {
        str(x).strip().casefold()
        for x in (payload.get("owned_item_ids") or [])
        if str(x).strip()
    }
    owned_names: set[str] = set()
    equipped_ids: set[str] = set()
    equipped_names: set[str] = set()
    for row in payload.get("hero_skins") or []:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("collection_item_id") or "").strip().casefold()
        iname = str(row.get("internal_name") or "").strip().casefold()
        if cid:
            owned_ids.add(cid)
        if iname:
            owned_names.add(iname)
            canon = canonical_internal_name(iname)
            if canon:
                owned_names.add(canon.casefold())
        if row.get("equipped"):
            if cid:
                equipped_ids.add(cid)
            if iname:
                equipped_names.add(iname)
                canon = canonical_internal_name(iname)
                if canon:
                    equipped_names.add(canon.casefold())
    synced = bool(owned_ids or owned_names)
    return synced, owned_ids, owned_names, equipped_ids, equipped_names


def _scan_hero_bundles(
    hero_code: str,
    game_dir: Path | None,
    *,
    extract_thumbs: bool = False,
) -> list[dict]:
    """Scan installed skin_<code_lower>_<nn>_assets_all.bundle for standard Spine skins.

    Results are cached per hero by (bundle_name, size, mtime_ns) for instant reopening.
    """
    if game_dir is None:
        return []
    with _hero_scan_lock(hero_code):
        return _scan_hero_bundles_locked(
            hero_code, game_dir, extract_thumbs=extract_thumbs
        )


def _scan_hero_bundles_locked(
    hero_code: str,
    game_dir: Path,
    *,
    extract_thumbs: bool = False,
) -> list[dict]:
    bundle_dir = (
        Path(game_dir)
        / "TheBazaar_Data"
        / "StreamingAssets"
        / "aa"
        / "StandaloneWindows64"
    )
    if not bundle_dir.is_dir():
        return []

    code_lower = hero_code.lower()
    pattern = re.compile(rf"^skin_{re.escape(code_lower)}_(\d{{2}})_assets_all\.bundle$", re.IGNORECASE)
    bundles = sorted(
        (p for p in bundle_dir.iterdir() if p.is_file() and pattern.match(p.name)),
        key=lambda p: p.name.casefold(),
    )
    if not bundles:
        return []

    fingerprint = [
        [p.name, p.stat().st_size, p.stat().st_mtime_ns]
        for p in bundles
    ]
    cache_file = native_skins_cache_dir() / f"hero_{hero_code.upper()}.json"
    cached_items: list[dict] | None = None
    if cache_file.is_file():
        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                payload.get("schema_version") == _NATIVE_SKIN_CACHE_SCHEMA_VERSION
                and payload.get("fingerprint") == fingerprint
                and isinstance(payload.get("skins"), list)
            ):
                cached_items = payload["skins"]
        except Exception:
            cached_items = None

    need_thumb_extract = extract_thumbs and cached_items is not None and any(
        not native_skin_thumb_path(str(item.get("internal_name") or "")).is_file()
        for item in cached_items
        if item.get("internal_name")
    )
    if cached_items is not None and not need_thumb_extract:
        return cached_items

    try:
        import UnityPy

        UnityPy.config.FALLBACK_UNITY_VERSION = "6000.3.27f2"
    except Exception:
        return cached_items or []

    scanned: list[dict] = []
    for bp in bundles:
        try:
            env = UnityPy.load(bp.read_bytes())
        except Exception:
            continue

        text_names: set[str] = set()
        tex_objs: dict[str, object] = {}
        skindata_names: dict[str, str] = {}
        for obj in env.objects:
            tname = obj.type.name
            if tname == "TextAsset":
                try:
                    d = obj.read()
                    n = str(getattr(d, "m_Name", "") or "")
                    if n:
                        text_names.add(n)
                except Exception:
                    pass
            elif tname == "Texture2D":
                try:
                    d = obj.read()
                    n = str(getattr(d, "m_Name", "") or "")
                    if n:
                        tex_objs[n] = d
                except Exception:
                    pass
            elif tname == "MonoBehaviour":
                try:
                    tree = obj.read_typetree()
                    mn = str(tree.get("m_Name", "") or "")
                    if mn.endswith("_SkinData"):
                        iname = str(tree.get("<InternalName>k__BackingField") or "").strip()
                        disp = str(tree.get("<Name>k__BackingField") or "").strip()
                        if iname:
                            skindata_names[iname] = disp
                except Exception:
                    pass

        # Collect every standard Spine skin inside this bundle (normalizing quirks like Skin_DOO_4a, Skin_PYG_18, Skin_PYG_19)
        prefixes_by_canon: dict[str, str] = {}
        for tn in text_names:
            if tn.endswith(".skel") or tn.endswith(".json"):
                pfx = tn[:-5]
                parsed = parse_internal_name(pfx)
                if parsed is None or parsed[0] != hero_code.upper():
                    continue
                if (pfx + ".atlas") in text_names and pfx in tex_objs:
                    canon_name = f"Skin_{parsed[0]}_{parsed[1]}{parsed[2]}"
                    # Prefer exact canonical prefix if both exist
                    if canon_name not in prefixes_by_canon or pfx == canon_name:
                        prefixes_by_canon[canon_name] = pfx

        skindata_by_canon: dict[str, str] = {}
        for raw_iname, disp in skindata_names.items():
            skindata_by_canon[raw_iname.casefold()] = disp
            c_iname = canonical_internal_name(raw_iname)
            if c_iname and c_iname.casefold() not in skindata_by_canon:
                skindata_by_canon[c_iname.casefold()] = disp

        for canon_name in sorted(prefixes_by_canon):
            raw_pfx = prefixes_by_canon[canon_name]
            scanned.append(
                {
                    "internal_name": canon_name,
                    "spine_prefix": raw_pfx,
                    "bundle_name": bp.name,
                    "bundle_display_en": (
                        skindata_by_canon.get(canon_name.casefold())
                        or skindata_by_canon.get(raw_pfx.casefold())
                        or ""
                    ),
                }
            )
            if extract_thumbs:
                thumb_out = native_skin_thumb_path(canon_name)
                if not thumb_out.is_file():
                    tex_cand = None
                    for base_name in (canon_name, raw_pfx):
                        tex_cand = (
                            tex_objs.get(base_name + "_PreviewCollection_TUI")
                            or tex_objs.get(base_name + "_Portrait")
                            or tex_objs.get(base_name + "_StoreImage")
                        )
                        if tex_cand is not None:
                            break
                    if tex_cand is not None:
                        try:
                            from PIL import Image

                            im = tex_cand.image.convert("RGBA")
                            im.thumbnail((112, 112), Image.Resampling.LANCZOS)
                            im.save(thumb_out, format="PNG", optimize=True)
                        except Exception:
                            pass

    try:
        payload_text = json.dumps(
            {
                "schema_version": _NATIVE_SKIN_CACHE_SCHEMA_VERSION,
                "fingerprint": fingerprint,
                "skins": scanned,
            },
            ensure_ascii=False,
            indent=2,
        )
        tmp_cache = cache_file.with_name(f".{cache_file.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp_cache.write_text(payload_text, encoding="utf-8")
        os.replace(tmp_cache, cache_file)
    except Exception:
        pass
    return scanned


def discover_hero_native_skins(
    hero: str,
    game_dir: Path | None,
    *,
    extract_thumbs: bool = False,
    game_cache_dir: Path | None = None,
    owned_snapshot_path: Path | None = None,
) -> tuple[list[NativeSkinEntry], bool]:
    """Return (sorted NativeSkinEntry list, owned_synced) for a single hero."""
    hero_code = HERO_CODE_BY_NAME.get(str(hero or "").strip().casefold())
    if not hero_code:
        return [], False
    hero_canonical, hero_slug = HERO_META_BY_CODE[hero_code]
    base_adapter = f"{hero_slug}-default"

    gamedata = _load_gamedata_hero_skins(game_cache_dir)
    synced, owned_ids, owned_names, equipped_ids, equipped_names = load_owned_skins_snapshot(
        owned_snapshot_path
    )
    scanned = _scan_hero_bundles(hero_code, game_dir, extract_thumbs=extract_thumbs)

    # Fallback when game directory isn't available yet: expose at least default + GameData entries
    if not scanned:
        default_iname = f"Skin_{hero_code}_01a"
        scanned = [
            {
                "internal_name": default_iname,
                "bundle_name": f"skin_{hero_code.lower()}_01_assets_all.bundle",
                "bundle_display_en": "",
            }
        ]
        for meta in gamedata.values():
            if str(meta.get("hero") or "").casefold() != hero_canonical.casefold():
                continue
            iname = str(meta.get("internal_name") or "")
            parsed = parse_internal_name(iname)
            if parsed is None or parsed[0] != hero_code or iname.casefold() == default_iname.casefold():
                continue
            scanned.append(
                {
                    "internal_name": iname,
                    "bundle_name": f"skin_{hero_code.lower()}_{parsed[1]}_assets_all.bundle",
                    "bundle_display_en": str(meta.get("name_en") or ""),
                }
            )

    entries: list[NativeSkinEntry] = []
    seen: set[str] = set()
    for item in scanned:
        iname = str(item.get("internal_name") or "").strip()
        if not iname or iname.casefold() in seen:
            continue
        parsed = parse_internal_name(iname)
        if parsed is None or parsed[0] != hero_code:
            continue
        seen.add(iname.casefold())
        code, num, var = parsed
        is_def = (num == "01" and var == "a")
        aid = base_adapter if is_def else f"{hero_slug}-skin_{code.lower()}_{num}{var}"
        skin_key = f"Skin_{code}_{num}/{var.upper()}"
        token = f"{code}_{num}{var}"
        gd = gamedata.get(iname.casefold()) or {}
        en_name = str(gd.get("name_en") or item.get("bundle_display_en") or "").strip()
        zh_name = str(gd.get("name_zh") or "").strip()
        cid = str(gd.get("id") or "").strip()
        rarity = "Default" if is_def else (str(gd.get("rarity") or "").strip() or "Common")

        if is_def:
            owned_flag: bool | None = True
        elif synced:
            owned_flag = bool(
                (cid and cid.casefold() in owned_ids)
                or (iname.casefold() in owned_names)
            )
        else:
            owned_flag = None

        is_equipped = bool(
            (cid and cid.casefold() in equipped_ids)
            or (iname.casefold() in equipped_names)
        )

        thumb = native_skin_thumb_path(iname)
        entries.append(
            NativeSkinEntry(
                adapter_id=aid,
                base_adapter_id=base_adapter,
                hero=hero_canonical,
                hero_code=code,
                internal_name=iname,
                skin_key=skin_key,
                skin_name_contains=token,
                bundle_name=str(item.get("bundle_name") or f"skin_{code.lower()}_{num}_assets_all.bundle"),
                display_name_zh="默认皮肤" if is_def else zh_name,
                display_name_en="Default Skin" if is_def else en_name,
                collectible_id=cid,
                rarity=rarity,
                is_default=is_def,
                owned=owned_flag,
                equipped=is_equipped,
                thumbnail_path=thumb if thumb.is_file() else None,
            )
        )

    def _sort_key(e: NativeSkinEntry):
        parsed = parse_internal_name(e.internal_name) or (e.hero_code, "99", "z")
        return (
            0 if e.is_default else 1,
            0 if e.equipped else 1,
            0 if e.owned is True else 1,
            int(parsed[1]),
            parsed[2],
        )

    entries.sort(key=_sort_key)
    return entries, synced


def skin_label_for_adapter_id(
    adapter_id: str,
    *,
    game_dir: Path | None = None,
    game_cache_dir: Path | None = None,
) -> str:
    """Return friendly short Chinese/English skin name for any default or dynamic adapter_id."""
    if is_default_adapter_id(adapter_id):
        return "默认皮肤"
    parsed = parse_dynamic_adapter_id(adapter_id)
    if parsed is None:
        return adapter_id
    _slug, code, num, var = parsed
    iname = f"Skin_{code}_{num}{var}"
    gd = _load_gamedata_hero_skins(game_cache_dir).get(iname.casefold()) or {}
    return str(gd.get("name_zh") or gd.get("name_en") or iname)
