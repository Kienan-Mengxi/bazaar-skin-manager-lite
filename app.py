#!/usr/bin/env python3
"""BazaarSkinLite - Minimalist dark-mode skin importer & deployer for The Bazaar."""

from __future__ import annotations

import os
import sys
import threading
import time
import tkinter as tk
import traceback
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[assignment]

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

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from core.lite_service import (
    DeployResult,
    GameStatus,
    HeroOption,
    LiteSkinService,
    PackInfo,
)
from core.paths import spine_preview_background_path
from core.portrait_frame import (
    render_portrait_preview_with_frame,
    render_standing_preview,
)
from core.spine_static_preview import (
    HERO_ROOT_X,
    HERO_ROOT_Y,
    READY_CENTER_X,
    READY_CENTER_Y,
    READY_HEIGHT,
    READY_WIDTH,
    REFERENCE_HEIGHT,
    REFERENCE_WIDTH,
)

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


def _pil_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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

        self.service = LiteSkinService()
        self.hero_options: list[HeroOption] = self.service.hero_options()
        self._label_to_adapter: dict[str, str] = {
            opt.display_name: opt.adapter_id for opt in self.hero_options
        }
        self._adapter_to_label: dict[str, str] = {
            opt.adapter_id: opt.display_name for opt in self.hero_options
        }

        self.busy = False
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
        self.refresh_all()

    # ---- UI Construction -------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # 1. Header bar
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 10))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text=APP_TITLE,
            font=(FONT_FAMILY, 20, "bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        right_header = ctk.CTkFrame(header, fg_color="transparent")
        right_header.grid(row=0, column=2, sticky="e")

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
            command=self.refresh_all,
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

    def refresh_all(self) -> None:
        self.game_status = self.service.get_game_status()
        self.packs = self.service.list_packs()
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
                row=1, column=0, columnspan=5, sticky="ew", padx=12, pady=(0, 10)
            )
        else:
            self.conflict_banner.grid_forget()

    def _pack_by_id(self, pack_id: str) -> PackInfo | None:
        return next((p for p in self.packs if p.pack_id == pack_id), None)

    def _get_cached_thumbnail(self, path: Path | None, fallback_text: str, size: int = 58) -> ctk.CTkImage:
        mtime = 0
        key_path = ""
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
            needs_reinstall = bool(
                pack.deployed
                and pack.assigned_hero_display != pack.deployed_hero_display
            )
            if needs_reinstall:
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
            text=pack.name,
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

        reinstall_tag = ctk.CTkLabel(
            tags_row,
            text="角色已变更 · 需重新安装",
            font=(FONT_FAMILY, 10, "bold"),
            fg_color=TAG_WARN_BG,
            text_color=TAG_WARN_TEXT,
            corner_radius=6,
            padx=8,
            pady=2,
        )
        if pack.deployed and pack.assigned_hero_display != pack.deployed_hero_display:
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
        self.btn_refresh.configure(state=state_normal)
        self.btn_open_data.configure(state=state_normal)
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
                self.after(0, lambda e=exc, t=tb: self._finish_error(e, t))
            else:
                self.after(0, lambda r=result: self._finish_ok(r, on_success))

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

    def _finish_error(self, error: Exception, _tb: str) -> None:
        self._stop_busy()
        self.status_label.configure(text=f"失败：{error}", text_color=DANGER_TEXT)
        messagebox.showerror("操作失败", str(error), parent=self)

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
        if enabled:
            self.status_label.configure(
                text="已开启：PvP 开战仅己方显示 Mod 皮肤（点击「安装皮肤」生效）",
                text_color=TAG_HERO_TEXT,
            )
        else:
            self.status_label.configure(
                text="已关闭：PvP 开战双方同皮肤均显示 Mod（点击「安装皮肤」生效）",
                text_color=TEXT_SECONDARY,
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
            messagebox.showerror("无效目录", str(err), parent=self)
            return
        self.status_label.configure(text="已更新游戏目录", text_color=TEXT_SECONDARY)
        self.refresh_all()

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
        def _worker() -> tuple[list[PackInfo], list[str]]:
            imported: list[PackInfo] = []
            errors: list[str] = []
            for archive in archives:
                try:
                    info, _ = self.service.import_zip(archive, auto_assign=False)
                    imported.append(info)
                except Exception as exc:
                    errors.append(f"{archive.name}：{exc}")
            return imported, errors

        def _done(res: tuple[list[PackInfo], list[str]]) -> None:
            imported, errors = res
            if imported:
                names = "、".join(info.name for info in imported)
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
            messagebox.showerror("分配失败", str(err), parent=self)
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
            messagebox.showerror("无法打开设置窗口", str(err), parent=self)
            return
        has_visual = bool(
            placement["has_spine"] or placement["has_portrait"] or placement["has_standing"]
        )
        has_voices = bool(voice_data.get("voices"))
        if not (has_visual or has_voices):
            messagebox.showinfo("提示", "该皮肤包暂无可调整的立绘、头像或语音资源。", parent=self)
            return

        def _on_saved() -> None:
            self.status_label.configure(
                text=f"已保存「{pack.name}」的皮肤设置，点击「安装」生效",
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

        def _done(removed: list[str]) -> None:
            self.status_label.configure(text="已还原为游戏原版", text_color=TAG_DEPLOYED_TEXT)
            messagebox.showinfo("还原完成", "游戏已恢复为原版状态。", parent=self)

        self._run_async("正在还原原版…", self.service.undeploy_all, _done)


class SkinSettingsDialog(ctk.CTkToplevel):
    """Unified dark-theme settings dialog with split sections: 立绘调整 & 语音调整."""

    SECTION_VISUAL = "立绘调整"
    SECTION_VOICE = "语音调整"

    TAB_SPINE = "动态立绘"
    TAB_PORTRAIT = "局内头像"
    TAB_STANDING = "静态立绘"

    def __init__(
        self,
        parent: BazaarSkinLiteApp,
        service: LiteSkinService,
        pack: PackInfo,
        placement: dict,
        voice_data: dict | None = None,
        *,
        on_saved,
    ) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.service = service
        self.pack = pack
        self.placement = placement
        self.voice_data = voice_data or {"voices": [], "slots": []}
        self.on_saved = on_saved

        self.title(f"皮肤设置 - {pack.name}")
        self.geometry("920x690")
        self.minsize(820, 580)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        self.grab_set()

        # Available visual tabs
        self.tabs: list[str] = []
        if placement["has_spine"]:
            self.tabs.append(self.TAB_SPINE)
        if placement["has_portrait"]:
            self.tabs.append(self.TAB_PORTRAIT)
        if placement["has_standing"] and not placement["has_spine"]:
            self.tabs.append(self.TAB_STANDING)
        self.has_visual = bool(self.tabs)
        self.current_tab = self.tabs[0] if self.tabs else self.TAB_SPINE

        # Voice state
        self.voices = list(self.voice_data.get("voices") or [])
        self.has_voices = bool(self.voices)
        self._voice_by_file = {v.file: v for v in self.voices}
        self.slots = list(self.voice_data.get("slots") or [])
        self.slot_assignments: dict[str, list[str]] = {
            s["logical_slot"]: list(s.get("assigned_files") or [])
            for s in self.slots
        }
        self.slot_defaults: dict[str, list[str]] = {
            s["logical_slot"]: list(s.get("default_files") or [])
            for s in self.slots
        }
        self.selected_slot: str = (
            self.slots[0]["logical_slot"] if self.slots else ""
        )
        self._playing_file: str | None = None
        self._play_timer: str | None = None
        self._slot_widgets: dict[str, tuple[ctk.CTkFrame, ctk.CTkLabel, ctk.CTkLabel]] = {}
        self._voice_row_widgets: dict[str, tuple[ctk.CTkFrame, ctk.BooleanVar, ctk.CTkButton]] = {}
        self._search_var = ctk.StringVar(value="")

        self.current_section = (
            self.SECTION_VISUAL if self.has_visual else self.SECTION_VOICE
        )

        # Spine state
        sp = placement["spine"]
        self.spine_x = float(sp["root_x_offset"])
        self.spine_y = float(sp["root_y_offset"])
        self.spine_scale = float(sp["scale_multiplier"])
        self.spine_anim = str(sp["animation"])
        self.spine_pvp_anim = str(sp.get("pvp_animation") or "")
        self.spine_animations: list[str] = [self.spine_anim]
        self.PVP_SAME_LABEL = "不切换（同平时循环）"
        self._pvp_label_to_value: dict[str, str] = {self.PVP_SAME_LABEL: ""}
        self._pvp_value_to_label: dict[str, str] = {"": self.PVP_SAME_LABEL}
        self.spine_pose = None
        self.spine_runtime = None
        self.spine_metrics = None
        self.spine_loading = False
        self.spine_error: str | None = None
        self._gl_renderer = None
        self._spine_playing = True
        self._spine_preview_anim: str = self.spine_anim
        self._spine_anim_elapsed = 0.0
        self._spine_last_tick = 0.0
        self._anim_job: str | None = None
        self._spinner_job: str | None = None
        self._spinner_angle = 0.0
        self._pending_spine_result: tuple[dict | None, str | None] | None = None
        self._cached_bg_key: tuple[int, int] | None = None
        self._cached_bg_dim: Image.Image | None = None
        self._spine_canvas_scale = 0.0
        self._spine_game_ppu = 0.0
        self._spine_bg_image: Image.Image | None = None
        bg_path = spine_preview_background_path()
        if bg_path.is_file():
            try:
                with Image.open(bg_path) as loaded_bg:
                    self._spine_bg_image = loaded_bg.convert("RGBA")
            except Exception:
                self._spine_bg_image = None

        # Portrait state
        pt = placement["portrait"]
        self.portrait_x = float(pt["offset_x"])
        self.portrait_y = float(pt["offset_y"])
        self.portrait_scale = float(pt["scale"])
        self._portrait_src: Image.Image | None = None
        if placement["portrait_path"] and Path(placement["portrait_path"]).is_file():
            with Image.open(placement["portrait_path"]) as loaded:
                self._portrait_src = loaded.convert("RGBA")

        # Standing state
        st = placement["standing"]
        self.standing_x = float(st["offset_x"])
        self.standing_y = float(st["offset_y"])
        self.standing_scale = float(st["scale"])
        self._standing_src: Image.Image | None = None
        if placement["standing_path"] and Path(placement["standing_path"]).is_file():
            with Image.open(placement["standing_path"]) as loaded:
                self._standing_src = loaded.convert("RGBA")

        # Drag / render state
        self._drag_origin: tuple[int, int, float, float] | None = None
        self._render_job: str | None = None
        self._canvas_photo: ImageTk.PhotoImage | None = None
        self._syncing_sliders = False

        self._build_ui()
        if self.has_visual:
            self._switch_tab(self.current_tab)
        if self.has_voices:
            self._render_slot_list()
            if self.selected_slot:
                self._select_slot(self.selected_slot)
        self._switch_section(self.current_section)
        if placement["has_spine"]:
            self._load_spine_async()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Top header bar with primary section switcher (立绘调整 | 语音调整)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            top,
            text=self.pack.name,
            font=(FONT_FAMILY, 16, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.section_selector = ctk.CTkSegmentedButton(
            top,
            values=[self.SECTION_VISUAL, self.SECTION_VOICE],
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=BG_CARD,
            selected_color=ACCENT_BLUE,
            selected_hover_color=ACCENT_BLUE_HOVER,
            unselected_color=BG_CARD,
            unselected_hover_color=BG_CARD_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._switch_section,
        )
        self.section_selector.set(self.current_section)
        self.section_selector.grid(row=0, column=1, sticky="e")

        # Main section container (hosts visual_frame or voice_frame)
        self.section_container = ctk.CTkFrame(self, fg_color="transparent")
        self.section_container.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        self.section_container.grid_columnconfigure(0, weight=1)
        self.section_container.grid_rowconfigure(0, weight=1)

        self._build_visual_section()
        self._build_voice_section()

        # Unified bottom buttons
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 16))
        footer.grid_columnconfigure(1, weight=1)

        self.btn_reset_section = ctk.CTkButton(
            footer,
            text="恢复默认",
            width=112,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self._reset_active_section,
        )
        self.btn_reset_section.grid(row=0, column=0, sticky="w")

        right_btns = ctk.CTkFrame(footer, fg_color="transparent")
        right_btns.grid(row=0, column=2, sticky="e")

        ctk.CTkButton(
            right_btns,
            text="取消",
            width=82,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self.destroy,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_btns,
            text="保存设置",
            width=110,
            height=34,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            command=self._save_and_close,
        ).pack(side="left")

    def _build_visual_section(self) -> None:
        self.visual_frame = ctk.CTkFrame(self.section_container, fg_color="transparent")
        self.visual_frame.grid_columnconfigure(0, weight=1)

        if not self.has_visual:
            self.visual_frame.grid_rowconfigure(0, weight=1)
            empty_card = ctk.CTkFrame(
                self.visual_frame,
                fg_color=BG_CARD,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=12,
            )
            empty_card.grid(row=0, column=0, sticky="nsew")
            ctk.CTkLabel(
                empty_card,
                text="该皮肤包暂无可调整的立绘或头像资源",
                font=(FONT_FAMILY, 13),
                text_color=TEXT_MUTED,
            ).pack(expand=True)
            return

        row_cursor = 0
        if len(self.tabs) > 1:
            sub_bar = ctk.CTkFrame(self.visual_frame, fg_color="transparent")
            sub_bar.grid(row=row_cursor, column=0, sticky="ew", pady=(0, 8))
            sub_bar.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                sub_bar,
                text="调整项目",
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).grid(row=0, column=0, sticky="w")
            self.tab_selector = ctk.CTkSegmentedButton(
                sub_bar,
                values=self.tabs,
                font=(FONT_FAMILY, 11, "bold"),
                fg_color=BG_CARD,
                selected_color=ACCENT_BLUE,
                selected_hover_color=ACCENT_BLUE_HOVER,
                unselected_color=BG_CARD,
                unselected_hover_color=BG_CARD_HOVER,
                text_color=TEXT_PRIMARY,
                corner_radius=8,
                command=self._switch_tab,
            )
            self.tab_selector.set(self.current_tab)
            self.tab_selector.grid(row=0, column=1, sticky="e")
            row_cursor += 1

        self.visual_frame.grid_rowconfigure(row_cursor, weight=1)

        # Preview canvas container
        preview_card = ctk.CTkFrame(
            self.visual_frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        preview_card.grid(row=row_cursor, column=0, sticky="nsew", pady=(0, 10))
        preview_card.grid_columnconfigure(0, weight=1)
        preview_card.grid_rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            preview_card,
            bg="#11151C",
            highlightthickness=0,
            cursor="fleur",
        )
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=10, pady=(10, 6))
        self.canvas.bind("<Configure>", lambda _e: self._schedule_render())
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)

        hint_bar = ctk.CTkFrame(preview_card, fg_color="transparent")
        hint_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        hint_bar.grid_columnconfigure(0, weight=1)

        self.preview_hint = ctk.CTkLabel(
            hint_bar,
            text="左键拖动调整位置 · 滚轮缩放大小",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.preview_hint.grid(row=0, column=0, sticky="w")

        self.btn_toggle_play = ctk.CTkButton(
            hint_bar,
            text="⏸ 暂停",
            width=72,
            height=24,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            command=self._toggle_play,
        )

        # Sliders card
        ctrl_card = ctk.CTkFrame(
            self.visual_frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        ctrl_card.grid(row=row_cursor + 1, column=0, sticky="ew")
        ctrl_card.grid_columnconfigure(1, weight=1)
        ctrl_card.grid_columnconfigure(4, weight=1)

        # Row 0: X and Y
        ctk.CTkLabel(
            ctrl_card, text="水平偏移 X", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        ).grid(row=0, column=0, padx=(14, 8), pady=(12, 6), sticky="w")
        self.slider_x = ctk.CTkSlider(
            ctrl_card,
            from_=-500,
            to=500,
            number_of_steps=1000,
            progress_color=ACCENT_BLUE,
            command=self._on_slider_x,
        )
        self.slider_x.grid(row=0, column=1, sticky="ew", pady=(12, 6))
        self.val_x = ctk.CTkLabel(
            ctrl_card, text="0.0", width=54, font=(FONT_FAMILY, 11), text_color=TEXT_PRIMARY
        )
        self.val_x.grid(row=0, column=2, padx=(6, 14), pady=(12, 6))

        ctk.CTkLabel(
            ctrl_card, text="垂直偏移 Y", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        ).grid(row=0, column=3, padx=(4, 8), pady=(12, 6), sticky="w")
        self.slider_y = ctk.CTkSlider(
            ctrl_card,
            from_=-500,
            to=500,
            number_of_steps=1000,
            progress_color=ACCENT_BLUE,
            command=self._on_slider_y,
        )
        self.slider_y.grid(row=0, column=4, sticky="ew", pady=(12, 6))
        self.val_y = ctk.CTkLabel(
            ctrl_card, text="0.0", width=54, font=(FONT_FAMILY, 11), text_color=TEXT_PRIMARY
        )
        self.val_y.grid(row=0, column=5, padx=(6, 14), pady=(12, 6))

        # Row 1: Scale + optional animation picker
        ctk.CTkLabel(
            ctrl_card, text="缩放比例", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        ).grid(row=1, column=0, padx=(14, 8), pady=(4, 12), sticky="w")
        self.slider_scale = ctk.CTkSlider(
            ctrl_card,
            from_=0.2,
            to=2.5,
            number_of_steps=230,
            progress_color=ACCENT_BLUE,
            command=self._on_slider_scale,
        )
        self.slider_scale.grid(row=1, column=1, sticky="ew", pady=(4, 12))
        self.val_scale = ctk.CTkLabel(
            ctrl_card, text="1.00x", width=54, font=(FONT_FAMILY, 11), text_color=TEXT_PRIMARY
        )
        self.val_scale.grid(row=1, column=2, padx=(6, 14), pady=(4, 12))

        self.anim_label = ctk.CTkLabel(
            ctrl_card, text="平时循环", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        )
        self.anim_var = ctk.StringVar(value=self.spine_anim)
        self.anim_menu = ctk.CTkOptionMenu(
            ctrl_card,
            variable=self.anim_var,
            values=self.spine_animations,
            width=180,
            height=28,
            font=(FONT_FAMILY, 11),
            dropdown_font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            button_color="#252D3D",
            button_hover_color="#323D52",
            dropdown_fg_color=BG_CARD,
            dropdown_hover_color=BG_CARD_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._on_anim_changed,
        )

        self.pvp_anim_label = ctk.CTkLabel(
            ctrl_card, text="开战演出 (PvP)", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        )
        pvp_choices = self._rebuild_pvp_choices(self.spine_animations)
        pvp_initial = self._pvp_value_to_label.get(
            self.spine_pvp_anim,
            self.spine_pvp_anim if self.spine_pvp_anim else self.PVP_SAME_LABEL,
        )
        if pvp_initial not in pvp_choices:
            pvp_choices.append(pvp_initial)
            self._pvp_label_to_value[pvp_initial] = self.spine_pvp_anim
            self._pvp_value_to_label[self.spine_pvp_anim] = pvp_initial
        self.pvp_anim_var = ctk.StringVar(value=pvp_initial)
        self.pvp_anim_menu = ctk.CTkOptionMenu(
            ctrl_card,
            variable=self.pvp_anim_var,
            values=pvp_choices,
            width=210,
            height=28,
            font=(FONT_FAMILY, 11),
            dropdown_font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            button_color="#252D3D",
            button_hover_color="#323D52",
            dropdown_fg_color=BG_CARD,
            dropdown_hover_color=BG_CARD_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._on_pvp_anim_changed,
        )
        self.pvp_anim_hint = ctk.CTkLabel(
            ctrl_card,
            text="PvP 亮相立即播一次，播完切回平时循环",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )

    def _build_voice_section(self) -> None:
        self.voice_frame = ctk.CTkFrame(self.section_container, fg_color="transparent")
        self.voice_frame.grid_rowconfigure(0, weight=1)

        if not self.has_voices:
            self.voice_frame.grid_columnconfigure(0, weight=1)
            empty_card = ctk.CTkFrame(
                self.voice_frame,
                fg_color=BG_CARD,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=12,
            )
            empty_card.grid(row=0, column=0, sticky="nsew")
            ctk.CTkLabel(
                empty_card,
                text="该皮肤包不包含可配置的语音文件",
                font=(FONT_FAMILY, 13),
                text_color=TEXT_MUTED,
            ).pack(expand=True)
            return

        self.voice_frame.grid_columnconfigure(0, weight=0, minsize=280)
        self.voice_frame.grid_columnconfigure(1, weight=1)

        # Left pane: Game voice slots
        left_card = ctk.CTkFrame(
            self.voice_frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
            width=285,
        )
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_card.grid_propagate(False)
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(1, weight=1)

        left_header = ctk.CTkFrame(left_card, fg_color="transparent")
        left_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        left_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            left_header,
            text="游戏语音槽位",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.voice_summary_badge = ctk.CTkLabel(
            left_header,
            text="",
            font=(FONT_FAMILY, 10, "bold"),
            fg_color=TAG_AUDIO_BG,
            text_color=TAG_AUDIO_TEXT,
            corner_radius=8,
            padx=8,
            pady=2,
        )
        self.voice_summary_badge.grid(row=0, column=1, sticky="e")

        self.slot_scroll = ctk.CTkScrollableFrame(
            left_card,
            fg_color="transparent",
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.slot_scroll.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 8))
        self.slot_scroll.grid_columnconfigure(0, weight=1)

        # Right pane: Voice library selector for current slot
        right_card = ctk.CTkFrame(
            self.voice_frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        right_card.grid(row=0, column=1, sticky="nsew")
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(2, weight=1)

        slot_bar = ctk.CTkFrame(right_card, fg_color="transparent")
        slot_bar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        slot_bar.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(slot_bar, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="ew")

        self.slot_title_label = ctk.CTkLabel(
            title_col,
            text="",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.slot_title_label.pack(fill="x", anchor="w")

        self.slot_desc_label = ctk.CTkLabel(
            title_col,
            text="",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.slot_desc_label.pack(fill="x", anchor="w", pady=(2, 0))

        slot_btns = ctk.CTkFrame(slot_bar, fg_color="transparent")
        slot_btns.grid(row=0, column=1, sticky="ne", padx=(8, 0))

        ctk.CTkButton(
            slot_btns,
            text="恢复本槽默认",
            width=92,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self._reset_current_slot,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            slot_btns,
            text="清空（用原版）",
            width=96,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=DANGER_BG,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self._clear_current_slot,
        ).pack(side="left")

        search_bar = ctk.CTkFrame(right_card, fg_color="transparent")
        search_bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))
        search_bar.grid_columnconfigure(0, weight=1)

        self.search_entry = ctk.CTkEntry(
            search_bar,
            textvariable=self._search_var,
            placeholder_text="搜索皮肤语音名称、台词或文件名…",
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            placeholder_text_color=TEXT_MUTED,
            corner_radius=8,
        )
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self._search_var.trace_add("write", lambda *_: self._render_voice_list(sort_checked_first=False))

        self.slot_count_hint = ctk.CTkLabel(
            search_bar,
            text="",
            font=(FONT_FAMILY, 11),
            text_color=TAG_HERO_TEXT,
            anchor="e",
        )
        self.slot_count_hint.grid(row=0, column=1, sticky="e")

        self.voice_scroll = ctk.CTkScrollableFrame(
            right_card,
            fg_color="transparent",
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.voice_scroll.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self.voice_scroll.grid_columnconfigure(0, weight=1)

    def _switch_section(self, section: str) -> None:
        self.current_section = section
        self.section_selector.set(section)
        if section == self.SECTION_VISUAL:
            self._stop_audio()
            self.voice_frame.grid_forget()
            self.visual_frame.grid(row=0, column=0, sticky="nsew")
            self.btn_reset_section.configure(
                text="恢复立绘默认",
                state="normal" if self.has_visual else "disabled",
            )
            if self.has_visual:
                self._schedule_render()
                if self.current_tab == self.TAB_SPINE and self._gl_renderer is not None and self._spine_playing:
                    self._start_anim_loop()
        else:
            self._stop_anim_loop()
            self.visual_frame.grid_forget()
            self.voice_frame.grid(row=0, column=0, sticky="nsew")
            self.btn_reset_section.configure(
                text="全部恢复默认",
                state="normal" if self.has_voices else "disabled",
            )

    def _reset_active_section(self) -> None:
        if self.current_section == self.SECTION_VISUAL:
            if self.has_visual:
                self._reset_current_tab()
        else:
            if self.has_voices:
                self._reset_all_slots()

    # ---- Spine Async Loading & Live Animation ----------------------------

    def destroy(self) -> None:
        self._stop_audio()
        self._stop_spinner()
        self._stop_anim_loop()
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except Exception:
                pass
            self._render_job = None
        if self._gl_renderer is not None:
            try:
                self._gl_renderer.close()
            except Exception:
                pass
            self._gl_renderer = None
        super().destroy()

    def _start_spinner(self) -> None:
        self._stop_spinner()
        self._spinner_angle = 0.0
        self._tick_spinner()

    def _stop_spinner(self) -> None:
        if self._spinner_job is not None:
            try:
                self.after_cancel(self._spinner_job)
            except Exception:
                pass
            self._spinner_job = None

    def _tick_spinner(self) -> None:
        self._spinner_job = None
        if not self.winfo_exists() or not self.spine_loading:
            return
        pending = self._pending_spine_result
        if pending is not None:
            self._pending_spine_result = None
            ctx, err = pending
            self._on_spine_loaded(ctx, err)
            return
        self._spinner_angle = (self._spinner_angle + 18.0) % 360.0
        if self.current_section == self.SECTION_VISUAL and self.current_tab == self.TAB_SPINE:
            self._render_preview()
        self._spinner_job = self.after(35, self._tick_spinner)

    def _start_anim_loop(self) -> None:
        self._stop_anim_loop()
        if (
            self._gl_renderer is None
            or self.spine_runtime is None
            or not self._spine_playing
            or self.current_section != self.SECTION_VISUAL
            or self.current_tab != self.TAB_SPINE
        ):
            return
        self._spine_last_tick = time.perf_counter()
        self._anim_job = self.after(33, self._tick_anim)

    def _stop_anim_loop(self) -> None:
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _tick_anim(self) -> None:
        self._anim_job = None
        if (
            not self.winfo_exists()
            or self._gl_renderer is None
            or self.spine_runtime is None
            or not self._spine_playing
            or self.current_section != self.SECTION_VISUAL
            or self.current_tab != self.TAB_SPINE
        ):
            return
        now = time.perf_counter()
        dt = max(0.0, min(now - self._spine_last_tick, 0.1))
        self._spine_last_tick = now
        self._spine_anim_elapsed += dt
        self._render_preview()
        if (
            self.winfo_exists()
            and self._spine_playing
            and self.current_section == self.SECTION_VISUAL
            and self.current_tab == self.TAB_SPINE
        ):
            self._anim_job = self.after(33, self._tick_anim)

    def _toggle_play(self) -> None:
        self._spine_playing = not self._spine_playing
        self.btn_toggle_play.configure(text="⏸ 暂停" if self._spine_playing else "▶ 播放")
        if self._spine_playing:
            self._start_anim_loop()
        else:
            self._stop_anim_loop()

    def _load_spine_async(self) -> None:
        self.spine_loading = True
        self.spine_error = None
        self._pending_spine_result = None
        self._start_spinner()

        def _worker() -> None:
            try:
                ctx = self.service.prepare_spine_preview(
                    self.pack.pack_id, render_static_pose=False
                )
            except Exception as exc:
                self._pending_spine_result = (None, str(exc))
            else:
                self._pending_spine_result = (ctx, None)

        threading.Thread(target=_worker, daemon=True).start()

    def _rebuild_pvp_choices(self, anims: list[str]) -> list[str]:
        self._pvp_label_to_value = {self.PVP_SAME_LABEL: ""}
        self._pvp_value_to_label = {"": self.PVP_SAME_LABEL}
        choices = [self.PVP_SAME_LABEL]

        by_lower = {a.casefold(): a for a in anims}
        interact_name = by_lower.get("interact")
        special_name = by_lower.get("special")
        if interact_name and special_name:
            rand_val = f"{interact_name},{special_name}"
            rand_label = f"随机 ({interact_name} / {special_name})"
            choices.append(rand_label)
            self._pvp_label_to_value[rand_label] = rand_val
            self._pvp_value_to_label[rand_val] = rand_label

        for a in anims:
            if a == "idle":
                continue
            choices.append(a)
            self._pvp_label_to_value[a] = a
            self._pvp_value_to_label[a] = a
        return choices

    def _on_spine_loaded(self, ctx: dict | None, error: str | None) -> None:
        if not self.winfo_exists():
            return
        self.spine_loading = False
        self._stop_spinner()
        if error or ctx is None:
            self.spine_error = error or "预览加载失败"
        else:
            self.spine_runtime = ctx.get("runtime")
            self.spine_pose = ctx.get("pose")
            self.spine_metrics = ctx["metrics"]
            anims = list(ctx.get("animations") or [])
            if anims:
                self.spine_animations = anims
                self.anim_menu.configure(values=anims)
                if self.spine_anim not in anims:
                    self.spine_anim = (
                        ctx.get("default_animation")
                        or ("Idle" if "Idle" in anims else ("idle" if "idle" in anims else anims[0]))
                    )
                    self.anim_var.set(self.spine_anim)
                pvp_choices = self._rebuild_pvp_choices(anims)
                self.pvp_anim_menu.configure(values=pvp_choices)
                matched_label = self._pvp_value_to_label.get(self.spine_pvp_anim)
                if matched_label:
                    self.pvp_anim_var.set(matched_label)
                else:
                    self.spine_pvp_anim = ""
                    self.pvp_anim_var.set(self.PVP_SAME_LABEL)
            self._spine_preview_anim = self.spine_anim
            self._spine_anim_elapsed = 0.0

            # Initialize hardware OpenGL renderer on main UI thread for live animation
            if self.spine_runtime is not None:
                try:
                    from core.spine_gl_renderer import SpineGLRenderer

                    self._gl_renderer = SpineGLRenderer(
                        self.spine_runtime,
                        background_image=self._spine_bg_image,
                        preloaded_pages=ctx.get("page_images"),
                    )
                    if self.current_tab == self.TAB_SPINE:
                        self.btn_toggle_play.grid(row=0, column=1, sticky="e")
                    self._start_anim_loop()
                except Exception:
                    self._gl_renderer = None
                    if self.spine_pose is None:
                        try:
                            from core.spine_static_preview import render_pose_pil

                            self.spine_pose = render_pose_pil(
                                self.spine_runtime,
                                animation=self._spine_preview_anim,
                                time=0.0,
                            )
                        except Exception as fb_err:
                            self.spine_error = str(fb_err)
        self._schedule_render()

    # ---- Tab & Slider Synchronization ------------------------------------

    def _switch_tab(self, tab: str) -> None:
        self.current_tab = tab
        self._sync_controls_from_state()
        if tab == self.TAB_SPINE:
            self.anim_label.grid(row=1, column=3, padx=(4, 8), pady=(4, 8), sticky="w")
            self.anim_menu.grid(row=1, column=4, columnspan=2, sticky="w", pady=(4, 8))
            self.pvp_anim_label.grid(row=2, column=0, padx=(14, 8), pady=(0, 12), sticky="w")
            self.pvp_anim_menu.grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 12))
            self.pvp_anim_hint.grid(row=2, column=3, columnspan=3, padx=(4, 14), pady=(0, 12), sticky="w")
            self.preview_hint.configure(text="左键拖动调整角色位置 · 滚轮缩放大小（蓝框为 READY 按钮参考区）")
            if self._gl_renderer is not None:
                self.btn_toggle_play.grid(row=0, column=1, sticky="e")
                if self._spine_playing:
                    self._start_anim_loop()
        else:
            self._stop_anim_loop()
            self.btn_toggle_play.grid_forget()
            self.anim_label.grid_forget()
            self.anim_menu.grid_forget()
            self.pvp_anim_label.grid_forget()
            self.pvp_anim_menu.grid_forget()
            self.pvp_anim_hint.grid_forget()
            if tab == self.TAB_PORTRAIT:
                self.preview_hint.configure(text="左键拖动调整头像位置 · 滚轮缩放大小（橙框内为游戏实机显示区域）")
            else:
                self.preview_hint.configure(text="左键拖动调整静态立绘位置 · 滚轮缩放大小")
        self._schedule_render()

    def _get_active_values(self) -> tuple[float, float, float]:
        if self.current_tab == self.TAB_SPINE:
            return self.spine_x, self.spine_y, self.spine_scale
        if self.current_tab == self.TAB_PORTRAIT:
            return self.portrait_x, self.portrait_y, self.portrait_scale
        return self.standing_x, self.standing_y, self.standing_scale

    def _set_active_values(self, x: float, y: float, scale: float) -> None:
        x = round(max(-500.0, min(500.0, x)), 1)
        y = round(max(-500.0, min(500.0, y)), 1)
        scale = round(max(0.2, min(2.5, scale)), 3)
        if self.current_tab == self.TAB_SPINE:
            self.spine_x, self.spine_y, self.spine_scale = x, y, scale
        elif self.current_tab == self.TAB_PORTRAIT:
            self.portrait_x, self.portrait_y, self.portrait_scale = x, y, scale
        else:
            self.standing_x, self.standing_y, self.standing_scale = x, y, scale

    def _sync_controls_from_state(self) -> None:
        x, y, s = self._get_active_values()
        self._syncing_sliders = True
        try:
            self.slider_x.set(x)
            self.slider_y.set(y)
            self.slider_scale.set(s)
            self.val_x.configure(text=f"{x:.1f}")
            self.val_y.configure(text=f"{y:.1f}")
            self.val_scale.configure(text=f"{s:.2f}x")
        finally:
            self._syncing_sliders = False

    def _on_slider_x(self, value: float) -> None:
        if self._syncing_sliders:
            return
        _x, y, s = self._get_active_values()
        self._set_active_values(float(value), y, s)
        self.val_x.configure(text=f"{self._get_active_values()[0]:.1f}")
        self._schedule_render()

    def _on_slider_y(self, value: float) -> None:
        if self._syncing_sliders:
            return
        x, _y, s = self._get_active_values()
        self._set_active_values(x, float(value), s)
        self.val_y.configure(text=f"{self._get_active_values()[1]:.1f}")
        self._schedule_render()

    def _on_slider_scale(self, value: float) -> None:
        if self._syncing_sliders:
            return
        x, y, _s = self._get_active_values()
        self._set_active_values(x, y, float(value))
        self.val_scale.configure(text=f"{self._get_active_values()[2]:.2f}x")
        self._schedule_render()

    def _on_anim_changed(self, value: str) -> None:
        self.spine_anim = value
        self._spine_preview_anim = value
        self._spine_anim_elapsed = 0.0
        self._schedule_render()

    def _on_pvp_anim_changed(self, value: str) -> None:
        self.spine_pvp_anim = self._pvp_label_to_value.get(value, value)
        if self.spine_pvp_anim:
            first_anim = self.spine_pvp_anim.split(",")[0].strip()
            if first_anim and first_anim in self.spine_animations:
                self._spine_preview_anim = first_anim
                self._spine_anim_elapsed = 0.0
                self._schedule_render()
        else:
            self._spine_preview_anim = self.spine_anim
            self._spine_anim_elapsed = 0.0
            self._schedule_render()

    def _reset_current_tab(self) -> None:
        if self.current_tab == self.TAB_SPINE:
            d = self.placement["spine_default"]
            self.spine_x = float(d["root_x_offset"])
            self.spine_y = float(d["root_y_offset"])
            self.spine_scale = float(d["scale_multiplier"])
            self.spine_anim = str(d["animation"])
            self.spine_pvp_anim = str(d.get("pvp_animation") or "")
            if self.spine_anim in self.spine_animations:
                self.anim_var.set(self.spine_anim)
            self.pvp_anim_var.set(
                self._pvp_value_to_label.get(self.spine_pvp_anim, self.PVP_SAME_LABEL)
            )
        elif self.current_tab == self.TAB_PORTRAIT:
            self.portrait_x, self.portrait_y, self.portrait_scale = 0.0, 0.0, 1.0
        else:
            self.standing_x, self.standing_y, self.standing_scale = 0.0, 0.0, 1.0
        self._sync_controls_from_state()
        self._schedule_render()

    # ---- Mouse Drag & Wheel ----------------------------------------------

    def _on_drag_start(self, event: tk.Event) -> None:
        x, y, _s = self._get_active_values()
        self._drag_origin = (event.x, event.y, x, y)

    def _on_drag_move(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        sx, sy, orig_x, orig_y = self._drag_origin
        dx = event.x - sx
        dy = event.y - sy
        _cx, _cy, cur_scale = self._get_active_values()

        if self.current_tab == self.TAB_SPINE:
            denom = self._spine_canvas_scale * self._spine_game_ppu
            if denom <= 0:
                return
            nx = orig_x + dx / denom
            ny = orig_y - dy / denom  # Spine Y axis points up
        else:
            preview_side = max(120, min(self.canvas.winfo_width(), self.canvas.winfo_height()) - 16)
            factor = 1024.0 / preview_side
            nx = orig_x + dx * factor
            ny = orig_y + dy * factor

        self._set_active_values(nx, ny, cur_scale)
        self._sync_controls_from_state()
        self._schedule_render()

    def _on_drag_end(self, _event: tk.Event) -> None:
        self._drag_origin = None

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        step = 0.05 if event.delta > 0 else -0.05
        x, y, s = self._get_active_values()
        self._set_active_values(x, y, s + step)
        self._sync_controls_from_state()
        self._schedule_render()

    # ---- Preview Rendering -----------------------------------------------

    def _schedule_render(self) -> None:
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except Exception:
                pass
        self._render_job = self.after(20, self._render_preview)

    def _render_preview(self) -> None:
        self._render_job = None
        if not self.winfo_exists() or not self.has_visual or self.current_section != self.SECTION_VISUAL:
            return
        w = max(1, self.canvas.winfo_width())
        h = max(1, self.canvas.winfo_height())
        if w < 80 or h < 80:
            return

        if self.current_tab == self.TAB_SPINE:
            frame = self._build_spine_frame(w, h)
        elif self.current_tab == self.TAB_PORTRAIT:
            frame = self._build_portrait_frame(w, h)
        else:
            frame = self._build_standing_frame(w, h)

        self._canvas_photo = ImageTk.PhotoImage(frame)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._canvas_photo, anchor="nw")

    def _draw_loading_spinner(self, frame: Image.Image) -> None:
        """Draw a smooth anti-aliased rotating loading ring centered on the preview frame."""
        w, h = frame.size
        cx, cy = w // 2, h // 2
        card_w, card_h = 220, 128
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay, "RGBA")
        odraw.rounded_rectangle(
            (cx - card_w // 2, cy - card_h // 2, cx + card_w // 2, cy + card_h // 2),
            radius=14,
            fill=(16, 20, 29, 215),
            outline=(46, 58, 79, 230),
            width=1,
        )
        frame.alpha_composite(overlay)

        # 2x supersampled circular spinner ring for crisp edges
        ss = 2
        ring_box = 56
        ring_img = Image.new("RGBA", (ring_box * ss, ring_box * ss), (0, 0, 0, 0))
        rdraw = ImageDraw.Draw(ring_img, "RGBA")
        pad = 6 * ss
        bbox = (pad, pad, ring_box * ss - pad, ring_box * ss - pad)
        rdraw.arc(bbox, start=0, end=360, fill=(45, 56, 76, 255), width=4 * ss)
        start_deg = self._spinner_angle
        rdraw.arc(bbox, start=start_deg, end=start_deg + 105, fill=(59, 130, 246, 255), width=4 * ss)
        ring_smooth = ring_img.resize((ring_box, ring_box), Image.Resampling.LANCZOS)
        frame.alpha_composite(ring_smooth, (cx - ring_box // 2, cy - 42))

        draw = ImageDraw.Draw(frame, "RGBA")
        draw.text(
            (cx, cy + 34),
            "正在加载动态立绘预览…",
            anchor="mm",
            font=_pil_font(13),
            fill=(220, 230, 245, 255),
        )

    def _build_spine_frame(self, width: int, height: int) -> Image.Image:
        display_w = min(width, round(height * 16 / 9))
        display_h = min(height, round(width * 9 / 16))
        ox = (width - display_w) // 2
        oy = (height - display_h) // 2
        frame_scale = display_w / REFERENCE_WIDTH

        if self.spine_loading:
            if self._cached_bg_key != (width, height) or self._cached_bg_dim is None:
                base = Image.new("RGBA", (width, height), (17, 21, 28, 255))
                if self._spine_bg_image is not None:
                    bg = self._spine_bg_image.resize((display_w, display_h), Image.Resampling.LANCZOS)
                    base.alpha_composite(bg, (ox, oy))
                dim = Image.new("RGBA", (width, height), (10, 13, 20, 110))
                base.alpha_composite(dim)
                self._cached_bg_key = (width, height)
                self._cached_bg_dim = base
            frame = self._cached_bg_dim.copy()
            self._draw_loading_spinner(frame)
            return frame

        if (
            self.spine_error
            or self.spine_metrics is None
            or (self._gl_renderer is None and self.spine_pose is None)
        ):
            frame = Image.new("RGBA", (width, height), (17, 21, 28, 255))
            if self._spine_bg_image is not None:
                bg = self._spine_bg_image.resize((display_w, display_h), Image.Resampling.LANCZOS)
                frame.alpha_composite(bg, (ox, oy))
            draw = ImageDraw.Draw(frame, "RGBA")
            draw.text(
                (width / 2, height / 2),
                f"预览不可用：{self.spine_error or '无有效骨骼数据'}",
                anchor="mm",
                font=_pil_font(13),
                fill=(252, 165, 165, 255),
            )
            return frame

        metrics = self.spine_metrics
        game_ppu = metrics.reference_pixels_per_spine_unit * self.spine_scale
        self._spine_canvas_scale = frame_scale
        self._spine_game_ppu = game_ppu
        root_x = ox + (HERO_ROOT_X + self.spine_x * game_ppu) * frame_scale
        root_y = oy + (REFERENCE_HEIGHT - HERO_ROOT_Y - self.spine_y * game_ppu) * frame_scale

        if self._gl_renderer is not None and self.spine_runtime is not None:
            evaluated = self.spine_runtime.evaluate_frame(
                self._spine_preview_anim,
                self._spine_anim_elapsed,
                loop=True,
            )
            frame = self._gl_renderer.render_viewport(
                evaluated,
                width,
                height,
                root_screen_x=root_x,
                root_screen_y=root_y,
                pixels_per_spine_unit=game_ppu * frame_scale,
                bg_rect=(ox, oy, display_w, display_h),
            )
        else:
            frame = Image.new("RGBA", (width, height), (17, 21, 28, 255))
            if self._spine_bg_image is not None:
                bg = self._spine_bg_image.resize((display_w, display_h), Image.Resampling.LANCZOS)
                frame.alpha_composite(bg, (ox, oy))
            pose = self.spine_pose
            pose_scale = game_ppu / pose.pixels_per_spine_unit * frame_scale
            pw = max(1, round(pose.image.width * pose_scale))
            ph = max(1, round(pose.image.height * pose_scale))
            pose_img = pose.image.resize((pw, ph), Image.Resampling.LANCZOS)
            ix = round(root_x + pose.min_x * game_ppu * frame_scale)
            iy = round(root_y - pose.max_y * game_ppu * frame_scale)
            frame.alpha_composite(pose_img, (ix, iy))

        # Draw READY button reference overlay
        draw = ImageDraw.Draw(frame, "RGBA")
        rcx = ox + READY_CENTER_X * frame_scale
        rcy = oy + (REFERENCE_HEIGHT - READY_CENTER_Y) * frame_scale
        rw = READY_WIDTH * frame_scale
        rh = READY_HEIGHT * frame_scale
        draw.rounded_rectangle(
            (rcx - rw / 2, rcy - rh / 2, rcx + rw / 2, rcy + rh / 2),
            radius=max(6, round(rh * 0.4)),
            fill=(14, 102, 166, 210),
            outline=(255, 207, 91, 240),
            width=max(2, round(4 * frame_scale)),
        )
        draw.text(
            (rcx, rcy),
            "READY",
            anchor="mm",
            font=_pil_font(max(12, round(18 * frame_scale * 4))),
            fill=(255, 255, 255, 240),
        )
        return frame

    def _build_portrait_frame(self, width: int, height: int) -> Image.Image:
        frame = Image.new("RGBA", (width, height), (17, 21, 28, 255))
        if self._portrait_src is None:
            return frame
        side = max(120, min(width, height) - 16)
        preview = render_portrait_preview_with_frame(
            self._portrait_src,
            offset_x=self.portrait_x,
            offset_y=self.portrait_y,
            scale=self.portrait_scale,
            preview_size=side,
        )
        frame.alpha_composite(preview, ((width - side) // 2, (height - side) // 2))
        return frame

    def _build_standing_frame(self, width: int, height: int) -> Image.Image:
        frame = Image.new("RGBA", (width, height), (17, 21, 28, 255))
        if self._standing_src is None:
            return frame
        pw = max(120, min(width - 16, round((height - 16) * 0.8)))
        ph = max(120, height - 16)
        preview = render_standing_preview(
            self._standing_src,
            offset_x=self.standing_x,
            offset_y=self.standing_y,
            scale=self.standing_scale,
            preview_size=(pw, ph),
        )
        frame.alpha_composite(preview, ((width - pw) // 2, (height - ph) // 2))
        return frame

    # ---- Voice Audio Playback & Slot Controls ----------------------------

    def _stop_audio(self) -> None:
        if self._play_timer is not None:
            try:
                self.after_cancel(self._play_timer)
            except Exception:
                pass
            self._play_timer = None
        if winsound is not None and self._playing_file is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        prev = self._playing_file
        self._playing_file = None
        if prev and prev in self._voice_row_widgets and self.winfo_exists():
            try:
                self._voice_row_widgets[prev][2].configure(
                    text="▶ 试听",
                    fg_color=BG_CARD,
                    text_color=TEXT_SECONDARY,
                )
            except Exception:
                pass

    def _toggle_preview_audio(self, rel_file: str) -> None:
        if self._playing_file == rel_file:
            self._stop_audio()
            return
        self._stop_audio()
        voice = self._voice_by_file.get(rel_file)
        if voice is None or not voice.abs_path.is_file():
            return
        if winsound is None:
            messagebox.showinfo("提示", "当前环境不支持试听播放。", parent=self)
            return
        try:
            winsound.PlaySound(
                str(voice.abs_path),
                winsound.SND_FILENAME | winsound.SND_ASYNC,
            )
        except Exception as err:
            messagebox.showerror("试听失败", str(err), parent=self)
            return

        self._playing_file = rel_file
        if rel_file in self._voice_row_widgets:
            self._voice_row_widgets[rel_file][2].configure(
                text="■ 停止",
                fg_color=ACCENT_BLUE,
                text_color="#FFFFFF",
            )
        ms = max(600, int(((voice.duration_sec or 3.0) + 0.2) * 1000))
        self._play_timer = self.after(ms, self._stop_audio)

    def _update_summary_badges(self) -> None:
        if not self.has_voices:
            return
        active_slots = sum(1 for files in self.slot_assignments.values() if files)
        self.voice_summary_badge.configure(
            text=f"{active_slots}/{len(self.slots)} · 库 {len(self.voices)}"
        )
        cur_files = self.slot_assignments.get(self.selected_slot, [])
        if cur_files:
            extra = "（多选将随机播放）" if len(cur_files) > 1 else ""
            self.slot_count_hint.configure(
                text=f"已选 {len(cur_files)} 条{extra}",
                text_color=TAG_DEPLOYED_TEXT,
            )
        else:
            self.slot_count_hint.configure(
                text="未选（保留游戏原版语音）",
                text_color=TEXT_MUTED,
            )

    def _render_slot_list(self) -> None:
        for child in self.slot_scroll.winfo_children():
            child.destroy()
        self._slot_widgets.clear()

        for row_idx, slot in enumerate(self.slots):
            slot_id = slot["logical_slot"]
            card = ctk.CTkFrame(
                self.slot_scroll,
                fg_color=BG_DROP,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=8,
                cursor="hand2",
            )
            card.grid(row=row_idx, column=0, sticky="ew", padx=2, pady=3)
            card.grid_columnconfigure(0, weight=1)

            name_lbl = ctk.CTkLabel(
                card,
                text=slot["display_name"],
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
                cursor="hand2",
            )
            name_lbl.grid(row=0, column=0, sticky="ew", padx=(10, 6), pady=8)

            badge = ctk.CTkLabel(
                card,
                text="",
                font=(FONT_FAMILY, 10, "bold"),
                corner_radius=6,
                padx=7,
                pady=2,
                cursor="hand2",
            )
            badge.grid(row=0, column=1, padx=(0, 8), pady=8, sticky="e")

            for widget in (card, name_lbl, badge):
                widget.bind("<Button-1>", lambda _e, sid=slot_id: self._select_slot(sid))

            self._slot_widgets[slot_id] = (card, name_lbl, badge)
            self._refresh_slot_card(slot_id)

        self._update_summary_badges()

    def _refresh_slot_card(self, slot_id: str) -> None:
        entry = self._slot_widgets.get(slot_id)
        if entry is None:
            return
        card, name_lbl, badge = entry
        is_sel = slot_id == self.selected_slot
        count = len(self.slot_assignments.get(slot_id, []))
        card.configure(
            fg_color=BG_DROP_ACTIVE if is_sel else BG_DROP,
            border_color=BORDER_ACCENT if is_sel else BORDER_SUBTLE,
        )
        name_lbl.configure(text_color=TEXT_PRIMARY if (is_sel or count > 0) else TEXT_SECONDARY)
        if count > 0:
            badge.configure(
                text=f"{count} 条",
                fg_color=TAG_DEPLOYED_BG,
                text_color=TAG_DEPLOYED_TEXT,
            )
        else:
            badge.configure(
                text="原版",
                fg_color=TAG_STATIC_BG,
                text_color=TEXT_MUTED,
            )

    def _select_slot(self, slot_id: str) -> None:
        prev = self.selected_slot
        self.selected_slot = slot_id
        if prev and prev != slot_id:
            self._refresh_slot_card(prev)
        self._refresh_slot_card(slot_id)

        slot_info = next((s for s in self.slots if s["logical_slot"] == slot_id), None)
        if slot_info:
            self.slot_title_label.configure(
                text=f"{slot_info['display_name']}  [{slot_info['group']}]"
            )
            self.slot_desc_label.configure(text=slot_info["description"])
        self._update_summary_badges()
        self._render_voice_list(sort_checked_first=True)

    def _render_voice_list(self, *, sort_checked_first: bool = True) -> None:
        if not self.has_voices:
            return
        for child in self.voice_scroll.winfo_children():
            child.destroy()
        self._voice_row_widgets.clear()

        query = self._search_var.get().strip().casefold()
        assigned_set = set(self.slot_assignments.get(self.selected_slot, []))

        filtered = [
            v
            for v in self.voices
            if not query
            or query in v.title.casefold()
            or query in v.subtitle.casefold()
            or query in v.filename.casefold()
            or query in v.file.casefold()
        ]
        if sort_checked_first:
            filtered.sort(key=lambda v: (v.file not in assigned_set, v.title.casefold(), v.file.casefold()))

        if not filtered:
            ctk.CTkLabel(
                self.voice_scroll,
                text="未找到匹配的语音文件",
                font=(FONT_FAMILY, 12),
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, pady=36)
            return

        for idx, voice in enumerate(filtered):
            checked = voice.file in assigned_set
            row = ctk.CTkFrame(
                self.voice_scroll,
                fg_color=BG_DROP_ACTIVE if checked else BG_DROP,
                border_width=1,
                border_color=BORDER_ACCENT if checked else BORDER_SUBTLE,
                corner_radius=8,
            )
            row.grid(row=idx, column=0, sticky="ew", padx=2, pady=3)
            row.grid_columnconfigure(1, weight=1)

            var = ctk.BooleanVar(value=checked)
            cb = ctk.CTkCheckBox(
                row,
                text="",
                variable=var,
                width=22,
                checkbox_width=18,
                checkbox_height=18,
                border_color=BORDER_SUBTLE,
                fg_color=ACCENT_BLUE,
                hover_color=ACCENT_BLUE_HOVER,
                command=lambda f=voice.file, v=var: self._on_voice_toggled(f, bool(v.get())),
            )
            cb.grid(row=0, column=0, padx=(10, 6), pady=8, sticky="w")

            info_box = ctk.CTkFrame(row, fg_color="transparent")
            info_box.grid(row=0, column=1, sticky="ew", pady=6)

            dur_str = f"  ({voice.duration_sec:.1f}s)" if voice.duration_sec is not None else ""
            ctk.CTkLabel(
                info_box,
                text=f"{voice.title}{dur_str}",
                font=(FONT_FAMILY, 11, "bold" if checked else "normal"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(fill="x", anchor="w")

            sub_text = voice.subtitle or voice.file
            if sub_text and sub_text != voice.title:
                ctk.CTkLabel(
                    info_box,
                    text=sub_text,
                    font=(FONT_FAMILY, 10),
                    text_color=TEXT_MUTED,
                    anchor="w",
                ).pack(fill="x", anchor="w")

            is_playing = self._playing_file == voice.file
            play_btn = ctk.CTkButton(
                row,
                text="■ 停止" if is_playing else "▶ 试听",
                width=64,
                height=26,
                font=(FONT_FAMILY, 10, "bold"),
                fg_color=ACCENT_BLUE if is_playing else BG_CARD,
                hover_color=ACCENT_BLUE_HOVER if is_playing else BG_CARD_HOVER,
                border_width=1,
                border_color=BORDER_SUBTLE,
                text_color="#FFFFFF" if is_playing else TEXT_SECONDARY,
                corner_radius=6,
                command=lambda f=voice.file: self._toggle_preview_audio(f),
            )
            play_btn.grid(row=0, column=2, padx=(6, 10), pady=8, sticky="e")

            self._voice_row_widgets[voice.file] = (row, var, play_btn)

    def _on_voice_toggled(self, rel_file: str, selected: bool) -> None:
        cur = list(self.slot_assignments.get(self.selected_slot, []))
        if selected:
            if rel_file not in cur:
                cur.append(rel_file)
        else:
            cur = [f for f in cur if f != rel_file]
        self.slot_assignments[self.selected_slot] = cur

        if rel_file in self._voice_row_widgets:
            row, _var, _btn = self._voice_row_widgets[rel_file]
            row.configure(
                fg_color=BG_DROP_ACTIVE if selected else BG_DROP,
                border_color=BORDER_ACCENT if selected else BORDER_SUBTLE,
            )
        self._refresh_slot_card(self.selected_slot)
        self._update_summary_badges()

    def _clear_current_slot(self) -> None:
        if not self.selected_slot:
            return
        self.slot_assignments[self.selected_slot] = []
        self._refresh_slot_card(self.selected_slot)
        self._update_summary_badges()
        self._render_voice_list(sort_checked_first=False)

    def _reset_current_slot(self) -> None:
        if not self.selected_slot:
            return
        self.slot_assignments[self.selected_slot] = list(
            self.slot_defaults.get(self.selected_slot, [])
        )
        self._refresh_slot_card(self.selected_slot)
        self._update_summary_badges()
        self._render_voice_list(sort_checked_first=True)

    def _reset_all_slots(self) -> None:
        for slot in self.slots:
            sid = slot["logical_slot"]
            self.slot_assignments[sid] = list(self.slot_defaults.get(sid, []))
            self._refresh_slot_card(sid)
        self._update_summary_badges()
        self._render_voice_list(sort_checked_first=True)

    # ---- Unified Save ----------------------------------------------------

    def _save_and_close(self) -> None:
        self._stop_audio()
        try:
            if self.has_visual:
                self.service.save_skin_placement(
                    self.pack.pack_id,
                    spine=(
                        {
                            "animation": self.spine_anim,
                            "pvp_animation": self.spine_pvp_anim,
                            "root_x_offset": self.spine_x,
                            "root_y_offset": self.spine_y,
                            "scale_multiplier": self.spine_scale,
                        }
                        if self.placement["has_spine"]
                        else None
                    ),
                    portrait=(
                        {
                            "offset_x": self.portrait_x,
                            "offset_y": self.portrait_y,
                            "scale": self.portrait_scale,
                        }
                        if self.placement["has_portrait"]
                        else None
                    ),
                    standing=(
                        {
                            "offset_x": self.standing_x,
                            "offset_y": self.standing_y,
                            "scale": self.standing_scale,
                        }
                        if (self.placement["has_standing"] and not self.placement["has_spine"])
                        else None
                    ),
                )
            if self.has_voices:
                self.service.save_skin_voices(self.pack.pack_id, self.slot_assignments)
        except Exception as err:
            messagebox.showerror("保存失败", str(err), parent=self)
            return
        self.destroy()
        self.on_saved()


def _run_self_check(output_file: Path | None = None) -> int:
    """Verify bundled resources, dependencies, and isolated service inside EXE."""
    import json
    import UnityPy  # noqa: F401
    from core.spine_gl_renderer import SpineGLRenderer  # noqa: F401
    from core.spine_runtime import SpineSkeletonRuntime  # noqa: F401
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

    svc = LiteSkinService()
    report = {
        "ok": True,
        "frozen": bool(getattr(sys, "frozen", False)),
        "adapters_count": len(svc.supported_adapters()),
        "hero_options": [o.display_name for o in svc.hero_options()],
        "runtime_dll": runtime_dll_path().is_file(),
        "spine_trigger_dll": spine_trigger_dll_path().is_file(),
        "bepinex_zip": bepinex_archive_path().is_file(),
        "spine_converter": spine_converter_path().is_file(),
        "audio_catalog": audio_route_catalog_path().is_file(),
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
    app = BazaarSkinLiteApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
