"""Shared contract for external-harness processor types.

This package is a base, not a registered processor type: it deliberately has no
``manifest.json`` so ``ProcessorTypeRegistry`` never exposes it. Concrete
harnesses (``claude_harness``, later ``codex_harness``) are their own manifest
directories because the manifest ``security`` block is declared per type.
"""

from .base import HarnessProcessorType, consume_terminal_stream
from . import events

__all__ = [
    "HarnessProcessorType",
    "consume_terminal_stream",
    "events",
]
