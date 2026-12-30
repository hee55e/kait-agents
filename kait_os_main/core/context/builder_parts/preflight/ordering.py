"""ContextBuilder filter-ordering and incremental-state responsibilities."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.schemas.context_keys import (
    CONTEXT_FILTER_ACTIVATION_TRACE,
    PIPELINE_STATE_RUN_CACHE,
)

logger = logging.getLogger("kait_os_main.core.context.builder")

if TYPE_CHECKING:
    from kait_os_main.schemas.cognitive_architecture import PerceptionConfig, ProcessorUnit


class ContextBuilderOrderingMixin:
    def _ensure_perception_config(self, processor: ProcessorUnit) -> PerceptionConfig:
        """Perception config 확인 및 기본값 설정"""
        from kait_os_main.schemas.cognitive_architecture import PerceptionConfig

        if not processor.perception_config:
            return PerceptionConfig(perception_pipeline_enabled=True)

        if isinstance(processor.perception_config, dict):
            return PerceptionConfig(**processor.perception_config)

        return processor.perception_config

    async def _determine_filter_order(
        self,
        db_session,
        processor: ProcessorUnit,
        perception_config: PerceptionConfig,
        user_id: UUID | None,
        pipeline_state: dict[str, Any] = None,
    ) -> list[str]:
        """
        필터 실행 순서 결정

        우선순위:
        1. ProcessorUnit.perception_pipeline (UUID 리스트) - 프론트엔드 컨텍스트 조립기
        2. DEFAULT_FILTER_ORDER (Fallback)
        """
        _ = perception_config

        activation_events: list[dict[str, Any]] = []
        filter_order = await self._resolve_initial_filter_order(
            db_session=db_session,
            processor=processor,
            user_id=user_id,
        )
        initial_source = self._resolve_initial_filter_order_source(processor)
        for order, filter_name in enumerate(filter_order, start=1):
            activation_events.append(
                {
                    "filter_name": filter_name,
                    "activation_kind": "initial_selection",
                    "reason": initial_source,
                    "source": (
                        "ProcessorUnit.perception_pipeline"
                        if initial_source == "perception_pipeline"
                        else "ContextBuilder.DEFAULT_FILTER_ORDER"
                    ),
                    "selection_order": order,
                }
            )


        filter_order = self._normalize_derived_filter_selection(
            filter_order=filter_order,
            activation_events=activation_events,
        )

        filter_order = self._apply_auto_activations(
            filter_order=filter_order,
            pipeline_state=pipeline_state,
            activation_events=activation_events,
        )

        filter_order = self._apply_processor_config_activations(
            filter_order=filter_order,
            processor=processor,
            activation_events=activation_events,
        )

        filter_order = self._apply_manifest_always_active(
            filter_order=filter_order,
            processor=processor,
            perception_config=perception_config,
            activation_events=activation_events,
        )

        # Subagent worker turns: the server-owned contract narrows the
        # perception order to the worker allow-list *before* any context is
        # assembled, so the parent's identity/Corpus/goal filters never run for
        # a fresh worker. Applied last so auto/config activations cannot re-add
        # an excluded filter.
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

        worker_contract = extract_worker_contract_from_pipeline_state(pipeline_state)
        if worker_contract is not None:
            from kait_os_main.core.agents.worker_adapter import resolve_worker_filter_order

            filter_order = resolve_worker_filter_order(
                filter_order,
                worker_contract,
                activation_events=activation_events,
            )

        unique_order = self._dedupe_filter_order(filter_order)
        self._store_filter_activation_trace(
            pipeline_state=pipeline_state,
            activation_events=activation_events,
            effective_filter_order=unique_order,
        )
        logger.debug("Filter execution order: %s", unique_order)
        return unique_order

    @staticmethod
    def _resolve_initial_filter_order_source(processor: ProcessorUnit) -> str:
        perception_pipeline = getattr(processor, "perception_pipeline", None)
        if isinstance(perception_pipeline, (list, tuple)) and len(perception_pipeline) > 0:
            return "perception_pipeline"
        return "default_filter_order"

    @staticmethod
    def _store_filter_activation_trace(
        *,
        pipeline_state: dict[str, Any] | None,
        activation_events: list[dict[str, Any]],
        effective_filter_order: list[str],
    ) -> None:
        if not isinstance(pipeline_state, dict):
            return
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
        run_cache[CONTEXT_FILTER_ACTIVATION_TRACE] = {
            "version": "v1",
            "owner": "ContextBuilderOrdering",
            "effective_filter_order": list(effective_filter_order),
            "events": [dict(event) for event in activation_events],
        }

    async def _resolve_initial_filter_order(
        self,
        *,
        db_session,
        processor: ProcessorUnit,
        user_id: UUID | None,
    ) -> list[str]:
        filter_order = None

        if hasattr(processor, "perception_pipeline") and processor.perception_pipeline is not None:
            if len(processor.perception_pipeline) == 0:
                logger.info("perception_pipeline is empty (default) - will check other configs or use DEFAULT")
            else:
                filter_order = await self._map_filter_ids_to_types(
                    db_session,
                    processor.perception_pipeline,
                    user_id,
                )
                logger.info("Using perception_pipeline from ProcessorUnit: %s", filter_order)

        if filter_order is None:
            filter_order = self.DEFAULT_FILTER_ORDER
            logger.info("No filter configuration found - using DEFAULT_FILTER_ORDER for initial setup")

        if filter_order is None:
            return []
        return list(filter_order)

    def _apply_auto_activations(
        self,
        *,
        filter_order: list[str],
        pipeline_state: dict[str, Any] | None,
        activation_events: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        if not pipeline_state:
            return filter_order

        if pipeline_state.get("disable_auto_activation"):
            logger.debug("🚫 Auto-activation globally disabled by pipeline_state flag")
            return filter_order

        logger.debug("🔍 Auto-activation check: pipeline_state has %d keys", len(pipeline_state))
        logger.debug("🔍 Pipeline state keys: %s", list(pipeline_state.keys()))

        for filter_type, manifest in self.available_filters.items():
            auto_activation = manifest.get("auto_activation")
            if not auto_activation:
                continue

            state_key = auto_activation.get("pipeline_state_key")
            state_value = pipeline_state.get(state_key)

            logger.debug(
                "🔍 Checking %s: state_key=%s, has_value=%s, in_state=%s",
                filter_type,
                state_key,
                bool(state_value),
                state_key in pipeline_state,
            )

            if not state_key or not state_value:
                logger.debug(
                    "⏭️ Skipping %s: state_key=%s, has_value=%s",
                    filter_type,
                    state_key,
                    bool(state_value),
                )
                continue

            if filter_type in filter_order:
                logger.debug("⏭️ %s already in filter_order, skipping", filter_type)
                continue

            activation_mode = auto_activation.get("mode", "replace")
            replaces_type = auto_activation.get("replaces_output_type")
            before_replacement = list(filter_order)
            maybe_updated = self._apply_activation_replacement(
                filter_order=filter_order,
                filter_type=filter_type,
                activation_mode=activation_mode,
                replaces_type=replaces_type,
            )
            if maybe_updated is None:
                continue
            filter_order = maybe_updated
            replaced_filters = [
                selected_filter
                for selected_filter in before_replacement
                if selected_filter not in filter_order
            ]

            filter_order.append(filter_type)
            if activation_events is not None:
                activation_events.append(
                    {
                        "filter_name": filter_type,
                        "activation_kind": "manifest_auto_activation",
                        "reason": "pipeline_state_trigger",
                        "source": "FilterManifest.auto_activation",
                        "pipeline_state_key": state_key,
                        "trigger_value_present": True,
                        "mode": activation_mode,
                        "replaces_output_type": replaces_type,
                        "replaced_filters": replaced_filters,
                    }
                )
            logger.info(
                "✅ Auto-activation: %s activated by %s=%s (mode=%s)",
                filter_type,
                state_key,
                state_value,
                activation_mode,
            )

        return filter_order

    def _apply_processor_config_activations(
        self,
        *,
        filter_order: list[str],
        processor: ProcessorUnit,
        activation_events: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """Append filters activated by ProcessorUnit-owned config state."""
        config = getattr(processor, "config", None)
        if not isinstance(config, dict):
            return filter_order

        activated_order = list(filter_order)
        activated_order = self._append_skill_context_from_config(
            filter_order=activated_order,
            config=config,
            activation_events=activation_events,
        )
        return activated_order

    def _apply_manifest_always_active(
        self,
        *,
        filter_order: list[str],
        processor: ProcessorUnit | None = None,
        perception_config: Any = None,
        activation_events: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """Append filters whose manifest declares ``always_active``.

        ``perception_pipeline`` is authoritative for a processor that declares
        one, so a filter absent from it never runs. That is correct for a
        processor-local capability, but wrong for a contract every text-producing
        processor shares: the surface catalog describes the output wire format, and
        a processor that never sees it can emit a block the parser rejects.

        This is the only consumer of ``FilterManifest.always_active``. It appends
        after the processor-config activations and before the subagent worker
        narrowing, so the worker allow-list stays the final authority.

        A processor opts out with ``{"enabled": false}`` under its
        ``processor_config_key``. Only an explicit ``False`` disables, so a
        processor that never wrote that key keeps the shared default; this is why
        ``apply_signature: basic`` not binding filter config no longer matters.
        The opt-out is evaluated here rather than inside the filter because a
        filter that never runs cannot report its own exclusion.

        The read order mirrors ``history_policy._read_filter_cfg``: the canonical
        ``perception_config.filter_configs[key]`` first (this is the path Studio's
        processor editor writes), then a flat ``perception_config[key]``, then the
        processor-owned ``config[key]``.
        """

        appended = list(filter_order)

        def _cfg_value(source: Any, key: str) -> Any:
            if isinstance(source, dict):
                return source.get(key)
            return getattr(source, key, None)

        def _section(key: str) -> dict[str, Any]:
            for source in (
                _cfg_value(perception_config, "filter_configs"),
                perception_config,
                getattr(processor, "config", None),
            ):
                if not isinstance(source, dict):
                    continue
                candidate = source.get(key)
                if isinstance(candidate, dict):
                    return candidate
            return {}

        for filter_type, manifest in self.available_filters.items():
            if not isinstance(manifest, dict) or not manifest.get("always_active"):
                continue

            config_key = str(manifest.get("processor_config_key") or filter_type).strip()
            if _section(config_key).get("enabled") is False:
                # The opt-out wins even when the filter is explicitly listed in
                # perception_pipeline. Otherwise adding the filter to a pipeline
                # (which is what a person does to reach its config in Studio)
                # would silently re-enable it and make the toggle a lie.
                if filter_type in appended:
                    appended = [name for name in appended if name != filter_type]
                if activation_events is not None:
                    activation_events.append(
                        {
                            "filter_name": filter_type,
                            "activation_kind": "manifest_always_active_opt_out",
                            "reason": "processor_disabled_shared_output_contract",
                            "source": f"perception_config.filter_configs[{config_key}].enabled",
                        }
                    )
                logger.info("⚠️ Manifest always-active opted out: %s", filter_type)
                continue

            if filter_type in appended:
                continue

            appended.append(filter_type)
            if activation_events is not None:
                activation_events.append(
                    {
                        "filter_name": filter_type,
                        "activation_kind": "manifest_always_active",
                        "reason": "shared_output_contract",
                        "source": "FilterManifest.always_active",
                    }
                )
            logger.info("✅ Manifest always-active: %s appended", filter_type)
        return appended

    def _append_skill_context_from_config(
        self,
        *,
        filter_order: list[str],
        config: dict[str, Any],
        activation_events: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        skills_config = config.get("skills")
        if not isinstance(skills_config, dict) or not bool(skills_config.get("enabled")):
            return filter_order

        skill_filter_type = "skill_context"
        if skill_filter_type in filter_order:
            return filter_order
        if skill_filter_type not in self.available_filters:
            logger.warning(
                "Processor skills are enabled but %s filter is not registered; Skill catalog cannot be exposed",
                skill_filter_type,
            )
            return filter_order

        if activation_events is not None:
            activation_events.append(
                {
                    "filter_name": skill_filter_type,
                    "activation_kind": "processor_config_activation",
                    "reason": "processor_config_enabled",
                    "source": "ProcessorUnit.config",
                    "config_path": "skills.enabled",
                    "config_value": skills_config.get("enabled"),
                }
            )
        logger.info("✅ Processor config activation: %s enabled by config.skills", skill_filter_type)
        return [*filter_order, skill_filter_type]

    def _normalize_derived_filter_selection(
        self,
        *,
        filter_order: list[str],
        activation_events: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """Remove directly selected filters whose manifest declares derived ownership.

        A derived filter may still be appended later by its owning activation rule.
        This keeps stored/default perception pipelines from bypassing the stable-filter
        and configuration predicates that define the effective runtime slot.
        """

        normalized: list[str] = []
        for filter_name in filter_order:
            manifest = self.available_filters.get(filter_name, {})
            selection_policy = (
                str(manifest.get("selection_policy") or "selectable").strip().lower()
                if isinstance(manifest, dict)
                else "selectable"
            )
            if selection_policy != "derived":
                normalized.append(filter_name)
                continue

            if activation_events is not None:
                activation_events.append(
                    {
                        "filter_name": filter_name,
                        "activation_kind": "derived_selection_normalization",
                        "reason": "derived_filter_requires_owner_activation",
                        "source": "FilterManifest.selection_policy",
                        "selection_policy": "derived",
                        "action": "removed_initial_selection",
                    }
                )
            logger.info(
                "⏭️ Derived context filter %s was removed from direct selection; owner activation is required",
                filter_name,
            )
        return normalized

    def _apply_activation_replacement(
        self,
        *,
        filter_order: list[str],
        filter_type: str,
        activation_mode: str,
        replaces_type: str | None,
    ) -> list[str] | None:
        if not replaces_type:
            return filter_order

        filters_to_replace = [f for f in filter_order if self.available_filters.get(f, {}).get("output_type") == replaces_type]
        if activation_mode == "replace_only" and not filters_to_replace:
            logger.info(
                "⏭️ %s: No %s filter to replace, skipping (mode=replace_only)",
                filter_type,
                replaces_type,
            )
            return None

        if activation_mode == "replace_only":
            logger.info(
                "✅ %s: Found %d %s filter(s) to replace: %s",
                filter_type,
                len(filters_to_replace),
                replaces_type,
                filters_to_replace,
            )

        original_order = filter_order.copy()
        updated_order = [f for f in filter_order if self.available_filters.get(f, {}).get("output_type") != replaces_type]
        removed_filters = set(original_order) - set(updated_order)
        if removed_filters:
            logger.info(
                "✅ Auto-activation: %s replaced %s filters: %s",
                filter_type,
                replaces_type,
                removed_filters,
            )
        return updated_order

    @staticmethod
    def _dedupe_filter_order(filter_order: list[str]) -> list[str]:
        seen = set()
        unique_order = []
        for filter_name in filter_order:
            if filter_name not in seen:
                seen.add(filter_name)
                unique_order.append(filter_name)
        return unique_order

    async def build_base_context(
        self,
        ai_instance_id: UUID,
        session_id: UUID,
        user_id: str | None,
        input_type: str,
        attachments: list[Any] = None,
    ) -> dict[str, Any]:
        """
        턴 시작 시 한 번만 호출되어 변경되지 않는 컨텍스트를 구성합니다.
        (예: 시스템 프롬프트, 사용자 정보, 필터링된 코퍼스 등)
        """
        base = {
            "ai_instance_id": ai_instance_id,
            "session_id": session_id,
            "user_id": user_id,
            "input_type": input_type,
            "attachments": attachments or [],
        }
        return base

    def update_context_incrementally(
        self,
        base_context: dict[str, Any],
        current_input: Any,
        original_user_input: Any,
        previous_output: Any,
        execution_logs: list[dict[str, Any]],
        current_step: int,
        total_steps: int,
    ) -> dict[str, Any]:
        """
        매 스텝마다 동적으로 변하는 정보만 기본 컨텍스트에 추가합니다.
        """
        if base_context is None:
            logger.error("[ContextBuilder] base_context is None in update_context_incrementally! Creating empty dict.")
            base_context = {}

        pipeline_state = base_context.copy()
        pipeline_state.update(
            {
                "current_input": current_input,
                "original_user_input": original_user_input,
                "previous_output": previous_output,
                "execution_logs": execution_logs,
                "current_step": current_step,
                "total_steps": total_steps,
            }
        )
        return pipeline_state
