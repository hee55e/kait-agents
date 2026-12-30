"""JSON parsing helpers and user-friendly validation error formatters."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

logger = logging.getLogger(__name__)


def auto_parse_json(value: Any) -> Any:
    """문자열로 전달된 JSON을 자동으로 파싱합니다."""
    if isinstance(value, str):
        value = value.strip()
        if (value.startswith("{") and value.endswith("}")) or (value.startswith("[") and value.endswith("]")):
            try:
                return json.loads(value)
            except json.JSONDecodeError as exc:
                logger.warning("JSON 파싱 실패 (원본 문자열 반환): %s", exc)
                return value
    return value


def format_friendly_error(error: ValidationError, context: str = "") -> dict[str, Any]:
    """Pydantic ValidationError를 사용자 친화적인 형식으로 변환합니다."""
    friendly_errors = []

    for err in error.errors():
        loc = err.get("loc", ())
        field_path = " → ".join(str(item) for item in loc) if loc else "전체"
        msg = err.get("msg", "")
        err_type = err.get("type", "")
        input_value = err.get("input", None)

        friendly_msg = _get_friendly_message(err_type, msg, field_path, input_value)

        friendly_errors.append(
            {
                "field": field_path,
                "message": friendly_msg,
                "error_type": err_type,
                "input": _safe_repr(input_value),
            }
        )

    return {
        "success": False,
        "error_type": "validation_error",
        "context": context,
        "message": f"설정 검증 실패: {len(friendly_errors)}개의 문제가 발견되었습니다.",
        "details": friendly_errors,
    }


def _get_friendly_message(err_type: str, msg: str, field: str, value: Any) -> str:
    """에러 타입에 따른 친절한 메시지 반환"""

    type_messages = {
        "missing": f"'{field}' 필드가 필요합니다.",
        "string_type": f"'{field}'는 문자열이어야 합니다. (현재: {type(value).__name__})",
        "int_type": f"'{field}'는 정수여야 합니다. (현재: {type(value).__name__})",
        "float_type": f"'{field}'는 숫자여야 합니다. (현재: {type(value).__name__})",
        "bool_type": f"'{field}'는 true 또는 false여야 합니다.",
        "dict_type": f"'{field}'는 객체(object)여야 합니다.",
        "list_type": f"'{field}'는 배열(array)이어야 합니다.",
        "literal_error": f"'{field}'의 값이 허용된 범위에 없습니다.",
        "value_error": f"'{field}'의 값이 유효하지 않습니다: {msg}",
        "url_parsing": f"'{field}'는 유효한 URL이어야 합니다. (http:// 또는 https://로 시작)",
        "greater_than": f"'{field}'는 0보다 커야 합니다.",
        "less_than_equal": f"'{field}'의 값이 허용된 최대값을 초과했습니다.",
        "extra_forbidden": f"'{field}'는 허용되지 않는 필드입니다.",
        "json_invalid": f"'{field}'의 JSON 형식이 올바르지 않습니다.",
    }

    for key in type_messages:
        if key in err_type:
            return type_messages[key]

    return f"'{field}': {msg}"


def _safe_repr(value: Any, max_len: int = 100) -> str:
    """안전하게 값을 문자열로 표현 (민감 정보 마스킹)"""
    if value is None:
        return "null"

    if isinstance(value, str):
        value_lower = value.lower()
        if any(sensitive in value_lower for sensitive in ["key", "secret", "password", "token"]):
            return "***"

        if len(value) > max_len:
            return value[:max_len] + "..."
        return value

    try:
        text = str(value)
        if len(text) > max_len:
            return text[:max_len] + "..."
        return text
    except Exception:
        return f"<{type(value).__name__}>"


__all__ = ["auto_parse_json", "format_friendly_error", "_get_friendly_message", "_safe_repr"]
