"""LLM Formatter Registry facade (strict core only)."""

from __future__ import annotations

from typing import ClassVar

from .registry_core import FormatterRegistryCore


class FormatterRegistry(FormatterRegistryCore):
    """Public formatter registry facade with canonical formatter lookup only."""

    _instance: ClassVar["FormatterRegistry | None"] = None

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()


def get_formatter_registry() -> FormatterRegistry:
    """Get singleton FormatterRegistry (backward-compatible)."""
    return FormatterRegistry.get_instance()
