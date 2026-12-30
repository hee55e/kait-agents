from __future__ import annotations

import base64
import json
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.board.contracts import BoardDomainError, json_size
from kait_os_main.schemas.board import (
    BoardCreateRequest,
    BoardDerivePlanRequest,
    BoardToolRequest,
)
from kait_os_main.services.board.events import publish_board_event
from kait_os_main.services.board.service import board_service


_MUTATION_ACTIONS = frozenset({"create", "patch", "checkpoint", "restore", "link_snapshot", "archive"})
_MAX_GET_OUTPUT_CHARS = 200_000


def _uuid_or_none(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _error(
    *,
    action: str,
    board_id: UUID | str | None,
    error: dict[str, Any],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "ok": False,
        "action": action or "unknown",
        "error": error,
    }
    if board_id is not None:
        payload["board_id"] = str(board_id)
    return payload


def _validation_error(*, action: str, board_id: Any, exc: ValidationError) -> dict[str, Any]:
    issues = []
    for issue in exc.errors(include_url=False)[:20]:
        issues.append(
            {
                "path": ".".join(str(part) for part in issue.get("loc") or ()),
                "message": str(issue.get("msg") or "invalid value"),
                "type": str(issue.get("type") or "validation_error"),
            }
        )
    return _error(
        action=action,
        board_id=board_id,
        error={
            "code": "BOARD_VALIDATION_ERROR",
            "message": "Board request validation failed",
            "retryable": False,
            "details": {"issues": issues},
        },
    )


def _context_error(*, action: str, board_id: Any, code: str, message: str) -> dict[str, Any]:
    return _error(
        action=action,
        board_id=board_id,
        error={"code": code, "message": message, "retryable": False},
    )


def _encode_cursor(offset: int) -> str:
    raw = json.dumps({"offset": max(0, int(offset))}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + ("=" * (-len(cursor) % 4))
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict) or set(payload) != {"offset"}:
            raise ValueError("cursor must contain exactly one offset")
        offset = payload["offset"]
        if type(offset) is not int:
            raise ValueError("cursor offset must be an integer")
    except Exception as exc:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            "query.cursor is invalid",
            status_code=422,
            details={"field": "query.cursor"},
        ) from exc
    if offset < 0:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            "query.cursor is invalid",
            status_code=422,
            details={"field": "query.cursor"},
        )
    return offset


def _actor(context: dict[str, Any]) -> tuple[str, str]:
    ai_id = _uuid_or_none(context.get("current_ai_id") or context.get("ai_instance_id"))
    if ai_id is not None:
        return "ai", str(ai_id)
    return "user", str(context["user_id"])


def _project_summary(summary: Any) -> dict[str, Any]:
    return {
        "board_id": str(summary.board_id),
        "revision": int(summary.current_revision),
        "title": summary.title,
        "description": summary.description,
        "profile": summary.profile,
        "scope": summary.scope,
        "scope_key": summary.scope_key,
        "status": summary.status,
        "active_view": summary.active_view,
        "active_frame_id": str(summary.active_frame_id) if summary.active_frame_id else None,
        "brief": summary.brief,
        "frame_count": int(summary.frame_count),
        "relation_count": int(summary.relation_count),
        "attachment_count": int(summary.attachment_count),
        "created_at": summary.created_at.isoformat(),
        "updated_at": summary.updated_at.isoformat(),
        **({"archived_at": summary.archived_at.isoformat()} if summary.archived_at else {}),
    }


def _project_receipt(receipt: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "ok",
        "ok": True,
        "action": receipt.action,
        "board_id": str(receipt.board_id),
        "revision": int(receipt.revision),
        "changed": dict(receipt.changed or {}),
        "idempotency_replayed": bool(receipt.idempotency_replayed),
    }
    if receipt.previous_revision is not None:
        payload["previous_revision"] = int(receipt.previous_revision)
    if receipt.revision_id is not None:
        payload["revision_id"] = str(receipt.revision_id)
    if receipt.event:
        payload["event"] = receipt.event
    if receipt.snapshot_asset_ref:
        payload["snapshot_asset_ref"] = receipt.snapshot_asset_ref
    return payload


