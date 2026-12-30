from __future__ import annotations

import base64
import io
import mimetypes
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionRequest,
    BrowserLimitValidationError,
    BrowserPolicyContract,
    BrowserSessionContract,
    resolve_browser_text_max_chars_from_params,
)
from kait_os_main.core.viewport.base import BaseViewportSession
from kait_os_main.modules.image_manager.services.storage import StorageService as ImageStorageService
from kait_os_main.services.assets import get_assets_service
from kait_os_main.services.assets.contracts import INTERNAL_SOURCE_KIND_LOCAL_PATH
from kait_os_main.services.browser.asset_capture_scripts import (
    build_asset_point_probe_script,
    build_select_copy_to_asset_script,
)
from kait_os_main.services.browser.asset_capture_values import (
    BrowserAssetInternalParams,
    BrowserAssetPayload,
    BrowserAssetRecord,
    _bool_param,
    _data_url_mime_type,
    _decode_data_url,
    _default_capture_filename,
    _destination_from_params,
    _download_capture_params,
    _extension_for_mime_type,
    _filename_with_default_suffix,
    _float_value,
    _mime_type_for_path,
    _normalize_asset_register,
    _normalize_point,
    _normalize_region,
    _normalize_text,
    _public_asset_capture_params,
    _safe_filename,
    _url_source_kind,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_downloads import QUARANTINE_SUFFIX, quarantine_reason
from kait_os_main.services.browser.runtime_artifacts import _file_path_to_files_url, _screenshot_root
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_truncation import truncate_text_middle

_ASSET_CAPTURE_RUNTIME_KIND = "browser_asset_capture"
_CSS_URL_RE = re.compile(r"url\((?P<quote>['\"]?)(?P<url>.*?)(?P=quote)\)", re.IGNORECASE | re.DOTALL)


def _asset_capture_dir(session_id: str) -> Path:
    safe_session = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in str(session_id or "")).strip("-") or "browser-session"
    root = _screenshot_root().parent / "asset-captures" / safe_session
    root.mkdir(parents=True, exist_ok=True)
    return root


def _download_retry_recovery(download_result: BrowserAssetPayload | None = None) -> BrowserAssetRecord:
    runtime_recovery = (
        dict(download_result["recovery"])
        if isinstance(download_result, Mapping) and isinstance(download_result.get("recovery"), Mapping)
        else None
    )
    # The runtime observed what actually happened to this click (a transfer that started,
    # a runtime that cannot collect files at all). Its recovery replaces the generic
    # "take a fresh snapshot and retry" advice instead of being overwritten by it.
    recovery: BrowserAssetRecord = runtime_recovery if runtime_recovery is not None else {
        "safe_retry": True,
        "next_action": "browser.snapshot_then_download",
        "hint": (
            "First refresh the session with browser.snapshot and retry browser.download with the newly returned ref; "
            "snapshot refs/viewport points can go stale after scroll, navigation, or DOM changes. If x/y were copied "
            "from DOM/evaluate/getBoundingClientRect, retry with coordinate_space='dom_client' (top-level or inside "
            "point). Increase download_timeout_ms only after the target/ref freshness and coordinate space are confirmed."
        ),
        "refresh_ref_before_retry": True,
        "stale_ref_risk": "scroll/navigation/dom_change_can_stale_snapshot_ref_or_viewport_point",
        "retry_sequence": ["browser.snapshot", "browser.download"],
        "coordinate_space_hint": {
            "default": "browser_action_coordinate_space",
            "dom_client": "Use when x/y come from DOM APIs such as getBoundingClientRect or elementFromPoint.",
            "ai_browser_viewport_css_px": "Use/omit when x/y come from the browser tool screenshot or snapshot anchor coordinates in fixed mode.",
        },
    }
    if isinstance(download_result, Mapping):
        mapping = download_result.get("coordinate_mapping")
        if isinstance(mapping, Mapping):
            recovery["coordinate_mapping"] = dict(mapping)
        else:
            observed = {
                key: download_result.get(key)
                for key in ("x", "y", "input_x", "input_y", "coordinate_space", "input_coordinate_space")
                if download_result.get(key) is not None
            }
            if observed:
                recovery["coordinate_mapping"] = observed
        if runtime_recovery is None and _normalize_text(download_result.get("error_code")) == "browser_asset_download_timeout":
            # A click that already reached the page is never a safe retry, even when the
            # runtime did not say so: repeating it can download the same file twice.
            recovery["safe_retry"] = False
    return recovery


def _failure(
    kind: str,
    error_code: str,
    error: str,
    *,
    recovery: BrowserAssetRecord | None = None,
    side_effect_started: bool | None = None,
    extra: BrowserAssetRecord | None = None,
) -> BrowserAssetRecord:
    payload: BrowserAssetRecord = {
        "success": False,
        "ok": False,
        "kind": kind,
        "error_code": error_code,
        "error": error,
    }
    if side_effect_started is not None:
        payload["side_effect_started"] = side_effect_started
    if extra:
        payload.update(extra)
    if recovery:
        payload["recovery"] = recovery
    return payload


def _browser_session_payload(browser_session: BrowserSessionContract) -> BrowserAssetRecord:
    try:
        return browser_session.to_dict()
    except Exception:
        return {"browser_session_id": getattr(browser_session, "browser_session_id", None)}


def _session_owner_payload(session: BaseViewportSession, browser_session: BrowserSessionContract) -> BrowserAssetRecord:
    browser_payload = _browser_session_payload(browser_session)
    return {
        "browser_session_id": browser_payload.get("browser_session_id"),
        "surface_session_id": browser_payload.get("surface_session_id"),
        "viewport_id": browser_payload.get("viewport_id"),
        "runtime_mode": browser_payload.get("runtime_mode"),
        "attachment": browser_payload.get("attachment"),
        "owner_profile_id": getattr(session, "owner_profile_id", None) or browser_payload.get("semantic_owner_id"),
        "bound_ai_id": getattr(session, "bound_ai_id", None) or browser_payload.get("operator_ai_id"),
    }


