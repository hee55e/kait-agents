"""Skill execution service scaffold.

The service expands Skill bodies into runtime-neutral results. It intentionally
keeps side effects out of the core contract:
- no raw shell execution;
- no DB owner guessing;
- no history persistence;
- fork execution is an explicit handoff boundary for a later Layer 2 runner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.core.agents.contracts import ProcessorAgentProfile
from kait_os_main.core.agents.resolver import (
    AgentTypeResolutionResult,
    ForkAgentResolutionError,
    resolve_fork_agent,
)
from kait_os_main.core.runtime.mounts import build_project_mount, build_skill_mount
from kait_os_main.core.skills.contracts import (
    ProcessorSkillProfile,
    SkillExecutionMode,
    SkillManifest,
    SkillSourceKind,
    normalize_skill_name,
)
from kait_os_main.core.skills.file_sources import discover_workspace_skill_roots
from kait_os_main.core.skills.resolver import SkillResolutionResult

_ARGUMENT_INDEX_RE = re.compile(r"\$ARGUMENTS\[(\d+)\]")
_SHORT_INDEX_RE = re.compile(r"\$(\d+)(?!\w)")
_SKILL_SHELL_INLINE_RE = re.compile(r"!`[^`]*`")
_SKILL_SHELL_BLOCK_RE = re.compile(r"```!\s*[\s\S]*?```", re.MULTILINE)


class SkillInvocationRequest(BaseModel):
    """Request to invoke a resolved Skill manifest."""

    skill_name: str
    args: str | None = None
    user_id: UUID | str
    session_id: UUID | str | None = None
    processor_id: UUID | str | None = None
    allow_fork: bool = False
    request_metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class SkillExecutionError(ValueError):
    """Structured Skill execution contract violation."""

    error_code = "skill_execution_error"


class SkillBodyTooLargeError(SkillExecutionError):
    error_code = "skill_body_too_large"


class SkillArgumentsTooLargeError(SkillExecutionError):
    error_code = "skill_arguments_too_large"


class SkillShellBlocksDisabledError(SkillExecutionError):
    error_code = "skill_shell_blocks_disabled"


class SkillShellExecutionUnavailableError(SkillExecutionError):
    error_code = "skill_shell_execution_unavailable"


class SkillForkAgentError(SkillExecutionError):
    """Fork target resolution failure, surfaced in the Skill error taxonomy.

    ``core.agents`` cannot inherit from ``SkillExecutionError`` directly: this
    module imports ``core.agents.resolver``, so the reverse import would close a
    cycle. The seam re-raises here instead, preserving the resolver's
    ``error_code`` so ``invoke_skill`` can emit a structured failure rather than
    letting a bare ValueError escape the handler.
    """

    error_code = "fork_agent_resolution_error"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        if error_code:
            self.error_code = error_code


class SkillExecutionResult(BaseModel):
    """Runtime-neutral result of Skill invocation preparation."""

    skill_name: str
    status: str
    content: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    model: str | None = None
    effort: str | int | None = None
    execution_mode: SkillExecutionMode
    metadata: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None

    model_config = ConfigDict(use_enum_values=True)


@dataclass(slots=True)
class SkillExecutionService:
    """Expand inline Skills and expose fork handoff boundary."""

    user_id: UUID | str
    skill_snapshot: SkillResolutionResult
    processor_skill_profile: ProcessorSkillProfile = field(default_factory=ProcessorSkillProfile)
    # Optional agent type registry. When absent the fork path keeps its pre-registry
    # behaviour: it still stops at a handoff payload, so there is nothing to route
    # and nothing to fail closed on. Once a registry is supplied, an unresolvable
    # fork target is an error rather than a silently unrouted handoff.
    agent_registry: AgentTypeResolutionResult | None = None
    # Owner of the fork approval list. The Skill profile keeps its own execution
    # switch (`execution_modes.fork`) but no longer owns *which* types may run —
    # that is one decision shared with the `subagent` tool, so it has one owner.
    # None means a caller predating the split; see `_fork_allow_list`.
    processor_agent_profile: ProcessorAgentProfile | None = None

    def invoke(self, request: SkillInvocationRequest) -> SkillExecutionResult:
        if str(request.user_id) != str(self.user_id):
            raise PermissionError("SkillExecutionService user_id mismatch")

        skill_name = normalize_skill_name(request.skill_name)
        manifest = self.skill_snapshot.get(skill_name)
        if manifest is None:
            raise LookupError(f"Skill not found in request-scoped snapshot: {skill_name}")
        if manifest.disable_model_invocation:
            raise PermissionError(f"Skill '{skill_name}' disables model invocation")
        if manifest.body is None:
            raise LookupError(f"Skill body was not loaded in request-scoped snapshot: {skill_name}")
        if len(manifest.body) > self.processor_skill_profile.max_skill_body_chars:
            raise SkillBodyTooLargeError(
                f"Skill body exceeds configured limit: {skill_name} "
                f"({len(manifest.body)} > {self.processor_skill_profile.max_skill_body_chars} chars)"
            )
        if request.args is not None and len(request.args) > self.processor_skill_profile.max_skill_argument_chars:
            raise SkillArgumentsTooLargeError(
                f"Skill arguments exceed configured limit: {skill_name} "
                f"({len(request.args)} > {self.processor_skill_profile.max_skill_argument_chars} chars)"
            )
        self._validate_shell_blocks(manifest)

        if manifest.context == SkillExecutionMode.FORK.value:
            return self._invoke_fork(manifest, request)
        return self._invoke_inline(manifest, request)

    def _validate_shell_blocks(self, manifest: SkillManifest) -> None:
        if not _contains_skill_shell_blocks(manifest.body or ""):
            return
        if str(manifest.source_kind) == SkillSourceKind.MCP.value:
            # MCP conversion sanitizes remote shell markers before manifests reach
            # execution. If a malformed snapshot still contains shell syntax,
            # fail closed instead of treating remote text as executable workflow.
            raise SkillShellBlocksDisabledError(
                f"Remote/MCP Skill shell blocks are disabled: {manifest.name}"
            )
        local_policy = str(self.processor_skill_profile.shell_policy.local_shell_blocks)
        if local_policy == "disabled":
            raise SkillShellBlocksDisabledError(
                f"Local Skill shell blocks are disabled by processor policy: {manifest.name}"
            )
        raise SkillShellExecutionUnavailableError(
            f"Local Skill shell blocks require a ToolExecutor/ApprovalPolicy bridge before execution: {manifest.name}"
        )

    def _invoke_inline(self, manifest: SkillManifest, request: SkillInvocationRequest) -> SkillExecutionResult:
        content = expand_skill_body(
            manifest=manifest,
            args=request.args or "",
            session_id=str(request.session_id or ""),
            request_metadata=request.request_metadata,
        )
        return SkillExecutionResult(
            skill_name=manifest.name,
            status="inline_ready",
            content=content,
            allowed_tools=list(manifest.allowed_tools),
            model=manifest.model,
            effort=manifest.effort,
            execution_mode=SkillExecutionMode.INLINE,
            metadata=_build_skill_execution_metadata(
                manifest=manifest,
                request_metadata=request.request_metadata,
                body_loaded=manifest.body is not None,
            ),
        )

    def _invoke_fork(self, manifest: SkillManifest, request: SkillInvocationRequest) -> SkillExecutionResult:
        if not self.processor_skill_profile.execution_modes.fork:
            raise PermissionError(f"Processor skill profile does not allow fork skills: {manifest.name}")

        content = expand_skill_body(
            manifest=manifest,
            args=request.args or "",
            session_id=str(request.session_id or ""),
            request_metadata=request.request_metadata,
        )
        metadata: dict[str, Any] = {
            **_build_skill_execution_metadata(
                manifest=manifest,
                request_metadata=request.request_metadata,
                body_loaded=manifest.body is not None,
            ),
            "agent": manifest.agent,
            "fork_runner_attached": False,
            "handoff_only": True,
        }
        metadata.update(self._resolve_fork_target(manifest))

        if not request.allow_fork:
            metadata["reason"] = "Layer 2 fork runner not attached to scaffold call"
            status = "fork_handoff_required"
        else:
            metadata["reason"] = "Layer 2 fork runner not attached; fork_ready is a handoff payload only"
            status = "fork_ready"

        return SkillExecutionResult(
            skill_name=manifest.name,
            status=status,
            content=content,
            allowed_tools=list(manifest.allowed_tools),
            model=manifest.model,
            effort=manifest.effort,
            execution_mode=SkillExecutionMode.FORK,
            metadata=metadata,
        )

    def _fork_allow_list(self) -> list[str]:
        """The approved fork target list for this processor.

        Falls back to the deprecated ``ProcessorSkillProfile.allowed_fork_agents``
        for callers constructed before the profile split, so a fork that resolved
        before still resolves. The fallback is read-only: it does not give the
        Skill profile a second life as owner of the decision.
        """
        if self.processor_agent_profile is not None:
            return list(self.processor_agent_profile.allowed_fork_agents)
        return list(self.processor_skill_profile.allowed_fork_agents)

    def _resolve_fork_target(self, manifest: SkillManifest) -> dict[str, Any]:
        """Resolve the declared fork agent type against registry and profile.

        Returns metadata describing the routing decision. Raises
        ``ForkAgentResolutionError`` when a registry is attached and the declared
        target cannot be approved, so an unroutable fork never advertises itself
        as a ready handoff.
        """
        if self.agent_registry is None:
            return {"agent_registry_attached": False, "fork_agent_resolved": False}

        try:
            definition = resolve_fork_agent(
                agent_name=manifest.agent,
                registry=self.agent_registry,
                allowed_fork_agents=self._fork_allow_list(),
                skill_name=manifest.name,
            )
        except ForkAgentResolutionError as exc:
            raise SkillForkAgentError(
                str(exc), error_code=getattr(exc, "error_code", None)
            ) from exc
        return {
            "agent_registry_attached": True,
            "fork_agent_resolved": True,
            "fork_agent": {
                "name": definition.name,
                "source_kind": definition.source_kind,
                "tools": list(definition.tools),
                "model": definition.model,
                "effort": definition.effort,
                # The worker system prompt is materialized by the Layer 2 runner
                # from the original source owner, never carried in this payload.
                "body_loaded": definition.body is not None,
            },
        }


def expand_skill_body(
    *,
    manifest: SkillManifest,
    args: str,
    session_id: str = "",
    request_metadata: dict[str, Any] | None = None,
) -> str:
    """Expand body with argument and KAIT runtime variable substitution.

    This function never executes shell snippets. Shell handling belongs to a
    future policy-gated bridge through ToolExecutor/ApprovalPolicy.

    KAIT additionally injects a path contract because many imported Skills
    contain relative references intended for a project-local export directory
    such as `.agents/skills/<name>`. In KAIT, the Skill artifact may be a
    system/user/project/MCP manifest, so Skill resources and project files must
    resolve against different roots.
    """
    body = manifest.body or ""
    skill_dir = _prompt_path(manifest.source_ref or "")
    skill_root = _skill_logical_root(manifest=manifest, skill_dir=skill_dir)
    project_root_physical = _first_project_root(request_metadata)
    project_root = "project://current" if project_root_physical else ""

    body = _rewrite_legacy_skill_export_paths(body, manifest=manifest, skill_dir=skill_dir)
    body = _rewrite_skill_relative_resource_paths(body, skill_root=skill_root)
    body = substitute_skill_arguments(body, args, argument_names=manifest.arguments)

    replacements = {
        "${KAIT_SKILL_DIR}": skill_root,
        "${CLAUDE_SKILL_DIR}": skill_root,
        "${KAIT_SESSION_ID}": session_id,
        "${CLAUDE_SESSION_ID}": session_id,
        "${KAIT_PROJECT_ROOT}": project_root,
    }
    for placeholder, value in replacements.items():
        body = body.replace(placeholder, value)

    preamble = _build_skill_path_contract_preamble(
        skill_dir=skill_root,
        project_root=project_root,
        session_id=session_id,
    )
    return f"{preamble}\n\n{body}" if preamble else body


def _build_skill_path_contract_preamble(
    *,
    skill_dir: str,
    project_root: str,
    session_id: str,
) -> str:
    if not skill_dir and not project_root and not session_id:
        return ""

    lines = ["<kait_skill_path_contract>"]
    if skill_dir:
        lines.append(f"Base directory for this skill: {skill_dir}")
        lines.append(f"KAIT_SKILL_DIR={skill_dir}")
        lines.append(f"CLAUDE_SKILL_DIR={skill_dir}")
    if project_root:
        lines.append(f"KAIT_PROJECT_ROOT={project_root}")
    else:
        lines.append("KAIT_PROJECT_ROOT=(not supplied; infer from the active workspace/cwd only after checking)")
    if session_id:
        lines.append(f"KAIT_SESSION_ID={session_id}")
        lines.append(f"CLAUDE_SESSION_ID={session_id}")
    if not skill_dir:
        lines.append("</kait_skill_path_contract>")
        return "\n".join(lines)
    lines.extend(
        [
            "Resolve Skill-relative resources such as reference/... and scripts/... under KAIT_SKILL_DIR, not under the project root.",
            "Resolve project/workspace-relative files exactly as named by the Skill or user under KAIT_PROJECT_ROOT/current cwd, not under KAIT_SKILL_DIR.",
            f"Resolve Skill-authored relative links such as reference/... and scripts/... to mounted paths such as {skill_dir}/reference/... and {skill_dir}/scripts/...; do not search random repository roots for Skill resources.",
            "If this Skill body mentions an exported harness path, do not use it blindly in KAIT; replace that prefix with KAIT_SKILL_DIR.",
            "Use mounted logical paths such as skill://<name>/... and project://current/...; do not guess Windows/WSL/container physical paths.",
            "When running a Skill script, resolve the mounted Skill script path and set the shell/tool cwd to the project root when project files are needed.",
        ]
    )
    lines.append("</kait_skill_path_contract>")
    return "\n".join(lines)


def _skill_logical_root(*, manifest: SkillManifest, skill_dir: str) -> str:
    return f"skill://{manifest.name}" if skill_dir else ""


def _build_skill_execution_metadata(
    *,
    manifest: SkillManifest,
    request_metadata: dict[str, Any] | None,
    body_loaded: bool,
) -> dict[str, Any]:
    skill_dir = _prompt_path(manifest.source_ref or "")
    project_root = _first_project_root(request_metadata)
    mounts = []
    if skill_dir:
        mounts.append(build_skill_mount(skill_name=manifest.name, physical_path=skill_dir).as_metadata())
    if project_root:
        mounts.append(build_project_mount(physical_path=project_root, alias="project://current").as_metadata())
        mounts.append(build_project_mount(physical_path=project_root, alias="workspace://current").as_metadata())
    return {
        "source_kind": manifest.source_kind,
        "source_ref": manifest.source_ref,
        "body_loaded": body_loaded,
        "shell_blocks_executed": False,
        "runtime_mounts": mounts,
        "mount_aliases": [mount.get("alias") for mount in mounts if isinstance(mount, dict) and mount.get("alias")],
    }


def _first_project_root(request_metadata: dict[str, Any] | None) -> str:
    try:
        roots = discover_workspace_skill_roots(request_metadata if isinstance(request_metadata, dict) else None)
    except Exception:
        roots = []
    return _prompt_path(str(roots[0])) if roots else ""


def _prompt_path(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    is_windows_absolute = bool(re.match(r"^[A-Za-z]:[\\/]", text))
    # Non-file source refs such as `mcp:server:skill` or `user:skill` are
    # identifiers, not directories the model should try to read from.
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", text) and not is_windows_absolute:
        return ""
    path_like = is_windows_absolute or text.startswith(("/", "~", ".")) or "\\" in text or "/" in text
    if not path_like:
        return ""
    try:
        return Path(text).expanduser().resolve().as_posix()
    except Exception:
        return text.replace("\\", "/")


def _rewrite_legacy_skill_export_paths(body: str, *, manifest: SkillManifest, skill_dir: str) -> str:
    if not body or not skill_dir:
        return body
    for prefix in (
        f".agents/skills/{manifest.name}",
        f".claude/skills/{manifest.name}",
        f".kait/skills/{manifest.name}",
    ):
        body = body.replace(prefix, "${KAIT_SKILL_DIR}")
    return body


def _rewrite_skill_relative_resource_paths(body: str, *, skill_root: str) -> str:
    if not body or not skill_root:
        return body
    # Claude-style Skills often link to sibling resources with markdown paths
    # such as [reference/product.md](reference/product.md) or command examples
    # such as `scripts/load-context.mjs`. These are Skill-artifact resources,
    # not project files, so KAIT projects them into the mounted Skill root in
    # the injected model context without mutating the imported Skill artifact.
    body = re.sub(r"(?<=\])\((reference/[^)]+)\)", lambda m: f"({skill_root}/{m.group(1)})", body)
    body = re.sub(r"(?<=\])\((scripts/[^)]+)\)", lambda m: f"({skill_root}/{m.group(1)})", body)
    body = re.sub(r"(?<![\w:/.-])(scripts/[A-Za-z0-9_./-]+)", lambda m: f"{skill_root}/{m.group(1)}", body)
    return body


def substitute_skill_arguments(content: str, args: str, *, argument_names: list[str] | None = None) -> str:
    """Claude-compatible Skill argument substitution subset."""
    if args is None:
        return content
    parsed = parse_skill_arguments(args)
    original = content

    for index, name in enumerate(argument_names or []):
        content = re.sub(rf"\${re.escape(name)}(?![\[\w])", parsed[index] if index < len(parsed) else "", content)

    content = _ARGUMENT_INDEX_RE.sub(lambda match: parsed[int(match.group(1))] if int(match.group(1)) < len(parsed) else "", content)
    content = _SHORT_INDEX_RE.sub(lambda match: parsed[int(match.group(1))] if int(match.group(1)) < len(parsed) else "", content)
    content = content.replace("$ARGUMENTS", args)

    if content == original and args:
        content = f"{content}\n\nARGUMENTS: {args}"
    return content


def _contains_skill_shell_blocks(body: str) -> bool:
    return bool(_SKILL_SHELL_INLINE_RE.search(body or "") or _SKILL_SHELL_BLOCK_RE.search(body or ""))


def parse_skill_arguments(args: str) -> list[str]:
    """Small shell-like parser for Skill args.

    Keeps the scaffold dependency-light while preserving quoted phrases.
    """
    if not args or not args.strip():
        return []
    import shlex

    try:
        return shlex.split(args)
    except ValueError:
        return [part for part in args.split() if part]
