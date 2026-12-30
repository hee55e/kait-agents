"""Process-local FIFO command lane for exact-owner browser commands.

The public ``browser`` tool command is the atomic causal range: one ``open`` may
discover, create, wait, navigate, observe state and attach evidence, and ``close``
plus background registration live inside the same dispatcher call. Serializing
that range with a generic PostgreSQL/advisory tool lock held by an arbitrary
graph worker is the wrong owner: the worker holds a DB connection while queueing,
and the lock cannot see the runtime the command eventually binds to.

This module is the owner-side serialization instead. It reuses the existing
``BrowserRuntimeStateStore`` mutation lane (FIFO tail futures, cancel baton,
``hold_until`` late-task hold) rather than introducing a second mutex, and keys
tickets by the canonical browser control lane so different physical runtimes and
different isolated workspaces stay parallel.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from uuid import uuid4

from kait_os_main.contracts.browser.compatibility import (
    build_browser_use_ephemeral_reuse_signature,
)
from kait_os_main.services.browser.runtime_state import (
    BrowserRuntimeMutationLaneLease,
    get_browser_runtime_state_store,
)

logger = logging.getLogger(__name__)

# Bump when the owner command lane identity or ticket contract changes.
BROWSER_COMMAND_LANE_CONTRACT_VERSION = 1

# Command tickets and the authority's per-operation mutation lane share one
# store. The namespace keeps the two key spaces disjoint so a command holding its
# ticket can never block the inner authority lease it is about to take.
_COMMAND_LANE_NAMESPACE = "browser_command"

# Aliases that name a browser *runtime session*. ``viewport_id`` is deliberately
# excluded: it is raw visible-surface identity and is handled as a barrier.
_BROWSER_RUNTIME_SESSION_KEYS = (
    "session_id",
    "browser_session_id",
    "surface_session_id",
)
_BROWSER_REQUEST_KEYS = (
    "tool_call_id",
    "execution_id",
    "request_id",
    "trace_id",
)
_BROWSER_ISOLATED_RUNTIME_SELECTORS = frozenset(
    {
        "isolated",
        "ephemeral",
        "existing_session",
        "managed_persistent",
        "remote_cdp",
        "remote_proxy",
    }
)
_VISIBLE_RUNTIME_ID_PREFIXES = ("chromium_browser:", "electron_browser:", "electron-browser:")

# Implicit-session actions that must share the one physical visible browser lane
# rather than getting a per-request lane. ``close``/``stop`` are included because
# an implicit close resolves the caller's active runtime inside the dispatcher and
# must not start tearing a runtime down beside an in-flight command.
_IMPLICIT_VISIBLE_LANE_ACTIONS = frozenset({"open", "start", "navigate", "close", "stop"})
_IMPLICIT_ISOLATED_CAPABLE_ACTIONS = frozenset({"open", "start"})

# ``discover`` only enumerates the registry, and a background handle status read
# resolves the owner-local operation registry. Neither touches the runtime, so
# neither may be held behind an active command on that runtime.
_LANE_BYPASS_ACTIONS = frozenset({"discover"})


def _normalize_scalar(value: object, *, max_len: int = 120) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    sanitized = raw.replace("|", "_").replace("\n", " ").replace("\r", " ")
    return sanitized[:max_len] if len(sanitized) > max_len else sanitized


def _first_normalized_value(
    mapping: Mapping[str, object] | None,
    keys: tuple[str, ...],
) -> str | None:
    if not isinstance(mapping, Mapping):
        return None
    for key in keys:
        value = _normalize_scalar(mapping.get(key))
        if value is not None:
            return value
    return None


def _resolve_action(args: Mapping[str, object] | None) -> str:
    if not isinstance(args, Mapping):
        return ""
    raw_action = args.get("action")
    if raw_action is None:
        return ""
    return str(raw_action).strip().lower()


def normalize_browser_runtime_lane_session_id(value: str) -> str:
    """Collapse surface/browser alias prefixes onto the exact runtime session id."""

    normalized = value
    while normalized.startswith("surface:"):
        normalized = normalized[len("surface:") :]
    if normalized.startswith("browser:"):
        normalized = normalized[len("browser:") :]
    return normalized


def is_visible_browser_runtime_id(value: str) -> bool:
    """True for the authoritative visible-runtime control-plane id form.

    ``ViewportSessionManager`` derives a visible session's backend id as
    ``chromium_browser:<viewport_fragment>:<scope_digest>``, so that form (and its
    ``browser:`` / ``surface:browser:`` aliases) is recognisable without I/O.

    A raw ``viewport_id`` cannot be classified by this pure string predicate. The
    command actor resolves that alias owner-locally and exact-scope before enqueue:
    mapped isolated runtimes use their exact session lane, mapped visible runtimes
    use the shared visible lane, and an unresolved alias takes the conservative
    visible barrier so it cannot overtake a concurrently publishing visible open.
    """

    return value.startswith(_VISIBLE_RUNTIME_ID_PREFIXES)


def canonical_browser_runtime_alias(value: object) -> str | None:
    """Collapse one explicit target alias onto its canonical runtime id."""

    normalized = _normalize_scalar(value)
    if normalized is None:
        return None
    return normalize_browser_runtime_lane_session_id(normalized) or None


def _browser_runtime_aliases_conflict(left: str, right: str) -> bool:
    """Decide whether two canonical aliases provably name different runtimes.

    ``vp-1`` / ``browser:vp-1`` / ``surface:browser:vp-1`` collapse to one id and
    never conflict. A visible backend id and a raw viewport id are deliberately
    treated as undecidable rather than conflicting: they are usually the same
    physical surface, and only authoritative resolution can tell. The dispatcher's
    ``_assert_explicit_target_resolved_exactly`` remains the backstop for that case.
    """

    if left == right:
        return False
    left_visible = is_visible_browser_runtime_id(left)
    right_visible = is_visible_browser_runtime_id(right)
    if left_visible != right_visible:
        return False
    return True


def assert_browser_command_target_aliases_converge(
    *,
    session_id: object = None,
    browser_session_id: object = None,
    surface_session_id: object = None,
    viewport_id: object = None,
) -> None:
    """Fail a self-contradictory explicit target before it can enter a lane.

    The lane is chosen from the first explicit alias, so two aliases naming
    different runtimes would queue the command on one runtime while the dispatcher
    drove another. That must be rejected before enqueue, not after dispatch.
    """

    candidates = (
        ("session_id", canonical_browser_runtime_alias(session_id)),
        ("browser_session_id", canonical_browser_runtime_alias(browser_session_id)),
        ("surface_session_id", canonical_browser_runtime_alias(surface_session_id)),
        ("viewport_id", canonical_browser_runtime_alias(viewport_id)),
    )
    present = [(name, value) for name, value in candidates if value is not None]
    for index, (left_name, left_value) in enumerate(present):
        for right_name, right_value in present[index + 1 :]:
            if _browser_runtime_aliases_conflict(left_value, right_value):
                raise ValueError(
                    f"Conflicting browser request fields '{left_name}' and '{right_name}'"
                )


def _browser_open_uses_isolated_lane(args: Mapping[str, object] | None) -> bool:
    if not isinstance(args, Mapping):
        return False
    selector = _normalize_scalar(args.get("runtime") or args.get("runtime_mode"))
    if selector is not None:
        return selector.lower() in _BROWSER_ISOLATED_RUNTIME_SELECTORS
    return any(
        args.get(key) not in (None, False, "", {}, [])
        for key in ("profile", "isolated_profile", "cdp_url", "use_cloud", "stealth", "recording")
    )


def _implicit_isolated_launch_config(
    args: Mapping[str, object] | None,
) -> dict[str, object]:
    """Rebuild the launch-affecting slice the dispatcher's Browser-Use config carries.

    Mirrors ``dispatcher._build_browser_use_config`` for exactly the fields
    ``build_browser_use_ephemeral_reuse_signature`` reads, so the admission identity
    and the manager's creation identity cannot disagree. Pinned by
    ``test_browser_owner_command_actor_contract``.
    """

    mapping = args if isinstance(args, Mapping) else {}
    config: dict[str, object] = {
        "headed": bool(mapping.get("headed", False)),
        "use_cloud": bool(mapping.get("use_cloud", False)),
    }
    for key in ("profile", "isolated_profile", "cdp_url", "stealth", "recording"):
        value = mapping.get(key)
        if value:
            config[key] = value
    return config


def _implicit_isolated_creation_identity(
    args: Mapping[str, object] | None,
    context: Mapping[str, object] | None,
    *,
    owner_profile_id: str | None,
    bound_ai_id: str | None,
    browser_workspace_id: str | None,
) -> tuple[str, str]:
    """Match ``ViewportSessionManager._build_session_creation_lock_key`` exactly.

    The manager single-flights an implicit ephemeral Browser-Use creation only when
    the full ``(user, owner_profile, bound_ai, browser_workspace, reuse_signature)``
    identity matches, and otherwise gives the creation an independent lane. The
    admission lane must not be broader (grouping unrelated opens) or narrower
    (letting two identical opens create two runtimes), so it reproduces that rule.
    """

    workspace_id = _normalize_scalar(browser_workspace_id)
    if workspace_id is None:
        from kait_os_main.tools.handlers.browser.context import resolve_browser_workspace_id

        workspace_id = _normalize_scalar(resolve_browser_workspace_id(context))
    reuse_signature = build_browser_use_ephemeral_reuse_signature(
        _implicit_isolated_launch_config(args)
    )
    if workspace_id is None or reuse_signature is None:
        # No stable work-session namespace, or a launch shape the runtime never
        # reuses (persistent profile / existing CDP / cloud). The manager gives each
        # of these its own creation lane; grouping them under a shared synthetic key
        # would serialize unrelated opens and could cross-bind their runtimes.
        return "browser_use_independent", uuid4().hex
    digest = hashlib.sha1(
        json.dumps(
            (
                "browser_use_ephemeral",
                _normalize_scalar(owner_profile_id),
                _normalize_scalar(bound_ai_id),
                workspace_id,
                reuse_signature,
            ),
            separators=(",", ":"),
        ).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]
    return "browser_use_ephemeral", digest


def resolve_browser_command_lane_target(
    args: Mapping[str, object] | None,
    context: Mapping[str, object] | None,
    *,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    browser_workspace_id: str | None = None,
    resolved_viewport_runtime_id: str | None = None,
) -> tuple[str, str]:
    """Resolve the canonical browser control lane without collapsing independent runtimes.

    Explicit browser sessions serialize by exact runtime session id; ``session_id``,
    ``browser_session_id`` and ``surface_session_id`` aliases all normalize onto that
    one id. A ``viewport_id``-only target is visible-surface identity in the public
    contract, so it takes the shared visible lane as a barrier rather than a private
    lane it could hold while an implicit visible open runs beside it. An implicit
    isolated open serializes on the manager's own creation identity. Implicit
    visible/default opens share the one visible browser lane per user.
    """

    explicit_session_id = _first_normalized_value(args, _BROWSER_RUNTIME_SESSION_KEYS)
    if explicit_session_id is not None:
        runtime_session_id = normalize_browser_runtime_lane_session_id(explicit_session_id)
        if is_visible_browser_runtime_id(runtime_session_id):
            return "browser_visible", "shared"
        return "browser_session", runtime_session_id

    explicit_viewport_id = _first_normalized_value(args, ("viewport_id",))
    if explicit_viewport_id is not None:
        # ``viewport_id`` is raw surface identity: it may name a visible surface (the
        # manager hashes it into a visible backend session id) or an isolated runtime.
        # An owner-local authoritative lookup resolves which, so a valid isolated
        # runtime keeps its own lane and different isolated runtimes stay parallel.
        resolved_runtime_id = _normalize_scalar(resolved_viewport_runtime_id)
        if resolved_runtime_id is not None:
            runtime_session_id = normalize_browser_runtime_lane_session_id(resolved_runtime_id)
            if is_visible_browser_runtime_id(runtime_session_id):
                return "browser_visible", "shared"
            return "browser_session", runtime_session_id
        # Unresolved: it may be a visible surface that an implicit visible open is
        # publishing right now, so take only the conservative visible barrier. Never
        # both lanes - one admission lane per command keeps acquisition acyclic
        # against a session-addressed command that later binds a visible runtime.
        return "browser_visible", "shared"

    action = _resolve_action(args)
    if action in _IMPLICIT_ISOLATED_CAPABLE_ACTIONS and _browser_open_uses_isolated_lane(args):
        return _implicit_isolated_creation_identity(
            args,
            context,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            browser_workspace_id=browser_workspace_id,
        )
    if action in _IMPLICIT_VISIBLE_LANE_ACTIONS:
        # The browser handler normalizes session-less navigate(url) to a visible
        # open, and an implicit close selects the caller's active runtime inside
        # the dispatcher. Both must take the same physical lane before that
        # normalization/selection happens.
        return "browser_visible", "shared"

    return "browser_request", _first_normalized_value(context, _BROWSER_REQUEST_KEYS) or "unscoped"


def command_targets_viewport_alias_only(args: Mapping[str, object] | None) -> str | None:
    """Return the ``viewport_id`` when it is the command's only explicit target."""

    if _first_normalized_value(args, _BROWSER_RUNTIME_SESSION_KEYS) is not None:
        return None
    return _first_normalized_value(args, ("viewport_id",))


