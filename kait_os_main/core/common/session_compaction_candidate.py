"""Provider-neutral predictive session-compaction candidate contracts.

A candidate is speculative, process-local, and non-authoritative. This module
owns no database rows, provider request fields, live message mutation, completed
summary provenance, or compaction-boundary publication.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, TypeVar
from uuid import UUID

if TYPE_CHECKING:
    from kait_os_main.schemas.message import Message
else:
    Message = Any

COMPACTION_CANDIDATE_SCHEMA_VERSION = "kait.session_compaction_candidate.v1"
COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION = "kait.session_compaction_summary_prompt.v2"


class CompactionCandidateIdentityError(ValueError):
    """Raised when a stable fail-closed candidate identity cannot be built."""


class CompactionCandidateTransitionError(ValueError):
    """Raised when a candidate lifecycle transition is not permitted."""


class CompactionCandidateRegistrySaturated(RuntimeError):
    """Raised instead of evicting an active candidate singleflight."""


class PredictiveCompactionMode(str, Enum):
    OFF = "off"
    OBSERVE = "observe"
    ACTIVE = "active"


class CompactionCandidateState(str, Enum):
    PENDING = "pending"
    GENERATING = "generating"
    READY = "ready"
    ADOPTING = "adopting"
    ADOPTED = "adopted"
    STALE = "stale"
    CANCELLED = "cancelled"
    FAILED = "failed"


_TERMINAL_CANDIDATE_STATES = frozenset(
    {
        CompactionCandidateState.ADOPTED,
        CompactionCandidateState.STALE,
        CompactionCandidateState.CANCELLED,
        CompactionCandidateState.FAILED,
    }
)
_ALLOWED_CANDIDATE_TRANSITIONS: dict[
    CompactionCandidateState,
    frozenset[CompactionCandidateState],
] = {
    CompactionCandidateState.PENDING: frozenset(
        {
            CompactionCandidateState.GENERATING,
            CompactionCandidateState.STALE,
            CompactionCandidateState.CANCELLED,
            CompactionCandidateState.FAILED,
        }
    ),
    CompactionCandidateState.GENERATING: frozenset(
        {
            CompactionCandidateState.READY,
            CompactionCandidateState.STALE,
            CompactionCandidateState.CANCELLED,
            CompactionCandidateState.FAILED,
        }
    ),
    CompactionCandidateState.READY: frozenset(
        {
            CompactionCandidateState.ADOPTING,
            CompactionCandidateState.STALE,
            CompactionCandidateState.CANCELLED,
            CompactionCandidateState.FAILED,
        }
    ),
    CompactionCandidateState.ADOPTING: frozenset(
        {
            CompactionCandidateState.ADOPTED,
            CompactionCandidateState.STALE,
            CompactionCandidateState.CANCELLED,
            CompactionCandidateState.FAILED,
        }
    ),
    CompactionCandidateState.ADOPTED: frozenset(),
    CompactionCandidateState.STALE: frozenset(),
    CompactionCandidateState.CANCELLED: frozenset(),
    CompactionCandidateState.FAILED: frozenset(),
}


def _normalize_required_identity(value: Any, *, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise CompactionCandidateIdentityError(f"{field} is required")
    return normalized


def _normalize_optional_identity(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _canonicalize_candidate_value(
    value: Any,
    *,
    path: str = "$",
    active: set[int] | None = None,
) -> Any:
    """Normalize identity inputs without lossy ``str(object)`` fallbacks."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CompactionCandidateIdentityError(f"non-finite number at {path}")
        return value
    if isinstance(value, UUID):
        return {"$uuid": str(value)}
    if isinstance(value, datetime):
        normalized = value
        if normalized.tzinfo is not None:
            normalized = normalized.astimezone(timezone.utc)
        return {"$datetime": normalized.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, time):
        return {"$time": value.isoformat()}
    if isinstance(value, bytes):
        return {"$bytes_b64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (bytearray, memoryview)):
        return {"$bytes_b64": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, Enum):
        return _canonicalize_candidate_value(value.value, path=path, active=active)
    # Importing ``kait_os_main.schemas.message`` at module load executes the
    # broad schemas package facade.  ``session_compaction_config`` imports this
    # module while ProcessorType discovery can be in flight, so the eager import
    # formed a config -> candidate -> schemas -> processor registry -> config
    # cycle.  Resolve the concrete class only when canonicalizing a runtime
    # message, after module initialization has completed.
    from kait_os_main.schemas.message import Message as RuntimeMessage

    if isinstance(value, RuntimeMessage):
        return _canonicalize_candidate_value(
            value.to_dict(include_internal_metadata=True),
            path=path,
            active=active,
        )

    if active is None:
        active = set()
    value_id = id(value)
    if value_id in active:
        raise CompactionCandidateIdentityError(f"cyclic identity input at {path}")
    next_active = {*active, value_id}

    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CompactionCandidateIdentityError(
                    f"non-string mapping key at {path}: {type(key).__name__}"
                )
            normalized[key] = _canonicalize_candidate_value(
                item,
                path=f"{path}.{key}",
                active=next_active,
            )
        return normalized
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize_candidate_value(
                item,
                path=f"{path}[{index}]",
                active=next_active,
            )
            for index, item in enumerate(value)
        ]
    if isinstance(value, (set, frozenset)):
        normalized_items = [
            _canonicalize_candidate_value(item, path=f"{path}[]", active=next_active)
            for item in value
        ]
        return sorted(
            normalized_items,
            key=lambda item: json.dumps(
                item,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _canonicalize_candidate_value(
                getattr(value, field.name),
                path=f"{path}.{field.name}",
                active=next_active,
            )
            for field in dataclasses.fields(value)
        }
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _canonicalize_candidate_value(
            model_dump(mode="python"),
            path=path,
            active=next_active,
        )

    raise CompactionCandidateIdentityError(
        f"unsupported identity input at {path}: {type(value).__name__}"
    )


def canonical_compaction_candidate_bytes(value: Any) -> bytes:
    normalized = _canonicalize_candidate_value(value)
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def digest_compaction_candidate_value(value: Any) -> str:
    return hashlib.sha256(canonical_compaction_candidate_bytes(value)).hexdigest()



def _candidate_payload_json_default(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        normalized = value
        if normalized.tzinfo is not None:
            normalized = normalized.astimezone(timezone.utc)
        return normalized.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    raise TypeError(f"unsupported candidate payload value: {type(value).__name__}")


def serialize_compaction_candidate_payload(value: Any) -> bytes:
    """Freeze a JSON materialization payload without retaining mutable owners."""

    try:
        return json.dumps(
            value,
            default=_candidate_payload_json_default,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise CompactionCandidateIdentityError(
            f"candidate materialization payload is not serializable: {type(exc).__name__}"
        ) from exc


def deserialize_compaction_candidate_payload(payload: bytes | None) -> Any:
    if payload is None:
        return None
    if not isinstance(payload, bytes) or not payload:
        raise CompactionCandidateIdentityError("candidate payload must be non-empty bytes")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompactionCandidateIdentityError("candidate payload is invalid JSON") from exc


def build_compaction_source_prompt_digest(messages: Sequence[Message]) -> str:
    """Digest the exact provider-neutral summary source sequence in order."""

    return digest_compaction_candidate_value(tuple(messages))


def build_compaction_source_message_digests(
    messages: Sequence[Message],
) -> tuple[str, ...]:
    """Digest each ordered source message so a later tail may extend the base cut."""

    return tuple(digest_compaction_candidate_value(message) for message in messages)


@dataclass(frozen=True, slots=True)
class CompactionSourceCut:
    session_id: str
    ai_instance_id: str
    execution_id: str
    process_generation: str
    prompt_digest: str
    cutoff_message_order: int
    source_message_count: int
    turn_id: str | None = None
    boundary_snapshot_id: str | None = None
    boundary_signature: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "session_id",
            _normalize_required_identity(self.session_id, field="session_id"),
        )
        object.__setattr__(
            self,
            "ai_instance_id",
            _normalize_required_identity(self.ai_instance_id, field="ai_instance_id"),
        )
        object.__setattr__(
            self,
            "execution_id",
            _normalize_required_identity(self.execution_id, field="execution_id"),
        )
        object.__setattr__(
            self,
            "process_generation",
            _normalize_required_identity(
                self.process_generation,
                field="process_generation",
            ),
        )
        normalized_digest = _normalize_required_identity(
            self.prompt_digest,
            field="prompt_digest",
        ).lower()
        if len(normalized_digest) != 64 or any(
            character not in "0123456789abcdef" for character in normalized_digest
        ):
            raise CompactionCandidateIdentityError("prompt_digest must be sha256 hex")
        object.__setattr__(self, "prompt_digest", normalized_digest)
        if isinstance(self.cutoff_message_order, bool) or self.cutoff_message_order < 0:
            raise CompactionCandidateIdentityError(
                "cutoff_message_order must be a non-negative integer"
            )
        if isinstance(self.source_message_count, bool) or self.source_message_count <= 0:
            raise CompactionCandidateIdentityError(
                "source_message_count must be a positive integer"
            )
        object.__setattr__(self, "turn_id", _normalize_optional_identity(self.turn_id))
        object.__setattr__(
            self,
            "boundary_snapshot_id",
            _normalize_optional_identity(self.boundary_snapshot_id),
        )
        object.__setattr__(
            self,
            "boundary_signature",
            _normalize_optional_identity(self.boundary_signature),
        )


@dataclass(frozen=True, slots=True)
class CompactionCandidateGenerationFingerprint:
    prompt_schema_version: str
    summary_provider: str
    summary_model: str
    summary_config_digest: str
    invocation_digest: str

    def __post_init__(self) -> None:
        for field_name in (
            "prompt_schema_version",
            "summary_provider",
            "summary_model",
        ):
            object.__setattr__(
                self,
                field_name,
                _normalize_required_identity(getattr(self, field_name), field=field_name),
            )
        for field_name in ("summary_config_digest", "invocation_digest"):
            normalized = _normalize_required_identity(
                getattr(self, field_name),
                field=field_name,
            ).lower()
            if len(normalized) != 64 or any(
                character not in "0123456789abcdef" for character in normalized
            ):
                raise CompactionCandidateIdentityError(f"{field_name} must be sha256 hex")
            object.__setattr__(self, field_name, normalized)


def build_compaction_candidate_generation_fingerprint(
    *,
    summary_provider: str,
    summary_model: str,
    summary_config: Mapping[str, Any],
    invocation_messages: Sequence[Message],
    prompt_schema_version: str = COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
) -> CompactionCandidateGenerationFingerprint:
    return CompactionCandidateGenerationFingerprint(
        prompt_schema_version=prompt_schema_version,
        summary_provider=summary_provider,
        summary_model=summary_model,
        summary_config_digest=digest_compaction_candidate_value(summary_config),
        invocation_digest=build_compaction_source_prompt_digest(invocation_messages),
    )


@dataclass(frozen=True, slots=True)
class CompactionCandidateIdentity:
    candidate_id: str
    source_cut: CompactionSourceCut
    generation: CompactionCandidateGenerationFingerprint
    trigger_class: str
    mode: str
    schema_version: str = COMPACTION_CANDIDATE_SCHEMA_VERSION


def build_compaction_candidate_identity(
    *,
    source_cut: CompactionSourceCut,
    generation: CompactionCandidateGenerationFingerprint,
    trigger_class: str,
    mode: str,
    schema_version: str = COMPACTION_CANDIDATE_SCHEMA_VERSION,
) -> CompactionCandidateIdentity:
    normalized_trigger = _normalize_required_identity(
        trigger_class,
        field="trigger_class",
    ).lower()
    normalized_mode = _normalize_required_identity(mode, field="mode").lower()
    normalized_schema = _normalize_required_identity(
        schema_version,
        field="schema_version",
    )
    payload = {
        "schema_version": normalized_schema,
        "source_cut": source_cut,
        "generation": generation,
        "trigger_class": normalized_trigger,
        "mode": normalized_mode,
    }
    return CompactionCandidateIdentity(
        candidate_id=digest_compaction_candidate_value(payload),
        source_cut=source_cut,
        generation=generation,
        trigger_class=normalized_trigger,
        mode=normalized_mode,
        schema_version=normalized_schema,
    )


@dataclass(frozen=True, slots=True)
class CompactionCandidateMaterialization:
    """Immutable non-authoritative inputs needed after candidate freshness validation."""

    original_user_prompt: str | None = None
    origin_request_payload: bytes | None = None
    preserved_state_payload: bytes | None = None
    board_projection_descriptor_payloads: tuple[bytes, ...] = ()
    active_prompt_compaction_count: int | None = None

    def __post_init__(self) -> None:
        normalized_prompt = str(self.original_user_prompt or "").strip() or None
        object.__setattr__(self, "original_user_prompt", normalized_prompt)
        for field_name in ("origin_request_payload", "preserved_state_payload"):
            payload = getattr(self, field_name)
            if payload is not None:
                deserialize_compaction_candidate_payload(payload)
        normalized_descriptors = tuple(self.board_projection_descriptor_payloads or ())
        for payload in normalized_descriptors:
            deserialize_compaction_candidate_payload(payload)
        object.__setattr__(
            self,
            "board_projection_descriptor_payloads",
            normalized_descriptors,
        )
        if self.active_prompt_compaction_count is not None and (
            isinstance(self.active_prompt_compaction_count, bool)
            or self.active_prompt_compaction_count <= 0
        ):
            raise ValueError(
                "active_prompt_compaction_count must be positive when present"
            )


def build_compaction_candidate_materialization(
    *,
    original_user_prompt: str | None,
    origin_request: Any | None,
    preserved_state: Mapping[str, Any] | None,
    board_projection_descriptors: Sequence[Any] = (),
    active_prompt_compaction_count: int | None = None,
) -> CompactionCandidateMaterialization:
    return CompactionCandidateMaterialization(
        original_user_prompt=original_user_prompt,
        origin_request_payload=(
            serialize_compaction_candidate_payload(origin_request)
            if origin_request is not None
            else None
        ),
        preserved_state_payload=(
            serialize_compaction_candidate_payload(preserved_state)
            if preserved_state is not None
            else None
        ),
        board_projection_descriptor_payloads=tuple(
            serialize_compaction_candidate_payload(descriptor)
            for descriptor in board_projection_descriptors
        ),
        active_prompt_compaction_count=active_prompt_compaction_count,
    )


@dataclass(frozen=True, slots=True)
class CompactionCandidate:
    """A ready speculative summary result with no completed-boundary authority."""

    identity: CompactionCandidateIdentity
    summary_text: str
    created_at: datetime
    compacted_prompt_messages: int
    source_message_digests: tuple[str, ...]
    materialization: CompactionCandidateMaterialization = CompactionCandidateMaterialization()
    target_prompt_budget: int | None = None

    def __post_init__(self) -> None:
        normalized_summary = str(self.summary_text or "").strip()
        if not normalized_summary:
            raise ValueError("summary_text is required")
        object.__setattr__(self, "summary_text", normalized_summary)
        normalized_created_at = self.created_at
        if normalized_created_at.tzinfo is None:
            normalized_created_at = normalized_created_at.replace(tzinfo=timezone.utc)
        object.__setattr__(
            self,
            "created_at",
            normalized_created_at.astimezone(timezone.utc),
        )
        if (
            isinstance(self.compacted_prompt_messages, bool)
            or self.compacted_prompt_messages <= 0
        ):
            raise ValueError("compacted_prompt_messages must be positive")

        normalized_source_digests = tuple(self.source_message_digests or ())
        if len(normalized_source_digests) != self.compacted_prompt_messages:
            raise ValueError(
                "source_message_digests must match compacted_prompt_messages"
            )
        for digest in normalized_source_digests:
            normalized = str(digest or "").strip().lower()
            if len(normalized) != 64 or any(
                character not in "0123456789abcdef" for character in normalized
            ):
                raise ValueError("source_message_digests must contain sha256 hex")
        object.__setattr__(self, "source_message_digests", normalized_source_digests)
        if self.target_prompt_budget is not None and (
            isinstance(self.target_prompt_budget, bool)
            or self.target_prompt_budget <= 0
        ):
            raise ValueError("target_prompt_budget must be positive when present")


def compaction_candidate_matches_source_prefix(
    candidate: CompactionCandidate,
    messages: Sequence[Message],
) -> bool:
    """Return true only when ``messages`` preserve the candidate's exact base prefix.

    The candidate may be followed by a newer tail, but its source count, aggregate
    digest, and every ordered per-message digest must still agree. This helper owns
    no boundary/provenance authority; callers must validate those independently.
    """

    base_count = candidate.identity.source_cut.source_message_count
    if base_count != candidate.compacted_prompt_messages or len(messages) < base_count:
        return False
    base_messages = tuple(messages[:base_count])
    if build_compaction_source_prompt_digest(base_messages) != candidate.identity.source_cut.prompt_digest:
        return False
    return build_compaction_source_message_digests(base_messages) == candidate.source_message_digests


@dataclass(frozen=True, slots=True)
class CompactionCandidateLifecycle:
    candidate_id: str
    state: CompactionCandidateState = CompactionCandidateState.PENDING
    revision: int = 0
    reason: str | None = None

    @property
    def terminal(self) -> bool:
        return self.state in _TERMINAL_CANDIDATE_STATES


def transition_compaction_candidate(
    lifecycle: CompactionCandidateLifecycle,
    target: CompactionCandidateState,
    *,
    reason: str | None = None,
) -> CompactionCandidateLifecycle:
    if target == lifecycle.state:
        return lifecycle
    if target not in _ALLOWED_CANDIDATE_TRANSITIONS[lifecycle.state]:
        raise CompactionCandidateTransitionError(
            f"invalid compaction candidate transition: {lifecycle.state.value}->{target.value}"
        )
    normalized_reason = _normalize_optional_identity(reason)
    if target in {
        CompactionCandidateState.STALE,
        CompactionCandidateState.CANCELLED,
        CompactionCandidateState.FAILED,
    } and normalized_reason is None:
        raise CompactionCandidateTransitionError(
            f"reason is required for terminal state {target.value}"
        )
    return CompactionCandidateLifecycle(
        candidate_id=lifecycle.candidate_id,
        state=target,
        revision=lifecycle.revision + 1,
        reason=normalized_reason,
    )


@dataclass(frozen=True, slots=True)
class PredictiveCompactionEconomics:
    """Comparable normalized cost/value units supplied by a calibrated caller."""

    trigger_probability: float
    baseline_trigger_cost_units: float
    candidate_build_cost_units: float
    tail_finalize_cost_units: float
    latency_value_if_hit_units: float

    @property
    def expected_utility_units(self) -> float:
        probability = min(max(float(self.trigger_probability), 0.0), 1.0)
        return (
            probability
            * (
                float(self.baseline_trigger_cost_units)
                - float(self.tail_finalize_cost_units)
                + float(self.latency_value_if_hit_units)
            )
            - float(self.candidate_build_cost_units)
        )


@dataclass(frozen=True, slots=True)
class PredictiveCompactionPolicy:
    mode: PredictiveCompactionMode = PredictiveCompactionMode.OFF
    soft_threshold_ratio: float = 0.85
    readiness_horizon_ratio: float = 1.0
    minimum_trigger_probability: float = 0.8
    minimum_expected_utility_units: float = 0.0


@dataclass(frozen=True, slots=True)
class PredictiveCompactionDecision:
    should_prepare: bool
    eligible: bool
    reason: str
    current_prompt_tokens: int
    soft_threshold_tokens: int | None
    hard_threshold_tokens: int | None
    predicted_tokens_at_ready: int | None
    expected_utility_units: float | None


def evaluate_predictive_compaction_candidate(
    *,
    policy: PredictiveCompactionPolicy,
    current_prompt_tokens: int,
    hard_threshold_tokens: int | None,
    recent_growth_tokens_per_second: float | None,
    expected_generation_latency_ms: float | None,
    economics: PredictiveCompactionEconomics | None,
) -> PredictiveCompactionDecision:
    """Fail closed unless threshold prediction and calibrated utility are positive."""

    hard_threshold = (
        int(hard_threshold_tokens)
        if isinstance(hard_threshold_tokens, int)
        and not isinstance(hard_threshold_tokens, bool)
        and hard_threshold_tokens > 0
        else None
    )
    current_tokens = max(int(current_prompt_tokens), 0)

    def decision(
        *,
        eligible: bool,
        reason: str,
        soft_threshold: int | None = None,
        predicted: int | None = None,
        utility: float | None = None,
    ) -> PredictiveCompactionDecision:
        return PredictiveCompactionDecision(
            should_prepare=eligible and policy.mode == PredictiveCompactionMode.ACTIVE,
            eligible=eligible,
            reason=(
                "observe:" + reason
                if eligible and policy.mode == PredictiveCompactionMode.OBSERVE
                else reason
            ),
            current_prompt_tokens=current_tokens,
            soft_threshold_tokens=soft_threshold,
            hard_threshold_tokens=hard_threshold,
            predicted_tokens_at_ready=predicted,
            expected_utility_units=utility,
        )

    if policy.mode == PredictiveCompactionMode.OFF:
        return decision(eligible=False, reason="disabled")
    if hard_threshold is None:
        return decision(eligible=False, reason="hard_threshold_unavailable")
    if current_tokens >= hard_threshold:
        return decision(eligible=False, reason="hard_threshold_already_reached")
    if not 0 < policy.soft_threshold_ratio < 1:
        return decision(eligible=False, reason="invalid_soft_threshold_ratio")
    soft_threshold = max(int(hard_threshold * policy.soft_threshold_ratio), 1)
    if current_tokens < soft_threshold:
        return decision(
            eligible=False,
            reason="below_soft_threshold",
            soft_threshold=soft_threshold,
        )
    if economics is None:
        return decision(
            eligible=False,
            reason="economics_unavailable",
            soft_threshold=soft_threshold,
        )
    probability = float(economics.trigger_probability)
    if not math.isfinite(probability) or probability < policy.minimum_trigger_probability:
        return decision(
            eligible=False,
            reason="trigger_probability_below_minimum",
            soft_threshold=soft_threshold,
            utility=(
                economics.expected_utility_units if math.isfinite(probability) else None
            ),
        )
    if not all(
        math.isfinite(float(value)) and float(value) >= 0
        for value in (
            economics.baseline_trigger_cost_units,
            economics.candidate_build_cost_units,
            economics.tail_finalize_cost_units,
            economics.latency_value_if_hit_units,
        )
    ):
        return decision(
            eligible=False,
            reason="invalid_economics",
            soft_threshold=soft_threshold,
        )
    utility = economics.expected_utility_units
    if not math.isfinite(utility) or utility <= policy.minimum_expected_utility_units:
        return decision(
            eligible=False,
            reason="expected_utility_not_positive",
            soft_threshold=soft_threshold,
            utility=utility if math.isfinite(utility) else None,
        )
    growth = float(recent_growth_tokens_per_second or 0.0)
    latency_ms = float(expected_generation_latency_ms or 0.0)
    if (
        not math.isfinite(growth)
        or growth <= 0
        or not math.isfinite(latency_ms)
        or latency_ms <= 0
    ):
        return decision(
            eligible=False,
            reason="growth_prediction_unavailable",
            soft_threshold=soft_threshold,
            utility=utility,
        )
    predicted = current_tokens + max(
        int(growth * (latency_ms / 1000.0) * policy.readiness_horizon_ratio),
        0,
    )
    if predicted < hard_threshold:
        return decision(
            eligible=False,
            reason="threshold_not_predicted_within_readiness_horizon",
            soft_threshold=soft_threshold,
            predicted=predicted,
            utility=utility,
        )
    return decision(
        eligible=True,
        reason="positive_utility_threshold_predicted",
        soft_threshold=soft_threshold,
        predicted=predicted,
        utility=utility,
    )


@dataclass(frozen=True, slots=True)
class CompactionSingleflightKey:
    execution_id: str
    process_generation: str
    session_id: str
    ai_instance_id: str
    source_prompt_digest: str
    generation_digest: str
    mode: str
    trigger_class: str

    def __post_init__(self) -> None:
        for field_name in (
            "execution_id",
            "process_generation",
            "session_id",
            "ai_instance_id",
            "mode",
            "trigger_class",
        ):
            object.__setattr__(
                self,
                field_name,
                _normalize_required_identity(getattr(self, field_name), field=field_name),
            )
        for field_name in ("source_prompt_digest", "generation_digest"):
            normalized = _normalize_required_identity(
                getattr(self, field_name),
                field=field_name,
            ).lower()
            if len(normalized) != 64 or any(
                character not in "0123456789abcdef" for character in normalized
            ):
                raise CompactionCandidateIdentityError(f"{field_name} must be sha256 hex")
            object.__setattr__(self, field_name, normalized)


CandidateT = TypeVar("CandidateT")


@dataclass(slots=True)
class _CandidateFlight(Generic[CandidateT]):
    task: asyncio.Task[CandidateT | None]
    waiters: int = 0


def _consume_candidate_task_result(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):
        return


class SessionCompactionCandidateRegistry(Generic[CandidateT]):
    """Bounded process-local exact-key singleflight for speculative preparation."""

    def __init__(self, *, max_entries: int = 8) -> None:
        if isinstance(max_entries, bool) or max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._max_entries = int(max_entries)
        self._lock = asyncio.Lock()
        self._flights: dict[CompactionSingleflightKey, _CandidateFlight[CandidateT]] = {}

    @property
    def active_count(self) -> int:
        return len(self._flights)

    async def get_or_prepare(
        self,
        key: CompactionSingleflightKey,
        factory: Callable[[], Awaitable[CandidateT | None]],
    ) -> CandidateT | None:
        async with self._lock:
            flight = self._flights.get(key)
            if flight is None:
                done_keys = [
                    existing_key
                    for existing_key, existing in self._flights.items()
                    if existing.task.done() and existing.waiters == 0
                ]
                for done_key in done_keys:
                    self._flights.pop(done_key, None)
                if len(self._flights) >= self._max_entries:
                    raise CompactionCandidateRegistrySaturated(
                        "predictive compaction candidate registry saturated"
                    )
                task = asyncio.create_task(factory())
                task.add_done_callback(_consume_candidate_task_result)
                flight = _CandidateFlight(task=task)
                self._flights[key] = flight
            flight.waiters += 1

        try:
            return await asyncio.shield(flight.task)
        finally:
            async with self._lock:
                flight.waiters = max(flight.waiters - 1, 0)
                current = self._flights.get(key)
                if current is flight and flight.waiters == 0:
                    if not flight.task.done():
                        flight.task.cancel()
                    self._flights.pop(key, None)

    async def invalidate(self, key: CompactionSingleflightKey) -> bool:
        async with self._lock:
            flight = self._flights.pop(key, None)
            if flight is None:
                return False
            if not flight.task.done():
                flight.task.cancel()
            return True

    async def cancel_execution(
        self,
        *,
        execution_id: str,
        process_generation: str | None = None,
    ) -> int:
        normalized_execution = _normalize_required_identity(
            execution_id,
            field="execution_id",
        )
        normalized_generation = _normalize_optional_identity(process_generation)
        async with self._lock:
            matching_keys = [
                key
                for key in self._flights
                if key.execution_id == normalized_execution
                and (
                    normalized_generation is None
                    or key.process_generation == normalized_generation
                )
            ]
            for key in matching_keys:
                flight = self._flights.pop(key)
                if not flight.task.done():
                    flight.task.cancel()
            return len(matching_keys)


__all__ = [
    "COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION",
    "COMPACTION_CANDIDATE_SCHEMA_VERSION",
    "CompactionCandidate",
    "CompactionCandidateGenerationFingerprint",
    "CompactionCandidateIdentity",
    "CompactionCandidateIdentityError",
    "CompactionCandidateLifecycle",

    "CompactionCandidateMaterialization",
    "CompactionCandidateRegistrySaturated",
    "CompactionCandidateState",
    "CompactionCandidateTransitionError",
    "CompactionSingleflightKey",
    "CompactionSourceCut",
    "PredictiveCompactionDecision",
    "PredictiveCompactionEconomics",
    "PredictiveCompactionMode",
    "PredictiveCompactionPolicy",
    "SessionCompactionCandidateRegistry",
    "build_compaction_candidate_generation_fingerprint",
    "build_compaction_candidate_identity",

    "build_compaction_candidate_materialization",
    "build_compaction_source_prompt_digest",
    "build_compaction_source_message_digests",
    "canonical_compaction_candidate_bytes",
    "compaction_candidate_matches_source_prefix",
    "digest_compaction_candidate_value",

    "deserialize_compaction_candidate_payload",
    "evaluate_predictive_compaction_candidate",
    "serialize_compaction_candidate_payload",
    "transition_compaction_candidate",
]
