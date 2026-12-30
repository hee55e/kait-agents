from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import json
import logging
import math
import re
import time
import zipfile
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from kait_os_main.services.tools.windows_job_object import project_windows_job_authority
from kait_os_main.tools.handlers.mcp import user_mcp_handler as user_mcp_runtime

from .. import read_timing

from .base import (
    ComputerUseRuntimeError,
    MCPRPCManager,
    NormalizedRuntimeResult,
    RuntimeArgumentsError,
    RuntimeCallTimeoutError,
    RuntimeContentBlock,
    RuntimeManifestError,
    RuntimeToolNotAllowedError,
    json_object_copy,
    normalize_mcp_tool_result,
)

logger = logging.getLogger(__name__)

CUA_DRIVER_SERVER_NAME = "cua-driver"
CUA_DRIVER_VERSION = "0.14.1"
CUA_DRIVER_SOURCE_COMMIT = "41ae29b44b49b68c6e01c934fffbbe74d22e26fb"
CUA_DRIVER_PATCH_SHA256 = "7d27cc00e91bf6b86f311a9fcc835702cd9a2fa1b2966100bc3066fd1a01c98f"
CUA_DRIVER_PATCHED_SOURCE_ID = f"kait-cua-{CUA_DRIVER_VERSION}+{CUA_DRIVER_PATCH_SHA256}"
_PATCHED_WHEEL_PATH = "artifacts/cua_driver-0.14.1+kait.3-py3-none-win_amd64.whl"
DEFAULT_RPC_TIMEOUT_SECONDS = 45.0
DEFAULT_CLOSE_TIMEOUT_SECONDS = 12.0
_DURABLE_PROCESS_IDENTITY_FIELDS = (
    "identity_version",
    "pid",
    "create_time",
    "exe",
    "cmdline_hash",
    "ppid",
    "process_group_id",
    "session_id",
)

_SAFE_STARTUP_OUTCOMES = frozenset({"not_created", "settled_no_resource"})

_DEFAULT_MANIFEST_PATH = (
    Path(__file__).resolve().parents[3] / "connectors" / "external" / "mcp" / CUA_DRIVER_SERVER_NAME / "manifest.json"
)
_PINNED_SERVER_CONFIG = {
    "command": "uvx",
    "args": ["--from", f"cua-driver=={CUA_DRIVER_VERSION}", "cua-driver", "mcp"],
    "transport": "stdio",
    "env": {"CUA_DRIVER_RS_TELEMETRY_ENABLED": "false"},
}
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