def _build_provenance(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    method: str,
    params: BrowserAssetPayload,
    point: dict[str, float] | None,
    region: dict[str, float] | None,
    coordinate_space: BrowserAssetPayload | None,
    probe: BrowserAssetPayload | None = None,
    candidate: BrowserAssetPayload | None = None,
) -> BrowserAssetRecord:
    browser_payload = _browser_session_payload(browser_session)
    source_url = None
    source_title = None
    if isinstance(candidate, Mapping):
        source_url = _normalize_text(candidate.get("source_url") or candidate.get("url") or candidate.get("href"))
    if isinstance(probe, Mapping):
        source_url = source_url or _normalize_text(probe.get("url") or probe.get("current_url"))
        source_title = _normalize_text(probe.get("title") or probe.get("current_title"))
    if isinstance(coordinate_space, Mapping):
        source_url = source_url or _normalize_text(coordinate_space.get("current_url"))
        source_title = source_title or _normalize_text(coordinate_space.get("current_title"))
    source_url = source_url or _normalize_text(browser_payload.get("current_url"))
    source_title = source_title or _normalize_text(browser_payload.get("current_title"))
    return {
        "source_kind": "browser",
        "capture_method": method,
        **_session_owner_payload(session, browser_session),
        "url": source_url,
        "title": source_title,
        "point": point,
        "region": region,
        "coordinate_space": dict(coordinate_space or {}),
        "asset_register": _normalize_asset_register(params.get("asset_register")),
        "captured_at": datetime.now(UTC).isoformat(),
        "candidate": _compact_candidate(candidate) if isinstance(candidate, Mapping) else None,
    }


def _compact_candidate(candidate: BrowserAssetPayload | None) -> BrowserAssetRecord | None:
    if not isinstance(candidate, Mapping):
        return None
    compact: BrowserAssetRecord = {}
    for key in ("kind", "tag", "tagName", "mime_type", "download", "text", "role", "aria_label"):
        value = candidate.get(key)
        if value not in (None, ""):
            compact[key] = value
    for key in ("url", "href", "source_url"):
        value = candidate.get(key)
        if isinstance(value, str) and value:
            compact[key] = value[:500]
    rect = _normalize_region(candidate.get("rect") or candidate.get("bbox") or candidate.get("bounding_rect"))
    if rect is not None:
        compact["rect"] = rect
    return compact or None


def _coordinate_space_from_screenshot(screenshot_payload: BrowserAssetPayload, image_width: int, image_height: int) -> BrowserAssetRecord:
    raw = screenshot_payload.get("coordinate_space")
    coordinate_space = dict(raw) if isinstance(raw, Mapping) else {}
    width = _float_value(coordinate_space.get("viewport_width") or coordinate_space.get("width")) or float(image_width)
    height = _float_value(coordinate_space.get("viewport_height") or coordinate_space.get("height")) or float(image_height)
    coordinate_space.setdefault("coordinate_system", "viewport_css_px")
    coordinate_space.setdefault("unit", "css_px")
    coordinate_space.setdefault("origin", "top_left")
    coordinate_space["width"] = int(width)
    coordinate_space["height"] = int(height)
    coordinate_space["viewport_width"] = int(width)
    coordinate_space["viewport_height"] = int(height)
    coordinate_space["image_width"] = int(image_width)
    coordinate_space["image_height"] = int(image_height)
    coordinate_space["action_to_pixel_scale_x"] = float(coordinate_space.get("action_to_pixel_scale_x") or (float(image_width) / width if width else 1.0))
    coordinate_space["action_to_pixel_scale_y"] = float(coordinate_space.get("action_to_pixel_scale_y") or (float(image_height) / height if height else 1.0))
    coordinate_space["pixel_to_action_scale_x"] = float(coordinate_space.get("pixel_to_action_scale_x") or (width / float(image_width) if image_width else 1.0))
    coordinate_space["pixel_to_action_scale_y"] = float(coordinate_space.get("pixel_to_action_scale_y") or (height / float(image_height) if image_height else 1.0))
    coordinate_space["is_1_to_1"] = coordinate_space["action_to_pixel_scale_x"] == 1.0 and coordinate_space["action_to_pixel_scale_y"] == 1.0
    return coordinate_space


