#!/usr/bin/env python3
"""BazaarSkinLite - Minimalist dark-mode skin manager for The Bazaar."""

from __future__ import annotations

import os
import sys
import threading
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

# Ensure core modules are importable in both dev and PyInstaller frozen builds
_BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
_CORE_DIR = _BASE_DIR / "core"
if str(_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_CORE_DIR))
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

import customtkinter as ctk
from PIL import Image, ImageDraw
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
from core.updater import (
    APP_VERSION,
    GITHUB_RELEASES_PAGE,
    ReleaseUpdateInfo,
    check_latest_release,
    cleanup_redundant_installers,
)
from ui.settings_dialog import SkinSettingsDialog
from ui.update_dialog import UpdateDialog
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    APP_TITLE,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_DROP_ACTIVE,
    BG_ROOT,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    DANGER_BG,
    DANGER_BORDER,
    DANGER_HOVER,
    DANGER_TEXT,
    FONT_FAMILY,
    TAG_AUDIO_BG,
    TAG_AUDIO_TEXT,
    TAG_DEPLOYED_BG,
    TAG_DEPLOYED_TEXT,
    TAG_HERO_BG,
    TAG_HERO_TEXT,
    TAG_SPINE_BG,
    TAG_SPINE_TEXT,
    TAG_STATIC_BG,
    TAG_STATIC_TEXT,
    TAG_WARN_BG,
    TAG_WARN_TEXT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    UNASSIGNED_LABEL,
    apply_window_icon,
    pil_font,
    truncate_display_text,
)

# Re-export for callers/tests importing from app
__all__ = ["BazaarSkinLiteApp", "SkinSettingsDialog", "UpdateDialog", "main"]

_pil_font = pil_font


