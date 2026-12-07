#!/usr/bin/env python3
"""Online Skin Store dialog: browse, search, and 1-click download/import community skin packs."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import messagebox, simpledialog
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageDraw

from core.app_logging import get_logger
from core.lite_service import LiteSkinService
from core.skin_store import (
    DEFAULT_CATALOG_CDN_URL,
    DownloadCancelledError,
    StoreCatalog,
    StoreSkinItem,
    download_thumbnail,
    fetch_skin_catalog,
)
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
        on_skin_imported: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self._on_skin_imported = on_skin_imported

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

        self._download_queue: deque[StoreSkinItem] = deque()
        self._queued_ids: set[str] = set()
        self._active_item: StoreSkinItem | None = None
        self._active_cancel: threading.Event | None = None
        self._download_running: bool = False

        # Widget registries & strong image refs
        self._cards_by_id: dict[str, dict] = {}
        self._thumb_ctk_refs: dict[str, ctk.CTkImage] = {}
        self._placeholder_img: ctk.CTkImage = self._make_placeholder()
        self._thumb_generation: int = 0

        self.mirror_var = ctk.BooleanVar(value=self.service.store_use_mirror)
        self.search_var = ctk.StringVar(value="")

        self._build_ui()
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
        self.grid_rowconfigure(1, weight=1)

        # 1. Top Toolbar
        header = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 10))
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
        self.btn_download_all.grid(row=0, column=4, padx=(0, 6), pady=10)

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
        self.btn_refresh.grid(row=0, column=5, padx=(0, 12), pady=10)

        # 2. Scrollable 3-column Skin Card Grid
        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color="#2A3346",
            scrollbar_button_hover_color="#3B4761",
        )
        self.scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        for col in range(3):
            self.scroll.grid_columnconfigure(col, weight=1, uniform="store_col")

        # 3. Bottom Footer Bar
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))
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

    def _on_close_requested(self) -> None:
        if self._download_running:
            if not messagebox.askyesno(
                "正在下载皮肤",
                "当前仍有皮肤正在下载，确定取消剩余下载并关闭窗口？",
                parent=self,
            ):
                return
            self._download_queue.clear()
            self._queued_ids.clear()
            if self._active_cancel is not None:
                self._active_cancel.set()
        self.destroy()

    def destroy(self) -> None:
        if self._active_cancel is not None:
            self._active_cancel.set()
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
            elif kind == "dl_progress":
                self._on_download_progress(ev[1], ev[2], ev[3], ev[4], ev[5])
            elif kind == "dl_done":
                self._on_download_finished(ev[1], ev[2], ev[3])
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
        self._start_thumb_loader(catalog.items)
        self._update_summary_status()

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
        if self._active_item is not None and self._active_item.pack_id == item.pack_id:
            return "downloading"
        if item.pack_id in self._queued_ids:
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
        if not self._download_running:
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
            ctk.CTkLabel(
                tag_row,
                text=meta_txt,
                font=(FONT_FAMILY, 10),
                text_color=TEXT_MUTED,
                anchor="w",
            ).pack(side="left")
            if item.has_pvp_anim:
                ctk.CTkLabel(
                    tag_row,
                    text="PvP演出",
                    font=(FONT_FAMILY, 9, "bold"),
                    fg_color=TAG_SPINE_BG,
                    text_color=TAG_SPINE_TEXT,
                    corner_radius=5,
                    padx=5,
                    pady=1,
                ).pack(side="right")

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

            self._cards_by_id[item.pack_id] = {
                "card": card,
                "thumb_lbl": thumb_lbl,
                "btn": btn,
                "pbar": pbar,
                "plbl": plbl,
                "item": item,
            }
            self._refresh_card_state(item.pack_id)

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
            card.configure(border_color=BORDER_ACCENT)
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
        elif state == "queued":
            card.configure(border_color=BORDER_SUBTLE)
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
            card.configure(border_color="#1D4D38")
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
        elif state == "update":
            card.configure(border_color="#784919")
            btn.configure(
                text="↑ 更新皮肤（保留设置）",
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
            card.configure(border_color=BORDER_SUBTLE)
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

    def _on_card_action(self, item: StoreSkinItem) -> None:
        state = self._item_status(item)
        if state == "downloading":
            if self._active_cancel is not None:
                self._active_cancel.set()
            return
        if state == "queued":
            self._queued_ids.discard(item.pack_id)
            self._download_queue = deque(x for x in self._download_queue if x.pack_id != item.pack_id)
            self._refresh_card_state(item.pack_id)
            return
        if state == "installed":
            return
        self._enqueue_download(item)

    def _download_all_missing(self) -> None:
        if self._catalog is None:
            return
        added = 0
        for item in self._catalog.items:
            if self._item_status(item) in ("available", "update"):
                self._enqueue_download(item)
                added += 1
        if added == 0:
            messagebox.showinfo("提示", "在线皮肤库中的全部皮肤你都已拥有最新版！", parent=self)

    def _enqueue_download(self, item: StoreSkinItem) -> None:
        if item.pack_id in self._queued_ids:
            return
        if self._active_item is not None and self._active_item.pack_id == item.pack_id:
            return
        self._download_queue.append(item)
        self._queued_ids.add(item.pack_id)
        self._refresh_card_state(item.pack_id)
        if not self._download_running:
            self._kick_next_download()

    def _kick_next_download(self) -> None:
        if not self._download_queue:
            self._download_running = False
            self._active_item = None
            self._active_cancel = None
            self._update_summary_status()
            return

        item = self._download_queue.popleft()
        self._queued_ids.discard(item.pack_id)
        self._download_running = True
        self._active_item = item
        cancel_ev = threading.Event()
        self._active_cancel = cancel_ev
        self._refresh_card_state(item.pack_id)

        use_mirror = bool(self.mirror_var.get())
        remaining = len(self._download_queue)
        q_note = f"（队列剩余 {remaining} 款）" if remaining else ""
        self.status_label.configure(
            text=f"正在下载「{item.name}」…{q_note}",
            text_color=TAG_HERO_TEXT,
        )

        def _worker() -> None:
            def _progress(done: int, total: int, bps: float, label: str) -> None:
                self._events.put(("dl_progress", item.pack_id, done, total, bps, label))

            try:
                self.service.download_and_import_store_skin(
                    item,
                    use_mirror=use_mirror,
                    progress_cb=_progress,
                    cancel_event=cancel_ev,
                )
            except DownloadCancelledError:
                self._events.put(("dl_done", item, "cancelled", None))
            except Exception as exc:
                get_logger().warning("Store download/import failed for %s: %s", item.slug, exc)
                self._events.put(("dl_done", item, "error", str(exc)))
            else:
                self._events.put(("dl_done", item, "ok", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_download_progress(
        self, pack_id: str, done: int, total: int, bps: float, label: str
    ) -> None:
        ui = self._cards_by_id.get(pack_id)
        if ui is None or not ui["pbar"].winfo_exists():
            return
        if total > 0:
            ratio = max(0.0, min(1.0, done / float(total)))
            ui["pbar"].set(ratio)
            pct = int(round(ratio * 100))
            spd = _format_speed(bps)
            if done >= total:
                ui["plbl"].configure(text="校验并导入本地皮肤库…")
            else:
                ui["plbl"].configure(text=f"{pct}% · {spd} · {label}")
        else:
            ui["plbl"].configure(text=f"已下载 {_format_size(done)} · {label}")

    def _on_download_finished(self, item: StoreSkinItem, status: str, err: str | None) -> None:
        self._active_item = None
        self._active_cancel = None
        if status == "ok":
            self._local_hashes = self.service.get_local_pack_hashes()
            self._refresh_card_state(item.pack_id)
            self.status_label.configure(
                text=f"✓ 已成功下载并导入「{item.name}」",
                text_color=TAG_DEPLOYED_TEXT,
            )
            if self._on_skin_imported is not None:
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
            if not self._download_queue:
                messagebox.showerror(
                    "皮肤下载失败",
                    f"「{item.name}」下载或导入失败：\n\n{err}\n\n可尝试切换「国内加速」开关后重试。",
                    parent=self,
                )

        self._kick_next_download()
