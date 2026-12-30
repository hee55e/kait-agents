"""
Ephemeral Session Router

임시 세션 기반 테스트/디버깅용 API
- DB 저장 없이 인메모리로 동작
- kait_studio Run, 프로세서 단독 테스트 지원
"""

import logging
import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from kait_os_main.core.common.events import (
    InternalEventType,
    build_tool_lifecycle_state,
    extract_event_payload,
    normalize_stream_events_for_sse_passthrough,
)
from kait_os_main.core.sessions.ephemeral import ephemeral_manager
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.ephemeral import (
    EphemeralGraphTestRequest,
    EphemeralManagerStats,
    EphemeralProcessorTestRequest,
    EphemeralRunRequest,
    EphemeralRunResponse,
    EphemeralSessionCreateResponse,
    EphemeralSessionStats,
)
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()
DB_DEPENDENCY = Depends(get_db)
CURRENT_USER_DEPENDENCY = Depends(get_current_active_user)


def _first_non_empty_attachment_string(*values: Any) -> str:
    for value in values:
        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                return normalized
    return ""


def _normalize_ephemeral_attachment(att: dict[str, Any]) -> dict[str, Any]:
    raw_type = _first_non_empty_attachment_string(att.get("type"))
    normalized_type = raw_type if raw_type and "/" not in raw_type else "inline_data"
    mime_type = _first_non_empty_attachment_string(
        att.get("mime_type"),
        att.get("mime"),
        att.get("content_type"),
        raw_type if "/" in raw_type else None,
    )
    if not mime_type:
        mime_type = "application/octet-stream"
    content_base64 = _first_non_empty_attachment_string(
        att.get("content_base64"),
        att.get("data"),
        att.get("base64"),
        att.get("content"),
    )
    normalized_att = {
        "type": normalized_type,
        "mime_type": mime_type,
        "mime": mime_type,
        "content_base64": content_base64,
        "filename": _first_non_empty_attachment_string(
            att.get("filename"),
            att.get("file_name"),
            att.get("name"),
        ),
        "url": _first_non_empty_attachment_string(
            att.get("url"),
            att.get("file_url"),
            att.get("reference"),
        ),
        "id": att.get("id"),
        "file_id": att.get("file_id"),
        "attachment_id": att.get("attachment_id") or att.get("attachmentId"),
        "title": _first_non_empty_attachment_string(att.get("title")),
    }
    return normalized_att


# =============================================================================
# 세션 관리 엔드포인트
# =============================================================================


@router.post("/sessions", response_model=EphemeralSessionCreateResponse)
async def create_ephemeral_session(
    ttl_seconds: int = 1800, max_messages: int = 100, current_user: User = CURRENT_USER_DEPENDENCY
):
    """임시 세션 생성"""
    session = ephemeral_manager.get_or_create(
        session_id=None,  # 새로 생성
        owner_id=current_user.user_id,
        ttl_seconds=ttl_seconds,
        max_messages=max_messages,
    )
    return EphemeralSessionCreateResponse(
        session_id=str(session.session_id),
        owner_id=str(session.owner_id),
        created_at=session._created_at.isoformat(),
        ttl_seconds=session._ttl_seconds,
        message="Ephemeral session created",
    )


@router.get("/sessions", response_model=list[EphemeralSessionStats])
async def list_ephemeral_sessions(current_user: User = CURRENT_USER_DEPENDENCY):
    """내 임시 세션 목록 조회"""
    sessions = ephemeral_manager.list_sessions(owner_id=current_user.user_id)
    return [EphemeralSessionStats(**s) for s in sessions]


@router.get("/sessions/{session_id}", response_model=EphemeralSessionStats)
async def get_ephemeral_session(session_id: UUID, current_user: User = CURRENT_USER_DEPENDENCY):
    """임시 세션 조회"""
    session = ephemeral_manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found or expired")
    if session.owner_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your session")
    return EphemeralSessionStats(**session.get_stats())


@router.delete("/sessions/{session_id}")
async def delete_ephemeral_session(session_id: UUID, current_user: User = CURRENT_USER_DEPENDENCY):
    """임시 세션 삭제"""
    session = ephemeral_manager.get(session_id)
    if session and session.owner_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your session")

    deleted = ephemeral_manager.delete(session_id)
    return {"deleted": deleted, "session_id": str(session_id)}


