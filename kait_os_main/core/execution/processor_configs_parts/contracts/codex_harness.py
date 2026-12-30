"""Codex harness execution config.

The harness owns the agent loop (``codex app-server``, JSON-RPC over stdio). KAIT
owns only the node contract: working directory, sandbox/approval policy, thread
lifecycle and the owner-scoped credential name. Credentials themselves never live
in config; ``api_key_env`` names an owner environment key that is injected into
the app-server process environment and referenced by the declared model provider
(``env_key``), so no ``auth.json`` is ever written.
"""
from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .config_models import BaseProcessorConfig

ApprovalPolicy = Literal["untrusted", "on-request", "never"]
# ``danger-full-access`` is deliberately not exposed yet: Codex built-in approvals
# are declined fail-closed by this harness, so unrestricted access would have no
# approval path at all.
SandboxMode = Literal["read-only", "workspace-write"]


class CodexHarnessProcessorConfig(BaseProcessorConfig):
    model_config = ConfigDict(extra="forbid", use_enum_values=True, hide_input_in_errors=True)

    # Working directory the harness runs in. Required: a harness without a
    # workspace is ambiguous about what it may read and edit.
    cwd: str = Field(min_length=1)

    # Model selection. None keeps the app-server default model.
    model: str | None = None

    # The model provider this harness declares in its isolated CODEX_HOME
    # config.toml. It authenticates from ``api_key_env`` (env_key) so the owner
    # key is never persisted to auth.json.
    model_provider: str = "kait_openai"
    provider_base_url: str = "https://api.openai.com/v1"

    # Codex's own built-in tool policy. KAIT tools are governed by KAIT's gate;
    # this policy covers Codex's built-in shell/file tools only.
    approval_policy: ApprovalPolicy = "never"
    sandbox: SandboxMode = "read-only"

    # Thread lifecycle. A persisted thread (ephemeral=False) keeps its rollout in
    # the durable CODEX_HOME and is remembered per (session, processor), so the
    # next run of this node in the same session continues the same conversation.
    # An ephemeral thread leaves nothing behind and cannot be resumed.
    ephemeral: bool = False
    resume_thread_id: str | None = None

    # Instruction overrides forwarded to thread/start.
    developer_instructions: str | None = None
    base_instructions: str | None = None
    reasoning_effort: str | None = None
    service_tier: str | None = None

    # Transport. ``cli_path`` is the codex binary; None resolves PATH, then the
    # Windows Store package. ``codex_home`` isolates CODEX_HOME from the user's
    # own ~/.codex (plugins, notify hooks, ambient MCP servers).
    cli_path: str | None = None
    codex_home: str | None = None

    # Owner-scoped credential name (never the credential value).
    api_key_env: str = "OPENAI_API_KEY"

    # The harness is single-shot per node execution: no KAIT retry loop.
    max_retries: Literal[0] = 0
    error_handling: Literal["return_error", "stop"] = "return_error"

    @model_validator(mode="after")
    def validate_harness_options(self) -> "CodexHarnessProcessorConfig":
        if not self.cwd.strip():
            raise ValueError("cwd must not be blank")
        if not self.model_provider.strip():
            raise ValueError("model_provider must not be blank")
        if not self.api_key_env.strip():
            raise ValueError("api_key_env must not be blank")
        if self.resume_thread_id is not None and not self.resume_thread_id.strip():
            raise ValueError("resume_thread_id must not be blank")
        if self.resume_thread_id and self.ephemeral:
            raise ValueError("resume_thread_id requires ephemeral=False: an ephemeral thread is not persisted")
        return self
