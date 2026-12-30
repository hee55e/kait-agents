"""Compatibility re-export.

The canonical home of the provider API-key resolver moved to
``kait_os_main.core.runtime.api_key_manager``: credential/API-key resolution is
a neutral runtime concern (consumed by every ``*_direct`` family and the
services assembly seams), not a Layer-5 / ``llm_direct`` concern. Per
``KAIT_DIRECT_ARCHITECTURE.md`` §2.5 the Layer-5 boundary does not own runtime
auth resolution.

Existing imports of ``...llm_direct.utils.runtime.api_key_manager`` keep working
through this shim; new code should import from ``core.runtime.api_key_manager``.
"""

from __future__ import annotations

from kait_os_main.core.runtime.api_key_manager import APIKeyManager  # noqa: F401

__all__ = ["APIKeyManager"]
