# -*- coding: utf-8 -*-
"""계정 이메일 검증 — 로컬 설치(`client_local`)에서만 특수용도 도메인을 허용한다.

배경(외부 사용자 보고 2026-01-02): 로컬 설치에서 `munin@kait.local` 같은
로컬 계정 이메일이 가입 단계에서 거부되었다. 원인은 `UserBase.email: EmailStr`이
`email-validator`의 특수용도/예약 도메인 거부를 그대로 물려받은 것이다.

로컬 설치는 이메일을 발송하지도, 외부 신원을 검증하지도 않는다. 반면 공개
서비스(`server`, `cloud_strict`)에서는 이메일이 계정 식별자이자 복구 수단이므로
검증을 약화할 수 없다. 그래서 **활성 capability profile이 `client_local`일 때만**
RFC 6761/6762 특수용도 도메인(`.local`, `.localhost`, `.test`, `.invalid`)을
로컬 계정 식별자로 허용한다.

- 공개 프로필: 기존 `EmailStr`과 완전히 동일하게 동작한다(거부 메시지 포함).
- 로컬 프로필: 특수용도 도메인이면 소문자로 정규화해 통과시킨다.
  일반 도메인은 기존 검증을 그대로 거친다.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, WithJsonSchema
from pydantic.networks import validate_email as _pydantic_validate_email

from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    get_active_capability_profile,
)

# RFC 6761 / RFC 6762 특수용도 이름. 공개 인터넷에서 라우팅될 수 없으므로
# 로컬 계정 식별자로 쓰여도 외부 신원을 사칭할 수 없다.
LOCAL_ONLY_DOMAIN_SUFFIXES: tuple[str, ...] = (
    ".local",
    ".localhost",
    ".test",
    ".invalid",
)

# 점 없는 단일 레이블 "localhost"도 로컬 설비에서 흔히 쓰는 주소다.
LOCAL_ONLY_EXACT_DOMAINS: tuple[str, ...] = ("localhost",)

_LOCAL_PART_MAX = 64
_EMAIL_MAX = 254


def _is_client_local_profile() -> bool:
    """현재 활성 프로필이 로컬 설치인지."""
    try:
        return get_active_capability_profile().name == PROFILE_CLIENT_LOCAL
    except Exception:
        # 프로필을 판정할 수 없으면 엄격한 쪽(공개 정책)으로 떨어진다.
        return False


def _split_local_domain(email: str) -> tuple[str, str] | None:
    """특수용도 도메인이면 (local_part, domain)을, 아니면 None을 돌려준다."""
    if "@" not in email:
        return None
    local_part, domain = email.rsplit("@", 1)
    if not local_part or not domain:
        return None
    if not domain.endswith(LOCAL_ONLY_DOMAIN_SUFFIXES) and domain not in LOCAL_ONLY_EXACT_DOMAINS:
        return None
    return local_part, domain


def validate_account_email(value: Any) -> str:
    """계정 이메일을 검증·정규화한다.

    로컬 설치에서만 특수용도 도메인을 허용하고, 그 밖에는 pydantic의
    표준 이메일 검증(`EmailStr`과 동일)을 그대로 적용한다.
    """
    if not isinstance(value, str):
        # 타입 오류는 표준 검증기가 처리하게 넘긴다.
        return _pydantic_validate_email(value)[1]

    candidate = value.strip()

    if _split_local_domain(candidate) is not None and _is_client_local_profile():
        local_part, domain = _split_local_domain(candidate)  # type: ignore[misc]
        if (
            len(candidate) <= _EMAIL_MAX
            and len(local_part) <= _LOCAL_PART_MAX
            and not any(ch.isspace() for ch in candidate)
            and "@" not in local_part
        ):
            return f"{local_part}@{domain}".lower()

    # 공개 프로필이거나 일반 도메인이면 기존 엄격 검증 그대로.
    return _pydantic_validate_email(value)[1]


AccountEmail = Annotated[
    str,
    BeforeValidator(validate_account_email),
    WithJsonSchema({"type": "string", "format": "email"}),
]

__all__ = [
    "AccountEmail",
    "LOCAL_ONLY_DOMAIN_SUFFIXES",
    "LOCAL_ONLY_EXACT_DOMAINS",
    "validate_account_email",
]
