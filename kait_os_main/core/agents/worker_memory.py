"""Scoped Corpus memory for subagent workers (Claude Code ``memory:`` parity).

Claude Code gives a subagent a private memory directory (user / project /
local scope). KAIT's memory is the caller AI's Corpus, so a worker's memory
is a *namespace* of that Corpus, owned and authorized by the caller:

    user      /memory/agents/<agent_type>/user
    project   /memory/agents/<agent_type>/project/<project-root digest>
    local     /memory/agents/<agent_type>/local/<project-root digest>

Scopes are SIBLINGS, never nested: a user-scoped worker cannot see the
project/local namespaces of the same agent type.

The namespace is recorded in the frozen worker contract. It grants nothing:
the worker reaches the ``corpus`` tool only when its tool narrowing admits it
(the Owner's ``tools`` decision). When it does, the Corpus handler confines
EVERY call (list, search, read, write, patch, move, delete, projection,
audit, bulk, id-based access) to the namespace through ``WorkerMemoryScope``.
No AI, processor, ticket or identity is created.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

# Local constants on purpose: this module must import cleanly next to an
# older loaded core.agents.contracts / worker_contract (hot-reload skew), so it
# depends on no symbol those modules may lack. Worker contract validation
# enforces the same vocabulary independently.
AGENT_MEMORY_SCOPES: Final[tuple[str, ...]] = ("user", "project", "local")
SUBAGENT_WORKER_PIPELINE_KEY: Final[str] = "subagent_worker"
WORKER_MEMORY_NAMESPACE_ROOT: Final[str] = "/memory/agents"

MEMORY_SCOPE_DENIED_CODE: Final[str] = "subagent_memory_scope_denied"

# Argument keys that carry a VFS path (single value, {path: ...} object, or a
# list of either) and keys that carry an imprint id. Anything else that names
# a target must be one of these for the Corpus handler to act on it.
PATH_ARG_KEYS: Final[tuple[str, ...]] = (
    "path",
    "source_path",
    "current_path",
    "vfs_path",
    "file_path",
    "new_path",
    "target_path",
    "destination_path",
    "path_prefix",
    "parent_path",
)
PATH_LIST_KEYS: Final[tuple[str, ...]] = ("paths", "targets", "items")
ID_ARG_KEYS: Final[tuple[str, ...]] = ("imprint_id", "id", "target_id", "source_id", "parent_id", "new_parent_id")
ID_LIST_KEYS: Final[tuple[str, ...]] = ("ids", "imprint_ids")
# Actions whose target defaults to "everything" when no path is given: the
# namespace becomes the default prefix instead.
PREFIX_DEFAULT_ACTIONS: Final[frozenset[str]] = frozenset({"corpus_list", "corpus_search", "corpus_audit"})


class WorkerMemoryScopeError(ValueError):
    def __init__(self, message: str, *, error_code: str = MEMORY_SCOPE_DENIED_CODE, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.details = details


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def normalize_vfs_path(raw: Any) -> str:
    """The Corpus owner's canonical VFS normalization (posixpath.normpath), no second normalizer."""
    from kait_os_main.core.corpus.utils.vfs_paths import normalize_vfs_path as canonical

    return canonical(str(raw or "").strip().strip("`\"' "))


VFS_ROOT_KINDS: Final[frozenset[str]] = frozenset({"knowledge", "memory", "other"})


def canonical_target_path(raw: Any, *, kind: Any) -> str:
    """The exact path the Corpus handler will act on for ``raw`` under ``kind``.

    Mirrors ``_parse_vfs_target_path``: a leading root kind wins, otherwise
    the action's ``kind`` (default knowledge) is prepended. The ACL judges
    THIS path, never a rootless spelling.
    """
    normalized = normalize_vfs_path(raw)
    parts = [part for part in normalized.strip("/").split("/") if part]
    if not parts:
        return "/"
    if parts[0].lower() in VFS_ROOT_KINDS:
        return "/" + "/".join([parts[0].lower(), *parts[1:]])
    kind_text = str(kind or "").strip().lower()
    root = kind_text if kind_text in VFS_ROOT_KINDS else "knowledge"
    return "/" + "/".join([root, *parts])