# The MCP manager collapses every transport-level failure into one opaque
# "[MCP Error] <text>" string, which discards the distinction between a driver
# rejection, a dead driver process and an RPC timeout. Classify that text back
# into a stable cause so the caller can report what actually happened instead
# of a single blanket backend-error label.
_BACKEND_FAILURE_CLASSES: tuple[tuple[str, str, str], ...] = (
    ("MCP process terminated unexpectedly", "driver_process_lost", "unknown"),
    ("MCP server closed during request", "driver_process_lost", "unknown"),
    ("MCP server closed before request dispatch", "driver_not_dispatched", "not_dispatched"),
    ("Hard timeout in _send_request", "driver_rpc_timeout", "unknown"),
    ("MCP request timeout", "driver_rpc_timeout", "unknown"),
    ("Failed to initialize MCP session", "driver_initialize_failed", "not_dispatched"),
    ("Failed to create MCP process", "driver_spawn_failed", "not_dispatched"),
    ("MCP server lifecycle changed", "driver_lifecycle_changed", "not_dispatched"),
    # The adapter's own lease check: the leased driver process is no longer the
    # pool's current one, i.e. it exited or was replaced mid-call. Measured live
    # by killing the driver; without this marker it fell through to the generic
    # fallback and was reported as a refusal ("nothing was sent"), which is the
    # opposite of what a dead driver during a launch means.
    ("process generation changed while the adapter was active", "driver_process_lost", "unknown"),
)
_WINDOWS_ABSOLUTE_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"']*")
_MAX_DRIVER_DETAIL_CHARS = 240
_TOOL_ARGUMENT_KEYS: dict[str, frozenset[str]] = {
    "start_session": frozenset({"session", "capture_scope"}),
    "get_session_state": frozenset({"session"}),
    "end_session": frozenset({"session"}),
    "list_apps": frozenset(),
    "list_windows": frozenset({"pid", "window_id", "on_screen_only"}),
    "get_window_state": frozenset(
        {"session", "pid", "window_id", "include_screenshot", "max_depth", "max_elements", "query"}
    ),
    "launch_app": frozenset({"aumid", "bundle_id", "launch_path", "start_minimized"}),
    "bring_to_front": frozenset({"pid", "window_id"}),
    "click": frozenset(
        {
            "session",
            "scope",
            "pid",
            "window_id",
            "element_index",
            "element_token",
            "x",
            "y",
            "button",
            "count",
            "delivery_mode",
        }
    ),
    "drag": frozenset(
        {
            "session",
            "scope",
            "pid",
            "window_id",
            "from_x",
            "from_y",
            "to_x",
            "to_y",
            "button",
            "duration_ms",
            "steps",
            "delivery_mode",
        }
    ),
    "scroll": frozenset(
        {"session", "scope", "pid", "window_id", "element_index", "element_token", "x", "y", "direction", "amount", "by", "delivery_mode"}
    ),
    "type_text": frozenset(
        {
            "session",
            "scope",
            "pid",
            "window_id",
            "element_index",
            "element_token",
            "x",
            "y",
            "text",
            "delay_ms",
            "delivery_mode",
        }
    ),
    "press_key": frozenset(
        {
            "session",
            "scope",
            "pid",
            "window_id",
            "element_index",
            "element_token",
            "x",
            "y",
            "key",
            "modifiers",
            "delivery_mode",
        }
    ),
    "hotkey": frozenset({"session", "scope", "pid", "window_id", "x", "y", "keys", "delivery_mode"}),
    "set_value": frozenset({"session", "pid", "window_id", "element_index", "element_token", "value"}),
}
CUA_DRIVER_ALLOWED_TOOLS = frozenset(_TOOL_ARGUMENT_KEYS)

_REQUIRED_ARGUMENTS: dict[str, frozenset[str]] = {
    "start_session": frozenset({"session"}),
    "get_session_state": frozenset({"session"}),
    "end_session": frozenset({"session"}),
    "get_window_state": frozenset({"session", "pid", "window_id"}),
    "bring_to_front": frozenset({"pid"}),
    "click": frozenset({"session"}),
    "drag": frozenset({"session", "from_x", "from_y", "to_x", "to_y"}),
    "scroll": frozenset({"session", "direction"}),
    "type_text": frozenset({"session", "text"}),
    "press_key": frozenset({"session", "key"}),
    "hotkey": frozenset({"session", "keys"}),
    "set_value": frozenset({"session", "pid", "window_id", "value"}),
}
_ENUM_ARGUMENTS: dict[str, frozenset[str]] = {
    "capture_scope": frozenset({"auto", "window"}),
    "scope": frozenset({"window"}),
    "button": frozenset({"left", "right", "middle"}),
    "delivery_mode": frozenset({"background", "foreground"}),
    "direction": frozenset({"up", "down", "left", "right"}),
    "by": frozenset({"line", "page"}),
}
_INTEGER_RANGES: dict[str, tuple[int, int | None]] = {
    "pid": (1, None),
    "window_id": (1, None),
    "element_index": (0, None),
    "count": (1, 3),
    "duration_ms": (0, 10_000),
    "steps": (1, 200),
    "amount": (1, 50),
    "delay_ms": (0, 200),
    "max_depth": (1, 25),
    "max_elements": (1, 5_000),
}


