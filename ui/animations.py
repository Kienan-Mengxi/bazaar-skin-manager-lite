#!/usr/bin/env python3
"""Lightweight 60fps UI animation utilities: color transitions, hover frame steps, and smooth inertia scroll."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
import time
import tkinter as tk
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from ui.card_render import hex_to_rgba, lerp_hex
from ui.theme import (
    ACCENT_BLUE,
    BG_CARD,
    BORDER_ACCENT,
    FONT_FAMILY,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

FRAME_MS = 16  # ~60fps


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


def ease_out_quad(t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - t) * (1.0 - t)


class ColorTransitionManager:
    """Smoothly animates CTk widget hex color properties at ~60fps without timer leaks."""

    def __init__(self, root: tk.Misc) -> None:
        self._root = root
        self._active: dict[tuple[int, str], dict] = {}
        self._tick_job: str | None = None

    def animate(
        self,
        widget,
        attr: str,
        start_hex: str,
        end_hex: str,
        *,
        duration_ms: int = 140,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        key = (id(widget), attr)
        if start_hex.lower() == end_hex.lower() or duration_ms <= 0:
            self._active.pop(key, None)
            self._apply(widget, attr, end_hex)
            if on_done is not None:
                on_done()
            return
        now = time.perf_counter()
        self._active[key] = {
            "widget": widget,
            "attr": attr,
            "start": start_hex,
            "end": end_hex,
            "t0": now,
            "dur": duration_ms / 1000.0,
            "on_done": on_done,
        }
        self._ensure_ticking()

    def pulse(
        self,
        widget,
        attr: str,
        peak_hex: str,
        rest_hex: str,
        *,
        duration_ms: int = 320,
    ) -> None:
        """Flash a widget attribute at peak_hex then ease smoothly to rest_hex."""
        self._apply(widget, attr, peak_hex)
        self.animate(widget, attr, peak_hex, rest_hex, duration_ms=duration_ms)

    def cancel_widget(self, widget) -> None:
        wid = id(widget)
        for key in [k for k in self._active if k[0] == wid]:
            self._active.pop(key, None)

    def stop_all(self) -> None:
        self._active.clear()
        if self._tick_job is not None:
            try:
                self._root.after_cancel(self._tick_job)
            except Exception:
                pass
            self._tick_job = None

    def _apply(self, widget, attr: str, value: str) -> None:
        try:
            if widget.winfo_exists():
                widget.configure(**{attr: value})
        except Exception:
            pass

    def _ensure_ticking(self) -> None:
        if self._tick_job is None:
            self._tick_job = self._root.after(FRAME_MS, self._tick)

    def _tick(self) -> None:
        self._tick_job = None
        try:
            if not self._root.winfo_exists():
                self._active.clear()
                return
        except Exception:
            self._active.clear()
            return

        now = time.perf_counter()
        finished: list[tuple[tuple[int, str], Callable[[], None] | None]] = []

        for key, item in list(self._active.items()):
            widget = item["widget"]
            try:
                if not widget.winfo_exists():
                    self._active.pop(key, None)
                    continue
            except Exception:
                self._active.pop(key, None)
                continue

            raw_t = (now - item["t0"]) / max(item["dur"], 0.001)
            if raw_t >= 1.0:
                self._apply(widget, item["attr"], item["end"])
                finished.append((key, item.get("on_done")))
            else:
                eased = ease_out_cubic(raw_t)
                col = lerp_hex(item["start"], item["end"], eased)
                self._apply(widget, item["attr"], col)

        for key, cb in finished:
            self._active.pop(key, None)
            if cb is not None:
                try:
                    cb()
                except Exception:
                    pass

        if self._active:
            self._tick_job = self._root.after(FRAME_MS, self._tick)


class HoverFrameAnimator:
    """Drives 60fps stepped frame animations for pre-rendered hover-lift PhotoImage frames."""

    def __init__(self, root: tk.Misc) -> None:
        self._root = root
        self._states: dict[int, dict] = {}
        self._tick_job: str | None = None

    def set_target(
        self,
        label: tk.Label,
        frames: list,
        target_index: int,
    ) -> None:
        if not frames:
            return
        lid = id(label)
        clamped = max(0, min(len(frames) - 1, target_index))
        st = self._states.get(lid)
        cur_idx = st["idx"] if st is not None else 0
        cur_idx = max(0, min(len(frames) - 1, cur_idx))
        if cur_idx == clamped:
            self._states.pop(lid, None)
            try:
                if label.winfo_exists():
                    label.configure(image=frames[clamped])
                    label._current_photo = frames[clamped]  # type: ignore[attr-defined]
            except Exception:
                pass
            return
        self._states[lid] = {
            "label": label,
            "frames": frames,
            "idx": cur_idx,
            "target": clamped,
        }
        self._ensure_ticking()

    def pulse(self, label: tk.Label, frames: list) -> None:
        """Start at peak highlight frame and smoothly settle down to rest frame 0."""
        if not frames:
            return
        peak = len(frames) - 1
        try:
            if label.winfo_exists():
                label.configure(image=frames[peak])
                label._current_photo = frames[peak]  # type: ignore[attr-defined]
        except Exception:
            return
        self._states[id(label)] = {
            "label": label,
            "frames": frames,
            "idx": peak,
            "target": 0,
        }
        self._ensure_ticking()

    def forget(self, label: tk.Label) -> None:
        self._states.pop(id(label), None)

    def stop_all(self) -> None:
        self._states.clear()
        if self._tick_job is not None:
            try:
                self._root.after_cancel(self._tick_job)
            except Exception:
                pass
            self._tick_job = None

    def _ensure_ticking(self) -> None:
        if self._tick_job is None:
            self._tick_job = self._root.after(FRAME_MS, self._tick)

    def _tick(self) -> None:
        self._tick_job = None
        try:
            if not self._root.winfo_exists():
                self._states.clear()
                return
        except Exception:
            self._states.clear()
            return

        for lid, st in list(self._states.items()):
            lbl = st["label"]
            frames = st["frames"]
            try:
                if not lbl.winfo_exists():
                    self._states.pop(lid, None)
                    continue
            except Exception:
                self._states.pop(lid, None)
                continue

            idx = st["idx"]
            target = st["target"]
            if idx < target:
                idx += 1
            elif idx > target:
                idx -= 1
            st["idx"] = idx
            try:
                lbl.configure(image=frames[idx])
                lbl._current_photo = frames[idx]  # type: ignore[attr-defined]
            except Exception:
                self._states.pop(lid, None)
                continue
            if idx == target:
                self._states.pop(lid, None)

        if self._states:
            self._tick_job = self._root.after(FRAME_MS, self._tick)


_GA_ROOT = 2
_CTK_SCROLL_GUARD_INSTALLED = False


def _top_level_hwnd_at_point(x_root: int, y_root: int) -> int:
    """Return the Win32 top-level window HWND directly visible under screen point (x_root, y_root)."""
    if os.name != "nt":
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
        user32.GetAncestor.restype = ctypes.c_void_p

        hit = user32.WindowFromPoint(wintypes.POINT(int(x_root), int(y_root)))
        if not hit:
            return 0
        root_hwnd = user32.GetAncestor(ctypes.c_void_p(hit), _GA_ROOT)
        return int(root_hwnd or hit or 0)
    except Exception:
        return 0


def _widget_top_level_hwnd(widget: tk.Misc) -> int:
    """Return the Win32 outer top-level HWND owning ``widget``."""
    if os.name != "nt":
        return 0
    try:
        toplevel = widget.winfo_toplevel()
        frame_hex = toplevel.wm_frame()
        if frame_hex:
            hwnd = int(frame_hex, 16)
            if hwnd > 0:
                return hwnd
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
        user32.GetAncestor.restype = ctypes.c_void_p
        wid = int(toplevel.winfo_id())
        root_hwnd = user32.GetAncestor(ctypes.c_void_p(wid), _GA_ROOT)
        return int(root_hwnd or wid or 0)
    except Exception:
        return 0


def window_under_screen_point_belongs_to(
    widget: tk.Misc,
    x_root: int,
    y_root: int,
) -> bool:
    """Return True only when ``widget``'s own top-level window is physically on top under (x_root, y_root).

    Prevents mouse-wheel scroll-through when another application window (or an overlapping
    dialog) covers our scrollable frame on Windows.
    """
    if os.name != "nt":
        return True
    widget_top = _widget_top_level_hwnd(widget)
    if widget_top <= 0:
        return False
    point_top = _top_level_hwnd_at_point(x_root, y_root)
    if point_top <= 0:
        return False
    return point_top == widget_top


def _hwnd_belongs_to_current_process(hwnd: int) -> bool:
    if os.name != "nt" or hwnd <= 0:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return int(pid.value) == os.getpid()
    except Exception:
        return False


def install_foreground_scroll_guard() -> None:
    """Guard CTkScrollableFrame._mouse_wheel_all globally against occluded/background scroll-through."""
    global _CTK_SCROLL_GUARD_INSTALLED
    if _CTK_SCROLL_GUARD_INSTALLED:
        return
    orig_handler = getattr(ctk.CTkScrollableFrame, "_mouse_wheel_all", None)
    if orig_handler is None:
        return

    def _guarded_mouse_wheel_all(self, event):
        if getattr(self, "_smooth_scroll_managed", False):
            return None
        try:
            x_root = int(getattr(event, "x_root", -1))
            y_root = int(getattr(event, "y_root", -1))
            if not window_under_screen_point_belongs_to(self, x_root, y_root):
                point_top = _top_level_hwnd_at_point(x_root, y_root)
                if not _hwnd_belongs_to_current_process(point_top):
                    return "break"
                return None
        except Exception:
            return None
        return orig_handler(self, event)

    ctk.CTkScrollableFrame._mouse_wheel_all = _guarded_mouse_wheel_all  # type: ignore[method-assign]
    _CTK_SCROLL_GUARD_INSTALLED = True


class SmoothScrollController:
    """60fps damped inertia mouse-wheel scrolling for CTkScrollableFrame viewports."""

    def __init__(self, root: tk.Misc) -> None:
        install_foreground_scroll_guard()
        self._root = root
        self._canvases: list[tk.Canvas] = []
        self._velocity: dict[int, float] = {}
        self._target_canvas: dict[int, tk.Canvas] = {}
        self._tick_job: str | None = None
        self._bound = False

    def register(self, scrollable_frame) -> None:
        canvas = getattr(scrollable_frame, "_parent_canvas", None)
        if canvas is None:
            return
        try:
            setattr(scrollable_frame, "_smooth_scroll_managed", True)
        except Exception:
            pass
        if canvas not in self._canvases:
            self._canvases.append(canvas)
        if not self._bound:
            self._root.bind_all("<MouseWheel>", self._on_mouse_wheel, add="+")
            self._bound = True

    def stop_all(self) -> None:
        self._canvases.clear()
        self._velocity.clear()
        self._target_canvas.clear()
        if self._tick_job is not None:
            try:
                self._root.after_cancel(self._tick_job)
            except Exception:
                pass
            self._tick_job = None

    def _canvas_under_pointer(self, x_root: int, y_root: int) -> tk.Canvas | None:
        for canvas in self._canvases:
            try:
                if not canvas.winfo_exists() or not canvas.winfo_ismapped():
                    continue
                rx = canvas.winfo_rootx()
                ry = canvas.winfo_rooty()
                rw = canvas.winfo_width()
                rh = canvas.winfo_height()
                if rx <= x_root <= rx + rw and ry <= y_root <= ry + rh:
                    if not window_under_screen_point_belongs_to(canvas, x_root, y_root):
                        continue
                    return canvas
            except Exception:
                continue
        return None

    def _on_mouse_wheel(self, event):
        x_root = int(event.x_root)
        y_root = int(event.y_root)
        canvas = self._canvas_under_pointer(x_root, y_root)
        if canvas is None:
            # If the cursor is physically over another application's window, block any
            # underlying Tk scroll handler in our process from scrolling through.
            if os.name == "nt":
                point_top = _top_level_hwnd_at_point(x_root, y_root)
                if not _hwnd_belongs_to_current_process(point_top):
                    return "break"
            return None
        try:
            top, bottom = canvas.yview()
            if bottom - top >= 0.999:
                return "break"
        except Exception:
            return None

        # Standard Windows wheel delta is +/-120 per notch
        notches = -(event.delta / 120.0) if event.delta else 0.0
        if abs(notches) < 0.01:
            return "break"

        cid = id(canvas)
        # Convert pixel impulse to fractional scroll velocity
        bbox = canvas.bbox("all")
        total_h = max(1.0, float((bbox[3] - bbox[1]) if bbox else 800.0))
        impulse = (notches * 36.0) / total_h
        prev_v = self._velocity.get(cid, 0.0)
        # Reset immediately when reversing scroll direction for snappy feel
        if prev_v * impulse < 0:
            prev_v = 0.0
        self._velocity[cid] = max(-0.22, min(0.22, prev_v + impulse))
        self._target_canvas[cid] = canvas
        if self._tick_job is None:
            self._tick_job = self._root.after(FRAME_MS, self._tick)
        return "break"

    def _tick(self) -> None:
        self._tick_job = None
        try:
            if not self._root.winfo_exists():
                self._velocity.clear()
                return
        except Exception:
            self._velocity.clear()
            return

        for cid, vel in list(self._velocity.items()):
            canvas = self._target_canvas.get(cid)
            if canvas is None:
                self._velocity.pop(cid, None)
                continue
            try:
                if not canvas.winfo_exists():
                    self._velocity.pop(cid, None)
                    self._target_canvas.pop(cid, None)
                    continue
                top, bottom = canvas.yview()
                span = bottom - top
                if span >= 0.999:
                    self._velocity.pop(cid, None)
                    continue
                max_top = max(0.0, 1.0 - span)
                new_top = max(0.0, min(max_top, top + vel))
                canvas.yview_moveto(new_top)
                # Hit boundary -> damp immediately
                if new_top <= 0.0001 or new_top >= max_top - 0.0001:
                    self._velocity.pop(cid, None)
                    continue
                next_vel = vel * 0.78
                if abs(next_vel) < 0.00045:
                    self._velocity.pop(cid, None)
                else:
                    self._velocity[cid] = next_vel
            except Exception:
                self._velocity.pop(cid, None)
                self._target_canvas.pop(cid, None)

        if self._velocity:
            self._tick_job = self._root.after(FRAME_MS, self._tick)


def render_spinner_frames_pil(
    size_px: int,
    *,
    bg_hex: str = "#141A24",
    track_hex: str = "#243044",
    arc_color_hex: str = ACCENT_BLUE,
    head_color_hex: str = "#93C5FD",
    frame_count: int = 36,
) -> list[Image.Image]:
    """Pre-render 2x supersampled antialiased luminous rotating loading ring frames."""
    size_px = max(16, int(size_px))
    S = size_px * 2
    cx = cy = S / 2.0
    stroke = max(4.0, S * 0.095)
    radius = (S - stroke) / 2.0 - 3.0
    r_dot = stroke / 2.0

    # Pre-draw subtle circular background track once
    base = Image.new("RGBA", (S, S), hex_to_rgba(bg_hex, 255))
    bdraw = ImageDraw.Draw(base)
    bdraw.ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        outline=hex_to_rgba(track_hex, 255),
        width=max(2, round(stroke)),
    )

    arc_span_deg = 245.0
    samples = 72
    frames: list[Image.Image] = []
    for f_idx in range(frame_count):
        head_deg = (f_idx * (360.0 / frame_count)) - 90.0
        img = base.copy()
        arc_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        adraw = ImageDraw.Draw(arc_layer)
        # Draw smooth tapered glowing arc from tail (0) to bright round-capped head (1)
        for s_idx in range(samples + 1):
            frac = s_idx / samples  # 0 = tail, 1 = head
            ang_deg = head_deg - arc_span_deg * (1.0 - frac)
            rad = math.radians(ang_deg)
            px = cx + radius * math.cos(rad)
            py = cy + radius * math.sin(rad)
            alpha = int(round(255 * (frac ** 1.65)))
            if alpha <= 2:
                continue
            col_hex = lerp_hex(arc_color_hex, head_color_hex, max(0.0, (frac - 0.55) / 0.45))
            dot_r = r_dot * (0.62 + 0.38 * frac)
            adraw.ellipse(
                [px - dot_r, py - dot_r, px + dot_r, py + dot_r],
                fill=hex_to_rgba(col_hex, alpha),
            )
        img.alpha_composite(arc_layer)
        frames.append(img.resize((size_px, size_px), Image.Resampling.LANCZOS))
    return frames


class LoadingRingOverlay(ctk.CTkFrame):
    """Centered dark frosted loading card with a 60fps luminous rotating ring."""

    _BG = "#141A24"

    def __init__(self, master: tk.Misc, *, ring_size: int = 54) -> None:
        super().__init__(
            master,
            bg_color=BG_CARD,
            fg_color=self._BG,
            border_width=2,
            border_color=BORDER_ACCENT,
            corner_radius=16,
            width=310,
            height=172,
        )
        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=1)
        self._ring_logical_size = ring_size
        self._frames: list[ImageTk.PhotoImage] = []
        self._frames_scale: float = -1.0
        self._frame_idx: int = 0
        self._anim_job: str | None = None
        self._visible: bool = False

        self._ring_label = tk.Label(
            self,
            bg=self._BG,
            bd=0,
            highlightthickness=0,
        )
        self._ring_label.grid(row=0, column=0, pady=(24, 12))

        self._title_label = ctk.CTkLabel(
            self,
            text="正在处理…",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="center",
        )
        self._title_label.grid(row=1, column=0, padx=18, pady=(0, 4), sticky="ew")

        self._sub_label = ctk.CTkLabel(
            self,
            text="请稍候，请勿关闭窗口",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="center",
        )
        self._sub_label.grid(row=2, column=0, padx=18, pady=(0, 18), sticky="ew")

    @property
    def is_visible(self) -> bool:
        return self._visible

    def _ensure_frames(self) -> list[ImageTk.PhotoImage]:
        try:
            scale = float(ctk.ScalingTracker.get_widget_scaling(self))
            if scale <= 0.25:
                scale = 1.0
        except Exception:
            scale = 1.0
        r_scale = round(scale, 3)
        if self._frames and self._frames_scale == r_scale:
            return self._frames
        phys = max(24, round(self._ring_logical_size * scale))
        pil_frames = render_spinner_frames_pil(phys, bg_hex=self._BG, frame_count=36)
        self._frames = [ImageTk.PhotoImage(im, master=self) for im in pil_frames]
        self._frames_scale = r_scale
        return self._frames

    def show(self, title: str, subtitle: str = "请稍候，请勿关闭窗口") -> None:
        frames = self._ensure_frames()
        self._title_label.configure(text=title)
        self._sub_label.configure(text=subtitle)
        self._frame_idx = 0
        if frames:
            self._ring_label.configure(image=frames[0])
            self._ring_label._current_photo = frames[0]  # type: ignore[attr-defined]
        self._visible = True
        self.place(relx=0.5, rely=0.5, anchor="center")
        self.lift()
        self._start_spin()

    def update_text(self, title: str | None = None, subtitle: str | None = None) -> None:
        if not self.winfo_exists():
            return
        if title is not None:
            self._title_label.configure(text=title)
        if subtitle is not None:
            self._sub_label.configure(text=subtitle)

    def hide(self) -> None:
        self._visible = False
        self.stop()
        try:
            self.place_forget()
        except Exception:
            pass

    def stop(self) -> None:
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _start_spin(self) -> None:
        self.stop()
        if self._visible and self._frames:
            self._anim_job = self.after(20, self._tick_spin)

    def _tick_spin(self) -> None:
        self._anim_job = None
        if not self._visible or not self._frames:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        self._frame_idx = (self._frame_idx + 1) % len(self._frames)
        photo = self._frames[self._frame_idx]
        try:
            self._ring_label.configure(image=photo)
            self._ring_label._current_photo = photo  # type: ignore[attr-defined]
        except Exception:
            return
        self._anim_job = self.after(20, self._tick_spin)

