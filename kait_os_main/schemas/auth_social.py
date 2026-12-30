# 파일명: schemas/auth_social.py
"""선택형 소셜 인증 스키마."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SocialAuthProviderManifest(BaseModel):
    """provider manifest 내부 스키마."""

    provider: str
    display_name: str
    enabled: bool = True

    auth_url: str
    token_url: str
    user_info_url: str
    scopes: list[str] = Field(default_factory=list)

    client_id_env: str
    client_secret_env: str
    pkce: bool = True
    auth_params: dict[str, str] = Field(default_factory=dict)
    token_params: dict[str, str] = Field(default_factory=dict)
    github_emails_url: str | None = None

    model_config = ConfigDict(extra="forbid")


class SocialAuthProviderInfo(BaseModel):
    """프론트 노출용 provider 정보."""

    provider: str
    display_name: str


class SocialAuthProvidersResponse(BaseModel):
    """소셜 provider 목록 응답."""

    providers: list[SocialAuthProviderInfo]


class SocialAuthAccountStatus(BaseModel):
    """사용자 소셜 계정 연결 상태."""

    provider: str
    display_name: str
    linked: bool
    email: str | None = None
    email_verified: bool = False
    linked_at: int | None = None


class SocialAuthAccountsResponse(BaseModel):
    """현재 사용자 소셜 계정 상태 목록."""

    accounts: list[SocialAuthAccountStatus]


class SocialAuthUnlinkResponse(BaseModel):
    """소셜 계정 unlink 응답."""

    provider: str
    unlinked: bool
    message: str


SocialAuthAuditAction = Literal["link", "unlink"]
SocialAuthAuditStatus = Literal["success", "error"]


class SocialAuthAuditEvent(BaseModel):
    """소셜 링크 감사 이벤트."""

    event_id: UUID
    provider: str
    action: SocialAuthAuditAction
    status: SocialAuthAuditStatus
    email: str | None = None
    reason: str | None = None
    created_at: int


class SocialAuthAuditResponse(BaseModel):
    """소셜 링크 감사 이벤트 목록."""

    events: list[SocialAuthAuditEvent]


class SocialAuthStartRequest(BaseModel):
    """
    소셜 OAuth 시작 요청.

    local user에 소셜 계정을 링크하는 intent만 허용한다.
    """

    intent: str = "link"
    state_metadata: dict[str, str] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")


class SocialAuthLoginStartRequest(BaseModel):
    """
    소셜 OAuth 로그인 시작 요청.

    로그인 페이지에서 사용하는 비인증 시작 payload.
    """

    state_metadata: dict[str, str] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")


class SocialAuthStartResponse(BaseModel):
    """소셜 OAuth 시작 응답."""

    provider: str
    authorization_url: str
    state: str
    expires_at: int


class SocialAuthCallbackResult(BaseModel):
    """콜백 처리 결과."""

    provider: str
    status: str
    message: str
    linked: bool = False
    email: str | None = None
    access_token: str | None = None
    token_type: str | None = None


class SocialAuthCallbackWindowMessage(BaseModel):
    """popup -> opener postMessage payload."""

    type: str = "kait_social_auth_callback"
    provider: str
    status: str
    message: str
    linked: bool = False
    email: str | None = None
    access_token: str | None = None
    token_type: str | None = None
