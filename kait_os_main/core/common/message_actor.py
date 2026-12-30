"""Message actor contract helpers.

SSOT for identity metadata persisted in `message_metadata.actor`.
"""

from __future__ import annotations

import shlex

from typing import Any, Final
from xml.sax.saxutils import quoteattr

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.utils.text_coercion import coerce_optional_text

_ALLOWED_KINDS = {"owner_user", "external_user", "resident_ai", "worker_fact", "tool_result"}
_ALLOWED_ORIGINS = {
    "human_input",
    "delegate_callback",
    "worker_fact_terminal_parent_continuation",
    "trigger_input",
    "ai_output",
    "tool_output",
    "supervisor_injection",
    "shell_background_task_terminal_continuation",
    "tool_background_task_terminal_continuation",
}
_ALLOWED_PAYLOAD_KINDS = {"summary_context"}

_NON_FINAL_BOUNDARY_ACTOR_KINDS = {"resident_ai", "worker_fact"}
_NON_FINAL_BOUNDARY_SOURCES = {
    "execution_event_journal.worker_fact",
    "worker_fact_terminal_parent_continuation",
    "goal_continue",
    "goal_continuation",
    "restart_continuation",
    "execution_runner_input_injection_consumed",
    "runtime_wake",
    "auto_wake",
}
_NON_FINAL_BOUNDARY_PROJECTION_KINDS = {
    "worker_fact_model_context_recovery",
    "compaction_recovery",
    "model_context_recovery",
}
_NON_FINAL_BOUNDARY_CANONICAL_HINTS = {
    "skill_input_injection",
    "actor_input_injection",
    "steering_input",
    "runtime_wake",
    "worker_fact_model_context_recovery",
    "compaction_recovery",
    "model_context_recovery",
}
_NON_FINAL_BOUNDARY_ORIGINS = {
    "delegate_callback",
    "worker_fact_terminal_parent_continuation",
    "shell_background_task_terminal_continuation",
    "tool_background_task_terminal_continuation",
    "supervisor_injection",
    "tool_output",
}
_NON_FINAL_BOUNDARY_TERMINATION_CLASSES = {
    "steering_reentry",
    "worker_fact_wake",
    "trigger_wake",
    "queue_append",
}
_NON_FINAL_BOUNDARY_TRANSITION_REASONS = {
    "input_injection_reignition",
    "pending_input_wake",
    "worker_fact_wake",
    "goal_continue_wake",
    "journal_fact_wake",
}
_NON_FINAL_BOUNDARY_RUNTIME_WAKE_SOURCES = {
    "pending_input",
    "worker_fact",
    "goal_continue",
    "journal_fact",
}

# Public read-only projections of the vocabulary above.
#
# Analytics (request_analytics) must classify the same runtime-continuation rows
# without duplicating these literals — a divergent copy would silently drift the
# moment a new continuation source is added here. Consumers that need different
# *semantics* (not vocabulary) still declare their own membership rules; see
# request_analytics.is_conversation_turn_metadata for the two deliberate splits.
ACTOR_KINDS: Final[frozenset[str]] = frozenset(_ALLOWED_KINDS)
ACTOR_ORIGINS: Final[frozenset[str]] = frozenset(_ALLOWED_ORIGINS)
NON_FINAL_BOUNDARY_SOURCES: Final[frozenset[str]] = frozenset(_NON_FINAL_BOUNDARY_SOURCES)
NON_FINAL_BOUNDARY_PROJECTION_KINDS: Final[frozenset[str]] = frozenset(_NON_FINAL_BOUNDARY_PROJECTION_KINDS)
NON_FINAL_BOUNDARY_CANONICAL_HINTS: Final[frozenset[str]] = frozenset(_NON_FINAL_BOUNDARY_CANONICAL_HINTS)
DIRECT_ACTOR_STEER_INTENTS: Final[frozenset[str]] = frozenset(
    {
        "new_evidence",
        "worker_requested_input",
        "scope_correction",
        "constraint_change",
        "stop_or_redirect",
    }
)
DIRECT_CALLING_AI_DELEGATE_SOURCE: Final[str] = "agent_delegate_tool"
DIRECT_CALLING_AI_DELEGATE_ORIGIN: Final[str] = "delegate_callback"
DIRECT_CALLING_AI_STEERING_SOURCE: Final[str] = "ai_network_continue_ticket_steer"