@router.get("/sessions/{session_id}/history")
async def get_ephemeral_history(
    session_id: UUID, limit: int = 50, current_user: User = CURRENT_USER_DEPENDENCY
):
    """임시 세션 히스토리 조회"""
    session = ephemeral_manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found or expired")
    if session.owner_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your session")

    history = await session.get_history(limit=limit)
    return {"session_id": str(session_id), "history": history, "count": len(history)}


@router.delete("/sessions/{session_id}/history")
async def clear_ephemeral_history(session_id: UUID, current_user: User = CURRENT_USER_DEPENDENCY):
    """임시 세션 히스토리 초기화"""
    session = ephemeral_manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found or expired")
    if session.owner_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your session")

    session.clear()
    return {"cleared": True, "session_id": str(session_id)}


# =============================================================================
# 실행 엔드포인트
# =============================================================================


@router.post("/run")
async def run_ephemeral(
    request: EphemeralRunRequest,
    db: AsyncSession = DB_DEPENDENCY,
    current_user: User = CURRENT_USER_DEPENDENCY,
):
    """
    임시 세션으로 AI 실행 (기존 AI Instance 사용)

    DB에 히스토리를 저장하지 않고 인메모리로 동작.
    개인 세션과 동일한 스트리밍 인프라 사용 (OrchestratorManager).
    SSE 스트리밍 응답.
    """
    import json

    from kait_os_main.crud.ai import crud_cognitive_architecture
    from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
    from kait_os_main.utils.sse_helper import SSEHelper

    # 1. AI Instance 검증
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, request.ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=404, detail="AI Instance not found")
    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your AI Instance")

    pipeline = ai_instance.cognitive_pipeline
    if not pipeline or not pipeline.get("nodes"):
        raise HTTPException(status_code=400, detail="AI has no valid pipeline")
    # The endpoint dependency remains alive for the StreamingResponse lifetime;
    # end its read transaction before any provider/tool wait begins.
    await db.rollback()

    # 2. EphemeralSession 생성/조회
    session = ephemeral_manager.get_or_create(session_id=request.session_id, owner_id=current_user.user_id)

    # 3. 첨부파일 표준화 + UCF 형식으로 user_input 구성
    # 개인 세션과 동일하게 이미지를 user_input 내에 inline_data로 포함
    normalized_attachments = []
    ucf_user_input = None  # UCF 형식의 user_input (이미지 포함)

    if request.attachments:
        ucf_parts = []

        # 텍스트 메시지가 있으면 먼저 추가
        if request.message:
            ucf_parts.append({"type": "text", "text": request.message})

        for att in request.attachments:
            normalized_att = _normalize_ephemeral_attachment(att)
            normalized_attachments.append(normalized_att)

            # 이미지/미디어 첨부파일은 UCF inline_data 또는 image_url로 변환
            mime_type = normalized_att.get("mime_type", "")
            is_media = (
                mime_type.startswith("image/") or mime_type.startswith("audio/") or mime_type.startswith("video/")
            )

            if is_media or normalized_att.get("type") == "image_url":
                if normalized_att.get("content_base64"):
                    ucf_parts.append(
                        {
                            "type": "inline_data",
                            "mime_type": mime_type,
                            "data": normalized_att.get("content_base64", ""),
                            "filename": normalized_att.get("filename", ""),
                            "id": normalized_att.get("id"),
                            "file_id": normalized_att.get("file_id"),
                            "attachment_id": normalized_att.get("attachment_id"),
                        }
                    )
                elif normalized_att.get("url"):
                    media_url = normalized_att.get("url", "")
                    if mime_type.startswith("audio/"):
                        ucf_parts.append(
                            {
                                "type": "audio",
                                "audio_url": media_url,
                                "filename": normalized_att.get("filename", ""),
                                "mime_type": mime_type,
                                "id": normalized_att.get("id"),
                                "file_id": normalized_att.get("file_id"),
                                "attachment_id": normalized_att.get("attachment_id"),
                            }
                        )
                    elif mime_type.startswith("video/"):
                        ucf_parts.append(
                            {
                                "type": "video",
                                "video_url": media_url,
                                "filename": normalized_att.get("filename", ""),
                                "mime_type": mime_type,
                                "id": normalized_att.get("id"),
                                "file_id": normalized_att.get("file_id"),
                                "attachment_id": normalized_att.get("attachment_id"),
                            }
                        )
                    else:
                        # URL 기반 이미지 (Gallery Item 등)
                        ucf_parts.append({"type": "image_url", "image_url": {"url": media_url}})

        # UCF 형식 결정: 미디어가 있으면 리스트, 없으면 텍스트
        if len(ucf_parts) > 1 or (len(ucf_parts) == 1 and ucf_parts[0].get("type") != "text"):
            ucf_user_input = ucf_parts
        elif ucf_parts:
            ucf_user_input = request.message

        logger.info(f"[Ephemeral] Built UCF user_input with {len(ucf_parts)} parts (media attachments included)")

    # 4. 사용자 메시지 저장 (인메모리)
    await session._save_to_history(
        sender_id=current_user.user_id,
        content=request.message,
        attachments=normalized_attachments,
        metadata={"sender_type": "user", **(request.metadata or {})},
    )

    session_id_str = str(session.session_id)

    def extract_content_from_sse(sse_string: str) -> tuple[str, bool]:
        """SSE 문자열에서 콘텐츠 추출"""
        try:
            # SSE 형식: "data: {...}\n\n" 에서 JSON 추출
            for line in sse_string.split("\n"):
                if line.startswith("data:"):
                    json_str = line[5:].strip()
                    if json_str:
                        data = json.loads(json_str)
                        event_type = data.get("event", "")
                        event_data = data.get("data", {})

                        if event_type in ("llm_token", "content", "content_chunk"):
                            delta = event_data.get("delta", {})
                            text = delta.get("text", "") or event_data.get("content", "")
                            return text, False
                        elif event_type == "pipeline_complete":
                            final_response = event_data.get("final_response", "")
                            if isinstance(final_response, str):
                                return final_response, True
                            elif isinstance(final_response, list):
                                # UCF 형식일 경우 텍스트 추출
                                texts = [p.get("text", "") for p in final_response if isinstance(p, dict)]
                                return "".join(texts), True
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
        return "", False

    async def event_generator():
        start_time = time.time()
        final_output = ""
        tool_lifecycle_state = build_tool_lifecycle_state()

        try:
            from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

            orchestrator = await OrchestratorManager.get_orchestrator(
                ai_instance_id=request.ai_instance_id, user=current_user
            )
            unit_of_work = get_orchestration_dependencies().unit_of_work
            # orchestrator.stream_turn()은 SSE 문자열을 직접 yield
            # ✅ FIX: UCF 형식 user_input 사용 (이미지를 inline으로 포함)
            # 개인 세션과 동일한 방식으로 이미지가 user_input 내에 포함됨
            effective_user_input = ucf_user_input if ucf_user_input else request.message
            async for sse_event in orchestrator.stream_turn(
                db=None,
                unit_of_work=unit_of_work,
                ai_instance_id=request.ai_instance_id,
                user_input=effective_user_input,
                session_id=session.session_id,
                input_type="text",
                attachments=normalized_attachments if normalized_attachments else None,
            ):
                normalized_sse_events = normalize_stream_events_for_sse_passthrough(
                    sse_event,
                    tool_lifecycle_state=tool_lifecycle_state,
                )
                for normalized_sse_event in normalized_sse_events:
                    # 콘텐츠 수집 (ephemeral 히스토리 저장용)
                    content, is_final = extract_content_from_sse(normalized_sse_event)
                    if is_final:
                        final_output = content
                    elif content:
                        final_output += content

                    # 계약 정규화된 이벤트 그대로 전달
                    yield normalized_sse_event

            # AI 응답 저장 (인메모리)
            await session._save_to_history(
                sender_id=request.ai_instance_id,
                content=final_output,
                attachments=[],
                metadata={
                    "sender_type": "ai",
                    "ai_instance_id": str(request.ai_instance_id),
                    "processing_time_ms": (time.time() - start_time) * 1000,
                },
            )

            # Ephemeral 전용 완료 이벤트
            yield SSEHelper.create_event(
                "ephemeral_complete",
                {
                    "session_id": session_id_str,
                    "output": final_output,
                    "processing_time_ms": (time.time() - start_time) * 1000,
                    "stats": session.get_stats(),
                },
            )

        except Exception as e:
            logger.error(f"[Ephemeral] Run error: {e}", exc_info=True)
            yield SSEHelper.create_event("error", {"error": str(e)})

    return EventSourceResponse(
        event_generator(),
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Ephemeral-Session-Id": session_id_str,
        },
    )


