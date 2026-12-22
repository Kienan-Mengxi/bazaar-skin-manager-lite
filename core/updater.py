#!/usr/bin/env python3
"""GitHub Release update checker (rate-limit-free web primary + API fallback), SHA-256 verifier, and Windows EXE self-updater."""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

from app_logging import get_logger
from paths import app_dir, data_root

APP_VERSION = "3.2.2"
GITHUB_REPO = "Kienan-Mengxi/bazaar-skin-manager-lite"
GITHUB_WEB_BASE = "https://github.com"
GITHUB_RELEASES_PAGE = f"{GITHUB_WEB_BASE}/{GITHUB_REPO}/releases"
GITHUB_LATEST_WEB = f"{GITHUB_RELEASES_PAGE}/latest"
GITHUB_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
BACKUP_NETDISK_URL = "https://pan.quark.cn/s/f546f6fae84e"
BACKUP_NETDISK_CODE = "KZKp"

_USER_AGENT = f"BazaarSkinManagerLite/{APP_VERSION}"
_MIN_VALID_EXE_BYTES = 5 * 1024 * 1024  # Bundled portable EXE is ~27 MB
_VERSIONED_EXE_PATTERN = re.compile(
    r"^BazaarSkinManagerLite-v?(\d+(?:\.\d+)+)\.exe$",
    re.IGNORECASE,
)
_LEGACY_EXE_NAMES = ("大巴扎Mod皮肤管理器.exe",)


