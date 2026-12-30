from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from kait_os_main.core.config import Config
from kait_os_main.tools.handlers.browser.manager import browser

from .namespace import get_app_storage_namespace
from .registry import _get_artifact, _get_artifact_version, _get_version_count
from .tools import _app_error, _validate_app_id, _validate_version

_DEFAULT_WIDTH = 1200
_DEFAULT_HEIGHT = 800
_DEFAULT_DEVICE_SCALE_FACTOR = 1.0
_DEFAULT_CAPTURE_TIMEOUT_MS = 30_000
_DEFAULT_RENDER_TIMEOUT_MS = 15_000
_DEFAULT_SETTLE_TIME_MS = 1_000
_MAX_SETTLE_TIME_MS = 60_000
_MAX_VIEWPORT_DIMENSION = 4096
_CAPTURE_DESCRIPTOR_TTL_SECONDS = 120
_CAPTURE_SESSION_IDLE_TTL_SECONDS = 15 * 60
_MAX_CAPTURE_SESSION_CACHE_SIZE = 8
_CAPTURE_QUERY_PARAM = "kait_capture"
_CAPTURE_ROUTE_PARAM = "kait_capture_surface"
_CAPTURE_DESCRIPTOR_FIELDS = frozenset(
    {
        "namespace",
        "app_id",
        "version",
        "requested_width",
        "requested_height",
        "full_page",
        "issued_at",
        "expires_at",
    }
)


@dataclass
class _CaptureBrowserSession:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    browser_session_id: str | None = None
    version: int | None = None
    descriptor_identity: tuple[int, int, int, bool] | None = None
    last_used_monotonic: float = field(default_factory=time.monotonic)
    context: dict[str, Any] = field(default_factory=dict)
    users: int = 0


_CAPTURE_BROWSER_SESSIONS: dict[str, _CaptureBrowserSession] = {}
_CAPTURE_BROWSER_SESSIONS_LOCK = asyncio.Lock()


def _urlsafe_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _urlsafe_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(f"{value}{padding}")


