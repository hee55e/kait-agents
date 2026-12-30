# 파일명: tools/handlers/user_mcp_handler.py
"""
사용자별 MCP 프로세스 관리 핸들러
각 사용자마다 독립된 MCP 프로세스 풀을 관리
10,000+ 사용자 지원을 위한 안전한 프로세스 격리
"""

import asyncio
import importlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import weakref
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability.execution_trace import emit_execution_trace
from kait_os_main.config.core.mcp import MCPConfig
from kait_os_main.config.loaders.env_integration import env_resolver

# MCP 중앙화된 상수 및 에러
from kait_os_main.core.mcp import (
    MCPPoolConfig,
    MCPTimeout,
    normalize_mcp_server_config,
)
from kait_os_main.core.mcp.remote_http import (
    MCPRemoteAdmissionError,
    admit_remote_mcp_url,
    create_remote_mcp_http_client,
)
from kait_os_main.services.connector_auth_runtime import (
    STATUS_CONNECTED,
    STATUS_ERROR,
    STATUS_EXPIRED,
    connector_auth_mode_requires_reauth,
    connector_auth_mode_supports_refresh,
    normalize_connector_auth_mode,
)
from kait_os_main.services.tools.shell_process_identity import capture_process_identity
from kait_os_main.services.tools.shell_process_tree import (
    collect_potential_escaped_processes,
    terminate_owned_process_tree,
)
from kait_os_main.services.tools.windows_job_object import (
    WindowsJobOwnership,
    project_windows_job_authority,
    windows_suspended_creation_flags,
)
from kait_os_main.utils.json_utils import to_json_compatible

logger = logging.getLogger(__name__)


def _process_handle_gone(expected: Any) -> bool:
    """Whether the exact leased stdio process is proven no longer running.

    A fenced close must distinguish "the process I leased has exited" (that IS
    the cleanup this call confirms) from "another process now holds the slot"
    (a real refusal). Only positive exit evidence counts; an unmeasurable
    handle stays a refusal so cleanup is never claimed without proof.
    """
    process = getattr(expected, "process", None)
    if process is None:
        # No OS handle was ever attached to this lease and the pool no longer
        # holds it, so nothing can still be running on its behalf.
        return True
    try:
        return process.poll() is not None
    except Exception:
        return False


def _stdio_read_tool(process, request):
    params = request.get("params")
    tool = params.get("name") if isinstance(params, dict) else None
    if (process.server_name == "cua-driver" and request.get("method") == "tools/call"
            and isinstance(tool, str) and tool in {"list_apps", "list_windows", "get_window_state"}):
        return tool
    return None


@contextmanager
def _stdio_read_timing(process, request, stage, read_id):
    """Fixed read-RPC boundaries only; not native-internal provider timings.

    Roundtrip includes pipe IO and native scheduling. No raw arguments, request
    IDs, user/server names, result bodies or exception strings are recorded.
    """
    tool = _stdio_read_tool(process, request)
    if tool is None:
        yield
        return
    if stage not in {"io_lock", "executor_queue", "roundtrip"}:
        raise ValueError("Unknown stdio read timing stage")
    started = time.monotonic()
    fields = {"operation": stage, "tool_action": tool, "stdio_read_id": read_id}
    emit_execution_trace("computer_use_stdio_read", status="started", **fields)
    outcome = "complete"
    try:
        yield
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except BaseException:
        outcome = "failed"
        raise
    finally:
        emit_execution_trace("computer_use_stdio_read", status=outcome,
                             duration_ms=round((time.monotonic() - started) * 1000, 3), **fields)


_MCP_STARTUP_OUTCOME_NOT_CREATED = "not_created"
_MCP_STARTUP_OUTCOME_SETTLED_NO_RESOURCE = "settled_no_resource"
_MCP_SAFE_STARTUP_OUTCOMES = frozenset(
    {
        _MCP_STARTUP_OUTCOME_NOT_CREATED,
        _MCP_STARTUP_OUTCOME_SETTLED_NO_RESOURCE,
    }
)
_MCP_STARTUP_OUTCOME_OBSERVER: ContextVar[Callable[[str], None] | None] = ContextVar(
    "mcp_startup_outcome_observer",
    default=None,
)


class _MCPProcessStartupFailure(Exception):
    """Executor-bound spawn failure with manager-proven no-resource evidence."""

    def __init__(self, outcome: str, cause: BaseException) -> None:
        if outcome not in _MCP_SAFE_STARTUP_OUTCOMES:
            raise ValueError("unsupported MCP startup outcome")
        super().__init__(str(cause))
        self.outcome = outcome
        self.cause = cause


def _observe_mcp_startup_outcome(outcome: str) -> None:
    observer = _MCP_STARTUP_OUTCOME_OBSERVER.get()
    if observer is None:
        return
    # The observer owns safety evidence consumed by the durable lifecycle.
    # Contradictions must abort the startup path instead of being logged and
    # silently preserving a potentially unsafe prior outcome.
    observer(outcome)


_WINDOWS_STDIO_BASELINE_ENV_KEYS = {
    "SYSTEMROOT": "SystemRoot",
    "WINDIR": "WINDIR",
    "COMSPEC": "COMSPEC",
    "PATHEXT": "PATHEXT",
    "PATH": "PATH",
    "APPDATA": "APPDATA",
    "LOCALAPPDATA": "LOCALAPPDATA",
    "USERPROFILE": "USERPROFILE",
    "SYSTEMDRIVE": "SystemDrive",
    "TEMP": "TEMP",
    "TMP": "TMP",
}
_POSIX_STDIO_BASELINE_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
)


def _build_stdio_parent_env(*, inherit_env: bool, platform: str) -> dict[str, str]:
    """Return the parent-derived environment allowed for a stdio MCP child."""
    if inherit_env:
        return dict(os.environ)

    if platform == "win32":
        parent_by_upper = {str(key).upper(): str(value) for key, value in os.environ.items()}
        return {
            canonical_key: parent_by_upper[upper_key]
            for upper_key, canonical_key in _WINDOWS_STDIO_BASELINE_ENV_KEYS.items()
            if upper_key in parent_by_upper
        }

    return {
        key: str(os.environ[key])
        for key in _POSIX_STDIO_BASELINE_ENV_KEYS
        if key in os.environ
    }


# MCPTransport는 core.mcp에서 import됨


@dataclass
class UserMCPProcess:
    """사용자별 MCP 프로세스 정보"""

    server_name: str
    user_id: str
    process: subprocess.Popen | None = None  # Use synchronous Popen

    process_identity: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    windows_job_ownership: WindowsJobOwnership | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    windows_job_authority: dict[str, Any] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    initialized: bool = False
    capabilities: dict[str, Any] = field(default_factory=dict)
    discovered_tools: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    use_count: int = 0
    lifecycle_generation: int = 0
    stderr_tail: deque[str] = field(default_factory=lambda: deque(maxlen=200), repr=False, compare=False)
    startup_error: str | None = field(default=None, repr=False, compare=False)
    io_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    def is_alive(self) -> bool:
        """프로세스가 살아있는지 확인"""
        if not self.process:
            return False
        # poll()은 returncode 속성을 업데이트합니다.
        return self.process.poll() is None

    def mark_used(self) -> None:
        """사용 표시"""
        self.last_used = time.time()
        self.use_count += 1


@dataclass(frozen=True, slots=True)
class UserMCPProcessLease:
    """Process-local exact lease used to fence stale close operations."""

    process: UserMCPProcess = field(repr=False, compare=False)
    generation: int
    process_identity: dict[str, Any] | None = None
    windows_job_authority: dict[str, Any] | None = None


@dataclass
class UserSSEClient:
    """사용자별 SSE MCP 클라이언트 정보"""

    server_name: str
    user_id: str
    client: Any  # MCPStreamableHTTPClient
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    last_ping: float = field(default_factory=time.time)
    use_count: int = 0
    in_flight: int = 0
    is_connected: bool = True
    reconnect_attempts: int = 0
    max_reconnect_attempts: int = 3

    async def is_alive(self) -> bool:
        """클라이언트 연결 상태 확인 (ping 테스트)"""
        if not self.is_connected:
            return False
        try:
            # MCP ping 요청
            result = await self.client.ping()
            self.last_ping = time.time()
            return result is not None
        except Exception as e:
            logger.warning(f"SSE client ping failed for {self.server_name}: {e}")
            self.is_connected = False
            return False

    def mark_used(self) -> None:
        """사용 표시"""
        self.last_used = time.time()
        self.use_count += 1

    async def reconnect(self) -> bool:
        """재연결 시도"""
        if self.reconnect_attempts >= self.max_reconnect_attempts:
            logger.error(f"Max reconnect attempts reached for {self.server_name}")
            return False

        try:
            self.reconnect_attempts += 1
            connected = await self.client.connect()
            if connected:
                self.is_connected = True
                self.reconnect_attempts = 0
                self.last_ping = time.time()
                logger.info(f"SSE client reconnected successfully for {self.server_name}")
                return True
            return False
        except Exception as e:
            logger.error(f"SSE reconnect failed for {self.server_name}: {e}")
            return False


@dataclass
class UserMCPPool:
    """
    사용자별 MCP 프로세스 풀

    특징:
    - 프로세스 수 제한
    - 자동 정리
    - 요청 큐잉
    """

    user_id: str
    max_processes: int = 3  # 사용자당 최대 3개 프로세스
    processes: dict[str, UserMCPProcess] = field(default_factory=dict)
    pending_requests: asyncio.Queue = field(default_factory=lambda: asyncio.Queue())
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)

    def mark_used(self) -> None:
        self.last_used = time.time()

    def get_process(self, server_name: str) -> UserMCPProcess | None:
        """프로세스 가져오기"""
        proc = self.processes.get(server_name)
        if proc and proc.is_alive():
            self.mark_used()
            proc.mark_used()
            return proc
        return None

    def add_process(self, server_name: str, process: UserMCPProcess) -> bool:
        """Add a process only when the caller has already secured capacity."""
        if server_name not in self.processes and len(self.processes) >= self.max_processes:
            raise RuntimeError(f"Maximum MCP process limit reached: {self.max_processes}")

        self.mark_used()
        self.processes[server_name] = process
        return True

    async def _terminate_process(self, process: UserMCPProcess) -> bool:
        """Terminate a process and confirm that it is no longer alive.

        Failure is raised instead of being logged-and-swallowed so callers do not
        drop the only tracked handle to a credential-bearing MCP subprocess.
        """
        popen = process.process
        if popen is None:
            return True

        if sys.platform == "win32" and process.windows_job_ownership is not None:
            job = process.windows_job_ownership
            cleanup = await asyncio.to_thread(
                job.terminate,
                exit_code=1,
                timeout_seconds=10.0,
            )
            if cleanup.get("cleanup_complete") is not True:
                raise RuntimeError(
                    "MCP Windows Job remained active after exact cleanup: "
                    f"{cleanup.get('status') or 'unknown'}"
                )
            job.close()
            process.windows_job_ownership = None
            return True

        # On Windows, package launchers such as uvx can exit before their stdio
        # server descendants. Preserve exact ownership with the captured root
        # identity, terminate its live tree when possible, then reclaim only direct
        # children whose PPID and create time prove they came from that root. Never
        # kill unrelated MCP processes by executable name.
        if sys.platform == "win32" and process.process_identity:
            if process.is_alive():
                cleanup = await terminate_owned_process_tree(
                    process=popen,
                    identity=process.process_identity,
                    force=True,
                    platform=sys.platform,
                )
                if not cleanup.get("cleanup_complete"):
                    raise RuntimeError(
                        "MCP process tree remained alive after exact Windows cleanup: "
                        f"{cleanup.get('status') or 'unknown'}"
                    )

            escaped = collect_potential_escaped_processes(
                process.process_identity,
                limit=20,
                settle_seconds=0.2,
            )
            residuals: list[dict[str, Any]] = []
            for candidate in escaped.get("escaped_processes") or []:
                if candidate.get("parent_pid_match") is not True:
                    continue
                child_identity = capture_process_identity(candidate.get("pid"))
                if child_identity is None:
                    continue
                child_cleanup = await terminate_owned_process_tree(
                    process=None,
                    identity=child_identity,
                    force=True,
                    platform=sys.platform,
                )
                if not child_cleanup.get("cleanup_complete"):
                    residuals.append(child_cleanup)
            if residuals:
                raise RuntimeError(
                    "MCP escaped process subtree remained alive after exact Windows cleanup"
                )
            return True

        if not process.is_alive():
            return True

        terminate_error: Exception | None = None
        try:
            popen.terminate()
        except Exception as exc:
            terminate_error = exc
            logger.warning("Graceful MCP process termination failed: %s", exc)

        if terminate_error is None:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and popen.poll() is None:
                await asyncio.sleep(0.05)

        if popen.poll() is None:
            try:
                popen.kill()
            except Exception as exc:
                detail = f"terminate_error={terminate_error!r}, kill_error={exc!r}"
                raise RuntimeError(f"Failed to terminate MCP process ({detail})") from exc

            kill_deadline = time.monotonic() + 5.0
            while time.monotonic() < kill_deadline and popen.poll() is None:
                await asyncio.sleep(0.05)

        if popen.poll() is None:
            raise RuntimeError("MCP process remained alive after terminate/kill attempts")
        return True

    async def cleanup_old_processes(self, ttl_seconds: int = 300) -> int:
        """오래된 프로세스 정리"""
        current_time = time.time()
        to_remove = [
            (name, proc)
            for name, proc in self.processes.items()
            if current_time - proc.last_used > ttl_seconds
        ]
        removed = 0

        for name, proc in to_remove:
            await self._terminate_process(proc)
            if self.processes.get(name) is proc:
                self.processes.pop(name, None)
                removed += 1

        return removed

    async def terminate_all(self) -> None:
        """모든 프로세스 종료"""
        for proc in self.processes.values():
            await self._terminate_process(proc)
        self.processes.clear()

    def get_stats(self) -> dict[str, Any]:
        """통계 정보"""
        return {
            "user_id": self.user_id,
            "process_count": len(self.processes),
            "max_processes": self.max_processes,
            "total_use_count": sum(p.use_count for p in self.processes.values()),
            "age_seconds": time.time() - self.created_at,
        }


