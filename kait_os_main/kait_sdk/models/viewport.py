"""
KAIT SDK Viewport Models
"""

from typing import Any
from pydantic import BaseModel, Field


class SlotInfoResponse(BaseModel):
    slot_type: str
    title: str
    icon: str
    description: str
    capabilities: dict[str, Any]
    actions: dict[str, Any]


class SlotListResponse(BaseModel):
    slots: list[SlotInfoResponse]
    count: int


class SessionCreateRequest(BaseModel):
    slot_type: str = Field(..., description="Slot type (terminal, browser, code, preview)")
    config: dict[str, Any] = Field(default_factory=dict, description="Slot-specific configuration")
    session_id: str | None = Field(
        default=None,
        description="Explicit backend session ID. Use when the caller owns the canonical viewport identity.",
    )
    owner_profile_id: str | None = Field(
        default=None,
        description="Viewport owner profile (AI instance UUID or user UUID)",
    )
    bound_ai_id: str | None = Field(
        default=None,
        description="Bound AI instance UUID for isolated viewport routing",
    )


class SessionCreateResponse(BaseModel):
    success: bool = True
    session_id: str
    slot_type: str
    status: str
    stream_url: str
    config: dict[str, Any]
    user_id: str | None = None
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None
    browser_workspace_id: str | None = None
    created: bool = True
    creation_disposition: str = "created"
    creation_identity_version: int = 1
    message: str = "Session created successfully"


class SessionInfoResponse(BaseModel):
    session_id: str
    slot_type: str
    status: str
    state: dict[str, Any]
    config: dict[str, Any]
    user_id: str | None = None
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None
    browser_workspace_id: str | None = None
    created_at: str | None = None


class SessionListResponse(BaseModel):
    sessions: list[SessionInfoResponse]
    count: int


class SessionActionRequest(BaseModel):
    action: str = Field(..., description="Action name (slot-specific)")
    params: dict[str, Any] = Field(default_factory=dict, description="Action parameters")


class SessionActionResponse(BaseModel):
    success: bool
    action: str
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class TerminalSessionSummary(BaseModel):
    session_id: str
    terminal_id: str | None = None
    viewport_status: str
    runtime_status: str | None = None
    is_alive: bool | None = None
    connected_clients: int | None = None
    shell: str | None = None
    cwd: str | None = None
    cols: int | None = None
    rows: int | None = None
    exit_code: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_activity: float | None = None


class RuntimeOrphanSummary(BaseModel):
    terminal_id: str
    runtime_status: str | None = None
    is_alive: bool | None = None
    connected_clients: int | None = None
    shell: str | None = None
    cwd: str | None = None
    cols: int | None = None
    rows: int | None = None
    exit_code: int | None = None
    last_activity: float | None = None


class ShellCommandSummary(BaseModel):
    command_id: str
    status: str
    effective_status: str
    command_text: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    command_success: bool | None = None
    owner_instance_id: str | None = None
    lease_expires_at: float | None = None
    lease_stale: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    updated_at: float | None = None
    last_activity: float | None = None


class TerminalSessionListResponse(BaseModel):
    sessions: list[TerminalSessionSummary]
    viewport_total: int
    viewport_running: int
    runtime_total: int
    runtime_alive: int
    linked_runtime_total: int
    orphan_runtime_total: int
    runtime_orphans: list[RuntimeOrphanSummary] = Field(default_factory=list)
    shell_commands: list[ShellCommandSummary] = Field(default_factory=list)
    shell_command_total: int = 0
    shell_command_running: int = 0
    shell_command_stale: int = 0
