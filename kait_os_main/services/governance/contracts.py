from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

GovernanceMode = Literal["supervisor"]
GovernanceAction = Literal["noop", "inject"]
GovernanceTrigger = Literal["post_turn_completed"]

MODE_SUPERVISOR = "supervisor"
ACTION_NOOP = "noop"
ACTION_INJECT = "inject"
TRIGGER_POST_TURN_COMPLETED = "post_turn_completed"
SOURCE_SESSION_SUPERVISION = "session_supervision"
ACTOR_ORIGIN_SUPERVISOR_INJECTION = "supervisor_injection"


@dataclass(frozen=True)
class ParsedDecisionResult:
    action: str
    message: Any | None = None
    confidence: float | None = None
    reason: str | None = None
    target_ai_id: UUID | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    raw_output: Any | None = None
    error_info: dict[str, Any] | None = None

    @property
    def is_inject(self) -> bool:
        return self.action == ACTION_INJECT

    @property
    def is_noop(self) -> bool:
        return self.action == ACTION_NOOP


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def build_supervisor_actor_metadata(
    *,
    supervisor_ai_id: UUID | str,
    supervisor_name: str | None = None,
) -> dict[str, Any]:
    actor: dict[str, Any] = {
        "kind": "resident_ai",
        "origin": ACTOR_ORIGIN_SUPERVISOR_INJECTION,
        "id": str(supervisor_ai_id),
    }
    if supervisor_name:
        actor["name"] = supervisor_name
    return actor


def build_inject_turn_metadata(
    *,
    policy_id: UUID | str,
    decision_id: UUID | str,
    supervisor_ai_id: UUID | str,
    target_ai_id: UUID | str,
    cycle_index: int,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    supervisor_name: str | None = None,
) -> dict[str, Any]:
    supervision: dict[str, Any] = {
        "mode_id": MODE_SUPERVISOR,
        "policy_id": str(policy_id),
        "decision_id": str(decision_id),
        "supervisor_ai_id": str(supervisor_ai_id),
        "target_ai_id": str(target_ai_id),
        "cycle_index": int(cycle_index),
    }
    if reviewed_turn_id:
        supervision["reviewed_turn_id"] = reviewed_turn_id
    if reviewed_execution_id:
        supervision["reviewed_execution_id"] = str(reviewed_execution_id)

    return {
        "source": SOURCE_SESSION_SUPERVISION,
        "actor": build_supervisor_actor_metadata(
            supervisor_ai_id=supervisor_ai_id,
            supervisor_name=supervisor_name,
        ),
        "supervision": supervision,
    }


def build_inject_turn_effect_envelope(
    *,
    decision_id: UUID | str,
    session_id: UUID | str,
    target_ai_id: UUID | str,
    message: Any,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    return {
        "effect_type": "inject_turn",
        "decision_id": str(decision_id),
        "mode_id": MODE_SUPERVISOR,
        "session_id": str(session_id),
        "target_ai_instance_id": str(target_ai_id),
        "payload": {
            "ai_instance_id": str(target_ai_id),
            "session_id": str(session_id),
            "user_message": message,
            "metadata": metadata,
        },
    }
