from __future__ import annotations

from datetime import UTC, datetime
import hashlib
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.utils.json_utils import safe_json_dumps

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.board.brief import (
    build_board_brief,
    build_context_projection,
    build_projection_descriptor,
    canonical_board_digest,
)
from kait_os_main.core.board.contracts import (
    MAX_BOARD_ATTACHMENTS,
    MAX_BOARD_FRAMES,
    MAX_BOARD_RELATIONS,
    MAX_EXPLICIT_CHECKPOINTS,
    BoardDomainError,
    build_board_scope_key,
    normalize_choice,
    normalize_text,
    redact_board_payload,
)
from kait_os_main.core.board.snapshots import build_canonical_snapshot, restore_payload
from kait_os_main.core.board.validation import (
    COMPARE_PIN_FRAME_TYPE,
    normalize_actor,
    normalize_attachment_payload,
    normalize_board_patch,
    normalize_frame_payload,
    normalize_relation_payload,
    normalize_status,
    validate_attachment_refs,
    validate_frame_graph,
    validate_relation_refs,
)
from kait_os_main.crud.board import repository
from kait_os_main.db_models.board import (
    Board,
    BoardAttachment,
    BoardCompactionHandoff,
    BoardFrame,
    BoardRelation,
    BoardRevision,
)
from kait_os_main.schemas.board import (
    BoardAttachmentResponse,
    BoardComparePinRequest,
    BoardCompactionHandoffResponse,
    BoardContextResponse,
    BoardProjectionDescriptor,
    BoardCreateRequest,
    BoardDerivePlanRequest,
    BoardDetailResponse,
    BoardFrameResponse,
    BoardListResponse,
    BoardMutationReceipt,
    BoardPatchOperation,
    BoardRelationResponse,
    BoardRevisionResponse,
    BoardSummaryResponse,
)


