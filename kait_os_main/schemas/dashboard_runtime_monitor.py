"""Dashboard runtime monitor schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class DashboardRuntimeMonitorTokenTotals(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class DashboardRuntimeMonitorBudget(BaseModel):
    prompt_budget: int | None = Field(default=None, ge=0)
    used_tokens: int | None = Field(default=None, ge=0)
    remaining_tokens: int | None = Field(default=None, ge=0)
    usage_percent: float | None = Field(default=None, ge=0.0, le=100.0)


class DashboardRuntimeMonitorExecution(BaseModel):
    monitor_key: str = Field(..., min_length=1)
    execution_id: UUID
    session_id: UUID | None = None
    session_name: str | None = None
    user_id: UUID | None = None
    user_label: str = Field(..., min_length=1)
    user_email: str | None = None
    ai_instance_id: UUID | None = None
    ai_name: str = Field(..., min_length=1)
    status: str = Field(..., min_length=1)
    current_node_id: str | None = None
    current_step: int | None = Field(default=None, ge=0)
    total_steps: int | None = Field(default=None, ge=0)
    created_at: datetime | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    last_event_type: str | None = None
    last_event_at: datetime | None = None
    interrupt_mode: str | None = None
    request_preview: str | None = None
    monitoring_source: str = Field(default="db", min_length=1)
    latest_iteration: int | None = Field(default=None, ge=0)
    token_totals: DashboardRuntimeMonitorTokenTotals = Field(default_factory=DashboardRuntimeMonitorTokenTotals)
    budget: DashboardRuntimeMonitorBudget = Field(default_factory=DashboardRuntimeMonitorBudget)


class DashboardRuntimeMonitorSession(BaseModel):
    monitor_key: str = Field(..., min_length=1)
    session_id: UUID | None = None
    session_name: str | None = None
    user_id: UUID | None = None
    user_label: str = Field(..., min_length=1)
    user_email: str | None = None
    ai_instance_id: UUID | None = None
    ai_name: str = Field(..., min_length=1)
    statuses: list[str] = Field(default_factory=list)
    active_execution_count: int = Field(default=0, ge=0)
    execution_ids: list[UUID] = Field(default_factory=list)
    created_at: datetime | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    last_event_type: str | None = None
    last_event_at: datetime | None = None
    request_preview: str | None = None
    token_totals: DashboardRuntimeMonitorTokenTotals = Field(default_factory=DashboardRuntimeMonitorTokenTotals)
    budget: DashboardRuntimeMonitorBudget = Field(default_factory=DashboardRuntimeMonitorBudget)
    can_cancel_session: bool = False
    executions: list[DashboardRuntimeMonitorExecution] = Field(default_factory=list)


class DashboardRuntimeMonitorAIGroup(BaseModel):
    monitor_key: str = Field(..., min_length=1)
    ai_instance_id: UUID | None = None
    ai_name: str = Field(..., min_length=1)
    statuses: list[str] = Field(default_factory=list)
    active_session_count: int = Field(default=0, ge=0)
    active_execution_count: int = Field(default=0, ge=0)
    session_ids: list[UUID] = Field(default_factory=list)
    created_at: datetime | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    last_event_type: str | None = None
    last_event_at: datetime | None = None
    token_totals: DashboardRuntimeMonitorTokenTotals = Field(default_factory=DashboardRuntimeMonitorTokenTotals)
    budget: DashboardRuntimeMonitorBudget = Field(default_factory=DashboardRuntimeMonitorBudget)
    sessions: list[DashboardRuntimeMonitorSession] = Field(default_factory=list)


class DashboardRuntimeMonitorSummary(BaseModel):
    """Counts describe the FULL active set; `limit` only bounds the detail arrays.

    `token_totals` and `budget` are aggregated over the returned detail rows, so when
    `truncated` is true they describe `detail_execution_count` executions rather than
    `active_execution_count`. Callers that want aggregates must not pass a small limit
    and read the counts as totals — that is what pinned the Overview tiles to 1.
    """

    active_ai_count: int = Field(default=0, ge=0)
    active_execution_count: int = Field(default=0, ge=0)
    active_session_count: int = Field(default=0, ge=0)
    running_count: int = Field(default=0, ge=0)
    pending_count: int = Field(default=0, ge=0)
    token_totals: DashboardRuntimeMonitorTokenTotals = Field(default_factory=DashboardRuntimeMonitorTokenTotals)
    budget: DashboardRuntimeMonitorBudget = Field(default_factory=DashboardRuntimeMonitorBudget)
    detail_execution_count: int = Field(default=0, ge=0)
    truncated: bool = False
    # Executions for which an in-process runtime observation exists. Token totals,
    # budget and last-event timestamps can only be non-empty for those; when this is 0
    # the live fields are absent, and a client must not render them as measured zeros.
    runtime_observed_executions: int = Field(default=0, ge=0)


class DashboardRuntimeMonitorResponse(BaseModel):
    generated_at: datetime
    summary: DashboardRuntimeMonitorSummary
    ai_groups: list[DashboardRuntimeMonitorAIGroup] = Field(default_factory=list)
    sessions: list[DashboardRuntimeMonitorSession] = Field(default_factory=list)


class DashboardRuntimeMonitorControlResponse(BaseModel):
    scope: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)
    requested_count: int = Field(default=0, ge=0)
    cancelled_count: int = Field(default=0, ge=0)
    cancelled_execution_ids: list[UUID] = Field(default_factory=list)
    cancelled_session_ids: list[UUID] = Field(default_factory=list)
    generated_at: datetime