def _capture_signature(payload_b64: str) -> str:
    digest = hmac.new(
        str(Config.SECRET_KEY).encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return _urlsafe_encode(digest)


def encode_capture_descriptor(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = _urlsafe_encode(canonical)
    return f"{payload_b64}.{_capture_signature(payload_b64)}"


def decode_capture_descriptor(token: str) -> dict[str, Any]:
    payload_b64, separator, signature = str(token or "").partition(".")
    if not separator or not payload_b64 or not signature:
        raise ValueError("Invalid capture descriptor.")
    if not hmac.compare_digest(signature, _capture_signature(payload_b64)):
        raise ValueError("Invalid capture descriptor signature.")
    try:
        payload = json.loads(_urlsafe_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid capture descriptor payload.") from exc
    if not isinstance(payload, dict) or set(payload) != _CAPTURE_DESCRIPTOR_FIELDS:
        raise ValueError("Invalid capture descriptor payload.")
    expires_at = payload.get("expires_at")
    issued_at = payload.get("issued_at")
    if not isinstance(expires_at, (int, float)) or not isinstance(issued_at, (int, float)):
        raise ValueError("Invalid capture descriptor lifetime.")
    now = time.time()
    if float(expires_at) < now:
        raise ValueError("Capture descriptor expired.")
    if float(issued_at) > now + 30 or float(expires_at) - float(issued_at) > _CAPTURE_DESCRIPTOR_TTL_SECONDS:
        raise ValueError("Invalid capture descriptor lifetime.")
    return payload


def _positive_int(value: Any, *, default: int, field: str, maximum: int) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return default, None
    if isinstance(value, bool):
        return None, _app_error(
            code=f"INVALID_{field.upper()}", message=f"{field} must be an integer between 1 and {maximum}."
        )
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, _app_error(
            code=f"INVALID_{field.upper()}", message=f"{field} must be an integer between 1 and {maximum}."
        )
    if parsed < 1 or parsed > maximum:
        return None, _app_error(code=f"INVALID_{field.upper()}", message=f"{field} must be between 1 and {maximum}.")
    return parsed, None


def _device_scale_factor(value: Any) -> tuple[float | None, dict[str, Any] | None]:
    if value is None:
        return _DEFAULT_DEVICE_SCALE_FACTOR, None
    if isinstance(value, bool):
        return None, _app_error(
            code="INVALID_DEVICE_SCALE_FACTOR", message="device_scale_factor must be between 0.5 and 3.0."
        )
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None, _app_error(
            code="INVALID_DEVICE_SCALE_FACTOR", message="device_scale_factor must be between 0.5 and 3.0."
        )
    if parsed < 0.5 or parsed > 3.0:
        return None, _app_error(
            code="INVALID_DEVICE_SCALE_FACTOR", message="device_scale_factor must be between 0.5 and 3.0."
        )
    return parsed, None


def _capture_timeout(value: Any) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return _DEFAULT_CAPTURE_TIMEOUT_MS, None
    if isinstance(value, bool):
        return None, _app_error(code="INVALID_TIMEOUT_MS", message="timeout_ms must be a positive integer.")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, _app_error(code="INVALID_TIMEOUT_MS", message="timeout_ms must be a positive integer.")
    if parsed < 1:
        return None, _app_error(code="INVALID_TIMEOUT_MS", message="timeout_ms must be a positive integer.")
    return parsed, None


def _settle_time(value: Any) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return _DEFAULT_SETTLE_TIME_MS, None
    if isinstance(value, bool):
        return None, _app_error(
            code="INVALID_SETTLE_TIME_MS",
            message=f"settle_time_ms must be an integer between 0 and {_MAX_SETTLE_TIME_MS}.",
        )
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, _app_error(
            code="INVALID_SETTLE_TIME_MS",
            message=f"settle_time_ms must be an integer between 0 and {_MAX_SETTLE_TIME_MS}.",
        )
    if parsed < 0 or parsed > _MAX_SETTLE_TIME_MS:
        return None, _app_error(
            code="INVALID_SETTLE_TIME_MS",
            message=f"settle_time_ms must be between 0 and {_MAX_SETTLE_TIME_MS}.",
        )
    return parsed, None


def _bool_value(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    return bool(value)


def _capture_surface_base_url() -> str:
    configured = str(os.getenv("KAIT_UI_APP_CAPTURE_BASE_URL") or "").strip()
    if configured:
        return configured.rstrip("/")
    environment = str(os.getenv("ENVIRONMENT") or Config.ENVIRONMENT or "development").strip().lower()
    if environment == "development":
        return str(os.getenv("KAIT_STUDIO_DEV_URL") or "http://127.0.0.1:3001").rstrip("/")
    host = str(os.getenv("KAIT_BACKEND_PUBLIC_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("PORT") or Config.PORT)
    return f"http://{host}:{port}"


def _snapshot_payload(
    *, namespace: str, app_id: str, version: int | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    current = _get_artifact(namespace, app_id)
    if not isinstance(current, dict):
        return None, _app_error(app_id=app_id, code="APP_NOT_FOUND", message=f"App '{app_id}' not found.")

    current_version = _get_version_count(namespace, app_id)
    resolved_version = current_version if version is None else version
    snapshot = (
        current if resolved_version == current_version else _get_artifact_version(namespace, app_id, resolved_version)
    )
    if not isinstance(snapshot, dict):
        return None, _app_error(
            app_id=app_id,
            code="VERSION_NOT_FOUND",
            message=f"Version {resolved_version} not found. App has versions 1-{current_version}.",
        )

    return {
        "namespace": namespace,
        "app_id": app_id,
        "version": int(resolved_version),
        "current_version": int(current_version),
        "type": str(snapshot.get("artifact_type") or "html"),
        "title": str(snapshot.get("title") or app_id),
        "code": str(snapshot.get("content") or ""),
        "styles": str(snapshot.get("styles") or ""),
        "language": str(snapshot.get("language") or "javascript"),
        "persisted_at": snapshot.get("_persisted_at") or snapshot.get("updated_at"),
        "viewport_id": snapshot.get("viewport_id"),
    }, None


def _resolve_snapshot(
    *,
    app_id: str,
    version: Any,
    context: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error:
        return None, app_id_error
    resolved_version: int | None = None
    if version is not None:
        resolved_version, version_error = _validate_version(version)
        if version_error:
            version_error["app_id"] = validated_app_id
            return None, version_error
    return _snapshot_payload(
        namespace=get_app_storage_namespace(context),
        app_id=str(validated_app_id),
        version=resolved_version,
    )


def resolve_capture_descriptor_snapshot(token: str) -> dict[str, Any]:
    descriptor = decode_capture_descriptor(token)
    namespace = descriptor.get("namespace")
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("Invalid capture descriptor namespace.")
    app_id, app_id_error = _validate_app_id(descriptor.get("app_id"))
    if app_id_error or app_id is None:
        raise ValueError("Invalid capture descriptor app_id.")
    version, version_error = _validate_version(descriptor.get("version"))
    if version_error or version is None:
        raise ValueError("Invalid capture descriptor version.")
    snapshot, snapshot_error = _snapshot_payload(namespace=namespace, app_id=app_id, version=version)
    if snapshot_error or snapshot is None:
        code = str((snapshot_error or {}).get("error_code") or "CAPTURE_SNAPSHOT_NOT_FOUND")
        raise LookupError(code)
    return {key: value for key, value in snapshot.items() if key != "namespace"} | {
        "requested_viewport": {
            "width": int(descriptor["requested_width"]),
            "height": int(descriptor["requested_height"]),
            "full_page": bool(descriptor["full_page"]),
        }
    }


def _build_capture_url(snapshot: dict[str, Any], *, width: int, height: int, full_page: bool) -> str:
    now = int(time.time())
    descriptor = encode_capture_descriptor(
        {
            "namespace": snapshot["namespace"],
            "app_id": snapshot["app_id"],
            "version": snapshot["version"],
            "requested_width": width,
            "requested_height": height,
            "full_page": full_page,
            "issued_at": now,
            "expires_at": now + _CAPTURE_DESCRIPTOR_TTL_SECONDS,
        }
    )
    query = urlencode({_CAPTURE_ROUTE_PARAM: "1", _CAPTURE_QUERY_PARAM: descriptor})
    return f"{_capture_surface_base_url()}/?{query}"


def _browser_error_text(payload: dict[str, Any], fallback: str) -> str:
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if message not in (None, ""):
            return str(message)
    if error not in (None, ""):
        return str(error)
    result = payload.get("result")
    if isinstance(result, dict):
        nested = result.get("error")
        if isinstance(nested, dict) and nested.get("message") not in (None, ""):
            return str(nested["message"])
        if nested not in (None, ""):
            return str(nested)
    return fallback


def _capture_error(
    *,
    app_id: str | None,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if details:
        error["details"] = details
    payload: dict[str, Any] = {
        "success": False,
        "status": "error",
        "error": error,
    }
    if app_id is not None:
        payload["app_id"] = app_id
    return payload


def _canonical_capture_error(
    payload: dict[str, Any],
    *,
    app_id: str | None = None,
    fallback_code: str = "CAPTURE_FAILED",
    fallback_message: str = "UI App screenshot capture failed.",
) -> dict[str, Any]:
    nested = payload.get("error")
    if isinstance(nested, dict):
        code = str(nested.get("code") or nested.get("error_code") or fallback_code)
        message = str(nested.get("message") or nested.get("error_message") or fallback_message)
        retryable = bool(nested.get("retryable", nested.get("retriable", False)))
        details = nested.get("details") if isinstance(nested.get("details"), dict) else None
    else:
        code = str(payload.get("error_code") or fallback_code)
        message = str(payload.get("error_message") or nested or fallback_message)
        retryable = bool(payload.get("retryable", payload.get("retriable", False)))
        details = payload.get("details") if isinstance(payload.get("details"), dict) else None
    return _capture_error(
        app_id=app_id or (str(payload.get("app_id")) if payload.get("app_id") not in (None, "") else None),
        code=code,
        message=message,
        retryable=retryable,
        details=details,
    )


def _browser_action_payload(response: dict[str, Any]) -> dict[str, Any]:
    value: Any = response.get("result")
    if not isinstance(value, dict):
        return {}
    if isinstance(value.get("payload"), dict):
        value = value["payload"]
    if isinstance(value, dict) and set(value) <= {"result"} and isinstance(value.get("result"), dict):
        value = value["result"]
    return dict(value) if isinstance(value, dict) else {}


def _browser_session_id(opened: dict[str, Any]) -> str | None:
    for key in ("browser_session_id", "session_id"):
        value = opened.get(key)
        if value not in (None, ""):
            return str(value)
    browser_session = opened.get("browser_session")
    if isinstance(browser_session, dict):
        for key in ("browser_session_id", "session_id"):
            value = browser_session.get(key)
            if value not in (None, ""):
                return str(value)
    return None


def _capture_ready_script(*, app_id: str, version: int, timeout_ms: int, settle_time_ms: int, full_page: bool) -> str:
    return f"""async () => {{
  const deadline = Date.now() + {timeout_ms};
  while (Date.now() < deadline) {{
    const root = document.querySelector('[data-kait-app-capture-root="true"]');
    const state = String(root?.getAttribute('data-kait-capture-state') || '');
    if (state === 'error') {{
      throw new Error(root?.getAttribute('data-kait-capture-error') || 'UI App capture surface failed to render.');
    }}
    if (state === 'ready' && root?.getAttribute('data-kait-app-id') === {json.dumps(app_id)} && Number(root?.getAttribute('data-kait-app-version')) === {version}) {{
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      if (document.fonts?.ready) await document.fonts.ready;
      const images = Array.from(document.images || []);
      await Promise.all(images.map((image) => image.complete ? Promise.resolve() : new Promise((resolve) => {{ image.addEventListener('load', resolve, {{ once: true }}); image.addEventListener('error', resolve, {{ once: true }}); }})));
      if ({settle_time_ms} > 0) await new Promise((resolve) => setTimeout(resolve, {settle_time_ms}));
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const preview = document.querySelector('[data-kait-app-capture-preview="true"]');
      const pageWidth = Math.max(document.documentElement.scrollWidth, document.body?.scrollWidth || 0, window.innerWidth);
      const pageHeight = Math.max(document.documentElement.scrollHeight, document.body?.scrollHeight || 0, window.innerHeight);
      return {{ ready: true, appId: {json.dumps(app_id)}, version: {version}, viewportWidth: window.innerWidth, viewportHeight: window.innerHeight, pageWidth, pageHeight, deviceScaleFactor: window.devicePixelRatio, preview: Boolean(preview), fullPage: {str(full_page).lower()}, settledForMs: {settle_time_ms} }};
    }}
    await new Promise((resolve) => setTimeout(resolve, 50));
  }}
  throw new Error('Timed out waiting for UI App capture surface readiness.');
}}"""


def _sanitize_image_content(content: Any) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return []
    sanitized: list[dict[str, Any]] = []
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "image_url":
            continue
        raw_image_url = item.get("image_url")
        if not isinstance(raw_image_url, dict):
            continue
        url = raw_image_url.get("url")
        if not isinstance(url, str) or not url:
            continue
        image_url: dict[str, Any] = {"url": url}
        detail = raw_image_url.get("detail")
        if detail in {"low", "auto", "high"}:
            image_url["detail"] = detail
        public_item: dict[str, Any] = {
            "type": "image_url",
            "image_url": image_url,
        }
        mime_type = item.get("mime_type")
        if isinstance(mime_type, str) and mime_type:
            public_item["mime_type"] = mime_type
        sanitized.append(public_item)
    return sanitized


def _normalize_screenshot_result(
    screenshot: dict[str, Any],
    *,
    snapshot: dict[str, Any],
    requested_width: int,
    requested_height: int,
    requested_device_scale_factor: float,
    full_page: bool,
    readiness: dict[str, Any],
    session_reused: bool,
) -> dict[str, Any]:
    result = screenshot.get("result") if isinstance(screenshot.get("result"), dict) else {}
    payload = result.get("payload") if isinstance(result.get("payload"), dict) else result
    raw_payload = dict(payload)
    content = _sanitize_image_content(screenshot.get("content"))
    coordinate_space = (
        raw_payload.get("coordinate_space") if isinstance(raw_payload.get("coordinate_space"), dict) else {}
    )
    actual_width = coordinate_space.get("viewport_width") or readiness.get("viewportWidth")
    actual_height = coordinate_space.get("viewport_height") or readiness.get("viewportHeight")
    actual_dsf = (
        coordinate_space.get("device_scale_factor")
        or readiness.get("deviceScaleFactor")
        or requested_device_scale_factor
    )
    public_result: dict[str, Any] = {
            "success": True,
            "status": "captured",
            "app_id": snapshot["app_id"],
            "version": snapshot["version"],
            "current_version": snapshot["current_version"],
            "type": snapshot["type"],
            "requested_viewport": {
                "width": requested_width,
                "height": requested_height,
                "device_scale_factor": requested_device_scale_factor,
                "full_page": full_page,
                "coordinate_space": "viewport_css_px",
            },
            "actual_viewport": {
                "width": int(actual_width) if actual_width not in (None, "") else None,
                "height": int(actual_height) if actual_height not in (None, "") else None,
                "device_scale_factor": float(actual_dsf) if actual_dsf not in (None, "") else None,
                "page_width": readiness.get("pageWidth"),
                "page_height": readiness.get("pageHeight"),
                "coordinate_space": "viewport_css_px",
            },
            "captured_image": {
                "width": raw_payload.get("width"),
                "height": raw_payload.get("height"),
                "coordinate_space": "image_px",
            },
            "full_page": full_page,
            "settle_time_ms": int(readiness.get("settledForMs") or 0),
            "capture_session_reused": session_reused,
            "capture_surface": "ui_app_sandbox",
            "pixel_source": "rendered_app_sandbox_only",
        }
    files_url = raw_payload.get("files_url")
    if isinstance(files_url, str) and files_url:
        public_result["files_url"] = files_url
    if content:
        public_result["content"] = content
    return public_result


class CaptureSessionCloseError(RuntimeError):
    code = "CAPTURE_SESSION_CLOSE_FAILED"

    def __init__(self, message: str, *, details: dict[str, object]) -> None:
        super().__init__(message)
        self.details = details

    def as_error(self) -> dict[str, object]:
        return {"code": self.code, "message": str(self), "retryable": True, "details": dict(self.details)}


async def _close_capture_browser_session(entry: _CaptureBrowserSession) -> None:
    browser_session_id = entry.browser_session_id
    entry.browser_session_id = None
    entry.version = None
    entry.descriptor_identity = None
    if browser_session_id is None:
        return
    try:
        result = await browser(
            action="close", session_id=browser_session_id, _context=dict(entry.context)
        )
    except Exception as exc:
        raise CaptureSessionCloseError(
            f"UI App capture browser session cleanup failed: {exc}",
            details={"browser_session_id": browser_session_id, "error_type": type(exc).__name__},
        ) from exc
    if not isinstance(result, dict) or not result.get("ok"):
        raise CaptureSessionCloseError(
            _browser_error_text(
                result if isinstance(result, dict) else {},
                "UI App capture browser session cleanup was not acknowledged.",
            ),
            details={"browser_session_id": browser_session_id},
        )


def _attach_capture_cleanup_error(
    payload: dict[str, object], cleanup_error: CaptureSessionCloseError
) -> dict[str, object]:
    error = dict(payload.get("error") or {})
    error["details"] = {**dict(error.get("details") or {}), "cleanup_error": cleanup_error.as_error()}
    payload["error"] = error
    return payload


async def _capture_failure_after_close(
    entry: _CaptureBrowserSession, *, app_id: str, code: str, message: str
) -> dict[str, object]:
    payload = _capture_error(app_id=app_id, code=code, message=message)
    try:
        await _close_capture_browser_session(entry)
    except CaptureSessionCloseError as cleanup_error:
        return _attach_capture_cleanup_error(payload, cleanup_error)
    return payload


async def _acquire_capture_browser_session(
    *,
    cache_key: str,
    context: dict[str, Any],
) -> tuple[_CaptureBrowserSession, list[_CaptureBrowserSession]]:
    now = time.monotonic()
    evicted: list[_CaptureBrowserSession] = []
    async with _CAPTURE_BROWSER_SESSIONS_LOCK:
        removable = [
            (key, entry)
            for key, entry in _CAPTURE_BROWSER_SESSIONS.items()
            if key != cache_key
            and entry.users == 0
            and not entry.lock.locked()
            and now - entry.last_used_monotonic >= _CAPTURE_SESSION_IDLE_TTL_SECONDS
        ]
        for key, entry in removable:
            _CAPTURE_BROWSER_SESSIONS.pop(key, None)
            evicted.append(entry)

        while (
            cache_key not in _CAPTURE_BROWSER_SESSIONS
            and len(_CAPTURE_BROWSER_SESSIONS) >= _MAX_CAPTURE_SESSION_CACHE_SIZE
        ):
            candidates = [
                (key, entry)
                for key, entry in _CAPTURE_BROWSER_SESSIONS.items()
                if key != cache_key and entry.users == 0 and not entry.lock.locked()
            ]
            if not candidates:
                break
            key, entry = min(candidates, key=lambda item: item[1].last_used_monotonic)
            _CAPTURE_BROWSER_SESSIONS.pop(key, None)
            evicted.append(entry)

        entry = _CAPTURE_BROWSER_SESSIONS.get(cache_key)
        if entry is None:
            entry = _CaptureBrowserSession(context=dict(context))
            _CAPTURE_BROWSER_SESSIONS[cache_key] = entry
        entry.users += 1
    return entry, evicted


async def _release_capture_browser_session(entry: _CaptureBrowserSession) -> None:
    async with _CAPTURE_BROWSER_SESSIONS_LOCK:
        entry.users = max(0, entry.users - 1)
        entry.last_used_monotonic = time.monotonic()



async def _discard_capture_browser_session(
    *,
    cache_key: str,
    entry: _CaptureBrowserSession,
) -> None:
    """Remove one exact cached entry and close its browser session."""
    async with _CAPTURE_BROWSER_SESSIONS_LOCK:
        if _CAPTURE_BROWSER_SESSIONS.get(cache_key) is entry:
            _CAPTURE_BROWSER_SESSIONS.pop(cache_key, None)
    await _close_capture_browser_session(entry)


async def close_capture_browser_session_for_app(
    *,
    namespace: str,
    app_id: str,
) -> None:
    cache_key = f"{namespace}::{app_id}"
    async with _CAPTURE_BROWSER_SESSIONS_LOCK:
        entry = _CAPTURE_BROWSER_SESSIONS.pop(cache_key, None)
    if entry is None:
        return
    async with entry.lock:
        await _close_capture_browser_session(entry)


def _reset_capture_session_cache_for_tests() -> None:
    _CAPTURE_BROWSER_SESSIONS.clear()


async def screenshot_app(
    app_id: str,
    version: int | None = None,
    width: int = _DEFAULT_WIDTH,
    height: int = _DEFAULT_HEIGHT,
    device_scale_factor: float = _DEFAULT_DEVICE_SCALE_FACTOR,
    full_page: bool = False,
    settle_time_ms: int = _DEFAULT_SETTLE_TIME_MS,
    timeout_ms: int = _DEFAULT_CAPTURE_TIMEOUT_MS,
    *,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    snapshot, snapshot_error = await asyncio.to_thread(
        _resolve_snapshot,
        app_id=app_id,
        version=version,
        context=_context,
    )
    if snapshot_error:
        return _canonical_capture_error(snapshot_error, app_id=app_id)
    assert snapshot is not None

    resolved_width, width_error = _positive_int(
        width, default=_DEFAULT_WIDTH, field="width", maximum=_MAX_VIEWPORT_DIMENSION
    )
    if width_error:
        width_error["app_id"] = snapshot["app_id"]
        return _canonical_capture_error(width_error, app_id=snapshot["app_id"])
    resolved_height, height_error = _positive_int(
        height, default=_DEFAULT_HEIGHT, field="height", maximum=_MAX_VIEWPORT_DIMENSION
    )
    if height_error:
        height_error["app_id"] = snapshot["app_id"]
        return _canonical_capture_error(height_error, app_id=snapshot["app_id"])
    resolved_dsf, dsf_error = _device_scale_factor(device_scale_factor)
    if dsf_error:
        dsf_error["app_id"] = snapshot["app_id"]
        return _canonical_capture_error(dsf_error, app_id=snapshot["app_id"])
    assert resolved_width is not None and resolved_height is not None and resolved_dsf is not None
    resolved_full_page = _bool_value(full_page, default=False)
    capture_timeout_ms, timeout_error = _capture_timeout(timeout_ms)
    if timeout_error:
        timeout_error["app_id"] = snapshot["app_id"]
        return _canonical_capture_error(timeout_error, app_id=snapshot["app_id"])
    resolved_settle_time_ms, settle_error = _settle_time(settle_time_ms)
    if settle_error:
        settle_error["app_id"] = snapshot["app_id"]
        return _canonical_capture_error(settle_error, app_id=snapshot["app_id"])
    assert capture_timeout_ms is not None and resolved_settle_time_ms is not None
    if resolved_settle_time_ms >= capture_timeout_ms:
        return _capture_error(
            app_id=snapshot["app_id"],
            code="INVALID_SETTLE_TIME_MS",
            message="settle_time_ms must be less than timeout_ms so the preview has time to become ready.",
        )
    render_timeout_ms = min(
        max(1, capture_timeout_ms - resolved_settle_time_ms),
        _DEFAULT_RENDER_TIMEOUT_MS,
    )
    capture_url = _build_capture_url(
        snapshot,
        width=resolved_width,
        height=resolved_height,
        full_page=resolved_full_page,
    )

    runtime_context = dict(_context or {})
    cache_key = f"{snapshot['namespace']}::{snapshot['app_id']}"
    entry, evicted_entries = await _acquire_capture_browser_session(
        cache_key=cache_key,
        context=runtime_context,
    )
    for evicted_entry in evicted_entries:
        try:
            await _close_capture_browser_session(evicted_entry)
        except CaptureSessionCloseError as cleanup_error:
            return _capture_error(
                app_id=snapshot["app_id"],
                code=cleanup_error.code,
                message=str(cleanup_error),
                retryable=True,
                details=cleanup_error.details,
            )

    try:
        async with asyncio.timeout(capture_timeout_ms / 1000), entry.lock:
            browser_session_id = entry.browser_session_id

            session_reused = browser_session_id is not None
            descriptor_identity = (
                int(snapshot["version"]),
                resolved_width,
                resolved_height,
                resolved_full_page,
            )
            if browser_session_id is not None and entry.descriptor_identity != descriptor_identity:
                navigated = await browser(
                    action="navigate",
                    session_id=browser_session_id,
                    url=capture_url,
                    options={"evidence": {"screenshot": "off"}},
                    timeout_ms=capture_timeout_ms,
                    _context=runtime_context,
                )
                if not navigated.get("ok"):
                    primary_error = _capture_error(
                        app_id=snapshot["app_id"],
                        code="CAPTURE_FAILED",
                        message=_browser_error_text(navigated, "Failed to refresh the cached UI App capture browser."),
                    )
                    try:
                        await _close_capture_browser_session(entry)
                    except CaptureSessionCloseError as cleanup_error:
                        return _attach_capture_cleanup_error(primary_error, cleanup_error)
                    browser_session_id = None

            if browser_session_id is None:
                opened = await browser(
                    action="open",
                    url=capture_url,
                    runtime="isolated",
                    headed=False,
                    timeout_ms=capture_timeout_ms,
                    _context=runtime_context,
                )
                if not opened.get("ok"):
                    return _capture_error(
                        app_id=snapshot["app_id"],
                        code="CAPTURE_FAILED",
                        message=_browser_error_text(opened, "Failed to start isolated UI App capture browser."),
                    )
                browser_session_id = _browser_session_id(opened)
                if browser_session_id is None:
                    return _capture_error(
                        app_id=snapshot["app_id"],
                        code="CAPTURE_FAILED",
                        message="Isolated UI App capture browser did not return a session identifier.",
                    )
                entry.browser_session_id = browser_session_id
                entry.context = runtime_context

                session_reused = False

            resized = await browser(
                action="act",
                session_id=browser_session_id,
                kind="resize",
                width=resolved_width,
                height=resolved_height,
                action_params={"device_scale_factor": resolved_dsf},
                timeout_ms=capture_timeout_ms,
                _context=runtime_context,
            )
            if not resized.get("ok"):
                error_code = (
                    "INVALID_DEVICE_SCALE_FACTOR" if resolved_dsf != _DEFAULT_DEVICE_SCALE_FACTOR else "CAPTURE_FAILED"
                )
                return await _capture_failure_after_close(
                    entry,
                    app_id=snapshot["app_id"],
                    code=error_code,
                    message=_browser_error_text(resized, "Failed to set UI App capture viewport and device scale factor."),
                )

            ready = await browser(
                action="evaluate",
                session_id=browser_session_id,
                fn=_capture_ready_script(
                    app_id=snapshot["app_id"],
                    version=int(snapshot["version"]),
                    timeout_ms=render_timeout_ms,
                    settle_time_ms=resolved_settle_time_ms,
                    full_page=resolved_full_page,
                ),
                timeout_ms=capture_timeout_ms,
                _context=runtime_context,
            )
            if not ready.get("ok"):
                return await _capture_failure_after_close(
                    entry,
                    app_id=snapshot["app_id"],
                    code="RENDER_TIMEOUT",
                    message=_browser_error_text(ready, "UI App capture surface did not become ready."),
                )
            readiness = _browser_action_payload(ready)

            screenshot = await browser(
                action="screenshot",
                session_id=browser_session_id,
                action_params={
                    "full_page": resolved_full_page,
                    "resize_to_coordinate_space": False,
                },
                timeout_ms=capture_timeout_ms,
                _context=runtime_context,
            )
            if not screenshot.get("ok"):
                return await _capture_failure_after_close(
                    entry,
                    app_id=snapshot["app_id"],
                    code="CAPTURE_FAILED",
                    message=_browser_error_text(screenshot, "Failed to capture UI App sandbox pixels."),
                )
            entry.version = int(snapshot["version"])
            entry.descriptor_identity = descriptor_identity
            entry.last_used_monotonic = time.monotonic()
            return _normalize_screenshot_result(
                screenshot,
                snapshot=snapshot,
                requested_width=resolved_width,
                requested_height=resolved_height,
                requested_device_scale_factor=resolved_dsf,
                full_page=resolved_full_page,
                readiness=readiness,
                session_reused=session_reused,
            )
    except asyncio.CancelledError as exc:
        cleanup_task = asyncio.create_task(_discard_capture_browser_session(cache_key=cache_key, entry=entry))
        try:
            await asyncio.shield(cleanup_task)
        except CaptureSessionCloseError as cleanup_error:
            exc.add_note(str(cleanup_error))
        raise
    except asyncio.TimeoutError:
        return await _capture_failure_after_close(
            entry,
            app_id=snapshot["app_id"],
            code="RENDER_TIMEOUT",
            message="Timed out while rendering the UI App capture surface.",
        )
    except Exception as exc:
        return await _capture_failure_after_close(
            entry,
            app_id=snapshot["app_id"],
            code="CAPTURE_FAILED",
            message=f"UI App screenshot capture failed: {exc}",
        )
    finally:
        await _release_capture_browser_session(entry)


__all__ = [
    "close_capture_browser_session_for_app",
    "decode_capture_descriptor",
    "encode_capture_descriptor",
    "resolve_capture_descriptor_snapshot",
    "screenshot_app",
]
