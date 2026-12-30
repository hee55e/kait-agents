"""Request transactions for one live recursion's previous completed image projections.

No bytes in configuration, checkpoints, pooled clients, or process-wide pins.
A shallow summary clone copies a weak handle, never the authority to use it.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import Lock
from weakref import ref

from kait_os_main.core.common.observability.cache_events import tag, uuid_text
from kait_os_main.core.context.user_prompt_boundary import InvocationTail

from .prompt_continuity import invocation_tail_size

# Independent of any upward override to the deployment's wire budget.
_MAX_HELD = 15 * 1024 * 1024
_MAX_ENTRIES = 128
_Key = tuple[bytes, int]  # scoped source; resize edge (>0) or lossless method (<=0)


class _Scope:
    def __init__(self, provider, user_id, session_id, execution_id, turn_id, processor_id, recursion_id):
        self.owner = ref(provider)
        self.user, self.session = uuid_text(user_id), uuid_text(session_id)
        self.execution, self.turn = uuid_text(execution_id), turn_id
        self.processor, self.loop = uuid_text(processor_id), tag("loop", recursion_id)
        self.model, self.account = provider.model, provider._resolve_account_id()
        self.lock = Lock()
        self.closed = False
        self.pending: WireImages | None = None
        self.domain = None
        self.iteration = -1
        self.held: dict[_Key, str] = {}

    def close(self):
        with self.lock:
            self.closed = True
            if self.pending is not None:
                self.pending._discard()
                self.pending = None
            self.held.clear()


@contextmanager
def recursion_scope(provider, **identity):
    scope = _Scope(provider, **identity)
    prior = getattr(provider, "_wire_image_scope", None)
    current = prior() if prior else None
    if current is not None and current.owner() is provider:
        current.close()
    handle = provider._wire_image_scope = ref(scope)
    try:
        yield
    finally:
        scope.close()
        if getattr(provider, "_wire_image_scope", None) is handle:
            del provider._wire_image_scope


class WireImages:
    """One WS send. Its object identity, not a user field, identifies a pending transaction."""

    def __init__(self, provider, *, read_only=False):
        self.read_only = read_only
        self._preview: dict[_Key, str] = {}
        # Capture the handle before to_thread; a late worker must not join a new loop.
        self._handle = getattr(provider, "_wire_image_scope", None)
        scope = self._handle() if self._handle else None
        self._lock = scope.lock if scope is not None else Lock()
        self._finished = self._enabled = False
        self._domain = None
        self._iteration = -1
        self._next: dict[_Key, str] = {}
        self._bytes = self.hits = 0
        self._publish = None

    def bind(self, provider, body, sources, *, account, attempt, clock):
        scope = self._handle() if self._handle else None
        if scope is None or scope.owner() is not provider or not sources or attempt != 1:
            return
        last = sources[-1]
        tail = getattr(last, "_invocation_tail", None)
        if not isinstance(tail, InvocationTail) or tail.attempt != 1 or not uuid_text(tail.receipt):
            return
        if (type(tail.iteration) is not int or tail.iteration < 0 or not scope.turn or not scope.loop
                or not scope.user or not scope.session or not scope.execution or not scope.processor
                or not account or account != scope.account or body.get("model") != scope.model
                or (tail.execution, tail.turn, tail.processor, tail.recursion) != (
                    scope.execution, scope.turn, scope.processor, scope.loop)):
            return
        from kait_os_main.tools.tool_context import get_tool_execution_context

        ctx = get_tool_execution_context() or {}
        if (uuid_text(ctx.get("user_id")) != scope.user or uuid_text(ctx.get("session_id")) != scope.session
                or uuid_text(ctx.get("execution_id")) != scope.execution or tag("loop", ctx.get("recursion_id")) != scope.loop
                or (ctx.get("processor_id") and uuid_text(ctx["processor_id"]) != scope.processor)
                or ("iteration" in ctx and ctx["iteration"] != tail.iteration)):
            return
        meta = getattr(last, "metadata", None)
        if (not isinstance(meta, dict) or meta.get("runtime_internal") is not True
                or getattr(last, "role", None) != "user" or not isinstance(tail.ledger, str)
                or getattr(last, "content", None) != [{"type": "text", "text": tail.ledger}]
                or not invocation_tail_size(body, tail, clock)):
            return
        with self._lock:
            if scope.closed or self._finished or tail.iteration <= scope.iteration:
                return
            if scope.pending is not None and tail.iteration <= scope.pending._iteration:
                return
            self._domain = (body["prompt_cache_key"], tail.graph_group, tail.branch)
            if self.read_only:
                # Same admission and encoder choices, without joining, replacing
                # or clearing a live transaction (even if the task is cancelled).
                self._enabled = True
                if scope.domain == self._domain and scope.iteration + 1 == tail.iteration:
                    self._preview = dict(scope.held)
                return
            if scope.pending is not None:
                scope.pending._discard()
            if scope.domain != self._domain or scope.iteration + 1 != tail.iteration:
                scope.held.clear()
            self._iteration = tail.iteration
            scope.pending = self
            self._enabled = True

    @property
    def enabled(self) -> bool:
        return self._enabled

    def lookup(self, fingerprint: bytes, transform: int) -> str | None:
        if self.read_only:
            return self._preview.get((fingerprint, transform))
        with self._lock:
            scope = self._handle() if self._enabled else None
            if scope is not None and scope.pending is self:
                candidate = scope.held.get((fingerprint, transform))
                if candidate is not None:
                    self.hits += 1
                return candidate
        return None

    def keep(self, fingerprint: bytes, transform: int, url: str, ceiling: int) -> None:
        if self.read_only:
            return
        with self._lock:
            if (self._enabled and len(self._next) < _MAX_ENTRIES
                    and self._bytes + len(url) <= min(_MAX_HELD, ceiling)):
                self._next[fingerprint, transform] = url
                self._bytes += len(url)

    def defer_pins(self, publish):
        if self.read_only:
            return
        with self._lock:
            if not self._finished and (not self._handle or self._enabled):
                self._publish = publish

    def _discard(self):
        # Caller holds the same lock on the worker and the async side.
        self._finished = True
        self._enabled = False
        self._publish = None
        self._preview = {}
        self._next = {}
        self._bytes = 0

    def finish(self, completed: bool) -> None:
        with self._lock:
            if self._finished:
                return
            scope = self._handle() if self._enabled else None
            if scope is not None and scope.pending is self:
                scope.pending = None
                if completed:
                    scope.held, scope.iteration, scope.domain = self._next, self._iteration, self._domain
            elif self._handle:
                completed = False
            publish = self._publish
            self._discard()
            if completed and publish is not None:
                publish()