def _image_bytes_from_screenshot_payload(screenshot_payload: BrowserAssetPayload) -> tuple[bytes, str, Path | None]:
    for key in ("path", "saved", "local_path"):
        raw = screenshot_payload.get(key)
        if isinstance(raw, str) and raw.strip():
            path = Path(raw)
            if path.exists() and path.is_file():
                mime_type = str(screenshot_payload.get("mime_type") or mimetypes.guess_type(str(path))[0] or "image/png")
                return path.read_bytes(), mime_type, path
    for container_key in ("content", "output_segments"):
        items = screenshot_payload.get(container_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            image_url = item.get("image_url")
            url = image_url.get("url") if isinstance(image_url, Mapping) else None
            if isinstance(url, str) and url.startswith("data:"):
                decoded = _decode_data_url(url)
                if decoded is not None:
                    return decoded[0], decoded[1], None
    raise RuntimeError("Browser screenshot payload did not contain a readable image path or data URL")


def _crop_region_from_screenshot(
    *,
    screenshot_payload: BrowserAssetPayload,
    session_id: str,
    region: dict[str, float],
    filename: str | None = None,
) -> BrowserAssetRecord:
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - dependency contract failure
        raise RuntimeError("PIL/Pillow is required for browser asset screenshot crop") from exc

    image_bytes, source_mime_type, _source_path = _image_bytes_from_screenshot_payload(screenshot_payload)
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        image_width, image_height = image.size
        coordinate_space = _coordinate_space_from_screenshot(screenshot_payload, image_width, image_height)
        scale_x = float(coordinate_space.get("action_to_pixel_scale_x") or 1.0)
        scale_y = float(coordinate_space.get("action_to_pixel_scale_y") or 1.0)
        left = int(round(region["x"] * scale_x))
        top = int(round(region["y"] * scale_y))
        right = int(round((region["x"] + region["width"]) * scale_x))
        bottom = int(round((region["y"] + region["height"]) * scale_y))
        left = max(0, min(left, image_width))
        top = max(0, min(top, image_height))
        right = max(0, min(right, image_width))
        bottom = max(0, min(bottom, image_height))
        if right <= left or bottom <= top:
            raise ValueError("Crop region is outside the screenshot bounds")
        crop = image.crop((left, top, right, bottom))
        output = io.BytesIO()
        output_format = "PNG"
        mime_type = "image/png"
        crop.save(output, format=output_format)
        crop_bytes = output.getvalue()

    target_filename = _filename_with_default_suffix(
        filename,
        default_filename=_default_capture_filename("region", mime_type),
    )
    local_path = _asset_capture_dir(session_id) / target_filename
    if local_path.exists():
        stem = local_path.stem
        suffix = local_path.suffix or _extension_for_mime_type(mime_type)
        local_path = local_path.with_name(f"{stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{suffix}")
    local_path.write_bytes(crop_bytes)
    return {
        "local_path": str(local_path),
        "file_uri": local_path.resolve().as_uri(),
        "mime_type": mime_type,
        "byte_size": len(crop_bytes),
        "width": int(right - left),
        "height": int(bottom - top),
        "pixel_region": {"x": left, "y": top, "width": int(right - left), "height": int(bottom - top)},
        "coordinate_space": coordinate_space,
    }


async def _materialize_source(
    *,
    source_kind: str,
    source_value: str,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    default_filename: str,
) -> BrowserAssetRecord:
    destination = _destination_from_params(params, default_filename=default_filename)
    if Path(default_filename).suffix.lower() == QUARANTINE_SUFFIX:
        raise PermissionError('browser_asset_quarantined')
    if quarantine_reason(Path(destination)):
        # Only a bounded, validated static vector can retain an active suffix.
        # No second network fetch: validate the exact immutable data URL.
        decoded = _decode_data_url(source_value) if source_kind == 'data_url' else None
        if (Path(destination).suffix.lower() != '.svg' or not decoded
                or decoded[1].lower() != 'image/svg+xml'):
            raise PermissionError('browser_asset_quarantined')
        from kait_os_main.modules.image_manager.services.storage_image_ops import validate_static_svg_bytes

        validate_static_svg_bytes(decoded[0])
    service = get_assets_service()
    return await service.materialize(
        {
            "action": "materialize",
            "source": {"kind": source_kind, "value": source_value},
            "destination": destination,
            "overwrite": bool(params.get("overwrite", False)),
        },
        context=context,
    )


async def _maybe_register_runtime_image(
    *,
    source_bytes: bytes | None,
    source_data_url: str | None,
    mime_type: str,
    params: BrowserAssetPayload,
    provenance: BrowserAssetPayload,
    user_id: str | None,
) -> BrowserAssetRecord | None:
    if not str(mime_type or "").lower().startswith("image/"):
        return None
    register = _normalize_asset_register(params.get("asset_register"))
    if register not in {"runtime_image", "both"}:
        return None
    data_bytes = source_bytes
    if data_bytes is None and source_data_url:
        decoded = _decode_data_url(source_data_url)
        if decoded is not None:
            data_bytes = decoded[0]
            mime_type = decoded[1]
    if data_bytes is None:
        return None
    b64_data = base64.b64encode(data_bytes).decode("utf-8")
    title = _normalize_text(params.get("asset_name") or params.get("filename") or params.get("name"))
    try:
        result = await ImageStorageService().save_base64_image(
            b64_data=b64_data,
            source=_ASSET_CAPTURE_RUNTIME_KIND,
            title=title,
            description=safe_json_dumps(dict(provenance), ensure_ascii=False),
            mime_type=mime_type,
            user_id=user_id,
        )
    except Exception as exc:  # optional registration must not invalidate workspace capture
        return {"success": False, "error": str(exc)}
    if isinstance(result, dict):
        return result
    return None


def _asset_result_payload(
    *,
    method: str,
    mime_type: str,
    filename: str,
    local_path: str | None,
    byte_size: int | None,
    workspace_result: BrowserAssetPayload | None,
    runtime_image: BrowserAssetPayload | None,
    output_url: str | None,
    extra: BrowserAssetPayload | None = None,
) -> BrowserAssetRecord:
    asset_payload: BrowserAssetRecord = {
        "method": method,
        "asset_kind": "image" if mime_type.startswith("image/") else "file",
        "mime_type": mime_type,
        "filename": filename,
    }
    if local_path:
        asset_payload["local_path"] = local_path
    if byte_size is not None:
        asset_payload["byte_size"] = int(byte_size)
    if isinstance(workspace_result, Mapping):
        workspace_asset = workspace_result.get("asset") if isinstance(workspace_result.get("asset"), Mapping) else {}
        materialized = workspace_result.get("materialized") if isinstance(workspace_result.get("materialized"), Mapping) else {}
        asset_payload["workspace"] = {**dict(workspace_asset), **dict(materialized)}
    if isinstance(runtime_image, Mapping):
        runtime_payload = dict(runtime_image)
        if runtime_payload.get("image_id") and not runtime_payload.get("url"):
            runtime_payload["url"] = f"/api/v1/image-search/assets/{runtime_payload['image_id']}"
        asset_payload["runtime_image"] = runtime_payload
    if output_url:
        asset_payload["url"] = output_url
    if extra:
        asset_payload.update(dict(extra))
    return asset_payload



def _candidate_is_download(candidate: BrowserAssetPayload | None) -> bool:
    if not isinstance(candidate, Mapping):
        return False
    kind = str(candidate.get("kind") or "").strip().lower()
    return kind in {"download_link", "download", "attachment"} or bool(candidate.get("download"))


async def _materialize_local_file_asset(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    kind: str,
    method: str,
    local_path: str | Path,
    mime_type: str | None = None,
    point: dict[str, float] | None = None,
    region: dict[str, float] | None = None,
    coordinate_space: BrowserAssetPayload | None = None,
    probe: BrowserAssetPayload | None = None,
    candidate: BrowserAssetPayload | None = None,
    text_content: str | None = None,
    extra_asset: BrowserAssetPayload | None = None,
    extra_result: BrowserAssetPayload | None = None,
    allow_workspace_registration_partial_success: bool = False,
) -> BrowserAssetRecord:
    path = Path(local_path)
    if not path.exists() or not path.is_file():
        return _failure(kind, "browser_asset_materialize_failed", f"Captured file does not exist: {path}")
    if method == 'browser_download' and (quarantine_reason(path) or path.suffix.lower() == QUARANTINE_SUFFIX):
        return _failure(kind, 'browser_asset_quarantined', 'Active download retained locally; automatic import disabled.',
                        recovery={'safe_retry': False}, side_effect_started=True)
    resolved_mime_type = mime_type or _mime_type_for_path(path)
    provenance = _build_provenance(
        session=session,
        browser_session=browser_session,
        method=method,
        params=params,
        point=point,
        region=region,
        coordinate_space=coordinate_space,
        probe=probe,
        candidate=candidate,
    )
    workspace_result = None
    workspace_registration_error: BrowserAssetRecord | None = None
    runtime_image = None
    register = _normalize_asset_register(params.get("asset_register"))
    if register in {"workspace", "both"}:
        try:
            workspace_result = await _materialize_source(
                source_kind=INTERNAL_SOURCE_KIND_LOCAL_PATH,
                source_value=str(path),
                params=params,
                context=context,
                default_filename=path.name,
            )
        except Exception as exc:
            if not allow_workspace_registration_partial_success:
                return _failure(kind, "browser_asset_materialize_failed", str(exc))
            workspace_registration_error = {
                "success": False,
                "ok": False,
                "status": "failed",
                "error_code": "browser_asset_materialize_failed",
                "error": str(exc),
            }
    if register in {"runtime_image", "both"} and resolved_mime_type.startswith("image/"):
        runtime_image = await _maybe_register_runtime_image(
            source_bytes=path.read_bytes(),
            source_data_url=None,
            mime_type=resolved_mime_type,
            params=params,
            provenance=provenance,
            user_id=str(session.user_id) if getattr(session, "user_id", None) else None,
        )
    workspace_asset = workspace_result.get("asset") if isinstance(workspace_result, Mapping) and isinstance(workspace_result.get("asset"), Mapping) else {}
    output_url = workspace_asset.get("canonical_url") if isinstance(workspace_asset, Mapping) else None
    if isinstance(runtime_image, Mapping) and not output_url:
        output_url = runtime_image.get("url")
    output_url = output_url or _file_path_to_files_url(path) or path.resolve().as_uri()
    asset = _asset_result_payload(
        method=method,
        mime_type=resolved_mime_type,
        filename=path.name,
        local_path=str(path),
        byte_size=path.stat().st_size,
        workspace_result=workspace_result,
        runtime_image=runtime_image,
        output_url=str(output_url) if output_url else None,
        extra=extra_asset,
    )
    result: BrowserAssetRecord = {
        "success": True,
        "ok": True,
        "kind": kind,
        "browser_session": _browser_session_payload(browser_session),
        "asset": asset,
        "source": provenance,
        "provenance": provenance,
        "output_segments": _output_segments_for_asset(
            url=str(output_url) if output_url else None,
            mime_type=resolved_mime_type,
            coordinate_space=coordinate_space,
        ),
    }
    if workspace_registration_error is not None:
        result["partial"] = True
        result["status"] = "collected_not_registered"
        result["workspace_registration"] = workspace_registration_error
    if text_content is not None:
        result["content_text"] = text_content
        result["text"] = text_content
        result["character_count"] = len(text_content)
    if extra_result:
        result.update(dict(extra_result))
    return result


def _text_capture_dir(session_id: str) -> Path:
    safe_session = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in str(session_id or "")).strip("-") or "browser-session"
    root = _screenshot_root().parent / "asset-captures" / safe_session / "text"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_text_capture_file(*, session_id: str, params: BrowserAssetPayload, text: str) -> tuple[Path, str]:
    requested_format = str(params.get("format") or params.get("text_format") or "txt").strip().lower()
    if requested_format in {"md", "markdown"}:
        suffix = ".md"
        mime_type = "text/markdown"
    else:
        suffix = ".txt"
        mime_type = "text/plain"
    default_name = _default_capture_filename("selection", mime_type).rsplit(".", 1)[0] + suffix
    filename = _safe_filename(_normalize_text(params.get("asset_name") or params.get("filename") or params.get("name")), default=default_name)
    if Path(filename).suffix.lower() not in {'.txt', '.md'}:
        filename += suffix
    local_path = _text_capture_dir(session_id) / filename
    if local_path.exists() and not bool(params.get("overwrite", False)):
        local_path = local_path.with_name(f"{local_path.stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{local_path.suffix}")
    local_path.write_text(text, encoding="utf-8")
    return local_path, mime_type


