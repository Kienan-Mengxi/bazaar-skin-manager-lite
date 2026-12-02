#!/usr/bin/env python3
"""Shared dark-slate theme palette, PIL font cache, and window icon helpers."""

from __future__ import annotations

import os
from pathlib import Path

from PIL import ImageFont

from core.paths import app_icon_path

APP_TITLE = "大巴扎Mod皮肤管理器"

# Clean dark slate palette
BG_ROOT = "#0E1117"
BG_CARD = "#161B24"
BG_CARD_HOVER = "#1C2330"
BG_DROP = "#131822"
BG_DROP_ACTIVE = "#1A2538"
BORDER_SUBTLE = "#262E3D"
BORDER_ACCENT = "#3B82F6"

TEXT_PRIMARY = "#F3F4F6"
TEXT_SECONDARY = "#9CA3AF"
TEXT_MUTED = "#6B7280"

ACCENT_BLUE = "#3B82F6"
ACCENT_BLUE_HOVER = "#2563EB"
DANGER_BG = "#2A181C"
DANGER_HOVER = "#3D1F26"
DANGER_BORDER = "#7F1D1D"
DANGER_TEXT = "#FCA5A5"

TAG_HERO_BG = "#1E293B"
TAG_HERO_TEXT = "#93C5FD"
TAG_SPINE_BG = "#281D3D"
TAG_SPINE_TEXT = "#C4B5FD"
TAG_AUDIO_BG = "#332514"
TAG_AUDIO_TEXT = "#FCD34D"
TAG_STATIC_BG = "#1B2430"
TAG_STATIC_TEXT = "#CBD5E1"
TAG_DEPLOYED_BG = "#102E24"
TAG_DEPLOYED_TEXT = "#6EE7B7"
TAG_WARN_BG = "#332112"
TAG_WARN_TEXT = "#FDBA74"

FONT_FAMILY = "Microsoft YaHei UI"
UNASSIGNED_LABEL = "选择角色"

_PIL_FONT_CACHE: dict[int, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def pil_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    cached = _PIL_FONT_CACHE.get(size)
    if cached is not None:
        return cached
    for candidate in ("msyh.ttc", "msyh.ttf", "simhei.ttf", "seguisb.ttf", "arial.ttf"):
        try:
            font = ImageFont.truetype(candidate, size)
            _PIL_FONT_CACHE[size] = font
            return font
        except Exception:
            continue
    font = ImageFont.load_default()
    _PIL_FONT_CACHE[size] = font
    return font


def apply_window_icon(window) -> None:
    """Apply bundled app.ico to a CTk / CTkToplevel window (including after CTk's 200ms override)."""
    if os.name != "nt":
        return
    ico = app_icon_path()
    if not ico.is_file():
        return

    def _set() -> None:
        try:
            if window.winfo_exists():
                window.iconbitmap(str(ico))
        except Exception:
            pass

    _set()
    try:
        window.after(260, _set)
    except Exception:
        pass


def truncate_display_text(text: str, max_chars: int = 34) -> str:
    """Truncate very long skin names with ellipsis so cards stay clean at 860px width."""
    s = str(text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max_chars - 1].rstrip() + "…"
