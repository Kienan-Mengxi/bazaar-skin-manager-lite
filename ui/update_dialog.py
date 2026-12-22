#!/usr/bin/env python3
"""Minimalist dark-mode GitHub Release update dialog with progress bar & self-update."""

from __future__ import annotations

import os
import threading
import webbrowser
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from core.app_logging import get_logger
from core.single_instance import release_active_instance
from core.updater import (
    APP_VERSION,
    BACKUP_NETDISK_CODE,
    BACKUP_NETDISK_URL,
    PostUpdateNotice,
    ReleaseUpdateInfo,
    download_release_exe,
    is_frozen_exe,
    launch_self_replace_updater,
    summarize_release_notes,
)
from ui.theme import (
    ACCENT_BLUE,
    ACCENT_BLUE_HOVER,
    BG_CARD,
    BG_CARD_HOVER,
    BG_DROP,
    BG_ROOT,
    BORDER_SUBTLE,
    DANGER_TEXT,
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
)


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def copy_backup_netdisk_code(widget) -> bool:
    """Copy the backup Quark Pan extraction code to the system clipboard."""
    try:
        widget.clipboard_clear()
        widget.clipboard_append(BACKUP_NETDISK_CODE)
        widget.update_idletasks()
        return True
    except Exception:
        return False


def open_backup_netdisk(parent) -> None:
    """Copy extraction code to clipboard and open the backup Quark Pan link in the default browser."""
    copy_backup_netdisk_code(parent)
    try:
        webbrowser.open(BACKUP_NETDISK_URL)
    except Exception as exc:
        messagebox.showerror(
            "无法打开浏览器",
            f"{exc}\n\n备用网盘链接：{BACKUP_NETDISK_URL}\n提取码：{BACKUP_NETDISK_CODE}",
            parent=parent,
        )


def build_backup_netdisk_bar(
    parent,
    *,
    label_prefix: str = "备用夸克网盘",
) -> ctk.CTkFrame:
    """Create a compact inline dark-slate strip displaying the backup Quark Pan link & extraction code."""
    bar = ctk.CTkFrame(
        parent,
        fg_color=BG_DROP,
        border_width=1,
        border_color=BORDER_SUBTLE,
        corner_radius=9,
    )
    bar.grid_columnconfigure(1, weight=1)

    ctk.CTkLabel(
        bar,
        text=label_prefix,
        font=(FONT_FAMILY, 11, "bold"),
        fg_color=TAG_HERO_BG,
        text_color=TAG_HERO_TEXT,
        corner_radius=6,
        padx=7,
        pady=2,
    ).grid(row=0, column=0, padx=(8, 8), pady=6, sticky="w")

    info_lbl = ctk.CTkLabel(
        bar,
        text=f"{BACKUP_NETDISK_URL}   提取码：{BACKUP_NETDISK_CODE}",
        font=(FONT_FAMILY, 11),
        text_color=TEXT_SECONDARY,
        anchor="w",
    )
    info_lbl.grid(row=0, column=1, padx=(0, 8), pady=6, sticky="ew")

    btn_copy = ctk.CTkButton(
        bar,
        text="复制提取码",
        width=78,
        height=24,
        font=(FONT_FAMILY, 11),
        fg_color=BG_CARD,
        hover_color=BG_CARD_HOVER,
        border_width=1,
        border_color=BORDER_SUBTLE,
        text_color=TEXT_PRIMARY,
        corner_radius=7,
    )

    def _on_copy() -> None:
        if copy_backup_netdisk_code(bar):
            btn_copy.configure(text=f"已复制 {BACKUP_NETDISK_CODE}", text_color=TAG_DEPLOYED_TEXT)
            try:
                bar.after(
                    1800,
                    lambda: btn_copy.winfo_exists()
                    and btn_copy.configure(text="复制提取码", text_color=TEXT_PRIMARY),
                )
            except Exception:
                pass

    btn_copy.configure(command=_on_copy)
    btn_copy.grid(row=0, column=2, padx=(0, 6), pady=6, sticky="e")

    btn_open = ctk.CTkButton(
        bar,
        text="打开网盘",
        width=72,
        height=24,
        font=(FONT_FAMILY, 11, "bold"),
        fg_color=ACCENT_BLUE,
        hover_color=ACCENT_BLUE_HOVER,
        text_color="#FFFFFF",
        corner_radius=7,
    )

    def _on_open() -> None:
        open_backup_netdisk(bar.winfo_toplevel())
        btn_open.configure(text="已打开")
        try:
            bar.after(
                1800,
                lambda: btn_open.winfo_exists() and btn_open.configure(text="打开网盘"),
            )
        except Exception:
            pass

    btn_open.configure(command=_on_open)
    btn_open.grid(row=0, column=3, padx=(0, 8), pady=6, sticky="e")

    bar.info_label = info_lbl  # type: ignore[attr-defined]
    bar.btn_copy = btn_copy  # type: ignore[attr-defined]
    bar.btn_open = btn_open  # type: ignore[attr-defined]
    return bar


