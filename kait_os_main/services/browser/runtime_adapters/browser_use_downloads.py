"""Controlled download acquisition after exact-target admission.

Own acquisition strategy, directory alignment, file observations and collection.
The adapter retains target/policy authority and browser-specific primitives.
Options are deliberately read at their original stages, not snapshotted before
awaits. Profile alignment persists; deadline may return an unsettled candidate.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import mimetypes
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote_to_bytes

logger = logging.getLogger(f"{__package__}.browser_use")
# Chromium writes a transfer to a temp name and renames it when it finishes. When that
# rename never happens the bytes are complete but the temp suffix hides the file from
# every suffix-filtered consumer. Measured 2026-12-07: a finished 2402550 B PNG sat in
# Downloads as ``<guid>.tmp`` while the collector reported "no download completed".
_DOWNLOAD_SETTLE_EXTENSIONS = (".crdownload", ".tmp", ".part")
# A temp file is promoted only after this many consecutive polls with an unchanged size,
# so a transfer that is still growing is never handed over truncated.
_DOWNLOAD_SETTLE_QUIESCENCE_POLLS = 5
_DOWNLOAD_MAGIC_SUFFIXES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"%PDF-", ".pdf"),
    (b"PK\x03\x04", ".zip"),
    (b"\x1f\x8b", ".gz"),
)


# Browser staging areas are not public files. In addition, strip active suffixes
# before handoff so later copies cannot restore an executable association.
_ACTIVE_CONTENT_SUFFIXES = frozenset({
    ".html", ".htm", ".xhtml", ".shtml", ".svg", ".svgz", ".mhtml", ".mht",
    ".xml", ".xsl", ".xslt",
})

#: Suffixes the host would treat as a program if the owner double-clicked the file.
#: KAIT still hands these over as data; the suffix is what must not survive.
_EXECUTABLE_SUFFIXES = frozenset({
    ".exe", ".msi", ".msp", ".bat", ".cmd", ".com", ".scr", ".pif", ".ps1",
    ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".lnk",
    ".jar", ".reg", ".cpl", ".dll", ".url", ".scf", ".command", ".sh", ".py", ".pyw",
    ".bash", ".app", ".desktop", ".appref-ms", ".msix", ".gadget", ".ps1xml", ".chm", ".msc",
})

#: Appended to a quarantined name. No browser or shell associates this suffix, so the
#: bytes stay readable while the file stops being active content or a program.
QUARANTINE_SUFFIX = ".download"


def quarantine_reason(path: Path) -> str | None:
    """Why this downloaded file must not keep its suffix, or None when it may."""
    suffix = Path(path.name.rstrip(' .')).suffix.lower()
    if suffix in _ACTIVE_CONTENT_SUFFIXES:
        return "active_content"
    if suffix in _EXECUTABLE_SUFFIXES:
        return "executable"
    return None


def quarantine_download(path: Path) -> tuple[Path, dict[str, object] | None]:
    """Rename a dangerous download to an inert name and describe what was done.

    The rename is the quarantine: the original name is kept in the result so the
    owner still knows what arrived, while the served path can no longer execute.
    A failed rename refuses handoff. The staging directory stays private.
    """
    reason = quarantine_reason(path)
    if reason is None:
        return path, None
    target = path.with_name(f"{path.name}{QUARANTINE_SUFFIX}")
    if target.exists():
        target = path.with_name(
            f"{path.stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{path.suffix}{QUARANTINE_SUFFIX}"
        )
    record: dict[str, object] = {
        "quarantined": True,
        "reason": reason,
        "original_filename": path.name,
        "served_as_active_content": False,
    }
    try:
        path.rename(target)
    except OSError as exc:
        raise PermissionError('browser_download_quarantine_failed') from exc
    record["quarantined_filename"] = target.name
    return target, record


class DownloadProfile(Protocol):
    downloads_path: object


@dataclass(frozen=True)
class DownloadRuntimePorts:
    evaluate_download_probe: Callable[[str], Awaitable[object]]
    click_download_point: Callable[[int, int, str], Awaitable[object]]
    configure_root_download_directory: Callable[[Path], Awaitable[object]]
    current_download_profile: Callable[[], DownloadProfile | None]
    read_reported_downloads: Callable[[], object]
    refresh_page_metadata: Callable[[], Awaitable[Mapping[str, object]]]
    # Evidence that the browser actually started a transfer: without it a timeout
    # cannot say whether repeating the click would download the file twice.
    download_marker: Callable[[], int]
    download_began_since: Callable[[int], bool | None]


@dataclass(frozen=True)
class DownloadOptionReads:
    """Narrow live option reads; no unrelated request keys enter acquisition."""

    filename: Callable[[Callable[[], object]], object]
    overwrite: Callable[[], object]
    button: Callable[[], str]
    data_result_timeout_ms: Callable[[], int]


def _normalize_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _sniff_download_suffix(path: Path) -> str | None:
    """Content-derived extension for a file whose name carries only a temp suffix."""
    try:
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        return None
    for magic, suffix in _DOWNLOAD_MAGIC_SUFFIXES:
        if head.startswith(magic):
            return suffix
    return None


def _promote_settled_download(path: Path) -> Path:
    """Give a finished-but-unrenamed temp file its real extension.

    The rename is the promotion: downstream consumers select files by suffix, so a
    complete transfer left as ``.tmp`` is indistinguishable from no download at all.
    """
    if path.suffix.lower() not in _DOWNLOAD_SETTLE_EXTENSIONS:
        return path
    suffix = _sniff_download_suffix(path)
    if suffix is None:
        return path
    target = path.with_suffix(suffix)
    if target.exists():
        target = path.with_name(f"{path.stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{suffix}")
    try:
        path.rename(target)
    except OSError:
        return path
    return target


def _iter_download_files(root: Path) -> dict[Path, tuple[int, int]]:
    if not root.exists():
        return {}
    files: dict[Path, tuple[int, int]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        # Temp names are observed, not skipped: the settle check in the wait loop and the
        # promotion on return decide whether they are finished. Skipping them here made a
        # completed transfer invisible to the collector.
        try:
            stat = path.stat()
        except OSError:
            continue
        files[path.resolve()] = (int(stat.st_size), int(stat.st_mtime_ns))
    return files


def _download_file_metadata(paths: set[Path]) -> dict[Path, tuple[int, int]]:
    metadata: dict[Path, tuple[int, int]] = {}
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        metadata[path] = (int(stat.st_size), int(stat.st_mtime_ns))
    return metadata


def _path_or_none(value: object) -> Path | None:
    if value in (None, ""):
        return None
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _safe_download_filename(value: object, *, default: str) -> str:
    raw = _normalize_text(value) or default
    raw = raw.replace("\\", "/").split("/")[-1]
    safe = "".join(ch if ch.isalnum() or ch in "._- ()[]" else "_" for ch in raw).strip(" .")
    return safe or default


def _decode_data_url_payload(url: object) -> tuple[bytes, str] | None:
    raw = _normalize_text(url)
    if raw is None or not raw.lower().startswith("data:") or "," not in raw:
        return None
    header, payload = raw.split(",", 1)
    mime_type = header[5:].split(";", 1)[0] or "application/octet-stream"
    try:
        if ";base64" in header.lower():
            data = base64.b64decode(payload, validate=False)
        else:
            data = unquote_to_bytes(payload)
    except (ValueError, binascii.Error):
        return None
    return data, mime_type


def _reported_download_paths(read_reported_downloads: Callable[[], object]) -> set[Path]:
    downloaded_files = read_reported_downloads()
    if callable(downloaded_files):
        try:
            downloaded_files = downloaded_files()
        except Exception:
            downloaded_files = None
    if not isinstance(downloaded_files, (list, tuple, set)):
        return set()
    resolved: set[Path] = set()
    for item in downloaded_files:
        path = _path_or_none(item)
        # A path the runtime reports as a downloaded file is completion evidence, so a
        # temp suffix on it must not be discarded as "still downloading".
        if path is None:
            continue
        try:
            if path.is_file():
                resolved.add(path)
        except OSError:
            continue
    return resolved


def _latest_reported_download(
    read_reported_downloads: Callable[[], object],
    before: dict[Path, tuple[int, int]],
) -> Path | None:
    candidates: list[Path] = []
    for path in _reported_download_paths(read_reported_downloads):
        try:
            stat = path.stat()
        except OSError:
            continue
        if before.get(path) != (int(stat.st_size), int(stat.st_mtime_ns)):
            candidates.append(path)
    if not candidates:
        return None

    def _mtime(path: Path) -> int:
        try:
            return int(path.stat().st_mtime_ns)
        except OSError:
            return 0

    return max(candidates, key=_mtime)


async def wait_for_download_file(
    read_reported_downloads: Callable[[], object],
    root: Path,
    before: dict[Path, tuple[int, int]],
    before_browser_downloads: dict[Path, tuple[int, int]],
    *,
    timeout_ms: int,
) -> Path | None:
    deadline = asyncio.get_event_loop().time() + max(timeout_ms, 1) / 1000.0
    last_candidate: Path | None = None
    last_size: int | None = None
    stable_count = 0
    while asyncio.get_event_loop().time() <= deadline:
        files = _iter_download_files(root)
        candidates = [path for path, metadata in files.items() if before.get(path) != metadata]
        browser_candidate = _latest_reported_download(read_reported_downloads, before_browser_downloads)
        if browser_candidate is not None and browser_candidate not in candidates:
            try:
                candidates.append(browser_candidate.resolve())
            except OSError:
                pass
        if candidates:
            def _mtime(path: Path) -> int:
                try:
                    return int(path.stat().st_mtime_ns)
                except OSError:
                    return 0

            candidate = max(candidates, key=_mtime)
            try:
                size = int(candidate.stat().st_size)
            except OSError:
                size = -1
            if candidate == last_candidate and size == last_size and size >= 0:
                stable_count += 1
            else:
                stable_count = 0
            last_candidate = candidate
            last_size = size
            settling = candidate.suffix.lower() in _DOWNLOAD_SETTLE_EXTENSIONS
            required_stable = _DOWNLOAD_SETTLE_QUIESCENCE_POLLS if settling else 1
            if stable_count >= required_stable or candidate in _reported_download_paths(read_reported_downloads):
                return _promote_settled_download(candidate)
        await asyncio.sleep(0.2)
    return last_candidate


async def _materialize_data_url_download(
    *,
    x: float,
    y: float,
    downloads_dir: Path,
    runtime: DownloadRuntimePorts,
    options: DownloadOptionReads,
) -> dict[str, object] | None:
    probe = await runtime.evaluate_download_probe(
        (
            "(() => {"
            f"const x = {json.dumps(float(x))};"
            f"const y = {json.dumps(float(y))};"
            "const root = document.elementFromPoint(x, y);"
            "const el = root && root.closest ? root.closest('a[href],area[href]') : null;"
            "if (!(el instanceof Element)) return { ok: false, reason: 'no_link_at_point' };"
            "const href = String(el.getAttribute('href') || '');"
            "if (!href.toLowerCase().startsWith('data:')) return { ok: false, reason: 'not_data_url', href };"
            "return { ok: true, href, download: el.getAttribute('download') || null, text: (el.innerText || el.textContent || '').trim() || null };"
            "})();"
        ),
    )
    if not isinstance(probe, dict) or probe.get("ok") is not True:
        return None
    decoded = _decode_data_url_payload(probe.get("href"))
    if decoded is None:
        return None
    data, mime_type = decoded
    default_suffix = mimetypes.guess_extension(mime_type.split(";", 1)[0]) or ".download"
    default_name = f"browser-download-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}{default_suffix}"
    filename = _safe_download_filename(
        options.filename(lambda: probe.get("download")),
        default=default_name,
    )
    if "." not in Path(filename).name and default_suffix:
        filename += default_suffix
    downloads_dir.mkdir(parents=True, exist_ok=True)
    target = downloads_dir / filename
    if target.exists() and not bool(options.overwrite()):
        target = target.with_name(f"{target.stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{target.suffix}")
    if target.is_symlink() or not target.resolve().is_relative_to(downloads_dir.resolve()):
        raise PermissionError('browser_download_outside_staging')
    with target.open('xb') as stream:
        stream.write(data)
    target, quarantine = quarantine_download(target)
    if quarantine:
        mime_type = 'application/octet-stream'
    return {
        "success": True,
        **({"quarantine": quarantine} if quarantine else {}),
        "path": str(target),
        "local_path": str(target),
        "filename": target.name,
        "suggested_filename": target.name,
        "original_filename": _normalize_text(probe.get("download")) or target.name,
        "mime_type": mime_type,
        "byte_size": target.stat().st_size,
        "download": {
            "path": str(target),
            "filename": target.name,
            "suggested_filename": target.name,
            "original_filename": _normalize_text(probe.get("download")) or target.name,
            "downloads_dir": str(downloads_dir),
            "timeout_ms": options.data_result_timeout_ms(),
            "source": "data_url_anchor",
        },
        "source": "data_url_anchor",
    }


async def acquire_download(
    *, x: float, y: float, downloads_dir: Path, timeout_ms: int,
    direct_cdp: bool, runtime: DownloadRuntimePorts, options: DownloadOptionReads,
) -> dict[str, object]:
    data_url_download = None
    if direct_cdp:
        data_url_download = await _materialize_data_url_download(
            x=float(x),
            y=float(y),
            downloads_dir=downloads_dir,
            runtime=runtime,
            options=options,
        )
    if data_url_download is not None:
        state = await runtime.refresh_page_metadata()
        return {
            **data_url_download,
            "url": state.get("current_url"),
            "title": state.get("current_title"),
        }
    profile = runtime.current_download_profile()
    original_profile_downloads_dir = None
    try:
        if profile is not None:
            original_profile_downloads_dir = _path_or_none(getattr(profile, "downloads_path", None))
            # Browser-Use BrowserProfile has a default temp downloads_path. If KAIT only
            # watches its own per-session dir while the browser/profile still points at
            # Browser-Use's temp dir, the click and HTTP request can succeed but collection
            # times out. For this controlled capture operation, make Browser-Use's owner
            # path and KAIT's collector path the same path.
            profile.downloads_path = downloads_dir
    except Exception:
        logger.warning(
            "Browser download profile path could not be aligned with the collector",
            exc_info=True,
        )
    try:
        await runtime.configure_root_download_directory(downloads_dir)
    except Exception:
        # Browser-Use may already have configured download behavior. The filesystem and
        # BrowserSession.downloaded_files wait below are still bounded by timeout_ms.
        logger.debug("Browser CDP download behavior setup failed; using bounded fallback", exc_info=True)
    before = _iter_download_files(downloads_dir)
    before_browser_downloads = _download_file_metadata(_reported_download_paths(runtime.read_reported_downloads))
    download_marker = runtime.download_marker()
    await runtime.click_download_point(int(round(float(x))), int(round(float(y))), options.button())
    downloaded = await wait_for_download_file(
        runtime.read_reported_downloads,
        downloads_dir,
        before,
        before_browser_downloads,
        timeout_ms=timeout_ms,
    )
    if downloaded is None:
        # The click already reached the page, so this is never a safe retry: repeating it
        # downloads the file twice when the transfer was only slow.
        began = runtime.download_began_since(download_marker)
        return {
            "success": False,
            "error_code": "browser_asset_download_timeout",
            "error": f"No download completed within {timeout_ms}ms",
            "downloads_dir": str(downloads_dir),
            "browser_profile_downloads_dir": str(_path_or_none(getattr(profile, "downloads_path", None))) if profile is not None else None,
            "previous_browser_profile_downloads_dir": str(original_profile_downloads_dir) if original_profile_downloads_dir else None,
            "side_effect_started": True,
            "download_started": began,
            "recovery": {
                "safe_retry": False,
                "next_action": "do_not_repeat_click" if began else "browser.snapshot_then_download",
                "hint": (
                    "The browser started this download but it did not finish in time. Clicking again "
                    "downloads it a second time; if the file is large, repeat once with a larger "
                    "download_timeout_ms instead."
                ) if began else (
                    "The click was delivered but the browser never started a download: it may have "
                    "missed the link. Take a fresh snapshot and download with the new ref."
                    if began is False else
                    "The click was delivered and it is unknown whether a download started. Check the "
                    "page and the download folder before clicking again."
                ),
            },
        }
    state = await runtime.refresh_page_metadata()
    # Never rename or import a credential or an executable outside staging just
    # because an adapter reported a path. A documented fallback exists for
    # ordinary completed files reported by browser-use in its own temp dir.
    from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source

    if is_sensitive_upload_source(downloaded) or (
        quarantine_reason(downloaded) and not downloaded.resolve().is_relative_to(downloads_dir.resolve())
    ):
        raise PermissionError('browser_download_unsafe_source')
    downloaded, quarantine = quarantine_download(downloaded)
    return {
        "success": True,
        **({"quarantine": quarantine} if quarantine else {}),
        "path": str(downloaded),
        "local_path": str(downloaded),
        "filename": downloaded.name,
        "suggested_filename": downloaded.name,
        "original_filename": quarantine.get("original_filename") if quarantine else downloaded.name,
        "mime_type": mimetypes.guess_type(str(downloaded))[0] or "application/octet-stream",
        "byte_size": downloaded.stat().st_size,
        "download": {
            "path": str(downloaded),
            "filename": downloaded.name,
            "suggested_filename": downloaded.name,
            "original_filename": quarantine.get("original_filename") if quarantine else downloaded.name,
            "downloads_dir": str(downloads_dir),
            "timeout_ms": timeout_ms,
            **({"quarantine": quarantine} if quarantine else {}),
        },
        "url": state.get("current_url"),
        "title": state.get("current_title"),
    }
