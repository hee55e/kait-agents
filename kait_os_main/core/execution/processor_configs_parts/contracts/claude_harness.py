"""Claude harness execution config.

The harness owns the agent loop (Claude Agent SDK / Claude Code binary). KAIT
owns only the node contract: working directory, tool exposure, permission mode
and the owner-scoped credential name. Credentials themselves never live in
config; ``api_key_env`` names an owner environment key.
"""
from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .config_models import BaseProcessorConfig

PermissionMode = Literal["default", "acceptEdits", "plan", "bypassPermissions", "dontAsk", "auto"]
SettingSource = Literal["user", "project", "local"]


class ClaudeHarnessProcessorConfig(BaseProcessorConfig):
    model_config = ConfigDict(extra="forbid", use_enum_values=True, hide_input_in_errors=True)

    # Working directory the harness runs in. Required: a harness without a
    # workspace is ambiguous about what it may read and edit.
    cwd: str = Field(min_length=1)

    # Model selection. None keeps the CLI default.
    model: str | None = None
    fallback_model: str | None = None

    # Tool exposure. ``tools`` is the base set the harness may use at all;
    # ``allowed_tools`` are auto-approved without a permission prompt. They are
    # Claude Code tool names ("Read", "Edit", "Bash(ls:*)", ...), not UTCP tools.
    tools: list[str] | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    disallowed_tools: list[str] = Field(default_factory=list)
    permission_mode: PermissionMode = "default"

    # System prompt. The SDK no longer applies Claude Code's prompt by default,
    # so the harness keeps the preset unless a custom prompt replaces it.
    system_prompt: str | None = None
    append_system_prompt: str | None = None

    # Session continuity.
    resume: str | None = None
    continue_conversation: bool = False

    # Budget and loop bounds.
    max_turns: int | None = Field(default=None, ge=1)
    max_budget_usd: float | None = Field(default=None, gt=0)

    # Filesystem settings. Empty by default: a project's .claude/settings.json
    # can run hooks, so loading it is an explicit choice.
    setting_sources: list[SettingSource] = Field(default_factory=list)
    strict_mcp_config: bool = True
    sdk_skills: list[str] | Literal["all"] | None = None

    # Transport knobs.
    include_partial_messages: bool = True
    max_buffer_size: int | None = Field(default=None, ge=1024)
    cli_path: str | None = None
    add_dirs: list[str] = Field(default_factory=list)

    # Owner-scoped credential name (never the credential value).
    api_key_env: str = "ANTHROPIC_API_KEY"

    # The harness is single-shot per node execution: no KAIT retry loop.
    max_retries: Literal[0] = 0
    error_handling: Literal["return_error", "stop"] = "return_error"

    @model_validator(mode="after")
    def validate_harness_options(self) -> "ClaudeHarnessProcessorConfig":
        if self.system_prompt and self.append_system_prompt:
            raise ValueError("system_prompt replaces the preset; append_system_prompt extends it. Set only one.")
        if self.resume and self.continue_conversation:
            raise ValueError("resume and continue_conversation are mutually exclusive")
        if self.permission_mode == "bypassPermissions" and not self.allowed_tools:
            raise ValueError("bypassPermissions requires an explicit allowed_tools list")
        if not self.cwd.strip():
            raise ValueError("cwd must not be blank")
        return self
