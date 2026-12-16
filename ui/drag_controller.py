#!/usr/bin/env python3
"""60fps drag-and-drop state machine with cached drop-target bounding rectangles."""

from __future__ import annotations

import math
import time
import tkinter as tk

from PIL import ImageTk

from ui.animations import FRAME_MS, ease_out_cubic
from ui.card_render import (
    DRAG_GHOST_H,
    DRAG_GHOST_W,
    render_drag_ghost_pil,
    skin_card_title,
)
from ui.theme import (
    ACCENT_BLUE,
    BG_ROOT,
    BORDER_ACCENT,
    BORDER_SUBTLE,
    TAG_HERO_BG,
    TAG_HERO_TEXT,
    TEXT_SECONDARY,
)

DRAG_THRESHOLD_PX = 6
GHOST_TRANSPARENT_KEY = "#010203"


class DragControllerMixin:
    """Mixin for BazaarSkinLiteApp handling skin-tile and hero-slot drag-and-drop."""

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
            "rect_cache": None,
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
            "rect_cache": None,
        }

    def _widget_rect(self, widget) -> tuple[int, int, int, int] | None:
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return None
            rx = widget.winfo_rootx()
            ry = widget.winfo_rooty()
            rw = widget.winfo_width()
            rh = widget.winfo_height()
            return (rx, ry, rx + rw, ry + rh)
        except Exception:
            return None

    def _refresh_drop_rect_cache(self) -> None:
        drag = self._drag
        if drag is None:
            return
        viewport = getattr(self.hero_scroll, "_parent_canvas", self.hero_scroll)
        vp_rect = self._widget_rect(viewport)
        pool_rect = self._widget_rect(self.skin_panel)
        sub_rects: list[tuple[str, tuple[int, int, int, int]]] = []
        hero_rects: list[tuple[str, tuple[int, int, int, int]]] = []
        for adapter_id, ui in self._hero_card_ui.items():
            rect = self._widget_rect(ui["card"])
            if rect is None:
                continue
            if ui.get("is_sub_slot"):
                sub_rects.append((adapter_id, rect))
            else:
                hero_rects.append((adapter_id, rect))
        drag["rect_cache"] = (vp_rect, pool_rect, sub_rects, hero_rects)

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
        self._refresh_drop_rect_cache()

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
            ghost.configure(bg=GHOST_TRANSPARENT_KEY)
            ghost.wm_attributes("-transparentcolor", GHOST_TRANSPARENT_KEY)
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
            if math.hypot(x_root - drag["start_x"], y_root - drag["start_y"]) < DRAG_THRESHOLD_PX:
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
            drag["cur_x"] += (drag["target_x"] - drag["cur_x"]) * 0.48
            drag["cur_y"] += (drag["target_y"] - drag["cur_y"]) * 0.48
            gx = int(round(drag["cur_x"])) + 14
            gy = int(round(drag["cur_y"])) + 14
            try:
                ghost.geometry(f"+{gx}+{gy}")
            except Exception:
                pass
            if drag["alpha"] < 0.92:
                drag["alpha"] = min(0.92, drag["alpha"] + 0.14)
                try:
                    ghost.attributes("-alpha", drag["alpha"])
                except Exception:
                    pass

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
                        scrolled = False
                        if py < cy + edge:
                            canvas.yview_moveto(max(0.0, top - 0.028))
                            scrolled = True
                        elif py > cy + ch - edge:
                            canvas.yview_moveto(min(1.0 - (bottom - top), top + 0.028))
                            scrolled = True
                        if scrolled:
                            drag["last_autoscroll"] = now
                            self._refresh_drop_rect_cache()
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
        rect = self._widget_rect(widget)
        if rect is None:
            return False
        return rect[0] <= x_root <= rect[2] and rect[1] <= y_root <= rect[3]

    def _hit_test_drop_target(
        self,
        x_root: int,
        y_root: int,
        source_adapter_id: str | None,
    ) -> tuple[str, str | None] | None:
        drag = self._drag
        cache = drag.get("rect_cache") if isinstance(drag, dict) else None
        if cache is None:
            self._refresh_drop_rect_cache()
            cache = drag.get("rect_cache") if isinstance(drag, dict) else None

        if cache is not None:
            vp_rect, pool_rect, sub_rects, hero_rects = cache
            if vp_rect is not None and (
                vp_rect[0] <= x_root <= vp_rect[2] and vp_rect[1] <= y_root <= vp_rect[3]
            ):
                for adapter_id, r in sub_rects:
                    if r[0] <= x_root <= r[2] and r[1] <= y_root <= r[3]:
                        return ("hero", adapter_id) if adapter_id != source_adapter_id else None
                for adapter_id, r in hero_rects:
                    if r[0] <= x_root <= r[2] and r[1] <= y_root <= r[3]:
                        return ("hero", adapter_id) if adapter_id != source_adapter_id else None
            if (
                source_adapter_id is not None
                and pool_rect is not None
                and pool_rect[0] <= x_root <= pool_rect[2]
                and pool_rect[1] <= y_root <= pool_rect[3]
            ):
                return ("pool", None)
            return None

        viewport = getattr(self.hero_scroll, "_parent_canvas", self.hero_scroll)
        if self._point_in_widget(viewport, x_root, y_root):
            for adapter_id, ui in self._hero_card_ui.items():
                if not ui.get("is_sub_slot"):
                    continue
                if self._point_in_widget(ui["card"], x_root, y_root):
                    return ("hero", adapter_id) if adapter_id != source_adapter_id else None
            for adapter_id, ui in self._hero_card_ui.items():
                if ui.get("is_sub_slot"):
                    continue
                if self._point_in_widget(ui["card"], x_root, y_root):
                    return ("hero", adapter_id) if adapter_id != source_adapter_id else None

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
        if was_active:
            self._refresh_drop_rect_cache()
        target = (
            self._hit_test_drop_target(int(event.x_root), int(event.y_root), source_adapter_id)
            if was_active
            else None
        )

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
                self._assign_pack_to_hero(
                    pack_id,
                    target_adapter_id,
                    from_library=(source_adapter_id is None),
                    source_adapter_id=source_adapter_id,
                )
                return
            if kind == "pool" and source_adapter_id is not None:
                self._unassign_slot(source_adapter_id)
                return

        self.status_label.configure(text="就绪", text_color=TEXT_SECONDARY)
