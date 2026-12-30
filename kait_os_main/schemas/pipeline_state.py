"""Legacy/inactive compatibility types for pipeline-state-shaped data.

The active ContextBuilder/filter runtime contract is
``kait_os_main.schemas.context.PipelineStateBase`` and its ``PipelineState``
alias. This module currently has no active runtime importer; do not treat it as
the Runtime State View SSOT or add new consumers pending consolidation/removal.
``PipelineStateModel`` and helpers remain available only as compatibility type
utilities for callers that explicitly opt into this module.
"""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

from pydantic import BaseModel, Field

# ============================================================================
# Core Pipeline State TypedDict (Runtime Use)
# ============================================================================


class DiscordContext(TypedDict, total=False):
    """Discord-specific context fields."""

    discord_channel_id: str | None
    discord_messages: list[dict[str, Any]]
    discord_username: str
    discord_timestamp: str | None
    discord_user_id: str | None
    discord_message_id: str | None
    discord_server_name: str | None
    discord_channel_name: str | None
    discord_bot_name: str
    discord_bot_id: str | None
    discord_members_by_status: dict[str, list[str]]
    discord_bot_role_ids: list[str]
    discord_assignable_roles: list[str]
    discord_attachments: list[dict[str, Any]]


class GraphExecutionContext(TypedDict, total=False):
    """Graph execution-specific context fields (internal use)."""

    _execution_context: Any  # ExecutionContext reference
    current_processor: Any  # ProcessorUnit reference
    pipeline_graph: dict[str, Any]
    processor_map: dict[str, Any]
    _run_cache: dict[str, Any]
    node_id: str | None
    parallel_group_id: str | None
    _edge_info: dict[str, Any] | None
    _selective_options: list[dict[str, Any]] | None


class PipelineState(TypedDict, total=False):
    """
    Explicit pipeline state contract.

    This TypedDict defines all known fields that can appear in pipeline_state.
    Fields are organized by category for clarity.

    IMPORTANT: While this TypedDict allows any field access at runtime,
    it provides IDE autocomplete and type checking for known fields.

    Categories:
    - Core Identity: session/ai/user identifiers
    - Execution Flow: step tracking, logs
    - Input/Output: user input, attachments
    - Configuration: behavior flags
    - Internal: graph execution references
    - Domain-specific: Discord, etc.
    """

    # ---- Core Identity ----
    session_id: UUID | None
    ai_instance_id: UUID | None
    user_id: UUID | None
    execution_id: UUID | str | None
    turn_id: str | None

    # ---- Execution Flow ----
    current_step: int
    processor_list: list[str]
    execution_logs: list[dict[str, Any]]

    # ---- Input/Output ----
    original_user_input: Any  # UCF format
    input_text: str  # Extracted text for convenience
    user_message: Any  # Current message content
    attachments: list[dict[str, Any]]
    parsed_attachments: list[dict[str, Any]]
    initial_segments: list[dict[str, Any]]

    # ---- Configuration Flags ----
    enable_parallel_filters: bool
    disable_auto_activation: bool
    attachment_parse_timeout: float
    attachment_parse_concurrency: int
    input_type: str

    # ---- World Session ----
    world_session_id: UUID | None

    # ---- Timestamps ----
    conversation_timestamps: list[dict[str, Any]]


# ============================================================================
# Validated Pipeline State Model (API/Validation Use)
# ============================================================================


class PipelineStateModel(BaseModel):
    """
    Pydantic model for pipeline state validation.

    Use this for:
    - API request/response validation
    - Creating new pipeline states with defaults
    - Serialization to JSON/dict

    For runtime access in filters/processors, use PipelineState TypedDict
    or Dict[str, Any] for flexibility.
    """

    # Core Identity
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    user_id: UUID | None = None

    # Execution Flow
    current_step: int = Field(default=0, ge=0)
    processor_list: list[str] = Field(default_factory=list)
    execution_logs: list[dict[str, Any]] = Field(default_factory=list)

    # Input/Output
    original_user_input: Any = None
    input_text: str = ""
    user_message: Any = None
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    parsed_attachments: list[dict[str, Any]] = Field(default_factory=list)
    initial_segments: list[dict[str, Any]] = Field(default_factory=list)

    # Configuration
    enable_parallel_filters: bool = True
    disable_auto_activation: bool = False
    attachment_parse_timeout: float = 30.0
    attachment_parse_concurrency: int = 4
    input_type: str = "text"

    # World Session
    world_session_id: UUID | None = None

    # Timestamps
    conversation_timestamps: list[dict[str, Any]] = Field(default_factory=list)

    # Extra fields for domain-specific context
    model_config = {"extra": "allow"}

    def to_dict(self) -> dict[str, Any]:
        """Convert to mutable dict for runtime use."""
        return self.model_dump(exclude_none=False, exclude_unset=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PipelineStateModel:
        """Create from dict with validation."""
        return cls.model_validate(data)

    @classmethod
    def create_default(
        cls,
        *,
        session_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        user_id: UUID | None = None,
        user_message: Any = None,
        input_type: str = "text",
        attachments: list[dict[str, Any]] | None = None,
    ) -> PipelineStateModel:
        """Factory method for creating common pipeline states."""
        return cls(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            user_message=user_message,
            original_user_input=user_message,
            input_type=input_type,
            attachments=attachments or [],
        )


# ============================================================================
# Helper Functions
# ============================================================================


def ensure_pipeline_state(state: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Ensure a valid pipeline state dict exists with sensible defaults.

    This is a lightweight helper that doesn't validate, just ensures
    the dict is not None and has core fields.

    Args:
        state: Existing state dict or None

    Returns:
        Valid pipeline state dict with defaults applied
    """
    if state is None:
        state = {}

    # Apply core defaults if missing
    defaults = {
        "current_step": 0,
        "processor_list": [],
        "execution_logs": [],
        "attachments": [],
        "enable_parallel_filters": True,
        "input_type": "text",
    }

    for key, value in defaults.items():
        if key not in state:
            state[key] = value

    return state


def get_pipeline_state_field(
    state: dict[str, Any] | None,
    field: str,
    default: Any = None,
) -> Any:
    """
    Safely get a field from pipeline state with explicit default.

    This function replaces the `state.get(field, default)` pattern
    with an explicit, type-safe accessor.

    Args:
        state: Pipeline state dict (can be None)
        field: Field name to retrieve
        default: Default value if field is missing or state is None

    Returns:
        Field value or default
    """
    if state is None:
        return default
    return state.get(field, default)


# ============================================================================
# Type Aliases for Common Patterns
# ============================================================================

# Mutable pipeline state for runtime use
MutablePipelineState = dict[str, Any]

# Read-only view (conceptual - Python doesn't enforce this)
ReadOnlyPipelineState = dict[str, Any]