async def resolve_viewport_alias_runtime_id(
    service: object,
    *,
    scope: object,
    viewport_id: str | None,
) -> str | None:
    """Map a raw ``viewport_id`` onto its canonical browser session id, owner-locally.

    Read-only and exact-scope: same-user session sharing is explicitly disabled, so
    discovery is used purely to learn which physical runtime a surface id names and
    never as authorization. Any failure returns ``None``, which keeps the caller on
    the conservative visible barrier rather than guessing a lane.
    """

    requested = _normalize_scalar(viewport_id)
    if requested is None or service is None:
        return None
    discover = getattr(service, "discover_sessions", None)
    if not callable(discover):
        return None
    try:
        sessions = await discover(
            user_id=getattr(scope, "user_id", None),
            owner_profile_id=getattr(scope, "owner_profile_id", None),
            bound_ai_id=getattr(scope, "bound_ai_id", None),
            allow_same_user_session_sharing=False,
        )
    except Exception:
        logger.debug(
            "[BrowserCommandLane] Viewport alias resolution failed for %s", requested, exc_info=True
        )
        return None
    canonical_requested = normalize_browser_runtime_lane_session_id(requested)
    for session in sessions or ():
        if not isinstance(session, Mapping):
            continue
        for key in ("viewport_id", "browser_session_id", "surface_session_id", "session_id"):
            candidate = _normalize_scalar(session.get(key))
            if candidate is None:
                continue
            if normalize_browser_runtime_lane_session_id(candidate) != canonical_requested:
                continue
            resolved = _normalize_scalar(
                session.get("browser_session_id") or session.get("session_id") or session.get("viewport_id")
            )
            return resolved
    return None


