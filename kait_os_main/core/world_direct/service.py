from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import TypeAlias
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, select
from sqlalchemy.exc import ProgrammingError

from kait_os_main.core.common.unicode_safety import strip_invisible_carriers
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.runtime.service_ports import load_world_config
from kait_os_main.core.system.path_provider import get_app_data_root
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.world_binding import WorldBindingSetCreate
from kait_os_main.tools.tool_context import get_tool_execution_context
from kait_os_main.tools.tool_executor import ToolExecutorService
from kait_os_main.tools.tool_registry import get_utcp_manual

from .binding_sets import (
    DEFAULT_BINDING_SET_NAME,
    binding_set_to_payload,
    build_default_binding_set_payload,
    normalize_route_selections_payload,
)
from .brave import brave_image_results, brave_web_results, map_brave_search_args
from .capability_matrix import build_world_capability_matrix
from .images import select_images
from .citations import (
    answer_citation_mode_payload,
    assess_document_body_quality,
    build_citation_span,
    build_document_line_map,
    find_literal_matches,
    unwrap_world_untrusted_content,
)
from .contracts import WORLD_ACTIONS, WORLD_OPERATION_ROUTES, WORLD_ROUTES
from .context_dev import API_KEY_ENV as CONTEXT_DEV_API_KEY_ENV
from .context_dev import ContextDevReader
from .context_dev import validate_options as context_dev_validate_options
from .coordination import ReadCoordinator
from .jina import JinaReader, ReaderError, SessionReadCache, check_page, public_read_url, reader_options, redact_links, redact_url
from .output import external_content_metadata, utc_now_iso, world_error, world_success, wrap_world_untrusted_content
from .public_page import read_public_page
from .registry import get_world_registry
from .safety import SafeCalculationError, evaluate_safe_expression, validate_world_url
from .search_cache import SearchResultCache
from .evidence import (
    DEFAULT_MAX_AGE_DAYS,
    MAX_MAX_AGE_DAYS,
    coverage_summary,
    freshness_summary,
    passage_evidence_rows,
    search_evidence_rows,
)
from .search_ranking import (
    embedding_dedupe_and_relevance,
    text_duplicate_match,
    text_duplicate_row,
    text_signature,
)

WorldJsonScalar: TypeAlias = str | int | float | bool | None
WorldJsonValue: TypeAlias = WorldJsonScalar | list["WorldJsonValue"] | dict[str, "WorldJsonValue"]
WorldParams: TypeAlias = dict[str, WorldJsonValue]
WorldRuntimeContext: TypeAlias = dict[str, object]

logger = logging.getLogger(__name__)
# Provider snippets are evidence, not decoration: 1200 chars cut 4 of 5 real
# Tavily results mid-sentence and spent more payload on the truncation warning
# than on the saved text. 2000 keeps typical Tavily content whole; callers can
# raise it per request with options.snippet_max_chars.
MAX_SEARCH_SNIPPET_CHARS = 2000
MIN_SEARCH_SNIPPET_CHARS = 200
MAX_SEARCH_SNIPPET_CHARS_CAP = 20000


