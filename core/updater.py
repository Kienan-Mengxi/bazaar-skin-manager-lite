#!/usr/bin/env python3
"""GitHub Release update checker, SHA-256 verifier, and Windows EXE self-updater."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app_logging import get_logger
from paths import data_root

APP_VERSION = "2.1.0"
GITHUB_REPO = "Kienan-Mengxi/bazaar-skin-manager-lite"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

_USER_AGENT = f"BazaarSkinManagerLite/{APP_VERSION}"
_MIN_VALID_EXE_BYTES = 5 * 1024 * 1024  # Bundled portable EXE is ~27 MB


@dataclass(frozen=True)
class ReleaseUpdateInfo:
    tag_name: str
    version: str
    title: str
    body: str
    html_url: str
    asset_name: str | None
    download_url: str | None
    asset_size: int
    expected_sha256: str | None
    is_newer: bool


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse semantic version strings like 'v2.1.0' or '2.0.10-rc1' into integer tuples."""
    cleaned = str(raw or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    core = re.split(r"[-+\s]", cleaned, maxsplit=1)[0]
    parts: list[int] = []
    for piece in core.split("."):
        m = re.match(r"^(\d+)", piece.strip())
        if m:
            parts.append(int(m.group(1)))
        else:
            break
    return tuple(parts) if parts else (0,)


def is_version_newer(remote_version: str, local_version: str = APP_VERSION) -> bool:
    """Return True strictly when remote_version > local_version."""
    r = list(parse_version(remote_version))
    l = list(parse_version(local_version))
    width = max(len(r), len(l))
    r.extend([0] * (width - len(r)))
    l.extend([0] * (width - len(l)))
    return tuple(r) > tuple(l)


def extract_sha256_from_notes(body: str) -> str | None:
    """Extract a 64-hex SHA-256 digest mentioned near 'SHA-256' in release notes."""
    text = str(body or "")
    m = re.search(
        r"SHA[- ]?256[^\n`0-9a-fA-F]{0,20}`?([0-9a-fA-F]{64})`?",
        text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).lower()
    return None


def pick_exe_asset(assets: list[dict] | None) -> dict | None:
    """Choose the portable Windows EXE asset from a GitHub Release asset list."""
    candidates = [
        a for a in (assets or [])
        if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".exe")
    ]
    if not candidates:
        return None
    for item in candidates:
        if "bazaarskinmanagerlite" in str(item.get("name") or "").lower():
            return item
    return candidates[0]


def parse_release_payload(
    payload: dict,
    *,
    current_version: str = APP_VERSION,
) -> ReleaseUpdateInfo:
    """Convert raw GitHub /releases/latest JSON into a ReleaseUpdateInfo."""
    tag = str(payload.get("tag_name") or "").strip()
    version = tag.lstrip("vV") or "0.0.0"
    title = str(payload.get("name") or tag or version).strip()
    body = str(payload.get("body") or "").strip()
    html_url = str(payload.get("html_url") or GITHUB_RELEASES_PAGE).strip()
    asset = pick_exe_asset(payload.get("assets"))
    asset_name = str(asset.get("name")) if asset and asset.get("name") else None
    download_url = (
        str(asset.get("browser_download_url"))
        if asset and asset.get("browser_download_url")
        else None
    )
    asset_size = int(asset.get("size") or 0) if asset else 0
    expected_sha256 = extract_sha256_from_notes(body)
    return ReleaseUpdateInfo(
        tag_name=tag or f"v{version}",
        version=version,
        title=title,
        body=body,
        html_url=html_url,
        asset_name=asset_name,
        download_url=download_url,
        asset_size=asset_size,
        expected_sha256=expected_sha256,
        is_newer=is_version_newer(version, current_version),
    )