def resolve_browser_command_user_scope(context: Mapping[str, object] | None) -> str:
    if not isinstance(context, Mapping):
        return "anonymous"
    for candidate in ("user_id", "userId", "uid"):
        value = _normalize_scalar(context.get(candidate))
        if value:
            return value
    return "anonymous"


@dataclass(frozen=True, slots=True)
class BrowserCommandLaneIdentity:
    """One canonical owner-side command lane."""

    kind: str
    target: str
    user_scope: str

    @property
    def key(self) -> str:
        return f"user={self.user_scope}|scope=browser|{self.kind}={self.target}"

    @property
    def lane_id(self) -> str:
        return f"{_COMMAND_LANE_NAMESPACE}:{self.kind}={self.target}"

    @property
    def scope_key(self) -> str:
        return f"user={self.user_scope}"


def _background_handle_requested(args: Mapping[str, object] | None) -> bool:
    if not isinstance(args, Mapping):
        return False
    if _normalize_scalar(args.get("browser_action_id")) is not None:
        return True
    request = args.get("request")
    if isinstance(request, Mapping) and _normalize_scalar(request.get("browser_action_id")) is not None:
        return True
    return False


def resolve_browser_command_lane(
    args: Mapping[str, object] | None,
    context: Mapping[str, object] | None,
    *,
    scope: object | None = None,
    resolved_viewport_runtime_id: str | None = None,
) -> BrowserCommandLaneIdentity | None:
    """Return the lane a public browser command must enter, or None to bypass.

    ``discover`` only reads the session registry and ``get_state(browser_action_id=...)``
    only reads the owner-local background operation registry. Holding either behind an
    active runtime command would make status inspection unusable exactly when a long
    command is running, so both bypass the runtime lane.

    ``scope`` is the already-resolved :class:`BrowserToolScope`. Passing it keeps the
    implicit-isolated admission identity byte-identical to the manager's creation
    identity instead of re-deriving owner/bound-AI/workspace from raw context.
    """

    action = _resolve_action(args)
    if action in _LANE_BYPASS_ACTIONS:
        return None
    if action == "get_state" and _background_handle_requested(args):
        return None
    user_scope = _normalize_scalar(getattr(scope, "user_id", None)) if scope is not None else None
    kind, target = resolve_browser_command_lane_target(
        args,
        context,
        owner_profile_id=getattr(scope, "owner_profile_id", None),
        bound_ai_id=getattr(scope, "bound_ai_id", None),
        browser_workspace_id=getattr(scope, "browser_workspace_id", None),
        resolved_viewport_runtime_id=resolved_viewport_runtime_id,
    )
    return BrowserCommandLaneIdentity(
        kind=kind,
        target=target,
        user_scope=user_scope or resolve_browser_command_user_scope(context),
    )


