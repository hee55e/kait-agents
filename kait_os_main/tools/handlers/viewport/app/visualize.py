from __future__ import annotations

import re
import uuid
from typing import Any

from .namespace import get_app_storage_namespace
from .tools import _delete_artifact_internal_async, manage_app

_HTML_DOCTYPE_RE = re.compile(r"^\s*<!doctype\s+html\s*>\s*", re.IGNORECASE)
_HEAD_OPEN_RE = re.compile(r"<head(?:\s[^>]*)?>", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_HTML_OPEN_RE = re.compile(r"<html(?:\s[^>]*)?>", re.IGNORECASE)
_HTML_BASE = '<base target="_blank">'


def normalize_visualize_html(html: str) -> str:
    """Normalize an HTML/SVG fragment into a standalone sandbox document."""

    if not isinstance(html, str) or not html.strip():
        raise ValueError("html must be a non-empty string")

    source = html.strip()
    if _HTML_OPEN_RE.search(source):
        if _HEAD_CLOSE_RE.search(source):
            return _HEAD_CLOSE_RE.sub(f"{_HTML_BASE}</head>", source, count=1)
        if _HEAD_OPEN_RE.search(source):
            return _HEAD_OPEN_RE.sub(lambda match: f"{match.group(0)}{_HTML_BASE}", source, count=1)
        return _HTML_OPEN_RE.sub(
            lambda match: f"{match.group(0)}<head>{_HTML_BASE}</head>",
            source,
            count=1,
        )

    source = _HTML_DOCTYPE_RE.sub("", source, count=1)

    return (
        "<!doctype html>"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"{_HTML_BASE}"
        "</head><body>"
        f"{source}"
        "</body></html>"
    )


async def visualize(
    html: str,
    *,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render one ephemeral HTML document through the existing UI App visual pipeline."""

    try:
        document = normalize_visualize_html(html)
    except ValueError as exc:
        return {
            "success": False,
            "status": "error",
            "error": {"code": "invalid_html", "message": str(exc)},
        }

    context = dict(_context or {})
    app_id = f"visualize-{uuid.uuid4().hex}"
    result = await manage_app(
        app_id=app_id,
        code=document,
        operation="create",
        type="html",
        title="Visualize",
        _context=context,
    )
    if not isinstance(result, dict) or result.get("status") not in {"created", "updated"}:
        return result if isinstance(result, dict) else {
            "success": False,
            "status": "error",
            "error": {"code": "render_failed", "message": "Visualize rendering failed."},
        }

    visual_block = result.get("__visual_block__")

    cleanup_error: str | None = None
    try:
        storage_namespace = get_app_storage_namespace(context)
        deleted = await _delete_artifact_internal_async(storage_namespace, app_id)
        if not deleted:
            cleanup_error = "temporary artifact was not found during cleanup"
    except Exception as exc:  # Cleanup must not discard the already-built visual block.
        cleanup_error = str(exc).strip() or exc.__class__.__name__

    if not isinstance(visual_block, dict):
        payload: dict[str, Any] = {
            "success": False,
            "status": "error",
            "error": {"code": "visual_block_missing", "message": "Visualize rendering produced no visual block."},
        }
        if cleanup_error:
            payload["warnings"] = [f"Visualize registry cleanup failed: {cleanup_error}"]
        return payload

    payload: dict[str, Any] = {
        "status": "rendered",
        "__visual_block__": visual_block,
    }
    if cleanup_error:
        payload["warnings"] = [f"Visualize registry cleanup failed: {cleanup_error}"]
    return payload


def project_visualize_public_result(value: Any) -> Any:
    """Keep the model/API receipt tiny while the live event carries the visual block."""

    if not isinstance(value, dict) or value.get("status") != "rendered":
        return value
    return {
        key: item
        for key, item in value.items()
        if key in {"status", "success", "warnings", "error"}
    }
