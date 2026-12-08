#!/usr/bin/env python3
"""Online skin catalog client with China mirror acceleration, failover, and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app_logging import get_logger
from paths import data_root

DEFAULT_SKIN_REPO = "Kienan-Mengxi/bazaar-skin-packs"
DEFAULT_CATALOG_RAW_URL = f"https://raw.githubusercontent.com/{DEFAULT_SKIN_REPO}/main/catalog.json"
DEFAULT_CATALOG_CDN_URL = f"https://cdn.jsdelivr.net/gh/{DEFAULT_SKIN_REPO}@main/catalog.json"

# Verified active China mainland GitHub release/raw acceleration mirrors (ordered by latency)
CHINA_MIRROR_PREFIXES: tuple[str, ...] = (
    "https://gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://hk.gh-proxy.com/",
)

_USER_AGENT = "BazaarSkinManagerLite-Store/2.6.0"
_PREFERRED_MIRROR_LOCK = threading.Lock()
_PREFERRED_MIRROR: str | None = None

ProgressCallback = Callable[[int, int, float, str], None]


@dataclass(frozen=True)
class StoreSkinItem:
    pack_id: str
    slug: str
    name: str
    operator: str
    skin_subtitle: str
    display_name: str
    series: str
    version: str
    asset_name: str
    download_url: str
    sha256: str
    size: int
    thumb_url: str
    thumb_fallback_url: str
    tags: tuple[str, ...] = ()
    voice_count: int = 0
    has_pvp_anim: bool = False


@dataclass(frozen=True)
class StoreCatalog:
    catalog_name: str
    repo: str
    release_tag: str
    updated_at_utc: str
    items: tuple[StoreSkinItem, ...]


class DownloadCancelledError(RuntimeError):
    """Raised when the user cancels an active skin pack download."""


def store_cache_dir() -> Path:
    d = data_root() / "cache" / "skin_store"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_thumbs_dir() -> Path:
    d = store_cache_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _is_github_download_host(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").casefold()
    except Exception:
        return False
    return host in {"github.com", "raw.githubusercontent.com", "objects.githubusercontent.com"}


def _source_label(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").casefold()
    except Exception:
        return "远程源"
    if host in {"github.com", "raw.githubusercontent.com"}:
        return "GitHub 直连"
    if "jsdelivr" in host:
        return "jsDelivr CDN"
    return f"加速节点 ({host})"


def _ordered_mirrors() -> list[str]:
    with _PREFERRED_MIRROR_LOCK:
        pref = _PREFERRED_MIRROR
    mirrors = list(CHINA_MIRROR_PREFIXES)
    if pref and pref in mirrors:
        mirrors.remove(pref)
        mirrors.insert(0, pref)
    return mirrors


def _remember_mirror(url: str) -> None:
    for prefix in CHINA_MIRROR_PREFIXES:
        if url.startswith(prefix):
            with _PREFERRED_MIRROR_LOCK:
                global _PREFERRED_MIRROR
                _PREFERRED_MIRROR = prefix
            return


def build_candidate_download_urls(raw_url: str, *, use_mirror: bool = True) -> list[str]:
    """Return ordered download URLs: fast China mirrors first when enabled, always falling back to direct."""
    url = str(raw_url or "").strip()
    if not url:
        return []
    candidates: list[str] = []
    if use_mirror and _is_github_download_host(url):
        for prefix in _ordered_mirrors():
            candidates.append(prefix + url)
    candidates.append(url)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def parse_catalog_payload(payload: dict) -> StoreCatalog:
    if not isinstance(payload, dict):
        raise ValueError("皮肤目录格式无效。")
    raw_packs = payload.get("packs")
    if not isinstance(raw_packs, list):
        raise ValueError("皮肤目录缺少 packs 列表。")
    items: list[StoreSkinItem] = []
    for rec in raw_packs:
        if not isinstance(rec, dict):
            continue
        pack_id = str(rec.get("pack_id") or "").strip()
        download_url = str(rec.get("download_url") or "").strip()
        sha256 = str(rec.get("sha256") or "").strip().lower()
        if not pack_id or not download_url:
            continue
        slug = str(rec.get("slug") or pack_id).strip()
        name = str(rec.get("name") or slug).strip()
        items.append(
            StoreSkinItem(
                pack_id=pack_id,
                slug=slug,
                name=name,
                operator=str(rec.get("operator") or name).strip(),
                skin_subtitle=str(rec.get("skin_subtitle") or "").strip(),
                display_name=str(rec.get("display_name") or name).strip(),
                series=str(rec.get("series") or "社区皮肤").strip(),
                version=str(rec.get("version") or "1.0.0").strip(),
                asset_name=str(rec.get("asset_name") or f"{slug}.zip").strip(),
                download_url=download_url,
                sha256=sha256,
                size=max(0, int(rec.get("size") or 0)),
                thumb_url=str(rec.get("thumb_url") or "").strip(),
                thumb_fallback_url=str(rec.get("thumb_fallback_url") or "").strip(),
                tags=tuple(str(t).strip() for t in (rec.get("tags") or []) if str(t).strip()),
                voice_count=max(0, int(rec.get("voice_count") or 0)),
                has_pvp_anim=bool(rec.get("has_pvp_anim", False)),
            )
        )
    return StoreCatalog(
        catalog_name=str(payload.get("catalog_name") or "在线皮肤库").strip(),
        repo=str(payload.get("repo") or DEFAULT_SKIN_REPO).strip(),
        release_tag=str(payload.get("release_tag") or "").strip(),
        updated_at_utc=str(payload.get("updated_at_utc") or "").strip(),
        items=tuple(items),
    )


def fetch_skin_catalog(
    *,
    custom_url: str | None = None,
    use_mirror: bool = True,
    timeout: float = 10.0,
) -> StoreCatalog:
    """Fetch remote catalog.json prioritizing real-time GitHub raw mirrors, with jsDelivr CDN as fallback."""
    urls: list[str] = []
    custom = str(custom_url or "").strip()
    if custom:
        urls.extend(build_candidate_download_urls(custom, use_mirror=use_mirror))
    else:
        if use_mirror:
            urls.extend(build_candidate_download_urls(DEFAULT_CATALOG_RAW_URL, use_mirror=True))
            urls.append(DEFAULT_CATALOG_CDN_URL)
        else:
            urls.append(DEFAULT_CATALOG_RAW_URL)
            urls.append(DEFAULT_CATALOG_CDN_URL)

    last_error: Exception | None = None
    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Accept": "application/json",
                    "Cache-Control": "no-cache",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8-sig")
            payload = json.loads(raw)
            catalog = parse_catalog_payload(payload)
            _remember_mirror(url)
            try:
                (store_cache_dir() / "catalog.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            get_logger().info(
                "Fetched online skin catalog (%d packs) via %s",
                len(catalog.items),
                _source_label(url),
            )
            return catalog
        except Exception as exc:
            last_error = exc
            get_logger().warning("Catalog fetch failed via %s: %s", url, exc)

    raise RuntimeError(f"无法获取在线皮肤目录，请检查网络连接。（最后错误：{last_error}）")


def download_thumbnail(
    item: StoreSkinItem,
    *,
    use_mirror: bool = True,
    timeout: float = 8.0,
) -> Path | None:
    """Fetch and disk-cache a skin thumbnail JPEG, returning cached Path or None on failure."""
    safe_slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in item.slug)
    dest = store_thumbs_dir() / f"{safe_slug}.jpg"
    if dest.is_file() and dest.stat().st_size > 1024:
        return dest

    candidates: list[str] = []
    if item.thumb_url:
        candidates.extend(build_candidate_download_urls(item.thumb_url, use_mirror=use_mirror))
    if item.thumb_fallback_url:
        candidates.extend(build_candidate_download_urls(item.thumb_fallback_url, use_mirror=use_mirror))

    for url in candidates:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if len(data) < 512:
                continue
            tmp = dest.with_name(f".{dest.name}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return dest
        except Exception:
            continue
    return None


def download_skin_zip(
    item: StoreSkinItem,
    dest_path: Path,
    *,
    use_mirror: bool = True,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 18.0,
) -> Path:
    """Download a skin pack ZIP with mirror failover, live progress, cancellation, and SHA-256 check."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    candidates = build_candidate_download_urls(item.download_url, use_mirror=use_mirror)
    if not candidates:
        raise ValueError("皮肤包缺少有效的下载地址。")

    expected_sha = item.sha256.strip().lower()
    last_error: Exception | None = None

    for url in candidates:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("已取消下载。")
        label = _source_label(url)
        tmp = dest.with_name(f".{dest.name}.part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                header_len = int(resp.headers.get("Content-Length") or 0)
                total = header_len or item.size
                hasher = hashlib.sha256()
                downloaded = 0
                started = time.perf_counter()
                last_emit = 0.0
                if progress_cb is not None:
                    progress_cb(0, total, 0.0, label)

                with tmp.open("wb") as out_f:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelledError("已取消下载。")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        now = time.perf_counter()
                        if progress_cb is not None and (now - last_emit >= 0.12 or (total and downloaded >= total)):
                            elapsed = max(now - started, 0.05)
                            progress_cb(downloaded, total, downloaded / elapsed, label)
                            last_emit = now

            if downloaded < 1024:
                raise RuntimeError(f"下载文件过小（{downloaded} bytes），可能被节点拦截。")

            actual_sha = hasher.hexdigest().lower()
            if expected_sha and actual_sha != expected_sha:
                raise RuntimeError(
                    f"SHA-256 校验不匹配（期望 {expected_sha[:12]}，实际 {actual_sha[:12]}），已拦截损坏文件。"
                )

            os.replace(tmp, dest)
            _remember_mirror(url)
            get_logger().info(
                "Downloaded store skin %s (%d bytes) via %s (sha256 verified)",
                item.slug,
                downloaded,
                label,
            )
            return dest
        except DownloadCancelledError:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise
        except Exception as exc:
            last_error = exc
            get_logger().warning("Skin download failed for %s via %s: %s", item.slug, url, exc)
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    raise RuntimeError(f"下载「{item.name}」失败，所有节点均不可用。（最后错误：{last_error}）")