def resolve_worker_memory_namespace(
    *,
    agent_type: str,
    scope: str,
    project_root: str | None,
) -> dict[str, Any]:
    """Build the contract's memory record; project/local need a trusted project root."""
    scope_text = str(scope or "").strip().lower()
    if scope_text not in AGENT_MEMORY_SCOPES:
        raise WorkerMemoryScopeError(f"unsupported memory scope {scope!r}", error_code="subagent_memory_scope_invalid")
    name = str(agent_type or "").strip()
    if not name:
        raise WorkerMemoryScopeError("memory requires the agent type name", error_code="subagent_memory_scope_invalid")
    base = f"{WORKER_MEMORY_NAMESPACE_ROOT}/{name}"
    if scope_text == "user":
        namespace = f"{base}/user"
    else:
        if not project_root:
            raise WorkerMemoryScopeError(
                f"memory: {scope_text} requires a trusted workspace root on the calling turn",
                error_code="subagent_memory_project_root_unavailable",
            )
        namespace = f"{base}/{scope_text}/{_digest(normalize_vfs_path(project_root).lower())}"
    return {"scope": scope_text, "namespace": namespace, "agent_type": name}


class WorkerMemoryScope:
    """Namespace ACL evaluated by the Corpus handler before any action runs."""

    def __init__(self, namespace: str, *, worker_id: str, agent_type: str, scope: str) -> None:
        self.namespace = normalize_vfs_path(namespace)
        self.worker_id = worker_id
        self.agent_type = agent_type
        self.scope = scope

    def admits_path(self, raw_path: Any, *, kind: Any = None) -> bool:
        """True only when the handler's canonical final path lies inside the namespace."""
        path = canonical_target_path(raw_path, kind=kind)
        return path == self.namespace or path.startswith(self.namespace + "/")

    def _deny(self, key: str, value: Any) -> WorkerMemoryScopeError:
        return WorkerMemoryScopeError(
            f"'{key}' targets a Corpus location outside this worker's memory namespace {self.namespace}",
            details={"key": key, "value": str(value)[:200], "namespace": self.namespace, "worker_id": self.worker_id},
        )

    def _check_path_value(self, key: str, value: Any) -> None:
        if value is None:
            return
        if isinstance(value, Mapping):
            nested = value.get("path") or value.get("value")
            if nested is not None:
                self._check_path_value(key, nested)
            for inner_key in PATH_ARG_KEYS:
                if inner_key in value and inner_key != "path":
                    self._check_path_value(f"{key}.{inner_key}", value.get(inner_key))
            for inner_key in ID_ARG_KEYS:
                if inner_key in value:
                    self._pending_ids.append((f"{key}.{inner_key}", value.get(inner_key)))
            return
        if isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                self._check_path_value(f"{key}[{index}]", item)
            return
        text = str(value).strip().strip("`\"' ")
        if not text:
            return
        if not self.admits_path(text, kind=self._active_kind):
            raise self._deny(key, text)

    async def enforce(
        self,
        *,
        action: str,
        args: Mapping[str, Any],
        resolve_imprint_path: Any,
    ) -> dict[str, Any]:
        """Return args confined to the namespace or raise ``WorkerMemoryScopeError``.

        ``resolve_imprint_path(imprint_id: UUID) -> str | None`` maps an id to
        its VFS path in the active processor (None = unknown -> denied).
        """
        self._pending_ids: list[tuple[str, Any]] = []
        confined = dict(args or {})
        # The action's kind decides how a rootless path is rooted (handler rule).
        # A namespace under /memory can only ever admit memory (or all) targets.
        self._active_kind = str(confined.get("kind") or confined.get("imprint_type") or "").strip().lower() or None
        if self._active_kind and self._active_kind not in {"memory", "all"}:
            raise WorkerMemoryScopeError(
                f"kind={self._active_kind!r} targets a Corpus root outside this worker's memory namespace {self.namespace}",
                details={"key": "kind", "value": self._active_kind, "namespace": self.namespace, "worker_id": self.worker_id},
            )
        for key in PATH_ARG_KEYS:
            if key in confined:
                self._check_path_value(key, confined.get(key))
        for key in PATH_LIST_KEYS:
            if key in confined:
                self._check_path_value(key, confined.get(key))
        search_options = confined.get("search")
        if isinstance(search_options, Mapping):
            for key in ("path_prefix", "path"):
                if key in search_options:
                    self._check_path_value(f"search.{key}", search_options.get(key))
        for key in ID_ARG_KEYS:
            if key in confined:
                self._pending_ids.append((key, confined.get(key)))
        for key in ID_LIST_KEYS:
            if key in confined:
                for index, item in enumerate(confined.get(key) or []):
                    self._pending_ids.append((f"{key}[{index}]", item))
        for key, raw_id in self._pending_ids:
            if raw_id in (None, ""):
                continue
            try:
                imprint_id = UUID(str(raw_id))
            except (TypeError, ValueError):
                raise self._deny(key, raw_id)
            path = await resolve_imprint_path(imprint_id)
            if not path or not self.admits_path(path, kind="memory"):
                raise self._deny(key, raw_id)
        if action in PREFIX_DEFAULT_ACTIONS:
            has_prefix = bool(confined.get("path_prefix")) or (
                isinstance(search_options, Mapping) and bool(search_options.get("path_prefix"))
            )
            has_path = any(confined.get(key) for key in PATH_ARG_KEYS if key != "path_prefix")
            if not has_prefix and not has_path:
                confined["path_prefix"] = self.namespace
                if isinstance(search_options, Mapping):
                    confined["search"] = {**dict(search_options), "path_prefix": self.namespace}
        elif not any(confined.get(key) for key in PATH_ARG_KEYS + PATH_LIST_KEYS + ID_ARG_KEYS + ID_LIST_KEYS):
            # A mutation/read with no target at all would fall to the handler's
            # own defaults (whole corpus); refuse under a scope.
            raise WorkerMemoryScopeError(
                f"{action} under a worker memory scope requires an explicit target inside {self.namespace}",
                details={"namespace": self.namespace, "worker_id": self.worker_id},
            )
        return confined

    def describe(self) -> dict[str, Any]:
        return {"namespace": self.namespace, "scope": self.scope, "agent_type": self.agent_type, "worker_id": self.worker_id}


