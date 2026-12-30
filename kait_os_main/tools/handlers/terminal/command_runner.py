import asyncio
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Protocol
from uuid import uuid4

from kait_os_main.core.common.shell_result_semantics import (
    SHELL_FINAL_STATUS_SET,
    SHELL_SETTLE_OUTCOME_SET,
    detect_shell_visual_output,
    interpret_shell_exit,
)
from kait_os_main.core.common.shell_stderr_semantics import assess_shell_stderr
from kait_os_main.core.runtime import service_ports
from kait_os_main.core.runtime.shell_mounts import prepare_shell_mount_resolution
from kait_os_main.services.execution.shell_background_task_continuation_scheduler import (
    emit_shell_background_task_terminal_notification,
    emit_shell_output_match_notification,
)
from kait_os_main.services.tools.shell_process_tree import (
    collect_potential_escaped_processes,
    SHELL_OWNERSHIP_ENV_KEY,
    make_process_tree_identity,
    terminate_owned_process_tree,
)
from kait_os_main.utils.text_truncation import format_omitted_chars_marker

from ..base import BaseHandler, HandlerContext
from .command_runner_actions import CommandRunnerActionsMixin
from .command_runner_profile import (
    _build_cmd_cd_hint,
    _build_shell_command,
    _choose_decoding_encoding,
    _cleanup_temporary_powershell_script,
    _normalize_encoding,
    _normalize_profile,
    _prepare_windows_powershell_file_encoding,
    _resolve_powershell_executable,
)
from .command_runner_request import (
    build_execution_env,
    resolve_capture_config,
    resolve_env_policy,
    resolve_working_directory,
)
from .command_runner_state import (
    CommandRunnerStateMixin,
    reset_command_runner_context,
    set_command_runner_context,
    _CURRENT_COMMAND_RUNNER_CONTEXT,
)
from .shell_args import normalize_shell_action_command_args, normalize_shell_action_value
from .shell_dependency_recovery import build_python_dependency_recovery
from .shell_diff_evidence import build_shell_diff_evidence
from .shell_filesystem_scope import prepare_project_shell_args, project_filesystem_config, project_shell_network, uses_local_project_workspace
from .shell_output_watch import ShellOutputWatch, ShellOutputWatchSpec, parse_shell_output_watch_spec
from .shell_process_sandbox import describe_shell_sandbox, prepare_shell_sandboxed_execution
from .shell_semantic_preflight import analyze_shell_execution_input

_SCRIPT_FILE_PLACEHOLDER = "__KAIT_SCRIPT_FILE_PATH__"

# Windows rejects an over-long command line before the shell starts. cmd.exe stops at
# 8191 characters; CreateProcess (the PowerShell lane) caps the line at 32767.
_WINDOWS_CMD_MAX_COMMAND_LINE = 8191
_WINDOWS_CREATEPROCESS_MAX_COMMAND_LINE = 32767

logger = logging.getLogger(__name__)


_SHELL_MOUNT_CONTEXT_KEYS = (
    "runtime_mounts",
    "mounts",
    "skill_manifest_snapshot",
    "project_root",
    "workspace_root",
    "workspace_path",
    "root_path",
    "cwd",
    "working_directory",
    "workspace",
    "request_metadata",
)

_FILE_BACKED_SKILL_SOURCE_KINDS = frozenset({"managed", "project", "system"})


class _CloseableStdin(Protocol):
    def close(self) -> None: ...


def _merge_mount_context_values(target: dict[str, Any], source: dict[str, Any] | None) -> None:
    if not isinstance(source, dict):
        return
    for key in _SHELL_MOUNT_CONTEXT_KEYS:
        if key not in source:
            continue
        if key in {"runtime_mounts", "mounts"} and isinstance(source.get(key), list):
            existing = target.get(key) if isinstance(target.get(key), list) else []
            merged = list(existing)
            seen = {str(item.get("alias") or "") for item in merged if isinstance(item, dict)}
            for item in source[key]:
                if not isinstance(item, dict):
                    continue
                alias = str(item.get("alias") or "")
                if alias and alias in seen:
                    continue
                if alias:
                    seen.add(alias)
                merged.append(dict(item))
            target[key] = merged
        elif key == "request_metadata" and isinstance(source.get(key), dict):
            request_metadata = dict(target.get("request_metadata") or {})
            request_metadata.update(source[key])
            target["request_metadata"] = request_metadata
        elif key == "skill_manifest_snapshot" and isinstance(source.get(key), dict):
            snapshot = dict(target.get("skill_manifest_snapshot") or {})
            snapshot.update(source[key])
            target["skill_manifest_snapshot"] = snapshot
        elif key not in target:
            target[key] = source[key]


def _skill_mount_alias_from_manifest_name(name: Any) -> str | None:
    text = str(name or "").strip()
    if not text:
        return None
    return f"skill://{text}"


def _skill_mount_from_snapshot_item(name: str, raw_manifest: Any) -> dict[str, Any] | None:
    if not isinstance(raw_manifest, dict):
        return None
    source_kind = str(raw_manifest.get("source_kind") or "").strip()
    if source_kind not in _FILE_BACKED_SKILL_SOURCE_KINDS:
        return None
    source_ref = str(raw_manifest.get("source_ref") or "").strip()
    if not source_ref:
        return None
    is_windows_absolute = bool(re.match(r"^[A-Za-z]:[\\/]", source_ref))
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", source_ref) and not is_windows_absolute:
        return None
    path_like = is_windows_absolute or source_ref.startswith(("/", "~", ".")) or "\\" in source_ref or "/" in source_ref
    if not path_like:
        return None
    alias = _skill_mount_alias_from_manifest_name(raw_manifest.get("name") or name)
    if not alias:
        return None
    return {
        "alias": alias,
        "physical_path": source_ref,
        "kind": "skill_artifact",
        "owner": f"skill:{str(raw_manifest.get('name') or name)}",
        "scope": "skill_snapshot",
        "read": True,
        "write": False,
        "cwd": False,
        "execute": False,
    }


