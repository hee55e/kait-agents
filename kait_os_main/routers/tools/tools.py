# 파일명: routers/tools.py

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_tools
from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.tool_apps import (
    ToolAppBridgeRequest,
    ToolAppBridgeResponse,
    ToolAppStateDeleteResponse,
    ToolAppStateRequest,
    ToolAppStateGetResponse,
    ToolAppStateSetRequest,
    ToolAppStateSetResponse,
)
from kait_os_main.schemas.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.tools.tool_registry import lazy_registry, utcp_manuals
from kait_os_main.tools.tool_visibility import is_public_tool_manual, is_public_tool_metadata
from kait_os_main.routers.tools.tool_app_endpoints import (
    execute_app_bridge,
    load_app_state,
    remove_app_state,
    save_app_state,
)

router = APIRouter(tags=["Tools"])
logger = logging.getLogger(__name__)


# ============ Magic Paste - Zero-Touch Tool Generation ============


class ToolGenerateRequest(BaseModel):
    """도구 자동 생성 요청 (Magic Paste)"""

    source: str = Field(..., description="cURL 명령, OpenAPI spec, 또는 자연어 설명")
    service_name: str | None = Field(None, description="서비스 이름 (자동 감지 가능)")
    use_llm: bool | None = Field(True, description="LLM 기반 변환 사용 여부")


class ToolGenerateResponse(BaseModel):
    """도구 자동 생성 응답"""

    success: bool
    source_type: str = Field(..., description="감지된 소스 타입: openapi, curl, natural_language")
    utcp_manual: dict[str, Any] | None = Field(None, description="생성된 UTCP 매뉴얼")
    detected_env_keys: list[str] = Field(default_factory=list, description="감지된 환경변수 키")
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@router.post("/generate", response_model=ToolGenerateResponse)
async def generate_tool_from_source(
    request: ToolGenerateRequest, current_user: User = Depends(get_current_active_user)
) -> ToolGenerateResponse:
    """
    Magic Paste: cURL, OpenAPI, 자연어에서 UTCP 도구 자동 생성

    Zero-Touch Tool Onboarding을 위한 엔드포인트입니다.
    사용자가 붙여넣은 텍스트를 분석하여 자동으로 UTCP 도구 정의를 생성합니다.

    지원 형식:
    - cURL 명령어 (curl -X POST https://api.example.com ...)
    - OpenAPI/Swagger JSON/YAML 스펙
    - 자연어 API 설명 (LLM 사용 시)

    Returns:
        생성된 UTCP 매뉴얼 및 메타데이터
    """
    try:
        from kait_os_main.tools.generators import OpenAPIConverter, UniversalConverter
        from kait_os_main.tools.generators.base import SourceType

        # 소스 타입 자동 감지
        converter = UniversalConverter() if request.use_llm else OpenAPIConverter()
        source_type = converter.detect_source_type(request.source)

        logger.info(f"[MagicPaste] Detected source type: {source_type.value} for user {current_user.user_id}")

        # OpenAPI 직접 변환 (LLM 불필요)
        if source_type in (SourceType.OPENAPI, SourceType.SWAGGER) and not request.use_llm:
            openapi_converter = OpenAPIConverter()
            result = await openapi_converter.convert(source=request.source, service_name=request.service_name)
        else:
            # Universal Converter (cURL, natural language, 또는 LLM 기반 OpenAPI)
            result = await converter.convert(source=request.source, service_name=request.service_name)

        if not result.success:
            logger.warning(f"[MagicPaste] Conversion failed: {result.errors}")
            return ToolGenerateResponse(
                success=False, source_type=result.source_type.value, errors=result.errors, warnings=result.warnings
            )

        # 성공 시 UTCP 매뉴얼 반환
        logger.info(f"[MagicPaste] Successfully generated tool: {result.utcp_manual.get('name', 'unknown')}")

        return ToolGenerateResponse(
            success=True,
            source_type=result.source_type.value,
            utcp_manual=result.utcp_manual,
            detected_env_keys=result.detected_env_keys,
            warnings=result.warnings,
        )

    except ImportError as e:
        logger.error(f"[MagicPaste] Generator module not available: {e}")
        raise HTTPException(status_code=501, detail="Tool generator module not available")
    except Exception as e:
        logger.exception(f"[MagicPaste] Unexpected error: {e}")
        raise HTTPException(status_code=500, detail=f"Tool generation failed: {str(e)}")


# ============ Client-Side Tool Execution ============


class ClientToolResultRequest(BaseModel):
    """클라이언트 도구 실행 결과 요청"""

    request_id: str
    result: Any | None = None
    error: str | None = None


