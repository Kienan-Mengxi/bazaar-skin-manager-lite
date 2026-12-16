#!/usr/bin/env python3
"""Left-side hero roster panel with default-collapsed custom skin sub-slots."""

from __future__ import annotations

from tkinter import messagebox

import customtkinter as ctk

from core.app_logging import translate_runtime_warning
from core.lite_service import PackInfo
from core.native_skins import is_default_adapter_id
from core.paths import hero_avatar_path
from ui.card_render import (
    render_hero_badge_avatar,
    render_hero_slot_watermark,
    short_hero_label,
    skin_card_title,
)
from ui.native_skin_picker import NativeSkinPickerDialog
from ui.theme import (
    BG_CARD_HOVER,
    BG_DROP,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    DANGER_HOVER,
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
    truncate_display_text,
)

SLOT_EMPTY_BG = "#0F141D"
SLOT_EMPTY_BORDER = "#3B4C66"
SLOT_FILLED_BG = "#1A2436"
SLOT_FILLED_BORDER = "#38578A"
SLOT_DROP_BG = "#1D3558"
SLOT_DROP_BORDER = "#60A5FA"
CARD_FILLED_BORDER = "#2F4363"


def slot_status_badge(adapter_id: str, pack: PackInfo) -> tuple[str, str, str] | None:
    """Return accurate per-slot status pill for a left-side hero skin slot."""
    if not pack.deployed:
        return None
    deployed_set = {s.casefold() for s in pack.deployed_adapter_ids}
    if deployed_set:
        if adapter_id.casefold() not in deployed_set:
            return ("待安装", TAG_WARN_BG, TAG_WARN_TEXT)
        if pack.settings_dirty:
            return ("需重装", TAG_WARN_BG, TAG_WARN_TEXT)
        return ("已安装", TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)
    if pack.settings_dirty:
        return ("需重装", TAG_WARN_BG, TAG_WARN_TEXT)
    return ("已安装", TAG_DEPLOYED_BG, TAG_DEPLOYED_TEXT)


