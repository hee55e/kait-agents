"""Owner-facing schemas for the subagent approval surface.

Sibling of ``schemas/user_skills``, covering the roster an owner picks from and the
approval writes they make. The profile itself is not redefined here —
``ProcessorAgentProfile`` is embedded so there is exactly one definition of what an
approval looks like.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.core.agents.contracts import (
    ProcessorAgentProfile,
    normalize_fork_agent_allow_list,
)


class AvailableAgentType(BaseModel):
    """One discovered agent type, as an owner needs to see it to decide.

    Never carries the definition body. The body is the worker's system prompt and
    is materialized only at fork time, from the source recorded on the definition.
    """

    name: str
    description: str | None = None
    source_kind: str
    source_ref: str | None = None
    tools: list[str] = Field(default_factory=list)
    # True when the definition omitted `tools` (inherit the parent's tools);
    # False with an empty `tools` means the worker may execute no tool at all.
    inherits_parent_tools: bool = False
    model: str | None = None
    effort: str | int | None = None
    # Whether this processor's profile currently approves it. Absent a processor
    # in the query, this stays False for every row rather than guessing.
    approved: bool = False


class AvailableAgentTypeList(BaseModel):
    """Discovered roster plus the diagnostics that explain an empty one."""

    agent_types: list[AvailableAgentType]
    total: int
    approved: int = 0
    sources: dict[str, int] = Field(default_factory=dict)
    # Same-priority duplicates are omitted from the roster rather than tie-broken,
    # so they are reported here or they vanish without explanation.
    conflicts: list[str] = Field(default_factory=list)
    rejected_sources: list[str] = Field(default_factory=list)


class ProcessorAgentProfileResponse(BaseModel):
    """Schema wrapper for ProcessorUnit.config['agents']."""

    processor_id: str
    agents: ProcessorAgentProfile = Field(default_factory=ProcessorAgentProfile)

    model_config = ConfigDict(use_enum_values=True)


class ProcessorAgentProfileRequest(BaseModel):
    """Replace the whole profile in one write."""

    agents: ProcessorAgentProfile = Field(default_factory=ProcessorAgentProfile)

    model_config = ConfigDict(use_enum_values=True)


class ProcessorAgentSurfaceRequest(BaseModel):
    """Turn the surface on or off without touching the approval roster."""

    enabled: bool


class ProcessorAgentBulkBindingRequest(BaseModel):
    """Apply one binding mode to a normalized agent-type set atomically."""

    agent_types: list[str] = Field(default_factory=list, max_length=1_000)
    mode: str = Field(default="enable", pattern="^(enable|disable|replace)$")
    # None keeps the implicit rule: approving turns the surface on, revoking never
    # turns it off. Supply a bool to set it explicitly in the same write — that is
    # how a roster replacement can also close the surface.
    enable_surface: bool | None = None

    @field_validator("agent_types", mode="before")
    @classmethod
    def normalize_agent_types(cls, value: object) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("agent_types must be a list")
        # Shared with the profile validator so "approved" has one spelling.
        return normalize_fork_agent_allow_list(value)
