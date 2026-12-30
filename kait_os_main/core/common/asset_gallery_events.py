from __future__ import annotations

from typing import Any

from kait_os_main.utils.text_coercion import coerce_optional_text


_MEDIA_API_PREFIX = {
    "image": "image-search",
    "video": "video-search",
    "audio": "audio-search",
}
_SCOPE_FIELDS = (
    "owner_user_id",
    "owner_ai_instance_id",
    "created_by_ai_instance_id",
    "session_id",
    "project_id",
    "source_execution_id",
    "asset_role",
    "visibility",
    "scope_kind",
)
_ASSET_DETAIL_FIELDS = (
    "title",
    "description",
    "file_size",
    "width",
    "height",
)


def _clean_tags(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(tag).strip() for tag in value if str(tag).strip()]


def _asset_url(media_type: str, asset_id: str) -> str:
    api_prefix = _MEDIA_API_PREFIX.get(media_type, f"{media_type}-search")
    return f"/api/v1/{api_prefix}/assets/{asset_id}"


def build_gallery_asset_event_payload(
    *,
    asset_id: str,
    media_type: str,
    source: str,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a state-event gallery projection after asset metadata has been stored.

    Storage metadata remains the durable asset ownership SSOT. This payload is only
    a realtime projection for Studio/event-bus consumers, so it must carry the
    same root-scope fields that `/gallery/items` would later expose.
    """

    normalized_asset_id = coerce_optional_text(asset_id) or str(asset_id)
    normalized_media_type = (coerce_optional_text(media_type) or "image").lower()
    meta = metadata if isinstance(metadata, dict) else {}
    generation_info = meta.get("generation_info") if isinstance(meta.get("generation_info"), dict) else {}
    resolved_source = coerce_optional_text(meta.get("source")) or coerce_optional_text(source) or "unknown"
    resolved_tags = _clean_tags(tags if tags is not None else meta.get("tags"))
    url = _asset_url(normalized_media_type, normalized_asset_id)

    payload: dict[str, Any] = {
        "action": "created",
        "resource_id": normalized_asset_id,
        "asset_id": normalized_asset_id,
        "id": normalized_asset_id,
        "media_type": normalized_media_type,
        "source": resolved_source,
        "url": url,
        "tags": resolved_tags,
    }

    created_at = coerce_optional_text(meta.get("created_at")) or coerce_optional_text(meta.get("downloaded_at"))
    if created_at:
        payload["created_at"] = created_at

    for key in _ASSET_DETAIL_FIELDS:
        value = meta.get(key)
        if value is not None:
            payload[key] = value

    prompt = generation_info.get("prompt") or meta.get("prompt")
    model = generation_info.get("model") or meta.get("model")
    if prompt is not None:
        payload["prompt"] = prompt
    if model is not None:
        payload["model"] = model

    for key in _SCOPE_FIELDS:
        value = meta.get(key)
        if value is not None:
            payload[key] = value

    asset_projection = {
        key: value
        for key, value in payload.items()
        if key not in {"action", "resource_id", "asset"}
    }
    asset_projection["asset_id"] = normalized_asset_id
    asset_projection["id"] = normalized_asset_id
    asset_projection["url"] = url
    payload["asset"] = asset_projection
    payload["metadata"] = {key: meta[key] for key in _SCOPE_FIELDS if key in meta}
    if generation_info:
        payload["metadata"]["generation_info"] = generation_info

    return payload
