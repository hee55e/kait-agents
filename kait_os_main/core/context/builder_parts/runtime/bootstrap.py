"""ContextBuilder bootstrap/loading responsibilities."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.config import config
from kait_os_main.core.context.dispatch import ManifestFilterDispatcher
from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.parallel_executor import ParallelFilterExecutor
from kait_os_main.core.runtime.service_ports import ensure_system_context_filters
from kait_os_main.core.system.path_provider import get_package_root
from kait_os_main.crud.ai import crud_context_filter
from kait_os_main.schemas.filter_manifest import FilterManifest

logger = logging.getLogger("kait_os_main.core.context.builder")


class ContextBuilderBootstrapMixin:
    @staticmethod
    def _normalize_registry_manifest(filter_type: str, manifest: dict[str, object] | None) -> tuple[dict[str, Any], list[str]]:
        raw_manifest = dict(manifest or {})
        if "filter_type" not in raw_manifest:
            raw_manifest["filter_type"] = filter_type

        warnings: list[str] = []
        try:
            manifest_model = FilterManifest.model_validate(raw_manifest)
        except Exception as exc:
            warnings.append(f"invalid manifest for filter '{filter_type}': {exc}")
            return raw_manifest, warnings

        normalized_manifest = {
            **raw_manifest,
            **manifest_model.model_dump(mode="python", exclude_none=True),
        }

        if raw_manifest.get("runtime_contract") is None:
            warnings.append(
                f"filter '{filter_type}' does not declare runtime_contract explicitly; bootstrap defaults are being applied"
            )

        raw_dependencies = raw_manifest.get("dependencies")
        if raw_dependencies is not None:
            normalized_dependencies = list(manifest_model.dependencies)
            raw_dependency_tokens: list[str] = []
            if isinstance(raw_dependencies, str):
                raw_dependency_tokens = [raw_dependencies.strip()] if raw_dependencies.strip() else []
            elif isinstance(raw_dependencies, (list, tuple, set)):
                raw_dependency_tokens = [str(dep).strip() for dep in raw_dependencies if str(dep).strip()]
            if raw_dependency_tokens != normalized_dependencies:
                warnings.append(
                    f"filter '{filter_type}' dependencies were normalized at bootstrap: raw={raw_dependency_tokens} normalized={normalized_dependencies}"
                )

        if filter_type in manifest_model.dependencies:
            warnings.append(f"filter '{filter_type}' declares self dependency in manifest")

        if manifest_model.output_type not in {
            "system_prompt_parts",
            "history_parts",
            "pre_input_context_parts",
            "user_prompt_parts",
            "late_context_parts",
        }:
            warnings.append(
                f"filter '{filter_type}' declares non-standard output_type '{manifest_model.output_type}'"
            )

        return normalized_manifest, warnings

    @staticmethod
    def _collect_filter_class_runtime_warnings(
        filter_type: str,
        manifest: dict[str, Any] | None,
        filter_class: object,
    ) -> list[str]:
        warnings: list[str] = []
        if not isinstance(filter_class, type):
            return warnings

        manifest_data = manifest or {}
        filter_variant = str(manifest_data.get("filter_variant") or "").strip().lower()
        is_plugin = bool(manifest_data.get("is_plugin") or manifest_data.get("_is_plugin"))
        manifest_path = str(
            manifest_data.get("manifest_path")
            or manifest_data.get("_manifest_path")
            or manifest_data.get("entry_point")
            or "<unknown>"
        )

        if not is_plugin and filter_variant in {"base", "custom"} and not issubclass(filter_class, BaseContextFilter):
            warnings.append(
                f"filter '{filter_type}' is loaded from '{manifest_path}' but does not inherit BaseContextFilter"
            )

        class_filter_type = getattr(filter_class, "filter_type", None)
        if (
            isinstance(class_filter_type, str)
            and class_filter_type.strip()
            and class_filter_type != "unknown"
            and class_filter_type != filter_type
        ):
            warnings.append(
                f"filter '{filter_type}' class-level filter_type mismatch: class={class_filter_type} manifest={filter_type}"
            )

        return warnings

    @staticmethod
    def _extend_runtime_warning_buffer(buffer: list[str], warnings: list[str]) -> None:
        for warning in warnings:
            if warning in buffer:
                continue
            buffer.append(warning)
            logger.warning("[ContextBuilder] %s", warning)

    def _load_registry_filter_classes(self, registry) -> int:
        """Load executable classes for every discovered manifest-backed filter."""
        loaded_count = 0
        for filter_type in list(self.available_filters):
            filter_class = registry.get(filter_type)
            if not filter_class:
                logger.warning("No filter class registered for '%s'. Skipping load.", filter_type)
                continue

            self.filter_classes[filter_type] = filter_class
            self._extend_runtime_warning_buffer(
                self.filter_runtime_warnings,
                self._collect_filter_class_runtime_warnings(
                    filter_type,
                    self.available_filters.get(filter_type),
                    filter_class,
                ),
            )
            loaded_count += 1
            logger.debug("Successfully loaded and registered filter class: %s", filter_type)
        return loaded_count

    async def initialize(self, db_session):
        """데이터베이스에서 필터 목록을 읽어 동적으로 필터 클래스를 로드합니다."""
        logger.info("[ContextBuilder] Initializing manifest-based filter discovery...")

        self.filter_classes = {}
        self.available_filters = {}
        self.filter_runtime_warnings: list[str] = []

        from kait_os_main.core.context.filters.registry import FilterRegistry

        project_root = get_package_root()
        registry = FilterRegistry.get_instance()

        custom_paths_value = getattr(config, "CUSTOM_FILTERS_PATHS", "")
        if custom_paths_value:
            for path_str in custom_paths_value.split(","):
                path_str = path_str.strip()
                if not path_str:
                    continue
                candidate = Path(path_str).expanduser()
                if not candidate.is_absolute():
                    candidate = (project_root / candidate).resolve()
                if candidate.exists():
                    registry.add_plugin_path(candidate, discover=True)
                else:
                    logger.warning("[ContextBuilder] Filter plugin path not found, skipping: %s", candidate)

        self.available_filters = {}
        for filter_type in registry.list_types():
            manifest = registry.get_manifest(filter_type) or {}
            normalized_manifest, manifest_warnings = self._normalize_registry_manifest(filter_type, manifest)
            self.available_filters[filter_type] = normalized_manifest
            self._extend_runtime_warning_buffer(self.filter_runtime_warnings, manifest_warnings)

        logger.info(
            "[ContextBuilder] Discovered %d available filters from registry manifests.",
            len(self.available_filters),
        )

        try:
            from kait_os_main.db_models.database import IS_SQLITE

            if IS_SQLITE and self.available_filters:
                seed_result = await ensure_system_context_filters(
                    db_session,
                    available_filters=self.available_filters,
                )
                if seed_result.get("created"):
                    logger.info(
                        "[ContextBuilder] Seeded system context filters into SQLite: created=%s skipped=%s",
                        seed_result.get("created"),
                        seed_result.get("skipped"),
                    )
        except Exception as exc:
            logger.warning("[ContextBuilder] Auto-seeding system filters skipped: %s", exc)

        db_filters = await crud_context_filter.list_filters(db_session)

        for db_filter in db_filters:
            filter_type = db_filter.filter_type
            if filter_type not in self.available_filters:
                logger.warning("No manifest found for filter type '%s'. Skipping load.", filter_type)
        loaded_count = self._load_registry_filter_classes(registry)

        logger.info("[ContextBuilder] Manifest-based filters loaded: %d/%d", loaded_count, len(self.available_filters))

        sandbox_count = await self._load_sandbox_filters(db_session)
        logger.info("[ContextBuilder] Sandbox filters loaded: %d", sandbox_count)
        if self.filter_runtime_warnings:
            logger.warning(
                "[ContextBuilder] Runtime contract bootstrap warnings detected: %d",
                len(self.filter_runtime_warnings),
            )
        else:
            logger.info("[ContextBuilder] Runtime contract bootstrap warnings: none")

        self.parallel_executor = ParallelFilterExecutor(
            filter_classes=self.filter_classes,
            filter_manifests=self.available_filters,
        )
        logger.info("[ContextBuilder] Parallel executor initialized")

        self.manifest_dispatcher = ManifestFilterDispatcher(
            available_filters=self.available_filters,
            filter_classes=self.filter_classes,
        )
        logger.info("[ContextBuilder] Initialization complete. Total filters: %d", len(self.filter_classes))

    async def _load_sandbox_filters(self, db_session) -> int:
        """
        샌드박스 필터 로딩 (File storage + Database)

        Returns:
            int: 로드된 필터 개수
        """
        from kait_os_main.core.context.filters.sandbox import SandboxContextFilter

        loaded_count = 0

        try:
            all_filters = await crud_context_filter.list_filters(db_session)
            sandbox_filters_db = [
                f for f in all_filters if f.filter_type.startswith("sandbox_") or f.filter_type.startswith("custom_")
            ]

            logger.info(
                "[ContextBuilder] Found %d sandbox/custom filters in database (total filters: %d)",
                len(sandbox_filters_db),
                len(all_filters),
            )

            for db_filter in sandbox_filters_db:
                logger.info(
                    "[ContextBuilder] Loading sandbox filter: %s (ID: %s)",
                    db_filter.filter_type,
                    db_filter.filter_id,
                )
                try:
                    filter_type = db_filter.filter_type

                    filter_config = db_filter.config or {}
                    if "implementation" not in filter_config:
                        logger.warning("Sandbox filter '%s' has no implementation in config", filter_type)
                        continue

                    filter_definition = {
                        "filter_type": filter_type,
                        "implementation": filter_config["implementation"],
                        "timeout_seconds": filter_config.get("timeout_seconds", 5),
                        "allowed_modules": filter_config.get("allowed_modules", ["json", "datetime"]),
                        "max_memory_mb": filter_config.get("max_memory_mb", 128),
                    }

                    def make_sandbox_filter(definition=filter_definition):
                        def factory(db):
                            return SandboxContextFilter(db, definition)

                        return factory

                    self.filter_classes[filter_type] = make_sandbox_filter()
                    loaded_count += 1

                    sandbox_manifest, sandbox_warnings = self._normalize_registry_manifest(
                        filter_type,
                        {
                            "filter_type": filter_type,
                            "output_type": "system_prompt_parts",
                            "name": f"Sandbox Filter: {filter_type}",
                            "class_name": "SandboxContextFilter",
                            "entry_point": "dynamic",
                            "apply_signature": {
                                "type": "custom",
                                "params": [
                                    "session_id",
                                    "user_id",
                                    "ai_instance_id",
                                    "perception_config",
                                    "pipeline_state",
                                    "attachments_current",
                                ],
                                "param_mappings": {"perception_config": "perception_config_dict"},
                            },
                            "source": "database",
                        },
                    )
                    self.available_filters[filter_type] = sandbox_manifest
                    self._extend_runtime_warning_buffer(self.filter_runtime_warnings, sandbox_warnings)
                    if self.manifest_dispatcher:
                        self.manifest_dispatcher.invalidate_manifest_cache(filter_type)

                    logger.debug("Loaded sandbox filter from DB: %s", filter_type)

                except Exception as e:
                    logger.error("Failed to load sandbox filter '%s' from DB: %s", db_filter.filter_type, e)
                    continue

        except Exception as e:
            logger.error("Failed to query sandbox filters from DB: %s", e)

        logger.info("[ContextBuilder] Loaded %d sandbox filters from database", loaded_count)
        return loaded_count

    async def _map_filter_ids_to_types(self, db_session, filter_ids: list[UUID], user_id: UUID | None) -> list[str]:
        """
        필터 UUID를 filter_type 이름으로 매핑

        Args:
            db_session: The database session for this operation.
            filter_ids: 필터 UUID 리스트 (프론트엔드에서 선택)
            user_id: 사용자 ID

        Returns:
            filter_type 이름 리스트
        """
        _ = user_id
        filter_types = []

        filter_objs = await crud_context_filter.get_filters_bulk(db_session, filter_ids)
        id_to_obj = {filter_obj.filter_id: filter_obj for filter_obj in filter_objs}

        for filter_id in filter_ids:
            filter_obj = id_to_obj.get(filter_id)
            if not filter_obj:
                logger.warning("Filter %s not found in database", filter_id)
                continue

            filter_type = filter_obj.filter_type
            filter_types.append(filter_type)
            logger.debug("Mapped filter %s to type: %s", filter_obj.filter_id, filter_type)

            if filter_type.startswith("sandbox_") or filter_type.startswith("custom_"):
                if filter_type not in self.filter_classes:
                    logger.info("🔄 Dynamically loading sandbox filter: %s", filter_type)
                    try:
                        from kait_os_main.core.context.filters.sandbox.sandbox_filter import SandboxContextFilter

                        def make_sandbox_filter(captured_filter_type, captured_filter_obj):
                            """Factory with proper closure capture"""

                            class DynamicSandboxFilter(SandboxContextFilter):
                                def __init__(self, db_session):
                                    filter_definition = {
                                        "filter_type": captured_filter_type,
                                        "implementation": captured_filter_obj.config.get("implementation", {}),
                                        "timeout_seconds": captured_filter_obj.config.get("timeout_seconds", 5),
                                        "allowed_modules": captured_filter_obj.config.get("allowed_modules", []),
                                        "max_memory_mb": captured_filter_obj.config.get("max_memory_mb", 128),
                                    }
                                    super().__init__(db_session, filter_definition)

                            return DynamicSandboxFilter

                        factory = make_sandbox_filter(filter_type, filter_obj)
                        self.filter_classes[filter_type] = factory
                        sandbox_manifest, sandbox_warnings = self._normalize_registry_manifest(
                            filter_type,
                            {
                                "filter_type": filter_type,
                                "output_type": "system_prompt_parts",
                                "name": f"Sandbox Filter: {filter_type}",
                                "class_name": "SandboxContextFilter",
                                "entry_point": "dynamic",
                                "apply_signature": {
                                    "type": "custom",
                                    "params": [
                                        "session_id",
                                        "user_id",
                                        "ai_instance_id",
                                        "perception_config",
                                        "pipeline_state",
                                        "attachments_current",
                                    ],
                                    "param_mappings": {"perception_config": "perception_config_dict"},
                                },
                                "source": "database_dynamic",
                            },
                        )
                        self.available_filters[filter_type] = sandbox_manifest
                        self._extend_runtime_warning_buffer(self.filter_runtime_warnings, sandbox_warnings)
                        if self.manifest_dispatcher:
                            self.manifest_dispatcher.invalidate_manifest_cache(filter_type)

                        logger.info("✅ Successfully loaded sandbox filter: %s", filter_type)

                    except Exception as e:
                        logger.error("Failed to dynamically load sandbox filter '%s': %s", filter_type, e)
                        continue

        loaded_ids = {filter_obj.filter_id for filter_obj in filter_objs}
        missing_ids = set(filter_ids) - loaded_ids
        if missing_ids:
            logger.warning("Filters not found in database: %s", missing_ids)

        return filter_types