class CuaDriverMCPAdapter:
    """Narrow, pinned adapter over the official Cua Driver MCP stdio server."""

    def __init__(
        self,
        *,
        user_id: str,
        manager: MCPRPCManager | None = None,
        manifest_path: str | Path | None = None,
        rpc_timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        close_timeout_seconds: float = DEFAULT_CLOSE_TIMEOUT_SECONDS,
    ) -> None:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        self._user_id = user_id
        _reconcile_hot_reloaded_stdio_admission_owner()
        self._manager = manager or user_mcp_runtime.get_user_mcp_manager()
        self._manifest_path = Path(manifest_path) if manifest_path is not None else _DEFAULT_MANIFEST_PATH
        self._server_config, self._artifact_identity = _load_and_validate_manifest(self._manifest_path)
        self._patched_runtime = self._server_config != _PINNED_SERVER_CONFIG
        self._rpc_timeout_seconds = _bounded_timeout("rpc_timeout_seconds", rpc_timeout_seconds, 120.0)
        self._close_timeout_seconds = _bounded_timeout("close_timeout_seconds", close_timeout_seconds, 30.0)
        self._process_lease: Any | None = None

        self._startup_outcome: str | None = None
        self._closed = False
        self._rpc_unusable = False

    @property
    def server_config(self) -> dict[str, Any]:
        return json_object_copy(self._server_config, label="server config")

    def _capture_process_lease(self, lease: Any) -> None:
        if lease is None:
            return

        if self._startup_outcome is not None:
            raise ComputerUseRuntimeError(
                "Cua Driver manager returned a process lease after a no-resource startup outcome"
            )
        process = getattr(lease, "process", None)
        generation = getattr(lease, "generation", None)
        if process is None or not isinstance(generation, int) or isinstance(generation, bool):
            raise ComputerUseRuntimeError("Cua Driver manager returned an invalid process lease")
        current = self._process_lease
        if current is not None and (
            getattr(current, "process", None) is not process
            or getattr(current, "generation", None) != generation
        ):
            raise ComputerUseRuntimeError(
                "Cua Driver process generation changed while the adapter was active"
            )
        self._process_lease = lease

    def _capture_startup_outcome(self, outcome: str) -> None:
        if outcome not in _SAFE_STARTUP_OUTCOMES:
            return
        if self._process_lease is not None:
            raise ComputerUseRuntimeError(
                "Cua Driver manager returned no-resource evidence after a process lease"
            )
        current = self._startup_outcome
        if current is not None and current != outcome:
            raise ComputerUseRuntimeError(
                "Cua Driver manager returned contradictory startup outcomes"
            )
        self._startup_outcome = outcome

    def ownership_metadata(self) -> dict[str, Any]:
        lease = self._process_lease
        if lease is None:
            return (
                {"startup_outcome": self._startup_outcome}
                if self._startup_outcome is not None
                else {}
            )
        identity = getattr(lease, "process_identity", None)
        durable_identity = None
        if isinstance(identity, Mapping):
            durable_identity = {
                field: identity[field]
                for field in _DURABLE_PROCESS_IDENTITY_FIELDS
                if identity.get(field) is not None
            } or None
        generation = getattr(lease, "generation", None)
        return {
            "process_identity": durable_identity,
            "manager_generation": (
                int(generation)
                if isinstance(generation, int) and not isinstance(generation, bool)
                else None
            ),
            "windows_job_authority": project_windows_job_authority(
                getattr(lease, "windows_job_authority", None)
            ),
        }

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> NormalizedRuntimeResult:
        if self._closed:
            raise ComputerUseRuntimeError("Cua Driver adapter is closed")
        if self._rpc_unusable:
            raise ComputerUseRuntimeError("Cua Driver adapter is unusable after timeout; cleanup is still allowed")
        clean_arguments = _validate_tool_arguments(
            tool_name,
            {} if arguments is None else arguments,
        )
        if tool_name == "list_windows" and not self._patched_runtime:
            # The exact-target extension belongs to the pinned reviewed build.
            # Legacy upstream still uses its full union; never change its wire.
            clean_arguments.pop("window_id", None)
        if tool_name == "scroll" and clean_arguments.get("delivery_mode") == "foreground":
            # Pinned wheel injection only moves the OS cursor; it never proves
            # which HWND is beneath it. Do not scroll an overlapping Owner app.
            message = "Use an exact UIA scroll container with scroll_by=page; the pinned foreground wheel cannot bind its target."
            return NormalizedRuntimeResult(
                tool_name=tool_name,
                content=(RuntimeContentBlock(kind="text", text=message),),
                structured_content={"code": "foreground_scroll_target_unverified",
                    "dispatch_state": "not_dispatched"},
                is_error=True, error_message=message,
            )
        wire_tool = tool_name
        # Pinned 0.14.1 HotkeyTool ignores foreground on XAML and repeats its
        # UIA scan. PressKeyTool's equivalent chord honors the explicit mode.
        if tool_name == "hotkey" and clean_arguments.get("delivery_mode") == "foreground":
            keys = clean_arguments["keys"]
            modifiers = {"ctrl", "control", "shift", "alt", "win", "windows"}
            non_modifiers = [key for key in keys if key.casefold() not in modifiers]
            if len(non_modifiers) != 1:
                raise RuntimeArgumentsError("Foreground hotkey needs exactly one non-modifier key")
            clean_arguments = {
                **{key: value for key, value in clean_arguments.items() if key != "keys"},
                "key": non_modifiers[0],
                "modifiers": [key for key in keys if key.casefold() in modifiers],
            }
            wire_tool = "press_key"
        server_config = self.server_config
        if self._patched_runtime:
            # Recheck before process creation/reuse; never execute a missing or
            # replaced artifact and never substitute the upstream package.
            with read_timing.read_stage("artifact_validation"):
                current, artifact_identity = await asyncio.to_thread(_load_and_validate_manifest, self._manifest_path)
            if current != server_config or artifact_identity != self._artifact_identity:
                raise RuntimeManifestError("Selected Cua Driver artifact changed during the session")
        rpc_started = time.monotonic()
        try:
            admission_module = _current_mcp_admission_module()
            with admission_module.internal_windows_computer_use_stdio_admission(
                server_name=CUA_DRIVER_SERVER_NAME,
                server_config=server_config,
            ):
                execute_with_lease = getattr(
                    self._manager,
                    "execute_rpc_with_process_lease",
                    None,
                )
                if not callable(execute_with_lease):
                    raise ComputerUseRuntimeError(
                        "Cua Driver manager does not expose an exact process lease"
                    )
                rpc_kwargs: dict[str, Any] = {
                    "user_id": self._user_id,
                    "server_name": CUA_DRIVER_SERVER_NAME,
                    "server_config": server_config,
                    "method": "tools/call",
                    "params": {"name": wire_tool, "arguments": clean_arguments},
                    "lease_observer": self._capture_process_lease,
                }
                if _supports_explicit_keyword(
                    execute_with_lease,
                    "startup_outcome_observer",
                ):
                    rpc_kwargs["startup_outcome_observer"] = (
                        self._capture_startup_outcome
                    )
                async def execute_timed(**kwargs):
                    started = time.monotonic()
                    try:
                        with read_timing.read_stage("native_ipc"):
                            return await execute_with_lease(**kwargs)
                    finally:
                        elapsed = time.monotonic() - started
                        if elapsed >= 1.0:
                            # Fixed tool name only: no arguments, app content,
                            # process identity or authentication material.
                            logger.info("[ComputerUseRPC] tool=%s elapsed_ms=%d",
                                kwargs["params"]["name"], round(elapsed * 1000))
                async def execute_capture():
                    # Private fixed RPC only: get_config is not added to the
                    # caller allowlist. Same lease, admission and total deadline.
                    config_kwargs = {**rpc_kwargs, "params": {"name": "get_config", "arguments": {}}}
                    before = _capture_resize_limit(await execute_timed(**config_kwargs), patched=self._patched_runtime)
                    raw = await execute_timed(**rpc_kwargs)
                    captured = normalize_mcp_tool_result(tool_name, raw)
                    if captured.is_error:
                        return raw, None
                    after = _capture_resize_limit(await execute_timed(**config_kwargs), patched=self._patched_runtime)
                    if before != after:
                        raise ComputerUseRuntimeError("Capture resize configuration changed during observation")
                    return raw, before

                capture_limit = None
                if tool_name == "get_window_state" and clean_arguments.get("include_screenshot", True):
                    raw_result, capture_limit = await asyncio.wait_for(
                        execute_capture(), timeout=self._rpc_timeout_seconds,
                    )
                else:
                    raw_result = await asyncio.wait_for(
                        execute_timed(**rpc_kwargs), timeout=self._rpc_timeout_seconds,
                    )
        except TimeoutError:
            rpc_elapsed_ms = round((time.monotonic() - rpc_started) * 1000)
            # Deny new RPC immediately, even if exact process cleanup fails.
            # _closed remains cleanup truth so close/revoke can be retried.
            self._rpc_unusable = True
            process_closed = True
            try:
                await self.close()
            except Exception:
                process_closed = False
                logger.exception(
                    "Cua Driver exact process cleanup failed after tool timeout: %s",
                    tool_name,
                )
            message = (
                f"Cua Driver tool {tool_name!r} timed out; its action outcome is "
                "unknown and the runtime session cannot continue"
            )
            return NormalizedRuntimeResult(
                tool_name=tool_name,
                content=(RuntimeContentBlock(kind="text", text=message),),
                structured_content={
                    "code": "outcome_unknown",
                    "cause": "runtime_timeout",
                    "dispatch_state": "unknown",
                    "process_closed": process_closed,
                    "retryable": False,
                    "runtime_tool": tool_name,
                    "rpc_timeout_seconds": self._rpc_timeout_seconds,
                    "rpc_elapsed_ms": rpc_elapsed_ms,
                },
                is_error=True,
                error_message=message,
            )
        result = normalize_mcp_tool_result(tool_name, raw_result)
        if result.is_error and not result.structured_content:
            # Opaque manager string: restore the cause the transport dropped.
            code, dispatch_state = _classify_backend_failure(result.error_message or "")
            result = replace(
                result,
                structured_content={
                    "code": code,
                    "dispatch_state": dispatch_state,
                    "driver_detail": _sanitize_backend_detail(result.error_message or ""),
                },
            )
        if tool_name == "get_window_state" and not result.is_error:
            # Override any wire field; only the same-process reads own this fact.
            result = replace(result, structured_content={**result.structured_content,
                "capture_max_image_dimension": capture_limit})
        # This exact upstream branch returns before invoking anything. Do not
        # classify scan timeouts / invocation exceptions as safe to replay.
        if (
            tool_name == "hotkey"
            and clean_arguments.get("delivery_mode", "background") == "background"
            and result.is_error
            and re.match(
                r"^hotkey on a modern XAML / UWP target \(pid \d+, hwnd \d+\) "
                r"could not find a UIA AcceleratorKey or .*matching `[^`]+` "
                r"\(scanned \d+ element\(s\)\)\. PostMessage WM_KEYDOWN/UP is ignored",
                result.error_message or "",
                re.DOTALL,
            )
        ):
            result = NormalizedRuntimeResult(
                tool_name=tool_name,
                content=result.content,
                structured_content={**result.structured_content,
                    "code": "background_unavailable", "dispatch_state": "not_dispatched",
                    "cause": "xaml_accelerator_not_exposed"},
                is_error=True,
                error_message=result.error_message,
            )
        return result

    def revoke_command(self, session_id: str) -> tuple[str, ...]:
        _validate_session_id(session_id)
        args = tuple(self._server_config["args"])
        if len(args) < 2 or args[-2:] != ("cua-driver", "mcp"):
            raise RuntimeManifestError("Pinned Cua Driver MCP argv cannot derive a revoke command")
        return (
            str(self._server_config["command"]),
            *args[:-1],
            "revoke",
            "--session",
            session_id,
        )

    async def revoke_session(self, session_id: str) -> None:
        _validate_session_id(session_id)
        # The pinned stdio MCP runtime does not expose the default named pipe
        # consumed by `cua-driver revoke`. Exact server termination is therefore
        # the fail-closed cancellation boundary; revoke_command remains diagnostic.
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        lease = self._process_lease
        if lease is None:
            if self._startup_outcome in _SAFE_STARTUP_OUTCOMES:
                self._closed = True
                return
            raise ComputerUseRuntimeError(
                "Cua Driver process lease is unavailable; cleanup cannot be verified"
            )
        close_lease = getattr(self._manager, "close_server_process_lease", None)
        if not callable(close_lease):
            raise ComputerUseRuntimeError(
                "Cua Driver manager does not support fenced process cleanup"
            )
        try:
            closed = await asyncio.wait_for(
                close_lease(
                    self._user_id,
                    CUA_DRIVER_SERVER_NAME,
                    lease,
                ),
                timeout=self._close_timeout_seconds,
            )
        except TimeoutError as exc:
            raise RuntimeCallTimeoutError(
                f"Cua Driver process cleanup exceeded {self._close_timeout_seconds:.1f}s"
            ) from exc
        if closed is not True:
            raise ComputerUseRuntimeError(
                "Cua Driver process lease is no longer current; cleanup was not performed"
            )
        self._closed = True


