#!/usr/bin/env python3
"""Online skin catalog client with China mirror acceleration, failover, and SHA-256 verification."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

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

_USER_AGENT = "BazaarSkinManagerLite-Store/3.2.1"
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
    thumb_sha256: str = ""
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


def count_outdated_local_skins(
    catalog: StoreCatalog,
    local_hashes: dict[str, str],
) -> int:
    """Return how many locally imported skins have a newer version (different SHA-256) in *catalog*."""
    if not local_hashes or not catalog.items:
        return 0
    norm_local = {
        str(k).casefold(): str(v or "").strip().lower()
        for k, v in local_hashes.items()
    }
    outdated = 0
    for item in catalog.items:
        key = item.pack_id.casefold()
        if key not in norm_local:
            continue
        remote_sha = str(item.sha256 or "").strip().lower()
        local_sha = norm_local[key]
        if not remote_sha or local_sha != remote_sha:
            outdated += 1
    return outdated


def store_cache_dir() -> Path:
    d = data_root() / "cache" / "skin_store"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_thumbs_dir() -> Path:
    d = store_cache_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _validate_http_url(url: str) -> str:
    """Validate that *url* uses http(s) with a non-empty hostname (blocks file://, ftp://, etc.)."""
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() not in {"https", "http"} or not parsed.hostname:
        raise ValueError(f"不允许的下载地址协议或主机名：{text!r}")
    return text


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
                thumb_sha256=str(rec.get("thumb_sha256") or "").strip().lower(),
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
            safe_url = _validate_http_url(url)
            req = urllib.request.Request(
                safe_url,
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
    force_refresh: bool = False,
) -> Path | None:
    """Fetch and disk-cache a skin thumbnail JPEG, returning cached Path or None on failure.

    When ``item.thumb_sha256`` is provided, stale local cache files and stale CDN edge nodes
    (e.g. unpurged jsDelivr ``@main`` responses) are automatically bypassed until a matching
    thumbnail is fetched.
    """
    safe_slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in item.slug)
    dest = store_thumbs_dir() / f"{safe_slug}.jpg"
    expected_sha = item.thumb_sha256.strip().lower()

    if not force_refresh and dest.is_file() and dest.stat().st_size > 1024:
        if not expected_sha:
            return dest
        try:
            cached_sha = hashlib.sha256(dest.read_bytes()).hexdigest().lower()
            if cached_sha == expected_sha:
                return dest
        except OSError:
            pass

    raw_candidates: list[str] = []
    if item.thumb_url:
        raw_candidates.extend(build_candidate_download_urls(item.thumb_url, use_mirror=use_mirror))
    if item.thumb_fallback_url:
        raw_candidates.extend(build_candidate_download_urls(item.thumb_fallback_url, use_mirror=use_mirror))
    seen_urls: set[str] = set()
    candidates: list[str] = []
    for u in raw_candidates:
        if u not in seen_urls:
            seen_urls.add(u)
            candidates.append(u)

    fallback_data: bytes | None = None
    for url in candidates:
        try:
            safe_url = _validate_http_url(url)
            headers = {"User-Agent": _USER_AGENT}
            if force_refresh or expected_sha:
                headers["Cache-Control"] = "no-cache"
            req = urllib.request.Request(safe_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if len(data) < 512:
                continue
            if expected_sha:
                actual_sha = hashlib.sha256(data).hexdigest().lower()
                if actual_sha != expected_sha:
                    if fallback_data is None:
                        fallback_data = data
                    continue
            tmp = dest.with_name(f".{dest.name}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return dest
        except Exception:
            continue

    if fallback_data is not None:
        try:
            tmp = dest.with_name(f".{dest.name}.tmp")
            tmp.write_bytes(fallback_data)
            os.replace(tmp, dest)
            return dest
        except OSError:
            pass

    if dest.is_file() and dest.stat().st_size > 1024:
        return dest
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
    if not expected_sha and DEFAULT_SKIN_REPO.casefold() in item.download_url.casefold():
        raise ValueError(f"官方皮肤包「{item.display_name or item.slug}」缺少 SHA-256 校验值，已拒绝下载。")
    last_error: Exception | None = None

    for url in candidates:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("已取消下载。")
        safe_url = _validate_http_url(url)
        label = _source_label(safe_url)
        tmp = dest.with_name(f".{dest.name}.part")
        try:
            req = urllib.request.Request(safe_url, headers={"User-Agent": _USER_AGENT})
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
                "Downloaded store skin %s (%d bytes) via %s (%s)",
                item.slug,
                downloaded,
                label,
                "sha256 verified" if expected_sha else "no sha256",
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


class StoreDownloadManager:
    """Thread-safe persistent download queue that outlives SkinStoreDialog for background downloads."""

    def __init__(
        self,
        download_and_import_fn: Callable[..., Any],
        *,
        use_mirror_fn: Callable[[], bool] | None = None,
    ) -> None:
        self._download_and_import_fn = download_and_import_fn
        self._supports_preserve_kwarg = self._fn_accepts_kwarg(
            download_and_import_fn, "preserve_user_settings"
        )
        self._use_mirror_fn = use_mirror_fn or (lambda: True)
        self._lock = threading.Lock()
        self._queue: deque[tuple[StoreSkinItem, bool]] = deque()
        self._queued_ids: set[str] = set()
        self._active_item: StoreSkinItem | None = None
        self._active_cancel: threading.Event | None = None
        self._active_progress: tuple[int, int, float, str] | None = None
        self._running: bool = False
        self._subscribers: list[Callable[[tuple], None]] = []

    @staticmethod
    def _fn_accepts_kwarg(fn: Callable[..., Any], kwarg_name: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg_name:
                return True
        return False

    def subscribe(self, callback: Callable[[tuple], None]) -> None:
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[tuple], None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def _emit(self, event: tuple) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(event)
            except Exception:
                pass

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running or self._active_item is not None or bool(self._queue)

    @property
    def pending_count(self) -> int:
        with self._lock:
            return (1 if self._active_item is not None else 0) + len(self._queue)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running or self._active_item is not None or bool(self._queue),
                "active_item": self._active_item,
                "queued_ids": set(self._queued_ids),
                "queue_len": len(self._queue),
                "active_progress": self._active_progress,
            }

    def enqueue(
        self,
        item: StoreSkinItem,
        *,
        preserve_user_settings: bool = True,
    ) -> bool:
        with self._lock:
            if item.pack_id in self._queued_ids:
                return False
            if self._active_item is not None and self._active_item.pack_id == item.pack_id:
                return False
            self._queue.append((item, bool(preserve_user_settings)))
            self._queued_ids.add(item.pack_id)
            should_start = not self._running
            if should_start:
                self._running = True
        self._emit(("dl_queued", item.pack_id))
        if should_start:
            self._kick_next()
        return True

    def cancel_item(self, pack_id: str) -> bool:
        cancel_ev: threading.Event | None = None
        removed_queued = False
        with self._lock:
            if self._active_item is not None and self._active_item.pack_id == pack_id:
                cancel_ev = self._active_cancel
            elif pack_id in self._queued_ids:
                self._queued_ids.discard(pack_id)
                self._queue = deque((x, p) for x, p in self._queue if x.pack_id != pack_id)
                removed_queued = True
        if cancel_ev is not None:
            cancel_ev.set()
            return True
        if removed_queued:
            self._emit(("dl_queued_cancelled", pack_id))
            return True
        return False

    def cancel_all(self) -> None:
        with self._lock:
            removed_ids = list(self._queued_ids)
            self._queue.clear()
            self._queued_ids.clear()
            cancel_ev = self._active_cancel
        if cancel_ev is not None:
            cancel_ev.set()
        for pid in removed_ids:
            self._emit(("dl_queued_cancelled", pid))

    def _kick_next(self) -> None:
        with self._lock:
            if not self._queue:
                self._running = False
                self._active_item = None
                self._active_cancel = None
                self._active_progress = None
                has_next = False
                item = None
                preserve_settings = True
                cancel_ev = None
                remaining = 0
            else:
                item, preserve_settings = self._queue.popleft()
                self._queued_ids.discard(item.pack_id)
                self._running = True
                self._active_item = item
                cancel_ev = threading.Event()
                self._active_cancel = cancel_ev
                self._active_progress = (0, item.size, 0.0, "")
                remaining = len(self._queue)
                has_next = True

        if not has_next or item is None or cancel_ev is None:
            self._emit(("dl_idle",))
            return

        self._emit(("dl_started", item, remaining))
        use_mirror = bool(self._use_mirror_fn())

        def _worker() -> None:
            def _progress(done: int, total: int, bps: float, label: str) -> None:
                with self._lock:
                    if self._active_item is not None and self._active_item.pack_id == item.pack_id:
                        self._active_progress = (done, total, bps, label)
                self._emit(("dl_progress", item.pack_id, done, total, bps, label))

            status = "ok"
            err: str | None = None
            try:
                call_kwargs: dict[str, Any] = {
                    "use_mirror": use_mirror,
                    "progress_cb": _progress,
                    "cancel_event": cancel_ev,
                }
                if self._supports_preserve_kwarg:
                    call_kwargs["preserve_user_settings"] = preserve_settings
                self._download_and_import_fn(item, **call_kwargs)
            except DownloadCancelledError:
                status = "cancelled"
            except Exception as exc:
                get_logger().warning("Store download/import failed for %s: %s", item.slug, exc)
                status = "error"
                err = str(exc)

            with self._lock:
                self._active_item = None
                self._active_cancel = None
                self._active_progress = None
                has_more = bool(self._queue)

            self._emit(("dl_done", item, status, err, has_more))
            self._kick_next()

        threading.Thread(target=_worker, daemon=True).start()