def resolve_browser_runtime_command_lane(
    runtime_session_id: str,
    *,
    user_scope: str,
) -> BrowserCommandLaneIdentity | None:
    """Resolve the canonical lane for a runtime id discovered during dispatch."""

    normalized = _normalize_scalar(runtime_session_id)
    if normalized is None:
        return None
    runtime_id = normalize_browser_runtime_lane_session_id(normalized)
    if not runtime_id:
        return None
    if is_visible_browser_runtime_id(runtime_id):
        return BrowserCommandLaneIdentity(kind="browser_visible", target="shared", user_scope=user_scope)
    return BrowserCommandLaneIdentity(kind="browser_session", target=runtime_id, user_scope=user_scope)


_DEFAULT_BROWSER_COMMAND_QUEUE_MAX_WAITERS = 32
_BROWSER_COMMAND_QUEUE_MAX_WAITERS_ENV = "KAIT_BROWSER_COMMAND_QUEUE_MAX_WAITERS"


def resolve_browser_command_queue_capacity() -> int:
    """Max commands that may be waiting on one lane before new ones are refused.

    An unbounded waiter list turns a stuck runtime into an unbounded backlog of held
    request slots. Configurable for operators; the default is generous enough that a
    healthy runtime never sees it.
    """

    raw_value = os.getenv(_BROWSER_COMMAND_QUEUE_MAX_WAITERS_ENV)
    if raw_value is None:
        return _DEFAULT_BROWSER_COMMAND_QUEUE_MAX_WAITERS
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return _DEFAULT_BROWSER_COMMAND_QUEUE_MAX_WAITERS
    return value if value > 0 else _DEFAULT_BROWSER_COMMAND_QUEUE_MAX_WAITERS