class HeroRosterPanelMixin:
    """Mixin for BazaarSkinLiteApp managing the left hero cards and collapsible sub-slots."""

    def _expanded_sub_slot_map(self) -> dict[str, bool]:
        mapping = getattr(self, "_expanded_hero_sub_slots", None)
        if mapping is None:
            mapping = {}
            self._expanded_hero_sub_slots = mapping
        return mapping

    def _build_hero_cards(self) -> None:
        """Create the 8 fixed rounded hero cards with circular badge avatars and empty-slot watermarks."""
        self._hero_badge_refs: dict[str, ctk.CTkImage] = {}
        self._hero_watermark_refs: dict[tuple[str, bool], ctk.CTkImage] = {}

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

            hero_title_wrap = ctk.CTkFrame(top_row, fg_color="transparent")
            hero_title_wrap.grid(row=0, column=0, sticky="w")

            avatar_file = hero_avatar_path(opt.adapter_id)
            if avatar_file is not None:
                badge_img = render_hero_badge_avatar(avatar_file, size=24)
                self._hero_badge_refs[opt.adapter_id] = badge_img
                ctk.CTkLabel(
                    hero_title_wrap,
                    text="",
                    image=badge_img,
                    fg_color="transparent",
                ).pack(side="left", padx=(0, 6))

            name_lbl = ctk.CTkLabel(
                hero_title_wrap,
                text=short_hero_label(opt.display_name),
                font=(FONT_FAMILY, 11, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            name_lbl.pack(side="left")

            status_badge = ctk.CTkLabel(
                top_row,
                text="",
                font=(FONT_FAMILY, 9, "bold"),
                corner_radius=6,
                padx=6,
                pady=1,
            )

            add_skin_btn = ctk.CTkButton(
                top_row,
                text="+ 皮肤",
                width=46,
                height=20,
                corner_radius=6,
                fg_color="#1B283D",
                hover_color="#263B59",
                border_width=1,
                border_color="#324B70",
                text_color=TAG_HERO_TEXT,
                font=(FONT_FAMILY, 9, "bold"),
                command=lambda aid=opt.adapter_id: self._open_add_skin_slot_dialog(aid),
            )
            add_skin_btn.grid(row=0, column=2, padx=(6, 0), sticky="e")

            # Inner rounded rectangle representing the default skin slot:
            # height=64 gives 60px inner height so the full 1:1 hero avatar watermark
            # fits top-to-bottom without clipping any part of the character!
            slot_frame = ctk.CTkFrame(
                card,
                fg_color=SLOT_EMPTY_BG,
                border_width=2,
                border_color=SLOT_EMPTY_BORDER,
                corner_radius=9,
                height=64,
            )
            slot_frame.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 7))
            slot_frame.grid_propagate(False)
            slot_frame.grid_columnconfigure(1, weight=1)
            slot_frame.grid_rowconfigure(0, weight=1)

            wm_lbl: ctk.CTkLabel | None = None
            if avatar_file is not None:
                wm_idle = render_hero_slot_watermark(
                    avatar_file,
                    width=92,
                    height=64,
                    bg_hex=SLOT_EMPTY_BG,
                    border_hex=SLOT_EMPTY_BORDER,
                    outer_bg_hex=BG_DROP,
                    border_width=2,
                    corner_radius=9,
                    max_alpha=0.42,
                )
                wm_drop = render_hero_slot_watermark(
                    avatar_file,
                    width=92,
                    height=64,
                    bg_hex=SLOT_DROP_BG,
                    border_hex=SLOT_DROP_BORDER,
                    outer_bg_hex=BG_CARD_HOVER,
                    border_width=2,
                    corner_radius=9,
                    max_alpha=0.35,
                )
                self._hero_watermark_refs[(opt.adapter_id, False)] = wm_idle
                self._hero_watermark_refs[(opt.adapter_id, True)] = wm_drop
                wm_lbl = ctk.CTkLabel(
                    slot_frame,
                    text="",
                    image=wm_idle,
                    width=92,
                    height=64,
                    fg_color="transparent",
                    padx=0,
                    pady=0,
                )
                wm_lbl.place(relx=1.0, rely=0.5, x=0, anchor="e")

            sub_toggle_btn = ctk.CTkButton(
                card,
                text="",
                height=22,
                corner_radius=7,
                fg_color="#141E2E",
                hover_color="#1D2B42",
                border_width=1,
                border_color="#283A57",
                text_color=TAG_HERO_TEXT,
                font=(FONT_FAMILY, 9, "bold"),
                anchor="w",
                command=lambda aid=opt.adapter_id: self._toggle_hero_sub_slots(aid),
            )

            sub_slots_container = ctk.CTkFrame(card, fg_color="transparent")
            sub_slots_container.grid_columnconfigure(0, weight=1)

            empty_lbl = ctk.CTkLabel(
                slot_frame,
                text="空置 · 拖入皮肤",
                font=(FONT_FAMILY, 10),
                text_color=TEXT_MUTED,
                fg_color="transparent",
                anchor="w" if wm_lbl is not None else "center",
            )
            if wm_lbl is not None:
                empty_lbl.place(relx=0.0, rely=0.5, x=14, anchor="w")
            else:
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
                "base_adapter_id": opt.adapter_id,
                "is_sub_slot": False,
                "card": card,
                "top_row": top_row,
                "name_lbl": name_lbl,
                "status_badge": status_badge,
                "add_skin_btn": add_skin_btn,
                "sub_toggle_btn": sub_toggle_btn,
                "sub_slots_container": sub_slots_container,
                "slot_frame": slot_frame,
                "wm_lbl": wm_lbl,
                "empty_lbl": empty_lbl,
                "thumb_lbl": thumb_lbl,
                "skin_text_col": skin_text_col,
                "skin_name_lbl": skin_name_lbl,
                "skin_sub_lbl": skin_sub_lbl,
                "pack_id": None,
                "drop_active": False,
                "cur_card_border": BORDER_SUBTLE,
                "cur_slot_bg": SLOT_EMPTY_BG,
                "cur_slot_border": SLOT_EMPTY_BORDER,
            }
            self._hero_card_ui[opt.adapter_id] = ui_entry

            slot_widgets = [
                slot_frame,
                empty_lbl,
                thumb_lbl,
                skin_text_col,
                skin_name_lbl,
                skin_sub_lbl,
            ]
            if wm_lbl is not None:
                slot_widgets.append(wm_lbl)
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

    def _toggle_hero_sub_slots(self, base_adapter_id: str) -> None:
        expanded_map = self._expanded_sub_slot_map()
        expanded_map[base_adapter_id] = not bool(expanded_map.get(base_adapter_id, False))
        hero_slots = self.service.list_hero_skin_slots(base_adapter_id)
        self._sync_hero_sub_slots(base_adapter_id, hero_slots=hero_slots)
        if expanded_map[base_adapter_id]:
            for slot in hero_slots:
                if not slot.is_default:
                    pack = self._assigned_pack_for_adapter(slot.adapter_id)
                    self._update_hero_card(slot.adapter_id, pack, animate=False)

    def _render_all_hero_slots(self) -> None:
        total_bound_slots = 0
        heroes_with_skin = 0
        for opt in self.hero_options:
            hero_slots = self.service.list_hero_skin_slots(opt.adapter_id)
            self._sync_hero_sub_slots(opt.adapter_id, hero_slots=hero_slots)
            hero_has_any = False
            for slot in hero_slots:
                pack = self._assigned_pack_for_adapter(slot.adapter_id)
                if pack is not None:
                    total_bound_slots += 1
                    hero_has_any = True
                if slot.adapter_id in self._hero_card_ui:
                    self._update_hero_card(slot.adapter_id, pack, animate=False)
            if hero_has_any:
                heroes_with_skin += 1
        if total_bound_slots > heroes_with_skin:
            self.hero_summary_label.configure(
                text=f"{total_bound_slots} 槽 · {heroes_with_skin}/{len(self.hero_options)} 英雄"
            )
        else:
            self.hero_summary_label.configure(
                text=f"{heroes_with_skin} / {len(self.hero_options)}"
            )

    def _destroy_hero_sub_slot_widgets(self, base_adapter_id: str) -> None:
        existing_sub_ids = [
            aid
            for aid, ui in self._hero_card_ui.items()
            if ui.get("is_sub_slot") and ui.get("base_adapter_id") == base_adapter_id
        ]
        for aid in existing_sub_ids:
            old_ui = self._hero_card_ui.pop(aid, None)
            self._active_slot_refs.pop(aid, None)
            self._hero_watermark_refs.pop((aid, False), None)
            self._hero_watermark_refs.pop((aid, True), None)
            self._hero_badge_refs.pop(aid, None)
            if old_ui is not None:
                try:
                    old_ui["card"].destroy()
                except Exception:
                    pass

    def _ensure_sub_slot_thumbs_async(self, base_adapter_id: str) -> None:
        """Lazily extract native skin thumbnails in background if cache was cleared."""
        hero_opt = self._hero_by_adapter.get(base_adapter_id)
        if hero_opt is None:
            return
        in_flight = getattr(self, "_sub_thumb_extracting", None)
        if in_flight is None:
            in_flight = set()
            self._sub_thumb_extracting = in_flight
        if base_adapter_id in in_flight:
            return
        in_flight.add(base_adapter_id)

        import threading

        def _worker() -> None:
            try:
                self.service.list_native_skins(hero_opt.hero, extract_thumbs=True)
            except Exception:
                pass
            finally:
                in_flight.discard(base_adapter_id)
                try:
                    if self.winfo_exists():
                        self.after(
                            0,
                            lambda aid=base_adapter_id: self._refresh_sub_slot_thumbs_ui(aid),
                        )
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_sub_slot_thumbs_ui(self, base_adapter_id: str) -> None:
        if not self.winfo_exists():
            return
        if not self._expanded_sub_slot_map().get(base_adapter_id, False):
            return
        hero_slots = self.service.list_hero_skin_slots(base_adapter_id)
        self._sync_hero_sub_slots(base_adapter_id, hero_slots=hero_slots)
        for slot in hero_slots:
            if not slot.is_default and slot.adapter_id in self._hero_card_ui:
                pack = self._assigned_pack_for_adapter(slot.adapter_id)
                self._update_hero_card(slot.adapter_id, pack, animate=False)

    def _sync_hero_sub_slots(
        self,
        base_adapter_id: str,
        *,
        hero_slots: list | None = None,
    ) -> None:
        base_ui = self._hero_card_ui.get(base_adapter_id)
        if base_ui is None:
            return
        container = base_ui.get("sub_slots_container")
        toggle_btn = base_ui.get("sub_toggle_btn")
        if container is None or not container.winfo_exists():
            return

        all_slots = (
            hero_slots
            if hero_slots is not None
            else self.service.list_hero_skin_slots(base_adapter_id)
        )
        sub_slots = [s for s in all_slots if not s.is_default]
        if not sub_slots:
            self._destroy_hero_sub_slot_widgets(base_adapter_id)
            if toggle_btn is not None and toggle_btn.winfo_manager():
                toggle_btn.grid_forget()
            if container.winfo_manager():
                container.grid_forget()
            return

        expanded_map = self._expanded_sub_slot_map()
        expanded = bool(expanded_map.get(base_adapter_id, False))
        bound_sub_count = sum(
            1 for s in sub_slots if self._assigned_pack_for_adapter(s.adapter_id) is not None
        )
        if toggle_btn is not None and toggle_btn.winfo_exists():
            if expanded:
                toggle_text = f"▾ 收起原版皮肤槽（已绑 {bound_sub_count}/{len(sub_slots)}）"
            else:
                toggle_text = f"▸ 展开原版皮肤槽（已绑 {bound_sub_count}/{len(sub_slots)}）"
            toggle_btn.configure(text=toggle_text)
            if not toggle_btn.winfo_manager():
                toggle_btn.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 6))

        if not expanded:
            self._destroy_hero_sub_slot_widgets(base_adapter_id)
            if container.winfo_manager():
                container.grid_forget()
            return

        desired_sig = [
            (s.adapter_id, str(s.thumbnail_path) if s.thumbnail_path is not None else "")
            for s in sub_slots
        ]
        existing_sub_sig = [
            (aid, str(ui.get("thumb_sig") or ""))
            for aid, ui in self._hero_card_ui.items()
            if ui.get("is_sub_slot") and ui.get("base_adapter_id") == base_adapter_id
        ]

        # Only rebuild sub-slot widgets if the set/order or cached thumbnail paths changed
        if existing_sub_sig != desired_sig:
            self._destroy_hero_sub_slot_widgets(base_adapter_id)
            missing_thumb = False

            for idx, slot in enumerate(sub_slots):
                thumb_file = (
                    slot.thumbnail_path
                    if (slot.thumbnail_path is not None and slot.thumbnail_path.is_file())
                    else None
                )
                if thumb_file is None:
                    missing_thumb = True

                sub_card = ctk.CTkFrame(
                    container,
                    fg_color=BG_DROP,
                    border_width=1,
                    border_color=BORDER_SUBTLE,
                    corner_radius=9,
                )
                sub_card.grid(row=idx, column=0, sticky="ew", padx=8, pady=(0, 6))
                sub_card.grid_columnconfigure(0, weight=1)

                hdr = ctk.CTkFrame(sub_card, fg_color="transparent")
                hdr.grid(row=0, column=0, sticky="ew", padx=7, pady=(4, 3))
                hdr.grid_columnconfigure(0, weight=1)

                title_group = ctk.CTkFrame(hdr, fg_color="transparent")
                title_group.grid(row=0, column=0, sticky="w")
                if thumb_file is not None:
                    try:
                        sub_badge = render_hero_badge_avatar(thumb_file, size=18)
                        self._hero_badge_refs[slot.adapter_id] = sub_badge
                        ctk.CTkLabel(
                            title_group,
                            text="",
                            image=sub_badge,
                            fg_color="transparent",
                        ).pack(side="left", padx=(0, 5))
                    except Exception:
                        pass
                ctk.CTkLabel(
                    title_group,
                    text=(
                        truncate_display_text(slot.skin_label, 13)
                        if thumb_file is not None
                        else f"↳ {truncate_display_text(slot.skin_label, 14)}"
                    ),
                    font=(FONT_FAMILY, 9, "bold"),
                    text_color=TAG_HERO_TEXT,
                    anchor="w",
                ).pack(side="left")

                status_badge = ctk.CTkLabel(
                    hdr,
                    text="",
                    font=(FONT_FAMILY, 8, "bold"),
                    corner_radius=5,
                    padx=5,
                    pady=0,
                )

                rm_btn = ctk.CTkButton(
                    hdr,
                    text="×",
                    width=18,
                    height=18,
                    corner_radius=5,
                    fg_color="transparent",
                    hover_color=DANGER_HOVER,
                    text_color=TEXT_MUTED,
                    font=(FONT_FAMILY, 11, "bold"),
                    command=lambda aid=slot.adapter_id: self._remove_custom_skin_slot(aid),
                )
                rm_btn.grid(row=0, column=2, padx=(4, 0), sticky="e")

                slot_frame = ctk.CTkFrame(
                    sub_card,
                    fg_color=SLOT_EMPTY_BG,
                    border_width=2,
                    border_color=SLOT_EMPTY_BORDER,
                    corner_radius=8,
                    height=56,
                )
                slot_frame.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 6))
                slot_frame.grid_propagate(False)
                slot_frame.grid_columnconfigure(1, weight=1)
                slot_frame.grid_rowconfigure(0, weight=1)

                wm_lbl: ctk.CTkLabel | None = None
                if thumb_file is not None:
                    try:
                        wm_idle = render_hero_slot_watermark(
                            thumb_file,
                            width=80,
                            height=56,
                            bg_hex=SLOT_EMPTY_BG,
                            border_hex=SLOT_EMPTY_BORDER,
                            outer_bg_hex=BG_DROP,
                            border_width=2,
                            corner_radius=8,
                            max_alpha=0.54,
                        )
                        wm_drop = render_hero_slot_watermark(
                            thumb_file,
                            width=80,
                            height=56,
                            bg_hex=SLOT_DROP_BG,
                            border_hex=SLOT_DROP_BORDER,
                            outer_bg_hex=BG_CARD_HOVER,
                            border_width=2,
                            corner_radius=8,
                            max_alpha=0.42,
                        )
                        self._hero_watermark_refs[(slot.adapter_id, False)] = wm_idle
                        self._hero_watermark_refs[(slot.adapter_id, True)] = wm_drop
                        wm_lbl = ctk.CTkLabel(
                            slot_frame,
                            text="",
                            image=wm_idle,
                            width=80,
                            height=56,
                            fg_color="transparent",
                            padx=0,
                            pady=0,
                        )
                        wm_lbl.place(relx=1.0, rely=0.5, x=0, anchor="e")
                    except Exception:
                        wm_lbl = None

                empty_lbl = ctk.CTkLabel(
                    slot_frame,
                    text="空置 · 拖入皮肤",
                    font=(FONT_FAMILY, 9),
                    text_color=TEXT_MUTED,
                    fg_color="transparent",
                    anchor="w" if wm_lbl is not None else "center",
                )
                if wm_lbl is not None:
                    empty_lbl.place(relx=0.0, rely=0.5, x=12, anchor="w")
                else:
                    empty_lbl.place(relx=0.5, rely=0.5, anchor="center")

                thumb_lbl = ctk.CTkLabel(slot_frame, text="", fg_color="transparent")
                skin_text_col = ctk.CTkFrame(slot_frame, fg_color="transparent")
                skin_name_lbl = ctk.CTkLabel(
                    skin_text_col,
                    text="",
                    font=(FONT_FAMILY, 10, "bold"),
                    text_color=TEXT_PRIMARY,
                    anchor="w",
                )
                skin_name_lbl.pack(fill="x", anchor="w")
                skin_sub_lbl = ctk.CTkLabel(
                    skin_text_col,
                    text="",
                    font=(FONT_FAMILY, 8),
                    text_color=TEXT_SECONDARY,
                    anchor="w",
                )
                skin_sub_lbl.pack(fill="x", anchor="w")

                self._hero_card_ui[slot.adapter_id] = {
                    "adapter_id": slot.adapter_id,
                    "base_adapter_id": base_adapter_id,
                    "is_sub_slot": True,
                    "thumb_sig": str(thumb_file) if thumb_file is not None else "",
                    "skin_label": slot.skin_label,
                    "card": sub_card,
                    "top_row": hdr,
                    "status_badge": status_badge,
                    "slot_frame": slot_frame,
                    "wm_lbl": wm_lbl,
                    "empty_lbl": empty_lbl,
                    "thumb_lbl": thumb_lbl,
                    "skin_text_col": skin_text_col,
                    "skin_name_lbl": skin_name_lbl,
                    "skin_sub_lbl": skin_sub_lbl,
                    "pack_id": None,
                    "drop_active": False,
                    "cur_card_border": BORDER_SUBTLE,
                    "cur_slot_bg": SLOT_EMPTY_BG,
                    "cur_slot_border": SLOT_EMPTY_BORDER,
                }

                sub_slot_widgets = [
                    slot_frame,
                    empty_lbl,
                    thumb_lbl,
                    skin_text_col,
                    skin_name_lbl,
                    skin_sub_lbl,
                ]
                if wm_lbl is not None:
                    sub_slot_widgets.append(wm_lbl)
                for w in sub_slot_widgets:
                    w.bind(
                        "<ButtonPress-1>",
                        lambda e, aid=slot.adapter_id: self._on_hero_slot_press(e, aid),
                    )
                    w.bind("<B1-Motion>", self._on_drag_motion)
                    w.bind("<ButtonRelease-1>", self._on_drag_release)
                    w.bind(
                        "<ButtonPress-3>",
                        lambda e, aid=slot.adapter_id: self._on_hero_slot_right_click(e, aid),
                    )

            if missing_thumb:
                self._ensure_sub_slot_thumbs_async(base_adapter_id)

        if not container.winfo_manager():
            container.grid(row=3, column=0, sticky="ew", pady=(0, 3))

    def _open_add_skin_slot_dialog(
        self,
        base_adapter_id: str,
        *,
        bind_pack_id: str | None = None,
    ) -> None:
        if self.busy:
            return
        hero_opt = self._hero_by_adapter.get(base_adapter_id)
        if hero_opt is None:
            return
        existing = {
            s.adapter_id for s in self.service.list_hero_skin_slots(base_adapter_id)
        }
        multi_add = bind_pack_id is None

        def _on_add_batch(entries: list) -> bool:
            if not entries:
                return False
            try:
                added_ids = self.service.add_custom_skin_slots(
                    [e.adapter_id for e in entries]
                )
                self._expanded_sub_slot_map()[base_adapter_id] = True
                self._render_all_hero_slots()
                if len(added_ids) == 1:
                    self._pulse_hero_slot(added_ids[0])
                self._update_buttons()
                if len(entries) == 1:
                    msg = f"已为 {short_hero_label(hero_opt.display_name)} 添加原版皮肤槽「{entries[0].label}」，请从右侧拖入皮肤"
                else:
                    msg = f"已为 {short_hero_label(hero_opt.display_name)} 批量添加 {len(entries)} 个原版皮肤槽，请从右侧拖入皮肤"
                self.status_label.configure(text=msg, text_color=TAG_HERO_TEXT)
                return True
            except Exception as err:
                messagebox.showerror("添加失败", translate_runtime_warning(str(err)), parent=dlg)
                return False

        dlg = NativeSkinPickerDialog(
            self,
            self.service,
            hero=hero_opt.hero,
            hero_display=hero_opt.display_name,
            existing_adapter_ids=existing,
            action_verb="绑定到此皮肤" if bind_pack_id else "一键添加",
            include_default=False,
            multi_add=multi_add,
            on_add_batch=_on_add_batch if multi_add else None,
        )
        self.wait_window(dlg)
        if multi_add:
            return
        picked = dlg.selected_entry
        if picked is None:
            return
        try:
            self.service.add_custom_skin_slot(picked.adapter_id)
            self._expanded_sub_slot_map()[base_adapter_id] = True
            self._assign_pack_to_hero(
                bind_pack_id,
                picked.adapter_id,
                from_library=True,
                skip_replace_prompt=True,
            )
        except Exception as err:
            messagebox.showerror("添加失败", translate_runtime_warning(str(err)), parent=self)

    def _remove_custom_skin_slot(self, adapter_id: str) -> None:
        if self.busy or is_default_adapter_id(adapter_id):
            return
        prev_pack = self._assigned_pack_for_adapter(adapter_id)
        self.service.remove_custom_skin_slot(adapter_id)
        self._reload_pack_assignments_in_place()
        self._render_all_hero_slots()
        self._sync_skin_grid(
            highlight_pack_ids={prev_pack.pack_id} if prev_pack is not None else None
        )
        self._update_buttons()
        self.status_label.configure(
            text=f"已移除皮肤槽：{self.service.slot_display_name(adapter_id)}",
            text_color=TEXT_SECONDARY,
        )

    def _reload_pack_assignments_in_place(self) -> None:
        """Refresh assigned_adapter_ids on in-memory PackInfo list from service settings."""
        fresh = {p.pack_id: p for p in self.service.list_packs()}
        self.packs = [fresh.get(p.pack_id, p) for p in self.packs if p.pack_id in fresh]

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
            target_slot_bg = SLOT_DROP_BG if is_drop else SLOT_EMPTY_BG
            target_slot_border = SLOT_DROP_BORDER if is_drop else SLOT_EMPTY_BORDER

            ui["card"].configure(fg_color=BG_CARD_HOVER if is_drop else BG_DROP)
            ui["slot_frame"].configure(cursor="arrow")
            self._transition_hero_colors(
                ui, target_card_border, target_slot_bg, target_slot_border, animate=animate
            )

            ui["thumb_lbl"].grid_forget()
            ui["skin_text_col"].grid_forget()
            wm_lbl = ui.get("wm_lbl")
            if wm_lbl is not None:
                wm_img = self._hero_watermark_refs.get((adapter_id, is_drop))
                if wm_img is not None:
                    wm_lbl.configure(image=wm_img)
                wm_lbl.place(relx=1.0, rely=0.5, x=0, anchor="e")
                ui["empty_lbl"].configure(
                    text="松开绑定此角色" if is_drop else "空置 · 拖入皮肤",
                    text_color=TAG_HERO_TEXT if is_drop else TEXT_MUTED,
                )
                ui["empty_lbl"].place(relx=0.0, rely=0.5, x=14, anchor="w")
            else:
                ui["empty_lbl"].configure(
                    text="松开绑定此角色" if is_drop else "空置 · 拖入皮肤",
                    text_color=TAG_HERO_TEXT if is_drop else TEXT_MUTED,
                )
                ui["empty_lbl"].place(relx=0.5, rely=0.5, anchor="center")
            ui["status_badge"].grid_forget()
            return

        # Occupied hero slot
        wm_lbl = ui.get("wm_lbl")
        if wm_lbl is not None:
            wm_lbl.place_forget()
        thumb = self._get_cached_slot_thumb(pack)
        self._active_slot_refs[adapter_id] = thumb

        target_card_border = BORDER_ACCENT if is_drop else CARD_FILLED_BORDER
        target_slot_bg = SLOT_DROP_BG if is_drop else SLOT_FILLED_BG
        target_slot_border = SLOT_DROP_BORDER if is_drop else SLOT_FILLED_BORDER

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

        badge = slot_status_badge(adapter_id, pack)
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