def _materialize_data_url_download(
    *,
    session_id: str,
    params: BrowserAssetPayload,
    probe: BrowserAssetPayload | None,
    candidate: BrowserAssetPayload | None,
) -> BrowserAssetRecord | None:
    sources = [candidate, probe]
    data_url = next(
        (
            value
            for source in sources
            if isinstance(source, Mapping)
            for key in ("href", "url", "source_url")
            if (value := _normalize_text(source.get(key))) and value.lower().startswith("data:")
        ),
        None,
    )
    if data_url is None:
        return None
    decoded = _decode_data_url(data_url)
    if decoded is None:
        return None
    data, mime_type = decoded
    suggested_name = next(
        (
            value
            for source in sources
            if isinstance(source, Mapping)
            for key in ("download", "filename", "name")
            if (value := _normalize_text(source.get(key)))
        ),
        None,
    )
    default_name = _default_capture_filename("download", mime_type)
    filename = _safe_filename(
        _normalize_text(params.get("asset_name") or params.get("filename") or params.get("name")) or suggested_name,
        default=default_name,
    )
    if not Path(filename).suffix:
        filename += _extension_for_mime_type(mime_type)
    if quarantine_reason(Path(filename)):
        filename += QUARANTINE_SUFFIX
        mime_type = 'application/octet-stream'
    local_path = _text_capture_dir(session_id) / filename
    if local_path.exists() and not _bool_param(params, "overwrite", False):
        local_path = local_path.with_name(f"{local_path.stem}-{datetime.now(UTC).strftime('%H%M%S%f')}{local_path.suffix}")
    with local_path.open('xb') as stream:
        stream.write(data)
    resolved_path = str(local_path.resolve())
    return {
        "success": True,
        "path": resolved_path,
        "local_path": resolved_path,
        "filename": local_path.name,
        "suggested_filename": suggested_name or local_path.name,
        "original_filename": suggested_name or local_path.name,
        "mime_type": mime_type,
        "byte_size": len(data),
        "source": "data_url_anchor",
        "download": {
            "state": "completed",
            "filename": local_path.name,
            "suggested_filename": suggested_name or local_path.name,
            "original_filename": suggested_name or local_path.name,
            "mime_type": mime_type,
            "byte_size": len(data),
            "source": "data_url_anchor",
        },
    }


async def _materialize_direct_download_candidate(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    candidate: BrowserAssetPayload,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    point: dict[str, float],
    probe: BrowserAssetPayload | None,
) -> BrowserAssetRecord | None:
    result = await _materialize_original_candidate(
        session=session,
        browser_session=browser_session,
        candidate=candidate,
        params=params,
        context=context,
        point=point,
        probe=probe,
    )
    if not result or not result.get("success"):
        return None
    result["kind"] = "click_and_collect_download"
    if isinstance(result.get("asset"), dict):
        result["asset"]["method"] = "direct_download_url"
    for key in ("source", "provenance"):
        if isinstance(result.get(key), dict):
            result[key]["capture_method"] = "direct_download_url"
    return result


def _is_data_url_capture(
    candidate: BrowserAssetPayload | None, probe: BrowserAssetPayload | None,
) -> bool:
    return any(
        (value := _normalize_text(source.get(key))) is not None and value.lower().startswith("data:")
        for source in (candidate, probe)
        if isinstance(source, Mapping)
        for key in ("href", "url", "source_url")
    )


def _download_runtime_refusal(
    session: BaseViewportSession,
    *,
    candidate: BrowserAssetPayload | None,
    probe: BrowserAssetPayload | None,
) -> BrowserAssetRecord | None:
    """Refuse a download the runtime cannot deliver, before any network call or click."""
    if getattr(session, "routes_downloads", True) or _is_data_url_capture(candidate, probe):
        return None
    label = getattr(session, "owner_browser_label", None)
    owner_browser = label() if callable(label) else None
    if not isinstance(owner_browser, str) or not owner_browser:
        owner_browser = "browser"
    return _failure(
        "click_and_collect_download",
        "browser_download_unsupported_runtime",
        f"The owner's {owner_browser} saves downloads in the owner's own folder; KAIT cannot collect the file",
        recovery={
            "safe_retry": False,
            "next_action": "use_isolated_or_visible_runtime",
            "hint": (
                f"In the owner's {owner_browser} the relay extension cannot change the download directory, so "
                "the browser saves into the owner's Downloads folder and KAIT never receives the file. Open the "
                "page in the isolated or visible runtime to download it, or use click when the point is to leave "
                "the file in the owner's folder."
            ),
        },
    )