class ClientToolResultResponse(BaseModel):
    """클라이언트 도구 실행 결과 응답"""

    success: bool
    message: str


@router.post("/client-result", response_model=ClientToolResultResponse)
async def submit_client_tool_result(
    request: ClientToolResultRequest, current_user: User = Depends(get_current_active_user)
) -> ClientToolResultResponse:
    """
    클라이언트 사이드 도구 실행 결과 제출

    클라이언트(브라우저/VSCode 익스텐션)가 로컬에서 도구를 실행한 후
    결과를 이 엔드포인트로 전송합니다.

    Args:
        request: 실행 결과 (request_id, result, error)

    Returns:
        성공 여부
    """
    from kait_os_main.core.execution.components.client_tool_manager import ClientToolExecutionManager

    logger.info(f"[ClientTool] Received result for request: {request.request_id}")

    # 대기 중인 실행 확인
    execution = await ClientToolExecutionManager.get_pending_execution(request.request_id)
    if not execution:
        raise HTTPException(status_code=404, detail=f"Execution request not found: {request.request_id}")

    # 결과 제출
    success = await ClientToolExecutionManager.complete_execution(
        request_id=request.request_id, result=request.result, error=request.error
    )

    if not success:
        raise HTTPException(status_code=400, detail="Failed to complete execution (already completed or expired)")

    return ClientToolResultResponse(success=True, message=f"Tool execution result received for {execution.tool_name}")


@router.post("/apps/bridge", response_model=ToolAppBridgeResponse)
async def bridge_tool_app_rpc(
    payload: ToolAppBridgeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> ToolAppBridgeResponse:
    """Unified tool_app iframe bridge (provider-agnostic)."""
    return await execute_app_bridge(payload=payload, current_user=current_user, db=db)


@router.post("/apps/state/get", response_model=ToolAppStateGetResponse)
async def get_tool_app_state(
    payload: ToolAppStateRequest,
    current_user: User = Depends(get_current_active_user),
) -> ToolAppStateGetResponse:
    result = await load_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        logger=logger,
        app_label="tool_app",
    )
    return ToolAppStateGetResponse(**result)


@router.post("/apps/state/set", response_model=ToolAppStateSetResponse)
async def set_tool_app_state(
    payload: ToolAppStateSetRequest,
    current_user: User = Depends(get_current_active_user),
) -> ToolAppStateSetResponse:
    result = await save_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        value=payload.value,
        logger=logger,
        app_label="tool_app",
    )
    return ToolAppStateSetResponse(**result)


@router.post("/apps/state/delete", response_model=ToolAppStateDeleteResponse)
async def delete_tool_app_state(
    payload: ToolAppStateRequest,
    current_user: User = Depends(get_current_active_user),
) -> ToolAppStateDeleteResponse:
    result = await remove_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        logger=logger,
        app_label="tool_app",
    )
    return ToolAppStateDeleteResponse(**result)


@router.get("/list")
async def list_available_tools(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
) -> list[dict[str, Any]]:
    """
    사용 가능한 모든 도구 목록을 반환합니다.
    Lazy metadata + UTCP manual snapshot을 단일 소스로 합쳐 반환합니다.
    """
    tools_info = []
    processed_names = set()

    if lazy_registry:
        for name, metadata in lazy_registry.metadata_registry.items():

            if not is_public_tool_metadata(metadata):
                continue
            if name not in processed_names:
                tools_info.append(
                    {
                        "name": name,
                        "description": metadata.description,
                        "args_schema": None,
                        "category": metadata.category,
                        "is_loaded": metadata.is_loaded,
                    }
                )
                processed_names.add(name)

    for name, manual in utcp_manuals.items():

        if not is_public_tool_manual(manual):
            continue
        if name not in processed_names:
            tools_info.append(
                {
                    "name": name,
                    "description": manual.get("description", "UTCP tool"),
                    "args_schema": manual.get("inputs"),
                    "category": manual.get("_category") or manual.get("category"),
                    "is_loaded": True,
                }
            )
            processed_names.add(name)

    # Add user tools to the list
    try:
        user_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)

        for tool in user_tools:
            tool_name = tool.name
            if tool_name not in processed_names:
                tools_info.append(
                    {
                        "name": tool_name,
                        "description": tool.description or tool.display_name or "User custom tool",
                        "args_schema": tool.definition.get("parameters") if tool.definition else None,
                        "category": tool.category or "custom",
                        "is_user_tool": True,
                        "display_name": tool.display_name,
                    }
                )
                processed_names.add(tool_name)
    except Exception as e:
        logging.error(f"Failed to load user tools: {e}", exc_info=True)

    return tools_info
