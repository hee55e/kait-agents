"""Schema contracts for dashboard backend log APIs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DashboardLogEntryResponse(BaseModel):
    entry_id: int = Field(..., ge=1)
    # Store-independent ordering/pagination key. ``entry_id`` is only unique within
    # the store that served the row (per-process counter vs Redis INCR), so clients
    # must key, deduplicate, and paginate on ``cursor``.
    cursor: int = Field(default=0, ge=0)
    # OS process that emitted the record; 0 when unknown.
    process_id: int = Field(default=0, ge=0)
    created_at: str
    created_at_ms: int = Field(..., ge=0)
    level: str
    logger: str
    service: str
    message: str
    request_id: str | None = None
    response_id: str | None = None
    execution_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    turn_id: str | None = None
    provider: str | None = None
    model: str | None = None
    openai_response_id: str | None = None
    response_status: str | None = None
    correlation_ref: str | None = None
    correlation_scope: str = "unscoped"
    correlation_relation: str = "insufficient"


class DashboardLogCoverageResponse(BaseModel):
    """Which backend processes the accompanying result actually covers."""

    read_path: str = "local"
    storage_kind: str = "process_local_memory"
    process_scope: str = "current_process_only"
    # True only when the shared sink answered -- the one store every backend
    # process writes to. False means the result is limited to current_process_id.
    covers_all_processes: bool = False
    current_process_id: int = Field(default=0, ge=0)
    # Distinct process ids literally present in the returned entries.
    process_ids_in_result: list[int] = Field(default_factory=list)
    shared_sink_enabled: bool = False
    shared_sink_available: bool = False
    shared_sink_last_error: str | None = None
    coverage_notice: str = ""


class DashboardLogEntriesResponse(BaseModel):
    entries: list[DashboardLogEntryResponse] = Field(default_factory=list)
    has_more: bool = False
    # Unified cursor of the last returned row; pass back as ``before_id``.
    next_before_id: int | None = Field(default=None, ge=1)
    coverage: DashboardLogCoverageResponse = Field(default_factory=DashboardLogCoverageResponse)

