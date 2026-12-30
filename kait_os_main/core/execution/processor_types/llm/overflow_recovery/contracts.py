"""Borrowed data and explicit outcomes for one provider-overflow phase."""
from __future__ import annotations
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Literal, Protocol
from kait_os_main.schemas.message import Message
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError


@dataclass(frozen=True)
class ProviderOverflowRequest:
    exc: Exception
    emitted_any_event: bool
    provider: str
    current_llm: object
    current_model_name: str
    current_processor_config: dict[str, object]
    recovery_mode: str
    recovery_mode_label: str
    max_retry_on_overflow: int
    iteration: int
    input_limit: int | None
    snapshot_total_tokens: int | None
    processor_name: str
    session_id_str: str | None
    execution_id: object
    turn_id: object
    streaming_enabled: bool
    delegated_tail_reserve: int = 0


@dataclass
class OverflowPromptState:
    call_messages: list[Message]
    prompt_budget: int | None
    prompt_snapshot: dict[str, object]
    retry_count: int
    exit: Literal["pending", "retry_provider", "stop", "propagate"] = "pending"


@dataclass(frozen=True)
class OverflowHistory:
    canonical: list[Message]
    current_turn: list[Message] | None
    cache: dict[str, object] | None
    recovery_state: dict[str, object]


class OverflowSnapshotBuilder(Protocol):
    def __call__(
        self, current_prompt_budget: int | None, current_input_limit: int | None = None,
        *, snapshot_messages: list[Message],
    ) -> Awaitable[dict[str, object]]: ...


class CompactionTerminalMaterializer(Protocol):
    def __call__(
        self, error: CompactionSummaryGenerationError | CompactionAdoptionError, *,
        terminal_provider: str | None = None, terminal_model_name: str | None = None,
        terminal_prompt_budget: int | None = None,
    ) -> Awaitable[list[object] | None]: ...


@dataclass(frozen=True)
class AdmittedPreCallCompaction:
    session_uuid: UUID
    ai_instance_uuid: UUID
    db_session: AsyncSession | None
    projected_messages: list[Message]
    active_boundary_signature: tuple[str, int] | None
    llm: object
    execution_id: object
    turn_id: object
    predictive_candidate_generation: str | None
    predictive_tool_binding_signature: object
    model_name: str
    provider: str
    iteration: int
    processor_name: str
    prompt_budget: int


@dataclass(frozen=True)
class PreCallCompactionHistory:
    messages: list[Message]
    current_turn_messages: list[Message] | None
    processor_config: dict[str, object]
    predictive_compaction_state: dict[str, object] | None
    overflow_recovery_state: dict[str, object] | None


@dataclass(frozen=True)
class PreCallCompactionPresentation:
    streaming_enabled: bool
    streaming_handler: object
    turn_stage_emitter: object
    compaction_events: list[object]
    emit_status: Callable[[object], Awaitable[None]]
