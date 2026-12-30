from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from .contracts import (
    BOARD_ACTOR_TYPES,
    BOARD_ATTACHMENT_KINDS,
    BOARD_ATTACHMENT_ROLES,
    BOARD_FRAME_TYPES,
    BOARD_RELATION_TYPES,
    BOARD_STATUSES,
    BOARD_VIEWS,
    MAX_FRAME_CONTENT_BYTES,
    MAX_FRAME_LAYOUT_BYTES,
    BoardDomainError,
    normalize_choice,
    normalize_text,
    normalize_uuid,
    redact_board_payload,
    require_json_mapping,
)

COMPARE_PIN_FRAME_TYPE = "chat_compare_evidence.v1"

_BOARD_MUTABLE_FIELDS = {"title", "description", "profile", "settings", "active_view", "active_frame_id"}
_FRAME_MUTABLE_FIELDS = {
    "parent_frame_id",
    "frame_type",
    "custom_type",
    "title",
    "summary",
    "content",
    "layout",
    "order_key",
    "status",
}
_RELATION_MUTABLE_FIELDS = {
    "source_frame_id",
    "target_frame_id",
    "relation_type",
    "custom_type",
    "label",
    "metadata",
}
_ATTACHMENT_MUTABLE_FIELDS = {
    "frame_id",
    "attachment_kind",
    "role",
    "ref_id",
    "ref_version",
    "media_type",
    "label",
    "caption",
    "metadata",
}


def _reject_unknown(payload: Mapping[str, Any], *, allowed: set[str], entity: str) -> None:
    unexpected = sorted(str(key) for key in payload if str(key) not in allowed)
    if unexpected:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            f"Unsupported {entity} fields: {unexpected}",
            status_code=422,
            details={"entity": entity, "unexpected_fields": unexpected},
        )


def normalize_actor(actor_type: Any, actor_id: Any = None) -> tuple[str, str | None]:
    normalized_type = normalize_choice(actor_type, field="actor_type", allowed=BOARD_ACTOR_TYPES, default="user")
    normalized_id = normalize_text(actor_id, field="actor_id", max_length=255)
    return normalized_type, normalized_id


def normalize_board_patch(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw = dict(payload or {})
    _reject_unknown(raw, allowed=_BOARD_MUTABLE_FIELDS, entity="board")
    result: dict[str, Any] = {}
    if "title" in raw:
        result["title"] = normalize_text(raw.get("title"), field="title", max_length=255, required=True)
    if "description" in raw:
        result["description"] = normalize_text(raw.get("description"), field="description", max_length=20_000)
    if "profile" in raw:
        result["profile"] = normalize_text(raw.get("profile"), field="profile", max_length=40, required=True)
    if "settings" in raw:
        result["settings"] = redact_board_payload(require_json_mapping(raw.get("settings"), field="settings", max_bytes=64 * 1024))
    if "active_view" in raw:
        result["active_view"] = normalize_choice(raw.get("active_view"), field="active_view", allowed=BOARD_VIEWS)
    if "active_frame_id" in raw:
        result["active_frame_id"] = normalize_uuid(raw.get("active_frame_id"), field="active_frame_id")
    return result


def normalize_frame_payload(
    payload: Mapping[str, Any], *, partial: bool = False, from_checkpoint: bool = False,
) -> dict[str, Any]:
    raw = dict(payload or {})
    _reject_unknown(raw, allowed=_FRAME_MUTABLE_FIELDS | {"frame_id"}, entity="frame")
    result: dict[str, Any] = {}
    if "frame_id" in raw:
        result["frame_id"] = normalize_uuid(raw.get("frame_id"), field="frame_id", required=True)
    if not partial or "parent_frame_id" in raw:
        result["parent_frame_id"] = normalize_uuid(raw.get("parent_frame_id"), field="parent_frame_id")
    if not partial or "frame_type" in raw:
        result["frame_type"] = normalize_choice(
            raw.get("frame_type"), field="frame_type", allowed=BOARD_FRAME_TYPES, default="note"
        )
    if not partial or "custom_type" in raw:
        result["custom_type"] = normalize_text(raw.get("custom_type"), field="custom_type", max_length=80)
        if result["custom_type"] == COMPARE_PIN_FRAME_TYPE and not from_checkpoint:
            raise BoardDomainError("BOARD_COMPARE_PROVENANCE_RESERVED", "Compare evidence requires the compare pin mutation", status_code=422)
    if not partial or "title" in raw:
        result["title"] = normalize_text(raw.get("title"), field="title", max_length=255, required=True)
    if not partial or "summary" in raw:
        result["summary"] = normalize_text(raw.get("summary"), field="summary", max_length=20_000)
    if not partial or "content" in raw:
        result["content"] = redact_board_payload(
            require_json_mapping(raw.get("content"), field="content", max_bytes=MAX_FRAME_CONTENT_BYTES)
        )
    if not partial or "layout" in raw:
        result["layout"] = require_json_mapping(raw.get("layout"), field="layout", max_bytes=MAX_FRAME_LAYOUT_BYTES)
    if not partial or "order_key" in raw:
        result["order_key"] = normalize_text(raw.get("order_key"), field="order_key", max_length=80)
    if not partial or "status" in raw:
        result["status"] = normalize_text(raw.get("status") or "active", field="status", max_length=30, required=True)

    frame_type = result.get("frame_type") or raw.get("frame_type")
    custom_type = result.get("custom_type") if "custom_type" in result else raw.get("custom_type")
    if frame_type == "custom" and not str(custom_type or "").strip():
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR", "custom_type is required for custom frames", status_code=422
        )
    return result