def canonical_exe_filename(version: str) -> str:
    """Return canonical portable EXE filename: BazaarSkinManagerLite-v<version>.exe."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(version or "").strip()).strip("._")
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    cleaned = cleaned.strip("._") or "latest"
    return f"BazaarSkinManagerLite-v{cleaned}.exe"


@dataclass(frozen=True)
class CleanupReport:
    removed_files: list[Path]
    freed_bytes: int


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


@dataclass(frozen=True)
class PostUpdateNotice:
    to_version: str
    from_version: str | None = None
    updated_at: str | None = None
    source: str = "marker"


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


_KEEP_SECTION_RE = re.compile(
    r"(新增|新功能|新特性|功能|修复|修正|问题修复|优化|改进|变更|更新内容|亮点|features?|added|fixed|bug\s*fix|improved?|changed|what'?s\s*new)",
    re.IGNORECASE,
)
_DROP_SECTION_RE = re.compile(
    r"(校验|sha[- ]?256|checksum|文件|下载|安装|使用说明|使用方法|验证|测试|构建|完整变更|full\s*changelog|assets|注意|说明|环境|兼容)",
    re.IGNORECASE,
)
_DROP_LINE_RE = re.compile(
    r"(sha[- ]?256|full\s*changelog|https?://github\.com/\S+/compare/|`[0-9a-f]{32,64}`|\b[0-9a-f]{64}\b|\.exe\s*\(|校验值|下载文件)",
    re.IGNORECASE,
)


def _clean_md_inline(text: str) -> str:
    """Strip noisy markdown formatting while keeping clean Chinese/English summary text."""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def summarize_release_notes(body: str) -> str:
    """Extract only concise '新增内容与修复问题' bullet items for the update prompt dialog."""
    raw = str(body or "").strip()
    if not raw:
        return "• 包含功能优化与问题修复，建议更新至最新版本。"

    kept_sections: list[tuple[str | None, list[str]]] = []
    cur_heading: str | None = None
    cur_keep: bool | None = None  # None = before first heading
    cur_items: list[str] = []

    def _flush() -> None:
        if cur_items:
            kept_sections.append((cur_heading, list(cur_items)))
            cur_items.clear()

    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or re.match(r"^[-*_]{3,}$", line):
            continue

        # Detect Markdown heading (## ...) or short standalone section title
        hm = re.match(r"^#{1,6}\s+(.+)$", line)
        is_bullet = bool(re.match(r"^(?:[-*•+]|\d+\.)\s+", line))
        is_plain_heading = (
            (not hm)
            and (not is_bullet)
            and len(line) <= 28
            and (not line.endswith(("。", ".", "；", ";", "！", "!")))
            and (_KEEP_SECTION_RE.search(line) or _DROP_SECTION_RE.search(line))
        )

        if hm or is_plain_heading:
            _flush()
            title = _clean_md_inline(hm.group(1) if hm else line).rstrip("：:")
            if _DROP_SECTION_RE.search(title) and not _KEEP_SECTION_RE.search(title):
                cur_heading = None
                cur_keep = False
            elif _KEEP_SECTION_RE.search(title):
                cur_heading = title
                cur_keep = True
            else:
                cur_heading = None
                cur_keep = False
            continue

        if cur_keep is False:
            continue
        if _DROP_LINE_RE.search(line):
            continue

        if is_bullet:
            # Skip deeply indented sub-detail lines if raw_line has >= 4 leading spaces
            if len(raw_line) - len(raw_line.lstrip(" ")) >= 4:
                continue
            item = re.sub(r"^(?:[-*•+]|\d+\.)\s+", "", line)
            item = _clean_md_inline(item)
            if not item or _DROP_LINE_RE.search(item):
                continue
            # If bullet has "标题：长篇技术细节", keep concise first clause if overly long
            if len(item) > 90 and "：" in item:
                head, tail = item.split("：", 1)
                first_sent = re.split(r"[。；;]", tail, maxsplit=1)[0].strip()
                item = f"{head}：{first_sent}" if first_sent else head
            cur_items.append(f"• {item}")
        elif cur_keep is True and len(line) <= 80:
            cleaned = _clean_md_inline(line)
            if cleaned and not _DROP_LINE_RE.search(cleaned):
                cur_items.append(f"• {cleaned}")

    _flush()

    if not kept_sections:
        return "• 包含功能优化与问题修复，建议更新至最新版本。"

    out_lines: list[str] = []
    for heading, items in kept_sections:
        if heading:
            if out_lines:
                out_lines.append("")
            out_lines.append(f"【{heading}】")
        out_lines.extend(items)
    return "\n".join(out_lines).strip()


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


class _MarkdownBodyExtractor(HTMLParser):
    """Extract clean readable text from the first <div class='...markdown-body...'>."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_md = False
        self._depth = 0
        self._done = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if not self._in_md:
            if tag == "div":
                cls = dict(attrs).get("class") or ""
                if "markdown-body" in cls.split():
                    self._in_md = True
                    self._depth = 1
            return
        if tag == "div":
            self._depth += 1
        elif tag in ("h1", "h2", "h3", "h4", "p", "br"):
            self._parts.append("\n")
        elif tag == "li":
            self._parts.append("\n• ")

    def handle_endtag(self, tag: str) -> None:
        if not self._in_md or self._done:
            return
        if tag == "div":
            self._depth -= 1
            if self._depth <= 0:
                self._in_md = False
                self._done = True
        elif tag in ("h1", "h2", "h3", "h4", "p", "ul", "ol"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_md and not self._done:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        cleaned: list[str] = []
        for line in lines:
            if not line and (not cleaned or not cleaned[-1]):
                continue
            cleaned.append(line)
        return "\n".join(cleaned).strip()


def _parse_human_size(text: str) -> int:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(KB|MB|GB|Bytes)\b", text, re.IGNORECASE)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"BYTES": 1, "KB": 1024, "MB": 1024 * 1024, "GB": 1024 * 1024 * 1024}[unit]
    return int(round(val * mult))


_ALLOWED_RELEASE_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)


def _validate_release_url(url: str) -> str:
    """Validate that a release download URL uses HTTPS on an official GitHub host."""
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme.lower() != "https" or host not in _ALLOWED_RELEASE_HOSTS:
        raise RuntimeError(f"不受信任的更新下载地址（仅允许官方 GitHub HTTPS 源）：{text}")
    return text