@router.post("/run-sync", response_model=EphemeralRunResponse)
async def run_ephemeral_sync(
    request: EphemeralRunRequest,
    db: AsyncSession = DB_DEPENDENCY,
    current_user: User = CURRENT_USER_DEPENDENCY,
):
    """
    임시 세션으로 AI 실행 (동기 응답)

    스트리밍 없이 최종 결과만 반환.
    테스트/디버깅에 적합.
    """
    import json

    from kait_os_main.core.context.provider import require_context_builder_instance
    from kait_os_main.core.orchestration.graph.executor import GraphExecutor
    from kait_os_main.core.orchestration.graph.loader import GraphLoader
    from kait_os_main.crud.ai import crud_cognitive_architecture
    from kait_os_main.services.execution_logs.request_scoped_service import ExecutionLogFactory
    from kait_os_main.services.processor_runner.main import ProcessorRunnerService

    start_time = time.time()

    # 1. AI Instance 로드
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, request.ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=404, detail="AI Instance not found")
    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Not your AI Instance")

    pipeline = ai_instance.cognitive_pipeline
    if not pipeline or not pipeline.get("nodes"):
        raise HTTPException(status_code=400, detail="AI has no valid pipeline")

    # 1.5. GraphLoader로 프로세서 로드
    graph_loader = GraphLoader(db)
    _, processor_map, _ = await graph_loader.load_graph(ai_instance_id=request.ai_instance_id, input_type="text")
    await db.rollback()

    # 2. EphemeralSession 생성/조회
    session = ephemeral_manager.get_or_create(session_id=request.session_id, owner_id=current_user.user_id)

    # 3. 사용자 메시지 저장
    await session._save_to_history(
        sender_id=current_user.user_id, content=request.message, attachments=[], metadata={"sender_type": "user"}
    )

    # 4. 실행 준비
    session_id_str = str(session.session_id)
    user_id_str = str(current_user.user_id)

    # 실행 로그 서비스 생성
    execution_log_factory = ExecutionLogFactory()
    execution_log_service = execution_log_factory.create_for_request(session_id_str, user_id_str)

    # 컨텍스트 빌더 및 프로세서 러너
    context_builder = require_context_builder_instance()
    from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

    unit_of_work = get_orchestration_dependencies().unit_of_work
    processor_runner = ProcessorRunnerService(None, current_user, execution_log_service, unit_of_work=unit_of_work)

    # 5. GraphExecutor 실행
    executor = GraphExecutor(None, unit_of_work=unit_of_work)
    final_output = ""
    error = None

    try:
        async for event in executor.execute_graph(
            pipeline_graph=pipeline,
            processor_map=processor_map,
            initial_input=request.message,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            session_id=session_id_str,
            ai_instance_id=request.ai_instance_id,
            input_type="text",
            attachments=None,
            run_cache={},
            world_session_id=None,
            user_id=user_id_str,
        ):
            # SSE 이벤트 파싱
            if isinstance(event, str):
                if event.startswith("data: "):
                    try:
                        data = json.loads(event[6:])
                        event_type = data.get("event", "unknown")

                        if event_type == "llm_token":
                            delta = data.get("data", {}).get("delta", {})
                            if delta.get("type") == "text":
                                final_output += delta.get("text", "")
                        elif event_type == "final_chunk":
                            content = data.get("data", {}).get("content", "")
                            if content:
                                final_output = content
                        elif event_type in ("pipeline_end", "pipeline_complete"):
                            final_response = data.get("data", {}).get("final_response", "")
                            if final_response:
                                final_output = final_response
                    except json.JSONDecodeError:
                        pass

        # AI 응답 저장
        await session._save_to_history(
            sender_id=request.ai_instance_id,
            content=final_output,
            attachments=[],
            metadata={"sender_type": "ai", "ai_instance_id": str(request.ai_instance_id)},
        )

    except Exception as e:
        logger.error(f"[Ephemeral] Run error: {e}", exc_info=True)
        error = str(e)

    processing_time_ms = (time.time() - start_time) * 1000

    return EphemeralRunResponse(
        session_id=session_id_str,
        success=error is None,
        output=final_output if error is None else None,
        error=error,
        processing_time_ms=processing_time_ms,
        history=await session.get_history(limit=10),
        stats=EphemeralSessionStats(**session.get_stats()),
    )