class BrowserCommandQueueRejected(RuntimeError):
    """A command was refused before it could start any browser side effect."""

    error_code = "browser_command_queue_rejected"
    phase = "queued"

    def __init__(self, message: str, *, lane_key: str, waited_seconds: float, queue_depth: int) -> None:
        super().__init__(message)
        self.lane_key = lane_key
        self.waited_seconds = waited_seconds
        self.queue_depth = queue_depth

    def to_payload(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "queue": {
                "lane": self.lane_key,
                "waited_seconds": round(self.waited_seconds, 6),
                "queue_depth": self.queue_depth,
                "capacity": resolve_browser_command_queue_capacity(),
            },
            "recovery": {
                "safe_retry": True,
                "hint": (
                    "The exact browser runtime owner is still busy with an earlier command. "
                    "No browser action was started; retry once the previous command finishes."
                ),
            },
        }


class BrowserCommandQueueTimeout(BrowserCommandQueueRejected):
    """The command's bounded queue deadline expired before admission."""

    error_code = "browser_command_queue_timeout"


class BrowserCommandQueueFull(BrowserCommandQueueRejected):
    """The lane already has its maximum number of waiters."""

    error_code = "browser_command_queue_full"


@dataclass
class _LaneWaitState:
    depth: int = 0
    oldest_waiter_started_at: float | None = None


@dataclass
class BrowserCommandLaneMetrics:
    """Compact owner-local lane diagnostics. Not a governance subsystem."""

    admitted: int = 0
    bypassed: int = 0
    reentrant: int = 0
    failed_wait: int = 0
    rejected_timeout: int = 0
    rejected_full: int = 0
    last: dict[str, object] = field(default_factory=dict)
    lanes: dict[str, _LaneWaitState] = field(default_factory=dict)

    def snapshot(self) -> dict[str, object]:
        now = time.monotonic()
        queue_depth = {
            lane_key: state.depth for lane_key, state in self.lanes.items() if state.depth > 0
        }
        oldest_wait_seconds = 0.0
        for state in self.lanes.values():
            if state.depth > 0 and state.oldest_waiter_started_at is not None:
                oldest_wait_seconds = max(oldest_wait_seconds, now - state.oldest_waiter_started_at)
        return {
            "contract_version": BROWSER_COMMAND_LANE_CONTRACT_VERSION,
            "admitted": self.admitted,
            "bypassed": self.bypassed,
            "reentrant": self.reentrant,
            "failed_wait": self.failed_wait,
            "rejected_timeout": self.rejected_timeout,
            "rejected_full": self.rejected_full,
            "queue_capacity": resolve_browser_command_queue_capacity(),
            "queue_depth": queue_depth,
            "oldest_waiter_seconds": round(oldest_wait_seconds, 6),
            "last": dict(self.last),
        }


