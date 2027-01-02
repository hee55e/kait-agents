# 파일명: schemas/user.py

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from kait_os_main.schemas.account_email import AccountEmail
from kait_os_main.schemas.profile_image import (
    reconcile_profile_image_output,
    validate_profile_image_url_input,
    validate_profile_image_urls_input,
)


# --- User Schemas ---
class UserBase(BaseModel):
    # 로컬 설치(client_local)에서만 특수용도 도메인(.local 등)을 계정 식별자로 허용한다.
    # 공개 프로필에서는 기존 EmailStr과 동일하게 엄격 검증한다.
    email: AccountEmail
    full_name: str | None = None
    username: str | None = None
    description: str | None = None
    profile_image_url: str | None = None
    # ✅ DB server_default='{}' 와 일치 (None 대신 빈 딕셔너리를 기본값으로)
    profile_data: dict = {}


class UserCreate(UserBase):
    password: str

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)


class UserUpdate(BaseModel):
    full_name: str | None = None
    username: str | None = None
    description: str | None = None
    profile_image_url: str | None = None
    profile_image_urls: list[str] | None = None
    profile_data: dict | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)

    @field_validator("profile_image_urls")
    @classmethod
    def validate_profile_image_urls(cls, value: list[str] | None) -> list[str]:
        return validate_profile_image_urls_input(value)


class User(UserBase):
    user_id: UUID
    is_active: bool
    is_admin: bool
    created_at: datetime
    # ✅ profile_data는 UserBase에서 dict = {} 로 상속됨 (재정의 불필요)

    model_config = ConfigDict(from_attributes=True)

    profile_image_urls: list[str] = Field(default_factory=list)

    @field_validator("profile_image_urls", mode="before")
    @classmethod
    def default_profile_image_urls(cls, value: list[str] | None) -> list[str]:
        return [] if value is None else value

    @model_validator(mode="after")
    def project_profile_image_gallery(self) -> "User":
        self.profile_image_url, self.profile_image_urls = reconcile_profile_image_output(
            self.profile_image_url, self.profile_image_urls
        )
        return self


# --- Token Schemas ---
class Token(BaseModel):
    access_token: str
    token_type: str


class TokenData(BaseModel):
    email: str | None = None
