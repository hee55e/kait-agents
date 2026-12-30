"""Reload-independent lifecycle ownership for Windows Computer Use.

The public native handler is hot-reloadable and graph workers are separate OS
processes.  This module therefore owns only serializable lifecycle records and
owner-addressed dispatch; live adapters, indicators, locks, and secrets stay in
the process that created them.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import inspect
import json
import logging
import math
import os
import sqlite3
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_SESSION_END_ACTIONS
from kait_os_main.core.config import Config
from kait_os_main.core.system.path_provider import get_app_data_root
from kait_os_main.services.events.redis_lifecycle import close_redis_async_resource
from kait_os_main.services.runtime.computer_use_local_coordination import SqliteOwnerCoordination, owner_atomic
from kait_os_main.services.tools.shell_process_identity import verify_process_identity
from kait_os_main.services.tools.shell_process_tree import (
    collect_potential_escaped_processes,
    terminate_owned_process_tree,
)
from kait_os_main.services.tools.windows_job_object import (
    WindowsJobOwnership,
    project_windows_job_authority,
)

from . import computer_use_owner_recovery as owner_recovery
from . import computer_use_owner_rpc_results as rpc_results

logger = logging.getLogger(__name__)

_ACTIVE_STATES = frozenset({"starting", "active", "cancelled"})
_RECORD_TTL_SECONDS = 86_400
_OWNER_LEASE_SECONDS = 30.0
_FORWARD_TIMEOUT_SECONDS = 30.0
_RPC_ENVELOPE_VERSION = 1
_RPC_MESSAGE_TTL_SECONDS = 420  # 300s bounded input plus observation/transport margin
_RPC_READY_TTL_SECONDS = 30
# The heartbeat renews this process's leases and supervises its RPC listeners.
_HEARTBEAT_INTERVAL_SECONDS = _OWNER_LEASE_SECONDS / 3
# A failed Redis dequeue never ends the RPC listener: it is logged and retried
# after this backoff, doubling up to the cap (redis-py reconnects the client
# on its next command).
_LISTENER_RETRY_INITIAL_SECONDS = 0.1
_LISTENER_RETRY_MAX_SECONDS = 5.0
# The first Redis connect (its ping) is bounded: past this it is a failed
# connect (client closed, Redis unavailable for this process).
_REDIS_PING_TIMEOUT_SECONDS = 5.0

_RPC_RECOVERY_MAX_REQUESTS = 1_000


def _forward_wait_seconds(payload: Mapping[str, Any]) -> float:
    """Honor bounded long input without stretching ordinary owner discovery."""
    if payload.get("action") == "run":
        timeout = payload.get("timeout_ms", 30000)
        if type(timeout) is int and 100 <= timeout <= 300000:
            return max(_FORWARD_TIMEOUT_SECONDS, min(360.0, timeout / 1000 + 60.0))
    steps = payload.get("steps") if payload.get("action") == "sequence" else [payload]
    if not isinstance(steps, (list, tuple)):
        return _FORWARD_TIMEOUT_SECONDS
    duration_ms = 0
    for step in steps[:100]:
        if not isinstance(step, Mapping):
            continue
        path = step.get("path")
        value = path[-1].get("t_ms", 0) if isinstance(path, (list, tuple)) and path and isinstance(path[-1], Mapping) else step.get("duration_ms", 0)
        if type(value) is int and value > 0:
            duration_ms += value
    return max(_FORWARD_TIMEOUT_SECONDS, min(360.0, duration_ms / 1000 + 60.0)) if duration_ms > 10000 else _FORWARD_TIMEOUT_SECONDS


_STARTUP_OUTCOME_NOT_CREATED = "not_created"
_STARTUP_OUTCOME_SETTLED_NO_RESOURCE = "settled_no_resource"
_SAFE_STARTUP_OUTCOMES = frozenset(
    {
        _STARTUP_OUTCOME_NOT_CREATED,
        _STARTUP_OUTCOME_SETTLED_NO_RESOURCE,
    }
)


def normalize_computer_use_startup_outcome(value: Any) -> str | None:
    return value if isinstance(value, str) and value in _SAFE_STARTUP_OUTCOMES else None


@dataclass(frozen=True, slots=True)
class SessionOwnershipRecord:
    user_id: str
    kait_session_id: str
    public_session_id: str
    driver_session_id: str
    owner_id: str
    owner_pid: int
    owner_boot_id: str
    generation: int
    state: str
    cleanup_complete: bool | None
    lease_expires_at: float
    updated_at: float
    process_identity: dict[str, Any] | None = None
    windows_job_authority: dict[str, Any] | None = None
    manager_generation: int | None = None

    startup_outcome: str | None = None
    cleanup_error: str | None = None
    recovery_epoch: str | None = None
    recovery_owner_id: str | None = None
    recovery_lease_expires_at: float | None = None
    recovery_attempts: int = 0
    # The host computer this session holds (host lease, see claim_start), the
    # AI instance that started it and when (the busy summary), and the release
    # supervisor's process identity once it runs: a separate process that
    # outlives a crashed owner, so crash recovery proves it exited before the
    # host is released.
    host_id: str | None = None
    ai_instance_id: str | None = None
    started_at: float | None = None
    supervisor_identity: dict[str, object] | None = None
    native_activation_owner_identity: dict[str, object] | None = None

    @property
    def lease_current(self) -> bool:
        return self.lease_expires_at > time.time()

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "SessionOwnershipRecord":
        return cls(
            user_id=str(value["user_id"]),
            kait_session_id=str(value["kait_session_id"]),
            public_session_id=str(value["public_session_id"]),
            driver_session_id=str(value["driver_session_id"]),
            owner_id=str(value["owner_id"]),
            owner_pid=int(value["owner_pid"]),
            owner_boot_id=str(value["owner_boot_id"]),
            generation=int(value["generation"]),
            state=str(value["state"]),
            cleanup_complete=value.get("cleanup_complete"),
            lease_expires_at=float(value["lease_expires_at"]),
            updated_at=float(value["updated_at"]),
            process_identity=(dict(value["process_identity"]) if isinstance(value.get("process_identity"), Mapping) else None),
            windows_job_authority=project_windows_job_authority(
                value.get("windows_job_authority")
            ),
            manager_generation=(int(value["manager_generation"]) if value.get("manager_generation") is not None else None),

            startup_outcome=normalize_computer_use_startup_outcome(
                value.get("startup_outcome")
            ),
            cleanup_error=(str(value["cleanup_error"])[:500] if value.get("cleanup_error") else None),
            recovery_epoch=(str(value["recovery_epoch"])[:120] if value.get("recovery_epoch") else None),
            recovery_owner_id=(
                str(value["recovery_owner_id"])[:120]
                if value.get("recovery_owner_id")
                else None
            ),
            recovery_lease_expires_at=(
                float(value["recovery_lease_expires_at"])
                if value.get("recovery_lease_expires_at") is not None
                else None
            ),
            recovery_attempts=max(0, int(value.get("recovery_attempts", 0) or 0)),
            host_id=(str(value["host_id"])[:120] if value.get("host_id") else None),
            ai_instance_id=(str(value["ai_instance_id"])[:128] if value.get("ai_instance_id") else None),
            started_at=(float(value["started_at"]) if value.get("started_at") is not None else None),
            supervisor_identity=(
                dict(value["supervisor_identity"])
                if isinstance(value.get("supervisor_identity"), Mapping)
                else None
            ),
            native_activation_owner_identity=(
                dict(value["native_activation_owner_identity"])
                if isinstance(value.get("native_activation_owner_identity"), Mapping)
                else {} if value.get("native_activation_owner_identity") is not None else None
            ),
        )


def _ended_verified(record: SessionOwnershipRecord | None) -> bool:
    return record is not None and record.state == "ended" and record.cleanup_complete is True


OwnerHandler = Callable[..., Awaitable[dict[str, Any]]]
OwnerFenceHandler = Callable[[str, str], Awaitable[bool | None]]
# Owner kill: end every local session of one owner now (no model call, no
# waiting for an in-flight action), optionally only ``user_id``'s; returns
# {"ended": n, "cleanup_incomplete": m, "starting": k}. An older handler that
# cannot take ``user_id`` gets a local cancel per session instead.
OwnerTerminateHandler = Callable[..., Awaitable[Mapping[str, int]]]

_SESSION_RECORD_PATTERN = "kait:computer-use:session:*"
_SESSION_RECORD_PREFIX = "kait:computer-use:session:"
# Host lease: one key per host computer, taken by claim_start together with
# the session record. Its value names the holder's session record; the host is
# held while that record exists and is not a verified end (state ended with
# cleanup_complete), so the key needs no expiry of its own and a lease is
# released exactly when the holder's cleanup (or crash recovery) is proven.
_HOST_KEY_PREFIX = "kait:computer-use:host:"
_CLAIM_ON_HOST_SCRIPT = """
-- claim_start_host_v1
local host = redis.call('GET', KEYS[2])
if (host or '') ~= ARGV[4] then return {3, '', ''} end
local current = redis.call('GET', KEYS[1])
if current then
  local decoded = cjson.decode(current)
  if not (decoded['state'] == 'ended' and decoded['cleanup_complete'] == true) then
    return {0, current, ''}
  end
