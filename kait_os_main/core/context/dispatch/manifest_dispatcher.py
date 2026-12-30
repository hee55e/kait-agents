from __future__ import annotations

import inspect
import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.context.dispatch.signature import resolve_apply_signature_params, tag_dispatch_strategy
from kait_os_main.core.context.filter_params import FilterParamRegistry
from kait_os_main.core.context.filters.base import ContextFilterProtocol, FilterExecutionContext
from kait_os_main.schemas.context import ContextPart
from kait_os_main.schemas.context_keys import (
    CONTEXT_FILTER_DISPATCH_TRACE,
    PIPELINE_STATE_RUN_CACHE,
)
from kait_os_main.schemas.filter_manifest import FilterManifest
from kait_os_main.utils.db_session_state import open_isolated_db_session

logger = logging.getLogger(__name__)

_OUTPUT_TYPE_ALLOWED_CONTEXT_PART_TYPES: dict[str, set[str]] = {
    "system_prompt_parts": {"system_prompt", "generic_text"},
    "history_parts": {"chat_history_messages", "chat_history_summary", "world_session"},
    "pre_input_context_parts": {"pre_input_context"},
    "user_prompt_parts": {"user_prompt"},
    "late_context_parts": {"late_context"},
}


@asynccontextmanager
async def _without_database_session():
    """Yield the explicit no-database dependency for proven pure filters."""

    yield None


