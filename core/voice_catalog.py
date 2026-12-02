#!/usr/bin/env python3
"""Voice slot metadata, skin pack voice library discovery, and PCM16 WAV helpers."""

from __future__ import annotations

import json
import re
import struct
import wave
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VoiceSlotMeta:
    logical_slot: str
    display_name: str
    description: str
    group: str


# Ordered intuitively for players: Menu -> PvP -> PvE/Run -> In-match interactions
VOICE_SLOT_ORDER: tuple[VoiceSlotMeta, ...] = (
    VoiceSlotMeta(
        "Menu.CharacterSelect",
        "选择角色（菜单）",
        "在大厅角色选择界面选中该英雄时播放",
        "菜单",
    ),
    VoiceSlotMeta(
        "Menu.EquipMusic",
        "装备外观（菜单）",
        "在菜单切换该角色外观或音乐时播放",
        "菜单",
    ),
    VoiceSlotMeta(
        "PvP_Intro.Left",
        "PvP 开战亮相（己方）",
        "PvP 对战开始展示己方英雄时播放",
        "PvP 对战",
    ),
    VoiceSlotMeta(
        "PvP_Intro.Right",
        "PvP 开战亮相（对手侧）",
        "PvP 对战开始展示右侧英雄时播放",
        "PvP 对战",
    ),
    VoiceSlotMeta(
        "PvP_VictoryDefeat.Victory",
        "PvP 战斗胜利",
        "赢得一场 PvP 玩家对战时播放",
        "PvP 对战",
    ),
    VoiceSlotMeta(
        "PvP_VictoryDefeat.Defeat",
        "PvP 战斗失败",
        "输掉一场 PvP 玩家对战时播放",
        "PvP 对战",
    ),
    VoiceSlotMeta(
        "PvE_VictoryDefeat.Victory",
        "PvE 战斗胜利",
        "击败野怪或事件敌人时播放",
        "战斗与结算",
    ),
    VoiceSlotMeta(
        "PvE_VictoryDefeat.Defeat",
        "PvE 战斗失败",
        "败给野怪或事件敌人时播放",
        "战斗与结算",
    ),
    VoiceSlotMeta(
        "Run_VictoryDefeat.Perfect",
        "整局完美胜利",
        "满声望完美达成 10 胜通关时播放",
        "战斗与结算",
    ),
    VoiceSlotMeta(
        "Run_VictoryDefeat.Victory",
        "整局胜利",
        "达成 10 胜完成本局游戏时播放",
        "战斗与结算",
    ),
    VoiceSlotMeta(
        "Run_VictoryDefeat.Defeat",
        "整局失败",
        "声望耗尽结束本局游戏时播放",
        "战斗与结算",
    ),
    VoiceSlotMeta(
        "MultiClick.default",
        "连续点击角色",
        "局内多次点击英雄头像时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "Idle.default",
        "局内待机闲置",
        "局内长时间未操作时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "Hit_React.default",
        "受击反应",
        "战斗中英雄受到伤害时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "Last_Life.default",
        "残血保命",
        "声望见底触发最后一线生机时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "Level_Up.default",
        "英雄升级",
        "角色等级提升时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "Upgrade.default",
        "物品/技能升级",
        "合成或升级物品与技能时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "No_Buy_Gold.default",
        "金币不足",
        "尝试购买物品但金币不足时播放",
        "局内互动",
    ),
    VoiceSlotMeta(
        "No_Buy_Space.default",
        "背包空间不足",
        "尝试购买物品但栏位不足时播放",
        "局内互动",
    ),
)

VOICE_SLOT_META_BY_ID: dict[str, VoiceSlotMeta] = {
    item.logical_slot: item for item in VOICE_SLOT_ORDER
}

VOICE_LIBRARY_DIRS = ("audio", "voices", "voice_library", "audio_library", "sound")
VOICE_CATALOG_FILES = ("voice-library.json", "audio-library.json", "voices.json")


@dataclass(frozen=True)
class VoiceItem:
    file: str  # workspace-relative POSIX path, e.g. "audio/Hit_React.default-01.wav"
    title: str
    subtitle: str
    duration_sec: float | None
    filename: str
    abs_path: Path


def slot_display_name(logical_slot: str) -> str:
    meta = VOICE_SLOT_META_BY_ID.get(logical_slot)
    return meta.display_name if meta else logical_slot


def slot_description(logical_slot: str) -> str:
    meta = VOICE_SLOT_META_BY_ID.get(logical_slot)
    return meta.description if meta else logical_slot


def _wav_duration_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if rate > 0:
                return round(frames / float(rate), 2)
    except Exception:
        return None
    return None


