from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.board.contracts import BoardDomainError
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.board import (
    BoardCheckpointRequest,
    BoardComparePinRequest,
    BoardCompactionHandoffResponse,
    BoardContextResponse,
    BoardCreateRequest,
    BoardDetailResponse,
    BoardListResponse,
    BoardMutationReceipt,
    BoardPatchRequest,
    BoardRestoreRequest,
    BoardRevisionResponse,
    BoardSnapshotLinkRequest,
)
from kait_os_main.services.board.events import publish_board_event
from kait_os_main.services.board.service import board_service
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _raise_board_http_error(exc: BoardDomainError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.to_error()) from exc


def _event_changed_receipt(changed: dict) -> dict:
    """Project mutation details into the bounded realtime invalidation vocabulary."""
    frame_count = sum(int(value or 0) for key, value in changed.items() if key.startswith("frame"))
    relation_count = sum(int(value or 0) for key, value in changed.items() if key.startswith("relation"))
    attachment_count = sum(int(value or 0) for key, value in changed.items() if key.startswith("attachment"))
    return {
        "frame_ids": [],
        "relation_ids": [],
        "attachment_ids": [],
        "counts": {
            "frames": frame_count,
            "relations": relation_count,
            "attachments": attachment_count,
        },
        "refetch_required": bool(frame_count or relation_count or attachment_count or changed),
    }


async def _publish_receipt(*, current_user: User, receipt: BoardMutationReceipt, db: AsyncSession) -> None:
    if not receipt.event:
        return
    board = await board_service._owned_board(
        db, user_id=current_user.user_id, board_id=receipt.board_id
    )
    await publish_board_event(
        user_id=current_user.user_id,
        owner_profile_id=board.ai_instance_id,
        event_name=receipt.event,
        data={
            "board_id": str(receipt.board_id),
            "revision": receipt.revision,
            "previous_revision": receipt.previous_revision,
            "action": receipt.action,
            "status": "committed",
            "changed": _event_changed_receipt(receipt.changed),
        },
    )


@router.post("", response_model=BoardDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_board(
    payload: BoardCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardDetailResponse:
    try:
        result = await board_service.create_board(
            db,
            user_id=current_user.user_id,
            request=payload,
            actor_type="user",
            actor_id=str(current_user.user_id),
        )
        await publish_board_event(
            user_id=current_user.user_id,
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
        return result
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.get("", response_model=BoardListResponse)
async def list_boards(
    scope: str | None = None,
    session_id: UUID | None = None,
    ai_instance_id: UUID | None = None,
    board_status: str | None = Query(default="active", alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardListResponse:
    try:
        return await board_service.list_boards(
            db,
            user_id=current_user.user_id,
            scope=scope,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            status=board_status,
            limit=limit,
            offset=offset,
        )
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.get("/{board_id}", response_model=BoardDetailResponse)
async def get_board(
    board_id: UUID,
    view: str = Query(default="full"),
    frame_ids: list[UUID] | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardDetailResponse:
    try:
        return await board_service.get_board(
            db, user_id=current_user.user_id, board_id=board_id, view=view, frame_ids=frame_ids
        )
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.patch("/{board_id}", response_model=BoardMutationReceipt)
async def patch_board(
    board_id: UUID,
    payload: BoardPatchRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardMutationReceipt:
    try:
        receipt = await board_service.apply_patch(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            base_revision=payload.base_revision,
            operations=payload.operations,
            actor_type="user",
            actor_id=str(current_user.user_id),
            message=payload.message,
            idempotency_key=payload.idempotency_key,
        )
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
        return receipt
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)


@router.post("/{board_id}/compare-pins", response_model=BoardMutationReceipt)
async def pin_board_compare(
    board_id: UUID,
    payload: BoardComparePinRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardMutationReceipt:
    try:
        receipt = await board_service.pin_chat_compare(
            db, user_id=current_user.user_id, board_id=board_id, request=payload,
        )
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)
    if not receipt.idempotency_replayed:
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
    return receipt


@router.post("/{board_id}/checkpoint", response_model=BoardMutationReceipt)
async def checkpoint_board(
    board_id: UUID,
    payload: BoardCheckpointRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardMutationReceipt:
    try:
        receipt = await board_service.checkpoint(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            base_revision=payload.base_revision,
            actor_type="user",
            actor_id=str(current_user.user_id),
            message=payload.message,
            session_compaction_snapshot_id=payload.session_compaction_snapshot_id,
            selection_digest=payload.selection_digest,
            idempotency_key=payload.idempotency_key,
        )
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
        return receipt
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)


@router.post("/{board_id}/restore", response_model=BoardMutationReceipt)
async def restore_board(
    board_id: UUID,
    payload: BoardRestoreRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardMutationReceipt:
    try:
        receipt = await board_service.restore(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            base_revision=payload.base_revision,
            checkpoint_revision=payload.checkpoint_revision,
            actor_type="user",
            actor_id=str(current_user.user_id),
            message=payload.message,
            idempotency_key=payload.idempotency_key,
        )
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
        return receipt
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)


@router.post("/{board_id}/snapshot-link", response_model=BoardMutationReceipt)
async def link_board_snapshot(
    board_id: UUID,
    payload: BoardSnapshotLinkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardMutationReceipt:
    try:
        receipt = await board_service.link_snapshot(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            base_revision=payload.base_revision,
            asset_ref=payload.asset_ref,
            captured_revision=payload.captured_revision,
            media_type=payload.media_type,
            metadata=payload.metadata,
            actor_type="user",
            actor_id=str(current_user.user_id),
            idempotency_key=payload.idempotency_key,
        )
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
        return receipt
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)


@router.get("/{board_id}/context", response_model=BoardContextResponse)
async def get_board_context(
    board_id: UUID,
    detail: str = Query(default="brief"),
    frame_ids: list[UUID] | None = Query(default=None),
    max_chars: int = Query(default=50_000, ge=1_024, le=50_000),
    expected_revision: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> BoardContextResponse:
    try:
        return await board_service.context(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            detail=detail,
            frame_ids=frame_ids,
            max_chars=max_chars,
            expected_revision=expected_revision,
        )
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.get(
    "/{board_id}/compaction-handoffs",
    response_model=list[BoardCompactionHandoffResponse],
)
async def list_board_compaction_handoffs(
    board_id: UUID,
    snapshot_id: str | None = Query(default=None, max_length=255),
    limit: int = Query(default=100, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> list[BoardCompactionHandoffResponse]:
    try:
        return await board_service.list_compaction_handoffs(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            snapshot_id=snapshot_id,
            limit=limit,
        )
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.get("/{board_id}/revisions", response_model=list[BoardRevisionResponse])
async def list_board_revisions(
    board_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> list[BoardRevisionResponse]:
    try:
        return await board_service.list_revisions(
            db, user_id=current_user.user_id, board_id=board_id, limit=limit
        )
    except BoardDomainError as exc:
        _raise_board_http_error(exc)


@router.delete("/{board_id}", status_code=status.HTTP_204_NO_CONTENT)
async def archive_board(
    board_id: UUID,
    if_revision: int = Query(ge=1),
    idempotency_key: str = Query(min_length=1, max_length=255),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> Response:
    try:
        receipt = await board_service.archive(
            db,
            user_id=current_user.user_id,
            board_id=board_id,
            base_revision=if_revision,
            actor_type="user",
            actor_id=str(current_user.user_id),
            idempotency_key=idempotency_key,
        )
        await _publish_receipt(current_user=current_user, receipt=receipt, db=db)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except BoardDomainError as exc:
        await db.rollback()
        _raise_board_http_error(exc)
