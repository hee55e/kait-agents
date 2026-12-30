# 파일명: routers/world_session.py
"""
World Session API Router
월드 세션 관련 REST API 엔드포인트
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.sessions.world import (
    WorldSession,
    WorldSessionBindingError,
    require_world_session_user_binding,
)
from kait_os_main.core.sessions.world.group_membership import (
    create_group_room, grant_group_manager, invite_group_ai, is_group, lock_owned_room, public_room_metadata,
)
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant, WorldSessionHistory
from kait_os_main.db_models.world_session import WorldSession as WorldSessionModel
from kait_os_main.routers.conversation.group_chat_turns import router as group_turn_router
from kait_os_main.schemas.world_session import (
    MessageRecord,
    ParticipantAdd,
    ParticipantInfo,
    SessionHistoryResponse,
    WorldSessionCreate,
    WorldSessionResponse,
    WorldSessionUpdate,
)
from kait_os_main.services.system.authn import get_current_user

router = APIRouter(tags=["world_sessions"])
router.include_router(group_turn_router)


async def _require_world_session_access(
    *,
    db: AsyncSession,
    session_id: UUID,
    current_user: User,
) -> WorldSessionModel:
    """Return the session only when the authenticated user is its owner or participant."""
    try:
        return await require_world_session_user_binding(
            db,
            world_session_id=session_id,
            user_id=current_user.user_id,
        )
    except WorldSessionBindingError as exc:
        status_code = status.HTTP_404_NOT_FOUND if exc.reason == "missing" else status.HTTP_403_FORBIDDEN
        detail = "Session not found" if exc.reason == "missing" else "Access denied"
        raise HTTPException(status_code=status_code, detail=detail) from exc


@router.get("/health")
async def health_check():
    """Health check endpoint for world sessions"""
    return {"status": "ok", "message": "World Session API is running", "group_chat_version": 1}


@router.get("/test-db")
async def test_db(db: AsyncSession = Depends(get_db)):
    """Test database connection for world sessions"""
    try:
        from sqlalchemy import text

        await db.execute(text("SELECT 1"))

        # Check if world_sessions table exists (PostgreSQL)
        table_check = await db.execute(
            text("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'world_sessions')")
        )
        table_exists = table_check.scalar()

        # Also check related tables
        participants_check = await db.execute(
            text("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'session_participants')")
        )
        participants_exists = participants_check.scalar()

        history_check = await db.execute(
            text("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'session_history')")
        )
        history_exists = history_check.scalar()

        return {
            "db_connected": True,
            "world_sessions_table_exists": table_exists,
            "session_participants_table_exists": participants_exists,
            "session_history_table_exists": history_exists,
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("", response_model=WorldSessionResponse)
async def create_world_session(
    request: WorldSessionCreate, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """월드 세션 생성"""
    name = request.name.strip()
    if not name:
        raise HTTPException(422, "A room name is required")
    if request.participant_ids is not None:
        if request.session_type.value != "private":
            raise HTTPException(422, "Group chat rooms must be private")
        room = await create_group_room(db, current_user, name, request.description, request.participant_ids)
        return await get_world_session(room.session_id, db, current_user)
    session = await WorldSession.create_world_session(
        db=db, owner_id=current_user.user_id, name=name,
        session_type=request.session_type, description=request.description,
    )

    # Query participants separately to avoid lazy loading issues
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    # Re-query the session with participants loaded
    query = (
        select(WorldSessionModel)
        .options(selectinload(WorldSessionModel.participants))
        .where(WorldSessionModel.session_id == session.session_id)
    )

    result = await db.execute(query)
    session_with_participants = result.scalar_one()

    # Response 변환
    participants = []
    for p in session_with_participants.participants:
        participants.append(
            ParticipantInfo(
                id=p.id,
                participant_id=p.participant_id,
                participant_type=p.participant_type.value,
                display_name=p.display_name,
                role=p.role,
                avatar_url=p.avatar_url,
                permissions=p.permissions,
                is_online=p.is_online,
                last_seen_at=p.last_seen_at,
                joined_at=p.joined_at,
                ai_config=p.ai_config,
            )
        )

    return WorldSessionResponse(
        session_id=session_with_participants.session_id,
        name=session_with_participants.name,
        owner_id=session_with_participants.owner_id,
        session_type=session_with_participants.session_type.value,
        description=session_with_participants.description,
        session_metadata=session_with_participants.session_metadata or {},
        participants=participants,
        created_at=session_with_participants.created_at,
        updated_at=session_with_participants.updated_at or session_with_participants.created_at,
        last_activity_at=session_with_participants.last_activity_at or session_with_participants.created_at,
    )


@router.get("", response_model=list[WorldSessionResponse])
async def list_world_sessions(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """사용자의 월드 세션 목록 조회"""
    from sqlalchemy import or_, select
    from sqlalchemy.orm import selectinload

    if not getattr(current_user, "is_active", True):
        raise HTTPException(403, "Inactive account")

    # 소유하거나 참여 중인 세션 조회
    query = (
        select(WorldSessionModel)
        .options(selectinload(WorldSessionModel.participants))
        .where(
            or_(
                WorldSessionModel.owner_id == current_user.user_id,
                WorldSessionModel.participants.any(
                    (SessionParticipant.participant_id == current_user.user_id)
                    & (SessionParticipant.participant_type == ParticipantType.USER)
                ),
            )
        )
    )

    result = await db.execute(query)
    sessions = result.scalars().all()

    responses = []
    for session in sessions:
        participants = []
        for p in session.participants:
            participants.append(
                ParticipantInfo(
                    id=p.id,
                    participant_id=p.participant_id,
                    participant_type=p.participant_type.value,
                    display_name=p.display_name,
                    role=p.role,
                    avatar_url=p.avatar_url,
                    permissions=p.permissions,
                    is_online=p.is_online,
                    last_seen_at=p.last_seen_at,
                    joined_at=p.joined_at,
                    ai_config=p.ai_config,
                )
            )

        responses.append(
            WorldSessionResponse(
                session_id=session.session_id,
                name=session.name,
                owner_id=session.owner_id,
                session_type=session.session_type.value,
                description=session.description,
                max_participants=session.max_participants,
                is_active=session.is_active,
                private_config=session.private_config if session.owner_id == current_user.user_id else None,
                public_config=session.public_config,
                session_metadata=public_room_metadata(session.session_metadata),
                participants=participants,
                created_at=session.created_at,
                updated_at=session.updated_at,
                last_activity_at=session.last_activity_at,
            )
        )

    return responses


@router.get("/{session_id}", response_model=WorldSessionResponse)
async def get_world_session(
    session_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """특정 월드 세션 조회"""
    session = await WorldSession.get_world_session(db, session_id)

    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # DB에서 WorldSessionModel 조회 (모든 필드 접근용)
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    query = (
        select(WorldSessionModel)
        .options(selectinload(WorldSessionModel.participants))
        .where(WorldSessionModel.session_id == session_id)
    )

    result = await db.execute(query)
    session_model = result.scalar_one_or_none()
    if session_model is None or not session_model.is_active or not getattr(current_user, "is_active", True):
        raise HTTPException(404, "Session not found")

    # 권한 확인
    if session_model.owner_id != current_user.user_id:
        # 참여자인지 확인
        is_participant = any(p.participant_type == ParticipantType.USER and p.participant_id == current_user.user_id for p in session_model.participants)
        if not is_participant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    participants = []
    for p in session_model.participants:
        participants.append(
            ParticipantInfo(
                id=p.id,
                participant_id=p.participant_id,
                participant_type=p.participant_type.value,
                display_name=p.display_name,
                role=p.role,
                avatar_url=p.avatar_url,
                permissions=p.permissions,
                is_online=p.is_online,
                last_seen_at=p.last_seen_at,
                joined_at=p.joined_at,
                ai_config=p.ai_config,
            )
        )

    return WorldSessionResponse(
        session_id=session_model.session_id,
        name=session_model.name,
        owner_id=session_model.owner_id,
        session_type=session_model.session_type.value,
        description=session_model.description,
        max_participants=session_model.max_participants,
        is_active=session_model.is_active,
        private_config=session_model.private_config if session_model.owner_id == current_user.user_id else None,
        public_config=session_model.public_config,
        session_metadata=public_room_metadata(session_model.session_metadata),
        participants=participants,
        created_at=session_model.created_at,
        updated_at=session_model.updated_at or session_model.created_at,
        last_activity_at=session_model.last_activity_at,
    )


@router.put("/{session_id}", response_model=WorldSessionResponse)
async def update_world_session(
    session_id: UUID,
    request: WorldSessionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """월드 세션 정보 업데이트 (이름, 설명, 메타데이터)"""
    # Query session with participants upfront
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    query = (
        select(WorldSessionModel)
        .options(selectinload(WorldSessionModel.participants))
        .where(WorldSessionModel.session_id == session_id)
    )

    result = await db.execute(query)
    session = result.scalar_one_or_none()

    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 권한 확인
    if session.owner_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner can update session")

    # Serialize updates to the shared JSON column with the group-turn owner.
    if request.session_metadata is not None:
        if any(k.startswith("group_chat_") for k in request.session_metadata):
            raise HTTPException(422, "Group chat state is server managed")
        session = await lock_owned_room(db, session_id, current_user.user_id)
    if request.name is not None:
        name = request.name.strip()
        if not name or len(name) > 255:
            raise HTTPException(422, "Invalid room name")
        session.name = name
    if request.description is not None:
        session.description = request.description
    if request.session_metadata is not None:
        # 기존 metadata와 병합
        session.session_metadata = {**(session.session_metadata or {}), **request.session_metadata}

    session.updated_at = datetime.now()

    await db.commit()
    await db.refresh(session)

    # Response 변환
    participants = []
    for p in session.participants:
        participants.append(
            ParticipantInfo(
                id=p.id,
                participant_id=p.participant_id,
                participant_type=p.participant_type.value,
                display_name=p.display_name,
                role=p.role,
                avatar_url=p.avatar_url,
                permissions=p.permissions,
                is_online=p.is_online,
                last_seen_at=p.last_seen_at,
                joined_at=p.joined_at,
                ai_config=p.ai_config,
            )
        )

    return WorldSessionResponse(
        session_id=session.session_id,
        name=session.name,
        owner_id=session.owner_id,
        session_type=session.session_type.value,
        description=session.description,
        max_participants=session.max_participants,
        is_active=session.is_active,
        private_config=session.private_config if session.owner_id == current_user.user_id else None,
        public_config=session.public_config,
        session_metadata=public_room_metadata(session.session_metadata),
        participants=participants,
        created_at=session.created_at,
        updated_at=session.updated_at or session.created_at,
        last_activity_at=session.last_activity_at,
    )


@router.post("/{session_id}/participants/ai")
async def add_ai_participant(
    session_id: UUID,
    request: ParticipantAdd,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """AI 참가자 추가"""
    # WorldSession 인스턴스 가져오기 (권한 확인 포함)
    world_session = await WorldSession.get_world_session(db=db, session_id=session_id)

    if not world_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    if world_session.owner_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner can add participants")

    if is_group(world_session.session_metadata):
        locked = await lock_owned_room(db, session_id, current_user.user_id)
        await invite_group_ai(db, locked, request.participant_id)
        return {"message": "AI participant added successfully"}

    # AI 인스턴스 소유권 확인
    from kait_os_main.crud.ai import crud_cognitive_architecture

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, request.participant_id)

    if not ai_instance or ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="AI instance not found or access denied")

    await world_session.add_participant(
        participant_id=request.participant_id,
        participant_type=ParticipantType.AI,
        display_name=ai_instance.name,
        role=ai_instance.name,
    )

    return {"message": "AI participant added successfully"}


@router.put("/{session_id}/participants/users/{participant_id}/manager", status_code=204)
async def set_group_manager(
    session_id: UUID, participant_id: UUID,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    await grant_group_manager(db, session_id, current_user, participant_id)


@router.delete("/{session_id}/participants/{participant_id}")
async def remove_participant(
    session_id: UUID,
    participant_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """참가자 제거"""
    # WorldSession 인스턴스 가져오기 (권한 확인 포함)
    world_session = await WorldSession.get_world_session(db=db, session_id=session_id)

    if not world_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    if world_session.owner_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner can remove participants")

    if is_group(world_session.session_metadata):
        await lock_owned_room(db, session_id, current_user.user_id)
        if participant_id == current_user.user_id:
            raise HTTPException(409, "The room owner cannot be removed")
    await world_session.remove_participant(participant_id)
    return {"message": "Participant removed successfully"}


@router.get("/{session_id}/history", response_model=list[SessionHistoryResponse])
async def get_session_history(
    session_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    before_id: int | None = Query(None, ge=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """세션 히스토리 조회"""
    # WorldSession으로 권한 확인 및 히스토리 가져오기
    session = await WorldSession.get_world_session(db, session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 소유자이거나 참여자인지 확인
    if session.owner_id != current_user.user_id:
        is_participant = any(p.participant_type == ParticipantType.USER and p.participant_id == current_user.user_id for p in session.participants)
        if not is_participant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    await _require_world_session_access(db=db, session_id=session_id, current_user=current_user)
    if not getattr(current_user, "is_active", True):
        raise HTTPException(404, "Session not found")

    # WorldSessionHistory 객체로 변환 (기존 코드와 호환)
    from sqlalchemy import select

    stmt = select(WorldSessionHistory).where(WorldSessionHistory.session_id == session_id)
    if is_group(session.session_metadata):
        # Every chat row published into a group room belongs on its timeline,
        # whoever produced it (turn scheduler or the conversation runtime).
        stmt = stmt.where(
            WorldSessionHistory.message_type == "chat", WorldSessionHistory.channel_id.is_(None),
        )
    if before_id is not None:
        stmt = stmt.where(WorldSessionHistory.id < before_id)
    stmt = stmt.order_by(WorldSessionHistory.id.desc()).limit(limit)
    result = await db.execute(stmt)
    history = result.scalars().all()

    # Reverse the order so newest is at bottom when displayed
    responses = []
    for h in reversed(history):
        # Get sender name from participants if not stored
        sender_name = h.sender_name
        if not sender_name:
            # Try to find participant name
            participant = next((p for p in session.participants if p.participant_id == h.sender_id), None)
            if participant:
                sender_name = participant.display_name
            else:
                sender_name = "Unknown"

        response_dict = {
            "id": h.id,
            "session_id": h.session_id,
            "sender_id": h.sender_id,
            "sender_type": h.sender_type.value,
            "sender_name": sender_name,
            "content": h.content or {},
            "message_type": h.message_type,
            "target_id": h.target_id,
            "channel_id": h.channel_id,
            "session_metadata": h.session_metadata,
            "timestamp": h.timestamp,
        }

        responses.append(SessionHistoryResponse(**response_dict))

    return responses


@router.post("/{session_id}/cancel")
async def cancel_all_session_requests(
    session_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """세션의 모든 진행 중인 요청 취소"""
    # 세션 가져오기
    session = await WorldSession.get_world_session(db, session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 권한 확인 (소유자만 가능)
    if session.owner_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only session owner can cancel requests")

    if is_group(session.session_metadata):
        raise HTTPException(409, "Use group-turns/stop to stop the active group turn")
    # 요청 취소
    cancelled_count = await session.cancel_all_requests()

    return {
        "status": "success",
        "cancelled_count": cancelled_count,
        "message": f"Cancelled {cancelled_count} active requests",
    }


@router.delete("/{session_id}/messages/{message_id}")
async def delete_message(
    session_id: UUID,
    message_id: int,  # Integer ID로 변경
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """메시지 삭제 (소프트 삭제)"""
    # 세션 가져오기
    session = await WorldSession.get_world_session(db, session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 권한 확인
    if session.owner_id != current_user.user_id:
        # 참여자인지 확인
        is_participant = any(p.participant_type == ParticipantType.USER and p.participant_id == current_user.user_id for p in session.participants)
        if not is_participant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    if is_group(session.session_metadata):
        raise HTTPException(409, "Individual group messages cannot be removed from a published turn")
    # 메시지 삭제
    success = await session.delete_message(message_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found or already deleted")

    return {"status": "success", "message": "Message deleted"}


@router.put("/{session_id}/messages/{message_id}")
async def edit_message(
    session_id: UUID,
    message_id: int,  # Integer ID로 변경
    request: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """메시지 수정"""
    # 세션 가져오기
    session = await WorldSession.get_world_session(db, session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 권한 확인
    if session.owner_id != current_user.user_id:
        # 참여자인지 확인
        is_participant = any(p.participant_type == ParticipantType.USER and p.participant_id == current_user.user_id for p in session.participants)
        if not is_participant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    if is_group(session.session_metadata):
        # Speaker attribution and the text subsequent participants read must stay consistent.
        # Group chat does not offer in-place rewriting of already published turns.
        raise HTTPException(409, "Published group messages cannot be rewritten. Send a correction instead.")
    # 새 내용 추출
    new_content = request.get("content")
    if not new_content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Content is required")

    # 메시지 수정
    success = await session.edit_message(message_id, new_content)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found or cannot be edited")

    return {"status": "success", "message": "Message edited"}


@router.post("/{session_id}/message")
async def record_message(
    session_id: UUID,
    request: MessageRecord,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """세션에 메시지 기록"""
    # 권한 확인
    session = await WorldSession.get_world_session(db, session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World session not found")

    # 소유자이거나 참여자인지 확인
    is_owner = session.owner_id == current_user.user_id
    is_participant = any(p.participant_type == ParticipantType.USER and p.participant_id == current_user.user_id for p in session.participants)

    if not is_owner and not is_participant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    # WorldSession 인스턴스 가져오기
    world_session = await WorldSession.get_world_session(db=db, session_id=session_id)

    if not world_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    # The authenticated publisher, not request data, owns the user attribution.
    if request.sender_id is not None and request.sender_id != current_user.user_id:
        raise HTTPException(403, "Cannot post as another participant")
    sender_id = current_user.user_id

    # UCF 형식으로 content 구성
    ucf_parts = [{"type": "text", "text": request.message_content}]

    # 첨부 파일을 UCF parts로 변환
    if request.attachments:
        for attachment in request.attachments:
            if attachment.get("mime", "").startswith("image/"):
                # 이미지 첨부 파일
                ucf_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{attachment['mime']};base64,{attachment['content_base64']}"},
                    }
                )
            else:
                # 기타 파일은 metadata로 저장
                ucf_parts.append({"type": "file", "file": attachment})

    # DB 저장 형식: {"ucf": [...], "text": "...", "attachments": [...]}
    content = {
        "ucf": ucf_parts,
        "text": request.message_content,
        "attachments": request.attachments if request.attachments else [],
    }

    history = await world_session.add_history(
        session_id=session_id,
        sender_id=sender_id,
        sender_type=ParticipantType.USER,
        message_type="chat",
        content=content,
        target_id=request.target_id,
    )

    return {
        "message": "Message recorded successfully",
        "history_id": history.id,
        "timestamp": history.timestamp.isoformat() if history.timestamp else None,
    }


@router.delete("/{session_id}")
async def delete_world_session(
    session_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """월드 세션 삭제"""
    # 권한 확인
    session = await WorldSession.get_world_session(db, session_id)
    if not session or session.owner_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner can delete session")

    # 히스토리와 참가자 먼저 삭제
    from sqlalchemy import delete

    # 히스토리 삭제
    await db.execute(delete(WorldSessionHistory).where(WorldSessionHistory.session_id == session_id))

    # 참가자 삭제
    await db.execute(delete(SessionParticipant).where(SessionParticipant.session_id == session_id))

    # 세션 삭제
    await db.execute(delete(WorldSessionModel).where(WorldSessionModel.session_id == session_id))

    await db.commit()

    return {"message": "World session deleted successfully"}


# SSE streaming endpoint removed - replaced by polling API
# Use: GET /world-sessions/{session_id}/messages?since={timestamp}


@router.get("/{session_id}/requests")
async def get_session_requests(
    session_id: UUID,
    include_completed: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get all active requests for a world session"""
    from kait_os_main.core.sessions.world.managers.request_tracker import request_tracker

    await _require_world_session_access(db=db, session_id=session_id, current_user=current_user)

    # Get requests from tracker
    requests = await request_tracker.get_session_requests(session_id=session_id, include_completed=include_completed)

    # Convert to dict format
    requests_data = []
    for req in requests:
        req_dict = await request_tracker.to_dict(req)
        requests_data.append(req_dict)

    # Get counts
    pending_count = await request_tracker.get_pending_count(session_id)
    processing_count = await request_tracker.get_processing_count(session_id)

    return {
        "session_id": str(session_id),
        "requests": requests_data,
        "counts": {
            "pending": pending_count,
            "processing": processing_count,
            "total_active": pending_count + processing_count,
        },
    }