def parse_expanded_assets_html(assets_html: str) -> tuple[str | None, str | None, int]:
    """Parse GitHub's /releases/expanded_assets/<tag> HTML for the EXE download link & size."""
    matches = re.findall(
        r'href="([^"]*/releases/download/[^"]+?\.exe)"',
        assets_html,
        re.IGNORECASE,
    )
    if not matches:
        return None, None, 0
    chosen_href = matches[0]
    for href in matches:
        if "bazaarskinmanagerlite" in href.lower():
            chosen_href = href
            break
    chosen_href = html_lib.unescape(chosen_href)
    if chosen_href.startswith("/"):
        download_url = f"{GITHUB_WEB_BASE}{chosen_href}"
    else:
        download_url = chosen_href
    try:
        download_url = _validate_release_url(download_url)
    except RuntimeError:
        return None, None, 0
    asset_name = urllib.parse.unquote(download_url.rsplit("/", 1)[-1])

    # Try to pick approximate size near the matched href in the same <li>
    size_bytes = 0
    idx = assets_html.find(chosen_href)
    if idx >= 0:
        snippet = assets_html[idx : idx + 2500]
        li_end = snippet.find("</li>")
        if li_end > 0:
            snippet = snippet[:li_end]
        size_bytes = _parse_human_size(snippet)
    return asset_name, download_url, size_bytes


def parse_release_notes_html(page_html: str) -> str:
    """Extract clean plain-text release notes from a GitHub /releases/tag/<tag> HTML page."""
    parser = _MarkdownBodyExtractor()
    parser.feed(page_html)
    return parser.get_text()