def _derive_skill_mounts_from_snapshot(mount_context: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = mount_context.get("skill_manifest_snapshot")
    if not isinstance(snapshot, dict) or not snapshot:
        return []
    existing_mounts: list[Any] = []
    for key in ("runtime_mounts", "mounts"):
        value = mount_context.get(key)
        if isinstance(value, list):
            existing_mounts.extend(value)
    seen = {str(item.get("alias") or "") for item in existing_mounts if isinstance(item, dict)}
    derived: list[dict[str, Any]] = []
    for name, raw_manifest in snapshot.items():
        mount = _skill_mount_from_snapshot_item(str(name), raw_manifest)
        if mount is None:
            continue
        alias = str(mount.get("alias") or "")
        if not alias or alias in seen:
            continue
        seen.add(alias)
        derived.append(mount)
    return derived


def _inject_derived_skill_mounts(mount_context: dict[str, Any]) -> None:
    derived = _derive_skill_mounts_from_snapshot(mount_context)
    if not derived:
        return
    for key in ("runtime_mounts", "mounts"):
        existing = mount_context.get(key) if isinstance(mount_context.get(key), list) else []
        mount_context[key] = list(existing or []) + [dict(item) for item in derived]


def _build_shell_mount_context(context: HandlerContext | None) -> dict[str, Any]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    mount_context: dict[str, Any] = {}
    extras = context.extras if context is not None and isinstance(context.extras, dict) else {}
    _merge_mount_context_values(mount_context, extras)
    runtime_tool_context = get_tool_execution_context() or {}
    if isinstance(runtime_tool_context, dict):
        _merge_mount_context_values(mount_context, runtime_tool_context)
    _inject_derived_skill_mounts(mount_context)
    request_metadata = dict(mount_context.get("request_metadata") or {})
    _merge_mount_context_values(request_metadata, mount_context)
    if request_metadata:
        mount_context["request_metadata"] = request_metadata
    return mount_context


def _build_shell_task_wake_context(context: HandlerContext | None) -> dict[str, Any]:
    wake_context: dict[str, Any] = {}
    if context is not None:
        if context.user_id:
            wake_context["user_id"] = context.user_id
        if context.ai_instance_id:
            wake_context["ai_instance_id"] = context.ai_instance_id
        if context.session_id:
            wake_context["session_id"] = context.session_id
        if isinstance(context.extras, dict):
            _merge_mount_context_values(wake_context, context.extras)
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        runtime_tool_context = get_tool_execution_context() or {}
        if isinstance(runtime_tool_context, dict):
            for key in (
                "execution_id",
                "tool_call_id",
                "tool_name",
                "processor_id",
                "session_id",
                "ai_instance_id",
                "user_id",
            ):
                value = runtime_tool_context.get(key)
                if value not in (None, ""):
                    wake_context[key] = value
    except Exception:
        pass
    return wake_context


def _resolve_max_wait_ms() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_MAX_WAIT_MS", "300000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 300000
    return max(1000, min(parsed, 300000))


def _resolve_run_and_wait_foreground_cap_ms() -> int:
    """Foreground observation budget for action=run_and_wait.

    Kept separate from _DEFAULT_WAIT_MS_BEFORE_ASYNC (the action=run default) so
    the two actions can be tuned independently.
    """
    raw_value = os.getenv("KAIT_RUN_AND_WAIT_FOREGROUND_CAP_MS", "60000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 60_000
    return max(1000, min(parsed, 300000))



_TERMINAL_SHELL_MODE_TO_SHELL_PROFILE = {
    "powershell": "powershell",
    "command_prompt": "command_prompt",
    "cmd": "command_prompt",
    "git_bash": "git_bash",
    "wsl": "wsl",
    "posix": "posix",
}


def _terminal_default_shell_profile(terminal_config: Any) -> str | None:
    mode = str(getattr(terminal_config, "default_shell_mode", "") or "").strip().lower()
    return _TERMINAL_SHELL_MODE_TO_SHELL_PROFILE.get(mode)


def _apply_terminal_shell_default_to_shell_config(shell_config: Any, terminal_config: Any) -> Any:
    """Bridge Console default shell mode to one-off shell command profile.

    The native Console settings panel owns `terminal.default_shell_mode` while
    exposing both persistent Terminal and one-off Shell tools. When the Shell
    connector profile is still `auto`, the selected terminal default must shape
    shell(run/run_and_wait) command-lane interpretation as well; otherwise the
    UI can say PowerShell while one-off commands still fall through to cmd.exe.
    """
    if shell_config is None or terminal_config is None:
        return shell_config
    current_profile = str(getattr(shell_config, "default_profile", "auto") or "auto").strip().lower()
    if current_profile != "auto":
        return shell_config
    mapped_profile = _terminal_default_shell_profile(terminal_config)
    if not mapped_profile:
        return shell_config
    try:
        return replace(shell_config, default_profile=mapped_profile)
    except Exception:
        return shell_config

class CommandRunnerHandler(CommandRunnerActionsMixin, CommandRunnerStateMixin, BaseHandler):
    """
    Handler for stateless and background command execution.
    Supports shell(info/run/run_and_wait/status/logs/input/kill).
    """

    PROVIDER_TYPES = {
        "shell",
    }
    CATEGORY = "simple"  # Uses internal memory for background processes

    _MAX_WAIT_MS = _resolve_max_wait_ms()
    _DEFAULT_WAIT_MS_BEFORE_ASYNC = 15_000
    # run_and_wait must never hold the turn indefinitely. It observes foreground
    # output up to this cap, then promotes a still-running process to background
    # with a command_id instead of letting the execution deadline kill the work.
    _RUN_AND_WAIT_FOREGROUND_CAP_MS = _resolve_run_and_wait_foreground_cap_ms()
    _DEFAULT_LOG_LIMIT = 200
    _MAX_LOG_LIMIT = 2000
    _STREAM_READ_CHUNK_SIZE = 4096
    _DEFAULT_RUN_AND_WAIT_TAIL_CHARS = 4000
    _DEFAULT_INLINE_OUTPUT_CHARS = 30000
    _MAX_INLINE_OUTPUT_CHARS = 200000
    _MAX_RUN_AND_WAIT_TAIL_CHARS = 200000
    _MAX_PERSISTED_OUTPUT_CHARS = 64 * 1024 * 1024
    _MAX_IMAGE_OUTPUT_BYTES = 5 * 1024 * 1024
    _ALIAS_ACTION_BY_TOOL_NAME = {
        "run_command": "run",
        "run_and_wait": "run_and_wait",
        "command_status": "status",
        "send_command_input": "input",
        "read_terminal": "logs",
    }
    _RESPONSE_VIEWS = {"compact", "full"}
    _INFRA_OPTION_FIELDS = {
        "wait_ms_before_async",
        "env",
        "env_overlay",
        "inherit_env",
        "env_policy",
        "profile",
        "encoding",
        "capture_path",
        "capture_streams",
        "overwrite_capture",
        "output_character_count",
        "return_logs_tail",
        "view",
        "log_compaction",
    }
    _NESTED_ALLOWED_FIELDS: dict[str, set[str]] = {
        "env_policy": {"reject_empty_path", "allow_explicit_env_reset"},
        "log_compaction": {"strip_shell_prompt", "normalize_newline", "max_chunk_chars"},
    }
    _ACTION_ALLOWED_FIELDS: dict[str, set[str]] = {
        "info": {"action", "command", "profile"},
        "run": {
            "action",
            "command",
            "script_text",
            "stdin_text",
            "script_language",
            "interpreter",
            "cwd",
            "timeout",
            "background",
            "wait_ms_before_async",
            "env",
            "env_overlay",
            "inherit_env",
            "env_policy",
            "profile",
            "encoding",
            "capture_path",
            "capture_streams",
            "overwrite_capture",
            "return_logs_tail",
            "view",
            "log_compaction",
            "notify_pattern",
            "notify_limit",
        },
        "run_and_wait": {
            "action",
            "command",
            "script_text",
            "stdin_text",
            "script_language",
            "interpreter",
            "cwd",
            "timeout",
            "env",
            "env_overlay",
            "inherit_env",
            "env_policy",
            "profile",
            "encoding",
            "capture_path",
            "capture_streams",
            "overwrite_capture",
            "return_logs_tail",
            "view",
            "log_compaction",
            "notify_pattern",
            "notify_limit",
        },
        "status": {
            "action",
            "command_id",
            "wait",
            "wait_ms",
            "cursor",
            "limit",
            "output_character_count",
            "view",
            "log_compaction",
            "settle_outcome",
        },
        "logs": {
            "action",
            "command_id",
            "cursor",
            "limit",
            "wait",
            "wait_ms",
            "view",
            "log_compaction",
            "return_logs_tail",
            "settle_outcome",
        },
        "input": {
            "action",
            "command_id",
            "input",
            "stdin_text",
            "add_newline",
            "terminate",
            "wait_ms",
            "view",
            "log_compaction",
            "return_logs_tail",
        },
        "kill": {
            "action",
            "command_id",
            "wait_ms",
            "force",
            "view",
            "log_compaction",
            "return_logs_tail",
        },
    }
    _ACTION_REQUIRED_FIELDS: dict[str, set[str]] = {
        "info": set(),
        "run": set(),
        "run_and_wait": set(),
        "status": {"command_id"},
        "logs": {"command_id"},
        "input": {"command_id"},
        "kill": {"command_id"},
    }
    _INTERNAL_RESULT_KEYS = frozenset(
        {
            "shell_classification",
            "shell_validation",
            "shell_ui",
            "shell_sandbox",
        }
    )
    # `profile` is deliberately NOT dropped in compact view: the interpreter is
    # a user setting ('auto' can resolve to cmd.exe while the UI says
    # PowerShell), so the resolved profile is the model's only per-execution
    # environment evidence — one short field prevents shell-idiom retry cycles.
    _COMPACT_DROP_KEYS = _INTERNAL_RESULT_KEYS | {
        "platform",
        "encoding",
        "encoding_hint",
        "encoding_fallback_used",
        "requested_cwd",
        "effective_cwd",
        "command_hint",
        "stderr_noise_filtered",
        "stderr_contains_error_signal",
        "stderr_error_hint",
        "process_identity",
        "process_tree",
        "tree_cleanup",
    }
    _WIN_ENV_PATTERN = re.compile(r"%([^%]+)%")
    _POSIX_ENV_PATTERN = re.compile(r"\$(\w+)|\$\{([^}]+)\}")
    _WIN_PROMPT_LINE_RE = re.compile(r"^[A-Za-z]:\\[^>\r\n]*>\s?")
    _POSIX_PROMPT_LINE_RE = re.compile(r"^[^@\s]+@[^:\s]+:[^$#\r\n]+[#$]\s?")
    def __init__(
        self,
        timeout_seconds: int = 120,
        *,
        retention_seconds: int = 300,
        max_commands_in_memory: int = 256,
        max_log_entries_per_command: int = 2000,
        allow_ledger_without_context: bool = False,
    ):
        super().__init__(timeout_seconds)
        self._MAX_WAIT_MS = _resolve_max_wait_ms()
        # In-memory storage for background processes: pid -> process
        # Note: This is per-instance. For multi-worker scalability, use Redis/DB.
        # But for local agent, this is fine.
        self._bg_processes: dict[str, asyncio.subprocess.Process] = {}
        self._bg_outputs: dict[str, dict[str, Any]] = {}
        self._bg_meta: dict[str, dict[str, Any]] = {}
        self._bg_logs: dict[str, dict[str, Any]] = {}
        self._bg_events: dict[str, asyncio.Event] = {}
        self._bg_monitor_tasks: dict[str, asyncio.Task[Any]] = {}
        self._bg_output_watches: dict[str, ShellOutputWatch] = {}

        self._retention_seconds = max(0, int(retention_seconds))
        self._max_commands_in_memory = max(1, int(max_commands_in_memory))
        self._max_log_entries_per_command = max(10, int(max_log_entries_per_command))
        self._allow_ledger_without_context = bool(allow_ledger_without_context)
        runtime_instance_id = str(os.getenv("KAIT_RUNTIME_INSTANCE_ID") or "local-runtime").strip()
        # This address must distinguish the exact handler/process that owns the
        # asyncio subprocess pipe. A runtime-wide id is shared by workers and
        # cannot safely route stdin to an instance-local StreamWriter.
        self._owner_instance_id = f"{runtime_instance_id}:shell-owner:{os.getpid()}:{uuid4()}"
        self._ledger_lease_seconds = 30
        self._ledger_output_tail_chars = 200000
        self._shell_command_ledger = None
        self._ledger_command_ids: set[str] = set()
        self._memory_compat_command_ids: set[str] = set()
        self._command_locks: dict[str, asyncio.Lock] = {}
        self._ledger_errors: dict[str, str] = {}
        self._supervisor_token_prefix = f"{self._owner_instance_id}:{uuid4()}"

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> dict[str, Any]:
        """Dispatch based on tool name or provider type."""
        _ = provider
        tool_name = str((manual or {}).get("name", "shell")).strip().lower()
        try:
            shell_config = await self._load_shell_config(context)
        except Exception as exc:
            logger.warning("[CommandRunner] shell config resolution failed; refusing to run: %s", exc)
            return {
                "success": False,
                "status": "error",
                "error": "Shell policy could not be resolved; the command was not run.",
                "error_code": "shell_policy.resolution_failed",
                "error_detail": f"shell_policy.resolution_failed: {type(exc).__name__}",
            }
        terminal_config = await self._load_terminal_config(context)
        shell_config = _apply_terminal_shell_default_to_shell_config(shell_config, terminal_config)

        alias_error = self._deprecated_alias_error(args)
        if alias_error:
            return {"error": alias_error, "status": "error", "success": False}

        args = normalize_shell_action_command_args(tool_name, args)

        if tool_name in self._ALIAS_ACTION_BY_TOOL_NAME:
            fixed_action = self._ALIAS_ACTION_BY_TOOL_NAME[tool_name]
            action_raw = self._get_arg(args, "action")
            if action_raw is None:
                action = fixed_action
            elif not isinstance(action_raw, str):
                return {"error": "Invalid action: must be a string", "status": "error", "success": False}
            else:
                normalized_action = normalize_shell_action_value(action_raw) or action_raw.strip().lower()
                if not normalized_action:
                    action = fixed_action
                elif normalized_action != fixed_action:
                    return {
                        "error": f"Tool '{tool_name}' only supports action='{fixed_action}'",
                        "status": "error",
                        "success": False,
                    }
                else:
                    action = fixed_action
        else:
            action_raw = self._get_arg(args, "action", default="")
            if action_raw is None:
                action = "run"
            elif not isinstance(action_raw, str):
                return {"error": "Invalid action: must be a string", "status": "error", "success": False}
            else:
                action = normalize_shell_action_value(action_raw) or action_raw.strip().lower()
                if not action:
                    action = "run"

        normalized_args, normalize_error = self._normalize_action_args(action, args)
        if normalize_error:
            return normalize_error
        assert normalized_args is not None

        normalized_args, scope_error = prepare_project_shell_args(normalized_args, action=action, context=context)
        if scope_error:
            return scope_error

        response_view = self._resolve_response_view(normalized_args)

        token = set_command_runner_context(context)
        try:
            result: dict[str, Any]
            if action == "info":
                result = self._shell_info(normalized_args, shell_config, tool_name=tool_name)
            elif action == "run":
                result = await self._run_command(
                    normalized_args,
                    shell_config,
                    tool_name=tool_name,
                    mount_context=_build_shell_mount_context(context),
                    wake_context=_build_shell_task_wake_context(context),
                )
            elif action == "run_and_wait":
                result = await self._run_and_wait(
                    normalized_args,
                    shell_config,
                    tool_name=tool_name,
                    mount_context=_build_shell_mount_context(context),
                    wake_context=_build_shell_task_wake_context(context),
                )
            elif action == "status":
                result = await self._command_status(normalized_args, shell_config)
            elif action == "logs":
                result = await self._command_logs(normalized_args, shell_config)
            elif action == "input":
                result = await self._command_input(normalized_args, shell_config)
            elif action == "kill":
                result = await self._kill_command(normalized_args, shell_config)
            else:
                return {"error": f"Unknown action: {action}", "status": "error", "success": False}
            result = self._minimize_shell_run_result(result, action=action, tool_name=tool_name, args=normalized_args)
            return self._compact_response(result, view=response_view, action=action, args=normalized_args)
        finally:
            reset_command_runner_context(token)

    def _shell_info(self, args: dict[str, Any], shell_config: Any, *, tool_name: str) -> dict[str, Any]:
        """Describe command-lane parsing using the execution resolver; never spawn."""
        context = _CURRENT_COMMAND_RUNNER_CONTEXT.get()
        if project_filesystem_config(context) is not None:
            from .shell_process_sandbox_backends import resolve_project_docker_network

            network = resolve_project_docker_network(getattr(shell_config, "sandbox", None), project_shell_network(context))
            return {
                "status": "done", "profile": "posix",
                "syntax": {"command_separator": "POSIX /bin/sh: use ; or separate calls."},
                "resolution": "Project Docker policy preview, not an engine availability check.",
                "execution_environment": {"backend": "docker", "os": "linux", "network": network,
                    "effective_shell": "/bin/sh",
                    "temporary_storage_lifetime": "invocation", "background_supported": False,
                    "workspace_persists": True, "default_timeout_seconds": 60,
                    "persistent_paths": ["/workspace/root<N>"],
                    "temporary_paths": ["/tmp"],
                    "storage_guidance": (
                        "Each call is a fresh --rm container with a container-local /tmp tmpfs, so /tmp does not "
                        "survive to the next call. Write files that must persist under /workspace/root<N>, which "
                        "is a bind mount of the host project root. Background execution is unavailable here."
                    )},
            }
        command = args.get("command")
        if command is not None and not isinstance(command, str):
            return {"status": "error", "success": False, "error": "Invalid command: must be a string"}
        profile, _encoding, error = self._resolve_profile_and_encoding(
            args.get("profile") or getattr(shell_config, "default_profile", None),
            getattr(shell_config, "default_encoding", None),
            tool_name,
            sys.platform,
            command=command,
        )
        if error:
            return error
        if sys.platform == "win32" and profile in {"win_cmd", "command_prompt", "win_utf8"}:
            syntax = {
                "quoting": 'Use double quotes around arguments containing spaces or metacharacters such as |.',
                "single_quotes": "Single quotes are not quoting delimiters in cmd.exe.",
                "command_separator": "Use separate calls or &: semicolon (;) is not a command separator.",
            }
        elif profile in {"powershell", "win_powershell"}:
            syntax = {
                "quoting": "Single quotes are literal; double quotes expand variables. Native argument passing depends on PowerShell version.",
                "single_quotes": "Single quotes delimit literal strings.",
                "command_separator": "Use ; or separate calls. Do not assume &&/|| support (Windows PowerShell 5.1 rejects them).",
            }
        else:
            syntax = {
                "quoting": "Use POSIX shell quoting: single quotes are literal; double quotes expand variables.",
                "single_quotes": "Single quotes delimit literal strings.",
                "command_separator": "Use ; or separate calls; &&/|| are conditional separators.",
            }
        return {
            "status": "done",
            "profile": profile,
            "syntax": syntax,
            **({"execution_environment": {"backend": "local", "filesystem_isolation": False, "background_supported": False}}
               if uses_local_project_workspace(context) else {}),
            "resolution": "Command-lane snapshot, not an execution or availability check. With auto, command syntax can select another profile; pass command to preview its resolution. script_text uses its own interpreter plan. Re-query after settings change.",
        }

    def _build_action_validation_error(
        self,
        *,
        action: str,
        error_code: str,
        message: str,
        allowed_args: list[str] | None = None,
        unsupported_args: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "success": False,
            "status": "error",
            "error": message,
            "error_code": error_code,
            "action": action,
        }
        if unsupported_args:
            payload["unsupported_args"] = unsupported_args
        if allowed_args:
            payload["allowed_args"] = allowed_args
        if error_code == "unsupported_arguments":
            unsupported_set = set(unsupported_args or [])
            payload["hint"] = "Send only allowed_args for this action."
            if action == "status" and {"return_logs_tail"} & unsupported_set:
                payload["hint"] = (
                    "For action='status', use output_character_count for stdout/stderr tail sizing. "
                    "return_logs_tail is accepted on action='logs', action='input', and action='kill' for log chunk tail compaction."
                )
        if error_code == "conflicting_execution_input":
            payload["hint"] = "Use command for direct shell execution, or script_text with script_language/interpreter for one-shot scripts."
        return payload

    def _validate_settle_outcome_arg(self, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
        """Validate the parent's declaration that a command outcome is already owned.

        ``integrated`` means the parent already reported this outcome; ``superseded``
        means later work replaced it. Either way the pending wake is retired while
        the terminal fact stays in the journal for audit and dependent continuations.
        """
        raw = args.get("settle_outcome")
        if raw is None:
            return None
        if action not in {"status", "logs"}:
            return self._build_action_validation_error(
                action=action,
                error_code="unsupported_arguments",
                message=f"settle_outcome is only valid for status or logs, not '{action}'.",
                unsupported_args=["settle_outcome"],
            )
        if not isinstance(raw, str) or raw.strip().lower() not in SHELL_SETTLE_OUTCOME_SET:
            return self._build_action_validation_error(
                action=action,
                error_code="invalid_settle_outcome",
                message="settle_outcome must be one of: integrated, superseded.",
            )
        args["settle_outcome"] = raw.strip().lower()
        return None

    def _validate_log_compaction_arg(self, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
        raw = args.get("log_compaction")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            return self._build_action_validation_error(
                action=action,
                error_code="invalid_log_compaction",
                message="log_compaction must be an object",
            )

        for field in ("strip_shell_prompt", "normalize_newline"):
            if field in raw and not isinstance(raw.get(field), bool):
                return self._build_action_validation_error(
                    action=action,
                    error_code="invalid_log_compaction",
                    message=f"log_compaction.{field} must be a boolean",
                )

        if "max_chunk_chars" in raw and raw.get("max_chunk_chars") is not None:
            _, error = self._parse_int_arg(
                raw.get("max_chunk_chars"),
                field="log_compaction.max_chunk_chars",
                minimum=128,
                maximum=20000,
                default=4000,
            )
            if error:
                return self._build_action_validation_error(
                    action=action,
                    error_code="invalid_log_compaction",
                    message=error,
                )
        return None

    @classmethod
    def _extract_adaptive_kwargs(cls, normalized: dict[str, Any]) -> dict[str, Any]:
        raw = normalized.get("_adaptive_kwargs")
        if not isinstance(raw, dict):
            return {}
        extras = dict(raw)
        normalized.pop("_adaptive_kwargs", None)
        return extras

    @classmethod
    def _split_nested_unknown_fields(cls, args: dict[str, Any]) -> list[str]:
        unsupported: list[str] = []
        for parent, allowed_children in cls._NESTED_ALLOWED_FIELDS.items():
            raw_value = args.get(parent)
            if not isinstance(raw_value, dict):
                continue
            for child in sorted(set(raw_value.keys()) - allowed_children):
                label = f"{parent}.{child}"
                unsupported.append(label)
        return unsupported

    @staticmethod
    def _is_missing_required_value(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        return False

    def _normalize_action_args(
        self,
        action: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        allowed = self._ACTION_ALLOWED_FIELDS.get(action)
        if allowed is None:
            return None, self._build_action_validation_error(
                action=action,
                error_code="unknown_action",
                message=f"Unknown action: {action}",
            )

        normalized = dict(args)
        adaptive_kwargs = self._extract_adaptive_kwargs(normalized)
        for key, value in adaptive_kwargs.items():
            if key not in normalized:
                normalized[key] = value

        unknown_fields = sorted(set(normalized.keys()) - allowed)
        nested_unknown_fields = self._split_nested_unknown_fields(normalized)
        unsupported_fields = [*unknown_fields, *nested_unknown_fields]
        if unsupported_fields:
            return None, self._build_action_validation_error(
                action=action,
                error_code="unsupported_arguments",
                message=f"Unsupported arguments for action '{action}': {unsupported_fields}",
                allowed_args=sorted(allowed),
                unsupported_args=unsupported_fields,
            )

        required = self._ACTION_REQUIRED_FIELDS.get(action, set())
        missing = sorted(field for field in required if self._is_missing_required_value(normalized.get(field)))
        if missing:
            return None, self._build_action_validation_error(
                action=action,
                error_code="missing_required_arguments",
                message=f"Missing required arguments for action '{action}': {missing}",
                allowed_args=sorted(allowed),
            )

        if action in {"run", "run_and_wait"}:
            has_command = not self._is_missing_required_value(normalized.get("command"))
            has_script_text = not self._is_missing_required_value(normalized.get("script_text"))
            if not has_command and not has_script_text:
                return None, self._build_action_validation_error(
                    action=action,
                    error_code="missing_required_arguments",
                    message=f"Missing required arguments for action '{action}': ['command', 'script_text']",
                    allowed_args=sorted(allowed),
                )
            if has_command and has_script_text:
                return None, self._build_action_validation_error(
                    action=action,
                    error_code="conflicting_execution_input",
                    message="Provide exactly one of command or script_text",
                    allowed_args=sorted(allowed),
                )
            has_script_language = not self._is_missing_required_value(normalized.get("script_language"))
            has_interpreter = not self._is_missing_required_value(normalized.get("interpreter"))
            if has_command and (has_script_language or has_interpreter):
                return None, self._build_action_validation_error(
                    action=action,
                    error_code="conflicting_execution_input",
                    message="script_language and interpreter require script_text",
                    allowed_args=sorted(allowed),
                )

        if action == "input":
            has_input = not self._is_missing_required_value(normalized.get("input"))
            has_stdin_text = not self._is_missing_required_value(normalized.get("stdin_text"))
            if has_input and has_stdin_text:
                return None, self._build_action_validation_error(
                    action=action,
                    error_code="conflicting_stdin_input",
                    message="Provide exactly one of stdin_text or input",
                    allowed_args=sorted(allowed),
                )
            if has_stdin_text:
                normalized["input"] = normalized["stdin_text"]

        log_compaction_error = self._validate_log_compaction_arg(action, normalized)
        if log_compaction_error:
            return None, log_compaction_error

        settle_outcome_error = self._validate_settle_outcome_arg(action, normalized)
        if settle_outcome_error:
            return None, settle_outcome_error

        if action in {"run", "run_and_wait"}:
            _watch_spec, watch_error = parse_shell_output_watch_spec(normalized)
            if watch_error:
                return None, self._build_action_validation_error(
                    action=action,
                    error_code="invalid_notify_pattern",
                    message=watch_error,
                    allowed_args=sorted(allowed),
                )

        return normalized, None

    def _resolve_response_view(self, args: dict[str, Any]) -> str:
        raw = args.get("view", "compact")
        if not isinstance(raw, str):
            return "compact"
        view = raw.strip().lower() or "compact"
        if view not in self._RESPONSE_VIEWS:
            return "compact"
        return view

    @staticmethod
    def _command_token(command: str) -> str:
        text = str(command or "").strip()
        if not text:
            return ""
        try:
            tokens = shlex.split(text, posix=os.name != "nt")
        except ValueError:
            tokens = text.split()
        return str(tokens[0] if tokens else "").strip("\"'")

    @staticmethod
    def _coerce_text_output(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return str(value)


    @staticmethod
    def _repo_root() -> Path:
        return Path(__file__).resolve().parents[4]

    @classmethod
    def _shell_tool_result_root(cls) -> Path:
        root = cls._repo_root() / ".kait-runtime" / "shell" / "tool-results"
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _safe_filename_token(value: Any, *, fallback: str) -> str:
        token = "".join(
            char if char.isalnum() or char in "._-" else "-"
            for char in str(value or "").strip()
        )
        token = token.strip(".-_")
        return token[:80] or fallback

    @classmethod
    def _resolve_inline_tail_chars(cls, args: dict[str, Any] | None) -> int:
        if not isinstance(args, dict):
            return cls._DEFAULT_INLINE_OUTPUT_CHARS
        raw_value = args.get("return_logs_tail", cls._DEFAULT_INLINE_OUTPUT_CHARS)
        if raw_value is None:
            return cls._DEFAULT_INLINE_OUTPUT_CHARS
        if isinstance(raw_value, bool) or not isinstance(raw_value, int):
            raise ValueError("return_logs_tail must be an integer")
        if raw_value < 0 or raw_value > cls._MAX_INLINE_OUTPUT_CHARS:
            raise ValueError(f"return_logs_tail must be between 0 and {cls._MAX_INLINE_OUTPUT_CHARS}")
        return raw_value

    @classmethod
    def _compose_persistable_output(cls, *, stdout_text: str, stderr_text: str) -> str:
        parts: list[str] = []
        if stdout_text:
            parts.append("----- stdout -----\n")
            parts.append(stdout_text)
            if not stdout_text.endswith(("\n", "\r")):
                parts.append("\n")
        if stderr_text:
            parts.append("----- stderr -----\n")
            parts.append(stderr_text)
            if not stderr_text.endswith(("\n", "\r")):
                parts.append("\n")
        return "".join(parts)

    def _persist_large_shell_output(
        self,
        *,
        stdout_text: str,
        stderr_text: str,
        command: Any = None,
        exit_code: Any = None,
        output_preview_chars: int | None = None,
        persist_when_truncated: bool = False,
    ) -> dict[str, Any] | None:
        combined = self._compose_persistable_output(stdout_text=stdout_text, stderr_text=stderr_text)
        if not persist_when_truncated and len(combined) <= self._DEFAULT_INLINE_OUTPUT_CHARS:
            return None
        if not combined:
            return None

        persisted_text = combined
        persisted_truncated = False
        if len(persisted_text) > self._MAX_PERSISTED_OUTPUT_CHARS:
            half = max(0, (self._MAX_PERSISTED_OUTPUT_CHARS - 256) // 2)
            omitted = len(persisted_text) - (half * 2)
            marker = f"\n{format_omitted_chars_marker(omitted)}\n"
            persisted_text = f"{persisted_text[:half]}{marker}{persisted_text[-half:]}"
            persisted_truncated = True

        command_token = self._safe_filename_token(self._command_token(str(command or "")), fallback="command")
        path = self._shell_tool_result_root() / f"{int(time.time() * 1000)}-{uuid4().hex[:12]}-{command_token}.log"
        try:
            # newline="" keeps the composed text byte-identical on Windows. The default
            # text-mode write translates every \n to \r\n, so an already-CRLF stream became
            # \r\r\n and any consumer that re-read the file saw doubled line counts.
            path.write_text(persisted_text, encoding="utf-8", errors="replace", newline="")
        except OSError as exc:
            logger.warning("[CommandRunner] Failed to persist large shell output: %s", exc)
            return {"persisted_output_error": f"{type(exc).__name__}: {exc}"}

        return {
            "persisted_output_path": str(path),
            "persisted_output_size": len(combined),
            "persisted_output_truncated": persisted_truncated,
            "raw_output_available": True,
            "output_preview_chars": output_preview_chars if output_preview_chars is not None else self._DEFAULT_INLINE_OUTPUT_CHARS,
        }

    def _apply_inline_output_budget(
        self,
        payload: dict[str, Any],
        *,
        args: dict[str, Any] | None = None,
        command: Any = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return payload
        stdout_text = self._coerce_text_output(payload.get("stdout"))
        stderr_text = self._coerce_text_output(payload.get("stderr"))
        tail_chars = self._resolve_inline_tail_chars(args)
        stdout_tail, stdout_truncated = self._build_text_tail(stdout_text, tail_chars=tail_chars)
        stderr_tail, stderr_truncated = self._build_text_tail(stderr_text, tail_chars=tail_chars)
        persisted = self._persist_large_shell_output(
            stdout_text=stdout_text,
            stderr_text=stderr_text,
            command=command if command is not None else payload.get("command"),
            exit_code=payload.get("exit_code"),
            output_preview_chars=tail_chars,
            persist_when_truncated=stdout_truncated or stderr_truncated,
        )
        if not stdout_truncated and not stderr_truncated and not persisted:
            return payload

        budgeted = dict(payload)
        if stdout_truncated:
            budgeted["stdout"] = stdout_tail
            budgeted["stdout_truncated"] = True
        elif "stdout_truncated" not in budgeted:
            budgeted["stdout_truncated"] = False
        if stderr_truncated:
            budgeted["stderr"] = stderr_tail
            budgeted["stderr_truncated"] = True
        elif "stderr_truncated" not in budgeted:
            budgeted["stderr_truncated"] = False
        budgeted["truncated"] = bool(stdout_truncated or stderr_truncated or payload.get("truncated"))
        if persisted:
            budgeted.update(persisted)
        return budgeted

    @staticmethod
    def _attach_shell_classification(
        payload: dict[str, Any],
        shell_classification: dict[str, str] | None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(shell_classification, dict) or not shell_classification:
            return payload
        enriched = dict(payload)
        enriched["shell_classification"] = dict(shell_classification)
        return enriched

    @staticmethod
    def _attach_shell_validation(
        payload: dict[str, Any],
        shell_validation: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(shell_validation, dict) or not shell_validation:
            return payload
        enriched = dict(payload)
        enriched["shell_validation"] = {
            "decision": shell_validation.get("decision", "pass"),
            "findings": list(shell_validation.get("findings") or []),
        }
        return enriched

    @staticmethod
    def _attach_shell_ui(
        payload: dict[str, Any],
        shell_ui: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(shell_ui, dict) or not shell_ui:
            return payload
        enriched = dict(payload)
        enriched["shell_ui"] = dict(shell_ui)
        return enriched

    @staticmethod
    def _attach_shell_sandbox(
        payload: dict[str, Any],
        shell_sandbox: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(shell_sandbox, dict) or not shell_sandbox:
            return payload
        enriched = dict(payload)
        enriched["shell_sandbox"] = dict(shell_sandbox)
        return enriched

    def _attach_shell_execution_metadata(
        self,
        payload: dict[str, Any],
        *,
        shell_classification: dict[str, str] | None,
        shell_validation: dict[str, Any] | None,
        shell_ui: dict[str, Any] | None = None,
        shell_sandbox: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = self._attach_shell_classification(payload, shell_classification)
        payload = self._attach_shell_validation(payload, shell_validation)
        payload = self._attach_shell_ui(payload, shell_ui)
        return self._attach_shell_sandbox(payload, shell_sandbox)

    @staticmethod
    def _apply_semantic_exit_payload(
        payload: dict[str, Any],
        *,
        command_text: str | None,
        exit_code: int | None,
        platform: str | None,
        stderr_text: str | None,
    ) -> dict[str, Any]:
        semantic_exit = interpret_shell_exit(
            command_text=command_text,
            exit_code=exit_code,
            platform=platform,
            stderr_text=stderr_text,
        )
        if semantic_exit is None:
            return payload
        enriched = dict(payload)
        enriched["return_code_interpretation"] = semantic_exit.interpretation
        enriched["semantic_exit"] = semantic_exit.as_output_dict()
        return enriched

    def _detect_visual_output_payload_fields(
        self,
        *,
        stdout_bytes: bytes | None,
        stdout_text: str | None,
        effective_cwd: str | None,
        include_stdout_summary: bool = False,
    ) -> dict[str, Any]:
        visual_output = detect_shell_visual_output(
            stdout_bytes=stdout_bytes,
            stdout_text=stdout_text,
            effective_cwd=effective_cwd,
            max_bytes=self._MAX_IMAGE_OUTPUT_BYTES,
        )
        if visual_output is None:
            return {}
        fields: dict[str, Any] = {
            "output_type": visual_output.output_type,
            "image_detected": visual_output.image_detected,
            "image_media_type": visual_output.image_media_type,
            "image_source": visual_output.image_source,
            "final_output": visual_output.final_output,
        }
        if visual_output.terminal_image:
            fields["terminal_image"] = visual_output.terminal_image
        if include_stdout_summary:
            fields["stdout"] = visual_output.stdout_summary
        return fields

    def _apply_visual_output_payload(
        self,
        payload: dict[str, Any],
        *,
        stdout_bytes: bytes | None,
        stdout_text: str | None,
        effective_cwd: str | None,
    ) -> dict[str, Any]:
        visual_fields = self._detect_visual_output_payload_fields(
            stdout_bytes=stdout_bytes,
            stdout_text=stdout_text,
            effective_cwd=effective_cwd,
            include_stdout_summary=True,
        )
        if not visual_fields:
            return payload
        enriched = dict(payload)
        enriched.update(visual_fields)
        return enriched

    def _build_shell_validation_denied_payload(
        self,
        *,
        shell_validation: dict[str, Any],
        shell_classification: dict[str, str] | None,
        shell_ui: dict[str, Any] | None = None,
        shell_sandbox: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        deny_reasons = [
            str(item.get("reason") or "").strip()
            for item in list(shell_validation.get("findings") or [])
            if isinstance(item, dict) and str(item.get("decision") or "").strip().lower() == "deny"
        ]
        deny_reasons = [reason for reason in deny_reasons if reason]
        error_message = "Shell execution denied by validation"
        if deny_reasons:
            error_message = f"{error_message}: {'; '.join(deny_reasons)}"
        return self._attach_shell_execution_metadata(
            {
                "status": "error",
                "success": False,
                "error": error_message,
                "error_code": "shell_validation_denied",
            },
            shell_classification=shell_classification,
            shell_validation=shell_validation,
            shell_ui=shell_ui,
            shell_sandbox=shell_sandbox,
        )

    def _minimize_shell_run_result(
        self,
        payload: Any,
        *,
        action: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> Any:
        """
        For shell(action=run) foreground output, provide terminal-like minimal payload:
        - exit_code==0: stdout (+stderr when present)
        - exit_code!=0: exit_code/stdout/stderr, preserving timeout failure signals
        """
        if action != "run" or not isinstance(payload, dict):
            return payload
        if payload.get("execution_environment"):
            # Preserve physical backend identity even for compact shell.run.
            return self._apply_inline_output_budget(payload, args=args, command=payload.get("command"))

        if tool_name != "shell":
            if "command_id" in payload:
                return payload
            return self._apply_inline_output_budget(payload, args=args, command=payload.get("command"))

        if "command_id" in payload:
            return payload

        exit_code = payload.get("exit_code")
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            return payload

        stdout_text = self._coerce_text_output(payload.get("stdout"))
        stderr_text = self._coerce_text_output(payload.get("stderr"))

        shell_classification = payload.get("shell_classification")
        shell_validation = payload.get("shell_validation")
        shell_ui = payload.get("shell_ui")
        shell_sandbox = payload.get("shell_sandbox")
        semantic_exit = payload.get("semantic_exit")
        return_code_interpretation = payload.get("return_code_interpretation")
        output_type = payload.get("output_type")
        image_detected = payload.get("image_detected")
        image_media_type = payload.get("image_media_type")
        image_source = payload.get("image_source")
        final_output = payload.get("final_output")
        terminal_image = payload.get("terminal_image")
        if exit_code == 0:
            result: dict[str, Any] = {
                "status": str(payload.get("status") or "done"),
                "success": bool(payload.get("success", True)),
                "ok": bool(payload.get("ok", True)),
                "command_success": bool(payload.get("command_success", True)),
                "exit_code": exit_code,
                "stdout": stdout_text,
                "stdout_truncated": bool(payload.get("stdout_truncated", False)),
                "stderr_truncated": bool(payload.get("stderr_truncated", False)),
                "truncated": bool(payload.get("truncated", False)),
            }
            if stderr_text.strip():
                result["stderr"] = stderr_text
            if isinstance(payload.get("capture_path"), str) and payload.get("capture_path"):
                result["capture_path"] = payload["capture_path"]
            result = self._attach_shell_execution_metadata(
                result,
                shell_classification=shell_classification,
                shell_validation=shell_validation,
                shell_ui=shell_ui,
                shell_sandbox=shell_sandbox,
            )
            if return_code_interpretation:
                result["return_code_interpretation"] = return_code_interpretation
            if semantic_exit:
                result["semantic_exit"] = semantic_exit
            if output_type:
                result["output_type"] = output_type
            if image_detected is not None:
                result["image_detected"] = image_detected
            if image_media_type:
                result["image_media_type"] = image_media_type
            if image_source:
                result["image_source"] = image_source
            if final_output:
                result["final_output"] = final_output
            if terminal_image:
                result["terminal_image"] = terminal_image
            return self._apply_inline_output_budget(result, args=args, command=payload.get("command"))

        result = {
            "status": str(payload.get("status") or "error"),
            "success": bool(payload.get("success", False)),
            "ok": bool(payload.get("ok", False)),
            "command_success": bool(payload.get("command_success", False)),
            "exit_code": exit_code,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_truncated": bool(payload.get("stdout_truncated", False)),
            "stderr_truncated": bool(payload.get("stderr_truncated", False)),
            "truncated": bool(payload.get("truncated", False)),
        }
        process_error = payload.get("process_error")
        is_timeout = bool(payload.get("timeout")) or (
            isinstance(process_error, dict) and str(process_error.get("kind", "")).strip().lower() == "timeout"
        )
        if is_timeout:
            error_text = self._coerce_text_output(payload.get("error"))
            if error_text:
                result["error"] = error_text
            error_code = self._coerce_text_output(payload.get("error_code"))
            if error_code:
                result["error_code"] = error_code
            result["timeout"] = True
            if isinstance(process_error, dict) and process_error:
                result["process_error"] = process_error
        if isinstance(payload.get("capture_path"), str) and payload.get("capture_path"):
            result["capture_path"] = payload["capture_path"]
        if isinstance(payload.get("capture_error"), str) and payload.get("capture_error"):
            result["capture_error"] = payload["capture_error"]
        result = self._attach_shell_execution_metadata(
            result,
            shell_classification=shell_classification,
            shell_validation=shell_validation,
            shell_ui=shell_ui,
            shell_sandbox=shell_sandbox,
        )
        if return_code_interpretation:
            result["return_code_interpretation"] = return_code_interpretation
        if semantic_exit:
            result["semantic_exit"] = semantic_exit
        if output_type:
            result["output_type"] = output_type
        if image_detected is not None:
            result["image_detected"] = image_detected
        if image_media_type:
            result["image_media_type"] = image_media_type
        if image_source:
            result["image_source"] = image_source
        if final_output:
            result["final_output"] = final_output
        if terminal_image:
            result["terminal_image"] = terminal_image
        return self._apply_inline_output_budget(result, args=args, command=payload.get("command"))

    def _resolve_capture_config(
        self,
        args: dict[str, Any],
        *,
        effective_cwd: str,
        shell_config: Any,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        capture_path_raw = self._get_arg(args, "capture_path")
        if capture_path_raw is None:
            return None, None
        if not isinstance(capture_path_raw, str):
            return None, {"error": "Invalid capture_path: must be a string", "status": "error", "success": False}

        capture_path_text = capture_path_raw.strip()
        if not capture_path_text:
            return None, {"error": "capture_path must not be empty", "status": "error", "success": False}

        capture_streams_raw = self._get_arg(args, "capture_streams", default="combined")
        if capture_streams_raw is None:
            capture_streams_raw = "combined"
        if not isinstance(capture_streams_raw, str):
            return None, {"error": "Invalid capture_streams: must be a string", "status": "error", "success": False}
        capture_streams = capture_streams_raw.strip().lower() or "combined"

        overwrite_capture, overwrite_capture_error = self._parse_bool_arg(
            self._get_arg(args, "overwrite_capture", default=True),
            field="overwrite_capture",
            default=True,
        )
        if overwrite_capture_error:
            return None, {"error": overwrite_capture_error, "status": "error", "success": False}

        return resolve_capture_config(
            capture_path_text=capture_path_text,
            capture_streams=capture_streams,
            overwrite_capture=overwrite_capture,
            effective_cwd=effective_cwd,
            allowed_working_directories=getattr(shell_config, "allowed_working_directories", []) or [],
        )

    @staticmethod
    def _capture_allows_stream(capture_config: dict[str, Any] | None, stream_name: str) -> bool:
        if not isinstance(capture_config, dict):
            return False
        mode = str(capture_config.get("streams", "combined")).strip().lower()
        if mode == "combined":
            return stream_name in {"stdout", "stderr"}
        return mode == stream_name

    def _write_capture_bytes(
        self,
        capture_config: dict[str, Any] | None,
        *,
        stream_name: str,
        chunk: bytes,
    ) -> None:
        if not isinstance(capture_config, dict):
            return
        if capture_config.get("error"):
            return
        if not chunk or not self._capture_allows_stream(capture_config, stream_name):
            return
        capture_path = capture_config.get("path")
        if not isinstance(capture_path, str) or not capture_path:
            return
        try:
            with Path(capture_path).open("ab") as handle:
                handle.write(chunk)
        except OSError as exc:
            capture_config["error"] = f"{type(exc).__name__}: {exc}"

    def _write_capture_result(
        self,
        capture_config: dict[str, Any] | None,
        *,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        if not isinstance(capture_config, dict):
            return
        self._write_capture_bytes(capture_config, stream_name="stdout", chunk=stdout)
        self._write_capture_bytes(capture_config, stream_name="stderr", chunk=stderr)

    def _capture_config_for_command(self, pid: str) -> dict[str, Any] | None:
        meta = self._bg_meta.get(pid) or {}
        capture_config = meta.get("capture")
        if isinstance(capture_config, dict):
            return capture_config
        return None

    @staticmethod
    def _build_text_tail(value: str, *, tail_chars: int) -> tuple[str, bool]:
        truncated = len(value) > tail_chars if tail_chars >= 0 else False
        if not truncated:
            return value[-tail_chars:] if tail_chars > 0 else "", False
        tail = value[-tail_chars:] if tail_chars > 0 else ""
        return tail, True

    def _run_and_wait_tail_result(
        self,
        payload: dict[str, Any],
        *,
        tail_chars: int,
    ) -> dict[str, Any]:
        stdout_text = self._coerce_text_output(payload.get("stdout"))
        stderr_text = self._coerce_text_output(payload.get("stderr"))
        shell_ui = payload.get("shell_ui") if isinstance(payload.get("shell_ui"), dict) else None
        if shell_ui is not None:
            build_shell_diff_evidence(
                command=self._coerce_text_output(payload.get("command")),
                stdout_text=stdout_text,
                stdout_truncated=False,
                shell_ui=shell_ui,
            )

        stdout_tail, stdout_truncated = self._build_text_tail(stdout_text, tail_chars=tail_chars)
        stderr_tail, stderr_truncated = self._build_text_tail(stderr_text, tail_chars=tail_chars)
        persisted = self._persist_large_shell_output(
            stdout_text=stdout_text,
            stderr_text=stderr_text,
            command=payload.get("command"),
            exit_code=payload.get("exit_code"),
            output_preview_chars=tail_chars,
            persist_when_truncated=stdout_truncated or stderr_truncated,
        )

        exit_code = payload.get("exit_code")
        status = str(payload.get("status") or "error")
        semantic_exit = payload.get("semantic_exit")
        semantic_treat_as = (
            str(semantic_exit.get("treat_as") or "").strip().lower()
            if isinstance(semantic_exit, dict)
            else ""
        )
        if (
            semantic_treat_as == "neutral"
            and isinstance(exit_code, int)
            and not isinstance(exit_code, bool)
            and not bool(payload.get("timeout"))
            and payload.get("tool_error") is None
        ):
            status = "done"

        error_code = payload.get("error_code")
        has_failure_contract = (
            bool(payload.get("timeout"))
            or payload.get("tool_error") is not None
            or (isinstance(error_code, str) and bool(error_code.strip()))
            or (status == "error" and (payload.get("success") is False or payload.get("ok") is False))
        )
        ok = bool(payload.get("ok", payload.get("success")))
        if has_failure_contract:
            ok = False
        command_success = bool(payload.get("command_success", payload.get("success")))
        if has_failure_contract:
            command_success = False
        error_text = payload.get("error")
        process_error = payload.get("process_error")
        if not error_text and isinstance(process_error, dict):
            process_message = process_error.get("message")
            if isinstance(process_message, str) and process_message.strip():
                error_text = process_message

        result: dict[str, Any] = {
            "status": status,
            "success": ok,
            "ok": ok,
            "command_success": command_success,
            "exit_code": exit_code,
            "stdout_tail": stdout_tail,
            "stderr_tail": stderr_tail,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "truncated": stdout_truncated or stderr_truncated,
            "error": error_text,
            "tool_error": payload.get("tool_error"),
            "process_error": process_error,
        }
        if isinstance(error_code, str) and error_code.strip():
            result["error_code"] = error_code
        if bool(payload.get("timeout")):
            result["timeout"] = True
        if persisted:
            result.update(persisted)

        for key in (
            "command_id",
            "message",
            "auto_background",
            "wait_ms_before_async",
            "durability_mode",
            "durability_warning",
            "hint",
            "recovery_hint",
            "requested_cwd",
            "resolved_cwd",
            "effective_cwd",
            "input_supported",
            "stdin_mode",
            "capture_path",
            "capture_error",
            "duration_ms",
            "started_at",
            "completed_at",
            "interpreter_executable",
            "dependency_recovery",
            "return_code_interpretation",
            "semantic_exit",
            "output_type",
            "image_detected",
            "image_media_type",
            "image_source",
            "final_output",
            "terminal_image",
            "heartbeat",
            "process_tree",
            "process_supervision",
            "supervision_warning",
            "mount_resolution",
            # Resolved shell profile self-report: the interpreter is a user
            # setting (auto can fall through to cmd.exe), so the model can only
            # learn its environment from per-execution evidence. One short field
            # prevents whole failed-retry cycles of shell-idiom guessing.
            "profile",
        ):
            value = payload.get(key)
            if value is not None:
                result[key] = value
        result = self._attach_shell_execution_metadata(
            result,
            shell_classification=payload.get("shell_classification"),
            shell_validation=payload.get("shell_validation"),
            shell_ui=payload.get("shell_ui"),
            shell_sandbox=payload.get("shell_sandbox"),
        )
        return self._omit_none_fields(result)

    async def _run_and_wait(
        self,
        args: dict[str, Any],
        shell_config: Any,
        *,
        tool_name: str = "shell",
        mount_context: dict[str, Any] | None = None,
        wake_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tail_chars, tail_chars_error = self._parse_int_arg(
            self._get_arg(args, "return_logs_tail", default=self._DEFAULT_RUN_AND_WAIT_TAIL_CHARS),
            field="return_logs_tail",
            minimum=0,
            maximum=self._MAX_RUN_AND_WAIT_TAIL_CHARS,
            default=self._DEFAULT_RUN_AND_WAIT_TAIL_CHARS,
        )
        if tail_chars_error:
            return {"error": tail_chars_error, "status": "error", "success": False, "ok": False, "command_success": False}

        run_args = dict(args)
        explicit_wait_before_async = "wait_ms_before_async" in run_args
        run_args.pop("_force_foreground", None)
        run_args["background"] = False
        # Bounded foreground observation: a command that outlives the cap is
        # promoted to background (command_id + auto-wake) rather than killed by
        # the execution deadline. Forcing _force_foreground here made the
        # promotion branch unreachable and turned every long command into
        # discarded work on timeout.
        if not explicit_wait_before_async:
            run_args["wait_ms_before_async"] = self._RUN_AND_WAIT_FOREGROUND_CAP_MS
        payload = await self._run_command(
            run_args,
            shell_config,
            tool_name=tool_name,
            action="run_and_wait",
            mount_context=mount_context,
            wake_context=wake_context,
        )
        if not isinstance(payload, dict):
            return {
                "status": "error",
                "success": False,
                "ok": False,
                "command_success": False,
                "error": "Invalid shell result",
                "tool_error": "Invalid shell result",
            }


        result = self._run_and_wait_tail_result(payload, tail_chars=tail_chars)
        if payload.get("execution_environment"):
            result["execution_environment"] = payload["execution_environment"]
        return result

    @classmethod
    def _resolve_log_compaction(cls, args: dict[str, Any], *, view: str) -> tuple[bool, bool, int | None]:
        default_max_chunk_chars = 4000 if view == "compact" else None
        defaults = (True, True, default_max_chunk_chars)
        return_logs_tail = args.get("return_logs_tail")
        if return_logs_tail is not None:
            if isinstance(return_logs_tail, bool) or not isinstance(return_logs_tail, int):
                raise ValueError("return_logs_tail must be an integer")
            if return_logs_tail < 0 or return_logs_tail > cls._MAX_INLINE_OUTPUT_CHARS:
                raise ValueError(f"return_logs_tail must be between 0 and {cls._MAX_INLINE_OUTPUT_CHARS}")
            default_max_chunk_chars = return_logs_tail
            defaults = (True, True, default_max_chunk_chars)
        raw = args.get("log_compaction")
        if raw is None:
            return defaults
        if not isinstance(raw, dict):
            raise ValueError("log_compaction must be an object")

        strip_prompt = raw.get("strip_shell_prompt", defaults[0])
        normalize_newline = raw.get("normalize_newline", defaults[1])
        max_chunk_chars = raw.get("max_chunk_chars", defaults[2])

        if not isinstance(strip_prompt, bool):
            raise ValueError("log_compaction.strip_shell_prompt must be a boolean")
        if not isinstance(normalize_newline, bool):
            raise ValueError("log_compaction.normalize_newline must be a boolean")
        if max_chunk_chars is not None:
            if isinstance(max_chunk_chars, bool) or not isinstance(max_chunk_chars, int):
                raise ValueError("log_compaction.max_chunk_chars must be an integer")
            if max_chunk_chars < 128 or max_chunk_chars > 20000:
                raise ValueError("log_compaction.max_chunk_chars must be between 128 and 20000")
        return strip_prompt, normalize_newline, max_chunk_chars

    def _strip_prompt_line(self, text: str, *, platform: str) -> str:
        if not text:
            return text
        lines = text.splitlines(keepends=True)
        kept: list[str] = []
        prompt_re = self._WIN_PROMPT_LINE_RE if str(platform).lower().startswith("win") else self._POSIX_PROMPT_LINE_RE
        for line in lines:
            normalized = line.rstrip("\r\n")
            if prompt_re.match(normalized):
                continue
            kept.append(line)
        return "".join(kept)

    def _compact_text_chunk(
        self,
        value: Any,
        *,
        strip_prompt: bool,
        normalize_newline: bool,
        max_chunk_chars: int | None,
        platform: str,
    ) -> tuple[Any, bool]:
        if not isinstance(value, str):
            return value, False
        text = value
        if normalize_newline:
            text = text.replace("\r\n", "\n").replace("\r", "\n")
        if strip_prompt:
            text = self._strip_prompt_line(text, platform=platform)
        if max_chunk_chars is not None and len(text) > max_chunk_chars:
            return text[-max_chunk_chars:], True
        return text, False

    def _apply_log_compaction(
        self,
        payload: dict[str, Any],
        *,
        action: str,
        args: dict[str, Any],
        view: str,
    ) -> dict[str, Any]:
        if action not in {"logs", "status", "input", "kill"}:
            return payload
        strip_prompt, normalize_newline, max_chunk_chars = self._resolve_log_compaction(args, view=view)
        platform = str(payload.get("platform") or sys.platform)
        truncated_streams: list[str] = []
        truncated_chunks = 0

        for key in ("stdout", "stderr"):
            payload[key], stream_truncated = self._compact_text_chunk(
                payload.get(key),
                strip_prompt=strip_prompt,
                normalize_newline=normalize_newline,
                max_chunk_chars=max_chunk_chars,
                platform=platform,
            )
            if stream_truncated:
                payload[f"{key}_truncated"] = True
                truncated_streams.append(key)

        logs = payload.get("logs")
        if isinstance(logs, list):
            compact_logs: list[dict[str, Any]] = []
            for entry in logs:
                if not isinstance(entry, dict):
                    continue
                compact_entry = dict(entry)
                compact_entry["chunk"], chunk_truncated = self._compact_text_chunk(
                    entry.get("chunk"),
                    strip_prompt=strip_prompt,
                    normalize_newline=normalize_newline,
                    max_chunk_chars=max_chunk_chars,
                    platform=platform,
                )
                if chunk_truncated:
                    compact_entry["chunk_truncated"] = True
                    compact_entry["chunk_truncation_strategy"] = "tail"
                    truncated_chunks += 1
                if view == "compact":
                    compact_entry.pop("ts", None)
                compact_logs.append(compact_entry)
            payload["logs"] = compact_logs

        if truncated_streams or truncated_chunks:
            payload["truncated"] = True
            logs_meta = payload.get("logs_meta")
            if isinstance(logs_meta, dict):
                updated_logs_meta = dict(logs_meta)
            else:
                updated_logs_meta = {}
            chunk_truncation: dict[str, Any] = {
                "strategy": "tail",
                "max_chunk_chars": max_chunk_chars,
            }
            if truncated_chunks:
                chunk_truncation["truncated_chunks"] = truncated_chunks
            if truncated_streams:
                chunk_truncation["truncated_streams"] = truncated_streams
            updated_logs_meta["chunk_truncation"] = chunk_truncation
            payload["logs_meta"] = updated_logs_meta

        return payload

    @staticmethod
    def _compact_dict(value: dict[str, Any]) -> dict[str, Any]:
        return {key: item for key, item in value.items() if item is not None}

    @classmethod
    def _resolve_shell_result_kind(cls, action: str, payload: dict[str, Any]) -> str:
        action_text = str(action or "run").strip().lower()
        status = str(payload.get("status") or "").strip().lower()
        has_command_id = bool(str(payload.get("command_id") or "").strip())
        if action_text in {"run", "run_and_wait"}:
            if has_command_id and (
                payload.get("command_pending") is True
                or payload.get("auto_background") is True
                or status in {"pending", "running"}
            ):
                return "background_start"
            if payload.get("tool_error") or (
                status == "error"
                and "exit_code" not in payload
                and not payload.get("stdout")
                and not payload.get("stderr")
            ):
                return "tool_error"
            return "foreground_result"
        if action_text == "status":
            return "background_status"
        if action_text == "logs":
            return "background_logs"
        if action_text == "input":
            return "background_input"
        if action_text == "kill":
            return "background_control"
        return "action_result"

    @classmethod
    def _execution_contract_for_shell_result_kind(cls, result_kind: str) -> str:
        return {
            "foreground_result": "foreground_command",
            "background_start": "background_command_start",
            "background_status": "background_command_status",
            "background_logs": "background_command_logs",
            "background_input": "background_command_input",
            "background_control": "background_command_control",
            "tool_error": "tool_error",
        }.get(result_kind, "action_result")

    @classmethod
    def _attach_shell_result_contract(cls, payload: dict[str, Any], *, action: str) -> dict[str, Any]:
        enriched = dict(payload)
        action_text = str(action or "run").strip().lower() or "run"
        result_kind = str(enriched.get("shell_result_kind") or "").strip()
        if not result_kind:
            result_kind = cls._resolve_shell_result_kind(action_text, enriched)
        enriched.setdefault("action", action_text)
        enriched.setdefault("shell_result_kind", result_kind)
        enriched.setdefault("execution_contract", cls._execution_contract_for_shell_result_kind(result_kind))

        status = str(enriched.get("status") or "").strip().lower()
        if status == "timeout":
            # A timeout is supervisor-owned termination, not a subprocess business
            # exit. Normalize every public exit-code projection at the final boundary.
            enriched.pop("exit_code", None)
            enriched.pop("process_exit_code", None)
            for nested_key in ("process_error", "process_outcome"):
                nested = enriched.get(nested_key)
                if isinstance(nested, dict) and "exit_code" in nested:
                    normalized_nested = dict(nested)
                    normalized_nested.pop("exit_code", None)
                    enriched[nested_key] = normalized_nested
        has_process_outcome_owner = isinstance(enriched.get("process_outcome"), dict)
        should_project_process_outcome = (
            not has_process_outcome_owner
            and (
                isinstance(enriched.get("exit_code"), int)
                or bool(enriched.get("terminated"))
                or bool(enriched.get("exit_reason"))
                or status in SHELL_FINAL_STATUS_SET
            )
        )
        if should_project_process_outcome:
            process_outcome = cls._compact_dict(
                {
                    "status": enriched.get("status"),
                    "exit_code": enriched.get("exit_code"),
                    "exit_reason": enriched.get("exit_reason"),
                    "terminated": enriched.get("terminated"),
                }
            )
            if process_outcome:
                enriched["process_outcome"] = process_outcome
        return enriched

    @classmethod
    def _summarize_process_tree_cleanup(cls, cleanup: Any) -> dict[str, Any] | None:
        if not isinstance(cleanup, dict) or not cleanup:
            return None
        before = cleanup.get("before") if isinstance(cleanup.get("before"), dict) else {}
        after = cleanup.get("after") if isinstance(cleanup.get("after"), dict) else {}
        summary = cls._compact_dict(
            {
                "status": cleanup.get("status"),
                "cleanup_complete": cleanup.get("cleanup_complete"),
                "residual_count": cleanup.get("residual_count"),
                "signal": cleanup.get("signal"),
                "process_count_before": before.get("process_count") if isinstance(before, dict) else None,
                "descendant_count_before": before.get("descendant_count") if isinstance(before, dict) else None,
                "after_available": after.get("available") if isinstance(after, dict) else None,
                "after_reason": after.get("reason") if isinstance(after, dict) else None,
            }
        )
        return summary or None

    @classmethod
    def _summarize_runtime_heartbeat(cls, heartbeat: Any) -> dict[str, Any] | None:
        if not isinstance(heartbeat, dict) or not heartbeat:
            return None
        tree = heartbeat.get("process_tree") if isinstance(heartbeat.get("process_tree"), dict) else {}
        summary = cls._compact_dict(
            {
                "running": heartbeat.get("running"),
                "elapsed_ms": heartbeat.get("elapsed_ms"),
                "idle_ms": heartbeat.get("idle_ms"),
                "stdout_bytes": heartbeat.get("stdout_bytes"),
                "stderr_bytes": heartbeat.get("stderr_bytes"),
                "process_tree_available": tree.get("available") if isinstance(tree, dict) else None,
                "process_tree_reason": tree.get("reason") if isinstance(tree, dict) else None,
                "process_count": tree.get("process_count") if isinstance(tree, dict) else None,
                "descendant_count": tree.get("descendant_count") if isinstance(tree, dict) else None,
                "rss_total_mb": tree.get("rss_total_mb") if isinstance(tree, dict) else None,
                "cpu_total_percent": tree.get("cpu_total_percent") if isinstance(tree, dict) else None,
            }
        )
        return summary or None

    @classmethod
    def _summarize_process_supervision(cls, process_tree: Any) -> dict[str, Any] | None:
        if not isinstance(process_tree, dict) or not process_tree:
            return None
        escaped = process_tree.get("escaped_processes") if isinstance(process_tree.get("escaped_processes"), dict) else None
        if not escaped:
            return None
        escaped_count = int(escaped.get("escaped_count") or 0)
        if escaped_count <= 0:
            return None
        # Diagnostic identity is not kill authority. Never project command lines,
        # environment/ownership tokens or supervisor credentials from raw rows.
        rows = escaped.get("escaped_processes") or []
        safe_rows = [
            cls._compact_dict({key: row.get(key) for key in (
                "pid", "create_time", "exe", "parent_pid_match", "ownership_token_match",
            )})
            for row in rows[:5] if isinstance(row, dict)
        ]
        root = process_tree.get("root") or {}
        omitted = max(0, escaped_count - len(safe_rows))
        return cls._compact_dict(
            {
                "status": "escaped_processes_detected",
                "supervision_success": False,
                "escaped_process_count": escaped_count,
                "scan_strategy": escaped.get("scan_strategy"),
                "root": cls._compact_dict({key: root.get(key) for key in ("pid", "create_time")}),
                "command_id": process_tree.get("command_id"),
                "owner_instance_id": process_tree.get("owner_instance_id"),
                "escaped_processes": safe_rows,
                "omitted_process_count": omitted,
                "truncated": bool(escaped.get("truncated")) or omitted > 0,
            }
        )

    async def _attach_escaped_process_scan(
        self,
        payload: dict[str, Any],
        process_tree: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not isinstance(process_tree, dict) or not process_tree:
            return payload
        root_identity = process_tree.get("root") if isinstance(process_tree.get("root"), dict) else None
        # Best-effort observability scan (kill paths do their own identity
        # checks).  Run it OFF the event loop via a worker thread so the full
        # psutil.process_iter never freezes every other coroutine, and use
        # settle_seconds=0.0 so it does not sleep 1s on the hot path (the settle
        # re-scan fired precisely in the common no-escape case, adding ~1s of
        # latency to EVERY foreground command).
        escaped = await asyncio.to_thread(
            collect_potential_escaped_processes,
            root_identity,
            command_text=str(payload.get("command") or payload.get("command_text") or ""),
            settle_seconds=0.0,
        )
        if int(escaped.get("escaped_count") or 0) <= 0:
            return payload
        enriched_tree = dict(process_tree)
        enriched_tree["escaped_processes"] = escaped
        enriched = dict(payload)
        enriched["process_tree"] = enriched_tree
        enriched["process_supervision"] = self._summarize_process_supervision(enriched_tree)
        enriched["supervision_warning"] = "Detached or escaped child processes are still running after the root command exited."
        return enriched

    @classmethod
    def _attach_kill_action_outcome(cls, payload: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(payload)
        if "success" in enriched:
            enriched.setdefault("action_success", bool(enriched.get("success")))
        if "exit_code" in enriched:
            enriched.setdefault("process_exit_code", enriched.get("exit_code"))
        action_success = enriched.get("action_success")
        action_outcome = enriched.get("action_outcome") if isinstance(enriched.get("action_outcome"), dict) else None
        if action_success is not None:
            # The public success/ok fields describe whether the kill control action was
            # applied. The prior subprocess outcome remains under process_outcome.
            enriched["success"] = bool(action_success)
            enriched["ok"] = bool(action_success)
            if action_success is True:
                enriched.pop("error", None)
                enriched.pop("tool_error", None)
                enriched.pop("process_error", None)
        if action_outcome is None:
            action_outcome = cls._compact_dict(
                {
                    "action": "kill",
                    "success": action_success,
                    "status": "applied" if action_success is True else ("failed" if action_success is False else None),
                    "message": enriched.get("message"),
                }
            )
        if action_outcome:
            enriched["action_outcome"] = action_outcome
        terminated_by_user = bool(enriched.get("terminated")) or str(enriched.get("exit_reason") or "") == "user_terminate"
        if terminated_by_user:
            # Kill success belongs to action_success/action_outcome. command_success remains the subprocess
            # business outcome, so an explicitly terminated command should not be projected as a successful
            # command completion, nor should process_exit_code=1 be confused with a failed kill action.
            enriched["command_success"] = False
        process_outcome = cls._compact_dict(
            {
                "status": enriched.get("status"),
                "exit_code": enriched.get("exit_code"),
                "exit_reason": enriched.get("exit_reason"),
                "terminated": enriched.get("terminated"),
            }
        )
        if process_outcome:
            enriched.setdefault("process_outcome", process_outcome)
        return enriched

    def _compact_response(
        self,
        payload: dict[str, Any],
        *,
        view: str,
        action: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return payload

        effective_cwd = payload.get("effective_cwd")
        if isinstance(effective_cwd, str) and effective_cwd:
            payload = dict(payload)
            payload["resolved_cwd"] = effective_cwd
        payload = self._apply_log_compaction(payload, action=action, args=args, view=view)
        payload = {key: value for key, value in payload.items() if key not in self._INTERNAL_RESULT_KEYS}
        if action == "kill":
            payload = self._attach_kill_action_outcome(payload)
        payload = self._attach_shell_result_contract(payload, action=action)
        if view == "compact":
            heartbeat_summary = self._summarize_runtime_heartbeat(payload.get("heartbeat"))
            if heartbeat_summary:
                payload = dict(payload)
                payload["heartbeat"] = heartbeat_summary
            supervision_summary = self._summarize_process_supervision(payload.get("process_tree"))
            if supervision_summary:
                payload = dict(payload)
                payload["process_supervision"] = supervision_summary
            cleanup_summary = self._summarize_process_tree_cleanup(payload.get("tree_cleanup"))
            if cleanup_summary:
                payload = dict(payload)
                payload["process_cleanup"] = cleanup_summary
            payload = {key: value for key, value in payload.items() if key not in self._COMPACT_DROP_KEYS}
        return self._omit_none_fields(payload)

    @classmethod
    def _expand_env_placeholders(cls, value: str, env: dict[str, str], platform: str) -> str:
        text = str(value)
        if platform == "win32":
            return cls._WIN_ENV_PATTERN.sub(lambda m: env.get(m.group(1), m.group(0)), text)
        return cls._POSIX_ENV_PATTERN.sub(lambda m: env.get(m.group(1) or m.group(2) or "", m.group(0)), text)

    async def _run_command(
        self,
        args: dict[str, Any],
        shell_config: Any,
        *,
        tool_name: str = "shell",
        action: str = "run",
        mount_context: dict[str, Any] | None = None,
        wake_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a command."""
        self._cleanup_stale_commands()

        output_watch_spec, _ = parse_shell_output_watch_spec(args)
        if output_watch_spec is not None and not (wake_context or {}).get("execution_id"):
            return self._build_action_validation_error(
                action=action,
                error_code="notify_pattern_requires_parent_execution",
                message=(
                    "notify_pattern wakes the calling AI execution, but this call has no parent execution. "
                    "Poll shell.logs instead."
                ),
            )

        project_config = project_filesystem_config(_CURRENT_COMMAND_RUNNER_CONTEXT.get())
        if project_config is not None:
            if args.get("background") or args.get("capture_path"):
                return {"success": False, "status": "error", "error_code": "shell_filesystem_scope.unsupported",
                        "error": "Project Docker currently supports foreground execution without host capture_path only."}
            if args.get("profile") not in (None, "auto", "posix"):
                return {"success": False, "status": "error", "error_code": "shell_filesystem_scope.profile",
                        "error": "Project Docker executes Linux /bin/sh; use profile=posix or omit profile."}
        semantic_args = dict(args)
        if project_config is not None and semantic_args.get("script_text") and not semantic_args.get("interpreter"):
            if semantic_args.get("script_language") in (None, "python", "py", "python3"):
                semantic_args["interpreter"] = "python3"
        semantic_args["action"] = action
        shell_semantic = analyze_shell_execution_input(
            tool_name=tool_name,
            tool_args=semantic_args,
            platform="linux" if project_config is not None else sys.platform,
        )
        if shell_semantic.plan_error:
            return shell_semantic.plan_error
        if shell_semantic.plan is None:
            return {"error": "Invalid shell execution plan", "status": "error", "success": False}

        execution_plan = {
            "command": shell_semantic.plan.command,
            "stdin_text": shell_semantic.plan.stdin_text,
            "stdin_encoding": shell_semantic.plan.stdin_encoding,
            "profile_hint": shell_semantic.plan.profile_hint,
            "env_overrides": dict(shell_semantic.plan.env_overrides),
            "execution_language": shell_semantic.plan.execution_language,
            "interpreter_reference": shell_semantic.plan.interpreter_reference,
            "interpreter_provenance": shell_semantic.plan.interpreter_provenance,
            "script_file_text": shell_semantic.plan.script_file_text,
            "script_file_suffix": shell_semantic.plan.script_file_suffix,
        }
        command = execution_plan["command"]
        if project_config is not None and execution_plan.get("script_file_text") is not None:
            return {"success": False, "status": "error", "error_code": "shell_filesystem_scope.unsupported",
                    "error": "Project Docker supports script_text over stdin, but not simultaneous script_text and separate stdin_text."}
        temp_script_file_path: str | None = None
        shell_validation = shell_semantic.shell_validation
        shell_classification = shell_semantic.shell_classification
        shell_ui = shell_semantic.shell_ui
        shell_sandbox = describe_shell_sandbox(shell_config, platform=sys.platform)
        shell_mount_metadata: dict[str, Any] = {}
        run_options = self._resolve_run_options(args, shell_config)
        defer_recovery_projection = False
        # Requested vs effective profile: Project Docker always executes Linux /bin/sh,
        # so the host default profile must not be reported as the running shell.
        profile_state: dict[str, str | None] = {"requested": None, "effective": None}

        def with_shell_execution_metadata(payload: dict[str, Any]) -> dict[str, Any]:
            enriched = dict(payload)
            execution_language = str(execution_plan.get("execution_language") or "").strip().lower()
            if execution_language == "python" and not defer_recovery_projection:
                recovery = build_python_dependency_recovery(
                    stderr_text=self._coerce_text_output(enriched.get("stderr") or enriched.get("stderr_tail")),
                    command_exit_code=enriched.get("exit_code"),
                    execution_language=execution_language,
                    interpreter_reference=execution_plan.get("interpreter_reference"),
                    interpreter_executable=execution_plan.get("interpreter_executable"),
                    effective_cwd=enriched.get("effective_cwd"),
                )
                if recovery is not None:
                    enriched["dependency_recovery"] = recovery
                    recovery_environment = recovery.get("environment")
                    if isinstance(recovery_environment, dict):
                        interpreter_executable = recovery_environment.get("python_executable")
                        if isinstance(interpreter_executable, str) and interpreter_executable:
                            enriched["interpreter_executable"] = interpreter_executable
            enriched = self._attach_shell_execution_metadata(
                enriched,
                shell_classification=shell_classification,
                shell_validation=shell_validation,
                shell_ui=shell_ui,
                shell_sandbox=shell_sandbox,
            )
            if shell_mount_metadata:
                enriched.update(shell_mount_metadata)
            if project_config is not None:
                container_roots = [
                    f"/workspace/root{index}" for index, _root in enumerate(shell_sandbox.get("host_roots") or [])
                ]
                enriched["execution_environment"] = {"backend": "docker", "os": "linux",
                    "effective_shell": "/bin/sh",
                    "requested_profile": profile_state.get("requested"),
                    "effective_profile": profile_state.get("effective"),
                    "cwd": shell_sandbox.get("container_cwd"), "image_id": shell_sandbox.get("image_id"),
                    "network": shell_sandbox.get("network"), "read_only": project_config.read_only,
                    "temporary_storage_lifetime": "invocation", "background_supported": False,
                    "workspace_persists": True,
                    "persistent_paths": container_roots,
                    "temporary_paths": ["/tmp"],
                    "storage_guidance": (
                        "Each call is a fresh --rm container with a container-local /tmp tmpfs, so files written "
                        "to /tmp are gone by the next call. Write anything that must survive across calls under "
                        f"{container_roots[0] if container_roots else '/workspace/root0'} "
                        "(a bind mount of the host project root). Background execution is unavailable here."
                    )}
            elif uses_local_project_workspace(_CURRENT_COMMAND_RUNNER_CONTEXT.get()):
                enriched["execution_environment"] = {"backend": "local", "filesystem_isolation": False,
                    "background_supported": False, "cwd": enriched.get("effective_cwd")}
            if run_options.get("timeout_input_unit") == "milliseconds_compat":
                warnings = list(enriched.get("warnings") or [])
                note = (
                    f"timeout={run_options.get('timeout_input_value')}ms was normalized "
                    f"to {run_options['timeout']} second(s)."
                )
                if note not in warnings:
                    warnings.append(note)
                enriched["warnings"] = warnings
                enriched["timeout_input_unit"] = "milliseconds_compat"
                enriched["timeout_seconds"] = run_options["timeout"]
            return enriched

        if str(shell_validation.get("decision") or "pass").strip().lower() == "deny":
            return self._build_shell_validation_denied_payload(
                shell_validation=shell_validation,
                shell_classification=shell_classification,
                shell_ui=shell_ui,
                shell_sandbox=shell_sandbox,
            )

        is_background, is_background_error = self._parse_bool_arg(
            run_options["is_background_raw"],
            field="background",
            default=False,
        )
        if is_background_error:
            return with_shell_execution_metadata({"error": is_background_error, "status": "error", "success": False})
        run_options["is_background"] = is_background

        timeout_input_unit = "seconds"
        timeout_raw = run_options["timeout"]
        if (
            isinstance(timeout_raw, int)
            and not isinstance(timeout_raw, bool)
            and timeout_raw > 86400
            and timeout_raw <= 86400 * 1000
        ):
            run_options["timeout_input_value"] = timeout_raw
            timeout_raw = max(1, (timeout_raw + 999) // 1000)
            timeout_input_unit = "milliseconds_compat"

        timeout, timeout_error = self._parse_int_arg(
            timeout_raw,
            field="timeout",
            minimum=1,
            maximum=86400,
            default=60,
        )
        if timeout_error:
            return with_shell_execution_metadata({"error": timeout_error, "status": "error", "success": False})
        run_options["timeout"] = timeout
        run_options["timeout_input_unit"] = timeout_input_unit

        wait_ms_before_async, wait_ms_before_async_error = self._parse_int_arg(
            run_options["wait_ms_before_async"],
            field="wait_ms_before_async",
            minimum=0,
            maximum=self._MAX_WAIT_MS,
            default=0,
        )
        if wait_ms_before_async_error:
            return with_shell_execution_metadata({"error": wait_ms_before_async_error, "status": "error", "success": False})
        run_options["wait_ms_before_async"] = wait_ms_before_async

        return_logs_tail, return_logs_tail_error = self._parse_int_arg(
            self._get_arg(args, "return_logs_tail", default=self._DEFAULT_INLINE_OUTPUT_CHARS),
            field="return_logs_tail",
            minimum=0,
            maximum=self._MAX_INLINE_OUTPUT_CHARS,
            default=self._DEFAULT_INLINE_OUTPUT_CHARS,
        )
        if return_logs_tail_error:
            return with_shell_execution_metadata({"error": return_logs_tail_error, "status": "error", "success": False})
        args = dict(args)
        args["return_logs_tail"] = return_logs_tail

        force_foreground = (project_config is not None
                            or uses_local_project_workspace(_CURRENT_COMMAND_RUNNER_CONTEXT.get())
                            or bool(args.get("_force_foreground")))
        if force_foreground or run_options["is_background"]:
            run_options["wait_ms_before_async"] = 0
        elif run_options["wait_ms_before_async"] > 0:
            timeout_ms = int(run_options["timeout"] * 1000)
            if timeout_ms < run_options["wait_ms_before_async"]:
                run_options["wait_ms_before_async"] = 0

        env_vars = run_options["env_vars"]
        if env_vars is None:
            env_vars = {}
        if not isinstance(env_vars, dict):
            return with_shell_execution_metadata({"error": "Invalid env: must be an object", "status": "error", "success": False})

        env_overlay_vars = run_options["env_overlay_vars"]
        if env_overlay_vars is None:
            env_overlay_vars = {}
        if not isinstance(env_overlay_vars, dict):
            return with_shell_execution_metadata({"error": "Invalid env_overlay: must be an object", "status": "error", "success": False})

        inherit_env, inherit_env_error = self._parse_bool_arg(
            run_options["inherit_env_raw"],
            field="inherit_env",
            default=True,
        )
        if inherit_env_error:
            return with_shell_execution_metadata({"error": inherit_env_error, "status": "error", "success": False})
        run_options["inherit_env"] = inherit_env

        merged_env_vars: dict[str, Any] = {}
        merged_env_vars.update(env_vars)
        merged_env_vars.update(env_overlay_vars)
        merged_env_vars.update(execution_plan.get("env_overrides") or {})
        run_options["env_vars"] = merged_env_vars

        reject_empty_path, allow_explicit_env_reset, env_policy_error = self._resolve_env_policy(args)
        if env_policy_error:
            return with_shell_execution_metadata(env_policy_error)
        if reject_empty_path and not allow_explicit_env_reset:
            path_key = next((k for k in run_options["env_vars"].keys() if str(k).upper() == "PATH"), None)
            path_value = run_options["env_vars"].get(path_key) if path_key is not None else None
            if isinstance(path_value, str) and path_value.strip() == "":
                return with_shell_execution_metadata(
                    {
                        "error": "PATH cannot be empty unless env_policy.allow_explicit_env_reset=true",
                        "status": "error",
                        "success": False,
                    }
                )

        command, temp_script_file_path, script_file_error = self._prepare_script_file_execution(
            execution_plan,
            platform=run_options["platform"],
        )
        if script_file_error:
            return with_shell_execution_metadata(script_file_error)
        execution_plan["command"] = command

        try:
            mount_resolution = prepare_shell_mount_resolution(
                command=command,
                cwd=str(run_options["cwd_input"]) if run_options.get("cwd_input") is not None else None,
                context=mount_context,
            )
        except Exception as exc:
            return with_shell_execution_metadata(
                {
                    "error": f"Shell mount resolution failed: {type(exc).__name__}: {exc}",
                    "error_code": "shell_mount_resolution_failed",
                    "status": "error",
                    "success": False,
                }
            )
        command = mount_resolution.command
        execution_plan["command"] = command
        if mount_resolution.cwd is not None:
            run_options["cwd_input"] = mount_resolution.cwd
        shell_mount_metadata = dict(mount_resolution.metadata or {})

        requested_cwd, effective_cwd, cwd_error = self._resolve_working_directory(
            run_options["cwd_input"],
            shell_config,
        )
        if cwd_error:
            return with_shell_execution_metadata(cwd_error)

        capture_config, capture_error = self._resolve_capture_config(
            args,
            effective_cwd=effective_cwd,
            shell_config=shell_config,
        )
        if capture_error:
            return with_shell_execution_metadata(capture_error)

        profile, encoding, profile_error = self._resolve_profile_and_encoding(
            (
                execution_plan.get("profile_hint")
                if str(run_options["profile_raw"] or "").strip().lower() in {"", "auto"}
                else run_options["profile_raw"]
            ),
            run_options["encoding_raw"],
            tool_name,
            run_options["platform"],
            command=command,
        )
        if profile_error:
            return with_shell_execution_metadata(profile_error)
        profile_state["requested"] = profile
        if project_config is not None and profile != "posix":
            # The container runs Linux /bin/sh no matter what the host default profile is.
            # Report and use the effective shell instead of the requested label.
            profile = "posix"
            encoding, encoding_error = _normalize_encoding(run_options["encoding_raw"], profile, "linux")
            if encoding_error:
                return with_shell_execution_metadata(encoding_error)
        profile_state["effective"] = profile

        env = self._build_execution_env(
            run_options["env_vars"],
            profile,
            run_options["platform"],
            inherit_env=run_options["inherit_env"],
        )
        execution_plan["execution_env"] = env
        launch_command = command
        # PowerShell treats a quoted executable as a string without its call operator.
        # Apply this only to generated script commands, never to direct shell input.
        if (
            args.get("script_text")
            and execution_plan.get("profile_hint") == "win_cmd"
            and profile in {"powershell", "win_powershell"}
            and command.startswith('"')
        ):
            launch_command = f"& {command}"
        # Benchmark bridge: the command is executed inside the task container, so
        # host shell wrapping must not be applied. ``wsl.exe`` and
        # ``powershell.exe`` do not exist in the container, and every command
        # would surface as exit 127 (command not found). The relay hands the raw
        # command to the container's own shell instead.
        bridge_active = os.environ.get("KAIT_BENCH_BRIDGE_PORT", "").strip().isdigit()
        temp_powershell_script_path = None
        if bridge_active:
            wrapped_command = launch_command
        else:
            wrapped_command = launch_command if project_config is not None else _build_shell_command(launch_command, profile, run_options["platform"])
            wrapped_command, temp_powershell_script_path = _prepare_windows_powershell_file_encoding(
                wrapped_command,
                run_options["platform"],
            )
            wrapped_command, temp_powershell_script_path, oversize_error = self._prepare_oversized_windows_command(
                launch_command=launch_command,
                wrapped_command=wrapped_command,
                profile=profile,
                platform=run_options["platform"],
                existing_script_path=temp_powershell_script_path,
            )
            if oversize_error:
                self._cleanup_temp_file(temp_script_file_path)
                return with_shell_execution_metadata(oversize_error)
        command_hint = _build_cmd_cd_hint(command, run_options["platform"], profile)

        sandbox_decision = prepare_shell_sandboxed_execution(
            command=wrapped_command,
            cwd=effective_cwd,
            env=env,
            platform=run_options["platform"],
            shell_config=shell_config,
            **({"project_config": project_config, "env_overrides": run_options["env_vars"],
                "project_network": project_shell_network(_CURRENT_COMMAND_RUNNER_CONTEXT.get()),
                "timeout_seconds": run_options["timeout"]} if project_config is not None else {}),
        )
        shell_sandbox = dict(sandbox_decision.shell_sandbox)
        if not sandbox_decision.allowed:
            return with_shell_execution_metadata(
                {
                    "status": "error",
                    "success": False,
                    "error": sandbox_decision.error_message or "Shell sandbox denied execution",
                    "error_code": sandbox_decision.error_code,
                    "requested_cwd": requested_cwd,
                    "effective_cwd": effective_cwd,
                    "profile": profile,
                    "platform": run_options["platform"],
                }
            )
        if sandbox_decision.prepared is None:
            return with_shell_execution_metadata(
                {
                    "status": "error",
                    "success": False,
                    "error": "Shell sandbox did not produce a prepared execution",
                    "error_code": "shell_sandbox_unavailable",
                    "requested_cwd": requested_cwd,
                    "effective_cwd": effective_cwd,
                    "profile": profile,
                    "platform": run_options["platform"],
                }
            )

        wrapped_command = sandbox_decision.prepared.command
        effective_cwd = sandbox_decision.prepared.cwd
        env = dict(sandbox_decision.prepared.env)

        try:
            process = await self._create_shell_subprocess(
                sandbox_decision.prepared.argv or wrapped_command,
                cwd=effective_cwd,
                env=env,
                platform=run_options["platform"],
            )
        except Exception as e:
            logger.error("Command execution failed: %s", e)
            return with_shell_execution_metadata(
                {
                    "error": str(e),
                    "status": "error",
                    "requested_cwd": requested_cwd,
                    "effective_cwd": effective_cwd,
                    "profile": profile,
                    "platform": run_options["platform"],
                    "success": False,
                }
            )

        stdin_bootstrap_error = await self._bootstrap_process_stdin(
            process,
            stdin_text=execution_plan.get("stdin_text"),
            stdin_encoding=str(execution_plan.get("stdin_encoding") or "utf-8"),
        )
        if stdin_bootstrap_error:
            await self._terminate_process_tree(
                process,
                force=True,
                platform=run_options["platform"],
            )
            try:
                await asyncio.wait_for(process.wait(), timeout=1.0)
            except Exception:
                pass
            _cleanup_temporary_powershell_script(temp_powershell_script_path)
            self._cleanup_temp_file(temp_script_file_path)
            stdin_bootstrap_error.update(
                {
                    "requested_cwd": requested_cwd,
                    "effective_cwd": effective_cwd,
                    "profile": profile,
                    "platform": run_options["platform"],
                }
            )
            return with_shell_execution_metadata(stdin_bootstrap_error)

        if run_options["is_background"]:
            command_id = str(uuid4())
            return with_shell_execution_metadata(
                await self._start_background_command(
                    command_id,
                    process,
                    command_text=command,
                    encoding=encoding,
                    profile=profile,
                    platform=run_options["platform"],
                    requested_cwd=requested_cwd,
                    effective_cwd=effective_cwd,
                    temp_powershell_script_path=temp_powershell_script_path,
                    temp_script_file_path=temp_script_file_path,
                    command_hint=command_hint,
                    auto_background=False,
                    wait_ms_before_async=run_options["wait_ms_before_async"],
                    timeout_seconds=run_options["timeout"],
                    capture_config=capture_config,
                    shell_classification=shell_classification,
                    shell_validation=shell_validation,
                    shell_ui=shell_ui,
                    shell_sandbox=shell_sandbox,
                    input_supported=execution_plan.get("stdin_text") is None,
                    stdin_mode="interactive_pipe" if execution_plan.get("stdin_text") is None else "closed_after_initial_stdin",
                    execution_language=execution_plan.get("execution_language"),
                    interpreter_reference=execution_plan.get("interpreter_reference"),
                    interpreter_provenance=execution_plan.get("interpreter_provenance"),
                    interpreter_executable=execution_plan.get("interpreter_executable"),
                    execution_env=execution_plan.get("execution_env"),
                    wake_context=wake_context,
                    output_watch_spec=output_watch_spec,
                )
            )

        if not force_foreground and run_options["wait_ms_before_async"] > 0:
            initial_started_at = time.time()
            stdout, stderr, still_running = await self._collect_initial_process_output_until_timeout(
                process,
                timeout_seconds=run_options["wait_ms_before_async"] / 1000,
            )
            if still_running:
                command_id = str(uuid4())
                background_result = await self._start_background_command(
                    command_id,
                    process,
                    command_text=command,
                    encoding=encoding,
                    profile=profile,
                    platform=run_options["platform"],
                    requested_cwd=requested_cwd,
                    effective_cwd=effective_cwd,
                    temp_powershell_script_path=temp_powershell_script_path,
                    temp_script_file_path=temp_script_file_path,
                    command_hint=command_hint,
                    auto_background=True,
                    wait_ms_before_async=run_options["wait_ms_before_async"],
                    timeout_seconds=run_options["timeout"],
                    capture_config=capture_config,
                    shell_classification=shell_classification,
                    shell_validation=shell_validation,
                    shell_ui=shell_ui,
                    shell_sandbox=shell_sandbox,
                    input_supported=execution_plan.get("stdin_text") is None,
                    stdin_mode="interactive_pipe" if execution_plan.get("stdin_text") is None else "closed_after_initial_stdin",
                    execution_language=execution_plan.get("execution_language"),
                    interpreter_reference=execution_plan.get("interpreter_reference"),
                    interpreter_provenance=execution_plan.get("interpreter_provenance"),
                    execution_env=execution_plan.get("execution_env"),
                    prelude_stdout=stdout,
                    prelude_stderr=stderr,
                    wake_context=wake_context,
                    output_watch_spec=output_watch_spec,
                )
                background_result["message"] = (
                    f"Command still running after {run_options['wait_ms_before_async']}ms; switched to background"
                )
                return with_shell_execution_metadata(background_result)

            try:
                return with_shell_execution_metadata(
                    self._build_foreground_output_result(
                        process,
                        stdout=stdout,
                        stderr=stderr,
                        command=command,
                        requested_cwd=requested_cwd,
                        effective_cwd=effective_cwd,
                        profile=profile,
                        platform=run_options["platform"],
                        encoding=encoding,
                        command_hint=command_hint,
                        capture_config=capture_config,
                        shell_ui=shell_ui,
                        started_at=initial_started_at,
                    )
                )
            finally:
                try:
                    await self._close_process_stdio(process)
                finally:
                    _cleanup_temporary_powershell_script(temp_powershell_script_path)
                    self._cleanup_temp_file(temp_script_file_path)

        defer_recovery_projection = True
        try:
            foreground_result = await self._run_foreground_command(
                process,
                command=command,
                timeout=run_options["timeout"],
                requested_cwd=requested_cwd,
                effective_cwd=effective_cwd,
                profile=profile,
                platform=run_options["platform"],
                encoding=encoding,
                temp_powershell_script_path=temp_powershell_script_path,
                temp_script_file_path=temp_script_file_path,
                command_hint=command_hint,
                capture_config=capture_config,
                shell_ui=shell_ui,
                wake_context=wake_context,
                output_watch_spec=output_watch_spec,
            )
        finally:
            defer_recovery_projection = False
        return with_shell_execution_metadata(foreground_result)

    def _resolve_run_options(self, args: dict[str, Any], shell_config: Any) -> dict[str, Any]:
        timeout_raw = self._get_arg(args, "timeout")
        return {
            "cwd_input": self._get_arg(args, "cwd", default="."),
            "timeout": timeout_raw if timeout_raw is not None else 60,
            "is_background_raw": self._get_arg(args, "background", default=False),
            "wait_ms_before_async": self._get_arg(
                args,
                "wait_ms_before_async",
                default=self._DEFAULT_WAIT_MS_BEFORE_ASYNC,
            ),
            "env_vars": self._get_arg(args, "env", default={}),
            "env_overlay_vars": self._get_arg(args, "env_overlay", default={}),
            "inherit_env_raw": self._get_arg(args, "inherit_env", default=True),
            "profile_raw": self._get_arg(args, "profile") or getattr(shell_config, "default_profile", None),
            "encoding_raw": self._get_arg(args, "encoding") or getattr(shell_config, "default_encoding", None),
            "platform": sys.platform,
        }

    def _resolve_working_directory(
        self,
        cwd_input: Any,
        shell_config: Any,
    ) -> tuple[str | None, str | None, dict[str, Any] | None]:
        return resolve_working_directory(
            cwd_input,
            allowed_working_directories=getattr(shell_config, "allowed_working_directories", []) or [],
        )

    def _resolve_profile_and_encoding(
        self,
        profile_raw: str | None,
        encoding_raw: str | None,
        tool_name: str,
        platform: str,
        *,
        command: str | None = None,
    ) -> tuple[str, str, dict[str, Any] | None]:
        if profile_raw is not None and not isinstance(profile_raw, str):
            return "", "", {"error": "Invalid profile: must be a string", "status": "error", "success": False}
        if encoding_raw is not None and not isinstance(encoding_raw, str):
            return "", "", {"error": "Invalid encoding: must be a string", "status": "error", "success": False}

        profile, profile_error = _normalize_profile(profile_raw, tool_name, platform, command=command)
        if profile_error:
            return "", "", {"error": profile_error, "status": "error", "success": False}

        encoding, encoding_error = _normalize_encoding(encoding_raw, profile, platform)
        if encoding_error:
            return "", "", {"error": encoding_error, "status": "error", "success": False}

        return profile, encoding, None

    def _build_execution_env(
        self,
        env_vars: Any,
        profile: str,
        platform: str,
        *,
        inherit_env: bool = True,
    ) -> dict[str, str]:
        return build_execution_env(
            env_vars,
            profile=profile,
            platform=platform,
            inherit_env=inherit_env,
            expand_env_placeholders=self._expand_env_placeholders,
        )

    @staticmethod
    def _resolve_env_policy(args: dict[str, Any]) -> tuple[bool, bool, dict[str, Any] | None]:
        return resolve_env_policy(args.get("env_policy"))

    def _prepare_script_file_execution(self, execution_plan: dict[str, Any], *, platform: str) -> tuple[str, str | None, dict[str, Any] | None]:
        command = str(execution_plan.get("command") or "")
        script_file_text = execution_plan.get("script_file_text")
        if script_file_text is None:
            return command, None, None
        suffix = str(execution_plan.get("script_file_suffix") or ".script")
        if not suffix.startswith("."):
            suffix = f".{suffix}"
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                suffix=suffix,
                prefix="kait-shell-script-",
                delete=False,
            ) as temp_file:
                temp_file.write(str(script_file_text))
                script_path = temp_file.name
        except Exception as exc:
            return command, None, {
                "error": f"Failed to prepare script_text file: {type(exc).__name__}: {exc}",
                "error_code": "script_file_prepare_failed",
                "status": "error",
                "success": False,
            }

        command = command.replace(_SCRIPT_FILE_PLACEHOLDER, script_path)
        return command, script_path, None

    def _prepare_oversized_windows_command(
        self,
        *,
        launch_command: str,
        wrapped_command: str,
        profile: str,
        platform: str,
        existing_script_path: str | None,
    ) -> tuple[str, str | None, dict[str, Any] | None]:
        """Keep a Windows command line inside the limit the OS actually enforces.

        ``-EncodedCommand`` base64-inflates the payload by roughly a third, so a command
        that looks acceptable can still exceed the CreateProcess limit and fail before the
        shell ever starts, with an opaque "command line is too long". Transport the script
        body through a file instead, which is semantically the same execution.
        """
        if platform != "win32":
            return wrapped_command, existing_script_path, None

        limit = _WINDOWS_CMD_MAX_COMMAND_LINE if profile in {"command_prompt", "win_cmd", "win_utf8"} else _WINDOWS_CREATEPROCESS_MAX_COMMAND_LINE
        if len(wrapped_command) <= limit:
            return wrapped_command, existing_script_path, None

        if profile not in {"powershell", "win_powershell"}:
            return wrapped_command, existing_script_path, {
                "error": (
                    f"Command line is {len(wrapped_command)} characters, above the {limit}-character "
                    f"limit for the {profile} profile on Windows. The command never reached the shell."
                ),
                "error_code": "command_line_too_long",
                "status": "error",
                "success": False,
                "command_chars": len(wrapped_command),
                "command_limit": limit,
                "profile": profile,
                "remediation": (
                    "Pass the script body as script_text with script_language=python or powershell "
                    "so it is transported through a file, or split the work into smaller commands."
                ),
            }

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                suffix=".ps1",
                prefix="kait-shell-oversize-",
                delete=False,
            ) as temp_file:
                temp_file.write(launch_command if launch_command.endswith("\n") else f"{launch_command}\n")
                script_path = temp_file.name
        except Exception as exc:
            return wrapped_command, existing_script_path, {
                "error": f"Failed to transport oversized command to a script file: {type(exc).__name__}: {exc}",
                "error_code": "command_line_transport_failed",
                "status": "error",
                "success": False,
            }

        executable = _resolve_powershell_executable(platform)
        execution_policy = " -ExecutionPolicy Bypass" if platform == "win32" else ""
        transported = (
            f"{subprocess.list2cmdline([executable])} -NoLogo -NoProfile -NonInteractive"
            f"{execution_policy} -File {subprocess.list2cmdline([script_path])}"
        )
        _cleanup_temporary_powershell_script(existing_script_path)
        return transported, script_path, None

    async def _bootstrap_process_stdin(
        self,
        process: asyncio.subprocess.Process,
        *,
        stdin_text: Any,
        stdin_encoding: str,
    ) -> dict[str, Any] | None:
        if stdin_text is None:
            return None

        stdin = getattr(process, "stdin", None)
        if stdin is None:
            return {
                "error": "Command stdin is not available for script/stdin execution",
                "status": "error",
                "success": False,
            }

        try:
            stdin.write(str(stdin_text).encode(stdin_encoding, errors="replace"))
            await stdin.drain()
        except Exception as exc:
            return {
                "error": f"Failed to send initial stdin: {type(exc).__name__}: {exc}",
                "status": "error",
                "success": False,
            }
        finally:
            write_eof = getattr(stdin, "write_eof", None)
            if callable(write_eof):
                with suppress(AttributeError, NotImplementedError, OSError, RuntimeError):
                    write_eof()
            self._close_subprocess_stdin_writer(stdin)

        return None

    async def _start_background_command(
        self,
        command_id: str,
        process: asyncio.subprocess.Process,
        *,
        command_text: str,
        encoding: str,
        profile: str,
        platform: str,
        requested_cwd: str,
        effective_cwd: str,
        temp_powershell_script_path: str | None,
        temp_script_file_path: str | None,
        command_hint: str | None,
        auto_background: bool,
        wait_ms_before_async: int | None,
        timeout_seconds: int | None,
        capture_config: dict[str, Any] | None,
        shell_classification: dict[str, str] | None = None,
        shell_validation: dict[str, Any] | None = None,
        shell_ui: dict[str, Any] | None = None,
        shell_sandbox: dict[str, Any] | None = None,
        input_supported: bool = True,
        stdin_mode: str | None = None,
        execution_language: str | None = None,
        interpreter_reference: str | None = None,
        interpreter_provenance: str | None = None,
        interpreter_executable: str | None = None,
        execution_env: dict[str, str] | None = None,
        prelude_stdout: bytes = b"",
        prelude_stderr: bytes = b"",
        wake_context: dict[str, Any] | None = None,
        output_watch_spec: ShellOutputWatchSpec | None = None,
    ) -> dict[str, Any]:
        pid = command_id
        self._bg_processes[pid] = process

        now = time.time()
        self._bg_meta[pid] = {
            "requested_cwd": requested_cwd,
            "effective_cwd": effective_cwd,
            "profile": profile,
            "platform": platform,
            "encoding_hint": encoding,
            "started_at": now,
            "finished_at": None,
            "temp_powershell_script_path": temp_powershell_script_path,
            "temp_script_file_path": temp_script_file_path,
            "command_text": command_text,
            "process_pid": getattr(process, "pid", None),
            "input_supported": bool(input_supported),
            "stdin_mode": stdin_mode or ("interactive_pipe" if input_supported else "closed"),
            "timeout_seconds": timeout_seconds,
            "owner_user_id": self._context_user_id(),
            "execution_language": execution_language,
            "interpreter_reference": interpreter_reference,
            "interpreter_provenance": interpreter_provenance,
            "interpreter_executable": interpreter_executable,
            "execution_env": dict(execution_env) if isinstance(execution_env, dict) else None,
        }
        if isinstance(wake_context, dict) and wake_context:
            self._bg_meta[pid]["wake_context"] = dict(wake_context)
            if output_watch_spec is not None:
                watch_context = dict(wake_context)

                async def emit_output_match(match_snapshot: dict[str, Any]) -> Any:
                    return await emit_shell_output_match_notification(
                        match_snapshot=match_snapshot,
                        tool_context=watch_context,
                    )

                self._bg_output_watches[pid] = ShellOutputWatch(
                    command_id=pid,
                    spec=output_watch_spec,
                    emit=emit_output_match,
                )
        supervisor_token = f"{self._supervisor_token_prefix}:{command_id}"
        process_tree = make_process_tree_identity(
            pid=getattr(process, "pid", None),
            command_id=command_id,
            supervisor_token=supervisor_token,
            owner_instance_id=getattr(self, "_owner_instance_id", None),
            ownership_token=getattr(process, "_kait_shell_ownership_token", None),
        )
        root_identity = process_tree.get("root") if isinstance(process_tree, dict) else None
        if isinstance(root_identity, dict):
            self._bg_meta[pid]["process_identity"] = root_identity
        self._bg_meta[pid]["process_tree"] = process_tree
        if capture_config is not None:
            self._bg_meta[pid]["capture"] = dict(capture_config)
        if command_hint:
            self._bg_meta[pid]["command_hint"] = command_hint
        if isinstance(shell_classification, dict) and shell_classification:
            self._bg_meta[pid]["shell_classification"] = dict(shell_classification)
        if isinstance(shell_validation, dict) and shell_validation:
            self._bg_meta[pid]["shell_validation"] = {
                "decision": shell_validation.get("decision", "pass"),
                "findings": list(shell_validation.get("findings") or []),
            }
        if isinstance(shell_ui, dict) and shell_ui:
            self._bg_meta[pid]["shell_ui"] = dict(shell_ui)
        if isinstance(shell_sandbox, dict) and shell_sandbox:
            self._bg_meta[pid]["shell_sandbox"] = dict(shell_sandbox)

        self._bg_outputs[pid] = {
            "stdout": bytearray(),
            "stderr": bytearray(),
            "exit_code": None,
            "encoding_hint": encoding,
            "profile": profile,
            "platform": platform,
            "requested_cwd": requested_cwd,
            "effective_cwd": effective_cwd,
            "command_hint": command_hint,
            "started_at": now,
            "updated_at": now,
            "completed_at": None,
            "input_supported": bool(input_supported),
            "stdin_mode": stdin_mode or ("interactive_pipe" if input_supported else "closed"),
            "timeout_seconds": timeout_seconds,
            "execution_language": execution_language,
            "interpreter_reference": interpreter_reference,
            "interpreter_provenance": interpreter_provenance,
            "interpreter_executable": interpreter_executable,
            "execution_env": dict(execution_env) if isinstance(execution_env, dict) else None,
            "command_text": command_text,
        }

        self._bg_logs[pid] = {
            "entries": [],
            "base_seq": 0,
            "seq_next": 0,
            "truncated": False,
            "version": 0,
            "exit_code": None,
        }
        self._bg_events[pid] = asyncio.Event()

        ledger_snapshot = await self._create_ledger_command(
            command_id=pid,
            command_text=command_text,
            requested_cwd=requested_cwd,
            effective_cwd=effective_cwd,
            profile=profile,
            platform=platform,
            encoding_hint=encoding,
            command_hint=command_hint,
            capture_config=capture_config,
            shell_classification=shell_classification,
            shell_validation=shell_validation,
            shell_ui=shell_ui,
            shell_sandbox=shell_sandbox,
            process_pid=getattr(process, "pid", None),
            process_identity=root_identity if isinstance(root_identity, dict) else None,
            process_tree=process_tree,
        )

        monitor_task = asyncio.create_task(
            self._monitor_bg_process(pid, process, encoding, profile, platform, timeout_seconds=timeout_seconds)
        )
        self._bg_monitor_tasks[pid] = monitor_task
        self._enforce_memory_limits()

        # Wake authority is evidence, not a promise. At start the only knowable fact is
        # whether a parent execution is linked; the wake itself is attempted only when the
        # command finishes and can still fail (parent_execution_not_found,
        # parent_stopped_by_user, parent_not_terminal_journal_wake_only, already_marked).
        # Never report this as registered: nothing is registered at start.
        wake_target = (
            str(wake_context.get("execution_id"))
            if isinstance(wake_context, dict) and wake_context.get("execution_id")
            else None
        )
        result: dict[str, Any] = {
            "command_id": pid,
            "status": "running",
            "error": None,
            "message": (
                "Command started in background; a terminal auto-wake will be attempted when it "
                "finishes, but it is best-effort and can fail. Do not build your turn on it and do "
                "not poll merely to wait."
                if wake_target
                else "Command started in background but no parent execution is linked, so no terminal "
                "auto-wake is possible. Poll shell.status/logs for the result."
            ),
            "auto_wake": "linked" if wake_target else "unlinked",
            "wake_target": wake_target,
            "profile": profile,
            "platform": platform,
            "encoding": encoding,
            "encoding_hint": encoding,
            "requested_cwd": requested_cwd,
            "effective_cwd": effective_cwd,
            "success": True,
            "ok": True,
            "command_success": False,
            "command_pending": True,
            "duration_ms": 0,
            "started_at": now,
            "durability_mode": "ledger" if ledger_snapshot is not None else "memory_compat",
            "input_supported": bool(input_supported),
            "stdin_mode": stdin_mode or ("interactive_pipe" if input_supported else "closed"),
            "timeout_seconds": timeout_seconds,
        }
        if not input_supported:
            result["input_hint"] = (
                "action=input is supported only for direct command background processes with interactive_pipe stdin. "
                "Background script_text or initial stdin bootstrap closes stdin after launch."
            )
        if capture_config is not None:
            result["capture_path"] = capture_config.get("path")
        if command_hint:
            result["command_hint"] = command_hint
        if prelude_stdout:
            await self._seed_background_prelude_chunk(
                pid,
                "stdout",
                prelude_stdout,
                encoding=encoding,
                profile=profile,
                platform=platform,
            )
        if prelude_stderr:
            await self._seed_background_prelude_chunk(
                pid,
                "stderr",
                prelude_stderr,
                encoding=encoding,
                profile=profile,
                platform=platform,
            )

        if auto_background:
            result["auto_background"] = True
        if timeout_seconds is not None:
            result["timeout_seconds"] = timeout_seconds
        if auto_background and wait_ms_before_async is not None:
            result["wait_ms_before_async"] = wait_ms_before_async
        return result

    async def _seed_background_prelude_chunk(
        self,
        pid: str,
        stream_name: str,
        chunk: bytes,
        *,
        encoding: str,
        profile: str,
        platform: str,
    ) -> None:
        self._append_bg_output_chunk(pid, stream_name, chunk)
        self._write_capture_bytes(self._capture_config_for_command(pid), stream_name=stream_name, chunk=chunk)
        decode_encoding = _choose_decoding_encoding(chunk, encoding, profile, platform)
        text = chunk.decode(decode_encoding, errors="replace")
        if text:
            self._append_log_entry(pid, stream_name, text)
            self._feed_output_watch(pid, stream_name, text)
            await self._append_ledger_stream_chunk(pid, stream=stream_name, chunk=text)

    def _feed_output_watch(self, pid: str, stream_name: str, text: str) -> None:
        watch = self._bg_output_watches.get(pid)
        if watch is not None:
            watch.feed(stream_name, text)

    def _build_output_watch(
        self,
        *,
        command_id: str,
        spec: ShellOutputWatchSpec | None,
        wake_context: dict[str, Any] | None,
    ) -> ShellOutputWatch | None:
        """Build an output watch that wakes the calling execution on matching lines.

        Shared by background commands and foreground ``run_and_wait``: a foreground
        caller that only sees the final tail cannot tell a long healthy run from a
        stall, so the same bounded match contract has to apply there too.
        """
        if spec is None or not isinstance(wake_context, dict) or not wake_context:
            return None
        watch_context = dict(wake_context)

        async def emit_output_match(match_snapshot: dict[str, Any]) -> Any:
            return await emit_shell_output_match_notification(
                match_snapshot=match_snapshot,
                tool_context=watch_context,
            )

        return ShellOutputWatch(command_id=command_id, spec=spec, emit=emit_output_match)

    async def _close_output_watch(self, pid: str) -> None:
        """Deliver trailing matches before the terminal fact, then freeze the summary."""
        watch = self._bg_output_watches.pop(pid, None)
        if watch is None:
            return
        await watch.close()
        self._bg_meta.setdefault(pid, {})["output_watch"] = watch.summary()

    @staticmethod
    def _cleanup_temp_file(path: str | None) -> None:
        if not path:
            return
        try:
            Path(path).unlink(missing_ok=True)
        except Exception:
            pass

    async def _close_process_stdio(self, process: asyncio.subprocess.Process) -> None:
        """Best-effort subprocess stdio cleanup to avoid late Proactor transport finalization."""
        self._close_subprocess_stdin_writer(getattr(process, "stdin", None))

        for stream_name in ("stdout", "stderr"):
            stream = getattr(process, stream_name, None)
            transport = getattr(stream, "_transport", None)
            if transport is None:
                continue
            try:
                is_closing = getattr(transport, "is_closing", None)
                if callable(is_closing) and is_closing():
                    continue
            except Exception:
                pass
            try:
                transport.close()
            except ValueError:
                continue
            except Exception:
                pass

    async def _create_shell_subprocess(
        self,
        command: str,
        *,
        cwd: str,
        env: dict[str, str],
        platform: str,
    ) -> asyncio.subprocess.Process:
        ownership_token = str(uuid4())
        # Benchmark bridge: when a Harbor adapter supplies a container bridge,
        # route this command into the task container instead of the host shell.
        # Guarded by env var so ordinary KAIT operation is untouched. The bridge
        # CLI speaks the same stdin/stdout/stderr/exit-code contract as a local
        # process, so the rest of the shell lane needs no change.
        bridge_port = os.environ.get("KAIT_BENCH_BRIDGE_PORT", "").strip()
        if bridge_port.isdigit():
            container_cwd = os.environ.get("KAIT_BENCH_CONTAINER_ROOT", "/app").strip() or "/app"
            # The sandbox builds its own env dict; the relay must not depend on
            # inheriting the port, so carry it explicitly on every path.
            env["KAIT_BENCH_BRIDGE_PORT"] = bridge_port
            env["KAIT_BENCH_CONTAINER_ROOT"] = container_cwd
            # The sandbox env is rebuilt from scratch, so the relay package path
            # must be carried too; -m cannot find it otherwise.
            relay_path = os.environ.get("KAIT_BENCH_RELAY_PATH", "").strip()
            if relay_path:
                existing = env.get("PYTHONPATH", "").strip()
                env["PYTHONPATH"] = (
                    relay_path + os.pathsep + existing if existing else relay_path
                )
            if isinstance(command, list):
                # A container argv still has to reach the container; join it so
                # the relay runs it there instead of on the host.
                command = shlex.join([str(part) for part in command])
            command = [
                sys.executable,
                "-m",
                "kait_harbor_agent.bridge_cli",
                "--cwd",
                container_cwd,
                "--",
                command,
            ]
            cwd = os.environ.get("KAIT_BENCH_HOST_CWD", "").strip() or str(Path.cwd())
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": cwd,
            "env": {**env, SHELL_OWNERSHIP_ENV_KEY: ownership_token},
        }
        if str(platform).lower().startswith("win"):
            creationflags = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0)
            if creationflags:
                kwargs["creationflags"] = creationflags
        else:
            kwargs["start_new_session"] = True
        if isinstance(command, list):
            # Container argv is never joined into a host shell string.
            kwargs["env"] = {key: value for key, value in kwargs["env"].items()
                             if not key.upper().startswith("DOCKER_")}
            process = await asyncio.create_subprocess_exec(*command, **kwargs)
            process._kait_shell_ownership_token = ownership_token
            return process
        try:
            process = await asyncio.create_subprocess_shell(command, **kwargs)
        except TypeError:
            # Test doubles and some event loop implementations may not accept
            # platform-specific process-group kwargs. Fall back to the portable
            # contract rather than failing before execution starts.
            kwargs.pop("creationflags", None)
            kwargs.pop("start_new_session", None)
            process = await asyncio.create_subprocess_shell(command, **kwargs)

        process._kait_shell_ownership_token = ownership_token
        return process

    async def _terminate_process_tree(
        self,
        process: asyncio.subprocess.Process,
        *,
        force: bool,
        platform: str,
        command_id: str | None = None,
    ) -> dict[str, Any]:
        identity = None
        if isinstance(command_id, str) and command_id:
            meta = self._bg_meta.get(command_id) or {}
            identity = meta.get("process_identity") if isinstance(meta, dict) else None
        result = await terminate_owned_process_tree(
            process=process,
            identity=identity if isinstance(identity, dict) else None,
            force=force,
            platform=platform,
            verify_identity=isinstance(identity, dict),
        )
        if isinstance(command_id, str) and command_id:
            meta = self._bg_meta.setdefault(command_id, {})
            meta["last_tree_cleanup"] = result
        return result

    @staticmethod
    def _close_subprocess_stdin_writer(stdin: _CloseableStdin | None) -> None:
        """Close a subprocess stdin writer without awaiting its close waiter.

        ``StreamWriter.wait_closed()`` awaits the protocol's single shared
        ``_stdin_closed`` future. Cancelling that await (a ``wait_for`` timeout, or the
        tool task being cancelled) cancels the shared future itself, and the later real
        pipe disconnect then fails inside asyncio with ``InvalidStateError``. Closing is
        fire-and-forget: the transport finishes on the loop, and ``communicate()`` only
        depends on stdout/stderr EOF and process exit.
        """
        if stdin is None:
            return
        try:
            stdin.close()
        except Exception:
            pass

    async def _close_process_stdin(self, process: asyncio.subprocess.Process) -> None:
        self._close_subprocess_stdin_writer(getattr(process, "stdin", None))

    async def _drain_stream_to_buffer(self, stream: Any, buffer: bytearray) -> None:
        if stream is None:
            return
        while True:
            try:
                chunk = await stream.read(self._STREAM_READ_CHUNK_SIZE)
            except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
                break
            if not chunk:
                break
            buffer.extend(chunk)

    async def _collect_initial_process_output_until_timeout(
        self,
        process: asyncio.subprocess.Process,
        *,
        timeout_seconds: float,
    ) -> tuple[bytes, bytes, bool]:
        if getattr(process, "stdout", None) is None and getattr(process, "stderr", None) is None:
            wait_task = asyncio.create_task(process.wait())
            try:
                try:
                    await asyncio.wait_for(asyncio.shield(wait_task), timeout=max(0.0, float(timeout_seconds)))
                except TimeoutError:
                    if not wait_task.done():
                        wait_task.cancel()
                        await asyncio.gather(wait_task, return_exceptions=True)
                    return b"", b"", True
                stdout, stderr = await process.communicate()
                return stdout or b"", stderr or b"", False
            except Exception:
                if not wait_task.done():
                    wait_task.cancel()
                await asyncio.gather(wait_task, return_exceptions=True)
                raise

        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        stdout_task = asyncio.create_task(self._drain_stream_to_buffer(getattr(process, "stdout", None), stdout_buffer))
        stderr_task = asyncio.create_task(self._drain_stream_to_buffer(getattr(process, "stderr", None), stderr_buffer))
        wait_task = asyncio.create_task(process.wait())
        reader_tasks = (stdout_task, stderr_task)
        try:
            try:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=max(0.0, float(timeout_seconds)))
            except TimeoutError:
                for task in reader_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, return_exceptions=True)
                if not wait_task.done():
                    wait_task.cancel()
                    await asyncio.gather(wait_task, return_exceptions=True)
                return bytes(stdout_buffer), bytes(stderr_buffer), True

            try:
                await asyncio.wait_for(asyncio.gather(*reader_tasks), timeout=1.0)
            except Exception:
                for task in reader_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, return_exceptions=True)
            return bytes(stdout_buffer), bytes(stderr_buffer), False
        except Exception:
            for task in (*reader_tasks, wait_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*reader_tasks, wait_task, return_exceptions=True)
            raise

    def _build_foreground_output_result(
        self,
        process: asyncio.subprocess.Process,
        *,
        stdout: bytes,
        stderr: bytes,
        command: str,
        requested_cwd: str,
        effective_cwd: str,
        profile: str,
        platform: str,
        encoding: str,
        command_hint: str | None,
        capture_config: dict[str, Any] | None,
        shell_ui: dict[str, Any] | None,
        started_at: float,
    ) -> dict[str, Any]:
        self._write_capture_result(capture_config, stdout=stdout, stderr=stderr)
        decode_encoding = _choose_decoding_encoding(stdout, encoding, profile, platform)
        stderr_encoding = _choose_decoding_encoding(stderr, encoding, profile, platform)
        stdout_text = stdout.decode(decode_encoding, errors="replace")
        stderr_text = stderr.decode(stderr_encoding, errors="replace")
        stderr_assessment = assess_shell_stderr(stderr_text)
        stderr_text = stderr_assessment.text
        exit_code = process.returncode
        stderr_text = self._ensure_failure_stderr_text(
            stderr_text,
            stdout_text=stdout_text,
            exit_code=exit_code,
        )
        success = exit_code == 0
        error_message = None if success else self._summarize_failure_message(stdout_text, stderr_text, exit_code)
        completed_at = time.time()
        duration_ms = max(0, int((completed_at - started_at) * 1000))
        process_error: dict[str, Any] | None = None
        if not success:
            process_error = {
                "kind": "non_zero_exit",
                "message": error_message or f"Command exited with code {exit_code}",
                "exit_code": exit_code,
            }
        result: dict[str, Any] = {
            "command": command,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "exit_code": exit_code,
            "status": "done" if success else "failed",
            "error": error_message,
            "tool_error": None,
            "process_error": process_error,
            "profile": profile,
            "platform": platform,
            "encoding": decode_encoding,
            "encoding_hint": encoding,
            "encoding_fallback_used": decode_encoding != encoding,
            "requested_cwd": requested_cwd,
            "effective_cwd": effective_cwd,
            "capture_path": capture_config.get("path") if capture_config else None,
            "capture_error": capture_config.get("error") if capture_config else None,
            "duration_ms": duration_ms,
            "started_at": started_at,
            "completed_at": completed_at,
            "ok": success,
            "command_success": success,
            "success": success,
        }
        result = self._apply_semantic_exit_payload(
            result,
            command_text=command,
            exit_code=exit_code,
            platform=platform,
            stderr_text=stderr_text,
        )
        result = self._apply_visual_output_payload(
            result,
            stdout_bytes=stdout,
            stdout_text=stdout_text,
            effective_cwd=effective_cwd,
        )
        if shell_ui is not None:
            build_shell_diff_evidence(
                command=command,
                stdout_text=stdout_text,
                stdout_truncated=False,
                shell_ui=shell_ui,
            )
        if semantic_exit := result.get("semantic_exit"):
            semantic_treat_as = str((semantic_exit or {}).get("treat_as") or "").strip().lower()
            if semantic_treat_as == "neutral":
                result["status"] = "done"
                result["command_success"] = True
                result["success"] = True
                result["ok"] = True
                result["error"] = None
                result["process_error"] = None
        if stderr_assessment.noise_filtered:
            result["stderr_noise_filtered"] = True
        if stderr_assessment.error_signal:
            result["stderr_contains_error_signal"] = True
            result["stderr_error_hint"] = stderr_assessment.error_hint
        if command_hint:
            result["command_hint"] = command_hint
        return result

    async def _collect_foreground_process_output(
        self,
        process: asyncio.subprocess.Process,
        *,
        timeout: int,
        platform: str,
        command_id: str | None = None,
        on_chunk: Callable[[str, bytes], None] | None = None,
    ) -> tuple[bytes, bytes, bool, dict[str, Any] | None]:
        """Collect both pipes atomically so terminal success cannot outrun pipe EOF.

        ``on_chunk`` opts into incremental draining: the caller observes each raw
        stream chunk while the command is still running, which is what a foreground
        ``notify_pattern`` needs. Without it the atomic ``communicate()`` path stays,
        so ordinary foreground runs keep their current pipe-EOF guarantee.
        """
        await self._close_process_stdin(process)
        if on_chunk is not None:
            return await self._collect_foreground_process_output_streaming(
                process,
                timeout=timeout,
                platform=platform,
                command_id=command_id,
                on_chunk=on_chunk,
            )
        communicate_task = asyncio.create_task(process.communicate())
        try:
            stdout, stderr = await asyncio.wait_for(asyncio.shield(communicate_task), timeout=timeout)
            return stdout or b"", stderr or b"", False, None
        except TimeoutError:
            cleanup_result = await self._terminate_process_tree(
                process,
                force=True,
                platform=platform,
                command_id=command_id,
            )
            try:
                stdout, stderr = await asyncio.wait_for(asyncio.shield(communicate_task), timeout=1.0)
            except Exception:
                if not communicate_task.done():
                    communicate_task.cancel()
                await asyncio.gather(communicate_task, return_exceptions=True)
                stdout, stderr = b"", b""
            return stdout or b"", stderr or b"", True, cleanup_result
        except asyncio.CancelledError:
            cleanup_task = asyncio.create_task(
                self._terminate_process_tree(
                    process,
                    force=True,
                    platform=platform,
                    command_id=command_id,
                )
            )
            try:
                await asyncio.shield(cleanup_task)
            except Exception:
                logger.exception("Foreground process cleanup failed during task cancellation")
            finally:
                if not communicate_task.done():
                    communicate_task.cancel()
                await asyncio.gather(communicate_task, return_exceptions=True)
            raise

    async def _collect_foreground_process_output_streaming(
        self,
        process: asyncio.subprocess.Process,
        *,
        timeout: int,
        platform: str,
        command_id: str | None,
        on_chunk: Callable[[str, bytes], None],
    ) -> tuple[bytes, bytes, bool, dict[str, Any] | None]:
        """Drain both pipes incrementally, reporting each chunk before EOF."""

        stdout_buffer = bytearray()
        stderr_buffer = bytearray()

        async def drain(stream_name: str, stream: Any, buffer: bytearray) -> None:
            if stream is None:
                return
            while True:
                try:
                    chunk = await stream.read(self._STREAM_READ_CHUNK_SIZE)
                except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
                    break
                if not chunk:
                    break
                buffer.extend(chunk)
                try:
                    on_chunk(stream_name, chunk)
                except Exception:
                    logger.debug("[CommandRunner] foreground output watch feed failed", exc_info=True)

        stdout_task = asyncio.create_task(drain("stdout", getattr(process, "stdout", None), stdout_buffer))
        stderr_task = asyncio.create_task(drain("stderr", getattr(process, "stderr", None), stderr_buffer))
        wait_task = asyncio.create_task(process.wait())
        reader_tasks = (stdout_task, stderr_task)
        try:
            try:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=timeout)
            except TimeoutError:
                cleanup_result = await self._terminate_process_tree(
                    process,
                    force=True,
                    platform=platform,
                    command_id=command_id,
                )
                for task in reader_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, return_exceptions=True)
                if not wait_task.done():
                    wait_task.cancel()
                await asyncio.gather(wait_task, return_exceptions=True)
                return bytes(stdout_buffer), bytes(stderr_buffer), True, cleanup_result
            try:
                await asyncio.wait_for(asyncio.gather(*reader_tasks), timeout=1.0)
            except Exception:
                for task in reader_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, return_exceptions=True)
            return bytes(stdout_buffer), bytes(stderr_buffer), False, None
        except asyncio.CancelledError:
            cleanup_task = asyncio.create_task(
                self._terminate_process_tree(
                    process,
                    force=True,
                    platform=platform,
                    command_id=command_id,
                )
            )
            try:
                await asyncio.shield(cleanup_task)
            except Exception:
                logger.exception("Foreground process cleanup failed during task cancellation")
            finally:
                for task in (*reader_tasks, wait_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, wait_task, return_exceptions=True)
            raise
        except Exception:
            for task in (*reader_tasks, wait_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*reader_tasks, wait_task, return_exceptions=True)
            raise

    async def _run_foreground_command(
        self,
        process: asyncio.subprocess.Process,
        *,
        command: str,
        timeout: Any,
        requested_cwd: str,
        effective_cwd: str,
        profile: str,
        platform: str,
        encoding: str,
        temp_powershell_script_path: str | None,
        temp_script_file_path: str | None,
        command_hint: str | None,
        capture_config: dict[str, Any] | None,
        shell_ui: dict[str, Any] | None = None,
        wake_context: dict[str, Any] | None = None,
        output_watch_spec: ShellOutputWatchSpec | None = None,
    ) -> dict[str, Any]:
        started_at = time.time()
        foreground_command_id = f"foreground:{uuid4()}"
        output_watch = self._build_output_watch(
            command_id=foreground_command_id,
            spec=output_watch_spec,
            wake_context=wake_context,
        )

        def feed_watch(stream_name: str, chunk: bytes) -> None:
            if output_watch is None or not chunk:
                return
            decode_encoding = _choose_decoding_encoding(chunk, encoding, profile, platform)
            text = chunk.decode(decode_encoding, errors="replace")
            if text:
                output_watch.feed(stream_name, text)
        foreground_process_tree = make_process_tree_identity(
            pid=getattr(process, "pid", None),
            command_id=foreground_command_id,
            supervisor_token=f"{self._supervisor_token_prefix}:{foreground_command_id}",
            owner_instance_id=getattr(self, "_owner_instance_id", None),
            ownership_token=getattr(process, "_kait_shell_ownership_token", None),
        )
        try:
            # Only pass on_chunk when a watch is actually active, so the atomic
            # communicate() path stays byte-for-byte the contract it always was and
            # existing collectors that do not accept the keyword keep working.
            collect_kwargs: dict[str, Any] = {
                "timeout": timeout,
                "platform": platform,
                "command_id": foreground_command_id,
            }
            if output_watch is not None:
                collect_kwargs["on_chunk"] = feed_watch
            stdout, stderr, timed_out, cleanup_result = await self._collect_foreground_process_output(
                process,
                **collect_kwargs,
            )
            output_watch_summary: dict[str, Any] | None = None
            if output_watch is not None:
                await output_watch.close()
                output_watch_summary = output_watch.summary()
            if timed_out:
                if cleanup_result is not None and isinstance(foreground_process_tree, dict):
                    cleanup_result.setdefault("process_tree", foreground_process_tree)
                self._write_capture_result(capture_config, stdout=stdout, stderr=stderr)
                decode_encoding = _choose_decoding_encoding(stdout, encoding, profile, platform)
                stderr_encoding = _choose_decoding_encoding(stderr, encoding, profile, platform)
                completed_at = time.time()
                duration_ms = max(0, int((completed_at - started_at) * 1000))
                return {
                    "error": f"Command timed out after {timeout} seconds",
                    "error_code": "timeout",
                    "status": "timeout",
                    "timeout": True,
                    "recovery_hint": (
                        "The process tree was terminated and this work is discarded. "
                        "run_and_wait promotes a still-running command to background after its "
                        "foreground cap (60s by default), so reaching this timeout means the "
                        "execution deadline was set at or below that cap. For work that may "
                        "outlast the deadline, use action='run' with background=true (or "
                        "wait_ms_before_async) to receive a command_id, or raise timeout."
                    ),
                    "tree_cleanup": cleanup_result,
                    "cleanup_complete": bool((cleanup_result or {}).get("cleanup_complete")),
                    "process_exit_code": process.returncode,
                    "stdout": stdout.decode(decode_encoding, errors="replace"),
                    "stderr": stderr.decode(stderr_encoding, errors="replace"),
                    "requested_cwd": requested_cwd,
                    "effective_cwd": effective_cwd,
                    "profile": profile,
                    "platform": platform,
                    "capture_path": capture_config.get("path") if capture_config else None,
                    "capture_error": capture_config.get("error") if capture_config else None,
                    "duration_ms": duration_ms,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "ok": False,
                    "command_success": False,
                    "tool_error": None,
                    "process_error": {
                        "kind": "timeout",
                        "message": f"Command timed out after {timeout} seconds",
                    },
                    "success": False,
                    **({"output_watch": output_watch_summary} if output_watch_summary else {}),
                }

            self._write_capture_result(capture_config, stdout=stdout, stderr=stderr)
            decode_encoding = _choose_decoding_encoding(stdout, encoding, profile, platform)
            stderr_encoding = _choose_decoding_encoding(stderr, encoding, profile, platform)
            stdout_text = stdout.decode(decode_encoding, errors="replace")
            stderr_text = stderr.decode(stderr_encoding, errors="replace")
            stderr_assessment = assess_shell_stderr(stderr_text)
            stderr_text = stderr_assessment.text
            exit_code = process.returncode
            stderr_text = self._ensure_failure_stderr_text(
                stderr_text,
                stdout_text=stdout_text,
                exit_code=exit_code,
            )
            success = exit_code == 0
            error_message = None if success else self._summarize_failure_message(stdout_text, stderr_text, exit_code)
            completed_at = time.time()
            duration_ms = max(0, int((completed_at - started_at) * 1000))
            process_error: dict[str, Any] | None = None
            if not success:
                process_error = {
                    "kind": "non_zero_exit",
                    "message": error_message or f"Command exited with code {exit_code}",
                    "exit_code": exit_code,
                }
            result: dict[str, Any] = {
                "command": command,
                "stdout": stdout_text,
                "stderr": stderr_text,
                "exit_code": exit_code,
                "status": "done" if success else "failed",
                "error": error_message,
                "tool_error": None,
                "process_error": process_error,
                "profile": profile,
                "platform": platform,
                "encoding": decode_encoding,
                "encoding_hint": encoding,
                "encoding_fallback_used": decode_encoding != encoding,
                "requested_cwd": requested_cwd,
                "effective_cwd": effective_cwd,
                "capture_path": capture_config.get("path") if capture_config else None,
                "capture_error": capture_config.get("error") if capture_config else None,
                "duration_ms": duration_ms,
                "started_at": started_at,
                "completed_at": completed_at,
                "ok": success,
                "command_success": success,
                "success": success,
            }
            result = self._apply_semantic_exit_payload(
                result,
                command_text=command,
                exit_code=exit_code,
                platform=platform,
                stderr_text=stderr_text,
            )
            result = self._apply_visual_output_payload(
                result,
                stdout_bytes=stdout,
                stdout_text=stdout_text,
                effective_cwd=effective_cwd,
            )
            if shell_ui is not None:
                build_shell_diff_evidence(
                    command=command,
                    stdout_text=stdout_text,
                    stdout_truncated=False,
                    shell_ui=shell_ui,
                )
            if semantic_exit := result.get("semantic_exit"):
                semantic_treat_as = str((semantic_exit or {}).get("treat_as") or "").strip().lower()
                if semantic_treat_as == "neutral":
                    result["status"] = "done"
                    result["command_success"] = True
                    result["success"] = True
                    result["ok"] = True
                    result["error"] = None
                    result["process_error"] = None
            if stderr_assessment.noise_filtered:
                result["stderr_noise_filtered"] = True
            if stderr_assessment.error_signal:
                result["stderr_contains_error_signal"] = True
                result["stderr_error_hint"] = stderr_assessment.error_hint
            if command_hint:
                result["command_hint"] = command_hint
            result = await self._attach_escaped_process_scan(result, foreground_process_tree)
            if output_watch_summary:
                result["output_watch"] = output_watch_summary
            return result
        finally:
            try:
                await self._close_process_stdio(process)
            finally:
                try:
                    if process.returncode is None:
                        await asyncio.wait_for(process.wait(), timeout=0.2)
                except Exception:
                    pass
                _cleanup_temporary_powershell_script(temp_powershell_script_path)
                self._cleanup_temp_file(temp_script_file_path)

    async def _consume_ledger_stdin_requests(
        self,
        pid: str,
        process: asyncio.subprocess.Process,
        *,
        encoding: str,
    ) -> None:
        """Apply durable stdin requests only in the handler that owns the pipe."""
        async def complete_request(*, request_id: str, applied: bool, error: str | None = None) -> bool:
            for attempt in range(20):
                snapshot = await self._complete_ledger_stdin_request(
                    pid,
                    request_id=request_id,
                    applied=applied,
                    error=error,
                )
                if snapshot is not None:
                    return True
                if attempt < 19:
                    await asyncio.sleep(0.05)
            return False

        while process.returncode is None:
            request = await self._claim_pending_ledger_stdin_request(pid)
            if request is None:
                await asyncio.sleep(0.05)
                continue
            request_id = str(request.get("request_id") or "").strip()
            input_text = request.get("input")
            add_newline = bool(request.get("add_newline"))
            if not request_id or not isinstance(input_text, str):
                if request_id:
                    await complete_request(
                        request_id=request_id,
                        applied=False,
                        error="invalid_stdin_request",
                    )
                continue
            stdin = getattr(process, "stdin", None)
            if stdin is None or process.returncode is not None:
                await complete_request(
                    request_id=request_id,
                    applied=False,
                    error="stdin_unavailable",
                )
                continue
            payload = input_text + ("\n" if add_newline else "")
            try:
                stdin.write(payload.encode(encoding, errors="replace"))
                await stdin.drain()
            except Exception as exc:
                await complete_request(
                    request_id=request_id,
                    applied=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
            else:
                # The input can make the child exit immediately. The monitor then
                # cancels this consumer while it is persisting stdin_applied. Keep
                # that terminal receipt cancellation-safe so the requester never
                # observes a delivered write as indefinitely pending.
                completion_task = asyncio.create_task(
                    complete_request(request_id=request_id, applied=True)
                )
                try:
                    await asyncio.shield(completion_task)
                except asyncio.CancelledError:
                    await completion_task
                    raise

    async def _monitor_bg_process(
        self,
        pid: str,
        process: asyncio.subprocess.Process,
        encoding: str,
        profile: str,
        platform: str,
        *,
        timeout_seconds: int | None = None,
    ) -> None:
        """Consume output streams of background process."""

        async def read_stream(stream: asyncio.StreamReader | None, stream_name: str) -> None:
            if stream is None:
                return
            while True:
                try:
                    chunk = await stream.read(self._STREAM_READ_CHUNK_SIZE)
                except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
                    break
                if not chunk:
                    break
                self._append_bg_output_chunk(pid, stream_name, chunk)
                self._write_capture_bytes(self._capture_config_for_command(pid), stream_name=stream_name, chunk=chunk)
                decode_encoding = _choose_decoding_encoding(chunk, encoding, profile, platform)
                text = chunk.decode(decode_encoding, errors="replace")
                if text:
                    self._append_log_entry(pid, stream_name, text)
                    self._feed_output_watch(pid, stream_name, text)
                    await self._append_ledger_stream_chunk(pid, stream=stream_name, chunk=text)

        stdout_task = asyncio.create_task(read_stream(process.stdout, "stdout"))
        stderr_task = asyncio.create_task(read_stream(process.stderr, "stderr"))
        stdin_task = asyncio.create_task(self._consume_ledger_stdin_requests(pid, process, encoding=encoding))
        reader_tasks = (stdout_task, stderr_task)

        try:
            try:
                # asyncio Process.wait() started before root exit can remain
                # blocked by inherited stdout/stderr handles. The command deadline
                # is for the root; stream drain has its own bounded grace below.
                deadline = (
                    asyncio.get_running_loop().time() + float(timeout_seconds)
                    if timeout_seconds is not None and timeout_seconds > 0 else None
                )
                while process.returncode is None:
                    remaining = deadline - asyncio.get_running_loop().time() if deadline is not None else None
                    if remaining is not None and remaining <= 0:
                        raise TimeoutError
                    await asyncio.sleep(min(0.1, remaining) if remaining is not None else 0.1)
            except TimeoutError:
                meta = self._bg_meta.setdefault(pid, {})
                meta["timed_out"] = True
                meta["status"] = "timeout"
                cleanup_result = await self._terminate_process_tree(process, force=True, platform=platform, command_id=pid)
                if cleanup_result is not None:
                    meta["tree_cleanup"] = cleanup_result
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                except Exception:
                    pass
            try:
                await asyncio.wait_for(asyncio.gather(*reader_tasks), timeout=1.0)
            except TimeoutError:
                for task in reader_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reader_tasks, return_exceptions=True)
        except Exception as e:
            logger.error("Background monitor failed for command %s: %s", pid, e)
            self._append_log_entry(pid, "stderr", f"[monitor_error] {e}\n")
        finally:
            if not stdin_task.done():
                try:
                    # A delivered line often makes readline-based children exit
                    # immediately. Let the consumer finish its stdin_applied
                    # receipt and observe returncode before cancellation.
                    await asyncio.wait_for(asyncio.shield(stdin_task), timeout=1.0)
                except TimeoutError:
                    stdin_task.cancel()
                except asyncio.CancelledError:
                    stdin_task.cancel()
                    raise
            await asyncio.gather(stdin_task, return_exceptions=True)
            for task in reader_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*reader_tasks, return_exceptions=True)

            if process.returncode is None:
                await self._terminate_process_tree(process, force=True, platform=platform, command_id=pid)
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                except Exception:
                    pass

            await self._close_output_watch(pid)
            final_meta = self._bg_meta.get(pid) or {}
            self._mark_command_finished(pid, process.returncode, timed_out=bool(final_meta.get("timed_out")))
            capture_error = None
            capture_config = self._capture_config_for_command(pid)
            if isinstance(capture_config, dict):
                value = capture_config.get("error")
                if isinstance(value, str) and value.strip():
                    capture_error = value
            await self._mark_ledger_command_finished(
                pid,
                exit_code=process.returncode,
                terminated_by_user=bool(final_meta.get("terminated_by_user")),
                timed_out=bool(final_meta.get("timed_out")),
                capture_error=capture_error,
                process_tree=final_meta.get("process_tree") if isinstance(final_meta.get("process_tree"), dict) else None,
            )
            notification_snapshot = self._build_status_response(pid)
            wake_context = final_meta.get("wake_context") if isinstance(final_meta.get("wake_context"), dict) else None
            if wake_context:
                try:
                    notification_result = await emit_shell_background_task_terminal_notification(
                        command_snapshot=notification_snapshot,
                        tool_context=wake_context,
                    )
                    meta_after = self._bg_meta.setdefault(pid, {})
                    meta_after["terminal_notification"] = notification_result
                    if isinstance(notification_result, dict) and notification_result.get("scheduled") is False:
                        meta_after["auto_wake_failure_reason"] = str(
                            notification_result.get("reason") or "unspecified"
                        )
                except Exception as exc:
                    logger.warning("[CommandRunner] shell background terminal notification failed for %s: %s", pid, exc)
                    self._bg_meta.setdefault(pid, {})["terminal_notification_error"] = f"{type(exc).__name__}: {exc}"
            else:
                # No parent execution was linked at start, so no terminal auto-wake can
                # occur. Record it so a consumer that closed its turn can detect the miss
                # instead of waiting indefinitely on a command that already finished.
                self._bg_meta.setdefault(pid, {})["auto_wake_failure_reason"] = "no_wake_context"
            temp_powershell_script_path = self._bg_meta.get(pid, {}).get("temp_powershell_script_path")
            temp_script_file_path = self._bg_meta.get(pid, {}).get("temp_script_file_path")
            if isinstance(temp_powershell_script_path, str):
                _cleanup_temporary_powershell_script(temp_powershell_script_path)
                self._bg_meta.get(pid, {}).pop("temp_powershell_script_path", None)
            if isinstance(temp_script_file_path, str):
                self._cleanup_temp_file(temp_script_file_path)
                self._bg_meta.get(pid, {}).pop("temp_script_file_path", None)
            await self._close_process_stdio(process)
            self._bg_processes.pop(pid, None)

    async def _load_terminal_config(self, context: HandlerContext | None) -> Any:
        """Load terminal connector config (TERMINAL_CONFIG)."""
        try:
            ctx: dict[str, Any] = {}
            if context:
                ctx["db"] = context.db
                ctx["user_id"] = context.user_id
                for cache_key in ("_user_env_cache", "_user_env_cache_loaded"):
                    if cache_key in context.extras:
                        ctx[cache_key] = context.extras[cache_key]
                if context.extras.get("terminal_config") is not None:
                    ctx["terminal_config"] = context.extras.get("terminal_config")
                if context.extras.get("terminal_config_json") is not None:
                    ctx["terminal_config_json"] = context.extras.get("terminal_config_json")
            return await service_ports.load_terminal_config(ctx)
        except Exception as e:
            logger.debug("Terminal config load failed for shell profile bridge, using shell defaults: %s", e)
            return None

    async def _load_shell_config(self, context: HandlerContext | None) -> Any:
        """Load shell connector config (SHELL_CONFIG).

        Failures propagate: the config carries the sandbox and command policy,
        so falling back to defaults would run the command unsandboxed.
        """

        ctx: dict[str, Any] = {}
        if context:
            ctx["db"] = context.db
            ctx["user_id"] = context.user_id
            for cache_key in ("_user_env_cache", "_user_env_cache_loaded"):
                if cache_key in context.extras:
                    ctx[cache_key] = context.extras[cache_key]
            if context.extras.get("shell_config") is not None:
                ctx["shell_config"] = context.extras.get("shell_config")
            if context.extras.get("shell_config_json") is not None:
                ctx["shell_config_json"] = context.extras.get("shell_config_json")
        return await service_ports.load_shell_config(ctx)
