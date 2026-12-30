"""Codex app-server JSONL client.

Protocol pinned to the installed ``codex-cli 0.178.0-alpha.5`` schema bundle
(``codex app-server generate-json-schema``) and live handshakes:

- Transport: ``codex app-server --listen stdio://`` — newline-delimited JSON.
  Messages are JSON-RPC 2.0 shaped with the ``"jsonrpc": "2.0"`` header omitted.
- Handshake order is strict: ``initialize`` request -> ``initialized``
  notification -> ``thread/start`` (or ``thread/resume``) -> ``turn/start`` ->
  notification stream until ``turn/completed``.
- Server-initiated requests (approvals, ``item/tool/call``) carry an ``id`` and a
  ``method`` and must be answered with a matching ``id``.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CLIENT_NAME = "kait_harness"
CLIENT_TITLE = "KAIT Codex Harness"
CLIENT_VERSION = "0.1.0"

_APP_SERVER_ARGS = ("app-server", "--listen", "stdio://")
# Queued onto the notification stream when app-server closes stdout, so a
# consumer waiting for the next notification cannot block forever.
STREAM_CLOSED_METHOD = "__stream_closed__"
_STORE_PACKAGES_KEY = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion"
    r"\AppModel\Repository\Packages"
)


class CodexAppServerError(RuntimeError):
    """A JSON-RPC error, protocol violation, or failed turn from codex app-server."""


# ---------------------------------------------------------------------------
# CLI and isolated CODEX_HOME
# ---------------------------------------------------------------------------


def resolve_codex_cli(cli_path: str | None = None) -> str:
    """Locate the codex binary: explicit path, PATH, then the Windows Store package."""
    if cli_path:
        path = Path(cli_path).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Codex CLI not found at configured cli_path: {cli_path}")
        return str(path)
    found = shutil.which("codex")
    if found:
        return found
    if sys.platform == "win32":
        packaged = _windows_store_codex_cli()
        if packaged:
            return packaged
    raise FileNotFoundError(
        "Codex CLI not found. Install the Codex CLI (or the Codex desktop app) or set cli_path."
    )


def _windows_store_codex_cli() -> str | None:
    """Find the CLI inside an installed OpenAI.Codex Store package.

    The Store app ships the real CLI at ``<PackageRootFolder>\\app\\resources\\codex.exe``
    (the ``app\\codex.exe`` next to it is a small Electron launcher stub).
    """
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STORE_PACKAGES_KEY)
    except OSError:
        return None
    candidates: list[Path] = []
    try:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(key, index)
                index += 1
            except OSError:
                break
            if not name.startswith("OpenAI.Codex_"):
                continue
            try:
                with winreg.OpenKey(key, name) as package:
                    root, _ = winreg.QueryValueEx(package, "PackageRootFolder")
            except OSError:
                continue
            candidate = Path(root) / "app" / "resources" / "codex.exe"
            if candidate.is_file():
                candidates.append(candidate)
    finally:
        with contextlib.suppress(OSError):
            winreg.CloseKey(key)
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return str(candidates[0])


def render_provider_config_toml(*, model_provider: str, base_url: str, env_key: str) -> str:
    """The isolated CODEX_HOME config that declares the env_key model provider.

    ``env_key`` names the environment variable holding the owner-scoped credential,
    so app-server authenticates from the process environment and never writes
    ``auth.json``.
    """
    return (
        f'model_provider = "{model_provider}"\n'
        "\n"
        f"[model_providers.{model_provider}]\n"
        'name = "OpenAI"\n'
        f'base_url = "{base_url}"\n'
        f'env_key = "{env_key}"\n'
        'wire_api = "responses"\n'
    )


@dataclass
class CodexHome:
    path: Path
    cleanup: bool
    extra_args: list[str] = field(default_factory=list)


def prepare_codex_home(
    *,
    codex_home: str | None,
    model_provider: str,
    base_url: str,
    env_key: str,
    persist: bool = False,
) -> CodexHome:
    """Prepare an isolated CODEX_HOME that declares the env_key provider.

    Without ``codex_home`` a temporary directory is created and removed after the
    run. With a caller-owned home the config.toml is written only when absent;
    an existing config.toml is left untouched and the provider is passed as
    ``-c`` overrides instead.

    ``persist=True`` (a non-ephemeral thread) uses a durable home under the KAIT
    app-data root instead of a temporary one: app-server keeps a thread's rollout
    in CODEX_HOME, so a home that is deleted after the run would make the thread
    impossible to resume (``no rollout found for thread id``).
    """
    toml = render_provider_config_toml(model_provider=model_provider, base_url=base_url, env_key=env_key)
    if codex_home:
        path = Path(codex_home).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        config_file = path / "config.toml"
        if not config_file.exists():
            config_file.write_text(toml, encoding="utf-8")
            return CodexHome(path=path, cleanup=False)
        return CodexHome(
            path=path,
            cleanup=False,
            extra_args=[
                "-c", f'model_provider="{model_provider}"',
                "-c", f'model_providers.{model_provider}.name="OpenAI"',
                "-c", f'model_providers.{model_provider}.base_url="{base_url}"',
                "-c", f'model_providers.{model_provider}.env_key="{env_key}"',
                "-c", f'model_providers.{model_provider}.wire_api="responses"',
            ],
        )
    if persist:
        from kait_os_main.core.system.path_provider import get_app_data_root

        path = get_app_data_root() / "codex_harness" / "codex_home"
        path.mkdir(parents=True, exist_ok=True)
        config_file = path / "config.toml"
        if not config_file.exists():
            config_file.write_text(toml, encoding="utf-8")
        return CodexHome(path=path, cleanup=False)
    path = Path(tempfile.mkdtemp(prefix="kait-codex-home-"))
    (path / "config.toml").write_text(toml, encoding="utf-8")
    return CodexHome(path=path, cleanup=True)


def remove_codex_home(home: CodexHome) -> None:
    if home.cleanup:
        shutil.rmtree(home.path, ignore_errors=True)


def build_app_server_env(*, codex_home: Path, env_key: str, env_value: str) -> dict[str, str]:
    """Process environment for app-server: isolated CODEX_HOME + owner credential only."""
    env = dict(os.environ)
    env["CODEX_HOME"] = str(codex_home)
    env[env_key] = env_value
    return env


# ---------------------------------------------------------------------------
# Protocol parameter builders
# ---------------------------------------------------------------------------


def build_initialize_params(*, experimental: bool = True) -> dict[str, Any]:
    params: dict[str, Any] = {
        "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_TITLE, "version": CLIENT_VERSION},
    }
    if experimental:
        # thread/start.dynamicTools is an experimental field and is rejected
        # with "requires experimentalApi capability" without this opt-in.
        params["capabilities"] = {"experimentalApi": True}
    return params


def build_thread_start_params(resolved: Any, dynamic_tools: list[dict[str, Any]] | None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "cwd": resolved.cwd,
        "approvalPolicy": resolved.approval_policy,
        "sandbox": resolved.sandbox,
        "ephemeral": bool(resolved.ephemeral),
    }
    if resolved.model:
        params["model"] = resolved.model
    if resolved.developer_instructions:
        params["developerInstructions"] = resolved.developer_instructions
    if resolved.base_instructions:
        params["baseInstructions"] = resolved.base_instructions
    if resolved.service_tier:
        params["serviceTier"] = resolved.service_tier
    if dynamic_tools:
        params["dynamicTools"] = dynamic_tools
    return params


def build_thread_resume_params(resolved: Any, thread_id: str | None = None) -> dict[str, Any]:
    # thread/resume has no dynamicTools field (experimental schema, 0.178.0):
    # KAIT tools are declared on thread/start only.
    return {
        "threadId": thread_id or resolved.resume_thread_id,
        "cwd": resolved.cwd,
        "approvalPolicy": resolved.approval_policy,
        "sandbox": resolved.sandbox,
    }


def build_turn_start_params(resolved: Any, thread_id: str, prompt: str) -> dict[str, Any]:
    params: dict[str, Any] = {
        "threadId": thread_id,
        "input": [{"type": "text", "text": prompt}],
    }
    if resolved.model:
        params["model"] = resolved.model
    if resolved.reasoning_effort:
        params["effort"] = resolved.reasoning_effort
    return params


# ---------------------------------------------------------------------------
# JSONL client
# ---------------------------------------------------------------------------

ServerRequestHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class CodexAppServerClient:
    """One ``codex app-server`` process over stdio JSONL."""

    def __init__(
        self,
        *,
        cli_path: str,
        extra_args: list[str] | None = None,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        server_request_handler: ServerRequestHandler | None = None,
    ) -> None:
        self._cli_path = cli_path
        self._extra_args = list(extra_args or [])
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._handler = server_request_handler
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._write_lock = asyncio.Lock()

    # -- lifecycle --------------------------------------------------------

    async def start(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            self._cli_path,
            *_APP_SERVER_ARGS,
            *self._extra_args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._cwd,
            env=self._env,
        )
        self._spawn(self._read_stdout())
        self._spawn(self._drain_stderr())

    async def close(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(CodexAppServerError("app-server connection closed"))
        self._pending.clear()

    def _spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # -- wire -------------------------------------------------------------

    async def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise CodexAppServerError("app-server is not running")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        async with self._write_lock:
            proc.stdin.write(line.encode("utf-8"))
            await proc.stdin.drain()

    async def request(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        payload: dict[str, Any] = {"id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload)
        try:
            message = await (asyncio.wait_for(future, timeout) if timeout else future)
        finally:
            self._pending.pop(request_id, None)
        if "error" in message:
            error = message.get("error") or {}
            raise CodexAppServerError(f"{method} failed: {error.get('message') or error}")
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload)

    async def initialize(self, *, experimental: bool = True) -> dict[str, Any]:
        result = await self.request("initialize", build_initialize_params(experimental=experimental))
        await self.notify("initialized")
        return result

    async def next_notification(self, timeout: float | None = None) -> dict[str, Any] | None:
        if timeout is None:
            return await self._notifications.get()
        try:
            return await asyncio.wait_for(self._notifications.get(), timeout)
        except asyncio.TimeoutError:
            return None

    # -- readers ----------------------------------------------------------

    async def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    logger.warning("[CodexAppServer] Non-JSON stdout line ignored: %s", text[:200])
                    continue
                if not isinstance(message, dict):
                    continue
                if "id" in message and "method" in message:
                    self._spawn(self._handle_server_request(message))
                elif "id" in message:
                    future = self._pending.pop(message["id"], None)
                    if future is not None and not future.done():
                        future.set_result(message)
                elif "method" in message:
                    self._notifications.put_nowait(message)
        finally:
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(CodexAppServerError("app-server closed its stdout"))
            self._notifications.put_nowait({"method": STREAM_CLOSED_METHOD})

    async def _drain_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            if text:
                logger.debug("[CodexAppServer stderr] %s", text[:400])

    async def _handle_server_request(self, message: dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        try:
            if self._handler is None:
                raise CodexAppServerError(f"No server request handler for {method}")
            result = await self._handler(method, params)
        except Exception as exc:  # fail closed: answer with a JSON-RPC error
            await self._send({"id": message["id"], "error": {"code": -32601, "message": str(exc)}})
            return
        await self._send({"id": message["id"], "result": result})


__all__ = [
    "CLIENT_NAME",
    "CLIENT_TITLE",
    "CLIENT_VERSION",
    "CodexAppServerClient",
    "CodexAppServerError",
    "CodexHome",
    "STREAM_CLOSED_METHOD",
    "build_app_server_env",
    "build_initialize_params",
    "build_thread_resume_params",
    "build_thread_start_params",
    "build_turn_start_params",
    "prepare_codex_home",
    "remove_codex_home",
    "render_provider_config_toml",
    "resolve_codex_cli",
]
