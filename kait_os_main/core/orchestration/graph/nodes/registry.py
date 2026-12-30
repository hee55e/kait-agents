"""NodeTypeRegistry public facade.

Core stays strict/canonical, while the facade preserves a small backward-compatible
registration seam for legacy callsites/tests that still pass an executor instance.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from .base import NodeExecutor
from .registry_core import NodeTypeRegistryCore, NodeTypeRegistrySnapshotCore

logger = logging.getLogger(__name__)


NodeTypeRegistrySnapshot = NodeTypeRegistrySnapshotCore


class NodeTypeRegistry(NodeTypeRegistryCore):
    """Public node registry facade with compat registration seam."""

    _instance: ClassVar["NodeTypeRegistry | None"] = None

    def register(
        self,
        name: str | NodeExecutor,
        type_class: type[NodeExecutor] | None = None,
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        if isinstance(name, NodeExecutor) and type_class is None:
            executor = name
            handled_types = self._normalize_handled_types(getattr(executor, "HANDLED_TYPES", None))
            if not handled_types:
                raise ValueError(
                    f"Executor instance {executor.__class__.__name__} must declare HANDLED_TYPES for compat register()"
                )
            canonical_type = handled_types[0]
            with self._registry_lock:
                super(NodeTypeRegistryCore, self).register(
                    canonical_type,
                    executor.__class__,
                    manifest=manifest,
                    override=override,
                )
                self._index_executor(canonical_type, executor)
                self._bump_registry_version(reason=f"compat_register:{canonical_type}")
            logger.debug(
                "[NodeTypeRegistry] Compat-registered executor instance %s for %s",
                executor.__class__.__name__,
                canonical_type,
            )
            return

        if not isinstance(name, str) or type_class is None:
            raise TypeError("register() expects (name, type_class) or (executor_instance)")

        super().register(name, type_class, manifest=manifest, override=override)


__all__ = ["NodeTypeRegistry", "NodeTypeRegistrySnapshot"]