class BoardService:
    @staticmethod
    def _mutation_fingerprint(*, action: str, board_id: UUID | None, payload: dict[str, Any]) -> str:
        canonical = safe_json_dumps(
            redact_board_payload(
                {"action": action, "board_id": str(board_id) if board_id else None, "payload": payload}
            ),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def _begin_idempotent_mutation(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        action: str,
        idempotency_key: str | None,
        payload: dict[str, Any],
    ) -> tuple[str, str, BoardMutationReceipt | None]:
        key = normalize_text(
            idempotency_key,
            field="idempotency_key",
            max_length=255,
            required=True,
        )
        fingerprint = self._mutation_fingerprint(action=action, board_id=board_id, payload=payload)
        existing = await repository.get_mutation_receipt(
            db,
            user_id=user_id,
            board_id=board_id,
            action=action,
            idempotency_key=key,
        )
        if existing is None:
            return key, fingerprint, None
        if existing.request_fingerprint != fingerprint:
            raise BoardDomainError(
                "BOARD_IDEMPOTENCY_CONFLICT",
                "Idempotency key was already used for a different Board mutation",
                status_code=409,
                details={"action": action},
            )
        return key, fingerprint, BoardMutationReceipt.model_validate(existing.receipt).model_copy(
            update={"idempotency_replayed": True}
        )

    @staticmethod
    def _is_mutation_receipt_unique_violation(exc: IntegrityError) -> bool:
        """Match only the durable receipt idempotency unique constraint.

        PostgreSQL exposes SQLSTATE 23505 plus a constraint name; SQLite exposes
        the constrained column list in its error text. Other integrity failures
        must not be converted into idempotency replay/conflict results.
        """
        candidates: list[object] = [exc]
        seen: set[int] = set()
        messages: list[str] = []
        while candidates:
            candidate = candidates.pop(0)
            if candidate is None:
                continue
            marker = id(candidate)
            if marker in seen:
                continue
            seen.add(marker)
            messages.append(str(candidate).lower())
            constraint_name = getattr(candidate, "constraint_name", None)
            diag = getattr(candidate, "diag", None)
            if constraint_name is None and diag is not None:
                constraint_name = getattr(diag, "constraint_name", None)
            sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
            if constraint_name == "uq_board_mutation_receipts_scope_key":
                return sqlstate in {None, "23505"}
            for attr_name in ("orig", "__cause__", "__context__"):
                nested = getattr(candidate, attr_name, None)
                if nested is not None:
                    candidates.append(nested)

        message = " ".join(messages)
        sqlite_columns = (
            "board_mutation_receipts.user_id",
            "board_mutation_receipts.board_id",
            "board_mutation_receipts.action",
            "board_mutation_receipts.idempotency_key",
        )
        return "unique constraint failed" in message and all(column in message for column in sqlite_columns)

    @staticmethod
    async def _store_mutation_receipt(
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        action: str,
        idempotency_key: str,
        request_fingerprint: str,
        receipt: BoardMutationReceipt,
    ) -> BoardMutationReceipt | None:
        try:
            await repository.add_mutation_receipt(
                db,
                user_id=user_id,
                board_id=board_id,
                action=action,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                receipt=receipt.model_dump(mode="json"),
            )
            return None
        except IntegrityError as exc:
            if not BoardService._is_mutation_receipt_unique_violation(exc):
                raise
            # Another caller may have committed the same public mutation after
            # our preflight receipt lookup. The failed flush poisons the
            # transaction and may follow staged aggregate writes, so roll back
            # the whole mutation before resolving the durable winner receipt.
            await db.rollback()
            existing = await repository.get_mutation_receipt(
                db,
                user_id=user_id,
                board_id=board_id,
                action=action,
                idempotency_key=idempotency_key,
            )
            if existing is None:
                raise
            if existing.request_fingerprint != request_fingerprint:
                raise BoardDomainError(
                    "BOARD_IDEMPOTENCY_CONFLICT",
                    "Idempotency key was already used for a different Board mutation",
                    status_code=409,
                    details={"action": action},
                )
            return BoardMutationReceipt.model_validate(existing.receipt).model_copy(
                update={"idempotency_replayed": True}
            )


    async def _advance_revision_cas(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board: Board,
        expected_revision: int,
    ) -> tuple[int, int]:
        previous_revision = int(expected_revision)
        next_revision = previous_revision + 1
        board_id = UUID(str(board.board_id))
        advanced = await repository.compare_and_swap_board_revision(
            db,
            user_id=user_id,
            board_id=board_id,
            expected_revision=previous_revision,
            next_revision=next_revision,
        )
        if not advanced:
            # A failed storage CAS invalidates the whole mutation transaction.
            # Roll back here so non-HTTP callers cannot accidentally commit
            # entity writes that were flushed before the revision conflict.
            await db.rollback()
            current_revision = await repository.get_board_current_revision(
                db,
                user_id=user_id,
                board_id=board_id,
            )
            raise BoardDomainError(
                "BOARD_REVISION_CONFLICT",
                "Board revision conflict",
                status_code=409,
                details={
                    "expected_base_revision": previous_revision,
                    "current_revision": current_revision,
                    "next_action": "read_since_revision_or_reload",
                },
            )
        board.current_revision = next_revision
        return previous_revision, next_revision


    @staticmethod
    def _assign_changed_values(row: Any, values: dict[str, Any], *, skip: set[str] | None = None) -> bool:
        changed = False
        skipped = skip or set()
        for key, value in values.items():
            if key in skipped:
                continue
            if getattr(row, key) != value:
                setattr(row, key, value)
                changed = True
        return changed

    async def create_board(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        request: BoardCreateRequest,
        actor_type: str = "user",
        actor_id: str | None = None,
        commit: bool = True,
    ) -> BoardDetailResponse:
        actor_type, actor_id = normalize_actor(actor_type, actor_id)
        create_fingerprint = self._mutation_fingerprint(
            action="create",
            board_id=None,
            payload=request.model_dump(mode="json"),
        )
        if request.idempotency_key:
            existing = await repository.get_board_by_idempotency_key(
                db, user_id=user_id, idempotency_key=request.idempotency_key
            )
            if existing is not None:
                if existing.idempotency_fingerprint and existing.idempotency_fingerprint != create_fingerprint:
                    raise BoardDomainError(
                        "BOARD_IDEMPOTENCY_CONFLICT",
                        "Idempotency key was already used for a different Board create request",
                        status_code=409,
                        details={"action": "create"},
                    )
                return await self.get_board(db, user_id=user_id, board_id=existing.board_id, view="full")

        scope_key = build_board_scope_key(
            request.scope,
            user_id=user_id,
            ai_instance_id=request.ai_instance_id,
            session_id=request.session_id,
            project_id=request.project_id,
        )
        board = Board(
            board_id=uuid4(),
            user_id=user_id,
            ai_instance_id=request.ai_instance_id,
            session_id=request.session_id,
            project_id=normalize_text(request.project_id, field="project_id", max_length=255),
            scope=request.scope,
            scope_key=scope_key,
            idempotency_key=normalize_text(request.idempotency_key, field="idempotency_key", max_length=255),
            idempotency_fingerprint=create_fingerprint,
            title=normalize_text(request.title, field="title", max_length=255, required=True),
            description=normalize_text(request.description, field="description", max_length=20_000),
            profile=normalize_text(request.profile, field="profile", max_length=40, required=True) or "general",
            settings=redact_board_payload(dict(request.settings or {})),
            current_revision=1,
            created_by_type=actor_type,
            created_by_id=actor_id,
        )
        db.add(board)
        frames: list[BoardFrame] = []
        for item in request.initial_frames:
            normalized = normalize_frame_payload(item.model_dump(exclude_none=True))
            frame = BoardFrame(board_id=board.board_id, **normalized)
            db.add(frame)
            frames.append(frame)
        if len(frames) > MAX_BOARD_FRAMES:
            raise BoardDomainError("BOARD_LIMIT_EXCEEDED", "Too many initial Frames", status_code=413)
        await db.flush()
        validate_frame_graph(frames)
        board.brief = build_board_brief(board=board, frames=frames, attachments=[])
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=1,
            parent_revision=None,
            revision_kind="system",
            actor_type=actor_type,
            actor_id=actor_id,
            action="create",
            operations=redact_board_payload(
                [{"op": "add", "entity": "frame", "id": str(row.frame_id)} for row in frames]
            ),
            change_summary={"frames_created": len(frames)},
            message="Board created",
        )
        db.add(revision)
        try:
            await db.flush()
            if commit:
                await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            if request.idempotency_key:
                existing = await repository.get_board_by_idempotency_key(
                    db, user_id=user_id, idempotency_key=request.idempotency_key
                )
                if existing is not None:
                    if existing.idempotency_fingerprint and existing.idempotency_fingerprint != create_fingerprint:
                        raise BoardDomainError(
                            "BOARD_IDEMPOTENCY_CONFLICT",
                            "Idempotency key was already used for a different Board create request",
                            status_code=409,
                            details={"action": "create"},
                        )
                    return await self.get_board(db, user_id=user_id, board_id=existing.board_id, view="full")
            raise BoardDomainError("BOARD_CONFLICT", "Board create conflict", status_code=409) from exc
        if commit:
            await db.refresh(board)
        return await self.get_board(db, user_id=user_id, board_id=board.board_id, view="full")

    async def list_boards(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        scope: str | None = None,
        session_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        status: str | None = "active",
        limit: int = 20,
        offset: int = 0,
        include_lookahead: bool = False,
    ) -> BoardListResponse:
        if status:
            status = normalize_status(status)
        normalized_limit = max(1, min(int(limit), 100))
        normalized_offset = max(0, int(offset))
        rows = await repository.list_boards(
            db,
            user_id=user_id,
            scope=scope,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            status=status,
            limit=normalized_limit + 1 if include_lookahead else normalized_limit,
            offset=normalized_offset,
        )
        has_more = include_lookahead and len(rows) > normalized_limit
        visible_rows = rows[:normalized_limit]
        summaries = [await self._summary(db, row) for row in visible_rows]
        return BoardListResponse(
            boards=summaries,
            count=len(summaries),
            next_cursor=str(normalized_offset + len(summaries)) if has_more else None,
        )

    async def get_board(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        view: str = "full",
        frame_ids: list[UUID] | None = None,
    ) -> BoardDetailResponse:
        board = await self._owned_board(db, user_id=user_id, board_id=board_id)
        frames, relations, attachments = await repository.load_aggregate(db, board_id=board.board_id)
        projection = str(view or "full").strip().lower()
        if projection not in {"summary", "active", "full"}:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported view: {projection}", status_code=422)
        if frame_ids:
            selected = {UUID(str(value)) for value in frame_ids}
            frames = [row for row in frames if UUID(str(row.frame_id)) in selected]
            visible = {UUID(str(row.frame_id)) for row in frames}
            relations = [
                row
                for row in relations
                if UUID(str(row.source_frame_id)) in visible and UUID(str(row.target_frame_id)) in visible
            ]
            attachments = [row for row in attachments if row.frame_id is None or UUID(str(row.frame_id)) in visible]
        elif projection == "summary":
            frames, relations, attachments = [], [], []
        elif projection == "active":
            active = UUID(str(board.active_frame_id)) if board.active_frame_id else None
            visible: set[UUID] = set()
            if active:
                visible.add(active)
                for relation in relations:
                    source = UUID(str(relation.source_frame_id))
                    target = UUID(str(relation.target_frame_id))
                    if source == active:
                        visible.add(target)
                    if target == active:
                        visible.add(source)
            frames = [row for row in frames if UUID(str(row.frame_id)) in visible]
            relations = [
                row
                for row in relations
                if UUID(str(row.source_frame_id)) in visible and UUID(str(row.target_frame_id)) in visible
            ]
            attachments = [row for row in attachments if row.frame_id is None or UUID(str(row.frame_id)) in visible]
        summary = await self._summary(db, board)
        return BoardDetailResponse(
            **summary.model_dump(),
            projection=projection,
            frames=[BoardFrameResponse.model_validate(row) for row in frames],
            relations=[BoardRelationResponse.model_validate(row) for row in relations],
            attachments=[BoardAttachmentResponse.model_validate(row) for row in attachments],
            truncated=False,
        )

    async def apply_patch(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        base_revision: int,
        operations: list[BoardPatchOperation | dict[str, Any]],
        actor_type: str = "user",
        actor_id: str | None = None,
        message: str | None = None,
        idempotency_key: str | None = None,
        _record_idempotency: bool = True,
        commit: bool = True,
    ) -> BoardMutationReceipt:
        actor_type, actor_id = normalize_actor(actor_type, actor_id)
        request_payload = {
            "base_revision": base_revision,
            "operations": [
                operation.model_dump(mode="json", exclude_none=True)
                if isinstance(operation, BoardPatchOperation)
                else BoardPatchOperation.model_validate(operation).model_dump(mode="json", exclude_none=True)
                for operation in operations
            ],
            "message": message,
        }
        normalized_idempotency_key: str | None = None
        request_fingerprint: str | None = None
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        if _record_idempotency:
            normalized_idempotency_key, request_fingerprint, replay = await self._begin_idempotent_mutation(
                db,
                user_id=user_id,
                board_id=board_id,
                action="patch",
                idempotency_key=idempotency_key,
                payload=request_payload,
            )
            if replay is not None:
                return replay
        if board.status == "archived":
            raise BoardDomainError("BOARD_ARCHIVED", "Archived Board cannot be patched", status_code=409)
        self._check_revision(board, base_revision)
        frames, relations, attachments = await repository.load_aggregate(db, board_id=board.board_id)
        frame_map = {UUID(str(row.frame_id)): row for row in frames}
        relation_map = {UUID(str(row.relation_id)): row for row in relations}
        attachment_map = {UUID(str(row.attachment_id)): row for row in attachments}
        normalized_ops: list[dict[str, Any]] = []
        changed = {
            "boards_updated": 0,
            "frames_created": 0,
            "frames_updated": 0,
            "frames_removed": 0,
            "relations_created": 0,
            "relations_updated": 0,
            "relations_removed": 0,
            "attachments_created": 0,
            "attachments_updated": 0,
            "attachments_removed": 0,
            "active_cursor_cleared": 0,
            "frame_parents_detached": 0,
        }

        for raw_operation in operations:
            operation = raw_operation if isinstance(raw_operation, BoardPatchOperation) else BoardPatchOperation.model_validate(raw_operation)
            payload = operation.model_dump(exclude_none=True)
            op = operation.op
            entity = operation.entity
            target_id = operation.id
            if entity == "board":
                if op not in {"update", "set_cursor"}:
                    raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported board operation: {op}", status_code=422)
                values = normalize_board_patch(operation.patch or operation.value)
                if self._assign_changed_values(board, values):
                    changed["boards_updated"] += 1
                    normalized_ops.append({"op": op, "entity": entity, "patch": redact_board_payload(values)})
                else:
                    normalized_ops.append({"op": "unchanged", "entity": entity})
                continue

            if entity == "frame":
                if op == "add":
                    values = normalize_frame_payload(operation.value)
                    frame_id = target_id or values.pop("frame_id", None) or uuid4()
                    if frame_id in frame_map:
                        raise BoardDomainError("BOARD_CONFLICT", "Frame ID already exists", status_code=409)
                    row = BoardFrame(frame_id=frame_id, board_id=board.board_id, **values)
                    db.add(row)
                    frame_map[frame_id] = row
                    changed["frames_created"] += 1
                elif op == "update":
                    row = self._required_row(frame_map, target_id, entity="Frame")
                    self._check_entity_revision(row, operation.if_entity_revision)
                    if row.custom_type == COMPARE_PIN_FRAME_TYPE and {"content", "custom_type", "frame_type"}.intersection(operation.patch):
                        raise BoardDomainError("BOARD_COMPARE_PROVENANCE_IMMUTABLE", "Compare evidence provenance cannot be edited", status_code=422)
                    values = normalize_frame_payload(operation.patch, partial=True)
                    if self._assign_changed_values(row, values, skip={"frame_id"}):
                        row.entity_revision += 1
                        changed["frames_updated"] += 1
                    else:
                        payload = {**payload, "semantic_noop": True}
                elif op == "remove":
                    row = self._required_row(frame_map, target_id, entity="Frame")
                    removed_frame_id = UUID(str(row.frame_id))
                    await db.delete(row)
                    frame_map.pop(removed_frame_id, None)
                    if board.active_frame_id is not None and UUID(str(board.active_frame_id)) == removed_frame_id:
                        board.active_frame_id = None
                        changed["boards_updated"] += 1
                        changed["active_cursor_cleared"] += 1
                    for remaining_frame in frame_map.values():
                        if (
                            remaining_frame.parent_frame_id is not None
                            and UUID(str(remaining_frame.parent_frame_id)) == removed_frame_id
                        ):
                            remaining_frame.parent_frame_id = None
                            remaining_frame.entity_revision += 1
                            changed["frames_updated"] += 1
                            changed["frame_parents_detached"] += 1
                    for relation_key, relation in list(relation_map.items()):
                        if relation.source_frame_id == row.frame_id or relation.target_frame_id == row.frame_id:
                            await db.delete(relation)
                            relation_map.pop(relation_key, None)
                            changed["relations_removed"] += 1
                    for attachment_key, attachment in list(attachment_map.items()):
                        if attachment.frame_id == row.frame_id:
                            await db.delete(attachment)
                            attachment_map.pop(attachment_key, None)
                            changed["attachments_removed"] += 1
                    changed["frames_removed"] += 1
                else:
                    raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported frame operation: {op}", status_code=422)
                normalized_ops.append({"op": op, "entity": entity, "id": str(target_id) if target_id else None, "value": redact_board_payload(payload.get("value") or payload.get("patch") or {})})
                continue

            if entity == "relation":
                if op in {"add", "link"}:
                    values = normalize_relation_payload(operation.value)
                    relation_id = target_id or values.pop("relation_id", None) or uuid4()
                    if relation_id in relation_map:
                        raise BoardDomainError("BOARD_CONFLICT", "Relation ID already exists", status_code=409)
                    row = BoardRelation(relation_id=relation_id, board_id=board.board_id, **values)
                    db.add(row)
                    relation_map[relation_id] = row
                    changed["relations_created"] += 1
                elif op == "update":
                    row = self._required_row(relation_map, target_id, entity="Relation")
                    candidate = {
                        "source_frame_id": row.source_frame_id,
                        "target_frame_id": row.target_frame_id,
                        "relation_type": row.relation_type,
                        "custom_type": row.custom_type,
                        "label": row.label,
                        "metadata": row.relation_metadata,
                        **(operation.patch or {}),
                    }
                    values = normalize_relation_payload(candidate)
                    if self._assign_changed_values(row, values, skip={"relation_id"}):
                        changed["relations_updated"] += 1
                    else:
                        payload = {**payload, "semantic_noop": True}
                elif op in {"remove", "unlink"}:
                    row = self._required_row(relation_map, target_id, entity="Relation")
                    await db.delete(row)
                    relation_map.pop(UUID(str(row.relation_id)), None)
                    changed["relations_removed"] += 1
                else:
                    raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported relation operation: {op}", status_code=422)
                normalized_ops.append({"op": op, "entity": entity, "id": str(target_id) if target_id else None, "value": redact_board_payload(payload.get("value") or payload.get("patch") or {})})
                continue

            if entity == "attachment":
                if op in {"add", "link"}:
                    values = normalize_attachment_payload(operation.value)
                    duplicate = next(
                        (
                            row
                            for row in attachment_map.values()
                            if row.frame_id == values.get("frame_id")
                            and row.attachment_kind == values.get("attachment_kind")
                            and row.role == values.get("role")
                            and row.ref_id == values.get("ref_id")
                            and (row.ref_version or "") == values.get("ref_version", "")
                        ),
                        None,
                    )
                    if duplicate is not None:
                        normalized_ops.append({"op": "unchanged", "entity": entity, "id": str(duplicate.attachment_id)})
                        continue
                    attachment_id = target_id or values.pop("attachment_id", None) or uuid4()
                    row = BoardAttachment(attachment_id=attachment_id, board_id=board.board_id, **values)
                    db.add(row)
                    attachment_map[attachment_id] = row
                    changed["attachments_created"] += 1
                elif op == "update":
                    row = self._required_row(attachment_map, target_id, entity="Attachment")
                    values = normalize_attachment_payload(operation.patch, partial=True)
                    if self._assign_changed_values(row, values, skip={"attachment_id"}):
                        changed["attachments_updated"] += 1
                    else:
                        payload = {**payload, "semantic_noop": True}
                elif op in {"remove", "unlink"}:
                    row = self._required_row(attachment_map, target_id, entity="Attachment")
                    await db.delete(row)
                    attachment_map.pop(UUID(str(row.attachment_id)), None)
                    changed["attachments_removed"] += 1
                else:
                    raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported attachment operation: {op}", status_code=422)
                normalized_ops.append({"op": op, "entity": entity, "id": str(target_id) if target_id else None, "value": redact_board_payload(payload.get("value") or payload.get("patch") or {})})
                continue

            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"Unsupported patch entity: {entity}", status_code=422)

        if len(frame_map) > MAX_BOARD_FRAMES or len(relation_map) > MAX_BOARD_RELATIONS or len(attachment_map) > MAX_BOARD_ATTACHMENTS:
            raise BoardDomainError("BOARD_LIMIT_EXCEEDED", "Board entity limit exceeded", status_code=413)
        frame_rows = list(frame_map.values())
        relation_rows = list(relation_map.values())
        attachment_rows = list(attachment_map.values())
        validate_frame_graph(frame_rows)
        frame_ids = set(frame_map)
        validate_relation_refs(relation_rows, frame_ids=frame_ids)
        validate_attachment_refs(attachment_rows, frame_ids=frame_ids)
        if board.active_frame_id is not None and UUID(str(board.active_frame_id)) not in frame_ids:
            raise BoardDomainError("BOARD_REFERENCE_ERROR", "active_frame_id must belong to the Board", status_code=422)
        meaningful_change = any(int(value or 0) for value in changed.values())
        if not meaningful_change:
            receipt = BoardMutationReceipt(
                action="patch",
                board_id=board.board_id,
                previous_revision=board.current_revision,
                revision=board.current_revision,
                changed={},
                event=None,
            )
            if _record_idempotency:
                replay = await self._store_mutation_receipt(
                    db,
                    user_id=user_id,
                    board_id=board.board_id,
                    action="patch",
                    idempotency_key=normalized_idempotency_key or "",
                    request_fingerprint=request_fingerprint or "",
                    receipt=receipt,
                )
                if replay is not None:
                    return replay
            if commit:
                await db.commit()
            return receipt

        previous_revision, next_revision = await self._advance_revision_cas(
            db,
            user_id=user_id,
            board=board,
            expected_revision=base_revision,
        )
        board.brief = build_board_brief(board=board, frames=frame_rows, attachments=attachment_rows)
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=next_revision,
            parent_revision=previous_revision,
            revision_kind="mutation",
            actor_type=actor_type,
            actor_id=actor_id,
            action="patch",
            operations=redact_board_payload(normalized_ops),
            change_summary={key: value for key, value in changed.items() if value},
            message=normalize_text(message, field="message", max_length=2_000),
        )
        db.add(revision)
        await db.flush()
        receipt = BoardMutationReceipt(
            action="patch",
            board_id=board.board_id,
            previous_revision=previous_revision,
            revision=next_revision,
            changed={key: value for key, value in changed.items() if value},
            event="board.updated",
            revision_id=revision.revision_id,
        )
        if _record_idempotency:
            replay = await self._store_mutation_receipt(
                db,
                user_id=user_id,
                board_id=board.board_id,
                action="patch",
                idempotency_key=normalized_idempotency_key or "",
                request_fingerprint=request_fingerprint or "",
                receipt=receipt,
            )
            if replay is not None:
                return replay
        if commit:
            await db.commit()
        return receipt

    async def pin_chat_compare(
        self, db: AsyncSession, *, user_id: UUID, board_id: UUID, request: BoardComparePinRequest,
    ) -> BoardMutationReceipt:
        from kait_os_main.services.board.compare_sources import resolve_compare_sources

        action = "pin_chat_compare"
        source = await resolve_compare_sources(db, user_id=user_id, request=request)
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        # Board's persisted user scope is owner-only. Do not opt project, AI or
        # session bindings into private cross-surface evidence dissemination.
        if board.scope != "user" or any(value is not None for value in (
            board.session_id, board.ai_instance_id, board.project_id,
        )):
            raise BoardDomainError("BOARD_COMPARE_DESTINATION_SCOPE", "Compare evidence requires an owner-only user Board", status_code=403)
        if board.status != "active":
            raise BoardDomainError("BOARD_ARCHIVED", "Archived Board cannot accept compare evidence", status_code=409)

        key, fingerprint, replay = await self._begin_idempotent_mutation(
            db, user_id=user_id, board_id=board_id, action=action,
            idempotency_key=request.idempotency_key,
            payload={"base_revision": request.base_revision, "source": source},
        )
        frames, _, attachments = await repository.load_aggregate(db, board_id=board_id)
        if replay is not None:
            if not any(str(frame.frame_id) == replay.changed.get("pin_id")
                       and frame.custom_type == COMPARE_PIN_FRAME_TYPE and frame.content == source
                       for frame in frames):
                raise BoardDomainError("BOARD_COMPARE_PIN_GONE", "Compare evidence pin no longer exists", status_code=404)
            return replay
        self._check_revision(board, request.base_revision)
        if len(frames) >= MAX_BOARD_FRAMES:
            raise BoardDomainError("BOARD_LIMIT_EXCEEDED", "Board frame limit exceeded", status_code=413)

        frame_id = uuid4()
        frame = BoardFrame(frame_id=frame_id, board_id=board_id, frame_type="custom",
                           custom_type=COMPARE_PIN_FRAME_TYPE, title="Chat compare evidence", content=source)
        db.add(frame)
        previous, revision_number = await self._advance_revision_cas(
            db, user_id=user_id, board=board, expected_revision=request.base_revision,
        )
        board.brief = build_board_brief(board=board, frames=[*frames, frame], attachments=attachments)
        changed = {"frames_created": 1, "pin_id": str(frame_id)}
        revision = BoardRevision(
            board_id=board_id, revision_number=revision_number, parent_revision=previous,
            revision_kind="mutation", actor_type="user", actor_id=str(user_id), action=action,
            operations=[{"op": "add", "entity": "frame", "id": str(frame_id), "source": source}],
            change_summary=changed,
        )
        db.add(revision)
        await db.flush()
        receipt = BoardMutationReceipt(
            action=action, board_id=board_id, previous_revision=previous, revision=revision_number,
            changed=changed, event="board.updated", revision_id=revision.revision_id,
        )
        # Board row lock (or SQLite write lock) serializes this action/receipt.
        # Never recover a winner in a separate transaction without source locks.
        await repository.add_mutation_receipt(
            db, user_id=user_id, board_id=board_id, action=action, idempotency_key=key,
            request_fingerprint=fingerprint, receipt=receipt.model_dump(mode="json"),
        )
        await db.commit()
        return receipt

    async def checkpoint(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        base_revision: int,
        actor_type: str = "user",
        actor_id: str | None = None,
        message: str | None = None,
        session_compaction_snapshot_id: str | None = None,
        selection_digest: str | None = None,
        idempotency_key: str | None = None,
        commit: bool = True,
    ) -> BoardMutationReceipt:
        actor_type, actor_id = normalize_actor(actor_type, actor_id)
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        normalized_idempotency_key, request_fingerprint, replay = await self._begin_idempotent_mutation(
            db,
            user_id=user_id,
            board_id=board_id,
            action="checkpoint",
            idempotency_key=idempotency_key,
            payload={
                "base_revision": base_revision,
                "message": message,
                "session_compaction_snapshot_id": session_compaction_snapshot_id,
                "selection_digest": selection_digest,
            },
        )
        if replay is not None:
            return replay
        self._check_revision(board, base_revision)
        frames, relations, attachments = await repository.load_aggregate(db, board_id=board.board_id)
        checkpoint_count = await repository.count_explicit_checkpoints(
            db, board_id=board.board_id
        )
        if checkpoint_count >= MAX_EXPLICIT_CHECKPOINTS:
            raise BoardDomainError(
                "BOARD_CHECKPOINT_LIMIT_REACHED",
                "Board explicit checkpoint admission limit reached",
                status_code=409,
                details={
                    "limit": MAX_EXPLICIT_CHECKPOINTS,
                    "observed": checkpoint_count,
                    "next_action": "archive_or_export_checkpoint_evidence",
                },
            )
        snapshot = build_canonical_snapshot(board=board, frames=frames, relations=relations, attachments=attachments)
        previous_revision, next_revision = await self._advance_revision_cas(
            db,
            user_id=user_id,
            board=board,
            expected_revision=base_revision,
        )
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=next_revision,
            parent_revision=previous_revision,
            revision_kind="checkpoint",
            actor_type=actor_type,
            actor_id=actor_id,
            action="checkpoint",
            operations=[],
            change_summary=redact_board_payload(
                {
                    "checkpointed_revision": previous_revision,
                    "session_compaction_snapshot_id": session_compaction_snapshot_id,
                    "selection_digest": selection_digest,
                }
            ),
            canonical_snapshot=snapshot,
            message=normalize_text(message, field="message", max_length=2_000),
        )
        db.add(revision)
        await db.flush()
        receipt = BoardMutationReceipt(
            action="checkpoint",
            board_id=board.board_id,
            previous_revision=previous_revision,
            revision=next_revision,
            changed={"checkpoint_revision": board.current_revision},
            event="board.checkpointed",
            revision_id=revision.revision_id,
        )
        replay = await self._store_mutation_receipt(
            db,
            user_id=user_id,
            board_id=board.board_id,
            action="checkpoint",
            idempotency_key=normalized_idempotency_key,
            request_fingerprint=request_fingerprint,
            receipt=receipt,
        )
        if replay is not None:
            return replay
        if commit:
            await db.commit()
        return receipt

    async def restore(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        base_revision: int,
        checkpoint_revision: int,
        actor_type: str = "user",
        actor_id: str | None = None,
        message: str | None = None,
        idempotency_key: str | None = None,
        commit: bool = True,
    ) -> BoardMutationReceipt:
        actor_type, actor_id = normalize_actor(actor_type, actor_id)
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        normalized_idempotency_key, request_fingerprint, replay = await self._begin_idempotent_mutation(
            db,
            user_id=user_id,
            board_id=board_id,
            action="restore",
            idempotency_key=idempotency_key,
            payload={
                "base_revision": base_revision,
                "checkpoint_revision": checkpoint_revision,
                "message": message,
            },
        )
        if replay is not None:
            return replay
        self._check_revision(board, base_revision)
        checkpoint = await repository.get_revision(db, board_id=board.board_id, revision_number=checkpoint_revision)
        if checkpoint is None or checkpoint.revision_kind not in {"checkpoint", "restore"}:
            raise BoardDomainError("BOARD_CHECKPOINT_NOT_FOUND", "Checkpoint revision not found", status_code=404)
        payload = restore_payload(checkpoint.canonical_snapshot)
        await db.execute(delete(BoardRelation).where(BoardRelation.board_id == board.board_id))
        await db.execute(delete(BoardAttachment).where(BoardAttachment.board_id == board.board_id))
        await db.execute(delete(BoardFrame).where(BoardFrame.board_id == board.board_id))
        raw_board = payload["board"]
        board_values = normalize_board_patch(
            {
                key: raw_board[key]
                for key in ("title", "description", "profile", "settings", "active_view", "active_frame_id")
                if key in raw_board
            }
        )
        for key, value in board_values.items():
            setattr(board, key, value)
        board.status = normalize_status(raw_board.get("status", "active"))
        frame_rows: list[BoardFrame] = []
        for item in payload["frames"]:
            values = normalize_frame_payload(item, from_checkpoint=True)
            frame_id = values.pop("frame_id")
            row = BoardFrame(frame_id=frame_id, board_id=board.board_id, **values)
            db.add(row)
            frame_rows.append(row)
        relation_rows: list[BoardRelation] = []
        for item in payload["relations"]:
            values = normalize_relation_payload(item)
            relation_id = values.pop("relation_id")
            row = BoardRelation(relation_id=relation_id, board_id=board.board_id, **values)
            db.add(row)
            relation_rows.append(row)
        attachment_rows: list[BoardAttachment] = []
        for item in payload["attachments"]:
            values = normalize_attachment_payload(item)
            attachment_id = values.pop("attachment_id")
            row = BoardAttachment(attachment_id=attachment_id, board_id=board.board_id, **values)
            db.add(row)
            attachment_rows.append(row)
        validate_frame_graph(frame_rows)
        frame_ids = {UUID(str(row.frame_id)) for row in frame_rows}
        validate_relation_refs(relation_rows, frame_ids=frame_ids)
        validate_attachment_refs(attachment_rows, frame_ids=frame_ids)
        previous_revision, next_revision = await self._advance_revision_cas(
            db,
            user_id=user_id,
            board=board,
            expected_revision=base_revision,
        )
        board.brief = build_board_brief(board=board, frames=frame_rows, attachments=attachment_rows)
        restored_snapshot = build_canonical_snapshot(
            board=board, frames=frame_rows, relations=relation_rows, attachments=attachment_rows
        )
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=next_revision,
            parent_revision=previous_revision,
            revision_kind="restore",
            actor_type=actor_type,
            actor_id=actor_id,
            action="restore",
            operations=[],
            change_summary={"restored_from_revision": checkpoint_revision},
            canonical_snapshot=restored_snapshot,
            message=normalize_text(message, field="message", max_length=2_000),
        )
        db.add(revision)
        await db.flush()
        receipt = BoardMutationReceipt(
            action="restore",
            board_id=board.board_id,
            previous_revision=previous_revision,
            revision=next_revision,
            changed={"restored_from_revision": checkpoint_revision},
            event="board.updated",
            revision_id=revision.revision_id,
        )
        replay = await self._store_mutation_receipt(
            db,
            user_id=user_id,
            board_id=board.board_id,
            action="restore",
            idempotency_key=normalized_idempotency_key,
            request_fingerprint=request_fingerprint,
            receipt=receipt,
        )
        if replay is not None:
            return replay
        if commit:
            await db.commit()
        return receipt

    async def link_snapshot(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        base_revision: int,
        asset_ref: str,
        captured_revision: int,
        media_type: str | None = None,
        metadata: dict[str, Any] | None = None,
        actor_type: str = "user",
        actor_id: str | None = None,
        idempotency_key: str | None = None,
        commit: bool = True,
    ) -> BoardMutationReceipt:
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        normalized_idempotency_key, request_fingerprint, replay = await self._begin_idempotent_mutation(
            db,
            user_id=user_id,
            board_id=board_id,
            action="link_snapshot",
            idempotency_key=idempotency_key,
            payload={
                "base_revision": base_revision,
                "asset_ref": asset_ref,
                "captured_revision": captured_revision,
                "media_type": media_type,
                "metadata": metadata or {},
            },
        )
        if replay is not None:
            return replay
        self._check_revision(board, base_revision)
        if captured_revision > board.current_revision:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", "captured_revision cannot be in the future", status_code=422)
        operation = BoardPatchOperation(
            op="link",
            entity="attachment",
            value={
                "attachment_kind": "asset",
                "role": "snapshot",
                "ref_id": asset_ref,
                "ref_version": str(captured_revision),
                "media_type": media_type,
                "metadata": {**(metadata or {}), "captured_revision": captured_revision},
            },
        )
        receipt = await self.apply_patch(
            db,
            user_id=user_id,
            board_id=board_id,
            base_revision=base_revision,
            operations=[operation],
            actor_type=actor_type,
            actor_id=actor_id,
            message="Visual snapshot linked",
            _record_idempotency=False,
            commit=False,
        )
        revision = await repository.get_revision(db, board_id=board_id, revision_number=receipt.revision)
        if revision is not None:
            revision.revision_kind = "snapshot_link"
            revision.action = "link_snapshot"
            revision.snapshot_asset_ref = asset_ref
            revision.change_summary = {**(revision.change_summary or {}), "captured_revision": captured_revision}
        link_receipt = receipt.model_copy(
            update={"action": "link_snapshot", "event": "board.snapshot_linked", "snapshot_asset_ref": asset_ref}
        )
        replay = await self._store_mutation_receipt(
            db,
            user_id=user_id,
            board_id=board_id,
            action="link_snapshot",
            idempotency_key=normalized_idempotency_key,
            request_fingerprint=request_fingerprint,
            receipt=link_receipt,
        )
        if replay is not None:
            return replay
        if commit:
            await db.commit()
        return link_receipt

    async def derive_plan(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        request: BoardDerivePlanRequest,
    ) -> dict[str, Any]:
        """Build a deterministic Plan draft without invoking the Plan tool.

        Apply remains intentionally disabled until a separate execution Gate owns
        cross-domain mutation admission. This method is read-only over Board state.
        """
        if request.mode != "draft":
            raise BoardDomainError(
                "BOARD_PLAN_APPLY_DISABLED",
                "Board derive_plan currently supports draft mode only",
                status_code=409,
                details={"allowed_modes": ["draft"], "next_action": "request_draft_then_apply_via_plan_gate"},
            )

        # Load before selecting: get_board(frame_ids=...) would erase prerequisites
        # outside the selection and make a blocked task look independently runnable.
        detail = await self.get_board(db, user_id=user_id, board_id=board_id, view="full")
        frames = {frame.frame_id: frame for frame in detail.frames}
        work_types = {"task", "execution"}
        selected = set(request.frame_ids) if request.frame_ids else {
            frame.frame_id for frame in detail.frames if frame.frame_type in work_types
        }
        missing = selected - frames.keys()
        if missing:
            raise BoardDomainError(
                "BOARD_PLAN_FRAME_NOT_FOUND", "Selected plan frames are not in this Board",
                status_code=422,
                details={"frame_ids": sorted(map(str, missing)), "next_action": "refresh_board_selection"},
            )
        if not selected:
            raise BoardDomainError(
                "BOARD_PLAN_NO_TASKS", "No work frames found; select explicit frames for a non-task draft",
                status_code=422, details={"next_action": "add_tasks_or_select_frame_ids"},
            )
        if len(selected) > 200:
            raise BoardDomainError(
                "BOARD_PAYLOAD_TOO_LARGE", "Plan drafts are limited to 200 frames; select a work slice",
                status_code=413, details={"max_items": 200, "observed_items": len(selected)},
            )

        prerequisites: dict[UUID, set[UUID]] = {frame_id: set() for frame_id in selected}
        for relation in detail.relations:
            if relation.relation_type == "depends_on":
                dependent, prerequisite = relation.source_frame_id, relation.target_frame_id
            elif relation.relation_type == "precedes":
                prerequisite, dependent = relation.source_frame_id, relation.target_frame_id
            else:
                continue
            if dependent in selected:
                prerequisites[dependent].add(prerequisite)
        outside = {
            prerequisite for values in prerequisites.values() for prerequisite in values
            if prerequisite not in selected
            and (request.frame_ids or frames[prerequisite].frame_type in work_types)
            and frames[prerequisite].status != "completed"
        }
        if outside:
            raise BoardDomainError(
                "BOARD_PLAN_DEPENDENCY_NOT_SELECTED", "Unfinished prerequisites are outside the plan selection",
                status_code=409,
                details={"frame_ids": sorted(map(str, outside)), "next_action": "include_prerequisite_frames"},
            )

        # Stable topological order, with display order only breaking independent ties.
        remaining = {frame_id: values & selected for frame_id, values in prerequisites.items()}
        ordered: list[UUID] = []
        while remaining:
            ready = [frame_id for frame_id, values in remaining.items() if not values]
            if not ready:
                raise BoardDomainError(
                    "BOARD_PLAN_DEPENDENCY_CYCLE", "Plan dependencies contain a cycle",
                    status_code=409,
                    details={"frame_ids": sorted(map(str, remaining)), "next_action": "repair_dependency_cycle"},
                )
            chosen = min(ready, key=lambda value: (str(frames[value].order_key or ""), str(value)))
            ordered.append(chosen)
            del remaining[chosen]
            for values in remaining.values():
                values.discard(chosen)

        plan_statuses = {"pending", "in_progress", "completed", "failed", "skipped"}
        steps = []
        for frame_id in ordered:
            frame = frames[frame_id]
            notes = [frame.summary] if frame.summary else []
            if frame.status not in plan_statuses and frame.status != "active":
                notes.append(f"Board status: {frame.status} (not a Plan status; retained as context).")
            if prerequisites[frame_id]:
                notes.append("Prerequisites: " + "; ".join(
                    f"{frames[value].title} [{frames[value].status}]"
                    for value in sorted(prerequisites[frame_id], key=str)
                ))
            steps.append({
                "text": frame.title,
                "status": frame.status if frame.status in plan_statuses else "pending",
                **({"notes": "\n".join(notes)} if notes else {}),
                "refs": [
                    f"board:{detail.board_id}:frame:{value}:revision:{detail.current_revision}"
                    for value in [frame_id, *sorted(prerequisites[frame_id], key=str)]
                ],
            })
        plan: dict[str, Any] = {
            "title": request.title or f"{detail.title} plan",
            "steps": steps,
        }
        if request.plan_key:
            plan["plan_key"] = request.plan_key
        return {
            "mode": "draft",
            "applied": False,
            "board_id": str(detail.board_id),
            "board_revision": detail.current_revision,
            "source_frame_ids": [str(frame_id) for frame_id in ordered],
            "plan": plan,
        }

    async def context(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        detail: str = "brief",
        frame_ids: list[UUID] | None = None,
        max_chars: int = 50_000,
        expected_revision: int | None = None,
    ) -> BoardContextResponse:
        board = await self._owned_board(db, user_id=user_id, board_id=board_id)
        current_revision = int(board.current_revision)
        if expected_revision is not None and int(expected_revision) != current_revision:
            raise BoardDomainError(
                "BOARD_CONTEXT_REVISION_CONFLICT",
                "Board context basis revision is no longer current",
                status_code=409,
                details={
                    "expected_revision": int(expected_revision),
                    "current_revision": current_revision,
                    "next_action": "reload_board_then_retry_context_projection",
                },
            )
        normalized_detail = str(detail or "brief").strip().lower()
        canonical_frame_ids = sorted({UUID(str(value)) for value in frame_ids or []}, key=str)
        frames, relations, attachments = await repository.load_aggregate(db, board_id=board.board_id)
        projection = build_context_projection(
            board=board,
            frames=frames,
            relations=relations,
            attachments=attachments,
            detail=normalized_detail,
            selected_frame_ids=canonical_frame_ids,
            max_chars=max_chars,
        )
        descriptor = BoardProjectionDescriptor.model_validate(
            build_projection_descriptor(
                board_id=UUID(str(board.board_id)),
                basis_revision=current_revision,
                detail=normalized_detail,
                selected_frame_ids=list(projection.get("selected_frame_ids") or []),
                projection=projection,
            )
        )
        return BoardContextResponse(
            board_id=board.board_id,
            revision=current_revision,
            detail=normalized_detail,
            projection_descriptor=descriptor,
            **projection,
        )

    async def record_compaction_handoff(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        session_id: UUID,
        snapshot_id: str,
        descriptor: BoardProjectionDescriptor | dict[str, Any],
        commit: bool = False,
    ) -> BoardCompactionHandoffResponse:
        normalized_snapshot_id = normalize_text(
            snapshot_id,
            field="snapshot_id",
            max_length=255,
            required=True,
        )
        normalized_descriptor = (
            descriptor
            if isinstance(descriptor, BoardProjectionDescriptor)
            else BoardProjectionDescriptor.model_validate(descriptor)
        )
        board = await self._owned_board(
            db,
            user_id=user_id,
            board_id=normalized_descriptor.board_id,
        )
        if board.session_id is not None and UUID(str(board.session_id)) != session_id:
            raise BoardDomainError(
                "BOARD_COMPACTION_SESSION_MISMATCH",
                "Session-scoped Board handoff does not match the compacted session",
                status_code=409,
                details={
                    "board_session_id": str(board.session_id),
                    "compaction_session_id": str(session_id),
                },
            )
        canonical_selected = sorted(
            {str(UUID(str(value))) for value in normalized_descriptor.selected_frame_ids}
        )
        if canonical_board_digest(canonical_selected) != normalized_descriptor.selection_digest:
            raise BoardDomainError(
                "BOARD_PROJECTION_DESCRIPTOR_INVALID",
                "Board projection selection digest does not match the descriptor",
                status_code=422,
            )
        descriptor_core = normalized_descriptor.model_dump(mode="json", exclude={"descriptor_digest"})
        if canonical_board_digest(descriptor_core) != normalized_descriptor.descriptor_digest:
            raise BoardDomainError(
                "BOARD_PROJECTION_DESCRIPTOR_INVALID",
                "Board projection descriptor digest is invalid",
                status_code=422,
            )
        existing = await repository.get_compaction_handoff(
            db,
            board_id=normalized_descriptor.board_id,
            snapshot_id=normalized_snapshot_id,
            descriptor_digest=normalized_descriptor.descriptor_digest,
        )
        if existing is not None:
            if commit:
                await db.commit()
            return BoardCompactionHandoffResponse.model_validate(existing)
        try:
            async with db.begin_nested():
                row = await repository.add_compaction_handoff(
                    db,
                    board_id=normalized_descriptor.board_id,
                    user_id=user_id,
                    session_id=session_id,
                    snapshot_id=normalized_snapshot_id,
                    basis_revision=normalized_descriptor.basis_revision,
                    detail=normalized_descriptor.detail,
                    selected_frame_ids=[str(value) for value in normalized_descriptor.selected_frame_ids],
                    selection_digest=normalized_descriptor.selection_digest,
                    projection_digest=normalized_descriptor.projection_digest,
                    descriptor_digest=normalized_descriptor.descriptor_digest,
                )
        except IntegrityError:
            existing = await repository.get_compaction_handoff(
                db,
                board_id=normalized_descriptor.board_id,
                snapshot_id=normalized_snapshot_id,
                descriptor_digest=normalized_descriptor.descriptor_digest,
            )
            if existing is None:
                raise
            row = existing
        if commit:
            await db.commit()
        return BoardCompactionHandoffResponse.model_validate(row)

    async def list_compaction_handoffs(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        snapshot_id: str | None = None,
        limit: int = 100,
    ) -> list[BoardCompactionHandoffResponse]:
        await self._owned_board(db, user_id=user_id, board_id=board_id)
        rows = await repository.list_compaction_handoffs(
            db,
            user_id=user_id,
            board_id=board_id,
            snapshot_id=str(snapshot_id or "").strip() or None,
            limit=max(1, min(int(limit), 100)),
        )
        return [BoardCompactionHandoffResponse.model_validate(row) for row in rows]

    async def archive(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board_id: UUID,
        base_revision: int,
        actor_type: str = "user",
        actor_id: str | None = None,
        idempotency_key: str | None = None,
        commit: bool = True,
    ) -> BoardMutationReceipt:
        actor_type, actor_id = normalize_actor(actor_type, actor_id)
        board = await self._owned_board(db, user_id=user_id, board_id=board_id, for_update=True)
        normalized_idempotency_key, request_fingerprint, replay = await self._begin_idempotent_mutation(
            db,
            user_id=user_id,
            board_id=board_id,
            action="archive",
            idempotency_key=idempotency_key,
            payload={"base_revision": base_revision},
        )
        if replay is not None:
            return replay
        self._check_revision(board, base_revision)
        if board.status == "archived":
            receipt = BoardMutationReceipt(
                action="archive",
                board_id=board.board_id,
                previous_revision=board.current_revision,
                revision=board.current_revision,
                changed={},
                event=None,
            )
            replay = await self._store_mutation_receipt(
                db,
                user_id=user_id,
                board_id=board.board_id,
                action="archive",
                idempotency_key=normalized_idempotency_key,
                request_fingerprint=request_fingerprint,
                receipt=receipt,
            )
            if replay is not None:
                return replay
            if commit:
                await db.commit()
            return receipt
        previous_revision, next_revision = await self._advance_revision_cas(
            db,
            user_id=user_id,
            board=board,
            expected_revision=base_revision,
        )
        board.status = "archived"
        board.archived_at = datetime.now(UTC)
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=next_revision,
            parent_revision=previous_revision,
            revision_kind="mutation",
            actor_type=actor_type,
            actor_id=actor_id,
            action="archive",
            operations=[{"op": "update", "entity": "board", "patch": {"status": "archived"}}],
            change_summary={"archived": True},
        )
        db.add(revision)
        await db.flush()
        receipt = BoardMutationReceipt(
            action="archive",
            board_id=board.board_id,
            previous_revision=previous_revision,
            revision=next_revision,
            changed={"archived": True},
            event="board.archived",
            revision_id=revision.revision_id,
        )
        replay = await self._store_mutation_receipt(
            db,
            user_id=user_id,
            board_id=board.board_id,
            action="archive",
            idempotency_key=normalized_idempotency_key,
            request_fingerprint=request_fingerprint,
            receipt=receipt,
        )
        if replay is not None:
            return replay
        if commit:
            await db.commit()
        return receipt

    async def detach_session_binding(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        session_id: UUID,
        actor_id: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Preserve Boards when a Session binding is removed.

        Session-scoped Boards re-home to the surviving AI binding when one
        exists, otherwise to the user. Every effective re-home is recorded as
        one immutable system revision in the caller's transaction.
        """
        boards = await repository.list_boards_bound_to_session(
            db,
            user_id=user_id,
            session_id=session_id,
            for_update=True,
        )
        results: list[dict[str, Any]] = []
        for board in boards:
            target_scope = "ai" if board.ai_instance_id is not None else "user"
            result = await self._apply_binding_rehome(
                db,
                user_id=user_id,
                board=board,
                target_scope=target_scope,
                target_session_id=None,
                target_ai_instance_id=board.ai_instance_id,
                action="session_binding_detached",
                actor_id=actor_id or str(session_id),
                reason={"detached_session_id": str(session_id)},
            )
            if result is not None:
                results.append(result)
        if commit and results:
            await db.commit()
        return self._binding_lifecycle_summary(results)

    async def detach_ai_binding(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        actor_id: str | None = None,
        preserve_session_binding: bool = True,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Preserve Boards when an AI binding is removed.

        ``preserve_session_binding`` is false for AI deletion because the
        current ChatSession FK cascades with its AI owner; those Boards must
        re-home directly to the user instead of relying on a doomed Session.
        """
        boards = await repository.list_boards_bound_to_ai(
            db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            for_update=True,
        )
        results: list[dict[str, Any]] = []
        for board in boards:
            keep_session = preserve_session_binding and board.session_id is not None
            target_scope = "session" if keep_session else "user"
            result = await self._apply_binding_rehome(
                db,
                user_id=user_id,
                board=board,
                target_scope=target_scope,
                target_session_id=board.session_id if keep_session else None,
                target_ai_instance_id=None,
                action="ai_binding_detached",
                actor_id=actor_id or str(ai_instance_id),
                reason={"detached_ai_instance_id": str(ai_instance_id)},
            )
            if result is not None:
                results.append(result)
        if commit and results:
            await db.commit()
        return self._binding_lifecycle_summary(results)

    async def reconcile_invalid_bindings(
        self,
        db: AsyncSession,
        *,
        user_id: UUID | None = None,
        actor_id: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Repair scope/binding drift left by FK ``SET NULL`` fail-safes."""
        boards = await repository.list_invalid_scope_bindings(
            db,
            user_id=user_id,
            for_update=True,
        )
        results: list[dict[str, Any]] = []
        for board in boards:
            if board.scope == "session" and board.session_id is None:
                target_scope = "ai" if board.ai_instance_id is not None else "user"
                target_session_id = None
                target_ai_instance_id = board.ai_instance_id
            elif board.scope == "ai" and board.ai_instance_id is None:
                target_scope = "session" if board.session_id is not None else "user"
                target_session_id = board.session_id
                target_ai_instance_id = None
            elif board.scope == "ai" and board.session_id is not None:
                target_scope = "ai"
                target_session_id = None
                target_ai_instance_id = board.ai_instance_id
            else:
                continue
            result = await self._apply_binding_rehome(
                db,
                user_id=UUID(str(board.user_id)),
                board=board,
                target_scope=target_scope,
                target_session_id=target_session_id,
                target_ai_instance_id=target_ai_instance_id,
                action="binding_reconciled",
                actor_id=actor_id or "fk_reconciliation",
                reason={"reconciliation": "invalid_scope_binding"},
            )
            if result is not None:
                results.append(result)
        if commit and results:
            await db.commit()
        return self._binding_lifecycle_summary(results)

    async def _apply_binding_rehome(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        board: Board,
        target_scope: str,
        target_session_id: UUID | None,
        target_ai_instance_id: UUID | None,
        action: str,
        actor_id: str,
        reason: dict[str, Any],
    ) -> dict[str, Any] | None:
        target_scope_key = build_board_scope_key(
            target_scope,
            user_id=user_id,
            ai_instance_id=target_ai_instance_id,
            session_id=target_session_id,
            project_id=board.project_id,
        )
        before = {
            "scope": board.scope,
            "scope_key": board.scope_key,
            "session_id": str(board.session_id) if board.session_id else None,
            "ai_instance_id": str(board.ai_instance_id) if board.ai_instance_id else None,
        }
        after = {
            "scope": target_scope,
            "scope_key": target_scope_key,
            "session_id": str(target_session_id) if target_session_id else None,
            "ai_instance_id": str(target_ai_instance_id) if target_ai_instance_id else None,
        }
        if before == after:
            return None

        previous_revision, next_revision = await self._advance_revision_cas(
            db,
            user_id=user_id,
            board=board,
            expected_revision=int(board.current_revision),
        )
        board.scope = target_scope
        board.scope_key = target_scope_key
        board.session_id = target_session_id
        board.ai_instance_id = target_ai_instance_id
        frames, _, attachments = await repository.load_aggregate(db, board_id=board.board_id)
        board.brief = build_board_brief(board=board, frames=frames, attachments=attachments)
        change_summary = redact_board_payload(
            {
                "binding_rehomed": True,
                "previous_scope": before["scope"],
                "scope": target_scope,
                **reason,
            }
        )
        revision = BoardRevision(
            board_id=board.board_id,
            revision_number=next_revision,
            parent_revision=previous_revision,
            revision_kind="system",
            actor_type="system",
            actor_id=actor_id,
            action=action,
            operations=[
                {
                    "op": "update",
                    "entity": "board",
                    "patch": after,
                }
            ],
            change_summary=change_summary,
            message=f"Board binding re-homed from {before['scope']} to {target_scope}",
        )
        db.add(revision)
        await db.flush()
        return {
            "board_id": str(board.board_id),
            "previous_revision": previous_revision,
            "revision": next_revision,
            "previous_scope": before["scope"],
            "scope": target_scope,
            "action": action,
        }

    @staticmethod
    def _binding_lifecycle_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
        by_scope: dict[str, int] = {}
        for result in results:
            scope = str(result["scope"])
            by_scope[scope] = by_scope.get(scope, 0) + 1
        return {
            "affected_board_count": len(results),
            "board_ids": [result["board_id"] for result in results],
            "re_homed_by_scope": by_scope,
            "revisions": results,
        }

    async def list_revisions(
        self, db: AsyncSession, *, user_id: UUID, board_id: UUID, limit: int = 50
    ) -> list[BoardRevisionResponse]:
        board = await self._owned_board(db, user_id=user_id, board_id=board_id)
        rows = await repository.list_revisions(db, board_id=board.board_id, limit=max(1, min(limit, 100)))
        return [BoardRevisionResponse.model_validate(row) for row in rows]

    async def _owned_board(
        self, db: AsyncSession, *, user_id: UUID, board_id: UUID, for_update: bool = False
    ) -> Board:
        board = await repository.get_board(db, user_id=user_id, board_id=board_id, for_update=for_update)
        if board is None:
            raise BoardDomainError("BOARD_NOT_FOUND", "Board not found", status_code=404)
        return board

    async def _summary(self, db: AsyncSession, board: Board) -> BoardSummaryResponse:
        counts = await repository.load_counts(db, board_id=board.board_id)
        return BoardSummaryResponse.model_validate({**board.__dict__, **counts})

    @staticmethod
    def _check_revision(board: Board, base_revision: int) -> None:
        if int(base_revision) != int(board.current_revision):
            raise BoardDomainError(
                "BOARD_REVISION_CONFLICT",
                "Board revision conflict",
                status_code=409,
                details={
                    "expected_base_revision": int(base_revision),
                    "current_revision": int(board.current_revision),
                    "next_action": "read_since_revision_or_reload",
                },
            )

    @staticmethod
    def _check_entity_revision(row: Any, expected: int | None) -> None:
        if expected is not None and int(row.entity_revision) != int(expected):
            raise BoardDomainError(
                "BOARD_ENTITY_REVISION_CONFLICT",
                "Frame revision conflict",
                status_code=409,
                details={"expected": expected, "current": row.entity_revision},
            )

    @staticmethod
    def _required_row(mapping: dict[UUID, Any], target_id: UUID | None, *, entity: str) -> Any:
        if target_id is None:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{entity} id is required", status_code=422)
        row = mapping.get(UUID(str(target_id)))
        if row is None:
            raise BoardDomainError("BOARD_REFERENCE_ERROR", f"{entity} not found in Board", status_code=422)
        return row


board_service = BoardService()