class WorldService:
    def __init__(self, read_coordinator: ReadCoordinator | None = None) -> None:
        self._registry = get_world_registry()
        self._jina_reader = JinaReader(read_coordinator)
        self._contextdev_reader = ContextDevReader(read_coordinator)
        self._direct_read_cache = SessionReadCache(read_coordinator, stage="direct")
        self._search_cache = SearchResultCache()

    async def dispatch(self, params: WorldParams | None, *, context: WorldRuntimeContext | None = None) -> dict[str, object]:
        payload = dict(params or {})
        action = str(payload.get("action") or "").strip().lower()
        if action not in WORLD_ACTIONS:
            return world_error(action, "invalid_action", f"unsupported world action: {action or '<empty>'}")
        if action == "capabilities":
            return await self._capabilities(payload, context=context)
        if action == "resolve":
            return await self._resolve(payload, context=context)
        if action == "run":
            return await self._run(payload, context=context)
        if action in {"search", "open", "find", "passages", "image_search", "time", "calculate"}:
            return await self._execute_action(action, payload, context=context)
        if action == "list_binding_sets":
            return await self._list_binding_sets(payload, context=context)
        if action == "get_binding_set":
            return await self._get_binding_set(payload, context=context)
        if action == "upsert_binding_set":
            return await self._upsert_binding_set(payload, context=context)
        if action == "delete_binding_set":
            return await self._delete_binding_set(payload, context=context)
        if action == "activate_binding_set":
            return await self._activate_binding_set(payload, context=context)
        return world_error(action, "invalid_action", f"unsupported world action: {action}")

    def _tool_context(self, context: WorldRuntimeContext | None = None) -> dict[str, object]:
        merged = dict(get_tool_execution_context() or {})
        if isinstance(context, dict):
            merged.update(context)
        return merged

    def _extract_user_id(self, context: WorldRuntimeContext | None) -> object:
        resolved = self._tool_context(context)
        candidate = extract_user_id_candidate(resolved.get("user") or resolved.get("user_id"))
        if candidate is not None:
            return candidate
        raw_user_id = resolved.get("user_id")
        if raw_user_id not in (None, ""):
            return raw_user_id
        return None

    async def _available_env_keys(self, context: WorldRuntimeContext | None) -> set[str]:
        keys = {key for key, value in os.environ.items() if value not in (None, "")}
        runtime_context = self._tool_context(context)
        for field in ("available_env_keys", "env_keys"):
            raw_keys = runtime_context.get(field)
            if isinstance(raw_keys, (list, tuple, set)):
                keys.update(str(item) for item in raw_keys if str(item or "").strip())
        for field in ("env", "world_env", "env_values"):
            raw_env = runtime_context.get(field)
            if isinstance(raw_env, dict):
                keys.update(str(key) for key, value in raw_env.items() if value not in (None, ""))

        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is not None and user_id is not None:
            try:
                from kait_os_main.core.runtime.service_ports import get_user_env_service

                listed = await get_user_env_service().list_env(db, user_id, include_secrets=False)
                variables = listed.get("variables") if isinstance(listed, dict) else None
                if isinstance(variables, list):
                    for item in variables:
                        if isinstance(item, dict) and item.get("key"):
                            keys.add(str(item["key"]))
            except Exception as exc:
                # Capability discovery should remain best-effort. Actual provider
                # execution still resolves secrets through the HTTP/env resolver.
                logger.debug("World user env key discovery failed: %s", exc)
        return keys

    def _extract_db(self, context: WorldRuntimeContext | None) -> object:
        return self._tool_context(context).get("db")

    def _is_missing_world_binding_table_error(self, exc: Exception) -> bool:
        message = str(exc)
        if "world_binding_sets" not in message:
            return False
        lowered = message.lower()
        return (
            "undefinedtableerror" in lowered
            or "relation" in lowered
            or "does not exist" in lowered
            or "no such table" in lowered
        )

    def _storage_unavailable_error(self, action: str) -> dict[str, object]:
        return world_error(
            action,
            "storage_unavailable",
            "world binding set storage is unavailable because database schema is not applied",
            detail={"table": "world_binding_sets"},
        )

    def _build_binding_set_payload(self, record: object) -> dict[str, object]:
        return binding_set_to_payload(record)

    @staticmethod
    def _with_binding_resolution(
        payload: dict[str, object],
        *,
        source: str,
        requested: str | None = None,
        processor_id: object = None,
    ) -> dict[str, object]:
        resolved = dict(payload)
        resolution: dict[str, object] = {"source": source}
        if requested:
            resolution["requested_binding_set"] = requested
        if processor_id not in (None, ""):
            resolution["processor_id"] = str(processor_id)
        resolved["binding_resolution"] = resolution
        return resolved

    async def _resolve_runtime_binding_payload(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object] | None:
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        requested = str(params.get("binding_set") or "").strip()
        if db is None or user_id is None:
            if requested and requested != DEFAULT_BINDING_SET_NAME:
                return None
            return self._with_binding_resolution(
                self._build_binding_set_payload(_InMemoryBindingSet()),
                source="in_memory_default",
                requested=requested or None,
            )

        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            if requested:
                record = await crud_world_binding_sets.get_binding_set(db, user_id, requested)
                return (
                    self._with_binding_resolution(
                        self._build_binding_set_payload(record),
                        source="explicit_binding_set",
                        requested=requested,
                    )
                    if record is not None
                    else None
                )

            world_config = await load_world_config(self._tool_context(context))
            preferred_binding_set = str(world_config.preferred_binding_set or "").strip()
            if preferred_binding_set:
                record = await crud_world_binding_sets.get_binding_set(db, user_id, preferred_binding_set)
                return (
                    self._with_binding_resolution(
                        self._build_binding_set_payload(record),
                        source="connector_profile_preferred_binding",
                        requested=preferred_binding_set,
                    )
                    if record is not None
                    else None
                )

            processor_record = await self._resolve_current_processor(db=db, user_id=user_id, context=context)
            if processor_record is not None:
                world_cfg = dict((processor_record.config or {}).get("world") or {})
                active_binding_set_id = str(world_cfg.get("active_binding_set_id") or "").strip()
                if active_binding_set_id:
                    record = await crud_world_binding_sets.get_binding_set(db, user_id, active_binding_set_id)
                    if record is not None:
                        return self._with_binding_resolution(
                            self._build_binding_set_payload(record),
                            source="processor_active_binding",
                            processor_id=getattr(processor_record, "processor_id", None),
                        )
                active_binding_set = str(world_cfg.get("active_binding_set") or "").strip()
                if active_binding_set:
                    record = await crud_world_binding_sets.get_binding_set(db, user_id, active_binding_set)
                    if record is not None:
                        return self._with_binding_resolution(
                            self._build_binding_set_payload(record),
                            source="processor_active_binding_legacy_name",
                            processor_id=getattr(processor_record, "processor_id", None),
                        )

            records = await crud_world_binding_sets.get_binding_sets(db, user_id, active_only=True)
            default_record = next((item for item in records if bool(getattr(item, "is_default", False))), None)
            if default_record is not None:
                return self._with_binding_resolution(
                    self._build_binding_set_payload(default_record),
                    source="user_default",
                )

            record = await crud_world_binding_sets.get_binding_set(db, user_id, DEFAULT_BINDING_SET_NAME)
            if record is not None:
                return self._with_binding_resolution(
                    self._build_binding_set_payload(record),
                    source="named_default_fallback",
                    requested=DEFAULT_BINDING_SET_NAME,
                )
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                if requested and requested != DEFAULT_BINDING_SET_NAME:
                    return None
                return self._with_binding_resolution(
                    self._build_binding_set_payload(_InMemoryBindingSet()),
                    source="in_memory_default",
                    requested=requested or None,
                )
            raise

        return self._with_binding_resolution(
            self._build_binding_set_payload(_InMemoryBindingSet()),
            source="in_memory_default",
        )

    async def _resolve_current_processor(self, *, db: object, user_id: object, context: WorldRuntimeContext | None) -> ProcessorUnit | None:
        runtime_context = self._tool_context(context)
        processor_id = runtime_context.get("processor_id") or runtime_context.get("current_processor_id")
        if not processor_id:
            processor = runtime_context.get("processor")
            processor_id = getattr(processor, "processor_id", None) if processor is not None else None
        if not processor_id:
            return None
        stmt = select(ProcessorUnit).where(and_(ProcessorUnit.user_id == user_id, ProcessorUnit.processor_id == processor_id))
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def _capabilities(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        binding_payload = await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload is None:
            binding_payload = build_default_binding_set_payload()
        matrix = build_world_capability_matrix(binding_payload=binding_payload, available_env_keys=await self._available_env_keys(context))
        status_counts: dict[str, int] = {}
        for row in matrix["paths"]:
            status = str(row.get("status") or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
        data = {
            "paths": matrix["paths"],
            "slots": matrix["slots"],
            "binding_set": matrix["binding_set"],
            "status_counts": status_counts,
        }
        return world_success("capabilities", data, summary="resolved World capability matrix")

    async def _resolve(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        route = self._resolve_requested_route(params)
        if not route:
            return world_error("resolve", "missing_route", "resolve requires route or a request operation/action")
        if route not in WORLD_ROUTES:
            return world_error("resolve", "unsupported_route", f"unsupported world route: {route}", route=route)
        binding_payload = await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload is None:
            return world_error("resolve", "no_binding", f"binding set not found: {params.get('binding_set')}", route=route)
        binding_payload = self._apply_engine_override(binding_payload, route, params)
        matrix = build_world_capability_matrix(binding_payload=binding_payload, available_env_keys=await self._available_env_keys(context))
        row = next((item for item in matrix["paths"] if item["path"] == route), None)
        if row is None:
            return world_error("resolve", "unsupported_route", f"unsupported world route: {route}", route=route)
        return world_success("resolve", row, route=route, summary=f"resolved {route}")

    async def _run(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        route = self._resolve_requested_route(params)
        if not route:
            return world_error("run", "missing_route", "run requires route or request.operation")
        operation = self._operation_for_route(route)
        if not operation:
            return world_error("run", "unsupported_route", f"unsupported world route: {route}", route=route)
        run_params = dict(params)
        run_params["action"] = operation
        result = await self._execute_action(operation, run_params, context=context)
        wrapped = dict(result)
        wrapped["action"] = "run"
        if result.get("success") is not True:
            detail = dict(result.get("detail") or {})
            detail.setdefault("operation", operation)
            wrapped["detail"] = detail
            return wrapped
        data = dict(result.get("data") or {})
        data.setdefault("operation", operation)
        wrapped["data"] = data
        wrapped["summary"] = f"world run executed {operation}"
        return wrapped

    async def _execute_action(self, action: str, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        if action == "time":
            return self._time(params)
        if action == "calculate":
            return self._calculate(params)
        if action == "find":
            return await self._find(params, context=context)
        if action == "passages":
            return await self._passages(params, context=context)
        return await self._execute_provider_action(action, params, context=context)

    async def _execute_provider_action(self, action: str, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        route = self._resolve_requested_route({**params, "action": action}) or WORLD_OPERATION_ROUTES.get(action)
        if not route:
            return world_error(action, "unsupported_action_route", f"world action has no route: {action}")
        request = self._request(params)
        options = self._options(params)
        if action in {"search", "image_search"} and not str(request.get("query") or "").strip():
            return world_error(action, "missing_query", "query is required", route=route)
        if action == "image_search" and options.get("image_mode", "ranked") not in ("ranked", "reference"):
            return world_error(action, "invalid_image_mode", "options.image_mode must be ranked or reference", route=route)
        if action == "open":
            raw_url = str(request.get("url") or "").strip()
            if not raw_url:
                return world_error(action, "missing_url", "url is required", route=route)
            try:
                request["url"] = public_read_url(raw_url)
            except ReaderError as exc:
                return world_error(action, exc.code, str(exc), route=route, detail=exc.detail)
            url_result = await validate_world_url(str(request["url"]))
            if not url_result.ok:
                return world_error(action, str(url_result.error_code), str(url_result.error), route=route, detail=url_result.detail)
        binding_payload = await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload is None:
            return world_error(action, "no_binding", f"binding set not found: {params.get('binding_set')}", route=route)
        # Preserve explicit engines, named bindings, and provider-specific extraction
        # options. The ordinary default URL read is a separate, credential-free policy.
        if action == "open" and route == "URL->DOCUMENT" and self._use_public_read_policy(params, binding_payload, request, options):
            return await self._open_public_document(route, request, options, context=context)
        available_env_keys = await self._available_env_keys(context)
        resolved_rows = await self._resolve_execution_rows(
            action,
            params,
            route,
            context=context,
            binding_payload=binding_payload,
            available_env_keys=available_env_keys,
        )
        if isinstance(resolved_rows, dict):
            return resolved_rows
        if not resolved_rows:
            return world_error(action, "runtime_unavailable", "world route unavailable", route=route)

        available_rows = [row for row in resolved_rows if isinstance(row, dict) and row.get("status") == "available"]
        if not available_rows:
            return self._route_unavailable_error(action, route, resolved_rows[0])

        executor = self._build_executor(context)
        owner_manual = get_utcp_manual("world", enforce_policy=False) or {"name": "world", "category": "world"}
        explicit_engine = self._has_engine_override(params)
        last_error: dict[str, object] | None = None

        for row in resolved_rows:
            if not isinstance(row, dict) or row.get("status") != "available":
                continue
            route_payload = row.get("resolved_route") or {}
            descriptor = self._registry.get_route(str(route_payload.get("route_id") or ""))
            engine_id = str((row.get("selected_engine") or {}).get("engine_id") or "")
            engine = self._registry.get_engine(engine_id)
            if descriptor is None:
                last_error = world_error(action, "provider_dependency_missing", "resolved route is not registered", route=route, engine=engine)
                if explicit_engine:
                    return last_error
                continue
            if descriptor.dependency_kind == "adapter" and descriptor.target_ref == "contextdev_scrape":
                normalized = await self._open_contextdev_document(route, request, options, context=context)
                # Context.dev is an additional reader, not the final authority: a
                # failure here must still fall through to the remaining readers.
                if normalized.get("success") is not True:
                    last_error = normalized
                    if explicit_engine or normalized.get("error_code") == "login_required":
                        return last_error
                    continue
            elif descriptor.dependency_kind == "adapter" and descriptor.target_ref == "jina_reader":
                normalized = await self._open_jina_document(route, request, options, context=context)
                # As the last public reader this is the definitive outcome. Do not
                # retry a target block/challenge through other extraction services.
                if normalized.get("success") is not True:
                    return normalized
            else:
                normalized = await self._execute_utcp_provider(
                    action, route, engine, descriptor, request, options, owner_manual, executor, context,
                )
                if normalized.get("success") is not True:
                    last_error = normalized
                    if explicit_engine or normalized.get("error_code") == "login_required":
                        return last_error
                    continue
            primary_engine_id = str(((resolved_rows[0] or {}).get("selected_engine") or {}).get("engine_id") or "")
            if engine_id and primary_engine_id and engine_id != primary_engine_id:
                warnings = list(normalized.get("warnings") or [])
                warnings.append({
                    "code": "world_engine_fallback",
                    "message": f"Selected engine {primary_engine_id} was unavailable or failed; used {engine_id}.",
                    "from_engine": primary_engine_id,
                    "to_engine": engine_id,
                })
                normalized["warnings"] = warnings
            return normalized

        return last_error or self._route_unavailable_error(action, route, resolved_rows[0])

    async def _execute_utcp_provider(self, action, route, engine, descriptor, request, options, owner_manual, executor, context):
        dependency_manual_name = descriptor.dependency_manual_name or descriptor.target_ref
        dependency_manual = get_utcp_manual(dependency_manual_name, enforce_policy=False)
        if dependency_manual is None:
            return world_error(action, "provider_dependency_missing", f"backend dependency manual not found: {dependency_manual_name}", route=route, engine=engine)
        detail = {"target_ref": descriptor.target_ref}
        try:
            mapped_args = self._map_dependency_args(descriptor.target_ref, request, options)
        except ValueError as exc:
            return world_error(action, "unsupported_provider_option", str(exc), route=route, engine=engine, detail=detail)
        try:
            if action in {"search", "image_search"}:
                dependency_result = await self._cached_search_dependency(
                    action, engine, mapped_args, executor, owner_manual, dependency_manual, context,
                )
            else:
                dependency_result = await executor.execute_internal_dependency(
                    permission_owner_manual=owner_manual, dependency_manual=dependency_manual,
                    args=mapped_args, context=self._tool_context(context),
                )
        except Exception as exc:
            return world_error(action, "runtime_unavailable", redact_links(str(exc)), route=route, engine=engine, detail=detail)
        if isinstance(dependency_result, dict) and dependency_result.get("success") is False:
            error_code = dependency_result.get("error_code") or dependency_result.get("code") or "provider_dependency_failed"
            error_message = dependency_result.get("error") or dependency_result.get("message") or "backend dependency failed"
            return world_error(action, str(error_code), redact_links(str(error_message)), route=route, engine=engine, detail=detail)
        return await self._normalize_dependency_result(action, route, engine, dependency_result, request, options)

    async def _cached_search_dependency(self, action, engine, mapped_args, executor, owner_manual, dependency_manual, context):
        """Reuse a billed search payload for the same session+args; never cache failures."""
        scope = self._reader_scope(context)
        if scope is None:
            return await executor.execute_internal_dependency(
                permission_owner_manual=owner_manual, dependency_manual=dependency_manual,
                args=mapped_args, context=self._tool_context(context),
            )
        cache_key = SearchResultCache.key(scope, str(getattr(engine, "engine_id", "") or action), mapped_args)

        async def fetch() -> dict[str, object]:
            return await executor.execute_internal_dependency(
                permission_owner_manual=owner_manual, dependency_manual=dependency_manual,
                args=mapped_args, context=self._tool_context(context),
            )

        result, cache_hit = await self._search_cache.get_or_fetch(cache_key, fetch)
        if cache_hit and isinstance(result, dict):
            # Shallow copy so normalization cannot mutate the cached payload.
            result = {**result, "_world_search_cache_hit": True}
        return result

    def _use_public_read_policy(self, params, binding_payload, request, options) -> bool:
        provider_options = {"extract_depth", "only_main_content", "chunks_per_source", "include_images", "include_favicon", "include_usage", "timeout"}
        routes = binding_payload.get("route_selections") or {}
        return (not self._has_engine_override(params)
                and not params.get("binding_set")
                and binding_payload.get("name") == DEFAULT_BINDING_SET_NAME
                and routes.get("URL->DOCUMENT") == "tavily.extract"
                and not request.get("query")
                and not provider_options.intersection(options))

    async def _open_public_document(self, route, request, options, *, context):
        try:
            controls = reader_options(request, options)
        except ReaderError as exc:
            return world_error("open", exc.code, str(exc), route=route, detail=exc.detail)
        if controls.respond_with is None and controls.token_budget is None and not controls.no_cache:
            try:
                url = str(request["url"])
                document, cache_hit = await self._direct_read_cache.read(
                    url, controls, scope=self._reader_scope(context), fetch=lambda: read_public_page(url, controls.timeout_ms),
                )
            except ReaderError as exc:
                if exc.code in {"login_required", "signed_url_not_supported", "blocked_private_url"}:
                    return world_error("open", exc.code, str(exc), route=route, detail=exc.detail)
                direct_error = exc.code
            else:
                return self._publish_document(route, {"engine_id": "http.direct", "provider": "direct", "display_name": "Public HTTP"},
                                              str(request["url"]), document.title, document.content, document.content_type,
                                              final_url=document.final_url, retrieved_at=document.retrieved_at, max_chars=controls.max_chars,
                                              warnings=({"code": "reader_session_cache_hit"},) if cache_hit else ())
            result = await self._open_jina_document(route, request, options, context=context)
            if result.get("success"):
                warning = {"code": "world_engine_fallback", "from_engine": "http.direct", "to_engine": "jina.reader", "reason": direct_error}
                result["warnings"].append(warning)
                result["data"]["document"]["warnings"].append(warning)
            return result
        return await self._open_jina_document(route, request, options, context=context)

    def _reader_scope(self, context) -> tuple[str, str] | None:
        session_id = self._tool_context(context).get("session_id")
        user_id = self._extract_user_id(context)
        return (str(user_id), str(session_id)) if user_id and session_id else None

    async def _open_jina_document(self, route, request, options, *, context):
        engine = self._registry.get_engine("jina.reader")
        unsupported = {"extract_depth", "only_main_content", "chunks_per_source", "include_images", "include_favicon", "include_usage", "timeout"}
        try:
            if request.get("query") or unsupported.intersection(options):
                raise ReaderError("unsupported_provider_option", "Jina cannot enforce the requested extraction options.")
            controls = reader_options(request, options)
            runtime = self._tool_context(context)
            user_id = self._extract_user_id(context)
            scope = self._reader_scope(context)
            key = os.getenv("JINA_API_KEY")
            if runtime.get("db") is not None and user_id is not None:
                from kait_os_main.core.runtime.service_ports import get_user_env_service
                key = await get_user_env_service().get_env(runtime["db"], user_id, "JINA_API_KEY", key)
            key = key.strip() or None if isinstance(key, str) else None
            if key and (not key.isascii() or any(not 33 <= ord(char) <= 126 for char in key)):
                raise ReaderError("reader_invalid_key_configuration", "The configured Jina key is invalid.")
            url = str(request["url"])
            document, cache_hit = await self._jina_reader.read(url, controls, api_key=key, scope=scope)
        except ReaderError as exc:
            return world_error("open", exc.code, str(exc), route=route, engine=engine, detail=exc.detail)
        warnings = list(document.warnings)
        if cache_hit:
            warnings.append({"code": "reader_session_cache_hit", "message": "Reused this session's Jina result without another request."})
        return self._publish_document(route, engine, url, document.title, document.content, document.content_type,
                                      final_url=document.final_url, retrieved_at=document.retrieved_at,
                                      max_chars=controls.max_chars, warnings=warnings)

    async def _open_contextdev_document(self, route, request, options, *, context):
        engine = self._registry.get_engine("context.dev")
        try:
            if request.get("query"):
                raise ReaderError("unsupported_provider_option", "Context.dev scrape does not take a query.")
            controls = reader_options(request, options)
            context_dev_validate_options(controls)
            runtime = self._tool_context(context)
            user_id = self._extract_user_id(context)
            scope = self._reader_scope(context)
            key = os.getenv(CONTEXT_DEV_API_KEY_ENV)
            if runtime.get("db") is not None and user_id is not None:
                from kait_os_main.core.runtime.service_ports import get_user_env_service
                key = await get_user_env_service().get_env(runtime["db"], user_id, CONTEXT_DEV_API_KEY_ENV, key)
            key = key.strip() or None if isinstance(key, str) else None
            if key and (not key.isascii() or any(not 33 <= ord(char) <= 126 for char in key)):
                raise ReaderError("reader_invalid_key_configuration", "The configured Context.dev key is invalid.")
            url = str(request["url"])
            document, cache_hit = await self._contextdev_reader.read(url, controls, api_key=key, scope=scope)
        except ReaderError as exc:
            return world_error("open", exc.code, str(exc), route=route, engine=engine, detail=exc.detail)
        warnings = list(document.warnings)
        if cache_hit:
            warnings.append({"code": "reader_session_cache_hit", "message": "Reused this session's Context.dev result without another request."})
        return self._publish_document(route, engine, url, document.title, document.content, document.content_type,
                                      final_url=document.final_url, retrieved_at=document.retrieved_at,
                                      max_chars=controls.max_chars, warnings=warnings)

    def _has_engine_override(self, params: WorldParams) -> bool:
        options = self._options(params)
        return str(params.get("route") or "").strip().lower() == "jina_reader" or bool(str(params.get("engine") or options.get("engine") or "").strip())

    def _route_unavailable_error(self, action: str, route: str, row: dict[str, object]) -> dict[str, object]:
        return world_error(
            action,
            str(row.get("reason_code") or "runtime_unavailable"),
            str(row.get("reason") or "world route unavailable"),
            route=route,
            detail=row,
        )

    async def _resolve_execution_rows(
        self,
        action: str,
        params: WorldParams,
        route: str,
        *,
        context: WorldRuntimeContext | None,
        binding_payload: dict[str, object],
        available_env_keys: set[str],
    ) -> list[dict[str, object]] | dict[str, object]:
        def resolve_row(engine_id: str | None = None) -> dict[str, object] | None:
            selected_payload = self._apply_engine_override(
                binding_payload,
                route,
                {"engine": engine_id} if engine_id else params,
            )
            matrix = build_world_capability_matrix(
                binding_payload=selected_payload,
                available_env_keys=available_env_keys,
            )
            row = next((item for item in matrix["paths"] if item["path"] == route), None)
            return dict(row) if isinstance(row, dict) else None

        primary_row = resolve_row()
        if primary_row is None:
            return world_error(action, "unsupported_route", f"unsupported world route: {route}", route=route)
        rows: list[dict[str, object]] = [primary_row]
        if self._has_engine_override(params):
            return rows

        seen_engine_ids = {
            str((primary_row.get("selected_engine") or {}).get("engine_id") or "")
        }
        for candidate in self._registry.list_candidate_engines(route):
            if candidate.metadata.get("explicit_selection_only"):
                continue
            if candidate.engine_id in seen_engine_ids:
                continue
            fallback_row = resolve_row(candidate.engine_id) or {}
            if fallback_row.get("status") == "available":
                rows.append(fallback_row)
                seen_engine_ids.add(candidate.engine_id)
        return rows

    def _build_executor(self, context: WorldRuntimeContext | None) -> object:
        execution_context = self._tool_context(context)
        executor = execution_context.get("tool_executor")
        if executor is not None:
            return executor
        return ToolExecutorService(
            db=execution_context.get("db"),
            user=execution_context.get("user") or execution_context.get("user_id"),
            session_id=execution_context.get("session_id"),
            ai_instance_id=execution_context.get("ai_instance_id"),
        )

    def _time(self, params: WorldParams) -> dict[str, object]:
        request = self._request(params)
        try:
            tz = self._resolve_timezone(request)
        except ValueError as exc:
            return world_error("time", "invalid_time_query", str(exc), route="TIME_QUERY->TIME_SNAPSHOT", engine=self._registry.get_engine("local.time"))
        now = datetime.now(tz).replace(microsecond=0)
        utc_offset = now.strftime("%z")
        formatted_offset = f"{utc_offset[:3]}:{utc_offset[3:]}" if utc_offset else "+00:00"
        data = {
            "timezone": str(request.get("timezone") or getattr(tz, "key", None) or "fixed_offset"),
            "utc_offset": formatted_offset,
            "iso": now.isoformat(),
            "date": now.date().isoformat(),
            "time": now.time().isoformat(),
        }
        return world_success(
            "time",
            {"snapshot": data},
            route="TIME_QUERY->TIME_SNAPSHOT",
            engine=self._registry.get_engine("local.time"),
            external_content=external_content_metadata(kind="time", provider="local", untrusted=False),
            summary=f"world time resolved for {data['timezone']}",
        )

    def _calculate(self, params: WorldParams) -> dict[str, object]:
        request = self._request(params)
        expression = str(request.get("expression") or "").strip()
        try:
            value = evaluate_safe_expression(expression)
        except SafeCalculationError as exc:
            return world_error("calculate", exc.code, str(exc), route="EXPRESSION->CALCULATION_RESULT", engine=self._registry.get_engine("local.calculate"))
        except Exception as exc:
            return world_error("calculate", "calculation_failed", str(exc), route="EXPRESSION->CALCULATION_RESULT", engine=self._registry.get_engine("local.calculate"))
        data = {
            "expression": expression,
            "value": value,
            "result_text": _format_number(value),
        }
        return world_success(
            "calculate",
            {"calculation": data},
            route="EXPRESSION->CALCULATION_RESULT",
            engine=self._registry.get_engine("local.calculate"),
            external_content=external_content_metadata(kind="calculation", provider="local", untrusted=False),
            summary=f"calculated {expression}",
        )

    async def _find(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        request = self._request(params)
        text = str(request.get("text") or "")
        url = str(request.get("url") or "").strip()
        title = None
        source_provider = "local"
        source_retrieved_at: str | None = None
        opened_source: dict[str, object] | None = None
        ref_id = "world_doc_1"
        source_id = ref_id
        if not text and url:
            opened = await self._execute_provider_action("open", {**params, "action": "open", "request": {"url": url}}, context=context)
            if opened.get("success") is False:
                return opened
            document = (((opened.get("data") or {}).get("document") or {}))
            text = unwrap_world_untrusted_content(str(document.get("content") or ""))
            ref_id = str(document.get("ref_id") or ref_id)
            source_id = ref_id
            title = document.get("title") if isinstance(document, dict) else None
            source_retrieved_at = str(opened.get("retrieved_at") or "") or None
            engine_payload = opened.get("engine") if isinstance(opened.get("engine"), dict) else {}
            source_provider = str(engine_payload.get("provider") or source_provider)
            opened_sources = opened.get("sources") if isinstance(opened.get("sources"), list) else []
            if opened_sources and isinstance(opened_sources[0], dict):
                opened_source = dict(opened_sources[0])
                url = str(opened_source.get("url") or url)
                title = title or opened_source.get("title")
        pattern = str(request.get("pattern") or "").strip()
        if not text:
            return world_error("find", "missing_document", "find requires request.text or request.url", route="DOCUMENT->MATCH_SPANS", engine=self._registry.get_engine("local.find"))
        if not pattern:
            return world_error("find", "missing_pattern", "pattern is required", route="DOCUMENT->MATCH_SPANS", engine=self._registry.get_engine("local.find"))
        case_sensitive = bool(request.get("case_sensitive", False))
        max_matches = _coerce_positive_int(request.get("max_matches"), default=20, maximum=200)
        matches, citations = find_literal_matches(
            text,
            pattern,
            case_sensitive=case_sensitive,
            max_matches=max_matches,
            ref_id=ref_id,
            source_id=source_id,
            url=url or None,
            title=str(title or "") or None,
            provider=source_provider,
            retrieved_at=source_retrieved_at,
        )
        data = {"pattern": pattern, "case_sensitive": case_sensitive, "matches": matches, "match_count": len(matches)}
        refs = [{"ref_id": ref_id, "scope": "response_local"}] if citations else []
        return world_success(
            "find",
            data,
            route="DOCUMENT->MATCH_SPANS",
            engine=self._registry.get_engine("local.find"),
            citations=citations,
            refs=refs,
            sources=[opened_source] if opened_source is not None else None,
            external_content=external_content_metadata(
                kind="find",
                provider=source_provider,
                untrusted=opened_source is not None,
            ),
            answer_citation_mode=answer_citation_mode_payload() if citations else None,
            summary=f"found {len(matches)} match(es)",
        )

    async def _passages(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        """Select query-relevant passages from an opened document, keeping citation spans."""
        from .passages import DEFAULT_MAX_PASSAGES, MAX_MAX_PASSAGES, build_passage_rows, rank_passages, split_passages

        request = self._request(params)
        options = self._options(params)
        query = str(request.get("query") or "").strip()
        text = str(request.get("text") or "")
        url = str(request.get("url") or "").strip()
        title = None
        source_provider = "local"
        source_retrieved_at: str | None = None
        opened_source: dict[str, object] | None = None
        ref_id = "world_doc_1"
        if not text and url:
            opened = await self._execute_provider_action("open", {**params, "action": "open", "request": {"url": url}}, context=context)
            if opened.get("success") is False:
                return opened
            document = (((opened.get("data") or {}).get("document") or {}))
            text = unwrap_world_untrusted_content(str(document.get("content") or ""))
            ref_id = str(document.get("ref_id") or ref_id)
            title = document.get("title") if isinstance(document, dict) else None
            source_retrieved_at = str(opened.get("retrieved_at") or "") or None
            engine_payload = opened.get("engine") if isinstance(opened.get("engine"), dict) else {}
            source_provider = str(engine_payload.get("provider") or source_provider)
            opened_sources = opened.get("sources") if isinstance(opened.get("sources"), list) else []
            if opened_sources and isinstance(opened_sources[0], dict):
                opened_source = dict(opened_sources[0])
                url = str(opened_source.get("url") or url)
                title = title or opened_source.get("title")
        if not text:
            return world_error("passages", "missing_document", "passages requires request.text or request.url", route="DOCUMENT->RELEVANT_PASSAGES", engine=self._registry.get_engine("local.passages"))
        if not query:
            return world_error("passages", "missing_query", "query is required", route="DOCUMENT->RELEVANT_PASSAGES", engine=self._registry.get_engine("local.passages"))
        limit = _coerce_positive_int(request.get("max_passages") or options.get("max_passages"), default=DEFAULT_MAX_PASSAGES, maximum=MAX_MAX_PASSAGES)
        target_chars = _coerce_positive_int(options.get("target_chars"), default=900, maximum=1800)
        passages = split_passages(text, target_chars=target_chars)
        if not passages:
            return world_error("passages", "empty_document", "document has no text to select passages from", route="DOCUMENT->RELEVANT_PASSAGES", engine=self._registry.get_engine("local.passages"))
        ranked, method, candidate_count = await rank_passages(query, passages, limit=limit)
        rows, citations = build_passage_rows(
            ranked, text=text, ref_id=ref_id, source_id=ref_id, url=url or None,
            title=str(title or "") or None, provider=source_provider, retrieved_at=source_retrieved_at,
        )
        evidence_rows = passage_evidence_rows(
            rows, query=query, url=url or None, retrieved_at=source_retrieved_at,
        )
        data = {
            "query": query,
            "ranking": method,
            "passage_count": len(rows),
            "passage_total": len(passages),
            "candidate_count": candidate_count,
            "document_char_count": len(text),
            "passages": rows,
            "evidence": evidence_rows,
        }
        return world_success(
            "passages",
            data,
            route="DOCUMENT->RELEVANT_PASSAGES",
            engine=self._registry.get_engine("local.passages"),
            citations=citations,
            refs=[{"ref_id": ref_id, "scope": "response_local"}] if citations else [],
            sources=[opened_source] if opened_source is not None else None,
            external_content=external_content_metadata(kind="passages", provider=source_provider, untrusted=opened_source is not None),
            answer_citation_mode=answer_citation_mode_payload() if citations else None,
            summary=f"selected {len(rows)} passage(s) by {method}",
        )

    def _map_dependency_args(self, target_ref: str, request: dict[str, object], options: dict[str, object]) -> dict[str, object]:
        if target_ref in {"brave_web_search", "brave_image_search"}:
            return map_brave_search_args(target_ref, request, options)

        safe_search = request.get("safe_search")
        if safe_search is None:
            safe_search = options.get("safe_search")
        if safe_search is not None:
            if isinstance(safe_search, str):
                value = safe_search.strip().lower()
                if value not in {"active", "off", "moderate", "strict"}:
                    raise ValueError("safe_search must be active, off, moderate or strict.")
                safe_search = value != "off"
            elif not isinstance(safe_search, bool):
                raise ValueError("safe_search must be active, off, moderate or strict (or a legacy boolean).")
            if target_ref not in {"tavily_search", "tavily_image_search", "serpapi_image_search"}:
                raise ValueError(f"{target_ref} does not support the requested safe_search constraint.")

        max_results = request.get("max_results")
        if max_results is None:
            max_results = options.get("max_results")
        if target_ref in {"tavily_search", "tavily_image_search"} and max_results is not None:
            if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 20:
                raise ValueError("Tavily max_results must be an integer in 1..20; World does not silently clamp it.")
        # Resolve each constraint once. Request wins over options, including an
        # explicit empty list; canonical include_domains wins over its alias.
        def domain_option(*keys: str) -> object:
            for scope in (request, options):
                for key in keys:
                    if key in scope and scope[key] is not None:
                        return scope[key]
            return None

        include_domains = domain_option("include_domains", "domains")
        exclude_domains = domain_option("exclude_domains")
        if (include_domains or exclude_domains) and target_ref not in {"exa_search", "tavily_search", "tavily_image_search"}:
            raise ValueError(f"{target_ref} does not support World domain constraints; choose Exa or Tavily explicitly.")
        if target_ref == "tavily_search" and safe_search is not None:
            depth = str(options.get("search_depth") or "basic").strip().lower()
            if depth in {"fast", "ultra-fast"}:
                raise ValueError("Tavily safe_search is not supported for fast or ultra-fast search_depth.")

        if target_ref == "exa_search":
            mapped: dict[str, object] = {"query": request.get("query")}
            if request.get("max_results") or options.get("max_results"):
                mapped["num_results"] = request.get("max_results") or options.get("max_results")
            if include_domains is not None:
                mapped["include_domains"] = include_domains
            if exclude_domains is not None:
                mapped["exclude_domains"] = exclude_domains
            return mapped
        if target_ref in {"tavily_search", "serper_search"}:
            mapped = {"query": request.get("query")}
            if target_ref == "serper_search":
                # Serper's endpoint uses a required URL path placeholder
                # (`https://google.serper.dev/{type}`). World search is the web
                # search route, so materialize the provider path value instead of
                # relying on schema-default injection by an outer executor.
                mapped["type"] = "search"
                if request.get("max_results") is not None:
                    mapped["num"] = request.get("max_results")
            for key in (
                "max_results",
                "topic",
                "time_range",
                "country",
                "start_date",
                "end_date",
            ):
                if request.get(key) is not None:
                    if target_ref == "serper_search" and key == "max_results":
                        continue
                    mapped[key] = request.get(key)
            if include_domains is not None:
                mapped["include_domains"] = include_domains
            if exclude_domains is not None:
                mapped["exclude_domains"] = exclude_domains
            # Keep provider-specific controls in options while still exposing a
            # compact high-level World surface. Tavily search returns snippets by
            # default; include_raw_content='markdown' deliberately asks for page
            # bodies on search results.
            for key in (
                "search_depth",
                "include_answer",
                "include_raw_content",
                "chunks_per_source",
                "include_images",
                "include_image_descriptions",
                "include_favicon",
                "auto_parameters",
                "exact_match",
            ):
                if options.get(key) is not None:
                    mapped[key] = options.get(key)
            if target_ref == "tavily_search" and max_results is not None:
                mapped["max_results"] = max_results
            if safe_search is not None:
                mapped["safe_search"] = safe_search
            return mapped
        if target_ref in {"tavily_image_search", "serpapi_image_search"}:
            mapped = {"query": request.get("query")}
            if target_ref == "tavily_image_search":
                if include_domains is not None:
                    mapped["include_domains"] = include_domains
                if exclude_domains is not None:
                    mapped["exclude_domains"] = exclude_domains
            if request.get("max_results") or options.get("max_results"):
                mapped["max_results"] = request.get("max_results") or options.get("max_results")
            if safe_search is not None:
                if target_ref == "serpapi_image_search":
                    mapped["safe"] = "active" if safe_search else "off"
                else:
                    mapped["safe_search"] = safe_search
            return mapped
        if target_ref == "tavily_extract":
            url_value = request.get("url")
            mapped = {"urls": url_value if isinstance(url_value, list) else [url_value]}
            if request.get("query") is not None:
                mapped["query"] = request.get("query")
            if request.get("format") is not None:
                mapped["format"] = request.get("format")
            for key in ("extract_depth", "chunks_per_source", "include_images", "include_favicon", "include_usage"):
                if options.get(key) is not None:
                    mapped[key] = options.get(key)
            timeout = options.get("timeout")
            if timeout is None and options.get("timeout_ms") is not None:
                try:
                    timeout = max(1.0, min(60.0, float(options.get("timeout_ms")) / 1000.0))
                except (TypeError, ValueError):
                    timeout = None
            if timeout is not None:
                mapped["timeout"] = timeout
            return mapped
        if target_ref == "firecrawl_scrape":
            mapped = {"url": request.get("url")}
            if request.get("format"):
                mapped["formats"] = [request.get("format")]
            if options.get("only_main_content") is not None:
                mapped["only_main_content"] = options.get("only_main_content")
            if options.get("timeout_ms") is not None:
                mapped["timeout"] = options.get("timeout_ms")
            return mapped
        return dict(request)

    async def _normalize_dependency_result(
        self,
        action: str,
        route: str,
        engine: object,
        dependency_result: object,
        request: dict[str, object],
        options: dict[str, object],
    ) -> dict[str, object]:
        payload = _extract_payload(dependency_result)
        cache_hit = isinstance(dependency_result, dict) and dependency_result.get("_world_search_cache_hit") is True
        if action == "open":
            return self._normalize_document_result(route, engine, payload, request)
        if action == "image_search":
            return self._normalize_image_result(route, engine, payload, request, options)
        return await self._normalize_search_result(route, engine, payload, request, options, cache_hit=cache_hit)

    async def _normalize_search_result(self, route: str, engine: object, payload: object, request: dict[str, object], options: dict[str, object], *, cache_hit: bool = False) -> dict[str, object]:
        raw_results = (
            brave_web_results(payload)
            if getattr(engine, "provider", None) == "brave"
            else _find_first_list(payload, ("results", "organic", "items"))
        )
        max_results_val = _coerce_positive_int(
            request.get("max_results") or options.get("max_results"),
            default=10,
            maximum=50,
        )
        results: list[dict[str, object]] = []
        sources: list[dict[str, object]] = []
        citations: list[dict[str, object]] = []
        refs: list[dict[str, object]] = []
        warnings: list[dict[str, object]] = []
        provider = getattr(engine, "provider", "world")
        retrieved_at = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        include_raw_requested = options.get("include_raw_content") not in (None, False, "", "false", "False")
        snippet_limit = _search_snippet_limit(options)
        truncated_refs: list[str] = []
        seen_result_keys: set[str] = set()
        text_kept: list[tuple[dict[str, object], str, set[str]]] = []
        duplicates_removed: list[dict[str, object]] = []
        candidates: list[tuple[dict[str, object], dict[str, object], object]] = []
        for index, item in enumerate(raw_results, start=1):
            if len(candidates) >= max_results_val:
                break
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or item.get("link") or "").strip()
            dedupe_key = _search_result_dedupe_key(url, item)
            if dedupe_key and dedupe_key in seen_result_keys:
                continue
            if dedupe_key:
                seen_result_keys.add(dedupe_key)
            snippet_value = item.get("snippet") or item.get("content") or item.get("description")
            if provider == "exa" and not (isinstance(snippet_value, str) and snippet_value.strip()):
                highlights = item.get("highlights")
                snippet_value = "\n".join(value for value in highlights if isinstance(value, str) and value.strip()) if isinstance(highlights, list) else None
                if not snippet_value:
                    snippet_value = next((value for key in ("summary", "text") if isinstance(value := item.get(key), str) and value.strip()), None)
            row: dict[str, object] = {
                "title": item.get("title") or item.get("name"),
                "url": url,
                "domain": _domain_from_url(url),
                "snippet": snippet_value,
                "published_at": _published_at_value(item),
                "score": item.get("score"),
                "source_type": item.get("source_type") or "unknown",
                "provider_rank": index,
            }
            # Same-domain near-duplicate check runs before any ref/citation is
            # minted, so a collapsed row never leaves a dangling citation.
            prior, similarity = text_duplicate_match(row, text_kept)
            if prior is not None:
                duplicates_removed.append(text_duplicate_row(row, prior, similarity))
                continue
            text_kept.append((row, *text_signature(snippet_value)))
            candidates.append((row, item, snippet_value))

        rerank_requested = _truthy_option(options.get("rerank"))
        outcome = await embedding_dedupe_and_relevance(
            str(request.get("query") or ""),
            [row for row, _, _ in candidates],
            rerank=rerank_requested,
        )
        if outcome.removed:
            duplicates_removed.extend(outcome.removed)
            kept_ids = {id(row) for row in outcome.kept}
            candidates = [entry for entry in candidates if id(entry[0]) in kept_ids]
        if rerank_requested and outcome.relevance:
            order = {id(row): position for position, row in enumerate(outcome.kept)}
            candidates.sort(key=lambda entry: order.get(id(entry[0]), len(order)))
            for row, _, _ in candidates:
                row["relevance"] = outcome.relevance.get(id(row))

        for row, item, snippet_value in candidates:
            ref_id = f"world_src_{len(results) + 1}"
            raw_content = item.get("raw_content")
            url = str(row.get("url") or "")
            snippet = snippet_value
            snippet_original_char_count: int | None = None
            if isinstance(snippet_value, str) and len(snippet_value) > snippet_limit:
                snippet_original_char_count = len(snippet_value)
                snippet = snippet_value[:snippet_limit]
            result: dict[str, object] = {"ref_id": ref_id, **row, "snippet": snippet}
            if snippet_original_char_count is not None:
                result["snippet_truncated"] = True
                result["snippet_char_count"] = len(str(snippet))
                result["snippet_original_char_count"] = snippet_original_char_count
                truncated_refs.append(ref_id)
            if include_raw_requested and isinstance(raw_content, str):
                raw_char_count = len(raw_content)
                result["raw_content_char_count"] = raw_char_count
                if raw_content.strip():
                    citation = build_citation_span(
                        ref_id=ref_id,
                        source_id=ref_id,
                        url=url,
                        title=str(result.get("title") or "") or None,
                        provider=provider,
                        retrieved_at=retrieved_at,
                        kind="search_raw_content",
                        text=raw_content,
                    )
                    result["raw_content"] = raw_content
                    result["citation_ref"] = citation["citation_ref"]
                    result["render_ref"] = citation["render_ref"]
                    citations.append(citation)
                    refs.append({"ref_id": ref_id, "scope": "response_local"})
                else:
                    warnings.append(
                        {
                            "code": "empty_search_raw_content",
                            "message": "Search result raw_content was requested but provider returned an empty body.",
                            "ref_id": ref_id,
                            "url": url,
                            "raw_content_char_count": raw_char_count,
                        }
                    )
            results.append(result)
            if url:
                sources.append({"source_id": ref_id, "title": result["title"], "url": url, "domain": result["domain"], "retrieved_at": retrieved_at, "provider": provider})
        if duplicates_removed:
            warnings.append(
                {
                    "code": "search_near_duplicates_removed",
                    "message": "Same-domain results with near-identical content were collapsed; the first occurrence was kept.",
                    "count": len(duplicates_removed),
                    "removed": duplicates_removed,
                }
            )
        if truncated_refs:
            # One aggregate warning: per-result rows repeated full URLs and cost
            # more payload than the text they were explaining. Per-result
            # snippet_* fields stay on each row for callers that need details.
            warnings.append(
                {
                    "code": "search_snippets_truncated",
                    "message": "Provider snippets exceeded the snippet limit; open the source URL for full evidence.",
                    "count": len(truncated_refs),
                    "ref_ids": truncated_refs,
                    "snippet_max_chars": snippet_limit,
                }
            )
        if cache_hit:
            warnings.append(
                {
                    "code": "world_search_cache_hit",
                    "message": "Reused this session's identical search result without another provider call.",
                }
            )
        max_age_days = _max_age_days(options)
        evidence_rows = search_evidence_rows(
            results,
            query=str(request.get("query") or ""),
            retrieved_at=retrieved_at,
            now=datetime.now(UTC),
            max_age_days=max_age_days,
        )
        freshness = freshness_summary(evidence_rows, max_age_days=max_age_days)
        coverage = coverage_summary(
            evidence_rows,
            query=str(request.get("query") or ""),
            result_count=len(results),
        )
        if freshness["verdict"] == "unknown" and evidence_rows:
            warnings.append(
                {
                    "code": "search_freshness_unknown",
                    "message": "No result carried a publish date; freshness could not be judged. Treat undated pages as possibly stale and prefer dated sources.",
                    "dated_count": freshness["dated_count"],
                    "undated_count": freshness["undated_count"],
                }
            )
        elif freshness["stale_count"]:
            warnings.append(
                {
                    "code": "search_results_stale",
                    "message": "Some results are older than max_age_days; check the date before relying on them.",
                    "stale_count": freshness["stale_count"],
                    "dated_count": freshness["dated_count"],
                    "oldest_age_days": freshness["oldest_age_days"],
                    "max_age_days": max_age_days,
                }
            )
        if coverage["verdict"] == "thin" and evidence_rows:
            warnings.append(
                {
                    "code": "search_coverage_thin",
                    "message": "Evidence coverage is thin; widen the query or add sources before answering.",
                    "result_count": coverage["result_count"],
                    "unique_domain_count": coverage["unique_domain_count"],
                    "query_coverage": coverage["query_coverage"],
                }
            )
        data: dict[str, object] = {
            "query": request.get("query"),
            "results": results,
            "evidence": evidence_rows,
            "freshness": freshness,
            "coverage": coverage,
        }
        provider_answer = payload.get("answer") if isinstance(payload, dict) else None
        if isinstance(provider_answer, str) and provider_answer.strip():
            # Provider synthesis is orientation only: it carries no line spans,
            # so it is never citable evidence and must stay labeled as such.
            data["provider_answer"] = {
                "text": provider_answer,
                "provider": provider,
                "citable": False,
                "note": "Provider-generated summary. Not a citable source; verify with results[].url or open.",
            }
        return world_success(
            "search",
            data,
            route=route,
            engine=engine,
            sources=sources,
            citations=citations,
            refs=refs,
            warnings=warnings,
            external_content=external_content_metadata(kind="search", provider=provider, untrusted=True),
            answer_citation_mode=answer_citation_mode_payload() if citations else None,
            summary=f"world search returned {len(results)} result(s)",
        )

    def _normalize_image_result(self, route: str, engine: object, payload: object, request: dict[str, object], options: dict[str, object]) -> dict[str, object]:
        raw_results = (
            brave_image_results(payload)
            if getattr(engine, "provider", None) == "brave"
            else _find_first_list(payload, ("images", "results", "items", "images_results"))
        )
        max_results_val = _coerce_positive_int(request.get("max_results") or options.get("max_results"), default=10, maximum=100)
        provider = getattr(engine, "provider", "world")
        images = select_images(raw_results, provider=provider, limit=max_results_val,
                               reference=options.get("image_mode") == "reference")
        retrieved = utc_now_iso()
        sources = [
            {"source_id": row["ref_id"], "title": row["title"], "url": row["source_url"],
             "domain": _domain_from_url(row["source_url"]), "retrieved_at": retrieved, "provider": provider}
            for row in images if row.get("source_url")
        ]
        return world_success("image_search", {"query": request.get("query"), "images": images}, route=route, engine=engine, sources=sources, external_content=external_content_metadata(kind="image_search", provider=provider, untrusted=True), summary=f"world image search returned {len(images)} result(s)")



    def _normalize_document_result(self, route: str, engine: object, payload: object, request: dict[str, object]) -> dict[str, object]:
        provider = getattr(engine, "provider", "world")
        document_payload = _first_mapping(payload, ("results", "documents", "items")) or payload
        source_url = None
        if provider == "firecrawl" and isinstance(document_payload, dict):
            # Only the exact provider document's metadata owns source identity;
            # links/actions nested elsewhere must not become its attribution.
            firecrawl_document = document_payload.get("data")
            if not isinstance(firecrawl_document, dict):
                firecrawl_document = document_payload
            metadata = firecrawl_document.get("metadata")
            if isinstance(metadata, dict):
                candidate = metadata.get("sourceURL")
                if isinstance(candidate, str) and candidate.strip():
                    source_url = candidate.strip()
        url = str(source_url or _first_string(document_payload, ("url", "source_url")) or request.get("url") or "")
        title = _first_string(document_payload, ("title",))
        content = _first_string_preserving_blank(document_payload, ("markdown", "raw_content", "content", "text")) or ""
        content_type = "markdown" if _has_string_key(document_payload, ("markdown", "raw_content")) else "text"
        try:
            check_page(status=None, title=title or "", body=content, warning="", final_url=url)
        except ReaderError as exc:
            return world_error("open", exc.code, str(exc), route=route, engine=engine, detail=exc.detail)
        return self._publish_document(route, engine, url, title, content, content_type)

    def _publish_document(self, route, engine, url, title, content, content_type, *,
                          final_url=None, retrieved_at=None, max_chars=None, warnings=()):
        provider = engine.get("provider") if isinstance(engine, dict) else getattr(engine, "provider", "world")
        retrieved_at = retrieved_at or utc_now_iso()
        url, final_url = redact_url(url), redact_url(final_url or url)
        title = redact_links(title or "") or None
        content = redact_links(content)
        # Untrusted page text reaches the model through this envelope. Strip invisible
        # carriers (variation-selector and filler runs) before the line map and
        # citation spans are built from it, so the text the model reads and the text
        # a citation quotes are the same text. Layout whitespace is preserved.
        content = strip_invisible_carriers(content)
        # Never let untrusted source text impersonate the envelope's delimiter.
        content = re.sub(r"<(?=/?world_untrusted_content\b)", "&lt;", content, flags=re.IGNORECASE)
        quality = assess_document_body_quality(content)
        if quality.error is not None:
            return world_error(
                "open",
                str(quality.error.get("code") or "empty_document_extracted"),
                str(quality.error.get("message") or "World provider returned no readable document body."),
                route=route,
                engine=engine,
                detail={
                    "url": url,
                    "provider": provider,
                    "char_count": quality.error.get("char_count", len(content)),
                },
            )
        # Report the pre-truncation length so a caller can tell a 38k page cut
        # to 20k apart from a 300k page cut to 20k, and decide whether to re-read.
        total_char_count = len(content)
        truncated = max_chars is not None and total_char_count > max_chars
        if content_type == "screenshot" and truncated:
            return world_error("open", "reader_screenshot_exceeds_max_chars", "The screenshot URL exceeds max_chars and cannot be truncated.", route=route, engine=engine)
        if truncated:
            content = content[:max_chars]
        warnings = [*warnings, *quality.warnings] if content_type != "screenshot" else list(warnings)
        wrapped_content = wrap_world_untrusted_content(content, kind="document", provider=provider, url=final_url)
        ref_id = "world_doc_1"
        line_map = build_document_line_map(content)
        citation = build_citation_span(
            ref_id=ref_id,
            source_id=ref_id,
            url=final_url,
            title=title,
            provider=provider,
            retrieved_at=retrieved_at,
            kind="document",
            text=content,
            line_map=line_map,
        )
        document = {
            "ref_id": ref_id,
            "url": url,
            "final_url": final_url,
            "title": title,
            "retrieved_at": retrieved_at,
            "provider": provider,
            "warnings": list(warnings),
            "content_type": content_type,
            "content": wrapped_content,
            "char_count": len(content),
            "total_char_count": total_char_count,
            "line_count": len(line_map),
            "line_map": line_map,
            "citation_ref": citation["citation_ref"],
            "render_ref": citation["render_ref"],
            "truncated": truncated,
        }
        sources = [{"source_id": ref_id, "title": title, "url": final_url, "domain": _domain_from_url(final_url), "retrieved_at": retrieved_at, "provider": provider}] if final_url else []
        return world_success(
            "open",
            {"document": document},
            route=route,
            engine=engine,
            sources=sources,
            citations=[citation],
            refs=[{"ref_id": ref_id, "scope": "response_local"}],
            warnings=warnings,
            external_content=external_content_metadata(kind="document", provider=provider, untrusted=True, wrapped=True),
            answer_citation_mode=answer_citation_mode_payload(),
            summary="world document opened",
        )

    def _request(self, params: WorldParams) -> dict[str, object]:
        request = params.get("request")
        return dict(request) if isinstance(request, dict) else {}

    def _options(self, params: WorldParams) -> dict[str, object]:
        options = params.get("options")
        return dict(options) if isinstance(options, dict) else {}

    def _resolve_requested_route(self, params: WorldParams) -> str | None:
        raw_route = str(params.get("route") or "").strip().upper()
        if raw_route == "JINA_READER":
            return "URL->DOCUMENT"
        if raw_route:
            return raw_route
        action = str(params.get("action") or "").strip().lower()
        if action in WORLD_OPERATION_ROUTES:
            return WORLD_OPERATION_ROUTES[action]
        request = self._request(params)
        operation = str(request.get("operation") or request.get("action") or "").strip().lower()
        return WORLD_OPERATION_ROUTES.get(operation)

    def _operation_for_route(self, route: str) -> str | None:
        for operation, candidate_route in WORLD_OPERATION_ROUTES.items():
            if candidate_route == route:
                return operation
        return None

    def _apply_engine_override(self, binding_payload: dict[str, object], route: str, params: WorldParams) -> dict[str, object]:
        options = self._options(params)
        engine_id = str(params.get("engine") or options.get("engine") or "").strip()
        if str(params.get("route") or "").strip().lower() == "jina_reader":
            engine_id = "jina.reader"
        if not engine_id:
            return binding_payload
        route_selections = dict(binding_payload.get("route_selections") or {})
        route_selections[route] = engine_id
        return {**binding_payload, "route_selections": route_selections}

    def _resolve_timezone(self, request: dict[str, object]) -> timezone:
        tz_name = str(request.get("timezone") or "").strip()
        if tz_name:
            try:
                return ZoneInfo(tz_name)
            except ZoneInfoNotFoundError as exc:
                raise ValueError(f"unknown timezone: {tz_name}") from exc
        offset = str(request.get("utc_offset") or "+00:00").strip().upper()
        if offset in {"Z", "UTC"}:
            return timezone.utc
        sign = 1
        if offset.startswith("-"):
            sign = -1
            offset = offset[1:]
        elif offset.startswith("+"):
            offset = offset[1:]
        if ":" in offset:
            hours_raw, minutes_raw = offset.split(":", 1)
        elif len(offset) == 4:
            hours_raw, minutes_raw = offset[:2], offset[2:]
        else:
            hours_raw, minutes_raw = offset, "0"
        try:
            hours = int(hours_raw)
            minutes = int(minutes_raw)
        except ValueError as exc:
            raise ValueError("utc_offset must look like +09:00") from exc
        if hours > 23 or minutes > 59:
            raise ValueError("utc_offset is out of range")
        return timezone(sign * timedelta(hours=hours, minutes=minutes))

    async def _list_binding_sets(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        del params
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            payload = [self._build_binding_set_payload(_InMemoryBindingSet())]
            return world_success("list_binding_sets", {"binding_sets": payload, "total": len(payload)}, summary="listed in-memory World binding sets")
        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            records = await crud_world_binding_sets.get_binding_sets(db, user_id)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                payload = [self._build_binding_set_payload(_InMemoryBindingSet())]
                return world_success(
                    "list_binding_sets",
                    {"binding_sets": payload, "total": len(payload), "storage_status": "missing_table"},
                    summary="listed runtime default World binding set because storage table is missing",
                )
            raise
        payload = [self._build_binding_set_payload(item) for item in records]
        return world_success("list_binding_sets", {"binding_sets": payload, "total": len(payload)})

    async def _get_binding_set(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        requested = str(params.get("binding_set") or params.get("name") or "").strip()
        if not requested:
            return world_error("get_binding_set", "missing_binding_set", "binding_set or name is required")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            if requested != DEFAULT_BINDING_SET_NAME:
                return world_error("get_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
            return world_success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            record = await crud_world_binding_sets.get_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                if requested == DEFAULT_BINDING_SET_NAME:
                    return world_success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
                return self._storage_unavailable_error("get_binding_set")
            raise
        if record is None and requested == DEFAULT_BINDING_SET_NAME:
            return world_success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
        if record is None:
            return world_error("get_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
        return world_success("get_binding_set", self._build_binding_set_payload(record))

    def _coerce_route_selections_from_params(self, raw_routes: object) -> dict[str, str]:
        route_selections, _storage_contract = normalize_route_selections_payload(raw_routes)
        return route_selections

    def _validate_route_selections(self, raw_routes: object) -> dict[str, object] | None:
        if raw_routes is None:
            return None
        if not isinstance(raw_routes, dict):
            return {"invalid_type": type(raw_routes).__name__}

        invalid_routes = sorted(str(route) for route in raw_routes if str(route).strip().upper() not in WORLD_ROUTES)
        route_selections, _storage_contract = normalize_route_selections_payload(raw_routes)
        unknown_engines = sorted(
            {engine_id for engine_id in route_selections.values() if self._registry.get_engine(engine_id) is None}
        )
        unsupported_route_engines = [
            {"route": route, "engine_id": engine_id}
            for route, engine_id in route_selections.items()
            if self._registry.get_engine(engine_id) is not None
            and self._registry.resolve_engine_route(engine_id, route) is None
        ]
        if not invalid_routes and not unknown_engines and not unsupported_route_engines:
            return None
        return {
            "invalid_routes": invalid_routes,
            "unknown_engines": unknown_engines,
            "unsupported_route_engines": unsupported_route_engines,
        }

    async def _upsert_binding_set(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        if params.get("user_id"):
            return world_error("upsert_binding_set", "owner_override_forbidden", "binding owner is derived from current authenticated user")
        requested = str(params.get("binding_set") or params.get("name") or "").strip()
        if not requested:
            return world_error("upsert_binding_set", "missing_binding_set", "binding_set or name is required")
        if "route_selections" in params and "bindings" in params:
            return world_error(
                "upsert_binding_set",
                "invalid_binding_set",
                "route_selections and bindings are aliases; provide only one",
                detail={"alias_conflict": ["route_selections", "bindings"]},
            )
        raw_routes = params.get("route_selections") if "route_selections" in params else params.get("bindings")
        route_error = self._validate_route_selections(raw_routes)
        if route_error is not None:
            return world_error(
                "upsert_binding_set",
                "invalid_binding_set",
                "route_selections contains invalid routes or engines",
                detail=route_error,
            )
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        route_selections = self._coerce_route_selections_from_params(raw_routes) or dict(build_default_binding_set_payload()["route_selections"])
        payload = WorldBindingSetCreate(
            name=requested,
            display_name=params.get("display_name"),
            description=params.get("description"),
            route_selections=route_selections,
            is_default=bool(params.get("is_default", False)),
            is_active=bool(params.get("is_active", True)),
        )
        if db is None or user_id is None:
            result = {
                "binding_set_id": "in-memory",
                **payload.model_dump(mode="json"),
                "storage_contract": "route_engine_ids",
            }
            return world_success("upsert_binding_set", binding_set_to_payload(result), summary="built in-memory World binding set payload")
        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            record = await crud_world_binding_sets.upsert_binding_set(db, user_id, payload)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                return self._storage_unavailable_error("upsert_binding_set")
            raise
        return world_success("upsert_binding_set", self._build_binding_set_payload(record))

    async def _delete_binding_set(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        requested = str(params.get("binding_set") or "").strip()
        if not requested:
            return world_error("delete_binding_set", "missing_binding_set", "binding_set is required")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            return world_success("delete_binding_set", {"deleted": requested != DEFAULT_BINDING_SET_NAME})
        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            deleted = await crud_world_binding_sets.delete_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                return self._storage_unavailable_error("delete_binding_set")
            raise
        return world_success("delete_binding_set", {"deleted": bool(deleted)})

    async def _activate_binding_set(self, params: WorldParams, *, context: WorldRuntimeContext | None) -> dict[str, object]:
        requested = str(params.get("binding_set") or "").strip()
        scope = str(params.get("scope") or "").strip().lower()
        if not requested:
            return world_error("activate_binding_set", "missing_binding_set", "binding_set is required")
        if scope not in {"processor", "user_default"}:
            return world_error("activate_binding_set", "missing_scope", "activate_binding_set requires explicit scope=processor|user_default")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            if requested != DEFAULT_BINDING_SET_NAME:
                return world_error("activate_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
            return world_success("activate_binding_set", {"binding_set": requested, "scope": scope, "user_id": str(user_id or "")})
        from kait_os_main.crud.user import crud_world_binding_sets

        try:
            record = await crud_world_binding_sets.get_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                return self._storage_unavailable_error("activate_binding_set")
            raise
        if record is None:
            return world_error("activate_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
        try:
            if scope == "user_default":
                updated = await crud_world_binding_sets.activate_binding_set_as_user_default(db, user_id, record.binding_set_id)
                return world_success("activate_binding_set", {"scope": scope, "binding_set": self._build_binding_set_payload(updated)})
            processor_record = await self._resolve_current_processor(db=db, user_id=user_id, context=context)
            if processor_record is None:
                runtime_context = self._tool_context(context)
                processor_id = runtime_context.get("processor_id") or runtime_context.get("current_processor_id")
                return world_error("activate_binding_set", "processor_not_found", f"processor not found: {processor_id}")
            updated = await crud_world_binding_sets.activate_binding_set_for_processor(db, user_id, processor_record.processor_id, record.binding_set_id)
        except ProgrammingError as exc:
            if self._is_missing_world_binding_table_error(exc):
                return self._storage_unavailable_error("activate_binding_set")
            raise
        if updated is None:
            return world_error("activate_binding_set", "processor_not_found", f"processor not found: {processor_record.processor_id}")
        return world_success("activate_binding_set", {"scope": scope, **updated})


class _InMemoryBindingSet:
    binding_set_id = "00000000-0000-0000-0000-000000000000"
    name = DEFAULT_BINDING_SET_NAME
    display_name = "Default World"
    description = None
    route_selections = dict(build_default_binding_set_payload()["route_selections"])
    is_default = True
    is_active = True

def _format_number(value: int | float) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _coerce_positive_int(value: object, *, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return min(parsed, maximum)


def _truthy_option(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "on"}
    return value in (1,)


def _max_age_days(options: dict[str, object]) -> int:
    raw = options.get("max_age_days")
    if raw is None or isinstance(raw, bool):
        return DEFAULT_MAX_AGE_DAYS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_AGE_DAYS
    if value <= 0:
        return DEFAULT_MAX_AGE_DAYS
    return min(value, MAX_MAX_AGE_DAYS)


def _search_snippet_limit(options: dict[str, object]) -> int:
    raw = options.get("snippet_max_chars")
    if raw is None or isinstance(raw, bool):
        return MAX_SEARCH_SNIPPET_CHARS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MAX_SEARCH_SNIPPET_CHARS
    return max(MIN_SEARCH_SNIPPET_CHARS, min(MAX_SEARCH_SNIPPET_CHARS_CAP, value))


def _published_at_value(item: dict[str, object]) -> object:
    # Tavily returns published_date; Serper uses date; Exa uses published_date.
    # Dropping published_date left fresh and stale pages indistinguishable.
    for key in ("published_at", "published_date", "publishedDate", "date"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_payload(result: object) -> object:
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    if isinstance(data, dict):
        if "result" in data and isinstance(data["result"], (dict, list)):
            return data["result"]
        return data
    if "result" in result and isinstance(result["result"], (dict, list)):
        return result["result"]
    return result


def _find_first_list(payload: object, keys: tuple[str, ...]) -> list[object]:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
    for value in payload.values():
        if isinstance(value, dict):
            nested = _find_first_list(value, keys)
            if nested:
                return nested
    return []


def _first_string(payload: object, keys: tuple[str, ...]) -> str | None:
    if isinstance(payload, list):
        for item in payload:
            nested = _first_string(item, keys)
            if nested:
                return nested
        return None
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    for value in payload.values():
        if isinstance(value, (dict, list)):
            nested = _first_string(value, keys)
            if nested:
                return nested
    return None


def _first_mapping(payload: object, keys: tuple[str, ...]) -> dict[str, object] | None:
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        return item
            if isinstance(value, dict):
                return value
    return None


def _has_string_key(payload: object, keys: tuple[str, ...]) -> bool:
    if not isinstance(payload, dict):
        return False
    return any(isinstance(payload.get(key), str) and bool(str(payload.get(key)).strip()) for key in keys)


def _first_string_preserving_blank(payload: object, keys: tuple[str, ...]) -> str | None:
    """Return the first string value for source body fields, preserving whitespace-only payloads.

    Document-body quality assessment owns the decision to reject empty/blank
    content and must see the provider's original character count.  Generic
    `_first_string` intentionally skips blank strings for metadata fields such
    as title/url, so body extraction keeps a separate helper.
    """

    if isinstance(payload, list):
        for item in payload:
            nested = _first_string_preserving_blank(item, keys)
            if nested is not None:
                return nested
        return None
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str):
            return value
    for value in payload.values():
        if isinstance(value, (dict, list)):
            nested = _first_string_preserving_blank(value, keys)
            if nested is not None:
                return nested
    return None


def _search_result_dedupe_key(url: str, item: dict[str, object]) -> str:
    del item
    if not url:
        return ""
    from urllib.parse import urlsplit, urlunsplit

    try:
        parsed = urlsplit(url)
        retained_segments = [
            segment
            for segment in parsed.query.split("&")
            if not _is_unambiguous_tracking_query_segment(segment)
        ]
        return urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                "&".join(retained_segments),
                parsed.fragment,
            )
        )
    except (UnicodeError, ValueError):
        return f"raw:{url}"


def _is_unambiguous_tracking_query_segment(segment: str) -> bool:
    key = segment.partition("=")[0].strip().lower()
    return key.startswith("utm_") or key in {"mc_cid", "mc_eid", "gclid", "fbclid"}


def _domain_from_url(url: str) -> str | None:
    if not url:
        return None
    from urllib.parse import urlparse

    try:
        return urlparse(url).hostname
    except ValueError:
        return None


_SERVICE = WorldService(ReadCoordinator(get_app_data_root() / "world-read" / "coordination.sqlite3"))


def get_world_service() -> WorldService:
    return _SERVICE