def _check_latest_via_web(
    *,
    current_version: str = APP_VERSION,
    timeout: float = 10.0,
) -> ReleaseUpdateInfo:
    """Query github.com/releases/latest directly (exempt from api.github.com 60/hr rate limit)."""
    req = urllib.request.Request(
        GITHUB_LATEST_WEB,
        headers={
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        raw = resp.read().decode("utf-8", errors="replace")

    tag = ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            tag = str(data.get("tag_name") or "").strip()
    except json.JSONDecodeError:
        pass

    if not tag:
        m = re.search(r"/releases/tag/([^/?#]+)", final_url)
        if m:
            tag = urllib.parse.unquote(m.group(1)).strip()

    if not tag:
        raise RuntimeError("未能从 GitHub 网页解析最新版本号。")

    version = tag.lstrip("vV") or "0.0.0"
    html_url = f"{GITHUB_RELEASES_PAGE}/tag/{urllib.parse.quote(tag)}"
    newer = is_version_newer(version, current_version)

    # Already on latest version -> no extra requests needed!
    if not newer:
        return ReleaseUpdateInfo(
            tag_name=tag,
            version=version,
            title=f"大巴扎Mod皮肤管理器 {tag}",
            body="",
            html_url=html_url,
            asset_name=None,
            download_url=None,
            asset_size=0,
            expected_sha256=None,
            is_newer=False,
        )

    # Fetch asset list & release notes from web endpoints (also exempt from REST API rate limit)
    asset_name: str | None = None
    download_url: str | None = None
    asset_size = 0
    try:
        assets_url = f"{GITHUB_RELEASES_PAGE}/expanded_assets/{urllib.parse.quote(tag)}"
        a_req = urllib.request.Request(
            assets_url,
            headers={"Accept": "text/html", "User-Agent": _USER_AGENT},
            method="GET",
        )
        with urllib.request.urlopen(a_req, timeout=timeout) as a_resp:
            assets_html = a_resp.read().decode("utf-8", errors="replace")
        asset_name, download_url, asset_size = parse_expanded_assets_html(assets_html)
    except Exception as exc:
        get_logger().info("解析 expanded_assets 失败，回退默认下载地址: %s", exc)

    if not download_url:
        asset_name = f"BazaarSkinManagerLite-{tag}.exe"
        download_url = (
            f"{GITHUB_RELEASES_PAGE}/download/{urllib.parse.quote(tag)}/"
            f"{urllib.parse.quote(asset_name)}"
        )

    body = ""
    try:
        page_req = urllib.request.Request(
            html_url,
            headers={"Accept": "text/html", "User-Agent": _USER_AGENT},
            method="GET",
        )
        with urllib.request.urlopen(page_req, timeout=timeout) as p_resp:
            page_html = p_resp.read().decode("utf-8", errors="replace")
        body = parse_release_notes_html(page_html)
    except Exception as exc:
        get_logger().info("读取 Release 网页日志失败: %s", exc)

    expected_sha = extract_sha256_from_notes(body)
    if not expected_sha:
        # Fallback to GitHub REST API so a transient HTML fetch failure never
        # silently drops the release SHA-256 verification checksum.
        try:
            api_info = _check_latest_via_api(
                current_version=current_version,
                timeout=timeout,
            )
            if api_info.tag_name == tag:
                if api_info.expected_sha256:
                    expected_sha = api_info.expected_sha256
                if not body and api_info.body:
                    body = api_info.body
        except Exception as exc:
            get_logger().info("回退 GitHub API 获取 Release SHA-256 失败: %s", exc)

    return ReleaseUpdateInfo(
        tag_name=tag,
        version=version,
        title=f"大巴扎Mod皮肤管理器 {tag}",
        body=body,
        html_url=html_url,
        asset_name=asset_name,
        download_url=download_url,
        asset_size=asset_size,
        expected_sha256=expected_sha,
        is_newer=True,
    )


def _check_latest_via_api(
    *,
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
) -> ReleaseUpdateInfo:
    """Fallback query via GitHub REST API."""
    req = urllib.request.Request(
        GITHUB_LATEST_API,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": _USER_AGENT,
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise RuntimeError("GitHub 返回的版本信息无效。")
    return parse_release_payload(payload, current_version=current_version)


def check_latest_release(
    *,
    current_version: str = APP_VERSION,
    timeout: float = 10.0,
) -> ReleaseUpdateInfo:
    """Fetch latest release metadata: uses rate-limit-free web endpoint first, REST API as fallback."""
    web_err: Exception | None = None
    try:
        return _check_latest_via_web(current_version=current_version, timeout=timeout)
    except Exception as exc:
        web_err = exc
        get_logger().info("网页通道检查更新失败，尝试 API 通道: %s", exc)

    try:
        return _check_latest_via_api(current_version=current_version, timeout=timeout)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            raise RuntimeError("当前网络访问 GitHub 受限（HTTP 403），请稍后再试或使用浏览器打开查看。") from err
        if err.code == 404:
            raise RuntimeError("尚未在 GitHub 找到可用的发布版本。") from err
        raise RuntimeError(f"连接 GitHub 失败（HTTP {err.code}），请检查网络或代理设置。") from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise RuntimeError(
            f"无法连接 GitHub 检查更新（{web_err or err}），请检查网络或代理设置。"
        ) from err


POST_UPDATE_NOTICE_FILENAME = "post_update_notice.json"
POST_UPDATE_ACK_FILENAME = "post_update_ack.json"

_LOG_START_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+Starting update:.*?\(old=(.+?),\s*waitPids=",
    re.IGNORECASE,
)
_LOG_SUCCESS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+EXE updated successfully:\s+(.+?)\s*$",
    re.IGNORECASE,
)


def updates_dir() -> Path:
    return data_root() / "updates"


def post_update_notice_path() -> Path:
    return updates_dir() / POST_UPDATE_NOTICE_FILENAME


def post_update_ack_path() -> Path:
    return updates_dir() / POST_UPDATE_ACK_FILENAME


def _version_from_exe_path_text(path_text: str | None) -> str | None:
    if not path_text:
        return None
    name = str(path_text).strip().replace("\\", "/").rsplit("/", 1)[-1]
    m = _VERSIONED_EXE_PATTERN.match(name)
    return m.group(1) if m else None


def _latest_update_log_success(
    log_path: Path | None = None,
) -> tuple[str, str, str | None, str] | None:
    """Return (timestamp, to_version, from_version, sig) for the latest successful self-update log entry."""
    target_log = log_path or (updates_dir() / "last_update.log")
    if not target_log.is_file():
        return None
    try:
        text = target_log.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None

    pending_old: str | None = None
    last_success: tuple[str, str, str | None] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_start = _LOG_START_RE.match(line)
        if m_start:
            pending_old = m_start.group(1).strip()
            continue
        m_ok = _LOG_SUCCESS_RE.match(line)
        if m_ok:
            last_success = (m_ok.group(1).strip(), m_ok.group(2).strip(), pending_old)
            pending_old = None

    if last_success is None:
        return None
    timestamp, dst_path, old_path = last_success
    to_ver = _version_from_exe_path_text(dst_path)
    if not to_ver:
        return None
    from_ver = _version_from_exe_path_text(old_path)
    if from_ver and parse_version(from_ver) == parse_version(to_ver):
        from_ver = None
    sig = f"{timestamp}|{dst_path.casefold()}"
    return timestamp, to_ver, from_ver, sig


def _read_acknowledged_update_sig() -> str | None:
    ack_path = post_update_ack_path()
    if not ack_path.is_file():
        return None
    try:
        data = json.loads(ack_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(data, dict):
        sig = str(data.get("last_acknowledged_sig") or "").strip()
        return sig or None
    return None


def _write_acknowledged_update_sig(sig: str, version: str) -> None:
    ack_path = post_update_ack_path()
    try:
        ack_path.parent.mkdir(parents=True, exist_ok=True)
        ack_path.write_text(
            json.dumps(
                {
                    "last_acknowledged_sig": sig,
                    "acknowledged_version": version,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def consume_post_update_notice(
    *,
    current_version: str = APP_VERSION,
) -> PostUpdateNotice | None:
    """Consume a one-shot post-update notice if the app just finished an in-app self-update.

    Supports both:
    1. Explicit `data/updates/post_update_notice.json` written by v3.1.0+ `apply_update.ps1`.
    2. Backwards-compatible detection from `data/updates/last_update.log` when upgrading
       from older releases (e.g. v3.0.1 -> v3.1.0) that did not write the JSON marker.
    """
    cur_norm = str(current_version or "").strip().lstrip("vV") or APP_VERSION
    cur_tuple = parse_version(cur_norm)

    # 1. Primary path: explicit marker written by apply_update.ps1 inside `if ($replaced)`
    notice_path = post_update_notice_path()
    if notice_path.is_file():
        payload: dict | None = None
        try:
            raw = json.loads(notice_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                payload = raw
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        try:
            notice_path.unlink(missing_ok=True)
        except OSError:
            pass

        # Acknowledge matching last_update.log entry so next launch won't re-trigger via fallback
        log_entry = _latest_update_log_success()
        if log_entry is not None and parse_version(log_entry[1]) == cur_tuple:
            _write_acknowledged_update_sig(log_entry[3], log_entry[1])

        if payload is not None:
            to_ver = str(payload.get("to_version") or "").strip().lstrip("vV") or cur_norm
            from_ver = str(payload.get("from_version") or "").strip().lstrip("vV") or None
            updated_at = str(payload.get("updated_at") or "").strip() or None
            if from_ver and parse_version(from_ver) == parse_version(to_ver):
                from_ver = None
            if parse_version(to_ver) == cur_tuple:
                return PostUpdateNotice(
                    to_version=to_ver,
                    from_version=from_ver,
                    updated_at=updated_at,
                    source="marker",
                )

    # 2. Fallback path: detect successful self-update to current_version from last_update.log
    log_entry = _latest_update_log_success()
    if log_entry is None:
        return None
    timestamp, log_ver, from_ver, sig = log_entry
    if parse_version(log_ver) != cur_tuple:
        return None
    if _read_acknowledged_update_sig() == sig:
        return None
    _write_acknowledged_update_sig(sig, log_ver)
    return PostUpdateNotice(
        to_version=log_ver,
        from_version=from_ver,
        updated_at=timestamp,
        source="update_log",
    )


def cleanup_redundant_installers(
    *,
    current_version: str = APP_VERSION,
    scan_app_dir: bool | None = None,
    current_exe_override: Path | None = None,
    app_dir_override: Path | None = None,
) -> CleanupReport:
    """Remove leftover update packages/scripts in data/updates/ and older versioned EXEs beside the app.

    Safety guarantees:
    - Never removes the currently running executable.
    - Never removes an executable whose version is strictly newer than current_version.
    - In app_dir, only touches files strictly matching `BazaarSkinManagerLite-v<ver>.exe`.
    - Keeps `data/updates/last_update.log` for troubleshooting.
    """
    removed: list[Path] = []
    freed = 0

    def _try_unlink(path: Path) -> None:
        nonlocal freed
        try:
            size = path.stat().st_size if path.is_file() else 0
            path.unlink()
            removed.append(path)
            freed += size
        except OSError:
            pass

    # 1. Clean all stale EXE, partial download, and updater script leftovers in data/updates/
    upd_dir = updates_dir()
    if upd_dir.is_dir():
        for entry in list(upd_dir.iterdir()):
            if not entry.is_file():
                continue
            lname = entry.name.lower()
            if lname.endswith((".exe", ".part")) or lname in (
                "apply_update.ps1",
                "apply_update.cmd",
            ):
                _try_unlink(entry)

    # 2. Clean older/same-version `BazaarSkinManagerLite-vX.Y.Z.exe` copies sitting next to the EXE
    should_scan_dir = is_frozen_exe() if scan_app_dir is None else bool(scan_app_dir)
    if should_scan_dir:
        target_dir = (app_dir_override or app_dir()).resolve()
        current_exe = (
            current_exe_override.resolve()
            if current_exe_override is not None
            else Path(sys.executable).resolve()
        )
        if target_dir.is_dir():
            running_is_versioned = bool(_VERSIONED_EXE_PATTERN.match(current_exe.name))
            legacy_cf = {n.casefold() for n in _LEGACY_EXE_NAMES}
            for entry in list(target_dir.iterdir()):
                if not entry.is_file():
                    continue
                try:
                    if entry.resolve() == current_exe:
                        continue
                except OSError:
                    continue
                m = _VERSIONED_EXE_PATTERN.match(entry.name)
                if m:
                    file_ver = m.group(1)
                    if is_version_newer(file_ver, current_version):
                        # Never delete a newer version the user just downloaded beside an older EXE
                        continue
                    _try_unlink(entry)
                elif running_is_versioned and entry.name.casefold() in legacy_cf:
                    # Clean leftover legacy Chinese-named EXE once migrated to versioned EXE
                    _try_unlink(entry)

    if removed:
        get_logger().info(
            "自动清理冗余旧安装包：%d 个文件，释放 %.2f MB（%s）",
            len(removed),
            freed / (1024 * 1024),
            ", ".join(p.name for p in removed),
        )
    return CleanupReport(removed_files=removed, freed_bytes=freed)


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

    # Clean stale downloads in data/updates/ before starting a fresh download
    cleanup_redundant_installers(scan_app_dir=False)

    dest_dir = updates_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    exe_filename = canonical_exe_filename(info.version)
    final_path = dest_dir / exe_filename
    part_path = dest_dir / f"{exe_filename}.part"

    safe_download_url = _validate_release_url(info.download_url)
    if not info.expected_sha256:
        raise RuntimeError(
            "当前更新版本缺少 SHA-256 校验值，为保证安全已中止自动更新，请前往 GitHub 页面手动下载。"
        )
    req = urllib.request.Request(
        safe_download_url,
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


def _clean_env_for_relaunch() -> dict[str, str]:
    """Strip PyInstaller bootloader env vars so a relaunched onefile EXE boots cleanly."""
    env = dict(os.environ)
    for key in list(env.keys()):
        upper = key.upper()
        if upper.startswith("_PYI") or upper.startswith("_MEI"):
            env.pop(key, None)
    # Remove _MEIPASS directory from PATH if present
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and "PATH" in env:
        meipass_norm = str(Path(meipass).resolve()).casefold()
        parts = [
            p for p in env["PATH"].split(os.pathsep)
            if p and str(Path(p)).rstrip("\\/").casefold() != meipass_norm
        ]
        env["PATH"] = os.pathsep.join(parts)
    for stale_key in ("TCL_LIBRARY", "TK_LIBRARY", "PYFMODEX_DLL_PATH"):
        val = env.get(stale_key, "")
        if stale_key == "PYFMODEX_DLL_PATH" or (
            meipass and val and str(meipass).casefold() in val.casefold()
        ):
            env.pop(stale_key, None)
    if meipass:
        meipass_cf = str(meipass).casefold()
        for key in list(env.keys()):
            if key.upper() == "PATH":
                continue
            val = env.get(key, "")
            if val and meipass_cf in val.casefold():
                env.pop(key, None)
    return env


def launch_self_replace_updater(
    downloaded_exe: Path,
    *,
    target_exe_override: Path | None = None,
    relaunch: bool = True,
    wait_pids_override: list[int] | None = None,
    new_version: str | None = None,
    from_version: str = APP_VERSION,
) -> Path:
    """Spawn a detached PowerShell helper that updates the EXE to BazaarSkinManagerLite-v<ver>.exe and restarts it."""
    if target_exe_override is None and not is_frozen_exe():
        raise RuntimeError("当前为源码运行模式，不会覆盖 python.exe；请直接从下载目录运行新版 EXE。")
    old_exe = (target_exe_override or Path(sys.executable)).resolve()
    downloaded_exe = downloaded_exe.resolve()
    if not downloaded_exe.is_file():
        raise FileNotFoundError(f"找不到已下载的更新文件：{downloaded_exe}")

    if new_version:
        resolved_new_version = str(new_version).strip().lstrip("vV")
        target_name = canonical_exe_filename(new_version)
    else:
        m = _VERSIONED_EXE_PATTERN.match(downloaded_exe.name)
        resolved_new_version = m.group(1) if m else ""
        target_name = canonical_exe_filename(m.group(1)) if m else old_exe.name
    target_exe = (old_exe.parent / target_name).resolve()

    upd_dir = updates_dir()
    upd_dir.mkdir(parents=True, exist_ok=True)
    script_path = upd_dir / "apply_update.ps1"
    log_path = upd_dir / "last_update.log"
    notice_path = post_update_notice_path()
    resolved_from_version = str(from_version or "").strip().lstrip("vV")

    # PyInstaller --onefile runs a parent bootloader process + child Python process;
    # the parent bootloader holds the lock on the EXE until _MEIPASS cleanup completes.
    if wait_pids_override is not None:
        wait_pids = list(wait_pids_override)
    else:
        wait_pids = [os.getpid()]
        try:
            ppid = os.getppid()
            if ppid and ppid != os.getpid() and target_exe_override is None:
                wait_pids.append(ppid)
        except Exception:
            pass
    pids_literal = ", ".join(str(p) for p in wait_pids)

    relaunch_block = (
        '    Start-Process -FilePath $dst -WorkingDirectory (Split-Path -Parent $dst)\r\n'
        if relaunch
        else ""
    )

    # UTF-8 with BOM ensures Windows PowerShell 5.1 decodes Chinese paths accurately.
    script = (
        "$ErrorActionPreference = 'Continue'\r\n"
        f"$waitPids = @({pids_literal})\r\n"
        f"$src = {_ps_quote(str(downloaded_exe))}\r\n"
        f"$oldExe = {_ps_quote(str(old_exe))}\r\n"
        f"$dst = {_ps_quote(str(target_exe))}\r\n"
        f"$log = {_ps_quote(str(log_path))}\r\n"
        f"$noticeFile = {_ps_quote(str(notice_path))}\r\n"
        f"$fromVer = {_ps_quote(resolved_from_version)}\r\n"
        f"$toVer = {_ps_quote(resolved_new_version)}\r\n"
        "$self = $MyInvocation.MyCommand.Path\r\n"
        "function Write-UpdLog($msg) {\r\n"
        "    try { Add-Content -LiteralPath $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $msg) -Encoding UTF8 } catch {}\r\n"
        "}\r\n"
        "Write-UpdLog ('Starting update: ' + $src + ' -> ' + $dst + ' (old=' + $oldExe + ', waitPids=' + ($waitPids -join ',') + ')')\r\n"
        "for ($i = 0; $i -lt 50; $i++) {\r\n"
        "    $alive = $false\r\n"
        "    foreach ($wp in $waitPids) {\r\n"
        "        if (Get-Process -Id $wp -ErrorAction SilentlyContinue) { $alive = $true; break }\r\n"
        "    }\r\n"
        "    if (-not $alive) { break }\r\n"
        "    Start-Sleep -Milliseconds 300\r\n"
        "}\r\n"
        "Start-Sleep -Milliseconds 400\r\n"
        "$replaced = $false\r\n"
        "for ($j = 0; $j -lt 30; $j++) {\r\n"
        "    try {\r\n"
        "        Copy-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop\r\n"
        "        $replaced = $true\r\n"
        "        break\r\n"
        "    } catch {\r\n"
        "        Write-UpdLog ('Copy attempt ' + ($j + 1) + ' failed: ' + $_.Exception.Message)\r\n"
        "        Start-Sleep -Milliseconds 500\r\n"
        "    }\r\n"
        "}\r\n"
        "if ($replaced) {\r\n"
        "    Write-UpdLog ('EXE updated successfully: ' + $dst)\r\n"
        "    if ($oldExe.ToLowerInvariant() -ne $dst.ToLowerInvariant() -and (Test-Path -LiteralPath $oldExe)) {\r\n"
        "        for ($k = 0; $k -lt 20; $k++) {\r\n"
        "            try {\r\n"
        "                Remove-Item -LiteralPath $oldExe -Force -ErrorAction Stop\r\n"
        "                Write-UpdLog ('Removed superseded EXE: ' + $oldExe)\r\n"
        "                break\r\n"
        "            } catch {\r\n"
        "                Start-Sleep -Milliseconds 300\r\n"
        "            }\r\n"
        "        }\r\n"
        "    }\r\n"
        "    Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue\r\n"
        "    Get-ChildItem -LiteralPath (Split-Path -Parent $src) -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @('.exe', '.part') } | Remove-Item -Force -ErrorAction SilentlyContinue\r\n"
        "    try { (@{ from_version = $fromVer; to_version = $toVer; updated_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') } | ConvertTo-Json -Compress) | Set-Content -LiteralPath $noticeFile -Encoding UTF8 } catch {}\r\n"
        f"{relaunch_block}"
        "} else {\r\n"
        "    Write-UpdLog 'Failed to replace EXE after retries.'\r\n"
        "}\r\n"
        "Remove-Item -LiteralPath $self -Force -ErrorAction SilentlyContinue\r\n"
    )
    script_path.write_text(script, encoding="utf-8-sig")

    # NOTE: Never combine CREATE_NO_WINDOW with DETACHED_PROCESS on Windows (mutually exclusive).
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    ps_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    ps_cmd = str(ps_exe) if ps_exe.is_file() else "powershell.exe"
    subprocess.Popen(
        [
            ps_cmd,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        cwd=str(Path(os.environ.get("SystemRoot", r"C:\Windows"))),
        env=_clean_env_for_relaunch(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )
    get_logger().info(
        "Launched self-update helper %s -> %s (wait_pids=%s)",
        downloaded_exe,
        target_exe,
        wait_pids,
    )
    return script_path
