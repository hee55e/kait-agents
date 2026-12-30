"""Canonical AI Manager creation defaults derived from the current processor fleet.

These are product defaults for the AI Manager producer, not generic ProcessorUnit
schema defaults. Explicit caller selections replace the matching default surface.
"""

from __future__ import annotations

from typing import Any

AI_MANAGER_DEFAULT_ALLOWED_TOOLS: tuple[str, ...] = (
    "ai_profile",
    "corpus",
    "plan",
    "shell",
    "discovery",
    "file_ops",
    "assets",
    "ai_network",
    "browser",
    "invoke_skill",
)

AI_MANAGER_DEFAULT_LLM_CONFIG: dict[str, Any] = {
    # Streaming must stay on by default.  Non-streaming transport emits reasoning
    # as a completed snapshot without delta provenance, so Studio merges every
    # recursive round into the first thinking row.  Deriving this default from
    # whatever the fleet happened to contain froze that defect into every newly
    # created AI and into every config preset snapshotted from it.
    "streaming_enabled": True,
    "max_iterations": 500,
    "enable_tool_recursion": True,
}


def default_ai_manager_template() -> dict[str, Any]:
    """Return a copy-safe public projection of the canonical creation baseline."""

    return {
        "processor_type": "llm",
        "allowed_tools": list(AI_MANAGER_DEFAULT_ALLOWED_TOOLS),
        "config": dict(AI_MANAGER_DEFAULT_LLM_CONFIG),
        "connector_extension": {
            "owner": "connector_tools",
            "flow": ["list", "inspect", "bind"],
            "binding_granularity": "connector_action",
        },
        "excluded_by_default": [
            "admin",
            "self_trigger",
            "computer_use",
            "external_write_connector_actions",
        ],
    }


__all__ = [
    "AI_MANAGER_DEFAULT_ALLOWED_TOOLS",
    "AI_MANAGER_DEFAULT_LLM_CONFIG",
    "default_ai_manager_template",
]
