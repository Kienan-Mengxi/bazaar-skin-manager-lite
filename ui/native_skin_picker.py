#!/usr/bin/env python3
"""Modal dialog for picking a hero's native in-game skin slot (with owned pinning & thumbnails)."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageDraw

from core.lite_service import LiteSkinService
from core.native_skins import NativeSkinEntry, owned_skins_snapshot_path
from ui.card_render import pil_font
from ui.animations import SmoothScrollController
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_ROOT,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    FONT_FAMILY,
    TAG_DEPLOYED_BG,
    TAG_DEPLOYED_TEXT,
    TAG_HERO_BG,
    TAG_HERO_TEXT,
    TAG_WARN_BG,
    TAG_WARN_TEXT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    apply_window_icon,
    truncate_display_text,
)

_THUMB_SIZE = 50


def _make_rounded_thumb(path: Path | None, fallback_text: str) -> ctk.CTkImage:
    size = _THUMB_SIZE
    if path is not None and path.is_file():
        try:
            with Image.open(path) as src:
                im = src.convert("RGBA")
                w, h = im.size
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                im = im.crop((left, top, left + side, top + side)).resize(
                    (size * 2, size * 2), Image.Resampling.LANCZOS
                )
        except Exception:
            im = None
    else:
        im = None

    if im is None:
        im = Image.new("RGBA", (size * 2, size * 2), (24, 34, 52, 255))
        d = ImageDraw.Draw(im, "RGBA")
        f = pil_font(28)
        d.text(
            (size, size),
            (fallback_text or "皮")[:2],
            anchor="mm",
            font=f,
            fill=(148, 176, 218, 255),
        )

    mask = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size * 2 - 1, size * 2 - 1], radius=18, fill=255
    )
    out = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return ctk.CTkImage(light_image=out, dark_image=out, size=(size, size))


class NativeSkinPickerDialog(ctk.CTkToplevel):
    """Pick any supported native skin of a hero, pinning player-owned skins at the top."""

    def __init__(
        self,
        parent,
        service: LiteSkinService,
        *,
        hero: str,
        hero_display: str,
        existing_adapter_ids: set[str] | None = None,
        action_verb: str = "添加槽位",
        include_default: bool = False,
        multi_add: bool = False,
        on_add: Callable[[NativeSkinEntry], bool] | None = None,
        on_add_batch: Callable[[list[NativeSkinEntry]], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.hero = hero
        self.hero_display = hero_display
        self.existing_adapter_ids = {s.casefold() for s in (existing_adapter_ids or set())}
        self.action_verb = action_verb
        self.include_default = include_default
        self.multi_add = multi_add
        self.on_add = on_add
        self.on_add_batch = on_add_batch
        self.selected_entry: NativeSkinEntry | None = None
        self.added_entries: list[NativeSkinEntry] = []
        self._session_added_ids: set[str] = set()
        self._selected_ids: set[str] = set()
        self._filtered_entries: list[NativeSkinEntry] = []

        self._entries: list[NativeSkinEntry] = []
        self._owned_synced: bool = False
        self._runtime_sync_ready: bool = False
        self._sync_enabling: bool = False
        self._last_snapshot_mtime_ns: int = 0
        self._loading: bool = True
        self._thumb_cache: dict[tuple[str, str, int], ctk.CTkImage] = {}
        self._thumb_refs: list[ctk.CTkImage] = []
        self._thumb_labels: dict[str, ctk.CTkLabel] = {}
        self._row_widgets: dict[str, dict] = {}
        self._closed = False
        self._poll_job: str | None = None
        self._search_job: str | None = None
        self._watch_job: str | None = None
        self._enable_job: str | None = None
        self._pending_result: tuple[list[NativeSkinEntry], bool, dict] | None = None
        self._pending_error: str | None = None
        self._pending_thumbs_done = False
        self._pending_enable_done = False
        self._pending_enable_result: dict | None = None
        self._pending_enable_error: str | None = None

        self.title(f"选择原版皮肤 — {hero_display}")
        self.geometry("600x620")
        self.minsize(520, 480)
        self.configure(fg_color=BG_ROOT)
        apply_window_icon(self)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())

        self._smooth_scroll = SmoothScrollController(self)
        self._build_ui()
        self._show_loading_state()
        self._start_thumb_worker()

        self.update_idletasks()
        try:
            px = parent.winfo_rootx() + (parent.winfo_width() - 600) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - 620) // 2
            self.geometry(f"+{max(20, px)}+{max(20, py)}")
        except Exception:
            pass

    def _on_close(self) -> None:
        self._closed = True
        for job_attr in ("_poll_job", "_search_job", "_watch_job", "_enable_job"):
            job = getattr(self, job_attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, job_attr, None)
        self._smooth_scroll.stop_all()
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Header
        header = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text=f"{self.hero_display} · 选择要替换的原版皮肤",
            font=(FONT_FAMILY, 15, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(14, 8), pady=(10, 2))

        self.sync_action_frame = ctk.CTkFrame(header, fg_color="transparent")
        self.sync_action_frame.grid(row=0, column=1, sticky="e", padx=(0, 12), pady=(8, 2))

        self.btn_sync_primary = ctk.CTkButton(
            self.sync_action_frame,
            text="一键启用读取",
            width=102,
            height=26,
            corner_radius=7,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            font=(FONT_FAMILY, 11, "bold"),
            command=self._on_sync_primary_clicked,
        )

        self.btn_sync_refresh = ctk.CTkButton(
            self.sync_action_frame,
            text="刷新",
            width=58,
            height=26,
            corner_radius=7,
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            font=(FONT_FAMILY, 11),
            command=self._reload_owned_snapshot_async,
        )

        self.sync_status_lbl = ctk.CTkLabel(
            header,
            text="正在读取原版皮肤目录…",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            wraplength=548,
            justify="left",
        )
        self.sync_status_lbl.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 10))

        # Search + Owned filter bar
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))
        bar.grid_columnconfigure(0, weight=1)

        self.search_var = tk.StringVar(value="")
        self.search_var.trace_add("write", lambda *_: self._schedule_render_rows())
        self.search_entry = ctk.CTkEntry(
            bar,
            textvariable=self.search_var,
            placeholder_text="搜索中文/英文皮肤名或代号（如 劫掠者 / VAN_02a）…",
            height=32,
            corner_radius=8,
            fg_color=BG_CARD,
            border_color=BORDER_SUBTLE,
            font=(FONT_FAMILY, 11),
        )
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        self.owned_only_var = tk.BooleanVar(value=False)
        self.owned_only_chk = ctk.CTkCheckBox(
            bar,
            text="仅显示已拥有",
            variable=self.owned_only_var,
            command=self._render_rows,
            font=(FONT_FAMILY, 11),
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=5,
        )
        self.owned_only_chk.grid(row=0, column=1, sticky="e")

        self.select_all_btn: ctk.CTkButton | None = None
        if self.multi_add:
            self.select_all_btn = ctk.CTkButton(
                bar,
                text="选中全部",
                width=82,
                height=30,
                corner_radius=8,
                fg_color="#1B283D",
                hover_color="#263B59",
                border_width=1,
                border_color="#324B70",
                text_color=TAG_HERO_TEXT,
                font=(FONT_FAMILY, 11, "bold"),
                state="disabled",
                command=self._toggle_select_all_visible,
            )
            self.select_all_btn.grid(row=0, column=2, padx=(10, 0), sticky="e")

        # Scrollable list
        list_wrap = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        list_wrap.grid(row=2, column=0, sticky="nsew", padx=14, pady=(0, 10))
        list_wrap.grid_columnconfigure(0, weight=1)
        list_wrap.grid_rowconfigure(0, weight=1)

        self.scroll = ctk.CTkScrollableFrame(
            list_wrap,
            fg_color="transparent",
            corner_radius=10,
        )
        self.scroll.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self.scroll.grid_columnconfigure(0, weight=1)
        self._smooth_scroll.register(self.scroll)

        # Bottom tip + close/done button
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 12))
        footer.grid_columnconfigure(0, weight=1)

        footer_tip = (
            "勾选多个原版皮肤后，点击右侧「一键添加」（「选中全部」将一键选中全部已拥有皮肤）。"
            if self.multi_add
            else "说明：请优先选择账号在游戏内已拥有的原版皮肤，安装后即可在衣柜自由切换。"
        )
        self.footer_tip_lbl = ctk.CTkLabel(
            footer,
            text=footer_tip,
            font=(FONT_FAMILY, 10),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.footer_tip_lbl.grid(row=0, column=0, sticky="w")

        footer_btns = ctk.CTkFrame(footer, fg_color="transparent")
        footer_btns.grid(row=0, column=1, sticky="e")

        self.close_btn = ctk.CTkButton(
            footer_btns,
            text="取消",
            width=78,
            height=30,
            corner_radius=8,
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=(FONT_FAMILY, 11),
            command=self._on_close,
        )
        self.close_btn.pack(side="left")

        self.batch_add_btn: ctk.CTkButton | None = None
        if self.multi_add:
            self.batch_add_btn = ctk.CTkButton(
                footer_btns,
                text="一键添加",
                width=116,
                height=30,
                corner_radius=8,
                fg_color=BG_CARD_HOVER,
                hover_color=ACCENT_BLUE_HOVER,
                text_color=TEXT_MUTED,
                text_color_disabled=TEXT_MUTED,
                state="disabled",
                font=(FONT_FAMILY, 11, "bold"),
                command=self._commit_batch_add,
            )
            self.batch_add_btn.pack(side="left", padx=(8, 0))

    def _schedule_render_rows(self) -> None:
        if self._closed or self._loading:
            return
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.after(120, self._flush_scheduled_render)

    def _flush_scheduled_render(self) -> None:
        self._search_job = None
        if self._closed or not self.winfo_exists():
            return
        self._render_rows()

    def _get_cached_thumb(self, entry: NativeSkinEntry) -> ctk.CTkImage:
        path = entry.thumbnail_path
        path_str = str(path) if path is not None else ""
        mtime = 0
        if path is not None and path.is_file():
            try:
                mtime = path.stat().st_mtime_ns
            except OSError:
                mtime = 0
        key = (entry.adapter_id, path_str, mtime)
        cached = self._thumb_cache.get(key)
        if cached is None:
            cached = _make_rounded_thumb(path, entry.label)
            self._thumb_cache[key] = cached
        return cached

    def _show_loading_state(self) -> None:
        self._loading = True
        self.owned_only_chk.configure(state="disabled")
        self.sync_status_lbl.configure(
            text="正在后台扫描该英雄的原版皮肤与缩略图，请稍候…",
            text_color=TEXT_SECONDARY,
        )
        for child in list(self.scroll.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        ctk.CTkLabel(
            self.scroll,
            text="正在扫描原版皮肤…",
            font=(FONT_FAMILY, 12),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, pady=48)

    def _refresh_sync_banner(self) -> None:
        self.btn_sync_primary.pack_forget()
        self.btn_sync_refresh.pack_forget()

        if self._owned_synced:
            owned_cnt = sum(1 for e in self._entries if e.owned is True)
            self.sync_status_lbl.configure(
                text=f"✓ 已自动同步游戏账号皮肤：此英雄已拥有 {owned_cnt} / {len(self._entries)} 款可添加皮肤（已置顶标绿）",
                text_color=TAG_DEPLOYED_TEXT,
            )
            self.owned_only_chk.configure(state="normal")
            self.btn_sync_refresh.configure(text="重新检测", width=72, state="normal")
            self.btn_sync_refresh.pack(side="right")
        elif self._runtime_sync_ready:
            self.sync_status_lbl.configure(
                text="✓ 读取组件已就绪：保持本软件运行时启动游戏本体，进入主界面即可自动读取已有皮肤列表",
                text_color=TAG_HERO_TEXT,
            )
            self.owned_only_chk.configure(state="disabled")
            self.btn_sync_refresh.configure(text="刷新", width=56, state="normal")
            self.btn_sync_refresh.pack(side="right")
        else:
            self.sync_status_lbl.configure(
                text="点击右上角「一键启用读取」（无需先安装皮肤），随后保持本软件运行时启动游戏本体即可自动读取已有皮肤列表",
                text_color=TAG_WARN_TEXT,
            )
            self.owned_only_chk.configure(state="disabled")
            self.btn_sync_primary.configure(
                text="部署中…" if self._sync_enabling else "一键启用读取",
                width=102,
                state="disabled" if self._sync_enabling else "normal",
                fg_color=ACCENT_BLUE,
                hover_color=ACCENT_BLUE_HOVER,
                text_color="#FFFFFF",
            )
            self.btn_sync_primary.pack(side="right")

    def _on_sync_primary_clicked(self) -> None:
        if self._sync_enabling or self._runtime_sync_ready:
            return

        self._sync_enabling = True
        self._pending_enable_done = False
        self._pending_enable_result = None
        self._pending_enable_error = None
        self._refresh_sync_banner()

        def _worker() -> None:
            try:
                res = self.service.enable_owned_skin_sync()
                self._pending_enable_result = res
            except Exception as exc:
                self._pending_enable_error = str(exc)
            finally:
                self._pending_enable_done = True

        threading.Thread(target=_worker, daemon=True).start()
        self._enable_job = self.after(100, self._poll_enable_sync)

    def _poll_enable_sync(self) -> None:
        self._enable_job = None
        if self._closed or not self.winfo_exists():
            return
        if not self._pending_enable_done:
            self._enable_job = self.after(100, self._poll_enable_sync)
            return
        self._sync_enabling = False
        if self._pending_enable_error is not None:
            err = self._pending_enable_error
            self._pending_enable_error = None
            self._refresh_sync_banner()
            messagebox.showwarning("无法启用皮肤读取", err, parent=self)
            return
        res = self._pending_enable_result or {}
        self._pending_enable_result = None
        self._runtime_sync_ready = True
        self._refresh_sync_banner()
        if res.get("game_running"):
            self.sync_status_lbl.configure(
                text="✓ 读取组件已就绪：保持本软件运行并进入游戏主界面，即可自动读取已有皮肤列表",
                text_color=TAG_HERO_TEXT,
            )
        self._schedule_snapshot_watch()

    def _schedule_snapshot_watch(self) -> None:
        if self._closed or not self.winfo_exists():
            return
        if self._watch_job is not None:
            try:
                self.after_cancel(self._watch_job)
            except Exception:
                pass
        self._watch_job = self.after(1500, self._poll_snapshot_watch)

    def _poll_snapshot_watch(self) -> None:
        self._watch_job = None
        if self._closed or not self.winfo_exists():
            return
        try:
            snap = owned_skins_snapshot_path()
            if snap.is_file():
                st = snap.stat()
                mtime_ns = int(st.st_mtime_ns)
                if st.st_size > 2 and (not self._owned_synced or mtime_ns != self._last_snapshot_mtime_ns):
                    self._last_snapshot_mtime_ns = mtime_ns
                    self._reload_owned_snapshot_async()
                    return
        except OSError:
            pass
        self._schedule_snapshot_watch()

    def _reload_owned_snapshot_async(self) -> None:
        if self._loading:
            return
        self._start_thumb_worker(extract_thumbs=False)

    def _apply_loaded_entries(
        self,
        entries: list[NativeSkinEntry],
        synced: bool,
        sync_status: dict | None = None,
    ) -> None:
        self._loading = False
        self._entries = entries
        self._owned_synced = synced
        if sync_status is not None:
            self._runtime_sync_ready = bool(sync_status.get("runtime_ready"))
            self._last_snapshot_mtime_ns = int(sync_status.get("snapshot_mtime_ns") or 0)
        self._refresh_sync_banner()
        self._render_rows()
        self._schedule_snapshot_watch()

    def _start_thumb_worker(self, *, extract_thumbs: bool = True) -> None:
        self._loading = True
        self._pending_thumbs_done = False
        self._pending_result = None
        self._pending_error = None

        def _worker() -> None:
            try:
                entries, synced = self.service.list_native_skins(
                    self.hero, extract_thumbs=extract_thumbs
                )
                if not self.include_default:
                    entries = [e for e in entries if not e.is_default]
                sync_status = self.service.owned_skin_sync_status()
                self._pending_result = (entries, synced, sync_status)
            except Exception as exc:
                self._pending_error = str(exc)
            finally:
                self._pending_thumbs_done = True

        threading.Thread(target=_worker, daemon=True).start()
        self._poll_job = self.after(100, self._poll_thumbs)

    def _poll_thumbs(self) -> None:
        self._poll_job = None
        if self._closed or not self.winfo_exists():
            return
        if self._pending_thumbs_done:
            if self._pending_result is not None:
                entries, synced, sync_status = self._pending_result
                self._pending_result = None
                self._apply_loaded_entries(entries, synced, sync_status)
            else:
                self._loading = False
                self.sync_status_lbl.configure(
                    text=f"扫描原版皮肤失败：{self._pending_error or '未知错误'}",
                    text_color=TAG_WARN_TEXT,
                )
                self._render_rows()
            return
        self._poll_job = self.after(120, self._poll_thumbs)

    def _render_rows(self) -> None:
        for child in list(self.scroll.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._thumb_refs.clear()
        self._thumb_labels.clear()
        self._row_widgets.clear()

        query = self.search_var.get().strip().casefold()
        owned_only = bool(self.owned_only_var.get()) and self._owned_synced

        filtered: list[NativeSkinEntry] = []
        for entry in self._entries:
            if owned_only and entry.owned is not True:
                continue
            if query:
                hay = f"{entry.display_name_zh} {entry.display_name_en} {entry.internal_name} {entry.skin_key}".casefold()
                if query not in hay:
                    continue
            filtered.append(entry)

        self._filtered_entries = filtered
        if not filtered:
            ctk.CTkLabel(
                self.scroll,
                text="没有符合条件的原版皮肤" if query or owned_only else "未检测到该英雄的额外标准 Spine 原版皮肤",
                font=(FONT_FAMILY, 12),
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, pady=40)
            self._update_multi_select_controls()
            return

        for idx, entry in enumerate(filtered):
            aid_key = entry.adapter_id.casefold()
            already_added = aid_key in self.existing_adapter_ids
            is_selected = self.multi_add and (not already_added) and (aid_key in self._selected_ids)
            base_bg = "#142234" if entry.owned is True else BG_DROP
            base_border = "#2D5A4A" if entry.owned is True else BORDER_SUBTLE
            row_bg = "#1A2E4A" if is_selected else base_bg
            row_border = BORDER_ACCENT if is_selected else base_border

            row = ctk.CTkFrame(
                self.scroll,
                fg_color=row_bg,
                border_width=2 if is_selected else 1,
                border_color=row_border,
                corner_radius=10,
            )
            row.grid(row=idx, column=0, sticky="ew", padx=6, pady=4)
            row.grid_columnconfigure(1, weight=1)

            thumb = self._get_cached_thumb(entry)
            self._thumb_refs.append(thumb)
            tlbl = ctk.CTkLabel(row, text="", image=thumb, fg_color="transparent")
            tlbl.grid(row=0, column=0, padx=(8, 10), pady=7, sticky="w")
            self._thumb_labels[entry.adapter_id] = tlbl

            info = ctk.CTkFrame(row, fg_color="transparent")
            info.grid(row=0, column=1, sticky="ew", pady=6)
            info.grid_columnconfigure(0, weight=1)

            title_line = ctk.CTkFrame(info, fg_color="transparent")
            title_line.pack(fill="x", anchor="w")

            title_lbl = ctk.CTkLabel(
                title_line,
                text=truncate_display_text(entry.label, 22),
                font=(FONT_FAMILY, 12, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            title_lbl.pack(side="left")

            if entry.equipped:
                ctk.CTkLabel(
                    title_line,
                    text="当前装备",
                    font=(FONT_FAMILY, 9, "bold"),
                    fg_color=TAG_WARN_BG,
                    text_color=TAG_WARN_TEXT,
                    corner_radius=5,
                    padx=6,
                    pady=1,
                ).pack(side="left", padx=(6, 0))
            if entry.is_default:
                ctk.CTkLabel(
                    title_line,
                    text="默认",
                    font=(FONT_FAMILY, 9, "bold"),
                    fg_color=TAG_HERO_BG,
                    text_color=TAG_HERO_TEXT,
                    corner_radius=5,
                    padx=6,
                    pady=1,
                ).pack(side="left", padx=(6, 0))
            elif entry.owned is True:
                ctk.CTkLabel(
                    title_line,
                    text="已拥有",
                    font=(FONT_FAMILY, 9, "bold"),
                    fg_color=TAG_DEPLOYED_BG,
                    text_color=TAG_DEPLOYED_TEXT,
                    corner_radius=5,
                    padx=6,
                    pady=1,
                ).pack(side="left", padx=(6, 0))
            elif entry.owned is False:
                ctk.CTkLabel(
                    title_line,
                    text="未拥有",
                    font=(FONT_FAMILY, 9),
                    fg_color="#1E2430",
                    text_color=TEXT_MUTED,
                    corner_radius=5,
                    padx=6,
                    pady=1,
                ).pack(side="left", padx=(6, 0))

            added_badge = ctk.CTkLabel(
                title_line,
                text="已在左侧",
                font=(FONT_FAMILY, 9, "bold"),
                fg_color=TAG_HERO_BG,
                text_color=TAG_HERO_TEXT,
                corner_radius=5,
                padx=6,
                pady=1,
            )
            if already_added:
                added_badge.pack(side="left", padx=(6, 0))

            sub_parts = [p for p in (entry.display_name_en, entry.internal_name) if p]
            sub_lbl = ctk.CTkLabel(
                info,
                text=" · ".join(sub_parts),
                font=(FONT_FAMILY, 10),
                text_color=TEXT_SECONDARY,
                anchor="w",
            )
            sub_lbl.pack(fill="x", anchor="w", pady=(2, 0))

            if self.multi_add:
                if already_added:
                    done_lbl = ctk.CTkLabel(
                        row,
                        text="已在左侧",
                        width=76,
                        height=28,
                        corner_radius=8,
                        fg_color=BG_CARD_HOVER,
                        text_color=TEXT_MUTED,
                        font=(FONT_FAMILY, 10, "bold"),
                    )
                    done_lbl.grid(row=0, column=2, padx=(8, 10), pady=7, sticky="e")
                    self._row_widgets[aid_key] = {
                        "row": row,
                        "base_bg": base_bg,
                        "base_border": base_border,
                        "already_added": True,
                        "added_badge": added_badge,
                    }
                else:
                    chk_var = tk.BooleanVar(value=is_selected)
                    chk = ctk.CTkCheckBox(
                        row,
                        text="选中",
                        variable=chk_var,
                        width=66,
                        checkbox_width=20,
                        checkbox_height=20,
                        corner_radius=5,
                        font=(FONT_FAMILY, 11, "bold"),
                        command=lambda k=aid_key, v=chk_var: self._set_item_selected(k, bool(v.get())),
                    )
                    chk.grid(row=0, column=2, padx=(8, 12), pady=7, sticky="e")
                    self._row_widgets[aid_key] = {
                        "row": row,
                        "chk_var": chk_var,
                        "chk": chk,
                        "base_bg": base_bg,
                        "base_border": base_border,
                        "already_added": False,
                        "added_badge": added_badge,
                    }
                    # Click anywhere on the row to toggle checkbox effortlessly
                    for click_w in (row, tlbl, info, title_line, title_lbl, sub_lbl):
                        click_w.configure(cursor="hand2")
                        click_w.bind(
                            "<Button-1>",
                            lambda _ev, k=aid_key: self._toggle_item_selected(k),
                        )
            else:
                if already_added:
                    btn_text = "选择此槽"
                    btn_fg = BG_CARD_HOVER
                    btn_hover = BORDER_ACCENT
                    btn_text_color = TEXT_PRIMARY
                else:
                    btn_text = self.action_verb
                    btn_fg = ACCENT_BLUE
                    btn_hover = ACCENT_BLUE_HOVER
                    btn_text_color = "#FFFFFF"

                action_btn = ctk.CTkButton(
                    row,
                    text=btn_text,
                    width=78,
                    height=30,
                    corner_radius=8,
                    fg_color=btn_fg,
                    hover_color=btn_hover,
                    text_color=btn_text_color,
                    font=(FONT_FAMILY, 11, "bold"),
                    command=lambda e=entry: self._pick(e),
                )
                action_btn.grid(row=0, column=2, padx=(8, 10), pady=7, sticky="e")
                self._row_widgets[aid_key] = {
                    "row": row,
                    "button": action_btn,
                    "added_badge": added_badge,
                }

        self._update_multi_select_controls()

    def _toggle_item_selected(self, aid_key: str) -> None:
        self._set_item_selected(aid_key, aid_key not in self._selected_ids)

    def _set_item_selected(self, aid_key: str, selected: bool) -> None:
        if aid_key in self.existing_adapter_ids:
            return
        if selected:
            self._selected_ids.add(aid_key)
        else:
            self._selected_ids.discard(aid_key)
        rw = self._row_widgets.get(aid_key)
        if rw is not None and not rw.get("already_added"):
            chk_var = rw.get("chk_var")
            if chk_var is not None and bool(chk_var.get()) != selected:
                chk_var.set(selected)
            row = rw.get("row")
            if row is not None and row.winfo_exists():
                row.configure(
                    fg_color="#1A2E4A" if selected else rw["base_bg"],
                    border_width=2 if selected else 1,
                    border_color=BORDER_ACCENT if selected else rw["base_border"],
                )
        self._update_multi_select_controls()

    def _visible_selectable_keys(self) -> list[str]:
        if self._owned_synced:
            return [
                e.adapter_id.casefold()
                for e in self._filtered_entries
                if e.owned is True and e.adapter_id.casefold() not in self.existing_adapter_ids
            ]
        return [
            e.adapter_id.casefold()
            for e in self._filtered_entries
            if e.adapter_id.casefold() not in self.existing_adapter_ids
        ]

    def _toggle_select_all_visible(self) -> None:
        if not self.multi_add or self._loading:
            return
        selectable = self._visible_selectable_keys()
        if not selectable:
            return
        all_selected = all(k in self._selected_ids for k in selectable)
        target_state = not all_selected
        for k in selectable:
            if target_state:
                self._selected_ids.add(k)
            else:
                self._selected_ids.discard(k)
            rw = self._row_widgets.get(k)
            if rw is not None and not rw.get("already_added"):
                chk_var = rw.get("chk_var")
                if chk_var is not None and bool(chk_var.get()) != target_state:
                    chk_var.set(target_state)
                row = rw.get("row")
                if row is not None and row.winfo_exists():
                    row.configure(
                        fg_color="#1A2E4A" if target_state else rw["base_bg"],
                        border_width=2 if target_state else 1,
                        border_color=BORDER_ACCENT if target_state else rw["base_border"],
                    )
        self._update_multi_select_controls()

    def _update_multi_select_controls(self) -> None:
        if not self.multi_add:
            return
        selectable = self._visible_selectable_keys()
        if self.select_all_btn is not None and self.select_all_btn.winfo_exists():
            if not selectable or self._loading:
                self.select_all_btn.configure(text="选中全部", state="disabled")
            else:
                all_selected = all(k in self._selected_ids for k in selectable)
                self.select_all_btn.configure(
                    text="取消全选" if all_selected else "选中全部",
                    state="normal",
                )

        n = len(self._selected_ids)
        if self.batch_add_btn is not None and self.batch_add_btn.winfo_exists():
            if n > 0:
                self.batch_add_btn.configure(
                    text=f"一键添加（{n}）",
                    fg_color=ACCENT_BLUE,
                    hover_color=ACCENT_BLUE_HOVER,
                    text_color="#FFFFFF",
                    text_color_disabled="#FFFFFF",
                    state="normal",
                )
            else:
                self.batch_add_btn.configure(
                    text="一键添加",
                    fg_color=BG_CARD_HOVER,
                    hover_color=BG_CARD_HOVER,
                    text_color=TEXT_MUTED,
                    text_color_disabled=TEXT_MUTED,
                    state="disabled",
                )

        if self.footer_tip_lbl.winfo_exists():
            if n > 0:
                self.footer_tip_lbl.configure(
                    text=f"已选中 {n} 款原版皮肤，点击右侧「一键添加」批量加入左侧槽位。",
                    text_color=TAG_DEPLOYED_TEXT,
                )
            else:
                self.footer_tip_lbl.configure(
                    text="勾选多个原版皮肤后，点击右侧「一键添加」（「选中全部」将一键选中全部已拥有皮肤）。",
                    text_color=TEXT_MUTED,
                )

    def _commit_batch_add(self) -> None:
        if not self.multi_add or not self._selected_ids:
            return
        chosen = [
            e
            for e in self._entries
            if e.adapter_id.casefold() in self._selected_ids
            and e.adapter_id.casefold() not in self.existing_adapter_ids
        ]
        if not chosen:
            return
        if self.on_add_batch is not None:
            if not bool(self.on_add_batch(chosen)):
                return
        elif self.on_add is not None:
            for e in chosen:
                if not bool(self.on_add(e)):
                    return
        self.added_entries = chosen
        self.selected_entry = chosen[-1]
        for e in chosen:
            k = e.adapter_id.casefold()
            self.existing_adapter_ids.add(k)
            self._session_added_ids.add(k)
        self._selected_ids.clear()
        self._on_close()

    def _pick(self, entry: NativeSkinEntry) -> None:
        if not self.multi_add:
            self.selected_entry = entry
            self._on_close()
            return
        self._toggle_item_selected(entry.adapter_id.casefold())
