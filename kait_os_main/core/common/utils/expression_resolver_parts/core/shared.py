from __future__ import annotations

import re
from typing import Any

EXPRESSION_PATTERN = re.compile(r"(?:\$\{([^}]+)\}|\{\{([^}]+)\}\})")
MULTIMODAL_MODIFIER = "multimodal"


def normalize_expression_path(expr: str) -> str:
    """Convert array access syntax [n] to dot notation .n."""
    return re.sub(r"\[(\d+)\]", r".\1", expr)


def try_parse_json(value: Any) -> Any:
    """JSON 문자열이면 파싱하고, 아니면 원본을 반환한다."""
    if not isinstance(value, str):
        return value

    stripped = value.strip()
    if stripped.startswith("```"):
        lines = stripped.split("\n")
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()

    if not ((stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]"))):
        return value

    try:
        import json

        return json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return value
