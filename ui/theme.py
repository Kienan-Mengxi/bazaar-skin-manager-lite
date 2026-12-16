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


_WIN_HICON_CACHE: dict[tuple[str, int, int], int] = {}
_APP_USER_MODEL_ID_SET = False


def _ensure_app_user_model_id() -> None:
    global _APP_USER_MODEL_ID_SET
    if _APP_USER_MODEL_ID_SET or os.name != "nt":
        return
    _APP_USER_MODEL_ID_SET = True
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "KienanMengxi.BazaarSkinManagerLite"
        )
    except Exception:
        pass


def _load_win_hicon(ico_path: str, width: int, height: int) -> int:
    key = (ico_path, width, height)
    cached = _WIN_HICON_CACHE.get(key)
    if cached:
        return cached
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        # IMAGE_ICON = 1, LR_LOADFROMFILE = 0x0010
        hicon = int(user32.LoadImageW(None, ico_path, 1, width, height, 0x0010) or 0)
        if hicon:
            _WIN_HICON_CACHE[key] = hicon
        return hicon
    except Exception:
        return 0


def _apply_win32_hidpi_icons(window, ico_path: str) -> None:
    """Bind exact DPI-matched ICON_SMALL (titlebar) and 256px ICON_BIG (taskbar/Alt-Tab)."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = wintypes.LPARAM

        raw_hwnd = int(window.winfo_id())
        hwnd = int(user32.GetParent(raw_hwnd) or 0) or raw_hwnd
        if not hwnd:
            return

        dpi = 96
        try:
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user32.GetDpiForWindow(hwnd) or 96)
        except Exception:
            dpi = 96

        # Exact small icon size for current monitor DPI (16@100%, 20@125%, 24@150%, 32@200%)
        sm_w = max(16, int(round(16 * dpi / 96.0)))
        sm_h = sm_w
        try:
            user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
            user32.GetSystemMetricsForDpi.restype = ctypes.c_int
            # SM_CXSMICON = 49, SM_CYSMICON = 50
            cand_w = int(user32.GetSystemMetricsForDpi(49, dpi) or 0)
            cand_h = int(user32.GetSystemMetricsForDpi(50, dpi) or 0)
            if cand_w >= 16 and cand_h >= 16:
                sm_w, sm_h = cand_w, cand_h
        except Exception:
            pass

        h_small = _load_win_hicon(ico_path, sm_w, sm_h)
        # Use full 256x256 icon for ICON_BIG so taskbar & Alt-Tab always downsample cleanly
        h_big = _load_win_hicon(ico_path, 256, 256)

        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
    except Exception:
        pass


def apply_window_icon(window) -> None:
    """Apply bundled app.ico to a CTk / CTkToplevel window with crisp Win32 HiDPI icons."""
    if os.name != "nt":
        return
    _ensure_app_user_model_id()
    ico = app_icon_path()
    if not ico.is_file():
        return
    ico_str = str(ico)

    def _set() -> None:
        try:
            if window.winfo_exists():
                window.iconbitmap(ico_str)
                _apply_win32_hidpi_icons(window, ico_str)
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