@router.post("/test-graph")
async def test_graph_ephemeral(
    request: EphemeralGraphTestRequest,
    db: AsyncSession = DB_DEPENDENCY,
    current_user: User = CURRENT_USER_DEPENDENCY,
):
    """
    그래프 직접 테스트 (DB 없이)

    kait_studio Run 버튼에서 사용.
    AI Instance 없이 그래프만으로 실행 가능.
    SSE 스트리밍 응답.
    """
    import json

    from kait_os_main.core.common.events import ExecutionEvent
    from kait_os_main.core.context.provider import require_context_builder_instance
    from kait_os_main.core.orchestration.graph.executor import GraphExecutor
    from kait_os_main.core.orchestration.graph.loader import GraphLoader
    from kait_os_main.services.execution_logs.request_scoped_service import ExecutionLogFactory
    from kait_os_main.services.processor_runner.main import ProcessorRunnerService
    from kait_os_main.utils.sse_helper import SSEHelper

    # 1. 그래프 검증
    pipeline = request.graph
    if not pipeline.get("nodes"):
        raise HTTPException(status_code=400, detail="Graph has no nodes")
    if not pipeline.get("entry_node_id"):
        raise HTTPException(status_code=400, detail="Graph has no entry_node_id")

    # 1.5. 그래프 노드에서 processor_id 추출하여 DB에서 로드
    graph_loader = GraphLoader(db)
    nodes = pipeline.get("nodes", {})
    processor_ids = [UUID(n.get("processor_id")) for n in nodes.values() if n.get("processor_id")]
    if processor_ids:
        logger.info(f"[test-graph] Loading {len(processor_ids)} processors from DB: {processor_ids}")
        processors_list = await graph_loader.load_processors(processor_ids)
        processor_map = {str(p.processor_id): p for p in processors_list}
        logger.info(f"[test-graph] Loaded {len(processors_list)} processors, map keys: {list(processor_map.keys())}")
        # 로드되지 않은 프로세서 경고
        loaded_ids = set(processor_map.keys())
        missing_ids = [str(pid) for pid in processor_ids if str(pid) not in loaded_ids]
        if missing_ids:
            logger.warning(f"[test-graph] Processors not found in DB: {missing_ids}")
    else:
        processor_map = {}
        logger.info("[test-graph] No processor_ids in graph nodes")
    # Standalone tests have no persisted AI. Freeze owner-scoped connector
    # defaults and Processor ownership through the canonical admission resolver.
    from kait_os_main.core.connector_profiles.runtime_contract import CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY
    from kait_os_main.services.connector_profiles.resolver import build_execution_snapshot
    from kait_os_main.services.connector_profiles.service import ConnectorProfileServiceError

    ai_instance_id = uuid4()  # ephemeral execution identity, never a persisted AI
    try:
        connector_snapshot = await build_execution_snapshot(
            db, user_id=current_user.user_id, ai_instance_id=ai_instance_id,
            pipeline_graph=pipeline, standalone=True,
        )
    except ConnectorProfileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    # Rollback expires ORM attributes, including the authenticated user's ID.
    # Reuse the graph runtime's detached identity boundary before ending DB reads.
    current_user = GraphExecutor._detach_execution_user(current_user)
    for loaded_processor in processor_map.values():
        db.expunge(loaded_processor)
    await db.rollback()

    # 2. EphemeralSession 생성
    session = ephemeral_manager.get_or_create(session_id=request.session_id, owner_id=current_user.user_id)

    # Explicit JSON state is passed unchanged; existing text callers keep their input.
    user_input = request.user_input or request.input_data.get("message", "")
    graph_input = request.input_data.get("state", user_input)

    # 4. 사용자 입력 저장
    if user_input:
        await session._save_to_history(
            sender_id=current_user.user_id, content=user_input, attachments=[], metadata={"sender_type": "user"}
        )

    # 5. 실행 준비
    session_id_str = str(session.session_id)
    user_id_str = str(current_user.user_id)

    # 실행 로그 서비스 생성
    execution_log_factory = ExecutionLogFactory()
    execution_log_service = execution_log_factory.create_for_request(session_id_str, user_id_str)

    # 컨텍스트 빌더 및 프로세서 러너
    context_builder = require_context_builder_instance()
    from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

    unit_of_work = get_orchestration_dependencies().unit_of_work
    processor_runner = ProcessorRunnerService(None, current_user, execution_log_service, unit_of_work=unit_of_work)

    # Admission snapshot is server-produced, never copied from request input.
    run_cache = {CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY: connector_snapshot}
    if request.llm_config_override:
        run_cache["_llm_config_override"] = request.llm_config_override

    # 6. GraphExecutor 실행
    executor = GraphExecutor(None, unit_of_work=unit_of_work)

    def extract_content(event_type: str, event_data: dict) -> tuple[Any, bool]:
        """Terminal graph output may be JSON, not just streamed text."""
        if event_type in ("pipeline_end", "pipeline_complete") and "final_response" in event_data:
            return event_data["final_response"], True
        if event_type in ("llm_token", "content", "content_chunk"):
            delta = event_data.get("delta", {})
            if delta.get("type") == "text":
                return delta.get("text", ""), False
            elif delta.get("text"):
                return delta.get("text", ""), False
            elif event_data.get("content"):
                return event_data.get("content", ""), False
        elif event_type == "final_chunk":
            delta = event_data.get("delta", {})
            if delta.get("type") == "text":
                return delta.get("text", ""), True
            elif event_data.get("content"):
                return event_data.get("content", ""), True
        return "", False

    async def event_generator():
        start_time = time.time()
        final_output = ""

        try:
            async for event in executor.execute_graph(
                pipeline_graph=pipeline,
                processor_map=processor_map,
                initial_input=graph_input,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                session_id=session_id_str,
                ai_instance_id=ai_instance_id,
                input_type="text",
                attachments=None,
                run_cache=run_cache,
                world_session_id=None,
                user_id=user_id_str,
            ):
                if isinstance(event, ExecutionEvent):
                    payload = event.to_dict()
                elif isinstance(event, str):
                    raw = event.strip()
                    if raw.startswith("data:"):
                        raw = raw[5:].strip()
                    payload = json.loads(raw)
                elif isinstance(event, dict):
                    payload = event
                else:
                    continue
                event_type = payload.get("event", payload.get("type", "unknown"))
                event_data = extract_event_payload(payload)
                content, is_final = extract_content(event_type, event_data if isinstance(event_data, dict) else {})
                if is_final:
                    final_output = content
                elif isinstance(content, str) and isinstance(final_output, str):
                    final_output += content
                yield SSEHelper.create_event(event_type, event_data)
                if event_type in {"error", "processor_error", "pipeline_error", "pipeline_interrupted", "node_error"}:
                    return

            # 결과 저장
            if final_output:
                await session._save_to_history(
                    sender_id=ai_instance_id, content=final_output, attachments=[], metadata={"sender_type": "ai"}
                )

            yield SSEHelper.create_event(
                "graph_test_complete",
                {
                    "session_id": session_id_str,
                    "output": final_output,
                    "processing_time_ms": (time.time() - start_time) * 1000,
                },
            )

        except Exception as e:
            logger.error(f"[Ephemeral] Graph test error: {e}", exc_info=True)
            yield SSEHelper.create_event("error", {"error": str(e), "type": type(e).__name__})

    return EventSourceResponse(
        event_generator(),
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Ephemeral-Session-Id": session_id_str,
        },
    )