def worker_memory_scope_from_context(context: Mapping[str, Any] | None) -> WorkerMemoryScope | None:
    """The scope a handler must enforce, from the server-owned worker contract in context."""
    if not isinstance(context, Mapping):
        return None
    payload = context.get(SUBAGENT_WORKER_PIPELINE_KEY)
    if payload is None:
        return None
    from kait_os_main.core.agents.worker_contract import SubagentWorkerContract

    contract = payload if isinstance(payload, SubagentWorkerContract) else SubagentWorkerContract.model_validate(payload)
    memory = getattr(contract, "memory", None)
    if not memory:
        return None
    return WorkerMemoryScope(
        str(memory.get("namespace") or ""),
        worker_id=contract.worker_id,
        agent_type=str(memory.get("agent_type") or contract.agent_type),
        scope=str(memory.get("scope") or ""),
    )


def render_worker_memory_notice(memory: Mapping[str, Any]) -> str:
    namespace = str(memory.get("namespace") or "")
    return (
        f'<subagent_memory scope="{memory.get("scope")}" namespace="{namespace}">\n'
        f"Your persistent memory is the Corpus namespace {namespace}. Read it before relying on prior "
        f"knowledge and write durable facts there with the corpus tool (paths under {namespace}/). "
        "Corpus locations outside this namespace are not accessible to you.\n"
        "</subagent_memory>"
    )


__all__ = [
    "MEMORY_SCOPE_DENIED_CODE",
    "WorkerMemoryScope",
    "WorkerMemoryScopeError",
    "canonical_target_path",
    "normalize_vfs_path",
    "render_worker_memory_notice",
    "resolve_worker_memory_namespace",
    "worker_memory_scope_from_context",
]
