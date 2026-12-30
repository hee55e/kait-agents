"""딕셔너리 조작을 위한 헬퍼 유틸리티 함수들"""

import logging

logger = logging.getLogger(__name__)


def deep_merge(base: dict[str, object], update: dict[str, object], context: str | None = None) -> dict[str, object]:
    """
    두 딕셔너리를 깊게 병합합니다.

    중첩된 딕셔너리의 경우 재귀적으로 병합하며,
    update의 값이 base의 값을 덮어씁니다.

    Args:
        base: 기본 딕셔너리
        update: 업데이트할 내용이 담긴 딕셔너리
        context: 로깅용 컨텍스트 (어느 필드에서 호출되었는지)

    Returns:
        병합된 새 딕셔너리

    Example:
        >>> base = {"a": {"b": 1, "c": 2}}
        >>> update = {"a": {"c": 3, "d": 4}}
        >>> deep_merge(base, update)
        {"a": {"b": 1, "c": 3, "d": 4}}
    """
    result = base.copy() if base else {}

    for key, value in (update or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            # 둘 다 dict인 경우 재귀적으로 병합
            result[key] = deep_merge(result[key], value, context=f"{context}.{key}" if context else key)
        else:
            # 그 외의 경우 덮어쓰기
            result[key] = value

    return result


def safe_deep_merge(base: dict[str, object] | None, update: dict[str, object] | None, field_name: str = "config") -> dict[str, object]:
    """
    타입 안전한 deep_merge. 타입 불일치 시 로깅 후 update로 완전 교체.

    Args:
        base: 기존 값 (None이거나 dict가 아닐 수 있음)
        update: 새 값
        field_name: 로깅용 필드 이름

    Returns:
        병합된 딕셔너리 또는 update 값
    """
    # base와 update 모두 dict인 경우에만 병합
    if isinstance(base, dict) and isinstance(update, dict):
        return deep_merge(base, update, context=field_name)

    # 그 외의 경우 완전 교체 (로깅 포함)
    if base is not None:
        logger.info(
            f"[deep_merge] {field_name}: 타입 불일치로 완전 교체 "
            f"(기존: {type(base).__name__}, 새 값: {type(update).__name__})"
        )

    return update if isinstance(update, dict) else {}
