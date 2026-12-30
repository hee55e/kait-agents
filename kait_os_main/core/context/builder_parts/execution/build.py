"""ContextBuilder execution and caching responsibilities."""

from __future__ import annotations

import copy
import logging
import re
import time
from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID
from xml.sax.saxutils import quoteattr

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.error_taxonomy import classify_exception
from kait_os_main.core.context import session_prompt_pins as pins
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text, screen_rendered_profile
from kait_os_main.core.context.prompt_variables import project_prompt_variables
from kait_os_main.core.context.message_timestamps import (
    CHAT_TIMESTAMP_SETTING,
    CURRENT_INPUT_RECEIVED_AT,
    CURRENT_INPUT_TIMESTAMP,
    HISTORY_REPLAY_REQUIRED,
    TIMESTAMPED_MODEL_HISTORY,
    message_timestamps_enabled,
    normalize_message_time,
    user_bubble_timestamp,
)
from kait_os_main.core.common.message_actor import (
    INGRESS_ACTOR_XML_TAG,
    build_request_identity_text,
    extract_request_actor_from_pipeline_state,
    has_request_identity_marker,
)
from kait_os_main.core.common.observability import (
    record_latency_probe,
    record_performance_budget_probe,
    resolve_latency_threshold_ms,
)
from kait_os_main.core.common.token_usage import estimate_content_tokens
from kait_os_main.core.context.runtime_contracts import (
    ContextBuildSignature,
    ContextDirtyFilterState,
    ContextSensorDirtySnapshot,
)
from kait_os_main.core.context.runtime_generate_task_projection import (
    GENERATE_TASK_OBLIGATION_STATE_KEY,
    list_unchecked_generate_tasks_for_session,
    render_unchecked_generate_tasks_prompt_block,
)
from kait_os_main.core.context.materialized_projection.integration.builder_adapter import context_parts_route_deadline_current
from kait_os_main.core.context.materialized_projection.integration import (
    get_materialized_projection_policy,
    store_materialized_projection_from_context_parts,
    try_get_materialized_projection_context_parts,
)
from kait_os_main.core.context.runtime_planning_state import (
    PLANNING_STATE_KEY,
    load_runtime_planning_state_for_session,
    render_runtime_planning_state_prompt_block,
)
from kait_os_main.core.context.size_policy import apply_context_size_policy
from kait_os_main.core.execution.external_input_boundary import (
    mark_external_input_seen, snapshot_entries_declare_external_input,
)
from kait_os_main.core.execution.delegation_obligation import (
    DELEGATION_OBLIGATION_STATE_KEY,
    render_unchecked_delegated_workers_prompt_block,
)
from kait_os_main.schemas.context import BuildContextResponse, ContextPart
from kait_os_main.core.common.session_compaction_provenance import (
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.schemas.context_keys import (
    CONTEXT_BUILD_SIGNATURE,
    CONTEXT_DIRTY_FILTERS,
    CONTEXT_FILTER_ACTIVATION_TRACE,
    CONTEXT_FILTER_DISPATCH_TRACE,
    CONTEXT_FILTER_LATENCY_TRACE,
    CONTEXT_FILTER_RESULT_CACHE,
    CONTEXT_FILTER_RESULT_CACHE_KEYS,
    CONTEXT_PREWARMED_AT,
    CONTEXT_PREWARMED_FILTERS,
    CONTEXT_SENSOR_DIRTY_EPOCH,
    CONTEXT_SENSOR_DIRTY_FILTERS,
    CONTEXT_SENSOR_PREWARM_TRACE,
    PIPELINE_STATE_RUN_CACHE,
)
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger("kait_os_main.core.context.builder")
observability_logger = logging.getLogger("kait_os_main.core.context.observability")

if TYPE_CHECKING:
    from kait_os_main.schemas.cognitive_architecture import PerceptionConfig, ProcessorUnit


def _new_perception_config() -> "PerceptionConfig":
    from kait_os_main.schemas.cognitive_architecture import PerceptionConfig

    return PerceptionConfig()


_INPUT_SENSITIVE_CACHE_KEYS = frozenset(
    {
        "current_input",
        "original_user_input",
        "request_metadata",
        "user_message",
        "query",
        "input",
    }
)


class ContextBuilderExecutionMixin:
    @staticmethod
    def _clone_runtime_value(value: Any) -> Any:
        if isinstance(value, ContextPart):
            return ContextPart(
                type=value.type,
                content=ContextBuilderExecutionMixin._clone_runtime_value(value.content),
                metadata=ContextBuilderExecutionMixin._clone_runtime_value(value.metadata),
            )
        if isinstance(value, dict):
            cloned = {key: ContextBuilderExecutionMixin._clone_runtime_value(item) for key, item in value.items()}
            return propagate_runtime_owned_session_compaction_summary_provenance(value, cloned)
        if isinstance(value, list):
            return [ContextBuilderExecutionMixin._clone_runtime_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(ContextBuilderExecutionMixin._clone_runtime_value(item) for item in value)
        if isinstance(value, set):
            return {ContextBuilderExecutionMixin._clone_runtime_value(item) for item in value}
        if isinstance(value, frozenset):
            return frozenset(ContextBuilderExecutionMixin._clone_runtime_value(item) for item in value)
        if value is None or isinstance(value, (str, int, float, bool, bytes, bytearray, memoryview)):
            return value
        return copy.deepcopy(value)

    async def _ensure_context_observation_mode(
        self,
        *,
        processor: ProcessorUnit,
        filter_order: list[str],
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        user_id: UUID | None,
    ) -> None:
        sensor_runtime = getattr(self, "sensor_runtime", None)
        if sensor_runtime is None or not hasattr(sensor_runtime, "ensure_execution_observation_mode"):
            return
        await sensor_runtime.ensure_execution_observation_mode(
            processor=processor,
            filter_order=filter_order,
            pipeline_state=pipeline_state,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
        )

    @staticmethod
    def _fingerprint_context_value(value: Any) -> str:
        if value is None:
            return "none"
        if isinstance(value, str):
            if not value:
                return "str:"
            return "str:" + sha256(value.encode("utf-8")).hexdigest()
        if isinstance(value, bool):
            return f"bool:{int(value)}"
        if isinstance(value, int):
            return f"int:{value}"
        if isinstance(value, float):
            return f"float:{value!r}"
        if isinstance(value, (bytes, bytearray, memoryview)):
            return "bytes:" + sha256(bytes(value)).hexdigest()
        if isinstance(value, list) and not value:
            return "list:0"
        if isinstance(value, tuple) and not value:
            return "tuple:0"
        if isinstance(value, dict) and not value:
            return "dict:0"
        if isinstance(value, (set, frozenset)) and not value:
            return "set:0"

        payload = safe_json_dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(payload.encode("utf-8")).hexdigest()

    def _build_context_signature(
        self,
        *,
        filter_order: list[str],
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
    ) -> ContextBuildSignature:
        return ContextBuildSignature(
            processor_id=str(getattr(processor, "processor_id", "unknown")),
            session_id=str(pipeline_state.get("session_id") or ""),
            ai_instance_id=str(pipeline_state.get("ai_instance_id") or ""),
            filter_order=tuple(filter_order),
            previous_output=self._fingerprint_context_value(pipeline_state.get("previous_output")),
            execution_logs=self._fingerprint_context_value(pipeline_state.get("execution_logs")),
            attachments=self._fingerprint_context_value(pipeline_state.get("attachments")),
            request_metadata=self._fingerprint_context_value(self._extract_request_metadata(pipeline_state)),
            current_input=self._fingerprint_context_value(pipeline_state.get("current_input")),
            original_user_input=self._fingerprint_context_value(pipeline_state.get("original_user_input")),
        )

    def _filter_order_needs_ai_profile_version(self, filter_order: list[str]) -> bool:
        dispatcher = getattr(self, "manifest_dispatcher", None)
        for filter_name in filter_order:
            manifest_model = dispatcher.get_manifest_model(filter_name) if dispatcher else None
            cache_keys = getattr(getattr(manifest_model, "caching", None), "cache_key_includes", []) or []
            if "ai_profile_version" in {str(key) for key in cache_keys}:
                return True
        return False

    async def _ensure_ai_profile_version_for_build(
        self,
        *,
        db_session: Any,
        filter_order: list[str],
        pipeline_state: dict[str, Any],
        user_id: UUID | None,
    ) -> None:
        if not self._filter_order_needs_ai_profile_version(filter_order):
            return

        resolved_user_id = user_id if user_id is not None else pipeline_state.get("user_id")
        from kait_os_main.core.common.ai_profile_read_model_cache import (
            get_ai_profile_db_revision,
            get_ai_profile_read_model_cache_version,
        )

        db_revision = await get_ai_profile_db_revision(db_session, resolved_user_id)
        if db_revision is not None:
            pipeline_state["ai_profile_version"] = db_revision
            pipeline_state["ai_profile_version_source"] = "db_revision"
            return

        pipeline_state.pop("ai_profile_version_source", None)
        local_version = get_ai_profile_read_model_cache_version(resolved_user_id)
        explicit = pipeline_state.get("ai_profile_version")
        try:
            explicit_version = int(explicit) if explicit is not None else None
        except (TypeError, ValueError):
            explicit_version = None
        pipeline_state["ai_profile_version"] = max(local_version, explicit_version or 0)

    def _resolve_input_sensitive_filters(self, filter_order: list[str]) -> set[str]:
        sensitive_filters: set[str] = set()
        dispatcher = getattr(self, "manifest_dispatcher", None)
        for filter_name in filter_order:
            manifest_model = dispatcher.get_manifest_model(filter_name) if dispatcher else None
            if not manifest_model:
                continue
            cache_keys = {
                str(key or "").strip()
                for key in getattr(manifest_model.caching, "cache_key_includes", [])
                if str(key or "").strip()
            }
            if cache_keys & _INPUT_SENSITIVE_CACHE_KEYS:
                sensitive_filters.add(filter_name)
        return sensitive_filters

    @staticmethod
    def _snapshot_context_sensor_dirty_filters(run_cache: dict[str, Any]) -> ContextSensorDirtySnapshot:
        try:
            epoch = int(run_cache.get(CONTEXT_SENSOR_DIRTY_EPOCH, 0) or 0)
        except (TypeError, ValueError):
            epoch = 0
        return ContextSensorDirtySnapshot(
            filters=ContextDirtyFilterState.normalize_filter_names(
                run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS)
            ),
            epoch=max(epoch, 0),
        )

    @staticmethod
    def _consume_context_sensor_dirty_snapshot(
        *,
        run_cache: dict[str, Any],
        snapshot: ContextSensorDirtySnapshot,
        succeeded_filters: set[str],
    ) -> frozenset[str]:
        current_filters = ContextDirtyFilterState.normalize_filter_names(
            run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS)
        )
        try:
            current_epoch = int(run_cache.get(CONTEXT_SENSOR_DIRTY_EPOCH, 0) or 0)
        except (TypeError, ValueError):
            current_epoch = 0

        if current_epoch != snapshot.epoch:
            return current_filters

        remaining = current_filters - frozenset(succeeded_filters)
        if remaining:
            run_cache[CONTEXT_SENSOR_DIRTY_FILTERS] = sorted(remaining)
        else:
            run_cache.pop(CONTEXT_SENSOR_DIRTY_FILTERS, None)
        return remaining

    def _resolve_context_dirty_filters(
        self,
        *,
        filter_order: list[str],
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
    ) -> ContextDirtyFilterState:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache

        sensor_dirty_filters = ContextDirtyFilterState.normalize_filter_names(
            run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS)
        )
        sensor_reason_map = {
            filter_name: ("sensor_invalidation",)
            for filter_name in sensor_dirty_filters
        }

        def _merge_sensor_reasons(
            reason_map: dict[str, tuple[str, ...]],
        ) -> dict[str, tuple[str, ...]]:
            merged = dict(reason_map)
            for filter_name, sensor_reasons in sensor_reason_map.items():
                existing = merged.get(filter_name, ())
                merged[filter_name] = tuple(dict.fromkeys((*existing, *sensor_reasons)))
            return merged
        current_signature = self._build_context_signature(
            filter_order=filter_order,
            processor=processor,
            pipeline_state=pipeline_state,
        )
        previous_signature = ContextBuildSignature.from_runtime_value(
            run_cache.get(CONTEXT_BUILD_SIGNATURE)
        )
        if previous_signature is None:
            return ContextDirtyFilterState(
                dirty_filters=frozenset(filter_order),
                build_signature=current_signature,
                sensor_dirty_filters=sensor_dirty_filters,
                dirty_reasons=_merge_sensor_reasons(
                    {
                        filter_name: ("initial_build",)
                        for filter_name in filter_order
                    }
                ),
            )

        stable_keys = (
            "processor_id",
            "session_id",
            "ai_instance_id",
            "filter_order",
            "previous_output",
            "execution_logs",
            "attachments",
        )
        previous_signature_payload = previous_signature.to_runtime_value()
        current_signature_payload = current_signature.to_runtime_value()
        changed_stable_keys = [
            key
            for key in stable_keys
            if previous_signature_payload.get(key) != current_signature_payload.get(key)
        ]
        if changed_stable_keys:
            stable_reason = "stable_signature_changed:" + ",".join(changed_stable_keys)
            return ContextDirtyFilterState(
                dirty_filters=frozenset(filter_order),
                build_signature=current_signature,
                sensor_dirty_filters=sensor_dirty_filters,
                dirty_reasons=_merge_sensor_reasons(
                    {
                        filter_name: (stable_reason,)
                        for filter_name in filter_order
                    }
                ),
            )

        input_changed = any(
            previous_signature_payload.get(key) != current_signature_payload.get(key)
            for key in ("request_metadata", "current_input", "original_user_input")
        )
        if not input_changed:
            return ContextDirtyFilterState(
                build_signature=current_signature,
                sensor_dirty_filters=sensor_dirty_filters,
                dirty_reasons=sensor_reason_map,
            )

        changed_input_keys = [
            key
            for key in ("request_metadata", "current_input", "original_user_input")
            if previous_signature_payload.get(key) != current_signature_payload.get(key)
        ]
        prompt_lane_filters = {
            filter_name
            for filter_name in filter_order
            if self.available_filters.get(filter_name, {}).get("output_type")
            in {"pre_input_context_parts", "user_prompt_parts", "late_context_parts"}
        }
        input_sensitive_filters = self._resolve_input_sensitive_filters(filter_order)
        dirty_filters = prompt_lane_filters | input_sensitive_filters
        dirty_reason_map: dict[str, tuple[str, ...]] = {}
        changed_input_reason = "input_signature_changed:" + ",".join(changed_input_keys)
        for filter_name in prompt_lane_filters:
            dirty_reason_map[filter_name] = ("prompt_lane_refresh", changed_input_reason)
        for filter_name in input_sensitive_filters:
            existing = dirty_reason_map.get(filter_name, ())
            dirty_reason_map[filter_name] = (*existing, "manifest_input_sensitive_cache_key", changed_input_reason)
        if not dirty_filters:
            dirty_filters = set(filter_order)
            dirty_reason_map = {
                filter_name: ("safety_fallback_all_filters", changed_input_reason)
                for filter_name in filter_order
            }
        dirty_reason_map = _merge_sensor_reasons(dirty_reason_map)
        return ContextDirtyFilterState(
            dirty_filters=frozenset(dirty_filters),
            build_signature=current_signature,
            sensor_dirty_filters=sensor_dirty_filters,
            dirty_reasons=dirty_reason_map,
        )

    def invalidate_cache(self, *, pipeline_state: dict[str, Any] | None, scope: str) -> None:
        if not isinstance(pipeline_state, dict):
            return

        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            return

        normalized_scope = str(scope or "").strip().lower()
        if normalized_scope != "history":
            return

        history_filters = {
            str(filter_name or "").strip()
            for filter_name, manifest in (self.available_filters or {}).items()
            if str(filter_name or "").strip()
            and isinstance(manifest, dict)
            and str(manifest.get("output_type") or "").strip().lower() == "history_parts"
        }
        if not history_filters:
            return

        filter_result_cache = run_cache.get(CONTEXT_FILTER_RESULT_CACHE)
        if isinstance(filter_result_cache, dict):
            for filter_name in history_filters:
                filter_result_cache.pop(filter_name, None)

        filter_result_cache_keys = run_cache.get(CONTEXT_FILTER_RESULT_CACHE_KEYS)
        if isinstance(filter_result_cache_keys, dict):
            for filter_name in history_filters:
                filter_result_cache_keys.pop(filter_name, None)

        for key in list(run_cache.keys()):
            if isinstance(key, tuple) and key:
                filter_name = str(key[0] or "").strip()
                if filter_name in history_filters:
                    run_cache.pop(key, None)

        run_cache.pop(CONTEXT_BUILD_SIGNATURE, None)

    @staticmethod
    def _coerce_bool(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        return None

    def _resolve_user_prompt_block_enabled(
        self,
        processor: ProcessorUnit | None,
        *,
        option_name: str,
        default: bool = True,
    ) -> bool:
        manifest = (
            self.available_filters.get("user_prompt", {})
            if isinstance(self.available_filters, dict)
            else {}
        )
        manifest_config = manifest.get("config") if isinstance(manifest, dict) else {}
        default_enabled = (
            self._coerce_bool(manifest_config.get(option_name))
            if isinstance(manifest_config, dict)
            else None
        )
        if default_enabled is None:
            default_enabled = default

        if processor is None:
            return default_enabled

        processor_config = getattr(processor, "config", None)
        if not isinstance(processor_config, dict):
            return default_enabled

        config_key = (
            str(manifest.get("processor_config_key") or "user_prompt_filter").strip()
            if isinstance(manifest, dict)
            else "user_prompt_filter"
        )
        filter_config = processor_config.get(config_key)
        if not isinstance(filter_config, dict):
            return default_enabled

        override_enabled = self._coerce_bool(filter_config.get(option_name))
        if override_enabled is None:
            return default_enabled
        return override_enabled

    def _is_request_identity_block_enabled(self, processor: ProcessorUnit | None) -> bool:
        return self._resolve_user_prompt_block_enabled(
            processor,
            option_name="identity_block_enabled",
            default=True,
        )

    def _is_time_block_enabled(self, processor: ProcessorUnit | None) -> bool:
        return self._resolve_user_prompt_block_enabled(
            processor,
            option_name="time_block_enabled",
            default=True,
        )

    def _is_unchecked_delegated_workers_block_enabled(self, processor: ProcessorUnit | None) -> bool:
        return self._resolve_user_prompt_block_enabled(
            processor,
            option_name="unchecked_delegated_workers_block_enabled",
            default=True,
        )

    def _is_runtime_planning_state_block_enabled(self, processor: ProcessorUnit | None) -> bool:
        return self._resolve_user_prompt_block_enabled(
            processor,
            option_name="runtime_planning_state_block_enabled",
            default=True,
        )

    def _is_unchecked_generate_tasks_block_enabled(self, processor: ProcessorUnit | None) -> bool:
        return self._resolve_user_prompt_block_enabled(
            processor,
            option_name="unchecked_generate_tasks_block_enabled",
            default=True,
        )

    # System-prefix stability (opt-in). Every ``system_prompt`` part is merged
    # into one leading system message, so the corpus projection — the largest
    # volatile system part — invalidates the entire history prefix whenever its
    # inventory changes. ``late_context`` is delivered inside the current user
    # message, which the wire places after history. Opting in re-buckets the
    # corpus part there so a corpus change costs only itself.
    _CORPUS_LATE_CONTEXT_OPTION = "corpus_late_context_projection_enabled"

    def _resolve_corpus_late_context_enabled(self, processor: ProcessorUnit | None) -> bool:
        """Resolve the opt-in system-prefix stability projection for the corpus part.

        The read order mirrors ``preflight.ordering._apply_manifest_always_active``:
        the canonical ``perception_config.filter_configs[key]`` first (this is the
        path Studio's processor editor writes), then a flat
        ``perception_config[key]``, then the processor-owned ``config[key]``.
        Only an explicit ``True`` enables it, so a processor that never wrote the
        key keeps the canonical wire order.
        """
        option = self._CORPUS_LATE_CONTEXT_OPTION
        perception_config = (
            getattr(processor, "perception_config", None) if processor is not None else None
        )
        processor_config = getattr(processor, "config", None) if processor is not None else None

        containers: list[dict[str, Any]] = []
        if isinstance(perception_config, dict):
            filter_configs = perception_config.get("filter_configs")
            if isinstance(filter_configs, dict):
                containers.append(filter_configs)
            containers.append(perception_config)
        if isinstance(processor_config, dict):
            containers.append(processor_config)

        for container in containers:
            for key in ("corpus_filter", "corpus"):
                section = container.get(key)
                if not isinstance(section, dict):
                    continue
                enabled = self._coerce_bool(section.get(option))
                if enabled is not None:
                    return enabled
        return False

    @staticmethod
    def _can_deliver_late_context(context_parts: list[ContextPart]) -> bool:
        """Whether this build can actually deliver a ``late_context`` part.

        ``_project_runtime_meta_into_response`` returns early unless
        ``response.user_prompt`` is a list, so a build with no ``user_prompt``
        part would drop a projected ``late_context`` silently. Callers must not
        move content into that lane unless a user message will carry it.
        """
        return any(part.type == "user_prompt" for part in context_parts)

    @staticmethod
    def _project_corpus_system_part_as_late_context(
        context_parts: list[ContextPart],
    ) -> tuple[list[ContextPart], int]:
        """Re-bucket the corpus system part so it rides after history on the wire.

        Returns the projected parts plus how many parts moved. Non-corpus parts
        keep their lane, content, and ordering, so this cannot reorder anything
        else in the assembled prompt.
        """
        projected: list[ContextPart] = []
        moved = 0
        for part in context_parts:
            metadata = part.metadata if isinstance(part.metadata, dict) else {}
            source = str(
                metadata.get("source_filter") or metadata.get("source") or ""
            ).strip()
            if part.type == "system_prompt" and source == "corpus_filter":
                projected.append(
                    ContextPart(
                        type="late_context",
                        content=part.content,
                        metadata={
                            **metadata,
                            "system_prefix_stability_projection": "late_context",
                        },
                    )
                )
                moved += 1
                continue
            projected.append(part)
        return projected, moved

    def _resolve_user_prompt_string_option(
        self,
        processor: ProcessorUnit | None,
        *,
        option_name: str,
        default: str,
        allowed: frozenset[str],
    ) -> str:
        """Resolve one enumerated user_prompt option with the boolean block rules.

        Manifest config is the default; processor config overrides it. An unknown
        value is ignored rather than propagated, so a stale config cannot invent a
        third presentation mode.
        """

        def _coerce(value: Any) -> str | None:
            text = str(value or "").strip().lower()
            return text if text in allowed else None

        manifest = (
            self.available_filters.get("user_prompt", {})
            if isinstance(self.available_filters, dict)
            else {}
        )
        manifest_config = manifest.get("config") if isinstance(manifest, dict) else {}
        resolved = (
            _coerce(manifest_config.get(option_name))
            if isinstance(manifest_config, dict)
            else None
        )
        if resolved is None:
            resolved = default

        if processor is None:
            return resolved

        processor_config = getattr(processor, "config", None)
        if not isinstance(processor_config, dict):
            return resolved

        config_key = (
            str(manifest.get("processor_config_key") or "user_prompt_filter").strip()
            if isinstance(manifest, dict)
            else "user_prompt_filter"
        )
        filter_config = processor_config.get(config_key)
        if not isinstance(filter_config, dict):
            return resolved

        override = _coerce(filter_config.get(option_name))
        return override if override is not None else resolved

    def _resolve_identity_context_label_mode(self, processor: ProcessorUnit | None) -> str:
        return self._resolve_user_prompt_string_option(
            processor,
            option_name="identity_block_context_label",
            default="show",
            allowed=frozenset({"show", "hide"}),
        )

    def _resolve_identity_actor_label(self, processor: ProcessorUnit | None) -> str:
        return self._resolve_user_prompt_string_option(
            processor,
            option_name="identity_block_actor_label",
            default="owner",
            allowed=frozenset({"owner", "person"}),
        )

    def _resolve_identity_name_source(self, processor: ProcessorUnit | None) -> str:
        return self._resolve_user_prompt_string_option(
            processor,
            option_name="identity_block_name_source",
            default="display_name",
            allowed=frozenset({"display_name", "username", "full_name", "id_only"}),
        )

    @staticmethod
    def _coerce_runtime_uuid(value: Any) -> UUID | None:
        if isinstance(value, UUID):
            return value
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return UUID(text)
        except (TypeError, ValueError):
            return None

    async def _refresh_runtime_planning_state_projection(
        self,
        *,
        db_session: Any,
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        user_id: UUID | None,
    ) -> None:
        if not isinstance(pipeline_state, dict):
            return
        resolved_session_id = self._coerce_runtime_uuid(session_id) or self._coerce_runtime_uuid(
            pipeline_state.get("session_id")
        )
        resolved_user_id = self._coerce_runtime_uuid(user_id) or self._coerce_runtime_uuid(
            pipeline_state.get("user_id")
        )
        if db_session is None or resolved_session_id is None or resolved_user_id is None:
            pipeline_state.pop(PLANNING_STATE_KEY, None)
            return
        try:
            state = await load_runtime_planning_state_for_session(
                db=db_session,
                user_id=resolved_user_id,
                session_id=resolved_session_id,
            )
        except Exception as exc:
            logger.debug("[ContextBuilder] runtime planning-state projection skipped: %s", exc)
            state = None
        if state:
            pipeline_state[PLANNING_STATE_KEY] = state
        else:
            pipeline_state.pop(PLANNING_STATE_KEY, None)

    async def _refresh_unchecked_generate_tasks_projection(
        self,
        *,
        db_session: Any,
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        user_id: UUID | None,
    ) -> None:
        if not isinstance(pipeline_state, dict):
            return
        resolved_session_id = self._coerce_runtime_uuid(session_id) or self._coerce_runtime_uuid(
            pipeline_state.get("session_id")
        )
        resolved_user_id = self._coerce_runtime_uuid(user_id) or self._coerce_runtime_uuid(
            pipeline_state.get("user_id")
        )
        if db_session is None or resolved_session_id is None or resolved_user_id is None:
            pipeline_state.pop(GENERATE_TASK_OBLIGATION_STATE_KEY, None)
            return
        try:
            tasks = await list_unchecked_generate_tasks_for_session(
                db=db_session,
                user_id=resolved_user_id,
                session_id=resolved_session_id,
            )
        except Exception as exc:
            logger.debug("[ContextBuilder] unchecked GenerateTask projection skipped: %s", exc)
            tasks = []
        if tasks:
            pipeline_state[GENERATE_TASK_OBLIGATION_STATE_KEY] = tasks
        else:
            pipeline_state.pop(GENERATE_TASK_OBLIGATION_STATE_KEY, None)

    def _normalize_unchecked_delegated_workers_projection(
        self,
        *,
        pipeline_state: dict[str, Any],
    ) -> None:
        """Keep only already-delivered unchecked delegated-worker metadata.

        This context-build projection is intentionally a zero-I/O path. Delegated
        worker discovery/result delivery belongs to worker-fact wake/fetch flows,
        not every prompt assembly. A normal owner turn with no preloaded
        obligation must therefore be an immediate no-op and must not query
        ExecutionState JSON metadata.

        Dormant seam: no runtime producer fills ``DELEGATION_OBLIGATION_STATE_KEY``
        today (removed 2026-06-07 for the zero-I/O rule), so the block is never
        rendered and its user_prompt_filter toggle is not offered. Re-enable only
        through the indexed read model in Delegation_Unchecked_Worker_Visibility_계약.md §9.
        """

        if not isinstance(pipeline_state, dict):
            return
        workers = pipeline_state.get(DELEGATION_OBLIGATION_STATE_KEY)
        if isinstance(workers, list) and workers:
            return
        pipeline_state.pop(DELEGATION_OBLIGATION_STATE_KEY, None)

    @staticmethod
    def _has_identity_header(content_parts: list[dict[str, Any]]) -> bool:
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "text":
                continue
            text = str(part.get("text") or "")
            if has_request_identity_marker(text):
                return True
        return False

    @staticmethod
    def _strip_request_identity_prefix(text: str) -> str:
        if not text:
            return text
        return re.sub(r'^\s*<ingress_actor\b[^>]*\/>\s*\n?', '', text, count=1)

    @classmethod
    def _remove_identity_header_from_content_parts(cls, content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not content_parts:
            return content_parts

        normalized_parts: list[dict[str, Any]] = []
        identity_removed = False
        for index, part in enumerate(content_parts):
            if (
                not identity_removed
                and index == 0
                and isinstance(part, dict)
                and str(part.get("type") or "").strip().lower() == "text"
            ):
                original_text = str(part.get("text") or "")
                stripped_text = cls._strip_request_identity_prefix(original_text)
                if stripped_text != original_text:
                    identity_removed = True
                    if stripped_text:
                        sanitized_part = dict(part)
                        sanitized_part["text"] = stripped_text
                        normalized_parts.append(sanitized_part)
                    continue
            normalized_parts.append(part)
        return normalized_parts

    @staticmethod
    def _make_text_part(text: str) -> dict[str, str]:
        return {"type": "text", "text": text}

    @staticmethod
    def _build_time_block_text() -> str:
        now = datetime.now().astimezone()
        time_label = now.strftime("%Y-%m-%d %H:%M").strip()
        timezone_label = str(now.tzname() or "").strip()
        if timezone_label:
            time_label = f"{time_label} {timezone_label}"
        return f"<time>{time_label}</time>"

    def _project_runtime_meta_into_user_prompt_content(
        self,
        content: Any,
        pipeline_state: dict[str, Any],
        late_context: Any = None,
        *,
        processor: ProcessorUnit | None = None,
        layout: BuildContextResponse | None = None,
    ) -> list[dict[str, Any]]:
        normalized_parts = self._remove_identity_header_from_content_parts(to_content_parts(content))
        projected_parts: list[dict[str, Any]] = [self._make_text_part("<user_input>")]
        projected_parts.extend(normalized_parts)
        projected_parts.append(self._make_text_part("</user_input>"))
        if layout is not None:
            layout._runtime_suffix_start = len(projected_parts)
        projected_parts.extend(to_content_parts(late_context))

        if self._is_request_identity_block_enabled(processor):
            identity_text = self._resolve_request_identity_text(
                pipeline_state,
                actor_label=self._resolve_identity_actor_label(processor),
                name_source=self._resolve_identity_name_source(processor),
                context_label_mode=self._resolve_identity_context_label_mode(processor),
            )
            if identity_text and not any(
                has_request_identity_marker(part.get("text"))
                for part in projected_parts
                if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "text"
            ):
                projected_parts.append(self._make_text_part(identity_text))

        if self._is_time_block_enabled(processor):
            projected_parts.append(self._make_text_part(self._build_time_block_text()))

        if self._is_runtime_planning_state_block_enabled(processor):
            planning_block = render_runtime_planning_state_prompt_block(
                pipeline_state.get(PLANNING_STATE_KEY)
            )
            if planning_block:
                projected_parts.append(self._make_text_part(planning_block))

        if self._is_unchecked_generate_tasks_block_enabled(processor):
            generate_task_block = render_unchecked_generate_tasks_prompt_block(
                pipeline_state.get(GENERATE_TASK_OBLIGATION_STATE_KEY)
            )
            if generate_task_block:
                projected_parts.append(self._make_text_part(generate_task_block))

        if self._is_unchecked_delegated_workers_block_enabled(processor):
            worker_block = render_unchecked_delegated_workers_prompt_block(
                pipeline_state.get(DELEGATION_OBLIGATION_STATE_KEY)
            )
            if worker_block:
                projected_parts.append(self._make_text_part(worker_block))

        return projected_parts

    def _project_runtime_meta_into_response(
        self,
        response: BuildContextResponse,
        pipeline_state: dict[str, Any],
        *,
        processor: ProcessorUnit | None = None,
    ) -> BuildContextResponse:
        if not isinstance(response.user_prompt, list):
            return response
        response.user_prompt = self._project_runtime_meta_into_user_prompt_content(
            response.user_prompt,
            pipeline_state,
            late_context=response.late_context,
            processor=processor,
            layout=response,
        )
        return response

    # Presentation-only views of the owner sender. The persisted actor contract keeps
    # kind=owner_user; only the model-visible <ingress_actor> tag is re-labelled.
    _PERSON_ACTOR_KIND = "external_user"

    @staticmethod
    def _resolve_profile_name_candidates(pipeline_state: dict[str, Any]) -> dict[str, str]:
        """Return the authenticated profile names available for presentation.

        The same free-form fields feed the ``user_profile`` filter, so a
        credential-bearing name is dropped here too instead of being re-sent as
        the request identity.
        """

        if not isinstance(pipeline_state, dict):
            return {}
        snapshot = pipeline_state.get("_authenticated_user_profile")
        snapshot_dict = snapshot if isinstance(snapshot, dict) else {}
        candidates: dict[str, str] = {}
        for field in ("full_name", "username"):
            value = str(snapshot_dict.get(field) or "").strip()
            if value and not is_credential_bearing_text(value):
                candidates[field] = value
        return candidates

    def _apply_identity_presentation_options(
        self,
        actor_payload: dict[str, Any] | None,
        *,
        pipeline_state: dict[str, Any],
        actor_label: str,
        name_source: str,
    ) -> dict[str, Any] | None:
        """Re-label the owner sender for the model without changing stored identity.

        Only the owner is re-labelled: a delegated AI or external participant already
        carries its own identity and must not be rewritten by an owner-scoped option.
        """

        if not isinstance(actor_payload, dict):
            return actor_payload
        if str(actor_payload.get("kind") or "").strip().lower() != "owner_user":
            return actor_payload

        presented = dict(actor_payload)
        if is_credential_bearing_text(presented.get("name")):
            presented.pop("name", None)

        if name_source == "id_only":
            presented.pop("name", None)
        elif name_source in {"username", "full_name"}:
            preferred = self._resolve_profile_name_candidates(pipeline_state).get(name_source)
            if preferred:
                presented["name"] = preferred

        if actor_label == "person":
            presented["kind"] = self._PERSON_ACTOR_KIND
            # An account identifier is owner-account wording, not participant wording.
            # The id already distinguishes the sender, so the duplicate goes away.
            presented.pop("account_id", None)
        return presented

    def _resolve_request_identity_text(
        self,
        pipeline_state: dict[str, Any],
        *,
        actor_label: str = "owner",
        name_source: str = "display_name",
        context_label_mode: str = "show",
    ) -> str | None:
        request_metadata = ContextBuilderExecutionMixin._extract_request_metadata(pipeline_state)
        messenger_identity = ContextBuilderExecutionMixin._build_messenger_request_identity_text(
            pipeline_state,
            request_metadata=request_metadata,
        )
        if messenger_identity:
            return messenger_identity

        request_actor = extract_request_actor_from_pipeline_state(pipeline_state, include_owner=True)
        request_actor = self._apply_identity_presentation_options(
            request_actor,
            pipeline_state=pipeline_state,
            actor_label=actor_label,
            name_source=name_source,
        )
        context_label = (
            None
            if context_label_mode == "hide"
            else ContextBuilderExecutionMixin._resolve_ingress_context_label(pipeline_state)
        )
        return build_request_identity_text(
            request_actor,
            context_label=context_label,
            request_metadata=request_metadata,
        )

    @staticmethod
    def _extract_request_metadata(pipeline_state: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(pipeline_state, dict):
            return {}
        raw = pipeline_state.get("request_metadata")
        if isinstance(raw, dict):
            return raw
        metadata: dict[str, Any] = {}
        for key in ("source", "delegation", "actor"):
            value = pipeline_state.get(key)
            if value in (None, ""):
                continue
            metadata[key] = value
        return metadata

    @staticmethod
    def _resolve_ingress_context_label(pipeline_state: dict[str, Any]) -> str | None:
        if not isinstance(pipeline_state, dict):
            return None

        labels: list[str] = []
        if pipeline_state.get("world_session_id"):
            labels.append("WorldSession")
        if pipeline_state.get("session_id"):
            labels.append("PersonalSession")
        if not labels:
            return None
        return " / ".join(labels)

    @staticmethod
    def _build_messenger_request_identity_text(
        pipeline_state: dict[str, Any],
        *,
        request_metadata: dict[str, Any],
    ) -> str | None:
        if not isinstance(pipeline_state, dict):
            return None
        if not isinstance(request_metadata, dict):
            return None
        source = str(request_metadata.get("source") or "").strip().lower()
        if source != "messenger_bridge":
            return None

        actor = request_metadata.get("actor")
        actor_dict = actor if isinstance(actor, dict) else {}
        sender_name = str(
            actor_dict.get("name")
            or request_metadata.get("display_name")
            or request_metadata.get("username")
            or ""
        ).strip()
        sender_id = str(actor_dict.get("id") or request_metadata.get("user_id") or "").strip()
        platform = str(request_metadata.get("platform") or "").strip().lower()
        chat_id = str(request_metadata.get("chat_id") or "").strip()
        thread_id = str(request_metadata.get("thread_id") or "").strip()
        channel_id = str(request_metadata.get("channel_id") or "").strip()
        is_mention = request_metadata.get("is_mention")
        is_reply = request_metadata.get("is_reply")
        context_label = ContextBuilderExecutionMixin._resolve_ingress_context_label(pipeline_state)

        attrs: list[tuple[str, str]] = [("source", source)]
        if platform:
            attrs.append(("platform", platform))
        if sender_name:
            attrs.append(("name", sender_name))
        if sender_id:
            attrs.append(("id", sender_id))
        if context_label:
            attrs.append(("context", context_label))
        if channel_id:
            attrs.append(("channel_id", channel_id))
        if chat_id:
            attrs.append(("chat_id", chat_id))
        if thread_id:
            attrs.append(("thread_id", thread_id))
        if isinstance(is_mention, bool):
            attrs.append(("mention", "true" if is_mention else "false"))
        if isinstance(is_reply, bool):
            attrs.append(("reply", "true" if is_reply else "false"))
        attr_str = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs)
        return f"<{INGRESS_ACTOR_XML_TAG} {attr_str} />"

    async def build_context(
        self,
        db_session,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        session_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        user_id: UUID | None = None,
        release_read_phase_before_filter_fanout: bool = False,
        joined_boundary: pins.JoinedBoundary | None = None,
    ) -> BuildContextResponse:
        """
        컨텍스트 빌드 - 단순하고 명확한 순차 실행

        Args:
            db_session: The database session for this request.
            processor: 프로세서 유닛
            pipeline_state: 파이프라인 상태
            session_id: 세션 ID
            ai_instance_id: AI 인스턴스 ID
            user_id: 사용자 ID
            release_read_phase_before_filter_fanout: When the caller owns a
                fresh phase-scoped session, end its read transaction before
                database-backed filters open isolated child sessions. This
                prevents concurrent requests from pinning one outer pool
                connection each while their child reads wait for the pool.

        Returns:
            BuildContextResponse: 빌드된 컨텍스트
        """
        start_time = datetime.now()

        try:
            if pipeline_state is None:
                logger.error("[ContextBuilder] pipeline_state is None! Creating empty dict.")
                pipeline_state = {}

            perception_config = getattr(processor, "perception_config", None)
            if perception_config is None:
                perception_config = _new_perception_config()

            timestamp_projection_enabled = message_timestamps_enabled(
                perception_config, getattr(processor, "config", None),
            )
            filter_order_started = time.perf_counter()
            filter_order = await self._determine_filter_order(
                db_session,
                processor,
                perception_config,
                user_id,
                pipeline_state,
            )
            filter_order_elapsed_ms = (time.perf_counter() - filter_order_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="determine_filter_order",
                duration_ms=filter_order_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"filter_count": len(filter_order)},
            )
            await self._ensure_ai_profile_version_for_build(
                db_session=db_session,
                filter_order=filter_order,
                pipeline_state=pipeline_state,
                user_id=user_id,
            )

            perception_config_dict = self._to_perception_config_dict(perception_config)
            if timestamp_projection_enabled != message_timestamps_enabled(perception_config):
                # Studio persists filter settings under ProcessorUnit.config.
                # Bridge only this setting, without changing any legacy filter defaults.
                filter_config = (perception_config_dict or {}).get("chat_history_filter")
                perception_config = {
                    **(perception_config_dict or {}),
                    "chat_history_filter": {
                        **(filter_config if isinstance(filter_config, dict) else {}),
                        CHAT_TIMESTAMP_SETTING: timestamp_projection_enabled,
                    },
                }
                perception_config_dict = perception_config
            cacheable_started = time.perf_counter()
            cacheable_filters = self._determine_cacheable_filters(
                pipeline_state=pipeline_state,
                filter_order=filter_order,
            )
            cacheable_elapsed_ms = (time.perf_counter() - cacheable_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="determine_cacheable_filters",
                duration_ms=cacheable_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"cacheable_filter_count": len(cacheable_filters)},
            )

            dirty_started = time.perf_counter()
            dirty_state = self._resolve_context_dirty_filters(
                filter_order=filter_order,
                processor=processor,
                pipeline_state=pipeline_state,
            )
            dirty_elapsed_ms = (time.perf_counter() - dirty_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="resolve_dirty_filters",
                duration_ms=dirty_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"dirty_filter_count": len(dirty_state.all_dirty_filters)},
            )
            run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
            if not isinstance(run_cache, dict):
                run_cache = {}
                pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
            sensor_snapshot = self._snapshot_context_sensor_dirty_filters(run_cache)
            build_signature = dirty_state.build_signature or self._build_context_signature(
                filter_order=filter_order,
                processor=processor,
                pipeline_state=pipeline_state,
            )
            run_cache[CONTEXT_DIRTY_FILTERS] = dirty_state.sorted_all_dirty_filters()
            run_cache[CONTEXT_FILTER_LATENCY_TRACE] = []
            run_cache[CONTEXT_FILTER_DISPATCH_TRACE] = []
            observation_started = time.perf_counter()
            await self._ensure_context_observation_mode(
                processor=processor,
                filter_order=filter_order,
                pipeline_state=pipeline_state,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
            )
            observation_elapsed_ms = (time.perf_counter() - observation_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="ensure_observation_mode",
                duration_ms=observation_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"filter_count": len(filter_order)},
            )
            allow_partial_failures = bool(pipeline_state.get("allow_partial_filter_failures", False))

            pin_state = await pins.preflight(
                db_session, processor, pipeline_state, session_id, user_id, ai_instance_id,
            )
            pin_pid = str(processor.processor_id) if pin_state else None
            pin_slots = None
            if release_read_phase_before_filter_fanout:
                # Everything above this barrier is read-only preflight. Ending
                # that transaction releases the outer connection before the
                # dispatcher fans out isolated child sessions. The same
                # AsyncSession can safely acquire a new connection later for
                # the bounded post-filter projection reads.
                rollback = getattr(db_session, "rollback", None)
                if callable(rollback):
                    await rollback()

            if joined_boundary is None:
                pin_boundary = None
                execution_order = filter_order
            else:
                # The active history (including local tool occurrences) belongs to
                # the caller. Do not re-read history or reparse attachments/URLs.
                pin_boundary = pins.boundary_for_rebuild(pin_state, pin_pid, joined_boundary)
                execution_order = [
                    name for name in filter_order
                    if self.available_filters.get(name, {}).get("output_type") not in {"history_parts", "user_prompt_parts"}
                ]
            enable_parallel = pipeline_state.get("enable_parallel_filters", True)
            filter_execution_started = time.perf_counter()

            execute = (self._execute_filters_parallel if enable_parallel and self.parallel_executor
                       else self._execute_filters_sequentially)
            with pins.observe(pin_state) as pin_evidence:
                context_parts, succeeded_filters, failed_filters = await execute(
                    db_session,
                    filter_order=execution_order,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    perception_config_dict=perception_config_dict,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    cacheable_filters=cacheable_filters,
                    allow_partial_failures=allow_partial_failures,
                )

            if joined_boundary is not None:
                context_parts.append(joined_boundary.carrier)
            filter_execution_elapsed_ms = (time.perf_counter() - filter_execution_started) * 1000
            filter_latency_trace = run_cache.get(CONTEXT_FILTER_LATENCY_TRACE)
            record_latency_probe(
                logger,
                phase="context_build",
                operation="execute_filters",
                duration_ms=filter_execution_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    500.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    100.0,
                ),
                extra_fields={
                    "filter_count": len(filter_order),
                    "filter_execution_mode": "parallel" if enable_parallel and self.parallel_executor else "sequential",
                    "filter_latency_trace": filter_latency_trace if isinstance(filter_latency_trace, list) else [],
                },
            )

            planning_projection_started = time.perf_counter()
            await self._refresh_runtime_planning_state_projection(
                db_session=db_session,
                pipeline_state=pipeline_state,
                session_id=session_id,
                user_id=user_id,
            )
            planning_projection_elapsed_ms = (time.perf_counter() - planning_projection_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="runtime_planning_projection",
                duration_ms=planning_projection_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"session_id": str(session_id or "")},
            )
            generate_task_projection_started = time.perf_counter()
            await self._refresh_unchecked_generate_tasks_projection(
                db_session=db_session,
                pipeline_state=pipeline_state,
                session_id=session_id,
                user_id=user_id,
            )
            generate_task_projection_elapsed_ms = (time.perf_counter() - generate_task_projection_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="unchecked_generate_task_projection",
                duration_ms=generate_task_projection_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"session_id": str(session_id or "")},
            )
            delegation_projection_started = time.perf_counter()
            self._normalize_unchecked_delegated_workers_projection(
                pipeline_state=pipeline_state,
            )
            delegation_projection_elapsed_ms = (time.perf_counter() - delegation_projection_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="unchecked_delegation_projection",
                duration_ms=delegation_projection_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"session_id": str(session_id or "")},
            )

            if pin_state and self._can_deliver_late_context(context_parts):
                if joined_boundary is None:
                    history = [entry for part in context_parts if part.type == "chat_history_messages"
                               and isinstance(part.content, list) for entry in part.content]
                    if history and release_read_phase_before_filter_fanout and db_session.in_transaction():
                        await db_session.rollback()
                    pin_boundary = await pins.next_boundary(db_session, pin_state, pin_pid, history)
                context_parts, pin_slots = pins.project(
                    pin_state, pin_pid, context_parts, pin_evidence, succeeded_filters,
                    self._resolve_corpus_late_context_enabled(processor) and not pin_state.corpus_system,
                    renew=pin_boundary is not None,
                )
            context_parts = screen_rendered_profile(context_parts, pin_slots)
            size_policy_started = time.perf_counter()
            size_policy_result = apply_context_size_policy(
                context_parts,
                processor=processor,
            )
            context_parts = size_policy_result.parts
            size_policy_elapsed_ms = (time.perf_counter() - size_policy_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="apply_context_size_policy",
                duration_ms=size_policy_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={
                    "enabled": bool(size_policy_result.trace.get("enabled")),
                    "decision_count": len(size_policy_result.trace.get("decisions") or []),
                    "context_parts": len(context_parts),
                },
            )

            assembly_started = time.perf_counter()
            # Cached filter parts remain unresolved. Only this request's
            # SYSTEM projection and terminal current-input data block change.
            context_parts, prompt_variable_binding = await project_prompt_variables(
                context_parts,
                processor=processor,
                pipeline_state=pipeline_state,
                db=db_session,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
            )
            # Opt-in: move the volatile corpus projection behind history so a
            # corpus change cannot invalidate the whole history prefix. Runs
            # after prompt-variable projection, which targets the system part.
            # The delivery precondition keeps content out of a lane this build
            # would drop: no user_prompt part means no carrier for late context.
            corpus_late_context_projection = (
                self._resolve_corpus_late_context_enabled(processor)
                and self._can_deliver_late_context(context_parts)
                and not (pin_slots and pin_state.corpus_system)
            )
            corpus_parts_moved = 0
            if corpus_late_context_projection:
                context_parts, corpus_parts_moved = self._project_corpus_system_part_as_late_context(
                    context_parts
                )
            if pin_slots:
                pins.finalize(context_parts, pin_slots)
                context_parts.append(pins.status_part(pin_slots))
            response = self._assemble_response(context_parts)
            if isinstance(response.context_token_trace, dict):
                response.context_token_trace["size_policy"] = size_policy_result.trace
                response.context_token_trace["system_prefix_stability"] = {
                    "corpus_late_context_projection_enabled": corpus_late_context_projection,
                    "corpus_parts_moved": corpus_parts_moved,
                }
            assembly_elapsed_ms = (time.perf_counter() - assembly_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="assemble_response",
                duration_ms=assembly_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"context_parts": len(context_parts)},
            )
            projection_started = time.perf_counter()
            # Apply also to a cached history filter, using the rows actually projected.
            if snapshot_entries_declare_external_input(response.history_messages):
                mark_external_input_seen(run_cache)
            pre_projection_user_prompt = self._clone_runtime_value(response.user_prompt)
            if (
                "chat_history" in filter_order
                and not pipeline_state.get("world_session_id")
                and timestamp_projection_enabled
            ):
                response.history_metadata = {
                    **(response.history_metadata or {}),
                    HISTORY_REPLAY_REQUIRED: True,
                    TIMESTAMPED_MODEL_HISTORY: True,
                }
                request_input = pipeline_state.get("execution_input_data")
                if (
                    isinstance(request_input, dict)
                    and request_input.get("current_turn_user_message_id")
                    and any(
                        part.type == "user_prompt"
                        and isinstance(part.metadata, dict)
                        and part.metadata.get("source_filter") in {"user_prompt_filter", "detailed_user_prompt_filter"}
                        for part in context_parts
                    )
                ):
                    response.history_metadata[CURRENT_INPUT_RECEIVED_AT] = normalize_message_time(
                        user_bubble_timestamp({
                            "role": "user",
                            "timestamp": request_input.get(CURRENT_INPUT_TIMESTAMP),
                            "metadata": request_input.get("metadata"),
                        }),
                    )
            response = self._project_runtime_meta_into_response(
                response,
                pipeline_state,
                processor=processor,
            )
            if prompt_variable_binding is not None and isinstance(response.user_prompt, list):
                response.user_prompt = [*response.user_prompt, prompt_variable_binding]
            if joined_boundary is None and isinstance(response.user_prompt, list):
                from kait_os_main.core.context.user_prompt_boundary import (
                    capture_user_prompt_runtime_suffix,
                    mark_user_boundary,
                )

                mark_user_boundary(response, pipeline_state, getattr(response, "_runtime_suffix_start", 0))
                capture_user_prompt_runtime_suffix(
                    response, pipeline_state, getattr(response, "_runtime_suffix_start", 0)
                )
            self._append_post_runtime_projection_token_delta(
                response=response,
                pre_projection_user_prompt=pre_projection_user_prompt,
            )
            projection_elapsed_ms = (time.perf_counter() - projection_started) * 1000
            record_latency_probe(
                logger,
                phase="context_build",
                operation="project_runtime_meta",
                duration_ms=projection_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_BUILD_STEP_NOTICE_MS",
                    50.0,
                ),
                extra_fields={"user_prompt_parts": len(response.user_prompt) if isinstance(response.user_prompt, list) else 0},
            )
            if isinstance(response.context_token_trace, dict):
                response.context_token_trace["assembly"] = self._build_context_assembly_trace(
                    filter_order=filter_order,
                    dirty_filters=dirty_state.sorted_all_dirty_filters(),
                    dirty_reasons=dirty_state.to_reason_map(),
                    cacheable_filters=cacheable_filters,
                    latency_trace=run_cache.get(CONTEXT_FILTER_LATENCY_TRACE),
                    dispatch_trace=run_cache.get(CONTEXT_FILTER_DISPATCH_TRACE),
                    activation_trace=run_cache.get(CONTEXT_FILTER_ACTIVATION_TRACE),
                    processor=processor,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    user_id=user_id,
                    succeeded_filters=succeeded_filters,
                    failed_filters=failed_filters,
                    execution_mode=(
                        "parallel"
                        if enable_parallel and self.parallel_executor
                        else "sequential"
                    ),
                    allow_partial_failures=allow_partial_failures,
                )
            context_token_trace = response.context_token_trace if isinstance(response.context_token_trace, dict) else {}
            raw_context_totals = context_token_trace.get("totals")
            raw_context_by_source = context_token_trace.get("by_source")
            raw_context_by_type = context_token_trace.get("by_type")
            context_totals = raw_context_totals if isinstance(raw_context_totals, dict) else {}
            context_by_source = raw_context_by_source if isinstance(raw_context_by_source, dict) else {}
            context_by_type = raw_context_by_type if isinstance(raw_context_by_type, dict) else {}
            history_messages_count = (
                len(response.history_messages) if isinstance(response.history_messages, list) else 0
            )
            user_prompt_parts_count = len(response.user_prompt) if isinstance(response.user_prompt, list) else 0
            system_prompt_sections = 0
            if isinstance(response.system_prompt, str) and response.system_prompt:
                system_prompt_sections = response.system_prompt.count("<context_section ")
            filter_latency_trace = run_cache.get(CONTEXT_FILTER_LATENCY_TRACE)
            observability_logger.info(
                "[ContextComposition] session=%s ai_instance=%s processor=%s filters=%s dirty_filters=%s history_messages=%s user_prompt_parts=%s system_prompt_sections=%s estimated_tokens=%s part_count=%s by_source=%s by_type=%s filter_latency_trace=%s build_step_ms=%s",
                session_id,
                ai_instance_id,
                getattr(processor, "name", None),
                filter_order,
                dirty_state.sorted_all_dirty_filters(),
                history_messages_count,
                user_prompt_parts_count,
                system_prompt_sections,
                context_totals.get("estimated_tokens"),
                context_totals.get("part_count"),
                context_by_source,
                context_by_type,
                filter_latency_trace if isinstance(filter_latency_trace, list) else [],
                {
                    "determine_filter_order": round(filter_order_elapsed_ms, 3),
                    "determine_cacheable_filters": round(cacheable_elapsed_ms, 3),
                    "resolve_dirty_filters": round(dirty_elapsed_ms, 3),
                    "ensure_observation_mode": round(observation_elapsed_ms, 3),
                    "execute_filters": round(filter_execution_elapsed_ms, 3),
                    "runtime_planning_projection": round(planning_projection_elapsed_ms, 3),
                    "unchecked_delegation_projection": round(delegation_projection_elapsed_ms, 3),
                    "apply_context_size_policy": round(size_policy_elapsed_ms, 3),
                    "assemble_response": round(assembly_elapsed_ms, 3),
                    "project_runtime_meta": round(projection_elapsed_ms, 3),
                },
            )
            succeeded_sensor_filters = set(sensor_snapshot.filters) & set(succeeded_filters)
            residual_sensor_filters = self._consume_context_sensor_dirty_snapshot(
                run_cache=run_cache,
                snapshot=sensor_snapshot,
                succeeded_filters=succeeded_sensor_filters,
            )
            run_cache[CONTEXT_BUILD_SIGNATURE] = build_signature.to_runtime_value()
            run_cache[CONTEXT_DIRTY_FILTERS] = sorted(
                (set(dirty_state.sorted_all_dirty_filters()) - set(succeeded_filters))
                | set(failed_filters)
                | set(residual_sensor_filters)
            )
            self._log_build_performance(
                start_time=start_time,
                context_parts=context_parts,
                filter_order=filter_order,
            )
            if pin_slots is not None:
                if pin_boundary and joined_boundary is None:
                    active, _ = pins.active_history_boundary(response.history_messages)
                    if active != pin_boundary[1]:
                        raise pins.store.PinConflictError("pin_boundary_dropped_during_build")
                if pin_slots or (pin_state.processors or {}).get(pin_pid):
                    if release_read_phase_before_filter_fanout and db_session.in_transaction():
                        await db_session.rollback()
                    await pins.publish(db_session, pin_state, pin_pid, pin_slots, boundary=pin_boundary)
                pins.mark_delivery(response, pin_state, pin_pid, pin_boundary, context_parts)
            return response

        except Exception as e:
            logger.error("Context build failed: %s", e, exc_info=True)
            raise

    async def prewarm_context_delta(
        self,
        *,
        db_session,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        session_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Refresh only dirty filters so the next build can reuse warm cache."""
        if pipeline_state is None:
            pipeline_state = {}

        perception_config = getattr(processor, "perception_config", None)
        if perception_config is None:
            perception_config = _new_perception_config()

        filter_order = await self._determine_filter_order(
            db_session,
            processor,
            perception_config,
            user_id,
            pipeline_state,
        )
        perception_config_dict = self._to_perception_config_dict(perception_config)
        cacheable_filters = self._determine_cacheable_filters(
            pipeline_state=pipeline_state,
            filter_order=filter_order,
        )
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
        sensor_snapshot = self._snapshot_context_sensor_dirty_filters(run_cache)
        dirty_state = self._resolve_context_dirty_filters(
            filter_order=filter_order,
            processor=processor,
            pipeline_state=pipeline_state,
        )
        dirty_filters = dirty_state.all_dirty_filters
        build_signature = dirty_state.build_signature or self._build_context_signature(
            filter_order=filter_order,
            processor=processor,
            pipeline_state=pipeline_state,
        )
        run_cache[CONTEXT_DIRTY_FILTERS] = dirty_state.sorted_all_dirty_filters()
        await self._ensure_context_observation_mode(
            processor=processor,
            filter_order=filter_order,
            pipeline_state=pipeline_state,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
        )

        selected_filter_set = set(filter_order)
        attempted_filters = [
            filter_name for filter_name in filter_order if filter_name in dirty_filters
        ]
        succeeded_filters: list[str] = []
        failed_filters: list[str] = []

        allow_partial_failures = bool(pipeline_state.get("allow_partial_filter_failures", False))
        for filter_name in attempted_filters:
            try:
                await self._execute_single_filter(
                    db_session=db_session,
                    filter_name=filter_name,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    perception_config_dict=perception_config_dict,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    cacheable_filters=cacheable_filters,
                )
                succeeded_filters.append(filter_name)
            except Exception:
                failed_filters.append(filter_name)
                if not allow_partial_failures:
                    raise

        succeeded_sensor_filters = set(succeeded_filters) & set(sensor_snapshot.filters)
        residual_sensor_filters = self._consume_context_sensor_dirty_snapshot(
            run_cache=run_cache,
            snapshot=sensor_snapshot,
            succeeded_filters=succeeded_sensor_filters,
        )
        unmatched_sensor_filters = sorted(
            set(sensor_snapshot.filters) - selected_filter_set
        )
        requested_dirty_filters = dirty_state.sorted_all_dirty_filters()
        prewarm_trace = {
            "version": "v1",
            "owner": "ContextBuilder",
            "sensor_epoch": sensor_snapshot.epoch,
            "sensor_dirty_filters": sorted(sensor_snapshot.filters),
            "attempted_filters": attempted_filters,
            "succeeded_filters": succeeded_filters,
            "failed_filters": failed_filters,
            "unmatched_sensor_filters": unmatched_sensor_filters,
            "residual_sensor_filters": sorted(residual_sensor_filters),
        }

        run_cache[CONTEXT_BUILD_SIGNATURE] = build_signature.to_runtime_value()
        run_cache[CONTEXT_DIRTY_FILTERS] = sorted(
            (set(requested_dirty_filters) - set(succeeded_filters))
            | set(residual_sensor_filters)
        )
        run_cache[CONTEXT_PREWARMED_AT] = datetime.now().isoformat()
        run_cache[CONTEXT_PREWARMED_FILTERS] = list(succeeded_filters)
        run_cache[CONTEXT_SENSOR_PREWARM_TRACE] = prewarm_trace
        return {
            "dirty_filters": requested_dirty_filters,
            "attempted_filters": attempted_filters,
            "prewarmed_filters": list(succeeded_filters),
            "failed_filters": failed_filters,
            "unmatched_sensor_filters": unmatched_sensor_filters,
            "residual_sensor_filters": sorted(residual_sensor_filters),
            "sensor_epoch": sensor_snapshot.epoch,
            "build_signature": build_signature.to_runtime_value(),
        }

    @staticmethod
    def _append_post_runtime_projection_token_delta(
        *,
        response: BuildContextResponse,
        pre_projection_user_prompt: Any,
    ) -> None:
        """Account for prompt text added after ContextPart token assembly.

        The ContextPart totals remain authoritative for filter outputs. This
        helper appends only the non-negative logical delta introduced by the
        runtime user-prompt projection (wrappers, late-context rendering, and
        identity/time/planning/task/delegation blocks).
        """
        trace = response.context_token_trace
        if not isinstance(trace, dict):
            return

        original_tokens = estimate_content_tokens(pre_projection_user_prompt)
        final_tokens = estimate_content_tokens(response.user_prompt)
        added_tokens = max(final_tokens - original_tokens, 0)
        logical_entry = {
            "order": len(trace.get("parts") or []) + 1,
            "type": "runtime_projection",
            "source": "context_builder_runtime_projection",
            "estimated_tokens": added_tokens,
            "metadata": {
                "owner": "ContextBuilderExecution",
                "basis": "post_projection_user_prompt_minus_pre_projection_user_prompt",
                "original_user_prompt_estimated_tokens": original_tokens,
                "final_user_prompt_estimated_tokens": final_tokens,
                "non_negative_delta": True,
            },
        }

        parts = trace.get("parts")
        if not isinstance(parts, list):
            parts = []
            trace["parts"] = parts
        parts[:] = [
            part
            for part in parts
            if not (
                isinstance(part, dict)
                and part.get("type") == "runtime_projection"
                and part.get("source") == "context_builder_runtime_projection"
            )
        ]
        logical_entry["order"] = len(parts) + 1
        parts.append(logical_entry)

        totals = trace.get("totals")
        if not isinstance(totals, dict):
            totals = {}
            trace["totals"] = totals
        base_total = max(
            sum(
                int(part.get("estimated_tokens") or 0)
                for part in parts
                if isinstance(part, dict) and part is not logical_entry
            ),
            0,
        )
        totals["estimated_tokens"] = base_total + added_tokens
        totals["part_count"] = len(parts)
        totals["context_part_estimated_tokens"] = base_total
        totals["runtime_projection_estimated_tokens"] = added_tokens

        by_source = trace.get("by_source")
        if not isinstance(by_source, dict):
            by_source = {}
            trace["by_source"] = by_source
        by_source["context_builder_runtime_projection"] = added_tokens

        by_type = trace.get("by_type")
        if not isinstance(by_type, dict):
            by_type = {}
            trace["by_type"] = by_type
        by_type["runtime_projection"] = added_tokens

        trace["basis"] = "context_part_content_plus_runtime_projection_local_estimate"
        trace["scope"] = "context_builder_logical_prompt_before_provider_serialization"
        counting = trace.get("counting")
        if not isinstance(counting, dict):
            counting = {}
            trace["counting"] = counting
        counting["runtime_projection"] = (
            "max(estimate(final user_prompt) - estimate(pre-projection user_prompt), 0)"
        )

    def _build_context_assembly_trace(
        self,
        *,
        filter_order: list[str],
        dirty_filters: list[str],
        cacheable_filters: set[str],
        latency_trace: Any | None = None,
        dispatch_trace: Any | None = None,
        activation_trace: Any | None = None,
        dirty_reasons: dict[str, list[str]] | None = None,
        processor: ProcessorUnit | None = None,
        session_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        user_id: UUID | None = None,
        succeeded_filters: list[str] | None = None,
        failed_filters: list[str] | None = None,
        execution_mode: str | None = None,
        allow_partial_failures: bool = False,
    ) -> dict[str, Any]:
        """Build a compact provenance/debug view for effective context assembly.

        This trace is observational only: it records the filter priority order, dirty
        state, runtime cache eligibility, and any manifest-declared cache-scope taxonomy.
        It must not become a second owner for filter execution or cache behavior.
        """
        filters: list[dict[str, Any]] = []
        cacheable_filter_set = set(cacheable_filters or set())
        dirty_filter_set = set(dirty_filters or [])
        dirty_reason_map = dirty_reasons if isinstance(dirty_reasons, dict) else {}
        succeeded_filter_set = set(succeeded_filters or [])
        failed_filter_set = set(failed_filters or [])
        execution_outcomes_known = succeeded_filters is not None or failed_filters is not None
        normalized_activation_trace = (
            dict(activation_trace) if isinstance(activation_trace, dict) else {}
        )
        activation_events = normalized_activation_trace.get("events")
        activation_events = activation_events if isinstance(activation_events, list) else []

        for order, filter_name in enumerate(filter_order, start=1):
            manifest_model = self.manifest_dispatcher.get_manifest_model(filter_name) if self.manifest_dispatcher else None
            raw_manifest = self.available_filters.get(filter_name, {}) if isinstance(self.available_filters, dict) else {}
            output_type = (
                manifest_model.output_type
                if manifest_model is not None
                else str(raw_manifest.get("output_type") or "")
            )
            caching = manifest_model.caching if manifest_model is not None else None
            cache_scope = getattr(caching, "cache_scope", None) if caching is not None else None
            cache_key_includes = list(getattr(caching, "cache_key_includes", []) or []) if caching is not None else []

            entry: dict[str, Any] = {
                "order": order,
                "filter_type": filter_name,
                "output_type": output_type,
                "dirty": filter_name in dirty_filter_set,
                "cacheable": filter_name in cacheable_filter_set,
            }
            filter_activation_events = [
                dict(event)
                for event in activation_events
                if isinstance(event, dict) and event.get("filter_name") == filter_name
            ]
            if filter_activation_events:
                entry["activation_events"] = filter_activation_events
            latency_entry = self._lookup_filter_trace_entry(latency_trace, filter_name)
            if latency_entry is not None:
                entry["latency_ms"] = latency_entry.get("duration_ms")
                entry["cache_status"] = latency_entry.get("cache_status")
                entry["result_count"] = latency_entry.get("result_count")
                entry["status"] = latency_entry.get("status") or (
                    "error" if latency_entry.get("error_type") else "ok"
                )
                if latency_entry.get("error_type"):
                    entry["error_type"] = latency_entry.get("error_type")
                if latency_entry.get("error_category"):
                    entry["error_category"] = latency_entry.get("error_category")
                if latency_entry.get("materialized_lookup_status"):
                    entry["materialized_lookup_status"] = latency_entry.get("materialized_lookup_status")
                if latency_entry.get("materialized_store_status"):
                    entry["materialized_store_status"] = latency_entry.get("materialized_store_status")
                if isinstance(latency_entry.get("materialized_lookup"), dict):
                    entry["materialized_lookup"] = dict(latency_entry["materialized_lookup"])
                if isinstance(latency_entry.get("materialized_store"), dict):
                    entry["materialized_store"] = dict(latency_entry["materialized_store"])
                output_provenance = latency_entry.get("output_provenance")
                if isinstance(output_provenance, list) and output_provenance:
                    entry["output_provenance"] = output_provenance
            dispatch_entry = self._lookup_filter_trace_entry(dispatch_trace, filter_name)
            if dispatch_entry is not None:
                entry["dispatch"] = dict(dispatch_entry)
            if filter_name in dirty_reason_map:
                entry["dirty_reasons"] = list(dirty_reason_map[filter_name])
            if execution_outcomes_known:
                if filter_name in succeeded_filter_set:
                    entry["execution_outcome"] = "succeeded"
                elif filter_name in failed_filter_set:
                    entry["execution_outcome"] = "failed"
                else:
                    entry["execution_outcome"] = "not_executed"
            if cache_scope:
                entry["cache_scope"] = cache_scope
            if cache_key_includes:
                entry["cache_key_includes"] = cache_key_includes
            filters.append(entry)

        if failed_filter_set and succeeded_filter_set:
            pipeline_status = "partial_failure"
        elif failed_filter_set:
            pipeline_status = "error"
        else:
            pipeline_status = "completed"

        return {
            "version": "v2",
            "owner": "ContextBuilder",
            "identity": {
                "processor_id": str(getattr(processor, "processor_id", "")) if processor else "",
                "processor_name": str(getattr(processor, "name", "") or "") if processor else "",
                "session_id": str(session_id or ""),
                "ai_instance_id": str(ai_instance_id or ""),
                "user_id": str(user_id or ""),
            },
            "pipeline_status": pipeline_status,
            "execution_mode": execution_mode or "unknown",
            "allow_partial_failures": bool(allow_partial_failures),
            "filter_order": list(filter_order),
            "activation_trace": normalized_activation_trace,
            "dirty_filters": sorted(dirty_filter_set),
            "dirty_reasons": {
                key: list(value)
                for key, value in dirty_reason_map.items()
                if isinstance(value, list) and value
            },
            "cacheable_filters": sorted(cacheable_filter_set),
            "succeeded_filters": [
                filter_name for filter_name in filter_order if filter_name in succeeded_filter_set
            ],
            "failed_filters": [
                filter_name for filter_name in filter_order if filter_name in failed_filter_set
            ],
            "filters": filters,
            "latency_trace": latency_trace if isinstance(latency_trace, list) else [],
            "dispatch_trace": dispatch_trace if isinstance(dispatch_trace, list) else [],
        }

    @staticmethod
    def _lookup_filter_trace_entry(trace: Any | None, filter_name: str) -> dict[str, Any] | None:
        if not isinstance(trace, list):
            return None
        for item in reversed(trace):
            if isinstance(item, dict) and item.get("filter_name") == filter_name:
                return item
        return None

    def _log_build_performance(
        self,
        *,
        start_time: datetime,
        context_parts: list[ContextPart],
        filter_order: list[str],
    ) -> None:
        duration_s = (datetime.now() - start_time).total_seconds()
        duration_ms = int(duration_s * 1000)

        record_latency_probe(
            logger,
            phase="context_build",
            operation="assemble",
            duration_ms=duration_ms,
            warning_threshold_ms=resolve_latency_threshold_ms(
                "KAIT_CONTEXT_BUILD_WARNING_MS",
                2000.0,
            ),
            notice_threshold_ms=resolve_latency_threshold_ms(
                "KAIT_CONTEXT_BUILD_NOTICE_MS",
                1000.0,
            ),
            extra_fields={
                "context_parts": len(context_parts),
                "filter_count": len(filter_order),
                "filters_preview": filter_order[:5],
            },
        )

    async def _execute_filters_parallel(
        self,
        db_session,
        filter_order: list[str],
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        perception_config: PerceptionConfig,
        perception_config_dict: dict[str, Any] | None,
        user_id: UUID | None,
        ai_instance_id: UUID | None,
        cacheable_filters: set[str],
        allow_partial_failures: bool,
    ) -> tuple[list[ContextPart], list[str], list[str]]:
        """
        필터를 병렬 실행 (DAG 기반)
        """

        succeeded_filters: set[str] = set()
        failed_filters: set[str] = set()

        async def execute_single_filter_wrapper(**kwargs):
            filter_name = str(kwargs.get("filter_name") or "")
            try:
                result = await self._execute_single_filter(**kwargs)
            except Exception:
                if filter_name:
                    failed_filters.add(filter_name)
                raise
            if filter_name:
                succeeded_filters.add(filter_name)
            return result

        context_parts = await self.parallel_executor.execute_filters_parallel(
            db_session=db_session,
            filter_order=filter_order,
            processor=processor,
            pipeline_state=pipeline_state,
            session_id=session_id,
            perception_config=perception_config,
            perception_config_dict=perception_config_dict,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            cacheable_filters=cacheable_filters,
            allow_partial_failures=allow_partial_failures,
            execute_single_filter_func=execute_single_filter_wrapper,
        )

        return (
            context_parts,
            [filter_name for filter_name in filter_order if filter_name in succeeded_filters],
            [filter_name for filter_name in filter_order if filter_name in failed_filters],
        )

    async def _execute_filters_sequentially(
        self,
        db_session,
        filter_order: list[str],
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        perception_config: PerceptionConfig,
        perception_config_dict: dict[str, Any] | None,
        user_id: UUID | None,
        ai_instance_id: UUID | None,
        cacheable_filters: set[str],
        allow_partial_failures: bool,
    ) -> tuple[list[ContextPart], list[str], list[str]]:
        """
        필터를 순차적으로 실행하고 output_type에 따라 로직을 분기합니다.
        """
        if pipeline_state is None:
            logger.error(
                "[ContextBuilder] pipeline_state is None in _execute_filters_sequentially! Creating empty dict."
            )
            pipeline_state = {}

        context_parts: list[ContextPart] = []
        succeeded_filters: list[str] = []
        failed_filters: list[str] = []
        for filter_name in filter_order:
            try:
                result = await self._execute_single_filter(
                    db_session=db_session,
                    filter_name=filter_name,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    perception_config_dict=perception_config_dict,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    cacheable_filters=cacheable_filters,
                )
                self._add_filter_result(context_parts, result)
                succeeded_filters.append(filter_name)

            except Exception as e:
                failed_filters.append(filter_name)
                classification = classify_exception(e)
                logger.error(
                    "Filter %s failed: %s",
                    filter_name,
                    e,
                    exc_info=True,
                    extra={
                        **classification.to_dict(),
                        "phase": "context_filter",
                        "operation": filter_name,
                        "status": classification.severity.value,
                    },
                )
                if not allow_partial_failures:
                    raise

        return context_parts, succeeded_filters, failed_filters

    async def _execute_single_filter(
        self,
        db_session,
        filter_name: str,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        session_id: UUID | None,
        perception_config: PerceptionConfig,
        perception_config_dict: dict[str, Any] | None,
        user_id: UUID | None,
        ai_instance_id: UUID | None,
        cacheable_filters: set[str],
    ) -> list[ContextPart]:
        """
        단일 필터 실행 (Manifest 기반 디스패치 + 캐싱)
        """
        if pipeline_state is None:
            logger.error(
                "[ContextBuilder] pipeline_state is None in _execute_single_filter for filter '%s'! Creating empty dict.",
                filter_name,
            )
            pipeline_state = {}

        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE, {})
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
        dirty_filters = set(run_cache.get(CONTEXT_DIRTY_FILTERS) or [])
        filter_execution_started = time.perf_counter()
        materialized_lookup_diagnostic: dict[str, Any] | None = None
        materialized_store_diagnostic: dict[str, Any] | None = None
        filter_result_cache = run_cache.get(CONTEXT_FILTER_RESULT_CACHE)
        if not isinstance(filter_result_cache, dict):
            filter_result_cache = {}
            run_cache[CONTEXT_FILTER_RESULT_CACHE] = filter_result_cache
        elif CONTEXT_FILTER_RESULT_CACHE not in run_cache:
            run_cache[CONTEXT_FILTER_RESULT_CACHE] = filter_result_cache

        filter_result_cache_keys = run_cache.get(CONTEXT_FILTER_RESULT_CACHE_KEYS)
        if not isinstance(filter_result_cache_keys, dict):
            filter_result_cache_keys = {}
            run_cache[CONTEXT_FILTER_RESULT_CACHE_KEYS] = filter_result_cache_keys
        elif CONTEXT_FILTER_RESULT_CACHE_KEYS not in run_cache:
            run_cache[CONTEXT_FILTER_RESULT_CACHE_KEYS] = filter_result_cache_keys

        manifest_model = None
        if self.manifest_dispatcher:
            manifest_model = self.manifest_dispatcher.get_manifest_model(filter_name)
        cache_key = self._create_cache_key(filter_name, processor, pipeline_state, manifest_model, user_id=user_id)
        cache_scope = getattr(getattr(manifest_model, "caching", None), "cache_scope", None)
        materialized_projection_policy = get_materialized_projection_policy(manifest_model)
        materialized_projection_enabled = (
            materialized_projection_policy.enabled and cache_scope != "volatile_runtime"
        )
        filter_result_cache_enabled = cache_scope != "volatile_runtime" and not materialized_projection_enabled
        if pins.needs_live_evidence(filter_name):
            materialized_projection_enabled = filter_result_cache_enabled = False
        if not filter_result_cache_enabled:
            filter_result_cache.pop(filter_name, None)
            filter_result_cache_keys.pop(filter_name, None)

        if (
            filter_result_cache_enabled
            and filter_name not in dirty_filters
            and filter_name in filter_result_cache
            and filter_result_cache_keys.get(filter_name) == cache_key
            and context_parts_route_deadline_current(filter_result_cache[filter_name])
        ):
            cached_filter_result = self._clone_runtime_value(filter_result_cache[filter_name])
            logger.debug("[Reactive HIT] Using cached context result for filter '%s'", filter_name)
            self._record_filter_latency_trace(
                run_cache=run_cache,
                filter_name=filter_name,
                processor=processor,
                duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
                cache_status="reactive_hit",
                result=cached_filter_result,
                cache_scope=cache_scope,
                cacheable=filter_result_cache_enabled,
                dirty=filter_name in dirty_filters,
            )
            return cached_filter_result

        if (
            filter_result_cache_enabled
            and filter_name not in dirty_filters
            and filter_name in cacheable_filters
            and cache_key in run_cache
            and context_parts_route_deadline_current(run_cache[cache_key])
        ):
            cached_result = self._clone_runtime_value(run_cache[cache_key])
            logger.debug("[Cache HIT] Using cached result for filter '%s'", filter_name)
            normalized_cached = [cached_result] if not isinstance(cached_result, list) else cached_result
            filter_result_cache[filter_name] = self._clone_runtime_value(normalized_cached)
            self._record_filter_latency_trace(
                run_cache=run_cache,
                filter_name=filter_name,
                processor=processor,
                duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
                cache_status="run_cache_hit",
                result=normalized_cached,
                cache_scope=cache_scope,
                cacheable=filter_result_cache_enabled,
                dirty=filter_name in dirty_filters,
            )
            return normalized_cached
        if materialized_projection_enabled:
            materialized_lookup_diagnostic, materialized_context_parts = await try_get_materialized_projection_context_parts(
                db_session=db_session,
                filter_name=filter_name,
                manifest_model=manifest_model,
                processor=processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id, dirty=filter_name in dirty_filters,
            )
            materialized_status = str(
                materialized_lookup_diagnostic.get("status") or "unknown"
            )
            if materialized_context_parts is not None:
                logger.debug(
                    "[Materialized Projection HIT] Using projected context for filter '%s'",
                    filter_name,
                )
                self._record_filter_latency_trace(
                    run_cache=run_cache,
                    filter_name=filter_name,
                    processor=processor,
                    duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
                    cache_status="materialized_projection_hit",
                    result=materialized_context_parts,
                    cache_scope=cache_scope,
                    cacheable=False,
                    dirty=filter_name in dirty_filters,
                    materialized_lookup=materialized_lookup_diagnostic,
                )
                return materialized_context_parts
            logger.debug(
                "[Materialized Projection %s] Falling back to filter.apply() for filter '%s'",
                materialized_status,
                filter_name,
            )


        result = None
        filter_start = time.perf_counter()

        if not self.manifest_dispatcher:
            raise RuntimeError("Manifest dispatcher not initialized")
        try:
            result = await self.manifest_dispatcher.execute(
                db_session=db_session,
                filter_name=filter_name,
                processor=processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                perception_config=perception_config,
                perception_config_dict=perception_config_dict,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
            )
        except Exception as exc:
            classification = classify_exception(exc)
            self._record_filter_latency_trace(
                run_cache=run_cache,
                filter_name=filter_name,
                processor=processor,
                duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
                cache_status="dispatch_error",
                result=[],
                cache_scope=cache_scope,
                cacheable=filter_result_cache_enabled,
                dirty=filter_name in dirty_filters,
                status="error",
                error_type=classification.error_type,
                error_category=classification.category.value,
                materialized_lookup=materialized_lookup_diagnostic,
            )
            logger.warning(
                "[ContextBuilder] Manifest dispatch failed for '%s': %s.",
                filter_name,
                exc,
                exc_info=True,
                extra={
                    **classification.to_dict(),
                    "phase": "context_filter",
                    "operation": filter_name,
                    "status": classification.severity.value,
                },
            )
            # A known, exhausted local index read is not a valid zero-hit
            # retrieval. Keep the dispatch error above, never cache the miss,
            # and omit only optional recall. Other errors obey normal policy.
            if filter_name in {"corpus_retrieval", "user_corpus_retrieval"}:
                from kait_os_main.core.memory.store.chroma_coherence import ChromaIndexUnavailableError

                if isinstance(exc, ChromaIndexUnavailableError):
                    filter_result_cache.pop(filter_name, None)
                    filter_result_cache_keys.pop(filter_name, None)
                    return []
            raise

        filter_elapsed_ms = (time.perf_counter() - filter_start) * 1000
        filter_extra_fields = {
            "filter_name": filter_name,
            "processor_id": str(getattr(processor, "processor_id", "")) if processor else "",
            "cache_status": "miss",
            "cache_scope": cache_scope,
            "cacheable": filter_result_cache_enabled,
            "dirty": filter_name in dirty_filters,
        }
        if filter_name == "skill_context_filter":
            record_performance_budget_probe(
                logger,
                budget_name="skill_context_filter",
                duration_ms=filter_elapsed_ms,
                extra_fields={**filter_extra_fields, "skill_context_filter_body_loaded": False},
            )
        else:
            record_latency_probe(
                logger,
                phase="context_filter",
                operation=filter_name,
                duration_ms=filter_elapsed_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_FILTER_WARNING_MS",
                    500.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_FILTER_NOTICE_MS",
                    100.0,
                ),
                extra_fields=filter_extra_fields,
            )

        if result is None:
            if filter_result_cache_enabled:
                filter_result_cache[filter_name] = []
                filter_result_cache_keys[filter_name] = cache_key
            self._record_filter_latency_trace(
                run_cache=run_cache,
                filter_name=filter_name,
                processor=processor,
                duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
                cache_status="empty",
                result=[],
                cache_scope=cache_scope,
                cacheable=filter_result_cache_enabled,
                dirty=filter_name in dirty_filters,
                materialized_lookup=materialized_lookup_diagnostic,
            )
            return []
        normalized_result = result if isinstance(result, list) else [result]
        pins.record_output(filter_name, manifest_model, normalized_result)
        if materialized_projection_enabled:
            materialized_store_diagnostic = await store_materialized_projection_from_context_parts(
                db_session=db_session,
                filter_name=filter_name,
                manifest_model=manifest_model,
                processor=processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                context_parts=normalized_result,
            )
            logger.debug(
                "[Materialized Projection STORE %s] filter='%s'",
                materialized_store_diagnostic.get("status"),
                filter_name,
            )
        self._record_filter_latency_trace(
            run_cache=run_cache,
            filter_name=filter_name,
            processor=processor,
            duration_ms=(time.perf_counter() - filter_execution_started) * 1000,
            cache_status="miss",
            result=normalized_result,
            cache_scope=cache_scope,
            cacheable=filter_result_cache_enabled,
            dirty=filter_name in dirty_filters,
            materialized_lookup=materialized_lookup_diagnostic,
            materialized_store=materialized_store_diagnostic,
        )
        if filter_result_cache_enabled:
            filter_result_cache[filter_name] = self._clone_runtime_value(normalized_result)
            filter_result_cache_keys[filter_name] = cache_key

        if filter_result_cache_enabled and filter_name in cacheable_filters:
            cache_key_includes = set(
                getattr(getattr(manifest_model, "caching", None), "cache_key_includes", []) or []
            )
            if "ai_profile_version" in cache_key_includes:
                for existing_key in list(run_cache.keys()):
                    if (
                        isinstance(existing_key, tuple)
                        and existing_key
                        and existing_key[0] == filter_name
                        and existing_key != cache_key
                    ):
                        run_cache.pop(existing_key, None)
            run_cache[cache_key] = self._clone_runtime_value(normalized_result)
            logger.debug("[Cache STORE] Cached result for filter '%s'", filter_name)

        return normalized_result

    def _record_filter_latency_trace(
        self,
        *,
        run_cache: dict[str, Any],
        filter_name: str,
        processor: ProcessorUnit | None,
        duration_ms: float,
        cache_status: str,
        result: Any,
        cache_scope: str | None,
        cacheable: bool,
        dirty: bool,
        status: str = "ok",
        error_type: str | None = None,
        error_category: str | None = None,
        materialized_lookup: dict[str, Any] | None = None,
        materialized_store: dict[str, Any] | None = None,
    ) -> None:
        trace = run_cache.get(CONTEXT_FILTER_LATENCY_TRACE)
        if not isinstance(trace, list):
            trace = []
            run_cache[CONTEXT_FILTER_LATENCY_TRACE] = trace
        if isinstance(result, list):
            result_count = len(result)
        elif result is None:
            result_count = 0
        else:
            result_count = 1
        output_provenance: list[dict[str, Any]] = []
        normalized_results = result if isinstance(result, list) else ([] if result is None else [result])
        for index, item in enumerate(normalized_results):
            if not isinstance(item, ContextPart):
                continue
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            source = str(
                metadata.get("source_filter")
                or metadata.get("filter_type")
                or metadata.get("source")
                or "unknown"
            )
            provenance: dict[str, Any] = {
                "index": index,
                "type": item.type,
                "source": source,
            }
            if "truncated" in metadata:
                provenance["truncated"] = bool(metadata.get("truncated"))
            if metadata.get("truncation_reason"):
                provenance["truncation_reason"] = str(metadata.get("truncation_reason"))
            projection = metadata.get("materialized_projection")
            if isinstance(projection, dict):
                provenance["materialized_projection"] = dict(projection)
            output_provenance.append(provenance)

        entry: dict[str, Any] = {
            "filter_name": filter_name,
            "processor_id": str(getattr(processor, "processor_id", "")) if processor else "",
            "duration_ms": round(float(duration_ms), 3),
            "status": status,
            "cache_status": cache_status,
            "cache_scope": cache_scope,
            "cacheable": bool(cacheable),
            "dirty": bool(dirty),
            "result_count": result_count,
            "output_provenance": output_provenance,
        }
        if error_type:
            entry["error_type"] = error_type
        if error_category:
            entry["error_category"] = error_category
        if isinstance(materialized_lookup, dict):
            entry["materialized_lookup"] = dict(materialized_lookup)
            entry["materialized_lookup_status"] = str(
                materialized_lookup.get("status") or "unknown"
            )
        if isinstance(materialized_store, dict):
            entry["materialized_store"] = dict(materialized_store)
            entry["materialized_store_status"] = str(
                materialized_store.get("status") or "unknown"
            )
        trace.append(entry)

    def _determine_cacheable_filters(self, pipeline_state: dict[str, Any], filter_order: list[str] | None = None) -> set:
        """
        현재 파이프라인 상태를 기반으로 캐싱 가능한 필터를 결정

        KAIT 철학: 모든 것은 동적이고 설정 가능해야 함

        원칙:
        - 각 프로세서는 독립적인 컨텍스트를 가져야 함
        - 필터 값은 프로세서마다 다를 수 있음
        - 캐싱은 성능을 위한 선택사항이지 필수가 아님

        현재 캐싱 전략:
        - Manifest의 caching 선언을 우선 사용
        - Manifest가 없는 경우에만 deprecated history 캐싱을 폴백
        """
        cacheable = set()

        filter_names = filter_order if filter_order is not None else list(self.available_filters.keys())
        for filter_name in filter_names:
            manifest_model = None
            if self.manifest_dispatcher:
                manifest_model = self.manifest_dispatcher.get_manifest_model(filter_name)
            if not manifest_model:
                continue

            caching = manifest_model.caching
            if not caching.cacheable:
                continue

            condition_key = caching.condition
            if condition_key and not pipeline_state.get(condition_key):
                continue

            cacheable.add(filter_name)

        return cacheable