class UserMCPManager:
    """
    사용자별 MCP 프로세스 관리자

    특징:
    - 사용자별 프로세스 풀 격리 (stdio)
    - 사용자별 HTTP 클라이언트 관리 (http)
    - 자동 프로세스 제한 및 정리
    - 10K+ 사용자 지원
    """

    def __init__(
        self,
        max_pools: int = MCPConfig.MAX_POOLS,
        max_processes_per_user: int = MCPConfig.MAX_PROCESSES_PER_USER,
        process_ttl_seconds: int = MCPConfig.PROCESS_TTL_SECONDS,
        pool_ttl_seconds: int = MCPConfig.POOL_TTL_SECONDS,
        sse_client_ttl_seconds: int = MCPConfig.SSE_CLIENT_TTL_SECONDS,
        sse_ping_interval_seconds: int = MCPConfig.SSE_PING_INTERVAL,
        timeout_seconds: int = MCPConfig.DEFAULT_TIMEOUT,
        cleanup_interval_seconds: int = MCPConfig.CLEANUP_INTERVAL,
    ):
        """
        초기화 - MCPConfig에서 설정값 로드
        """
        self._pools: dict[str, UserMCPPool] = {}
        self._pool_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._server_lifecycle_locks: weakref.WeakValueDictionary[
            tuple[str, str], asyncio.Lock
        ] = weakref.WeakValueDictionary()
        self._server_lifecycle_generations: dict[tuple[str, str], int] = {}
        self._process_capacity_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._max_pools = max_pools
        self._max_processes_per_user = max_processes_per_user
        self._process_ttl = process_ttl_seconds
        self._pool_ttl = pool_ttl_seconds
        self._sse_client_ttl = sse_client_ttl_seconds
        self._sse_ping_interval = sse_ping_interval_seconds
        self._timeout = timeout_seconds
        self._cleanup_interval = cleanup_interval_seconds
        self.protocol_version = MCPConfig.PROTOCOL_VERSION

        # HTTP 클라이언트 저장소 (user_id -> {client, last_used, created_at})
        self._http_clients: dict[str, dict[str, Any]] = {}
        self._http_client_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._http_client_ttl = MCPPoolConfig.HTTP_CLIENT_TTL_SECONDS

        # SSE 클라이언트 저장소 (user_id:server_name → UserSSEClient)
        self._sse_clients: dict[str, UserSSEClient] = {}
        self._sse_client_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

        # 통계
        self._stats = {
            "pools_created": 0,
            "pools_reused": 0,
            "pools_cleaned": 0,
            "processes_created": 0,
            "processes_terminated": 0,
            "http_requests": 0,
            "sse_clients_created": 0,
            "sse_clients_reused": 0,
            "sse_clients_reconnected": 0,
            "sse_clients_cleaned": 0,
        }

        self._cleanup_task: asyncio.Task | None = None
        self._sse_ping_task: asyncio.Task | None = None
        self._shutdown = False

        # 정리 태스크 시작
        self._cleanup_task = asyncio.create_task(self._cleanup_loop())
        self._sse_ping_task = asyncio.create_task(self._sse_ping_loop())

        logger.info(
            f"[UserMCPManager] Initialized: max_pools={max_pools}, max_proc/user={max_processes_per_user}, sse_ttl={sse_client_ttl_seconds}s"
        )

    @staticmethod
    def _extract_mcp_error_message(payload: Any) -> str | None:
        if isinstance(payload, str):
            stripped = payload.strip()
            if stripped.startswith("[MCP Error]"):
                stripped = stripped[len("[MCP Error]") :].strip()
            return stripped or None

        if isinstance(payload, dict) and "error" in payload:
            error = payload.get("error")
            if isinstance(error, dict):
                message = error.get("message")
                if message is not None:
                    return str(message).strip() or None
            if error is not None:
                return str(error).strip() or None

        return None

    @staticmethod
    async def _release_db_transaction_before_remote_wait(db: AsyncSession | None) -> None:
        """Return a checked-out DB connection before waiting on an MCP peer."""
        if db is None:
            return
        in_transaction = getattr(db, "in_transaction", None)
        if not callable(in_transaction) or not in_transaction():
            return
        await db.rollback()

    @staticmethod
    def _map_runtime_status_to_db_status(runtime_status: str) -> str:
        if runtime_status == STATUS_CONNECTED:
            return "connected"
        if runtime_status == STATUS_EXPIRED:
            return "expired"
        return "error"

    @staticmethod
    def _to_user_uuid(user_id: str | None) -> UUID | None:
        if not user_id:
            return None
        try:
            return UUID(str(user_id))
        except Exception:
            return None

    def _resolve_connector_auth_mode(
        self,
        *,
        server_name: str | None,
        server_config: dict[str, Any] | None,
    ) -> str:
        if not server_name:
            return normalize_connector_auth_mode(None)

        try:
            from kait_os_main.services.connector_handlers import connector_registry

            cfg = connector_registry.get_config_safe(server_name)
            if cfg:
                return normalize_connector_auth_mode(cfg.get("auth_type"), cfg.get("connector_type"))
        except Exception:
            pass

        config = server_config or {}
        config_auth_type = config.get("auth_type")
        if config_auth_type:
            return normalize_connector_auth_mode(config_auth_type, config.get("connector_type"))

        headers = config.get("headers") or {}
        header_keys = {str(key).strip().lower() for key in headers}
        if "authorization" in header_keys:
            return normalize_connector_auth_mode("bearer")
        if {"x-api-key", "api-key"} & header_keys:
            return normalize_connector_auth_mode("token")

        query_params = config.get("query_params") or {}
        query_keys = {str(key).strip().lower() for key in query_params}
        if {"api_key", "token", "access_token"} & query_keys:
            return normalize_connector_auth_mode("token")

        return normalize_connector_auth_mode(None)

    async def _update_connector_status(
        self,
        *,
        db: AsyncSession | None,
        user_id: str | None,
        connector_id: str | None,
        runtime_status: str,
        status_message: str | None = None,
    ) -> None:
        if not db or not connector_id:
            return

        user_uuid = self._to_user_uuid(user_id)
        if not user_uuid:
            return

        try:
            from kait_os_main.crud.user import crud_user_connector

            updated = await crud_user_connector.update_connector(
                db,
                user_uuid,
                connector_id,
                status=self._map_runtime_status_to_db_status(runtime_status),
                status_message=status_message,
            )
            if updated:
                await db.commit()
        except Exception as exc:
            logger.debug(
                "[MCP HTTP] Failed to update connector status (connector=%s, user=%s): %s",
                connector_id,
                user_id,
                exc,
            )

    async def _mark_auth_failure(
        self,
        *,
        db: AsyncSession | None,
        user_id: str | None,
        connector_id: str | None,
        auth_mode: str,
        error_message: str,
        refresh_attempted: bool,
    ) -> None:
        runtime_status = STATUS_ERROR
        if refresh_attempted and connector_auth_mode_supports_refresh(auth_mode):
            runtime_status = STATUS_EXPIRED
        elif connector_auth_mode_requires_reauth(auth_mode):
            runtime_status = STATUS_ERROR

        await self._update_connector_status(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            runtime_status=runtime_status,
            status_message=error_message,
        )

    def _get_pool_lock(self, user_id: str) -> asyncio.Lock:
        lock = self._pool_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._pool_locks[user_id] = lock
        return lock

    def _get_process_capacity_lock(self, user_id: str) -> asyncio.Lock:
        lock = self._process_capacity_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._process_capacity_locks[user_id] = lock
        return lock

    async def _ensure_process_capacity(
        self,
        *,
        user_id: str,
        server_name: str,
        pool: UserMCPPool,
    ) -> None:
        """Evict one confirmed-stopped process before admitting a new server."""
        max_processes = getattr(pool, "max_processes", self._max_processes_per_user)
        if server_name in pool.processes or len(pool.processes) < max_processes:
            return
        if not pool.processes:
            raise RuntimeError(f"Maximum MCP process limit reached: {max_processes}")

        oldest = min(pool.processes.values(), key=lambda process: process.last_used)
        oldest_generation = self._get_server_lifecycle_generation(
            user_id,
            oldest.server_name,
        )
        closed = await self.close_server_process(
            user_id,
            oldest.server_name,
            _expected_process=oldest,
            _expected_generation=oldest_generation,
        )
        if not closed or pool.processes.get(oldest.server_name) is oldest:
            raise RuntimeError(
                f"Unable to free MCP process capacity for server '{server_name}'"
            )
        if len(pool.processes) >= max_processes:
            raise RuntimeError(f"Maximum MCP process limit reached: {max_processes}")

    @staticmethod
    def _server_lifecycle_key(user_id: str, server_name: str) -> tuple[str, str]:
        return str(user_id), str(server_name)

    def _get_server_lifecycle_lock(
        self,
        user_id: str,
        server_name: str,
    ) -> asyncio.Lock:
        key = self._server_lifecycle_key(user_id, server_name)
        lock = self._server_lifecycle_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._server_lifecycle_locks[key] = lock
        return lock

    def _get_server_lifecycle_generation(self, user_id: str, server_name: str) -> int:
        key = self._server_lifecycle_key(user_id, server_name)
        return self._server_lifecycle_generations.get(key, 0)

    def _stdio_process_is_current(
        self,
        *,
        user_id: str,
        server_name: str,
        pool: UserMCPPool,
        process: UserMCPProcess,
        generation: int,
    ) -> bool:
        return (
            self._get_server_lifecycle_generation(user_id, server_name) == generation
            and pool.processes.get(server_name) is process
            and process.lifecycle_generation == generation
        )

    @staticmethod
    def _build_stdio_process_lease(
        process: UserMCPProcess,
        generation: int,
    ) -> UserMCPProcessLease:
        identity = process.process_identity
        return UserMCPProcessLease(
            process=process,
            generation=generation,
            process_identity=(dict(identity) if isinstance(identity, dict) else None),
            windows_job_authority=project_windows_job_authority(
                process.windows_job_authority
            ),
        )

    async def _acquire_stdio_process(
        self,
        *,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        db: AsyncSession | None,
    ) -> tuple[UserMCPPool, UserMCPProcess | None, int] | None:
        """Acquire the exact server generation without spanning remote stdio waits.

        A close advances the generation once before termination and once after
        termination. Requests that began before or during that close therefore
        cannot create a replacement process after the lifecycle lock is released.
        """
        # Admission is a hot-reload dependency of the Windows Computer Use
        # facade. Resolve the current owner module at call time instead of
        # retaining a function object imported when this long-lived MCP manager
        # module first started; otherwise a refreshed admission module and this
        # singleton can split into incompatible generations.
        admission_module = importlib.import_module("kait_os_main.core.mcp.admission")
        approved_review = None
        try:
            admission_module.enforce_mcp_stdio_admission(
                server_name=server_name,
                server_config=server_config,
            )
        except admission_module.MCPAdmissionError:
            from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
            if get_active_capability_profile().name != "server":
                raise
            from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service
            try:
                approved_review = await get_local_mcp_approval_service().authorize(
                    user_id, server_name, server_config,
                )
            except Exception:
                # Also settle this worker's cached resource. Other workers consult
                # the same durable record before their next dispatch.
                cached = getattr(self._pools.get(user_id), "processes", {}).get(server_name)
                if getattr(cached, "local_approval_review", None):
                    await self.close_server_process(user_id, server_name)
                raise admission_module.MCPAdmissionError("server") from None

        requested_generation = self._get_server_lifecycle_generation(user_id, server_name)
        pool = await self.get_pool(user_id)
        capacity_lock = self._get_process_capacity_lock(user_id)
        lock = self._get_server_lifecycle_lock(user_id, server_name)

        # Every admission follows one lock order: user capacity, then exact server.
        # close_server_process() never acquires capacity, so capacity eviction may
        # safely await a victim lifecycle lock without forming a reverse cycle.
        async with capacity_lock:
            async with lock:
                current_generation = self._get_server_lifecycle_generation(user_id, server_name)
                if current_generation != requested_generation:
                    return None

                if (
                    isinstance(pool, UserMCPPool)
                    and self._pools.get(user_id) is not pool
                ):
                    return None

                if approved_review is not None:
                    # Recheck after waiting for capacity/lifecycle locks. Never
                    # trust a cached permit or caller-owned DB transaction.
                    current_review = await get_local_mcp_approval_service().authorize(
                        user_id, server_name, server_config,
                    )
                    if current_review != approved_review:
                        raise ValueError("Local MCP approval changed during acquisition")
                tracked_process = pool.processes.get(server_name)
                if tracked_process is not None and getattr(tracked_process, "local_approval_review", None) != approved_review:
                    await pool._terminate_process(tracked_process)
                    pool.processes.pop(server_name, None)
                    tracked_process = None
                process = pool.get_process(server_name)
                if tracked_process is not None and (
                    process is None
                    or tracked_process.lifecycle_generation != current_generation
                ):
                    await pool._terminate_process(tracked_process)
                    if pool.processes.get(server_name) is tracked_process:
                        pool.processes.pop(server_name, None)
                    self._stats["processes_terminated"] += 1
                    process = None

                if process is None:
                    await self._ensure_process_capacity(
                        user_id=user_id,
                        server_name=server_name,
                        pool=pool,
                    )
                    process = await self._create_process(
                        pool,
                        user_id,
                        server_name,
                        server_config,
                        db=db,
                    )
                    if process is None:
                        return pool, None, current_generation
                    process.lifecycle_generation = current_generation
                    process.local_approval_review = approved_review
                    process.local_approval_config = dict(server_config) if approved_review else None
                    if pool.processes.get(server_name) is not process:
                        pool.processes[server_name] = process

                process.runtime_server_config = dict(server_config)
                return pool, process, current_generation

    def _get_http_client_lock(self, user_id: str) -> asyncio.Lock:
        lock = self._http_client_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._http_client_locks[user_id] = lock
        return lock

    def _get_sse_client_lock(self, cache_key: str) -> asyncio.Lock:
        lock = self._sse_client_locks.get(cache_key)
        if lock is None:
            lock = asyncio.Lock()
            self._sse_client_locks[cache_key] = lock
        return lock

    async def get_pool(self, user_id: str) -> UserMCPPool:
        """
        사용자 풀 가져오기 (재사용 또는 생성)
        """
        lock = self._get_pool_lock(user_id)
        async with lock:
            if user_id in self._pools:
                self._stats["pools_reused"] += 1
                pool = self._pools[user_id]
                pool.mark_used()
                return pool

            if len(self._pools) >= self._max_pools:
                await self._cleanup_old_pools()

                if len(self._pools) >= self._max_pools:
                    raise RuntimeError(f"Maximum pool limit reached: {self._max_pools}")

            pool = UserMCPPool(user_id=user_id, max_processes=self._max_processes_per_user)

            pool.mark_used()
            self._pools[user_id] = pool
            self._stats["pools_created"] += 1

            logger.info(f"[UserMCPManager] Created pool for user {user_id[:8]}...")

            return pool

    async def execute_tool(
        self,
        user_id: str,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> Any:
        """
        사용자별 MCP 도구 실행 (stdio, http, sse)

        Args:
            db: DB 세션 (OAuth 토큰 등 사용자 환경변수 조회용)
        """
        server_name: str | None = None
        try:
            mcp_config = provider.get("config", {})
            mcp_servers = mcp_config.get("mcpServers", {})

            if not mcp_servers:
                return "[MCP Error] No MCP servers configured"

            server_name = list(mcp_servers.keys())[0]
            server_config = normalize_mcp_server_config(mcp_servers[server_name])
            if server_name == "unreal_engine":
                from .unreal_engine_local import request_unreal, validate_registered_manual
                target = await validate_registered_manual(user_id, provider, manual, db)
                return await request_unreal(user_id, server_config, method="tools/call", params={
                    "name": target, "arguments": self._make_json_serializable(args),
                })
            transport = server_config.get("transport", "stdio")

            if transport == "http" and server_name != "canva":
                return await self._execute_http_tool(user_id, server_name, server_config, args, manual, db)

            if transport == "sse" or (transport == "http" and server_name == "canva"):
                return await self._execute_sse_tool(user_id, server_name, server_config, args, manual, db)

            # stdio 로직
            lease = await self._acquire_stdio_process(
                user_id=user_id,
                server_name=server_name,
                server_config=server_config,
                db=db,
            )
            if lease is None:
                return "[MCP Error] MCP server lifecycle changed before request"
            pool, process, generation = lease
            if process is None:
                return "[MCP Error] Failed to create MCP process"

            await self._release_db_transaction_before_remote_wait(db)
            if not process.initialized:
                success, _ = await self._initialize_process(process, server_config)
                if not success:
                    startup_error = getattr(process, "startup_error", None)
                    await self.close_server_process(
                        user_id,
                        server_name,
                        _expected_process=process,
                        _expected_generation=generation,
                    )
                    return "[MCP Error] Failed to initialize MCP session" + (
                        f": {startup_error}" if startup_error else ""
                    )

            if not self._stdio_process_is_current(
                user_id=user_id,
                server_name=server_name,
                pool=pool,
                process=process,
                generation=generation,
            ):
                return "[MCP Error] MCP server closed before request dispatch"

            result = await self._call_tool(process, args, manual)
            if not self._stdio_process_is_current(
                user_id=user_id,
                server_name=server_name,
                pool=pool,
                process=process,
                generation=generation,
            ):
                return "[MCP Error] MCP server closed during request"
            return result

        except Exception as e:
            message = str(e)
            if "Missing required MCP credentials:" in message:
                await self._update_connector_status(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    runtime_status=STATUS_ERROR,
                    status_message=message,
                )
            logger.error(f"MCP execution failed for user {user_id}: {e}", exc_info=True)
            return f"[MCP Error] {message}"

    async def execute_rpc(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
        db: AsyncSession | None = None,
    ) -> Any:
        return await self.execute_rpc_with_process_lease(
            user_id=user_id,
            server_name=server_name,
            server_config=server_config,
            method=method,
            params=params,
            db=db,
        )

    async def execute_rpc_with_process_lease(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
        db: AsyncSession | None = None,
        *,
        lease_observer: Callable[[UserMCPProcessLease], None] | None = None,
        startup_outcome_observer: Callable[[str], None] | None = None,
    ) -> Any:
        """Execute RPC and expose exact stdio lease/startup evidence to its owner."""
        try:
            server_config = normalize_mcp_server_config(server_config)
            if server_name == "unreal_engine":
                if method != "tools/list":
                    return "[MCP Error] Unreal raw RPC denied; execute registered tools through the gate"
                from .unreal_engine_local import request_unreal
                return await request_unreal(user_id, server_config, method="tools/list")
            transport = str(server_config.get("transport", "stdio")).lower()
            clean_params = self._make_json_serializable(params or {})

            if transport == "http" and server_name != "canva":
                return await self._execute_http_rpc(
                    user_id=user_id,
                    server_name=server_name,
                    server_config=server_config,
                    method=method,
                    params=clean_params,
                    db=db,
                )
            if transport == "sse" or (transport == "http" and server_name == "canva"):
                return await self._execute_sse_rpc(
                    user_id=user_id,
                    server_name=server_name,
                    server_config=server_config,
                    method=method,
                    params=clean_params,
                    db=db,
                )

            observer_token = _MCP_STARTUP_OUTCOME_OBSERVER.set(
                startup_outcome_observer
            )
            try:
                lease = await self._acquire_stdio_process(
                    user_id=user_id,
                    server_name=server_name,
                    server_config=server_config,
                    db=db,
                )
            finally:
                _MCP_STARTUP_OUTCOME_OBSERVER.reset(observer_token)
            if lease is None:
                return "[MCP Error] MCP server lifecycle changed before request"
            pool, process, generation = lease
            if process is None:
                return "[MCP Error] Failed to create MCP process"

            if lease_observer is not None:
                lease_observer(self._build_stdio_process_lease(process, generation))

            if not process.initialized:
                success, _ = await self._initialize_process(process, server_config)
                if not success:
                    startup_error = getattr(process, "startup_error", None)
                    await self.close_server_process(
                        user_id,
                        server_name,
                        _expected_process=process,
                        _expected_generation=generation,
                    )
                    return "[MCP Error] Failed to initialize MCP session" + (
                        f": {startup_error}" if startup_error else ""
                    )

            if not self._stdio_process_is_current(
                user_id=user_id,
                server_name=server_name,
                pool=pool,
                process=process,
                generation=generation,
            ):
                return "[MCP Error] MCP server closed before request dispatch"

            request = {
                "jsonrpc": "2.0",
                "id": str(uuid4()),
                "method": method,
                "params": clean_params,
            }
            request_timeout = self._resolve_rpc_timeout(method)
            response = await self._send_request(process, request, timeout_seconds=request_timeout)
            if not self._stdio_process_is_current(
                user_id=user_id,
                server_name=server_name,
                pool=pool,
                process=process,
                generation=generation,
            ):
                return "[MCP Error] MCP server closed during request"
            if "error" in response:
                error = response.get("error", {})
                return f"[MCP Error] {error.get('message', 'Unknown error')}"
            return response.get("result", {})

        except Exception as e:
            logger.error("MCP RPC execution failed for user %s method %s: %s", user_id, method, e, exc_info=True)
            return f"[MCP Error] {str(e)}"

    async def discover_tools(
        self, user_id: str, server_name: str, server_config: dict[str, Any], db: AsyncSession | None = None
    ) -> list[dict[str, Any]]:
        """Connect to an MCP server and return the discovered tools."""
        server_config = normalize_mcp_server_config(server_config)
        if server_name == "unreal_engine":
            from .unreal_engine_local import request_unreal
            return await request_unreal(user_id, server_config, method="tools/list")
        transport = server_config.get("transport", "stdio")

        if transport == "http" and server_name != "canva":
            tools = await self._discover_tools_http(user_id, server_config, db)
            logger.info(
                "Discovered %s tools from HTTP MCP server '%s' for user %s",
                len(tools),
                server_name,
                user_id[:8],
            )
            return tools

        if transport == "sse" or (transport == "http" and server_name == "canva"):
            # This selector owns the stateful Streamable HTTP lifecycle. Reuse
            # the same user/server client so MCP-Session-Id and resolved auth
            # headers survive initialize -> tools/list -> tools/call.
            try:
                sse_client = await self._get_or_create_sse_client(
                    user_id=user_id,
                    server_name=server_name,
                    server_config=server_config,
                    db=db,
                )
                sse_client.mark_used()
                sse_client.in_flight += 1
                try:
                    tools = await sse_client.client.list_tools()
                finally:
                    sse_client.in_flight = max(0, sse_client.in_flight - 1)
                    sse_client.mark_used()
            except Exception:
                await self._cleanup_sse_client(f"{user_id}:{server_name}")
                raise

            logger.info(
                "Discovered %s tools from Streamable HTTP MCP server '%s' for user %s",
                len(tools),
                server_name,
                user_id[:8],
            )
            return tools

        lease = await self._acquire_stdio_process(
            user_id=user_id,
            server_name=server_name,
            server_config=server_config,
            db=db,
        )
        if lease is None:
            raise RuntimeError("MCP server lifecycle changed before discovery")
        pool, process, generation = lease
        if process is None:
            raise RuntimeError("Failed to create MCP process for discovery")

        if not process.initialized:
            success, _ = await self._initialize_process(process, server_config)
            if not success:
                startup_error = getattr(process, "startup_error", None)
                await self.close_server_process(
                    user_id,
                    server_name,
                    _expected_process=process,
                    _expected_generation=generation,
                )
                raise RuntimeError(
                    "Failed to initialize MCP session for discovery"
                    + (f": {startup_error}" if startup_error else "")
                )

        if not self._stdio_process_is_current(
            user_id=user_id,
            server_name=server_name,
            pool=pool,
            process=process,
            generation=generation,
        ):
            raise RuntimeError("MCP server closed during discovery")

        logger.info(
            "Discovered %s tools from stdio MCP server '%s' for user %s",
            len(process.discovered_tools),
            server_name,
            user_id[:8],
        )
        return process.discovered_tools

    async def _execute_http_tool(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> Any:
        """HTTP transport를 사용하여 MCP 도구 실행"""
        url_template = server_config.get("url")
        if not url_template:
            return "[MCP Error] 'url' not configured for HTTP transport"

        base_url = await self._resolve_template_value(url_template, user_id=user_id, db=db)
        if not base_url:
            return "[MCP Error] MCP server URL could not be resolved"

        try:
            base_url = await admit_remote_mcp_url(base_url)
        except MCPRemoteAdmissionError as exc:
            return f"[MCP Error] {exc}"

        try:
            query_params = await self._prepare_http_query_params(server_config, user_id, db)
            headers = await self._prepare_http_headers(server_config, user_id, db)
        except RuntimeError as exc:
            message = str(exc)
            await self._update_connector_status(
                db=db,
                user_id=user_id,
                connector_id=server_name,
                runtime_status=STATUS_ERROR,
                status_message=message,
            )
            return f"[MCP Error] {message}"

        try:
            client = await self._get_or_create_http_client(user_id)

            result = await self._call_http_tool(
                client,
                base_url,
                query_params,
                headers,
                args,
                manual,
                user_id=user_id,
                server_name=server_name,
                db=db,
                retry_count=0,
            )
            self._stats["http_requests"] += 1
            return result

        except httpx.RequestError as e:
            logger.error(f"HTTP MCP request failed for user {user_id} to {base_url}: {e}", exc_info=True)
            return f"[MCP Error] HTTP request failed: {e}"
        except Exception as e:
            logger.error(f"HTTP MCP execution failed for user {user_id}: {e}", exc_info=True)
            return f"[MCP Error] {str(e)}"

    async def _execute_http_rpc(
        self,
        *,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> Any:
        url_template = server_config.get("url")
        if not url_template:
            return "[MCP Error] 'url' not configured for HTTP transport"

        base_url = await self._resolve_template_value(url_template, user_id=user_id, db=db)
        if not base_url:
            return "[MCP Error] MCP server URL could not be resolved"

        try:
            base_url = await admit_remote_mcp_url(base_url)
        except MCPRemoteAdmissionError as exc:
            return f"[MCP Error] {exc}"

        try:
            query_params = await self._prepare_http_query_params(server_config, user_id, db)
            headers = await self._prepare_http_headers(server_config, user_id, db)
        except RuntimeError as exc:
            message = str(exc)
            await self._update_connector_status(
                db=db,
                user_id=user_id,
                connector_id=server_name,
                runtime_status=STATUS_ERROR,
                status_message=message,
            )
            return f"[MCP Error] {message}"

        try:
            client = await self._get_or_create_http_client(user_id)
            result = await self._call_http_jsonrpc(
                client=client,
                base_url=base_url,
                query_params=query_params,
                headers=headers,
                method=method,
                params=params,
                user_id=user_id,
                server_name=server_name,
                server_config=server_config,
                db=db,
            )
            self._stats["http_requests"] += 1
            return result

        except httpx.RequestError as e:
            logger.error(
                "HTTP MCP RPC request failed for user %s to %s method=%s: %s",
                user_id,
                base_url,
                method,
                e,
                exc_info=True,
            )
            return f"[MCP Error] HTTP request failed: {e}"
        except Exception as e:
            logger.error("HTTP MCP RPC failed for user %s method=%s: %s", user_id, method, e, exc_info=True)
            return f"[MCP Error] {str(e)}"

    async def _get_or_create_sse_client(
        self,
        *,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> UserSSEClient:
        from .mcp_sse_handler import MCPStreamableHTTPClient

        cache_key = f"{user_id}:{server_name}"

        lock = self._get_sse_client_lock(cache_key)
        async with lock:
            url_template = server_config.get("url")
            if not url_template:
                raise RuntimeError("SSE server configuration missing 'url'")
            url = await self._resolve_template_value(url_template, user_id=user_id, db=db)
            if not url:
                raise RuntimeError("SSE server URL could not be resolved")
            url = await admit_remote_mcp_url(url)
            # Resolve current auth on Canva cache hits; legacy SSE peers keep their lifecycle.
            headers = query_params = None
            if server_name == "canva" and db is not None:
                # Discovery callers may supply a resolved literal bearer; never cache that snapshot.
                server_config = {**server_config, "headers": {
                    **{key: value for key, value in (server_config.get("headers") or {}).items()
                       if key.lower() != "authorization"},
                    "Authorization": "Bearer ${CANVA_ACCESS_TOKEN}",
                }}
            if server_name == "canva":
                headers = await self._prepare_http_headers(server_config, user_id, db)
                query_params = await self._prepare_http_query_params(server_config, user_id, db)
            if cache_key in self._sse_clients:
                cached = self._sse_clients[cache_key]
                if server_name == "canva" and (
                    cached.client.headers != headers or cached.client.query_params != query_params
                    or cached.client.mcp_endpoint != url
                ):
                    if cached.in_flight:
                        raise RuntimeError("MCP credentials changed during an in-flight request; retry explicitly")
                    await self._cleanup_sse_client(cache_key)
            if cache_key in self._sse_clients:
                sse_client = self._sse_clients[cache_key]
                if await sse_client.is_alive():
                    logger.info("[MCP SSE] REUSING cached client for user %s..., server %s", user_id[:8], server_name)
                    sse_client.mark_used()
                    self._stats["sse_clients_reused"] += 1
                    return sse_client

                if sse_client.in_flight:
                    raise RuntimeError("MCP session unavailable during an in-flight request; retry explicitly")
                logger.warning("[MCP SSE] Connection lost, attempting reconnect for %s", server_name)
                if await sse_client.reconnect():
                    logger.info("[MCP SSE] Reconnected successfully for %s", server_name)
                    sse_client.mark_used()
                    self._stats["sse_clients_reconnected"] += 1
                    return sse_client

                logger.error("[MCP SSE] Reconnection failed, creating new client for %s", server_name)
                await self._cleanup_sse_client(cache_key)

            logger.info("[MCP SSE] Creating NEW client for user %s..., server %s", user_id[:8], server_name)
            try:
                headers = await self._prepare_http_headers(server_config, user_id, db)
                query_params = await self._prepare_http_query_params(server_config, user_id, db)
            except RuntimeError as exc:
                await self._update_connector_status(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    runtime_status=STATUS_ERROR,
                    status_message=str(exc),
                )
                raise
            client = MCPStreamableHTTPClient(url, headers, query_params)
            connected = await client.connect()
            if not connected and isinstance(client.last_error, httpx.HTTPStatusError):
                # Only initialization is replayable. Never replay tools/call after auth/transport errors.
                status = client.last_error.response.status_code
                user_uuid = self._to_user_uuid(user_id)
                if status == 401 and db is not None and user_uuid is not None:
                    from kait_os_main.services.oauth.oauth_token_manager import get_oauth_token_manager
                    success, _ = await get_oauth_token_manager().refresh_token(
                        db, user_uuid, server_name, force=True
                    )
                    if success:
                        client.headers = await self._prepare_http_headers(server_config, user_id, db)
                        connected = await client.connect()
            if not connected:
                await client.disconnect()
                raise RuntimeError("Failed to initialize SSE MCP connection")

            sse_client = UserSSEClient(server_name=server_name, user_id=user_id, client=client)
            sse_client.mark_used()
            self._sse_clients[cache_key] = sse_client
            self._stats["sse_clients_created"] += 1
            return sse_client

    async def _execute_sse_tool(
        self,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> Any:
        """SSE transport를 사용하여 MCP 도구 실행 (캐싱 + 자동 재연결)"""
        try:
            sse_client = await self._get_or_create_sse_client(
                user_id=user_id,
                server_name=server_name,
                server_config=server_config,
                db=db,
            )

            # MCP 서버가 인식하는 실제 도구 이름 사용
            provider_config = manual.get("tool_provider", {}).get("config", {})
            tool_name = (
                provider_config.get("tool_name") or provider_config.get("target_tool_name") or manual.get("name")
            )

            # 도구 실행 (캐시된 클라이언트 사용)
            call_args = self._make_json_serializable(args)
            sse_client.mark_used()
            sse_client.in_flight += 1
            try:
                return await sse_client.client.call_tool(tool_name, call_args, timeout=MCPTimeout.TOOL_CALL)
            finally:
                sse_client.in_flight = max(0, sse_client.in_flight - 1)
                sse_client.mark_used()

        except Exception as e:
            logger.error(f"SSE MCP execution failed for user {user_id}: {e}", exc_info=True)
            # 실패 시 캐시에서 제거
            cache_key = f"{user_id}:{server_name}"
            await self._cleanup_sse_client(cache_key)
            return f"[MCP Error] {str(e)}"

    async def _execute_sse_rpc(
        self,
        *,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        method: str,
        params: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> Any:
        try:
            sse_client = await self._get_or_create_sse_client(
                user_id=user_id,
                server_name=server_name,
                server_config=server_config,
                db=db,
            )
            timeout = self._resolve_rpc_timeout(method)
            sse_client.mark_used()
            sse_client.in_flight += 1
            try:
                result = await sse_client.client.call_method(method, params, timeout=timeout)
            finally:
                sse_client.in_flight = max(0, sse_client.in_flight - 1)
                sse_client.mark_used()
            return result
        except Exception as e:
            logger.error("SSE MCP RPC failed for user %s method=%s: %s", user_id, method, e, exc_info=True)
            cache_key = f"{user_id}:{server_name}"
            await self._cleanup_sse_client(cache_key)
            return f"[MCP Error] {str(e)}"

    async def _call_http_tool(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        query_params: dict[str, str],
        headers: dict[str, str],
        args: dict[str, Any],
        manual: dict[str, Any],
        user_id: str | None = None,
        server_name: str | None = None,
        db: AsyncSession | None = None,
        retry_count: int = 0,
    ) -> Any:
        """HTTP transport의 tools/call 요청."""
        provider_config = manual.get("tool_provider", {}).get("config", {})
        tool_name = provider_config.get("tool_name") or provider_config.get("target_tool_name") or manual.get("name")
        server_config = provider_config.get("mcpServers", {}).get(server_name or "", {})
        clean_args = self._make_json_serializable(args)
        result = await self._call_http_jsonrpc(
            client=client,
            base_url=base_url,
            query_params=query_params,
            headers=headers,
            method="tools/call",
            params={"name": tool_name, "arguments": clean_args},
            user_id=user_id,
            server_name=server_name,
            server_config=server_config,
            db=db,
            retry_count=retry_count,
        )
        return result

    async def _call_http_jsonrpc(
        self,
        *,
        client: httpx.AsyncClient,
        base_url: str,
        query_params: dict[str, str],
        headers: dict[str, str],
        method: str,
        params: dict[str, Any],
        user_id: str | None = None,
        server_name: str | None = None,
        server_config: dict[str, Any] | None = None,
        db: AsyncSession | None = None,
        retry_count: int = 0,
    ) -> Any:
        """HTTP JSON-RPC 호출 공통 경로 (인증 갱신 포함)."""
        request_payload = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": method,
            "params": self._make_json_serializable(params),
        }
        request_timeout = self._resolve_rpc_timeout(method)
        auth_mode = self._resolve_connector_auth_mode(server_name=server_name, server_config=server_config)

        async def _retry_with_refreshed_headers(error_message: str) -> Any:
            if not (server_name and user_id and db):
                return f"[MCP Error] Authentication Failed: {error_message}"

            if not connector_auth_mode_supports_refresh(auth_mode):
                await self._mark_auth_failure(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    auth_mode=auth_mode,
                    error_message=error_message,
                    refresh_attempted=False,
                )
                return f"[MCP Error] Authentication Failed: {error_message}. Re-authentication required."

            if retry_count >= 1:
                await self._mark_auth_failure(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    auth_mode=auth_mode,
                    error_message=error_message,
                    refresh_attempted=True,
                )
                return f"[MCP Error] Authentication Failed: {error_message}"

            logger.warning(
                "[MCP HTTP] Authentication error for %s (auth_mode=%s). Attempting token refresh...",
                server_name,
                auth_mode,
            )
            from kait_os_main.services.oauth.oauth_token_manager import get_oauth_token_manager

            token_manager = get_oauth_token_manager()
            user_uuid = self._to_user_uuid(user_id)
            if not user_uuid:
                return f"[MCP Error] Authentication Failed: {error_message}"
            success, refresh_error = await token_manager.auto_refresh_if_needed(db=db, user_id=user_uuid, provider_name=server_name)
            if not success:
                logger.error("❌ Token refresh failed: %s", refresh_error)
                await self._mark_auth_failure(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    auth_mode=auth_mode,
                    error_message=str(refresh_error or error_message),
                    refresh_attempted=True,
                )
                return f"[MCP Error] Authentication Failed: {error_message}. Token refresh failed: {refresh_error}"

            logger.info("✅ Token refreshed for %s. Retrying JSON-RPC method %s...", server_name, method)
            await self._update_connector_status(
                db=db,
                user_id=user_id,
                connector_id=server_name,
                runtime_status=STATUS_CONNECTED,
                status_message=None,
            )
            try:
                refreshed_headers = await self._prepare_http_headers(server_config or {}, user_id, db)
            except RuntimeError as exc:
                await self._mark_auth_failure(
                    db=db,
                    user_id=user_id,
                    connector_id=server_name,
                    auth_mode=auth_mode,
                    error_message=str(exc),
                    refresh_attempted=True,
                )
                return f"[MCP Error] {str(exc)}"
            return await self._call_http_jsonrpc(
                client=client,
                base_url=base_url,
                query_params=query_params,
                headers=refreshed_headers,
                method=method,
                params=params,
                user_id=user_id,
                server_name=server_name,
                server_config=server_config,
                db=db,
                retry_count=retry_count + 1,
            )

        await self._release_db_transaction_before_remote_wait(db)
        try:
            try:
                response = await client.post(
                    base_url,
                    json=request_payload,
                    params=query_params or None,
                    headers=headers or None,
                    timeout=request_timeout,
                )
            except TypeError as timeout_kw_error:
                if "timeout" not in str(timeout_kw_error):
                    raise
                response = await client.post(
                    base_url,
                    json=request_payload,
                    params=query_params or None,
                    headers=headers or None,
                )
            response.raise_for_status()
            response_json = self._parse_http_jsonrpc_response(response, context=method, request_id=request_payload["id"])

            if "error" in response_json:
                error = response_json["error"] if isinstance(response_json["error"], dict) else {}
                error_message = str(error.get("message", "Unknown error"))
                lowered = error_message.lower()
                if "authentication" in lowered or "unauthorized" in lowered or "forbidden" in lowered:
                    return await _retry_with_refreshed_headers(error_message)
                return f"[MCP Error] {error_message}"

            return response_json.get("result", {})

        except httpx.HTTPStatusError as e:
            if e.response.status_code in [401, 403]:
                return await _retry_with_refreshed_headers(f"HTTP {e.response.status_code}: unauthorized")
            raise

    async def _settle_untracked_process_spawn(
        self,
        *,
        mcp_process: UserMCPProcess,
        pool: UserMCPPool,
        setup_error: BaseException | None = None,
        start_stderr_drain: bool = False,
    ) -> bool:
        """Return True only after exact child death is confirmed."""
        if start_stderr_drain:
            try:
                self._start_stderr_drain_thread(mcp_process)
            except BaseException as exc:
                setup_error = exc

        try:
            await pool._terminate_process(mcp_process)
        except BaseException as termination_error:
            # Termination failure must retain the only process handle. Capacity
            # and exact-server lifecycle are still reserved by the caller.
            if pool.processes.get(mcp_process.server_name) is not mcp_process:
                pool.add_process(mcp_process.server_name, mcp_process)
            self._stats["processes_created"] += 1
            logger.error(
                "Untracked MCP spawn remained alive and was retained for user %s, "
                "server %s (setup_error=%r, termination_error=%r)",
                mcp_process.user_id[:8],
                mcp_process.server_name,
                setup_error,
                termination_error,
            )
            return False

        if setup_error is not None:
            logger.warning(
                "MCP spawn setup failed, but the child was terminated for user %s, "
                "server %s: %r",
                mcp_process.user_id[:8],
                mcp_process.server_name,
                setup_error,
            )
        return True

    @staticmethod
    async def _wait_for_process_spawn_settlement(cleanup_task: asyncio.Task) -> bool:
        """Do not let repeated cancellation interrupt child ownership recovery."""
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                continue
        return bool(cleanup_task.result())

    async def _settle_cancelled_process_spawn(
        self,
        *,
        spawn_future: asyncio.Future,
        pool: UserMCPPool,
        mcp_process: UserMCPProcess,
    ) -> None:
        """Finish ownership transfer after cancellation at the executor boundary.

        ``run_in_executor`` cannot stop a synchronous ``Popen`` already running in
        its worker thread. The caller therefore keeps admission locks until this
        helper either confirms termination or records the exact live child in the
        pool for later retry/cleanup.
        """
        try:
            process = await spawn_future
        except _MCPProcessStartupFailure as exc:
            _observe_mcp_startup_outcome(exc.outcome)
            return
        except Exception:
            return

        if sys.platform == "win32":
            process, windows_job = process
            mcp_process.windows_job_ownership = windows_job
            mcp_process.windows_job_authority = windows_job.durable_metadata()
        mcp_process.process = process
        mcp_process.process_identity = capture_process_identity(getattr(process, "pid", None))
        settled = await self._settle_untracked_process_spawn(
            mcp_process=mcp_process,
            pool=pool,
            start_stderr_drain=True,
        )
        if settled:
            _observe_mcp_startup_outcome(
                _MCP_STARTUP_OUTCOME_SETTLED_NO_RESOURCE
            )

    async def _create_process(
        self,
        pool: UserMCPPool,
        user_id: str,
        server_name: str,
        server_config: dict[str, Any],
        db: AsyncSession | None = None,
    ) -> UserMCPProcess | None:
        """
        MCP 프로세스를 동기 방식으로 생성하고 비동기적으로 래핑합니다.
        """
        spawn_submitted = False
        try:
            command = server_config.get("command")
            cmd_args = server_config.get("args") or []
            if not command:
                logger.error("No command specified for stdio transport")
                _observe_mcp_startup_outcome(_MCP_STARTUP_OUTCOME_NOT_CREATED)
                return None

            # Command 안전성 검증 (Allowlist)
            allowed_mcp_commands = {
                "node", "npx", "python", "python3", "py", "uv", "uvx",
                "node.exe", "npx.cmd", "python.exe", "py.exe", "uv.exe", "uvx.exe"
            }
            normalized_cmd = Path(command).name.lower()
            if normalized_cmd not in allowed_mcp_commands:
                # Exact durable Owner consent is the sole alternative to the
                # legacy command list; no product-specific executable exception.
                from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service
                await get_local_mcp_approval_service().authorize(user_id, server_name, server_config)

            # Connector-owned secrets are removed from inherited process env
            # before canonical user credential resolution.
            full_env = await self._build_stdio_process_env(
                server_config=server_config,
                user_id=user_id,
                db=db,
            )
            process_cwd: str | None = None
            if server_config.get("isolate_working_directory") is True:
                safe_server_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(server_name)).strip("._-")
                if not safe_server_name:
                    raise RuntimeError("MCP server name cannot produce an isolated working directory")
                candidate_cwd = Path.home() / ".kait" / "runtime" / "mcp" / safe_server_name
                candidate_cwd.mkdir(parents=True, exist_ok=True)
                process_cwd = str(candidate_cwd)

            def start_sync_process():
                """동기적으로 서브프로세스를 시작하는 헬퍼 함수"""
                if sys.platform == "win32":
                    if command == "npx":
                        cmd_list = ["npx.cmd"] + cmd_args
                    else:
                        cmd_list = [command] + cmd_args

                    try:
                        windows_job = WindowsJobOwnership.create()
                    except Exception as exc:
                        raise _MCPProcessStartupFailure(
                            _MCP_STARTUP_OUTCOME_NOT_CREATED,
                            exc,
                        ) from exc
                    try:
                        process = subprocess.Popen(
                            cmd_list,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            env=full_env,
                            creationflags=windows_suspended_creation_flags(
                                base_flags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                            ),
                            text=False,
                            cwd=process_cwd,
                        )
                    except Exception as exc:
                        windows_job.close()
                        raise _MCPProcessStartupFailure(
                            _MCP_STARTUP_OUTCOME_NOT_CREATED,
                            exc,
                        ) from exc
                    try:
                        windows_job.assign_and_resume(process, timeout_seconds=5.0)
                    except Exception as exc:
                        # assign_and_resume owns exact suspended-root settlement and
                        # closes the Job authority before it raises.
                        windows_job.close()
                        raise _MCPProcessStartupFailure(
                            _MCP_STARTUP_OUTCOME_SETTLED_NO_RESOURCE,
                            exc,
                        ) from exc
                    return process, windows_job
                else:
                    cmd_list = [command] + cmd_args
                    try:
                        return subprocess.Popen(
                            cmd_list,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            env=full_env,
                            text=False,
                            cwd=process_cwd,
                        )
                    except Exception as exc:
                        raise _MCPProcessStartupFailure(
                            _MCP_STARTUP_OUTCOME_NOT_CREATED,
                            exc,
                        ) from exc

            # Production admission reaches this helper only while
            # _acquire_stdio_process() owns the per-user capacity lock and exact
            # server lifecycle lock. Keeping lock ownership at that caller avoids
            # a capacity-lock <-> lifecycle-lock inversion during eviction.
            # Establish the Python-side ownership object before the executor can
            # return a live child, leaving no post-Popen wrapper-construction gap.
            mcp_process = UserMCPProcess(server_name=server_name, user_id=user_id)
            loop = asyncio.get_running_loop()
            spawn_future = loop.run_in_executor(None, start_sync_process)
            spawn_submitted = True
            try:
                process = await asyncio.shield(spawn_future)
            except asyncio.CancelledError:
                cleanup_task = asyncio.create_task(
                    self._settle_cancelled_process_spawn(
                        spawn_future=spawn_future,
                        pool=pool,
                        mcp_process=mcp_process,
                    )
                )
                await self._wait_for_process_spawn_settlement(cleanup_task)
                raise

            if sys.platform == "win32":
                process, windows_job = process
                mcp_process.windows_job_ownership = windows_job
                mcp_process.windows_job_authority = windows_job.durable_metadata()
            mcp_process.process = process
            mcp_process.process_identity = capture_process_identity(getattr(process, "pid", None))
            try:
                self._start_stderr_drain_thread(mcp_process)
                pool.add_process(server_name, mcp_process)
            except BaseException as setup_error:
                cleanup_task = asyncio.create_task(
                    self._settle_untracked_process_spawn(
                        mcp_process=mcp_process,
                        pool=pool,
                        setup_error=setup_error,
                    )
                )
                settled = await self._wait_for_process_spawn_settlement(cleanup_task)
                if settled:
                    _observe_mcp_startup_outcome(
                        _MCP_STARTUP_OUTCOME_SETTLED_NO_RESOURCE
                    )
                raise

            self._stats["processes_created"] += 1
            logger.info(f"[UserMCPManager] Created process for user {user_id[:8]}, server {server_name}")
            return mcp_process

        except _MCPProcessStartupFailure as exc:
            _observe_mcp_startup_outcome(exc.outcome)
            logger.error(
                "Failed to create MCP process with startup outcome %s: %s",
                exc.outcome,
                exc.cause,
                exc_info=True,
            )
            return None
        except Exception as e:
            logger.error(f"Failed to create MCP process: {e}", exc_info=True)

            if not spawn_submitted:
                _observe_mcp_startup_outcome(_MCP_STARTUP_OUTCOME_NOT_CREATED)
            if isinstance(e, RuntimeError):
                raise
            return None

    @staticmethod
    def _connector_owned_env_keys(server_config: dict[str, Any]) -> set[str]:
        raw_keys = server_config.get("connector_owned_env_keys") or []
        if not isinstance(raw_keys, (list, tuple, set)):
            return set()
        return {str(key).strip() for key in raw_keys if str(key).strip()}

    async def _build_stdio_process_env(
        self,
        *,
        server_config: dict[str, Any],
        user_id: str,
        db: AsyncSession | None,
    ) -> dict[str, str]:
        env_config = server_config.get("env") or {}
        inherit_env = server_config.get("inherit_env", True)
        if not isinstance(inherit_env, bool):
            raise RuntimeError("inherit_env must be a boolean for stdio transport")

        connector_owned_env_keys = self._connector_owned_env_keys(server_config)
        full_env = _build_stdio_parent_env(
            inherit_env=inherit_env,
            platform=sys.platform,
        )
        for env_key in connector_owned_env_keys:
            full_env.pop(env_key, None)

        missing_env_vars: set[str] = set()
        for key, value_template in env_config.items():
            if key in connector_owned_env_keys:
                connector_value = None
                if db is not None:
                    try:
                        from kait_os_main.services.connector_handlers import connector_registry

                        connector_value = await connector_registry.get_runtime_env_value(
                            db=db,
                            user_id=UUID(user_id),
                            env_key=key,
                        )
                    except (TypeError, ValueError):
                        connector_value = None
                    except Exception as exc:
                        logger.debug(
                            "[UserMCPManager] Connector-owned env lookup failed for '%s': %s",
                            key,
                            exc,
                        )
                        connector_value = None
                if connector_value is not None and str(connector_value).strip():
                    full_env[key] = str(connector_value)
                    continue

                missing_env_vars.add(key)
                logger.warning(
                    "[UserMCPManager] Connector-owned process env key '%s' requires canonical user connector state.",
                    key,
                )
                continue

            resolved_value = await self._resolve_template_value(
                value_template,
                user_id=user_id,
                db=db,
            )
            if resolved_value is not None:
                full_env[key] = str(resolved_value)
                continue

            if isinstance(value_template, str):
                missing_env_vars.update(self._extract_template_variables(value_template))
            logger.warning(
                "[UserMCPManager] Could not resolve configured process env value for key '%s'.",
                key,
            )

        missing_env_vars.update(connector_owned_env_keys - set(env_config))
        if missing_env_vars:
            missing_list = ", ".join(sorted(missing_env_vars))
            raise RuntimeError(f"Missing required MCP credentials: {missing_list}")

        return full_env

    def _start_stderr_drain_thread(self, mcp_process: UserMCPProcess) -> None:
        """Drain stderr continuously to avoid subprocess deadlock on full pipe buffers."""
        proc = mcp_process.process
        if not proc or not proc.stderr:
            return

        def drain_stderr() -> None:
            try:
                while True:
                    line = proc.stderr.readline()
                    if not line:
                        if proc.poll() is not None:
                            break
                        time.sleep(0.01)
                        continue
                    decoded_line = line.decode("utf-8", errors="ignore").rstrip()
                    if decoded_line:
                        mcp_process.stderr_tail.append(decoded_line)
                        logger.debug("[UserMCPManager][%s] stderr: %s", mcp_process.server_name, decoded_line)
            except Exception as exc:
                logger.debug(
                    "[UserMCPManager] stderr drain stopped for %s/%s: %s",
                    mcp_process.user_id,
                    mcp_process.server_name,
                    exc,
                )

        thread_name = f"mcp-stderr-{mcp_process.user_id[:8]}-{mcp_process.server_name}"
        drain_thread = threading.Thread(target=drain_stderr, name=thread_name, daemon=True)
        drain_thread.start()

    @staticmethod
    def _get_stderr_snapshot(mcp_process: UserMCPProcess, limit: int = 40) -> str:
        """Return tail lines from stderr for diagnostics."""
        if not mcp_process.stderr_tail:
            return ""
        lines = list(mcp_process.stderr_tail)[-max(1, limit) :]
        return "\n".join(lines)

    def _stderr_tail_suffix(self, process: UserMCPProcess, detail: str) -> str:
        """Append stderr diagnostics unless the detail already carries them."""
        if "Stderr tail" in detail:
            return ""
        stderr_snapshot = self._get_stderr_snapshot(process)
        return f" Stderr tail: {stderr_snapshot}" if stderr_snapshot else ""

    @staticmethod
    def _extract_template_variables(value: str) -> list[str]:
        if not isinstance(value, str):
            return []
        return re.findall(r"\$\{([A-Za-z0-9_]+)\}", value)

    async def _resolve_template_value(self, value: Any, user_id: str, db: AsyncSession | None = None) -> Any:
        """Resolve ${VAR} placeholders (including embedded) using env_resolver."""
        if not isinstance(value, str):
            return value

        pattern = re.compile(r"\$\{([A-Za-z0-9_]+)\}")
        matches = pattern.findall(value)
        if not matches:
            return value

        resolved_value = value
        unresolved = False

        for var_name in matches:
            if var_name == "CANVA_ACCESS_TOKEN" and db is not None:
                from kait_os_main.services.connector_handlers import connector_registry
                replacement = await connector_registry.get_runtime_env_value(
                    db=db, user_id=UUID(user_id), env_key=var_name
                )
                if not replacement:
                    raise RuntimeError("Canonical Canva credentials unavailable; re-authentication required")
                resolved_value = resolved_value.replace(f"${{{var_name}}}", str(replacement))
                continue
            replacement = await env_resolver.get(
                key=var_name,
                user_id=user_id,
                db=db,
            )
            if replacement is None and db is not None:
                try:
                    from kait_os_main.services.connector_handlers import connector_registry

                    replacement = await connector_registry.get_runtime_env_value(
                        db=db,
                        user_id=UUID(user_id),
                        env_key=var_name,
                    )
                except (TypeError, ValueError):
                    replacement = None
                except Exception as exc:
                    logger.debug(
                        "[UserMCPManager] Connector runtime auth lookup failed for '%s': %s",
                        var_name,
                        exc,
                    )
            if replacement is None:
                logger.warning(
                    "[UserMCPManager] Failed to resolve variable '%s' for user %s",
                    var_name,
                    user_id[:8],
                )
                unresolved = True
                replacement_str = ""
            else:
                replacement_str = str(replacement)

            resolved_value = resolved_value.replace(f"${{{var_name}}}", replacement_str)

        if unresolved:
            return None

        return resolved_value

    async def _prepare_http_headers(
        self, server_config: dict[str, Any], user_id: str, db: AsyncSession | None
    ) -> dict[str, str]:
        # SSE와 HTTP 모두 지원하도록 Accept 헤더 설정
        headers: dict[str, str] = {
            "Accept": "application/json, application/jsonl, text/event-stream",
            "Content-Type": "application/json",
        }

        headers_config = server_config.get("headers") or {}
        missing_env_vars: set[str] = set()
        for key, value in headers_config.items():
            resolved = await self._resolve_template_value(value, user_id=user_id, db=db)
            if resolved is not None:
                headers[key] = str(resolved)
                continue
            if isinstance(value, str):
                missing_env_vars.update(self._extract_template_variables(value))

        if missing_env_vars:
            missing_list = ", ".join(sorted(missing_env_vars))
            raise RuntimeError(f"Missing required MCP credentials: {missing_list}")

        return headers

    async def _prepare_http_query_params(
        self, server_config: dict[str, Any], user_id: str, db: AsyncSession | None
    ) -> dict[str, str]:
        params_config = server_config.get("query_params") or {}
        if not params_config:
            return {}

        params: dict[str, str] = {}
        missing_env_vars: set[str] = set()
        for key, value in params_config.items():
            resolved = await self._resolve_template_value(value, user_id=user_id, db=db)
            if resolved is not None:
                params[key] = str(resolved)
                continue
            if isinstance(value, str):
                missing_env_vars.update(self._extract_template_variables(value))

        if missing_env_vars:
            missing_list = ", ".join(sorted(missing_env_vars))
            raise RuntimeError(f"Missing required MCP credentials: {missing_list}")

        return params

    async def _discover_tools_http(
        self, user_id: str, server_config: dict[str, Any], db: AsyncSession | None
    ) -> list[dict[str, Any]]:
        url_template = server_config.get("url")
        if not url_template:
            raise RuntimeError("HTTP MCP server configuration missing 'url'")

        url_value = await self._resolve_template_value(url_template, user_id=user_id, db=db)
        if not url_value:
            raise RuntimeError("HTTP MCP server URL could not be resolved")

        url_value = await admit_remote_mcp_url(url_value)

        headers = await self._prepare_http_headers(server_config, user_id, db)
        query_params = await self._prepare_http_query_params(server_config, user_id, db)

        client = await self._get_or_create_http_client(user_id)

        init_params_from_config = server_config.get("initialization_params", {})
        init_payload = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "initialize",
            "params": MCPConfig.get_init_params(init_params_from_config),
        }
        init_response_json = await self._post_http_jsonrpc(
            client=client,
            url=url_value,
            payload=init_payload,
            query_params=query_params,
            headers=headers,
            context="initialize",
            user_id=user_id,
        )

        if "error" in init_response_json:
            raise RuntimeError(f"MCP initialize failed: {init_response_json['error']}")

        init_result = init_response_json.get("result", {})
        session_id = init_result.get("sessionId") if isinstance(init_result, dict) else None
        session_token = init_result.get("token") if isinstance(init_result, dict) else None
        auth_token = session_token or self._extract_auth_token(url=url_value, server_config=server_config, query_params=query_params)

        list_query_params = dict(query_params or {})
        if session_id:
            list_query_params["sessionId"] = str(session_id)

        list_headers = dict(headers or {})
        if auth_token:
            list_headers["Authorization"] = f"Bearer {auth_token}"

        list_payload = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "tools/list",
            "params": {},
        }
        response_json = await self._post_http_jsonrpc(
            client=client,
            url=url_value,
            payload=list_payload,
            query_params=list_query_params,
            headers=list_headers,
            context="tools/list",
            user_id=user_id,
        )

        if "error" in response_json:
            raise RuntimeError(f"MCP server returned an error: {response_json['error']}")

        result = response_json.get("result")
        if isinstance(result, dict) and "tools" in result:
            return result["tools"]
        if isinstance(result, list):
            return result

        logger.warning(
            "Unexpected response format from MCP server discovery: %s",
            response_json,
        )
        return []

    @staticmethod
    def _extract_auth_token(url: str, server_config: dict[str, Any], query_params: dict[str, str] | None = None) -> str | None:
        for source in (query_params or {}, server_config.get("query_params") or {}):
            if not isinstance(source, dict):
                continue
            for key in ("api_key", "access_token", "token"):
                token = source.get(key)
                if token is not None:
                    normalized = str(token).strip()
                    if normalized:
                        return normalized
        try:
            parsed = urlparse(url)
            token_list = parse_qs(parsed.query).get("api_key")
            if token_list:
                return str(token_list[0])
        except Exception:
            return None
        return None

    async def _post_http_jsonrpc(
        self,
        *,
        client: httpx.AsyncClient,
        url: str,
        payload: dict[str, Any],
        query_params: dict[str, str] | None,
        headers: dict[str, str] | None,
        context: str,
        user_id: str,
    ) -> dict[str, Any]:
        try:
            response = await client.post(
                url,
                json=payload,
                params=query_params or None,
                headers=headers or None,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.error(
                "HTTP MCP %s failed for user %s: %s",
                context,
                user_id[:8],
                exc,
                exc_info=True,
            )
            raise RuntimeError(f"Failed to contact MCP server during {context}: {exc}") from exc

        return self._parse_http_jsonrpc_response(response, context=context, request_id=payload["id"])

    @staticmethod
    def _parse_http_jsonrpc_response(
        response: httpx.Response, *, context: str, request_id: str | None = None
    ) -> dict[str, Any]:
        from .mcp_sse_handler import MCPStreamableHTTPClient

        def accepted(parsed):
            if not isinstance(parsed, dict) or "id" not in parsed:
                return False
            if request_id is not None and parsed.get("id") != request_id:
                return False
            MCPStreamableHTTPClient._validate_jsonrpc_response(None, parsed, parsed["id"])
            return True

        content_type = (response.headers.get("content-type") or "").lower()
        if "text/event-stream" in content_type or "application/jsonl" in content_type:
            data = []
            frames = []
            for line in response.text.splitlines() + [""]:
                if "application/jsonl" in content_type:
                    frames.append(line)
                elif not line:
                    if data:
                        frames.append("\n".join(data))
                        data.clear()
                elif line.startswith("data:"):
                    data.append(line[5:].removeprefix(" "))
            for frame in frames:
                try:
                    parsed = json.loads(frame)
                except ValueError:
                    continue
                if accepted(parsed):
                    return parsed
        else:
            try:
                parsed = response.json()
            except ValueError as exc:
                raise RuntimeError(f"Invalid JSON from MCP server during {context}") from exc
            if accepted(parsed):
                return parsed
        raise RuntimeError(f"No correlated JSON-RPC response during {context}")

    async def _initialize_process(
        self, process: UserMCPProcess, server_config: dict[str, Any]
    ) -> tuple[bool, dict | None]:
        """
        MCP 프로세스 초기화. 성공 여부와 tools/list의 원본 응답을 반환합니다.
        """
        init_params = {
            "protocolVersion": self.protocol_version,
            "capabilities": {"tools": {}, "resources": {}},
            "clientInfo": {"name": "KAIT-User-MCP", "version": "1.0.0"},
        }

        # Add roots parameter for filesystem-like servers
        potential_roots = []
        if server_config and "args" in server_config and server_config["args"]:
            # Heuristically assume the last argument might be a root path
            last_arg = server_config["args"][-1]
            if os.path.exists(last_arg):
                try:
                    root_uri = Path(last_arg).as_uri()
                    potential_roots.append({"uri": root_uri})
                except Exception as e:
                    logger.warning(f"Could not convert path '{last_arg}' to URI: {e}")

        if potential_roots:
            init_params["roots"] = potential_roots
            logger.info(f"Including roots in initialize request: {potential_roots}")

        init_request = {"jsonrpc": "2.0", "id": str(uuid4()), "method": "initialize", "params": init_params}
        process.startup_error = None

        try:
            response = await self._send_request(
                process,
                init_request,
                timeout_seconds=MCPTimeout.INITIALIZE,
            )

            if "error" in response:
                error_payload = response["error"]
                logger.error(f"MCP initialization error: {error_payload}")
                if isinstance(error_payload, dict):
                    code = error_payload.get("code")
                    message = error_payload.get("message") or error_payload
                    detail = f"JSON-RPC error {code}: {message}" if code is not None else f"JSON-RPC error: {message}"
                else:
                    detail = f"JSON-RPC error: {error_payload}"
                process.startup_error = detail + self._stderr_tail_suffix(process, detail)
                return False, None

            result = response.get("result", {})
            process.capabilities = result.get("capabilities", {})

            initialized_notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}

            await self._send_notification(process, initialized_notification)

            # [수정] 도구 목록 가져오기
            logger.info(f"MCP process for user {process.user_id[:8]} initialized. Discovering tools...")
            tools_list_request = {"jsonrpc": "2.0", "id": str(uuid4()), "method": "tools/list", "params": {}}
            tools_response = await self._send_request(
                process,
                tools_list_request,
                timeout_seconds=MCPTimeout.DISCOVERY,
            )

            # MCP response details (debug level to avoid exposing sensitive data)
            logger.debug(f"MCP tools/list raw response: {tools_response}")

            if "error" in tools_response:
                logger.error(f"MCP tools/list request failed: {tools_response['error']}")
                process.discovered_tools = []
            elif (
                "result" in tools_response
                and isinstance(tools_response["result"], dict)
                and "tools" in tools_response["result"]
            ):
                process.discovered_tools = tools_response["result"]["tools"]
                logger.info(f"Discovered {len(process.discovered_tools)} tools for user {process.user_id[:8]}")
            elif "result" in tools_response and isinstance(tools_response["result"], list):
                logger.info("MCP server returned tool list directly in 'result'. Processing.")
                process.discovered_tools = tools_response["result"]
                logger.info(f"Discovered {len(process.discovered_tools)} tools for user {process.user_id[:8]}")
            else:
                logger.warning(f"Could not parse tools/list response: {tools_response}")

            process.initialized = True
            logger.info(f"MCP process fully configured for user {process.user_id[:8]}")
            return True, tools_response

        except Exception as e:
            logger.error(f"Failed to initialize MCP process or discover tools: {e}", exc_info=True)
            detail = f"{type(e).__name__}: {e}"
            process.startup_error = detail + self._stderr_tail_suffix(process, detail)
            return False, None

    async def _call_tool(self, process: UserMCPProcess, args: dict[str, Any], manual: dict[str, Any]) -> Any:
        """
        MCP 도구 호출
        """
        provider_config = manual.get("tool_provider", {}).get("config", {})
        # config에서 MCP 서버가 인식하는 이름을 찾아 우선 사용하고, 없으면 기존 이름으로 fallback
        tool_name = provider_config.get("tool_name") or provider_config.get("target_tool_name") or manual.get("name")

        logger.info(
            "Calling MCP tool '%s' using provider name '%s'",
            manual.get("name"),
            tool_name,
        )

        clean_args = self._make_json_serializable(args)

        request = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": clean_args},
        }
        response = await self._send_request(process, request, timeout_seconds=MCPTimeout.TOOL_CALL)

        if "error" not in response:
            return response.get("result", {})

        error_payload = response.get("error")
        if isinstance(error_payload, dict):
            error_message = str(error_payload.get("message", "Unknown error"))
        else:
            error_message = str(error_payload or "Unknown error")

        return f"[MCP Error] {error_message}"

    async def _send_request(
        self,
        process: UserMCPProcess,
        request: dict[str, Any],
        timeout_seconds: int | float | None = None,
    ) -> dict[str, Any]:
        if not process.is_alive():
            raise RuntimeError(f"MCP process not running for user {process.user_id}")

        request_line = json.dumps(request) + "\n"
        request_id = request.get("id")
        timeout_limit = float(timeout_seconds if timeout_seconds is not None else self._timeout)
        # Same asyncio.Lock acquire/release semantics; never release a lock
        # when acquisition was cancelled. Timings do not admit or replay RPCs.
        read_id = uuid4().hex
        with _stdio_read_timing(process, request, "io_lock", read_id):
            await process.io_lock.acquire()
        try:
            if getattr(process, "local_approval_review", None):
                from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service
                try:
                    revision = await get_local_mcp_approval_service().authorize(
                        process.user_id, process.server_name, process.local_approval_config,
                    )
                    if revision != process.local_approval_review:
                        raise ValueError("Local MCP approval revision changed")
                except Exception:
                    pool = self._pools.get(process.user_id)
                    if pool is not None:
                        await pool._terminate_process(process)
                    raise

            # Lifecycle readiness belongs before tools/call and before any write.
            # The official stdio server remains the only tool execution engine.
            if request.get("method") == "tools/call" and process.server_name == "blender":
                from .blender_lifecycle import (
                    BlenderLifecycleError, ensure_blender_ready, is_official_blender,
                )
                try:
                    config = getattr(process, "runtime_server_config", {})
                    if is_official_blender(process.server_name, config):
                        await ensure_blender_ready(process.user_id, config)
                except BlenderLifecycleError as exc:
                    return {"jsonrpc": "2.0", "id": request_id, "result": exc.result()}

            def sync_io_operations():
                tool = _stdio_read_tool(process, request)
                if tool is not None:
                    emit_execution_trace("computer_use_stdio_read", status="complete",
                        operation="executor_queue", tool_action=tool, stdio_read_id=read_id,
                        duration_ms=round((time.monotonic() - enqueued_at) * 1000, 3))
                with _stdio_read_timing(process, request, "roundtrip", read_id):
                    return sync_io_body()

            def sync_io_body():
                proc = process.process
                if not proc:
                    raise RuntimeError("Subprocess not available")

                proc.stdin.write(request_line.encode("utf-8"))
                proc.stdin.flush()

                output_lines = []
                start_time = time.time()
                while time.time() - start_time < timeout_limit:
                    response_line = proc.stdout.readline()
                    if not response_line:
                        # Check if the process died
                        if proc.poll() is not None:
                            stderr_snapshot = self._get_stderr_snapshot(process)
                            raise RuntimeError(
                                "MCP process terminated unexpectedly."
                                + (f" Stderr tail:\n{stderr_snapshot}" if stderr_snapshot else "")
                            )
                        time.sleep(0.01)
                        continue

                    try:
                        decoded_line = response_line.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise RuntimeError("MCP stdio response is not valid UTF-8") from exc
                    output_lines.append(decoded_line)

                    try:
                        response = json.loads(decoded_line)
                    except json.JSONDecodeError:
                        logger.debug(f"Non-JSON line from MCP server: {decoded_line.strip()}")
                        continue

                    if "id" in response and response.get("id") == request_id:
                        return response
                    if "method" in response:
                        method_name = str(response.get("method") or "")
                        response_id = response.get("id")

                        # Server -> Client request path (id present). Reply with unsupported to avoid hangs.
                        if response_id is not None:
                            unsupported_reply = {
                                "jsonrpc": "2.0",
                                "id": response_id,
                                "error": {
                                    "code": -32601,
                                    "message": f"Unsupported client method: {method_name}",
                                },
                            }
                            try:
                                proc.stdin.write((json.dumps(unsupported_reply) + "\n").encode("utf-8"))
                                proc.stdin.flush()
                            except Exception as write_exc:
                                logger.debug("Failed to write unsupported client-method reply: %s", write_exc)

                            logger.warning(
                                "MCP server requested client method '%s' during request_id=%s. "
                                "Replied with unsupported-client-method error.",
                                method_name,
                                request_id,
                            )

                            # Fail fast for interactive elicitation requests (otherwise server may wait indefinitely).
                            if method_name.startswith("elicitation/"):
                                return {
                                    "jsonrpc": "2.0",
                                    "id": request_id,
                                    "error": {
                                        "code": -32601,
                                        "message": (
                                            f"MCP server requested unsupported interactive method '{method_name}'. "
                                            "Provide explicit arguments (for example query/filter/page_size) and retry."
                                        ),
                                    },
                                }

                        logger.debug(f"MCP notification received during request: {response}")
                        continue

                # Timeout occurred
                all_output = "".join(output_lines)
                stderr_snapshot = self._get_stderr_snapshot(process)
                raise TimeoutError(
                    f"MCP request timeout after {timeout_limit:.1f}s. Raw output received:\n---\n{all_output}\n---"
                    + (f"\nStderr tail:\n---\n{stderr_snapshot}\n---" if stderr_snapshot else "")
                )

            loop = asyncio.get_running_loop()
            enqueued_at = time.monotonic()
            try:
                response = await asyncio.wait_for(
                    loop.run_in_executor(None, sync_io_operations),
                    timeout=timeout_limit + 1.0,
                )
                return response
            except asyncio.TimeoutError as e:
                logger.error(
                    "Hard timeout in _send_request for user %s (request_id=%s, timeout=%.1fs). Terminating hung process.",
                    process.user_id,
                    request_id,
                    timeout_limit,
                )
                proc = process.process
                if proc and process.is_alive():
                    try:
                        proc.terminate()
                        await asyncio.sleep(0.2)
                        if process.is_alive():
                            proc.kill()
                    except Exception as terminate_error:
                        logger.warning("Failed to terminate timed-out MCP process cleanly: %s", terminate_error)
                stderr_snapshot = self._get_stderr_snapshot(process)
                raise TimeoutError(
                    f"MCP request hard-timeout after {timeout_limit:.1f}s (request_id={request_id})"
                    + (f". Stderr tail: {stderr_snapshot}" if stderr_snapshot else "")
                ) from e
            except (TimeoutError, RuntimeError) as e:
                logger.error(f"Error in _send_request for user {process.user_id}: {e}")
                raise
            except Exception as e:
                logger.error(f"Exception in _send_request for user {process.user_id}: {e}", exc_info=True)
                raise RuntimeError(f"Failed to communicate with MCP process: {e}") from e
        finally:
            process.io_lock.release()

    @staticmethod
    def _resolve_rpc_timeout(method: str) -> int:
        normalized_method = str(method or "").strip().lower()
        if normalized_method in {"tools/call", "resources/read"}:
            return MCPTimeout.TOOL_CALL
        return MCPTimeout.DEFAULT

    async def _send_notification(self, process: UserMCPProcess, notification: dict[str, Any]) -> None:
        """
        MCP 프로세스에 알림 전송
        """
        if not process.is_alive():
            return

        notification_line = json.dumps(notification) + "\n"

        def sync_write():
            proc = process.process
            if proc and proc.stdin:
                try:
                    proc.stdin.write(notification_line.encode("utf-8"))
                    proc.stdin.flush()
                except (OSError, BrokenPipeError) as e:
                    logger.warning(f"Failed to send notification to MCP process: {e}")

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, sync_write)

    def _make_json_serializable(self, obj: Any, seen=None) -> Any:
        """SSOT json compatibility helper wrapper."""
        _ = seen
        return to_json_compatible(obj, circular_value=None)

    async def _cleanup_old_processes_for_pool(
        self,
        *,
        user_id: str,
        pool: UserMCPPool,
    ) -> int:
        """Close expired stdio processes through the exact lifecycle owner."""
        capacity_lock = self._get_process_capacity_lock(user_id)
        async with capacity_lock:
            if self._pools.get(user_id) is not pool:
                return 0

            current_time = time.time()
            candidates = [
                (server_name, process)
                for server_name, process in pool.processes.items()
                if current_time - process.last_used > self._process_ttl
            ]
            removed = 0
            for server_name, process in candidates:
                if pool.processes.get(server_name) is not process:
                    continue
                if time.time() - process.last_used <= self._process_ttl:
                    continue
                generation = self._get_server_lifecycle_generation(
                    user_id,
                    server_name,
                )
                closed = await self.close_server_process(
                    user_id,
                    server_name,
                    _expected_process=process,
                    _expected_generation=generation,
                )
                if closed:
                    removed += 1
            return removed

    async def _cleanup_old_pools(self) -> None:
        """Close and remove expired pools without racing admission or reuse."""
        current_time = time.time()
        candidates = [
            (user_id, pool)
            for user_id, pool in self._pools.items()
            if current_time - pool.last_used > self._pool_ttl
        ]
        removed = 0

        for user_id, pool in candidates:
            pool_lock = self._get_pool_lock(user_id)
            async with pool_lock:
                if self._pools.get(user_id) is not pool:
                    continue
                if time.time() - pool.last_used <= self._pool_ttl:
                    continue

                capacity_lock = self._get_process_capacity_lock(user_id)
                async with capacity_lock:
                    if self._pools.get(user_id) is not pool:
                        continue
                    if time.time() - pool.last_used <= self._pool_ttl:
                        continue

                    for server_name, process in list(pool.processes.items()):
                        generation = self._get_server_lifecycle_generation(
                            user_id,
                            server_name,
                        )
                        await self.close_server_process(
                            user_id,
                            server_name,
                            _expected_process=process,
                            _expected_generation=generation,
                        )

                    if pool.processes:
                        continue
                    if self._pools.get(user_id) is not pool:
                        continue
                    if time.time() - pool.last_used <= self._pool_ttl:
                        continue

                    self._pools.pop(user_id, None)
                    lifecycle_keys = [
                        key
                        for key in self._server_lifecycle_generations
                        if key[0] == user_id
                    ]
                    for key in lifecycle_keys:
                        self._server_lifecycle_generations.pop(key, None)
                        self._server_lifecycle_locks.pop(key, None)
                    self._process_capacity_locks.pop(user_id, None)
                    self._stats["pools_cleaned"] += 1
                    removed += 1

        if removed:
            logger.info("[UserMCPManager] Cleaned %s expired pools", removed)

    async def _cleanup_loop(self) -> None:
        """
        주기적 정리 태스크 (프로세스, 풀, SSE 클라이언트)
        """
        while not self._shutdown:
            try:
                await asyncio.sleep(self._cleanup_interval)

                # stdio 프로세스 정리
                for user_id, pool in list(self._pools.items()):
                    await self._cleanup_old_processes_for_pool(
                        user_id=user_id,
                        pool=pool,
                    )

                # 풀 정리
                await self._cleanup_old_pools()

                # SSE 클라이언트 정리
                await self._cleanup_old_sse_clients()

                # HTTP 클라이언트 정리
                await self._cleanup_old_http_clients()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cleanup task error: {e}", exc_info=True)

    async def _sse_ping_loop(self) -> None:
        """
        SSE 클라이언트 주기적 ping (연결 상태 유지)
        """
        while not self._shutdown:
            try:
                await asyncio.sleep(self._sse_ping_interval)

                for cache_key, sse_client in list(self._sse_clients.items()):
                    try:
                        # ping으로 연결 상태 확인
                        alive = await sse_client.is_alive()
                        if not alive:
                            logger.warning(f"[MCP SSE Ping] Client {cache_key} is dead, will be cleaned up")
                    except Exception as e:
                        logger.error(f"[MCP SSE Ping] Error pinging {cache_key}: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"SSE ping task error: {e}", exc_info=True)

    async def _cleanup_sse_client(self, cache_key: str) -> None:
        """단일 SSE 클라이언트 정리"""
        if cache_key in self._sse_clients:
            sse_client = self._sse_clients[cache_key]
            if sse_client.in_flight:
                return
            try:
                await sse_client.client.disconnect()
            except Exception as e:
                logger.warning(f"Failed to disconnect SSE client {cache_key}: {e}")
            finally:
                del self._sse_clients[cache_key]
                self._stats["sse_clients_cleaned"] += 1

    async def _cleanup_old_sse_clients(self) -> None:
        """오래된 SSE 클라이언트 정리 (TTL 기반)"""
        now = time.time()
        to_remove = []

        for cache_key, sse_client in self._sse_clients.items():
            age = now - sse_client.last_used
            if sse_client.in_flight > 0:
                continue
            if age > self._sse_client_ttl:
                to_remove.append(cache_key)

        for cache_key in to_remove:
            logger.info(f"[MCP SSE] Cleaning up old client {cache_key} (unused for {self._sse_client_ttl}s)")
            await self._cleanup_sse_client(cache_key)

    async def _get_or_create_http_client(self, user_id: str) -> httpx.AsyncClient:
        """HTTP 클라이언트 가져오기 또는 생성 (TTL 기반 재사용)."""
        lock = self._get_http_client_lock(user_id)
        async with lock:
            now = time.time()
            client_info = self._http_clients.get(user_id)

            if client_info is not None:
                if now - client_info["last_used"] < self._http_client_ttl:
                    client_info["last_used"] = now
                    self._stats["http_requests"] += 1
                    return client_info["client"]

                # TTL 만료 - 같은 사용자에 대한 생성/정리와 직렬화한 뒤 교체한다.
                try:
                    await client_info["client"].aclose()
                except Exception as e:
                    logger.warning(f"Failed to close expired HTTP client for {user_id[:8]}: {e}")
                finally:
                    if self._http_clients.get(user_id) is client_info:
                        self._http_clients.pop(user_id, None)

            client = create_remote_mcp_http_client(timeout=self._timeout)
            self._http_clients[user_id] = {"client": client, "created_at": now, "last_used": now}
            logger.debug(f"[UserMCPManager] Created new HTTP client for user {user_id[:8]}")
            return client

    async def _cleanup_old_http_clients(self) -> None:
        """오래된 HTTP 클라이언트 정리 (TTL 기반)."""
        now = time.time()
        to_remove = [
            user_id
            for user_id, client_info in list(self._http_clients.items())
            if now - client_info["last_used"] > self._http_client_ttl
        ]

        for user_id in to_remove:
            lock = self._get_http_client_lock(user_id)
            async with lock:
                client_info = self._http_clients.get(user_id)
                if client_info is None:
                    continue
                if time.time() - client_info["last_used"] <= self._http_client_ttl:
                    continue

                try:
                    await client_info["client"].aclose()
                    logger.info(f"[UserMCPManager] Cleaned up expired HTTP client for {user_id[:8]}")
                except Exception as e:
                    logger.warning(f"Failed to cleanup HTTP client for {user_id[:8]}: {e}")
                finally:
                    if self._http_clients.get(user_id) is client_info:
                        self._http_clients.pop(user_id, None)

    async def close_user_pool(self, user_id: str) -> None:
        """Close one user's pool through the same admission/lifecycle protocol."""
        pool_lock = self._get_pool_lock(user_id)
        async with pool_lock:
            pool = self._pools.get(user_id)
            if pool is None:
                return

            capacity_lock = self._get_process_capacity_lock(user_id)
            async with capacity_lock:
                if self._pools.get(user_id) is not pool:
                    return
                for server_name, process in list(pool.processes.items()):
                    generation = self._get_server_lifecycle_generation(
                        user_id,
                        server_name,
                    )
                    await self.close_server_process(
                        user_id,
                        server_name,
                        _expected_process=process,
                        _expected_generation=generation,
                    )

                if pool.processes:
                    raise RuntimeError(
                        f"Unable to close all MCP processes for user '{user_id}'"
                    )
                if self._pools.get(user_id) is pool:
                    self._pools.pop(user_id, None)

                lifecycle_keys = [
                    key for key in self._server_lifecycle_generations if key[0] == user_id
                ]
                for key in lifecycle_keys:
                    self._server_lifecycle_generations.pop(key, None)
                    self._server_lifecycle_locks.pop(key, None)
                self._process_capacity_locks.pop(user_id, None)
                logger.info(f"[UserMCPManager] Closed pool for user {user_id[:8]}...")

    async def close_server_process_lease(
        self,
        user_id: str,
        server_name: str,
        lease: UserMCPProcessLease,
    ) -> bool:
        if not isinstance(lease, UserMCPProcessLease):
            return False
        return await self.close_server_process(
            user_id,
            server_name,
            _expected_process=lease.process,
            _expected_generation=lease.generation,
        )

    async def close_server_process(
        self,
        user_id: str,
        server_name: str,
        *,
        _expected_process: UserMCPProcess | None = None,
        _expected_generation: int | None = None,
    ) -> bool:
        """Terminate one exact stdio server without allowing a close-time replacement.

        The lifecycle lock is intentionally separate from ``process.io_lock``:
        termination must interrupt a thread currently blocked on stdio. Advancing
        the generation before and after termination rejects requests that began
        either before or during this close.
        """

        key = self._server_lifecycle_key(user_id, server_name)
        lock = self._get_server_lifecycle_lock(user_id, server_name)
        async with lock:
            generation = self._server_lifecycle_generations.get(key, 0)
            if (
                _expected_generation is not None
                and generation != _expected_generation
            ):
                return False

            pool = self._pools.get(user_id)
            process = pool.processes.get(server_name) if pool is not None else None
            if _expected_process is not None and process is not _expected_process:
                # The exact leased process is no longer this pool's current one.
                # That is a refusal only while it may still be running: a driver
                # that already exited IS the cleanup this call must confirm.
                # Reporting it as "cleanup was not performed" left the Computer
                # Use session stuck in cleanup_pending forever after a driver
                # crash, blocking every later start for that KAIT session.
                if not _process_handle_gone(_expected_process):
                    return False
                self._server_lifecycle_generations[key] = generation + 2
                self._stats["processes_terminated"] += 1
                logger.info(
                    "[UserMCPManager] Server process already exited for user %s, server %s",
                    user_id[:8],
                    server_name,
                )
                return True

            self._server_lifecycle_generations[key] = generation + 1
            terminated = False
            try:
                if pool is None or process is None:
                    return False
                await pool._terminate_process(process)
                if pool.processes.get(server_name) is process:
                    pool.processes.pop(server_name, None)
                self._stats["processes_terminated"] += 1
                terminated = True
                logger.info(
                    "[UserMCPManager] Closed server process for user %s, server %s",
                    user_id[:8],
                    server_name,
                )
                return True
            finally:
                self._server_lifecycle_generations[key] = generation + 2
                if not terminated and process is not None:
                    logger.warning(
                        "[UserMCPManager] Server close did not confirm termination "
                        "for user %s, server %s",
                        user_id[:8],
                        server_name,
                    )

    async def shutdown(self) -> None:
        """
        모든 풀, 프로세스, HTTP 클라이언트, SSE 클라이언트 종료
        """
        self._shutdown = True
        background_tasks = []
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            background_tasks.append(self._cleanup_task)
        if self._sse_ping_task and not self._sse_ping_task.done():
            self._sse_ping_task.cancel()
            background_tasks.append(self._sse_ping_task)

        if background_tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*background_tasks, return_exceptions=True), timeout=2.0)
            except TimeoutError:
                logger.warning("[UserMCPManager] Timeout waiting for background tasks to stop")

        self._cleanup_task = None
        self._sse_ping_task = None

        logger.info("[UserMCPManager] Shutting down all pools...")
        for pool in self._pools.values():
            await pool.terminate_all()
        self._pools.clear()
        self._pool_locks.clear()
        self._server_lifecycle_generations.clear()
        self._server_lifecycle_locks.clear()

        logger.info("[UserMCPManager] Shutting down all HTTP clients...")
        for client_info in self._http_clients.values():
            try:
                await client_info["client"].aclose()
            except Exception as e:
                logger.warning(f"Failed to close HTTP client: {e}")
        self._http_clients.clear()

        self._http_client_locks.clear()

        logger.info("[UserMCPManager] Shutting down all SSE clients...")
        for sse_client in self._sse_clients.values():
            try:
                await sse_client.client.disconnect()
            except Exception as e:
                logger.warning(f"Failed to disconnect SSE client: {e}")
        self._sse_clients.clear()
        self._sse_client_locks.clear()

        logger.info(f"[UserMCPManager] Shutdown complete. Stats: {self._stats}")

    def get_stats(self) -> dict[str, Any]:
        """
        통계 반환
        """
        total_processes = sum(len(p.processes) for p in self._pools.values())

        return {
            **self._stats,
            "active_pools": len(self._pools),
            "active_http_clients": len(self._http_clients),
            "active_sse_clients": len(self._sse_clients),
            "total_processes": total_processes,
            "max_pools": self._max_pools,
            "max_processes_per_user": self._max_processes_per_user,
        }