def check_latest_release(
    *,
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
) -> ReleaseUpdateInfo:
    """Fetch latest release metadata from GitHub API."""
    req = urllib.request.Request(
        GITHUB_LATEST_API,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": _USER_AGENT,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        if err.code == 403:
            raise RuntimeError("GitHub API 请求频率受限，请稍后再试或前往浏览器手动查看。") from err
        if err.code == 404:
            raise RuntimeError("尚未在 GitHub 找到可用的发布版本。") from err
        raise RuntimeError(f"连接 GitHub 失败（HTTP {err.code}），请检查网络或代理设置。") from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise RuntimeError(f"无法连接 GitHub 检查更新（{err}），请检查网络或代理设置。") from err

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as err:
        raise RuntimeError("GitHub 返回的版本信息格式异常。") from err
    if not isinstance(payload, dict):
        raise RuntimeError("GitHub 返回的版本信息无效。")
    return parse_release_payload(payload, current_version=current_version)


def updates_dir() -> Path:
    return data_root() / "updates"


def download_release_exe(
    info: ReleaseUpdateInfo,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 45.0,
) -> Path:
    """Download the release EXE to data/updates/, verifying PE header and optional SHA-256."""
    if not info.download_url:
        raise RuntimeError("该 Release 未附带可下载的 Windows EXE 文件。")

    dest_dir = updates_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", info.version).strip("._") or "latest"
    final_path = dest_dir / f"BazaarSkinManagerLite-{safe_ver}.exe"
    part_path = dest_dir / f"BazaarSkinManagerLite-{safe_ver}.exe.part"

    req = urllib.request.Request(
        info.download_url,
        headers={"User-Agent": _USER_AGENT},
        method="GET",
    )
    hasher = hashlib.sha256()
    downloaded = 0

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            header_total = int(resp.headers.get("Content-Length") or 0)
            total = header_total or info.asset_size
            with part_path.open("wb") as fh:
                while True:
                    if cancel_check and cancel_check():
                        raise RuntimeError("已取消下载。")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
    except Exception:
        part_path.unlink(missing_ok=True)
        raise

    if downloaded < _MIN_VALID_EXE_BYTES:
        part_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"下载文件体积异常（仅 {downloaded} 字节），可能被网络中断或拦截，请改用浏览器下载。"
        )
    with part_path.open("rb") as fh:
        magic = fh.read(2)
    if magic != b"MZ":
        part_path.unlink(missing_ok=True)
        raise RuntimeError("下载的文件不是有效的 Windows 可执行程序，请改用浏览器下载。")

    actual_sha = hasher.hexdigest().lower()
    if info.expected_sha256 and actual_sha != info.expected_sha256.lower():
        part_path.unlink(missing_ok=True)
        raise RuntimeError("下载文件 SHA-256 校验不一致，已中止替换以保证安全。")

    os.replace(part_path, final_path)
    get_logger().info(
        "Downloaded release %s to %s (%d bytes, sha256=%s)",
        info.tag_name,
        final_path,
        downloaded,
        actual_sha,
    )
    return final_path


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False)) and os.name == "nt"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def launch_self_replace_updater(downloaded_exe: Path) -> Path:
    """Spawn a detached PowerShell helper that replaces the running EXE and restarts it."""
    if not is_frozen_exe():
        raise RuntimeError("当前为源码运行模式，不会覆盖 python.exe；请直接从下载目录运行新版 EXE。")
    target_exe = Path(sys.executable).resolve()
    downloaded_exe = downloaded_exe.resolve()
    if not downloaded_exe.is_file():
        raise FileNotFoundError(f"找不到已下载的更新文件：{downloaded_exe}")

    script_path = updates_dir() / "apply_update.ps1"
    pid = os.getpid()
    # UTF-8 with BOM ensures Windows PowerShell 5.1 decodes Chinese paths accurately.
    script = (
        "$ErrorActionPreference = 'SilentlyContinue'\r\n"
        f"$targetPid = {pid}\r\n"
        f"$src = {_ps_quote(str(downloaded_exe))}\r\n"
        f"$dst = {_ps_quote(str(target_exe))}\r\n"
        "$self = $MyInvocation.MyCommand.Path\r\n"
        "for ($i = 0; $i -lt 40; $i++) {\r\n"
        "    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }\r\n"
        "    Start-Sleep -Milliseconds 300\r\n"
        "}\r\n"
        "$copied = $false\r\n"
        "for ($j = 0; $j -lt 20; $j++) {\r\n"
        "    try {\r\n"
        "        Copy-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop\r\n"
        "        $copied = $true\r\n"
        "        break\r\n"
        "    } catch {\r\n"
        "        Start-Sleep -Milliseconds 400\r\n"
        "    }\r\n"
        "}\r\n"
        "if ($copied) {\r\n"
        "    Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue\r\n"
        "}\r\n"
        "Start-Process -FilePath $dst\r\n"
        "Remove-Item -LiteralPath $self -Force -ErrorAction SilentlyContinue\r\n"
    )
    script_path.write_text(script, encoding="utf-8-sig")

    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        creationflags=creationflags,
        close_fds=True,
    )
    get_logger().info(
        "Launched self-update helper %s -> %s (pid=%d)",
        downloaded_exe,
        target_exe,
        pid,
    )
    return script_path
