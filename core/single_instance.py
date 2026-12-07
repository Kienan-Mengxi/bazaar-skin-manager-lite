#!/usr/bin/env python3
"""Windows single-instance guard with existing-window activation."""

from __future__ import annotations

import ctypes
import json
import os
import time
from pathlib import Path

from app_logging import get_logger
from paths import data_root

DEFAULT_MUTEX_NAME = "Local\\BazaarSkinManagerLite_SingleInstance_v1"
_ERROR_ALREADY_EXISTS = 183
_SW_SHOW = 5
_SW_RESTORE = 9
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_SHOWWINDOW = 0x0040

_ACTIVE_GUARD: "SingleInstanceGuard | None" = None


def _default_state_file() -> Path:
    return data_root() / ".instance.json"


def _activate_hwnd(hwnd: int, pid: int = 0) -> bool:
    """Restore (if minimized) and surface an existing top-level Win32 window."""
    if os.name != "nt" or hwnd <= 0:
        return False
    try:
        user32 = ctypes.windll.user32
        if not user32.IsWindow(ctypes.c_void_p(hwnd)):
            return False
        if user32.IsIconic(ctypes.c_void_p(hwnd)):
            user32.ShowWindow(ctypes.c_void_p(hwnd), _SW_RESTORE)
        else:
            user32.ShowWindow(ctypes.c_void_p(hwnd), _SW_SHOW)

        if pid > 0:
            try:
                user32.AllowSetForegroundWindow(ctypes.c_uint32(pid))
            except Exception:
                pass

        user32.BringWindowToTop(ctypes.c_void_p(hwnd))
        focused = bool(user32.SetForegroundWindow(ctypes.c_void_p(hwnd)))
        if not focused:
            # Windows foreground-lock fallback: brief TOPMOST -> NOTOPMOST nudge
            flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW
            user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(_HWND_TOPMOST), 0, 0, 0, 0, flags)
            user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, flags)
            user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        return True
    except Exception as exc:
        get_logger().warning("激活已运行窗口失败: %s", exc)
        return False


def _find_window_by_title(title: str) -> int:
    if os.name != "nt" or not title:
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        hwnd = user32.FindWindowW(None, title)
        return int(hwnd or 0)
    except Exception:
        return 0


class SingleInstanceGuard:
    """Ensure only one GUI instance of the manager runs per user session."""

    def __init__(
        self,
        mutex_name: str = DEFAULT_MUTEX_NAME,
        state_file: Path | None = None,
    ) -> None:
        self.mutex_name = mutex_name
        self._state_file = state_file
        self._handle: int | None = None
        self._acquired = False

    @property
    def state_file(self) -> Path:
        return self._state_file if self._state_file is not None else _default_state_file()

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Acquire the named mutex. Returns False if another instance already holds it."""
        if self._acquired:
            return True
        if os.name != "nt":
            self._acquired = True
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            # Failed unexpectedly; do not block app startup
            get_logger().warning("CreateMutexW 失败 (err=%s)，跳过单实例锁。", err)
            self._acquired = True
            return True

        if err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            self._handle = None
            self._acquired = False
            return False

        self._handle = int(handle)
        self._acquired = True
        return True

    def register_window(self, hwnd: int) -> None:
        """Record the running window HWND so duplicate launches can focus it."""
        if not self._acquired or hwnd <= 0:
            return
        try:
            sf = self.state_file
            sf.parent.mkdir(parents=True, exist_ok=True)
            payload = {"pid": os.getpid(), "hwnd": int(hwnd)}
            sf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            get_logger().info("记录单实例窗口句柄失败: %s", exc)

    def focus_existing_window(self, fallback_title: str = "", *, retry_ms: int = 300) -> bool:
        """Locate and surface the existing GUI window."""
        if os.name != "nt":
            return False
        deadline = time.monotonic() + max(0, retry_ms) / 1000.0
        while True:
            hwnd = 0
            pid = 0
            try:
                sf = self.state_file
                if sf.is_file():
                    data = json.loads(sf.read_text(encoding="utf-8"))
                    hwnd = int(data.get("hwnd") or 0)
                    pid = int(data.get("pid") or 0)
            except Exception:
                hwnd = 0
                pid = 0

            if hwnd > 0 and _activate_hwnd(hwnd, pid=pid):
                return True

            if fallback_title:
                found = _find_window_by_title(fallback_title)
                if found > 0 and _activate_hwnd(found):
                    return True

            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def release(self) -> None:
        """Release mutex and remove our own state file if we created it."""
        if self._acquired:
            try:
                sf = self.state_file
                if sf.is_file():
                    data = json.loads(sf.read_text(encoding="utf-8"))
                    if int(data.get("pid") or -1) == os.getpid():
                        sf.unlink(missing_ok=True)
            except Exception:
                pass

        if self._handle and os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_bool
                kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception:
                pass
        self._handle = None
        self._acquired = False


def set_active_guard(guard: SingleInstanceGuard | None) -> None:
    global _ACTIVE_GUARD
    _ACTIVE_GUARD = guard


def release_active_instance() -> None:
    """Release the process-wide single-instance guard (e.g., right before self-update exit)."""
    global _ACTIVE_GUARD
    guard = _ACTIVE_GUARD
    _ACTIVE_GUARD = None
    if guard is not None:
        guard.release()
