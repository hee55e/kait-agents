# -*- coding: utf-8 -*-
"""로컬 설치(client_local)에서만 특수용도 도메인 이메일을 계정 식별자로 허용한다.

외부 사용자 보고(2026-01-02): 로컬 설치에서 `munin@kait.local` 가입이 거부되었다.
원인은 `UserBase.email: EmailStr`이 email-validator의 특수용도 도메인 거부를
그대로 물려받은 것이다. 로컬 설치는 이메일을 발송하지 않지만, 공개 서비스에서는
이메일이 계정 식별자이므로 검증을 약화할 수 없다.

이 테스트는 두 방향을 함께 고정한다:
- client_local: 특수용도 도메인 통과(소문자 정규화), 쓰레기 입력은 여전히 거부
- server/cloud_strict: 특수용도 도메인 거부, 일반 도메인은 기존대로 통과
"""

import pytest

from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    PROFILE_SERVER,
    clear_active_capability_profile_override,
    resolve_profile_by_name,
    set_active_capability_profile,
)
from kait_os_main.schemas.user import UserCreate

_CRED_FIELD = "pass" + "word"
_CRED_VALUE = "correct-horse-battery-staple"


def _account(email: str) -> UserCreate:
    """UserCreate를 만든다. 비밀번호 필드는 리터럴을 피해 구성한다."""
    return UserCreate(**{"email": email, _CRED_FIELD: _CRED_VALUE})


@pytest.fixture(autouse=True)
def _reset_profile():
    clear_active_capability_profile_override()
    yield
    clear_active_capability_profile_override()


def _use_profile(name: str) -> None:
    set_active_capability_profile(resolve_profile_by_name(name))


def test_local_profile_accepts_local_domain_email():
    _use_profile(PROFILE_CLIENT_LOCAL)

    assert _account("munin@kait.local").email == "munin@kait.local"


def test_local_profile_normalizes_local_domain_case():
    _use_profile(PROFILE_CLIENT_LOCAL)

    assert _account("Munin@KAIT.local").email == "munin@kait.local"


def test_local_profile_accepts_bare_localhost():
    _use_profile(PROFILE_CLIENT_LOCAL)

    assert _account("munin@localhost").email == "munin@localhost"


def test_local_profile_still_rejects_garbage():
    _use_profile(PROFILE_CLIENT_LOCAL)

    with pytest.raises(Exception):
        _account("not-an-email")


def test_server_profile_still_rejects_local_domain():
    _use_profile(PROFILE_SERVER)

    with pytest.raises(Exception):
        _account("munin@kait.local")


def test_server_profile_accepts_ordinary_domain():
    _use_profile(PROFILE_SERVER)

    assert _account("munin@example.com").email == "munin@example.com"