async def _try_click_download_capture(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    adapter: Any,
    policy: BrowserPolicyContract,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    point: dict[str, float],
    probe: BrowserAssetPayload | None = None,
    candidate: BrowserAssetPayload | None = None,
) -> BrowserAssetRecord | None:
    if not getattr(policy, "allows_pointer_actions", False):
        return _failure(
            "click_and_collect_download",
            "browser_asset_pointer_action_required",
            "Controlled browser download collection requires pointer action permission",
            recovery={"safe_retry": False, "reason": "pointer_action_permission_required"},
        )
    # Strategy owner: the runtime capability is decided here, before the direct-URL fetch
    # and before any click. The direct-URL path would otherwise bypass a refusal made in
    # the adapter, and it fetches without the owner's cookies (a login page saved as the
    # "file"). A data: URL needs neither network nor click, so it stays allowed.
    unsupported = _download_runtime_refusal(session, candidate=candidate, probe=probe)
    if unsupported is not None:
        return unsupported
    download_call = getattr(adapter, "click_and_collect_download", None)
    target = params.get("target")
    exact_target = isinstance(target, Mapping) and bool(_normalize_text(target.get("element_token")))
    if exact_target:
        if not callable(download_call):
            return None
        try:
            download_params = _download_capture_params(params)
        except BrowserLimitValidationError as error:
            return _failure(
                "click_and_collect_download",
                "browser_asset_invalid_download_timeout",
                str(error),
                recovery={"safe_retry": True, "hint": "Use download_timeout_ms in range 1..300000."},
            )
        point_coordinate_space = _normalize_text(
            point.get("coordinate_space")
            or params.get("coordinate_space")
            or params.get("coordinateSpace")
            or params.get("inputCoordinateSpace")
            or params.get("input_coordinate_space")
        )
        if point_coordinate_space is not None and not any(
            key in download_params
            for key in ("coordinate_space", "coordinateSpace", "inputCoordinateSpace", "input_coordinate_space")
        ):
            download_params["coordinate_space"] = point_coordinate_space
        try:
            download_result = await download_call(
                session,
                point["x"],
                point["y"],
                download_params,
                policy,
            )
        except NotImplementedError:
            return None
        except Exception as exc:
            return _failure(
                "click_and_collect_download",
                "browser_asset_download_failed",
                str(exc),
                recovery=_download_retry_recovery(),
            )
        if not isinstance(download_result, Mapping):
            return _failure(
                "click_and_collect_download",
                "browser_asset_download_failed",
                "Download runtime returned an invalid payload",
                recovery=_download_retry_recovery(),
            )
        if download_result.get("success") is False or download_result.get("ok") is False:
            failure = _failure(
                "click_and_collect_download",
                str(download_result.get("error_code") or "browser_asset_download_failed"),
                str(download_result.get("error") or "Download did not complete"),
                recovery=_download_retry_recovery(download_result),
                side_effect_started=(
                    download_result.get("side_effect_started")
                    if isinstance(download_result.get("side_effect_started"), bool) else None
                ),
                extra=(
                    {"download_started": download_result.get("download_started")}
                    if "download_started" in download_result else None
                ),
            )
            if isinstance(download_result.get("resolved_target"), Mapping):
                failure["resolved_target"] = dict(download_result["resolved_target"])
            return failure
    else:
        download_result = None
    direct_url = next(
        (
            value
            for source in (candidate,)
            if isinstance(source, Mapping)
            for key in ("href", "url", "source_url")
            if (value := _normalize_text(source.get(key))) and value.lower().startswith(("http://", "https://"))
        ),
        None,
    )
    if download_result is None and direct_url is not None and params.get("prefer_direct_download_url") is True:
        suggested_filename = next(
            (
                value
                for source in (candidate,)
                if isinstance(source, Mapping)
                for key in ("download", "filename", "name")
                if (value := _normalize_text(source.get(key)))
            ),
            None,
        )
        direct_params = dict(params)
        if suggested_filename and not any(direct_params.get(key) for key in ("asset_name", "filename", "name")):
            direct_params["asset_name"] = suggested_filename
        direct_candidate = dict(candidate or {})
        direct_candidate.update({"kind": "download_link", "url": direct_url})
        if suggested_filename:
            direct_candidate["download"] = suggested_filename
        direct_result = await _materialize_direct_download_candidate(
            session=session,
            browser_session=browser_session,
            candidate=direct_candidate,
            params=direct_params,
            context=context,
            point=point,
            probe=probe,
        )
        if isinstance(direct_result, Mapping) and direct_result.get("success"):
            direct_result["download"] = {
                "state": "completed",
                "source": "direct_download_url",
                "url": direct_url,
                "suggested_filename": suggested_filename,
            }
            if suggested_filename:
                direct_result["suggested_filename"] = suggested_filename
            return direct_result
    data_url_result = None
    if not exact_target:
        data_url_result = _materialize_data_url_download(
            session_id=session.session_id,
            params=params,
            probe=probe,
            candidate=candidate,
        )
    if data_url_result is not None:
        download_result = data_url_result
    elif download_result is None:
        if not callable(download_call):
            return None
        try:
            download_params = _download_capture_params(params)
        except BrowserLimitValidationError as error:
            return _failure(
                "click_and_collect_download",
                "browser_asset_invalid_download_timeout",
                str(error),
                recovery={"safe_retry": True, "hint": "Use download_timeout_ms in range 1..300000."},
            )
        point_coordinate_space = _normalize_text(
            point.get("coordinate_space")
            or params.get("coordinate_space")
            or params.get("coordinateSpace")
            or params.get("inputCoordinateSpace")
            or params.get("input_coordinate_space")
        )
        if point_coordinate_space is not None and not any(
            key in download_params
            for key in ("coordinate_space", "coordinateSpace", "inputCoordinateSpace", "input_coordinate_space")
        ):
            download_params["coordinate_space"] = point_coordinate_space
        try:
            download_result = await download_call(session, point["x"], point["y"], download_params, policy)
        except NotImplementedError:
            return None
        except Exception as exc:
            return _failure(
                "click_and_collect_download",
                "browser_asset_download_failed",
                str(exc),
                recovery=_download_retry_recovery(),
            )
    if not isinstance(download_result, Mapping):
        return _failure(
            "click_and_collect_download",
            "browser_asset_download_failed",
            "Download runtime returned an invalid payload",
            recovery=_download_retry_recovery(),
        )
    if download_result.get("success") is False or download_result.get("ok") is False:
        error_code = str(download_result.get("error_code") or "browser_asset_download_failed")
        return _failure(
            "click_and_collect_download",
            error_code,
            str(download_result.get("error") or "Download did not complete"),
            recovery=_download_retry_recovery(download_result),
        )
    path_value = _normalize_text(download_result.get("path") or download_result.get("local_path") or download_result.get("save_path"))
    if path_value is None:
        return _failure(
            "click_and_collect_download",
            "browser_asset_download_failed",
            "Download completed without a local file path",
            recovery=_download_retry_recovery(download_result),
        )
    mime_type = _normalize_text(download_result.get("mime_type") or download_result.get("mimeType")) or _mime_type_for_path(path_value)
    download_details = download_result.get("download") if isinstance(download_result.get("download"), Mapping) else None
    suggested_filename = _normalize_text(
        download_result.get("suggested_filename")
        or download_result.get("suggestedFilename")
        or download_result.get("original_filename")
        or (download_details or {}).get("suggested_filename")
        or (download_details or {}).get("suggestedFilename")
        or (download_details or {}).get("original_filename")
    )
    extra_asset: BrowserAssetRecord = {"download": dict(download_result)}
    if suggested_filename:
        extra_asset["suggested_filename"] = suggested_filename
    return await _materialize_local_file_asset(
        session=session,
        browser_session=browser_session,
        params=params,
        context=context,
        kind="click_and_collect_download",
        method="browser_download",
        local_path=path_value,
        mime_type=mime_type,
        point=point,
        region=None,
        coordinate_space=download_result.get("coordinate_space") if isinstance(download_result.get("coordinate_space"), Mapping) else None,
        probe=probe,
        candidate=candidate,
        extra_asset=extra_asset,
        extra_result={"download": dict(download_result), **({"suggested_filename": suggested_filename} if suggested_filename else {})},
        allow_workspace_registration_partial_success=True,
    )