def _capture_resize_limit(raw: Any, *, patched: bool = False) -> int:
    result = normalize_mcp_tool_result("get_config", raw)
    config = result.structured_content
    limit = config.get("max_image_dimension")
    if (result.is_error or config.get("schema_version") != 1
            or config.get("platform") != "windows"
            or config.get("version") != CUA_DRIVER_VERSION
            or config.get("source_sha") not in ((CUA_DRIVER_PATCHED_SOURCE_ID,) if patched else (None, CUA_DRIVER_SOURCE_COMMIT))
            or isinstance(limit, bool) or not isinstance(limit, int)
            or not 0 <= limit <= 0xFFFFFFFF):
        raise ComputerUseRuntimeError("Pinned capture resize configuration is unavailable or invalid")
    return limit


def _supports_explicit_keyword(callback: Any, keyword: str) -> bool:
    """Return true only when a callable explicitly declares a safe keyword.

    A legacy manager may accept ``**kwargs`` without implementing the observer
    contract. Treating that as support could fabricate no-resource authority,
    so hot-reload compatibility requires the named parameter itself.
    """

    try:
        parameter = inspect.signature(callback).parameters.get(keyword)
    except (TypeError, ValueError):
        return False
    return parameter is not None and parameter.kind in {
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    }


def _current_mcp_admission_module():
    return importlib.import_module("kait_os_main.core.mcp.admission")


