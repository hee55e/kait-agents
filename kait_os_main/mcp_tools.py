# 파일명: mcp_tools.py
# KAIT AI OS MCP 도구 정의

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fastmcp import Context, FastMCP
from fastmcp import __version__ as fastmcp_version

from kait_os_main.core.exceptions import AuthenticationError, NotFoundError, OrchestrationError, ValidationError
from kait_os_main.core.mcp.constants import MCP_PROTOCOL_VERSION
from kait_os_main.core.sessions.personal.session_binding import (
    PersonalSessionBindingError,
    require_personal_session_binding,
)
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.utils.logger import get_logger

logger = get_logger("mcp_tools")

# MCP 서버 인스턴스 생성. Runtime dependencies are owned by the pinned
# application environment; FastMCP 3.x no longer accepts a dependencies kwarg.
mcp = FastMCP("KAIT AI Operating System")


@dataclass(frozen=True, slots=True)
class MCPExecutionPrincipal:
    """Immutable configured principal passed through the local MCP execution boundary."""

    user_id: UUID


def _public_mcp_error_message(exc: Exception, *, fallback: str) -> str:
    """Return only errors that are safe and actionable across the MCP boundary."""
    if isinstance(exc, (AuthenticationError, NotFoundError, ValidationError)):
        return str(exc)
    return fallback


def resolve_mcp_user_id(raw_user_id: str | UUID | None = None) -> UUID:
    """Resolve the explicit KAIT user principal used by this local MCP server."""
    if raw_user_id is None:
        try:
            from kait_os_main.core.config import config

            raw_user_id = config.MCP_USER_ID
        except (ImportError, AttributeError):
            raw_user_id = os.getenv("MCP_USER_ID", "")

    if isinstance(raw_user_id, UUID):
        return raw_user_id

    normalized_user_id = str(raw_user_id or "").strip()
    if not normalized_user_id:
        logger.error("MCP configured principal admission failed: MCP_USER_ID is missing")
        raise AuthenticationError(
            "MCP_USER_ID must be configured with the KAIT user UUID whose resources this server may access"
        )

    try:
        return UUID(normalized_user_id)
    except (AttributeError, TypeError, ValueError) as exc:
        logger.error("MCP configured principal admission failed: MCP_USER_ID is malformed")
        raise AuthenticationError("MCP_USER_ID must be a valid UUID") from exc


async def get_mcp_user() -> MCPExecutionPrincipal:
    """Return the configured local execution principal; this is not client authentication."""
    return MCPExecutionPrincipal(user_id=resolve_mcp_user_id())


