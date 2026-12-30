"""Template rendering helpers shared by protocol handlers."""

from __future__ import annotations

import re
from typing import Any

_INPUT_PATTERN = re.compile(r"\$\{inputs\.([^}]+)\}")


def render_text_template(template: str, args: dict[str, Any]) -> str:
    result = _INPUT_PATTERN.sub(lambda m: str(args.get(m.group(1), m.group(0))), template)
    try:
        result = result.format(**args)
    except (KeyError, ValueError):
        pass
    return result


def render_payload_template(payload_template: Any, args: dict[str, Any]) -> Any:
    def render_value(value: Any) -> Any:
        if isinstance(value, str):
            return render_text_template(value, args)
        if isinstance(value, dict):
            return {k: render_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [render_value(item) for item in value]
        return value

    return render_value(payload_template)
