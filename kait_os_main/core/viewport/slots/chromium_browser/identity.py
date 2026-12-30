from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from kait_os_main.core.viewport.base import normalize_identity_text
from kait_os_main.utils.text_coercion import coerce_optional_text


def _safe_fragment(value: Any, *, fallback: str) -> str:
    normalized = normalize_identity_text(value) or fallback
    compact = re.sub(r"[^A-Za-z0-9._-]+", "_", normalized).strip("._-")
    return (compact or fallback)[:48]


def build_chromium_browser_backend_session_id(
    *,
    viewport_id: Any,
    user_id: Any = None,
    owner_profile_id: Any = None,
    bound_ai_id: Any = None,
) -> str:
    """Build a deterministic backend/control-plane session id for a visible Chromium viewport.

    `viewport_id` remains the raw visible surface identity, while the returned value becomes the
    backend/browser control-plane id scoped by user/owner/bound context.
    """

    normalized_viewport_id = normalize_identity_text(viewport_id) or "default"
    normalized_user_id = normalize_identity_text(user_id)
    normalized_owner_profile_id = normalize_identity_text(owner_profile_id) or normalized_user_id or "_anonymous"
    # `bound_ai_id` is accepted for API compatibility but intentionally ignored
    # by the transport identity calculation below.

    # A visible Chromium viewport is a single physical browser surface. Its
    # backend/control-plane identity must remain stable while different AIs take
    # turns operating the same user-owned viewport. `bound_ai_id` is authority
    # metadata, not a transport/session identity component; including it here
    # creates parallel controller/session ids for the same webview and leaves old
    # ids returning 404 after the Studio renderer reconnects under another AI.
    scope_payload = {
        "viewport_id": normalized_viewport_id,
        "user_id": normalized_user_id,
        "owner_profile_id": normalized_owner_profile_id,
    }
    scope_digest = hashlib.sha1(
        json.dumps(scope_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]

    viewport_fragment = _safe_fragment(normalized_viewport_id, fallback="viewport")
    return f"chromium_browser:{viewport_fragment}:{scope_digest}"


def _positive_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def _webcontents_surface_id(value: Any) -> str | None:
    resolved = _positive_int(value)
    return f"electron-webcontents:{resolved}" if resolved is not None else None


def _target_id_from_capture_source(capture_source: Any) -> str | None:
    if not isinstance(capture_source, dict):
        return None
    for section_name in ("actual", "expected"):
        section = capture_source.get(section_name)
        if not isinstance(section, dict):
            continue
        for key in ("targetId", "target_id", "surfaceId", "surface_id"):
            target_id = coerce_optional_text(section.get(key))
            if target_id:
                return target_id
        surface_id = _webcontents_surface_id(
            section.get("guestWebContentsId")
            or section.get("guest_webcontents_id")
            or section.get("guestId")
            or section.get("guest_id")
        )
        if surface_id:
            return surface_id
    return None