@router.post("/test-processor")
async def test_processor_ephemeral(
    request: EphemeralProcessorTestRequest,
    current_user: User = CURRENT_USER_DEPENDENCY,
):
    """
    프로세서 단독 테스트

    ProcessorUnit 없이 config만으로 프로세서 실행.
    SSE 스트리밍 응답.
    """
    import json

    from kait_os_main.core.execution import ProcessorRouter

    # 1. EphemeralSession 생성
    session = ephemeral_manager.get_or_create(session_id=request.session_id, owner_id=current_user.user_id)

    # System One consumes typed state rather than a chat-message string.
    user_input = request.user_input or request.input_data.get("message", "")
    evaluation_input = (
        request.input_data.get("state", user_input)
        if request.processor_type == "system_one" else user_input
    )

    if user_input:
        await session._save_to_history(
            sender_id=current_user.user_id, content=user_input, attachments=[], metadata={"sender_type": "user"}
        )

    # 3. TempProcessor 생성
    class TempProcessor:
        def __init__(self, processor_type: str, config: dict, allowed_tools: list):
            self.processor_id = uuid4()
            self.processor_type = processor_type
            self.config = config
            self.allowed_tools = allowed_tools
            self.perception_pipeline = []
            self.name = f"Temp_{processor_type}"

    temp_processor = TempProcessor(
        processor_type=request.processor_type, config=request.config, allowed_tools=request.allowed_tools or []
    )

    # 4. 실행
    async def event_generator():
        start_time = time.time()
        final_output = ""

        try:
            from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

            unit_of_work = get_orchestration_dependencies().unit_of_work
            router = ProcessorRouter(
                db=None,
                user=current_user,
                session_id=str(session.session_id),
            )
            execution_logs: list[dict[str, Any]] = []

            def extract_content(event_type: str, event_data: Any) -> tuple[Any, bool]:
                if not isinstance(event_data, dict):
                    return "", False
                if event_type == "llm_token":
                    delta = event_data.get("delta", {})
                    if isinstance(delta, dict):
                        text = delta.get("text", "")
                        return (text or ""), False
                if event_type in {"content", "content_chunk"}:
                    text = event_data.get("content", "")
                    return (text or ""), False
                if event_type in {"result", InternalEventType.RESULT.value}:
                    output = event_data.get("output")
                    if isinstance(output, (str, dict, list, int, float, bool)) or output is None:
                        return output, True
                return "", False

            # ProcessorRouter로 실행
            async for event in router.stream_with_context(
                processor=temp_processor,
                input_text=evaluation_input,
                context="",
                execution_logs=execution_logs,
                unit_of_work=unit_of_work,
            ):
                if isinstance(event, str):
                    try:
                        payload = json.loads(event)
                    except json.JSONDecodeError:
                        continue
                    event_type = payload.get("event", "unknown")
                    event_data = extract_event_payload(payload)
                elif isinstance(event, dict):
                    event_type = event.get("event") or event.get("type") or "unknown"
                    event_data = extract_event_payload(event)
                else:
                    continue

                content, is_final = extract_content(event_type, event_data)
                if is_final:
                    final_output = content
                elif isinstance(content, str) and content and isinstance(final_output, str):
                    final_output += content

                if event_type in {"error", "processor_error"}:
                    yield {"event": event_type, "data": json.dumps(event_data, ensure_ascii=False)}
                    return
                yield {"event": event_type, "data": json.dumps(event_data, ensure_ascii=False)}

            # 결과 저장
            if final_output:
                await session._save_to_history(
                    sender_id=uuid4(),
                    content=final_output,
                    attachments=[],
                    metadata={"sender_type": "ai", "processor_type": request.processor_type},
                )

            yield {
                "event": "processor_test_complete",
                "data": json.dumps({
                    "session_id": str(session.session_id),
                    "output": final_output,
                    "processing_time_ms": (time.time() - start_time) * 1000,
                }, ensure_ascii=False),
            }

        except Exception as e:
            logger.error(f"[Ephemeral] Processor test error: {e}", exc_info=True)
            yield {"event": "error", "data": json.dumps({"error": str(e), "type": type(e).__name__}, ensure_ascii=False)}

    return EventSourceResponse(
        event_generator(), headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    )


# =============================================================================
# 매니저 관리 엔드포인트
# =============================================================================


@router.get("/stats", response_model=EphemeralManagerStats)
async def get_ephemeral_stats(current_user: User = CURRENT_USER_DEPENDENCY):
    """임시 세션 매니저 통계"""
    return EphemeralManagerStats(**ephemeral_manager.get_stats())


@router.post("/cleanup")
async def cleanup_ephemeral_sessions(current_user: User = CURRENT_USER_DEPENDENCY):
    """만료된 세션 수동 정리"""
    cleaned = ephemeral_manager._cleanup_expired()
    return {"cleaned": cleaned, "message": f"Cleaned up {cleaned} expired sessions"}


@router.delete("/all")
async def delete_all_ephemeral_sessions(current_user: User = CURRENT_USER_DEPENDENCY):
    """모든 임시 세션 삭제 (테스트용, 주의!)"""
    # 자신의 세션만 삭제
    sessions = ephemeral_manager.list_sessions(owner_id=current_user.user_id)
    deleted_count = 0
    for session_stats in sessions:
        if ephemeral_manager.delete(UUID(session_stats["session_id"])):
            deleted_count += 1

    return {"deleted": deleted_count, "message": f"Deleted {deleted_count} sessions"}
