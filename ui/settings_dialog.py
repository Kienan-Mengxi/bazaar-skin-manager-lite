#!/usr/bin/env python3
"""Unified dark-theme skin settings dialog (立绘调整 + 语音调整)."""

from __future__ import annotations

import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[assignment]

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from core.app_logging import get_logger
from core.lite_service import LiteSkinService, PackInfo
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
from ui.animations import window_under_screen_point_belongs_to
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_DROP_ACTIVE,
    BG_ROOT,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    DANGER_BG,
    FONT_FAMILY,
    TAG_AUDIO_BG,
    TAG_AUDIO_TEXT,
    TAG_DEPLOYED_BG,
    TAG_DEPLOYED_TEXT,
    TAG_HERO_TEXT,
    TAG_STATIC_BG,
    TAG_WARN_TEXT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    apply_window_icon,
    pil_font,
)


class SkinSettingsDialog(ctk.CTkToplevel):
    """Unified dark-theme settings dialog with split sections: 立绘调整 & 语音调整."""

    SECTION_VISUAL = "立绘调整"
    SECTION_VOICE = "语音调整"

    TAB_SPINE = "动态立绘"
    TAB_PORTRAIT = "局内头像"
    TAB_STANDING = "静态立绘"

    SCENE_BASE_KEY = "__base__"
    SCENE_OPTIONS: tuple[tuple[str, str], ...] = (
        ("__base__", "全局基准"),
        ("MainMenu", "主界面"),
        ("PvpScreen", "对战开始(PvP)"),
        ("EndOfDayScreen", "进入下一日"),
        ("EndOfGameScreen", "旅程结算"),
        ("CollectionsScreen", "收藏图鉴"),
    )
    # Exact 3840x2160 reference anchors calibrated from live Skin_*_SE_P & MainCanvas bundles
    SCENE_PREVIEW_ANCHORS: dict[str, tuple[float, float]] = {
        "MainMenu": (HERO_ROOT_X, HERO_ROOT_Y),
        "PvpScreen": (916.0, 160.0),
        "EndOfDayScreen": (1245.0, 95.0),
        "EndOfGameScreen": (512.0, 104.0),
        "CollectionsScreen": (1462.0, 238.0),
    }

    def __init__(
        self,
        parent,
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
        self.geometry("940x730")
        self.minsize(840, 620)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        self.grab_set()
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._request_close)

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
        self.spine_scene: str = self.SCENE_BASE_KEY
        self._scene_label_to_key: dict[str, str] = {lbl: key for key, lbl in self.SCENE_OPTIONS}
        self._scene_key_to_label: dict[str, str] = {key: lbl for key, lbl in self.SCENE_OPTIONS}
        raw_scenes = placement.get("scene_placements") or {}
        self.scene_placements: dict[str, dict[str, float]] = {}
        for sk, _lbl in self.SCENE_OPTIONS:
            if sk == self.SCENE_BASE_KEY:
                continue
            item = raw_scenes.get(sk) or {}
            self.scene_placements[sk] = {
                "offset_x": float(item.get("offset_x", 0.0)),
                "offset_y": float(item.get("offset_y", 0.0)),
                "scale_multiplier": float(item.get("scale_multiplier", 1.0)),
            }
        self.scene_auto_normalize_var = ctk.BooleanVar(
            value=bool(placement.get("scene_auto_normalize", True))
        )
        self._live_status_job: str | None = None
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
        self._spine_hint_text = "左键拖动 · 滚轮缩放 · 方向键微调（右下角蓝框为游戏「开始 / PLAY」按钮参考区）"
        self._spine_hint_color = TEXT_MUTED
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
        self.portrait_default_pop_out = bool(pt.get("default_pop_out_top", False))
        self.portrait_pop_out_var = ctk.BooleanVar(
            value=bool(pt.get("pop_out_top", self.portrait_default_pop_out))
        )
        self._portrait_src: Image.Image | None = None
        if placement["portrait_path"] and Path(placement["portrait_path"]).is_file():
            with Image.open(placement["portrait_path"]) as loaded:
                self._portrait_src = loaded.convert("RGBA")
        self._portrait_bg_src: Image.Image | None = None
        bg_pt = placement.get("portrait_background_path")
        if bg_pt and Path(bg_pt).is_file():
            with Image.open(bg_pt) as loaded_pbg:
                self._portrait_bg_src = loaded_pbg.convert("RGBA")
        self._portrait_anim_meta: dict | None = placement.get("portrait_animation")
        self._portrait_anim_path: Path | None = (
            Path(placement["portrait_anim_path"])
            if placement.get("portrait_anim_path")
            else None
        )
        self._portrait_anim_frames: list[Image.Image] = []
        self._portrait_anim_loaded: bool = False
        self._portrait_anim_playing: bool = True
        self._portrait_anim_elapsed: float = 0.0
        self._portrait_anim_last_tick: float = 0.0
        self._portrait_anim_job: str | None = None
        self._generating_3d_portrait: bool = False
        self._gen_3d_progress: str | None = None
        self._gen_3d_result: tuple[dict | None, str | None] | None = None
        self._gen_3d_poll_job: str | None = None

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

        # Snapshot initial state for unsaved-change detection
        self._saved_voices_snapshot = self._voices_snapshot()
        self._initial_snapshot = self._snapshot_state()

        self._build_ui()
        self._bind_keyboard_nudge()
        if self.has_visual:
            self._switch_tab(self.current_tab)
        if self.has_voices:
            self._render_slot_list()
            if self.selected_slot:
                self._select_slot(self.selected_slot)
        self._switch_section(self.current_section)
        if placement["has_spine"]:
            self._load_spine_async()

    def _voices_snapshot(self) -> tuple:
        return tuple(
            (slot_id, tuple(files))
            for slot_id, files in sorted(self.slot_assignments.items())
        )

    def _snapshot_state(self) -> tuple:
        voices_snap = self._voices_snapshot()
        scenes_snap = tuple(
            (
                sk,
                round(cfg["offset_x"], 1),
                round(cfg["offset_y"], 1),
                round(cfg["scale_multiplier"], 3),
            )
            for sk, cfg in sorted(self.scene_placements.items())
        )
        return (
            round(self.spine_x, 1),
            round(self.spine_y, 1),
            round(self.spine_scale, 3),
            self.spine_anim,
            self.spine_pvp_anim,
            scenes_snap,
            round(self.portrait_x, 1),
            round(self.portrait_y, 1),
            round(self.portrait_scale, 3),
            bool(self.portrait_pop_out_var.get()),
            round(self.standing_x, 1),
            round(self.standing_y, 1),
            round(self.standing_scale, 3),
            voices_snap,
        )

    def has_unsaved_changes(self) -> bool:
        return self._snapshot_state() != self._initial_snapshot

    def _request_close(self) -> None:
        if self.has_unsaved_changes():
            if not messagebox.askyesno(
                "未保存的设置",
                "当前有未保存的设置，确定放弃修改并关闭？",
                parent=self,
            ):
                return
        self.destroy()

    # ---- UI Construction -------------------------------------------------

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

        left_btns = ctk.CTkFrame(footer, fg_color="transparent")
        left_btns.grid(row=0, column=0, sticky="w")

        self.btn_reset_section = ctk.CTkButton(
            left_btns,
            text="恢复默认",
            width=102,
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
        self.btn_reset_section.pack(side="left", padx=(0, 8))

        self.btn_export_zip = ctk.CTkButton(
            left_btns,
            text="导出皮肤包",
            width=108,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._export_pack_zip,
        )
        self.btn_export_zip.pack(side="left")

        self.live_status_lbl = ctk.CTkLabel(
            footer,
            text="",
            font=(FONT_FAMILY, 11),
            text_color=TAG_DEPLOYED_TEXT,
            anchor="e",
        )
        self.live_status_lbl.grid(row=0, column=1, sticky="ew", padx=(10, 10))

        right_btns = ctk.CTkFrame(footer, fg_color="transparent")
        right_btns.grid(row=0, column=2, sticky="e")

        ctk.CTkButton(
            right_btns,
            text="取消",
            width=76,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self._request_close,
        ).pack(side="left", padx=(0, 8))

        if self.pack.deployed and self.placement.get("has_spine"):
            self.btn_live_apply = ctk.CTkButton(
                right_btns,
                text="热更新到游戏",
                width=112,
                height=34,
                font=(FONT_FAMILY, 12, "bold"),
                fg_color=TAG_DEPLOYED_BG,
                hover_color="#1D4D38",
                border_width=1,
                border_color=TAG_DEPLOYED_TEXT,
                text_color=TAG_DEPLOYED_TEXT,
                corner_radius=8,
                command=self._live_apply_without_close,
            )
            self.btn_live_apply.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_btns,
            text="保存设置",
            width=106,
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

        # Per-scene selector bar (visible on TAB_SPINE)
        self._scene_bar_row = row_cursor
        self.scene_bar = ctk.CTkFrame(self.visual_frame, fg_color="transparent")
        self.scene_bar.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            self.scene_bar,
            text="展示场景",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=0, column=0, padx=(0, 10), sticky="w")
        self.scene_selector = ctk.CTkSegmentedButton(
            self.scene_bar,
            values=[lbl for _key, lbl in self.SCENE_OPTIONS],
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=BG_CARD,
            selected_color=ACCENT_BLUE,
            selected_hover_color=ACCENT_BLUE_HOVER,
            unselected_color=BG_CARD,
            unselected_hover_color=BG_CARD_HOVER,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._on_scene_changed,
        )
        self.scene_selector.set(self._scene_key_to_label[self.spine_scene])
        self.scene_selector.grid(row=0, column=1, sticky="w")
        self.chk_auto_norm = ctk.CTkCheckBox(
            self.scene_bar,
            text="自动拉平放大场景",
            variable=self.scene_auto_normalize_var,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            border_color=BORDER_SUBTLE,
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            command=self._on_auto_norm_toggled,
        )
        self.chk_auto_norm.grid(row=0, column=2, padx=(10, 0), sticky="e")

        self.scene_summary_lbl = ctk.CTkLabel(
            self.scene_bar,
            text="",
            font=(FONT_FAMILY, 10),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.scene_summary_lbl.grid(row=1, column=0, columnspan=3, pady=(4, 0), sticky="ew")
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
            text="左键拖动 · 滚轮缩放 · 方向键微调",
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

        # Sliders + inline numeric entries card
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
        self.val_x_var = ctk.StringVar(value="0.0")
        self.entry_x = ctk.CTkEntry(
            ctrl_card,
            textvariable=self.val_x_var,
            width=62,
            height=26,
            justify="center",
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
        )
        self.entry_x.grid(row=0, column=2, padx=(6, 14), pady=(12, 6))
        self.entry_x.bind("<Return>", lambda _e: self._commit_numeric_entry("x"))
        self.entry_x.bind("<FocusOut>", lambda _e: self._commit_numeric_entry("x"))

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
        self.val_y_var = ctk.StringVar(value="0.0")
        self.entry_y = ctk.CTkEntry(
            ctrl_card,
            textvariable=self.val_y_var,
            width=62,
            height=26,
            justify="center",
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
        )
        self.entry_y.grid(row=0, column=5, padx=(6, 14), pady=(12, 6))
        self.entry_y.bind("<Return>", lambda _e: self._commit_numeric_entry("y"))
        self.entry_y.bind("<FocusOut>", lambda _e: self._commit_numeric_entry("y"))

        # Row 1: Scale + optional animation picker
        ctk.CTkLabel(
            ctrl_card, text="缩放比例", font=(FONT_FAMILY, 11), text_color=TEXT_SECONDARY
        ).grid(row=1, column=0, padx=(14, 8), pady=(4, 12), sticky="w")
        self.slider_scale = ctk.CTkSlider(
            ctrl_card,
            from_=0.15,
            to=3.0,
            number_of_steps=285,
            progress_color=ACCENT_BLUE,
            command=self._on_slider_scale,
        )
        self.slider_scale.grid(row=1, column=1, sticky="ew", pady=(4, 12))
        self.val_scale_var = ctk.StringVar(value="1.00")
        self.entry_scale = ctk.CTkEntry(
            ctrl_card,
            textvariable=self.val_scale_var,
            width=62,
            height=26,
            justify="center",
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
        )
        self.entry_scale.grid(row=1, column=2, padx=(6, 14), pady=(4, 12))
        self.entry_scale.bind("<Return>", lambda _e: self._commit_numeric_entry("scale"))
        self.entry_scale.bind("<FocusOut>", lambda _e: self._commit_numeric_entry("scale"))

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
        self.chk_portrait_pop_out = ctk.CTkCheckBox(
            ctrl_card,
            text="顶部破框（类 3D 立体）",
            variable=self.portrait_pop_out_var,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            border_color=BORDER_SUBTLE,
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            command=self._on_portrait_pop_out_toggled,
        )
        self.btn_portrait_bg = ctk.CTkButton(
            ctrl_card,
            text="更换背景图…",
            width=96,
            height=26,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
            command=self._choose_portrait_background,
        )
        self.btn_gen_3d_portrait = ctk.CTkButton(
            ctrl_card,
            text="从 Spine 生成 3D 动态头像",
            width=182,
            height=26,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_DEPLOYED_BG,
            hover_color="#1D4D38",
            border_width=1,
            border_color=TAG_DEPLOYED_TEXT,
            text_color=TAG_DEPLOYED_TEXT,
            corner_radius=6,
            command=self._generate_3d_portrait_clicked,
        )
        self.gen_3d_portrait_hint = ctk.CTkLabel(
            ctrl_card,
            text="自动分离前景/背景并渲染 3D 破框循环动态头像",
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

    def _bind_keyboard_nudge(self) -> None:
        self.bind("<Left>", lambda e: self._nudge_from_key(-1.0, 0.0, e))
        self.bind("<Right>", lambda e: self._nudge_from_key(1.0, 0.0, e))
        self.bind("<Up>", lambda e: self._nudge_from_key(0.0, 1.0, e))
        self.bind("<Down>", lambda e: self._nudge_from_key(0.0, -1.0, e))
        self.bind("<Shift-Left>", lambda e: self._nudge_from_key(-10.0, 0.0, e))
        self.bind("<Shift-Right>", lambda e: self._nudge_from_key(10.0, 0.0, e))
        self.bind("<Shift-Up>", lambda e: self._nudge_from_key(0.0, 10.0, e))
        self.bind("<Shift-Down>", lambda e: self._nudge_from_key(0.0, -10.0, e))

    def _nudge_from_key(self, dx: float, dy_up: float, event: tk.Event | None = None) -> None:
        if not self.has_visual or self.current_section != self.SECTION_VISUAL:
            return
        # Do not steal arrow keys while typing inside an Entry field
        focused = self.focus_get()
        if focused is not None and focused.winfo_class() in {"Entry", "TEntry"}:
            return
        self.nudge_active(dx, dy_up)

    def nudge_active(self, dx: float, dy_up: float) -> None:
        """Move active visual surface by (dx, dy_up) where positive dy_up always moves visually upward."""
        if not self.has_visual:
            return
        x, y, s = self._get_active_values()
        # Spine Y points upward; portrait/standing Y points downward
        dy = dy_up if self.current_tab == self.TAB_SPINE else -dy_up
        self._set_active_values(x + dx, y + dy, s)
        self._sync_controls_from_state()
        self._schedule_render()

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
                if (
                    self.current_tab == self.TAB_SPINE
                    and self._gl_renderer is not None
                    and self._spine_playing
                ):
                    self._start_anim_loop()
                elif (
                    self.current_tab == self.TAB_PORTRAIT
                    and self._portrait_anim_frames
                    and self._portrait_anim_playing
                ):
                    self._start_portrait_anim_loop()
        else:
            self._stop_anim_loop()
            self._stop_portrait_anim_loop()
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
        self._stop_portrait_anim_loop()
        if self._gen_3d_poll_job is not None:
            try:
                self.after_cancel(self._gen_3d_poll_job)
            except Exception:
                pass
            self._gen_3d_poll_job = None
        if self._live_status_job is not None:
            try:
                self.after_cancel(self._live_status_job)
            except Exception:
                pass
            self._live_status_job = None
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

    def _ensure_portrait_anim_frames(self, force_reload: bool = False) -> bool:
        if self._portrait_anim_loaded and not force_reload:
            return bool(self._portrait_anim_frames)
        self._portrait_anim_loaded = True
        self._portrait_anim_frames = []
        meta = self._portrait_anim_meta
        path = self._portrait_anim_path
        if not meta or path is None or not path.is_file():
            return False
        try:
            cols = max(1, int(meta.get("cols", 1)))
            rows = max(1, int(meta.get("rows", 1)))
            frame_count = max(1, min(cols * rows, int(meta.get("frames", 1))))
            with Image.open(path) as sheet:
                rgba = sheet.convert("RGBA")
                cw = rgba.width // cols
                ch = rgba.height // rows
                if cw < 16 or ch < 16:
                    return False
                frames: list[Image.Image] = []
                for idx in range(frame_count):
                    c = idx % cols
                    r = idx // cols
                    crop = rgba.crop((c * cw, r * ch, (c + 1) * cw, (r + 1) * ch))
                    frames.append(crop)
                self._portrait_anim_frames = frames
        except Exception as exc:
            get_logger().warning("Failed loading animated portrait frames for preview: %s", exc)
            self._portrait_anim_frames = []
            return False
        return bool(self._portrait_anim_frames)

    def _start_portrait_anim_loop(self) -> None:
        self._stop_portrait_anim_loop()
        if (
            not self._portrait_anim_frames
            or not self._portrait_anim_playing
            or self.current_section != self.SECTION_VISUAL
            or self.current_tab != self.TAB_PORTRAIT
        ):
            return
        self._portrait_anim_last_tick = time.perf_counter()
        fps = float((self._portrait_anim_meta or {}).get("fps", 12.0))
        interval_ms = max(40, min(120, int(round(1000.0 / max(fps, 1.0)))))
        self._portrait_anim_job = self.after(interval_ms, self._tick_portrait_anim)

    def _stop_portrait_anim_loop(self) -> None:
        if self._portrait_anim_job is not None:
            try:
                self.after_cancel(self._portrait_anim_job)
            except Exception:
                pass
            self._portrait_anim_job = None

    def _tick_portrait_anim(self) -> None:
        self._portrait_anim_job = None
        if (
            not self.winfo_exists()
            or not self._portrait_anim_frames
            or not self._portrait_anim_playing
            or self.current_section != self.SECTION_VISUAL
            or self.current_tab != self.TAB_PORTRAIT
        ):
            return
        now = time.perf_counter()
        dt = max(0.0, min(now - self._portrait_anim_last_tick, 0.25))
        self._portrait_anim_last_tick = now
        self._portrait_anim_elapsed += dt
        self._render_preview()
        if (
            self.winfo_exists()
            and self._portrait_anim_playing
            and self.current_section == self.SECTION_VISUAL
            and self.current_tab == self.TAB_PORTRAIT
        ):
            fps = float((self._portrait_anim_meta or {}).get("fps", 12.0))
            interval_ms = max(40, min(120, int(round(1000.0 / max(fps, 1.0)))))
            self._portrait_anim_job = self.after(interval_ms, self._tick_portrait_anim)

    def _toggle_play(self) -> None:
        if self.current_tab == self.TAB_PORTRAIT:
            self._portrait_anim_playing = not self._portrait_anim_playing
            self.btn_toggle_play.configure(
                text="⏸ 暂停" if self._portrait_anim_playing else "▶ 播放"
            )
            if self._portrait_anim_playing:
                self._start_portrait_anim_loop()
            else:
                self._stop_portrait_anim_loop()
            return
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
                get_logger().warning("Spine preview prepare failed for %s: %s", self.pack.pack_id, exc)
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
            hero_disp = str(ctx.get("target_hero_display") or "").strip()
            has_assigned = bool(ctx.get("has_assigned_hero", True))
            metrics_warn = ctx.get("metrics_warning")
            if metrics_warn:
                self._spine_hint_text = f"⚠ {metrics_warn}（拖动/滚轮微调）"
                self._spine_hint_color = TAG_WARN_TEXT
            else:
                self._spine_hint_text = (
                    "全角色统一缩放基准（8 位英雄通用） · 左键拖动 · 滚轮缩放 · 方向键微调"
                )
                self._spine_hint_color = TEXT_MUTED
            if self.current_tab == self.TAB_SPINE:
                self._refresh_spine_hint()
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
            # Re-sync baseline if animation name auto-normalized on first load
            self._initial_snapshot = self._snapshot_state()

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
                except Exception as gl_err:
                    get_logger().warning("OpenGL preview unavailable, falling back to PIL: %s", gl_err)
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

    # ---- Tab & Slider / Entry Synchronization ----------------------------

    def _refresh_scene_summary(self) -> None:
        if not hasattr(self, "scene_summary_lbl"):
            return
        modified = []
        for sk, lbl in self.SCENE_OPTIONS:
            if sk == self.SCENE_BASE_KEY:
                continue
            cfg = self.scene_placements.get(sk) or {}
            if (
                abs(float(cfg.get("offset_x", 0.0))) >= 0.05
                or abs(float(cfg.get("offset_y", 0.0))) >= 0.05
                or abs(float(cfg.get("scale_multiplier", 1.0)) - 1.0) >= 0.001
            ):
                modified.append(lbl)
        if modified:
            self.scene_summary_lbl.configure(
                text="已独立微调场景：" + "、".join(modified) + "（均支持「热更新到游戏」免重启实时生效）",
                text_color=TAG_HERO_TEXT,
            )
        else:
            self.scene_summary_lbl.configure(
                text="提示：切换「主界面 / 对战开始(PvP) / 进入下一日 / 旅程结算 / 收藏图鉴」可分别微调并实时热更新",
                text_color=TEXT_MUTED,
            )

    def _refresh_spine_hint(self) -> None:
        self._refresh_scene_summary()
        if self.current_tab != self.TAB_SPINE:
            return
        if self.spine_scene == self.SCENE_BASE_KEY:
            self.preview_hint.configure(
                text=self._spine_hint_text,
                text_color=self._spine_hint_color,
            )
        else:
            scene_label = self._scene_key_to_label.get(self.spine_scene, self.spine_scene)
            self.preview_hint.configure(
                text=f"分场景微调【{scene_label}】（相对偏移，支持热更新免重装） · 左键拖动 · 滚轮缩放 · 方向键微调",
                text_color=TAG_HERO_TEXT,
            )

    def _show_live_status(self, text: str, *, color: str = TAG_DEPLOYED_TEXT, duration_ms: int = 5000) -> None:
        if self._live_status_job is not None:
            try:
                self.after_cancel(self._live_status_job)
            except Exception:
                pass
            self._live_status_job = None
        if hasattr(self, "live_status_lbl") and self.winfo_exists():
            self.live_status_lbl.configure(text=text, text_color=color)
            self._live_status_job = self.after(
                duration_ms,
                lambda: self.live_status_lbl.configure(text="") if self.winfo_exists() else None,
            )

    def _on_scene_changed(self, label: str) -> None:
        for field in ("x", "y", "scale"):
            self._commit_numeric_entry(field)
        self.spine_scene = self._scene_label_to_key.get(label, self.SCENE_BASE_KEY)
        self._sync_controls_from_state()
        self._refresh_spine_hint()
        self._schedule_render()

    def _on_auto_norm_toggled(self) -> None:
        enabled = bool(self.scene_auto_normalize_var.get())
        live = self.service.set_scene_auto_normalize(enabled)
        if live:
            self._show_live_status("✓ 自动拉平已热更新到游戏（切场景生效）")
        elif self.pack.deployed:
            self._show_live_status("✓ 已保存设置（重新一键安装/重启游戏后生效）", color=TAG_WARN_TEXT)

    def _on_portrait_pop_out_toggled(self) -> None:
        if self.current_tab == self.TAB_PORTRAIT:
            self._update_portrait_hint()
            self._schedule_render()

    def _choose_portrait_background(self) -> None:
        picked = filedialog.askopenfilename(
            parent=self,
            title="选择新的局内头像背景图（将自动居中裁切为 1024×1024）",
            filetypes=[("图片文件", "*.png *.jpg *.jpeg *.webp *.bmp")],
        )
        if not picked:
            return
        try:
            dest = self.service.save_portrait_background(self.pack.pack_id, Path(picked))
            with Image.open(dest) as loaded:
                self._portrait_bg_src = loaded.convert("RGBA")
        except Exception as err:
            get_logger().exception("Failed saving portrait background for %s", self.pack.pack_id)
            messagebox.showerror("更换背景失败", str(err), parent=self)
            return
        self._schedule_render()
        self._show_live_status("✓ 头像背景已更新（保存后重新一键安装即可生效）", color=TAG_WARN_TEXT)

    def _generate_3d_portrait_clicked(self) -> None:
        if self._generating_3d_portrait:
            return
        if self._portrait_anim_path is not None and self._portrait_anim_path.is_file():
            if not messagebox.askyesno(
                "重新生成 3D 动态头像",
                "该皮肤包已存在动态头像，是否使用 Spine 模型重新自动生成 3D 破框动态头像与背景？\n（将覆盖当前局内头像与背景图）",
                parent=self,
            ):
                return
        self._generating_3d_portrait = True
        self._gen_3d_progress = "正在准备生成 3D 动态头像…"
        self._gen_3d_result = None
        self.btn_gen_3d_portrait.configure(state="disabled", text="正在生成…")
        self._show_live_status("正在从 Spine 渲染 3D 动态头像…", color=TAG_HERO_TEXT, duration_ms=60000)

        def _worker() -> None:
            try:
                meta = self.service.generate_3d_animated_portrait(
                    self.pack.pack_id,
                    animation=self.spine_anim,
                    progress_callback=lambda m: setattr(self, "_gen_3d_progress", m),
                )
            except Exception as exc:
                get_logger().exception("Failed generating 3D portrait for %s", self.pack.pack_id)
                self._gen_3d_result = (None, str(exc))
            else:
                self._gen_3d_result = (meta, None)

        threading.Thread(target=_worker, daemon=True).start()
        self._gen_3d_poll_job = self.after(120, self._poll_generate_3d_portrait)

    def _poll_generate_3d_portrait(self) -> None:
        self._gen_3d_poll_job = None
        if not self.winfo_exists():
            return
        if self._gen_3d_result is None:
            if self._gen_3d_progress and hasattr(self, "live_status_lbl"):
                self.live_status_lbl.configure(text=self._gen_3d_progress, text_color=TAG_HERO_TEXT)
            self._gen_3d_poll_job = self.after(120, self._poll_generate_3d_portrait)
            return

        meta, err = self._gen_3d_result
        self._gen_3d_result = None
        self._generating_3d_portrait = False
        self.btn_gen_3d_portrait.configure(state="normal", text="从 Spine 生成 3D 动态头像")
        if err or meta is None:
            self._show_live_status("生成 3D 动态头像失败", color=TAG_WARN_TEXT)
            messagebox.showerror("生成失败", err or "无法生成 3D 动态头像。", parent=self)
            return

        # Reload updated portrait, backdrop, and animated sheet immediately
        fresh = self.service.get_skin_placement(self.pack.pack_id)
        self.placement = fresh
        if fresh.get("portrait_path") and Path(fresh["portrait_path"]).is_file():
            with Image.open(fresh["portrait_path"]) as loaded:
                self._portrait_src = loaded.convert("RGBA")
        if fresh.get("portrait_background_path") and Path(fresh["portrait_background_path"]).is_file():
            with Image.open(fresh["portrait_background_path"]) as loaded_bg:
                self._portrait_bg_src = loaded_bg.convert("RGBA")
        self._portrait_anim_meta = fresh.get("portrait_animation")
        self._portrait_anim_path = (
            Path(fresh["portrait_anim_path"]) if fresh.get("portrait_anim_path") else None
        )
        self.portrait_x = 0.0
        self.portrait_y = 0.0
        self.portrait_scale = 1.0
        self.portrait_pop_out_var.set(True)
        self._portrait_anim_elapsed = 0.0
        self._portrait_anim_playing = True
        self._ensure_portrait_anim_frames(force_reload=True)
        self._sync_controls_from_state()
        if self.current_tab == self.TAB_PORTRAIT:
            self._update_portrait_hint()
            if self._portrait_anim_frames:
                self.btn_toggle_play.configure(text="⏸ 暂停")
                self.btn_toggle_play.grid(row=0, column=1, sticky="e")
                self._start_portrait_anim_loop()
        self._schedule_render()
        bg_note = "（已提取原皮肤场景背景）" if meta.get("has_scenic_bg") else "（已生成配色氛围背景）"
        self._show_live_status(
            f"✓ 已生成 {meta['frames']} 帧 3D 动态头像{bg_note}，请重新一键安装生效",
            color=TAG_DEPLOYED_TEXT,
            duration_ms=8000,
        )

    def _update_portrait_hint(self) -> None:
        has_anim = bool(self._portrait_anim_frames) or bool(
            self._portrait_anim_path and self._portrait_anim_path.is_file()
        )
        anim_tag = ""
        if has_anim and self._portrait_anim_meta:
            anim_tag = f" · 动态头像 {self._portrait_anim_meta['frames']}帧 @ {self._portrait_anim_meta['fps']:.1f}fps 实时预览中"
        if bool(self.portrait_pop_out_var.get()):
            self.preview_hint.configure(
                text=f"顶部破框 (3D) 已开启{anim_tag} · 头顶/发饰可探出金框上方",
                text_color=TAG_HERO_TEXT,
            )
        else:
            self.preview_hint.configure(
                text=f"左键拖动 · 滚轮缩放 · 方向键微调{anim_tag}",
                text_color=TEXT_MUTED,
            )

    def _switch_tab(self, tab: str) -> None:
        self.current_tab = tab
        self._sync_controls_from_state()
        if tab == self.TAB_SPINE:
            self._stop_portrait_anim_loop()
            self.chk_portrait_pop_out.grid_forget()
            self.btn_portrait_bg.grid_forget()
            self.btn_gen_3d_portrait.grid_forget()
            self.gen_3d_portrait_hint.grid_forget()
            self.scene_bar.grid(row=self._scene_bar_row, column=0, sticky="ew", pady=(0, 8))
            self.anim_label.grid(row=1, column=3, padx=(4, 8), pady=(4, 8), sticky="w")
            self.anim_menu.grid(row=1, column=4, columnspan=2, sticky="w", pady=(4, 8))
            self.pvp_anim_label.grid(row=2, column=0, padx=(14, 8), pady=(0, 12), sticky="w")
            self.pvp_anim_menu.grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 12))
            self.pvp_anim_hint.grid(row=2, column=3, columnspan=3, padx=(4, 14), pady=(0, 12), sticky="w")
            self._refresh_spine_hint()
            if self._gl_renderer is not None:
                self.btn_toggle_play.configure(text="⏸ 暂停" if self._spine_playing else "▶ 播放")
                self.btn_toggle_play.grid(row=0, column=1, sticky="e")
                if self._spine_playing and self.current_section == self.SECTION_VISUAL:
                    self._start_anim_loop()
            else:
                self.btn_toggle_play.grid_forget()
        else:
            self._stop_anim_loop()
            self.scene_bar.grid_forget()
            self.btn_toggle_play.grid_forget()
            self.anim_label.grid_forget()
            self.anim_menu.grid_forget()
            self.pvp_anim_label.grid_forget()
            self.pvp_anim_menu.grid_forget()
            self.pvp_anim_hint.grid_forget()
            if tab == self.TAB_PORTRAIT:
                self.chk_portrait_pop_out.grid(
                    row=1, column=3, columnspan=2, padx=(4, 8), pady=(4, 8), sticky="w"
                )
                self.btn_portrait_bg.grid(
                    row=1, column=5, padx=(0, 14), pady=(4, 8), sticky="e"
                )
                if self.placement.get("has_spine"):
                    self.btn_gen_3d_portrait.grid(
                        row=2, column=0, columnspan=2, padx=(14, 8), pady=(0, 12), sticky="w"
                    )
                    self.gen_3d_portrait_hint.grid(
                        row=2, column=2, columnspan=4, padx=(4, 14), pady=(0, 12), sticky="w"
                    )
                else:
                    self.btn_gen_3d_portrait.grid_forget()
                    self.gen_3d_portrait_hint.grid_forget()
                if self._ensure_portrait_anim_frames():
                    self.btn_toggle_play.configure(
                        text="⏸ 暂停" if self._portrait_anim_playing else "▶ 播放"
                    )
                    self.btn_toggle_play.grid(row=0, column=1, sticky="e")
                    if self._portrait_anim_playing and self.current_section == self.SECTION_VISUAL:
                        self._start_portrait_anim_loop()
                self._update_portrait_hint()
            else:
                self._stop_portrait_anim_loop()
                self.chk_portrait_pop_out.grid_forget()
                self.btn_portrait_bg.grid_forget()
                self.btn_gen_3d_portrait.grid_forget()
                self.gen_3d_portrait_hint.grid_forget()
                self.preview_hint.configure(
                    text="左键拖动 · 滚轮缩放 · 方向键微调",
                    text_color=TEXT_MUTED,
                )
        self._schedule_render()

    def _get_active_values(self) -> tuple[float, float, float]:
        if self.current_tab == self.TAB_SPINE:
            if self.spine_scene == self.SCENE_BASE_KEY:
                return self.spine_x, self.spine_y, self.spine_scale
            cfg = self.scene_placements[self.spine_scene]
            return cfg["offset_x"], cfg["offset_y"], cfg["scale_multiplier"]
        if self.current_tab == self.TAB_PORTRAIT:
            return self.portrait_x, self.portrait_y, self.portrait_scale
        return self.standing_x, self.standing_y, self.standing_scale

    def _set_active_values(self, x: float, y: float, scale: float) -> None:
        x = round(max(-500.0, min(500.0, x)), 1)
        y = round(max(-500.0, min(500.0, y)), 1)
        scale = round(max(0.15, min(3.0, scale)), 3)
        if self.current_tab == self.TAB_SPINE:
            if self.spine_scene == self.SCENE_BASE_KEY:
                self.spine_x, self.spine_y, self.spine_scale = x, y, scale
            else:
                self.scene_placements[self.spine_scene] = {
                    "offset_x": x,
                    "offset_y": y,
                    "scale_multiplier": scale,
                }
            self._refresh_scene_summary()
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
            self.val_x_var.set(f"{x:.1f}")
            self.val_y_var.set(f"{y:.1f}")
            self.val_scale_var.set(f"{s:.2f}")
        finally:
            self._syncing_sliders = False

    def _commit_numeric_entry(self, field: str) -> None:
        if self._syncing_sliders:
            return
        x, y, s = self._get_active_values()
        raw_map = {
            "x": self.val_x_var.get(),
            "y": self.val_y_var.get(),
            "scale": self.val_scale_var.get().rstrip("xX"),
        }
        try:
            val = float(raw_map[field].strip())
        except ValueError:
            self._sync_controls_from_state()
            return
        if field == "x":
            x = val
        elif field == "y":
            y = val
        else:
            s = val
        self._set_active_values(x, y, s)
        self._sync_controls_from_state()
        self._schedule_render()

    def _on_slider_x(self, value: float) -> None:
        if self._syncing_sliders:
            return
        _x, y, s = self._get_active_values()
        self._set_active_values(float(value), y, s)
        self.val_x_var.set(f"{self._get_active_values()[0]:.1f}")
        self._schedule_render()

    def _on_slider_y(self, value: float) -> None:
        if self._syncing_sliders:
            return
        x, _y, s = self._get_active_values()
        self._set_active_values(x, float(value), s)
        self.val_y_var.set(f"{self._get_active_values()[1]:.1f}")
        self._schedule_render()

    def _on_slider_scale(self, value: float) -> None:
        if self._syncing_sliders:
            return
        x, y, _s = self._get_active_values()
        self._set_active_values(x, y, float(value))
        self.val_scale_var.set(f"{self._get_active_values()[2]:.2f}")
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
            if self.spine_scene == self.SCENE_BASE_KEY:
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
                self._spine_preview_anim = self.spine_anim
                self._spine_anim_elapsed = 0.0
            else:
                sd = (self.placement.get("scene_placements_default") or {}).get(self.spine_scene) or {}
                self.scene_placements[self.spine_scene] = {
                    "offset_x": float(sd.get("offset_x", 0.0)),
                    "offset_y": float(sd.get("offset_y", 0.0)),
                    "scale_multiplier": float(sd.get("scale_multiplier", 1.0)),
                }
        elif self.current_tab == self.TAB_PORTRAIT:
            self.portrait_x, self.portrait_y, self.portrait_scale = 0.0, 0.0, 1.0
            self.portrait_pop_out_var.set(self.portrait_default_pop_out)
            self._update_portrait_hint()
        else:
            self.standing_x, self.standing_y, self.standing_scale = 0.0, 0.0, 1.0
        self._sync_controls_from_state()
        self._schedule_render()

    # ---- Mouse Drag & Wheel ----------------------------------------------

    def _on_drag_start(self, event: tk.Event) -> None:
        self.canvas.focus_set()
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
            if self.spine_scene == self.SCENE_BASE_KEY:
                denom = self._spine_canvas_scale * self._spine_game_ppu
                if denom <= 0:
                    return
                nx = orig_x + dx / denom
                ny = orig_y - dy / denom  # Spine Y axis points up
            else:
                denom = self._spine_canvas_scale * 2.16
                if denom <= 0:
                    return
                nx = orig_x + dx / denom
                ny = orig_y - dy / denom  # Unity world Y points up (100 UI units = 1.0 world unit = 216 ref px)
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
        if not window_under_screen_point_belongs_to(self.canvas, int(event.x_root), int(event.y_root)):
            return
        step = 0.05 if event.delta > 0 else -0.05
        x, y, s = self._get_active_values()
        self._set_active_values(x, y, s + step)
        self._sync_controls_from_state()
        self._schedule_render()

    # ---- Preview Rendering -----------------------------------------------

    def _schedule_render(self) -> None:
        if self._live_status_job is not None:
            try:
                self.after_cancel(self._live_status_job)
            except Exception:
                pass
            self._live_status_job = None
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
            font=pil_font(13),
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
                font=pil_font(13),
                fill=(252, 165, 165, 255),
            )
            return frame

        metrics = self.spine_metrics
        self._spine_canvas_scale = frame_scale
        if self.spine_scene == self.SCENE_BASE_KEY:
            game_ppu = metrics.reference_pixels_per_spine_unit * self.spine_scale
            self._spine_game_ppu = game_ppu
            root_x = ox + (HERO_ROOT_X + self.spine_x * game_ppu) * frame_scale
            root_y = oy + (REFERENCE_HEIGHT - HERO_ROOT_Y - self.spine_y * game_ppu) * frame_scale
        else:
            scfg = self.scene_placements[self.spine_scene]
            anchor_x, anchor_y_bottom = self.SCENE_PREVIEW_ANCHORS.get(
                self.spine_scene, (HERO_ROOT_X, HERO_ROOT_Y)
            )
            game_ppu = (
                metrics.reference_pixels_per_spine_unit
                * self.spine_scale
                * float(scfg["scale_multiplier"])
            )
            self._spine_game_ppu = game_ppu
            root_x = ox + (
                anchor_x + self.spine_x * game_ppu + float(scfg["offset_x"]) * 2.16
            ) * frame_scale
            root_y = oy + (
                REFERENCE_HEIGHT
                - anchor_y_bottom
                - self.spine_y * game_ppu
                - float(scfg["offset_y"]) * 2.16
            ) * frame_scale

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

        draw = ImageDraw.Draw(frame, "RGBA")
        if self.spine_scene in (self.SCENE_BASE_KEY, "MainMenu"):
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
                "开始 / PLAY",
                anchor="mm",
                font=pil_font(max(12, round(16 * frame_scale * 4))),
                fill=(255, 255, 255, 240),
            )
        elif self.spine_scene == "PvpScreen":
            mid_x = ox + display_w / 2
            draw.line(
                [(mid_x, oy), (mid_x, oy + display_h)],
                fill=(255, 207, 91, 180),
                width=max(2, round(5 * frame_scale)),
            )
            draw.rounded_rectangle(
                (mid_x + 12, oy + 12, ox + display_w - 12, oy + display_h - 12),
                radius=10,
                fill=(15, 20, 30, 120),
                outline=(120, 140, 175, 110),
                width=1,
            )
            draw.text(
                (ox + display_w * 0.75, oy + display_h * 0.5),
                "对手区域",
                anchor="mm",
                font=pil_font(max(12, round(16 * frame_scale * 4))),
                fill=(180, 195, 220, 180),
            )
            # Bottom-left player nameplate reference
            nx = ox + display_w * 0.24
            ny = oy + display_h * 0.79
            nw = display_w * 0.22
            nh = display_h * 0.11
            draw.rounded_rectangle(
                (nx - nw / 2, ny - nh / 2, nx + nw / 2, ny + nh / 2),
                radius=8,
                fill=(24, 18, 12, 180),
                outline=(255, 207, 91, 210),
                width=2,
            )
            draw.text(
                (nx, ny),
                "玩家名牌区",
                anchor="mm",
                font=pil_font(max(11, round(13 * frame_scale * 4))),
                fill=(255, 226, 150, 230),
            )
        elif self.spine_scene == "EndOfDayScreen":
            cx = ox + display_w * 0.74
            cy = oy + display_h * 0.48
            rad = display_h * 0.18
            draw.ellipse(
                (cx - rad, cy - rad, cx + rad, cy + rad),
                fill=(30, 22, 65, 110),
                outline=(165, 130, 255, 220),
                width=max(2, round(6 * frame_scale)),
            )
            draw.text(
                (cx, cy),
                "天数",
                anchor="mm",
                font=pil_font(max(13, round(18 * frame_scale * 4))),
                fill=(235, 225, 255, 235),
            )
        elif self.spine_scene == "EndOfGameScreen":
            px0 = ox + display_w * 0.30
            py0 = oy + display_h * 0.24
            px1 = ox + display_w * 0.94
            py1 = oy + display_h * 0.78
            draw.rounded_rectangle(
                (px0, py0, px1, py1),
                radius=12,
                fill=(16, 22, 38, 150),
                outline=(130, 155, 200, 170),
                width=2,
            )
            draw.text(
                ((px0 + px1) / 2, (py0 + py1) / 2),
                "旅程结算面板参考区",
                anchor="mm",
                font=pil_font(max(12, round(16 * frame_scale * 4))),
                fill=(210, 222, 245, 200),
            )
        elif self.spine_scene == "CollectionsScreen":
            px0 = ox + display_w * 0.62
            py0 = oy + display_h * 0.16
            px1 = ox + display_w * 0.95
            py1 = oy + display_h * 0.86
            draw.rounded_rectangle(
                (px0, py0, px1, py1),
                radius=12,
                fill=(16, 22, 38, 130),
                outline=(130, 155, 200, 150),
                width=2,
            )
            draw.text(
                ((px0 + px1) / 2, (py0 + py1) / 2),
                "收藏列表参考区",
                anchor="mm",
                font=pil_font(max(12, round(15 * frame_scale * 4))),
                fill=(200, 215, 240, 190),
            )
        return frame

    def _build_portrait_frame(self, width: int, height: int) -> Image.Image:
        frame = Image.new("RGBA", (width, height), (17, 21, 28, 255))
        src_img = self._portrait_src
        if self._portrait_anim_frames:
            fps = float((self._portrait_anim_meta or {}).get("fps", 12.0))
            idx = int(self._portrait_anim_elapsed * fps) % len(self._portrait_anim_frames)
            src_img = self._portrait_anim_frames[idx]
        if src_img is None:
            return frame
        side = max(120, min(width, height) - 16)
        preview = render_portrait_preview_with_frame(
            src_img,
            offset_x=self.portrait_x,
            offset_y=self.portrait_y,
            scale=self.portrait_scale,
            preview_size=side,
            pop_out_top=bool(self.portrait_pop_out_var.get()),
            background_image=self._portrait_bg_src,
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
            filtered.sort(
                key=lambda v: (v.file not in assigned_set, v.title.casefold(), v.file.casefold())
            )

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

    # ---- Unified Save & Export -------------------------------------------

    def _persist_current_settings(self) -> dict | None:
        self._stop_audio()
        if self.has_visual:
            for field in ("x", "y", "scale"):
                self._commit_numeric_entry(field)
        saved_result: dict = {}
        try:
            if self.has_visual:
                saved_result = self.service.save_skin_placement(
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
                    scene_placements=(
                        {k: dict(v) for k, v in self.scene_placements.items()}
                        if self.placement["has_spine"]
                        else None
                    ),
                    portrait=(
                        {
                            "offset_x": self.portrait_x,
                            "offset_y": self.portrait_y,
                            "scale": self.portrait_scale,
                            "pop_out_top": bool(self.portrait_pop_out_var.get()),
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
            voices_changed = self.has_voices and (self._voices_snapshot() != self._saved_voices_snapshot)
            if voices_changed:
                self.service.save_skin_voices(self.pack.pack_id, self.slot_assignments)
                self._saved_voices_snapshot = self._voices_snapshot()
                saved_result["requires_reinstall"] = True
        except Exception as err:
            get_logger().exception("Failed saving skin settings for %s", self.pack.pack_id)
            messagebox.showerror("保存失败", str(err), parent=self)
            return None
        self._initial_snapshot = self._snapshot_state()
        return saved_result

    def _live_apply_without_close(self) -> None:
        res = self._persist_current_settings()
        if res is None:
            return
        self.on_saved()
        if res.get("live_synced") and not res.get("requires_reinstall"):
            self._show_live_status("✓ 已实时热更新到游戏（切场景/1秒内生效，无需重装）")
        elif res.get("live_synced") and res.get("requires_reinstall"):
            self._show_live_status(
                "✓ 分场景已热更新（全局基准/头像改动需关闭游戏后一键安装）",
                color=TAG_WARN_TEXT,
            )
        else:
            self._show_live_status(
                "✓ 已保存（请关闭游戏后点一次「一键安装」启用新版热更新插件）",
                color=TAG_WARN_TEXT,
            )

    def _save_and_close(self) -> None:
        if self._persist_current_settings() is None:
            return
        self.destroy()
        self.on_saved()

    def _export_pack_zip(self) -> None:
        if self._persist_current_settings() is None:
            return
        safe_name = re.sub(r'[<>:"/\\|?*]+', " ", self.pack.name).strip() or self.pack.pack_id
        dest = filedialog.asksaveasfilename(
            parent=self,
            title="导出固化当前配置的皮肤包 ZIP",
            defaultextension=".zip",
            initialfile=f"{safe_name}.zip",
            filetypes=[("皮肤包 ZIP", "*.zip")],
        )
        if not dest:
            return
        try:
            exported = self.service.export_pack_zip(self.pack.pack_id, Path(dest))
        except Exception as err:
            get_logger().exception("Failed exporting skin pack %s", self.pack.pack_id)
            messagebox.showerror("导出失败", str(err), parent=self)
            return
        messagebox.showinfo(
            "导出成功",
            f"已将当前坐标与语音配置固化导出为皮肤包：\n{exported}",
            parent=self,
        )
        self.on_saved()