def normalize_relation_payload(payload: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    raw = dict(payload or {})
    _reject_unknown(raw, allowed=_RELATION_MUTABLE_FIELDS | {"relation_id"}, entity="relation")
    result: dict[str, Any] = {}
    if "relation_id" in raw:
        result["relation_id"] = normalize_uuid(raw.get("relation_id"), field="relation_id", required=True)
    for field in ("source_frame_id", "target_frame_id"):
        if not partial or field in raw:
            result[field] = normalize_uuid(raw.get(field), field=field, required=True)
    if not partial or "relation_type" in raw:
        result["relation_type"] = normalize_choice(
            raw.get("relation_type"), field="relation_type", allowed=BOARD_RELATION_TYPES, default="references"
        )
    if not partial or "custom_type" in raw:
        result["custom_type"] = normalize_text(raw.get("custom_type"), field="custom_type", max_length=80)
    if not partial or "label" in raw:
        result["label"] = normalize_text(raw.get("label"), field="label", max_length=255)
    if not partial or "metadata" in raw:
        result["relation_metadata"] = redact_board_payload(
            require_json_mapping(raw.get("metadata"), field="metadata", max_bytes=64 * 1024)
        )
    source = result.get("source_frame_id")
    target = result.get("target_frame_id")
    if source is not None and target is not None and source == target:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR", "relation endpoints must be distinct", status_code=422
        )
    relation_type = result.get("relation_type") or raw.get("relation_type")
    custom_type = result.get("custom_type") if "custom_type" in result else raw.get("custom_type")
    if relation_type == "custom" and not str(custom_type or "").strip():
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR", "custom_type is required for custom relations", status_code=422
        )
    if relation_type is not None and relation_type != "custom":
        result["custom_type"] = None
    return result


