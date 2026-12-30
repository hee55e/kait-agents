from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError

from kait_os_main.core.board.contracts import BOARD_VIEWS, BoardDomainError, normalize_uuid
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.schemas.board import (
    BoardCheckpointRequest,
    BoardCreateRequest,
    BoardContextResponse,
    BoardDetailResponse,
    BoardMutationReceipt,
    BoardPatchOperation,
    BoardPatchRequest,
)
from kait_os_main.core.runtime.service_ports import get_board_service, publish_board_event

logger = logging.getLogger(__name__)

_BOARD_STREAM_STOP = "__board_viewport_stream_stop__"
_MUTATING_ACTIONS = {"create_board", "set_view", "select_frame", "apply_patch", "checkpoint"}
_BOARD_CONFIG_KEYS = {
    "board_id",
    "create_if_missing",
    "initial_view",
    "initial_frame_id",
    "readonly",
}
_VIEWPORT_AUTHORITY_CONFIG_KEYS = {
    "owner_profile_id",
    "bound_ai_id",
    "bound_ai_instance_id",
    "spatial_mode",
    "authority_profile",
    "authority_owner_kind",
    "semantic_owner_id",
    "operator_ai_id",
    "handoff_policy",
    "interrupt_policy",
    "canvas_node_id",
    "bind_mode",
    "canvas_scope_key",
    "canvas_target_ai_id",
    "current_user_id",
    "current_ai_id",
}


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


def _changed_event_projection(changed: dict[str, Any]) -> dict[str, Any]:
    frame_count = sum(int(value or 0) for key, value in changed.items() if key.startswith("frame"))
    relation_count = sum(int(value or 0) for key, value in changed.items() if key.startswith("relation"))
    attachment_count = sum(
        int(value or 0) for key, value in changed.items() if key.startswith("attachment")
    )
    return {
        "frame_ids": [],
        "relation_ids": [],
        "attachment_ids": [],
        "counts": {
            "frames": frame_count,
            "relations": relation_count,
            "attachments": attachment_count,
        },
        "refetch_required": bool(changed),
    }