@mcp.tool
async def execute_cognitive_pipeline(ai_instance_id: str, session_id: str, user_message: str, ctx: Context) -> str:
    """
    지정된 AI의 인지 파이프라인 전체를 실행하고, 최종 응답을 반환하는
    KAIT AI OS의 메인 게이트웨이입니다.

    이 마스터 도구는 우리 OS의 모든 인지 능력을 단일 인터페이스로 제공하여,
    어떤 MCP 클라이언트도 표준화된 호출로 AI의 완전한 사고 과정을 실행할 수 있습니다.

    Args:
        ai_instance_id: AI 인스턴스의 UUID 문자열
        session_id: 대화 세션의 UUID 문자열 (새 대화 시 새로 생성)
        user_message: 사용자 입력 메시지

    Returns:
        AI의 최종 응답 문자열
    """
    start_time = datetime.now()
    ai_instance_uuid: UUID | None = None
    session_uuid: UUID | None = None

    try:
        # 상태 관리로 실행 컨텍스트 저장
        await ctx.set_state("pipeline_start_time", str(start_time))
        await ctx.set_state("ai_instance_id", ai_instance_id)
        await ctx.set_state("session_id", session_id)

        # UUID 변환 및 검증
        try:
            ai_instance_uuid = UUID(ai_instance_id)
            session_uuid = UUID(session_id)
        except ValueError as e:
            raise ValidationError(
                f"Invalid UUID format: {str(e)}",
                context={"field": "uuid"},
            ) from e

        # 진행률 보고 시작
        await ctx.report_progress(progress=0, total=100, message="Initializing...")
        await ctx.info(f"Cognitive pipeline started - AI Instance: {ai_instance_id}")

        log_context = {
            "ai_instance_id": str(ai_instance_uuid),
            "session_id": str(session_uuid),
        }
        logger.info("MCP cognitive pipeline started", extra=log_context)

        await ctx.report_progress(progress=10, total=100, message="Runtime initialized")

        # 현재 사용자 정보 (MCP용)
        current_user = await get_mcp_user()
        await ctx.debug(f"MCP configured principal resolved: {current_user.user_id}")

        # The MCP server currently has a configured local principal rather than
        # per-client authentication. Prove ownership in a short-lived session
        # before constructing an orchestrator; never retain this session across
        # the one-shot execution boundary.
        async with AsyncSessionLocal() as db:
            from kait_os_main.crud.ai import crud_cognitive_architecture

            owned_instance = await crud_cognitive_architecture.get_ai_instance(
                db,
                ai_instance_uuid,
                user_id=current_user.user_id,
            )
            if not owned_instance:
                logger.warning(
                    "MCP AI ownership admission denied",
                    extra={
                        "ai_instance_id": str(ai_instance_uuid),
                        "user_id": str(current_user.user_id),
                    },
                )
                raise NotFoundError(
                    f"AI instance not found: {ai_instance_id}",
                    detail=f"resource_type: ai_instance, resource_id: {ai_instance_id}",
                )
            try:
                await require_personal_session_binding(
                    db,
                    session_id=session_uuid,
                    user_id=current_user.user_id,
                    ai_instance_id=ai_instance_uuid,
                    allow_create=True,
                )
            except PersonalSessionBindingError as exc:
                logger.warning(
                    "MCP session ownership admission denied: reason=%s",
                    exc.reason,
                    extra={
                        "ai_instance_id": str(ai_instance_uuid),
                        "session_id": str(session_uuid),
                        "user_id": str(current_user.user_id),
                    },
                )
                raise NotFoundError(
                    "Session not found",
                    detail="resource_type: session",
                ) from exc

        # AI 인스턴스별 오케스트레이터 가져오기 (싱글톤)
        orchestrator = await OrchestratorManager.get_orchestrator(
            ai_instance_id=ai_instance_uuid, user=current_user
        )
        await ctx.report_progress(progress=25, total=100, message="Cognitive orchestrator initialized")

        # 인지 파이프라인 실행
        await ctx.info("Executing cognitive pipeline...")
        await ctx.report_progress(progress=50, total=100, message="AI thinking process in progress...")

        from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

        final_response = await orchestrator.process_one_shot(
            db=None,
            unit_of_work=get_orchestration_dependencies().unit_of_work,
            ai_instance_id=ai_instance_uuid,
            prompt=user_message,
            session_id=session_uuid,
        )

        await ctx.report_progress(progress=90, total=100, message="Response generation completed")

        # 실행 결과 상태 저장
        end_time = datetime.now()
        duration_ms = int((end_time - start_time).total_seconds() * 1000)

        await ctx.set_state("pipeline_end_time", str(end_time))
        await ctx.set_state("response_length", len(final_response))
        await ctx.set_state("duration_ms", duration_ms)

        await ctx.report_progress(progress=100, total=100, message="Completed")
        await ctx.info("Cognitive pipeline execution completed successfully")

        logger.info(
            "MCP cognitive pipeline completed: duration_ms=%d",
            duration_ms,
            extra=log_context,
        )

        return final_response

    except Exception as e:
        end_time = datetime.now()
        duration_ms = int((end_time - start_time).total_seconds() * 1000)

        # 커스텀 예외 처리
        error_msg = _public_mcp_error_message(e, fallback="Cognitive pipeline execution failed")
        error_code = getattr(e, "error_code", type(e).__name__)

        await ctx.error(error_msg)
        logger.error(
            "MCP cognitive pipeline failed: error_type=%s duration_ms=%d",
            type(e).__name__,
            duration_ms,
            exc_info=not isinstance(e, (AuthenticationError, OrchestrationError, NotFoundError, ValidationError)),
            extra={
                "ai_instance_id": str(ai_instance_uuid or ai_instance_id),
                "session_id": str(session_uuid or session_id),
            },
        )

        # 오류 상태 저장
        await ctx.set_state("error_occurred", True)
        await ctx.set_state("error_message", error_msg)
        await ctx.set_state("error_code", error_code)
        await ctx.set_state("duration_ms", duration_ms)

        return f"Error: {error_msg}"


@mcp.tool
async def get_os_version(ctx: Context) -> dict[str, Any]:
    """
    KAIT AI OS의 상세 버전 정보를 반환합니다.

    빌드 정보, 기능 수준, 호환성 정보를 포함합니다.
    """
    await ctx.debug("OS version information requested")

    return {
        "version": "1.0.0",
        "codename": "Master Key",
        "build": "MCP Master Pipeline",
        "release_date": "2025-01-19",
        "compatibility": {
            "mcp_protocol": MCP_PROTOCOL_VERSION,
            "fastmcp": fastmcp_version,
            "python": "3.11+",
        },
        "features": [
            "Master cognitive pipeline",
            "Real-time progress reporting",
            "State management and tracking",
            "Multi-LLM support",
            "Context-aware memory",
        ],
    }


@mcp.tool
async def get_system_status(ctx: Context) -> dict[str, Any]:
    """
    현재 MCP 프로세스의 liveness 정보를 반환합니다.

    외부 컴포넌트나 시스템 리소스는 이 도구에서 probe하지 않으므로
    해당 필드는 명시적으로 not_checked/not_measured로 반환합니다.
    """
    await ctx.info("Checking system status...")

    try:
        # 시스템 상태 수집
        status = {
            "status": "running",
            "version": "1.0.0",
            "timestamp": get_utc_now().isoformat(),
            "status_scope": "mcp_process_liveness",
            "uptime": "not_measured",
            "mcp_enabled": True,
            "master_pipeline_registered": True,
            "master_pipeline_available": "not_checked",
            "components": {
                "processors": "not_checked",
                "instances": "not_checked",
                "conversations": "not_checked",
                "corpus": "not_checked",
                "tools": "not_checked",
                "filters": "not_checked",
                "workspace": "not_checked",
            },
            "performance": {
                "database_connections": "not_measured",
                "memory_usage": "not_measured",
                "cpu_usage": "not_measured",
            },
        }

        await ctx.info("System status check completed")
        return status

    except Exception as e:
        error_msg = _public_mcp_error_message(e, fallback="System status check failed")
        await ctx.error(error_msg)
        logger.error("MCP system status failed: error_type=%s", type(e).__name__, exc_info=True)
        return {"status": "error", "error": error_msg, "timestamp": get_utc_now().isoformat()}


