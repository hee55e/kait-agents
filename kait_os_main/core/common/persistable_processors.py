"""
Persistable processor payload helpers.

내부 표준 키는 `persistable_processors`이며,
`terminal_processors`는 외부 하위호환 alias로 유지한다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def resolve_persistable_processors(
    payload: Mapping[str, Any] | None,
    *,
    dict_only: bool = False,
) -> list[Any]:
    """Payload에서 persistable processor 목록을 정규화해 반환한다."""
    if not isinstance(payload, Mapping):
        return []

    processors = payload.get("persistable_processors")
    if not isinstance(processors, list):
        processors = payload.get("terminal_processors", [])
    if not isinstance(processors, list):
        return []
    if dict_only:
        return [proc for proc in processors if isinstance(proc, dict)]
    return list(processors)


def set_persistable_processors(payload: dict[str, Any], processors: list[Any] | None) -> None:
    """
    payload에 canonical + deprecated alias 키를 동시에 기록한다.

    외부 계약 유지 목적이며, 내부 참조는 canonical 키를 우선한다.
    """
    normalized = list(processors) if isinstance(processors, list) else []
    payload["persistable_processors"] = normalized
    payload["terminal_processors"] = normalized
