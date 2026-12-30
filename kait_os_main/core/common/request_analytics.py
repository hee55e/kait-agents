"""Request analytics normalization helpers.

Derives stable analytics fields from request-time metadata without persisting
runtime-only raw routing owners such as ``source`` or ``delegation``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

from kait_os_main.core.common.message_actor import (
    NON_FINAL_BOUNDARY_CANONICAL_HINTS,
    NON_FINAL_BOUNDARY_PROJECTION_KINDS,
    NON_FINAL_BOUNDARY_SOURCES,
)

REQUEST_ANALYTICS_PERSISTED_KEYS: Final[set[str]] = {
    "analytics_client",
    "request_source",
    "request_platform",
    "request_surface",
}

ANALYTICS_CLIENT_BUCKETS: Final[tuple[str, ...]] = (
    "desktop",
    "cli",
    "extension",
    "cloud",
    "automation",
    "unknown",
)

_SLUG_PATTERN = re.compile(r"[^a-z0-9]+")

_AUTOMATION_SOURCE_VALUES: Final[set[str]] = {
    "agent_delegate_tool",
    "automation",
    "api",
    "cron",
    "messenger_bridge",
    "scheduler",
    "service",
    "trigger",
    "trigger_input",
    "webhook",
    "worker",
}

_CLI_SOURCE_VALUES: Final[set[str]] = {
    "cli",
    "terminal",
}

_EXTENSION_SOURCE_VALUES: Final[set[str]] = {
    "browser_extension",
    "chrome_extension",
    "extension",
    "vscode_extension",
}

_DESKTOP_SOURCE_VALUES: Final[set[str]] = {
    "desktop",
    "electron",
}

# ── Conversation-turn classification ──────────────────────────────────────────
#
# The runtime persists several kinds of row with ``sender_type='user'`` that no
# client ever sent: compaction summary context, delegated worker results, goal /
# restart continuation wakes, supervisor injections, background-task completions.
# Provider ``role=user`` is protocol shape, not authorship. Counting those rows as
# turns inflates usage totals and dumps every one of them into the ``unknown``
# client bucket, because they carry no client/platform field to classify.
#
# Vocabulary is imported from message_actor (SSOT) so a new continuation source
# registered there is excluded here automatically. Two memberships deliberately
# differ from the transcript-boundary semantics in that module:
#
#   * ``delegate_callback`` is a NON-final transcript boundary but IS a turn here:
#     for the delegated AI, that row is the request that started its work.
#   * ``summary_context`` IS a durable transcript boundary but is NOT a turn here:
#     the runtime authored it while compacting history, nobody requested it.


def _vocabulary_slug(value: str) -> str:
    """Normalize a vocabulary literal the same way persisted values are read.

    Metadata values pass through ``_normalize_slug`` before comparison, which
    folds ``.`` into ``_``; storing raw literals would make dotted sources such
    as ``execution_event_journal.worker_fact`` unmatchable.
    """

    return _SLUG_PATTERN.sub("_", value.strip().lower()).strip("_")


CONVERSATION_TURN_ACTOR_ORIGINS: Final[frozenset[str]] = frozenset(
    {
        "human_input",
        "trigger_input",
        "delegate_callback",
    }
)

RUNTIME_CARRIER_ACTOR_ORIGINS: Final[frozenset[str]] = frozenset(
    {
        "ai_output",
        "tool_output",
        "supervisor_injection",
        "worker_fact_terminal_parent_continuation",
        "shell_background_task_terminal_continuation",
        "tool_background_task_terminal_continuation",
    }
)

RUNTIME_CARRIER_ACTOR_KINDS: Final[frozenset[str]] = frozenset(
    {
        "resident_ai",
        "worker_fact",
        "tool_result",
    }
)

RUNTIME_CONTINUATION_REQUEST_SOURCES: Final[frozenset[str]] = frozenset(
    _vocabulary_slug(value)
    for value in (
        NON_FINAL_BOUNDARY_SOURCES
        | {
            "ai_network_continue_ticket_steer",
            "delegation_evidence_cohort_synthesis",
        }
    )
)

RUNTIME_CONTINUATION_PROJECTION_KINDS: Final[frozenset[str]] = frozenset(
    _vocabulary_slug(value) for value in NON_FINAL_BOUNDARY_PROJECTION_KINDS
)
RUNTIME_CONTINUATION_CANONICAL_HINTS: Final[frozenset[str]] = frozenset(
    _vocabulary_slug(value) for value in NON_FINAL_BOUNDARY_CANONICAL_HINTS
)

RUNTIME_CONTINUATION_SOURCE_PREFIX: Final[str] = _vocabulary_slug("execution_event_journal") + "_"

_RUNTIME_INTERNAL_FLAG_KEYS: Final[tuple[str, ...]] = (
    "kait_runtime_internal",
    "exclude_from_final_context",
    "exclude_from_canonical_turn_transcript",
    "synthetic",
    "is_meta",
)

_SUMMARY_CONTEXT_PAYLOAD_KIND: Final[str] = "summary_context"


def _normalize_slug(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    normalized = _SLUG_PATTERN.sub("_", text).strip("_")
    return normalized or None


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def normalize_analytics_client(value: Any) -> str | None:
    slug = _normalize_slug(value)
    if not slug:
        return None

    aliases = {
        "app": "desktop",
        "browser": "cloud",
        "cloud_web": "cloud",
        "desktop_app": "desktop",
        "electron": "desktop",
        "native_desktop": "desktop",
        "studio_web": "cloud",
        "web": "cloud",
    }
    normalized = aliases.get(slug, slug)
    if normalized in ANALYTICS_CLIENT_BUCKETS:
        return normalized
    return None


def normalize_request_source(value: Any) -> str | None:
    slug = _normalize_slug(value)
    if not slug:
        return None
    aliases = {
        "livingworld": "living_world",
        "living_world_workspace": "living_world",
        "main_chat": "chat",
        "studio_chat": "chat",
        "voice_tts": "voice",
    }
    return aliases.get(slug, slug)


def normalize_request_platform(value: Any) -> str | None:
    slug = _normalize_slug(value)
    if not slug:
        return None
    aliases = {
        "browser": "web",
        "cloud": "web",
        "desktop_app": "desktop",
        "electron": "desktop",
        "native_desktop": "desktop",
        "studio_web": "web",
    }
    return aliases.get(slug, slug)


def normalize_request_surface(value: Any) -> str | None:
    slug = _normalize_slug(value)
    if not slug:
        return None
    aliases = {
        "livingworld": "living_world",
        "main_chat": "chat",
        "studio_chat": "chat",
        "voice_tts": "voice",
    }
    return aliases.get(slug, slug)


def _coerce_request_analytics_metadata(metadata: Any) -> dict[str, Any] | None:
    if isinstance(metadata, dict):
        return metadata
    if not isinstance(metadata, str):
        return None

    text = metadata.strip()
    if not text:
        return None

    try:
        decoded = json.loads(text)
    except Exception:
        return None
    return decoded if isinstance(decoded, dict) else None


def classify_request_analytics_client(metadata: dict[str, Any] | str | None) -> str | None:
    metadata = _coerce_request_analytics_metadata(metadata)
    if not isinstance(metadata, dict):
        return "unknown"

    explicit_client = normalize_analytics_client(
        metadata.get("analytics_client") or metadata.get("client") or metadata.get("runtime_client")
    )
    if explicit_client and explicit_client != "unknown":
        return explicit_client

    if isinstance(metadata.get("delegation"), dict):
        return "automation"

    request_source = normalize_request_source(
        metadata.get("request_source") or metadata.get("source")
    )
    if request_source in _AUTOMATION_SOURCE_VALUES:
        return "automation"
    if request_source in _CLI_SOURCE_VALUES or (request_source and "cli" in request_source):
        return "cli"
    if request_source in _EXTENSION_SOURCE_VALUES or (request_source and "extension" in request_source):
        return "extension"
    if request_source in _DESKTOP_SOURCE_VALUES:
        return "desktop"

    request_platform = normalize_request_platform(
        metadata.get("request_platform") or metadata.get("platform")
    )
    if request_platform == "desktop":
        return "desktop"
    if request_platform == "web":
        return "cloud"
    if request_platform == "cli":
        return "cli"
    if request_platform == "extension":
        return "extension"

    return "unknown"


def _actor_field(metadata: dict[str, Any], key: str) -> str:
    actor = metadata.get("actor")
    if not isinstance(actor, dict):
        return ""
    return _normalize_slug(actor.get(key)) or ""


def is_conversation_turn_metadata(metadata: dict[str, Any] | str | None) -> bool:
    """Return True when a ``sender_type='user'`` row is a requested unit of work.

    False means the runtime authored the row while continuing work that was
    already requested (see the module comment above for the vocabulary). Rows
    with no metadata predate the actor contract and are counted as turns.

    ``dashboard_usage_sql.build_conversation_turn_condition_sql`` mirrors this
    rule in SQL; the cross-check script asserts the two agree on real data.
    """

    metadata = _coerce_request_analytics_metadata(metadata)
    if not isinstance(metadata, dict):
        return True

    payload_kind = _normalize_slug(metadata.get("payload_kind")) or ""
    if payload_kind == _SUMMARY_CONTEXT_PAYLOAD_KIND:
        return False
    if any(_is_truthy(metadata.get(key)) for key in _RUNTIME_INTERNAL_FLAG_KEYS):
        return False
    if (_normalize_slug(metadata.get("visibility")) or "") == "model_context":
        return False
    if metadata.get("user_visible_projection") is False:
        return False

    # Owner steering mid-run is a real turn even though the transcript layer
    # treats it as a continuation; the human did type it.
    if _is_truthy(metadata.get("durable_owner_input_boundary")):
        return True

    source = _normalize_slug(metadata.get("request_source") or metadata.get("source")) or ""
    if source in RUNTIME_CONTINUATION_REQUEST_SOURCES:
        return False
    if source.startswith(RUNTIME_CONTINUATION_SOURCE_PREFIX):
        return False

    projection_kind = _normalize_slug(metadata.get("projection_kind")) or ""
    if projection_kind in RUNTIME_CONTINUATION_PROJECTION_KINDS:
        return False

    canonical_hint = _normalize_slug(metadata.get("canonical_turn_transcript_hint")) or ""
    if canonical_hint in RUNTIME_CONTINUATION_CANONICAL_HINTS:
        return False

    if _normalize_slug(metadata.get("input_injection_owner")):
        return False

    actor_origin = _actor_field(metadata, "origin")
    if actor_origin in RUNTIME_CARRIER_ACTOR_ORIGINS:
        return False

    actor_kind = _actor_field(metadata, "kind")
    if actor_kind in RUNTIME_CARRIER_ACTOR_KINDS and actor_origin not in CONVERSATION_TURN_ACTOR_ORIGINS:
        return False

    return True


def derive_request_analytics_fields(metadata: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(metadata, dict):
        return {}

    derived: dict[str, str] = {}

    request_source = normalize_request_source(
        metadata.get("request_source") or metadata.get("source")
    )
    if request_source:
        derived["request_source"] = request_source

    request_surface = normalize_request_surface(metadata.get("request_surface"))
    if request_surface:
        derived["request_surface"] = request_surface
    elif _is_truthy(metadata.get("voice_mode")):
        derived["request_surface"] = "voice"
    else:
        input_surface = normalize_request_surface(
            metadata.get("input_type") or metadata.get("input_mode") or metadata.get("modality")
        )
        if input_surface == "voice":
            derived["request_surface"] = "voice"
        elif request_source in {"gallery", "living_world"}:
            derived["request_surface"] = request_source

    request_platform = normalize_request_platform(
        metadata.get("request_platform") or metadata.get("platform")
    )
    if request_platform is None:
        inferred_client = normalize_analytics_client(
            metadata.get("analytics_client") or metadata.get("client") or metadata.get("runtime_client")
        )
        if inferred_client == "desktop":
            request_platform = "desktop"
        elif inferred_client == "cloud":
            request_platform = "web"
        elif inferred_client in {"cli", "extension"}:
            request_platform = inferred_client
    if request_platform:
        derived["request_platform"] = request_platform

    analytics_client = classify_request_analytics_client(metadata)
    if analytics_client and analytics_client != "unknown":
        derived["analytics_client"] = analytics_client

    return derived


def with_persistable_request_analytics(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}

    enriched = dict(metadata)
    derived = derive_request_analytics_fields(metadata)
    if derived:
        enriched.update(derived)
    return enriched


__all__ = [
    "ANALYTICS_CLIENT_BUCKETS",
    "CONVERSATION_TURN_ACTOR_ORIGINS",
    "REQUEST_ANALYTICS_PERSISTED_KEYS",
    "RUNTIME_CARRIER_ACTOR_KINDS",
    "RUNTIME_CARRIER_ACTOR_ORIGINS",
    "RUNTIME_CONTINUATION_CANONICAL_HINTS",
    "RUNTIME_CONTINUATION_PROJECTION_KINDS",
    "RUNTIME_CONTINUATION_REQUEST_SOURCES",
    "RUNTIME_CONTINUATION_SOURCE_PREFIX",
    "classify_request_analytics_client",
    "is_conversation_turn_metadata",
    "derive_request_analytics_fields",
    "normalize_analytics_client",
    "normalize_request_platform",
    "normalize_request_source",
    "normalize_request_surface",
    "with_persistable_request_analytics",
]