@mcp.tool
async def list_ai_instances(ctx: Context) -> dict[str, Any]:
    """
    사용 가능한 AI 인스턴스 목록을 반환합니다.
    """
    await ctx.info("Retrieving AI instances...")

    try:
        current_user = await get_mcp_user()
        async with AsyncSessionLocal() as db:
            from kait_os_main.crud.ai import crud_cognitive_architecture

            instances = await crud_cognitive_architecture.list_ai_instances(
                db,
                user_id=current_user.user_id,
            )

            instance_list = []
            for instance in instances:
                instance_list.append(
                    {
                        "ai_instance_id": str(instance.ai_instance_id),
                        "name": instance.name,
                        "description": instance.description,
                        "user_id": str(instance.user_id),
                    }
                )

            await ctx.info(f"Found {len(instance_list)} AI instances")
            return {"instances": instance_list, "count": len(instance_list), "timestamp": get_utc_now().isoformat()}

    except Exception as e:
        error_msg = _public_mcp_error_message(e, fallback="Failed to retrieve AI instances")
        await ctx.error(error_msg)
        if isinstance(e, AuthenticationError):
            logger.warning("MCP AI instance list admission failed: error_type=%s", type(e).__name__)
        else:
            logger.error("MCP AI instance list failed: error_type=%s", type(e).__name__, exc_info=True)
        return {"error": error_msg, "instances": [], "count": 0, "timestamp": get_utc_now().isoformat()}


@mcp.tool
async def get_ai_instance_details(ai_instance_id: str, ctx: Context) -> dict[str, Any]:
    """
    특정 AI 인스턴스의 상세 정보를 반환합니다.
    """
    await ctx.info(f"Retrieving details for AI instance: {ai_instance_id}")

    try:
        # UUID 검증
        try:
            ai_instance_uuid = UUID(ai_instance_id)
        except ValueError as e:
            raise ValidationError(
                f"Invalid AI instance ID format: {str(e)}",
                context={"field": "ai_instance_id"},
            ) from e

        current_user = await get_mcp_user()
        async with AsyncSessionLocal() as db:
            from kait_os_main.crud.ai import crud_cognitive_architecture

            instance = await crud_cognitive_architecture.get_ai_instance(
                db,
                ai_instance_uuid,
                user_id=current_user.user_id,
            )

            if not instance:
                logger.warning(
                    "MCP AI detail ownership admission denied",
                    extra={
                        "ai_instance_id": str(ai_instance_uuid),
                        "user_id": str(current_user.user_id),
                    },
                )
                raise NotFoundError(
                    f"AI instance not found: {ai_instance_id}",
                    detail=f"resource_type: ai_instance, resource_id: {ai_instance_id}",
                )

            # 프로세서 정보도 함께 조회
            blueprint = await crud_cognitive_architecture.get_ai_instance_with_processors(
                db,
                ai_instance_uuid,
                user_id=current_user.user_id,
            )

            processors = []
            if blueprint and blueprint.get("processors"):
                for processor in blueprint["processors"]:
                    processors.append(
                        {
                            "processor_id": str(processor.processor_id),
                            "name": processor.name,
                            "description": processor.description,
                            "processor_type": processor.processor_type,
                        }
                    )

            await ctx.info("AI instance details retrieved successfully")
            return {
                "ai_instance_id": str(instance.ai_instance_id),
                "name": instance.name,
                "description": instance.description,
                "user_id": str(instance.user_id),
                "cognitive_pipeline": instance.cognitive_pipeline,
                "processors": processors,
                "processor_count": len(processors),
                "timestamp": get_utc_now().isoformat(),
            }

    except Exception as e:
        error_msg = _public_mcp_error_message(e, fallback="Failed to retrieve AI instance details")
        await ctx.error(error_msg)
        if not isinstance(e, (AuthenticationError, NotFoundError, ValidationError)):
            logger.error("MCP AI instance detail failed: error_type=%s", type(e).__name__, exc_info=True)
        return {"error": error_msg, "ai_instance_id": ai_instance_id, "timestamp": get_utc_now().isoformat()}


# Management operations (discover + call) are registered from their own module so
# this file keeps owning only the cognitive-pipeline gateway and AI read tools.
# Imported at the end: the registration module resolves this module's principal
# lazily, so a top-level import here would be circular.
from kait_os_main.mcp_management import register as _register_management_tools  # noqa: E402

_register_management_tools(mcp)

