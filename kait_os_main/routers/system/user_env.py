"""
User Environment Variables Router
사용자 환경변수 관리 API

사용자별 전역 환경변수 (API 키, 설정 값) CRUD
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.system.user_env_service import get_user_env_service

logger = logging.getLogger(__name__)

router = APIRouter()


# ============================================================================
# Pydantic Schemas
# ============================================================================


class EnvVarCreate(BaseModel):
    """환경변수 생성 요청"""

    key: str = Field(..., min_length=1, max_length=100, description="환경변수 키 (예: GOOGLE_API_KEY)")
    value: str = Field(..., min_length=1, description="환경변수 값")
    category: str = Field("custom", description="카테고리 (llm_providers, tools, custom)")
    label: str | None = Field(None, description="UI 표시용 라벨")
    is_secret: bool | None = Field(None, description="Secret 여부 (None이면 자동 판단)")
    base_url: str | None = Field(None, description="이 환경변수/credential에 연결할 선택적 API Base URL")


class EnvVarUpdate(BaseModel):
    """환경변수 업데이트"""

    value: str | None = Field(None, min_length=1, description="새 값")
    label: str | None = Field(None, description="새 라벨")
    category: str | None = Field(None, description="카테고리")
    is_secret: bool | None = Field(None, description="Secret 여부")
    base_url: str | None = Field(None, description="선택적 API Base URL. 빈 문자열은 Base URL 제거")


class EnvVarResponse(BaseModel):
    """환경변수 응답 (값 마스킹)"""

    key: str
    value_masked: str
    category: str
    label: str | None
    is_secret: bool
    created_at: str | None
    updated_at: str | None
    base_url: str | None = None


class EnvVarListResponse(BaseModel):
    """환경변수 목록 응답"""

    variables: list[EnvVarResponse]
    categories: dict[str, int]  # {"llm_providers": 3, "tools": 2}


# ============================================================================
# Endpoints
# ============================================================================


@router.get("/users/me/env", response_model=EnvVarListResponse)
async def list_user_env(current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)):
    """
    현재 사용자의 환경변수 목록 조회

    **인증:** JWT 토큰 필요

    **반환:**
    - 모든 환경변수 목록 (Secret은 마스킹)
    - 카테고리별 집계

    **예시 응답:**
    ```json
    {
      "variables": [
        {
          "key": "GOOGLE_API_KEY",
          "value_masked": "AIza...xyz",
          "category": "llm_providers",
          "label": "Google Gemini API Key",
          "is_secret": true,
          "created_at": "2025-01-15T10:00:00Z",
          "updated_at": "2025-01-15T12:30:00Z"
        }
      ],
      "categories": {
        "llm_providers": 2,
        "tools": 1
      }
    }
    ```
    """
    env_service = get_user_env_service()

    result = await env_service.list_env(
        db=db,
        user_id=current_user.user_id,
        include_secrets=False,  # 마스킹된 값만 반환
    )

    variables = [
        EnvVarResponse(
            key=var["key"],
            value_masked=var["value"],
            category=var["category"],
            label=var.get("label"),
            is_secret=var["is_secret"],
            created_at=var.get("created_at"),
            updated_at=var.get("updated_at"),
            base_url=var.get("base_url"),
        )
        for var in result["variables"]
    ]

    return EnvVarListResponse(variables=variables, categories=result["categories"])


@router.post("/users/me/env", status_code=status.HTTP_201_CREATED)
async def create_user_env(
    request: EnvVarCreate, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    환경변수 추가

    **인증:** JWT 토큰 필요

    **요청 예시:**
    ```json
    {
      "key": "GOOGLE_API_KEY",
      "value": "AIzaSyAbc123...",
      "category": "llm_providers",
      "label": "Google Gemini API Key",
      "is_secret": true
    }
    ```

    **반환:**
    ```json
    {
      "message": "Environment variable 'GOOGLE_API_KEY' created successfully"
    }
    ```
    """
    # 키 형식 검증
    if not request.key.replace("_", "").isalnum():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Environment variable key must contain only alphanumeric characters and underscores",
        )

    # 중복 확인
    env_service = get_user_env_service()
    existing = await env_service.get_env(db, current_user.user_id, request.key)

    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Environment variable '{request.key}' already exists. Use PUT to update.",
        )

    # 생성
    success = await env_service.set_env(
        db=db,
        user_id=current_user.user_id,
        key=request.key,
        value=request.value,
        is_secret=request.is_secret,
        category=request.category,
        label=request.label,
        base_url=request.base_url,
    )

    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create environment variable"
        )

    return {"message": f"Environment variable '{request.key}' created successfully"}


