"""AI profile text-field length contract (single source of truth).

Why this module exists
----------------------
The AI profile text fields (``name`` / ``description`` / ``purpose`` /
``category``) are persisted in unbounded columns (``varchar`` without length and
``text``), yet the limits were previously duplicated as literals across Pydantic
schemas, tool handlers, service validators and UTCP manifests. Those copies
drifted below what the database actually stores, so real profiles were rejected
by validation while the same text was already persisted.

Observed production data at the time of this contract (ai_instances):
    max(length(description)) = 8494
    max(length(purpose))     = 652

The former ``description`` limit of 4000 was therefore below existing stored
data, and the live orchestrator profile sat at 3972/4000.

Rules
-----
* Every validator, manifest and test must read the numbers from here.
* The limits are generous upper bounds for the context budget, not storage
  constraints. Do not re-introduce tighter per-call literals.
"""

from __future__ import annotations

#: Display/identity name. Must not be stricter than the creation path
#: (agent_create / ai_create accept 255) and the DB column is unbounded
#: varchar, so an edit-time limit below 255 made long names uneditable.
AI_PROFILE_NAME_MAX_LENGTH = 255

#: Long-form identity description. Matches the system-wide long-text convention
#: (board/feedback descriptions use 20_000) and leaves >2x headroom over the
#: largest description observed in production.
AI_PROFILE_DESCRIPTION_MAX_LENGTH = 20_000

#: Model-facing routing/collaboration hint. 12x headroom over the largest
#: purpose observed in production while still bounding prompt cost.
AI_PROFILE_PURPOSE_MAX_LENGTH = 8_000

#: Intelligence Taxonomy category path.
AI_PROFILE_CATEGORY_MAX_LENGTH = 255

#: Canonical field -> limit map for generic validation loops.
AI_PROFILE_TEXT_LIMITS: dict[str, int] = {
    "name": AI_PROFILE_NAME_MAX_LENGTH,
    "description": AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    "purpose": AI_PROFILE_PURPOSE_MAX_LENGTH,
    "category": AI_PROFILE_CATEGORY_MAX_LENGTH,
}

__all__ = [
    "AI_PROFILE_NAME_MAX_LENGTH",
    "AI_PROFILE_DESCRIPTION_MAX_LENGTH",
    "AI_PROFILE_PURPOSE_MAX_LENGTH",
    "AI_PROFILE_CATEGORY_MAX_LENGTH",
    "AI_PROFILE_TEXT_LIMITS",
]