def _project_detail(detail: Any, *, max_output_chars: int, since_revision: int | None) -> dict[str, Any]:
    summary = _project_summary(detail)
    unchanged = since_revision is not None and since_revision == int(detail.current_revision)
    payload: dict[str, Any] = {
        "status": "ok",
        "ok": True,
        "action": "get",
        "board_id": str(detail.board_id),
        "revision": int(detail.current_revision),
        "projection": detail.projection,
        "board": summary,
        "frames": [] if unchanged else [item.model_dump(mode="json") for item in detail.frames],
        "relations": [] if unchanged else [item.model_dump(mode="json") for item in detail.relations],
        "attachments": [] if unchanged else [item.model_dump(mode="json") for item in detail.attachments],
        "truncated": False,
        "omitted": {},
        "next_cursor": None,
    }
    if unchanged:
        payload["unchanged_since_revision"] = True
        return payload
    if json_size(payload) <= max_output_chars:
        return payload

    return {
        "status": "ok",
        "ok": True,
        "action": "get",
        "board_id": str(detail.board_id),
        "revision": int(detail.current_revision),
        "projection": "summary",
        "requested_projection": detail.projection,
        "board": summary,
        "frames": [],
        "relations": [],
        "attachments": [],
        "truncated": True,
        "omitted": {
            "frames": len(detail.frames),
            "relations": len(detail.relations),
            "attachments": len(detail.attachments),
        },
        "next_cursor": None,
        "recovery": "Retry with query.projection='active' or explicit query.frame_ids.",
    }


async def _publish_create(*, user_id: UUID, result: Any) -> None:
    await publish_board_event(
        user_id=user_id,
        owner_profile_id=result.ai_instance_id,
        event_name="board.created",
        data={
            "board_id": str(result.board_id),
            "revision": result.current_revision,
            "previous_revision": None,
            "action": "create",
            "status": "committed",
            "changed": {
                "frame_ids": [],
                "relation_ids": [],
                "attachment_ids": [],
                "counts": {
                    "frames": result.frame_count,
                    "relations": result.relation_count,
                    "attachments": result.attachment_count,
                },
                "refetch_required": True,
            },
        },
    )


async def _publish_receipt(*, db: Any, user_id: UUID, receipt: Any) -> None:
    if not receipt.event:
        return
    owned = await board_service._owned_board(db, user_id=user_id, board_id=receipt.board_id)
    changed = dict(receipt.changed or {})
    await publish_board_event(
        user_id=user_id,
        owner_profile_id=owned.ai_instance_id,
        event_name=receipt.event,
        data={
            "board_id": str(receipt.board_id),
            "revision": receipt.revision,
            "previous_revision": receipt.previous_revision,
            "action": receipt.action,
            "status": "committed",
            "changed": {
                "frame_ids": [],
                "relation_ids": [],
                "attachment_ids": [],
                "counts": {
                    "frames": sum(int(value or 0) for key, value in changed.items() if key.startswith("frame")),
                    "relations": sum(int(value or 0) for key, value in changed.items() if key.startswith("relation")),
                    "attachments": sum(int(value or 0) for key, value in changed.items() if key.startswith("attachment")),
                },
                "refetch_required": bool(changed),
            },
        },
    )


def _create_request(payload: dict[str, Any], *, context: dict[str, Any]) -> BoardCreateRequest:
    normalized = dict(payload)
    scope = str(normalized.get("scope") or "session").strip().lower()
    current_session = _uuid_or_none(context.get("session_id"))
    current_ai = _uuid_or_none(context.get("current_ai_id") or context.get("ai_instance_id"))

    if scope == "project":
        raise BoardDomainError(
            "BOARD_PROJECT_SCOPE_DISABLED",
            "Project-scoped Board creation is disabled until a project ACL authority is available",
            status_code=409,
            details={"allowed_scopes": ["session", "ai", "user"]},
        )
    if scope == "session":
        requested = _uuid_or_none(normalized.get("session_id"))
        if current_session is None:
            raise BoardDomainError(
                "BOARD_CONTEXT_REQUIRED",
                "Session-scoped Board creation requires the current authorized session context",
                status_code=422,
            )
        if requested is not None and requested != current_session:
            raise BoardDomainError(
                "BOARD_SCOPE_MISMATCH",
                "request.session_id must match the current authorized session",
                status_code=403,
            )
        normalized["session_id"] = current_session
        normalized.pop("ai_instance_id", None)
        normalized.pop("project_id", None)
    elif scope == "ai":
        requested = _uuid_or_none(normalized.get("ai_instance_id"))
        if current_ai is None:
            raise BoardDomainError(
                "BOARD_CONTEXT_REQUIRED",
                "AI-scoped Board creation requires the current authorized AI context",
                status_code=422,
            )
        if requested is not None and requested != current_ai:
            raise BoardDomainError(
                "BOARD_SCOPE_MISMATCH",
                "request.ai_instance_id must match the current authorized AI",
                status_code=403,
            )
        normalized["ai_instance_id"] = current_ai
        normalized.pop("session_id", None)
        normalized.pop("project_id", None)
    else:
        normalized.pop("session_id", None)
        normalized.pop("ai_instance_id", None)
        normalized.pop("project_id", None)
    return BoardCreateRequest.model_validate(normalized)