# 싱글톤 매니저
_manager: UserMCPManager | None = None


def get_user_mcp_manager() -> UserMCPManager:
    """

    사용자 MCP 매니저 가져오기

    Note: 매니저는 싱글톤이지만, 각 사용자의 프로세스는 격리됨
    """
    global _manager
    if _manager is None:
        _manager = UserMCPManager()
    return _manager


async def shutdown_user_mcp_manager() -> None:
    """Shutdown the global UserMCPManager without creating a new instance."""
    global _manager
    if _manager is None:
        return
    await _manager.shutdown()
    _manager = None


# 기존 MCPHandler와의 호환성 래퍼
class UserMCPHandler:
    def __init__(self, timeout_seconds: int = MCPTimeout.DEFAULT, db=None):  # db를 생성자에서 받도록 수정
        self.manager = get_user_mcp_manager()
        self.timeout = timeout_seconds
        self.db = db  # db 세션을 멤버 변수로 저장

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], user_id: str | None = None
    ) -> Any:
        if not user_id:
            user_id = "system"

        mcp_config = provider.get("config", {})
        mcp_servers = mcp_config.get("mcpServers", {})

        if not mcp_servers:
            return "[MCP Error] No mcpServers configured in tool provider. Tool definition may be outdated - try re-syncing the MCP server."

        server_config = next(iter(mcp_servers.values()))
        transport = server_config.get("transport", "stdio").lower()
        if transport not in {"stdio", "http", "sse"}:
            return f"[MCP Error] Unsupported transport: {transport}"
        return await self.manager.execute_tool(
            user_id=user_id,
            provider=provider,
            args=args,
            manual=manual,
            db=self.db,
        )

    async def cleanup(self):
        """
        정리 (호환성)
        """
        # 매니저가 자체적으로 정리하므로 필요 없음
        pass
