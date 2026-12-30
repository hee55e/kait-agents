"""
KAIT SDK User Models - User, API Keys, Environment Variables, Authentication
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# ===== User Models =====


class UserCreate(BaseModel):
    """사용자 생성 요청"""

    email: str
    password: str
    full_name: str | None = None
    username: str | None = None
    description: str | None = None
    profile_image_url: str | None = None


class User(BaseModel):
    """사용자 정보"""

    user_id: UUID
    email: str
    full_name: str | None = None
    username: str | None = None
    description: str | None = None


# ===== API Key Models =====


class APIKeyCreate(BaseModel):
    """API 키 생성 요청"""

    name: str
    description: str | None = None
    scopes: list[str] | None = None


class APIKeyUpdate(BaseModel):
    """API 키 업데이트 요청"""

    name: str | None = None
    description: str | None = None
    scopes: list[str] | None = None
    is_active: bool | None = None


class APIKey(BaseModel):
    """API 키 정보 (without raw key)"""

    key_id: UUID
    name: str
    key_prefix: str
    description: str | None = None
    scopes: list[str] | None = None
    created_at: datetime
    last_used_at: datetime | None = None
    usage_count: int
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class APIKeyCreateResponse(APIKey):
    """API 키 생성 응답 (includes raw key - only shown once!)"""

    key: str


# ===== User Environment Variable Models =====


class EnvVarCreate(BaseModel):
    """환경변수 생성 요청"""

    key: str
    value: str
    is_secret: bool = False
    description: str | None = None


class EnvVarUpdate(BaseModel):
    """환경변수 업데이트 요청"""

    value: str | None = None
    is_secret: bool | None = None
    description: str | None = None


class EnvVar(BaseModel):
    """환경변수 (백엔드 응답 형식)"""

    key: str
    value: str
    is_secret: bool
    category: str | None = None
    label: str | None = None
    value_masked: str | None = None  # Alias for backwards compatibility


class Token(BaseModel):
    """JWT 토큰"""

    access_token: str
    token_type: str = "bearer"


# ===== Environment Variables Batch Models =====


class EnvVarBatchCreate(BaseModel):
    """환경변수 배치 생성 요청"""

    variables: list[EnvVarCreate] = Field(..., description="생성할 환경변수 목록")


class EnvVarBatchRequest(BaseModel):
    """환경변수 일괄 생성 요청 (deprecated, use EnvVarBatchCreate)"""

    variables: list[EnvVarCreate]


class EnvVarBatchResponse(BaseModel):
    """환경변수 일괄 생성 응답"""

    created: list[EnvVar]
    errors: list[dict] | None = None