class ManifestFilterDispatcher:
    """Executes context filters based on manifest apply_signature rules."""

    def __init__(self, available_filters: dict[str, dict[str, Any]], filter_classes: dict[str, type]):
        self.available_filters = available_filters
        self.filter_classes = filter_classes
        self._manifest_model_cache: dict[str, FilterManifest] = {}
        self._manifest_identity_cache: dict[str, int] = {}
        self._cache_lock = threading.RLock()

    def invalidate_manifest_cache(self, filter_name: str | None = None) -> None:
        """Invalidate cached manifest model(s).

        Use this when manifests are added/replaced at runtime (e.g. dynamic sandbox filters).
        """
        with self._cache_lock:
            if filter_name is None:
                self._manifest_model_cache.clear()
                self._manifest_identity_cache.clear()
                return
            self._manifest_model_cache.pop(filter_name, None)
            self._manifest_identity_cache.pop(filter_name, None)

    def get_manifest_model(self, filter_name: str) -> FilterManifest | None:
        manifest = self.available_filters.get(filter_name)
        if not manifest:
            self.invalidate_manifest_cache(filter_name)
            return None

        manifest_identity = id(manifest)
        with self._cache_lock:
            cached_identity = self._manifest_identity_cache.get(filter_name)
            if cached_identity == manifest_identity:
                cached = self._manifest_model_cache.get(filter_name)
                if cached is not None:
                    return cached
        try:
            model = FilterManifest.model_validate(manifest)
        except Exception as exc:
            logger.warning(
                "[ManifestDispatcher] Failed to parse manifest for '%s': %s",
                filter_name,
                exc,
            )
            self.invalidate_manifest_cache(filter_name)
            return None
        with self._cache_lock:
            self._manifest_identity_cache[filter_name] = manifest_identity
            self._manifest_model_cache[filter_name] = model
        return model

    @staticmethod
    def _normalize_context_part_type_alias(part_type: str) -> str:
        normalized = str(part_type or "").strip()
        if normalized == "history":
            return "chat_history_messages"
        return normalized

    @staticmethod
    def _record_dispatch_trace(
        *,
        pipeline_state: dict[str, Any] | None,
        payload: dict[str, Any],
    ) -> None:
        if not isinstance(pipeline_state, dict):
            return
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
        trace = run_cache.get(CONTEXT_FILTER_DISPATCH_TRACE)
        if not isinstance(trace, list):
            trace = []
            run_cache[CONTEXT_FILTER_DISPATCH_TRACE] = trace
        trace.append(payload)

    def _validate_apply_signature_contract(self, *, filter_name: str, manifest_model: FilterManifest) -> None:
        apply_sig = manifest_model.apply_signature
        param_names = resolve_apply_signature_params(apply_sig)
        param_name_set = set(param_names)

        if apply_sig.type == "custom" and not param_names:
            raise ValueError(f"Custom apply_signature for filter '{filter_name}' must declare params")

        if apply_sig.type == "configurable" and not apply_sig.config_source:
            raise ValueError(f"Configurable apply_signature for filter '{filter_name}' must declare config_source")

        if apply_sig.param_mappings:
            unknown_targets = sorted(set(apply_sig.param_mappings) - param_name_set)
            if unknown_targets:
                raise ValueError(
                    f"param_mappings for filter '{filter_name}' reference unknown params: {unknown_targets}"
                )

    @staticmethod
    def _ensure_filter_instance_protocol(filter_instance: Any, *, filter_name: str) -> None:
        if isinstance(filter_instance, ContextFilterProtocol):
            return
        if not hasattr(filter_instance, "apply") or not callable(getattr(filter_instance, "apply", None)):
            raise TypeError(f"Filter '{filter_name}' does not expose callable apply()")

    @staticmethod
    def _validate_database_requirement_contract(
        *,
        filter_name: str,
        FilterClass: type,
        manifest_model: FilterManifest,
    ) -> None:
        declared = manifest_model.runtime_contract.database_requirement
        if declared is None:
            return

        resolver = getattr(FilterClass, "requires_database_for", None)
        actual = (
            "dynamic"
            if callable(resolver)
            else ("required" if bool(getattr(FilterClass, "requires_database", True)) else "none")
        )
        if declared != actual:
            raise ValueError(
                f"Filter '{filter_name}' database requirement mismatch: "
                f"manifest={declared!r} class={actual!r}"
            )

    @staticmethod
    def _ensure_required_database_session(session: Any, *, filter_name: str, stage: str) -> None:
        if session is not None and callable(getattr(session, "execute", None)):
            return
        raise RuntimeError(
            f"Filter '{filter_name}' requires an execute-capable database session ({stage})"
        )

    @staticmethod
    def _validate_param_bindings(
        *,
        filter_name: str,
        param_names: list[str],
        params: dict[str, Any],
        manifest_model: FilterManifest,
    ) -> None:
        missing_params = [name for name in param_names if name not in params]
        if not missing_params:
            return

        message = f"Filter '{filter_name}' missing resolved params: {missing_params}"
        if manifest_model.runtime_contract.validation.mode == "strict":
            raise ValueError(message)
        logger.warning("[ManifestDispatcher] %s", message)

    def _normalize_filter_result(
        self,
        *,
        filter_name: str,
        manifest_model: FilterManifest,
        result: Any,
    ) -> list[ContextPart]:
        if result is None:
            return []

        normalized_items = result if isinstance(result, list) else [result]
        normalized_parts: list[ContextPart] = []
        validation_mode = manifest_model.runtime_contract.validation.mode
        drop_invalid = manifest_model.runtime_contract.validation.drop_invalid_results_in_compat_mode
        allowed_types = _OUTPUT_TYPE_ALLOWED_CONTEXT_PART_TYPES.get(manifest_model.output_type, set())
        enforce_output_bucket = manifest_model.runtime_contract.validation.enforce_output_bucket
        normalize_aliases = manifest_model.runtime_contract.validation.normalize_legacy_context_part_aliases

        for index, item in enumerate(normalized_items):
            try:
                if isinstance(item, ContextPart):
                    normalized_part = item.model_copy()
                elif isinstance(item, dict):
                    normalized_part = ContextPart.model_validate(item)
                else:
                    raise TypeError(
                        f"unsupported filter output item type {type(item).__name__}; expected ContextPart or dict"
                    )

                if normalize_aliases:
                    normalized_type = self._normalize_context_part_type_alias(normalized_part.type)
                    if normalized_type != normalized_part.type:
                        normalized_part.type = normalized_type

                if enforce_output_bucket and allowed_types and normalized_part.type not in allowed_types:
                    raise ValueError(
                        f"context part type '{normalized_part.type}' is incompatible with output_type "
                        f"'{manifest_model.output_type}'"
                    )

                normalized_parts.append(normalized_part)
            except Exception as exc:
                message = (
                    f"[ManifestDispatcher] Invalid output from filter '{filter_name}' at index {index}: {exc}"
                )
                if validation_mode == "strict" or not drop_invalid:
                    raise ValueError(message) from exc
                logger.warning(message)

        return normalized_parts

    async def execute(
        self,
        *,
        db_session,
        filter_name: str,
        processor,
        pipeline_state: dict[str, Any],
        session_id,
        perception_config,
        user_id,
        ai_instance_id,
        perception_config_dict: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        dispatch_started = time.perf_counter()
        timings: dict[str, float] = {}
        manifest_model: FilterManifest | None = None
        apply_sig = None
        param_names: list[str] = []
        normalized_result: list[ContextPart] = []
        status = "ok"
        error_type: str | None = None
        apply_awaitable = False

        def _mark_timing(name: str, started_at: float) -> None:
            timings[name] = round((time.perf_counter() - started_at) * 1000, 3)

        try:
            phase_started = time.perf_counter()
            manifest_model = self.get_manifest_model(filter_name)
            _mark_timing("manifest_lookup_ms", phase_started)
            if not manifest_model:
                raise ValueError("Manifest not available for filter dispatch")

            phase_started = time.perf_counter()
            FilterClass = self.filter_classes.get(filter_name)
            _mark_timing("filter_class_lookup_ms", phase_started)
            if not FilterClass:
                raise ValueError(f"Unknown filter class: {filter_name}")

            if not manifest_model.output_type:
                raise ValueError(f"No output_type defined for filter '{filter_name}'")

            self._validate_database_requirement_contract(
                filter_name=filter_name,
                FilterClass=FilterClass,
                manifest_model=manifest_model,
            )

            phase_started = time.perf_counter()
            self._validate_apply_signature_contract(filter_name=filter_name, manifest_model=manifest_model)
            apply_sig = manifest_model.apply_signature
            _mark_timing("apply_contract_validation_ms", phase_started)

            runtime_config = FilterParamRegistry._extract_config(
                {
                    "processor": processor,
                    "pipeline_state": pipeline_state,
                    "session_id": session_id,
                    "perception_config": perception_config,
                    "user_id": user_id,
                    "ai_instance_id": ai_instance_id,
                },
                apply_sig.config_source or "",
            )
            requires_database = self._requires_database_for_runtime(
                FilterClass,
                processor=processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                perception_config=perception_config,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                config=runtime_config,
            )
            explicitly_requires_database = (
                manifest_model.runtime_contract.database_requirement == "required"
            )
            if requires_database and explicitly_requires_database:
                self._ensure_required_database_session(
                    db_session,
                    filter_name=filter_name,
                    stage="dispatch input",
                )
            session_scope = (
                open_isolated_db_session(db_session)
                if requires_database
                else _without_database_session()
            )
            open_session_started = time.perf_counter()
            async with session_scope as filter_db_session:
                _mark_timing("open_isolated_db_session_ms", open_session_started)
                if requires_database and explicitly_requires_database:
                    self._ensure_required_database_session(
                        filter_db_session,
                        filter_name=filter_name,
                        stage="isolated filter session",
                    )

                phase_started = time.perf_counter()
                filter_instance = FilterClass(filter_db_session)
                self._ensure_filter_instance_protocol(filter_instance, filter_name=filter_name)
                _mark_timing("filter_instance_init_ms", phase_started)

                phase_started = time.perf_counter()
                if perception_config_dict is None and perception_config:
                    if hasattr(perception_config, "model_dump"):
                        perception_config_dict = perception_config.model_dump()
                    elif hasattr(perception_config, "dict"):
                        perception_config_dict = perception_config.dict()
                    elif isinstance(perception_config, dict):
                        perception_config_dict = perception_config
                _mark_timing("perception_config_resolve_ms", phase_started)

                phase_started = time.perf_counter()
                runtime_context = FilterExecutionContext.from_runtime(
                    db_session=filter_db_session,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    perception_config_dict=perception_config_dict,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    config=(self.available_filters.get(filter_name, {}) or {}).get("config", {}),
                    config_source=apply_sig.config_source,
                )
                context = runtime_context.to_param_context()
                _mark_timing("runtime_context_build_ms", phase_started)

                phase_started = time.perf_counter()
                param_names = resolve_apply_signature_params(apply_sig)
                _mark_timing("signature_param_resolution_ms", phase_started)

                phase_started = time.perf_counter()
                params = FilterParamRegistry.resolve_params(param_names, context)
                _mark_timing("param_binding_resolution_ms", phase_started)

                phase_started = time.perf_counter()
                if apply_sig.param_mappings:
                    for param_name, source_path in apply_sig.param_mappings.items():
                        params[param_name] = FilterParamRegistry._extract_config(context, source_path)
                _mark_timing("param_mapping_resolution_ms", phase_started)

                phase_started = time.perf_counter()
                self._validate_param_bindings(
                    filter_name=filter_name,
                    param_names=param_names,
                    params=params,
                    manifest_model=manifest_model,
                )
                _mark_timing("param_binding_validation_ms", phase_started)

                phase_started = time.perf_counter()
                result = filter_instance.apply(**params)
                _mark_timing("apply_call_ms", phase_started)

                if inspect.isawaitable(result):
                    apply_awaitable = True
                    phase_started = time.perf_counter()
                    result = await result
                    _mark_timing("apply_await_ms", phase_started)
                else:
                    timings["apply_await_ms"] = 0.0

                phase_started = time.perf_counter()
                normalized_result = self._normalize_filter_result(
                    filter_name=filter_name,
                    manifest_model=manifest_model,
                    result=result,
                )
                _mark_timing("result_normalize_ms", phase_started)

                phase_started = time.perf_counter()
                tag_dispatch_strategy(normalized_result, "manifest")
                _mark_timing("dispatch_strategy_tag_ms", phase_started)
                return normalized_result
        except Exception as exc:
            status = "error"
            error_type = type(exc).__name__
            raise
        finally:
            dispatch_payload = {
                "status": status,
                "filter_name": filter_name,
                "output_type": (
                    getattr(manifest_model, "output_type", None)
                    if manifest_model is not None
                    else None
                ),
                "apply_signature_type": (
                    getattr(apply_sig, "type", None)
                    if apply_sig is not None
                    else None
                ),
                "param_count": len(param_names),
                "param_mapping_count": (
                    len(getattr(apply_sig, "param_mappings", {}) or {})
                    if apply_sig is not None
                    else 0
                ),
                "apply_awaitable": apply_awaitable,
                "requires_database": (
                    requires_database if "requires_database" in locals() else None
                ),
                "db_scope": (
                    "isolated_session"
                    if "requires_database" in locals() and requires_database
                    else "none"
                    if "requires_database" in locals()
                    else "unresolved"
                ),
                "result_count": len(normalized_result),
                "total_ms": round((time.perf_counter() - dispatch_started) * 1000, 3),
                "error_type": error_type,
                **timings,
            }
            self._record_dispatch_trace(
                pipeline_state=pipeline_state,
                payload=dispatch_payload,
            )
            emit_execution_trace(
                "context_filter.dispatch_timing",
                **dispatch_payload,
            )
    @staticmethod
    def _requires_database_for_runtime(
        FilterClass,
        *,
        processor,
        pipeline_state: dict[str, Any],
        session_id,
        perception_config,
        user_id,
        ai_instance_id,
        config: object = None,
    ) -> bool:
        resolver = getattr(FilterClass, "requires_database_for", None)
        if callable(resolver):
            return bool(
                resolver(
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    config=config,
                )
            )
        return bool(getattr(FilterClass, "requires_database", True))