def _output_segments_for_asset(*, url: str | None, mime_type: str, width: int | None = None, height: int | None = None, coordinate_space: BrowserAssetPayload | None = None) -> list[BrowserAssetRecord]:
    if not url:
        return []
    if mime_type.startswith("image/"):
        segment: BrowserAssetRecord = {"type": "image_url", "image_url": {"url": url}, "mime_type": mime_type}
        if width:
            segment["width"] = int(width)
        if height:
            segment["height"] = int(height)
        if isinstance(coordinate_space, Mapping):
            segment["coordinate_space"] = dict(coordinate_space)
        return [segment]
    return [{"type": "file", "url": url, "mime_type": mime_type}]


async def _materialize_local_crop(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    point: dict[str, float] | None,
    region: dict[str, float],
    probe: BrowserAssetPayload | None = None,
    candidate: BrowserAssetPayload | None = None,
) -> BrowserAssetRecord:
    # The screenshot action remains behind the adapter; raw Playwright/Electron APIs are not exposed here.
    adapter = params["_adapter"]
    policy = params["_policy"]
    screenshot_result = await adapter.execute_action(
        session,
        BrowserActionRequest(kind=BrowserActionKind.SCREENSHOT),
        policy,
    )
    if not screenshot_result.success:
        return _failure("capture_region", "browser_asset_crop_failed", screenshot_result.error or "Browser screenshot failed")
    try:
        crop = _crop_region_from_screenshot(
            screenshot_payload=screenshot_result.payload,
            session_id=session.session_id,
            region=region,
            filename=_normalize_text(params.get("asset_name") or params.get("filename") or params.get("name")),
        )
    except ValueError as exc:
        return _failure("capture_region", "browser_asset_invalid_region", str(exc))
    except Exception as exc:
        return _failure("capture_region", "browser_asset_crop_failed", str(exc))

    provenance = _build_provenance(
        session=session,
        browser_session=browser_session,
        method="screenshot_crop",
        params=params,
        point=point,
        region=region,
        coordinate_space=crop.get("coordinate_space") if isinstance(crop.get("coordinate_space"), Mapping) else None,
        probe=probe,
        candidate=candidate,
    )
    workspace_result = None
    runtime_image = None
    register = _normalize_asset_register(params.get("asset_register"))
    if register in {"workspace", "both"}:
        try:
            workspace_result = await _materialize_source(
                source_kind=INTERNAL_SOURCE_KIND_LOCAL_PATH,
                source_value=str(crop["local_path"]),
                params=params,
                context=context,
                default_filename=Path(str(crop["local_path"])).name,
            )
        except Exception as exc:
            return _failure("capture_region", "browser_asset_materialize_failed", str(exc))
    if register in {"runtime_image", "both"}:
        runtime_image = await _maybe_register_runtime_image(
            source_bytes=Path(str(crop["local_path"])).read_bytes(),
            source_data_url=None,
            mime_type=str(crop["mime_type"]),
            params=params,
            provenance=provenance,
            user_id=str(session.user_id) if getattr(session, "user_id", None) else None,
        )
    workspace_asset = workspace_result.get("asset") if isinstance(workspace_result, Mapping) and isinstance(workspace_result.get("asset"), Mapping) else {}
    output_url = workspace_asset.get("canonical_url") if isinstance(workspace_asset, Mapping) else None
    if isinstance(runtime_image, Mapping) and not output_url:
        output_url = runtime_image.get("url")
    output_url = output_url or crop.get("file_uri")
    asset = _asset_result_payload(
        method="screenshot_crop",
        mime_type=str(crop["mime_type"]),
        filename=Path(str(crop["local_path"])).name,
        local_path=str(crop["local_path"]),
        byte_size=int(crop["byte_size"]),
        workspace_result=workspace_result,
        runtime_image=runtime_image,
        output_url=str(output_url) if output_url else None,
        extra={"pixel_region": crop.get("pixel_region"), "width": crop.get("width"), "height": crop.get("height")},
    )
    return {
        "success": True,
        "ok": True,
        "kind": "capture_region",
        "browser_session": _browser_session_payload(browser_session),
        "asset": asset,
        "source": provenance,
        "provenance": provenance,
        "output_segments": _output_segments_for_asset(
            url=str(output_url) if output_url else None,
            mime_type=str(crop["mime_type"]),
            width=int(crop["width"]),
            height=int(crop["height"]),
            coordinate_space=crop.get("coordinate_space") if isinstance(crop.get("coordinate_space"), Mapping) else None,
        ),
    }


