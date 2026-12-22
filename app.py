#!/usr/bin/env python3
"""BazaarSkinLite - Smooth dark-mode drag-and-drop skin manager for The Bazaar."""

from __future__ import annotations

import math
import os
import queue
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
from PIL import Image, ImageDraw, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from core.app_logging import get_logger, translate_runtime_warning
from core.lite_service import (
    DeployResult,
    GameStatus,
    HeroOption,
    HeroSkinSlot,
    LiteSkinService,
    PackInfo,
)
from core.native_skins import base_hero_adapter_id, is_default_adapter_id
from core.paths import app_icon_path, app_log_path
from core.single_instance import (
    SingleInstanceGuard,
    release_active_instance,
    set_active_guard,
)
from core.skin_store import (
    StoreCatalog,
    StoreDownloadManager,
    count_outdated_local_skins,
    fetch_skin_catalog,
)
from core.updater import (
    APP_VERSION,
    BACKUP_NETDISK_CODE,
    BACKUP_NETDISK_URL,
    GITHUB_RELEASES_PAGE,
    PostUpdateNotice,
    ReleaseUpdateInfo,
    check_latest_release,
    cleanup_redundant_installers,
    consume_post_update_notice,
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
from ui.confirm_dialog import ask_scrollable_confirm, show_scrollable_result
from ui.drag_controller import DragControllerMixin
from ui.hero_roster_panel import (
    HeroRosterPanelMixin,
    slot_status_badge as _slot_status_badge,
)
from ui.native_skin_picker import NativeSkinPickerDialog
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
from ui.update_dialog import BackupNetdiskDialog, PostUpdateNoticeDialog, UpdateDialog

# Re-export for callers/tests importing from app
__all__ = [
    "BackupNetdiskDialog",
    "BazaarSkinLiteApp",
    "PostUpdateNoticeDialog",
    "SkinSettingsDialog",
    "SkinStoreDialog",
    "UpdateDialog",
    "main",
]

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
    if pack.deployed_adapter_ids:
        assigned_set = {s.casefold() for s in pack.assigned_adapter_ids}
        deployed_set = {s.casefold() for s in pack.deployed_adapter_ids}
        if assigned_set != deployed_set:
            return "槽位已变更 · 需重新安装"
    elif pack.assigned_hero_display != pack.deployed_hero_display:
        return "角色已变更 · 需重新安装"
    if pack.settings_dirty:
        return "设置已更新 · 需重新安装"
    return None


def _tile_status_badge(pack: PackInfo) -> tuple[str, str, str] | None:
    """Return compact corner pill (text, bg, fg) for a skin tile."""
    n_slots = len(pack.assigned_adapter_ids)
    if _reinstall_badge_text(pack):
        return ("需重装", TAG_WARN_BG, TAG_WARN_TEXT)
    if pack.deployed:
        if n_slots >= 2:
            return (f"已装·{n_slots}槽", TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)
        return ("已安装", TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)
    if n_slots >= 2:
        return (f"已绑 {n_slots} 槽", TAG_HERO_BG, TAG_HERO_TEXT)
    if n_slots == 1 and pack.assigned_hero_display:
        return (f"已绑·{short_hero_label(pack.assigned_hero_display)}", TAG_HERO_BG, TAG_HERO_TEXT)
    return None


class BazaarSkinLiteApp(
    HeroRosterPanelMixin,
    DragControllerMixin,
    ctk.CTk,
    TkinterDnD.DnDWrapper,
):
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
        self._refresh_pending = False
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
        self._post_update_notice_dialog: PostUpdateNoticeDialog | None = None
        self._backup_netdisk_dialog: BackupNetdiskDialog | None = None
        self._startup_cleanup_job: str | None = None
        self._startup_post_update_job: str | None = None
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
        self._store_dm = StoreDownloadManager(
            self.service.download_and_import_store_skin,
            use_mirror_fn=lambda: self.service.store_use_mirror,
        )
        self._store_bg_events: queue.Queue[tuple] = queue.Queue()
        self._store_bg_poll_job: str | None = None
        self._store_bg_ok_count: int = 0
        self._store_bg_err_count: int = 0
        self._store_catalog_cache: StoreCatalog | None = None
        self._store_update_count: int = 0
        self._checking_store_updates: bool = False
        self._pending_store_catalog_result: tuple[StoreCatalog | None, str | None] | None = None
        self._startup_store_update_job: str | None = None
        self._store_update_poll_job: str | None = None
        self._store_red_dot_img: ctk.CTkImage = self._make_store_red_dot_image()
        self._store_dm.subscribe(self._on_store_dm_event)
        self._select_mode: bool = False
        self._selected_pack_ids: set[str] = set()

        self._build_ui()
        self._bind_dnd()
        self.bind("<Escape>", self._on_escape_pressed)
        self._update_buttons()
        self.status_label.configure(text="正在检测游戏目录与皮肤列表…", text_color=TEXT_SECONDARY)
        self._startup_refresh_job = self.after(20, self.refresh_async)
        self._startup_cleanup_job = self.after(350, self._run_startup_cleanup)
        self._startup_post_update_job = self.after(450, self._check_post_update_notice)
        if os.environ.get("BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK") != "1":
            self._startup_update_job = self.after(
                200, lambda: self.check_updates_async(silent=True, prompt_on_update=True)
            )
            self._startup_store_update_job = self.after(600, self.check_store_updates_async)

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
            "_startup_post_update_job",
            "_startup_update_job",
            "_startup_store_update_job",
            "_update_poll_job",
            "_store_update_poll_job",
            "_grid_resize_job",
            "_drag_tick_job",
            "_store_bg_poll_job",
        ):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._store_dm.unsubscribe(self._on_store_dm_event)
        self._store_dm.cancel_all()
        self._refresh_generation += 1
        self._pending_refresh_result = None
        self._pending_update_result = None
        self._pending_store_catalog_result = None
        super().destroy()

    @staticmethod
    def _make_store_red_dot_image() -> ctk.CTkImage:
        """Create a crisp 4x-supersampled antialiased red notification dot for the Store button."""
        im = Image.new("RGBA", (36, 36), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.ellipse([2, 2, 33, 33], fill=(239, 68, 68, 255), outline=(255, 255, 255, 230), width=4)
        return ctk.CTkImage(light_image=im, dark_image=im, size=(9, 9))

    def _on_close_requested(self) -> bool:
        """Prevent closing the window mid-install/restore/import to protect game files."""
        if self.busy:
            messagebox.showwarning(
                "请稍候",
                "正在执行安装、还原、导入或导出操作，请等待完成后再关闭窗口。",
                parent=self,
            )
            return False
        if self._store_dm.is_running:
            pending = self._store_dm.pending_count
            if not messagebox.askyesno(
                "后台下载进行中",
                f"当前仍有 {pending} 款在线皮肤正在后台下载，确定终止下载并退出程序？",
                parent=self,
            ):
                return False
            self._store_dm.cancel_all()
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
            compound="right",
            command=self._open_skin_store,
        )
        self.btn_skin_store.pack(side="left", padx=(0, 6))

        self.btn_backup_netdisk = ctk.CTkButton(
            right_header,
            text="备用网盘",
            width=72,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=TAG_HERO_BG,
            hover_color="#26354E",
            border_width=1,
            border_color="#2E4466",
            text_color=TAG_HERO_TEXT,
            corner_radius=8,
            command=self._open_backup_netdisk_dialog,
        )
        self.btn_backup_netdisk.pack(side="left", padx=(0, 6))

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

        self.conflict_banner = ctk.CTkFrame(
            game_card,
            fg_color=TAG_WARN_BG,
            border_width=1,
            border_color="#8C5822",
            corner_radius=8,
        )
        self.conflict_banner.grid_columnconfigure(0, weight=1)
        self.conflict_banner_label = ctk.CTkLabel(
            self.conflict_banner,
            text="",
            font=(FONT_FAMILY, 11),
            text_color=TAG_WARN_TEXT,
            anchor="w",
        )
        self.conflict_banner_label.grid(row=0, column=0, sticky="ew", padx=(10, 8), pady=5)
        self.btn_restore_external = ctk.CTkButton(
            self.conflict_banner,
            text="一键还原其他管理器",
            width=132,
            height=24,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color="#B45309",
            hover_color="#D97706",
            text_color="#FFFFFF",
            corner_radius=6,
            command=self._restore_external_manager_clicked,
        )
        self.btn_restore_external.grid(row=0, column=1, padx=(0, 8), pady=4)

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
        self._recompute_store_update_count()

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
        if self._refresh_pending and not self.busy:
            self._refresh_pending = False
            self.after(20, self.refresh_async)

    def refresh_async(self) -> None:
        """Reload game diagnostics, skin packs, and PIL thumbnails off the UI thread."""
        self._startup_refresh_job = None
        if self.busy:
            return
        if self._refreshing:
            self._refresh_pending = True
            return
        self._refreshing = True
        self._refresh_pending = False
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
        if self._refresh_pending and not self.busy:
            self._refresh_pending = False
            self.after(20, self.refresh_async)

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
            self.conflict_banner_label.configure(
                text="⚠ 检测到其他管理器安装的皮肤插件，可点击右侧按钮一键还原游戏皮肤后再安装。"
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
        return next(
            (p for p in self.packs if adapter_id in p.assigned_adapter_ids),
            None,
        )

    def _unassigned_packs(self) -> list[PackInfo]:
        # Right-hand skin library ALWAYS displays all imported packs so one skin can
        # be dragged onto multiple heroes or multiple native skins of the same hero.
        return list(self.packs)

    def _ordered_slot_assignments(self) -> list[tuple[str, PackInfo]]:
        pack_map = {p.pack_id: p for p in self.packs}
        pairs: list[tuple[str, PackInfo]] = []
        for aid, pid in self.service.enabled_slot_assignments():
            p = pack_map.get(pid)
            if p is not None:
                pairs.append((aid, p))
        pairs.sort(
            key=lambda item: (
                self._hero_order_index.get(base_hero_adapter_id(item[0]), 99),
                0 if is_default_adapter_id(item[0]) else 1,
                item[0],
            )
        )
        return pairs

    def _assigned_packs_ordered(self) -> list[PackInfo]:
        seen: set[str] = set()
        out: list[PackInfo] = []
        for _aid, p in self._ordered_slot_assignments():
            if p.pack_id not in seen:
                seen.add(p.pack_id)
                out.append(p)
        return out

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

        all_packs = self._unassigned_packs()
        all_ids = {p.pack_id for p in all_packs}
        self._selected_pack_ids &= all_ids
        if self._select_mode and not all_packs:
            self._select_mode = False
            self._selected_pack_ids.clear()
        total = len(self.packs)
        slot_count = len(self.service.enabled_slot_assignments())
        self.skin_title_label.configure(text=f"皮肤库 ({total})")
        self.skin_count_label.configure(
            text=f"左侧已绑 {slot_count} 槽 · 可复用到多角色/多皮肤"
        )
        self._sync_select_mode_controls(unassigned_count=total)

        # Ensure widgets and frames exist for import tile + ALL library packs (bound packs stay visible!)
        self._ensure_import_tile_widget(phys_scale)
        self._skin_tile_widgets.clear()
        for pack in all_packs:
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

    # ---- Assignment Operations (Drag & Context Menu) ---------------------

    def _assign_pack_to_hero(
        self,
        pack_id: str,
        adapter_id: str,
        *,
        from_library: bool = True,
        source_adapter_id: str | None = None,
        skip_replace_prompt: bool = False,
    ) -> None:
        """Bind a skin pack to a hero's default or custom native skin slot.

        - Dragging from the right library keeps any OTHER slots this pack is bound to
          (so one skin can be assigned to multiple heroes or multiple native skins!).
        - Dragging onto an already-occupied default hero slot offers a clean choice:
          replace default skin OR pick another native skin of that hero to add!
        """
        if self.busy:
            return
        pack = self._pack_by_id(pack_id)
        if pack is None:
            return
        old_occupant = self._assigned_pack_for_adapter(adapter_id)
        if old_occupant is not None and old_occupant.pack_id == pack_id:
            if source_adapter_id and source_adapter_id != adapter_id:
                self.service.unassign_slot(source_adapter_id)
                self._reload_pack_assignments_in_place()
                self._render_all_hero_slots()
                self._sync_skin_grid()
                self._update_buttons()
            return

        # Plan A smart prompt when dragging a 2nd skin onto an already-occupied default hero card
        if (
            from_library
            and not skip_replace_prompt
            and is_default_adapter_id(adapter_id)
            and old_occupant is not None
            and old_occupant.pack_id != pack_id
        ):
            hero_opt = self._hero_by_adapter.get(adapter_id)
            hero_short = short_hero_label(hero_opt.display_name) if hero_opt else adapter_id
            old_short = skin_card_title(old_occupant.name)
            new_short = skin_card_title(pack.name)
            choice = messagebox.askyesnocancel(
                "选择绑定方式",
                f"「{hero_short}」的默认皮肤已绑定「{old_short}」。\n\n"
                f"• 点击「是」：替换默认皮肤为「{new_short}」\n"
                f"• 点击「否」：新增绑定到「{hero_short}」的其他原版皮肤（可在游戏衣柜自由切换）",
                parent=self,
            )
            if choice is None:
                return
            if choice is False:
                self._open_add_skin_slot_dialog(adapter_id, bind_pack_id=pack_id)
                return

        try:
            if source_adapter_id and source_adapter_id != adapter_id:
                replaced_name = self.service.move_slot_binding(
                    source_adapter_id, adapter_id, allow_replace=True
                )
            else:
                replaced_name = self.service.assign_pack_to_slot(
                    pack_id, adapter_id, allow_replace=True
                )
        except Exception as err:
            messagebox.showerror("绑定失败", translate_runtime_warning(str(err)), parent=self)
            return

        self._reload_pack_assignments_in_place()
        self._render_all_hero_slots()
        self._pulse_hero_slot(adapter_id)
        highlight_ids = {pack_id}
        if old_occupant is not None:
            highlight_ids.add(old_occupant.pack_id)
        self._sync_skin_grid(highlight_pack_ids=highlight_ids)
        self._update_buttons()

        slot_disp = self.service.slot_display_name(adapter_id)
        skin_short = skin_card_title(pack.name)
        if replaced_name:
            old_short = skin_card_title(replaced_name)
            self.status_label.configure(
                text=f"已替换：{slot_disp} ← {skin_short}（原「{old_short}」已解绑，点击「一键安装」生效）",
                text_color=TAG_HERO_TEXT,
            )
        elif source_adapter_id is not None:
            self.status_label.configure(
                text=f"已移位：{slot_disp} ← {skin_short}（点击「一键安装」生效）",
                text_color=TAG_WARN_TEXT if pack.deployed else TAG_HERO_TEXT,
            )
        else:
            self.status_label.configure(
                text=f"已绑定：{slot_disp} ← {skin_short}（点击「一键安装」生效）",
                text_color=TAG_HERO_TEXT,
            )

    def _unassign_slot(self, adapter_id: str) -> None:
        """Unbind only a single left-side hero skin slot."""
        if self.busy:
            return
        pack = self._assigned_pack_for_adapter(adapter_id)
        if pack is None:
            return
        self.service.unassign_slot(adapter_id)
        self._reload_pack_assignments_in_place()
        self._render_all_hero_slots()
        self._sync_skin_grid(highlight_pack_ids={pack.pack_id})
        self._update_buttons()

        skin_short = skin_card_title(pack.name)
        slot_disp = self.service.slot_display_name(adapter_id)
        if pack.deployed:
            self.status_label.configure(
                text=f"已取消 {slot_disp} 的「{skin_short}」绑定（需点击「一键安装」或「一键还原」生效）",
                text_color=TAG_WARN_TEXT,
            )
        else:
            self.status_label.configure(
                text=f"已取消 {slot_disp} 的「{skin_short}」绑定",
                text_color=TEXT_SECONDARY,
            )

    def _unassign_pack(self, pack_id: str) -> None:
        """Unbind a skin pack from ALL hero skin slots."""
        if self.busy:
            return
        pack = self._pack_by_id(pack_id)
        if pack is None or not pack.assigned_adapter_ids:
            return
        try:
            self.service.assign_pack(pack_id, None)
        except Exception as err:
            messagebox.showerror("取消绑定失败", translate_runtime_warning(str(err)), parent=self)
            return

        self._reload_pack_assignments_in_place()
        self._render_all_hero_slots()
        self._sync_skin_grid(highlight_pack_ids={pack_id})
        self._update_buttons()

        skin_short = skin_card_title(pack.name)
        if pack.deployed:
            self.status_label.configure(
                text=f"已取消「{skin_short}」的全部角色绑定（需点击「一键安装」或「一键还原」才会生效）",
                text_color=TAG_WARN_TEXT,
            )
        else:
            self.status_label.configure(
                text=f"已取消「{skin_short}」的全部角色绑定",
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

    def _build_skin_context_menu(
        self, pack: PackInfo, *, slot_adapter_id: str | None = None
    ) -> tk.Menu:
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
        if slot_adapter_id is not None:
            menu.add_command(
                label="  取消此槽位绑定",
                command=lambda aid=slot_adapter_id: self._unassign_slot(aid),
            )
            if not is_default_adapter_id(slot_adapter_id):
                menu.add_command(
                    label="  移除此原版皮肤槽",
                    command=lambda aid=slot_adapter_id: self._remove_custom_skin_slot(aid),
                )
        elif pack.assigned_adapter_ids:
            n = len(pack.assigned_adapter_ids)
            menu.add_command(
                label=f"  取消全部角色绑定 ({n})" if n > 1 else "  取消角色绑定",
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

    def _show_pack_context_menu(
        self, event, pack_id: str, *, slot_adapter_id: str | None = None
    ) -> None:
        if self.busy:
            return
        self._cancel_drag(animate=False)
        self._dismiss_context_menu()
        pack = self._pack_by_id(pack_id)
        if pack is None:
            return
        menu = self._build_skin_context_menu(pack, slot_adapter_id=slot_adapter_id)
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
            self._show_pack_context_menu(event, pack_id, slot_adapter_id=adapter_id)

    # ---- Button States & Background Runner -------------------------------

    def _pending_install_slot_counts(
        self, slot_assignments: list[tuple[str, PackInfo]]
    ) -> tuple[int, int, int]:
        """Return (pending_count, removed_count, total_count) for the left deploy button.

        When an existing deployment is active (and no game update is pending),
        ``pending_count`` counts ONLY left-side slots that are newly bound
        (not yet installed on that slot) or marked ``settings_dirty`` (需重装),
        excluding already-installed unchanged slots.
        """
        total = len(slot_assignments)
        deployed = bool(self.game_status and self.game_status.deployed)
        game_updated = bool(self.game_status and self.game_status.game_update_detected)
        bep_ready = bool(self.game_status and self.game_status.bepinex_ready)
        dir_changed = bool(self.game_status and self.game_status.deployed_game_dir_changed)
        if total == 0:
            return 0, 0, 0
        if not deployed or game_updated or not bep_ready or dir_changed:
            return total, 0, total

        pending = 0
        current_aids: set[str] = set()
        for aid, pack in slot_assignments:
            aid_cf = aid.casefold()
            current_aids.add(aid_cf)
            deployed_set = {s.casefold() for s in pack.deployed_adapter_ids}
            if not pack.deployed:
                pending += 1
            elif deployed_set:
                if aid_cf not in deployed_set or pack.settings_dirty:
                    pending += 1
            else:
                if pack.settings_dirty or (
                    pack.assigned_hero_display != pack.deployed_hero_display
                ):
                    pending += 1

        # Prefer authoritative deployed adapter list from install-manifest.json
        # (so deleting a deployed pack from the library still accurately reports
        # removed slots), falling back to self.packs when GameStatus omits it.
        status_deployed_aids = {
            s.casefold()
            for s in (self.game_status.deployed_adapter_ids if self.game_status else ())
            if s
        }
        all_deployed_aids = status_deployed_aids or {
            s.casefold() for p in self.packs for s in p.deployed_adapter_ids
        }
        removed = len(all_deployed_aids - current_aids) if all_deployed_aids else 0
        return pending, removed, total

    def _update_buttons(self) -> None:
        slot_assignments = self._ordered_slot_assignments()
        assigned_count = len(slot_assignments)
        game_ok = bool(self.game_status and self.game_status.found)
        deployed = bool(self.game_status and self.game_status.deployed)
        game_updated = bool(self.game_status and self.game_status.game_update_detected)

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
        if hasattr(self, "btn_restore_external"):
            self.btn_restore_external.configure(state=state_normal)

        bep_ready = bool(self.game_status and self.game_status.bepinex_ready)
        dir_changed = bool(self.game_status and self.game_status.deployed_game_dir_changed)
        pending_count, removed_count, _total = self._pending_install_slot_counts(
            slot_assignments
        )
        if assigned_count == 0:
            deploy_label = "一键安装"
        elif deployed and not game_updated and bep_ready and not dir_changed:
            if pending_count > 0:
                deploy_label = f"一键更新 ({pending_count})"
            elif removed_count > 0:
                deploy_label = f"一键更新 (-{removed_count})"
            else:
                deploy_label = "一键更新"
        else:
            deploy_label = f"一键安装 ({pending_count})"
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
        slot_assignments = self._ordered_slot_assignments()
        if not slot_assignments:
            messagebox.showinfo("提示", "请先将右侧皮肤拖动至左侧角色格完成绑定。", parent=self)
            return
        self._confirm_and_deploy(slot_assignments)

    def _confirm_and_deploy(
        self, slot_assignments: list[tuple[str, PackInfo]]
    ) -> None:
        status = self.service.get_game_status()
        if not status.found:
            messagebox.showerror("未找到游戏", "请先选择游戏目录。", parent=self)
            return

        slot_pairs = [(aid, p.pack_id) for aid, p in slot_assignments]
        pack_by_aid = {aid.casefold(): p for aid, p in slot_assignments}
        plan = self.service.plan_deploy_slots(slot_pairs)

        notes = []
        if self.service.pvp_player_only:
            notes.append("PvP 仅己方显示：已开启（同皮肤对手显示原版动态立绘）。")
        if not status.bepinex_ready:
            notes.append("首次安装将自动配置 BepInEx 5.4.23.5。")
        if status.external_manager_conflict:
            notes.append("警告：检测到其他管理器插件，可能与原备份冲突。")
        if status.game_update_detected:
            notes.append("提示：检测到游戏版本已更新，本次安装将按最新游戏文件重新构建。")

        if plan.incremental and plan.to_skip:
            co_res = {aid.casefold() for aid in plan.co_resident_adapter_ids}
            summary_lines: list[str] = []
            if plan.outdated_plugins:
                plugin_list = "、".join(plan.outdated_plugins)
                summary_lines.append(
                    f"• [插件升级] 更新核心运行插件（{plugin_list}），同步最新语音与头像修复"
                )
            for aid, _pid in plan.to_install:
                p = pack_by_aid.get(aid.casefold())
                pname = p.name if p is not None else _pid
                if aid.casefold() in co_res:
                    tag = "[同包同步]"
                elif p is not None and p.deployed and aid.casefold() in {
                    x.casefold() for x in p.deployed_adapter_ids
                }:
                    tag = "[需重装]"
                else:
                    tag = "[新增]"
                summary_lines.append(
                    f"• {tag} {self.service.slot_display_name(aid)}  ←  {pname}"
                )
            for r_aid in plan.removed_adapter_ids:
                summary_lines.append(
                    f"• [解绑卸载] {self.service.slot_display_name(r_aid)}（恢复原版）"
                )
            if not summary_lines:
                summary_lines = [
                    f"• 当前 {len(plan.to_skip)} 个已绑定槽位均已是最新安装状态，无需重复写入游戏包。"
                ]
            dialog_title = "增量安装皮肤"
            if plan.to_install:
                header_line = (
                    f"确认关闭游戏并增量安装 {len(plan.to_install)} 个变更槽位"
                    f"（将跳过 {len(plan.to_skip)} 个已安装且无需重装的槽位）？"
                )
                confirm_btn = "确认增量安装"
            elif plan.removed_adapter_ids:
                header_line = (
                    f"确认关闭游戏并卸载 {len(plan.removed_adapter_ids)} 个已解绑槽位"
                    f"（保留其余 {len(plan.to_skip)} 个已安装槽位不变）？"
                )
                confirm_btn = "确认更新"
            elif plan.outdated_plugins:
                dialog_title = "更新核心运行插件"
                header_line = (
                    f"检测到游戏内核心插件落后于当前版本，确认关闭游戏并更新插件"
                    f"（其余 {len(plan.to_skip)} 个已安装皮肤将直接保留）？"
                )
                confirm_btn = "更新插件"
            else:
                header_line = (
                    f"全部 {len(plan.to_skip)} 个已绑定槽位均为最新状态，是否仅同步运行配置？"
                )
                confirm_btn = "同步配置"
            if plan.co_resident_adapter_ids:
                notes.append(
                    f"注：其中 {len(plan.co_resident_adapter_ids)} 个槽位因与变更皮肤共用同一游戏资源包，将一并同步写入以保证完整。"
                )
            notes.append(
                f"增量模式：其余 {len(plan.to_skip)} 个已安装皮肤槽位不会重复安装。"
            )
        else:
            summary_lines = [
                f"• {self.service.slot_display_name(aid)}  ←  {p.name}"
                for aid, p in slot_assignments
            ]
            header_line = f"确认关闭游戏并一键安装左侧已绑定的 {len(slot_assignments)} 个皮肤槽位？"
            confirm_btn = "确认安装"
            dialog_title = "一键安装皮肤"

        if not ask_scrollable_confirm(
            self,
            title=dialog_title,
            header=header_line,
            items=summary_lines,
            notes=notes,
            confirm_text=confirm_btn,
            cancel_text="取消",
        ):
            return

        def _done(result: DeployResult) -> None:
            has_important_warn = any(
                ("验证游戏文件的完整性" in w) or ("动态 Spine" in w) or ("回退" in w)
                for w in (result.warnings or [])
            )
            warn_notes: list[str] = []
            if result.warnings:
                label = "重要提示" if has_important_warn else "兼容提示"
                warn_notes.append(f"{label} ({len(result.warnings)})：")
                warn_notes.extend(f"- {w}" for w in result.warnings)

            if result.incremental and result.skipped_packs:
                if result.updated_packs:
                    display_items = [f"• {item}" for item in result.updated_packs]
                    status_txt = (
                        f"已增量安装 {len(result.updated_packs)} 个槽位"
                        f"（跳过 {len(result.skipped_packs)} 个已安装）"
                    )
                    header_ok = (
                        f"已增量安装 {len(result.updated_packs)} 个皮肤槽位"
                        f"（跳过 {len(result.skipped_packs)} 个无需重装的已安装槽位）："
                    )
                elif result.removed_count:
                    display_items = [
                        f"• 已恢复 {result.removed_count} 个解绑槽位为原版",
                        f"• 保留 {len(result.skipped_packs)} 个已安装槽位不变",
                    ]
                    status_txt = (
                        f"已卸载 {result.removed_count} 个槽位"
                        f"（保留 {len(result.skipped_packs)} 个已安装）"
                    )
                    header_ok = (
                        f"已卸载 {result.removed_count} 个已解绑槽位"
                        f"（其余 {len(result.skipped_packs)} 个已安装槽位未重复安装）："
                    )
                elif result.updated_plugins:
                    display_items = [
                        f"• [已升级] {name}" for name in result.updated_plugins
                    ]
                    status_txt = (
                        f"已更新核心运行插件（保留 {len(result.skipped_packs)} 个已安装皮肤）"
                    )
                    header_ok = (
                        f"已成功更新游戏核心运行插件"
                        f"（其余 {len(result.skipped_packs)} 个已安装皮肤无需重装）："
                    )
                else:
                    display_items = [f"• {item}" for item in result.skipped_packs]
                    status_txt = f"全部 {len(result.skipped_packs)} 个槽位均为最新状态"
                    header_ok = (
                        f"全部 {len(result.skipped_packs)} 个已安装皮肤槽位均无需重装（已同步运行配置）："
                    )
                if result.updated_plugins and (
                    result.updated_packs or result.removed_count
                ):
                    warn_notes.insert(
                        0,
                        f"同时已升级核心运行插件：{'、'.join(result.updated_plugins)}。",
                    )
                if result.removed_count and result.updated_packs:
                    warn_notes.insert(0, f"同时已恢复 {result.removed_count} 个已解绑的旧皮肤槽位为原版。")
            else:
                display_items = [f"• {item}" for item in result.deployed_packs]
                status_txt = f"已安装 {len(result.deployed_packs)} 个皮肤槽位"
                header_ok = f"已成功安装 {len(result.deployed_packs)} 个皮肤槽位："

            if has_important_warn:
                self.status_label.configure(
                    text=f"{status_txt}（含重要提示，请查看弹窗）",
                    text_color=TAG_WARN_TEXT,
                )
                show_scrollable_result(
                    self,
                    title="安装完成（含重要提示）",
                    header=f"{header_ok.rstrip('：')}（含重要提示）：",
                    items=display_items,
                    notes=warn_notes,
                    is_warning=True,
                )
            else:
                self.status_label.configure(
                    text=status_txt,
                    text_color=TAG_DEPLOYED_TEXT,
                )
                show_scrollable_result(
                    self,
                    title="安装完成",
                    header=header_ok,
                    items=display_items,
                    notes=warn_notes or None,
                    is_warning=False,
                )

        if plan.incremental and plan.to_skip:
            if plan.to_install:
                spin_title = f"正在增量安装 {len(plan.to_install)} 个变更槽位…"
                spin_sub = f"已自动跳过 {len(plan.to_skip)} 个无需重装的已安装槽位，请勿关闭窗口"
            else:
                spin_title = "正在增量同步皮肤配置…"
                spin_sub = f"保留 {len(plan.to_skip)} 个已安装槽位不变，请勿关闭窗口"
        else:
            spin_title = f"正在一键安装 {len(slot_pairs)} 个皮肤槽位…"
            spin_sub = "正在写入游戏资源与运行配置，请勿关闭窗口"

        self._run_async(
            spin_title,
            lambda pairs=slot_pairs: self.service.deploy_slots(pairs),
            _done,
            show_spinner=True,
            spinner_title=spin_title,
            spinner_subtitle=spin_sub,
        )

    def _undeploy_clicked(self) -> None:
        if self.busy:
            return
        deployed = bool(self.game_status and self.game_status.deployed)
        prev_assigned_ids = {p.pack_id for p in self._assigned_packs_ordered()}
        if deployed:
            prompt = (
                "确认关闭游戏并恢复原版文件？\n\n"
                "同时会将左侧已绑定的皮肤全部脱下移回右侧皮肤库（本地皮肤包与已添加的皮肤槽会保留）。"
            )
        else:
            prompt = "当前尚未写入游戏文件，是否将左侧已绑定的皮肤全部脱下移回右侧皮肤库？（已添加的皮肤槽会保留）"
        if not messagebox.askyesno("一键还原", prompt, parent=self):
            return

        def _done(_removed: list[str]) -> None:
            if prev_assigned_ids:
                self._sync_skin_grid(highlight_pack_ids=prev_assigned_ids)
            if deployed:
                warns = list(getattr(self.service, "last_undeploy_warnings", None) or [])
                if warns:
                    self.status_label.configure(
                        text="还原完成（部分文件存在警告）",
                        text_color=TAG_WARN_TEXT,
                    )
                    warn_text = "\n".join(f"• {translate_runtime_warning(w)}" for w in warns[:6])
                    messagebox.showwarning(
                        "还原完成（含提醒）",
                        "已卸载皮肤插件并将左侧皮肤移回右侧皮肤库，但以下文件因外部改动未能自动恢复原版：\n\n"
                        f"{warn_text}\n\n"
                        "如需彻底恢复游戏原版，建议在 Steam 中「验证游戏文件的完整性」。",
                        parent=self,
                    )
                else:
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

    def _restore_external_manager_clicked(self) -> None:
        if self.busy:
            return
        try:
            info = self.service.inspect_external_manager_conflict()
        except Exception as exc:
            messagebox.showerror("检测失败", str(exc), parent=self)
            return

        items: list[str] = [f"• 检测到来源：{info.get('source_label', '未知')}"]
        if info.get("has_manifest"):
            b_cnt = int(info.get("restorable_bundles") or 0)
            cat_txt = " + catalog.bin" if info.get("has_catalog_backup") else ""
            items.append(f"• 可无损还原的原版游戏备份：{b_cnt} 个 .bundle{cat_txt}")
            for missing in info.get("missing_backup_bundles") or []:
                items.append(f"• 缺少备份的改动文件：{missing}")
        else:
            items.append("• 未定位到原管理器备份目录，将清理冲突插件并自动扫描残留改动")
        for rel in info.get("plugin_artifacts") or []:
            items.append(f"• 将清理冲突插件/配置：{rel}")

        notes = [
            "此操作仅还原其他皮肤管理器的修改并清理其冲突插件，不会影响 BepInEx 主框架及其他非皮肤 Mod。",
            "执行前请先完全关闭《The Bazaar》游戏进程。",
        ]
        if not info.get("has_manifest") or info.get("missing_backup_bundles"):
            notes.append(
                "若原版 .bundle 备份已丢失且存在残留改动，还原完成后会明确列出受影响英雄并提示在 Steam 验证文件完整性。"
            )

        if not ask_scrollable_confirm(
            self,
            title="一键还原其他管理器皮肤",
            header="确认关闭游戏并还原其他管理器对游戏皮肤的修改？",
            items=items,
            notes=notes,
            confirm_text="确认一键还原",
            cancel_text="取消",
        ):
            return

        def _done(report: dict) -> None:
            result_items: list[str] = []
            restored_b = report.get("restored_bundles") or []
            if restored_b:
                result_items.append(f"• 已还原原版 .bundle（{len(restored_b)} 个）：" + "、".join(restored_b[:8]))
            if report.get("restored_catalog"):
                result_items.append("• 已还原原版 catalog.bin")
            cleaned = report.get("cleaned_plugins") or []
            if cleaned:
                result_items.append(f"• 已清理冲突插件/配置（{len(cleaned)} 项）：" + "、".join(cleaned))
            if not result_items:
                result_items.append("• 游戏目录已无冲突皮肤插件。")

            res_notes: list[str] = []
            if report.get("needs_steam_verify"):
                unrestored = report.get("unrestored_files") or []
                stale_heroes = report.get("stale_modded_heroes") or []
                if unrestored:
                    res_notes.append("以下文件缺少有效原版备份，未能本地恢复：" + "、".join(unrestored))
                if stale_heroes:
                    res_notes.append("检测到以下英雄的动态立绘仍残留外部修改：" + "、".join(stale_heroes))
                res_notes.append(
                    "请在 Steam 库右键《The Bazaar》→ 属性 → 已安装文件 →「验证游戏文件的完整性」，补回原版文件后再用本软件安装皮肤。"
                )
                self.status_label.configure(
                    text="已清理外部管理器插件，部分文件需通过 Steam 验证完整性补回原版",
                    text_color=TAG_WARN_TEXT,
                )
                show_scrollable_result(
                    self,
                    title="清理完成（需 Steam 验证完整性）",
                    header="已清理其他管理器的冲突插件，但检测到部分原版资源缺少备份：",
                    items=result_items,
                    notes=res_notes,
                    is_warning=True,
                )
            else:
                self.status_label.configure(
                    text="✓ 已一键还原其他管理器皮肤，现在可以正常安装皮肤",
                    text_color=TAG_DEPLOYED_TEXT,
                )
                show_scrollable_result(
                    self,
                    title="还原完成",
                    header="已成功还原其他管理器的皮肤修改，游戏已恢复纯净原版状态：",
                    items=result_items,
                    notes=["现在可以直接在左侧绑定皮肤并点击「一键安装」。"],
                    is_warning=False,
                )

        self._run_async(
            "正在还原其他管理器皮肤…",
            self.service.restore_external_manager_skins,
            _done,
            show_spinner=True,
            spinner_title="正在一键还原其他管理器皮肤…",
            spinner_subtitle="正在校验原版备份并清理冲突插件，请勿关闭窗口",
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

    def _check_post_update_notice(self) -> None:
        self._startup_post_update_job = None
        if not self.winfo_exists():
            return
        try:
            notice = consume_post_update_notice(current_version=APP_VERSION)
        except Exception as exc:
            get_logger().info("检查更新后提示跳过: %s", exc)
            return
        if notice is None:
            service = self.__dict__.get("service")
            outdated: tuple[str, ...] = ()
            if service is not None and hasattr(service, "outdated_deployed_plugins"):
                try:
                    outdated = tuple(service.outdated_deployed_plugins())
                except Exception as exc:
                    get_logger().info("检查已部署插件版本跳过: %s", exc)
            if not outdated:
                return
            notice = PostUpdateNotice(
                to_version=APP_VERSION,
                from_version=None,
                source="plugin_outdated",
            )
            self.status_label.configure(
                text="检测到游戏核心插件版本落后，请关闭游戏后点击「一键安装」更新",
                text_color=TAG_WARN_TEXT,
            )
            self._show_post_update_notice_dialog(notice)
            return
        self.status_label.configure(
            text=f"已更新至 v{notice.to_version}，请重新点击「一键安装」",
            text_color=TAG_WARN_TEXT,
        )
        self._show_post_update_notice_dialog(notice)

    def _show_post_update_notice_dialog(self, notice: PostUpdateNotice) -> None:
        if self._post_update_notice_dialog is not None:
            try:
                if self._post_update_notice_dialog.winfo_exists():
                    self._post_update_notice_dialog.lift()
                    self._post_update_notice_dialog.focus_force()
                    return
            except Exception:
                pass
            self._post_update_notice_dialog = None
        self._post_update_notice_dialog = PostUpdateNoticeDialog(self, notice)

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
            self.check_store_updates_async()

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
                    f"{err or '无法连接 GitHub。'}\n\n"
                    f"备用夸克网盘：{BACKUP_NETDISK_URL}（提取码：{BACKUP_NETDISK_CODE}）\n\n"
                    "是否使用浏览器打开 GitHub Releases 页面手动查看？",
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

    def _is_store_dialog_open(self) -> bool:
        if self._store_dialog is None:
            return False
        try:
            return bool(self._store_dialog.winfo_exists())
        except Exception:
            return False

    def _on_store_dm_event(self, event: tuple) -> None:
        self._store_bg_events.put(event)

    def _ensure_store_bg_polling(self) -> None:
        if self._store_bg_poll_job is None and self.winfo_exists():
            self._store_bg_poll_job = self.after(120, self._poll_store_bg_events)

    def _on_store_background_mode(self) -> None:
        self._ensure_store_bg_polling()
        snap = self._store_dm.snapshot()
        active = snap["active_item"]
        rem = snap["queue_len"]
        self._update_store_button_badge()
        if not self.busy and active is not None:
            q_note = f"（另有 {rem} 款排队中）" if rem > 0 else ""
            self.status_label.configure(
                text=f"已转为后台下载：「{active.name}」{q_note} · 可随时点击右上角查看进度",
                text_color=TAG_HERO_TEXT,
            )

    def check_store_updates_async(self) -> None:
        """Silently fetch online skin catalog in background to show a red dot when local skins have updates."""
        self._startup_store_update_job = None
        if self._checking_store_updates:
            return
        self._checking_store_updates = True
        self._pending_store_catalog_result = None
        custom_url = self.service.store_catalog_url
        use_mirror = self.service.store_use_mirror

        def _worker() -> None:
            try:
                catalog = fetch_skin_catalog(
                    custom_url=custom_url or None,
                    use_mirror=use_mirror,
                    timeout=10.0,
                )
            except Exception as exc:
                get_logger().info("后台检查在线皮肤包更新跳过: %s", exc)
                self._pending_store_catalog_result = (None, str(exc))
            else:
                self._pending_store_catalog_result = (catalog, None)

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_store_update_poll()

    def _schedule_store_update_poll(self) -> None:
        if self._store_update_poll_job is not None:
            try:
                self.after_cancel(self._store_update_poll_job)
            except Exception:
                pass
        self._store_update_poll_job = self.after(150, self._poll_store_update_check)

    def _poll_store_update_check(self) -> None:
        self._store_update_poll_job = None
        if not self.winfo_exists():
            return
        pending = self._pending_store_catalog_result
        if pending is None:
            if self._checking_store_updates:
                self._schedule_store_update_poll()
            return
        self._pending_store_catalog_result = None
        self._checking_store_updates = False
        catalog, _err = pending
        if catalog is not None:
            self._on_store_catalog_synced(catalog)

    def _on_store_catalog_synced(self, catalog: StoreCatalog) -> None:
        self._store_catalog_cache = catalog
        outdated = self._recompute_store_update_count()
        if outdated > 0 and not self.busy:
            cur = str(self.status_label.cget("text") or "")
            if cur in ("", "就绪"):
                self.status_label.configure(
                    text=f"在线皮肤库有 {outdated} 款已导入皮肤可更新",
                    text_color=TAG_WARN_TEXT,
                )

    def _recompute_store_update_count(self) -> int:
        if self._store_catalog_cache is None:
            self._store_update_count = 0
            return 0
        try:
            local_hashes = self.service.get_local_pack_hashes()
            outdated = count_outdated_local_skins(self._store_catalog_cache, local_hashes)
        except Exception:
            outdated = 0
        self._store_update_count = outdated
        self._update_store_button_badge()
        return outdated

    def _update_store_button_badge(self) -> None:
        if not hasattr(self, "btn_skin_store") or not self.btn_skin_store.winfo_exists():
            return
        snap = self._store_dm.snapshot()
        if snap["running"]:
            pending = (1 if snap["active_item"] is not None else 0) + snap["queue_len"]
            prog = snap["active_progress"]
            if pending <= 1 and prog is not None and prog[1] > 0:
                pct = int(round(max(0.0, min(1.0, prog[0] / float(prog[1]))) * 100))
                label = f"下载中 {pct}%"
            else:
                label = f"下载中 ({max(1, pending)})"
            self.btn_skin_store.configure(
                text=label,
                image=None,
                width=98,
                fg_color="#1D4ED8",
                hover_color=ACCENT_BLUE_HOVER,
            )
        elif self._store_update_count > 0:
            self.btn_skin_store.configure(
                text="在线皮肤库",
                image=self._store_red_dot_img,
                width=98,
                fg_color=ACCENT_BLUE,
                hover_color=ACCENT_BLUE_HOVER,
            )
        else:
            self.btn_skin_store.configure(
                text="在线皮肤库",
                image=None,
                width=86,
                fg_color=ACCENT_BLUE,
                hover_color=ACCENT_BLUE_HOVER,
            )

    def _poll_store_bg_events(self) -> None:
        self._store_bg_poll_job = None
        if not self.winfo_exists():
            return
        processed = 0
        dialog_open = self._is_store_dialog_open()
        while processed < 24:
            try:
                ev = self._store_bg_events.get_nowait()
            except queue.Empty:
                break
            processed += 1
            kind = ev[0]
            if kind in ("dl_queued", "dl_queued_cancelled", "dl_started"):
                self._update_store_button_badge()
                if kind == "dl_started" and not dialog_open and not self.busy:
                    item, rem = ev[1], ev[2]
                    q_note = f"（剩余 {rem} 款）" if rem > 0 else ""
                    self.status_label.configure(
                        text=f"后台下载中：「{item.name}」…{q_note}",
                        text_color=TAG_HERO_TEXT,
                    )
            elif kind == "dl_progress":
                self._update_store_button_badge()
                if not dialog_open and not self.busy:
                    _pid, done, total, bps, label = ev[1], ev[2], ev[3], ev[4], ev[5]
                    snap = self._store_dm.snapshot()
                    active = snap["active_item"]
                    rem = snap["queue_len"]
                    if active is not None:
                        q_note = f"（剩余 {rem} 款）" if rem > 0 else ""
                        if total > 0:
                            pct = int(round(max(0.0, min(1.0, done / float(total))) * 100))
                            if done >= total:
                                detail = "校验并导入中…"
                            else:
                                spd = (
                                    f"{bps / (1024 * 1024):.1f} MB/s"
                                    if bps >= 1024 * 1024
                                    else f"{bps / 1024:.0f} KB/s"
                                )
                                detail = f"{pct}% · {spd}" if bps > 0 else f"{pct}%"
                            self.status_label.configure(
                                text=f"后台下载中：「{active.name}」{detail}{q_note}",
                                text_color=TAG_HERO_TEXT,
                            )
                        else:
                            self.status_label.configure(
                                text=f"后台下载中：「{active.name}」({label}){q_note}",
                                text_color=TAG_HERO_TEXT,
                            )
            elif kind == "dl_done":
                item, status, err, _has_more = ev[1], ev[2], ev[3], ev[4]
                if status == "ok":
                    self._store_bg_ok_count += 1
                    self.refresh_async()
                    if not dialog_open and not self.busy:
                        self.status_label.configure(
                            text=f"✓ 后台已导入皮肤「{item.name}」",
                            text_color=TAG_DEPLOYED_TEXT,
                        )
                elif status == "error":
                    self._store_bg_err_count += 1
                    if not dialog_open and not self.busy:
                        self.status_label.configure(
                            text=f"后台下载「{item.name}」失败：{err}",
                            text_color=DANGER_TEXT,
                        )
                self._update_store_button_badge()
            elif kind == "dl_idle":
                self._update_store_button_badge()
                ok_n = self._store_bg_ok_count
                err_n = self._store_bg_err_count
                self._store_bg_ok_count = 0
                self._store_bg_err_count = 0
                if not dialog_open and not self.busy and (ok_n > 0 or err_n > 0):
                    if err_n == 0:
                        self.status_label.configure(
                            text=f"✓ 后台皮肤下载完成：成功导入 {ok_n} 款皮肤",
                            text_color=TAG_DEPLOYED_TEXT,
                        )
                    else:
                        self.status_label.configure(
                            text=f"后台皮肤下载结束：成功 {ok_n} 款，失败 {err_n} 款（可打开在线皮肤库重试）",
                            text_color=DANGER_TEXT if ok_n == 0 else TAG_HERO_TEXT,
                        )

        if self.winfo_exists() and (
            self._store_dm.is_running
            or self._is_store_dialog_open()
            or not self._store_bg_events.empty()
        ):
            self._store_bg_poll_job = self.after(120, self._poll_store_bg_events)

    def _open_skin_store(self) -> None:
        if self._is_store_dialog_open():
            try:
                assert self._store_dialog is not None
                self._store_dialog.lift()
                self._store_dialog.focus_force()
                return
            except Exception:
                pass
        self._store_dialog = SkinStoreDialog(
            self,
            self.service,
            download_manager=self._store_dm,
            on_skin_imported=self.refresh_async,
            on_background_download=self._on_store_background_mode,
            on_catalog_loaded=self._on_store_catalog_synced,
        )
        self._ensure_store_bg_polling()

    def _open_available_update(self) -> None:
        if self._available_update is not None:
            self._show_update_dialog(self._available_update, startup_prompt=False)
        else:
            self.check_updates_async(silent=False)

    def _open_backup_netdisk_dialog(self) -> None:
        if self._backup_netdisk_dialog is not None:
            try:
                if self._backup_netdisk_dialog.winfo_exists():
                    self._backup_netdisk_dialog.lift()
                    self._backup_netdisk_dialog.focus_force()
                    return
            except Exception:
                pass
            self._backup_netdisk_dialog = None
        self._backup_netdisk_dialog = BackupNetdiskDialog(self)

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
    from ui.confirm_dialog import ScrollableListDialog as _ConfirmDlg  # noqa: F401
    from ui.drag_controller import DragControllerMixin as _DragMixin  # noqa: F401
    from ui.hero_roster_panel import HeroRosterPanelMixin as _RosterMixin  # noqa: F401
    from ui.native_skin_picker import NativeSkinPickerDialog as _PickerDlg  # noqa: F401
    from ui.settings_dialog import SkinSettingsDialog as _Dlg  # noqa: F401
    from ui.skin_store_dialog import SkinStoreDialog as _StoreDlg  # noqa: F401
    from ui.theme import APP_TITLE as _Title  # noqa: F401
    from ui.update_dialog import (
        BackupNetdiskDialog as _BackupNetdiskDlg,  # noqa: F401
        PostUpdateNoticeDialog as _PostUpdDlg,  # noqa: F401
        UpdateDialog as _UpdDlg,  # noqa: F401
    )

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
