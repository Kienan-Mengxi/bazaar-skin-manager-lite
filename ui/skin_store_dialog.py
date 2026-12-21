#!/usr/bin/env python3
"""Online Skin Store dialog: browse, search, and 1-click download/import community skin packs."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageDraw

from core.app_logging import get_logger
from core.lite_service import LiteSkinService
from core.skin_store import (
    DEFAULT_CATALOG_CDN_URL,
    StoreCatalog,
    StoreDownloadManager,
    StoreSkinItem,
    download_thumbnail,
    fetch_skin_catalog,
)
from ui.animations import SmoothScrollController
from ui.update_dialog import build_backup_netdisk_bar
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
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
    apply_window_icon,
)

_THUMB_SIZE = 94


def _round_corners(img: Image.Image, radius: int = 12) -> Image.Image:
    rgba = img.convert("RGBA").resize((_THUMB_SIZE, _THUMB_SIZE), Image.Resampling.LANCZOS)
    mask = Image.new("L", (_THUMB_SIZE, _THUMB_SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, _THUMB_SIZE - 1, _THUMB_SIZE - 1], radius=radius, fill=255
    )
    rgba.putalpha(mask)
    return rgba


def _format_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "未知大小"
    mb = num_bytes / (1024.0 * 1024.0)
    return f"{mb:.1f} MB"


def _format_speed(bps: float) -> str:
    if bps <= 0:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    return f"{bps / 1024:.0f} KB/s"


class SkinStoreDialog(ctk.CTkToplevel):
    """Browse & download verified skin packs directly from GitHub with China mirror acceleration."""

    def __init__(
        self,
        parent,
        service: LiteSkinService,
        *,
        download_manager: StoreDownloadManager | None = None,
        on_skin_imported: Callable[[], None] | None = None,
        on_background_download: Callable[[], None] | None = None,
        on_catalog_loaded: Callable[[StoreCatalog], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self._on_skin_imported = on_skin_imported
        self._on_background_download = on_background_download
        self._on_catalog_loaded_cb = on_catalog_loaded
        self._owns_download_manager = download_manager is None
        self._dm: StoreDownloadManager = download_manager or StoreDownloadManager(
            self.service.download_and_import_store_skin,
            use_mirror_fn=lambda: bool(self.mirror_var.get()),
        )

        self.title("在线皮肤库 - 一键下载与导入")
        self.geometry("1040x700")
        self.minsize(880, 560)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        # Catalog & download state
        self._catalog: StoreCatalog | None = None
        self._local_hashes: dict[str, str] = self.service.get_local_pack_hashes()
        self._loading_catalog: bool = False
        self._events: queue.Queue[tuple] = queue.Queue()
        self._poll_job: str | None = None

        self._multi_select_mode: bool = False
        self._selected_ids: set[str] = set()

        # Widget registries & strong image refs
        self._cards_by_id: dict[str, dict] = {}
        self._thumb_ctk_refs: dict[str, ctk.CTkImage] = {}
        self._placeholder_img: ctk.CTkImage = self._make_placeholder()
        self._thumb_generation: int = 0

        self.mirror_var = ctk.BooleanVar(value=self.service.store_use_mirror)
        self.search_var = ctk.StringVar(value="")
        self._smooth_scroll = SmoothScrollController(self)

        self._dm.subscribe(self._on_dm_event)
        self._build_ui()
        self.bind("<Escape>", self._on_escape_key)
        self._schedule_poll()
        self._refresh_catalog_async()

    def _make_placeholder(self) -> ctk.CTkImage:
        img = Image.new("RGBA", (_THUMB_SIZE, _THUMB_SIZE), (24, 31, 44, 255))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rounded_rectangle(
            [1, 1, _THUMB_SIZE - 2, _THUMB_SIZE - 2],
            radius=12,
            outline=(55, 68, 92, 200),
            width=2,
        )
        return ctk.CTkImage(light_image=img, dark_image=img, size=(_THUMB_SIZE, _THUMB_SIZE))

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # 1. Top Toolbar
        header = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        header.grid_columnconfigure(2, weight=1)

        ctk.CTkLabel(
            header,
            text="在线皮肤库",
            font=(FONT_FAMILY, 16, "bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, padx=(14, 8), pady=10, sticky="w")

        self.count_badge = ctk.CTkLabel(
            header,
            text="加载中…",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_HERO_BG,
            text_color=TAG_HERO_TEXT,
            corner_radius=8,
            padx=8,
            pady=2,
        )
        self.count_badge.grid(row=0, column=1, padx=(0, 12), pady=10, sticky="w")

        self.search_entry = ctk.CTkEntry(
            header,
            textvariable=self.search_var,
            placeholder_text="搜索干员或皮肤名称…",
            height=30,
            font=(FONT_FAMILY, 12),
            fg_color=BG_DROP,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
        )
        self.search_entry.grid(row=0, column=2, sticky="ew", padx=(0, 12), pady=10)
        self.search_var.trace_add("write", lambda *_a: self._render_cards())

        self.mirror_switch = ctk.CTkSwitch(
            header,
            text="国内加速",
            variable=self.mirror_var,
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
            command=self._on_mirror_toggled,
        )
        self.mirror_switch.grid(row=0, column=3, padx=(0, 10), pady=10)

        self.btn_multi_select = ctk.CTkButton(
            header,
            text="多选下载",
            width=82,
            height=30,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._toggle_multi_select_mode,
        )
        self.btn_multi_select.grid(row=0, column=4, padx=(0, 6), pady=10)

        self.btn_download_all = ctk.CTkButton(
            header,
            text="一键下载全部",
            width=102,
            height=30,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            command=self._download_all_missing,
        )
        self.btn_download_all.grid(row=0, column=5, padx=(0, 6), pady=10)

        self.btn_refresh = ctk.CTkButton(
            header,
            text="刷新",
            width=56,
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._refresh_catalog_async,
        )
        self.btn_refresh.grid(row=0, column=6, padx=(0, 12), pady=10)

        self.backup_netdisk_bar = build_backup_netdisk_bar(
            header,
            label_prefix="备用网盘更新",
        )
        self.backup_netdisk_bar.grid(
            row=1, column=0, columnspan=7, sticky="ew", padx=12, pady=(0, 9)
        )

        # 1b. Contextual Multi-Select Action Bar (hidden until multi-select mode is enabled)
        self.multi_bar = ctk.CTkFrame(
            self,
            fg_color="#162338",
            border_width=1,
            border_color=BORDER_ACCENT,
            corner_radius=10,
        )
        self.multi_bar.grid_columnconfigure(0, weight=1)

        self.multi_summary_label = ctk.CTkLabel(
            self.multi_bar,
            text="多选模式 · 点击可下载的皮肤卡片进行勾选",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=TAG_HERO_TEXT,
            anchor="w",
        )
        self.multi_summary_label.grid(row=0, column=0, sticky="ew", padx=(14, 10), pady=8)

        self.btn_select_all_missing = ctk.CTkButton(
            self.multi_bar,
            text="全选未拥有",
            width=86,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=7,
            command=self._select_all_downloadable,
        )
        self.btn_select_all_missing.grid(row=0, column=1, padx=(0, 6), pady=8)

        self.btn_clear_selection = ctk.CTkButton(
            self.multi_bar,
            text="清空所选",
            width=74,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=7,
            command=self._clear_selection,
        )
        self.btn_clear_selection.grid(row=0, column=2, padx=(0, 6), pady=8)

        self.btn_cancel_multi = ctk.CTkButton(
            self.multi_bar,
            text="取消多选",
            width=78,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            corner_radius=7,
            command=self._exit_multi_select,
        )
        self.btn_cancel_multi.grid(row=0, column=3, padx=(0, 8), pady=8)

        self.btn_download_selected = ctk.CTkButton(
            self.multi_bar,
            text="↓ 下载所选（0）",
            width=126,
            height=28,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=7,
            state="disabled",
            command=self._download_selected,
        )
        self.btn_download_selected.grid(row=0, column=4, padx=(0, 12), pady=8)

        # 2. Scrollable 3-column Skin Card Grid
        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.scroll.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 8))
        for col in range(3):
            self.scroll.grid_columnconfigure(col, weight=1, uniform="store_col")
        self._smooth_scroll.register(self.scroll)

        # 3. Bottom Footer Bar
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))
        footer.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            footer,
            text="正在获取在线皮肤目录…",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew", padx=(4, 12))

        self.btn_custom_source = ctk.CTkButton(
            footer,
            text="自定义源…",
            width=82,
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=8,
            command=self._configure_custom_source,
        )
        self.btn_custom_source.grid(row=0, column=1, padx=(0, 8))

        ctk.CTkButton(
            footer,
            text="关闭",
            width=72,
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=self._on_close_requested,
        ).grid(row=0, column=2)

    # ---- Lifecycle & Event Polling ---------------------------------------

    def _on_dm_event(self, event: tuple) -> None:
        self._events.put(event)

    def _ask_close_while_downloading(self) -> str:
        """Ask user whether to continue downloads in background, cancel & close, or stay."""
        snap = self._dm.snapshot()
        active_item: StoreSkinItem | None = snap["active_item"]
        q_len: int = snap["queue_len"]

        if active_item is not None and q_len > 0:
            summary = f"当前正在下载「{active_item.name}」（另有 {q_len} 款皮肤排队中）。"
        elif active_item is not None:
            summary = f"当前正在下载「{active_item.name}」。"
        else:
            summary = f"当前仍有 {q_len} 款皮肤在下载队列中。"

        result = {"choice": "stay"}
        dlg = ctk.CTkToplevel(self)
        dlg.title("警告：正在下载皮肤")
        dlg.configure(fg_color=BG_ROOT)
        dlg.resizable(False, False)
        dlg.transient(self)
        apply_window_icon(dlg)

        dlg.grid_columnconfigure(0, weight=1)
        box = ctk.CTkFrame(
            dlg,
            fg_color=BG_CARD,
            border_width=1,
            border_color="#8C5822",
            corner_radius=12,
        )
        box.grid(row=0, column=0, sticky="nsew", padx=16, pady=(16, 12))
        box.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            box,
            text="⚠ 皮肤下载尚未完成，是否转为后台下载？",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=TAG_WARN_TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))

        ctk.CTkLabel(
            box,
            text=summary,
            font=(FONT_FAMILY, 12, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
            justify="left",
            wraplength=420,
        ).grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))

        ctk.CTkLabel(
            box,
            text=(
                "选择「转为后台下载」后，关闭此窗口仍会在后台继续下载并自动导入本地皮肤库；\n"
                "随时可点击主界面右上角「在线皮肤库」查看实时进度。"
            ),
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=420,
        ).grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 16))
        btn_row.grid_columnconfigure(0, weight=1)

        def _choose(val: str) -> None:
            result["choice"] = val
            try:
                dlg.grab_release()
            except Exception:
                pass
            if dlg.winfo_exists():
                dlg.destroy()

        ctk.CTkButton(
            btn_row,
            text="取消下载并关闭",
            width=116,
            height=32,
            font=(FONT_FAMILY, 11),
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            corner_radius=8,
            command=lambda: _choose("cancel"),
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            btn_row,
            text="继续停留",
            width=82,
            height=32,
            font=(FONT_FAMILY, 11),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=8,
            command=lambda: _choose("stay"),
        ).grid(row=0, column=1, padx=(8, 8))

        ctk.CTkButton(
            btn_row,
            text="转为后台下载",
            width=116,
            height=32,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            command=lambda: _choose("background"),
        ).grid(row=0, column=2)

        dlg.protocol("WM_DELETE_WINDOW", lambda: _choose("stay"))
        dlg.bind("<Escape>", lambda _e: _choose("stay"))

        dlg.update_idletasks()
        w = max(476, dlg.winfo_reqwidth())
        h = max(210, dlg.winfo_reqheight())
        try:
            px = self.winfo_rootx() + (self.winfo_width() - w) // 2
            py = self.winfo_rooty() + (self.winfo_height() - h) // 2
            sw = dlg.winfo_screenwidth()
            sh = dlg.winfo_screenheight()
            px = max(20, min(px, sw - w - 20))
            py = max(20, min(py, sh - h - 40))
            dlg.geometry(f"{w}x{h}+{px}+{py}")
        except Exception:
            dlg.geometry(f"{w}x{h}")

        dlg.grab_set()
        dlg.focus_force()
        self.wait_window(dlg)
        return result["choice"]

    def _on_close_requested(self) -> None:
        if self._dm.is_running:
            choice = self._ask_close_while_downloading()
            if choice == "stay":
                return
            if choice == "cancel":
                self._dm.cancel_all()
            elif choice == "background":
                if self._on_background_download is not None:
                    try:
                        self._on_background_download()
                    except Exception:
                        pass
        self.destroy()

    def destroy(self) -> None:
        self._dm.unsubscribe(self._on_dm_event)
        self._smooth_scroll.stop_all()
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        super().destroy()

    def _schedule_poll(self) -> None:
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
        self._poll_job = self.after(80, self._poll_events)

    def _poll_events(self) -> None:
        self._poll_job = None
        if not self.winfo_exists():
            return
        processed = 0
        while processed < 24:
            try:
                ev = self._events.get_nowait()
            except queue.Empty:
                break
            processed += 1
            kind = ev[0]
            if kind == "catalog_ok":
                self._on_catalog_loaded(ev[1])
            elif kind == "catalog_err":
                self._on_catalog_error(ev[1])
            elif kind == "thumb_ok":
                self._on_thumb_loaded(ev[1], ev[2], ev[3])
            elif kind == "dl_queued":
                self._selected_ids.discard(ev[1])
                self._refresh_card_state(ev[1])
                if self._multi_select_mode:
                    self._update_multi_select_bar()
            elif kind == "dl_queued_cancelled":
                self._refresh_card_state(ev[1])
                if self._multi_select_mode:
                    self._update_multi_select_bar()
            elif kind == "dl_started":
                self._on_download_started(ev[1], ev[2])
            elif kind == "dl_progress":
                self._on_download_progress(ev[1], ev[2], ev[3], ev[4], ev[5])
            elif kind == "dl_done":
                self._on_download_finished(ev[1], ev[2], ev[3], ev[4])
            elif kind == "dl_idle":
                self._update_summary_status()
        if self.winfo_exists():
            self._schedule_poll()

    # ---- Catalog Fetching & Rendering ------------------------------------

    def _on_mirror_toggled(self) -> None:
        enabled = bool(self.mirror_var.get())
        self.service.set_store_use_mirror(enabled)
        mode_txt = "已开启国内加速（失败自动回退 GitHub 直连）" if enabled else "已切换为 GitHub 直连模式"
        self.status_label.configure(text=mode_txt, text_color=TEXT_SECONDARY)

    def _configure_custom_source(self) -> None:
        cur = self.service.store_catalog_url
        entered = simpledialog.askstring(
            "自定义皮肤源地址",
            f"输入自定义 catalog.json 链接（留空恢复官方源：\n{DEFAULT_CATALOG_CDN_URL}）：",
            initialvalue=cur,
            parent=self,
        )
        if entered is None:
            return
        self.service.set_store_catalog_url(entered.strip())
        self._refresh_catalog_async()

    def _refresh_catalog_async(self) -> None:
        if self._loading_catalog:
            return
        self._loading_catalog = True
        self.btn_refresh.configure(state="disabled", text="加载中")
        self.status_label.configure(text="正在拉取最新在线皮肤目录…", text_color=TEXT_SECONDARY)

        custom_url = self.service.store_catalog_url
        use_mirror = bool(self.mirror_var.get())

        def _worker() -> None:
            try:
                catalog = fetch_skin_catalog(custom_url=custom_url or None, use_mirror=use_mirror)
            except Exception as exc:
                self._events.put(("catalog_err", str(exc)))
            else:
                self._events.put(("catalog_ok", catalog))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_catalog_loaded(self, catalog: StoreCatalog) -> None:
        self._loading_catalog = False
        self._catalog = catalog
        self._local_hashes = self.service.get_local_pack_hashes()
        self.btn_refresh.configure(state="normal", text="刷新")
        self._render_cards()
        self._prune_invalid_selections()
        self._update_multi_select_bar()
        self._start_thumb_loader(catalog.items)
        self._update_summary_status()
        if self._on_catalog_loaded_cb is not None:
            try:
                self._on_catalog_loaded_cb(catalog)
            except Exception:
                pass

    def _on_catalog_error(self, err: str) -> None:
        self._loading_catalog = False
        self.btn_refresh.configure(state="normal", text="刷新")
        self.count_badge.configure(text="加载失败", fg_color=DANGER_BG, text_color=DANGER_TEXT)
        self.status_label.configure(text=f"目录加载失败：{err}", text_color=DANGER_TEXT)
        for child in self.scroll.winfo_children():
            child.destroy()
        self._cards_by_id.clear()
        ctk.CTkLabel(
            self.scroll,
            text=f"无法获取在线皮肤列表\n\n{err}\n\n可尝试切换「国内加速」开关或点击「刷新」重试。",
            font=(FONT_FAMILY, 13),
            text_color=DANGER_TEXT,
            justify="center",
        ).grid(row=0, column=0, columnspan=3, pady=80)

    def _start_thumb_loader(self, items: tuple[StoreSkinItem, ...]) -> None:
        self._thumb_generation += 1
        gen = self._thumb_generation
        use_mirror = bool(self.mirror_var.get())

        def _worker() -> None:
            for item in items:
                if gen != self._thumb_generation:
                    return
                cached = download_thumbnail(item, use_mirror=use_mirror)
                if cached is not None and gen == self._thumb_generation:
                    self._events.put(("thumb_ok", gen, item.pack_id, cached))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_thumb_loaded(self, gen: int, pack_id: str, path: Path) -> None:
        if gen != self._thumb_generation or not path.is_file():
            return
        try:
            with Image.open(path) as raw:
                rounded = _round_corners(raw, radius=12)
            ctk_img = ctk.CTkImage(light_image=rounded, dark_image=rounded, size=(_THUMB_SIZE, _THUMB_SIZE))
            self._thumb_ctk_refs[pack_id] = ctk_img
            ui = self._cards_by_id.get(pack_id)
            if ui is not None and ui["thumb_lbl"].winfo_exists():
                ui["thumb_lbl"].configure(image=ctk_img)
        except Exception:
            pass

    def _item_status(self, item: StoreSkinItem) -> str:
        """Return one of: 'downloading', 'queued', 'installed', 'update', 'available'."""
        snap = self._dm.snapshot()
        active_item = snap["active_item"]
        if active_item is not None and active_item.pack_id == item.pack_id:
            return "downloading"
        if item.pack_id in snap["queued_ids"]:
            return "queued"
        key = item.pack_id.casefold()
        if key in self._local_hashes:
            local_sha = self._local_hashes[key]
            if item.sha256 and local_sha == item.sha256:
                return "installed"
            return "update"
        return "available"

    def _update_summary_status(self) -> None:
        if self._catalog is None:
            return
        total = len(self._catalog.items)
        owned = sum(
            1 for it in self._catalog.items if it.pack_id.casefold() in self._local_hashes
        )
        self.count_badge.configure(
            text=f"{total} 款皮肤",
            fg_color=TAG_HERO_BG,
            text_color=TAG_HERO_TEXT,
        )
        snap = self._dm.snapshot()
        if snap["running"]:
            active_item = snap["active_item"]
            remaining = snap["queue_len"]
            if active_item is not None:
                q_note = f"（队列剩余 {remaining} 款）" if remaining else ""
                self.status_label.configure(
                    text=f"正在下载「{active_item.name}」…{q_note}",
                    text_color=TAG_HERO_TEXT,
                )
        else:
            self.status_label.configure(
                text=f"{self._catalog.catalog_name} · 共 {total} 款（本地已导入 {owned} 款） · 全部免费开源并强制 SHA-256 校验",
                text_color=TEXT_SECONDARY,
            )

    def _render_cards(self) -> None:
        for child in self.scroll.winfo_children():
            child.destroy()
        self._cards_by_id.clear()

        if self._catalog is None:
            return
        query = self.search_var.get().strip().casefold()
        filtered = [
            it
            for it in self._catalog.items
            if not query
            or query in it.name.casefold()
            or query in it.display_name.casefold()
            or query in it.operator.casefold()
            or query in it.skin_subtitle.casefold()
            or query in it.slug.casefold()
        ]
        if not filtered:
            ctk.CTkLabel(
                self.scroll,
                text="没有匹配该关键词的皮肤",
                font=(FONT_FAMILY, 13),
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, columnspan=3, pady=60)
            return

        for idx, item in enumerate(filtered):
            r = idx // 3
            c = idx % 3
            card = ctk.CTkFrame(
                self.scroll,
                fg_color=BG_CARD,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=12,
            )
            card.grid(row=r, column=c, sticky="nsew", padx=5, pady=5)
            card.grid_columnconfigure(1, weight=1)

            thumb_img = self._thumb_ctk_refs.get(item.pack_id, self._placeholder_img)
            thumb_lbl = ctk.CTkLabel(card, text="", image=thumb_img)
            thumb_lbl.grid(row=0, column=0, rowspan=4, padx=(10, 10), pady=10, sticky="nw")

            title_lbl = ctk.CTkLabel(
                card,
                text=item.operator,
                font=(FONT_FAMILY, 13, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            title_lbl.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=(10, 0))

            sub_lbl = ctk.CTkLabel(
                card,
                text=item.skin_subtitle or item.series,
                font=(FONT_FAMILY, 11),
                text_color=TEXT_SECONDARY,
                anchor="w",
            )
            sub_lbl.grid(row=1, column=1, sticky="ew", padx=(0, 10), pady=(0, 4))

            # Compact tag + size row
            tag_row = ctk.CTkFrame(card, fg_color="transparent")
            tag_row.grid(row=2, column=1, sticky="ew", padx=(0, 10), pady=(0, 6))
            meta_txt = _format_size(item.size)
            if item.voice_count > 0:
                meta_txt += f" · {item.voice_count} 语音"
            meta_lbl = ctk.CTkLabel(
                tag_row,
                text=meta_txt,
                font=(FONT_FAMILY, 10),
                text_color=TEXT_MUTED,
                anchor="w",
            )
            meta_lbl.pack(side="left")
            pvp_lbl = None
            if item.has_pvp_anim:
                pvp_lbl = ctk.CTkLabel(
                    tag_row,
                    text="PvP演出",
                    font=(FONT_FAMILY, 9, "bold"),
                    fg_color=TAG_SPINE_BG,
                    text_color=TAG_SPINE_TEXT,
                    corner_radius=5,
                    padx=5,
                    pady=1,
                )
                pvp_lbl.pack(side="right")

            # Action button + progress bar
            action_frame = ctk.CTkFrame(card, fg_color="transparent")
            action_frame.grid(row=3, column=1, sticky="ew", padx=(0, 10), pady=(0, 10))
            action_frame.grid_columnconfigure(0, weight=1)

            btn = ctk.CTkButton(
                action_frame,
                text="",
                height=28,
                font=(FONT_FAMILY, 11, "bold"),
                corner_radius=7,
                command=lambda it=item: self._on_card_action(it),
            )
            btn.grid(row=0, column=0, sticky="ew")

            pbar = ctk.CTkProgressBar(
                action_frame,
                height=5,
                progress_color=ACCENT_BLUE,
                fg_color="#252E3F",
                corner_radius=3,
            )
            pbar.set(0.0)

            plbl = ctk.CTkLabel(
                action_frame,
                text="",
                font=(FONT_FAMILY, 10),
                text_color=TAG_HERO_TEXT,
                anchor="w",
            )

            clickable_widgets = [card, thumb_lbl, title_lbl, sub_lbl, tag_row, meta_lbl]
            if pvp_lbl is not None:
                clickable_widgets.append(pvp_lbl)
            for w in clickable_widgets:
                w.bind("<Button-1>", lambda _e, it=item: self._on_card_surface_click(it))

            self._cards_by_id[item.pack_id] = {
                "card": card,
                "thumb_lbl": thumb_lbl,
                "btn": btn,
                "pbar": pbar,
                "plbl": plbl,
                "item": item,
            }
            self._refresh_card_state(item.pack_id)

    def _is_downloadable(self, item: StoreSkinItem) -> bool:
        return self._item_status(item) in ("available", "update")

    def _on_escape_key(self, _event=None) -> None:
        if self._multi_select_mode:
            self._exit_multi_select()

    def _toggle_multi_select_mode(self) -> None:
        if self._multi_select_mode:
            self._exit_multi_select()
        else:
            self._enter_multi_select()

    def _enter_multi_select(self) -> None:
        if self._catalog is None:
            return
        self._multi_select_mode = True
        self._prune_invalid_selections()
        self.btn_multi_select.configure(
            text="取消多选",
            fg_color=DANGER_BG,
            hover_color=DANGER_HOVER,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
        )
        self.multi_bar.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 8))
        for pack_id in list(self._cards_by_id.keys()):
            self._refresh_card_state(pack_id)
        self._update_multi_select_bar()

    def _exit_multi_select(self) -> None:
        if not self._multi_select_mode and not self._selected_ids:
            return
        self._multi_select_mode = False
        self._selected_ids.clear()
        self.btn_multi_select.configure(
            text="多选下载",
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
        )
        self.multi_bar.grid_forget()
        for pack_id in list(self._cards_by_id.keys()):
            self._refresh_card_state(pack_id)

    def _prune_invalid_selections(self) -> None:
        if not self._selected_ids or self._catalog is None:
            return
        valid = {
            it.pack_id
            for it in self._catalog.items
            if it.pack_id in self._selected_ids and self._is_downloadable(it)
        }
        self._selected_ids = valid

    def _update_multi_select_bar(self) -> None:
        if not self._multi_select_mode:
            return
        self._prune_invalid_selections()
        selected_items = (
            [it for it in self._catalog.items if it.pack_id in self._selected_ids]
            if self._catalog is not None
            else []
        )
        count = len(selected_items)
        total_bytes = sum(it.size for it in selected_items)
        if count > 0:
            self.multi_summary_label.configure(
                text=f"多选模式 · 已选择 {count} 款皮肤（约 {_format_size(total_bytes)}）",
                text_color=TAG_HERO_TEXT,
            )
            self.btn_download_selected.configure(
                text=f"↓ 下载所选（{count}）",
                state="normal",
            )
            self.btn_clear_selection.configure(state="normal")
        else:
            self.multi_summary_label.configure(
                text="多选模式 · 点击可下载的皮肤卡片进行勾选（按 Esc 可取消多选）",
                text_color=TEXT_SECONDARY,
            )
            self.btn_download_selected.configure(
                text="↓ 下载所选（0）",
                state="disabled",
            )
            self.btn_clear_selection.configure(state="disabled")

    def _toggle_item_selection(self, item: StoreSkinItem) -> None:
        if not self._is_downloadable(item):
            return
        if item.pack_id in self._selected_ids:
            self._selected_ids.discard(item.pack_id)
        else:
            self._selected_ids.add(item.pack_id)
        self._refresh_card_state(item.pack_id)
        self._update_multi_select_bar()

    def _on_card_surface_click(self, item: StoreSkinItem) -> None:
        if self._multi_select_mode:
            self._toggle_item_selection(item)

    def _select_all_downloadable(self) -> None:
        if self._catalog is None:
            return
        changed = False
        for pack_id, ui in self._cards_by_id.items():
            item: StoreSkinItem = ui["item"]
            if self._is_downloadable(item) and pack_id not in self._selected_ids:
                self._selected_ids.add(pack_id)
                self._refresh_card_state(pack_id)
                changed = True
        if not changed:
            for item in self._catalog.items:
                if self._is_downloadable(item) and item.pack_id not in self._selected_ids:
                    self._selected_ids.add(item.pack_id)
                    self._refresh_card_state(item.pack_id)
        self._update_multi_select_bar()

    def _clear_selection(self) -> None:
        if not self._selected_ids:
            return
        prev = list(self._selected_ids)
        self._selected_ids.clear()
        for pack_id in prev:
            self._refresh_card_state(pack_id)
        self._update_multi_select_bar()

    def _download_selected(self) -> None:
        if self._catalog is None:
            return
        self._prune_invalid_selections()
        targets = [
            it
            for it in self._catalog.items
            if it.pack_id in self._selected_ids and self._is_downloadable(it)
        ]
        if not targets:
            return
        update_targets = [it for it in targets if self._item_status(it) == "update"]
        preserve_settings = True
        if update_targets:
            choice = self._ask_update_preserve_settings(
                update_targets, total_count=len(targets)
            )
            if choice is None:
                return
            preserve_settings = choice
        self._exit_multi_select()
        for item in targets:
            self._enqueue_download(item, preserve_user_settings=preserve_settings)

    def _refresh_card_state(self, pack_id: str) -> None:
        ui = self._cards_by_id.get(pack_id)
        if ui is None or not ui["btn"].winfo_exists():
            return
        item: StoreSkinItem = ui["item"]
        state = self._item_status(item)
        btn = ui["btn"]
        pbar = ui["pbar"]
        plbl = ui["plbl"]
        card = ui["card"]

        if state == "downloading":
            card.configure(fg_color=BG_CARD, border_width=1, border_color=BORDER_ACCENT)
            btn.configure(
                text="✕ 取消下载",
                state="normal",
                fg_color=DANGER_BG,
                hover_color=DANGER_HOVER,
                border_width=1,
                border_color=DANGER_BORDER,
                text_color=DANGER_TEXT,
            )
            pbar.grid(row=1, column=0, sticky="ew", pady=(5, 2))
            plbl.grid(row=2, column=0, sticky="ew")
            snap = self._dm.snapshot()
            prog = snap["active_progress"]
            if prog is not None:
                self._apply_progress_to_card(ui, *prog)
        elif state == "queued":
            card.configure(fg_color=BG_CARD, border_width=1, border_color=BORDER_SUBTLE)
            btn.configure(
                text="排队等待中（点此取消）",
                state="normal",
                fg_color=TAG_STATIC_BG,
                hover_color=BG_CARD_HOVER,
                border_width=1,
                border_color=BORDER_SUBTLE,
                text_color=TAG_STATIC_TEXT,
            )
            pbar.grid_forget()
            plbl.grid_forget()
        elif state == "installed":
            card.configure(fg_color=BG_CARD, border_width=1, border_color="#1D4D38")
            btn.configure(
                text="✓ 已拥有（最新版）",
                state="disabled",
                fg_color=TAG_DEPLOYED_BG,
                hover_color=TAG_DEPLOYED_BG,
                border_width=1,
                border_color="#1D5C47",
                text_color=TAG_DEPLOYED_TEXT,
            )
            pbar.grid_forget()
            plbl.grid_forget()
        elif self._multi_select_mode:
            selected = pack_id in self._selected_ids
            if selected:
                card.configure(fg_color="#192B44", border_width=2, border_color=BORDER_ACCENT)
                btn.configure(
                    text="☑ 已选中（点击取消）",
                    state="normal",
                    fg_color=ACCENT_BLUE,
                    hover_color=ACCENT_BLUE_HOVER,
                    border_width=0,
                    text_color="#FFFFFF",
                )
            elif state == "update":
                card.configure(fg_color=BG_CARD, border_width=1, border_color="#784919")
                btn.configure(
                    text="☐ 勾选更新",
                    state="normal",
                    fg_color=TAG_WARN_BG,
                    hover_color="#4A2F18",
                    border_width=1,
                    border_color="#8C5822",
                    text_color=TAG_WARN_TEXT,
                )
            else:
                card.configure(fg_color=BG_CARD, border_width=1, border_color=BORDER_SUBTLE)
                btn.configure(
                    text="☐ 勾选下载",
                    state="normal",
                    fg_color=BG_DROP,
                    hover_color=BG_CARD_HOVER,
                    border_width=1,
                    border_color=BORDER_SUBTLE,
                    text_color=TEXT_PRIMARY,
                )
            pbar.grid_forget()
            plbl.grid_forget()
        elif state == "update":
            card.configure(fg_color=BG_CARD, border_width=1, border_color="#784919")
            btn.configure(
                text="↑ 更新皮肤",
                state="normal",
                fg_color=TAG_WARN_BG,
                hover_color="#4A2F18",
                border_width=1,
                border_color="#8C5822",
                text_color=TAG_WARN_TEXT,
            )
            pbar.grid_forget()
            plbl.grid_forget()
        else:
            card.configure(fg_color=BG_CARD, border_width=1, border_color=BORDER_SUBTLE)
            btn.configure(
                text="↓ 下载并导入",
                state="normal",
                fg_color=ACCENT_BLUE,
                hover_color=ACCENT_BLUE_HOVER,
                border_width=0,
                text_color="#FFFFFF",
            )
            pbar.grid_forget()
            plbl.grid_forget()

    # ---- Download Queue & Worker -----------------------------------------

    def _ask_update_preserve_settings(
        self,
        update_items: list[StoreSkinItem],
        *,
        total_count: int | None = None,
    ) -> bool | None:
        """Ask user whether to preserve existing custom settings when updating local skins.

        Returns:
            True  -> download & overwrite while preserving existing user settings
            False -> download & overwrite using the new skin pack's default settings
            None  -> cancel download
        """
        result: dict[str, bool | None] = {"preserve": None}
        dlg_w = 520
        dlg_h = 350

        dlg = ctk.CTkToplevel(self)
        dlg.title("确认更新皮肤")
        dlg.geometry(f"{dlg_w}x{dlg_h}")
        dlg.minsize(460, 310)
        dlg.configure(fg_color=BG_ROOT)
        dlg.transient(self)
        try:
            dlg.grab_set()
        except Exception:
            pass
        apply_window_icon(dlg)

        dlg.grid_columnconfigure(0, weight=1)
        dlg.grid_rowconfigure(1, weight=1)

        total = total_count if total_count is not None else len(update_items)
        if len(update_items) == 1 and total == 1:
            header_text = f"即将覆盖更新本地已有皮肤「{update_items[0].name}」："
        else:
            header_text = f"检测到以下 {len(update_items)} 款皮肤已存在于本地："

        ctk.CTkLabel(
            dlg,
            text=header_text,
            font=(FONT_FAMILY, 14, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
            wraplength=475,
            justify="left",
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
        lines = [
            f"• {it.name}（v{it.version} · {_format_size(it.size)}）"
            for it in update_items
        ]
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")

        new_only_count = max(0, total - len(update_items))
        extra_note = (
            f"\n（其余 {new_only_count} 款未拥有的新皮肤将直接采用默认设置下载导入。）"
            if new_only_count > 0
            else ""
        )
        ctk.CTkLabel(
            dlg,
            text=(
                "覆盖更新时，是否需要保留原皮肤的自定义设置（立绘坐标、5 场景偏移、头像偏移与自定义语音）？"
                + extra_note
            ),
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
            try:
                dlg.grab_release()
            except Exception:
                pass
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", lambda: _choose(None))
        dlg.bind("<Escape>", lambda _e: _choose(None))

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

        dlg.update_idletasks()
        try:
            screen_h = max(600, int(dlg.winfo_screenheight() or 900))
            screen_w = max(800, int(dlg.winfo_screenwidth() or 1280))
            px = self.winfo_rootx() + (self.winfo_width() - dlg_w) // 2
            py = self.winfo_rooty() + (self.winfo_height() - dlg_h) // 2
            px = max(20, min(px, screen_w - dlg_w - 20))
            py = max(20, min(py, screen_h - dlg_h - 60))
            dlg.geometry(f"{dlg_w}x{dlg_h}+{px}+{py}")
        except Exception:
            pass

        dlg.lift()
        dlg.focus_force()
        self.wait_window(dlg)
        return result["preserve"]

    def _on_card_action(self, item: StoreSkinItem) -> None:
        state = self._item_status(item)
        if state in ("downloading", "queued"):
            self._dm.cancel_item(item.pack_id)
            return
        if state == "installed":
            return
        if self._multi_select_mode:
            self._toggle_item_selection(item)
            return
        preserve_settings = True
        if state == "update":
            choice = self._ask_update_preserve_settings([item], total_count=1)
            if choice is None:
                return
            preserve_settings = choice
        self._enqueue_download(item, preserve_user_settings=preserve_settings)

    def _download_all_missing(self) -> None:
        if self._catalog is None:
            return
        targets = [
            it
            for it in self._catalog.items
            if self._item_status(it) in ("available", "update")
        ]
        if not targets:
            messagebox.showinfo("提示", "在线皮肤库中的全部皮肤你都已拥有最新版！", parent=self)
            return
        update_targets = [it for it in targets if self._item_status(it) == "update"]
        preserve_settings = True
        if update_targets:
            choice = self._ask_update_preserve_settings(
                update_targets, total_count=len(targets)
            )
            if choice is None:
                return
            preserve_settings = choice
        if self._multi_select_mode:
            self._exit_multi_select()
        for item in targets:
            self._enqueue_download(item, preserve_user_settings=preserve_settings)

    def _enqueue_download(
        self,
        item: StoreSkinItem,
        *,
        preserve_user_settings: bool = True,
    ) -> None:
        self._selected_ids.discard(item.pack_id)
        self._dm.enqueue(item, preserve_user_settings=preserve_user_settings)

    def _on_download_started(self, item: StoreSkinItem, remaining: int) -> None:
        self._refresh_card_state(item.pack_id)
        q_note = f"（队列剩余 {remaining} 款）" if remaining else ""
        self.status_label.configure(
            text=f"正在下载「{item.name}」…{q_note}",
            text_color=TAG_HERO_TEXT,
        )

    def _apply_progress_to_card(
        self, ui: dict, done: int, total: int, bps: float, label: str
    ) -> None:
        if total > 0:
            ratio = max(0.0, min(1.0, done / float(total)))
            ui["pbar"].set(ratio)
            pct = int(round(ratio * 100))
            spd = _format_speed(bps)
            if done >= total:
                ui["plbl"].configure(text="校验并导入本地皮肤库…")
            elif label:
                ui["plbl"].configure(text=f"{pct}% · {spd} · {label}")
            else:
                ui["plbl"].configure(text=f"{pct}% · 准备下载…")
        else:
            ui["plbl"].configure(text=f"已下载 {_format_size(done)} · {label}")

    def _on_download_progress(
        self, pack_id: str, done: int, total: int, bps: float, label: str
    ) -> None:
        ui = self._cards_by_id.get(pack_id)
        if ui is None or not ui["pbar"].winfo_exists():
            return
        self._apply_progress_to_card(ui, done, total, bps, label)

    def _on_download_finished(
        self, item: StoreSkinItem, status: str, err: str | None, has_more: bool
    ) -> None:
        if status == "ok":
            self._local_hashes = self.service.get_local_pack_hashes()
            self._selected_ids.discard(item.pack_id)
            self._refresh_card_state(item.pack_id)
            if self._multi_select_mode:
                self._update_multi_select_bar()
            self.status_label.configure(
                text=f"✓ 已成功下载并导入「{item.name}」",
                text_color=TAG_DEPLOYED_TEXT,
            )
            if self._owns_download_manager and self._on_skin_imported is not None:
                try:
                    self._on_skin_imported()
                except Exception:
                    pass
        elif status == "cancelled":
            self._refresh_card_state(item.pack_id)
            self.status_label.configure(
                text=f"已取消下载「{item.name}」",
                text_color=TEXT_SECONDARY,
            )
        else:
            self._refresh_card_state(item.pack_id)
            self.status_label.configure(
                text=f"下载「{item.name}」失败：{err}",
                text_color=DANGER_TEXT,
            )
            if not has_more:
                messagebox.showerror(
                    "皮肤下载失败",
                    f"「{item.name}」下载或导入失败：\n\n{err}\n\n可尝试切换「国内加速」开关后重试。",
                    parent=self,
                )