_METRICS = BrowserCommandLaneMetrics()


def get_browser_command_lane_metrics() -> dict[str, object]:
    return _METRICS.snapshot()


def reset_browser_command_lane_metrics() -> None:
    _METRICS.admitted = 0
    _METRICS.bypassed = 0
    _METRICS.reentrant = 0
    _METRICS.failed_wait = 0
    _METRICS.rejected_timeout = 0
    _METRICS.rejected_full = 0
    _METRICS.last = {}
    _METRICS.lanes = {}


class BrowserCommandTicket:
    """One admitted browser command, holding every lane the command bound to.

    A command starts on the lane it can resolve from its arguments alone. An
    implicit open resolves its physical runtime only inside the dispatcher, so the
    ticket can additionally bind that runtime's canonical lane while still holding
    the provisional creation lane. Lane acquisition therefore always runs
    provisional-lane -> runtime-lane and never the reverse, so the upgrade cannot
    close a wait cycle.
    """

    __slots__ = (
        "identity",
        "_leases",
        "_lane_ids",
        "_user_scope",
        "_queued_at",
        "_admitted_at",
        "_closed",
        "_held_tasks",
    )

    def __init__(
        self,
        identity: BrowserCommandLaneIdentity,
        lease: BrowserRuntimeMutationLaneLease,
        *,
        queued_at: float,
        admitted_at: float,
    ) -> None:
        self.identity = identity
        self._leases: list[BrowserRuntimeMutationLaneLease] = [lease]
        self._lane_ids: set[str] = {identity.lane_id}
        self._user_scope = identity.user_scope
        self._queued_at = queued_at
        self._admitted_at = admitted_at
        self._closed = False
        self._held_tasks: set[asyncio.Task[object]] = set()

    @property
    def queue_wait_seconds(self) -> float:
        return max(0.0, self._admitted_at - self._queued_at)

    @property
    def admitted_at(self) -> float:
        return self._admitted_at

    @property
    def lane_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._lane_ids))

    async def bind_runtime(self, runtime_session_id: str | None) -> None:
        """Bind the physical runtime this command resolved to, if it is a new lane."""

        if self._closed or not runtime_session_id:
            return
        runtime_identity = resolve_browser_runtime_command_lane(
            runtime_session_id,
            user_scope=self._user_scope,
        )
        if runtime_identity is None or runtime_identity.lane_id in self._lane_ids:
            return
        store = get_browser_runtime_state_store()
        lease = await store.acquire_mutation_lane(runtime_identity.lane_id, runtime_identity.scope_key)
        self._lane_ids.add(runtime_identity.lane_id)
        self._leases.append(lease)
        # A lane bound after a background task was already attached must inherit
        # that task's hold, or the newly claimed runtime lane would open to
        # followers while the detached task is still driving it.
        for held_task in tuple(self._held_tasks):
            if not held_task.done():
                lease.hold_until(held_task)

    def hold_until(self, task: asyncio.Task[object]) -> None:
        """Keep every held lane closed until a detached background task is terminal.

        The task is remembered so any lane this command binds later also inherits
        the hold.
        """

        if task is None or task.done():
            return
        self._held_tasks.add(task)
        task.add_done_callback(self._held_tasks.discard)
        for lease in self._leases:
            lease.hold_until(task)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for lease in self._leases:
            lease.close()


_CURRENT_COMMAND_TICKET: ContextVar[BrowserCommandTicket | None] = ContextVar(
    "kait_browser_command_ticket",
    default=None,
)


def get_current_browser_command_ticket() -> BrowserCommandTicket | None:
    return _CURRENT_COMMAND_TICKET.get()


async def bind_current_browser_command_runtime(runtime_session_id: str | None) -> None:
    """Dispatcher seam: publish the runtime this command resolved to.

    No-op when no ticket is held, so unit tests that call the dispatcher directly
    are unaffected.
    """

    ticket = _CURRENT_COMMAND_TICKET.get()
    if ticket is None:
        return
    await ticket.bind_runtime(runtime_session_id)


def attach_browser_command_background_task(task: asyncio.Task[object]) -> None:
    """Dispatcher seam: hold the command lane until a detached task is terminal.

    The public contract acks a long download/extract immediately, but the runtime
    is still being driven by the detached task. Releasing the lane at ack would let
    the next command on the same runtime run beside it.
    """

    ticket = _CURRENT_COMMAND_TICKET.get()
    if ticket is None or task is None:
        return
    ticket.hold_until(task)