def normalize_attachment_payload(payload: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    raw = dict(payload or {})
    _reject_unknown(raw, allowed=_ATTACHMENT_MUTABLE_FIELDS | {"attachment_id"}, entity="attachment")
    result: dict[str, Any] = {}
    if "attachment_id" in raw:
        result["attachment_id"] = normalize_uuid(raw.get("attachment_id"), field="attachment_id", required=True)
    if not partial or "frame_id" in raw:
        result["frame_id"] = normalize_uuid(raw.get("frame_id"), field="frame_id")
    if not partial or "attachment_kind" in raw:
        result["attachment_kind"] = normalize_choice(
            raw.get("attachment_kind"),
            field="attachment_kind",
            allowed=BOARD_ATTACHMENT_KINDS,
            default="asset",
        )
    if not partial or "role" in raw:
        result["role"] = normalize_choice(
            raw.get("role"), field="role", allowed=BOARD_ATTACHMENT_ROLES, default="reference"
        )
    if not partial or "ref_id" in raw:
        result["ref_id"] = normalize_text(raw.get("ref_id"), field="ref_id", max_length=512, required=True)
    if not partial or "ref_version" in raw:
        result["ref_version"] = normalize_text(raw.get("ref_version"), field="ref_version", max_length=80) or ""
    if not partial or "media_type" in raw:
        result["media_type"] = normalize_text(raw.get("media_type"), field="media_type", max_length=120)
    if not partial or "label" in raw:
        result["label"] = normalize_text(raw.get("label"), field="label", max_length=255)
    if not partial or "caption" in raw:
        result["caption"] = normalize_text(raw.get("caption"), field="caption", max_length=20_000)
    if not partial or "metadata" in raw:
        result["attachment_metadata"] = redact_board_payload(
            require_json_mapping(raw.get("metadata"), field="metadata", max_bytes=64 * 1024)
        )
    return result


def validate_frame_graph(frames: Iterable[Any]) -> None:
    rows = list(frames)
    frame_ids = {UUID(str(row.frame_id)) for row in rows}
    parent_map: dict[UUID, UUID] = {}
    for row in rows:
        frame_id = UUID(str(row.frame_id))
        parent_id = normalize_uuid(getattr(row, "parent_frame_id", None), field="parent_frame_id")
        if parent_id is None:
            continue
        if parent_id not in frame_ids:
            raise BoardDomainError(
                "BOARD_REFERENCE_ERROR",
                "parent_frame_id must belong to the same Board",
                status_code=422,
                details={"frame_id": str(frame_id), "parent_frame_id": str(parent_id)},
            )
        if parent_id == frame_id:
            raise BoardDomainError("BOARD_REFERENCE_ERROR", "frame cannot parent itself", status_code=422)
        parent_map[frame_id] = parent_id

    for start in parent_map:
        seen: set[UUID] = set()
        cursor = start
        while cursor in parent_map:
            if cursor in seen:
                raise BoardDomainError("BOARD_REFERENCE_ERROR", "frame parent hierarchy contains a cycle", status_code=422)
            seen.add(cursor)
            cursor = parent_map[cursor]


def validate_relation_refs(relations: Iterable[Any], *, frame_ids: set[UUID]) -> None:
    for relation in relations:
        source = UUID(str(relation.source_frame_id))
        target = UUID(str(relation.target_frame_id))
        if source not in frame_ids or target not in frame_ids:
            raise BoardDomainError(
                "BOARD_REFERENCE_ERROR",
                "relation endpoints must belong to the same Board",
                status_code=422,
                details={"source_frame_id": str(source), "target_frame_id": str(target)},
            )
        if source == target:
            raise BoardDomainError("BOARD_REFERENCE_ERROR", "relation endpoints must be distinct", status_code=422)


def validate_attachment_refs(attachments: Iterable[Any], *, frame_ids: set[UUID]) -> None:
    for attachment in attachments:
        frame_id = normalize_uuid(getattr(attachment, "frame_id", None), field="frame_id")
        if frame_id is not None and frame_id not in frame_ids:
            raise BoardDomainError(
                "BOARD_REFERENCE_ERROR",
                "attachment frame_id must belong to the same Board",
                status_code=422,
                details={"frame_id": str(frame_id)},
            )


def normalize_status(value: Any) -> str:
    return normalize_choice(value, field="status", allowed=BOARD_STATUSES, default="active")