end
if host and ARGV[5] ~= '1' then
  local holder_raw = redis.call('GET', KEYS[3])
  if holder_raw then
    local holder = cjson.decode(holder_raw)
    if not (holder['state'] == 'ended' and holder['cleanup_complete'] == true) then
      return {2, holder_raw, host}
    end
  end
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('SET', KEYS[2], ARGV[3])
return {1, current or '', ''}
"""
_CLAIM_ON_HOST_ATTEMPTS = 3
# cancel/end may still run while a record is cleanup_pending (ACTION_TRAITS).
_SESSION_END_ACTION_NAMES = frozenset(action.value for action in COMPUTER_USE_SESSION_END_ACTIONS)
_TERMINATE_ALL_MAX_RECORDS = 1_000
# After an owner kill (emergency stop) no new session starts for this long, so
# an agent that is still running cannot reopen the host right away.
_OWNER_KILL_START_FENCE_SECONDS = 60.0
_START_FENCE_KEY_PREFIX = "kait:computer-use:start-fence:"
# A cancel sent to a local owner without a terminate handler signals at once;
# its cleanup may wait for an in-flight action. Report it unverified past this
# (always inside the local terminate wait, see _local_cancel_wait_seconds).
_LOCAL_CANCEL_WAIT_SECONDS = 4.0
# The config-save path waits at most this long in the request; the termination
# itself keeps running to the end in the background.
_CONFIG_HIDE_TERMINATE_WAIT_SECONDS = 5.0
# An owner kill ends this process's sessions before any Redis call and waits
# for them at most this long (a close still running is reported unverified and
# keeps running in the background).
_LOCAL_TERMINATE_WAIT_SECONDS = 5.0
# Every Redis step of an owner kill (client, fence write, record scan) and the
# restart-fence read of a start is bounded, so a hung Redis never holds a stop.
_OWNER_KILL_REDIS_TIMEOUT_SECONDS = 5.0
# A remote cancel/recovery is awaited up to the forward timeout plus this.
_OWNER_KILL_REMOTE_MARGIN_SECONDS = 5.0

# Termination work (and bounded stop-path Redis steps) that outlives the call
# waiting for it. A strong reference keeps each task alive until it ends, and
# its error is always collected.
_BACKGROUND_TASKS: set[asyncio.Future[Any]] = set()

_T = TypeVar("_T")


def _keep_in_background(task: asyncio.Future[Any], *, label: str = "termination") -> asyncio.Future[Any]:
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    task.add_done_callback(functools.partial(_log_background_failure, label=label))
    return task


def _local_cancel_wait_seconds() -> float:
    """Per-session wait of a handler-less local cancel.

    Always shorter than the local terminate wait, so every per-session result
    reaches the kill's summary before that outer wait ends.
    """
    return max(0.0, min(_LOCAL_CANCEL_WAIT_SECONDS, _LOCAL_TERMINATE_WAIT_SECONDS * 0.8))


def keep_in_background(awaitable: Awaitable[object], *, label: str) -> asyncio.Future[object]:
    """Run a step to its end detached from its caller (strong reference, error logged)."""
    return _keep_in_background(asyncio.ensure_future(awaitable), label=label)


def stop_redis_step_seconds() -> float:
    """Bound of one Redis read or write on a stop's path (owner kill or model stop)."""
    return _OWNER_KILL_REDIS_TIMEOUT_SECONDS


def stop_forward_bound_seconds() -> float:
    """Bound of a stop sent to, or recovered from, another owner: forward timeout plus margin."""
    return _FORWARD_TIMEOUT_SECONDS + _OWNER_KILL_REMOTE_MARGIN_SECONDS


async def await_owner_step(awaitable: Awaitable[_T], *, timeout: float, label: str) -> _T:
    """Await one owner-registry step on a stop's path for at most ``timeout`` s.

    Past the bound this raises ``TimeoutError`` and the step keeps running in
    the background (strong reference, error logged). It is never waited on to
    finish cancelling: with ``asyncio.wait_for`` a cancelled Redis call whose
    cleanup awaits Redis again would hold the caller anyway. A caller that is
    itself cancelled leaves the step running to its end the same way.
    """
    step = asyncio.ensure_future(awaitable)
    try:
        done, _pending = await asyncio.wait({step}, timeout=timeout)
    except asyncio.CancelledError:
        _keep_in_background(step, label=label)
        raise
    if step in done:
        return step.result()
    _keep_in_background(step, label=label)
    raise TimeoutError(f"computer_use_owner_step_timeout:{label}")


def _terminate_handler_takes_user_scope(terminate: Callable[..., Any]) -> bool:
    """Whether a terminate handler accepts ``user_id`` (older generations do not)."""
    try:
        parameters = inspect.signature(terminate).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == "user_id"
            and parameter.kind
            in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        for parameter in parameters
    )


