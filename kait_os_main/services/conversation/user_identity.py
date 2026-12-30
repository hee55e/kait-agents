from __future__ import annotations

from uuid import UUID

from kait_os_main.core.common.uuid_utils import resolve_user_uuid as _resolve_user_uuid_impl
from kait_os_main.db_models.user import User


def resolve_user_uuid(user: User | None) -> UUID | None:
    return _resolve_user_uuid_impl(user)
