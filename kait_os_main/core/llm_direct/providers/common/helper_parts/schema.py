from __future__ import annotations

from typing import Any

_PROVIDER_UNSAFE_JSON_SCHEMA_KEYS = {
    "default",
    "deprecated",
}


def strip_json_schema_defaults(schema: Any) -> Any:
    """
    모델에 노출하는 JSON Schema에서 provider-unsafe annotation 키를 재귀적으로 제거한다.

    - default: LLM이 과도한 인자 채우기를 유도할 수 있음
    - deprecated: 일부 provider(Gemini function_declarations)에서 요청 자체를 거부함
    """
    if isinstance(schema, dict):
        cleaned: dict[str, Any] = {}
        for key, value in schema.items():
            if key in _PROVIDER_UNSAFE_JSON_SCHEMA_KEYS:
                continue
            cleaned[key] = strip_json_schema_defaults(value)
        return cleaned
    if isinstance(schema, list):
        return [strip_json_schema_defaults(item) for item in schema]
    return schema
