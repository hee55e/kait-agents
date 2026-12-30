"""Checkpoint stores and factory."""

from kait_os_main.core.common.enums import CheckpointNamespace
from .factory import (
    get_checkpoint_store,
    get_graph_checkpoint_store,
    get_recursion_checkpoint_store,
)
from .lifecycle import close_checkpoint_store
from .memory_store import InMemoryCheckpointStore
from .namespaced_store import NamespacedCheckpointStore
from .protocols import CheckpointRecord, CheckpointStore

__all__ = [
    "CheckpointRecord",
    "CheckpointStore",
    "CheckpointNamespace",
    "InMemoryCheckpointStore",
    "close_checkpoint_store",
    "NamespacedCheckpointStore",
    "get_checkpoint_store",
    "get_graph_checkpoint_store",
    "get_recursion_checkpoint_store",
]
