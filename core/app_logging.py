#!/usr/bin/env python3
"""Lightweight rotating file logger and Chinese translator for runtime warnings/errors."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from paths import app_log_path

_LOGGER_NAME = "bazaar_skin_lite"
_BOUND_PATH: Path | None = None


def close_logger() -> None:
    """Close and detach all handlers so log files can be rotated or deleted cleanly."""
    global _BOUND_PATH
    logger = logging.getLogger(_LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    _BOUND_PATH = None


def get_logger() -> logging.Logger:
    """Return a UTF-8 rotating logger writing to <data_root>/logs/app.log (1 MB x 2)."""
    global _BOUND_PATH
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    target = app_log_path()
    current_files = {
        Path(getattr(h, "baseFilename", ""))
        for h in logger.handlers
        if getattr(h, "baseFilename", None)
    }
    if _BOUND_PATH != target or target not in current_files:
        close_logger()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                str(target),
                maxBytes=1024 * 1024,
                backupCount=2,
                encoding="utf-8",
            )
            handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            logger.addHandler(handler)
            _BOUND_PATH = target
        except Exception:
            if not logger.handlers:
                logger.addHandler(logging.NullHandler())
    return logger


_WARNING_RULES: tuple[tuple[str, str], ...] = (
    (
        "Spine compatibility mode",
        "动态 Spine 已启用兼容模式（游戏资源哈希已变化，已按当前版本兼容处理）",
    ),
    (
        "Spine slots kept their current visuals",
        "动态 Spine 替换已自动回退为安全模式（其他贴图与语音仍正常生效）",
    ),
    (
        "Prepared native slots were skipped because the Addressables catalog contract changed",
        "游戏资源索引（catalog.bin）结构发生变化，已跳过原生资源包写入以保护游戏完整性",
    ),
    (
        "Native image slots kept their originals because the current game structure could not be patched",
        "部分原生贴图槽位因游戏结构变化保留了原版贴图",
    ),
    (
        "Previous native transaction was kept because some game files changed independently",
        "检测到部分游戏文件已被外部修改（如 Steam 更新），已保留旧记录并继续安全模式安装",
    ),
    (
        "Pre-deployment recovery could not be completed",
        "安装前自动清理旧记录未完全成功，已安全保留现有备份",
    ),
    (
        "Static visual fallback could not be prepared",
        "静态立绘回退资源准备失败，其余兼容槽位仍继续生效",
    ),
    (
        "partial BepInEx installation",
        "检测到游戏目录存在不完整的 BepInEx 加载器残留（如 doorstop_config.ini / winhttp.dll），请先删除游戏根目录下的冲突文件后重新点击「安装」",
    ),
    (
        "incomplete game installation",
        "游戏目录文件不完整，请确认选择了正确的《The Bazaar》安装目录",
    ),
    (
        "game is running",
        "检测到《The Bazaar》正在运行，请先完全关闭游戏后再操作",
    ),
)


def translate_runtime_warning(message: str) -> str:
    """Translate common underlying English runtime warnings/errors into readable Chinese."""
    text = str(message or "").strip()
    if not text:
        return ""
    if "STALE_MODDED_BUNDLE:" in text:
        marker_tail = text.split("STALE_MODDED_BUNDLE:", 1)[1]
        if ":" in marker_tail:
            cn_detail = marker_tail.split(":", 1)[1].strip()
            if cn_detail:
                return cn_detail
    lower = text.casefold()
    if "expected one textasset named" in lower and ".skel" in lower and "found 0" in lower:
        return (
            "检测到游戏目录中该英雄的动态立绘资源已被旧版或其他管理器修改过且缺少原版备份。"
            "请在 Steam 库右键《The Bazaar》→ 属性 → 已安装文件 →「验证游戏文件的完整性」，"
            "修复完成后再重新点击「一键安装」。"
        )
    for prefix, cn in _WARNING_RULES:
        if prefix.casefold() in lower:
            # Extract concise trailing technical detail after the last ':' if helpful
            detail = ""
            if ":" in text:
                tail = text.rsplit(":", 1)[-1].strip()
                if tail and len(tail) <= 120 and tail.casefold() not in prefix.casefold():
                    detail = f"（详情：{tail}）"
            return f"{cn}{detail}"
    return text