@router.get("/users/me/env/{key}")
async def get_user_env(
    key: str, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    특정 환경변수 조회 (마스킹됨)

    **인증:** JWT 토큰 필요

    **반환:**
    ```json
    {
      "key": "GOOGLE_API_KEY",
      "value_masked": "AIza...xyz",
      "is_secret": true
    }
    ```
    """
    env_service = get_user_env_service()

    # 목록에서 찾기 (마스킹됨)
    result = await env_service.list_env(db, current_user.user_id, include_secrets=False)

    for var in result["variables"]:
        if var["key"] == key:
            return {
                "key": var["key"],
                "value": var["value"],  # Already masked by list_env
                "value_masked": var["value"],  # Alias for backwards compatibility
                "category": var["category"],
                "label": var.get("label"),
                "is_secret": var["is_secret"],
                "base_url": var.get("base_url"),
            }

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Environment variable '{key}' not found")


@router.put("/users/me/env/{key}")
async def update_user_env(
    key: str,
    request: EnvVarUpdate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    환경변수 업데이트

    **인증:** JWT 토큰 필요

    **요청 예시:**
    ```json
    {
      "value": "new_api_key_value",
      "label": "Updated Label"
    }
    ```
    """
    if request.value is None and request.label is None and request.category is None and request.is_secret is None and request.base_url is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field (value, label, category, is_secret, base_url) must be provided",
        )

    env_service = get_user_env_service()

    # UPSERT 방식: 값이 있으면 없을 때 자동 생성. base_url만 있으면 기존 env metadata만 수정.
    if request.value is not None:
        success = await env_service.set_env(
            db=db,
            user_id=current_user.user_id,
            key=key,
            value=request.value,
            is_secret=request.is_secret,
            category=request.category or "custom",
            label=request.label,
            base_url=request.base_url,
        )
    elif request.base_url is not None:
        success = await env_service.set_env_base_url(
            db=db,
            user_id=current_user.user_id,
            key=key,
            base_url=request.base_url,
        )
    else:
        success = True

    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update environment variable"
        )

    return {"message": f"Environment variable '{key}' updated successfully"}


@router.delete("/users/me/env/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_env(
    key: str, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    환경변수 삭제

    **인증:** JWT 토큰 필요

    **주의:** 삭제된 환경변수는 복구할 수 없습니다.
    """
    env_service = get_user_env_service()

    success = await env_service.delete_env(db=db, user_id=current_user.user_id, key=key)

    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Environment variable '{key}' not found")

    return None  # 204 No Content


@router.post("/users/me/env/batch")
async def batch_create_user_env(
    variables: list[EnvVarCreate],
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    환경변수 일괄 생성

    **인증:** JWT 토큰 필요

    **요청 예시:**
    ```json
    [
      {
        "key": "GOOGLE_API_KEY",
        "value": "AIza...",
        "category": "llm_providers",
        "is_secret": true
      },
      {
        "key": "OPENAI_API_KEY",
        "value": "sk-...",
        "category": "llm_providers",
        "is_secret": true
      }
    ]
    ```

    **반환:**
    ```json
    {
      "created": 2,
      "failed": 0,
      "errors": []
    }
    ```
    """
    env_service = get_user_env_service()

    created = 0
    failed = 0
    errors = []

    for var in variables:
        try:
            # 중복 확인
            existing = await env_service.get_env(db, current_user.user_id, var.key)
            if existing is not None:
                errors.append(f"{var.key}: already exists")
                failed += 1
                continue

            # 생성
            success = await env_service.set_env(
                db=db,
                user_id=current_user.user_id,
                key=var.key,
                value=var.value,
                is_secret=var.is_secret,
                category=var.category,
                label=var.label,
                base_url=var.base_url,
            )

            if success:
                created += 1
            else:
                failed += 1
                errors.append(f"{var.key}: failed to create")

        except Exception as e:
            failed += 1
            errors.append(f"{var.key}: {str(e)}")

    return {"created": created, "failed": failed, "errors": errors}