class BoardViewportSession(BaseViewportSession):
    """Thin Viewport bridge over the canonical Native Board service.

    The session owns transport lifecycle, a revision-tagged process-local read
    cache, and renderer receipts. BoardService/repository remain the only durable
    Board state owners. ``self.state`` deliberately stores identity/cursor/count
    projection only so Viewport Redis/session metadata never duplicates Frames,
    Relations, Attachments, or revision bodies.
    """

    slot_type = "board"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # Viewport persistence may retain config/metadata, so keep only canonical
        # Board identity/view controls plus the shared authority projection. Board
        # document payloads and revision bodies must never enter the Viewport store.
        self.config = {
            key: value
            for key, value in self.config.items()
            if key in _BOARD_CONFIG_KEYS or key in _VIEWPORT_AUTHORITY_CONFIG_KEYS
        }
        self._service = get_board_service()
        self._event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._board_cache: dict[str, Any] | None = None
        self._cache_revision: int | None = None
        self._requested_board_id = self._optional_uuid(self.config.get("board_id"), field="board_id")
        self._readonly = bool(self.config.get("readonly", False))
        requested_view = str(self.config.get("initial_view") or "overview").strip().lower()
        self._requested_view = requested_view if requested_view in BOARD_VIEWS else "overview"
        self._requested_frame_id = self._optional_uuid(
            self.config.get("initial_frame_id"), field="initial_frame_id"
        )
        self.update_state(
            lifecycle="idle",
            board_id=str(self._requested_board_id) if self._requested_board_id else None,
            revision=None,
            cache_revision=None,
            readonly=self._readonly,
            requested_view=self._requested_view,
            requested_frame_id=(str(self._requested_frame_id) if self._requested_frame_id else None),
            error=None,
        )

    async def start(self) -> None:
        self._running = True
        self.status = ViewportSessionStatus.RUNNING
        try:
            if self._requested_board_id is not None:
                await self._load_board(
                    self._requested_board_id,
                    action="open_board",
                    emit=False,
                    receipt_type="board_open_receipt",
                )
                return
            if bool(self.config.get("create_if_missing", False)):
                await self._create_from_config(emit=False)
                return
            self.update_state(lifecycle="idle", error=None)
        except BoardDomainError as exc:
            # Missing/foreign Boards are a renderer-visible unavailable state, not
            # a Viewport runtime bootstrap failure. The session remains open so
            # Studio can show the canonical 404 receipt and select another Board.
            await self._error_receipt(action="open_board", error=exc, emit=False)

    async def stop(self) -> None:
        self._running = False
        self.status = ViewportSessionStatus.STOPPED
        self.update_state(lifecycle="stopped")
        self._board_cache = None
        self._cache_revision = None
        self._wake_stream_waiters()

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        yield self._current_state_event()
        while self._running:
            try:
                event = await asyncio.wait_for(self._event_queue.get(), timeout=15)
            except TimeoutError:
                if self._running:
                    yield {"type": "keepalive", "timestamp": _timestamp()}
                continue
            if event.get("type") == _BOARD_STREAM_STOP or not self._running:
                break
            yield event

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        normalized_action = str(action or "").strip().lower()
        payload = dict(params or {})
        if self._readonly and normalized_action in _MUTATING_ACTIONS:
            return await self._error_receipt(
                action=normalized_action,
                error=BoardDomainError(
                    "BOARD_VIEWPORT_READONLY",
                    "Board viewport is read-only",
                    status_code=409,
                ),
            )
        try:
            if normalized_action == "open_board":
                board_id = self._required_board_id(payload.get("board_id"))
                return await self._load_board(
                    board_id,
                    action=normalized_action,
                    receipt_type="board_open_receipt",
                )
            if normalized_action == "create_board":
                return await self._create_board(payload)
            if normalized_action == "set_view":
                return await self._set_view(payload)
            if normalized_action == "select_frame":
                return await self._select_frame(payload)
            if normalized_action == "apply_patch":
                return await self._apply_patch(payload)
            if normalized_action == "checkpoint":
                return await self._checkpoint(payload)
            if normalized_action == "request_snapshot":
                return await self._request_snapshot(payload)
            if normalized_action == "focus_selection":
                return await self._focus_selection(payload)
            if normalized_action in {"refresh", "reload"}:
                board_id = self._required_board_id(payload.get("board_id"))
                return await self._load_board(
                    board_id,
                    action="refresh",
                    receipt_type="board_reload_receipt",
                )
            return await self._error_receipt(
                action=normalized_action,
                error=BoardDomainError(
                    "BOARD_VIEWPORT_UNKNOWN_ACTION",
                    f"Unknown Board viewport action: {normalized_action}",
                    status_code=422,
                ),
            )
        except BoardDomainError as exc:
            return await self._error_receipt(action=normalized_action, error=exc)
        except ValidationError as exc:
            return await self._error_receipt(
                action=normalized_action,
                error=BoardDomainError(
                    "BOARD_VALIDATION_ERROR",
                    "Invalid Board viewport action payload",
                    status_code=422,
                    details={"errors": exc.errors(include_url=False)},
                ),
            )
        except Exception as exc:  # pragma: no cover - defensive normalization
            logger.error("Board viewport action '%s' failed: %s", normalized_action, exc, exc_info=True)
            return await self._error_receipt(
                action=normalized_action,
                error=BoardDomainError(
                    "BOARD_VIEWPORT_ACTION_FAILED",
                    "Board viewport action failed",
                    status_code=500,
                ),
            )

    async def _create_from_config(self, *, emit: bool) -> dict[str, Any]:
        create_payload: dict[str, Any] = {
            "idempotency_key": f"viewport-create:{self.session_id}",
            "title": "Untitled Board",
        }
        if self.bound_ai_id:
            create_payload.update(scope="ai", ai_instance_id=self.bound_ai_id)
        else:
            create_payload["scope"] = "user"
        return await self._create_board(create_payload, emit=emit)

    async def _create_board(self, params: dict[str, Any], *, emit: bool = True) -> dict[str, Any]:
        user_id = self._required_user_id()
        request_payload = dict(params.get("request") or params)
        if "scope" not in request_payload:
            if self.bound_ai_id:
                request_payload.update(scope="ai", ai_instance_id=self.bound_ai_id)
            else:
                request_payload["scope"] = "user"
        if request_payload.get("scope") in {"session", "ai"} and not request_payload.get("ai_instance_id"):
            if self.bound_ai_id:
                request_payload["ai_instance_id"] = self.bound_ai_id
        request = BoardCreateRequest.model_validate(request_payload)
        if emit:
            await self._emit_loading(action="create_board", board_id=None)
        from kait_os_main.db_models import database as database_module

        async with database_module.AsyncSessionLocal() as db:
            try:
                board = await self._service.create_board(
                    db,
                    user_id=user_id,
                    request=request,
                    actor_type="user",
                    actor_id=str(user_id),
                )
            except Exception:
                await db.rollback()
                raise
        self._requested_board_id = board.board_id
        self.config["board_id"] = str(board.board_id)
        self._apply_board_projection(board)
        await publish_board_event(
            user_id=user_id,
            owner_profile_id=board.ai_instance_id,
            event_name="board.created",
            data={
                "board_id": str(board.board_id),
                "revision": board.current_revision,
                "previous_revision": None,
                "action": "create",
                "status": "committed",
                "changed": {
                    "frame_ids": [],
                    "relation_ids": [],
                    "attachment_ids": [],
                    "counts": {
                        "frames": board.frame_count,
                        "relations": board.relation_count,
                        "attachments": board.attachment_count,
                    },
                    "refetch_required": True,
                },
            },
        )
        receipt = {
            "success": True,
            "ok": True,
            "type": "board_create_receipt",
            "action": "create_board",
            "status": "created",
            "board_id": str(board.board_id),
            "revision": board.current_revision,
            "previous_revision": None,
        }
        if emit:
            await self._emit("board_delta", receipt)
            await self._emit_board_state()
        return receipt

    async def _load_board(
        self,
        board_id: UUID,
        *,
        action: str,
        receipt_type: str,
        emit: bool = True,
    ) -> dict[str, Any]:
        user_id = self._required_user_id()
        previous_revision = self._cache_revision
        self._requested_board_id = board_id
        self.config["board_id"] = str(board_id)
        if emit:
            await self._emit_loading(action=action, board_id=board_id)
        from kait_os_main.db_models import database as database_module

        async with database_module.AsyncSessionLocal() as db:
            try:
                board = await self._service.get_board(
                    db,
                    user_id=user_id,
                    board_id=board_id,
                    view="full",
                )
            except Exception:
                await db.rollback()
                raise
        self._requested_board_id = board.board_id
        self.config["board_id"] = str(board.board_id)
        self._apply_board_projection(board)
        receipt = {
            "success": True,
            "ok": True,
            "type": receipt_type,
            "action": action,
            "status": "reloaded" if receipt_type == "board_reload_receipt" else "opened",
            "board_id": str(board.board_id),
            "revision": board.current_revision,
            "previous_revision": previous_revision,
            "changed": previous_revision is not None and previous_revision != board.current_revision,
            "reload": {"required": False, "action": "refresh"},
        }
        if emit:
            await self._emit("board_delta", receipt)
            await self._emit_board_state()
        return receipt

    async def _set_view(self, params: dict[str, Any]) -> dict[str, Any]:
        view = str(params.get("view") or params.get("active_view") or "").strip().lower()
        if view not in BOARD_VIEWS:
            raise BoardDomainError(
                "BOARD_VALIDATION_ERROR",
                f"Unsupported Board view: {view}",
                status_code=422,
            )
        return await self._patch_with_viewport_action(
            "set_view",
            params,
            [BoardPatchOperation(op="set_cursor", entity="board", patch={"active_view": view})],
        )

    async def _select_frame(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_frame_id = params.get("frame_id")
        frame_id = None if raw_frame_id in (None, "") else normalize_uuid(raw_frame_id, field="frame_id")
        return await self._patch_with_viewport_action(
            "select_frame",
            params,
            [
                BoardPatchOperation(
                    op="set_cursor",
                    entity="board",
                    patch={"active_frame_id": frame_id},
                )
            ],
        )

    async def _apply_patch(self, params: dict[str, Any]) -> dict[str, Any]:
        payload = dict(params.get("request") or params)
        request = BoardPatchRequest.model_validate(payload)
        return await self._run_patch(
            viewport_action="apply_patch",
            board_id=self._mutation_board_id(params.get("board_id")),
            request=request,
        )

    async def _patch_with_viewport_action(
        self,
        viewport_action: str,
        params: dict[str, Any],
        operations: list[BoardPatchOperation],
    ) -> dict[str, Any]:
        request = BoardPatchRequest(
            idempotency_key=str(params.get("idempotency_key") or ""),
            base_revision=int(params.get("base_revision") or params.get("if_revision") or 0),
            operations=operations,
            message=params.get("message"),
        )
        return await self._run_patch(
            viewport_action=viewport_action,
            board_id=self._mutation_board_id(params.get("board_id")),
            request=request,
        )

    async def _run_patch(
        self,
        *,
        viewport_action: str,
        board_id: UUID,
        request: BoardPatchRequest,
    ) -> dict[str, Any]:
        user_id = self._required_user_id()
        await self._emit_loading(action=viewport_action, board_id=board_id)
        from kait_os_main.db_models import database as database_module

        async with database_module.AsyncSessionLocal() as db:
            try:
                mutation = await self._service.apply_patch(
                    db,
                    user_id=user_id,
                    board_id=board_id,
                    base_revision=request.base_revision,
                    operations=request.operations,
                    actor_type="user",
                    actor_id=str(user_id),
                    message=request.message,
                    idempotency_key=request.idempotency_key,
                )
                board = await self._service.get_board(
                    db, user_id=user_id, board_id=board_id, view="full"
                )
            except Exception:
                await db.rollback()
                raise
        return await self._finalize_mutation(
            viewport_action=viewport_action,
            mutation=mutation,
            board=board,
        )

    async def _checkpoint(self, params: dict[str, Any]) -> dict[str, Any]:
        board_id = self._mutation_board_id(params.get("board_id"))
        user_id = self._required_user_id()
        request = BoardCheckpointRequest.model_validate(dict(params.get("request") or params))
        await self._emit_loading(action="checkpoint", board_id=board_id)
        from kait_os_main.db_models import database as database_module

        async with database_module.AsyncSessionLocal() as db:
            try:
                mutation = await self._service.checkpoint(
                    db,
                    user_id=user_id,
                    board_id=board_id,
                    base_revision=request.base_revision,
                    actor_type="user",
                    actor_id=str(user_id),
                    message=request.message,
                    session_compaction_snapshot_id=request.session_compaction_snapshot_id,
                    selection_digest=request.selection_digest,
                    idempotency_key=request.idempotency_key,
                )
                board = await self._service.get_board(
                    db, user_id=user_id, board_id=board_id, view="full"
                )
            except Exception:
                await db.rollback()
                raise
        return await self._finalize_mutation(
            viewport_action="checkpoint",
            mutation=mutation,
            board=board,
        )

    async def _finalize_mutation(
        self,
        *,
        viewport_action: str,
        mutation: BoardMutationReceipt,
        board: BoardDetailResponse,
    ) -> dict[str, Any]:
        self._apply_board_projection(board)
        receipt = mutation.model_dump(mode="json")
        response = {
            "success": True,
            "ok": True,
            "type": "board_mutation_receipt",
            "viewport_action": viewport_action,
            "status": "committed",
            **receipt,
            "reload": {"required": False, "action": "refresh"},
        }
        if mutation.event:
            await publish_board_event(
                user_id=self._required_user_id(),
                owner_profile_id=board.ai_instance_id,
                event_name=mutation.event,
                data={
                    "board_id": str(mutation.board_id),
                    "revision": mutation.revision,
                    "previous_revision": mutation.previous_revision,
                    "action": mutation.action,
                    "status": "committed",
                    "changed": _changed_event_projection(mutation.changed),
                },
            )
        await self._emit("board_delta", response)
        await self._emit_board_state()
        return response

    async def _request_snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        board_id = self._required_board_id(params.get("board_id"))
        revision = self._required_loaded_revision(board_id)
        receipt = {
            "success": True,
            "ok": True,
            "type": "board_snapshot_request_receipt",
            "action": "request_snapshot",
            "status": "requested",
            "request_id": str(params.get("request_id") or uuid4()),
            "board_id": str(board_id),
            "captured_revision": revision,
            "view": str(params.get("view") or self.state.get("active_view") or self._requested_view),
            "selection": dict(params.get("selection") or {}),
        }
        await self._emit("board_snapshot_requested", receipt)
        return receipt

    async def _focus_selection(self, params: dict[str, Any]) -> dict[str, Any]:
        board_id = self._required_board_id(params.get("board_id"))
        revision = self._required_loaded_revision(board_id)
        receipt = {
            "success": True,
            "ok": True,
            "type": "board_focus_receipt",
            "action": "focus_selection",
            "status": "requested",
            "board_id": str(board_id),
            "revision": revision,
            "selection": dict(params.get("selection") or {}),
        }
        await self._emit("board_focus_requested", receipt)
        return receipt

    async def build_viewport_context(
        self,
        *,
        profile: str = "turn_context",
        budget: dict[str, Any] | None = None,
        detail: str | None = None,
        frame_ids: list[UUID] | None = None,
    ) -> dict[str, Any]:
        """Build a send-time Board projection against the exact cached revision.

        The Viewport session supplies only identity/cursor/selection inputs. The
        Board service remains the projection and digest owner, and rejects a
        stale cached revision rather than substituting the latest Board state.
        """
        board_id = self._required_board_id()
        basis_revision = self._required_loaded_revision(board_id)
        user_id = self._required_user_id()
        normalized_detail = str(detail or "").strip().lower()
        selected_frame_ids = sorted(
            {UUID(str(value)) for value in frame_ids or []},
            key=str,
        )
        if not normalized_detail:
            if selected_frame_ids:
                normalized_detail = "selected"
            elif self.state.get("active_frame_id"):
                normalized_detail = "active"
            else:
                normalized_detail = "brief"
        if normalized_detail == "selected" and not selected_frame_ids:
            active_frame_id = self.state.get("active_frame_id")
            if active_frame_id:
                selected_frame_ids = [UUID(str(active_frame_id))]
        budget_payload = dict(budget or {})
        max_chars = int(budget_payload.get("max_chars") or 50_000)

        from kait_os_main.db_models import database as database_module

        async with database_module.AsyncSessionLocal() as db:
            try:
                projection = await self._service.context(
                    db,
                    user_id=user_id,
                    board_id=board_id,
                    detail=normalized_detail,
                    frame_ids=selected_frame_ids,
                    max_chars=max_chars,
                    expected_revision=basis_revision,
                )
            except Exception:
                await db.rollback()
                raise
        return self._viewport_context_envelope(
            projection,
            profile=str(profile or "turn_context").strip() or "turn_context",
        )

    def _viewport_context_envelope(
        self,
        projection: BoardContextResponse,
        *,
        profile: str,
    ) -> dict[str, Any]:
        descriptor = projection.projection_descriptor.model_dump(mode="json")
        return {
            "context_version": "v1",
            "profile": profile,
            "viewport": {
                "session_id": self.session_id,
                "slot_type": self.slot_type,
                "viewport_id": self.session_id,
            },
            "focus_element": {
                "element_id": (
                    str(projection.selected_frame_ids[0])
                    if projection.selected_frame_ids
                    else self.state.get("active_frame_id")
                ),
                "element_type": "board_frame",
                "attributes": {
                    "board_id": str(projection.board_id),
                    "basis_revision": projection.revision,
                    "detail": projection.detail,
                    "selected_frame_ids": [str(value) for value in projection.selected_frame_ids],
                },
            },
            "state": {
                "board_id": str(projection.board_id),
                "revision": projection.revision,
                "title": self.state.get("title"),
                "active_view": self.state.get("active_view"),
                "active_frame_id": self.state.get("active_frame_id"),
                "detail": projection.detail,
                "brief": projection.brief,
                "frames": list(projection.frames),
                "relations": list(projection.relations),
                "attachments": list(projection.attachments),
                "selected_frame_ids": [str(value) for value in projection.selected_frame_ids],
                "trust": projection.trust,
                "projection_descriptor": descriptor,
            },
            "attachments": [],
            "meta": {
                "generated_at": _timestamp(),
                "truncated": projection.truncated,
                "budget": dict(projection.budget),
                "omitted": dict(projection.omitted),
                "board_projection_descriptor": descriptor,
            },
        }

    def _apply_board_projection(self, board: BoardDetailResponse) -> None:
        payload = board.model_dump(mode="json")
        self._requested_board_id = board.board_id
        self.config["board_id"] = str(board.board_id)
        self._board_cache = payload
        self._cache_revision = int(board.current_revision)
        self.update_state(
            lifecycle="ready",
            board_id=str(board.board_id),
            revision=board.current_revision,
            cache_revision=board.current_revision,
            title=board.title,
            status=board.status,
            scope=board.scope,
            ai_instance_id=str(board.ai_instance_id) if board.ai_instance_id else None,
            session_binding_id=str(board.session_id) if board.session_id else None,
            active_view=board.active_view,
            active_frame_id=str(board.active_frame_id) if board.active_frame_id else None,
            frame_count=board.frame_count,
            relation_count=board.relation_count,
            attachment_count=board.attachment_count,
            readonly=self._readonly,
            error=None,
        )

    def _current_state_event(self) -> dict[str, Any]:
        if self._board_cache is not None:
            return self._board_state_event()
        error = self.state.get("error")
        if isinstance(error, dict):
            return {"type": "board_error", "data": error, "timestamp": _timestamp()}
        return {
            "type": "board_state",
            "data": {
                "status": self.state.get("lifecycle", "idle"),
                "board_id": self.state.get("board_id"),
                "revision": self.state.get("revision"),
                "board": None,
                "readonly": self._readonly,
            },
            "timestamp": _timestamp(),
        }

    def _board_state_event(self) -> dict[str, Any]:
        return {
            "type": "board_state",
            "data": {
                "status": "ready",
                "board_id": self.state.get("board_id"),
                "revision": self._cache_revision,
                "cache_revision": self._cache_revision,
                "board": self._board_cache,
                "readonly": self._readonly,
                "source": "board_service",
            },
            "timestamp": _timestamp(),
        }

    async def _emit_board_state(self) -> None:
        await self._put_event(self._board_state_event())

    async def _emit_loading(self, *, action: str, board_id: UUID | None) -> None:
        self.update_state(lifecycle="loading", error=None)
        await self._emit(
            "board_loading",
            {
                "status": "loading",
                "action": action,
                "board_id": str(board_id) if board_id else None,
                "revision": self._cache_revision,
            },
        )

    async def _error_receipt(
        self,
        *,
        action: str,
        error: BoardDomainError,
        emit: bool = True,
    ) -> dict[str, Any]:
        board_id = str(self._requested_board_id) if self._requested_board_id else self.state.get("board_id")
        is_not_found = error.code == "BOARD_NOT_FOUND"
        is_conflict = error.code in {"BOARD_REVISION_CONFLICT", "BOARD_ENTITY_REVISION_CONFLICT"}
        current_revision = error.details.get("current_revision", self._cache_revision)
        reload_receipt = {
            "required": bool(is_conflict),
            "action": "refresh",
            "reason": "revision_conflict" if is_conflict else None,
            "board_id": board_id,
            "current_revision": current_revision,
        }
        receipt = {
            "success": False,
            "ok": False,
            "type": "board_error",
            "action": action,
            "status": "not_found" if is_not_found else "conflict" if is_conflict else "error",
            "board_id": board_id,
            "revision": self._cache_revision,
            "error_code": error.code,
            "error": error.message,
            "details": dict(error.details),
            "reload": reload_receipt,
        }
        if is_not_found:
            self._board_cache = None
            self._cache_revision = None
            self.update_state(lifecycle="unavailable", revision=None, cache_revision=None, error=receipt)
        elif is_conflict:
            self.update_state(lifecycle="conflict", error=receipt)
        else:
            self.update_state(lifecycle="error", error=receipt)
        if emit:
            await self._emit("board_error", receipt)
        return receipt

    async def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        await self._put_event({"type": event_type, "data": data, "timestamp": _timestamp()})

    async def _put_event(self, event: dict[str, Any]) -> None:
        try:
            self._event_queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._event_queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - another producer won the slot
                logger.warning("Board viewport event queue full; dropping %s", event.get("type"))

    def _wake_stream_waiters(self) -> None:
        try:
            self._event_queue.put_nowait({"type": _BOARD_STREAM_STOP, "timestamp": _timestamp()})
        except asyncio.QueueFull:
            pass

    def _required_user_id(self) -> UUID:
        if self.user_id is None:
            raise BoardDomainError(
                "BOARD_AUTH_REQUIRED",
                "Authenticated user is required for Board viewport access",
                status_code=401,
            )
        try:
            return UUID(str(self.user_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise BoardDomainError(
                "BOARD_AUTH_REQUIRED",
                "Board viewport user identity must be a UUID",
                status_code=401,
            ) from exc

    def _required_board_id(self, value: Any = None) -> UUID:
        candidate = value if value not in (None, "") else self._requested_board_id
        if candidate in (None, ""):
            raise BoardDomainError(
                "BOARD_VALIDATION_ERROR",
                "board_id is required",
                status_code=422,
            )
        return normalize_uuid(candidate, field="board_id", required=True)  # type: ignore[return-value]

    def _mutation_board_id(self, value: Any = None) -> UUID:
        board_id = self._required_board_id(value)
        if self._requested_board_id is None or self._cache_revision is None:
            raise BoardDomainError(
                "BOARD_VIEWPORT_NOT_LOADED",
                "Board must be loaded before mutation",
                status_code=409,
                details={"board_id": str(board_id)},
            )
        if board_id != self._requested_board_id:
            raise BoardDomainError(
                "BOARD_VIEWPORT_IDENTITY_MISMATCH",
                "Mutation board_id does not match the Board opened in this viewport",
                status_code=409,
                details={
                    "requested_board_id": str(board_id),
                    "loaded_board_id": str(self._requested_board_id),
                },
            )
        return board_id

    @staticmethod
    def _optional_uuid(value: Any, *, field: str) -> UUID | None:
        return normalize_uuid(value, field=field) if value not in (None, "") else None

    def _required_loaded_revision(self, board_id: UUID) -> int:
        if self._requested_board_id != board_id or self._cache_revision is None:
            raise BoardDomainError(
                "BOARD_VIEWPORT_NOT_LOADED",
                "Board must be loaded before this viewport action",
                status_code=409,
                details={"board_id": str(board_id)},
            )
        return self._cache_revision

    def get_binding_context(self) -> dict[str, Any]:
        context = super().get_binding_context()
        context["state"] = {
            "board_id": self.state.get("board_id"),
            "revision": self.state.get("revision"),
            "title": self.state.get("title"),
            "active_view": self.state.get("active_view"),
            "active_frame_id": self.state.get("active_frame_id"),
            "readonly": self._readonly,
        }
        context["focus_element"] = {
            "element_id": self.state.get("active_frame_id"),
            "element_type": "board_frame",
            "current_value": self.state.get("active_frame_id") or "",
            "attributes": {
                "board_id": self.state.get("board_id"),
                "basis_revision": self.state.get("revision"),
                "projection": self.state.get("active_view"),
            },
        }
        return context