async def _materialize_original_candidate(
    *,
    session: BaseViewportSession,
    browser_session: BrowserSessionContract,
    candidate: BrowserAssetPayload,
    params: BrowserAssetPayload,
    context: BrowserAssetRecord | None,
    point: dict[str, float] | None,
    probe: BrowserAssetPayload | None,
) -> BrowserAssetRecord | None:
    source_value = None
    source_kind = None
    candidate_kind = _normalize_text(candidate.get("kind")) or "original_url"
    source_data_url = None
    source_bytes = None
    mime_type = _normalize_text(candidate.get("mime_type"))
    if isinstance(candidate.get("data_url"), str):
        source_value = str(candidate["data_url"])
        source_kind = "data_url"
        source_data_url = source_value
        mime_type = mime_type or _data_url_mime_type(source_value) or "image/png"
        decoded = _decode_data_url(source_value)
        if decoded is not None:
            source_bytes, mime_type = decoded
        candidate_kind = "canvas_data_url" if candidate_kind == "canvas" else candidate_kind
    else:
        raw_url = _normalize_text(candidate.get("url") or candidate.get("src") or candidate.get("href") or candidate.get("source_url"))
        if raw_url is not None:
            source_kind = _url_source_kind(raw_url)
            if source_kind is not None:
                source_value = raw_url
                mime_type = mime_type or mimetypes.guess_type(urlparse(raw_url).path)[0] or "application/octet-stream"
    if not source_kind or not source_value:
        return None
    default_filename = _filename_with_default_suffix(
        _normalize_text(params.get("asset_name") or params.get("filename") or candidate.get("download")),
        default_filename=_default_capture_filename("original", mime_type),
    )
    try:
        workspace_result = None
        register = _normalize_asset_register(params.get("asset_register"))
        if register in {"workspace", "both"}:
            workspace_result = await _materialize_source(
                source_kind=source_kind,
                source_value=source_value,
                params=params,
                context=context,
                default_filename=default_filename,
            )
        provenance = _build_provenance(
            session=session,
            browser_session=browser_session,
            method="canvas_data_url" if source_kind == "data_url" else "original_url",
            params=params,
            point=point,
            region=_normalize_region(candidate.get("rect") or candidate.get("bbox")),
            coordinate_space=None,
            probe=probe,
            candidate=candidate,
        )
        runtime_image = await _maybe_register_runtime_image(
            source_bytes=source_bytes,
            source_data_url=source_data_url,
            mime_type=mime_type or "application/octet-stream",
            params=params,
            provenance=provenance,
            user_id=str(session.user_id) if getattr(session, "user_id", None) else None,
        )
        workspace_asset = workspace_result.get("asset") if isinstance(workspace_result, Mapping) and isinstance(workspace_result.get("asset"), Mapping) else {}
        output_url = workspace_asset.get("canonical_url") if isinstance(workspace_asset, Mapping) else None
        if isinstance(runtime_image, Mapping) and not output_url:
            output_url = runtime_image.get("url")
        output_url = output_url or source_value
        byte_size = None
        if source_bytes is not None:
            byte_size = len(source_bytes)
        elif isinstance(workspace_asset, Mapping) and workspace_asset.get("byte_size") is not None:
            byte_size = int(workspace_asset.get("byte_size"))
        asset = _asset_result_payload(
            method="canvas_data_url" if source_kind == "data_url" else "original_url",
            mime_type=mime_type or "application/octet-stream",
            filename=default_filename,
            local_path=None,
            byte_size=byte_size,
            workspace_result=workspace_result,
            runtime_image=runtime_image,
            output_url=str(output_url) if output_url else None,
            extra={"candidate_kind": candidate_kind},
        )
        return {
            "success": True,
            "ok": True,
            "kind": "save_at_point",
            "browser_session": _browser_session_payload(browser_session),
            "asset": asset,
            "source": provenance,
            "provenance": provenance,
            "output_segments": _output_segments_for_asset(
                url=str(output_url) if output_url else None,
                mime_type=mime_type or "application/octet-stream",
                coordinate_space=None,
            ),
        }
    except Exception:
        return None


def _candidate_region(candidate: BrowserAssetPayload | None, probe: BrowserAssetPayload | None, params: BrowserAssetPayload) -> dict[str, float] | None:
    for source in (
        candidate.get("rect") if isinstance(candidate, Mapping) else None,
        candidate.get("bbox") if isinstance(candidate, Mapping) else None,
        candidate.get("bounding_rect") if isinstance(candidate, Mapping) else None,
        probe.get("rect") if isinstance(probe, Mapping) else None,
        probe.get("element_rect") if isinstance(probe, Mapping) else None,
        params.get("region"),
    ):
        region = _normalize_region(source)
        if region is not None:
            return region
    return None


def _probe_candidates(probe: BrowserAssetPayload | None) -> list[BrowserAssetRecord]:
    if not isinstance(probe, Mapping):
        return []
    raw_candidates = probe.get("candidates")
    candidates: list[BrowserAssetRecord] = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if isinstance(item, Mapping):
                candidates.append(dict(item))
    return candidates


