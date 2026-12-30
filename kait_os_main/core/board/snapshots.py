from __future__ import annotations

from typing import Any

from .contracts import MAX_CHECKPOINT_BYTES, BoardDomainError, json_size, redact_board_payload


def _row_value(row: Any, name: str, default: Any = None) -> Any:
    return getattr(row, name, default)


def build_canonical_snapshot(
    *,
    board: Any,
    frames: list[Any],
    relations: list[Any],
    attachments: list[Any],
) -> dict[str, Any]:
    snapshot = {
        "contract_version": 1,
        "board": {
            "title": _row_value(board, "title"),
            "description": _row_value(board, "description"),
            "profile": _row_value(board, "profile"),
            "status": _row_value(board, "status"),
            "active_view": _row_value(board, "active_view"),
            "active_frame_id": str(_row_value(board, "active_frame_id")) if _row_value(board, "active_frame_id") else None,
            "brief": _row_value(board, "brief"),
            "settings": _row_value(board, "settings") or {},
        },
        "frames": [
            {
                "frame_id": str(row.frame_id),
                "parent_frame_id": str(row.parent_frame_id) if row.parent_frame_id else None,
                "frame_type": row.frame_type,
                "custom_type": row.custom_type,
                "title": row.title,
                "summary": row.summary,
                "content": row.content or {},
                "layout": row.layout or {},
                "order_key": row.order_key,
                "status": row.status,
            }
            for row in frames
        ],
        "relations": [
            {
                "relation_id": str(row.relation_id),
                "source_frame_id": str(row.source_frame_id),
                "target_frame_id": str(row.target_frame_id),
                "relation_type": row.relation_type,
                "custom_type": row.custom_type or "",
                "label": row.label,
                "metadata": row.relation_metadata or {},
            }
            for row in relations
        ],
        "attachments": [
            {
                "attachment_id": str(row.attachment_id),
                "frame_id": str(row.frame_id) if row.frame_id else None,
                "attachment_kind": row.attachment_kind,
                "role": row.role,
                "ref_id": row.ref_id,
                "ref_version": row.ref_version or "",
                "media_type": row.media_type,
                "label": row.label,
                "caption": row.caption,
                "metadata": row.attachment_metadata or {},
            }
            for row in attachments
        ],
    }
    snapshot = redact_board_payload(snapshot)
    observed = json_size(snapshot)
    if observed > MAX_CHECKPOINT_BYTES:
        raise BoardDomainError(
            "BOARD_PAYLOAD_TOO_LARGE",
            "Checkpoint snapshot exceeds the serialized size limit",
            status_code=413,
            details={"max_bytes": MAX_CHECKPOINT_BYTES, "observed_bytes": observed},
        )
    return snapshot


def restore_payload(snapshot: Any) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or snapshot.get("contract_version") != 1:
        raise BoardDomainError(
            "BOARD_CHECKPOINT_INVALID", "Checkpoint snapshot is unavailable or unsupported", status_code=422
        )
    board = snapshot.get("board")
    frames = snapshot.get("frames")
    relations = snapshot.get("relations")
    attachments = snapshot.get("attachments")
    if not isinstance(board, dict) or not isinstance(frames, list) or not isinstance(relations, list) or not isinstance(attachments, list):
        raise BoardDomainError("BOARD_CHECKPOINT_INVALID", "Checkpoint snapshot is malformed", status_code=422)
    return {
        "board": dict(board),
        "frames": [dict(item) for item in frames if isinstance(item, dict)],
        "relations": [dict(item) for item in relations if isinstance(item, dict)],
        "attachments": [dict(item) for item in attachments if isinstance(item, dict)],
    }
