from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.registry_base import RegistryBase

from ..node_types import resolve_node_type
from .base import NodeExecutor

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class NodeTypeRegistrySnapshotCore:
    """Strict request-scoped immutable node executor mapping."""

    def __init__(
        self,
        *,
        registry: dict[str, type[NodeExecutor]],
        type_map: dict[str, NodeExecutor],
        type_aliases: dict[str, str],
        executor_instances: dict[str, NodeExecutor],
        version: int,
    ) -> None:
        self.version = version
        self.created_at = time.time()
        self._registry = dict(registry)
        self._type_map = dict(type_map)
        self._type_aliases = dict(type_aliases)
        self._executor_instances = dict(executor_instances)

    def _resolve_type_key(self, node_type: str) -> str:
        return self._type_aliases.get(node_type, node_type)

    def _iter_unique_executors(self) -> list[NodeExecutor]:
        return list({id(executor): executor for executor in self._type_map.values()}.values())

    def can_handle(self, node_data: dict[str, Any]) -> bool:
        resolved = resolve_node_type(node_data)
        node_type = resolved.value if resolved else str(node_data.get("type", "") or "")
        return bool(node_type and node_type in self._type_map)

    def get(self, node_type: str, *, create_instance: bool = True) -> NodeExecutor | type[NodeExecutor] | None:
        if create_instance and node_type in self._type_map:
            return self._type_map[node_type]

        canonical = self._resolve_type_key(node_type)
        executor_class = self._registry.get(canonical)
        if executor_class is None:
            return None
        if not create_instance:
            return executor_class

        executor = self._executor_instances.get(canonical)
        if executor is not None:
            return executor

        try:
            return executor_class()
        except Exception as exc:
            logger.error(
                "[NodeTypeRegistrySnapshot] Failed to instantiate '%s': %s",
                canonical,
                exc,
            )
            return None

    def get_executor(self, node_data: dict[str, Any]) -> NodeExecutor | None:
        resolved = resolve_node_type(node_data)
        node_type = resolved.value if resolved else str(node_data.get("type", "") or "")

        executor = self.get(node_type) if node_type else None
        if executor is not None and isinstance(executor, NodeExecutor):
            return executor
        return None

    async def execute_node(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        executor = self.get_executor(node_data)
        if executor is None:
            node_type = node_data.get("type", "unknown")
            raise ValueError(f"No executor registered for node '{node_id}' (type={node_type})")

        async for event in executor.execute(
            node_id=node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
            **kwargs,
        ):
            yield event

    def list_types(self) -> list[str]:
        return list(self._registry.keys())


class NodeTypeRegistryCore(RegistryBase[type[NodeExecutor]]):
    """Strict node executor registry without legacy compat behavior."""

    _instance: ClassVar["NodeTypeRegistryCore | None"] = None
    _snapshot_class: ClassVar[type[NodeTypeRegistrySnapshotCore]] = NodeTypeRegistrySnapshotCore

    _base_class: ClassVar[type] = NodeExecutor
    _manifest_required_keys: ClassVar[set[str]] = {"node_type", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "node_type"

    def __init__(self) -> None:
        if hasattr(self, "_type_map"):
            return
        super().__init__()
        self._type_map: dict[str, NodeExecutor] = {}
        self._type_aliases: dict[str, str] = {}
        self._executor_instances: dict[str, NodeExecutor] = {}
        self._executor_classes: set[type[NodeExecutor]] = set()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent]

    def _create_instance(self, cls: type[NodeExecutor], manifest: dict[str, Any]) -> NodeExecutor:
        return cls()

    def _initialize(self) -> None:
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return

            self.register_manifest_executors()
            self._initialized = True

            logger.info(
                "[NodeTypeRegistry] Initialized with %d executor classes and %d handled types",
                len(self._registry),
                len(self._type_map),
            )

    def _reset_state_for_refresh(self) -> None:
        super()._reset_state_for_refresh()
        self._type_map.clear()
        self._type_aliases.clear()
        self._executor_instances.clear()
        self._executor_classes.clear()

    @classmethod
    def get_initialized_instance(cls):
        return cls.get_instance()

    def _normalize_handled_types(self, handled_types: Any) -> list[str]:
        normalized: list[str] = []
        if not handled_types:
            return normalized

        raw_values: list[str] = []
        for node_type in handled_types:
            if isinstance(node_type, NodeType):
                raw_values.append(node_type.value)
            else:
                raw_values.append(str(node_type))

        for value in sorted(set(raw_values)):
            if value:
                normalized.append(value)
        return normalized

    def _iter_unique_executors(self) -> list[NodeExecutor]:
        with self._registry_lock:
            return list({id(executor): executor for executor in self._type_map.values()}.values())

    def _index_executor(self, canonical_type: str, executor: NodeExecutor) -> None:
        self._executor_instances[canonical_type] = executor
        self._type_map[canonical_type] = executor
        self._type_aliases[canonical_type] = canonical_type
        self._executor_classes.add(executor.__class__)

        handled_types = self._normalize_handled_types(getattr(executor, "HANDLED_TYPES", None))
        for handled_type in handled_types:
            self._type_map[handled_type] = executor
            self._type_aliases[handled_type] = canonical_type
            logger.debug(
                "[NodeTypeRegistry] Registered %s -> %s",
                handled_type,
                executor.__class__.__name__,
            )

    def _register_executor_class(
        self,
        node_type: str,
        executor_class: type[NodeExecutor],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = False,
    ) -> None:
        try:
            super().register(node_type, executor_class, manifest=manifest, override=override)
        except ValueError:
            return

        executor = self._executor_instances.get(node_type)
        if executor is None or not isinstance(executor, executor_class):
            try:
                executor = executor_class()
            except Exception as exc:
                logger.error(
                    "[NodeTypeRegistry] Failed to instantiate executor class %s for type %s: %s",
                    executor_class.__name__,
                    node_type,
                    exc,
                )
                return
        self._index_executor(node_type, executor)

    def register_manifest_executors(self) -> None:
        self._discover_from_manifests()

    def register(
        self,
        name: str,
        type_class: type[NodeExecutor],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        self._register_executor_class(
            name,
            type_class,
            manifest=manifest,
            override=override,
        )

    def _resolve_type_key(self, node_type: str) -> str:
        if node_type in self._type_aliases:
            return self._type_aliases[node_type]
        return node_type

    def can_handle(self, node_data: dict[str, Any]) -> bool:
        resolved = resolve_node_type(node_data)
        node_type = resolved.value if resolved else str(node_data.get("type", "") or "")
        with self._registry_lock:
            return bool(node_type and node_type in self._type_map)

    def get(self, node_type: str, *, create_instance: bool = True) -> NodeExecutor | type[NodeExecutor] | None:
        with self._registry_lock:
            if create_instance and node_type in self._type_map:
                return self._type_map[node_type]
            canonical = self._resolve_type_key(node_type)
            executor_class = self._registry.get(canonical)

        if executor_class is None:
            return None

        if not create_instance:
            return executor_class

        with self._registry_lock:
            if canonical in self._executor_instances:
                return self._executor_instances[canonical]

        try:
            executor = executor_class()
        except Exception as exc:
            logger.error(
                "[NodeTypeRegistry] Failed to instantiate '%s': %s",
                canonical,
                exc,
            )
            return None

        with self._registry_lock:
            self._index_executor(canonical, executor)
            return executor

    def get_executor(self, node_data: dict[str, Any]) -> NodeExecutor | None:
        resolved = resolve_node_type(node_data)
        node_type = resolved.value if resolved else str(node_data.get("type", "") or "")

        executor = self.get(node_type) if node_type else None
        if executor is not None and isinstance(executor, NodeExecutor):
            return executor
        return None

    async def execute_node(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        executor = self.get_executor(node_data)
        if executor is None:
            node_type = node_data.get("type", "unknown")
            raise ValueError(f"No executor registered for node '{node_id}' (type={node_type})")

        async for event in executor.execute(
            node_id=node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
            **kwargs,
        ):
            yield event

    def list_types(self) -> list[str]:
        with self._registry_lock:
            return list(self._registry.keys())

    def list_executors(self) -> list[str]:
        with self._registry_lock:
            class_names = {executor.__class__.__name__ for executor in self._type_map.values()}
        return sorted(class_names)

    def list_handled_types(self) -> set[str]:
        with self._registry_lock:
            return set(self._type_map.keys())

    def describe_all(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        with self._registry_lock:
            executors = list({id(exec_): exec_ for exec_ in self._type_map.values()}.values())
            for executor in executors:
                class_name = executor.__class__.__name__
                handled = self._normalize_handled_types(getattr(executor, "HANDLED_TYPES", None))
                result[class_name] = {
                    "class_name": class_name,
                    "module": executor.__class__.__module__,
                    "handled_types": handled,
                }
        return result

    def __len__(self) -> int:
        with self._registry_lock:
            return len(self._registry)

    def __contains__(self, node_type: str) -> bool:
        with self._registry_lock:
            return node_type in self._type_map

    def create_snapshot(self) -> NodeTypeRegistrySnapshotCore:
        with self._registry_lock:
            snapshot_class = self._snapshot_class
            return snapshot_class(
                registry=self._registry,
                type_map=self._type_map,
                type_aliases=self._type_aliases,
                executor_instances=self._executor_instances,
                version=self.get_version(),
            )
