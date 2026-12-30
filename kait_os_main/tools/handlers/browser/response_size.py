from __future__ import annotations

from typing import Any

from kait_os_main.utils.json_utils import safe_json_dumps


def json_payload_size_bytes(value: Any) -> int:
    serialized = safe_json_dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(serialized.encode("utf-8"))