@router.post("/{session_id}/requests/{request_id}/cancel")
async def cancel_request(
    session_id: UUID,
    request_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cancel a specific request"""
    from kait_os_main.core.sessions.world.managers.active_tasks import active_tasks_manager
    from kait_os_main.core.sessions.world.managers.request_tracker import request_tracker

    await _require_world_session_access(db=db, session_id=session_id, current_user=current_user)
    tracked_request = await request_tracker.get_request_info(request_id)
    if not tracked_request or tracked_request.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request not found in this session")


    # Cancel the actual running task
    task_cancelled = await active_tasks_manager.cancel_request(request_id)

    # Update request status in tracker
    success = await request_tracker.cancel_request(request_id)

    if not success and not task_cancelled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request not found or cannot be cancelled")

    return {
        "message": "Request cancelled successfully",
        "request_id": str(request_id),
        "task_cancelled": task_cancelled,
    }


@router.post("/{session_id}/requests/cancel-all")
async def cancel_all_requests(
    session_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Cancel all pending/processing requests for a session"""
    from kait_os_main.core.sessions.world.managers.active_tasks import active_tasks_manager
    from kait_os_main.core.sessions.world.managers.request_tracker import request_tracker

    await _require_world_session_access(db=db, session_id=session_id, current_user=current_user)

    # Cancel all actual running tasks
    tasks_cancelled = await active_tasks_manager.cancel_session_tasks(session_id)

    # Update all request statuses in tracker
    cancelled_count = await request_tracker.cancel_all_requests(session_id)

    return {
        "message": f"Cancelled {cancelled_count} requests",
        "cancelled_count": cancelled_count,
        "tasks_cancelled": tasks_cancelled,
    }