_HISTORY_ACTOR_PREFIX = "[history_actor "
_SYNTHETIC_HISTORY_ACTOR_KINDS = frozenset({"resident_ai", "worker_fact"})


def _first_history_actor_text_chunk(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and str(item.get("type") or "").strip().lower() == "text":
                return str(item.get("text") or "")
            if isinstance(item, str):
                return item
    if isinstance(value, dict) and str(value.get("type") or "").strip().lower() == "text":
        return str(value.get("text") or "")
    return ""


def is_synthetic_history_actor_prompt(content: Any) -> bool:
    """Reject model-visible runtime actor envelopes from human authority recovery."""

    first_text = _first_history_actor_text_chunk(content).lstrip()
    if not first_text.startswith(_HISTORY_ACTOR_PREFIX):
        return False
    header = first_text.split("]", 1)[0].lower()
    try:
        tokens = shlex.split(header.lstrip("["))
    except ValueError:
        tokens = header.lstrip("[").split()
    attrs: dict[str, str] = {}
    for token in tokens[1:]:
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        attrs[key.strip().lower()] = value.strip().strip('"\'').lower()
    if attrs.get("payload") == "summary_context" or attrs.get("payload_kind") == "summary_context":
        return False
    return attrs.get("kind") in _SYNTHETIC_HISTORY_ACTOR_KINDS or attrs.get("synthetic") == "true"


def normalize_direct_actor_steer_intent(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    return normalized if normalized in DIRECT_ACTOR_STEER_INTENTS else ""


def _normalize_direct_calling_ai_source(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def _resolve_direct_calling_ai_source(metadata: dict[str, Any]) -> str | None:
    transient = _normalize_direct_calling_ai_source(metadata.get("source"))
    persisted = _normalize_direct_calling_ai_source(metadata.get("request_source"))
    if transient and persisted and transient != persisted:
        return None
    return persisted or transient or None


def _normalize_direct_calling_ai_actor_identity(
    actor: Any,
) -> tuple[str, str, str, str, bool | None] | None:
    if not isinstance(actor, dict):
        return None
    actor_kind = _normalize_direct_calling_ai_source(actor.get("kind") or actor.get("type"))
    actor_origin = _normalize_direct_calling_ai_source(actor.get("origin"))
    actor_name = str(actor.get("name") or "").strip()
    actor_id = str(actor.get("id") or "").strip()
    if actor_kind != "resident_ai" or not actor_name or not actor_id or not actor_origin:
        return None
    synthetic_value = actor.get("synthetic") if "synthetic" in actor else None
    if synthetic_value is not None and not isinstance(synthetic_value, bool):
        return None
    return actor_name, actor_id, actor_kind, actor_origin, synthetic_value


def resolve_trusted_direct_calling_ai_actor(metadata: Any) -> dict[str, Any] | None:
    """Resolve the canonical direct calling-AI boundary shared by compaction owners."""

    if not isinstance(metadata, dict):
        return None
    source = _resolve_direct_calling_ai_source(metadata)
    if not source:
        return None

    actor_present = "actor" in metadata
    ingress_actor_present = "ingress_actor" in metadata
    actor = metadata.get("actor")
    ingress_actor = metadata.get("ingress_actor")
    actor_identity = _normalize_direct_calling_ai_actor_identity(actor)
    ingress_identity = _normalize_direct_calling_ai_actor_identity(ingress_actor)
    if actor_present and actor_identity is None:
        return None
    if ingress_actor_present and ingress_identity is None:
        return None
    if actor_identity and ingress_identity and actor_identity != ingress_identity:
        return None
    trusted_actor = actor if actor_identity else ingress_actor if ingress_identity else None
    trusted_identity = actor_identity or ingress_identity
    if not isinstance(trusted_actor, dict) or trusted_identity is None:
        return None

    _actor_name, _actor_id, _actor_kind, actor_origin, synthetic_value = trusted_identity
    raw_steer_intent_present = "steer_intent" in metadata
    steer_intent = normalize_direct_actor_steer_intent(metadata.get("steer_intent"))
    if raw_steer_intent_present and not steer_intent:
        return None
    is_initial_delegate = (
        source == DIRECT_CALLING_AI_DELEGATE_SOURCE
        and actor_origin == DIRECT_CALLING_AI_DELEGATE_ORIGIN
        and synthetic_value in {None, False}
    )
    transient_direct_actor_steering = (
        source == DIRECT_CALLING_AI_STEERING_SOURCE
        and actor_origin == DIRECT_CALLING_AI_STEERING_SOURCE
        and synthetic_value is True
        and str(metadata.get("route") or "").strip().lower() == "steer"
        and bool(steer_intent)
    )
    persisted_direct_actor_steering = (
        source == DIRECT_CALLING_AI_STEERING_SOURCE
        and actor_origin == DIRECT_CALLING_AI_STEERING_SOURCE
        and synthetic_value is True
        and metadata.get("durable_actor_input_boundary") is True
        and str(metadata.get("canonical_turn_transcript_hint") or "").strip().lower() == "steering_input"
        and str(metadata.get("input_injection_owner") or "").strip().lower() == "runtime_actor_input"
    )
    if is_initial_delegate or transient_direct_actor_steering or persisted_direct_actor_steering:
        return trusted_actor
    return None

# 현행 XML 태그 (SSOT)
INGRESS_ACTOR_XML_TAG = "ingress_actor"

# 레거시 감지 전용 — 신규 주입 불가, has_request_identity_marker 중복 방지 목적
INGRESS_PACKET_START = "[[ 📥 INGRESS :: PAYLOAD_START ]]"
INGRESS_PACKET_END = "[[ 📥 INGRESS :: PAYLOAD_END ]]"
LEGACY_REQUEST_IDENTITY_HEADER = "--- 🧭 Input Identity ---"


def _normalize_kind(value: Any) -> str | None:
    raw = coerce_optional_text(value)
    if not raw:
        return None

    normalized = raw.lower()
    aliases = {
        "user": "owner_user",
        "human": "owner_user",
        "account_owner": "owner_user",
        "self_user": "owner_user",
        "remote_user": "external_user",
        "peer_user": "external_user",
        "other_user": "external_user",
        "ai": "resident_ai",
        "assistant": "resident_ai",
        "agent": "resident_ai",
        "persistent_ai": "resident_ai",
        "delegate_worker_fact": "worker_fact",
        "worker_result": "worker_fact",
        "worker_terminal": "worker_fact",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized in _ALLOWED_KINDS:
        return normalized
    return None


def _normalize_origin(value: Any) -> str | None:
    raw = coerce_optional_text(value)
    if not raw:
        return None
    normalized = raw.lower()
    if normalized in _ALLOWED_ORIGINS:
        return normalized
    return None


def _normalize_payload_kind(value: Any) -> str | None:
    raw = coerce_optional_text(value)
    if not raw:
        return None
    normalized = raw.lower()
    if normalized in _ALLOWED_PAYLOAD_KINDS:
        return normalized
    return None




def _normalized_lower(value: Any) -> str:
    text = coerce_optional_text(value)
    return text.lower() if text else ""


def is_inline_background_task_fact(metadata: dict[str, Any] | None) -> bool:
    """Recognize an in-loop tool notification, including legacy user-role defaults."""
    if not isinstance(metadata, dict) or metadata.get("input_injection_owner") != "tool_background_task_journal_fact":
        return False
    # Responses can inherit the triggering input's flags. Never overwrite their
    # resident author or treat a distinct actor's input as the notification.
    actor = metadata.get("actor")
    if isinstance(actor, dict) and _normalize_kind(actor.get("kind") or actor.get("type")) not in {
        None, "owner_user", "tool_result",
    }:
        return False
    return (
        metadata.get("is_meta") is True
        and metadata.get("visibility") == "model_context"
        and metadata.get("user_visible_projection") is False
        and not coerce_bool_value(metadata.get("durable_owner_input_boundary"))
        and not coerce_bool_value(metadata.get("durable_actor_input_boundary"))
    )


def is_non_final_actor_boundary_metadata(metadata: dict[str, Any] | None) -> bool:
    """Return true when user-role input is runtime continuation, not final boundary.

    Provider ``role=user`` is protocol shape only. Actor-originated injections,
    steering, wake facts, compaction recovery, and model-context recovery keep the
    same actor-turn alive; they must not become durable owner-user/final-answer
    slicing boundaries unless a future layer explicitly marks otherwise.
    """

    if not isinstance(metadata, dict):
        return False

    if bool(metadata.get("kait_runtime_internal") or metadata.get("exclude_from_final_context")):
        return True
    if bool(metadata.get("exclude_from_canonical_turn_transcript")):
        return True
    payload_kind = _normalized_lower(metadata.get("payload_kind"))
    if bool(metadata.get("is_meta") or metadata.get("synthetic")) and payload_kind != "summary_context":
        return True
    if _normalized_lower(metadata.get("visibility")) == "model_context":
        return True
    if metadata.get("user_visible_projection") is False:
        return True

    # Explicit durable human-ingress override. The input-injection normalizer
    # stamps this on owner steering (non-synthetic, non-skill ingress): the
    # pre-steering assistant tail is already durably flushed at injection time,
    # so the steering message MUST slice the final turn — otherwise terminal
    # canonical-transcript persistence re-writes the pre-steering content and
    # the session history renders it twice. Synthetic/meta/model-context flags
    # above still win over this marker.
    if coerce_bool_value(metadata.get("durable_owner_input_boundary")):
        return False

    source = _normalized_lower(metadata.get("source"))
    if source in _NON_FINAL_BOUNDARY_SOURCES:
        return True
    if source.startswith("execution_event_journal."):
        return True

    projection_kind = _normalized_lower(metadata.get("projection_kind"))
    if projection_kind in _NON_FINAL_BOUNDARY_PROJECTION_KINDS:
        return True
    if projection_kind.endswith("model_context_recovery"):
        return True
    if "compaction" in projection_kind and "recovery" in projection_kind:
        return True

    canonical_hint = _normalized_lower(metadata.get("canonical_turn_transcript_hint"))
    if canonical_hint in _NON_FINAL_BOUNDARY_CANONICAL_HINTS:
        return True

    if metadata.get("input_injection_owner") or isinstance(metadata.get("skill_invocation"), dict):
        return True
    if isinstance(metadata.get("worker_fact_terminal_parent_continuation"), dict):
        return True
    if isinstance(metadata.get("goal_continue"), dict) or metadata.get("goal_continuation") is True:
        return True

    actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else {}
    actor_kind = _normalized_lower(actor.get("kind") or actor.get("type")) if isinstance(actor, dict) else ""
    actor_origin = _normalized_lower(actor.get("origin")) if isinstance(actor, dict) else ""
    if actor_kind in _NON_FINAL_BOUNDARY_ACTOR_KINDS and payload_kind != "summary_context":
        return True
    if actor_origin in _NON_FINAL_BOUNDARY_ORIGINS:
        return True

    processor_termination = metadata.get("processor_termination")
    if isinstance(processor_termination, dict):
        termination_class = _normalized_lower(processor_termination.get("termination_class"))
        transition_reason = _normalized_lower(processor_termination.get("transition_reason"))
        if termination_class in _NON_FINAL_BOUNDARY_TERMINATION_CLASSES:
            return True
        if transition_reason in _NON_FINAL_BOUNDARY_TRANSITION_REASONS:
            return True

    transition_reason = _normalized_lower(metadata.get("transition_reason"))
    if transition_reason in _NON_FINAL_BOUNDARY_TRANSITION_REASONS:
        return True

    runtime_wake = metadata.get("runtime_wake") if isinstance(metadata.get("runtime_wake"), dict) else {}
    runtime_wake_source = _normalized_lower(
        runtime_wake.get("source") or metadata.get("runtime_wake_source") or metadata.get("wake_source")
    )
    if runtime_wake_source in _NON_FINAL_BOUNDARY_RUNTIME_WAKE_SOURCES:
        return True

    return False


def is_durable_owner_input_boundary_metadata(metadata: dict[str, Any] | None) -> bool:
    """Return true when metadata can reset a completed-turn user boundary."""

    if is_non_final_actor_boundary_metadata(metadata):
        return False
    actor = get_actor_metadata(metadata)
    if not isinstance(actor, dict):
        return True
    return actor.get("kind") in {"owner_user", "external_user"}


def is_durable_actor_input_boundary_metadata(metadata: dict[str, Any] | None) -> bool:
    """Return true when a trusted actor input starts a new assistant projection.

    Actor continuations remain non-final for owner-turn/finality and compaction
    semantics.  This separate marker only prevents an already-durable assistant
    prefix from being re-owned by the assistant response produced after the actor
    input.  Inline Skill model-context injection deliberately stays in the same
    assistant projection.
    """

    if not isinstance(metadata, dict):
        return False
    if not coerce_bool_value(metadata.get("durable_actor_input_boundary")):
        return False
    if (
        isinstance(metadata.get("skill_invocation"), dict)
        or _normalized_lower(metadata.get("input_injection_owner")) == "skill"
        or _normalized_lower(metadata.get("canonical_turn_transcript_hint")) == "skill_input_injection"
    ):
        return False
    actor = get_actor_metadata(metadata)
    return isinstance(actor, dict) and actor.get("kind") in _NON_FINAL_BOUNDARY_ACTOR_KINDS

def has_request_identity_marker(text: Any) -> bool:
    normalized = coerce_optional_text(text)
    if not normalized:
        return False
    return (
        f"<{INGRESS_ACTOR_XML_TAG}" in normalized
        or INGRESS_PACKET_START in normalized
        or LEGACY_REQUEST_IDENTITY_HEADER in normalized
    )


def build_actor_identity_xml(
    actor_payload: dict[str, Any] | None,
    *,
    context_label: str | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> str | None:
    """Build self-contained XML tag for actor identity injection.

    Self-closing — does NOT wrap the user message.
    """
    if not isinstance(actor_payload, dict):
        return None
    sender_kind = coerce_optional_text(actor_payload.get("kind"))
    if not sender_kind:
        return None

    source = coerce_optional_text(actor_payload.get("origin")) or "unknown"
    name = coerce_optional_text(actor_payload.get("name"))
    actor_id = coerce_optional_text(actor_payload.get("id"))
    account_id = coerce_optional_text(actor_payload.get("account_id"))
    input_mode = coerce_optional_text(actor_payload.get("input_mode"))
    delegation = request_metadata.get("delegation") if isinstance(request_metadata, dict) else None
    delegation_dict = delegation if isinstance(delegation, dict) else {}
    sender_category = coerce_optional_text(
        actor_payload.get("category") or delegation_dict.get("caller_ai_category")
    )
    target_category = coerce_optional_text(delegation_dict.get("target_ai_category"))
    context_str = coerce_optional_text(context_label)

    attrs: list[tuple[str, str]] = [("kind", sender_kind), ("source", source)]
    if name:
        attrs.append(("name", name))
    if actor_id:
        attrs.append(("id", actor_id))
    if account_id:
        attrs.append(("account_id", account_id))
    if context_str:
        attrs.append(("context", context_str))
    if sender_kind == "worker_fact" and isinstance(request_metadata, dict):
        worker_fact_meta = request_metadata.get("worker_fact_terminal_parent_continuation")
        worker_fact_dict = worker_fact_meta if isinstance(worker_fact_meta, dict) else {}
        for attr_name in (
            "event_type",
            "ticket_id",
            "parent_execution_id",
            "worker_execution_id",
            "tool_call_id",
            "worker_status",
        ):
            attr_value = coerce_optional_text(worker_fact_dict.get(attr_name) or request_metadata.get(attr_name))
            if attr_value:
                attrs.append((attr_name, attr_value))
    if sender_category:
        attrs.append(("sender_category", sender_category))
    if target_category:
        attrs.append(("target_category", target_category))
    if input_mode and input_mode.lower() == "voice":
        attrs.append(("input_mode", input_mode))

    attr_str = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs)
    return f"<{INGRESS_ACTOR_XML_TAG} {attr_str} />"


def _is_truthy(value: Any) -> bool:
    return coerce_bool_value(coerce_optional_text(value), default=False)


def _resolve_input_mode(
    *,
    request_metadata: dict[str, Any],
    pipeline_state: dict[str, Any],
) -> str | None:
    if _is_truthy(request_metadata.get("voice_mode")):
        return "voice"

    input_type = coerce_optional_text(request_metadata.get("input_type"))
    if input_type and input_type.lower() == "voice":
        return "voice"

    input_mode = coerce_optional_text(request_metadata.get("input_mode") or request_metadata.get("modality"))
    if input_mode and input_mode.lower() in {"voice", "audio", "speech"}:
        return "voice"

    state_input_type = coerce_optional_text(pipeline_state.get("input_type"))
    if state_input_type and state_input_type.lower() == "voice":
        return "voice"

    return None


def _extract_delegation(metadata: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    source = str(metadata.get("source") or "").strip().lower()
    delegation = metadata.get("delegation")
    delegation_dict = delegation if isinstance(delegation, dict) else {}
    is_delegate = source == "agent_delegate_tool" or bool(delegation_dict)
    return is_delegate, delegation_dict


def _default_kind(*, sender_type: str, is_delegate: bool) -> str | None:
    normalized_sender = str(sender_type or "").strip().lower()
    if is_delegate:
        return "resident_ai"
    if normalized_sender in {"ai", "assistant", "tool", "function"}:
        return "resident_ai"
    if normalized_sender == "user":
        return "owner_user"
    return None


def _default_origin(*, sender_type: str, is_delegate: bool) -> str | None:
    normalized_sender = str(sender_type or "").strip().lower()
    if is_delegate:
        return "delegate_callback"
    if normalized_sender == "user":
        return "human_input"
    if normalized_sender in {"tool", "function"}:
        return "tool_output"
    if normalized_sender in {"ai", "assistant"}:
        return "ai_output"
    return None


def _normalize_actor_payload(
    *,
    raw_actor: dict[str, Any] | None,
    metadata: dict[str, Any],
    sender_type: str,
    sender_id: Any = None,
    ai_instance_id: Any = None,
) -> dict[str, str] | None:
    is_delegate, delegation = _extract_delegation(metadata)
    source = str(metadata.get("source") or "").strip().lower()
    is_worker_fact = source in {"worker_fact", "worker_fact_terminal_parent_continuation"}
    sender_id_str = coerce_optional_text(sender_id)
    ai_instance_id_str = coerce_optional_text(ai_instance_id)
    caller_ai_id = coerce_optional_text(delegation.get("caller_ai_id"))
    caller_ai_name = coerce_optional_text(delegation.get("caller_ai_name"))
    worker_fact_meta = metadata.get("worker_fact_terminal_parent_continuation")
    worker_fact_dict = worker_fact_meta if isinstance(worker_fact_meta, dict) else {}

    actor_source = raw_actor if isinstance(raw_actor, dict) else {}
    kind = _normalize_kind(actor_source.get("kind") or actor_source.get("type"))
    if not kind and is_worker_fact:
        kind = "worker_fact"
    if not kind:
        kind = _default_kind(sender_type=sender_type, is_delegate=is_delegate)
    if not kind:
        return None

    actor_id = coerce_optional_text(actor_source.get("id") or actor_source.get("actor_id"))
    account_id = coerce_optional_text(actor_source.get("account_id"))
    name = coerce_optional_text(actor_source.get("name"))
    origin = _normalize_origin(actor_source.get("origin"))
    if not origin and is_worker_fact:
        origin = "worker_fact_terminal_parent_continuation"
    if not origin:
        origin = _default_origin(
            sender_type=sender_type,
            is_delegate=is_delegate,
        )

    if kind == "resident_ai":
        actor_id = actor_id or caller_ai_id or ai_instance_id_str
        name = name or caller_ai_name
        account_id = account_id or sender_id_str
    elif kind == "worker_fact":
        actor_id = actor_id or coerce_optional_text(worker_fact_dict.get("ticket_id")) or sender_id_str
        name = name or "ai_network worker_fact"
        account_id = account_id or sender_id_str
    elif kind == "owner_user":
        actor_id = actor_id or sender_id_str
        account_id = account_id or sender_id_str

    actor: dict[str, str] = {"kind": kind}
    if actor_id:
        actor["id"] = actor_id
    if account_id:
        actor["account_id"] = account_id
    if name:
        actor["name"] = name
    if origin:
        actor["origin"] = origin
    return actor


def strip_ingress_actor_from_assistant_metadata(
    metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """Remove request/ingress actor identity before persisting an assistant row.

    The triggering workerFact remains a separate durable user-role row. Reusing that
    actor on the assistant row misattributes authorship and creates false UI boundaries.
    """
    normalized = dict(metadata) if isinstance(metadata, dict) else {}
    actor = normalized.get("actor")
    if not isinstance(actor, dict):
        return normalized
    actor_kind = str(actor.get("kind") or "").strip().lower()
    actor_origin = str(actor.get("origin") or "").strip().lower()
    source = str(normalized.get("source") or "").strip().lower()
    if (
        actor_kind == "worker_fact"
        or actor_origin == "worker_fact_terminal_parent_continuation"
        or source == "worker_fact_terminal_parent_continuation"
    ):
        normalized.pop("actor", None)
    return normalized


def with_actor_metadata(
    metadata: dict[str, Any] | None,
    *,
    sender_type: str,
    sender_id: Any = None,
    ai_instance_id: Any = None,
) -> dict[str, Any]:
    """Return metadata with normalized `actor` contract."""
    next_meta: dict[str, Any] = dict(metadata) if isinstance(metadata, dict) else {}
    payload_kind = _normalize_payload_kind(next_meta.get("payload_kind") or next_meta.get("payloadKind"))
    if payload_kind:
        next_meta["payload_kind"] = payload_kind
    else:
        next_meta.pop("payload_kind", None)

    if payload_kind == "summary_context":
        next_meta["synthetic"] = True
    elif "synthetic" in next_meta:
        if _is_truthy(next_meta.get("synthetic")):
            next_meta["synthetic"] = True
        else:
            next_meta.pop("synthetic", None)

    actor = _normalize_actor_payload(
        raw_actor=next_meta.get("actor") if isinstance(next_meta.get("actor"), dict) else None,
        metadata=next_meta,
        sender_type=sender_type,
        sender_id=sender_id,
        ai_instance_id=ai_instance_id,
    )
    if actor:
        next_meta["actor"] = actor
    else:
        next_meta.pop("actor", None)
    return next_meta


def get_ingress_payload_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract normalized synthetic payload metadata from message metadata."""
    if not isinstance(metadata, dict):
        return None
    payload_kind = _normalize_payload_kind(metadata.get("payload_kind") or metadata.get("payloadKind"))
    if not payload_kind:
        return None

    payload: dict[str, Any] = {"payload_kind": payload_kind}
    if payload_kind == "summary_context" or _is_truthy(metadata.get("synthetic")):
        payload["synthetic"] = True
    return payload


def get_actor_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract normalized actor metadata from message metadata."""
    if not isinstance(metadata, dict):
        return None
    actor = metadata.get("actor")
    if not isinstance(actor, dict):
        return None
    kind = _normalize_kind(actor.get("kind") or actor.get("type"))
    if not kind:
        return None

    normalized: dict[str, Any] = {"kind": kind}
    for key in ("id", "account_id", "name"):
        value = coerce_optional_text(actor.get(key))
        if value:
            normalized[key] = value
    origin = _normalize_origin(actor.get("origin"))
    if origin:
        normalized["origin"] = origin
    return normalized


def extract_non_owner_actor(
    metadata: dict[str, Any] | None,
    *,
    sender_type: str = "user",
    sender_id: Any = None,
    ai_instance_id: Any = None,
) -> dict[str, Any] | None:
    """Return normalized actor unless it is owner_user."""
    normalized_meta = with_actor_metadata(
        metadata,
        sender_type=sender_type,
        sender_id=sender_id,
        ai_instance_id=ai_instance_id,
    )
    actor_payload = get_actor_metadata(normalized_meta)
    if not isinstance(actor_payload, dict):
        return None
    if actor_payload.get("kind") == "owner_user":
        return None
    return actor_payload


def extract_request_actor_from_pipeline_state(
    pipeline_state: dict[str, Any] | None,
    *,
    include_owner: bool = False,
) -> dict[str, Any] | None:
    """Extract request-scoped actor metadata from pipeline_state."""
    if not isinstance(pipeline_state, dict):
        return None

    request_metadata = pipeline_state.get("request_metadata")
    if not isinstance(request_metadata, dict):
        request_metadata = {}
        for key in ("source", "delegation", "actor"):
            value = pipeline_state.get(key)
            if value in (None, ""):
                continue
            request_metadata[key] = value

    if not request_metadata:
        return None
    normalized_meta = with_actor_metadata(request_metadata, sender_type="user")
    actor_payload = get_actor_metadata(normalized_meta)
    if not isinstance(actor_payload, dict):
        return None
    if not include_owner and actor_payload.get("kind") == "owner_user":
        return None

    input_mode = _resolve_input_mode(request_metadata=request_metadata, pipeline_state=pipeline_state)
    if input_mode:
        actor_payload = dict(actor_payload)
        actor_payload["input_mode"] = input_mode

    return actor_payload


def build_request_identity_text(
    actor_payload: dict[str, Any] | None,
    *,
    context_label: str | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> str | None:
    """Build XML actor identity tag for request identity injection."""
    return build_actor_identity_xml(
        actor_payload,
        context_label=context_label,
        request_metadata=request_metadata,
    )


def derive_sender_name_from_actor(
    *,
    metadata: dict[str, Any] | None,
    sender_type: str | None = None,
    role: str | None = None,
) -> str | None:
    """Derive displayable sender name for history rows/messages."""
    actor = get_actor_metadata(metadata)
    if not actor:
        return None

    actor_kind = actor.get("kind")
    if actor_kind == "owner_user":
        return None

    sender_role = str(role or "").strip().lower()
    sender_type_norm = str(sender_type or "").strip().lower()
    if actor_kind == "resident_ai":
        if sender_role == "assistant" or sender_type_norm in {"ai", "assistant"}:
            return actor.get("name") or "resident_ai"
        if sender_role == "user" or sender_type_norm == "user":
            return actor.get("name") or "resident_ai"
    if actor_kind == "worker_fact":
        if sender_role == "user" or sender_type_norm == "user":
            return actor.get("name") or "worker_fact"
    if actor_kind == "external_user":
        if sender_role == "user" or sender_type_norm == "user":
            return actor.get("name") or "external_user"
    return actor.get("name")
