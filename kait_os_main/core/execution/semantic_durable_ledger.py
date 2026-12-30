from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping

from kait_os_main.core.common.events import EventType
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

SEMANTIC_DURABLE_LEDGER_OWNER = "execution_event_journal"

JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS = "assistant_stream_progress"
JOURNAL_EVENT_TYPE_PARTIAL_CONTENT = "partial_content"
# One closed assistant text piece inside a tool loop: the text the model wrote
# before a tool-call batch. It is a semantic boundary fact (not a token), so the
# live-turn re-entry read model can keep text/tool interleaving without any
# per-token journal write.
JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE = "assistant_text_piece"

JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START = "parallel_group_start"
JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL = "parallel_branch_terminal"
JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL = "parallel_group_terminal"
JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED = "terminal_projection_committed"
JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION = (
    "worker_result_consumed_non_projection"
)
WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION = 1

JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD = "goal_publication_held"
JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED = "goal_publication_recovery_failed"
GOAL_PUBLICATION_RECOVERY_FAILED_SCHEMA_VERSION = 1
GOAL_PUBLICATION_HELD_SCHEMA_VERSION = 2
GOAL_PUBLICATION_HELD_PRIVATE_CANDIDATE_FIELD = "candidate"
GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION = "private_held_candidate"
# Upper bound for the private held candidate (the canonical transcript body).
# This is a self-imposed guard, not a storage constraint: the journal payload is
# JSONB and the terminal_projection_committed marker already stores the same
# canonical transcript without a byte cap (14-day max 5.8 MB; journal payloads
# reach ~20 MB).  The hold receipt is the recovery source, so the candidate must
# not be shrunk or dropped.  A 2 MB cap failed long tool-recursive turns
# (97b15bb1: 2.70 MB, 737f3d1e: 2.53 MB) before the hold could commit; 16 MiB
# leaves headroom over the 14-day max canonical transcript (3.27 MB).
MAX_GOAL_PUBLICATION_HELD_CANDIDATE_UTF8_BYTES = 16_777_216
JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED = "canonical_turn_projection_reconciled"
JOURNAL_EVENT_TYPE_WORKER_FACT = "worker_fact"
JOURNAL_EVENT_TYPE_SKILL_INVOKED = "skill_invoked"
JOURNAL_EVENT_TYPE_RUNTIME_CONTINUITY_CHECKPOINT = "runtime_continuity_checkpoint"
JOURNAL_EVENT_TYPE_ACTOR_INPUT_COMMAND = "actor_input_command_committed"


def build_terminal_projection_commit_idempotency_key(
    *,
    execution_id: Any,
    turn_id: Any | None,
) -> str:
    """Return the shared deterministic identity for one terminal projection commit."""
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        raise ValueError("terminal projection commit idempotency requires execution_id")
    normalized_turn_id = str(turn_id or "").strip() or "no-turn"
    return (
        "conversation_terminal:terminal_projection_committed:"
        f"{normalized_execution_id}:{normalized_turn_id}"
    )


def build_worker_result_consumed_non_projection_idempotency_key(
    *,
    execution_id: Any,
    turn_id: Any | None,
) -> str:
    """Return the deterministic identity for a consumed worker-result silent close."""
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        raise ValueError("worker result non-projection idempotency requires execution_id")
    normalized_turn_id = str(turn_id or "").strip() or "no-turn"
    return (
        "conversation_terminal:worker_result_consumed_non_projection:"
        f"{normalized_execution_id}:{normalized_turn_id}"
    )



def build_goal_publication_held_idempotency_key(
    *,
    execution_id: Any,
    turn_id: Any | None,
) -> str:
    """Return the deterministic identity for one Goal publication hold."""
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        raise ValueError("goal publication hold idempotency requires execution_id")
    normalized_turn_id = str(turn_id or "").strip() or "no-turn"
    return f"conversation_terminal:goal_publication_held:{normalized_execution_id}:{normalized_turn_id}"


