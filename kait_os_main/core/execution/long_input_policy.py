"""Canonical policy and deterministic projection for long conversation input.

This module owns user-configurable admission policy. Durable persistence and
owner authorization remain conversation-service responsibilities.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.content import UniversalContent, extract_text
from kait_os_main.core.common.message_actor import is_non_final_actor_boundary_metadata
from kait_os_main.core.execution.executor_config_access import (
    get_long_input_externalization_settings,
)

LONG_INPUT_MANIFEST_KEY = "long_input_asset"
LONG_INPUT_MANIFEST_SCHEMA = "kait.long_input_asset.v1"
LONG_INPUT_PROJECTION_SCHEMA = "kait.long_input_projection.v1"

DEFAULT_LONG_INPUT_EXTERNALIZATION_ENABLED = True
DEFAULT_LONG_INPUT_THRESHOLD_BYTES = 20_480
LONG_INPUT_HARD_CAP_BYTES = 8_388_608
MIN_LONG_INPUT_THRESHOLD_BYTES = 1_024

# Legacy projection dimensions retained for revision compatibility. Admission
# cannot establish provider reader availability and therefore retains full text.
LONG_INPUT_PROJECTION_HEAD_CHARS = 6_000
LONG_INPUT_PROJECTION_TAIL_CHARS = 2_000


class LongInputPolicyError(ValueError):
    """Base class for deterministic long-input admission failures."""

    code = "long_input_policy_error"


class LongInputHardCapExceeded(LongInputPolicyError):
    code = "long_input_hard_cap_exceeded"

    def __init__(self, *, actual_bytes: int, hard_cap_bytes: int) -> None:
        self.actual_bytes = actual_bytes
        self.hard_cap_bytes = hard_cap_bytes
        super().__init__(
            f"Long input is {actual_bytes} UTF-8 bytes; hard cap is {hard_cap_bytes} bytes"
        )


@dataclass(frozen=True, slots=True)
class LongInputExternalizationPolicy:
    enabled: bool
    threshold_bytes: int
    hard_cap_bytes: int = LONG_INPUT_HARD_CAP_BYTES
    projection_head_chars: int = LONG_INPUT_PROJECTION_HEAD_CHARS
    projection_tail_chars: int = LONG_INPUT_PROJECTION_TAIL_CHARS


@dataclass(frozen=True, slots=True)
class LongInputCandidate:
    text: str
    utf8_bytes: bytes
    character_count: int
    utf8_byte_count: int


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    return default


def _coerce_threshold(value: Any) -> int:
    if isinstance(value, bool):
        return DEFAULT_LONG_INPUT_THRESHOLD_BYTES
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LONG_INPUT_THRESHOLD_BYTES
    return min(
        LONG_INPUT_HARD_CAP_BYTES,
        max(MIN_LONG_INPUT_THRESHOLD_BYTES, parsed),
    )


def resolve_long_input_externalization_policy(
    executor_config: Any,
) -> LongInputExternalizationPolicy:
    settings = get_long_input_externalization_settings(executor_config)
    return LongInputExternalizationPolicy(
        enabled=_coerce_bool(
            settings.get("enabled"),
            default=DEFAULT_LONG_INPUT_EXTERNALIZATION_ENABLED,
        ),
        threshold_bytes=_coerce_threshold(settings.get("threshold_bytes")),
    )


def _text_only_content(content: UniversalContent) -> str | None:
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        return None

    for part in content:
        if isinstance(part, str):
            continue
        if not isinstance(part, dict):
            return None
        if str(part.get("type") or "").strip().lower() != "text":
            return None
        if not isinstance(part.get("text"), str):
            return None
    return extract_text(content)


def _is_human_personal_turn(request: Any) -> bool:
    if getattr(request, "world_session_id", None) is not None:
        return False
    metadata = request.metadata if isinstance(getattr(request, "metadata", None), dict) else {}
    if is_non_final_actor_boundary_metadata(metadata):
        return False
    if str(getattr(request, "input_type", "") or "").strip().lower() == "ai_call":
        return False
    if isinstance(metadata.get("delegation"), dict):
        return False
    if str(metadata.get("source") or "").strip().lower() == "agent_delegate_tool":
        return False

    actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else {}
    actor_kind = str(actor.get("kind") or actor.get("type") or "").strip().lower()
    actor_origin = str(actor.get("origin") or "").strip().lower()
    return actor_kind in {"owner_user", "external_user"} and actor_origin == "human_input"


def resolve_long_input_candidate(request: Any) -> LongInputCandidate | None:
    """Return canonical visible text only for eligible personal human turns."""

    if not _is_human_personal_turn(request):
        return None
    text = _text_only_content(getattr(request, "user_message", ""))
    if text is None:
        return None
    utf8_bytes = text.encode("utf-8")
    return LongInputCandidate(
        text=text,
        utf8_bytes=utf8_bytes,
        character_count=len(text),
        utf8_byte_count=len(utf8_bytes),
    )


def require_within_long_input_hard_cap(
    candidate: LongInputCandidate,
    policy: LongInputExternalizationPolicy,
) -> None:
    if candidate.utf8_byte_count > policy.hard_cap_bytes:
        raise LongInputHardCapExceeded(
            actual_bytes=candidate.utf8_byte_count,
            hard_cap_bytes=policy.hard_cap_bytes,
        )


def should_externalize_long_input(
    candidate: LongInputCandidate,
    policy: LongInputExternalizationPolicy,
) -> bool:
    require_within_long_input_hard_cap(candidate, policy)
    return policy.enabled and candidate.utf8_byte_count >= policy.threshold_bytes


def build_long_input_projection(
    *,
    text: str,
    manifest: dict[str, Any],
    policy: LongInputExternalizationPolicy,
) -> tuple[str, dict[str, Any]]:
    """Retain exact text until a provider-owned reader capability is established.

    Persistence happens before provider tool binding. A manual, configured tool,
    or optional reader descriptor is not proof of callable access. Durable asset
    storage remains useful, but must not remove text from the canonical request.
    This also applies when revising historical projected inputs.
    """

    total_chars = len(text)
    return text, {
        "schema": LONG_INPUT_PROJECTION_SCHEMA,
        "projected_ranges": [{"start": 0, "end": total_chars}],
        "omitted_ranges": [],
    }


__all__ = [
    "DEFAULT_LONG_INPUT_EXTERNALIZATION_ENABLED",
    "DEFAULT_LONG_INPUT_THRESHOLD_BYTES",
    "LONG_INPUT_HARD_CAP_BYTES",
    "LONG_INPUT_MANIFEST_KEY",
    "LONG_INPUT_MANIFEST_SCHEMA",
    "LONG_INPUT_PROJECTION_SCHEMA",
    "LongInputCandidate",
    "LongInputExternalizationPolicy",
    "LongInputHardCapExceeded",
    "LongInputPolicyError",
    "build_long_input_projection",
    "require_within_long_input_hard_cap",
    "resolve_long_input_candidate",
    "resolve_long_input_externalization_policy",
    "should_externalize_long_input",
]
