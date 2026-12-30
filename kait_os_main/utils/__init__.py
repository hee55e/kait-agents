"""Lightweight utility package facade."""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    # Logger
    "get_logger",
    "KAITLogger",
    "default_logger",
    # Datetime
    "get_utc_now",
    "format_utc_timestamp",
    "parse_utc_timestamp",
    # JSON
    "safe_json_dumps",
    "safe_json_loads",
    "ProtobufJSONEncoder",
    # Dict
    "deep_merge",
    # SSE Server
    "SSEHelper",
    "SSEEventType",
    "sse",
    # DB
    "with_db_session",
    "with_transaction",
    "DatabaseTransaction",
    # Token Encryption
    "TokenEncryption",
    "get_token_encryption",
]

_LAZY_EXPORT_MODULES = {
    "get_logger": ".logger",
    "KAITLogger": ".logger",
    "default_logger": ".logger",
    "get_utc_now": ".datetime_utils",
    "format_utc_timestamp": ".datetime_utils",
    "parse_utc_timestamp": ".datetime_utils",
    "safe_json_dumps": ".json_utils",
    "safe_json_loads": ".json_utils",
    "ProtobufJSONEncoder": ".json_utils",
    "deep_merge": ".dict_helpers",
    "SSEHelper": ".sse_helper",
    "SSEEventType": ".sse_event_types",
    "sse": ".sse_helper",
    "with_db_session": ".db_utils",
    "with_transaction": ".db_utils",
    "DatabaseTransaction": ".db_utils",
    "TokenEncryption": ".token_encryption",
    "get_token_encryption": ".token_encryption",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
