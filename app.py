#!/usr/bin/env python3
"""BazaarSkinLite - Smooth dark-mode drag-and-drop skin manager for The Bazaar."""

from __future__ import annotations

import math
import os
import re
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

# In PyInstaller --windowed builds on Windows, stdout/stderr are None, which
# breaks libraries (e.g. customtkinter warnings) that call sys.stderr.write().
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Self-update relaunches from older PyInstaller onefile EXEs can inherit a stale
# PYFMODEX_DLL_PATH pointing to the previous process's deleted _MEI* folder.
_inherited_fmod = os.environ.get("PYFMODEX_DLL_PATH")
if _inherited_fmod and (getattr(sys, "frozen", False) or not os.path.isfile(_inherited_fmod)):
    os.environ.pop("PYFMODEX_DLL_PATH", None)

# Ensure core modules are importable in both dev and PyInstaller frozen builds
_BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
_CORE_DIR = _BASE_DIR / "core"
if str(_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_CORE_DIR))
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

import customtkinter as ctk
from PIL import Image, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from core.app_logging import get_logger, translate_runtime_warning
from core.lite_service import (
    DeployResult,
    GameStatus,
    HeroOption,
    LiteSkinService,
    PackInfo,
)
from core.paths import app_icon_path, app_log_path
from core.single_instance import (
    SingleInstanceGuard,
    release_active_instance,
    set_active_guard,
)
from core.updater import (
    APP_VERSION,
    GITHUB_RELEASES_PAGE,
    ReleaseUpdateInfo,
    check_latest_release,
    cleanup_redundant_installers,
)
from ui.animations import (
    FRAME_MS,
    ColorTransitionManager,
    HoverFrameAnimator,
    LoadingRingOverlay,
    SmoothScrollController,
    ease_out_cubic,
)
from ui.card_render import (
    DRAG_GHOST_H,
    DRAG_GHOST_W,
    HERO_SLOT_THUMB_SIZE,
    SKIN_TILE_H,
    SKIN_TILE_RADIUS,
    SKIN_TILE_W,
    TILE_CANVAS_PAD,
    compose_framed_skin_tile,
    render_drag_ghost_pil,
    render_import_tile_pil,
    render_skin_tile_core_pil,
    render_slot_thumb,
    short_hero_label,
    skin_card_title,
)
from ui.settings_dialog import SkinSettingsDialog
from ui.skin_store_dialog import SkinStoreDialog
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    APP_TITLE,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_ROOT,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    DANGER_BG,
    DANGER_BORDER,
    DANGER_HOVER,
    DANGER_TEXT,
    FONT_FAMILY,
    TAG_DEPLOYED_BG,
    TAG_DEPLOYED_TEXT,
    TAG_HERO_BG,
    TAG_HERO_TEXT,
    TAG_STATIC_BG,
    TAG_STATIC_TEXT,
    TAG_WARN_BG,
    TAG_WARN_TEXT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    apply_window_icon,
    pil_font,
    truncate_display_text,
)
from ui.update_dialog import UpdateDialog

# Re-export for callers/tests importing from app
__all__ = ["BazaarSkinLiteApp", "SkinSettingsDialog", "SkinStoreDialog", "UpdateDialog", "main"]

_pil_font = pil_font

_DRAG_THRESHOLD_PX = 6
_GRID_CARD_GAP = 6  # Tiles already include TILE_CANVAS_PAD=4 breathing margin on each side
_GHOST_TRANSPARENT_KEY = "#010203"
_HOVER_FRAME_STEPS = (0.0, 0.25, 0.55, 0.82, 1.0)

# Hero slot inner surfaces (crisp, clearly visible nested rounded borders)
_SLOT_EMPTY_BG = "#0F141D"
_SLOT_EMPTY_BORDER = "#3B4C66"
_SLOT_FILLED_BG = "#1A2436"
_SLOT_FILLED_BORDER = "#38578A"
_SLOT_DROP_BG = "#1D3558"
_SLOT_DROP_BORDER = "#60A5FA"
_CARD_FILLED_BORDER = "#2F4363"


def _reinstall_badge_text(pack: PackInfo) -> str | None:
    if not pack.deployed:
        return None
    if pack.assigned_hero_display != pack.deployed_hero_display:
        return "角色已变更 · 需重新安装"
    if pack.settings_dirty:
        return "设置已更新 · 需重新安装"
    return None


def _tile_status_badge(pack: PackInfo) -> tuple[str, str, str] | None:
    """Return compact corner pill (text, bg, fg) for a skin tile."""
    if _reinstall_badge_text(pack):
        return ("需重装", TAG_WARN_BG, TAG_WARN_TEXT)
    if pack.deployed:
        return ("已安装", TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)
    return None