def _normalize_dynamic_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Re-nest request fields expanded by the generic native invoker.

    NativeToolsHandler intentionally expands a root ``request`` object before
    signature-aware invocation. Board keeps a compact public five-field envelope,
    so this adapter restores those action-owned fields before Pydantic admission.
    """
    raw = dict(params or {})
    root_fields = {"action", "board_id", "if_revision", "request", "query"}
    flattened = {key: raw.pop(key) for key in list(raw) if key not in root_fields}
    if not flattened:
        return raw

    nested = raw.get("request")
    if nested is None:
        nested_payload: dict[str, Any] = {}
    elif isinstance(nested, dict):
        nested_payload = dict(nested)
    else:
        # Preserve the invalid value so BoardToolRequest remains the sole
        # validation owner for the public envelope.
        return {**raw, **flattened}

    duplicates = sorted(set(nested_payload) & set(flattened))
    if duplicates:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            "Board request fields must have a single owner",
            status_code=422,
            details={"duplicate_fields": duplicates},
        )
    raw["request"] = {**nested_payload, **flattened}
    return raw


async def board(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Thin action-first adapter over the Native Board domain service."""
    source = dict(params or {})
    action = str(source.get("action") or "").strip().lower()
    board_id = source.get("board_id")
    try:
        raw = _normalize_dynamic_params(source)
        request = BoardToolRequest.model_validate(raw)
    except BoardDomainError as exc:
        return _error(action=action, board_id=board_id, error=exc.to_error())
    except ValidationError as exc:
        return _validation_error(action=action, board_id=board_id, exc=exc)

    context = context or {}
    db = context.get("db")
    if db is None:
        return _context_error(
            action=request.action,
            board_id=request.board_id,
            code="BOARD_DB_CONTEXT_REQUIRED",
            message="Board requires the current database execution context",
        )
    user_id = _uuid_or_none(context.get("user_id"))
    if user_id is None:
        return _context_error(
            action=request.action,
            board_id=request.board_id,
            code="BOARD_USER_CONTEXT_REQUIRED",
            message="Board requires the authenticated user context",
        )

    actor_type, actor_id = _actor({**context, "user_id": user_id})
    try:
        if request.action == "create":
            create_request = _create_request(request.request, context=context)
            result = await board_service.create_board(
                db,
                user_id=user_id,
                request=create_request,
                actor_type=actor_type,
                actor_id=actor_id,
            )
            await _publish_create(user_id=user_id, result=result)
            return {
                "status": "ok",
                "ok": True,
                "action": "create",
                "board_id": str(result.board_id),
                "revision": int(result.current_revision),
                "changed": {"board": 1, "frames": int(result.frame_count)},
                "idempotency_replayed": False,
                "summary": "Board created.",
            }

        if request.action == "list":
            query = request.query
            offset = _decode_cursor(query.get("cursor"))
            limit = int(query.get("limit", 20))
            result = await board_service.list_boards(
                db,
                user_id=user_id,
                scope=query.get("scope"),
                session_id=query.get("session_id"),
                ai_instance_id=query.get("ai_instance_id"),
                status=query.get("status", "active"),
                limit=limit,
                offset=offset,
                include_lookahead=True,
            )
            return {
                "status": "ok",
                "ok": True,
                "action": "list",
                "boards": [_project_summary(item) for item in result.boards],
                "count": len(result.boards),
                "next_cursor": _encode_cursor(int(result.next_cursor)) if result.next_cursor is not None else None,
            }

        if request.action == "get":
            query = request.query
            since_revision = query.get("since_revision")
            result = await board_service.get_board(
                db,
                user_id=user_id,
                board_id=request.board_id,
                view=query.get("projection", "full"),
                frame_ids=query.get("frame_ids") or None,
            )
            if since_revision is not None and int(since_revision) > int(result.current_revision):
                raise BoardDomainError(
                    "BOARD_REVISION_CONFLICT",
                    "query.since_revision is ahead of the current Board revision",
                    status_code=409,
                    details={
                        "expected_max_revision": int(result.current_revision),
                        "observed_revision": int(since_revision),
                    },
                )
            return _project_detail(
                result,
                max_output_chars=min(int(query.get("max_output_chars", 50_000)), _MAX_GET_OUTPUT_CHARS),
                since_revision=int(since_revision) if since_revision is not None else None,
            )

        if request.action == "patch":
            receipt = await board_service.apply_patch(
                db,
                user_id=user_id,
                board_id=request.board_id,
                base_revision=request.if_revision,
                operations=request.request["operations"],
                actor_type=actor_type,
                actor_id=actor_id,
                message=request.request.get("message"),
                idempotency_key=request.request["idempotency_key"],
            )
        elif request.action == "checkpoint":
            receipt = await board_service.checkpoint(
                db,
                user_id=user_id,
                board_id=request.board_id,
                base_revision=request.if_revision,
                actor_type=actor_type,
                actor_id=actor_id,
                message=request.request.get("message"),
                session_compaction_snapshot_id=request.request.get("session_compaction_snapshot_id"),
                selection_digest=request.request.get("selection_digest"),
                idempotency_key=request.request["idempotency_key"],
            )
        elif request.action == "restore":
            receipt = await board_service.restore(
                db,
                user_id=user_id,
                board_id=request.board_id,
                base_revision=request.if_revision,
                checkpoint_revision=request.request["checkpoint_revision"],
                actor_type=actor_type,
                actor_id=actor_id,
                message=request.request.get("message"),
                idempotency_key=request.request["idempotency_key"],
            )
        elif request.action == "link_snapshot":
            receipt = await board_service.link_snapshot(
                db,
                user_id=user_id,
                board_id=request.board_id,
                base_revision=request.if_revision,
                asset_ref=request.request["asset_ref"],
                captured_revision=request.request["captured_revision"],
                media_type=request.request.get("media_type"),
                metadata=request.request.get("metadata"),
                actor_type=actor_type,
                actor_id=actor_id,
                idempotency_key=request.request["idempotency_key"],
            )
        elif request.action == "derive_plan":
            result = await board_service.derive_plan(
                db,
                user_id=user_id,
                board_id=request.board_id,
                request=BoardDerivePlanRequest.model_validate(request.request),
            )
            plan_call = {"action": "set", **dict(result["plan"]), "todos": []}
            return {
                "status": "ok",
                "ok": True,
                "action": "derive_plan",
                "board_id": str(request.board_id),
                "source_revision": int(result["board_revision"]),
                "source_frame_ids": list(result["source_frame_ids"]),
                "mode": "draft",
                "applied": False,
                "plan_call": plan_call,
            }
        elif request.action == "context":
            result = await board_service.context(
                db,
                user_id=user_id,
                board_id=request.board_id,
                detail=request.query.get("detail", "brief"),
                frame_ids=request.query.get("frame_ids") or None,
                max_chars=int(request.query.get("max_chars", 50_000)),
            )
            return {"status": "ok", "ok": True, "action": "context", **result.model_dump(mode="json")}
        elif request.action == "archive":
            receipt = await board_service.archive(
                db,
                user_id=user_id,
                board_id=request.board_id,
                base_revision=request.if_revision,
                actor_type=actor_type,
                actor_id=actor_id,
                idempotency_key=request.request["idempotency_key"],
            )
        else:  # pragma: no cover - Literal + model validation keep this unreachable
            raise BoardDomainError("BOARD_VALIDATION_ERROR", "Unsupported Board action", status_code=422)

        await _publish_receipt(db=db, user_id=user_id, receipt=receipt)
        return _project_receipt(receipt)
    except BoardDomainError as exc:
        if request.action in _MUTATION_ACTIONS:
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                await rollback()
        return _error(action=request.action, board_id=request.board_id, error=exc.to_error())
    except ValidationError as exc:
        return _validation_error(action=request.action, board_id=request.board_id, exc=exc)


__all__ = ["board"]
