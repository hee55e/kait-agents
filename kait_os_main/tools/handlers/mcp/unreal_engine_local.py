"""Installation-authorized official Unreal editor HTTP transport policy.

Not a public remote-MCP exception or an alternate protocol implementation.
The administrator owns the exact port and user allowlist; callers cannot supply
URLs, headers, queries, executable paths or policy flags. Uses shared MCP parser.
"""
from __future__ import annotations

import asyncio
import json
import os
import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import httpx

from kait_os_main.config.core.mcp import MCPConfig
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL, get_active_capability_profile,
)
from .mcp_sse_handler import MCPStreamableHTTPClient

CANONICAL_CONFIG = {"transport": "http", "url": "http://127.0.0.1:8000/mcp"}
# One editor endpoint per installation, across users, not one lock per user.
_EDITOR_LOCK = asyncio.Lock()


def installation_path() -> Path:
    return Path.home() / ".kait/runtime/mcp/unreal-engine.json"


def approved_endpoint(user_id: str, config: dict) -> str:
    if get_active_capability_profile().name != PROFILE_CLIENT_LOCAL:
        raise ValueError("unreal_engine requires client_local runtime")
    if config != CANONICAL_CONFIG:
        raise ValueError("unreal_engine requires the exact official catalog config; custom endpoints are denied")
    try:
        approval = json.loads(installation_path().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("unreal_engine installation approval missing or invalid; no request sent") from exc
    if (not isinstance(approval, dict)
            or set(approval) != {"version", "enabled", "port", "user_ids", "listener_pid", "listener_started_at", "editor_executable", "project_file", "project_sha256"}
            or type(approval["version"]) is not int or approval["version"] != 1
            or approval["enabled"] is not True
            or type(approval["port"]) is not int or not 1024 <= approval["port"] <= 65535
            or not isinstance(approval["user_ids"], list) or not approval["user_ids"]):
        raise ValueError("unreal_engine installation approval schema rejected")
    try:
        allowed = {str(UUID(value)) for value in approval["user_ids"]}
        user = str(UUID(str(user_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("unreal_engine approval requires canonical KAIT user UUIDs") from exc
    if user not in allowed:
        raise ValueError("unreal_engine user is not installation-authorized")
    verify_listener(approval)
    return f"http://127.0.0.1:{approval['port']}/mcp"


def verify_listener(approval: dict) -> None:
    """Check exact approved process generation and project on every send.

    serverInfo is not trust. OS inspection errors and process replacement deny.
    Administrator writes this non-secret attestation only after reviewing the
    installed official engine and project; it is never populated from a peer.
    """
    import psutil
    try:
        pid = approval["listener_pid"]
        if type(pid) is not int or pid <= 0:
            raise ValueError("invalid listener pid")
        process = psutil.Process(pid)
        executable = Path(approval["editor_executable"])
        project = Path(approval["project_file"])
        if (not executable.is_absolute() or not project.is_absolute()
                or executable.name.lower() not in {"unrealeditor.exe", "unrealeditor"}
                or not executable.is_file() or not project.is_file()
                or project.suffix.lower() != ".uproject"
                or Path(process.exe()).resolve() != executable.resolve()
                or type(approval["listener_started_at"]) not in {int, float}
                or process.create_time() != approval["listener_started_at"]
                or hashlib.sha256(project.read_bytes()).hexdigest() != approval["project_sha256"]):
            raise ValueError("stale process or project attestation")
        args = process.cmdline()
        if not any(Path(arg).resolve() == project.resolve() for arg in args if arg.lower().endswith(".uproject")):
            raise ValueError("approved project does not match editor command line")
        listeners = [item for item in psutil.net_connections(kind="tcp")
                     if item.status == psutil.CONN_LISTEN and item.laddr.port == approval["port"]]
        if not listeners or any(item.pid != pid or item.laddr.ip != "127.0.0.1" for item in listeners):
            raise ValueError("port is not exclusively owned by approved loopback editor")
    except Exception as exc:
        raise ValueError("unreal_engine listener ownership missing/stale/uninspectable; no request sent") from exc


async def validate_registered_manual(user_id: str, provider: dict, manual: dict, db) -> str:
    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.services.connector_handlers.tool_reconcile import validate_connector_provenance, canonical_definition_hash
    if db is None or provider != manual.get("tool_provider"):
        raise ValueError("Unreal requires a registered owner-scoped tool; direct provider spoof denied")
    row = await crud_user_tools.get_user_tool_by_name(db=db, user_id=UUID(user_id), tool_name=manual.get("name"))
    if row is None or not row.is_active or str(row.user_id) != user_id:
        raise ValueError("Unreal registered tool is missing, inactive or foreign")
    stored = row.definition or {}
    target = stored.get("tool_provider", {}).get("config", {}).get("target_tool_name")
    if (not validate_connector_provenance(stored, connector_id="unreal_engine", connector_type="mcp", original_tool_name=target)
            or canonical_definition_hash(stored) != canonical_definition_hash(manual)
            or stored.get("tool_provider") != provider
            or stored.get("metadata", {}).get("risk_level") != ("safe" if target in {"list_toolsets", "describe_toolset"} else "high")):
        raise ValueError("Unreal registered tool provenance/config/risk drift; rediscover and reconcile")
    return target


class UnrealEditorHTTPClient(MCPStreamableHTTPClient):
    """Policy-only specialization: no proxies, DNS, redirects or caller secrets."""

    def __init__(self, user_id: str, config: dict):
        self.user_id = user_id
        self.config = dict(config)
        super().__init__(approved_endpoint(user_id, config))

    async def _admit_endpoint(self) -> None:
        if self.mcp_endpoint != approved_endpoint(self.user_id, self.config):
            raise ValueError("Unreal installation authority changed; reconnect explicitly")

    def _create_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=MCPConfig.HTTP_TIMEOUT, trust_env=False, follow_redirects=False,
            transport=httpx.AsyncHTTPTransport(retries=0),
        )

    async def _send_http_request(self, request: httpx.Request, *, stream: bool = False) -> httpx.Response:
        await self._admit_endpoint()
        if str(request.url) != self.mcp_endpoint or request.method != "POST":
            raise ValueError("Unreal request destination rejected")
        response = await self._client.send(request, stream=stream, follow_redirects=False)
        if 300 <= response.status_code < 400:
            await response.aclose()
            raise ValueError("Unreal MCP redirects are forbidden")
        return response

    def _validate_jsonrpc_response(self, response_data, request_id: str) -> None:
        if (not isinstance(response_data, dict) or response_data.get("jsonrpc") != "2.0"
                or response_data.get("id") != request_id
                or ("result" in response_data) == ("error" in response_data)):
            raise ValueError("Unreal response is malformed or uncorrelated; outcome uncertain")

    async def list_tools(self) -> list[dict]:
        # connect() already initialized, even if this peer is stateless.
        result = await self._send_request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list) or not tools:
            raise ValueError("Unreal returned no tool descriptors; enable AllToolsets or selected plugins")
        names = [tool.get("name") if isinstance(tool, dict) else None for tool in tools]
        if any(not isinstance(name, str) or not name.strip() for name in names) or len(set(names)) != len(names):
            raise ValueError("Unreal tool descriptors must have unique nonempty names")
        return tools


@contextmanager
def installation_lease():
    """Nonblocking OS lock; marker survives process death and backend restart."""
    root = installation_path().parent
    root.mkdir(parents=True, exist_ok=True)
    # O_CREAT without O_APPEND: always lock byte zero, including nonempty files.
    descriptor = os.open(root / "unreal-engine.lock", os.O_RDWR | os.O_CREAT, 0o600)
    handle = os.fdopen(descriptor, "r+b")
    try:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Unreal editor request already in flight in another backend process") from exc
        try:
            marker = root / "unreal-engine.inflight"
            if marker.exists():
                raise ValueError("Unreal previous outcome uncertain. Administrator must verify editor completion and explicitly remove unreal-engine.inflight; restart alone is not recovery")
            yield marker
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


async def request_unreal(user_id: str, config: dict, *, method: str, params: dict | None = None):
    approved_endpoint(user_id, config)
    async with _EDITOR_LOCK:
        with installation_lease() as marker:
            return await _request_locked(user_id, config, method=method, params=params, marker=marker)


async def _request_locked(user_id: str, config: dict, *, method: str, params: dict | None, marker: Path):
    """Called only by UserMCPManager; registered tools still enter through gate.

    Generic RPC does not authorize tools/call: manager's tool route supplies it.
    An uncertain call leaves durable quarantine until administrator recovery;
    releasing an asyncio lock alone does not prove the editor stopped executing.
    """
    client = UnrealEditorHTTPClient(user_id, config)
    try:
        if not await client.connect():
            raise ValueError("Official Unreal editor handshake failed; no tool dispatched")
        info = client.initialize_result.get("serverInfo", {})
        if info.get("name") != "unreal-mcp":
            raise ValueError("Expected official unreal-mcp serverInfo; no tool dispatched")
        if method == "tools/list":
            return await client.list_tools()
        if method != "tools/call":
            raise ValueError("Unreal raw RPC is restricted to discovery; use registered tool gate")
        # Create before dispatch; cancellation, crash or transport uncertainty
        # leaves durable quarantine. Never automatically replay a tool call.
        with marker.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps({"user_id": user_id, "method": method}))
            handle.flush()
            os.fsync(handle.fileno())
        result = await client.call_method(method, params or {}, timeout=120)
        if (not isinstance(result, dict) or not isinstance(result.get("content"), list)
                or ("isError" in result and type(result["isError"]) is not bool)):
            raise ValueError("Unreal CallToolResult malformed; outcome uncertain")
        marker.unlink()
        return result
    finally:
        await client.disconnect()