def build_goal_publication_recovery_failed_idempotency_key(
    *,
    source_execution_id: Any,
    continuation_execution_id: Any,
) -> str:
    normalized_source_id = str(source_execution_id or "").strip()
    normalized_continuation_id = str(continuation_execution_id or "").strip()
    if not normalized_source_id or not normalized_continuation_id:
        raise ValueError(
            "goal publication recovery failure idempotency requires source and continuation execution ids"
        )
    return (
        "goal_publication_recovery_failed:"
        f"{normalized_source_id}:{normalized_continuation_id}"
    )


def _serialize_goal_publication_held_transcript(
    canonical_turn_transcript: list[dict[str, Any]],
) -> bytes:
    return safe_json_dumps(
        canonical_turn_transcript,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def build_goal_publication_held_candidate(
    *,
    canonical_turn_transcript: list[dict[str, Any]],
    terminal_kind: str,
    visible_content_present: bool,
) -> dict[str, Any]:
    """Build the bounded private authority retained while publication is held."""
    if not isinstance(canonical_turn_transcript, list):
        raise ValueError("Goal publication held candidate requires a canonical transcript list")
    transcript = clone_json_value(canonical_turn_transcript)
    serialized = _serialize_goal_publication_held_transcript(transcript)
    if len(serialized) > MAX_GOAL_PUBLICATION_HELD_CANDIDATE_UTF8_BYTES:
        raise ValueError(
            "Goal publication held candidate exceeds the durable journal size limit: "
            f"bytes={len(serialized)} limit={MAX_GOAL_PUBLICATION_HELD_CANDIDATE_UTF8_BYTES}"
        )
    return {
        "canonical_turn_transcript": transcript,
        "canonical_transcript_sha256": hashlib.sha256(serialized).hexdigest(),
        "canonical_transcript_utf8_bytes": len(serialized),
        "terminal_kind": str(terminal_kind or "completed").strip().lower() or "completed",
        "visible_content_present": bool(visible_content_present),
    }


def require_valid_goal_publication_held_candidate(value: Any) -> dict[str, Any]:
    """Validate private candidate integrity without projecting its body."""
    if not isinstance(value, Mapping):
        raise ValueError("Goal publication hold receipt is missing its durable candidate")
    transcript = value.get("canonical_turn_transcript")
    if not isinstance(transcript, list):
        raise ValueError("Goal publication held candidate transcript is invalid")
    rebuilt = build_goal_publication_held_candidate(
        canonical_turn_transcript=transcript,
        terminal_kind=str(value.get("terminal_kind") or "completed"),
        visible_content_present=bool(value.get("visible_content_present")),
    )
    if value.get("canonical_transcript_sha256") != rebuilt["canonical_transcript_sha256"]:
        raise ValueError("Goal publication held candidate digest mismatch")
    if value.get("canonical_transcript_utf8_bytes") != rebuilt["canonical_transcript_utf8_bytes"]:
        raise ValueError("Goal publication held candidate byte-size mismatch")
    return rebuilt


def project_goal_publication_held_data_for_public(data: Any) -> dict[str, Any]:
    """Remove the private candidate body while retaining non-secret hold evidence."""
    projected = clone_json_value(data) if isinstance(data, Mapping) else {}
    candidate = projected.pop(GOAL_PUBLICATION_HELD_PRIVATE_CANDIDATE_FIELD, None)
    projected["candidate_present"] = isinstance(candidate, Mapping)
    if isinstance(candidate, Mapping):
        digest = candidate.get("canonical_transcript_sha256")
        byte_count = candidate.get("canonical_transcript_utf8_bytes")
        if isinstance(digest, str) and digest.strip():
            projected["candidate_sha256"] = digest.strip()
        if isinstance(byte_count, int) and byte_count >= 0:
            projected["candidate_utf8_bytes"] = byte_count
    return projected


# Durable login-offer envelopes carry server-side binding fields that must never
# reach a public surface. Both the current owner-neutral names and the legacy
# github_login_* names are listed: the rename must not open a redaction hole.
_LOGIN_OFFER_REDACTED_EVENT_TYPES = frozenset(
    {
        "owner_login_offer_committed",
        "owner_login_offer_evidence_committed",
        "github_login_offer_committed",
        "github_login_offer_evidence_committed",
    }
)


def project_execution_journal_payload_for_public(
    *,
    event_type: Any,
    payload: Any,
) -> dict[str, Any]:
    """Project one durable journal envelope onto public live/catch-up surfaces."""
    projected = clone_json_value(payload) if isinstance(payload, Mapping) else {}
    normalized_event_type = str(getattr(event_type, "value", event_type) or "").strip()
    # Dual naming: the owner-neutral names are written now, the github_login_* names
    # predate the rename. Both must redact, or a new row would publish its binding.
    if normalized_event_type in _LOGIN_OFFER_REDACTED_EVENT_TYPES and isinstance(projected.get("data"), dict):
        for field in ("incarnation", "verification", "owner_epoch"):
            projected["data"].pop(field, None)
    if normalized_event_type != JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD:
        return projected
    projected["data"] = project_goal_publication_held_data_for_public(projected.get("data"))
    return projected


class SemanticDurableCheckpointKind(str, Enum):
    """Meaning-level execution history barriers persisted to ExecutionEventJournal.

    The journal is not a token stream.  Producers should append only semantic
    workflow checkpoints that are useful for refresh/recovery/replay.
    """

    STREAM_SEGMENT = "stream_segment"
    STATE_TRANSITION = "state_transition"
    TOOL_BARRIER = "tool_barrier"

    PARALLEL_BARRIER = "parallel_barrier"
    WORKER_FACT = "worker_fact"
    INPUT_REIGNITION = "input_reignition"
    SENSOR_FACT = "sensor_fact"
    TERMINAL_FACT = "terminal_fact"
    RECOVERY_FACT = "recovery_fact"


@dataclass(frozen=True, slots=True)
class SemanticDurableEventSpec:
    event_type: str
    checkpoint_kind: SemanticDurableCheckpointKind
    description: str
    coalesced_segment: bool = False
    recovery_evidence: bool = True


_SEMANTIC_DURABLE_EVENT_SPECS: Mapping[str, SemanticDurableEventSpec] = MappingProxyType(
    {
        JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS,
            checkpoint_kind=SemanticDurableCheckpointKind.STREAM_SEGMENT,
            description="Coalesced assistant/tool transcript tail safe for refresh/recovery.",
            coalesced_segment=True,
        ),
        JOURNAL_EVENT_TYPE_PARTIAL_CONTENT: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_PARTIAL_CONTENT,
            checkpoint_kind=SemanticDurableCheckpointKind.STREAM_SEGMENT,
            description="Current assistant partial content at a semantic interruption/reignition boundary.",
            coalesced_segment=True,
        ),
        JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
            checkpoint_kind=SemanticDurableCheckpointKind.STREAM_SEGMENT,
            description=(
                "Closed assistant text piece preceding a tool-call batch; identity-keyed "
                "evidence for live-turn re-entry ordering, not a completed-history owner."
            ),
            recovery_evidence=False,
        ),
        "execution_started": SemanticDurableEventSpec(
            event_type="execution_started",
            checkpoint_kind=SemanticDurableCheckpointKind.STATE_TRANSITION,
            description="Execution started state transition fact.",
        ),
        "execution_status_changed": SemanticDurableEventSpec(
            event_type="execution_status_changed",
            checkpoint_kind=SemanticDurableCheckpointKind.STATE_TRANSITION,
            description="Execution status transition fact.",
        ),
        EventType.TOOL_CALL_START.value: SemanticDurableEventSpec(
            event_type=EventType.TOOL_CALL_START.value,
            checkpoint_kind=SemanticDurableCheckpointKind.TOOL_BARRIER,
            description="Durable tool intent/start barrier.",
        ),
        EventType.TOOL_CALL.value: SemanticDurableEventSpec(
            event_type=EventType.TOOL_CALL.value,
            checkpoint_kind=SemanticDurableCheckpointKind.TOOL_BARRIER,
            description="Durable tool dispatch/call barrier.",
        ),
        EventType.TOOL_RESULT.value: SemanticDurableEventSpec(
            event_type=EventType.TOOL_RESULT.value,
            checkpoint_kind=SemanticDurableCheckpointKind.TOOL_BARRIER,
            description="Durable tool result barrier.",
        ),
        "tool_execute_on_client": SemanticDurableEventSpec(
            event_type="tool_execute_on_client",
            checkpoint_kind=SemanticDurableCheckpointKind.TOOL_BARRIER,
            description="Durable client-side tool execution request/result barrier.",
        ),
        "tool_error": SemanticDurableEventSpec(
            event_type="tool_error",
            checkpoint_kind=SemanticDurableCheckpointKind.TOOL_BARRIER,
            description="Durable tool error barrier.",
        ),
        JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START,
            checkpoint_kind=SemanticDurableCheckpointKind.PARALLEL_BARRIER,
            description="Parallel group scheduling barrier before branch launch.",
        ),
        JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL,
            checkpoint_kind=SemanticDurableCheckpointKind.PARALLEL_BARRIER,
            description="Parallel branch terminal fact after branch transaction settlement.",
        ),
        JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL,
            checkpoint_kind=SemanticDurableCheckpointKind.PARALLEL_BARRIER,
            description="Parallel group terminal fact after branch settlement and merge.",
        ),
        JOURNAL_EVENT_TYPE_WORKER_FACT: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_WORKER_FACT,
            checkpoint_kind=SemanticDurableCheckpointKind.WORKER_FACT,
            description="Delegated worker result SSOT fact for parent execution.",
        ),
        EventType.INPUT_INJECTION.value: SemanticDurableEventSpec(
            event_type=EventType.INPUT_INJECTION.value,
            checkpoint_kind=SemanticDurableCheckpointKind.INPUT_REIGNITION,
            description="Consumed steering/input fact at runtime re-entry boundary.",
        ),
        JOURNAL_EVENT_TYPE_SKILL_INVOKED: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_SKILL_INVOKED,
            checkpoint_kind=SemanticDurableCheckpointKind.INPUT_REIGNITION,
            description="Skill invocation fact associated with input/re-entry.",
        ),
        "perception_update": SemanticDurableEventSpec(
            event_type="perception_update",
            checkpoint_kind=SemanticDurableCheckpointKind.SENSOR_FACT,
            description="Context sensor/perception update fact.",
        ),
        JOURNAL_EVENT_TYPE_RUNTIME_CONTINUITY_CHECKPOINT: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_RUNTIME_CONTINUITY_CHECKPOINT,
            checkpoint_kind=SemanticDurableCheckpointKind.RECOVERY_FACT,
            description="Managed restart/shutdown precommit recovery boundary.",
        ),
        JOURNAL_EVENT_TYPE_ACTOR_INPUT_COMMAND: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_ACTOR_INPUT_COMMAND,
            checkpoint_kind=SemanticDurableCheckpointKind.RECOVERY_FACT,
            description="Durable upstream actor-input command awaiting idempotent pending FIFO projection.",
        ),
        JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
            checkpoint_kind=SemanticDurableCheckpointKind.RECOVERY_FACT,
            description="Verified maintenance correction of canonical response projection without lifecycle rewrite.",
        ),
        JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Terminal canonical projection committed for recovery.",
        ),
        JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description=(
                "Terminal-parent worker continuation completed without assistant projection "
                "because manual fetch already consumed the worker result."
            ),
        ),

        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Assistant publication withheld because the session Goal remained active.",
        ),
        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED: SemanticDurableEventSpec(
            event_type=JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED,
            checkpoint_kind=SemanticDurableCheckpointKind.RECOVERY_FACT,
            description=(
                "Owner-visible receipt that a continuation failed before it could recover "
                "a private held assistant publication."
            ),
        ),
        "execution_completed": SemanticDurableEventSpec(
            event_type="execution_completed",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Execution completed terminal fact.",
        ),
        "execution_failed": SemanticDurableEventSpec(
            event_type="execution_failed",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Execution failed terminal fact.",
        ),
        "execution_cancelled": SemanticDurableEventSpec(
            event_type="execution_cancelled",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Execution cancelled/interrupted terminal fact.",
        ),
        "execution_timeout": SemanticDurableEventSpec(
            event_type="execution_timeout",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Execution timeout terminal fact.",
        ),
        "pipeline_interrupted": SemanticDurableEventSpec(
            event_type="pipeline_interrupted",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Pipeline interruption fact used to recover partial truth.",
        ),
        "stream_error_terminalization": SemanticDurableEventSpec(
            event_type="stream_error_terminalization",
            checkpoint_kind=SemanticDurableCheckpointKind.TERMINAL_FACT,
            description="Stream error terminalization fact.",
        ),
    }
)


