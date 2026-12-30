# 파일명: routers/user_tools.py
# 사용자 도구 관리 API 라우터

import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.tool_metadata import get_allowed_provider_types, get_tool_metadata
from kait_os_main.crud.user import crud_user_tools
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_tools import (
    UserTool,
    UserToolCreate,
    UserToolList,
    UserToolTest,
    UserToolTestResult,
    UserToolUpdate,
    UserToolValidation,
)
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.tools.tool_executor_service import ToolExecutorService
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.user_tools")

router = APIRouter(prefix="/user/tools", redirect_slashes=False)


@router.get("/metadata")
async def get_tool_creation_metadata():
    """
    도구 생성에 필요한 메타데이터 반환

    Provider 타입, 필드 스키마, 카테고리, Output 타입 등
    프론트엔드 ToolBuilder UI에서 동적으로 로드합니다.

    인증 불필요 - 메타데이터는 공개 정보입니다.
    """
    return get_tool_metadata()


@router.post("", response_model=UserTool)
@router.post("/", response_model=UserTool, include_in_schema=False)
async def create_user_tool(
    tool_data: UserToolCreate, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """
    사용자 도구 생성

    중요: API 키나 토큰은 저장되지 않습니다!
    - 변수 형태로만 저장 (예: ${API_KEY})
    - 실행시 client_secrets 또는 환경변수로 제공
    """
    try:
        tool = await crud_user_tools.create_user_tool(db=db, user_id=current_user.user_id, tool_data=tool_data)
        await db.commit()
        return tool
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to create tool: {e}")
        raise HTTPException(status_code=500, detail="Failed to create tool")


@router.get("", response_model=UserToolList)
@router.get("/", response_model=UserToolList, include_in_schema=False)
async def list_user_tools(
    category: str | None = None,
    is_active: bool = True,
    connector_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """사용자 도구 목록 조회"""
    try:
        tools = await crud_user_tools.get_user_tools(
            db=db,
            user_id=current_user.user_id,
            category=category,
            is_active=is_active,
            connector_id=connector_id,
        )

        # Convert ORM models to Pydantic schemas
        tool_schemas = []
        for tool in tools:
            tool_schemas.append(UserTool.model_validate(tool))

        return UserToolList(tools=tool_schemas, total=len(tool_schemas))
    except Exception as e:
        logger.error(f"Failed to list tools for user {current_user.user_id}: {e}")
        # Return empty list instead of 500 error
        return UserToolList(tools=[], total=0)


@router.get("/{tool_id}", response_model=UserTool)
async def get_user_tool(
    tool_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 도구 조회"""
    tool = await crud_user_tools.get_user_tool(db=db, user_id=current_user.user_id, tool_id=tool_id)

    if not tool:
        raise HTTPException(status_code=404, detail="Tool not found")

    return tool


@router.put("/{tool_id}", response_model=UserTool)
async def update_user_tool(
    tool_id: UUID,
    tool_update: UserToolUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """도구 수정"""
    try:
        tool = await crud_user_tools.update_user_tool(
            db=db, user_id=current_user.user_id, tool_id=tool_id, tool_update=tool_update
        )

        if not tool:
            raise HTTPException(status_code=404, detail="Tool not found")

        await db.commit()
        return tool

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to update tool: {e}")
        raise HTTPException(status_code=500, detail="Failed to update tool")


@router.delete("/{tool_id}")
async def delete_user_tool(
    tool_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """도구 삭제"""
    success = await crud_user_tools.delete_user_tool(db=db, user_id=current_user.user_id, tool_id=tool_id)

    if not success:
        raise HTTPException(status_code=404, detail="Tool not found")

    await db.commit()
    return {"message": "Tool deleted successfully"}


@router.post("/validate", response_model=UserToolValidation)
async def validate_tool_definition(
    validation_request: UserToolValidation, current_user: User = Depends(get_current_active_user)
):
    """
    도구 정의 검증 (저장하지 않음)

    UTCP 스키마와 문법을 검사합니다.
    """
    errors = []
    warnings = []

    definition = validation_request.definition

    # 필수 필드 검증
    if "name" not in definition:
        errors.append("Missing 'name' field")
    if "description" not in definition:
        errors.append("Missing 'description' field")
    if "tool_provider" not in definition:
        errors.append("Missing 'tool_provider' field")

    # tool_provider 검증
    if "tool_provider" in definition:
        provider = definition["tool_provider"]

        if "provider_type" not in provider:
            errors.append("Missing 'provider_type' in tool_provider")
        else:
            provider_type = provider["provider_type"]

            # config/tool_metadata.py에서 Single Source of Truth로 관리
            allowed_types = get_allowed_provider_types()

            if provider_type not in allowed_types:
                errors.append(f"Unknown provider_type: {provider_type}. Allowed: {', '.join(allowed_types)}")
            elif provider_type in ("http", "https"):
                if "url_template" not in provider:
                    errors.append("HTTP provider requires 'url_template'")
                if "http_method" not in provider:
                    warnings.append("'http_method' not specified, will default to POST")
            elif provider_type in ("websocket", "ws", "wss"):
                if "url" not in provider and "url_template" not in provider:
                    errors.append("WebSocket provider requires 'url' or 'url_template'")

    # API 키 하드코딩 경고
    if "tool_provider" in definition:
        provider = definition["tool_provider"]

        # headers 체크
        if "headers" in provider:
            for key, value in provider["headers"].items():
                if isinstance(value, str) and not value.startswith("${"):
                    if any(sensitive in key.lower() for sensitive in ["api", "key", "token", "secret"]):
                        warnings.append(
                            f"Header '{key}' appears to contain hardcoded credentials. Use variables like ${{{key.upper()}}}"
                        )

        # URL 체크
        if "url_template" in provider:
            url = provider["url_template"]
            if "api_key=" in url and "${" not in url:
                warnings.append("URL appears to contain hardcoded API key. Use variables like ${API_KEY}")

    return UserToolValidation(
        definition=definition,
        is_valid=len(errors) == 0,
        errors=errors if errors else None,
        warnings=warnings if warnings else None,
    )


@router.post("/test", response_model=UserToolTestResult)
async def test_user_tool(
    test_request: UserToolTest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    도구 테스트 실행

    저장된 도구 또는 임시 정의로 테스트 가능
    client_secrets로 API 키 제공 필요
    """

    # 도구 정의 가져오기
    if test_request.tool_id:
        tool = await crud_user_tools.get_user_tool(db=db, user_id=current_user.user_id, tool_id=test_request.tool_id)
        if not tool:
            raise HTTPException(status_code=404, detail="Tool not found")
        definition = tool.to_utcp_manual()
    elif test_request.definition:
        definition = test_request.definition
    else:
        raise HTTPException(status_code=400, detail="Either tool_id or definition required")

    # Tool Executor 생성
    executor = ToolExecutorService(db=db, user=current_user, session_id=None, ai_instance_id=None)

    # client_secrets 설정
    if test_request.client_secrets:
        from kait_os_main.services.tools.tool_executor_service import set_client_secrets

        set_client_secrets(test_request.client_secrets)

    # 테스트 실행
    start_time = time.time()
    try:
        result = await executor.execute(manual=definition, args=test_request.test_inputs)

        execution_time = (time.time() - start_time) * 1000
        inspection = executor.inspect_result_contract(result)
        if inspection.get("failed"):
            return UserToolTestResult(
                success=False,
                result=result,
                error=inspection.get("error_message"),
                execution_time_ms=execution_time,
            )

        return UserToolTestResult(success=True, result=result, execution_time_ms=execution_time)

    except Exception as e:
        execution_time = (time.time() - start_time) * 1000
        logger.error(f"Tool test failed: {e}")

        return UserToolTestResult(success=False, error=str(e), execution_time_ms=execution_time)
