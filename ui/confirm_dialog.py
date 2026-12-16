#!/usr/bin/env python3
"""Screen-safe dark-slate modal dialog with scrollable item list and pinned footer buttons."""

from __future__ import annotations

import customtkinter as ctk

from ui.animations import SmoothScrollController
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_ROOT,
    BORDER_SUBTLE,
    FONT_FAMILY,
    TAG_DEPLOYED_TEXT,
    TAG_WARN_BG,
    TAG_WARN_TEXT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    apply_window_icon,
)


class ScrollableListDialog(ctk.CTkToplevel):
    """Modal confirmation / summary dialog whose action buttons never overflow off-screen."""

    def __init__(
        self,
        parent,
        *,
        title: str,
        header: str,
        items: list[str],
        notes: list[str] | None = None,
        confirm_text: str = "确认",
        cancel_text: str | None = "取消",
        header_color: str = TEXT_PRIMARY,
        notes_is_warning: bool = False,
    ) -> None:
        super().__init__(parent)
        self.confirmed = False
        self._closed = False

        self.title(title)
        screen_h = max(600, int(self.winfo_screenheight() or 900))
        screen_w = max(800, int(self.winfo_screenwidth() or 1280))
        dlg_w = min(580, screen_w - 80)
        # Dynamic compact height for few items, strictly capped for 80+ items
        est_list_h = max(90, min(280, len(items) * 24 + 24))
        notes_list = [n for n in (notes or []) if str(n).strip()]
        est_notes_h = min(130, len(notes_list) * 24 + 20) if notes_list else 0
        dlg_h = min(screen_h - 120, max(280, 155 + est_list_h + est_notes_h))

        self.geometry(f"{dlg_w}x{dlg_h}")
        self.minsize(460, 260)
        self.configure(fg_color=BG_ROOT)
        apply_window_icon(self)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.bind("<Return>", lambda _e: self._on_confirm())

        self._smooth_scroll = SmoothScrollController(self)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # 1. Header
        hdr_frame = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        hdr_frame.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 8))
        hdr_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            hdr_frame,
            text=header,
            font=(FONT_FAMILY, 13, "bold"),
            text_color=header_color,
            anchor="w",
            justify="left",
            wraplength=dlg_w - 56,
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=10)

        # 2. Scrollable list body (flexibly absorbs 1..200+ entries without overflowing)
        list_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        list_card.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(0, weight=1)

        self.scroll = ctk.CTkScrollableFrame(
            list_card,
            fg_color="transparent",
            corner_radius=8,
        )
        self.scroll.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self.scroll.grid_columnconfigure(0, weight=1)
        self._smooth_scroll.register(self.scroll)

        # Render in compact grouped text blocks (super fast even for 176+ entries)
        chunk_size = 20
        for block_idx in range(0, max(1, len(items)), chunk_size):
            chunk = items[block_idx : block_idx + chunk_size]
            if not chunk:
                continue
            ctk.CTkLabel(
                self.scroll,
                text="\n".join(chunk),
                font=(FONT_FAMILY, 11),
                text_color=TEXT_PRIMARY,
                anchor="nw",
                justify="left",
                wraplength=dlg_w - 76,
            ).grid(row=block_idx // chunk_size, column=0, sticky="ew", padx=8, pady=(4, 2))

        # 3. Optional notes/warnings box (scrollable if long)
        if notes_list:
            notes_bg = TAG_WARN_BG if notes_is_warning else BG_DROP
            notes_fg = TAG_WARN_TEXT if notes_is_warning else TEXT_SECONDARY
            notes_box = ctk.CTkFrame(
                self,
                fg_color=notes_bg,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=9,
            )
            notes_box.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))
            notes_box.grid_columnconfigure(0, weight=1)
            if len(notes_list) > 4:
                notes_scroll = ctk.CTkScrollableFrame(
                    notes_box,
                    fg_color="transparent",
                    height=96,
                    corner_radius=6,
                )
                notes_scroll.grid(row=0, column=0, sticky="ew", padx=4, pady=4)
                notes_scroll.grid_columnconfigure(0, weight=1)
                self._smooth_scroll.register(notes_scroll)
                ctk.CTkLabel(
                    notes_scroll,
                    text="\n".join(notes_list),
                    font=(FONT_FAMILY, 10),
                    text_color=notes_fg,
                    anchor="nw",
                    justify="left",
                    wraplength=dlg_w - 76,
                ).grid(row=0, column=0, sticky="ew", padx=6, pady=2)
            else:
                ctk.CTkLabel(
                    notes_box,
                    text="\n".join(notes_list),
                    font=(FONT_FAMILY, 10),
                    text_color=notes_fg,
                    anchor="w",
                    justify="left",
                    wraplength=dlg_w - 56,
                ).grid(row=0, column=0, sticky="ew", padx=10, pady=8)

        # 4. Pinned bottom footer (always visible inside dialog bounds)
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=14, pady=(2, 14))
        footer.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            footer,
            text=f"共 {len(items)} 项（列表可上下滚动查看）" if len(items) > 8 else "",
            font=(FONT_FAMILY, 10),
            text_color=TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        btn_row = ctk.CTkFrame(footer, fg_color="transparent")
        btn_row.grid(row=0, column=1, sticky="e")

        if cancel_text is not None:
            ctk.CTkButton(
                btn_row,
                text=cancel_text,
                width=88,
                height=32,
                corner_radius=8,
                fg_color=BG_CARD,
                hover_color=BG_CARD_HOVER,
                border_width=1,
                border_color=BORDER_SUBTLE,
                text_color=TEXT_PRIMARY,
                font=(FONT_FAMILY, 11),
                command=self._on_cancel,
            ).pack(side="left", padx=(0, 8))

        self.confirm_btn = ctk.CTkButton(
            btn_row,
            text=confirm_text,
            width=108,
            height=32,
            corner_radius=8,
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            font=(FONT_FAMILY, 11, "bold"),
            command=self._on_confirm,
        )
        self.confirm_btn.pack(side="left")

        self.update_idletasks()
        try:
            px = parent.winfo_rootx() + (parent.winfo_width() - dlg_w) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - dlg_h) // 2
            px = max(20, min(px, screen_w - dlg_w - 20))
            py = max(20, min(py, screen_h - dlg_h - 60))
            self.geometry(f"{dlg_w}x{dlg_h}+{px}+{py}")
        except Exception:
            pass
        self.confirm_btn.focus_set()

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._smooth_scroll.stop_all()
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def _on_confirm(self) -> None:
        self.confirmed = True
        self._close()

    def _on_cancel(self) -> None:
        self.confirmed = False
        self._close()


def ask_scrollable_confirm(
    parent,
    *,
    title: str,
    header: str,
    items: list[str],
    notes: list[str] | None = None,
    confirm_text: str = "确认安装",
    cancel_text: str = "取消",
) -> bool:
    dlg = ScrollableListDialog(
        parent,
        title=title,
        header=header,
        items=items,
        notes=notes,
        confirm_text=confirm_text,
        cancel_text=cancel_text,
    )
    parent.wait_window(dlg)
    return bool(dlg.confirmed)


def show_scrollable_result(
    parent,
    *,
    title: str,
    header: str,
    items: list[str],
    notes: list[str] | None = None,
    is_warning: bool = False,
) -> None:
    dlg = ScrollableListDialog(
        parent,
        title=title,
        header=header,
        items=items,
        notes=notes,
        confirm_text="确定",
        cancel_text=None,
        header_color=TAG_WARN_TEXT if is_warning else TAG_DEPLOYED_TEXT,
        notes_is_warning=is_warning,
    )
    parent.wait_window(dlg)