SEMANTIC_DURABLE_EVENT_TYPES = frozenset(_SEMANTIC_DURABLE_EVENT_SPECS.keys())
SEMANTIC_DURABLE_RECOVERY_EVENT_TYPES = frozenset(
    event_type
    for event_type, spec in _SEMANTIC_DURABLE_EVENT_SPECS.items()
    if spec.recovery_evidence
)


def semantic_durable_event_spec(event_type: Any) -> SemanticDurableEventSpec | None:
    normalized = str(getattr(event_type, "value", event_type) or "").strip()
    if not normalized:
        return None
    return _SEMANTIC_DURABLE_EVENT_SPECS.get(normalized)


def is_semantic_durable_event_type(event_type: Any) -> bool:
    return semantic_durable_event_spec(event_type) is not None


def semantic_checkpoint_kind(event_type: Any) -> str | None:
    spec = semantic_durable_event_spec(event_type)
    return spec.checkpoint_kind.value if spec is not None else None


def semantic_transition_reason_value(reason: Any) -> str | None:
    if reason is None:
        return None
    normalized = str(getattr(reason, "value", reason) or "").strip()
    return normalized or None


def build_semantic_checkpoint_metadata(
    *,
    event_type: Any,
    reason: Any | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Small metadata marker proving a journal row is a semantic checkpoint.

    This intentionally does not include raw stream tokens or provider debug
    payloads.  The event payload itself remains owned by the producing subsystem.
    """

    normalized_event_type = str(getattr(event_type, "value", event_type) or "").strip()
    spec = semantic_durable_event_spec(normalized_event_type)
    metadata: dict[str, Any] = {
        "durable_ledger_owner": SEMANTIC_DURABLE_LEDGER_OWNER,
        "semantic_checkpoint": True,
        "semantic_event_type": normalized_event_type or None,
    }
    if spec is not None:
        metadata["semantic_checkpoint_kind"] = spec.checkpoint_kind.value
        metadata["coalesced_segment"] = bool(spec.coalesced_segment)
    reason_value = semantic_transition_reason_value(reason)
    if reason_value:
        metadata["transition_reason"] = reason_value
    if extra:
        metadata.update(clone_json_value(dict(extra)))
    return metadata


__all__ = [
    "JOURNAL_EVENT_TYPE_ASSISTANT_STREAM_PROGRESS",
    "JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE",
    "JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED",

    "GOAL_PUBLICATION_HELD_PRIVATE_CANDIDATE_FIELD",
    "GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION",
    "GOAL_PUBLICATION_HELD_SCHEMA_VERSION",
    "GOAL_PUBLICATION_RECOVERY_FAILED_SCHEMA_VERSION",
    "JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD",
    "JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED",
    "JOURNAL_EVENT_TYPE_PARTIAL_CONTENT",

    "JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL",
    "JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START",
    "JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL",
    "JOURNAL_EVENT_TYPE_RUNTIME_CONTINUITY_CHECKPOINT",
    "JOURNAL_EVENT_TYPE_SKILL_INVOKED",
    "JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED",
    "JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION",
    "JOURNAL_EVENT_TYPE_WORKER_FACT",
    "SEMANTIC_DURABLE_EVENT_TYPES",
    "SEMANTIC_DURABLE_LEDGER_OWNER",
    "SEMANTIC_DURABLE_RECOVERY_EVENT_TYPES",
    "SemanticDurableCheckpointKind",
    "SemanticDurableEventSpec",
    "WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION",

    "build_goal_publication_held_candidate",
    "build_goal_publication_held_idempotency_key",
    "build_goal_publication_recovery_failed_idempotency_key",
    "build_terminal_projection_commit_idempotency_key",
    "build_worker_result_consumed_non_projection_idempotency_key",
    "build_semantic_checkpoint_metadata",
    "is_semantic_durable_event_type",
    "project_execution_journal_payload_for_public",
    "project_goal_publication_held_data_for_public",
    "require_valid_goal_publication_held_candidate",
    "semantic_checkpoint_kind",
    "semantic_durable_event_spec",
    "semantic_transition_reason_value",
]
