from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.core.common.content import UniversalContent, extract_text

GovernanceModeId = Literal["supervisor"]
GovernanceScopeType = Literal["session"]
GovernanceAction = Literal["noop", "inject"]
GovernanceDecisionStatus = Literal["decided", "applied", "skipped", "failed"]
GovernanceTriggerType = Literal["post_turn_completed"]

DEFAULT_CONTEXT_CONFIG: dict[str, Any] = {
    "mode": "last_turn_plus_session_window",
    "history_message_limit": 12,
    "max_context_tokens": 12000,
}
DEFAULT_DECISION_CONFIG: dict[str, Any] = {
    "allowed_actions": ["noop", "inject"],
    "default_on_error": "noop",
    "min_confidence_for_inject": 0.55,
}
DEFAULT_GUARD_CONFIG: dict[str, Any] = {
    "max_cycles_per_owner_turn": 3,
    "max_consecutive_injections": 3,
    "stop_on_owner_input": True,
    "stop_on_repeated_message": True,
}


def _normalize_config(value: dict[str, Any] | None, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict(defaults or {})
    if isinstance(value, dict):
        merged.update(value)
    return merged


def _has_universal_content(value: UniversalContent | None) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return len(value) > 0 and bool(extract_text(value).strip() or value)
    return bool(value)


class GovernanceModeAssignmentCreate(BaseModel):
    scope_type: GovernanceScopeType = "session"
    scope_id: UUID
    mode_id: GovernanceModeId = "supervisor"
    enabled: bool = True
    target_config: dict[str, Any]
    actor_config: dict[str, Any]
    context_config: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_CONTEXT_CONFIG))
    decision_config: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_DECISION_CONFIG))
    guard_config: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_GUARD_CONFIG))

    model_config = ConfigDict(extra="forbid")

    @field_validator("target_config")
    @classmethod
    def validate_target_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("target_config must be an object")
        if value.get("mode", "selected") != "selected":
            raise ValueError("MVP supports target_config.mode='selected' only")
        ai_ids = value.get("ai_instance_ids")
        if not isinstance(ai_ids, list) or len(ai_ids) != 1:
            raise ValueError("MVP requires exactly one target ai_instance_id")
        return dict(value)

    @field_validator("actor_config")
    @classmethod
    def validate_actor_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("actor_config must be an object")
        if value.get("mode", "selected") != "selected":
            raise ValueError("MVP supports actor_config.mode='selected' only")
        ai_ids = value.get("ai_instance_ids")
        if not isinstance(ai_ids, list) or len(ai_ids) != 1:
            raise ValueError("MVP requires exactly one supervisor ai_instance_id")
        max_count = value.get("max_count", 1)
        if int(max_count) != 1:
            raise ValueError("MVP supports max_count=1 only")
        return dict(value)

    @field_validator("context_config")
    @classmethod
    def validate_context_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _normalize_config(value, DEFAULT_CONTEXT_CONFIG)

    @field_validator("decision_config")
    @classmethod
    def validate_decision_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        config = _normalize_config(value, DEFAULT_DECISION_CONFIG)
        allowed_actions = config.get("allowed_actions")
        if not isinstance(allowed_actions, list) or not set(allowed_actions).issubset({"noop", "inject"}):
            raise ValueError("MVP allowed_actions must be a subset of ['noop', 'inject']")
        threshold = float(config.get("min_confidence_for_inject", 0.55))
        config["min_confidence_for_inject"] = min(1.0, max(0.0, threshold))
        return config

    @field_validator("guard_config")
    @classmethod
    def validate_guard_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        config = _normalize_config(value, DEFAULT_GUARD_CONFIG)
        for key in ("max_cycles_per_owner_turn", "max_consecutive_injections"):
            config[key] = max(1, int(config.get(key, DEFAULT_GUARD_CONFIG[key])))
        return config


class GovernanceModeAssignmentUpdate(BaseModel):
    enabled: bool | None = None
    target_config: dict[str, Any] | None = None
    actor_config: dict[str, Any] | None = None
    context_config: dict[str, Any] | None = None
    decision_config: dict[str, Any] | None = None
    guard_config: dict[str, Any] | None = None

    model_config = ConfigDict(extra="forbid")


class GovernanceModeAssignmentRecord(BaseModel):
    assignment_id: UUID
    user_id: UUID
    scope_type: str
    scope_id: UUID
    mode_id: str
    enabled: bool
    target_config: dict[str, Any]
    actor_config: dict[str, Any]
    context_config: dict[str, Any]
    decision_config: dict[str, Any]
    guard_config: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("assignment_id", "user_id", "scope_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class SupervisorDecision(BaseModel):
    action: GovernanceAction
    confidence: float | None = None
    reason: str | None = None
    target_ai_id: UUID | None = None
    message: UniversalContent | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="allow")

    @field_validator("confidence")
    @classmethod
    def validate_confidence(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return min(1.0, max(0.0, float(value)))

    @model_validator(mode="after")
    def validate_action_payload(self) -> "SupervisorDecision":
        if self.action == "inject" and not _has_universal_content(self.message):
            raise ValueError("inject decision requires non-empty message")
        if self.action == "noop":
            self.message = None
        return self


class GovernanceModeDecisionCreate(BaseModel):
    decision_id: UUID | None = None
    assignment_id: UUID
    user_id: UUID
    session_id: UUID
    mode_id: GovernanceModeId = "supervisor"
    target_ai_instance_id: UUID
    mode_ai_instance_id: UUID
    trigger_type: GovernanceTriggerType = "post_turn_completed"
    trigger_ref: dict[str, Any] = Field(default_factory=dict)
    action: GovernanceAction
    confidence: float | None = None
    reason: str | None = None
    message_payload: UniversalContent | None = None
    cycle_index: int = 0
    status: GovernanceDecisionStatus = "decided"
    raw_output: dict[str, Any] | list[Any] | str | None = None
    error_info: dict[str, Any] | None = None

    model_config = ConfigDict(extra="forbid")


class GovernanceModeDecisionRecord(GovernanceModeDecisionCreate):
    decision_id: UUID
    created_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer(
        "decision_id",
        "assignment_id",
        "user_id",
        "session_id",
        "target_ai_instance_id",
        "mode_ai_instance_id",
        when_used="json",
    )
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)

class GovernanceSessionAssignmentUpsertRequest(BaseModel):
    enabled: bool = True
    supervisor_ai_instance_id: UUID | None = None
    context_config: dict[str, Any] | None = None
    decision_config: dict[str, Any] | None = None
    guard_config: dict[str, Any] | None = None

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def validate_supervisor_requirement(self) -> "GovernanceSessionAssignmentUpsertRequest":
        if self.enabled and self.supervisor_ai_instance_id is None:
            raise ValueError("enabled governance requires supervisor_ai_instance_id")
        return self


class GovernanceSessionRuntimeStatus(BaseModel):
    governance_bundle_enabled: bool
    evaluator_enabled: bool
    audit_enabled: bool
    synthetic_turn_enabled: bool


class GovernanceSessionAssignmentResponse(BaseModel):
    session_id: UUID
    target_ai_instance_id: UUID
    assignment: GovernanceModeAssignmentRecord | None = None
    recent_decisions: list[GovernanceModeDecisionRecord] = Field(default_factory=list)
    runtime_status: GovernanceSessionRuntimeStatus

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("session_id", "target_ai_instance_id", when_used="json")
    def _serialize_response_uuid(self, value: UUID) -> str:
        return str(value)