def _release_orphan_lane_lease(
    task: asyncio.Future[BrowserRuntimeMutationLaneLease],
) -> None:
    """Close a lease nobody adopted, exactly once, without ever raising.

    Runs both inline and as a done-callback, so it must tolerate a task that is
    cancelled, failed, or already disposed.
    """

    try:
        if task.cancelled():
            return
        if task.exception() is not None:
            return
        lease = task.result()
    except BaseException:  # pragma: no cover - callback must never propagate
        return
    close = getattr(lease, "close", None)
    if not callable(close):
        return
    try:
        close()
    except BaseException:  # pragma: no cover - callback must never propagate
        logger.debug("[BrowserCommandLane] Failed to release an unadopted lane lease", exc_info=True)


async def _acquire_lane_lease(
    identity: BrowserCommandLaneIdentity,
    queue_deadline_seconds: float | None,
) -> BrowserRuntimeMutationLaneLease:
    """Acquire one lane lease, owning it until the caller adopts the return value.

    A lease that is produced but never adopted - because the caller was cancelled at
    the fast-path yield, or cancellation raced the acquisition - would hold the lane
    forever. Ownership is therefore explicit: every exit that does not return the
    lease disposes of it, either by cancelling the pending acquisition through the
    store's existing FIFO baton or by closing a lease that already materialized.
    """

    store = get_browser_runtime_state_store()
    if queue_deadline_seconds is None:
        return await store.acquire_mutation_lane(identity.lane_id, identity.scope_key)

    acquire_task = asyncio.ensure_future(
        store.acquire_mutation_lane(identity.lane_id, identity.scope_key)
    )
    adopted = False
    try:
        # An uncontended lane is claimed without suspending, so one loop turn settles
        # it. This must be checked before applying the deadline: a command whose inner
        # budget consumes most of the transport gets a very small (possibly zero)
        # queue deadline and must still be admitted immediately when nothing is ahead.
        await asyncio.sleep(0)
        if not acquire_task.done():
            # wait_for cancels the pending acquisition, which is exactly the
            # cancellation path the mutation lane already handles: the cancelled
            # waiter hands its gate to its predecessor's completion, so a follower
            # still cannot overtake the running holder.
            await asyncio.wait_for(acquire_task, timeout=max(0.0, queue_deadline_seconds))
        lease = acquire_task.result()
        adopted = True
        return lease
    finally:
        if not adopted:
            if acquire_task.done():
                _release_orphan_lane_lease(acquire_task)
            else:
                acquire_task.cancel()
                # If cancellation lost the race and the lease still materializes,
                # close it then; the callback also retrieves any exception so it is
                # never reported as unretrieved.
                acquire_task.add_done_callback(_release_orphan_lane_lease)


