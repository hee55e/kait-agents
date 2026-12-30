"""
Pipeline Control Router
파이프라인 실행을 수동/자동으로 제어하는 API 엔드포인트
"""

import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.control_mode import ControlQueueManager, ExecutionMode
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.crud.chat import crud_chat_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/pipeline")

# === Request/Response Models ===


class ControlModeRequest(BaseModel):
    """제어 모드 설정 요청"""

    mode: str  # "auto" or "manual"
    control_levels: dict | None = None  # {"unit_level": bool, "turn_level": bool, "recursion_auto": bool}


class ControlModeResponse(BaseModel):
    """제어 모드 설정 응답"""

    status: str
    mode: str
    control_levels: dict | None
    message: str


class ControlDecisionRequest(BaseModel):
    """체크포인트 결정 요청"""

    action: str  # "continue", "modify", "feedback", "skip", "cancel"
    new_input: str | None = None
    feedback: str | None = None


class FeedbackRequest(BaseModel):
    """피드백 전송 요청"""

    content: str


class SessionInfoResponse(BaseModel):
    """세션 정보 응답"""

    session_id: str
    mode: str
    control_levels: dict
    has_queue: bool
    feedback_count: int
    queue_size: int


# === Helpers ===


async def _enforce_session_ownership(db: AsyncSession, session_id: UUID, user_id: UUID) -> None:
    session = await crud_chat_session.get_session(db, session_id)
    if session is None or session.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found."
        )


# === Endpoints ===