class BazaarSkinLiteApp(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self) -> None:
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title(APP_TITLE)
        self.geometry("1120x720")
        self.minsize(920, 600)
        self.configure(fg_color=BG_ROOT)
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self.service = LiteSkinService()
        self.hero_options: list[HeroOption] = self.service.hero_options()
        self._hero_by_adapter: dict[str, HeroOption] = {
            opt.adapter_id: opt for opt in self.hero_options
        }
        self._hero_order_index: dict[str, int] = {
            opt.adapter_id: idx for idx, opt in enumerate(self.hero_options)
        }
        self._label_to_adapter: dict[str, str] = {
            opt.display_name: opt.adapter_id for opt in self.hero_options
        }
        self._adapter_to_label: dict[str, str] = {
            opt.adapter_id: opt.display_name for opt in self.hero_options
        }

        self.busy = False
        self._refreshing = False
        self._refresh_generation = 0
        self._pending_refresh_result: tuple[int, GameStatus | None, list[PackInfo] | None, str | None] | None = None
        self._refresh_poll_job: str | None = None
        self._startup_refresh_job: str | None = None

        self._checking_update = False
        self._available_update: ReleaseUpdateInfo | None = None
        self._pending_update_result: tuple[bool, bool, ReleaseUpdateInfo | None, str | None] | None = None
        self._update_poll_job: str | None = None
        self._startup_update_job: str | None = None
        self._update_dialog: UpdateDialog | None = None
        self._startup_cleanup_job: str | None = None
        self._grid_resize_job: str | None = None
        self._drag_tick_job: str | None = None
        self._ghost_fly_jobs: list[tuple[tk.Toplevel, str]] = []

        self.game_status: GameStatus | None = None
        self.packs: list[PackInfo] = []

        # 60fps animation & smooth scroll controllers
        self._color_anim = ColorTransitionManager(self)
        self._hover_anim = HoverFrameAnimator(self)
        self._smooth_scroll = SmoothScrollController(self)

        # UI widget registries (pooled for zero-rebuild fluidity)
        self._hero_card_ui: dict[str, dict] = {}
        self._skin_tile_pool: dict[str, tk.Label] = {}
        self._skin_tile_widgets: dict[str, tk.Label] = {}
        self._skin_tile_frames_by_id: dict[str, list[ImageTk.PhotoImage]] = {}
        self._grid_columns: int = 5
        self._import_tile_label: tk.Label | None = None
        self._import_tile_frames: list[ImageTk.PhotoImage] = []
        self._import_frames_scale: float = -1.0

        # Image caches (keep strong references to prevent Tk GC)
        self._core_pil_cache: dict[tuple, Image.Image] = {}
        self._tile_frame_cache: dict[tuple, list[ImageTk.PhotoImage]] = {}
        self._slot_thumb_cache: dict[tuple, ctk.CTkImage] = {}
        self._active_slot_refs: dict[str, ctk.CTkImage] = {}

        # Internal drag-and-drop, multi-select & context menu state
        self._drag: dict | None = None
        self._active_menu: tk.Menu | None = None
        self._store_dialog: SkinStoreDialog | None = None
        self._select_mode: bool = False
        self._selected_pack_ids: set[str] = set()

        self._build_ui()
        self._bind_dnd()
        self.bind("<Escape>", self._on_escape_pressed)
        self._update_buttons()
        self.status_label.configure(text="正在检测游戏目录与皮肤列表…", text_color=TEXT_SECONDARY)
        self._startup_refresh_job = self.after(20, self.refresh_async)
        self._startup_cleanup_job = self.after(350, self._run_startup_cleanup)
        if os.environ.get("BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK") != "1":
            self._startup_update_job = self.after(
                200, lambda: self.check_updates_async(silent=True, prompt_on_update=True)
            )

    def destroy(self) -> None:
        self._cancel_drag(animate=False)
        self._color_anim.stop_all()
        self._hover_anim.stop_all()
        self._smooth_scroll.stop_all()
        if hasattr(self, "loading_overlay"):
            self.loading_overlay.stop()
        for ghost, job in list(self._ghost_fly_jobs):
            try:
                self.after_cancel(job)
            except Exception:
                pass
            try:
                if ghost.winfo_exists():
                    ghost.destroy()
            except Exception:
                pass
        self._ghost_fly_jobs.clear()
        for attr in (
            "_startup_refresh_job",
            "_refresh_poll_job",
            "_startup_cleanup_job",
            "_startup_update_job",
            "_update_poll_job",
            "_grid_resize_job",
            "_drag_tick_job",
        ):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._refresh_generation += 1
        self._pending_refresh_result = None
        self._pending_update_result = None
        super().destroy()

    def _on_close_requested(self) -> bool:
        """Prevent closing the window mid-install/restore/import to protect game files."""
        if self.busy:
            messagebox.showwarning(
                "请稍候",
                "正在执行安装、还原、导入或导出操作，请等待完成后再关闭窗口。",
                parent=self,
            )
            return False
        self.destroy()
        return True

    # ---- UI Construction -------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # 1. Compact Header Bar
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 6))
        header.grid_columnconfigure(1, weight=1)

        title_left = ctk.CTkFrame(header, fg_color="transparent")
        title_left.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_left,
            text=APP_TITLE,
            font=(FONT_FAMILY, 18, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        ctk.CTkLabel(
            title_left,
            text=f"v{APP_VERSION}",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
        ).pack(side="left", padx=(8, 0), pady=(4, 0))

        right_header = ctk.CTkFrame(header, fg_color="transparent")
        right_header.grid(row=0, column=2, sticky="e")

        self.pvp_player_only_var = ctk.BooleanVar(value=self.service.pvp_player_only)
        self.pvp_player_only_switch = ctk.CTkSwitch(
            right_header,
            text="PvP 仅己方显示",
            variable=self.pvp_player_only_var,
            onvalue=True,
            offvalue=False,
            switch_width=34,
            switch_height=18,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            fg_color="#2A3346",
            progress_color=ACCENT_BLUE,
            button_color="#E5E7EB",
            button_hover_color="#FFFFFF",
            command=self._on_pvp_player_only_toggled,
        )
        self.pvp_player_only_switch.pack(side="left", padx=(0, 12))

        self.update_pill = ctk.CTkButton(
            right_header,
            text="",
            height=26,
            width=112,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_DEPLOYED_BG,
            hover_color="#164234",
            border_width=1,
            border_color="#1D5C47",
            text_color=TAG_DEPLOYED_TEXT,
            corner_radius=12,
            command=self._open_available_update,
        )

        self.deploy_badge = ctk.CTkLabel(
            right_header,
            text="未安装",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_STATIC_BG,
            text_color=TAG_STATIC_TEXT,
            corner_radius=11,
            padx=10,
            pady=3,
        )
        self.deploy_badge.pack(side="left", padx=(0, 8))

        self.btn_skin_store = ctk.CTkButton(
            right_header,
            text="在线皮肤库",
            width=86,
            height=26,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            command=self._open_skin_store,
        )
        self.btn_skin_store.pack(side="left", padx=(0, 6))

        self.btn_check_update = ctk.CTkButton(
            right_header,
            text="检查更新",
            width=72,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=lambda: self.check_updates_async(silent=False),
        )
        self.btn_check_update.pack(side="left", padx=(0, 6))

        self.btn_export_diag = ctk.CTkButton(
            right_header,
            text="导出诊断",
            width=72,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self._export_diagnostics_clicked,
        )
        self.btn_export_diag.pack(side="left", padx=(0, 6))

        self.btn_open_data = ctk.CTkButton(
            right_header,
            text="数据目录",
            width=72,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self._open_data_dir,
        )
        self.btn_open_data.pack(side="left")

        # 2. Compact Game Path Bar (+ conditional warning banners)
        game_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=11,
        )
        game_card.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))
        game_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            game_card,
            text="游戏目录",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=0, column=0, padx=(12, 8), pady=7, sticky="w")

        self.game_path_label = ctk.CTkLabel(
            game_card,
            text="检测中…",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.game_path_label.grid(row=0, column=1, sticky="ew", pady=7)

        self.bepinex_badge = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 10, "bold"),
            corner_radius=8,
            padx=8,
            pady=2,
        )
        self.bepinex_badge.grid(row=0, column=2, padx=(8, 8), pady=7)

        self.btn_browse_game = ctk.CTkButton(
            game_card,
            text="更改目录",
            width=68,
            height=25,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD_HOVER,
            hover_color="#252E3F",
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=7,
            command=self._choose_game_dir,
        )
        self.btn_browse_game.grid(row=0, column=3, padx=(0, 6), pady=7)

        self.btn_refresh = ctk.CTkButton(
            game_card,
            text="刷新",
            width=48,
            height=25,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD_HOVER,
            hover_color="#252E3F",
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self.refresh_async,
        )
        self.btn_refresh.grid(row=0, column=4, padx=(0, 10), pady=7)

        self.conflict_banner = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 11),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=8,
            anchor="w",
            padx=10,
            pady=5,
        )

        self.update_banner = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 11),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=8,
            anchor="w",
            padx=10,
            pady=5,
        )

        # 3. Main Split Workspace: Left 1/4 Hero Roster | Right 3/4 Skin Pool
        workspace = ctk.CTkFrame(self, fg_color="transparent")
        workspace.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 8))
        workspace.grid_columnconfigure(0, weight=1, uniform="main_split")
        workspace.grid_columnconfigure(1, weight=3, uniform="main_split")
        workspace.grid_rowconfigure(0, weight=1)

        # ---- Left 1/4: Hero List + Install/Restore Actions ----
        self.hero_panel = ctk.CTkFrame(
            workspace,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=14,
        )
        self.hero_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.hero_panel.grid_columnconfigure(0, weight=1)
        self.hero_panel.grid_rowconfigure(1, weight=1)

        hero_header = ctk.CTkFrame(self.hero_panel, fg_color="transparent")
        hero_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(11, 6))
        hero_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            hero_header,
            text="角色列表",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.hero_summary_label = ctk.CTkLabel(
            hero_header,
            text="0 / 8",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TAG_HERO_TEXT,
            fg_color=TAG_HERO_BG,
            corner_radius=8,
            padx=8,
            pady=1,
        )
        self.hero_summary_label.grid(row=0, column=1, sticky="e")

        self.hero_scroll = ctk.CTkScrollableFrame(
            self.hero_panel,
            fg_color=BG_CARD,
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.hero_scroll.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))
        self.hero_scroll.grid_columnconfigure(0, weight=1)
        self._smooth_scroll.register(self.hero_scroll)

        self._build_hero_cards()

        # Left panel bottom action box (一键安装 + 一键还原)
        hero_divider = ctk.CTkFrame(self.hero_panel, height=1, fg_color=BORDER_SUBTLE)
        hero_divider.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 0))

        hero_actions = ctk.CTkFrame(self.hero_panel, fg_color="transparent")
        hero_actions.grid(row=3, column=0, sticky="ew", padx=10, pady=10)
        hero_actions.grid_columnconfigure(0, weight=1)

        self.btn_deploy = ctk.CTkButton(
            hero_actions,
            text="一键安装",
            height=38,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=10,
            command=self._deploy_clicked,
        )
        self.btn_deploy.grid(row=0, column=0, sticky="ew")

        self.btn_undeploy = ctk.CTkButton(
            hero_actions,
            text="一键还原",
            height=30,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            corner_radius=9,
            command=self._undeploy_clicked,
        )
        self.btn_undeploy.grid(row=1, column=0, sticky="ew", pady=(7, 0))

        # ---- Right 3/4: Skin Pool Grid ----
        self.skin_panel = ctk.CTkFrame(
            workspace,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=14,
        )
        self.skin_panel.grid(row=0, column=1, sticky="nsew")
        self.skin_panel.grid_columnconfigure(0, weight=1)
        self.skin_panel.grid_rowconfigure(1, weight=1)

        skin_header = ctk.CTkFrame(self.skin_panel, fg_color="transparent")
        skin_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(11, 6))
        skin_header.grid_columnconfigure(1, weight=1)

        self.skin_title_label = ctk.CTkLabel(
            skin_header,
            text="皮肤库",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.skin_title_label.grid(row=0, column=0, sticky="w")

        self.skin_hint_label = ctk.CTkLabel(
            skin_header,
            text="按住拖至左侧角色格绑定 · 右键管理皮肤",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.skin_hint_label.grid(row=0, column=1, sticky="w", padx=(10, 0))

        self.pool_return_pill = ctk.CTkLabel(
            skin_header,
            text="松开鼠标取消角色绑定，放回皮肤库",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_HERO_BG,
            text_color=TAG_HERO_TEXT,
            corner_radius=8,
            padx=10,
            pady=2,
        )

        self.skin_header_actions = ctk.CTkFrame(skin_header, fg_color="transparent")
        self.skin_header_actions.grid(row=0, column=2, sticky="e")

        self.skin_count_label = ctk.CTkLabel(
            self.skin_header_actions,
            text="共 0 套",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="e",
        )
        self.skin_count_label.pack(side="left", padx=(0, 8))

        self.btn_batch_select = ctk.CTkButton(
            self.skin_header_actions,
            text="多选删除",
            width=68,
            height=24,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self._enter_select_mode,
        )
        self.btn_batch_select.pack(side="left")

        self.btn_select_all = ctk.CTkButton(
            self.skin_header_actions,
            text="全选",
            width=60,
            height=24,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=7,
            command=self._toggle_select_all,
        )
        self.btn_batch_delete = ctk.CTkButton(
            self.skin_header_actions,
            text="删除所选 (0)",
            width=96,
            height=24,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            corner_radius=7,
            command=self._batch_delete_selected,
        )
        self.btn_exit_select = ctk.CTkButton(
            self.skin_header_actions,
            text="完成",
            width=52,
            height=24,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self._exit_select_mode,
        )

        self.skin_scroll = ctk.CTkScrollableFrame(
            self.skin_panel,
            fg_color=BG_CARD,
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.skin_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self._smooth_scroll.register(self.skin_scroll)
        skin_viewport = getattr(self.skin_scroll, "_parent_canvas", self.skin_scroll)
        skin_viewport.bind("<Configure>", self._on_skin_scroll_resized, add="+")

        # 4. Slim Bottom Status Bar
        status_bar = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
            height=34,
        )
        status_bar.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 12))
        status_bar.grid_propagate(False)
        status_bar.grid_columnconfigure(0, weight=1)
        status_bar.grid_rowconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            status_bar,
            text="就绪",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew", padx=(12, 10), pady=4)

        self.progress = ctk.CTkProgressBar(
            status_bar,
            mode="indeterminate",
            width=180,
            height=5,
            fg_color="#232A38",
            progress_color=ACCENT_BLUE,
        )

        # 5. Centered 60fps Loading Ring Overlay (shown during import & one-click install)
        self.loading_overlay = LoadingRingOverlay(self)

    def _build_hero_cards(self) -> None:
        """Create the 8 fixed rounded hero cards with complete nested rounded slots."""
        for idx, opt in enumerate(self.hero_options):
            card = ctk.CTkFrame(
                self.hero_scroll,
                fg_color=BG_DROP,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=12,
            )
            card.grid(row=idx, column=0, sticky="ew", padx=(4, 6), pady=4)
            card.grid_columnconfigure(0, weight=1)

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.grid(row=0, column=0, sticky="ew", padx=9, pady=(6, 4))
            top_row.grid_columnconfigure(0, weight=1)

            name_lbl = ctk.CTkLabel(
                top_row,
                text=short_hero_label(opt.display_name),
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            name_lbl.grid(row=0, column=0, sticky="w")

            status_badge = ctk.CTkLabel(
                top_row,
                text="",
                font=(FONT_FAMILY, 9, "bold"),
                corner_radius=6,
                padx=6,
                pady=1,
            )

            # Inner rounded rectangle representing the skin slot:
            # border_width=2 guarantees complete crisp border at any DPI;
            # empty_lbl uses place(center) so it NEVER covers the rounded border!
            slot_frame = ctk.CTkFrame(
                card,
                fg_color=_SLOT_EMPTY_BG,
                border_width=2,
                border_color=_SLOT_EMPTY_BORDER,
                corner_radius=9,
                height=50,
            )
            slot_frame.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 7))
            slot_frame.grid_propagate(False)
            slot_frame.grid_columnconfigure(1, weight=1)
            slot_frame.grid_rowconfigure(0, weight=1)

            empty_lbl = ctk.CTkLabel(
                slot_frame,
                text="空置 · 拖入皮肤",
                font=(FONT_FAMILY, 10),
                text_color=TEXT_MUTED,
                fg_color="transparent",
                anchor="center",
            )
            empty_lbl.place(relx=0.5, rely=0.5, anchor="center")

            thumb_lbl = ctk.CTkLabel(slot_frame, text="", fg_color="transparent")

            skin_text_col = ctk.CTkFrame(slot_frame, fg_color="transparent")
            skin_name_lbl = ctk.CTkLabel(
                skin_text_col,
                text="",
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            skin_name_lbl.pack(fill="x", anchor="w")

            skin_sub_lbl = ctk.CTkLabel(
                skin_text_col,
                text="",
                font=(FONT_FAMILY, 9),
                text_color=TEXT_SECONDARY,
                anchor="w",
            )
            skin_sub_lbl.pack(fill="x", anchor="w")

            ui_entry = {
                "adapter_id": opt.adapter_id,
                "card": card,
                "top_row": top_row,
                "name_lbl": name_lbl,
                "status_badge": status_badge,
                "slot_frame": slot_frame,
                "empty_lbl": empty_lbl,
                "thumb_lbl": thumb_lbl,
                "skin_text_col": skin_text_col,
                "skin_name_lbl": skin_name_lbl,
                "skin_sub_lbl": skin_sub_lbl,
                "pack_id": None,
                "drop_active": False,
                "cur_card_border": BORDER_SUBTLE,
                "cur_slot_bg": _SLOT_EMPTY_BG,
                "cur_slot_border": _SLOT_EMPTY_BORDER,
            }
            self._hero_card_ui[opt.adapter_id] = ui_entry

            slot_widgets = (
                slot_frame,
                thumb_lbl,
                skin_text_col,
                skin_name_lbl,
                skin_sub_lbl,
            )
            for w in slot_widgets:
                w.bind(
                    "<ButtonPress-1>",
                    lambda e, aid=opt.adapter_id: self._on_hero_slot_press(e, aid),
                )
                w.bind("<B1-Motion>", self._on_drag_motion)
                w.bind("<ButtonRelease-1>", self._on_drag_release)
                w.bind(
                    "<ButtonPress-3>",
                    lambda e, aid=opt.adapter_id: self._on_hero_slot_right_click(e, aid),
                )

    def _bind_dnd(self) -> None:
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", self._on_drop_files)
        self.skin_panel.drop_target_register(DND_FILES)
        self.skin_panel.dnd_bind("<<Drop>>", self._on_drop_files)
        self.skin_panel.dnd_bind("<<DragEnter>>", lambda _e: self._set_file_drop_hover(True))
        self.skin_panel.dnd_bind("<<DragLeave>>", lambda _e: self._set_file_drop_hover(False))

    def _set_file_drop_hover(self, active: bool) -> None:
        if self.busy or self._drag is not None:
            return
        self._color_anim.animate(
            self.skin_panel,
            "border_color",
            BORDER_SUBTLE if active else BORDER_ACCENT,
            BORDER_ACCENT if active else BORDER_SUBTLE,
            duration_ms=110,
        )
        if self._import_tile_label is not None and self._import_tile_frames:
            target = len(self._import_tile_frames) - 1 if active else 0
            self._hover_anim.set_target(self._import_tile_label, self._import_tile_frames, target)

    # ---- Coordinate & Responsive Grid Helpers ----------------------------

    def _widget_scaling(self, widget) -> float:
        try:
            scale = float(ctk.ScalingTracker.get_widget_scaling(widget))
            return scale if scale > 0.25 else 1.0
        except Exception:
            return 1.0

    def _compute_grid_columns(self) -> int:
        viewport = getattr(self.skin_scroll, "_parent_canvas", self.skin_scroll)
        phys_w = viewport.winfo_width()
        if phys_w <= 60:
            phys_w = int(self.winfo_width() * 0.72)
        if phys_w <= 60:
            return 5
        logical_w = phys_w / self._widget_scaling(self.skin_scroll)
        cell_w = SKIN_TILE_W + TILE_CANVAS_PAD * 2 + _GRID_CARD_GAP
        usable_w = max(cell_w, logical_w - 14)
        return max(2, int((usable_w + _GRID_CARD_GAP) // cell_w))

    def _on_skin_scroll_resized(self, _event=None) -> None:
        if self._grid_resize_job is not None:
            try:
                self.after_cancel(self._grid_resize_job)
            except Exception:
                pass
        self._grid_resize_job = self.after(60, self._check_grid_relayout)

    def _check_grid_relayout(self) -> None:
        self._grid_resize_job = None
        if not self.winfo_exists():
            return
        new_cols = self._compute_grid_columns()
        if new_cols != self._grid_columns:
            self._grid_columns = new_cols
            self._relayout_skin_grid()

    # ---- State Refresh ---------------------------------------------------

    def _prewarm_tile_cores(self, packs: list[PackInfo]) -> None:
        """Build 2x supersampled PIL base artwork on worker thread so UI stays 60fps."""
        for pack in packs:
            title = skin_card_title(pack.name)
            badge = _tile_status_badge(pack)
            key = (
                str(pack.thumbnail_path) if pack.thumbnail_path else f"__none__:{pack.pack_id}",
                self._file_mtime(pack.thumbnail_path),
                title,
                badge,
            )
            if key not in self._core_pil_cache:
                self._core_pil_cache[key] = render_skin_tile_core_pil(
                    pack.thumbnail_path,
                    title,
                    width=SKIN_TILE_W,
                    height=SKIN_TILE_H,
                    radius=SKIN_TILE_RADIUS,
                    status_badge=badge,
                    scale_factor=2,
                )

    def _apply_refreshed_state(self, status: GameStatus, packs: list[PackInfo]) -> None:
        self.game_status = status
        self.packs = packs
        self.pvp_player_only_var.set(self.service.pvp_player_only)
        self._render_game_status()
        self._render_all_hero_slots()
        self._grid_columns = self._compute_grid_columns()
        self._sync_skin_grid()
        self._update_buttons()

    def refresh_all(self) -> None:
        """Synchronously reload game diagnostics and skin pack list."""
        if self._startup_refresh_job is not None:
            try:
                self.after_cancel(self._startup_refresh_job)
            except Exception:
                pass
            self._startup_refresh_job = None
        self._refresh_generation += 1
        self._refreshing = False
        self._pending_refresh_result = None
        status = self.service.get_game_status()
        packs = self.service.list_packs()
        self._apply_refreshed_state(status, packs)
        if str(self.status_label.cget("text") or "").startswith("正在"):
            self.status_label.configure(text="就绪", text_color=TEXT_SECONDARY)

    def refresh_async(self) -> None:
        """Reload game diagnostics, skin packs, and PIL thumbnails off the UI thread."""
        self._startup_refresh_job = None
        if self.busy or self._refreshing:
            return
        self._refreshing = True
        self._refresh_generation += 1
        gen = self._refresh_generation
        self._pending_refresh_result = None
        self.btn_refresh.configure(text="刷新中…", state="disabled")
        current_status_text = str(self.status_label.cget("text") or "")
        is_transient_status = (
            current_status_text in ("", "就绪", "正在检测游戏目录与皮肤列表…")
            or current_status_text.startswith("正在刷新")
        )
        if is_transient_status:
            self.status_label.configure(text="正在刷新状态…", text_color=TEXT_SECONDARY)

        def _worker() -> None:
            try:
                status = self.service.get_game_status()
                packs = self.service.list_packs()
                self._prewarm_tile_cores(packs)
            except Exception as exc:
                get_logger().warning("后台刷新失败: %s", exc, exc_info=True)
                self._pending_refresh_result = (gen, None, None, str(exc))
            else:
                self._pending_refresh_result = (gen, status, packs, None)

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_refresh_poll()

    def _schedule_refresh_poll(self) -> None:
        if self._refresh_poll_job is not None:
            try:
                self.after_cancel(self._refresh_poll_job)
            except Exception:
                pass
        self._refresh_poll_job = self.after(40, self._poll_refresh_result)

    def _poll_refresh_result(self) -> None:
        self._refresh_poll_job = None
        if not self.winfo_exists():
            return
        pending = self._pending_refresh_result
        if pending is None:
            if self._refreshing:
                self._schedule_refresh_poll()
            return
        self._pending_refresh_result = None
        gen, status, packs, err = pending
        if gen != self._refresh_generation:
            return
        self._refreshing = False
        self.btn_refresh.configure(text="刷新")
        if err is not None or status is None or packs is None:
            translated = translate_runtime_warning(err or "刷新失败")
            self.status_label.configure(text=f"刷新失败：{translated}", text_color=DANGER_TEXT)
            self._update_buttons()
            return
        self._apply_refreshed_state(status, packs)
        if str(self.status_label.cget("text") or "").startswith("正在"):
            self.status_label.configure(text="就绪", text_color=TEXT_SECONDARY)

    def _render_game_status(self) -> None:
        status = self.game_status
        if status is None:
            return

        if status.found and status.game_dir is not None:
            path_str = str(status.game_dir)
            if len(path_str) > 64:
                path_str = "…" + path_str[-63:]
            self.game_path_label.configure(text=path_str, text_color=TEXT_PRIMARY)
            if status.bepinex_ready:
                self.bepinex_badge.configure(
                    text="BepInEx 就绪",
                    fg_color=TAG_DEPLOYED_BG,
                    text_color=TAG_DEPLOYED_TEXT,
                )
            else:
                self.bepinex_badge.configure(
                    text="自动安装 BepInEx",
                    fg_color=TAG_HERO_BG,
                    text_color=TAG_HERO_TEXT,
                )
        else:
            self.game_path_label.configure(
                text="未检测到游戏目录，请手动选择",
                text_color=DANGER_TEXT,
            )
            self.bepinex_badge.configure(
                text="未定位",
                fg_color=DANGER_BG,
                text_color=DANGER_TEXT,
            )

        if status.deployed:
            count = len(status.deployed_pack_names)
            self.deploy_badge.configure(
                text=f"已安装 {count} 套",
                fg_color=TAG_DEPLOYED_BG,
                text_color=TAG_DEPLOYED_TEXT,
            )
        else:
            self.deploy_badge.configure(
                text="未安装",
                fg_color=TAG_STATIC_BG,
                text_color=TAG_STATIC_TEXT,
            )

        if status.external_manager_conflict:
            self.conflict_banner.configure(
                text="检测到其他管理器插件，建议先用原管理器还原后再安装。"
            )
            self.conflict_banner.grid(
                row=1, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 6)
            )
        else:
            self.conflict_banner.grid_forget()

        if status.game_update_detected:
            self.update_banner.configure(
                text="检测到游戏版本已更新，建议重新点击「一键安装」，或先「一键还原」。"
            )
            self.update_banner.grid(
                row=2, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 8)
            )
        else:
            self.update_banner.grid_forget()

    # ---- Pack Lookups & Cached Renderers ---------------------------------

    def _pack_by_id(self, pack_id: str) -> PackInfo | None:
        return next((p for p in self.packs if p.pack_id == pack_id), None)

    def _assigned_pack_for_adapter(self, adapter_id: str) -> PackInfo | None:
        return next((p for p in self.packs if p.assigned_adapter_id == adapter_id), None)

    def _unassigned_packs(self) -> list[PackInfo]:
        return [p for p in self.packs if p.assigned_adapter_id is None]

    def _assigned_packs_ordered(self) -> list[PackInfo]:
        assigned = [p for p in self.packs if p.assigned_adapter_id is not None]
        assigned.sort(
            key=lambda p: self._hero_order_index.get(p.assigned_adapter_id or "", 99)
        )
        return assigned

    def _file_mtime(self, path: Path | None) -> int:
        if path is None or not path.is_file():
            return 0
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    def _ensure_import_tile_frames(self, phys_scale: float) -> list[ImageTk.PhotoImage]:
        rounded_scale = round(phys_scale, 3)
        if self._import_tile_frames and self._import_frames_scale == rounded_scale:
            return self._import_tile_frames
        frames = [
            ImageTk.PhotoImage(
                render_import_tile_pil(
                    hover_progress=t,
                    matte_hex=BG_CARD,
                    phys_scale=phys_scale,
                ),
                master=self,
            )
            for t in _HOVER_FRAME_STEPS
        ]
        self._import_tile_frames = frames
        self._import_frames_scale = rounded_scale
        return frames

    def _get_cached_tile_frames(
        self, pack: PackInfo, phys_scale: float
    ) -> list[ImageTk.PhotoImage]:
        title = skin_card_title(pack.name)
        badge = _tile_status_badge(pack)
        rounded_scale = round(phys_scale, 3)
        core_key = (
            str(pack.thumbnail_path) if pack.thumbnail_path else f"__none__:{pack.pack_id}",
            self._file_mtime(pack.thumbnail_path),
            title,
            badge,
        )
        is_selected = self._select_mode and (pack.pack_id in self._selected_pack_ids)
        frame_key = (*core_key, rounded_scale, self._select_mode, is_selected)
        cached = self._tile_frame_cache.get(frame_key)
        if cached is not None:
            return cached

        core_pil = self._core_pil_cache.get(core_key)
        if core_pil is None:
            core_pil = render_skin_tile_core_pil(
                pack.thumbnail_path,
                title,
                width=SKIN_TILE_W,
                height=SKIN_TILE_H,
                radius=SKIN_TILE_RADIUS,
                status_badge=badge,
                scale_factor=2,
            )
            self._core_pil_cache[core_key] = core_pil

        frames = [
            ImageTk.PhotoImage(
                compose_framed_skin_tile(
                    core_pil,
                    hover_progress=t,
                    matte_hex=BG_CARD,
                    phys_scale=phys_scale,
                    selection_mode=self._select_mode,
                    selected=is_selected,
                ),
                master=self,
            )
            for t in _HOVER_FRAME_STEPS
        ]
        self._tile_frame_cache[frame_key] = frames
        return frames

    def _get_cached_slot_thumb(self, pack: PackInfo) -> ctk.CTkImage:
        title = skin_card_title(pack.name)
        key = (
            str(pack.thumbnail_path) if pack.thumbnail_path else f"__none__:{pack.pack_id}",
            self._file_mtime(pack.thumbnail_path),
            HERO_SLOT_THUMB_SIZE,
        )
        cached = self._slot_thumb_cache.get(key)
        if cached is not None:
            return cached
        img = render_slot_thumb(
            pack.thumbnail_path,
            title,
            size=HERO_SLOT_THUMB_SIZE,
            radius=8,
        )
        self._slot_thumb_cache[key] = img
        return img

    # ---- Left 1/4 Hero Slots Rendering -----------------------------------

    def _render_all_hero_slots(self) -> None:
        assigned_count = 0
        for opt in self.hero_options:
            pack = self._assigned_pack_for_adapter(opt.adapter_id)
            if pack is not None:
                assigned_count += 1
            self._update_hero_card(opt.adapter_id, pack, animate=False)
        self.hero_summary_label.configure(text=f"{assigned_count} / {len(self.hero_options)}")

    def _update_hero_card(
        self,
        adapter_id: str,
        pack: PackInfo | None,
        *,
        animate: bool = True,
    ) -> None:
        ui = self._hero_card_ui.get(adapter_id)
        if ui is None:
            return
        ui["pack_id"] = pack.pack_id if pack is not None else None
        is_drop = bool(ui.get("drop_active"))

        if pack is None:
            self._active_slot_refs.pop(adapter_id, None)
            target_card_border = BORDER_ACCENT if is_drop else BORDER_SUBTLE
            target_slot_bg = _SLOT_DROP_BG if is_drop else _SLOT_EMPTY_BG
            target_slot_border = _SLOT_DROP_BORDER if is_drop else _SLOT_EMPTY_BORDER

            ui["card"].configure(fg_color=BG_CARD_HOVER if is_drop else BG_DROP)
            ui["slot_frame"].configure(cursor="arrow")
            self._transition_hero_colors(
                ui, target_card_border, target_slot_bg, target_slot_border, animate=animate
            )

            ui["thumb_lbl"].grid_forget()
            ui["skin_text_col"].grid_forget()
            ui["empty_lbl"].configure(
                text="松开绑定此角色" if is_drop else "空置 · 拖入皮肤",
                text_color=TAG_HERO_TEXT if is_drop else TEXT_MUTED,
            )
            ui["empty_lbl"].place(relx=0.5, rely=0.5, anchor="center")
            ui["status_badge"].grid_forget()
            return

        # Occupied hero slot
        thumb = self._get_cached_slot_thumb(pack)
        self._active_slot_refs[adapter_id] = thumb

        target_card_border = BORDER_ACCENT if is_drop else _CARD_FILLED_BORDER
        target_slot_bg = _SLOT_DROP_BG if is_drop else _SLOT_FILLED_BG
        target_slot_border = _SLOT_DROP_BORDER if is_drop else _SLOT_FILLED_BORDER

        ui["card"].configure(fg_color=BG_CARD_HOVER if is_drop else BG_DROP)
        ui["slot_frame"].configure(cursor="hand2")
        self._transition_hero_colors(
            ui, target_card_border, target_slot_bg, target_slot_border, animate=animate
        )

        ui["empty_lbl"].place_forget()

        ui["thumb_lbl"].configure(image=thumb, cursor="hand2")
        ui["thumb_lbl"].grid(row=0, column=0, padx=(6, 7), pady=5, sticky="w")

        short_title = truncate_display_text(skin_card_title(pack.name), 13)
        sub_parts: list[str] = []
        if pack.has_spine:
            sub_parts.append("动态")
        if pack.audio_route_count > 0:
            sub_parts.append("语音")
        sub_text = " · ".join(sub_parts) if sub_parts else "静态皮肤"
        if is_drop:
            sub_text = "松开替换为新皮肤"

        ui["skin_name_lbl"].configure(text=short_title, cursor="hand2")
        ui["skin_sub_lbl"].configure(
            text=sub_text,
            text_color=TAG_HERO_TEXT if is_drop else TEXT_SECONDARY,
            cursor="hand2",
        )
        ui["skin_text_col"].configure(cursor="hand2")
        ui["skin_text_col"].grid(row=0, column=1, padx=(0, 7), pady=4, sticky="ew")

        badge = _tile_status_badge(pack)
        if badge is not None:
            b_text, b_bg, b_fg = badge
            ui["status_badge"].configure(text=b_text, fg_color=b_bg, text_color=b_fg)
            ui["status_badge"].grid(row=0, column=1, sticky="e")
        else:
            ui["status_badge"].grid_forget()

    def _transition_hero_colors(
        self,
        ui: dict,
        card_border: str,
        slot_bg: str,
        slot_border: str,
        *,
        animate: bool,
    ) -> None:
        dur = 110 if animate else 0
        self._color_anim.animate(
            ui["card"], "border_color", ui["cur_card_border"], card_border, duration_ms=dur
        )
        self._color_anim.animate(
            ui["slot_frame"], "fg_color", ui["cur_slot_bg"], slot_bg, duration_ms=dur
        )
        self._color_anim.animate(
            ui["slot_frame"], "border_color", ui["cur_slot_border"], slot_border, duration_ms=dur
        )
        ui["cur_card_border"] = card_border
        ui["cur_slot_bg"] = slot_bg
        ui["cur_slot_border"] = slot_border

    def _pulse_hero_slot(self, adapter_id: str) -> None:
        ui = self._hero_card_ui.get(adapter_id)
        if ui is None:
            return
        self._color_anim.pulse(
            ui["slot_frame"],
            "border_color",
            "#93C5FD",
            ui["cur_slot_border"],
            duration_ms=340,
        )
        self._color_anim.pulse(
            ui["card"],
            "border_color",
            "#60A5FA",
            ui["cur_card_border"],
            duration_ms=340,
        )

    def _set_hero_drop_highlight(self, adapter_id: str, active: bool) -> None:
        ui = self._hero_card_ui.get(adapter_id)
        if ui is None or bool(ui.get("drop_active")) == active:
            return
        ui["drop_active"] = active
        pack = self._assigned_pack_for_adapter(adapter_id)
        self._update_hero_card(adapter_id, pack, animate=True)

    # ---- Right 3/4 Skin Grid (Pooled, Zero-Rebuild, Smooth Hover) --------

    def _ensure_import_tile_widget(self, phys_scale: float) -> tk.Label:
        frames = self._ensure_import_tile_frames(phys_scale)
        if self._import_tile_label is None or not self._import_tile_label.winfo_exists():
            lbl = tk.Label(
                self.skin_scroll,
                image=frames[0],
                bg=BG_CARD,
                activebackground=BG_CARD,
                bd=0,
                highlightthickness=0,
                cursor="hand2",
            )
            lbl._current_photo = frames[0]  # type: ignore[attr-defined]

            def _on_enter(_e, w=lbl) -> None:
                if not self.busy and self._drag is None and self._import_tile_frames:
                    self._hover_anim.set_target(w, self._import_tile_frames, len(self._import_tile_frames) - 1)

            def _on_leave(_e, w=lbl) -> None:
                if self._import_tile_frames:
                    self._hover_anim.set_target(w, self._import_tile_frames, 0)

            lbl.bind("<Button-1>", lambda _e: self._select_zip_files())
            lbl.bind("<Enter>", _on_enter)
            lbl.bind("<Leave>", _on_leave)
            self._import_tile_label = lbl
        else:
            self._import_tile_label.configure(image=frames[0])
            self._import_tile_label._current_photo = frames[0]  # type: ignore[attr-defined]
        return self._import_tile_label

    def _ensure_skin_tile_widget(self, pack: PackInfo, phys_scale: float) -> tk.Label:
        frames = self._get_cached_tile_frames(pack, phys_scale)
        self._skin_tile_frames_by_id[pack.pack_id] = frames
        lbl = self._skin_tile_pool.get(pack.pack_id)
        if lbl is None or not lbl.winfo_exists():
            lbl = tk.Label(
                self.skin_scroll,
                image=frames[0],
                bg=BG_CARD,
                activebackground=BG_CARD,
                bd=0,
                highlightthickness=0,
                cursor="hand2",
            )
            lbl._current_photo = frames[0]  # type: ignore[attr-defined]

            def _on_enter(_e, pid=pack.pack_id, w=lbl) -> None:
                if not self.busy and self._drag is None:
                    f = self._skin_tile_frames_by_id.get(pid)
                    if f:
                        self._hover_anim.set_target(w, f, len(f) - 1)

            def _on_leave(_e, pid=pack.pack_id, w=lbl) -> None:
                if self._drag is None or self._drag.get("pack_id") != pid:
                    f = self._skin_tile_frames_by_id.get(pid)
                    if f:
                        self._hover_anim.set_target(w, f, 0)

            lbl.bind("<Enter>", _on_enter)
            lbl.bind("<Leave>", _on_leave)
            lbl.bind(
                "<ButtonPress-1>",
                lambda e, pid=pack.pack_id: self._on_skin_tile_press(e, pid),
            )
            lbl.bind("<B1-Motion>", self._on_drag_motion)
            lbl.bind("<ButtonRelease-1>", self._on_drag_release)
            lbl.bind(
                "<ButtonPress-3>",
                lambda e, pid=pack.pack_id: self._show_pack_context_menu(e, pid),
            )
            self._skin_tile_pool[pack.pack_id] = lbl
        else:
            lbl.configure(image=frames[0])
            lbl._current_photo = frames[0]  # type: ignore[attr-defined]
        return lbl

    def _sync_skin_grid(self, *, highlight_pack_ids: set[str] | None = None) -> None:
        """Update pooled skin tiles in place with ZERO widget destruction/flicker."""
        phys_scale = self._widget_scaling(self.skin_scroll)
        live_ids = {p.pack_id for p in self.packs}

        # Clean up only deleted packs from the pool
        for pid in list(self._skin_tile_pool.keys()):
            if pid not in live_ids:
                w = self._skin_tile_pool.pop(pid)
                self._hover_anim.forget(w)
                self._skin_tile_frames_by_id.pop(pid, None)
                try:
                    w.destroy()
                except Exception:
                    pass

        unassigned = self._unassigned_packs()
        unassigned_ids = {p.pack_id for p in unassigned}
        self._selected_pack_ids &= unassigned_ids
        if self._select_mode and not unassigned:
            self._select_mode = False
            self._selected_pack_ids.clear()
        total = len(self.packs)
        self.skin_title_label.configure(text=f"皮肤库 ({len(unassigned)})")
        self.skin_count_label.configure(
            text=f"共 {total} 套 · 已绑定 {total - len(unassigned)} 套"
        )
        self._sync_select_mode_controls(unassigned_count=len(unassigned))

        # Hide assigned packs immediately without destroying them
        for pid, w in self._skin_tile_pool.items():
            if pid not in unassigned_ids:
                self._hover_anim.forget(w)
                w.grid_forget()

        # Ensure widgets and frames exist for import tile + unassigned packs
        self._ensure_import_tile_widget(phys_scale)
        self._skin_tile_widgets.clear()
        for pack in unassigned:
            lbl = self._ensure_skin_tile_widget(pack, phys_scale)
            self._skin_tile_widgets[pack.pack_id] = lbl

        self._relayout_skin_grid(phys_scale=phys_scale)

        # Arrival glow pulse on newly returned/displaced skin cards
        if highlight_pack_ids:
            for pid in highlight_pack_ids:
                lbl = self._skin_tile_widgets.get(pid)
                frames = self._skin_tile_frames_by_id.get(pid)
                if lbl is not None and frames:
                    self._hover_anim.pulse(lbl, frames)

    def _relayout_skin_grid(self, *, phys_scale: float | None = None) -> None:
        """Place pooled tiles into (row, col) cells cleanly on resize or bind change."""
        if phys_scale is None:
            phys_scale = self._widget_scaling(self.skin_scroll)
        cols = max(2, self._grid_columns)
        gap_px = max(2, round(_GRID_CARD_GAP * phys_scale))
        tile_px = round((SKIN_TILE_W + TILE_CANVAS_PAD * 2) * phys_scale)

        for c in range(cols + 3):
            if c < cols:
                self.skin_scroll.grid_columnconfigure(c, weight=0, minsize=tile_px + gap_px)
            elif c == cols:
                self.skin_scroll.grid_columnconfigure(c, weight=1, minsize=0)
            else:
                self.skin_scroll.grid_columnconfigure(c, weight=0, minsize=0)

        pad_r = max(1, gap_px // 2)
        if self._import_tile_label is not None and self._import_tile_label.winfo_exists():
            self._import_tile_label.grid(row=0, column=0, padx=pad_r, pady=pad_r, sticky="nw")

        unassigned = self._unassigned_packs()
        for idx, pack in enumerate(unassigned, start=1):
            lbl = self._skin_tile_widgets.get(pack.pack_id)
            if lbl is None or not lbl.winfo_exists():
                continue
            r = idx // cols
            c = idx % cols
            lbl.grid(row=r, column=c, padx=pad_r, pady=pad_r, sticky="nw")

    def _on_escape_pressed(self, _event=None) -> None:
        if self._drag is not None:
            self._cancel_drag()
        elif self._select_mode:
            self._exit_select_mode()

    def _sync_select_mode_controls(self, *, unassigned_count: int | None = None) -> None:
        if unassigned_count is None:
            unassigned_count = len(self._unassigned_packs())
        if self._select_mode:
            self.skin_count_label.pack_forget()
            self.btn_batch_select.pack_forget()
            self.skin_hint_label.configure(text="点击皮肤卡片多选 · 按 Esc 退出多选")
            sel_cnt = len(self._selected_pack_ids)
            all_selected = unassigned_count > 0 and sel_cnt >= unassigned_count
            self.btn_select_all.configure(
                text="取消全选" if all_selected else "全选",
                state="disabled" if (self.busy or unassigned_count == 0) else "normal",
            )
            self.btn_batch_delete.configure(
                text=f"删除所选 ({sel_cnt})",
                state="disabled" if (self.busy or sel_cnt == 0) else "normal",
            )
            self.btn_exit_select.configure(state="disabled" if self.busy else "normal")
            if not self.btn_select_all.winfo_manager():
                self.btn_select_all.pack(side="left", padx=(0, 6))
            if not self.btn_batch_delete.winfo_manager():
                self.btn_batch_delete.pack(side="left", padx=(0, 6))
            if not self.btn_exit_select.winfo_manager():
                self.btn_exit_select.pack(side="left")
        else:
            self.btn_select_all.pack_forget()
            self.btn_batch_delete.pack_forget()
            self.btn_exit_select.pack_forget()
            self.skin_hint_label.configure(text="按住拖至左侧角色格绑定 · 右键管理皮肤")
            if not self.skin_count_label.winfo_manager():
                self.skin_count_label.pack(side="left", padx=(0, 8))
            if not self.btn_batch_select.winfo_manager():
                self.btn_batch_select.pack(side="left")
            self.btn_batch_select.configure(
                state="disabled" if (self.busy or unassigned_count == 0) else "normal"
            )

    def _enter_select_mode(self, *, initial_pack_id: str | None = None) -> None:
        if self.busy:
            return
        unassigned = self._unassigned_packs()
        if not unassigned:
            return
        self._cancel_drag(animate=False)
        self._dismiss_context_menu()
        self._select_mode = True
        self._selected_pack_ids.clear()
        if initial_pack_id and any(p.pack_id == initial_pack_id for p in unassigned):
            self._selected_pack_ids.add(initial_pack_id)
        self._sync_skin_grid()

    def _exit_select_mode(self) -> None:
        if not self._select_mode and not self._selected_pack_ids:
            return
        self._select_mode = False
        self._selected_pack_ids.clear()
        self._sync_skin_grid()

    def _toggle_select_pack(self, pack_id: str) -> None:
        if pack_id in self._selected_pack_ids:
            self._selected_pack_ids.remove(pack_id)
        else:
            self._selected_pack_ids.add(pack_id)
        pack = self._pack_by_id(pack_id)
        lbl = self._skin_tile_widgets.get(pack_id)
        if pack is not None and lbl is not None and lbl.winfo_exists():
            phys_scale = self._widget_scaling(self.skin_scroll)
            frames = self._get_cached_tile_frames(pack, phys_scale)
            self._skin_tile_frames_by_id[pack_id] = frames
            self._hover_anim.forget(lbl)
            lbl.configure(image=frames[0])
            lbl._current_photo = frames[0]  # type: ignore[attr-defined]
        self._sync_select_mode_controls()

    def _toggle_select_all(self) -> None:
        if self.busy or not self._select_mode:
            return
        unassigned_ids = {p.pack_id for p in self._unassigned_packs()}
        if unassigned_ids and self._selected_pack_ids >= unassigned_ids:
            self._selected_pack_ids.clear()
        else:
            self._selected_pack_ids = set(unassigned_ids)
        self._sync_skin_grid()

    def _batch_delete_selected(self) -> None:
        if self.busy or not self._selected_pack_ids:
            return
        target_ids = list(self._selected_pack_ids)
        target_packs = [p for p in self.packs if p.pack_id in self._selected_pack_ids]
        if not target_packs:
            return
        any_deployed = any(p.deployed for p in target_packs)
        listing = "\n".join(f"• {skin_card_title(p.name)}" for p in target_packs[:8])
        if len(target_packs) > 8:
            listing += f"\n…等共 {len(target_packs)} 套"
        extra = "\n\n其中包含当前已安装的皮肤，删除后请重新点击「一键安装」或「一键还原」。" if any_deployed else ""
        if not messagebox.askyesno(
            "批量删除皮肤包",
            f"确定删除选中的 {len(target_packs)} 套皮肤包？\n\n{listing}{extra}",
            parent=self,
        ):
            return
        deleted = self.service.delete_packs(target_ids)
        self._select_mode = False
        self._selected_pack_ids.clear()
        self.status_label.configure(
            text=f"已批量删除 {deleted} 套皮肤包",
            text_color=TEXT_SECONDARY,
        )
        self.refresh_all()

    # ---- Smooth Internal Drag-and-Drop Engine ----------------------------

    def _on_skin_tile_press(self, event, pack_id: str) -> None:
        if self.busy:
            return
        self._dismiss_context_menu()
        if self._pack_by_id(pack_id) is None:
            return
        if self._select_mode:
            self._toggle_select_pack(pack_id)
            return
        if bool(getattr(event, "state", 0) & 0x0004):
            self._enter_select_mode(initial_pack_id=pack_id)
            return
        self._drag = {
            "pack_id": pack_id,
            "source_adapter_id": None,
            "start_x": int(event.x_root),
            "start_y": int(event.y_root),
            "target_x": float(event.x_root),
            "target_y": float(event.y_root),
            "cur_x": float(event.x_root),
            "cur_y": float(event.y_root),
            "alpha": 0.20,
            "active": False,
            "ghost": None,
            "ghost_photo": None,
            "hover_target": None,
            "last_autoscroll": 0.0,
        }

    def _on_hero_slot_press(self, event, adapter_id: str) -> None:
        if self.busy:
            return
        self._dismiss_context_menu()
        ui = self._hero_card_ui.get(adapter_id)
        pack_id = ui.get("pack_id") if ui else None
        if not pack_id or self._pack_by_id(pack_id) is None:
            return
        self._drag = {
            "pack_id": pack_id,
            "source_adapter_id": adapter_id,
            "start_x": int(event.x_root),
            "start_y": int(event.y_root),
            "target_x": float(event.x_root),
            "target_y": float(event.y_root),
            "cur_x": float(event.x_root),
            "cur_y": float(event.y_root),
            "alpha": 0.20,
            "active": False,
            "ghost": None,
            "ghost_photo": None,
            "hover_target": None,
            "last_autoscroll": 0.0,
        }

    def _activate_drag(self, x_root: int, y_root: int) -> None:
        drag = self._drag
        if drag is None or drag["active"]:
            return
        pack = self._pack_by_id(drag["pack_id"])
        if pack is None:
            self._drag = None
            return

        drag["active"] = True
        drag["cur_x"] = float(x_root)
        drag["cur_y"] = float(y_root)
        drag["target_x"] = float(x_root)
        drag["target_y"] = float(y_root)

        ghost_pil = render_drag_ghost_pil(
            pack.thumbnail_path,
            skin_card_title(pack.name),
            width=DRAG_GHOST_W,
            height=DRAG_GHOST_H,
        )
        ghost = tk.Toplevel(self)
        ghost.withdraw()
        ghost.overrideredirect(True)
        try:
            ghost.attributes("-topmost", True)
            ghost.attributes("-alpha", 0.20)
        except Exception:
            pass
        try:
            ghost.configure(bg=_GHOST_TRANSPARENT_KEY)
            ghost.wm_attributes("-transparentcolor", _GHOST_TRANSPARENT_KEY)
        except Exception:
            ghost.configure(bg=BG_ROOT)

        photo = ImageTk.PhotoImage(ghost_pil, master=ghost)
        lbl = tk.Label(
            ghost,
            image=photo,
            bg=ghost.cget("bg"),
            borderwidth=0,
            highlightthickness=0,
        )
        lbl.pack()
        ghost.geometry(f"{DRAG_GHOST_W}x{DRAG_GHOST_H}+{x_root + 14}+{y_root + 14}")
        ghost.deiconify()

        drag["ghost"] = ghost
        drag["ghost_photo"] = photo

        if drag["source_adapter_id"] is None:
            self.status_label.configure(
                text=f"正在拖动「{skin_card_title(pack.name)}」→ 拖至左侧任意角色格即可绑定",
                text_color=TAG_HERO_TEXT,
            )
        else:
            self.pool_return_pill.grid(row=0, column=1, sticky="w", padx=(10, 0))
            self.skin_hint_label.grid_forget()
            self._color_anim.animate(
                self.skin_panel, "border_color", BORDER_SUBTLE, "#3B629B", duration_ms=130
            )
            self.status_label.configure(
                text=f"正在拖动「{skin_card_title(pack.name)}」→ 拖回右侧皮肤库取消绑定，或拖至其他角色格换位",
                text_color=TAG_HERO_TEXT,
            )

        self._ensure_drag_tick()

    def _on_drag_motion(self, event) -> None:
        drag = self._drag
        if drag is None or self.busy:
            return
        x_root = int(event.x_root)
        y_root = int(event.y_root)

        if not drag["active"]:
            if math.hypot(x_root - drag["start_x"], y_root - drag["start_y"]) < _DRAG_THRESHOLD_PX:
                return
            self._activate_drag(x_root, y_root)
            if self._drag is None or not self._drag["active"]:
                return

        drag["target_x"] = float(x_root)
        drag["target_y"] = float(y_root)
        target = self._hit_test_drop_target(x_root, y_root, drag["source_adapter_id"])
        self._apply_drag_hover_target(target)

    def _ensure_drag_tick(self) -> None:
        if self._drag_tick_job is None:
            self._drag_tick_job = self.after(FRAME_MS, self._tick_drag_loop)

    def _stop_drag_tick(self) -> None:
        if self._drag_tick_job is not None:
            try:
                self.after_cancel(self._drag_tick_job)
            except Exception:
                pass
            self._drag_tick_job = None

    def _tick_drag_loop(self) -> None:
        """60fps spring-damped ghost glide, smooth fade-in, and edge auto-scroll."""
        self._drag_tick_job = None
        drag = self._drag
        if drag is None or not drag.get("active") or not self.winfo_exists():
            return

        ghost = drag.get("ghost")
        if ghost is not None and ghost.winfo_exists():
            # Smooth spring-damped glide toward pointer
            drag["cur_x"] += (drag["target_x"] - drag["cur_x"]) * 0.48
            drag["cur_y"] += (drag["target_y"] - drag["cur_y"]) * 0.48
            gx = int(round(drag["cur_x"])) + 14
            gy = int(round(drag["cur_y"])) + 14
            try:
                ghost.geometry(f"+{gx}+{gy}")
            except Exception:
                pass
            # Smooth alpha fade-in to 0.92
            if drag["alpha"] < 0.92:
                drag["alpha"] = min(0.92, drag["alpha"] + 0.14)
                try:
                    ghost.attributes("-alpha", drag["alpha"])
                except Exception:
                    pass

        # Gentle edge auto-scroll inside hero_scroll when dragging near top/bottom
        now = time.perf_counter()
        if now - drag["last_autoscroll"] >= 0.045:
            try:
                px, py = self.winfo_pointerxy()
                canvas = getattr(self.hero_scroll, "_parent_canvas", None)
                if canvas is not None and self._point_in_widget(canvas, px, py):
                    cy = canvas.winfo_rooty()
                    ch = canvas.winfo_height()
                    edge = 34
                    top, bottom = canvas.yview()
                    if bottom - top < 0.999:
                        if py < cy + edge:
                            canvas.yview_moveto(max(0.0, top - 0.028))
                            drag["last_autoscroll"] = now
                        elif py > cy + ch - edge:
                            canvas.yview_moveto(min(1.0 - (bottom - top), top + 0.028))
                            drag["last_autoscroll"] = now
            except Exception:
                pass

        self._drag_tick_job = self.after(FRAME_MS, self._tick_drag_loop)

    def _animate_ghost_fly(
        self,
        ghost: tk.Toplevel,
        photo,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        start_alpha: float,
        *,
        duration_ms: int = 135,
    ) -> None:
        """Smoothly glide & fade out the drag ghost into a target slot or back to origin."""
        t0 = time.perf_counter()
        dur = max(0.03, duration_ms / 1000.0)
        # Keep strong reference to PhotoImage until destroyed
        ghost._fly_photo_ref = photo  # type: ignore[attr-defined]
        entry: list = [ghost, None]

        def _step() -> None:
            try:
                if not ghost.winfo_exists() or not self.winfo_exists():
                    return
            except Exception:
                return
            raw_t = (time.perf_counter() - t0) / dur
            if raw_t >= 1.0:
                self._ghost_fly_jobs = [item for item in self._ghost_fly_jobs if item[0] is not ghost]
                try:
                    ghost.destroy()
                except Exception:
                    pass
                return
            e = ease_out_cubic(raw_t)
            nx = int(round(start_x + (end_x - start_x) * e))
            ny = int(round(start_y + (end_y - start_y) * e))
            na = max(0.0, start_alpha * (1.0 - e))
            try:
                ghost.geometry(f"+{nx}+{ny}")
                ghost.attributes("-alpha", na)
            except Exception:
                pass
            job = self.after(FRAME_MS, _step)
            entry[1] = job

        job = self.after(FRAME_MS, _step)
        entry[1] = job
        self._ghost_fly_jobs.append((ghost, job))

    def _point_in_widget(self, widget, x_root: int, y_root: int) -> bool:
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return False
            rx = widget.winfo_rootx()
            ry = widget.winfo_rooty()
            rw = widget.winfo_width()
            rh = widget.winfo_height()
            return rx <= x_root <= rx + rw and ry <= y_root <= ry + rh
        except Exception:
            return False

    def _hit_test_drop_target(
        self,
        x_root: int,
        y_root: int,
        source_adapter_id: str | None,
    ) -> tuple[str, str | None] | None:
        viewport = getattr(self.hero_scroll, "_parent_canvas", self.hero_scroll)
        if self._point_in_widget(viewport, x_root, y_root):
            for adapter_id, ui in self._hero_card_ui.items():
                if self._point_in_widget(ui["card"], x_root, y_root):
                    if adapter_id != source_adapter_id:
                        return ("hero", adapter_id)
                    return None

        if source_adapter_id is not None and self._point_in_widget(self.skin_panel, x_root, y_root):
            return ("pool", None)

        return None

    def _apply_drag_hover_target(self, new_target: tuple[str, str | None] | None) -> None:
        drag = self._drag
        if drag is None:
            return
        prev_target = drag.get("hover_target")
        if new_target == prev_target:
            return

        if prev_target is not None:
            kind, aid = prev_target
            if kind == "hero" and aid is not None:
                self._set_hero_drop_highlight(aid, False)
            elif kind == "pool":
                rest = "#3B629B" if drag["source_adapter_id"] else BORDER_SUBTLE
                self._color_anim.animate(
                    self.skin_panel, "border_color", BORDER_ACCENT, rest, duration_ms=110
                )
                self.skin_panel.configure(border_width=1)
                self.pool_return_pill.configure(fg_color=TAG_HERO_BG, text_color=TAG_HERO_TEXT)

        drag["hover_target"] = new_target

        if new_target is not None:
            kind, aid = new_target
            if kind == "hero" and aid is not None:
                self._set_hero_drop_highlight(aid, True)
            elif kind == "pool":
                self.skin_panel.configure(border_width=2)
                self._color_anim.animate(
                    self.skin_panel, "border_color", "#3B629B", BORDER_ACCENT, duration_ms=110
                )
                self.pool_return_pill.configure(fg_color=ACCENT_BLUE, text_color="#FFFFFF")

    def _cleanup_drag_visuals(
        self,
        *,
        animate_ghost_to: tuple[float, float] | None = None,
    ) -> None:
        self._stop_drag_tick()
        drag = self._drag
        if drag is None:
            return
        ghost = drag.get("ghost")
        photo = drag.get("ghost_photo")
        if ghost is not None:
            try:
                if ghost.winfo_exists():
                    if animate_ghost_to is not None:
                        self._animate_ghost_fly(
                            ghost,
                            photo,
                            drag["cur_x"] + 14,
                            drag["cur_y"] + 14,
                            animate_ghost_to[0],
                            animate_ghost_to[1],
                            drag.get("alpha", 0.90),
                        )
                    else:
                        ghost.destroy()
            except Exception:
                pass
        for adapter_id in list(self._hero_card_ui.keys()):
            self._set_hero_drop_highlight(adapter_id, False)
        self._color_anim.animate(
            self.skin_panel, "border_color", "#3B629B", BORDER_SUBTLE, duration_ms=130
        )
        self.skin_panel.configure(border_width=1)
        self.pool_return_pill.grid_forget()
        self.skin_hint_label.grid(row=0, column=1, sticky="w", padx=(10, 0))

    def _cancel_drag(self, *, animate: bool = True) -> None:
        if self._drag is None:
            return
        was_active = bool(self._drag.get("active"))
        fly_to = (
            (self._drag["start_x"] - DRAG_GHOST_W * 0.4, self._drag["start_y"] - DRAG_GHOST_H * 0.4)
            if (was_active and animate)
            else None
        )
        self._cleanup_drag_visuals(animate_ghost_to=fly_to)
        self._drag = None
        if was_active:
            self.status_label.configure(text="已取消拖动", text_color=TEXT_SECONDARY)

    def _on_drag_release(self, event) -> None:
        drag = self._drag
        if drag is None:
            return
        was_active = bool(drag.get("active"))
        pack_id = drag["pack_id"]
        source_adapter_id = drag["source_adapter_id"]
        target = (
            self._hit_test_drop_target(int(event.x_root), int(event.y_root), source_adapter_id)
            if was_active
            else None
        )

        # Compute crisp snap destination for ghost fly-out animation
        fly_to: tuple[float, float] | None = None
        if was_active:
            if target is not None and target[0] == "hero" and target[1] is not None:
                ui = self._hero_card_ui.get(target[1])
                if ui is not None:
                    slot = ui["slot_frame"]
                    try:
                        fly_to = (
                            slot.winfo_rootx() + slot.winfo_width() * 0.5 - DRAG_GHOST_W * 0.5,
                            slot.winfo_rooty() + slot.winfo_height() * 0.5 - DRAG_GHOST_H * 0.5,
                        )
                    except Exception:
                        fly_to = None
            elif target is not None and target[0] == "pool":
                fly_to = (float(event.x_root) - DRAG_GHOST_W * 0.4, float(event.y_root) - DRAG_GHOST_H * 0.4)
            else:
                fly_to = (
                    drag["start_x"] - DRAG_GHOST_W * 0.4,
                    drag["start_y"] - DRAG_GHOST_H * 0.4,
                )

        self._cleanup_drag_visuals(animate_ghost_to=fly_to)
        self._drag = None

        if not was_active or self.busy:
            return

        if target is not None:
            kind, target_adapter_id = target
            if kind == "hero" and target_adapter_id is not None:
                self._assign_pack_to_hero(pack_id, target_adapter_id)
                return
            if kind == "pool" and source_adapter_id is not None:
                self._unassign_pack(pack_id)
                return

        self.status_label.configure(text="就绪", text_color=TEXT_SECONDARY)

    # ---- Assignment Operations (Drag & Context Menu) ---------------------

    def _assign_pack_to_hero(self, pack_id: str, adapter_id: str) -> None:
        """Bind a skin pack to a hero slot, returning any displaced skin smoothly to the right pool."""
        if self.busy:
            return
        pack = self._pack_by_id(pack_id)
        hero_opt = self._hero_by_adapter.get(adapter_id)
        if pack is None or hero_opt is None:
            return
        if pack.assigned_adapter_id == adapter_id:
            return

        old_occupant = self._assigned_pack_for_adapter(adapter_id)
        old_adapter_of_pack = pack.assigned_adapter_id
        try:
            replaced_name = self.service.assign_pack(pack_id, adapter_id, allow_replace=True)
        except Exception as err:
            messagebox.showerror("绑定失败", translate_runtime_warning(str(err)), parent=self)
            return

        updated: list[PackInfo] = []
        for p in self.packs:
            if p.pack_id == pack_id:
                updated.append(
                    replace(
                        p,
                        assigned_adapter_id=adapter_id,
                        assigned_hero=hero_opt.hero,
                        assigned_hero_display=hero_opt.display_name,
                    )
                )
            elif old_occupant is not None and p.pack_id == old_occupant.pack_id:
                updated.append(
                    replace(
                        p,
                        assigned_adapter_id=None,
                        assigned_hero=None,
                        assigned_hero_display=None,
                    )
                )
            else:
                updated.append(p)
        self.packs = updated

        self._render_all_hero_slots()
        self._pulse_hero_slot(adapter_id)
        displaced_ids = {old_occupant.pack_id} if old_occupant is not None else None
        self._sync_skin_grid(highlight_pack_ids=displaced_ids)
        self._update_buttons()

        hero_short = short_hero_label(hero_opt.display_name)
        skin_short = skin_card_title(pack.name)
        if replaced_name:
            old_short = skin_card_title(replaced_name)
            self.status_label.configure(
                text=f"已替换：{hero_short} ← {skin_short}（「{old_short}」已退回皮肤库，点击「一键安装」生效）",
                text_color=TAG_HERO_TEXT,
            )
        elif old_adapter_of_pack is not None:
            self.status_label.configure(
                text=f"已移位：{hero_short} ← {skin_short}（点击「一键安装」生效）",
                text_color=TAG_WARN_TEXT if pack.deployed else TAG_HERO_TEXT,
            )
        else:
            self.status_label.configure(
                text=f"已绑定：{hero_short} ← {skin_short}（点击「一键安装」生效）",
                text_color=TAG_HERO_TEXT,
            )

    def _unassign_pack(self, pack_id: str) -> None:
        """Unbind a skin pack from its hero slot and smoothly return it to the right skin pool."""
        if self.busy:
            return
        pack = self._pack_by_id(pack_id)
        if pack is None or pack.assigned_adapter_id is None:
            return
        try:
            self.service.assign_pack(pack_id, None)
        except Exception as err:
            messagebox.showerror("取消绑定失败", translate_runtime_warning(str(err)), parent=self)
            return

        self.packs = [
            replace(
                p,
                assigned_adapter_id=None,
                assigned_hero=None,
                assigned_hero_display=None,
            )
            if p.pack_id == pack_id
            else p
            for p in self.packs
        ]
        self._render_all_hero_slots()
        self._sync_skin_grid(highlight_pack_ids={pack_id})
        self._update_buttons()

        skin_short = skin_card_title(pack.name)
        if pack.deployed:
            self.status_label.configure(
                text=f"已取消「{skin_short}」的角色绑定（需点击「一键安装」或「一键还原」才会生效）",
                text_color=TAG_WARN_TEXT,
            )
        else:
            self.status_label.configure(
                text=f"已将「{skin_short}」放回皮肤库",
                text_color=TEXT_SECONDARY,
            )

    # ---- Right-Click Context Menu ----------------------------------------

    def _dismiss_context_menu(self) -> None:
        if self._active_menu is not None:
            try:
                self._active_menu.unpost()
                self._active_menu.destroy()
            except Exception:
                pass
            self._active_menu = None

    def _build_skin_context_menu(self, pack: PackInfo) -> tk.Menu:
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=ACCENT_BLUE,
            activeforeground="#FFFFFF",
            disabledforeground=TEXT_MUTED,
            bd=1,
            relief="solid",
            font=(FONT_FAMILY, 10),
        )
        menu.add_command(
            label=f"  {truncate_display_text(skin_card_title(pack.name), 22)}",
            state="disabled",
        )
        menu.add_separator()
        menu.add_command(
            label="  设置（立绘 / 语音）",
            command=lambda pid=pack.pack_id: (
                self._open_settings_dialog(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        menu.add_command(
            label="  导出皮肤包 (.zip)",
            command=lambda pid=pack.pack_id: (
                self._export_pack(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        if pack.assigned_adapter_id is not None:
            menu.add_command(
                label="  取消角色绑定",
                command=lambda pid=pack.pack_id: self._unassign_pack(pid),
            )
        menu.add_separator()
        menu.add_command(
            label="  删除皮肤",
            foreground=DANGER_TEXT,
            activebackground=DANGER_HOVER,
            activeforeground=DANGER_TEXT,
            command=lambda pid=pack.pack_id: (
                self._delete_pack(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        return menu

    def _show_pack_context_menu(self, event, pack_id: str) -> None:
        if self.busy:
            return
        self._cancel_drag(animate=False)
        self._dismiss_context_menu()
        pack = self._pack_by_id(pack_id)
        if pack is None:
            return
        menu = self._build_skin_context_menu(pack)
        self._active_menu = menu
        try:
            menu.tk_popup(int(event.x_root), int(event.y_root))
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _on_hero_slot_right_click(self, event, adapter_id: str) -> None:
        ui = self._hero_card_ui.get(adapter_id)
        pack_id = ui.get("pack_id") if ui else None
        if pack_id:
            self._show_pack_context_menu(event, pack_id)

    # ---- Button States & Background Runner -------------------------------

    def _update_buttons(self) -> None:
        assigned_count = sum(1 for p in self.packs if p.enabled)
        game_ok = bool(self.game_status and self.game_status.found)
        deployed = bool(self.game_status and self.game_status.deployed)

        state_normal = "disabled" if self.busy else "normal"
        self.btn_browse_game.configure(state=state_normal)
        self.btn_refresh.configure(
            state="disabled" if (self.busy or self._refreshing) else "normal"
        )
        self.btn_open_data.configure(state=state_normal)
        self.btn_check_update.configure(
            state="disabled" if (self.busy or self._checking_update) else "normal"
        )
        self.pvp_player_only_switch.configure(state=state_normal)

        deploy_label = f"一键安装 ({assigned_count})" if assigned_count > 0 else "一键安装"
        self.btn_deploy.configure(
            text=deploy_label,
            state="normal" if (not self.busy and game_ok and assigned_count > 0) else "disabled",
        )
        self.btn_undeploy.configure(
            state="normal" if (not self.busy and (deployed or assigned_count > 0)) else "disabled"
        )
        self._sync_select_mode_controls()

    def _run_async(
        self,
        status_text: str,
        worker,
        on_success,
        *,
        show_spinner: bool = False,
        spinner_title: str | None = None,
        spinner_subtitle: str = "请稍候，请勿关闭窗口",
    ) -> None:
        if self.busy:
            return
        self._cancel_drag(animate=False)
        self._dismiss_context_menu()
        self.busy = True
        self.status_label.configure(text=status_text, text_color=TEXT_PRIMARY)
        self.progress.grid(row=0, column=1, padx=(0, 12), sticky="e")
        self.progress.start()
        if show_spinner:
            self.loading_overlay.show(spinner_title or status_text, spinner_subtitle)
        self._update_buttons()

        def _thread_target() -> None:
            try:
                result = worker()
            except Exception as exc:
                tb = traceback.format_exc()
                try:
                    self.after(0, lambda e=exc, t=tb: self._finish_error(e, t))
                except RuntimeError:
                    get_logger().error("后台任务失败: %s\n%s", exc, tb)
            else:
                try:
                    self.after(0, lambda r=result: self._finish_ok(r, on_success))
                except RuntimeError:
                    pass

        threading.Thread(target=_thread_target, daemon=True).start()

    def _stop_busy(self) -> None:
        self.busy = False
        self.loading_overlay.hide()
        self.progress.stop()
        self.progress.grid_forget()
        self._set_file_drop_hover(False)
        self.refresh_all()

    def _finish_ok(self, result, on_success) -> None:
        self._stop_busy()
        on_success(result)

    def _finish_error(self, error: Exception, tb: str) -> None:
        get_logger().error("操作失败: %s\n%s", error, tb)
        self._stop_busy()
        friendly = translate_runtime_warning(str(error))
        self.status_label.configure(text=f"失败：{friendly}", text_color=DANGER_TEXT)
        messagebox.showerror(
            "操作失败",
            f"{friendly}\n\n详细日志：{app_log_path()}",
            parent=self,
        )

    # ---- User Actions ----------------------------------------------------

    def _open_data_dir(self) -> None:
        folder = self.service.data_directory()
        if os.name == "nt":
            os.startfile(str(folder))

    def _on_pvp_player_only_toggled(self) -> None:
        if self.busy:
            self.pvp_player_only_var.set(self.service.pvp_player_only)
            return
        enabled = bool(self.pvp_player_only_var.get())
        self.service.set_pvp_player_only(enabled)
        deployed = bool(self.game_status and self.game_status.deployed)
        if enabled:
            self.status_label.configure(
                text="已开启：PvP 开战仅己方显示 Mod 皮肤（需重新点击「一键安装」生效）",
                text_color=TAG_WARN_TEXT if deployed else TAG_HERO_TEXT,
            )
        else:
            self.status_label.configure(
                text="已关闭：PvP 开战双方同皮肤均显示 Mod（需重新点击「一键安装」生效）",
                text_color=TAG_WARN_TEXT if deployed else TEXT_SECONDARY,
            )

    def _choose_game_dir(self) -> None:
        if self.busy:
            return
        initial = (
            str(self.game_status.game_dir)
            if (self.game_status and self.game_status.game_dir)
            else None
        )
        selected = filedialog.askdirectory(
            parent=self,
            title="选择《The Bazaar》安装目录",
            initialdir=initial,
        )
        if not selected:
            return
        try:
            self.service.set_game_dir(Path(selected))
        except Exception as err:
            messagebox.showerror("无效目录", translate_runtime_warning(str(err)), parent=self)
            return
        self.status_label.configure(text="已更新游戏目录", text_color=TEXT_SECONDARY)
        self.refresh_async()

    def _select_zip_files(self) -> None:
        if self.busy:
            return
        paths = filedialog.askopenfilenames(
            parent=self,
            title="选择皮肤包 ZIP",
            filetypes=(("皮肤包 ZIP", "*.zip"), ("所有文件", "*.*")),
        )
        if paths:
            self._import_paths([Path(p) for p in paths])

    def _on_drop_files(self, event) -> None:
        self._set_file_drop_hover(False)
        if self.busy:
            return
        raw_items = self.tk.splitlist(event.data)
        zip_paths = [
            Path(item) for item in raw_items if str(item).lower().endswith(".zip")
        ]
        if not zip_paths:
            messagebox.showwarning("格式不支持", "请拖入 .zip 格式的皮肤包。", parent=self)
            return
        self._import_paths(zip_paths)

    def _ask_duplicate_import_action(self, existing_matches: list[str]) -> bool | None:
        """Ask user whether to preserve original settings when importing duplicate same-name packs.

        Returns:
            True  -> overwrite & preserve existing user settings
            False -> overwrite & reset to the new ZIP's default settings
            None  -> cancel import
        """
        result: dict[str, bool | None] = {"preserve": None}

        dlg = ctk.CTkToplevel(self)
        dlg.title("发现同名皮肤包")
        dlg.geometry("520x360")
        dlg.minsize(460, 320)
        dlg.configure(fg_color=BG_ROOT)
        dlg.transient(self)
        dlg.grab_set()
        apply_window_icon(dlg)

        dlg.grid_columnconfigure(0, weight=1)
        dlg.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            dlg,
            text=f"检测到以下 {len(existing_matches)} 个同名皮肤包已存在于本地：",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 8))

        list_card = ctk.CTkFrame(
            dlg,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        list_card.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(0, weight=1)

        box = ctk.CTkTextbox(
            list_card,
            font=(FONT_FAMILY, 12),
            fg_color="transparent",
            text_color=TEXT_PRIMARY,
            wrap="word",
            border_width=0,
        )
        box.grid(row=0, column=0, sticky="nsew", padx=10, pady=8)
        box.insert("1.0", "\n".join(existing_matches))
        box.configure(state="disabled")

        ctk.CTkLabel(
            dlg,
            text="覆盖导入时，是否保留原皮肤的自定义设置（立绘坐标、5 场景偏移、头像与自定义语音）？",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            wraplength=475,
            justify="left",
        ).grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 14))

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        btn_row.grid_columnconfigure(0, weight=1)

        def _choose(val: bool | None) -> None:
            result["preserve"] = val
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", lambda: _choose(None))

        ctk.CTkButton(
            btn_row,
            text="取消",
            width=76,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=9,
            command=lambda: _choose(None),
        ).grid(row=0, column=0, sticky="w")

        right_btns = ctk.CTkFrame(btn_row, fg_color="transparent")
        right_btns.grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            right_btns,
            text="使用新包默认设置",
            width=136,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=9,
            command=lambda: _choose(False),
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_btns,
            text="保留原皮肤设置",
            width=126,
            height=34,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=9,
            command=lambda: _choose(True),
        ).pack(side="left")

        dlg.lift()
        dlg.focus_force()
        self.wait_window(dlg)
        return result["preserve"]

    def _import_paths(self, archives: list[Path]) -> None:
        existing_matches: list[str] = []
        for archive in archives:
            try:
                match = self.service.inspect_zip_existing_pack(archive)
            except Exception:
                match = None
            if match is not None:
                _pid, existing_name = match
                existing_matches.append(f"• {existing_name}（{archive.name}）")

        preserve_settings = True
        if existing_matches:
            choice = self._ask_duplicate_import_action(existing_matches)
            if choice is None:
                return
            preserve_settings = choice

        total_archives = len(archives)

        def _worker() -> tuple[list[PackInfo], list[str]]:
            imported: list[PackInfo] = []
            errors: list[str] = []
            for idx, archive in enumerate(archives, start=1):
                try:
                    self.after(
                        0,
                        lambda i=idx, n=total_archives, fn=archive.name: self.loading_overlay.update_text(
                            f"正在导入皮肤包 ({i} / {n})…",
                            truncate_display_text(fn, 30),
                        ),
                    )
                except RuntimeError:
                    pass
                try:
                    info, _ = self.service.import_zip(
                        archive,
                        auto_assign=False,
                        preserve_user_settings=preserve_settings,
                    )
                    imported.append(info)
                except Exception as exc:
                    get_logger().error("导入皮肤包失败 (%s): %s", archive.name, exc, exc_info=True)
                    errors.append(f"{archive.name}：{translate_runtime_warning(str(exc))}")
            if imported:
                try:
                    self.after(
                        0,
                        lambda: self.loading_overlay.update_text(
                            "正在生成皮肤卡片预览…",
                            "即将完成，请稍候",
                        ),
                    )
                except RuntimeError:
                    pass
                self._prewarm_tile_cores(imported)
            return imported, errors

        def _done(res: tuple[list[PackInfo], list[str]]) -> None:
            imported, errors = res
            if imported:
                names = "、".join(skin_card_title(info.name) for info in imported)
                any_deployed_dirty = any(p.deployed for p in imported)
                setting_note = "原有设置已保留" if preserve_settings else "已采用新包默认设置"
                if any_deployed_dirty:
                    self.status_label.configure(
                        text=f"已更新：{names}（{setting_note}，请重新点击「一键安装」生效）",
                        text_color=TAG_WARN_TEXT,
                    )
                elif existing_matches:
                    self.status_label.configure(
                        text=f"已覆盖导入：{names}（{setting_note}）",
                        text_color=TAG_DEPLOYED_TEXT,
                    )
                else:
                    self.status_label.configure(
                        text=f"已导入：{names}，可拖动至左侧角色格进行绑定",
                        text_color=TAG_DEPLOYED_TEXT,
                    )
                for info in imported:
                    lbl = self._skin_tile_widgets.get(info.pack_id)
                    frames = self._skin_tile_frames_by_id.get(info.pack_id)
                    if lbl is not None and frames:
                        self._hover_anim.pulse(lbl, frames)
            if errors:
                messagebox.showerror("导入失败", "\n\n".join(errors), parent=self)

        self._run_async(
            f"正在导入 {total_archives} 个皮肤包…",
            _worker,
            _done,
            show_spinner=True,
            spinner_title=f"正在导入皮肤包 (1 / {total_archives})…",
            spinner_subtitle=truncate_display_text(archives[0].name, 30),
        )

    def _open_settings_dialog(self, pack: PackInfo) -> None:
        if self.busy:
            return
        try:
            placement = self.service.get_skin_placement(pack.pack_id)
            voice_data = self.service.get_skin_voices(pack.pack_id)
        except Exception as err:
            get_logger().error("打开设置窗口失败 (%s): %s", pack.pack_id, err, exc_info=True)
            messagebox.showerror("无法打开设置窗口", translate_runtime_warning(str(err)), parent=self)
            return
        has_visual = bool(
            placement["has_spine"] or placement["has_portrait"] or placement["has_standing"]
        )
        has_voices = bool(voice_data.get("voices"))
        if not (has_visual or has_voices):
            messagebox.showinfo("提示", "该皮肤包暂无可调整的立绘、头像或语音资源。", parent=self)
            return

        def _on_saved() -> None:
            skin_short = skin_card_title(pack.name)
            if pack.deployed:
                self.status_label.configure(
                    text=f"已保存「{skin_short}」的皮肤设置（请重新点击「一键安装」生效）",
                    text_color=TAG_WARN_TEXT,
                )
            else:
                self.status_label.configure(
                    text=f"已保存「{skin_short}」的皮肤设置，点击「一键安装」生效",
                    text_color=TAG_DEPLOYED_TEXT,
                )
            self.refresh_all()

        SkinSettingsDialog(
            self,
            self.service,
            pack,
            placement,
            voice_data,
            on_saved=_on_saved,
        )

    def _export_pack(self, pack: PackInfo) -> None:
        if self.busy:
            return
        safe_name = re.sub(r'[<>:"/\\|?*]+', " ", pack.name).strip() or pack.pack_id
        dest = filedialog.asksaveasfilename(
            parent=self,
            title="导出皮肤包 ZIP",
            defaultextension=".zip",
            initialfile=f"{safe_name}.zip",
            filetypes=[("皮肤包 ZIP", "*.zip")],
        )
        if not dest:
            return
        dest_path = Path(dest)

        def _done(exported: Path) -> None:
            self.status_label.configure(
                text=f"已导出：{exported.name}",
                text_color=TAG_DEPLOYED_TEXT,
            )
            messagebox.showinfo(
                "导出成功",
                f"已将当前配置固化导出为皮肤包：\n{exported}",
                parent=self,
            )

        self._run_async(
            f"正在导出「{skin_card_title(pack.name)}」…",
            lambda pid=pack.pack_id, dst=dest_path: self.service.export_pack_zip(pid, dst),
            _done,
        )

    def _delete_pack(self, pack: PackInfo) -> None:
        if self.busy:
            return
        extra = "\n该皮肤当前已安装，删除后请重新点击「一键安装」或「一键还原」。" if pack.deployed else ""
        if not messagebox.askyesno(
            "删除皮肤包",
            f"确定删除「{pack.name}」？{extra}",
            parent=self,
        ):
            return
        self.service.delete_pack(pack.pack_id)
        self.status_label.configure(
            text=f"已删除：{skin_card_title(pack.name)}",
            text_color=TEXT_SECONDARY,
        )
        self.refresh_all()

    def _deploy_clicked(self) -> None:
        if self.busy:
            return
        target_packs = self._assigned_packs_ordered()
        if not target_packs:
            messagebox.showinfo("提示", "请先将右侧皮肤拖动至左侧角色格完成绑定。", parent=self)
            return
        self._confirm_and_deploy(target_packs)

    def _confirm_and_deploy(self, target_packs: list[PackInfo]) -> None:
        status = self.service.get_game_status()
        if not status.found:
            messagebox.showerror("未找到游戏", "请先选择游戏目录。", parent=self)
            return

        summary_lines = [
            f"• {p.assigned_hero_display}  ←  {p.name}"
            for p in target_packs
        ]
        notes = []
        if self.service.pvp_player_only:
            notes.append("PvP 仅己方显示：已开启（同皮肤对手显示原版动态立绘）。")
        if not status.bepinex_ready:
            notes.append("首次安装将自动配置 BepInEx 5.4.23.5。")
        if status.external_manager_conflict:
            notes.append("警告：检测到其他管理器插件，可能与原备份冲突。")
        if status.game_update_detected:
            notes.append("提示：检测到游戏版本已更新，本次安装将按最新游戏文件重新构建。")

        header_line = f"确认关闭游戏并一键安装左侧已绑定的 {len(target_packs)} 套皮肤？"
        confirm_msg = f"{header_line}\n\n" + "\n".join(summary_lines)
        if notes:
            confirm_msg += "\n\n" + "\n".join(notes)

        if not messagebox.askyesno("一键安装皮肤", confirm_msg, parent=self):
            return

        pack_ids = [p.pack_id for p in target_packs]

        def _done(result: DeployResult) -> None:
            names = "\n".join(f"• {item}" for item in result.deployed_packs)
            msg = f"安装完成：\n\n{names}"
            has_important_warn = any(
                ("验证游戏文件的完整性" in w) or ("动态 Spine" in w) or ("回退" in w)
                for w in (result.warnings or [])
            )
            if result.warnings:
                label = "重要提示" if has_important_warn else "兼容提示"
                msg += f"\n\n{label} ({len(result.warnings)})：\n" + "\n".join(
                    f"- {w}" for w in result.warnings[:8]
                )
            if has_important_warn:
                self.status_label.configure(
                    text=f"已安装 {len(result.deployed_packs)} 套皮肤（含重要提示，请查看弹窗）",
                    text_color=TAG_WARN_TEXT,
                )
                messagebox.showwarning("安装完成（含重要提示）", msg, parent=self)
            else:
                self.status_label.configure(
                    text=f"已安装 {len(result.deployed_packs)} 套皮肤",
                    text_color=TAG_DEPLOYED_TEXT,
                )
                messagebox.showinfo("安装完成", msg, parent=self)

        self._run_async(
            f"正在安装 {len(pack_ids)} 套皮肤…",
            lambda ids=pack_ids: self.service.deploy_packs(ids),
            _done,
            show_spinner=True,
            spinner_title=f"正在一键安装 {len(pack_ids)} 套皮肤…",
            spinner_subtitle="正在写入游戏资源与运行配置，请勿关闭窗口",
        )

    def _undeploy_clicked(self) -> None:
        if self.busy:
            return
        deployed = bool(self.game_status and self.game_status.deployed)
        prev_assigned_ids = {p.pack_id for p in self._assigned_packs_ordered()}
        if deployed:
            prompt = (
                "确认关闭游戏并恢复原版文件？\n\n"
                "同时会将左侧已绑定的皮肤全部脱下移回右侧皮肤库（本地皮肤包会保留）。"
            )
        else:
            prompt = "当前尚未写入游戏文件，是否将左侧已绑定的皮肤全部脱下移回右侧皮肤库？"
        if not messagebox.askyesno("一键还原", prompt, parent=self):
            return

        def _done(_removed: list[str]) -> None:
            if prev_assigned_ids:
                self._sync_skin_grid(highlight_pack_ids=prev_assigned_ids)
            if deployed:
                self.status_label.configure(
                    text="已还原为游戏原版，左侧皮肤已全部移回右侧皮肤库",
                    text_color=TAG_DEPLOYED_TEXT,
                )
                messagebox.showinfo(
                    "还原完成",
                    "游戏已恢复为原版状态，左侧绑定的皮肤已全部脱下移回右侧皮肤库。",
                    parent=self,
                )
            else:
                self.status_label.configure(
                    text="已将左侧皮肤全部脱下移回右侧皮肤库",
                    text_color=TAG_DEPLOYED_TEXT,
                )

        self._run_async(
            "正在还原原版…" if deployed else "正在取消左侧皮肤绑定…",
            self.service.undeploy_all,
            _done,
        )

    # ---- GitHub Auto-Update ----------------------------------------------

    def _run_startup_cleanup(self) -> None:
        self._startup_cleanup_job = None
        if not self.winfo_exists():
            return
        try:
            report = cleanup_redundant_installers()
        except Exception as exc:
            get_logger().info("启动清理旧安装包跳过: %s", exc)
            return
        if report.removed_files:
            mb = report.freed_bytes / (1024 * 1024)
            cur = str(self.status_label.cget("text") or "")
            if cur in ("", "就绪") or cur.startswith("正在"):
                self.status_label.configure(
                    text=f"已自动清理 {len(report.removed_files)} 个冗余旧安装包（释放 {mb:.1f} MB）",
                    text_color=TEXT_SECONDARY,
                )

    def check_updates_async(
        self,
        *,
        silent: bool = False,
        prompt_on_update: bool | None = None,
    ) -> None:
        """Check GitHub Releases for a newer version in a background thread."""
        self._startup_update_job = None
        if self._checking_update:
            return
        should_prompt = (not silent) if prompt_on_update is None else bool(prompt_on_update)
        self._checking_update = True
        self._pending_update_result = None
        if not silent:
            self.btn_check_update.configure(text="检查中…", state="disabled")
            self.status_label.configure(text="正在连接 GitHub 检查更新…", text_color=TEXT_SECONDARY)

        def _worker() -> None:
            try:
                info = check_latest_release(current_version=APP_VERSION)
            except Exception as exc:
                get_logger().info("检查更新失败 (silent=%s): %s", silent, exc)
                self._pending_update_result = (silent, should_prompt, None, str(exc))
            else:
                self._pending_update_result = (silent, should_prompt, info, None)

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_update_poll()

    def _schedule_update_poll(self) -> None:
        if self._update_poll_job is not None:
            try:
                self.after_cancel(self._update_poll_job)
            except Exception:
                pass
        self._update_poll_job = self.after(120, self._poll_update_check)

    def _poll_update_check(self) -> None:
        self._update_poll_job = None
        if not self.winfo_exists():
            return
        pending = self._pending_update_result
        if pending is None:
            if self._checking_update:
                self._schedule_update_poll()
            return
        self._pending_update_result = None
        self._checking_update = False
        self.btn_check_update.configure(text="检查更新")
        self._update_buttons()

        silent, should_prompt, info, err = pending
        if err is not None or info is None:
            if not silent:
                self.status_label.configure(text="检查更新失败", text_color=TAG_WARN_TEXT)
                if messagebox.askyesno(
                    "检查更新失败",
                    f"{err or '无法连接 GitHub。'}\n\n是否使用浏览器打开 GitHub Releases 页面手动查看？",
                    parent=self,
                ):
                    try:
                        webbrowser.open(GITHUB_RELEASES_PAGE)
                    except Exception:
                        pass
            return

        if info.is_newer:
            self._available_update = info
            self.update_pill.configure(text=f"发现新版 {info.tag_name}")
            if not self.update_pill.winfo_manager():
                self.update_pill.pack(side="left", padx=(0, 8), before=self.deploy_badge)
            self.status_label.configure(
                text=f"发现新版本 {info.tag_name}",
                text_color=TAG_DEPLOYED_TEXT,
            )
            if should_prompt:
                self._show_update_dialog(info, startup_prompt=silent)
        else:
            if not silent:
                self.status_label.configure(
                    text=f"当前已是最新版本 (v{APP_VERSION})",
                    text_color=TAG_DEPLOYED_TEXT,
                )
                messagebox.showinfo(
                    "已是最新版本",
                    f"当前版本 v{APP_VERSION} 已是最新（GitHub 最新版本：{info.tag_name}）。",
                    parent=self,
                )

    def _show_update_dialog(
        self,
        info: ReleaseUpdateInfo,
        *,
        startup_prompt: bool = False,
    ) -> None:
        if self._update_dialog is not None:
            try:
                if self._update_dialog.winfo_exists():
                    self._update_dialog.lift()
                    self._update_dialog.focus_force()
                    return
            except Exception:
                pass
            self._update_dialog = None
        self._update_dialog = UpdateDialog(self, info, startup_prompt=startup_prompt)

    def _open_skin_store(self) -> None:
        if self._store_dialog is not None:
            try:
                if self._store_dialog.winfo_exists():
                    self._store_dialog.lift()
                    self._store_dialog.focus_force()
                    return
            except Exception:
                pass
            self._store_dialog = None
        self._store_dialog = SkinStoreDialog(
            self,
            self.service,
            on_skin_imported=self.refresh_async,
        )

    def _open_available_update(self) -> None:
        if self._available_update is not None:
            self._show_update_dialog(self._available_update, startup_prompt=False)
        else:
            self.check_updates_async(silent=False)

    def _export_diagnostics_clicked(self) -> None:
        if self.busy:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        default_name = f"bazaar-skin-diagnostics-{stamp}.zip"
        dest = filedialog.asksaveasfilename(
            parent=self,
            title="导出诊断日志包",
            defaultextension=".zip",
            initialfile=default_name,
            filetypes=[("ZIP 压缩包", "*.zip")],
        )
        if not dest:
            return
        dest_path = Path(dest)

        def _done(saved: Path) -> None:
            self.status_label.configure(
                text=f"已导出诊断包：{saved.name}",
                text_color=TAG_DEPLOYED_TEXT,
            )
            if messagebox.askyesno(
                "诊断包导出完成",
                f"已将管理器日志、BepInEx 日志与运行配置打包至：\n{saved}\n\n是否打开所在文件夹？",
                parent=self,
            ):
                try:
                    os.startfile(str(saved.parent))
                except Exception:
                    pass

        self._run_async(
            "正在打包诊断日志…",
            lambda p=dest_path: self.service.export_diagnostics_zip(p),
            _done,
        )


def _run_self_check(output_file: Path | None = None) -> int:
    """Verify bundled resources, dependencies, and isolated service inside EXE."""
    import json
    import UnityPy  # noqa: F401
    from core.app_logging import get_logger as _get_logger  # noqa: F401
    from core.portrait_3d_generator import generate_3d_portrait_assets as _gen_3d  # noqa: F401
    from core.single_instance import SingleInstanceGuard as _SingleGuard  # noqa: F401
    from core.skin_store import fetch_skin_catalog as _fetch_store  # noqa: F401
    from core.spine_gl_renderer import SpineGLRenderer  # noqa: F401
    from core.spine_runtime import SpineSkeletonRuntime  # noqa: F401
    from core.updater import APP_VERSION as _AppVer  # noqa: F401
    from core.voice_catalog import VOICE_SLOT_ORDER  # noqa: F401
    from core.paths import (
        adapters_dir,
        audio_route_catalog_path,
        bepinex_archive_path,
        data_root,
        runtime_dll_path,
        spine_converter_path,
        spine_trigger_dll_path,
    )
    from ui.animations import ColorTransitionManager as _ColorAnim  # noqa: F401
    from ui.card_render import compose_framed_skin_tile as _RenderTile  # noqa: F401
    from ui.settings_dialog import SkinSettingsDialog as _Dlg  # noqa: F401
    from ui.skin_store_dialog import SkinStoreDialog as _StoreDlg  # noqa: F401
    from ui.theme import APP_TITLE as _Title  # noqa: F401
    from ui.update_dialog import UpdateDialog as _UpdDlg  # noqa: F401

    svc = LiteSkinService()
    report = {
        "ok": True,
        "app_version": _AppVer,
        "frozen": bool(getattr(sys, "frozen", False)),
        "adapters_count": len(svc.supported_adapters()),
        "hero_options": [o.display_name for o in svc.hero_options()],
        "runtime_dll": runtime_dll_path().is_file(),
        "spine_trigger_dll": spine_trigger_dll_path().is_file(),
        "bepinex_zip": bepinex_archive_path().is_file(),
        "spine_converter": spine_converter_path().is_file(),
        "audio_catalog": audio_route_catalog_path().is_file(),
        "app_icon": app_icon_path().is_file(),
        "adapters_dir": adapters_dir().is_dir(),
        "data_root": str(data_root()),
    }
    report["ok"] = (
        report["adapters_count"] == 8
        and report["runtime_dll"]
        and report["spine_trigger_dll"]
        and report["bepinex_zip"]
        and report["spine_converter"]
        and report["audio_catalog"]
        and report["app_icon"]
        and report["adapters_dir"]
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if output_file is not None:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0 if report["ok"] else 1


def _register_main_window_hwnd(app: BazaarSkinLiteApp, guard: SingleInstanceGuard) -> None:
    try:
        if not app.winfo_exists():
            return
        app.update_idletasks()
        frame_hex = app.wm_frame()
        hwnd = int(frame_hex, 16) if frame_hex else int(app.winfo_id())
        guard.register_window(hwnd)
    except Exception:
        pass


def main() -> int:
    if "--self-check" in sys.argv:
        idx = sys.argv.index("--self-check")
        out = Path(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else None
        return _run_self_check(out)

    guard: SingleInstanceGuard | None = None
    if os.environ.get("BAZAAR_SKIN_LITE_ALLOW_MULTI_INSTANCE") != "1":
        guard = SingleInstanceGuard()
        if not guard.acquire():
            guard.focus_existing_window(fallback_title=APP_TITLE)
            get_logger().info("检测到程序已在运行，已激活现有窗口并退出重复启动进程。")
            return 0
        set_active_guard(guard)

    get_logger().info("启动 %s v%s", APP_TITLE, APP_VERSION)
    try:
        app = BazaarSkinLiteApp()
        if guard is not None:
            app.after(60, lambda g=guard: _register_main_window_hwnd(app, g))
        app.mainloop()
    finally:
        release_active_instance()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
