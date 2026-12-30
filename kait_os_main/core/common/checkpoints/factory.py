"""Checkpoint store factory."""

from __future__ import annotations

import logging

from kait_os_main.core.common.enums import CheckpointNamespace
from kait_os_main.core.config import Config

from .db_store import SQLAlchemyCheckpointStore
from .memory_store import InMemoryCheckpointStore
from .namespaced_store import NamespacedCheckpointStore
from .protocols import CheckpointStore
from .redis_store import RedisCheckpointStore

logger = logging.getLogger(__name__)

_VALID_KINDS = {"auto", "memory", "db", "redis"}


def _normalize_kind(kind: str | None) -> str:
    value = (kind or Config.CHECKPOINT_STORE or "auto").strip().lower()
    if value not in _VALID_KINDS:
        raise ValueError(f"[CheckpointStore] Unknown store kind: {value}")
    return value


def _build_store(kind: str, db=None) -> CheckpointStore:
    if kind == "memory":
        return InMemoryCheckpointStore.get_instance()

    ttl_seconds = int(getattr(Config, "CHECKPOINT_TTL_HOURS", 24)) * 3600

    if kind == "db":
        if db is None:
            raise ValueError("[CheckpointStore] DB store requires a database session")
        return SQLAlchemyCheckpointStore(db=db)

    if kind == "redis":
        return RedisCheckpointStore(Config.REDIS_URL, ttl_seconds=ttl_seconds)

    # auto
    if db is not None:
        return SQLAlchemyCheckpointStore(db=db)

    return InMemoryCheckpointStore.get_instance()


def get_checkpoint_store(
    db=None,
    *,
    kind: str | None = None,
    namespace: str | None = None,
) -> CheckpointStore | NamespacedCheckpointStore:
    resolved_kind = _normalize_kind(kind)
    store = _build_store(resolved_kind, db=db)
    if namespace:
        return NamespacedCheckpointStore(store, namespace)
    return store


def get_graph_checkpoint_store(db=None, *, kind: str | None = None) -> NamespacedCheckpointStore:
    store = get_checkpoint_store(db=db, kind=kind, namespace=CheckpointNamespace.GRAPH.value)
    if not isinstance(store, NamespacedCheckpointStore):
        raise TypeError("[CheckpointStore] Graph checkpoint store must be namespaced")
    return store


def get_recursion_checkpoint_store(db=None, *, kind: str | None = None) -> NamespacedCheckpointStore:
    store = get_checkpoint_store(db=db, kind=kind, namespace=CheckpointNamespace.RECURSION.value)
    if not isinstance(store, NamespacedCheckpointStore):
        raise TypeError("[CheckpointStore] Recursion checkpoint store must be namespaced")
    return store