def _friendly_title_from_stem(stem: str) -> str:
    """Turn 'Menu.CharacterSelect-01' into '选择角色（菜单） #01' while keeping custom names intact."""
    m = re.match(r"^([A-Za-z0-9_.]+?)-(\d+)$", stem)
    if m:
        base, num = m.group(1), m.group(2)
        if base in VOICE_SLOT_META_BY_ID:
            return f"{VOICE_SLOT_META_BY_ID[base].display_name} #{num}"
    if stem in VOICE_SLOT_META_BY_ID:
        return VOICE_SLOT_META_BY_ID[stem].display_name
    return stem


def _load_optional_catalog_metadata(
    workspace_dir: Path,
    audio_manifest: dict | None,
) -> dict[str, tuple[str, str]]:
    """Read optional friendly titles & subtitles keyed by normalized relative path or filename."""
    meta_map: dict[str, tuple[str, str]] = {}

    def _ingest_entries(raw) -> None:
        if isinstance(raw, dict):
            for k, v in raw.items():
                rel = str(k).replace("\\", "/").lstrip("./")
                if isinstance(v, str):
                    meta_map[rel.casefold()] = (v.strip(), "")
                elif isinstance(v, dict):
                    title = str(v.get("title") or v.get("label") or v.get("name") or "").strip()
                    sub = str(v.get("text") or v.get("subtitle") or v.get("transcript") or "").strip()
                    if title or sub:
                        meta_map[rel.casefold()] = (title, sub)
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                rel = str(item.get("file") or item.get("path") or "").replace("\\", "/").lstrip("./")
                if not rel:
                    continue
                title = str(
                    item.get("title")
                    or item.get("label")
                    or item.get("name")
                    or item.get("sample_name")
                    or ""
                ).strip()
                sub = str(
                    item.get("text")
                    or item.get("subtitle")
                    or item.get("transcript")
                    or ""
                ).strip()
                if title or sub:
                    meta_map[rel.casefold()] = (title, sub)

    for fname in VOICE_CATALOG_FILES:
        for candidate in (workspace_dir / fname, workspace_dir / "audio" / fname, workspace_dir / "voices" / fname):
            if candidate.is_file():
                try:
                    payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
                except Exception:
                    continue
                if isinstance(payload, dict):
                    for key in ("voices", "library", "voice_library", "files", "items"):
                        if key in payload:
                            _ingest_entries(payload[key])
                    if not any(k in payload for k in ("voices", "library", "voice_library", "files", "items")):
                        _ingest_entries(payload)
                elif isinstance(payload, list):
                    _ingest_entries(payload)

    if isinstance(audio_manifest, dict):
        for key in ("voice_library", "library", "catalog"):
            if key in audio_manifest:
                _ingest_entries(audio_manifest[key])
        for route in audio_manifest.get("routes") or []:
            for variant in route.get("variants") or []:
                rel = str(variant.get("file") or "").replace("\\", "/").lstrip("./")
                if not rel or rel.casefold() in meta_map:
                    continue
                title = str(
                    variant.get("title")
                    or variant.get("label")
                    or variant.get("sample_name")
                    or ""
                ).strip()
                sub = str(
                    variant.get("text")
                    or variant.get("subtitle")
                    or variant.get("transcript")
                    or ""
                ).strip()
                if title and title != Path(rel).stem:
                    meta_map[rel.casefold()] = (title, sub)
                elif sub:
                    meta_map[rel.casefold()] = ("", sub)

    return meta_map


def discover_pack_voices(
    workspace_dir: Path,
    audio_manifest: dict | None = None,
) -> list[VoiceItem]:
    """Return every selectable .wav voice file carried by a skin pack workspace."""
    workspace_dir = workspace_dir.resolve()
    found_relatives: dict[str, Path] = {}

    # 1. Include any .wav files referenced in audio-manifest.json
    if isinstance(audio_manifest, dict):
        for route in audio_manifest.get("routes") or []:
            for variant in route.get("variants") or []:
                rel = str(variant.get("file") or "").replace("\\", "/").lstrip("./")
                if not rel:
                    continue
                p = (workspace_dir / rel).resolve()
                try:
                    p.relative_to(workspace_dir)
                except ValueError:
                    continue
                if p.is_file() and p.suffix.casefold() == ".wav":
                    found_relatives[p.relative_to(workspace_dir).as_posix()] = p

    # 2. Scan all standard voice directories inside the pack (including extra unmapped lines!)
    for dirname in VOICE_LIBRARY_DIRS:
        sub = workspace_dir / dirname
        if not sub.is_dir():
            continue
        for p in sorted(sub.rglob("*.wav")):
            if not p.is_file():
                continue
            rel = p.relative_to(workspace_dir).as_posix()
            # Skip internal normalized cache folder created on-the-fly
            if "/_normalized/" in f"/{rel}/":
                continue
            found_relatives.setdefault(rel, p)

    meta_map = _load_optional_catalog_metadata(workspace_dir, audio_manifest)
    items: list[VoiceItem] = []
    for rel in sorted(found_relatives.keys(), key=lambda s: s.casefold()):
        abs_path = found_relatives[rel]
        meta_title, meta_sub = meta_map.get(rel.casefold()) or meta_map.get(
            abs_path.name.casefold(), ("", "")
        )
        title = meta_title or _friendly_title_from_stem(abs_path.stem)
        items.append(
            VoiceItem(
                file=rel,
                title=title,
                subtitle=meta_sub,
                duration_sec=_wav_duration_seconds(abs_path),
                filename=abs_path.name,
                abs_path=abs_path,
            )
        )
    return items