async def capture_browser_asset(
    *,
    service: Any,
    session: BaseViewportSession,
    adapter: Any,
    browser_session: BrowserSessionContract,
    kind: str,
    params: BrowserAssetInternalParams,
    policy: BrowserPolicyContract,
    context: BrowserAssetRecord | None,
) -> BrowserAssetRecord:
    del service
    normalized_kind = str(kind or "").strip().lower()
    params = dict(params or {})
    params["_adapter"] = adapter
    params["_policy"] = policy
    if normalized_kind == "capture_region":
        region = _normalize_region(params.get("region"))
        if region is None:
            return _failure(
                normalized_kind,
                "browser_asset_invalid_region",
                "capture_region requires region {x, y, width, height} with positive width/height",
                recovery={"safe_retry": True, "hint": "Pass region in viewport CSS pixels."},
            )
        return await _materialize_local_crop(
            session=session,
            browser_session=browser_session,
            params=params,
            context=context,
            point=_normalize_point(params.get("point")),
            region=region,
        )

    if normalized_kind == "save_at_point":
        point = _normalize_point(params.get("point"))
        if point is None:
            return _failure(
                normalized_kind,
                "browser_asset_invalid_point",
                "save_at_point requires x and y",
                recovery={"safe_retry": True, "hint": "Pass x and y in viewport CSS pixels."},
            )
        probe: BrowserAssetPayload | None = None
        probe_error: str | None = None
        probe_call = getattr(adapter, "probe_point_for_asset_candidates", None)
        if callable(probe_call):
            try:
                raw_probe = await probe_call(session, point["x"], point["y"], policy)
                if isinstance(raw_probe, Mapping):
                    probe = raw_probe
            except NotImplementedError as exc:
                probe_error = str(exc)
            except Exception as exc:
                probe_error = str(exc)
        candidates = _probe_candidates(probe)
        prefer_original = _bool_param(params, "prefer_original", True)
        if prefer_original:
            for candidate in candidates:
                if _candidate_is_download(candidate) and _bool_param(params, "allow_download_click", True):
                    download_result = await _try_click_download_capture(
                        session=session,
                        browser_session=browser_session,
                        adapter=adapter,
                        policy=policy,
                        params=params,
                        context=context,
                        point=point,
                        probe=probe,
                        candidate=candidate,
                    )
                    if download_result is not None and download_result.get("success"):
                        download_result["kind"] = "save_at_point"
                        if isinstance(download_result.get("asset"), dict):
                            download_result["asset"]["method"] = "browser_download"
                        if isinstance(download_result.get("source"), dict):
                            download_result["source"]["capture_method"] = "browser_download"
                        if isinstance(download_result.get("provenance"), dict):
                            download_result["provenance"]["capture_method"] = "browser_download"
                        return download_result
                    if (
                        download_result is not None
                        and download_result.get("error_code") == "browser_asset_invalid_download_timeout"
                    ):
                        download_result["kind"] = normalized_kind
                        return download_result
                result = await _materialize_original_candidate(
                    session=session,
                    browser_session=browser_session,
                    candidate=candidate,
                    params=params,
                    context=context,
                    point=point,
                    probe=probe,
                )
                if result is not None:
                    return result
        if not _bool_param(params, "capture_fallback", True):
            return _failure(
                normalized_kind,
                "browser_asset_no_candidate",
                "No materializable asset candidate was found at the point and capture_fallback=false",
                recovery={"safe_retry": True, "next_action": "capture_region"},
            )
        fallback_candidate = candidates[0] if candidates else None
        region = _candidate_region(fallback_candidate, probe, params)
        if region is None:
            error = "No element bounding region was available for point crop fallback"
            if probe_error:
                error += f" (probe error: {probe_error})"
            return _failure(
                normalized_kind,
                "browser_asset_region_required",
                error,
                recovery={"safe_retry": True, "next_action": "capture_region", "hint": "Pass an explicit region around the visible result."},
            )
        result = await _materialize_local_crop(
            session=session,
            browser_session=browser_session,
            params=params,
            context=context,
            point=point,
            region=region,
            probe=probe,
            candidate=fallback_candidate,
        )
        if result.get("success"):
            result["kind"] = normalized_kind
            if isinstance(result.get("asset"), dict):
                result["asset"]["method"] = "screenshot_crop_fallback"
            if isinstance(result.get("source"), dict):
                result["source"]["capture_method"] = "screenshot_crop_fallback"
            if isinstance(result.get("provenance"), dict):
                result["provenance"]["capture_method"] = "screenshot_crop_fallback"
        return result

    if normalized_kind == "click_and_collect_download":
        point = _normalize_point(params.get("point"))
        if point is None:
            return _failure(
                normalized_kind,
                "browser_asset_invalid_point",
                "click_and_collect_download requires x and y",
                recovery={"safe_retry": True, "hint": "Pass x and y in viewport CSS pixels."},
            )
        if not _bool_param(params, "allow_download_click", True):
            return _failure(
                normalized_kind,
                "browser_asset_download_click_disabled",
                "allow_download_click=false prevents controlled download collection",
                recovery={"safe_retry": True, "next_action": "capture_region"},
            )
        probe: BrowserAssetPayload | None = None
        candidate: BrowserAssetPayload | None = None
        probe_call = getattr(adapter, "probe_point_for_asset_candidates", None)
        if callable(probe_call):
            try:
                raw_probe = await probe_call(session, point["x"], point["y"], policy)
                if isinstance(raw_probe, Mapping):
                    probe = raw_probe
                    candidate = next((item for item in _probe_candidates(probe) if _candidate_is_download(item)), None)
            except Exception:
                probe = None
                candidate = None
        result = await _try_click_download_capture(
            session=session,
            browser_session=browser_session,
            adapter=adapter,
            policy=policy,
            params=params,
            context=context,
            point=point,
            probe=probe,
            candidate=candidate,
        )
        if result is not None:
            return result
        return _failure(
            normalized_kind,
            "browser_asset_runtime_unsupported",
            "This browser runtime does not support controlled click-and-collect downloads",
            recovery={"safe_retry": True, "next_action": "capture_region"},
        )
    if normalized_kind == "select_copy_to_asset":
        text_value = _normalize_text(params.get("text"))
        selection_payload: BrowserAssetPayload | None = None
        if text_value is None:
            select_call = getattr(adapter, "select_copy_to_asset", None)
            if callable(select_call):
                try:
                    raw_selection = await select_call(session, _public_asset_capture_params(params), policy)
                    if isinstance(raw_selection, Mapping):
                        selection_payload = raw_selection
                        text_value = _normalize_text(raw_selection.get("text") or raw_selection.get("content") or raw_selection.get("selection_text"))
                except NotImplementedError:
                    selection_payload = None
                except Exception as exc:
                    return _failure(
                        normalized_kind,
                        "browser_asset_select_copy_failed",
                        str(exc),
                        recovery={"safe_retry": True, "hint": "Select text in the page or pass explicit text."},
                    )
        if text_value is None:
            return _failure(
                normalized_kind,
                "browser_asset_no_selection",
                "No selected/copyable browser text was available",
                recovery={"safe_retry": True, "hint": "Select text in the browser, pass a point/region, or pass text explicitly."},
            )
        try:
            max_chars = resolve_browser_text_max_chars_from_params(params)
        except BrowserLimitValidationError as error:
            return _failure(
                normalized_kind,
                "browser_asset_invalid_max_chars",
                str(error),
                recovery={"safe_retry": True, "hint": "Use max_chars in range 1..2000000."},
            )
        if len(text_value) > max_chars:
            text_value = truncate_text_middle(text_value, max_chars=max_chars)
        local_path, mime_type = _write_text_capture_file(session_id=session.session_id, params=params, text=text_value)
        point = _normalize_point(params.get("point"))
        region = _normalize_region(params.get("region"))
        coordinate_space = None
        if isinstance(selection_payload, Mapping) and isinstance(selection_payload.get("coordinate_space"), Mapping):
            coordinate_space = selection_payload.get("coordinate_space")
        return await _materialize_local_file_asset(
            session=session,
            browser_session=browser_session,
            params=params,
            context=context,
            kind=normalized_kind,
            method="selection_text",
            local_path=local_path,
            mime_type=mime_type,
            point=point,
            region=region,
            coordinate_space=coordinate_space,
            probe=selection_payload,
            text_content=text_value,
            extra_asset={"character_count": len(text_value)},
            extra_result={"selection": dict(selection_payload or {})},
        )
    return _failure(
        normalized_kind or "asset_capture",
        "browser_asset_runtime_unsupported",
        f"Unsupported browser asset capture kind: {kind}",
    )


__all__ = [
    "build_asset_point_probe_script",
    "build_select_copy_to_asset_script",
    "capture_browser_asset",
]