@router.post("/control/{session_id}/mode", response_model=ControlModeResponse)
async def set_control_mode(
    session_id: UUID,
    request: ControlModeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    세션의 제어 모드를 설정합니다.

    - auto: 자동 실행 (피드백은 가능)
    - manual: 수동 제어 (체크포인트에서 대기)
    """
    await _enforce_session_ownership(db, session_id, current_user.user_id)

    try:
        # 모드 검증
        mode = ExecutionMode[request.mode.upper()]

        # 제어 레벨 설정 (다중 선택 가능)
        control_levels = request.control_levels
        if control_levels is None:
            # 기본값: 수동 모드일 때는 도구 호출 체크 활성화
            if mode == ExecutionMode.MANUAL:
                control_levels = {
                    "tool_calls": True,  # 도구 호출 승인
                    "iterations": False,  # 재귀 반복 체크
                    "processor_boundary": False,  # 프로세서 경계
                }
            else:
                control_levels = {"tool_calls": False, "iterations": False, "processor_boundary": False}

        # 모드 설정
        ControlQueueManager.set_mode(str(session_id), mode, control_levels)

        logger.info(
            f"[PipelineControl] Set mode for session {session_id}: {mode.value}, control_levels: {control_levels}"
        )

        return ControlModeResponse(
            status="success",
            mode=mode.value,
            control_levels=control_levels,
            message=f"Control mode set to {mode.value}",
        )

    except KeyError:
        logger.error(f"[PipelineControl] Invalid mode: {request.mode}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid mode: {request.mode}. Valid modes are: auto, manual",
        )
    except ValueError as e:
        logger.error(f"[PipelineControl] Invalid granularity: {request.granularity}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"[PipelineControl] Error setting mode: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/control/{session_id}/decision")
async def send_control_decision(
    session_id: UUID,
    request: ControlDecisionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    체크포인트에서 사용자의 결정을 전송합니다.

    Actions:
    - continue: 계속 진행
    - modify: 입력 수정 (new_input 필요)
    - feedback: 피드백 추가 (feedback 필요)
    - skip: 현재 단계 건너뛰기
    - cancel: 전체 실행 취소
    """
    await _enforce_session_ownership(db, session_id, current_user.user_id)

    try:
        decision = {
            "action": request.action,
            "new_input": request.new_input,
            "feedback": request.feedback,
            "timestamp": datetime.now().isoformat(),
        }

        await ControlQueueManager.send_decision(str(session_id), decision)

        logger.info(f"[PipelineControl] Decision sent for session {session_id}: {request.action}")

        return {"status": "success", "message": f"Decision '{request.action}' queued"}

    except Exception as e:
        logger.error(f"[PipelineControl] Error sending decision: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/control/{session_id}/feedback")
async def send_feedback(
    session_id: UUID,
    request: FeedbackRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    자동 실행 중 피드백을 전송합니다.
    피드백은 다음 턴이나 프로세서에서 반영됩니다.
    """
    await _enforce_session_ownership(db, session_id, current_user.user_id)

    try:
        await ControlQueueManager.add_feedback(str(session_id), request.content)

        logger.info(f"[PipelineControl] Feedback sent for session {session_id}: {request.content[:100]}...")

        return {"status": "success", "message": "Feedback added to queue"}

    except Exception as e:
        logger.error(f"[PipelineControl] Error sending feedback: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/control/{session_id}/info", response_model=SessionInfoResponse)
async def get_session_info(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """세션의 제어 상태 정보를 조회합니다."""
    await _enforce_session_ownership(db, session_id, current_user.user_id)

    try:
        info = ControlQueueManager.get_session_info(str(session_id))

        return SessionInfoResponse(**info)

    except Exception as e:
        logger.error(f"[PipelineControl] Error getting session info: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/control/sessions", response_model=list[str])
async def get_all_sessions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """현재 사용자가 소유한 활성 제어 세션 목록을 조회합니다."""
    try:
        sessions = ControlQueueManager.get_all_sessions()
        filtered_sessions = []
        for s_id in sessions:
            try:
                s_uuid = UUID(s_id)
                session = await crud_chat_session.get_session(db, s_uuid)
                if session and session.user_id == current_user.user_id:
                    filtered_sessions.append(s_id)
            except ValueError:
                continue
        return filtered_sessions

    except Exception as e:
        logger.error(f"[PipelineControl] Error getting sessions: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("/control/{session_id}/cleanup")
async def cleanup_session(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    세션 종료 시 제어 큐를 정리합니다.
    메모리에서 세션 관련 데이터를 모두 제거합니다.
    """
    await _enforce_session_ownership(db, session_id, current_user.user_id)
    try:
        ControlQueueManager.cleanup(str(session_id))

        logger.info(f"[PipelineControl] Cleaned up session {session_id}")

        return {"status": "success", "message": f"Session {session_id} cleaned up"}

    except Exception as e:
        logger.error(f"[PipelineControl] Error cleaning up session: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/control/{session_id}/pause")
async def pause_execution(session_id: UUID):
    """
    실행을 일시 중지합니다.

    ⚠️ 현재 미구현 상태 - Human-in-the-loop은 InterruptEdge를 사용하세요.
    """
    # ⚠️ Manual pause는 현재 미구현 - executor가 큐를 확인하지 않음
    # Human-in-the-loop은 그래프에 InterruptEdge를 배치하여 구현
    logger.warning(
        f"[PipelineControl] Pause requested for session {session_id} but NOT IMPLEMENTED. "
        f"Use InterruptEdge in graph for Human-in-the-loop."
    )

    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Manual pause is not implemented. Use InterruptEdge in graph for Human-in-the-loop.",
    )


@router.post("/control/{session_id}/resume")
async def resume_execution(session_id: UUID):
    """
    일시 중지된 실행을 재개합니다.

    ⚠️ 현재 미구현 상태 - InterruptEdge 체크포인트에서 재개하려면 /api/v1/conversation/resume 사용
    """
    # ⚠️ Manual resume은 현재 미구현 - pause가 동작하지 않으므로 resume도 의미 없음
    # InterruptEdge로 중단된 실행을 재개하려면 /api/v1/conversation/resume API 사용
    logger.warning(
        f"[PipelineControl] Resume requested for session {session_id} but NOT IMPLEMENTED. "
        f"For InterruptEdge checkpoints, use /api/v1/conversation/resume endpoint."
    )

    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Manual resume is not implemented. For InterruptEdge checkpoints, use /api/v1/conversation/resume endpoint.",
    )