def count_pack_voices(workspace_dir: Path, audio_manifest: dict | None = None) -> int:
    """Fast count of .wav voice files available in a skin pack workspace."""
    workspace_dir = workspace_dir.resolve()
    seen: set[str] = set()
    if isinstance(audio_manifest, dict):
        for route in audio_manifest.get("routes") or []:
            for variant in route.get("variants") or []:
                rel = str(variant.get("file") or "").replace("\\", "/").lstrip("./")
                if rel and (workspace_dir / rel).is_file():
                    seen.add(rel.casefold())
    for dirname in VOICE_LIBRARY_DIRS:
        sub = workspace_dir / dirname
        if not sub.is_dir():
            continue
        for p in sub.rglob("*.wav"):
            if p.is_file():
                rel = p.relative_to(workspace_dir).as_posix()
                if "/_normalized/" not in f"/{rel}/":
                    seen.add(rel.casefold())
    return len(seen)


def ensure_runtime_compatible_wav(
    source_path: Path,
    workspace_dir: Path,
    target_rate: int = 22050,
) -> Path:
    """Ensure a WAV is 22050 Hz mono 16-bit PCM (as required by BazaarSkinManager.Runtime.dll).

    Returns `source_path` untouched if already compliant; otherwise writes a normalized
    copy under `<workspace_dir>/audio/_normalized/` using pure Python stdlib.
    """
    source_path = source_path.resolve()
    with wave.open(str(source_path), "rb") as wf:
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        rate = wf.getframerate()
        nframes = wf.getnframes()
        comptype = wf.getcomptype()
        if comptype != "NONE":
            raise ValueError(f"不支持压缩格式 WAV ({comptype})：{source_path.name}")
        if nch == 1 and sw == 2 and rate == target_rate:
            return source_path
        if sw not in {1, 2}:
            raise ValueError(f"仅支持 8-bit/16-bit PCM WAV：{source_path.name}")
        raw = wf.readframes(nframes)

    # Decode samples into float list [-32768, 32767] and mix down to mono
    if sw == 2:
        total_samples = len(raw) // 2
        unpacked = struct.unpack(f"<{total_samples}h", raw)
    else:
        unpacked = tuple((b - 128) * 256 for b in raw)

    if nch == 1:
        mono = list(unpacked)
    else:
        frame_count = len(unpacked) // nch
        mono = [
            sum(unpacked[i * nch : (i + 1) * nch]) / float(nch)
            for i in range(frame_count)
        ]

    # Linear resample to target_rate if needed
    if rate != target_rate and len(mono) > 1:
        out_len = max(1, round(len(mono) * target_rate / float(rate)))
        ratio = (len(mono) - 1) / float(max(1, out_len - 1))
        resampled: list[int] = []
        last_idx = len(mono) - 1
        for i in range(out_len):
            pos = i * ratio
            idx = int(pos)
            frac = pos - idx
            if idx >= last_idx:
                val = mono[last_idx]
            else:
                val = mono[idx] + (mono[idx + 1] - mono[idx]) * frac
            iv = int(round(val))
            resampled.append(max(-32768, min(32767, iv)))
    else:
        resampled = [max(-32768, min(32767, int(round(v)))) for v in mono]

    norm_dir = workspace_dir / "audio" / "_normalized"
    norm_dir.mkdir(parents=True, exist_ok=True)
    # Stable filename keyed by relative stem
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", source_path.stem).strip("._") or "voice"
    dest = norm_dir / f"{safe_name}_22k_mono.wav"
    packed = struct.pack(f"<{len(resampled)}h", *resampled)
    with wave.open(str(dest), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(target_rate)
        out_wf.writeframes(packed)
    return dest