def _reconcile_hot_reloaded_stdio_admission_owner() -> None:
    """Bridge an already-running MCP manager module to the current admission owner.

    Older graph workers may retain ``enforce_mcp_stdio_admission`` as a module
    global even after the admission module is hot-reloaded. The old acquisition
    bytecode resolves that global at call time, so rebinding it here upgrades the
    live worker without reloading the stateful UserMCPManager singleton.
    Fresh processes use the call-time module lookup in ``user_mcp_handler`` and
    this assignment remains a harmless compatibility bridge.
    """

    current_admission = _current_mcp_admission_module()
    user_mcp_runtime.enforce_mcp_stdio_admission = (
        current_admission.enforce_mcp_stdio_admission
    )


def _load_and_validate_manifest(path: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeManifestError(f"Unable to read Cua Driver connector manifest: {path}") from exc
    if not isinstance(payload, dict):
        raise RuntimeManifestError("Cua Driver connector manifest must be a JSON object")
    if payload.get("schema_version") != 1:
        raise RuntimeManifestError("Cua Driver connector schema_version must be 1")
    if payload.get("connector_id") != CUA_DRIVER_SERVER_NAME or payload.get("connector_type") != "mcp":
        raise RuntimeManifestError("Cua Driver connector identity/type mismatch")
    if payload.get("auth_type") != "none":
        raise RuntimeManifestError("Cua Driver connector must remain auth_type=none")
    server_config = payload.get("mcp_server_config")
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        raise RuntimeManifestError("Cua Driver connector metadata is missing")
    expected_metadata = {
        "official_package_version": CUA_DRIVER_VERSION,
        "official_release_tag": f"cua-driver-rs-v{CUA_DRIVER_VERSION}",
        "official_source_commit_checked": CUA_DRIVER_SOURCE_COMMIT,
    }
    if any(metadata.get(key) != value for key, value in expected_metadata.items()):
        raise RuntimeManifestError("Cua Driver pinned release metadata has drifted")
    capability_surface = metadata.get("capability_surface")
    if not isinstance(capability_surface, dict) or capability_surface.get("adapter_allowlist") != list(
        _TOOL_ARGUMENT_KEYS
    ):
        raise RuntimeManifestError("Cua Driver adapter allowlist has drifted")
    artifact = metadata.get("runtime_artifact")
    if artifact is not None:
        return (_validated_patched_server_config(path, server_config, artifact),
                json_object_copy(artifact, label="runtime_artifact"))
    if server_config != _PINNED_SERVER_CONFIG:
        raise RuntimeManifestError("Cua Driver MCP command, version, transport, or environment has drifted")
    return json_object_copy(server_config, label="mcp_server_config"), None


def _validated_patched_server_config(path: Path, server_config: Any, artifact: Any) -> dict[str, Any]:
    expected = {
        "kind": "kait_patched_wheel",
        "wheel_path": _PATCHED_WHEEL_PATH,
        "base_source_commit": CUA_DRIVER_SOURCE_COMMIT,
        "patch_sha256": CUA_DRIVER_PATCH_SHA256,
        "compiled_source_id": CUA_DRIVER_PATCHED_SOURCE_ID,
    }
    if (not isinstance(artifact, dict) or set(artifact) != set(expected) | {"wheel_sha256", "binary_sha256"}
            or any(artifact.get(key) != value for key, value in expected.items())
            or any(not isinstance(artifact.get(key), str) or re.fullmatch(r"[0-9a-f]{64}", artifact[key]) is None
                   for key in ("wheel_sha256", "binary_sha256"))):
        raise RuntimeManifestError("Cua Driver patched artifact identity has drifted")
    selected = json_object_copy(_PINNED_SERVER_CONFIG, label="pinned server config")
    selected["args"][1] = _PATCHED_WHEEL_PATH
    if server_config != selected:
        raise RuntimeManifestError("Cua Driver patched artifact command has drifted")
    parent = path.resolve().parent
    wheel = parent / _PATCHED_WHEEL_PATH
    try:
        if wheel.is_symlink() or wheel.parent.is_symlink() or wheel.resolve().parent != parent / "artifacts":
            raise RuntimeManifestError("Cua Driver patched artifact path escaped its deployment directory")
        body = wheel.read_bytes()
        if hashlib.sha256(body).hexdigest() != artifact["wheel_sha256"]:
            raise RuntimeManifestError("Cua Driver patched wheel hash mismatch")
        import io
        with zipfile.ZipFile(io.BytesIO(body)) as package:
            name = "cua_driver/bin/cua-driver.exe"
            if package.namelist().count(name) != 1:
                raise RuntimeManifestError("Cua Driver patched wheel binary is missing or duplicated")
            binary = package.read(name)
        if hashlib.sha256(binary).hexdigest() != artifact["binary_sha256"]:
            raise RuntimeManifestError("Cua Driver patched binary hash mismatch")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise RuntimeManifestError("Cua Driver patched artifact is unavailable or invalid") from exc
    selected["args"][1] = str(wheel.resolve())
    return selected


def _validate_tool_arguments(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    if tool_name not in CUA_DRIVER_ALLOWED_TOOLS:
        raise RuntimeToolNotAllowedError(f"Cua Driver tool is not allowed: {tool_name!r}")
    if not isinstance(arguments, Mapping):
        raise RuntimeArgumentsError("Cua Driver tool arguments must be an object")
    clean = json_object_copy(dict(arguments), label=f"{tool_name} arguments")
    unknown = set(clean) - _TOOL_ARGUMENT_KEYS[tool_name]
    if unknown:
        raise RuntimeArgumentsError(f"Unsupported {tool_name} argument(s): {', '.join(sorted(unknown))}")
    missing = _REQUIRED_ARGUMENTS.get(tool_name, frozenset()) - set(clean)
    if missing:
        raise RuntimeArgumentsError(f"Missing required {tool_name} argument(s): {', '.join(sorted(missing))}")

    for key, allowed in _ENUM_ARGUMENTS.items():
        if key in clean and clean[key] not in allowed:
            raise RuntimeArgumentsError(f"{tool_name}.{key} has an unsupported value")
    for key, (minimum, maximum) in _INTEGER_RANGES.items():
        if key not in clean:
            continue
        value = clean[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise RuntimeArgumentsError(f"{tool_name}.{key} must be an integer")
        if value < minimum or (maximum is not None and value > maximum):
            raise RuntimeArgumentsError(f"{tool_name}.{key} is outside the supported range")
    for key in ("x", "y", "from_x", "from_y", "to_x", "to_y"):
        if key in clean:
            value = clean[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise RuntimeArgumentsError(f"{tool_name}.{key} must be a finite number")
    for key in ("include_screenshot", "on_screen_only", "start_minimized"):
        if key in clean and not isinstance(clean[key], bool):
            raise RuntimeArgumentsError(f"{tool_name}.{key} must be a boolean")
    for key in ("keys", "modifiers"):
        if key in clean and (
            not isinstance(clean[key], list)
            or not clean[key]
            or len(clean[key]) > 8
            or any(not isinstance(item, str) or not item for item in clean[key])
        ):
            raise RuntimeArgumentsError(f"{tool_name}.{key} must be a non-empty string array with at most 8 items")
    for key in (
        "session",
        "query",
        "aumid",
        "bundle_id",
        "launch_path",
        "element_token",
        "text",
        "key",
        "value",
    ):
        if key in clean and not isinstance(clean[key], str):
            raise RuntimeArgumentsError(f"{tool_name}.{key} must be a string")
    if "session" in clean:
        _validate_session_id(clean["session"])
    if "query" in clean and len(clean["query"]) > 10_000:
        raise RuntimeArgumentsError(f"{tool_name}.query exceeds 10000 characters")
    if "text" in clean and len(clean["text"]) > 1_000_000:
        raise RuntimeArgumentsError(f"{tool_name}.text exceeds 1000000 characters")
    if "value" in clean and len(clean["value"]) > 1_000_000:
        raise RuntimeArgumentsError(f"{tool_name}.value exceeds 1000000 characters")
    for key in ("aumid", "bundle_id", "launch_path", "element_token", "key"):
        if key in clean and not clean[key]:
            raise RuntimeArgumentsError(f"{tool_name}.{key} must not be empty")

    _validate_conditional_arguments(tool_name, clean)
    return clean


def _validate_conditional_arguments(tool_name: str, arguments: dict[str, Any]) -> None:
    if tool_name == "list_windows" and "window_id" in arguments and "pid" not in arguments:
        raise RuntimeArgumentsError("Exact list_windows.window_id lookup requires pid")
    if ("x" in arguments) != ("y" in arguments):
        raise RuntimeArgumentsError(f"{tool_name}.x and {tool_name}.y must be provided together")
    if tool_name == "launch_app":
        launch_keys = {"aumid", "bundle_id", "launch_path"} & set(arguments)
        if len(launch_keys) != 1:
            raise RuntimeArgumentsError("launch_app requires exactly one catalog-derived launch identity")
    if tool_name in {"click", "type_text", "press_key", "set_value"}:
        element_keys = {"element_index", "element_token"} & set(arguments)
        if len(element_keys) > 1:
            raise RuntimeArgumentsError(f"{tool_name} accepts only one element address")
        if element_keys and "x" in arguments:
            raise RuntimeArgumentsError(f"{tool_name} accepts either an element or coordinates")
        if element_keys and not {"pid", "window_id"} <= set(arguments):
            raise RuntimeArgumentsError(f"{tool_name} element targets require pid and window_id")
        if tool_name in {"click", "set_value"} and not element_keys and "x" not in arguments:
            raise RuntimeArgumentsError(f"{tool_name} requires an element or coordinate target")
    if tool_name in {"click", "drag", "scroll", "type_text", "press_key", "hotkey"}:
        scope = arguments.get("scope", "window")
        if scope != "window":
            raise RuntimeArgumentsError(f"{tool_name} supports window scope only")
        if not {"pid", "window_id"} <= set(arguments):
            raise RuntimeArgumentsError(f"{tool_name} window scope requires pid and window_id")


def _validate_session_id(session_id: str) -> None:
    if not isinstance(session_id, str) or _SESSION_ID_PATTERN.fullmatch(session_id) is None:
        raise RuntimeArgumentsError(
            "session id must be 1-128 characters using letters, digits, dot, underscore, colon, or dash"
        )


def _classify_backend_failure(message: str) -> tuple[str, str]:
    """Map an opaque manager error string to a stable cause and dispatch state."""

    text = str(message or "")
    for marker, code, dispatch_state in _BACKEND_FAILURE_CLASSES:
        if marker in text:
            return code, dispatch_state
    # An unrecognized transport failure carries no evidence about dispatch. It
    # used to fall back to driver_rejected/not_dispatched, which asserted that
    # nothing had been sent; a dead driver mid-launch is exactly the case where
    # that claim is unproven. Report the honest unknown instead.
    return "driver_unknown_failure", "unknown"


def _sanitize_backend_detail(message: str) -> str:
    """Bounded driver message with absolute paths removed, never a payload dump."""

    text = _WINDOWS_ABSOLUTE_PATH.sub("<path>", str(message or ""))
    return " ".join(text.split())[:_MAX_DRIVER_DETAIL_CHARS]


def _bounded_timeout(name: str, value: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")
    normalized = float(value)
    if not math.isfinite(normalized) or normalized <= 0 or normalized > maximum:
        raise ValueError(f"{name} must be greater than 0 and at most {maximum}")
    return normalized