class _BrowserCommandLaneAdmission:
    """Async context manager yielding the admitted ticket (or None when bypassed)."""

    __slots__ = (
        "_identity",
        "_ticket",
        "_token",
        "_reentrant",
        "_started_at",
        "_queue_deadline_seconds",
    )

    def __init__(
        self,
        identity: BrowserCommandLaneIdentity | None,
        *,
        queue_deadline_seconds: float | None = None,
    ) -> None:
        self._identity = identity
        self._ticket: BrowserCommandTicket | None = None
        self._token: Token[BrowserCommandTicket | None] | None = None
        self._reentrant = False
        self._started_at = 0.0
        self._queue_deadline_seconds = queue_deadline_seconds

    async def __aenter__(self) -> BrowserCommandTicket | None:
        self._started_at = time.monotonic()
        if self._identity is None:
            _METRICS.bypassed += 1
            return None
        holder = _CURRENT_COMMAND_TICKET.get()
        if holder is not None:
            # A nested public browser command inside an already-admitted command
            # runs on the holder's ticket. Re-acquiring would self-deadlock on the
            # same FIFO tail, and acquiring a *different* lane while holding one
            # could close a wait cycle. The bounded consequence is that a nested
            # command targeting another runtime is not separately ordered; no
            # current caller nests public browser commands.
            _METRICS.reentrant += 1
            self._reentrant = True
            return holder

        identity = self._identity
        lane_state = _METRICS.lanes.setdefault(identity.key, _LaneWaitState())
        capacity = resolve_browser_command_queue_capacity()
        if lane_state.depth >= capacity:
            # Refuse before touching the FIFO tail: nothing is enqueued, so no baton
            # is owed and no browser side effect has started.
            _METRICS.rejected_full += 1
            raise BrowserCommandQueueFull(
                f"Browser command queue for this runtime is full ({lane_state.depth}/{capacity}).",
                lane_key=identity.key,
                waited_seconds=0.0,
                queue_depth=lane_state.depth,
            )
        lane_state.depth += 1
        if lane_state.oldest_waiter_started_at is None:
            lane_state.oldest_waiter_started_at = self._started_at
        try:
            lease = await _acquire_lane_lease(identity, self._queue_deadline_seconds)
        except asyncio.TimeoutError as exc:
            _METRICS.rejected_timeout += 1
            waited = time.monotonic() - self._started_at
            depth = lane_state.depth
            self._release_wait_state(identity)
            raise BrowserCommandQueueTimeout(
                "Browser command was not admitted to its runtime queue before the bounded "
                "queue deadline; no browser action was started.",
                lane_key=identity.key,
                waited_seconds=waited,
                queue_depth=depth,
            ) from exc
        except BaseException:
            _METRICS.failed_wait += 1
            self._release_wait_state(identity)
            raise
        self._release_wait_state(identity)
        admitted_at = time.monotonic()
        _METRICS.admitted += 1
        self._ticket = BrowserCommandTicket(
            identity,
            lease,
            queued_at=self._started_at,
            admitted_at=admitted_at,
        )
        self._token = _CURRENT_COMMAND_TICKET.set(self._ticket)
        return self._ticket

    @staticmethod
    def _release_wait_state(identity: BrowserCommandLaneIdentity) -> None:
        lane_state = _METRICS.lanes.get(identity.key)
        if lane_state is None:
            return
        lane_state.depth = max(0, lane_state.depth - 1)
        if lane_state.depth == 0:
            # Diagnostics must not accumulate one entry per runtime for the life of
            # the process; an idle lane has nothing left to report.
            _METRICS.lanes.pop(identity.key, None)
            return
        lane_state.oldest_waiter_started_at = time.monotonic()

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if self._reentrant or self._ticket is None:
            return False
        if self._token is not None:
            _CURRENT_COMMAND_TICKET.reset(self._token)
            self._token = None
        ticket = self._ticket
        completed_at = time.monotonic()
        _METRICS.last = {
            "lane": ticket.identity.key,
            "lanes_held": list(ticket.lane_keys),
            "queue_wait_seconds": round(ticket.queue_wait_seconds, 6),
            "service_seconds": round(max(0.0, completed_at - ticket.admitted_at), 6),
            "total_seconds": round(max(0.0, completed_at - self._started_at), 6),
            "failed": exc_type is not None,
        }
        logger.debug("[BrowserCommandLane] %s", _METRICS.last)
        ticket.close()
        self._ticket = None
        return False


def browser_command_lane(
    identity: BrowserCommandLaneIdentity | None,
    *,
    queue_deadline_seconds: float | None = None,
) -> _BrowserCommandLaneAdmission:
    """Enter the owner-side FIFO command lane for one public browser command.

    ``queue_deadline_seconds`` bounds the wait so a queued command fails closed with
    a structured public result before the caller's transport deadline. Omitting it
    (direct service-level use and tests) keeps the unbounded wait.
    """

    return _BrowserCommandLaneAdmission(identity, queue_deadline_seconds=queue_deadline_seconds)


__all__ = [
    "BROWSER_COMMAND_LANE_CONTRACT_VERSION",
    "BrowserCommandLaneIdentity",
    "BrowserCommandQueueFull",
    "BrowserCommandQueueRejected",
    "BrowserCommandQueueTimeout",
    "BrowserCommandTicket",
    "assert_browser_command_target_aliases_converge",
    "attach_browser_command_background_task",
    "canonical_browser_runtime_alias",
    "command_targets_viewport_alias_only",
    "resolve_viewport_alias_runtime_id",
    "bind_current_browser_command_runtime",
    "browser_command_lane",
    "get_browser_command_lane_metrics",
    "get_current_browser_command_ticket",
    "is_visible_browser_runtime_id",
    "normalize_browser_runtime_lane_session_id",
    "reset_browser_command_lane_metrics",
    "resolve_browser_command_lane",
    "resolve_browser_command_lane_target",
    "resolve_browser_command_queue_capacity",
    "resolve_browser_command_user_scope",
    "resolve_browser_runtime_command_lane",
]