class BackupNetdiskDialog(ctk.CTkToplevel):
    """Compact modal presenting the backup Quark Pan download link & extraction code."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self._closed = False

        dlg_w = 500
        dlg_h = 250
        self.title("备用夸克网盘下载")
        self.geometry(f"{dlg_w}x{dlg_h}")
        self.minsize(440, 230)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        try:
            self.grab_set()
        except Exception:
            pass
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())

        self._build_ui()
        self._center_on_parent(parent, dlg_w, dlg_h)
        self.lift()
        self.focus_force()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 10))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="备用网盘更新与皮肤包下载",
            font=(FONT_FAMILY, 16, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="夸克网盘",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_HERO_BG,
            text_color=TAG_HERO_TEXT,
            corner_radius=6,
            padx=8,
            pady=2,
        ).grid(row=0, column=1, sticky="e")

        card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        card.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card,
            text="当 GitHub 检查更新或在线皮肤库下载较慢时，可使用备用夸克网盘获取最新版软件与皮肤包：",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=430,
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))

        self.link_label = ctk.CTkLabel(
            card,
            text=f"链接：{BACKUP_NETDISK_URL}\n提取码：{BACKUP_NETDISK_CODE}",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=TEXT_PRIMARY,
            fg_color=BG_DROP,
            corner_radius=8,
            anchor="w",
            justify="left",
            padx=12,
            pady=8,
        )
        self.link_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        footer.grid_columnconfigure(0, weight=1)

        self.btn_copy = ctk.CTkButton(
            footer,
            text="复制提取码",
            width=96,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            corner_radius=9,
            command=self._copy_code,
        )
        self.btn_copy.grid(row=0, column=0, sticky="w")

        right_btns = ctk.CTkFrame(footer, fg_color="transparent")
        right_btns.grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            right_btns,
            text="关闭",
            width=76,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=9,
            command=self._on_close,
        ).pack(side="left", padx=(0, 8))

        self.btn_open = ctk.CTkButton(
            right_btns,
            text="打开网盘（自动复制提取码）",
            width=186,
            height=34,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=9,
            command=self._open_link,
        )
        self.btn_open.pack(side="left")

    def _copy_code(self) -> None:
        if copy_backup_netdisk_code(self):
            self.btn_copy.configure(text=f"已复制 {BACKUP_NETDISK_CODE}", text_color=TAG_DEPLOYED_TEXT)

    def _open_link(self) -> None:
        open_backup_netdisk(self)
        self.btn_copy.configure(text=f"已复制 {BACKUP_NETDISK_CODE}", text_color=TAG_DEPLOYED_TEXT)

    def _center_on_parent(self, parent, dlg_w: int, dlg_h: int) -> None:
        self.update_idletasks()
        try:
            screen_h = max(600, int(self.winfo_screenheight() or 900))
            screen_w = max(800, int(self.winfo_screenwidth() or 1280))
            px = parent.winfo_rootx() + (parent.winfo_width() - dlg_w) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - dlg_h) // 2
            px = max(20, min(px, screen_w - dlg_w - 20))
            py = max(20, min(py, screen_h - dlg_h - 60))
            self.geometry(f"{dlg_w}x{dlg_h}+{px}+{py}")
        except Exception:
            pass

    def _on_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


class UpdateDialog(ctk.CTkToplevel):
    """Modal dialog presenting GitHub Release notes and one-click download/replace."""

    def __init__(
        self,
        parent,
        info: ReleaseUpdateInfo,
        *,
        startup_prompt: bool = False,
    ) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.info = info
        self.startup_prompt = bool(startup_prompt)
        self._downloading = False
        self._cancel_requested = False
        self._progress_state: tuple[int, int] = (0, info.asset_size)
        self._download_result: tuple[Path | None, str | None] | None = None
        self._poll_job: str | None = None

        self.title(
            f"发现新版本 {info.tag_name} — 是否立即更新？"
            if self.startup_prompt
            else f"发现新版本 {info.tag_name}"
        )
        self.geometry("580x490")
        self.minsize(520, 430)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        self.grab_set()
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self.lift()
        self.focus_force()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 10))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text=(
                f"检测到新版本 {self.info.tag_name}，此次是否需要更新？"
                if self.startup_prompt
                else f"发现新版本：{self.info.tag_name}"
            ),
            font=(FONT_FAMILY, 16, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        meta_row = ctk.CTkFrame(header, fg_color="transparent")
        meta_row.grid(row=1, column=0, sticky="ew", pady=(6, 0))

        ctk.CTkLabel(
            meta_row,
            text=f"当前 v{APP_VERSION}  →  最新 v{self.info.version}",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_DEPLOYED_BG,
            text_color=TAG_DEPLOYED_TEXT,
            corner_radius=6,
            padx=8,
            pady=2,
        ).pack(side="left", padx=(0, 8))

        if self.info.asset_size > 0:
            ctk.CTkLabel(
                meta_row,
                text=f"安装包约 {_format_mb(self.info.asset_size)}",
                font=(FONT_FAMILY, 11),
                fg_color=TAG_HERO_BG,
                text_color=TAG_HERO_TEXT,
                corner_radius=6,
                padx=8,
                pady=2,
            ).pack(side="left")

        # Release notes card
        notes_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        notes_card.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        notes_card.grid_columnconfigure(0, weight=1)
        notes_card.grid_rowconfigure(0, weight=1)

        self.notes_box = ctk.CTkTextbox(
            notes_card,
            font=(FONT_FAMILY, 12),
            fg_color="transparent",
            text_color=TEXT_PRIMARY,
            wrap="word",
            border_width=0,
        )
        self.notes_box.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        notes_text = summarize_release_notes(self.info.body)
        self.notes_box.insert("1.0", notes_text)
        self.notes_box.configure(state="disabled")

        # Backup netdisk strip
        self.backup_netdisk_bar = build_backup_netdisk_bar(self, label_prefix="备用网盘更新")
        self.backup_netdisk_bar.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 10))

        # Progress section
        prog_box = ctk.CTkFrame(self, fg_color="transparent")
        prog_box.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 10))
        prog_box.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            prog_box,
            text="更新会自动保留本地皮肤库与全部设置（data 目录不受影响）。",
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew")

        self.progress_bar = ctk.CTkProgressBar(
            prog_box,
            mode="determinate",
            height=6,
            fg_color="#232A38",
            progress_color=ACCENT_BLUE,
        )
        self.progress_bar.set(0.0)

        # Action bar
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 18))
        footer.grid_columnconfigure(0, weight=1)

        self.btn_browser = ctk.CTkButton(
            footer,
            text="浏览器打开",
            width=96,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=9,
            command=self._open_in_browser,
        )
        self.btn_browser.grid(row=0, column=0, sticky="w")

        right_btns = ctk.CTkFrame(footer, fg_color="transparent")
        right_btns.grid(row=0, column=1, sticky="e")

        self.btn_cancel = ctk.CTkButton(
            right_btns,
            text="取消",
            width=88,
            height=34,
            font=(FONT_FAMILY, 12),
            fg_color=BG_DROP,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            corner_radius=9,
            command=self._on_close,
        )
        self.btn_cancel.pack(side="left", padx=(0, 8))

        can_direct_download = bool(self.info.download_url)
        self.btn_download = ctk.CTkButton(
            right_btns,
            text="立即更新" if is_frozen_exe() else "立即更新（下载 EXE）",
            width=136 if is_frozen_exe() else 164,
            height=34,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_BLUE if can_direct_download else BG_CARD,
            hover_color=ACCENT_BLUE_HOVER if can_direct_download else BG_CARD_HOVER,
            text_color="#FFFFFF" if can_direct_download else TEXT_MUTED,
            corner_radius=9,
            state="normal" if can_direct_download else "disabled",
            command=self._start_download,
        )
        self.btn_download.pack(side="left")

    def destroy(self) -> None:
        self._cancel_requested = True
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        super().destroy()

    def _open_in_browser(self) -> None:
        try:
            webbrowser.open(self.info.html_url)
        except Exception as exc:
            messagebox.showerror("无法打开浏览器", str(exc), parent=self)

    def _on_close(self) -> None:
        if self._downloading:
            if not messagebox.askyesno("取消下载", "正在下载更新，确定取消并关闭窗口？", parent=self):
                return
            self._cancel_requested = True
        self.destroy()

    def _start_download(self) -> None:
        if self._downloading:
            return
        if getattr(self.parent_app, "busy", False):
            messagebox.showwarning(
                "请稍候",
                "主窗口正在执行安装、还原或导入操作，请等待完成后再更新。",
                parent=self,
            )
            return
        self._downloading = True
        self._cancel_requested = False
        self._download_result = None
        self._progress_state = (0, self.info.asset_size)
        self.btn_download.configure(state="disabled", text="正在下载…")
        self.btn_cancel.configure(text="取消下载")
        self.progress_bar.set(0.0)
        self.progress_bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.status_label.configure(text="正在连接 GitHub 下载新版程序…", text_color=TEXT_PRIMARY)

        def _on_progress(downloaded: int, total: int) -> None:
            self._progress_state = (downloaded, total)

        def _worker() -> None:
            try:
                path = download_release_exe(
                    self.info,
                    progress_cb=_on_progress,
                    cancel_check=lambda: self._cancel_requested,
                )
            except Exception as exc:
                get_logger().warning("下载更新失败: %s", exc, exc_info=True)
                self._download_result = (None, str(exc))
            else:
                self._download_result = (path, None)

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_poll()

    def _schedule_poll(self) -> None:
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
        self._poll_job = self.after(80, self._poll_download)

    def _poll_download(self) -> None:
        self._poll_job = None
        if not self.winfo_exists():
            return
        done_bytes, total_bytes = self._progress_state
        if total_bytes > 0:
            ratio = max(0.0, min(1.0, done_bytes / float(total_bytes)))
            self.progress_bar.set(ratio)
            pct = int(round(ratio * 100))
            self.status_label.configure(
                text=f"正在下载：{_format_mb(done_bytes)} / {_format_mb(total_bytes)}（{pct}%）",
                text_color=TEXT_PRIMARY,
            )
        elif done_bytes > 0:
            self.status_label.configure(
                text=f"正在下载：{_format_mb(done_bytes)}…",
                text_color=TEXT_PRIMARY,
            )

        res = self._download_result
        if res is None:
            if self._downloading:
                self._schedule_poll()
            return

        self._downloading = False
        downloaded_path, err = res
        if err is not None or downloaded_path is None:
            self.btn_download.configure(
                state="normal",
                text="重试下载",
            )
            self.btn_cancel.configure(text="取消")
            self.status_label.configure(text=f"下载失败：{err}", text_color=DANGER_TEXT)
            if not self._cancel_requested:
                messagebox.showerror(
                    "更新下载失败",
                    f"{err}\n\n也可以点击「浏览器打开」前往 GitHub Releases，或使用备用夸克网盘下载：\n"
                    f"{BACKUP_NETDISK_URL}（提取码：{BACKUP_NETDISK_CODE}）",
                    parent=self,
                )
            return

        self.progress_bar.set(1.0)
        self.status_label.configure(text="校验通过，准备应用更新…", text_color=TAG_DEPLOYED_TEXT)
        self._apply_downloaded_update(downloaded_path)

    def _apply_downloaded_update(self, downloaded_path: Path) -> None:
        if not is_frozen_exe():
            messagebox.showinfo(
                "下载完成",
                f"新版 EXE 已下载至：\n{downloaded_path}\n\n"
                "（当前为源码运行模式，不会自动覆盖 python.exe。）\n"
                "启动新版程序后，请重新点击一遍「一键安装」以确保最新插件与配置生效。",
                parent=self,
            )
            if os.name == "nt":
                try:
                    os.startfile(str(downloaded_path.parent))
                except Exception:
                    pass
            self.destroy()
            return

        if getattr(self.parent_app, "busy", False):
            messagebox.showwarning(
                "请稍候",
                "主窗口正在执行操作，请等待完成后重新点击更新。",
                parent=self,
            )
            self.btn_download.configure(state="normal", text="立即应用更新")
            return

        try:
            launch_self_replace_updater(
                downloaded_path,
                new_version=self.info.version,
                from_version=APP_VERSION,
            )
        except Exception as exc:
            get_logger().error("启动自动更新脚本失败: %s", exc, exc_info=True)
            messagebox.showerror(
                "无法自动替换",
                f"{exc}\n\n已下载的文件位于：\n{downloaded_path}",
                parent=self,
            )
            return

        self.destroy()
        self.parent_app.destroy()
        release_active_instance()
        try:
            from core.app_logging import close_logger

            close_logger()
        except Exception:
            pass
        os._exit(0)


class PostUpdateNoticeDialog(ctk.CTkToplevel):
    """Modal reminder shown once after a self-update completes, asking the user to click One-Click Install again."""

    def __init__(self, parent, notice: PostUpdateNotice) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.notice = notice
        self._closed = False

        dlg_w = 480
        dlg_h = 286 if notice.source == "plugin_outdated" else 276
        self.title(
            "检测到游戏插件版本落后 — 请重新一键安装"
            if notice.source == "plugin_outdated"
            else "更新完成 — 请重新一键安装"
        )
        self.geometry(f"{dlg_w}x{dlg_h}")
        self.minsize(420, 240)
        self.configure(fg_color=BG_ROOT)
        self.transient(parent)
        try:
            self.grab_set()
        except Exception:
            pass
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        self.bind("<Return>", lambda _e: self._on_close())

        self._build_ui()
        self._center_on_parent(parent, dlg_w, dlg_h)
        self.lift()
        self.focus_force()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 10))
        header.grid_columnconfigure(0, weight=1)

        is_plugin_outdated = self.notice.source == "plugin_outdated"
        ctk.CTkLabel(
            header,
            text="游戏核心插件需要更新" if is_plugin_outdated else "软件更新已完成",
            font=(FONT_FAMILY, 16, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        version_text = (
            f"v{self.notice.from_version}  →  v{self.notice.to_version}"
            if self.notice.from_version
            else f"当前版本 v{self.notice.to_version}"
        )
        ctk.CTkLabel(
            header,
            text=version_text,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=TAG_DEPLOYED_BG,
            text_color=TAG_DEPLOYED_TEXT,
            corner_radius=6,
            padx=8,
            pady=2,
        ).grid(row=0, column=1, sticky="e")

        body_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        body_card.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        body_card.grid_columnconfigure(0, weight=1)

        callout = ctk.CTkFrame(
            body_card,
            fg_color=TAG_WARN_BG,
            border_width=1,
            border_color="#8C5822",
            corner_radius=8,
        )
        callout.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 10))
        callout.grid_columnconfigure(0, weight=1)

        self.reminder_label = ctk.CTkLabel(
            callout,
            text=(
                "请关闭游戏后，点击一遍主界面左侧的「一键安装」"
                if is_plugin_outdated
                else "请重新点击一遍主界面左侧的「一键安装」"
            ),
            font=(FONT_FAMILY, 13, "bold"),
            text_color=TAG_WARN_TEXT,
            anchor="w",
            justify="left",
        )
        self.reminder_label.grid(row=0, column=0, sticky="ew", padx=12, pady=9)

        body_text = (
            "检测到游戏目录内已安装的核心运行插件版本低于当前管理器（例如通过网盘手动替换新版程序后尚未重新同步），旧插件可能导致语音替换或头像修复未生效。\n\n"
            "请关闭游戏后点击一次「一键安装」即可快速更新插件，原有皮肤库与设置会完整保留。"
            if is_plugin_outdated
            else (
                "新版本可能包含游戏运行时插件或配置升级，重新点击一次「一键安装」可确保最新功能同步生效。\n\n"
                "您原有的皮肤库、角色绑定与个性化设置均已完整保留。"
            )
        )
        ctk.CTkLabel(
            body_card,
            text=body_text,
            font=(FONT_FAMILY, 11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=410,
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 14))

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        footer.grid_columnconfigure(0, weight=1)

        self.btn_ok = ctk.CTkButton(
            footer,
            text="我知道了",
            width=116,
            height=34,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=ACCENT_BLUE,
            hover_color=ACCENT_BLUE_HOVER,
            text_color="#FFFFFF",
            corner_radius=9,
            command=self._on_close,
        )
        self.btn_ok.grid(row=0, column=1, sticky="e")

    def _center_on_parent(self, parent, dlg_w: int, dlg_h: int) -> None:
        self.update_idletasks()
        try:
            screen_h = max(600, int(self.winfo_screenheight() or 900))
            screen_w = max(800, int(self.winfo_screenwidth() or 1280))
            px = parent.winfo_rootx() + (parent.winfo_width() - dlg_w) // 2
            py = parent.winfo_rooty() + (parent.winfo_height() - dlg_h) // 2
            px = max(20, min(px, screen_w - dlg_w - 20))
            py = max(20, min(py, screen_h - dlg_h - 60))
            self.geometry(f"{dlg_w}x{dlg_h}+{px}+{py}")
        except Exception:
            pass

    def _on_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
