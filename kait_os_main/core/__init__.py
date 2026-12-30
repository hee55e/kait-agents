"""Lightweight core package facade for domain packages."""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "OutputSegment",
    "SegmentType",
    "SegmentCreator",
    "create_segment",
    "ensure_ucf",
    "extract_text",
    "is_multimodal",
]

_LAZY_EXPORT_MODULES = {
    "OutputSegment": "kait_os_main.core.common.segment",
    "SegmentType": "kait_os_main.core.common.segment",
    "SegmentCreator": "kait_os_main.core.common.segment",
    "create_segment": "kait_os_main.core.common.segment",
    "ensure_ucf": "kait_os_main.core.common.content",
    "extract_text": "kait_os_main.core.common.content",
    "is_multimodal": "kait_os_main.core.common.content",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module = import_module(module_name)
    value = getattr(module, "create_segment") if name == "SegmentCreator" else getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
