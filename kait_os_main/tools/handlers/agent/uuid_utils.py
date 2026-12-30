from __future__ import annotations

from typing import Any
from uuid import UUID


def parse_uuid_optional(value: Any) -> UUID | None:
    """빈 값/무효 값은 None으로 처리하는 관대한 UUID 파서."""
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        return None

    stripped = value.strip()
    if not stripped:
        return None

    try:
        return UUID(stripped)
    except ValueError:
        return None


def parse_uuid_required(value: Any, field_name: str) -> UUID:
    """유효 UUID가 반드시 필요한 경우 사용."""
    parsed = parse_uuid_optional(value)
    if parsed is None:
        raise ValueError(f"{field_name}는 유효한 UUID여야 합니다.")
    return parsed