class ComputerUseOwnerRegistry:
    """Durable host-local owner records/RPC; explicit Redis injection is legacy.

    The application singleton always uses SQLite, independent of REDIS_URL and
    ENVIRONMENT. Explicit redis_url remains for transport tests/legacy callers;
    backend failure never switches an owner to a different authority.
    """

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        rpc_secret: str | None = None,
        local_path: Path | None = None,
    ) -> None:
        if local_path is not None and redis_url is not None:
            raise ValueError("Choose exactly one Computer Use coordination backend")
        self._local_coordination = (
            SqliteOwnerCoordination(local_path or (get_app_data_root() / "computer-use" / "coordination.sqlite3"))
            if redis_url is None else None
        )
        configured_redis_url = redis_url
        configured_rpc_secret = Config.SECRET_KEY if rpc_secret is None else rpc_secret
        self._redis_url = str(configured_redis_url or "").strip()
        self._rpc_secret = str(configured_rpc_secret or "").encode("utf-8")
        self._redis: Any | None = None
        self._redis_unavailable = False
        self._recovery_owner_id = f"cuarecoverer_{os.getpid()}_{uuid4().hex}"
        self._records: dict[tuple[str, str], SessionOwnershipRecord] = {}
        # Redis CAS must compare the exact durable bytes that produced a parsed
        # record. Older schema records normalize missing optional fields in
        # from_mapping(), so re-encoding the dataclass is not an exact snapshot.
        self._record_raw_snapshots: dict[
            tuple[str, str],
            tuple[SessionOwnershipRecord, str],
        ] = {}
        self._lock = asyncio.Lock()
        self._local_handlers: dict[str, OwnerHandler] = {}
        self._local_fence_handlers: dict[str, OwnerFenceHandler] = {}
        self._local_terminate_handlers: dict[str, OwnerTerminateHandler] = {}
        self._listener_tasks: dict[str, asyncio.Task[None]] = {}
        self._listener_ready_events: dict[str, asyncio.Event] = {}
        self._heartbeat_tasks: dict[str, asyncio.Task[None]] = {}
        self._owned_keys: dict[str, set[tuple[str, str]]] = {}
        # Restart fences after an owner kill: "*" is every user, else a user id.
        # Redis carries the same fence to other processes.
        self._start_fences: dict[str, float] = {}
        # Owner kills so far, same scopes: a start compares the epoch it began
        # under with the current one before it publishes an active session.
        self._kill_epochs: dict[str, int] = {}
        # Host lease without Redis: host id -> the holder's session key.
        self._hosts: dict[str, tuple[str, str]] = {}

    @staticmethod
    def new_owner_id() -> str:
        return f"cuaowner_{os.getpid()}_{uuid4().hex}"

    @staticmethod
    def _key_tuple(user_id: str, kait_session_id: str) -> tuple[str, str]:
        return str(user_id), str(kait_session_id)

    @classmethod
    def _record_key(cls, user_id: str, kait_session_id: str) -> str:
        digest = hashlib.sha256(f"{user_id}\0{kait_session_id}".encode("utf-8")).hexdigest()
        return f"kait:computer-use:session:{digest}"

    @staticmethod
    def _host_key(host_id: str) -> str:
        return f"{_HOST_KEY_PREFIX}{host_id}"

    @classmethod
    def _host_value(cls, record: SessionOwnershipRecord) -> str:
        return json.dumps(
            {
                "user_id": record.user_id,
                "kait_session_id": record.kait_session_id,
                "owner_id": record.owner_id,
                "owner_boot_id": record.owner_boot_id,
                "generation": record.generation,
                "record_key": cls._record_key(record.user_id, record.kait_session_id),
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @staticmethod
    def _owner_queue(owner_id: str) -> str:
        return f"kait:computer-use:owner:{owner_id}:pending"

    @staticmethod
    def _owner_processing_queue(owner_id: str) -> str:
        return f"kait:computer-use:owner:{owner_id}:processing"

    @staticmethod
    def _owner_ready_key(owner_id: str) -> str:
        return f"kait:computer-use:owner:{owner_id}:ready"

    @staticmethod
    def _response_queue(request_id: str) -> str:
        return f"kait:computer-use:response:{request_id}"

    @staticmethod
    def _rpc_replay_key(request_id: str) -> str:
        return f"kait:computer-use:rpc:{request_id}:claimed"

    @staticmethod
    def _rpc_result_key(request_id: str) -> str:
        return f"kait:computer-use:rpc:{request_id}:result"

    @staticmethod
    def _canonical_rpc_body(body: Mapping[str, Any]) -> bytes:
        return json.dumps(
            dict(body),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")

    def _sign_rpc_body(self, body: Mapping[str, Any]) -> str:
        return hmac.new(
            self._rpc_secret,
            self._canonical_rpc_body(body),
            hashlib.sha256,
        ).hexdigest()

    def _encode_signed_rpc(self, body: Mapping[str, Any]) -> str:
        envelope = {
            "payload": dict(body),
            "signature": self._sign_rpc_body(body),
        }
        return json.dumps(
            envelope,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )

    def _decode_signed_rpc(self, raw: Any) -> dict[str, Any] | None:
        """The verified body of a signed envelope, else None (never raises)."""
        if not self._rpc_secret:
            return None
        try:
            envelope = json.loads(str(raw))
            if not isinstance(envelope, Mapping):
                return None
            body = envelope.get("payload")
            signature = envelope.get("signature")
            if not isinstance(body, Mapping) or not isinstance(signature, str) or not signature:
                return None
            expected = self._sign_rpc_body(body)
            if not hmac.compare_digest(signature, expected):
                return None
            if int(body.get("version", 0) or 0) != _RPC_ENVELOPE_VERSION:
                return None
            return dict(body)
        except (TypeError, ValueError, OverflowError, AttributeError, RecursionError, json.JSONDecodeError):
            return None

    async def _get_redis(self) -> Any | None:
        if self._redis is not None:
            return self._redis
        if self._redis_unavailable or not self._redis_url:
            return None
        client = None
        try:
            import redis.asyncio as redis

            client = redis.from_url(self._redis_url, encoding="utf-8", decode_responses=True)
            # Only the connect is bounded here: a ping that does not answer
            # takes the failed-connect path below (client closed, Redis
            # marked unavailable), so no caller keeps opening clients.
            await asyncio.wait_for(client.ping(), timeout=_REDIS_PING_TIMEOUT_SECONDS)
            self._redis = client
            return client
        except asyncio.CancelledError:
            # The caller went away mid-connect: close the half-open client.
            # Not a Redis failure, so Redis is not marked unavailable.
            if client is not None:
                with suppress(Exception):
                    await close_redis_async_resource(client)
            raise
        except Exception as exc:
            logger.warning("[ComputerUseOwner] Redis unavailable; cross-process forwarding disabled: %s", exc)
            if client is not None:
                await close_redis_async_resource(client)
            self._redis_unavailable = True
            return None

    async def _get_coordination(self) -> Any | None:
        """Use the backend selected at construction; never switch on failure."""
        if self._local_coordination is not None:
            return self._local_coordination
        return await self._get_redis()

    @staticmethod
    def _encode(record: SessionOwnershipRecord) -> str:
        return json.dumps(asdict(record), ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    async def register_owner(
        self,
        owner_id: str,
        handler: OwnerHandler,
        *,
        fence_handler: OwnerFenceHandler | None = None,
        terminate_handler: OwnerTerminateHandler | None = None,
    ) -> None:
        redis = await self._get_coordination()
        if isinstance(redis, SqliteOwnerCoordination):
            try:
                # Prove the shared store is usable before registering a handler
                # or constructing any desktop actuator. No memory fallback.
                await redis.get(self._owner_ready_key(owner_id))
            except (OSError, sqlite3.Error) as exc:
                raise RuntimeError("computer_use_owner_coordination_unavailable") from exc
        if redis is None and str(Config.ENVIRONMENT).strip().lower() == "production":
            raise RuntimeError("computer_use_owner_redis_required")
        self._local_handlers[owner_id] = handler
        if fence_handler is not None:
            self._local_fence_handlers[owner_id] = fence_handler
        else:
            self._local_fence_handlers.pop(owner_id, None)
        if terminate_handler is not None:
            self._local_terminate_handlers[owner_id] = terminate_handler
        else:
            self._local_terminate_handlers.pop(owner_id, None)
        self._owned_keys.setdefault(owner_id, set())
        if redis is None:
            return
        if not self._rpc_secret:
            raise RuntimeError("computer_use_owner_rpc_secret_missing")
        if owner_id in self._listener_tasks:
            # Registered before: a listener or heartbeat that has since died
            # is started again, never kept as if it still served.
            listener = self._listener_tasks[owner_id]
            if listener.done():
                _log_dead_owner_task(listener, owner_id, "listener")
                self._start_listener(owner_id)
            heartbeat = self._heartbeat_tasks.get(owner_id)
            if heartbeat is None or heartbeat.done():
                self._heartbeat_tasks[owner_id] = asyncio.create_task(self._heartbeat(owner_id))
            await self._await_listener_ready(owner_id)
            return
        self._start_listener(owner_id)
        self._heartbeat_tasks[owner_id] = asyncio.create_task(self._heartbeat(owner_id))
        try:
            await self._await_listener_ready(owner_id)
        except Exception:
            for task_map in (self._listener_tasks, self._heartbeat_tasks):
                task = task_map.pop(owner_id, None)
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self._listener_ready_events.pop(owner_id, None)
            self._local_handlers.pop(owner_id, None)
            self._local_fence_handlers.pop(owner_id, None)
            self._local_terminate_handlers.pop(owner_id, None)
            raise

    def _start_listener(self, owner_id: str) -> asyncio.Event:
        """Start (or restart) one owner's RPC listener; it publishes ready itself."""
        ready = asyncio.Event()
        self._listener_ready_events[owner_id] = ready
        self._listener_tasks[owner_id] = asyncio.create_task(
            self._listen(owner_id, ready),
            name=f"computer-use-owner-listener:{owner_id}",
        )
        return ready

    async def _await_listener_ready(self, owner_id: str) -> None:
        """Wait until the listener serves, or fail as soon as it dies (bounded)."""
        ready = self._listener_ready_events.get(owner_id)
        listener = self._listener_tasks.get(owner_id)
        if ready is None or listener is None:
            return
        if not ready.is_set():
            waiter = asyncio.ensure_future(ready.wait())
            try:
                await asyncio.wait(
                    {waiter, listener},
                    timeout=_FORWARD_TIMEOUT_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
        if listener.done():
            error = None if listener.cancelled() else listener.exception()
            if isinstance(self._local_coordination, SqliteOwnerCoordination) and isinstance(error, (OSError, sqlite3.Error)):
                raise RuntimeError("computer_use_owner_coordination_unavailable") from error
            raise RuntimeError("computer_use_owner_listener_failed") from error
        if not ready.is_set():
            raise TimeoutError("computer_use_owner_listener_not_ready")

    async def lookup_with_durable_proof(
        self,
        user_id: str,
        kait_session_id: str,
    ) -> tuple[SessionOwnershipRecord | None, bool]:
        """Return the record and whether the durable store completed the lookup."""

        key = self._key_tuple(user_id, kait_session_id)
        redis = await self._get_coordination()
        if redis is not None:
            raw = await redis.get(self._record_key(*key))
            if not raw:
                self._records.pop(key, None)
                self._record_raw_snapshots.pop(key, None)
                return None, True
            try:
                record = SessionOwnershipRecord.from_mapping(json.loads(raw))
                self._records[key] = record
                self._record_raw_snapshots[key] = (record, str(raw))
                return record, True
            except Exception:
                self._records.pop(key, None)
                self._record_raw_snapshots.pop(key, None)
                logger.warning("[ComputerUseOwner] Invalid lifecycle record ignored", exc_info=True)
                return None, False
        return self._records.get(key), False

    async def lookup(self, user_id: str, kait_session_id: str) -> SessionOwnershipRecord | None:
        record, _durable_lookup_complete = await self.lookup_with_durable_proof(
            user_id,
            kait_session_id,
        )
        return record

    async def claim_start(
        self,
        record: SessionOwnershipRecord,
    ) -> tuple[bool, SessionOwnershipRecord | None]:
        """Claim this KAIT session's record and, with ``host_id``, its host.

        Returns ``(True, previous)`` when claimed. ``(False, existing)`` is
        either this session's own unfinished record or, for a record with a
        ``host_id``, the record of the other session that holds the host (its
        (user, KAIT session) differs): a busy host is never taken over.
        ``(False, None)``: the host's holder could not be read (fail closed).
        Both keys are written in one durable transaction/script, or under this
        registry's lock for explicitly injected in-memory tests.
        """
        key = self._key_tuple(record.user_id, record.kait_session_id)
        now = time.time()
        record = replace(record, updated_at=now, lease_expires_at=now + _OWNER_LEASE_SECONDS)
        redis = await self._get_coordination()
        if redis is not None and record.host_id:
            return await self._claim_start_on_host(redis, key, record)
        if redis is not None:
            script = """
local current = redis.call('GET', KEYS[1])
if not current then
  redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
  return {1, ''}
end
local decoded = cjson.decode(current)
if decoded['state'] == 'ended' and decoded['cleanup_complete'] == true then
  redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
  return {1, current}
end
return {0, current}
"""
            acquired, prior = await owner_atomic(
                redis, "claim_session", script,
                1,
                self._record_key(*key),
                self._encode(record),
                _RECORD_TTL_SECONDS,
            )
            existing = SessionOwnershipRecord.from_mapping(json.loads(prior)) if prior else None
            if int(acquired) == 1:
                self._records[key] = record
                self._record_raw_snapshots[key] = (record, self._encode(record))
                self._owned_keys.setdefault(record.owner_id, set()).add(key)
                return True, existing
            return False, existing
        async with self._lock:
            existing = self._records.get(key)
            if existing is not None and not (
                existing.state == "ended" and existing.cleanup_complete is True
            ):
                return False, existing
            if record.host_id:
                held = self._hosts.get(record.host_id)
                holder = self._records.get(held) if held is not None and held != key else None
                if holder is not None and not _ended_verified(holder):
                    return False, holder
                self._hosts[record.host_id] = key
            self._records[key] = record
            self._record_raw_snapshots[key] = (record, self._encode(record))
            self._owned_keys.setdefault(record.owner_id, set()).add(key)
            return True, existing

    async def _claim_start_on_host(
        self,
        redis: Any,
        key: tuple[str, str],
        record: SessionOwnershipRecord,
    ) -> tuple[bool, SessionOwnershipRecord | None]:
        record_key = self._record_key(*key)
        host_key = self._host_key(str(record.host_id))
        encoded = self._encode(record)
        for _attempt in range(_CLAIM_ON_HOST_ATTEMPTS):
            host_raw = await redis.get(host_key)
            holder_key, same_session = record_key, "1"
            if host_raw:
                try:
                    holder = json.loads(host_raw)
                    holder_key = str(holder["record_key"])
                    if not holder_key.startswith(_SESSION_RECORD_PREFIX):
                        raise ValueError("host lease names no session record")
                    same_session = (
                        "1"
                        if holder.get("user_id") == record.user_id
                        and holder.get("kait_session_id") == record.kait_session_id
                        else "0"
                    )
                except (TypeError, ValueError, KeyError, AttributeError):
                    # A holder that cannot be read is never taken over.
                    logger.error("[ComputerUseOwner] Unreadable host lease %s; the host stays busy", host_key)
                    return False, None
            status, first, _host = await owner_atomic(
                redis, "claim_host", _CLAIM_ON_HOST_SCRIPT,
                3,
                record_key,
                host_key,
                holder_key,
                encoded,
                _RECORD_TTL_SECONDS,
                self._host_value(record),
                host_raw or "",
                same_session,
            )
            status = int(status)
            if status == 3:
                continue  # the host lease changed between the read and the claim
            try:
                other = SessionOwnershipRecord.from_mapping(json.loads(first)) if first else None
            except Exception:
                logger.warning("[ComputerUseOwner] Invalid lifecycle record ignored", exc_info=True)
                return False, None
            if status == 1:
                self._records[key] = record
                self._record_raw_snapshots[key] = (record, encoded)
                self._owned_keys.setdefault(record.owner_id, set()).add(key)
                return True, other
            return False, other
        return False, None

    async def lookup_host(self, host_id: str) -> SessionOwnershipRecord | None:
        """The record of the session that holds this host now, else None."""
        redis = await self._get_coordination()
        if redis is not None:
            raw = await redis.get(self._host_key(host_id))
            if not raw:
                return None
            try:
                holder_key = str(json.loads(raw)["record_key"])
                holder_raw = await redis.get(holder_key) if holder_key.startswith(_SESSION_RECORD_PREFIX) else None
                holder = SessionOwnershipRecord.from_mapping(json.loads(holder_raw)) if holder_raw else None
            except Exception:
                logger.warning("[ComputerUseOwner] Unreadable host lease %s", host_id, exc_info=True)
                return None
            return None if _ended_verified(holder) else holder
        held = self._hosts.get(str(host_id))
        holder = self._records.get(held) if held is not None else None
        return None if holder is None or _ended_verified(holder) else holder

    async def update(self, record: SessionOwnershipRecord) -> bool:
        key = self._key_tuple(record.user_id, record.kait_session_id)
        now = time.time()
        owner_continuation = (
            record.state in _ACTIVE_STATES
            or (record.state == "cleanup_pending" and record.recovery_epoch is None)
        )
        lease = now + _OWNER_LEASE_SECONDS if owner_continuation else record.lease_expires_at
        record = replace(record, updated_at=now, lease_expires_at=lease)
        redis = await self._get_coordination()
        if redis is not None:
            script = """
local current = redis.call('GET', KEYS[1])
if not current then return 0 end
local decoded = cjson.decode(current)
local next_record = cjson.decode(ARGV[1])
local current_recovery = decoded['recovery_epoch']
local next_recovery = next_record['recovery_epoch']
local current_has_recovery = current_recovery ~= nil and current_recovery ~= cjson.null
local next_has_recovery = next_recovery ~= nil and next_recovery ~= cjson.null
if decoded['owner_id'] ~= ARGV[2]
  or decoded['owner_boot_id'] ~= ARGV[3]
  or tonumber(decoded['generation']) ~= tonumber(ARGV[4])
  or current_has_recovery ~= next_has_recovery
  or (current_has_recovery and current_recovery ~= next_recovery) then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[5])
return 1
"""
            updated = await owner_atomic(
                redis, "update", script,
                1,
                self._record_key(*key),
                self._encode(record),
                record.owner_id,
                record.owner_boot_id,
                record.generation,
                _RECORD_TTL_SECONDS,
            )
            if not int(updated):
                return False
        async with self._lock:
            current = self._records.get(key)
            if current is None or (
                current.owner_id != record.owner_id
                or current.owner_boot_id != record.owner_boot_id
                or current.generation != record.generation
                or current.recovery_epoch != record.recovery_epoch
            ):
                return False
            self._records[key] = record
            self._record_raw_snapshots[key] = (record, self._encode(record))
            self._owned_keys.setdefault(record.owner_id, set()).add(key)
        return True

    async def reconcile_verified_no_resource(
        self,
        expected: SessionOwnershipRecord,
        *,
        verification: Mapping[str, Any],
    ) -> tuple[bool, SessionOwnershipRecord | None]:
        return await owner_recovery.reconcile_verified_no_resource(
            self,
            expected,
            verification=verification,
        )

    async def admit_execution(
        self,
        user_id: str,
        kait_session_id: str,
        *,
        owner_id: str,
        owner_boot_id: str,
        generation: int,
        allow_cleanup_pending: bool = False,
        allow_expired_local_cleanup: bool = False,
    ) -> SessionOwnershipRecord | None:
        """Return the current durable record only while this exact owner may act."""

        current = await self.lookup(user_id, kait_session_id)
        state_admitted = current is not None and (
            current.state in _ACTIVE_STATES
            or (allow_cleanup_pending and current.state == "cleanup_pending")
        )
        if not (
            current is not None
            and current.owner_id == owner_id
            and current.owner_boot_id == owner_boot_id
            and current.generation == generation
            and state_admitted
            and current.recovery_epoch is None
            and (current.lease_current or (
                allow_cleanup_pending
                and (current.state == "cleanup_pending" or allow_expired_local_cleanup)
                and current.owner_id in self._local_handlers
            ))
        ):
            return None
        return current

    async def _fence_owned_key(
        self,
        owner_id: str,
        key: tuple[str, str],
    ) -> None:
        fence_handler = self._local_fence_handlers.get(owner_id)
        if fence_handler is None:
            return
        try:
            # Only a verified close may retire the retry obligation. An
            # exception, incomplete close or legacy no-receipt handler retains
            # it; later beats retry cleanup without renewing input authority.
            if await fence_handler(*key) is True:
                self._owned_keys.get(owner_id, set()).discard(key)
        except Exception:
            logger.exception("[ComputerUseOwner] Local stale-owner fencing failed")

    async def forward(
        self,
        record: SessionOwnershipRecord,
        payload: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any] | None:
        action = str(payload.get("action") or "")
        admitted = await self.admit_execution(
            record.user_id,
            record.kait_session_id,
            owner_id=record.owner_id,
            owner_boot_id=record.owner_boot_id,
            generation=record.generation,
            allow_cleanup_pending=action in _SESSION_END_ACTION_NAMES,
        )
        if admitted is None:
            if record.owner_id in self._local_handlers:
                await self._fence_owned_key(
                    record.owner_id,
                    self._key_tuple(record.user_id, record.kait_session_id),
                )
            return None
        local = self._local_handlers.get(record.owner_id)
        if local is not None:
            local_context = dict(context)
            local_context["_computer_use_owner_forwarded"] = True
            return await local(dict(payload), context=local_context)
        if not self._rpc_secret:
            return None
        redis = await self._get_coordination()
        if redis is None:
            return None
        ready_raw = await redis.get(self._owner_ready_key(record.owner_id))
        ready = self._decode_signed_rpc(ready_raw) if ready_raw else None
        if not (
            ready is not None
            and ready.get("kind") == "owner_ready"
            and ready.get("owner_id") == record.owner_id
            and int(ready.get("owner_pid", -1)) == record.owner_pid
            and float(ready.get("expires_at", 0) or 0) > time.time()
        ):
            return None
        request_id = uuid4().hex
        response_queue = self._response_queue(request_id)
        now = time.time()
        request = {
            "version": _RPC_ENVELOPE_VERSION,
            "kind": "owner_request",
            "request_id": request_id,
            "owner_id": record.owner_id,
            "owner_boot_id": record.owner_boot_id,
            "generation": record.generation,
            "issued_at": now,
            "expires_at": now + _RPC_MESSAGE_TTL_SECONDS,
            "payload": dict(payload),
            "context": dict(context),
        }
        encoded_request = self._encode_signed_rpc(request)
        try:
            await redis.lpush(
                self._owner_queue(record.owner_id),
                encoded_request,
            )
            await redis.expire(
                self._owner_queue(record.owner_id),
                _RPC_MESSAGE_TTL_SECONDS,
            )
            item = await redis.blpop(
                [response_queue],
                timeout=_forward_wait_seconds(payload),
            )
            if not item:
                return rpc_results.rpc_outcome_unknown_result(request, cause="owner_rpc_response_timeout")
            raw_response = item[1]
            response = self._decode_signed_rpc(raw_response)
            if not (
                response is not None
                and response.get("kind") == "owner_response"
                and response.get("request_id") == request_id
                and response.get("owner_id") == record.owner_id
                and response.get("owner_boot_id") == record.owner_boot_id
                and int(response.get("generation", -1)) == record.generation
                and float(response.get("expires_at", 0) or 0) > time.time()
            ):
                return rpc_results.rpc_outcome_unknown_result(request, cause="owner_rpc_response_invalid")
            result = response.get("result")
            return (dict(result) if isinstance(result, Mapping) else
                    rpc_results.rpc_outcome_unknown_result(request, cause="owner_rpc_result_invalid"))
        except Exception:
            # A queue write may commit before its await raises. Once publication
            # is attempted, failure is not proof that the action was not sent.
            logger.warning("[ComputerUseOwner] Owner RPC result unavailable after publication", exc_info=True)
            return rpc_results.rpc_outcome_unknown_result(request, cause="owner_rpc_transport_after_publish")
        finally:
            try:
                await redis.delete(response_queue)
            except Exception:
                # Transport garbage collection must not replace a verified
                # response (or a no-replay unknown receipt) with another error.
                logger.warning("[ComputerUseOwner] Response queue cleanup deferred to TTL", exc_info=True)

    async def _claim_expired_recovery(
        self,
        record: SessionOwnershipRecord,
    ) -> tuple[bool, SessionOwnershipRecord | None]:
        return await owner_recovery.claim_expired_recovery(self, record)

    async def _publish_recovery_failure(
        self,
        pending: SessionOwnershipRecord,
        error: str,
    ) -> SessionOwnershipRecord:
        return await owner_recovery.publish_recovery_failure(
            self,
            pending,
            error,
        )

    async def recover_expired_owner(
        self,
        record: SessionOwnershipRecord,
    ) -> SessionOwnershipRecord:
        return await owner_recovery.recover_expired_owner(self, record)

    async def shutdown_owner(self, owner_id: str) -> None:
        handler = self._local_handlers.get(owner_id)
        if handler is not None:
            for key in tuple(self._owned_keys.get(owner_id, set())):
                record = await self.lookup(*key)
                if record is None or record.owner_id != owner_id or record.state == "ended":
                    continue
                pending = replace(
                    record,
                    state="cleanup_pending",
                    cleanup_complete=False,
                    cleanup_error="owner_shutdown",
                )
                if not await self.update(pending):
                    logger.error(
                        "[ComputerUseOwner] Owner shutdown could not publish cleanup obligation"
                    )
                    continue
                try:
                    await handler(
                        {"action": "end"},
                        context={
                            "user_id": key[0],
                            "session_id": key[1],
                            "_computer_use_owner_forwarded": True,
                        },
                    )
                except Exception as exc:
                    logger.exception("[ComputerUseOwner] Owner shutdown cleanup failed")
                    latest = await self.lookup(*key)
                    if (
                        latest is not None
                        and latest.owner_id == record.owner_id
                        and latest.generation == record.generation
                        and not (
                            latest.state == "ended"
                            and latest.cleanup_complete is True
                        )
                    ):
                        await self.update(
                            replace(
                                latest,
                                state="cleanup_pending",
                                cleanup_complete=False,
                                cleanup_error=f"owner_shutdown_failed:{str(exc)[:440]}",
                            )
                        )
                    continue
                latest = await self.lookup(*key)
                if not (
                    latest is not None
                    and latest.owner_id == record.owner_id
                    and latest.generation == record.generation
                    and latest.state == "ended"
                    and latest.cleanup_complete is True
                ):
                    if (
                        latest is not None
                        and latest.owner_id == record.owner_id
                        and latest.generation == record.generation
                    ):
                        await self.update(
                            replace(
                                latest,
                                state="cleanup_pending",
                                cleanup_complete=False,
                                cleanup_error=(
                                    latest.cleanup_error
                                    or "owner_shutdown_cleanup_unverified"
                                ),
                            )
                        )
                    logger.error(
                        "[ComputerUseOwner] Owner shutdown cleanup was not verified"
                    )
        redis = await self._get_coordination()
        if redis is not None:
            await redis.delete(self._owner_ready_key(owner_id))
        for task_map in (self._listener_tasks, self._heartbeat_tasks):
            task = task_map.pop(owner_id, None)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._listener_ready_events.pop(owner_id, None)
        self._local_handlers.pop(owner_id, None)
        self._local_fence_handlers.pop(owner_id, None)
        self._local_terminate_handlers.pop(owner_id, None)

    @staticmethod
    def _start_fence_key(user_id: str | None) -> str:
        if user_id is None:
            return f"{_START_FENCE_KEY_PREFIX}all"
        digest = hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()
        return f"{_START_FENCE_KEY_PREFIX}user:{digest}"

    def local_start_fence_remaining(self, user_id: str) -> float:
        """Seconds this process's own restart fence still covers this user.

        No Redis call: a start checks it before any Redis work, so a start
        right after an owner kill is refused as fenced even when Redis hangs.
        """
        until = max(
            self._start_fences.get("*", 0.0),
            self._start_fences.get(str(user_id), 0.0),
        )
        return max(0.0, until - time.time())

    def owner_kill_epoch(self, user_id: str) -> int:
        """Owner kills so far that cover this user (all-user kills included).

        A start remembers the value it began under; a different value after
        the driver start means a kill ran meanwhile and the start refuses.
        """
        return self._kill_epochs.get("*", 0) + self._kill_epochs.get(str(user_id), 0)

    async def start_fence_remaining(self, user_id: str) -> float:
        """Seconds until a new session may start for this user (0 = no fence).

        Set by an owner kill in any process (Redis) or this one (local). An
        unreadable or unanswered Redis fence (each read is bounded) is logged
        and treated as absent: the kill itself already ended the sessions, the
        fence only slows an immediate reopen.
        """
        now = time.time()
        until = max(
            self._start_fences.get("*", 0.0),
            self._start_fences.get(str(user_id), 0.0),
        )
        try:
            # The first connect's ping is bounded inside _get_redis.
            redis = await self._get_coordination()
        except Exception:
            logger.warning("[ComputerUseOwner] Redis unavailable for the start fence read", exc_info=True)
            redis = None
        if redis is not None:
            for key in (self._start_fence_key(None), self._start_fence_key(str(user_id))):
                try:
                    raw = await asyncio.wait_for(redis.get(key), timeout=_OWNER_KILL_REDIS_TIMEOUT_SECONDS)
                    if raw:
                        until = max(until, float(json.loads(raw).get("until", 0.0)))
                except Exception:
                    logger.warning("[ComputerUseOwner] Unreadable start fence %s ignored", key, exc_info=True)
        return max(0.0, until - now)

    async def _cancel_handlerless_owner_session(
        self,
        handler: OwnerHandler,
        record: SessionOwnershipRecord,
    ) -> str:
        """Local cancel for one session of an owner without a usable terminate handler.

        The cancel signals the session at once; its cleanup may wait for an
        in-flight action, so the wait is bounded and an unfinished cleanup is
        reported unverified (the cancel keeps running to the end, kept alive
        and its error collected in the background).
        """
        call = _keep_in_background(
            asyncio.ensure_future(
                handler(
                    {"action": "cancel"},
                    context={
                        "user_id": record.user_id,
                        "session_id": record.kait_session_id,
                        "_computer_use_owner_forwarded": True,
                    },
                )
            )
        )
        done, _pending = await asyncio.wait({call}, timeout=_local_cancel_wait_seconds())
        if call not in done:
            return "local_cleanup_incomplete"
        if call.cancelled() or call.exception() is not None:
            return "failure_count"  # the background callback logged it
        result = call.result()
        if isinstance(result, Mapping) and result.get("ok") is True:
            return "local_sessions_ended"
        return "local_cleanup_incomplete"

    def _local_in_scope_records(
        self,
        owner_id: str,
        scope_user: str | None,
    ) -> list[SessionOwnershipRecord]:
        """One local owner's unended sessions in a kill's scope, from this
        process's own records (no Redis call)."""
        records: list[SessionOwnershipRecord] = []
        for key in tuple(self._owned_keys.get(owner_id, set())):
            if scope_user is not None and key[0] != scope_user:
                continue
            record = self._records.get(key)
            if record is None or record.owner_id != owner_id or record.state == "ended":
                continue
            records.append(record)
        return records

    async def _cancel_handlerless_owner_sessions(
        self,
        owner_id: str,
        handler: OwnerHandler,
        scope_user: str | None,
    ) -> dict[str, int]:
        counts: dict[str, int] = {}
        # This process's own records (no Redis in the local phase of a kill:
        # a hung Redis must not hold these cancels). A stale entry only sends
        # a cancel the owner answers as already inactive.
        records = self._local_in_scope_records(owner_id, scope_user)
        for outcome in await asyncio.gather(
            *(self._cancel_handlerless_owner_session(handler, record) for record in records)
        ):
            counts[outcome] = counts.get(outcome, 0) + 1
        return counts

    async def _run_local_terminate(
        self,
        owner_id: str,
        terminate: OwnerTerminateHandler,
        reason: str,
        scope_user: str | None,
    ) -> dict[str, int]:
        try:
            result = await (
                terminate(reason) if scope_user is None else terminate(reason, user_id=scope_user)
            )
        except Exception:
            logger.exception("[ComputerUseOwner] Local owner kill failed for %s", owner_id)
            return {"failure_count": 1}
        return {
            "local_sessions_ended": int(result.get("ended", 0) or 0),
            "local_cleanup_incomplete": int(result.get("cleanup_incomplete", 0) or 0),
            "local_starting": int(result.get("starting", 0) or 0),
        }

    async def _terminate_local_owners(
        self,
        reason: str,
        scope_user: str | None,
        summary: dict[str, Any],
    ) -> None:
        """This process's owners end their sessions, all at once and bounded.

        A job still running past the wait counts every in-scope session of
        its owner as unverified (at least one), never just one per owner.
        """
        jobs: dict[asyncio.Future[dict[str, int]], int] = {}
        for owner_id in dict.fromkeys((*self._local_handlers, *self._local_terminate_handlers)):
            summary["local_owners"] += 1
            terminate = self._local_terminate_handlers.get(owner_id)
            if terminate is not None and (
                scope_user is None or _terminate_handler_takes_user_scope(terminate)
            ):
                job = self._run_local_terminate(owner_id, terminate, reason, scope_user)
            else:
                # No terminate handler, or an older generation's that cannot
                # take a user scope: a local cancel per session instead of
                # failing or ending every user's sessions.
                handler = self._local_handlers.get(owner_id)
                if handler is None:
                    logger.error("[ComputerUseOwner] Owner %s cannot be scoped to one user", owner_id)
                    summary["failure_count"] += 1
                    continue
                if terminate is not None:
                    logger.warning(
                        "[ComputerUseOwner] Owner %s has a terminate handler without user scope; "
                        "its sessions get a local cancel",
                        owner_id,
                    )
                job = self._cancel_handlerless_owner_sessions(owner_id, handler, scope_user)
            in_scope = max(1, len(self._local_in_scope_records(owner_id, scope_user)))
            jobs[_keep_in_background(asyncio.ensure_future(job))] = in_scope
        if not jobs:
            return
        done, _pending = await asyncio.wait(jobs, timeout=_LOCAL_TERMINATE_WAIT_SECONDS)
        for job, in_scope in jobs.items():
            if job not in done:
                # Still closing past the wait: every in-scope session of this
                # owner is unverified (it keeps closing in the background).
                summary["local_cleanup_incomplete"] += in_scope
            elif job.cancelled() or job.exception() is not None:
                summary["failure_count"] += 1
            else:
                for key, count in job.result().items():
                    summary[key] += count

    async def _scan_remote_session_records(
        self,
        redis: Any,
        scope_user: str | None,
    ) -> tuple[list[SessionOwnershipRecord], int]:
        remote: list[SessionOwnershipRecord] = []
        failures = 0
        scanned = 0
        async for key in redis.scan_iter(match=_SESSION_RECORD_PATTERN, count=200):
            scanned += 1
            if scanned > _TERMINATE_ALL_MAX_RECORDS:
                failures += 1
                logger.error("[ComputerUseOwner] Owner kill stopped at the record scan bound")
                break
            try:
                raw = await redis.get(key)
                record = SessionOwnershipRecord.from_mapping(json.loads(raw)) if raw else None
            except Exception:
                failures += 1
                continue
            if (
                record is None
                or record.state == "ended"
                or record.owner_id in self._local_handlers
                or (scope_user is not None and record.user_id != scope_user)
            ):
                continue
            remote.append(record)
        return remote, failures

    async def _terminate_remote_session(self, record: SessionOwnershipRecord) -> str:
        try:
            if not record.lease_current:
                recovered = await self.recover_expired_owner(record)
                if (
                    recovered is not None
                    and recovered.state == "ended"
                    and recovered.cleanup_complete is True
                ):
                    return "stale_recovered"
                return "stale_unrecovered"
            forwarded = await self.forward(
                record,
                {"action": "cancel"},
                {"user_id": record.user_id, "session_id": record.kait_session_id},
            )
        except Exception:
            logger.exception("[ComputerUseOwner] Remote owner kill failed")
            return "failure_count"
        if forwarded is None:
            return "remote_unreachable"
        return "remote_cancelled" if forwarded.get("ok") is True else "failure_count"

    async def terminate_all_sessions(
        self,
        *,
        reason: str,
        user_id: str | None = None,
        start_fence_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Owner kill: end Computer Use sessions, independent of any model call.

        ``user_id`` limits it to one user's sessions (account emergency stop,
        a config save that hid the tool). The order keeps the host safe even
        when Redis hangs:

        1. Before any await, the kill epoch moves (a start already in flight
           refuses itself when it returns) and, with ``start_fence_seconds``,
           this process's restart fence is set.
        2. Local owners end their sessions: every session is signalled, then
           force-closed without waiting for an in-flight action (the physical
           Esc path). An owner without a terminate handler, or an older one
           that cannot take ``user_id``, gets a local ``cancel`` per session.
           The wait is bounded; a close still running is unverified and keeps
           running in the background.
        3. Only then Redis, every step bounded: the restart fence is published
           for other processes (a failure is ``start_fence_unpublished``), the
           records are scanned, live remote owners get a signed ``cancel``, and
           records whose lease expired go through crash recovery (recovered
           only when the returned record proves ``ended`` +
           ``cleanup_complete``). Without Redis, or when it does not answer,
           other processes cannot be enumerated
           (``remote_enumeration_unavailable``).

        A start still in flight is ``local_starting``: it refuses itself when
        its driver call returns, but the kill cannot prove that yet. The
        summary holds only counts.
        """
        summary: dict[str, Any] = {
            "local_owners": 0,
            "local_sessions_ended": 0,
            "local_cleanup_incomplete": 0,
            "local_starting": 0,
            "remote_cancelled": 0,
            "remote_unreachable": 0,
            "stale_recovered": 0,
            "stale_unrecovered": 0,
            "remote_enumeration_unavailable": 0,
            "failure_count": 0,
            "start_fence_seconds": 0,
            "start_fence_unpublished": 0,
        }
        scope_user = str(user_id) if user_id is not None else None
        scope = "*" if scope_user is None else scope_user
        # 1. Nothing awaited yet: starts in flight and new starts see the kill.
        self._kill_epochs[scope] = self._kill_epochs.get(scope, 0) + 1
        fence_seconds = max(0.0, float(start_fence_seconds or 0.0))
        fence_until = time.time() + fence_seconds
        if fence_seconds:
            self._start_fences[scope] = max(self._start_fences.get(scope, 0.0), fence_until)
            summary["start_fence_seconds"] = int(math.ceil(fence_seconds))

        # 2. This process's sessions end before any Redis call.
        await self._terminate_local_owners(reason, scope_user, summary)

        # 3. Redis, every step bounded so a hung server cannot hold the kill
        # (the first connect's ping is bounded inside _get_redis).
        try:
            redis = await self._get_coordination()
        except Exception as exc:
            logger.error("[ComputerUseOwner] Owner kill could not reach Redis (%s)", type(exc).__name__)
            redis = None
        if redis is None:
            # Sessions of other processes cannot be enumerated: never "ok".
            summary["remote_enumeration_unavailable"] = 1
            if fence_seconds and self._redis_url:
                summary["start_fence_unpublished"] = 1
            return summary
        if fence_seconds:
            try:
                await asyncio.wait_for(
                    redis.set(
                        self._start_fence_key(scope_user),
                        json.dumps({"until": fence_until}),
                        ex=max(1, int(math.ceil(fence_seconds))),
                    ),
                    timeout=_OWNER_KILL_REDIS_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                logger.error(
                    "[ComputerUseOwner] Owner kill could not publish the restart fence to other processes (%s)",
                    type(exc).__name__,
                )
                summary["start_fence_unpublished"] = 1
        try:
            remote, scan_failures = await asyncio.wait_for(
                self._scan_remote_session_records(redis, scope_user),
                timeout=_OWNER_KILL_REDIS_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.error(
                "[ComputerUseOwner] Owner kill could not enumerate other processes' sessions (%s)",
                type(exc).__name__,
            )
            summary["remote_enumeration_unavailable"] = 1
            return summary
        summary["failure_count"] += scan_failures
        if not remote:
            return summary
        jobs = {
            _keep_in_background(asyncio.ensure_future(self._terminate_remote_session(record))): (
                not record.lease_current
            )
            for record in remote
        }
        done, _pending = await asyncio.wait(jobs, timeout=stop_forward_bound_seconds())
        for job, stale in jobs.items():
            if job not in done:
                # Still running in the background: never counted as ended.
                summary["stale_unrecovered" if stale else "remote_unreachable"] += 1
            elif job.cancelled() or job.exception() is not None:
                summary["failure_count"] += 1
            else:
                summary[job.result()] += 1
        return summary

    async def aclose(self) -> None:
        for owner_id in tuple(self._local_handlers):
            await self.shutdown_owner(owner_id)
        if self._redis is not None:
            await close_redis_async_resource(self._redis)
            self._redis = None

    def _ready_payload(self, owner_id: str) -> dict[str, Any]:
        now = time.time()
        return {
            "version": _RPC_ENVELOPE_VERSION,
            "kind": "owner_ready",
            "owner_id": owner_id,
            "owner_pid": os.getpid(),
            "issued_at": now,
            "expires_at": now + _RPC_READY_TTL_SECONDS,
        }

    async def _publish_ready(self, redis: Any, owner_id: str) -> None:
        await redis.set(
            self._owner_ready_key(owner_id),
            self._encode_signed_rpc(self._ready_payload(owner_id)),
            ex=_RPC_READY_TTL_SECONDS,
        )

    async def _heartbeat_once(self, owner_id: str) -> None:
        for key in tuple(self._owned_keys.get(owner_id, set())):
            record = await self.lookup(*key)
            if not (
                record is not None
                and record.owner_id == owner_id
                and record.recovery_epoch is None
                and record.lease_current
            ):
                await self._fence_owned_key(owner_id, key)
                continue
            if record.state == "cleanup_pending":
                continue
            if record.state not in _ACTIVE_STATES or not await self.update(record):
                await self._fence_owned_key(owner_id, key)
        redis = await self._get_coordination()
        if redis is None or owner_id not in self._local_handlers:
            return
        # Ready is advertised only for a listener that serves. No listener
        # entry means it is shutting down (never restarted from here); a
        # dead one is started again and advertises itself once it serves.
        listener = self._listener_tasks.get(owner_id)
        if listener is None:
            return
        if listener.done():
            _log_dead_owner_task(listener, owner_id, "listener")
            self._start_listener(owner_id)
            return
        ready = self._listener_ready_events.get(owner_id)
        if ready is None or not ready.is_set():
            return
        await self._publish_ready(redis, owner_id)

    async def _heartbeat(self, owner_id: str) -> None:
        while True:
            scheduled = time.monotonic() + _HEARTBEAT_INTERVAL_SECONDS
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
            try:
                lag = time.monotonic() - scheduled
                if lag >= 1.0:
                    logger.warning("[ComputerUseOwner] Heartbeat scheduling lag_ms=%d", round(lag * 1000))
                await self._heartbeat_once(owner_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                # One failed beat (a Redis error, say) never ends lease
                # renewal or listener supervision: the next beat retries.
                logger.warning(
                    "[ComputerUseOwner] Owner heartbeat for %s failed; the next beat retries",
                    owner_id,
                    exc_info=True,
                )

    async def _publish_rpc_response(
        self,
        redis: Any,
        request: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> None:
        now = time.time()
        response = {
            "version": _RPC_ENVELOPE_VERSION,
            "kind": "owner_response",
            "request_id": str(request["request_id"]),
            "owner_id": str(request["owner_id"]),
            "owner_boot_id": str(request["owner_boot_id"]),
            "generation": int(request["generation"]),
            "issued_at": now,
            "expires_at": now + _RPC_MESSAGE_TTL_SECONDS,
            "result": dict(result),
        }
        encoded = self._encode_signed_rpc(response)
        await redis.set(
            self._rpc_result_key(str(request["request_id"])),
            encoded,
            ex=_RPC_MESSAGE_TTL_SECONDS,
        )
        response_queue = self._response_queue(str(request["request_id"]))
        await redis.rpush(response_queue, encoded)
        await redis.expire(response_queue, _RPC_MESSAGE_TTL_SECONDS)

    async def _recover_processing_queue(
        self,
        redis: Any,
        *,
        pending_queue: str,
        processing_queue: str,
    ) -> None:
        processing_count = int(await redis.llen(processing_queue))
        if processing_count > _RPC_RECOVERY_MAX_REQUESTS:
            raise RuntimeError(
                "computer_use_owner_rpc_recovery_backlog_exceeded:"
                f"{processing_count}>{_RPC_RECOVERY_MAX_REQUESTS}"
            )
        for _ in range(processing_count):
            recovered = await redis.lmove(
                processing_queue,
                pending_queue,
                "LEFT",
                "RIGHT",
            )
            if recovered is None:
                break

    async def _listen(self, owner_id: str, ready: asyncio.Event) -> None:
        redis = await self._get_coordination()
        if redis is None:
            raise RuntimeError("computer_use_owner_redis_unavailable")
        pending_queue = self._owner_queue(owner_id)
        processing_queue = self._owner_processing_queue(owner_id)
        await self._recover_processing_queue(
            redis,
            pending_queue=pending_queue,
            processing_queue=processing_queue,
        )
        await self._publish_ready(redis, owner_id)
        ready.set()
        # Ordinary requests keep strict queue (FIFO) order on one worker, as
        # before. A cancel/end never waits behind them: the listener keeps
        # dequeuing while a long forwarded action (up to 300 s hold/sequence)
        # runs, and each stop is served at once on its own task, so it signals
        # its session the moment it arrives. Envelope signature, replay claim
        # and processing-queue recovery are unchanged per request.
        # The ordered worker is supervised: if it ever exits, the listener
        # logs why and starts a new one on the same in-memory queue.
        ordered: asyncio.Queue[Any] = asyncio.Queue()

        def start_ordered_worker() -> asyncio.Task[None]:
            return asyncio.create_task(
                self._serve_ordered_owner_requests(
                    redis,
                    owner_id,
                    ordered,
                    processing_queue=processing_queue,
                ),
                name=f"computer-use-owner-rpc:{owner_id}",
            )

        worker = start_ordered_worker()
        stops: set[asyncio.Task[None]] = set()
        retry_delay = _LISTENER_RETRY_INITIAL_SECONDS
        try:
            while True:
                if worker.done():
                    _log_dead_ordered_worker(worker, owner_id)
                    worker = start_ordered_worker()
                try:
                    raw = await redis.brpoplpush(
                        pending_queue,
                        processing_queue,
                        timeout=1,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # A Redis error (reset, failover, timeout) never ends the
                    # listener: log it and retry with backoff; redis-py
                    # reconnects the client on its next command.
                    logger.warning(
                        "[ComputerUseOwner] Owner RPC listener for %s: Redis dequeue failed (%s: %s); "
                        "retrying in %.2fs",
                        owner_id,
                        type(exc).__name__,
                        exc,
                        retry_delay,
                    )
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(retry_delay * 2, _LISTENER_RETRY_MAX_SECONDS)
                    continue
                retry_delay = _LISTENER_RETRY_INITIAL_SECONDS
                if raw is None:
                    continue
                if worker.done():
                    _log_dead_ordered_worker(worker, owner_id)
                    worker = start_ordered_worker()
                # Only a signature-verified cancel/end addressed to this owner
                # takes the out-of-band path; anything else (garbage,
                # unsigned, forged, misaddressed) goes to the ordered worker,
                # which drops it. The classifier never raises.
                if not self._is_session_end_rpc(raw, owner_id):
                    ordered.put_nowait(raw)
                    continue
                task = asyncio.create_task(
                    self._serve_owner_request(
                        redis,
                        owner_id,
                        raw,
                        processing_queue=processing_queue,
                    ),
                    name=f"computer-use-owner-rpc-stop:{owner_id}",
                )
                stops.add(task)
                task.add_done_callback(stops.discard)
                task.add_done_callback(_log_owner_rpc_task_failure)
        except asyncio.CancelledError:
            raise
        finally:
            # Listener shutdown cancels its in-flight requests, as the inline
            # handler call was cancelled before (the authority cleans up).
            # Requests still queued here stay in the Redis processing queue and
            # are recovered in order by the next listener.
            pending_tasks = (worker, *tuple(stops))
            for task in pending_tasks:
                task.cancel()
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            await redis.delete(self._owner_ready_key(owner_id))

    def _is_session_end_rpc(self, raw: Any, owner_id: str) -> bool:
        """True only for a signature-verified cancel/end request to this owner.

        Classifies before the request is served, so it trusts nothing that has
        not passed signature verification and never raises: any doubt means
        "not a stop" and the ordered path (which drops it) takes the message.
        """
        try:
            request = self._decode_signed_rpc(raw)
            if (
                request is None
                or request.get("kind") != "owner_request"
                or request.get("owner_id") != owner_id
            ):
                return False
            payload = request.get("payload")
            return isinstance(payload, Mapping) and str(payload.get("action") or "") in _SESSION_END_ACTION_NAMES
        except Exception:
            logger.warning("[ComputerUseOwner] Owner RPC stop classification failed; served in order", exc_info=True)
            return False

    async def _serve_ordered_owner_requests(
        self,
        redis: Any,
        owner_id: str,
        ordered: asyncio.Queue[Any],
        *,
        processing_queue: str,
    ) -> None:
        while True:
            raw = await ordered.get()
            try:
                await self._serve_owner_request(
                    redis,
                    owner_id,
                    raw,
                    processing_queue=processing_queue,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                # One bad request never ends ordered service for the rest.
                logger.exception("[ComputerUseOwner] Owner RPC ordered request failed; the worker continues")

    async def _serve_owner_request(
        self,
        redis: Any,
        owner_id: str,
        raw: Any,
        *,
        processing_queue: str,
    ) -> None:
        try:
            request = self._decode_signed_rpc(raw)
            if not (
                request is not None
                and request.get("kind") == "owner_request"
                and request.get("owner_id") == owner_id
                and float(request.get("expires_at", 0) or 0) > time.time()
            ):
                return
            request_id = str(request.get("request_id") or "")
            if not request_id:
                return
            cached = await redis.get(self._rpc_result_key(request_id))
            if cached:
                response_queue = self._response_queue(request_id)
                await redis.rpush(response_queue, cached)
                await redis.expire(response_queue, _RPC_MESSAGE_TTL_SECONDS)
                return
            context = dict(request.get("context") or {})
            record = await self.lookup(
                str(context.get("user_id") or ""),
                str(context.get("session_id") or ""),
            )
            if record is None:
                return
            reconciled = rpc_results.reconcile_verified_tombstone_rpc_result(request, record)
            if reconciled is not None:
                await self._publish_rpc_response(redis, request, reconciled)
                return
            request_payload = request.get("payload")
            request_action = (
                str(request_payload.get("action") or "")
                if isinstance(request_payload, Mapping)
                else ""
            )
            admitted = await self.admit_execution(
                record.user_id,
                record.kait_session_id,
                owner_id=owner_id,
                owner_boot_id=str(request.get("owner_boot_id") or ""),
                generation=int(request.get("generation", -1)),
                allow_cleanup_pending=request_action in _SESSION_END_ACTION_NAMES,
            )
            if admitted is None:
                await self._fence_owned_key(
                    owner_id,
                    self._key_tuple(record.user_id, record.kait_session_id),
                )
                return
            claimed = await redis.set(
                self._rpc_replay_key(request_id),
                "processing",
                ex=_RPC_MESSAGE_TTL_SECONDS,
                nx=True,
            )
            if not claimed:
                await self._publish_rpc_response(
                    redis,
                    request,
                    rpc_results.rpc_outcome_unknown_result(
                        request,
                        cause="owner_rpc_result_missing_after_dispatch",
                    ),
                )
                return
            handler = self._local_handlers.get(owner_id)
            if handler is None:
                return
            context["_computer_use_owner_forwarded"] = True
            try:
                result = await handler(
                    dict(request.get("payload") or {}),
                    context=context,
                )
            except Exception:
                logger.exception("[ComputerUseOwner] Owner RPC handler failed")
                result = rpc_results.rpc_outcome_unknown_result(
                    request,
                    cause="owner_rpc_handler_exception",
                )
            await self._publish_rpc_response(redis, request, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[ComputerUseOwner] Owner RPC failed")
        finally:
            try:
                await redis.lrem(processing_queue, 1, raw)
            except asyncio.CancelledError:
                raise
            except Exception:
                # The message stays in the processing queue; the next listener
                # recovers it and the replay guard answers it from its result.
                logger.warning(
                    "[ComputerUseOwner] Owner RPC processing-queue cleanup failed for %s",
                    owner_id,
                    exc_info=True,
                )


def _dead_task_cause(task: asyncio.Future[Any]) -> str:
    if task.cancelled():
        return "cancelled"
    error = task.exception()
    return f"{type(error).__name__}: {error}" if error is not None else "returned"


def _log_dead_ordered_worker(worker: asyncio.Task[None], owner_id: str) -> None:
    logger.error(
        "[ComputerUseOwner] Owner RPC ordered worker for %s exited (%s); restarting it",
        owner_id,
        _dead_task_cause(worker),
    )


def _log_dead_owner_task(task: asyncio.Future[Any], owner_id: str, what: str) -> None:
    logger.error(
        "[ComputerUseOwner] Owner RPC %s for %s exited (%s); restarting it",
        what,
        owner_id,
        _dead_task_cause(task),
    )


def _log_owner_rpc_task_failure(task: asyncio.Future[Any]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "[ComputerUseOwner] Owner RPC stop request failed",
            exc_info=(type(error), error, error.__traceback__),
        )


def _log_background_failure(task: asyncio.Future[Any], *, label: str = "termination") -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "[ComputerUseOwner] Background Computer Use %s failed",
            label,
            exc_info=(type(error), error, error.__traceback__),
        )


_registry = ComputerUseOwnerRegistry()


def get_computer_use_owner_registry() -> ComputerUseOwnerRegistry:
    return _registry


async def shutdown_computer_use_owner_runtime() -> None:
    await _registry.aclose()


async def terminate_all_computer_use_sessions(
    *,
    reason: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Owner kill entry point for runtime control (emergency stop).

    Every user, or one user for the account emergency stop. New sessions in
    that scope are fenced for ``_OWNER_KILL_START_FENCE_SECONDS``.
    """
    return await _registry.terminate_all_sessions(
        reason=reason,
        user_id=user_id,
        start_fence_seconds=_OWNER_KILL_START_FENCE_SECONDS,
    )


async def end_computer_use_sessions_for_hidden_connector(*, user_id: str) -> dict[str, Any] | None:
    """The owner saved a config that hides computer_use: end their sessions now.

    Hidden, the tool cannot receive a stop from the model, so the sessions end
    here instead of waiting for idle end. No restart fence: the saved policy
    already refuses a start. The request waits a bounded time; the termination
    keeps running to the end in the background (kept alive, its error logged,
    even if this caller goes away). Returns None if still running.
    """
    call = _keep_in_background(
        asyncio.ensure_future(
            _registry.terminate_all_sessions(reason="connector_config_hidden", user_id=str(user_id))
        )
    )
    done, _pending = await asyncio.wait({call}, timeout=_CONFIG_HIDE_TERMINATE_WAIT_SECONDS)
    if call not in done:
        return None
    return call.result()


__all__ = [
    "ComputerUseOwnerRegistry",
    "SessionOwnershipRecord",
    "await_owner_step",
    "end_computer_use_sessions_for_hidden_connector",
    "get_computer_use_owner_registry",
    "keep_in_background",
    "normalize_computer_use_startup_outcome",
    "shutdown_computer_use_owner_runtime",
    "stop_forward_bound_seconds",
    "stop_redis_step_seconds",
    "terminate_all_computer_use_sessions",
]