def _make_rounded_thumbnail(path: Path | None, fallback_text: str, size: int = 58) -> ctk.CTkImage:
    """Render a crisp square rounded thumbnail or monogram fallback."""
    img = Image.new("RGBA", (size, size), (28, 35, 48, 255))
    if path and path.is_file():
        try:
            with Image.open(path) as loaded:
                src = loaded.convert("RGBA")
                w, h = src.size
                scale = max(size / max(w, 1), size / max(h, 1))
                nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
                resized = src.resize((nw, nh), Image.Resampling.LANCZOS)
                left = (nw - size) // 2
                top = (nh - size) // 2
                cropped = resized.crop((left, top, left + size, top + size))
                img.alpha_composite(cropped)
        except Exception:
            pass
    else:
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, size, size], fill=(32, 41, 58, 255))
        letter = (fallback_text[:1] or "S").upper()
        draw.text((size // 2 - 6, size // 2 - 10), letter, fill=(147, 197, 253, 255))

    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([0, 0, size - 1, size - 1], radius=10, fill=255)
    rounded = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rounded.paste(img, (0, 0), mask)
    return ctk.CTkImage(light_image=rounded, dark_image=rounded, size=(size, size))


def _reinstall_badge_text(pack: PackInfo) -> str | None:
    if not pack.deployed:
        return None
    if pack.assigned_hero_display != pack.deployed_hero_display:
        return "角色已变更 · 需重新安装"
    if pack.settings_dirty:
        return "设置已更新 · 需重新安装"
    return None


class BazaarSkinLiteApp(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self) -> None:
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title(APP_TITLE)
        self.geometry("960x660")
        self.minsize(860, 540)
        self.configure(fg_color=BG_ROOT)
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self.service = LiteSkinService()
        self.hero_options: list[HeroOption] = self.service.hero_options()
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
        self._pending_update_result: tuple[bool, ReleaseUpdateInfo | None, str | None] | None = None
        self._update_poll_job: str | None = None
        self._startup_update_job: str | None = None
        self._startup_cleanup_job: str | None = None

        self.game_status: GameStatus | None = None
        self.packs: list[PackInfo] = []
        self.selected_pack_ids: set[str] = set()
        self._initialized_selection = False
        self._pack_checkbox_vars: dict[str, ctk.BooleanVar] = {}
        self._pack_card_widgets: dict[str, ctk.CTkFrame] = {}
        self._pack_row_ui: dict[str, dict] = {}
        self._thumb_refs: list[ctk.CTkImage] = []
        self._thumb_cache: dict[tuple[str, int, int], ctk.CTkImage] = {}

        self._build_ui()
        self._bind_dnd()
        self._update_buttons()
        self.status_label.configure(text="正在检测游戏目录与皮肤列表…", text_color=TEXT_SECONDARY)
        self._startup_refresh_job = self.after(20, self.refresh_async)
        self._startup_cleanup_job = self.after(350, self._run_startup_cleanup)
        if os.environ.get("BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK") != "1":
            self._startup_update_job = self.after(
                1500, lambda: self.check_updates_async(silent=True)
            )

    def destroy(self) -> None:
        for attr in (
            "_startup_refresh_job",
            "_refresh_poll_job",
            "_startup_cleanup_job",
            "_startup_update_job",
            "_update_poll_job",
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
                "正在执行安装、还原或导入操作，请等待完成后再关闭窗口。",
                parent=self,
            )
            return False
        self.destroy()
        return True

    # ---- UI Construction -------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # 1. Header bar
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 10))
        header.grid_columnconfigure(1, weight=1)

        title_left = ctk.CTkFrame(header, fg_color="transparent")
        title_left.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_left,
            text=APP_TITLE,
            font=(FONT_FAMILY, 20, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        ctk.CTkLabel(
            title_left,
            text=f"v{APP_VERSION}",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
        ).pack(side="left", padx=(8, 0), pady=(5, 0))

        right_header = ctk.CTkFrame(header, fg_color="transparent")
        right_header.grid(row=0, column=2, sticky="e")

        self.update_pill = ctk.CTkButton(
            right_header,
            text="",
            height=28,
            width=116,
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
            corner_radius=12,
            padx=12,
            pady=4,
        )
        self.deploy_badge.pack(side="left", padx=(0, 8))

        self.btn_check_update = ctk.CTkButton(
            right_header,
            text="检查更新",
            width=74,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=lambda: self.check_updates_async(silent=False),
        )
        self.btn_check_update.pack(side="left", padx=(0, 8))

        self.btn_open_data = ctk.CTkButton(
            right_header,
            text="数据目录",
            width=74,
            height=28,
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

        # 2. Game path card
        game_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        game_card.grid(row=1, column=0, sticky="ew", padx=22, pady=(0, 12))
        game_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            game_card,
            text="游戏目录",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=0, column=0, padx=(14, 10), pady=11, sticky="w")

        self.game_path_label = ctk.CTkLabel(
            game_card,
            text="检测中…",
            font=(FONT_FAMILY, 12),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.game_path_label.grid(row=0, column=1, sticky="ew", pady=11)

        self.bepinex_badge = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 11),
            corner_radius=8,
            padx=8,
            pady=2,
        )
        self.bepinex_badge.grid(row=0, column=2, padx=(8, 8), pady=11)

        self.btn_browse_game = ctk.CTkButton(
            game_card,
            text="更改目录",
            width=74,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD_HOVER,
            hover_color="#252E3F",
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._choose_game_dir,
        )
        self.btn_browse_game.grid(row=0, column=3, padx=(0, 6), pady=11)

        self.btn_refresh = ctk.CTkButton(
            game_card,
            text="刷新",
            width=52,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD_HOVER,
            hover_color="#252E3F",
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self.refresh_async,
        )
        self.btn_refresh.grid(row=0, column=4, padx=(0, 12), pady=11)

        self.conflict_banner = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 11),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=8,
            anchor="w",
            padx=12,
            pady=6,
        )

        self.update_banner = ctk.CTkLabel(
            game_card,
            text="",
            font=(FONT_FAMILY, 11),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=8,
            anchor="w",
            padx=12,
            pady=6,
        )

        # 3. Minimalist one-click drop zone
        self.drop_card = ctk.CTkFrame(
            self,
            fg_color=BG_DROP,
            border_width=2,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
            height=74,
            cursor="hand2",
        )
        self.drop_card.grid(row=2, column=0, sticky="ew", padx=22, pady=(0, 12))
        self.drop_card.grid_propagate(False)
        self.drop_card.grid_columnconfigure(0, weight=1)
        self.drop_card.grid_rowconfigure(0, weight=1)

        self.drop_title = ctk.CTkLabel(
            self.drop_card,
            text="+  拖入或点击导入皮肤包 (.zip)",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TEXT_PRIMARY,
            cursor="hand2",
        )
        self.drop_title.grid(row=0, column=0)

        for widget in (self.drop_card, self.drop_title):
            widget.bind("<Button-1>", lambda _e: self._select_zip_files())
            widget.bind("<Enter>", lambda _e: self._set_drop_hover(True))
            widget.bind("<Leave>", lambda _e: self._set_drop_hover(False))

        # 4. Pack list section
        list_wrapper = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=14,
        )
        list_wrapper.grid(row=3, column=0, sticky="nsew", padx=22, pady=(0, 14))
        list_wrapper.grid_columnconfigure(0, weight=1)
        list_wrapper.grid_rowconfigure(1, weight=1)

        list_header = ctk.CTkFrame(list_wrapper, fg_color="transparent")
        list_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        list_header.grid_columnconfigure(1, weight=1)

        self.select_all_var = ctk.BooleanVar(value=False)
        self.select_all_cb = ctk.CTkCheckBox(
            list_header,
            text="全选",
            variable=self.select_all_var,
            width=56,
            checkbox_width=18,
            checkbox_height=18,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            border_color=BORDER_SUBTLE,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            command=self._on_toggle_select_all,
        )
        self.select_all_cb.grid(row=0, column=0, padx=(0, 12), sticky="w")

        title_group = ctk.CTkFrame(list_header, fg_color="transparent")
        title_group.grid(row=0, column=1, sticky="w")

        self.list_title_label = ctk.CTkLabel(
            title_group,
            text="已导入皮肤",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.list_title_label.pack(side="left")

        self.list_rule_hint = ctk.CTkLabel(
            title_group,
            text="一名角色只能安装一个皮肤",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.list_rule_hint.pack(side="left", padx=(10, 0))

        self.pvp_player_only_var = ctk.BooleanVar(value=self.service.pvp_player_only)
        self.pvp_player_only_switch = ctk.CTkSwitch(
            list_header,
            text="PvP 仅己方显示",
            variable=self.pvp_player_only_var,
            onvalue=True,
            offvalue=False,
            switch_width=36,
            switch_height=18,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            fg_color="#2A3346",
            progress_color=ACCENT_BLUE,
            button_color="#E5E7EB",
            button_hover_color="#FFFFFF",
            command=self._on_pvp_player_only_toggled,
        )
        self.pvp_player_only_switch.grid(row=0, column=2, padx=(0, 14), sticky="e")

        self.list_summary_label = ctk.CTkLabel(
            list_header,
            text="已选 0 · 已分配 0 / 8",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="e",
        )
        self.list_summary_label.grid(row=0, column=3, sticky="e")

        self.pack_scroll = ctk.CTkScrollableFrame(
            list_wrapper,
            fg_color="transparent",
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.pack_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.pack_scroll.grid_columnconfigure(0, weight=1)

        # 5. Bottom action bar
        footer = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=14,
        )
        footer.grid(row=4, column=0, sticky="ew", padx=22, pady=(0, 18))
        footer.grid_columnconfigure(0, weight=1)

        status_col = ctk.CTkFrame(footer, fg_color="transparent")
        status_col.grid(row=0, column=0, sticky="ew", padx=(16, 12), pady=12)
        status_col.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            status_col,
            text="就绪",
            font=(FONT_FAMILY, 12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew")

        self.progress = ctk.CTkProgressBar(
            status_col,
            mode="indeterminate",
            height=4,
            fg_color="#232A38",
            progress_color=ACCENT_BLUE,
        )

        btn_box = ctk.CTkFrame(footer, fg_color="transparent")
        btn_box.grid(row=0, column=1, padx=(0, 14), pady=12, sticky="e")

        self.btn_undeploy = ctk.CTkButton(
            btn_box,
            text="一键还原",
            width=106,
            height=38,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            corner_radius=10,
            command=self._undeploy_clicked,
        )
        self.btn_undeploy.pack(side="left", padx=(0, 10))

        self.btn_deploy = ctk.CTkButton(
            btn_box,
            text="一键安装已选",
            width=148,
            height=38,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=10,
            command=self._deploy_clicked,
        )
        self.btn_deploy.pack(side="left")

    def _bind_dnd(self) -> None:
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", self._on_drop_files)
        self.drop_card.drop_target_register(DND_FILES)
        self.drop_card.dnd_bind("<<Drop>>", self._on_drop_files)
        self.drop_card.dnd_bind("<<DragEnter>>", lambda _e: self._set_drop_hover(True))
        self.drop_card.dnd_bind("<<DragLeave>>", lambda _e: self._set_drop_hover(False))

    def _set_drop_hover(self, active: bool) -> None:
        if self.busy:
            return
        self.drop_card.configure(
            fg_color=BG_DROP_ACTIVE if active else BG_DROP,
            border_color=BORDER_ACCENT if active else BORDER_SUBTLE,
        )

    # ---- State Refresh ---------------------------------------------------

    def _apply_refreshed_state(self, status: GameStatus, packs: list[PackInfo]) -> None:
        self.game_status = status
        self.packs = packs
        assigned_ids = {p.pack_id for p in self.packs if p.enabled}
        if not self._initialized_selection:
            self.selected_pack_ids = set(assigned_ids)
            self._initialized_selection = True
        else:
            self.selected_pack_ids &= assigned_ids
        self.pvp_player_only_var.set(self.service.pvp_player_only)
        self._render_game_status()
        self._render_pack_list()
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

    def refresh_async(self) -> None:
        """Reload game diagnostics and skin packs on a background thread so UI never freezes."""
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
            if len(path_str) > 56:
                path_str = "…" + path_str[-55:]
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
                row=1, column=0, columnspan=5, sticky="ew", padx=12, pady=(0, 8)
            )
        else:
            self.conflict_banner.grid_forget()

        if status.game_update_detected:
            self.update_banner.configure(
                text="检测到游戏版本已更新，建议重新点击「安装」或「一键安装已选」，或先「一键还原」。"
            )
            self.update_banner.grid(
                row=2, column=0, columnspan=5, sticky="ew", padx=12, pady=(0, 10)
            )
        else:
            self.update_banner.grid_forget()

    def _pack_by_id(self, pack_id: str) -> PackInfo | None:
        return next((p for p in self.packs if p.pack_id == pack_id), None)

    def _get_cached_thumbnail(self, path: Path | None, fallback_text: str, size: int = 58) -> ctk.CTkImage:
        mtime = 0
        if path is not None and path.is_file():
            key_path = str(path)
            try:
                mtime = path.stat().st_mtime_ns
            except OSError:
                mtime = 0
        else:
            key_path = f"__fallback__:{fallback_text[:2]}"
        cache_key = (key_path, mtime, size)
        cached = self._thumb_cache.get(cache_key)
        if cached is not None:
            return cached
        thumb = _make_rounded_thumbnail(path, fallback_text, size=size)
        self._thumb_cache[cache_key] = thumb
        return thumb

    def _render_pack_list(self) -> None:
        for child in self.pack_scroll.winfo_children():
            child.destroy()
        self._thumb_refs.clear()
        self._pack_checkbox_vars.clear()
        self._pack_card_widgets.clear()
        self._pack_row_ui.clear()

        self.list_title_label.configure(text=f"已导入皮肤 ({len(self.packs)})")
        self._sync_selection_header()

        if not self.packs:
            empty = ctk.CTkFrame(self.pack_scroll, fg_color="transparent")
            empty.grid(row=0, column=0, sticky="ew", pady=52)
            ctk.CTkLabel(
                empty,
                text="暂未导入皮肤包，拖入 .zip 即可添加",
                font=(FONT_FAMILY, 13),
                text_color=TEXT_MUTED,
            ).pack()
            return

        for idx, pack in enumerate(self.packs):
            self._build_pack_row(idx, pack)

    def _update_pack_row_in_place(self, pack_id: str) -> None:
        """Update a single skin card's widgets in place with zero flicker and zero rebuild."""
        ui = self._pack_row_ui.get(pack_id)
        pack = self._pack_by_id(pack_id)
        if ui is None or pack is None:
            return
        is_assigned = pack.assigned_adapter_id is not None
        is_selected = is_assigned and (pack.pack_id in self.selected_pack_ids)
        game_ok = bool(self.game_status and self.game_status.found)
        can_single_install = is_assigned and game_ok

        ui["card"].configure(
            fg_color=BG_CARD_HOVER if is_selected else BG_DROP,
            border_color=BORDER_ACCENT if is_selected else BORDER_SUBTLE,
        )
        ui["sel_var"].set(is_selected)
        ui["sel_cb"].configure(
            state="normal" if (is_assigned and not self.busy) else "disabled"
        )

        label = (
            self._adapter_to_label.get(pack.assigned_adapter_id, UNASSIGNED_LABEL)
            if pack.assigned_adapter_id
            else UNASSIGNED_LABEL
        )
        ui["target_var"].set(label)
        ui["target_menu"].configure(
            fg_color="#1D2636" if is_assigned else BG_CARD,
            button_color=ACCENT_BLUE if is_assigned else "#252D3D",
            button_hover_color=ACCENT_BLUE_HOVER if is_assigned else "#323D52",
            text_color=TEXT_PRIMARY if is_assigned else TEXT_SECONDARY,
        )
        ui["install_btn"].configure(
            fg_color=ACCENT_BLUE if can_single_install else BG_CARD,
            hover_color=ACCENT_BLUE_HOVER if can_single_install else BG_CARD_HOVER,
            border_width=0 if can_single_install else 1,
            text_color="#FFFFFF" if can_single_install else TEXT_MUTED,
            state="normal" if (can_single_install and not self.busy) else "disabled",
        )
        reinstall_tag = ui.get("reinstall_tag")
        if reinstall_tag is not None:
            badge_text = _reinstall_badge_text(pack)
            if badge_text:
                reinstall_tag.configure(text=badge_text)
                reinstall_tag.pack(side="left", padx=(0, 6))
            else:
                reinstall_tag.pack_forget()

    def _sync_selection_header(self) -> None:
        assigned_ids = {p.pack_id for p in self.packs if p.enabled}
        self.selected_pack_ids &= assigned_ids
        selected_count = len(self.selected_pack_ids)
        assigned_count = len(assigned_ids)
        self.list_summary_label.configure(
            text=f"已选 {selected_count} · 已分配 {assigned_count} / 8"
        )
        self.select_all_var.set(bool(assigned_ids) and self.selected_pack_ids == assigned_ids)

    def _on_toggle_select_all(self) -> None:
        if self.busy:
            self._sync_selection_header()
            return
        assigned_ids = {p.pack_id for p in self.packs if p.enabled}
        if not assigned_ids:
            self.select_all_var.set(False)
            return
        if self.select_all_var.get():
            self.selected_pack_ids = set(assigned_ids)
        else:
            self.selected_pack_ids.clear()
        for pid, var in self._pack_checkbox_vars.items():
            checked = pid in self.selected_pack_ids
            var.set(checked)
            card = self._pack_card_widgets.get(pid)
            if card is not None:
                card.configure(
                    fg_color=BG_CARD_HOVER if checked else BG_DROP,
                    border_color=BORDER_ACCENT if checked else BORDER_SUBTLE,
                )
        self._sync_selection_header()
        self._update_buttons()

    def _on_pack_checked(self, pack_id: str, checked: bool) -> None:
        if self.busy:
            return
        if checked:
            self.selected_pack_ids.add(pack_id)
        else:
            self.selected_pack_ids.discard(pack_id)
        card = self._pack_card_widgets.get(pack_id)
        if card is not None:
            card.configure(
                fg_color=BG_CARD_HOVER if checked else BG_DROP,
                border_color=BORDER_ACCENT if checked else BORDER_SUBTLE,
            )
        self._sync_selection_header()
        self._update_buttons()

    def _build_pack_row(self, row_index: int, pack: PackInfo) -> None:
        is_assigned = pack.assigned_adapter_id is not None
        is_selected = is_assigned and (pack.pack_id in self.selected_pack_ids)
        game_ok = bool(self.game_status and self.game_status.found)

        card = ctk.CTkFrame(
            self.pack_scroll,
            fg_color=BG_CARD_HOVER if is_selected else BG_DROP,
            border_width=1,
            border_color=BORDER_ACCENT if is_selected else BORDER_SUBTLE,
            corner_radius=12,
        )
        card.grid(row=row_index, column=0, sticky="ew", padx=4, pady=5)
        card.grid_columnconfigure(2, weight=1)
        self._pack_card_widgets[pack.pack_id] = card

        sel_var = ctk.BooleanVar(value=is_selected)
        self._pack_checkbox_vars[pack.pack_id] = sel_var
        sel_cb = ctk.CTkCheckBox(
            card,
            text="",
            variable=sel_var,
            width=22,
            checkbox_width=18,
            checkbox_height=18,
            border_color=BORDER_SUBTLE,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            state="normal" if (is_assigned and not self.busy) else "disabled",
            command=lambda pid=pack.pack_id, v=sel_var: self._on_pack_checked(pid, bool(v.get())),
        )
        sel_cb.grid(row=0, column=0, padx=(12, 4), pady=11, sticky="w")

        thumb = self._get_cached_thumbnail(pack.thumbnail_path, pack.name, size=58)
        self._thumb_refs.append(thumb)
        ctk.CTkLabel(card, text="", image=thumb).grid(
            row=0, column=1, padx=(4, 12), pady=11, sticky="w"
        )

        info_col = ctk.CTkFrame(card, fg_color="transparent")
        info_col.grid(row=0, column=2, sticky="ew", pady=10)

        name_row = ctk.CTkFrame(info_col, fg_color="transparent")
        name_row.pack(fill="x", anchor="w")
        ctk.CTkLabel(
            name_row,
            text=truncate_display_text(pack.name, 34),
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(side="left")

        tags_row = ctk.CTkFrame(info_col, fg_color="transparent")
        tags_row.pack(fill="x", anchor="w", pady=(6, 0))

        if pack.visual_slot_count > 0:
            self._add_tag(
                tags_row,
                f"贴图 {pack.visual_slot_count}",
                TAG_STATIC_BG,
                TAG_STATIC_TEXT,
            )
        if pack.has_spine:
            self._add_tag(tags_row, "Spine", TAG_SPINE_BG, TAG_SPINE_TEXT)
        if pack.audio_route_count > 0:
            self._add_tag(
                tags_row,
                f"语音 {pack.audio_route_count}",
                TAG_AUDIO_BG,
                TAG_AUDIO_TEXT,
            )
        elif pack.voice_file_count > 0:
            self._add_tag(
                tags_row,
                f"语音库 {pack.voice_file_count}",
                TAG_STATIC_BG,
                TAG_STATIC_TEXT,
            )
        if pack.deployed:
            dep_label = (
                f"已安装 · {pack.deployed_hero_display}"
                if pack.deployed_hero_display
                else "已安装"
            )
            self._add_tag(tags_row, dep_label, TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)

        badge_text = _reinstall_badge_text(pack)
        reinstall_tag = ctk.CTkLabel(
            tags_row,
            text=badge_text or "角色已变更 · 需重新安装",
            font=(FONT_FAMILY, 10, "bold"),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=6,
            padx=8,
            pady=2,
        )
        if badge_text:
            reinstall_tag.pack(side="left", padx=(0, 6))

        ctrl_col = ctk.CTkFrame(card, fg_color="transparent")
        ctrl_col.grid(row=0, column=3, padx=(10, 14), pady=11, sticky="e")

        current_label = (
            self._adapter_to_label.get(pack.assigned_adapter_id, UNASSIGNED_LABEL)
            if pack.assigned_adapter_id
            else UNASSIGNED_LABEL
        )
        card_choices = [UNASSIGNED_LABEL] + list(self._label_to_adapter.keys())
        target_var = ctk.StringVar(value=current_label)
        target_menu = ctk.CTkOptionMenu(
            ctrl_col,
            variable=target_var,
            values=card_choices,
            width=210,
            height=30,
            font=(FONT_FAMILY, 11),
            dropdown_font=(FONT_FAMILY, 11),
            fg_color="#1D2636" if is_assigned else BG_CARD,
            button_color=ACCENT_BLUE if is_assigned else "#252D3D",
            button_hover_color=ACCENT_BLUE_HOVER if is_assigned else "#323D52",
            dropdown_fg_color=BG_CARD,
            dropdown_hover_color=BG_CARD_HOVER,
            text_color=TEXT_PRIMARY if is_assigned else TEXT_SECONDARY,
            corner_radius=8,
            command=lambda choice, pid=pack.pack_id: self._assign_pack_target_by_id(pid, choice),
        )
        target_menu.pack(side="left", padx=(0, 8))

        settings_btn = ctk.CTkButton(
            ctrl_col,
            text="设置",
            width=52,
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=lambda pid=pack.pack_id: (
                self._open_settings_dialog(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        settings_btn.pack(side="left", padx=(0, 6))

        can_single_install = is_assigned and game_ok
        install_btn = ctk.CTkButton(
            ctrl_col,
            text="安装",
            width=52,
            height=30,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=ACCENT_BLUE if can_single_install else BG_CARD,
            hover_color=ACCENT_BLUE_HOVER if can_single_install else BG_CARD_HOVER,
            border_width=0 if can_single_install else 1,
            border_color=BORDER_SUBTLE,
            text_color="#FFFFFF" if can_single_install else TEXT_MUTED,
            corner_radius=8,
            state="normal" if (can_single_install and not self.busy) else "disabled",
            command=lambda pid=pack.pack_id: (
                self._deploy_single_pack(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        install_btn.pack(side="left", padx=(0, 6))

        del_btn = ctk.CTkButton(
            ctrl_col,
            text="移除",
            width=50,
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color="transparent",
            hover_color=DANGER_BG,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_MUTED,
            corner_radius=8,
            command=lambda pid=pack.pack_id: (
                self._delete_pack(p) if (p := self._pack_by_id(pid)) else None
            ),
        )
        del_btn.pack(side="left")

        self._pack_row_ui[pack.pack_id] = {
            "card": card,
            "sel_var": sel_var,
            "sel_cb": sel_cb,
            "target_var": target_var,
            "target_menu": target_menu,
            "settings_btn": settings_btn,
            "install_btn": install_btn,
            "del_btn": del_btn,
            "reinstall_tag": reinstall_tag,
        }

    def _add_tag(self, parent, text: str, bg: str, fg: str) -> None:
        ctk.CTkLabel(
            parent,
            text=text,
            font=(FONT_FAMILY, 10, "bold"),
            fg_color=bg,
            text_color=fg,
            corner_radius=6,
            padx=8,
            pady=2,
        ).pack(side="left", padx=(0, 6))

    def _update_buttons(self) -> None:
        assigned_ids = {p.pack_id for p in self.packs if p.enabled}
        selected_count = len(self.selected_pack_ids & assigned_ids)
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
        self.select_all_cb.configure(
            state="normal" if (not self.busy and bool(assigned_ids)) else "disabled"
        )
        for pid, ui in self._pack_row_ui.items():
            p = self._pack_by_id(pid)
            is_assigned = bool(p and p.enabled)
            can_install = is_assigned and game_ok
            try:
                ui["sel_cb"].configure(
                    state="normal" if (not self.busy and is_assigned) else "disabled"
                )
                ui["target_menu"].configure(state=state_normal)
                ui["settings_btn"].configure(state=state_normal)
                ui["install_btn"].configure(
                    state="normal" if (not self.busy and can_install) else "disabled"
                )
                ui["del_btn"].configure(state=state_normal)
            except Exception:
                pass

        deploy_label = (
            f"一键安装已选 ({selected_count})" if selected_count > 0 else "一键安装已选"
        )
        self.btn_deploy.configure(
            text=deploy_label,
            state="normal" if (not self.busy and game_ok and selected_count > 0) else "disabled",
        )
        self.btn_undeploy.configure(
            state="normal" if (not self.busy and deployed) else "disabled"
        )

    # ---- Background Runner -----------------------------------------------

    def _run_async(self, status_text: str, worker, on_success) -> None:
        if self.busy:
            return
        self.busy = True
        self.status_label.configure(text=status_text, text_color=TEXT_PRIMARY)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.progress.start()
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
        self.progress.stop()
        self.progress.grid_forget()
        self._set_drop_hover(False)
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
                text="已开启：PvP 开战仅己方显示 Mod 皮肤（需重新点击「安装」或「一键安装已选」生效）",
                text_color=TAG_WARN_TEXT if deployed else TAG_HERO_TEXT,
            )
        else:
            self.status_label.configure(
                text="已关闭：PvP 开战双方同皮肤均显示 Mod（需重新点击「安装」或「一键安装已选」生效）",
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
        self._set_drop_hover(False)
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

        if existing_matches:
            listing = "\n".join(existing_matches[:6])
            if len(existing_matches) > 6:
                listing += f"\n…等共 {len(existing_matches)} 个"
            if not messagebox.askyesno(
                "覆盖已有皮肤包",
                f"以下皮肤包已存在于本地：\n\n{listing}\n\n"
                "是否覆盖更新？（原有的立绘位置缩放与自定义语音设置将自动保留）",
                parent=self,
            ):
                return

        def _worker() -> tuple[list[PackInfo], list[str]]:
            imported: list[PackInfo] = []
            errors: list[str] = []
            for archive in archives:
                try:
                    info, _ = self.service.import_zip(
                        archive, auto_assign=False, preserve_user_settings=True
                    )
                    imported.append(info)
                except Exception as exc:
                    get_logger().error("导入皮肤包失败 (%s): %s", archive.name, exc, exc_info=True)
                    errors.append(f"{archive.name}：{translate_runtime_warning(str(exc))}")
            return imported, errors

        def _done(res: tuple[list[PackInfo], list[str]]) -> None:
            imported, errors = res
            if imported:
                names = "、".join(info.name for info in imported)
                any_deployed_dirty = any(p.deployed for p in imported)
                if any_deployed_dirty:
                    self.status_label.configure(
                        text=f"已更新：{names}（原有设置已保留，请重新点击「安装」生效）",
                        text_color=TAG_WARN_TEXT,
                    )
                else:
                    self.status_label.configure(
                        text=f"已导入：{names}，请在列表中选择替换角色",
                        text_color=TAG_DEPLOYED_TEXT,
                    )
            if errors:
                messagebox.showerror("导入失败", "\n\n".join(errors), parent=self)

        self._run_async(f"正在导入 {len(archives)} 个皮肤包…", _worker, _done)

    def _assign_pack_target_by_id(self, pack_id: str, choice: str) -> None:
        pack = self._pack_by_id(pack_id)
        if pack is not None:
            self._assign_pack_target(pack, choice)

    def _assign_pack_target(self, pack: PackInfo, choice: str) -> None:
        if self.busy:
            return
        adapter_id = None if choice == UNASSIGNED_LABEL else self._label_to_adapter.get(choice)
        if adapter_id == pack.assigned_adapter_id:
            return
        try:
            self.service.assign_pack(pack.pack_id, adapter_id, allow_replace=False)
        except ValueError as err:
            msg = str(err)
            # Snap dropdown back immediately in-place (zero flicker / zero disk reload)
            self._update_pack_row_in_place(pack.pack_id)
            if "一名角色只能安装一个皮肤" in msg:
                self.status_label.configure(text=msg, text_color=TAG_WARN_TEXT)
                messagebox.showwarning("提示", "一名角色只能安装一个皮肤", parent=self)
            else:
                messagebox.showerror("分配失败", msg, parent=self)
            return
        except Exception as err:
            self._update_pack_row_in_place(pack.pack_id)
            messagebox.showerror("分配失败", translate_runtime_warning(str(err)), parent=self)
            return

        # Update in-memory PackInfo and single card widgets in place (instant, no flicker!)
        hero_opt = (
            next((o for o in self.hero_options if o.adapter_id == adapter_id), None)
            if adapter_id
            else None
        )
        updated_pack = replace(
            pack,
            assigned_adapter_id=adapter_id,
            assigned_hero=hero_opt.hero if hero_opt else None,
            assigned_hero_display=hero_opt.display_name if hero_opt else None,
        )
        self.packs = [
            updated_pack if p.pack_id == pack.pack_id else p for p in self.packs
        ]

        if adapter_id is None:
            self.selected_pack_ids.discard(pack.pack_id)
            if pack.deployed:
                self.status_label.configure(
                    text=f"已取消「{pack.name}」的角色分配（需重新安装或「一键还原」才会生效）",
                    text_color=TAG_WARN_TEXT,
                )
            else:
                self.status_label.configure(
                    text=f"已取消「{pack.name}」的分配",
                    text_color=TEXT_SECONDARY,
                )
        else:
            self.selected_pack_ids.add(pack.pack_id)
            if pack.deployed and pack.deployed_hero_display != choice:
                self.status_label.configure(
                    text=f"已切换角色为 {choice} ← {pack.name}（请重新点击「安装」或「一键安装已选」生效）",
                    text_color=TAG_WARN_TEXT,
                )
            else:
                self.status_label.configure(
                    text=f"已分配：{choice} ← {pack.name}（点击「安装」或「一键安装已选」生效）",
                    text_color=TAG_HERO_TEXT,
                )
        self._update_pack_row_in_place(pack.pack_id)
        self._sync_selection_header()
        self._update_buttons()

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
            if pack.deployed:
                self.status_label.configure(
                    text=f"已保存「{pack.name}」的皮肤设置（请重新点击「安装」或「一键安装已选」生效）",
                    text_color=TAG_WARN_TEXT,
                )
            else:
                self.status_label.configure(
                    text=f"已保存「{pack.name}」的皮肤设置，点击「安装」或「一键安装已选」生效",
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

    def _delete_pack(self, pack: PackInfo) -> None:
        if self.busy:
            return
        extra = "\n该皮肤当前已安装，移除后请重新安装或一键还原。" if pack.deployed else ""
        if not messagebox.askyesno(
            "移除皮肤包",
            f"确定移除「{pack.name}」？{extra}",
            parent=self,
        ):
            return
        self.selected_pack_ids.discard(pack.pack_id)
        self.service.delete_pack(pack.pack_id)
        self.status_label.configure(text=f"已移除：{pack.name}", text_color=TEXT_SECONDARY)
        self.refresh_all()

    def _deploy_single_pack(self, pack: PackInfo) -> None:
        if self.busy:
            return
        if not pack.enabled:
            messagebox.showinfo("提示", f"请先为「{pack.name}」选择替换角色。", parent=self)
            return
        self._confirm_and_deploy([pack], single_mode=True)

    def _deploy_clicked(self) -> None:
        if self.busy:
            return
        selected_packs = [
            p for p in self.packs if p.enabled and p.pack_id in self.selected_pack_ids
        ]
        if not selected_packs:
            messagebox.showinfo("提示", "请先为皮肤选择替换角色并勾选要安装的皮肤。", parent=self)
            return
        self._confirm_and_deploy(selected_packs, single_mode=False)

    def _confirm_and_deploy(
        self,
        target_packs: list[PackInfo],
        *,
        single_mode: bool,
    ) -> None:
        status = self.service.get_game_status()
        if not status.found:
            messagebox.showerror("未找到游戏", "请先选择游戏目录。", parent=self)
            return

        summary_lines = [
            f"• {p.assigned_hero_display}  ←  {p.name}"
            for p in target_packs
        ]
        notes = []
        if single_mode and status.deployed:
            other_deployed = [
                pid for pid in status.deployed_pack_ids
                if pid.casefold() != target_packs[0].pack_id.casefold()
            ]
            if other_deployed:
                notes.append(
                    "提示：单独安装将仅保留本套皮肤生效；如需同时安装多套，请勾选后点击「一键安装已选」。"
                )
        if self.service.pvp_player_only:
            notes.append("PvP 仅己方显示：已开启（同皮肤对手显示原版动态立绘）。")
        if not status.bepinex_ready:
            notes.append("首次安装将自动配置 BepInEx 5.4.23.5。")
        if status.external_manager_conflict:
            notes.append("警告：检测到其他管理器插件，可能与原备份冲突。")
        if status.game_update_detected:
            notes.append("提示：检测到游戏版本已更新，本次安装将按最新游戏文件重新构建。")

        header_line = (
            "确认关闭游戏并单独安装以下皮肤？"
            if single_mode
            else f"确认关闭游戏并一键安装已选的 {len(target_packs)} 套皮肤？"
        )
        confirm_msg = f"{header_line}\n\n" + "\n".join(summary_lines)
        if notes:
            confirm_msg += "\n\n" + "\n".join(notes)

        dialog_title = "单独安装皮肤" if single_mode else "一键安装已选皮肤"
        if not messagebox.askyesno(dialog_title, confirm_msg, parent=self):
            return

        pack_ids = [p.pack_id for p in target_packs]

        def _done(result: DeployResult) -> None:
            names = "\n".join(f"• {item}" for item in result.deployed_packs)
            msg = f"安装完成：\n\n{names}"
            if result.warnings:
                msg += f"\n\n兼容提示 ({len(result.warnings)})：\n" + "\n".join(
                    f"- {w}" for w in result.warnings[:4]
                )
            self.status_label.configure(
                text=f"已安装 {len(result.deployed_packs)} 套皮肤",
                text_color=TAG_DEPLOYED_TEXT,
            )
            messagebox.showinfo("安装完成", msg, parent=self)

        self._run_async(
            f"正在安装 {len(pack_ids)} 套皮肤…",
            lambda ids=pack_ids: self.service.deploy_packs(ids),
            _done,
        )

    def _undeploy_clicked(self) -> None:
        if self.busy:
            return
        if not messagebox.askyesno(
            "一键还原",
            "确认关闭游戏并恢复原版文件？（本地皮肤包会保留）",
            parent=self,
        ):
            return

        def _done(_removed: list[str]) -> None:
            self.status_label.configure(text="已还原为游戏原版", text_color=TAG_DEPLOYED_TEXT)
            messagebox.showinfo("还原完成", "游戏已恢复为原版状态。", parent=self)

        self._run_async("正在还原原版…", self.service.undeploy_all, _done)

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

    def check_updates_async(self, *, silent: bool = False) -> None:
        """Check GitHub Releases for a newer version in a background thread."""
        self._startup_update_job = None
        if self._checking_update:
            return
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
                self._pending_update_result = (silent, None, str(exc))
            else:
                self._pending_update_result = (silent, info, None)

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

        silent, info, err = pending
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
            if not silent:
                self.status_label.configure(
                    text=f"发现新版本 {info.tag_name}",
                    text_color=TAG_DEPLOYED_TEXT,
                )
                UpdateDialog(self, info)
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

    def _open_available_update(self) -> None:
        if self._available_update is not None:
            UpdateDialog(self, self._available_update)
        else:
            self.check_updates_async(silent=False)


def _run_self_check(output_file: Path | None = None) -> int:
    """Verify bundled resources, dependencies, and isolated service inside EXE."""
    import json
    import UnityPy  # noqa: F401
    from core.app_logging import get_logger as _get_logger  # noqa: F401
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
    from ui.settings_dialog import SkinSettingsDialog as _Dlg  # noqa: F401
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


def main() -> int:
    if "--self-check" in sys.argv:
        idx = sys.argv.index("--self-check")
        out = Path(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else None
        return _run_self_check(out)
    get_logger().info("启动 %s", APP_TITLE)
    app = BazaarSkinLiteApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
