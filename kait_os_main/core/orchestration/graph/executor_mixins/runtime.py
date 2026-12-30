from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES
from kait_os_main.core.config import Config
from kait_os_main.core.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY,
    CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY,
    ConnectorProfileServiceError,
)
from kait_os_main.core.context.sensor_events import (
    JOURNAL_EVENT_TYPE_METABOLIC_PULSE,
    resolve_context_sensor_filter_names,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_obs_context,
    emit_delegate_obs,
)
from kait_os_main.core.orchestration.graph.analyzer import GraphAnalyzer
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    AWAIT_READY_QUEUE,
    EXECUTED_NODES,
    METABOLIC_IDLE_JOURNAL_SEQ,
    METABOLIC_IDLE_PENDING_INPUT_REVISION,
    METABOLIC_IDLE_TIMEOUT_SEC,
    NODE_OUTPUTS,
    PIPELINE_RUN_CACHE,
    RUN_CACHE_PROCESSOR_ID,
    VISIT_COUNT,
)
from kait_os_main.core.orchestration.graph.execution.loop_executor import (
    GraphLoopExecutor,
    GraphLoopExecutorCallbacks,
)
from kait_os_main.core.orchestration.graph.execution.node_router import NodeRouter
from kait_os_main.core.orchestration.graph.execution.traversal_state import TraversalState
from kait_os_main.core.orchestration.graph.execution.visual_events import build_visual_event_emitter
from kait_os_main.core.orchestration.graph.path_resolution import resolve_graph_path_node_ids
from kait_os_main.core.runtime.service_ports import (
    build_connector_profile_execution_snapshot,
    build_finalized_owner_input_boundary,
    consume_execution_pending_input_injection_state,
    extract_connector_profile_request_entries,
    extract_execution_pending_input_injection_revision,
    extract_execution_pending_input_injections,
    get_event_bus,
    get_owner_input_attestation_pipeline_key,
    get_shared_event_publisher,
    read_execution_journal_page,
    validate_connector_profile_execution_snapshot,
)
from kait_os_main.core.runtime.wake_facts import (
    RuntimeWakeHandling,
    RuntimeWakeSource,
    extract_runtime_event_data,
    is_stale_journal_wake,
    is_stale_pending_input_wake,
    normalize_runtime_event_name,
    normalize_runtime_wake_event,
)
from kait_os_main.schemas.context_keys import (
    CONTEXT_SENSOR_DIRTY_EPOCH,
    CONTEXT_SENSOR_DIRTY_FILTERS,
)

logger = logging.getLogger(__name__)

_IDLE_JOURNAL_CATCHUP_PAGE_SIZE = 128


class _IdleRuntimeJournalGap(RuntimeError):
    pass


class _IdleRuntimeSubscriptionDisconnected(RuntimeError):
    pass


def _build_delegate_idle_resume_obs_context(
    *,
    execution_id: str,
    signal_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = (
        signal_data.get("payload")
        if isinstance(signal_data, dict) and isinstance(signal_data.get("payload"), dict)
        else {}
    )
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    return build_delegate_obs_context(
        {
            "parent_execution_id": execution_id,
            "ticket_id": data.get("worker_execution_id") or data.get("ticket_id"),
            "child_execution_id": data.get("worker_execution_id") or data.get("ticket_id"),
            "parent_tool_call_id": data.get("tool_call_id") or data.get("tool_use_id"),
            "parent_processor_id": data.get("processor_id"),
        },
        stage="parent_wake",
    )


class GraphExecutorRuntimeMixin:
    """유저/tool context/runtime wiring 책임."""

    async def _load_execution_user(self, user_id: str | None):
        if not user_id:
            return None
        try:
            user_uuid = UUID(user_id) if isinstance(user_id, str) else user_id
            if self._user_repo is not None:
                return await self._user_repo.get(user_uuid)
            if self.unit_of_work is not None:
                from kait_os_main.core.orchestration.graph.repositories.sqlalchemy_impl import SQLAlchemyUserRepository

                async with self.unit_of_work.open("orchestration.execution_user_load") as user_db:
                    user = await SQLAlchemyUserRepository(user_db).get(user_uuid)
                    return self._detach_execution_user(user)
            if self.user_repo:
                return await self.user_repo.get(user_uuid)
            return None
        except Exception as exc:
            logger.warning("[GraphExecutor] Failed to load user %s: %s", user_id, exc)
            return None

    @staticmethod
    def _detach_execution_user(user: Any):
        if user is None or isinstance(user, dict):
            return user
        raw = getattr(user, "__dict__", None)
        if not isinstance(raw, dict):
            return user
        from types import SimpleNamespace

        return SimpleNamespace(
            **{
                key: value
                for key, value in raw.items()
                if not str(key).startswith("_")
            }
        )

    def _initialize_await_dependencies(self, ctx) -> None:
        await_info = self.edge_manager.get_await_dependencies()
        if not await_info:
            return

        ctx.init_await_dependencies(await_info)
        logger.info(
            "[GraphExecutor] Initialized await dependencies for %d nodes: %s",
            len(await_info),
            list(await_info.keys()),
        )

    def _ensure_runtime_registry_snapshots(self, ctx) -> dict[str, Any]:
        snapshots = ctx.registry_snapshots if isinstance(getattr(ctx, "registry_snapshots", None), dict) else {}

        node_snapshot = snapshots.get("node_registry")
        if node_snapshot is None and hasattr(self.node_registry, "create_snapshot"):
            try:
                node_snapshot = self.node_registry.create_snapshot()
            except Exception as exc:
                logger.warning("[GraphExecutor] Failed to snapshot NodeTypeRegistry: %s", exc)
                node_snapshot = self.node_registry
            snapshots["node_registry"] = node_snapshot

        handler_snapshot = snapshots.get("handler_registry")
        if handler_snapshot is None:
            try:
                from kait_os_main.tools.handlers.registry import get_handler_registry

                handler_snapshot = get_handler_registry().create_snapshot()
            except Exception as exc:
                logger.warning("[GraphExecutor] Failed to snapshot HandlerRegistry: %s", exc)
                handler_snapshot = None
            if handler_snapshot is not None:
                snapshots["handler_registry"] = handler_snapshot

        ctx.registry_snapshots = snapshots
        return snapshots

    def _get_node_registry_for_context(self, ctx):
        snapshots = self._ensure_runtime_registry_snapshots(ctx)
        return snapshots.get("node_registry") or self.node_registry

    def _build_node_router_for_context(self, ctx) -> NodeRouter:
        return NodeRouter(self._get_node_registry_for_context(ctx))

    @staticmethod
    def _ctx_get_cache(ctx: object, key: str, default: Any = None) -> Any:
        getter = getattr(ctx, "get_cache", None)
        if callable(getter):
            try:
                return getter(key, default)
            except TypeError:
                return getter(key)  # pragma: no cover - legacy fallback
        run_cache = getattr(ctx, "run_cache", None)
        if isinstance(run_cache, dict):
            return run_cache.get(key, default)
        return default

    @staticmethod
    def _ctx_cache_dict(ctx: object) -> dict[str, Any]:
        getter = getattr(ctx, "cache_dict", None)
        if callable(getter):
            try:
                value = getter()
                if isinstance(value, dict):
                    return value
            except Exception:
                logger.debug(
                    "[GraphExecutor] Context cache_dict accessor failed; using run_cache fallback",
                    exc_info=True,
                )
        run_cache = getattr(ctx, "run_cache", None)
        if isinstance(run_cache, dict):
            return run_cache
        return {}

    @staticmethod
    def _collect_tool_names_for_snapshot(ctx) -> set[str] | None:
        pipeline_graph = getattr(ctx, "pipeline_graph", None)
        if not isinstance(pipeline_graph, dict):
            return None

        nodes = pipeline_graph.get("nodes", {})
        if not isinstance(nodes, dict) or not nodes:
            return None

        start_node_id = getattr(ctx, "current_node_id", None) or pipeline_graph.get("entry_node_id")
        if not isinstance(start_node_id, str):
            return None

        try:
            path_resolution = resolve_graph_path_node_ids(
                pipeline_graph,
                start_node_id,
                max_iterations=Config.GRAPH_TRAVERSAL_MAX_NODES,
                traversal="reachable",
            )

            path_snapshot_meta = {
                "reason_code": path_resolution.reason_code,
                "fallback_applied": bool(path_resolution.fallback_applied),
                "resolved_node_count": len(path_resolution.node_ids),
                "start_node_id": start_node_id,
            }
            if path_resolution.reason_code:
                logger.debug("[GraphExecutor] Tool snapshot path resolution reason: %s", path_resolution.reason_code)
            try:
                ctx._graph_tool_snapshot_resolution = path_snapshot_meta
            except Exception:
                pass

            if not path_resolution.node_ids:
                return set()

            graph_analyzer = GraphAnalyzer(pipeline_graph)
            return graph_analyzer.get_tool_names_from_node_ids(path_resolution.node_ids)

        except Exception as exc:
            logger.debug("[GraphExecutor] Tool snapshot path analysis fallback due error: %s", exc)
            try:
                ctx._graph_tool_snapshot_resolution = {
                    "reason_code": f"PATH_ANALYSIS_ERROR:{type(exc).__name__}",
                    "fallback_applied": False,
                    "resolved_node_count": 0,
                    "start_node_id": start_node_id,
                }
            except Exception:
                pass
            return set()

    @staticmethod
    def _ctx_set_cache(ctx: object, key: str, value: Any) -> None:
        setter = getattr(ctx, "set_cache", None)
        if callable(setter):
            setter(key, value)
            return
        run_cache = getattr(ctx, "run_cache", None)
        if not isinstance(run_cache, dict):
            run_cache = {}
            ctx.run_cache = run_cache
        run_cache[key] = value

    async def _ensure_connector_profile_execution_snapshot(
        self,
        *,
        ctx,
        user_id: str | None,
        ai_instance_id: UUID,
    ) -> dict[str, Any] | None:
        pipeline_graph = getattr(ctx, "pipeline_graph", None)
        nodes = pipeline_graph.get("nodes") if isinstance(pipeline_graph, dict) else None
        if not isinstance(nodes, dict):
            raise ConnectorProfileServiceError(
                "invalid_execution_graph",
                "Connector Profile admission requires a graph with a nodes object",
                status_code=409,
            )

        existing = self._ctx_get_cache(ctx, CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY)
        if existing is not None:
            validated = validate_connector_profile_execution_snapshot(
                existing,
                ai_instance_id=ai_instance_id,
            )
            self._ctx_set_cache(ctx, CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY, validated)
            return validated

        filter_params = (
            ctx.filter_params
            if isinstance(getattr(ctx, "filter_params", None), dict)
            else None
        )
        request_input_data = (
            ctx.request_input_data
            if isinstance(getattr(ctx, "request_input_data", None), dict)
            else None
        )
        request_entries = extract_connector_profile_request_entries(
            filter_params=filter_params,
            request_input_data=request_input_data,
        )
        request_layer_present = bool(
            (filter_params is not None and CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY in filter_params)
            or (
                request_input_data is not None
                and CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY in request_input_data
            )
        )
        processor_use_site_present = any(
            isinstance(node, dict) and node.get("processor_id") not in (None, "")
            for node in nodes.values()
        )
        if not (request_layer_present or processor_use_site_present):
            # Generic and ephemeral GraphExecutor callers may have no Profile
            # use-site even when a bounded UOW exists. Admission activates only
            # when an explicit request layer or persisted Processor use-site can
            # affect this execution.
            return None

        try:
            user_uuid = UUID(str(user_id)) if user_id else None
            ai_uuid = UUID(str(ai_instance_id)) if ai_instance_id else None
        except (TypeError, ValueError) as exc:
            raise ConnectorProfileServiceError(
                "invalid_connector_profile_execution_identity",
                "Connector Profile admission requires valid user and AI UUID identities",
                status_code=409,
            ) from exc
        if user_uuid is None or ai_uuid is None:
            raise ConnectorProfileServiceError(
                "invalid_connector_profile_execution_identity",
                "Connector Profile admission requires user and AI identities",
                status_code=409,
            )

        direct_db = getattr(self, "db", None)
        direct_db_available = callable(getattr(direct_db, "scalar", None)) and callable(
            getattr(direct_db, "scalars", None)
        )
        unit_of_work = getattr(self, "unit_of_work", None)
        if direct_db_available:
            snapshot = await build_connector_profile_execution_snapshot(
                direct_db,
                user_id=user_uuid,
                ai_instance_id=ai_uuid,
                pipeline_graph=pipeline_graph,
                request_entries=request_entries,
            )
        else:
            if unit_of_work is None or not callable(getattr(unit_of_work, "open", None)):
                raise ConnectorProfileServiceError(
                    "connector_profile_admission_unavailable",
                    "Connector Profile admission requires a bounded database owner",
                    status_code=500,
                )
            async with unit_of_work.open("orchestration.connector_profile_snapshot") as snapshot_db:
                snapshot = await build_connector_profile_execution_snapshot(
                    snapshot_db,
                    user_id=user_uuid,
                    ai_instance_id=ai_uuid,
                    pipeline_graph=pipeline_graph,
                    request_entries=request_entries,
                )
        validated = validate_connector_profile_execution_snapshot(
            snapshot,
            ai_instance_id=ai_uuid,
        )
        self._ctx_set_cache(ctx, CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY, validated)
        return validated

    def _set_tool_execution_context(
        self,
        *,
        ctx,
        user_id: str | None,
        ai_instance_id: UUID,
        session_id: str,
    ) -> None:
        from kait_os_main.tools.tool_context import set_tool_execution_context

        db_lock = getattr(ctx, "_tool_db_lock", None)
        if db_lock is None:
            db_lock = asyncio.Lock()
            ctx._tool_db_lock = db_lock

        filter_params = ctx.filter_params if isinstance(getattr(ctx, "filter_params", None), dict) else {}
        is_messenger_bridge_hitl_auto_approve = filter_params.get("source") == "messenger_bridge" and bool(
            filter_params.get("messenger_bridge_auto_approve_hitl")
        )
        snapshots = self._ensure_runtime_registry_snapshots(ctx)
        handler_snapshot = snapshots.get("handler_registry")
        handler_provider_count = None
        handler_class_count = None
        try:
            if handler_snapshot is not None and hasattr(handler_snapshot, "list_provider_types"):
                handler_provider_count = len(handler_snapshot.list_provider_types())
            if handler_snapshot is not None and hasattr(handler_snapshot, "list_handlers"):
                handler_class_count = len(handler_snapshot.list_handlers())
        except Exception as exc:
            logger.debug("[GraphExecutor] Failed to collect handler snapshot counts: %s", exc)

        manual_snapshot_size = 0
        manual_snapshot: dict[str, dict[str, Any]] = {}
        skill_manifest_snapshot: dict[str, dict[str, Any]] = {}
        skill_manifest_snapshot_present = False
        skill_manifest_snapshot_fingerprint = filter_params.get("skill_manifest_snapshot_fingerprint")
        skill_manifest_conflicts: list[dict[str, Any]] = []
        try:
            from kait_os_main.tools.tool_registry import capture_request_manual_snapshot, get_request_utcp_manuals

            tool_snapshot_names = self._collect_tool_names_for_snapshot(ctx)
            captured_snapshot = None
            try:
                if tool_snapshot_names is None:
                    captured = capture_request_manual_snapshot(return_snapshot=True)
                else:
                    captured = capture_request_manual_snapshot(tool_names=tool_snapshot_names, return_snapshot=True)
                if isinstance(captured, tuple):
                    manual_snapshot_size, captured_snapshot = captured
                else:
                    manual_snapshot_size = int(captured)
            except TypeError:
                # Backward compatibility with legacy test doubles that monkeypatch
                # capture_request_manual_snapshot without the return_snapshot kwarg.
                try:
                    if tool_snapshot_names is None:
                        manual_snapshot_size = capture_request_manual_snapshot()
                    else:
                        manual_snapshot_size = capture_request_manual_snapshot(tool_names=tool_snapshot_names)
                except TypeError:
                    # Older no-arg doubles still appear in focused runtime tests.
                    manual_snapshot_size = capture_request_manual_snapshot()
            if isinstance(captured_snapshot, dict):
                manual_snapshot = captured_snapshot
            else:
                manual_snapshot = copy.deepcopy(get_request_utcp_manuals())
        except Exception as exc:
            logger.warning("[GraphExecutor] Failed to capture UTCP manual snapshot: %s", exc)

        if isinstance(filter_params.get("skill_manifest_snapshot"), dict):
            skill_manifest_snapshot = copy.deepcopy(filter_params["skill_manifest_snapshot"])
            skill_manifest_snapshot_present = True
        if isinstance(filter_params.get("skill_manifest_conflicts"), list):
            skill_manifest_conflicts = copy.deepcopy(filter_params["skill_manifest_conflicts"])
        if not skill_manifest_snapshot_present and not skill_manifest_conflicts:
            try:
                from kait_os_main.core.skills.request_snapshot import build_request_skill_filter_params

                request_skill_params = build_request_skill_filter_params()
                if isinstance(request_skill_params.get("skill_manifest_snapshot"), dict):
                    skill_manifest_snapshot = copy.deepcopy(request_skill_params["skill_manifest_snapshot"])
                    skill_manifest_snapshot_present = True
                    skill_manifest_snapshot_fingerprint = request_skill_params.get(
                        "skill_manifest_snapshot_fingerprint"
                    )
                if isinstance(request_skill_params.get("skill_manifest_conflicts"), list):
                    skill_manifest_conflicts = copy.deepcopy(request_skill_params["skill_manifest_conflicts"])
            except Exception as exc:
                logger.warning("[GraphExecutor] Failed to capture Skill manifest snapshot: %s", exc)

        tool_context = {
            "db": self.db,
            "unit_of_work": self.unit_of_work,
            "user_id": user_id,
            "processor_id": GraphExecutorRuntimeMixin._ctx_get_cache(ctx, RUN_CACHE_PROCESSOR_ID),
            "execution_id": str(getattr(ctx, "execution_id", "") or "").strip() or None,
            "ai_instance_id": str(ai_instance_id) if ai_instance_id else None,
            "session_id": session_id,
            "world_session_id": str(getattr(ctx, "world_session_id", "") or "").strip() or None,
            PIPELINE_RUN_CACHE: GraphExecutorRuntimeMixin._ctx_cache_dict(ctx),
            "approved_actions": GraphExecutorRuntimeMixin._ctx_get_cache(ctx, APPROVED_ACTIONS),
            "approved_tool_names": GraphExecutorRuntimeMixin._ctx_get_cache(ctx, APPROVED_TOOL_NAMES),
            "attachments": ctx.attachments or [],
            "filter_params": filter_params,
            "db_lock": db_lock,
            "handler_registry_snapshot": handler_snapshot,
            "utcp_tool_snapshot_resolution": getattr(ctx, "_graph_tool_snapshot_resolution", None),
            "utcp_manual_snapshot": manual_snapshot,
            "skill_manifest_conflicts": skill_manifest_conflicts,
            "registry_versions": {
                "node_registry": getattr(snapshots.get("node_registry"), "version", None),
                "handler_registry": getattr(handler_snapshot, "version", None),
            },
            "utcp_manual_snapshot_size": manual_snapshot_size,
            "skill_manifest_conflict_count": len(skill_manifest_conflicts),
            "handler_registry_snapshot_provider_count": handler_provider_count,
            "handler_registry_snapshot_handler_count": handler_class_count,
        }
        category_snapshot = self._ctx_get_cache(ctx, "_category_filesystem_scope_snapshot")
        category_scope = category_snapshot.get("scope") if isinstance(category_snapshot, dict) else None
        if isinstance(category_scope, dict):
            tool_context["_category_filesystem_scope_snapshot"] = copy.deepcopy(category_scope)
            tool_context["filesystem_config"] = copy.deepcopy(category_scope["filesystem_config"])
            tool_context["project_working_directory"] = category_scope.get("project_working_directory")
        connector_profile_snapshot = self._ctx_get_cache(
            ctx,
            CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY,
        )
        if isinstance(connector_profile_snapshot, dict):
            tool_context.update(
                {
                    "connector_profile_snapshot_hash": connector_profile_snapshot.get("content_hash"),
                    "connector_profile_resolution": copy.deepcopy(
                        connector_profile_snapshot.get("profile")
                    ),
                    "connector_profile_connection_bindings": copy.deepcopy(
                        connector_profile_snapshot.get("connection_bindings") or []
                    ),
                    "connector_profile_ignored_stale_overrides": copy.deepcopy(
                        connector_profile_snapshot.get("ignored_stale_overrides") or []
                    ),
                }
            )
        if skill_manifest_snapshot_present:
            tool_context.update(
                {
                    "skill_manifest_snapshot": skill_manifest_snapshot,
                    "skill_manifest_snapshot_fingerprint": skill_manifest_snapshot_fingerprint,
                    "skill_manifest_snapshot_size": len(skill_manifest_snapshot),
                }
            )
        pipeline_state = getattr(ctx, "_last_pipeline_state", None)
        owner_input_key = get_owner_input_attestation_pipeline_key()
        owner_input_boundary = (
            pipeline_state.get(owner_input_key)
            if isinstance(pipeline_state, dict)
            else None
        )
        if isinstance(owner_input_boundary, dict):
            tool_context[owner_input_key] = (
                build_finalized_owner_input_boundary(owner_input_boundary)
            )
        if is_messenger_bridge_hitl_auto_approve:
            tool_context["skip_hitl"] = True
        set_tool_execution_context(tool_context)

        attachment_count = len(tool_context.get("attachments", []))
        logger.debug(
            "[GraphExecutor] Set tool execution context: user_id=%s, attachments_count=%s",
            user_id,
            attachment_count,
        )

    async def _ensure_category_filesystem_scope_snapshot(self, *, ctx, user_id, ai_instance_id):
        from kait_os_main.services.system.category_filesystem_scope import EXECUTION_KEY, resolve_execution_scope

        existing = self._ctx_get_cache(ctx, EXECUTION_KEY)
        if isinstance(existing, dict):
            if existing.get("user_id") != str(user_id) or existing.get("ai_instance_id") != str(ai_instance_id):
                raise ValueError("Category filesystem snapshot execution identity mismatch")
            return existing
        db = getattr(self, "db", None)
        uow = getattr(self, "unit_of_work", None)
        if not user_id or not ai_instance_id:
            return None
        if callable(getattr(db, "scalar", None)):
            scope = await resolve_execution_scope(db, user_id, ai_instance_id)
        elif uow is not None and callable(getattr(uow, "open", None)):
            async with uow.open("orchestration.category_filesystem_scope") as scope_db:
                scope = await resolve_execution_scope(scope_db, user_id, ai_instance_id)
        else:
            return None  # Ephemeral graph/test callers without a persisted AI owner.
        snapshot = {"user_id": str(user_id), "ai_instance_id": str(ai_instance_id), "scope": scope}
        # Freeze absence too: enabling mid-turn takes effect next execution.
        self._ctx_set_cache(ctx, EXECUTION_KEY, snapshot)
        return snapshot

    async def _set_tool_execution_context_async(
        self,
        *,
        ctx,
        user_id: str | None,
        ai_instance_id: UUID,
        session_id: str,
    ) -> None:
        await self._ensure_category_filesystem_scope_snapshot(
            ctx=ctx, user_id=user_id, ai_instance_id=ai_instance_id,
        )
        await self._ensure_connector_profile_execution_snapshot(
            ctx=ctx,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

        if self.db and user_id and ai_instance_id:
            try:
                from kait_os_main.tools.tool_registry import restore_request_utcp_manuals_from_filter_params

                restored_manual_count, restored_user_tool_count = restore_request_utcp_manuals_from_filter_params(
                    filter_params=ctx.filter_params if isinstance(getattr(ctx, "filter_params", None), dict) else None,
                    request_input_data=(
                        ctx.request_input_data
                        if isinstance(getattr(ctx, "request_input_data", None), dict)
                        else None
                    ),
                )
                if restored_user_tool_count > 0:
                    logger.debug(
                        "[GraphExecutor] Restored preflight UTCP manuals from explicit handoff: manuals=%s user_tools=%s",
                        restored_manual_count,
                        restored_user_tool_count,
                    )

                # Do not defensively materialize the whole user-tool catalog here.
                # Request snapshots are execution-boundary payloads, not the
                # catalog SSOT.  LLM binding lazy-seeds only actually requested
                # allowed_tools from tools.user_tool_catalog_cache when lookup
                # misses the request/runtime/system registries.
            except Exception as merge_exc:
                logger.warning("[GraphExecutor] Failed to seed user UTCP manuals before snapshot: %s", merge_exc)

        self._set_tool_execution_context(
            ctx=ctx,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
        )

    def _build_visual_emitter(self, execution_id_str: str | None):
        # Visual events are fire-and-forget and frequent. A per-publish EventChannel
        # opened/closed one Redis connection each; that churn exhausted local socket
        # buffers (WinError 10055). Use the shared publisher so the connection is
        # reused instead of recreated.
        event_bus_factory = get_shared_event_publisher if execution_id_str else None

        return build_visual_event_emitter(
            event_bus_factory=event_bus_factory,
            execution_id=execution_id_str,
            logger=logger,
            source="GraphExecutor",
        )

    def _initialize_traversal_state(self, ctx, current_node_id: str) -> TraversalState:
        state = TraversalState(
            visit_count=GraphExecutorRuntimeMixin._ctx_get_cache(ctx, VISIT_COUNT, {}),
            executed_nodes=set(GraphExecutorRuntimeMixin._ctx_get_cache(ctx, EXECUTED_NODES, [])),
            await_ready_queue=GraphExecutorRuntimeMixin._ctx_get_cache(ctx, AWAIT_READY_QUEUE, []),
        )
        state.current_node_id = current_node_id
        state.last_executed_node_id = None
        self._current_state = state
        return state

    @staticmethod
    def _normalize_idle_resume_seconds(
        value: Any,
        *,
        default: float,
        minimum: float,
    ) -> float:
        if isinstance(value, (int, float)):
            return max(float(value), minimum)
        return default

    def _resolve_idle_resume_timeout_seconds(self, ctx) -> float:
        run_cache = self._ctx_cache_dict(ctx)
        timeout_s = self._normalize_idle_resume_seconds(
            run_cache.get(METABOLIC_IDLE_TIMEOUT_SEC),
            default=15.0,
            minimum=0.1,
        )
        return timeout_s

    @staticmethod
    def _normalize_execution_uuid(value: Any):
        if not value:
            return None
        try:
            return UUID(str(value))
        except Exception:
            return None

    async def _load_idle_runtime_snapshot(self, execution_id: str) -> dict[str, Any]:
        from kait_os_main.crud.execution import crud_execution_state
        from kait_os_main.db_models.database import AsyncSessionLocal

        execution_uuid = self._normalize_execution_uuid(execution_id)
        if execution_uuid is None:
            return {
                "pending_input_revision": 0,
                "pending_input_injections": [],
            }

        async with AsyncSessionLocal() as db:
            state = await crud_execution_state.get_execution_state(db, execution_uuid)
            run_cache = state.run_cache if state and isinstance(state.run_cache, dict) else {}
            return {
                "pending_input_revision": extract_execution_pending_input_injection_revision(run_cache),
                "pending_input_injections": extract_execution_pending_input_injections(run_cache),
            }

    @staticmethod
    async def _close_idle_runtime_subscription(subscription: Any | None) -> None:
        if subscription is None:
            return
        close_subscription = getattr(subscription, "aclose", None)
        if callable(close_subscription):
            await close_subscription()

    @staticmethod
    async def _open_idle_runtime_subscription(
        execution_id: str,
        *,
        bus: Any,
        timeout_s: float,
    ) -> Any:
        open_subscription = getattr(bus, "open_subscription", None)
        if not callable(open_subscription):
            raise RuntimeError(
                "graph idle runtime event bus must expose acknowledged open_subscription()"
            )
        subscription = await open_subscription(execution_id, timeout=timeout_s)
        if subscription is None:
            raise RuntimeError("graph idle runtime event bus returned no acknowledged subscription")
        if not callable(getattr(subscription, "get_nowait", None)):
            await GraphExecutorRuntimeMixin._close_idle_runtime_subscription(subscription)
            raise RuntimeError(
                "acknowledged graph idle runtime subscription must expose get_nowait()"
            )
        return subscription

    async def _load_idle_runtime_journal_tail_seq(self, execution_id: str) -> int:
        rows = await read_execution_journal_page(
            execution_id=execution_id,
            after_seq=0,
            limit=1,
            tail_window=True,
        )
        if not isinstance(rows, list):
            raise RuntimeError("execution journal read port returned a non-list tail page")
        if not rows:
            return 0
        wake_fact = normalize_runtime_wake_event(rows[-1])
        if not wake_fact.is_journal_fact or int(wake_fact.journal_seq or 0) <= 0:
            raise RuntimeError("execution journal tail page returned an invalid journal event")
        return int(wake_fact.journal_seq)

    async def _read_idle_runtime_journal_page(
        self,
        execution_id: str,
        *,
        after_seq: int,
    ) -> list[dict[str, Any]]:
        rows = await read_execution_journal_page(
            execution_id=execution_id,
            after_seq=max(0, int(after_seq or 0)),
            limit=_IDLE_JOURNAL_CATCHUP_PAGE_SIZE,
            tail_window=False,
        )
        if not isinstance(rows, list):
            raise RuntimeError("execution journal read port returned a non-list page")
        return [row for row in rows if isinstance(row, dict)]

    async def _iter_idle_runtime_journal_catchup(
        self,
        execution_id: str,
        *,
        baseline_journal_seq: int,
    ):
        cursor = max(0, int(baseline_journal_seq or 0))
        while True:
            page = await self._read_idle_runtime_journal_page(
                execution_id,
                after_seq=cursor,
            )
            if not page:
                return

            expected_seq = cursor + 1
            for event in page:
                wake_fact = normalize_runtime_wake_event(event)
                journal_seq = int(wake_fact.journal_seq or 0) if wake_fact.is_journal_fact else 0
                if journal_seq <= cursor:
                    continue
                if journal_seq != expected_seq:
                    raise _IdleRuntimeJournalGap(
                        "graph idle journal catch-up gap: "
                        f"execution_id={execution_id} expected_seq={expected_seq} observed_seq={journal_seq}"
                    )
                cursor = journal_seq
                expected_seq = cursor + 1
                yield event

            if len(page) < _IDLE_JOURNAL_CATCHUP_PAGE_SIZE:
                return

    @staticmethod
    def _resolve_idle_resume_entry_node(*, ctx, nodes: dict[str, Any]) -> str | None:
        current_node_id = getattr(ctx, "current_node_id", None)
        if isinstance(current_node_id, str) and current_node_id in nodes:
            return current_node_id

        pipeline_graph = getattr(ctx, "pipeline_graph", None)
        if isinstance(pipeline_graph, dict):
            entry_node_id = pipeline_graph.get("entry_node_id")
            if isinstance(entry_node_id, str) and entry_node_id in nodes:
                return entry_node_id

        for node_id in nodes:
            return node_id
        return None

    @staticmethod
    def _resolve_idle_resume_processor(*, ctx, nodes: dict[str, Any], processor_map: dict[str, Any]):
        node_id = GraphExecutorRuntimeMixin._resolve_idle_resume_entry_node(ctx=ctx, nodes=nodes)
        if not node_id:
            return None
        node_data = nodes.get(node_id)
        if not isinstance(node_data, dict):
            return None
        processor_id = node_data.get("processor_id")
        if processor_id in (None, ""):
            return None
        return processor_map.get(str(processor_id))

    async def _prewarm_idle_context_delta(
        self, *, ctx, nodes: dict[str, Any], processor_map: dict[str, Any], context_builder: Any
    ) -> None:
        if context_builder is None or not hasattr(context_builder, "prewarm_context_delta"):
            return

        processor = self._resolve_idle_resume_processor(
            ctx=ctx,
            nodes=nodes,
            processor_map=processor_map,
        )
        if processor is None:
            return

        try:
            async def _prewarm(prewarm_db):
                await context_builder.prewarm_context_delta(
                    db_session=prewarm_db,
                    processor=processor,
                    pipeline_state=ctx.get_pipeline_state(include_cache=True, include_context=False),
                    session_id=self._normalize_execution_uuid(getattr(ctx, "session_id", None)),
                    ai_instance_id=getattr(ctx, "ai_instance_id", None),
                    user_id=self._normalize_execution_uuid(getattr(ctx, "user_id", None)),
                )

            if self.db is not None:
                await _prewarm(self.db)
            elif self.unit_of_work is not None:
                async with self.unit_of_work.open("orchestration.idle_context_prewarm") as prewarm_db:
                    await _prewarm(prewarm_db)
        except Exception as exc:
            logger.debug("[GraphExecutor] Idle context prewarm skipped: %s", exc)

    @staticmethod
    def _mark_context_sensor_dirty_filters(ctx, signal_data: dict[str, Any]) -> None:
        filter_names = resolve_context_sensor_filter_names(signal_data)
        if not filter_names:
            return

        run_cache = getattr(ctx, "run_cache", None)
        if not isinstance(run_cache, dict):
            return

        existing = {
            str(name or "").strip().lower()
            for name in (run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS) or [])
            if str(name or "").strip()
        }
        existing.update(filter_names)
        run_cache[CONTEXT_SENSOR_DIRTY_FILTERS] = sorted(existing)
        try:
            previous_epoch = int(run_cache.get(CONTEXT_SENSOR_DIRTY_EPOCH, 0) or 0)
        except (TypeError, ValueError):
            previous_epoch = 0
        run_cache[CONTEXT_SENSOR_DIRTY_EPOCH] = previous_epoch + 1

    @staticmethod
    def _get_context_sensor_dirty_filters(ctx) -> set[str]:
        run_cache = getattr(ctx, "run_cache", None)
        if not isinstance(run_cache, dict):
            return set()

        return {
            str(name or "").strip()
            for name in (run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS) or [])
            if str(name or "").strip()
        }

    async def _reset_state_for_idle_resume(
        self,
        *,
        ctx,
        state: TraversalState,
        nodes: dict[str, Any],
    ) -> bool:
        entry_node_id = self._resolve_idle_resume_entry_node(ctx=ctx, nodes=nodes)
        if not entry_node_id:
            return False

        state.visit_count.clear()
        state.executed_nodes.clear()
        state.await_ready_queue.clear()
        state.suspended_await_nodes.clear()
        state.last_executed_node_id = None
        state.current_node_id = entry_node_id

        ctx.current_node_id = entry_node_id
        ctx.current_step = 0
        ctx.current_metadata = None
        ctx.await_received.clear()
        ctx.accumulated_logs.clear()
        ctx.executed_processors.clear()
        ctx.output_segments.clear()
        ctx.set_cache(VISIT_COUNT, {})
        ctx.set_cache(EXECUTED_NODES, [])
        ctx.set_cache(AWAIT_READY_QUEUE, [])
        ctx.delete_cache(NODE_OUTPUTS)
        return True

    async def _resume_from_pending_input_injection(
        self,
        *,
        ctx,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        execution_id: str,
        pending_input: dict[str, Any],
    ) -> bool:
        user_message = pending_input.get("user_message")
        if user_message in (None, "", []):
            user_message = pending_input.get("text", "")

        ctx.update_current_input(user_message, metadata=None)
        ctx.initial_input = user_message
        request_metadata = pending_input.get("metadata") if isinstance(pending_input.get("metadata"), dict) else {}
        if request_metadata:
            filter_params = dict(ctx.filter_params) if isinstance(ctx.filter_params, dict) else {}
            filter_params["request_metadata"] = dict(request_metadata)
            ctx.filter_params = filter_params

        await self._prewarm_idle_context_delta(
            ctx=ctx,
            nodes=nodes,
            processor_map=processor_map,
            context_builder=context_builder,
        )
        await consume_execution_pending_input_injection_state(execution_id)
        return await self._reset_state_for_idle_resume(ctx=ctx, state=state, nodes=nodes)

    async def _resume_from_journal_pulse(
        self,
        *,
        ctx,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
    ) -> bool:
        await self._prewarm_idle_context_delta(
            ctx=ctx,
            nodes=nodes,
            processor_map=processor_map,
            context_builder=context_builder,
        )
        return await self._reset_state_for_idle_resume(ctx=ctx, state=state, nodes=nodes)

    async def _maybe_auto_compact_idle_context(
        self,
        *,
        ctx,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
    ) -> bool:
        from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

        if context_builder is None:
            return False

        processor = self._resolve_idle_resume_processor(
            ctx=ctx,
            nodes=nodes,
            processor_map=processor_map,
        )
        if processor is None:
            return False

        compaction_service = SessionCompactionManager()
        result = await compaction_service.try_auto_compact_idle_context(
            db_session=self.db,
            unit_of_work=self.unit_of_work,
            processor=processor,
            session_id=self._normalize_execution_uuid(getattr(ctx, "session_id", None)),
            ai_instance_id=self._normalize_execution_uuid(getattr(ctx, "ai_instance_id", None)),
            user_id=self._normalize_execution_uuid(getattr(ctx, "user_id", None)),
            execution_id=str(getattr(ctx, "execution_id", "") or "").strip() or None,
        )
        return result is not None

    async def _handle_idle_runtime_event(
        self,
        event: Any,
        *,
        ctx,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        execution_id: str,
        baseline_pending_revision: int,
        baseline_journal_seq: int,
        base_obs_context: dict[str, Any],
    ) -> tuple[bool | None, int, int]:
        event_name = normalize_runtime_event_name(event)
        if not event_name:
            return None, baseline_pending_revision, baseline_journal_seq

        had_dirty_filters_for_wake = bool(self._get_context_sensor_dirty_filters(ctx))
        wake_fact = normalize_runtime_wake_event(
            event,
            had_dirty_filters=had_dirty_filters_for_wake,
        )

        if wake_fact.source_type == RuntimeWakeSource.PENDING_INPUT:
            snapshot = await self._load_idle_runtime_snapshot(execution_id)
            pending_revision = int(snapshot["pending_input_revision"])
            ctx.set_cache(METABOLIC_IDLE_PENDING_INPUT_REVISION, pending_revision)
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.signal_observed",
                base_obs_context,
                event_name=event_name,
                wake_reason="pending_input_appended",
                pending_revision=pending_revision,
                journal_seq=baseline_journal_seq,
            )

            if is_stale_pending_input_wake(
                pending_revision=pending_revision,
                baseline_pending_revision=baseline_pending_revision,
                has_pending_input=bool(snapshot["pending_input_injections"]),
            ):
                baseline_pending_revision = max(baseline_pending_revision, pending_revision)
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_idle_resume.signal_ignored",
                    base_obs_context,
                    event_name=event_name,
                    wake_reason="pending_input_appended",
                    ignored_reason="stale_or_empty_pending_input",
                    pending_revision=pending_revision,
                    baseline_pending_revision=baseline_pending_revision,
                )
                return None, baseline_pending_revision, baseline_journal_seq

            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.resume_attempted",
                base_obs_context,
                wake_reason="pending_input_appended",
            )
            resume_result = await self._resume_from_pending_input_injection(
                ctx=ctx,
                state=state,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                execution_id=execution_id,
                pending_input=snapshot["pending_input_injections"][0],
            )
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.resume_result",
                base_obs_context,
                wake_reason="pending_input_appended",
                resume_outcome="resumed" if resume_result else "returned_false",
            )
            return resume_result, pending_revision, baseline_journal_seq

        if wake_fact.is_journal_fact:
            signal_data = extract_runtime_event_data(event)
            signal_event_type = wake_fact.journal_event_type
            signal_seq = wake_fact.journal_seq
            obs_context = _build_delegate_idle_resume_obs_context(
                execution_id=execution_id,
                signal_data=signal_data,
            )
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.signal_observed",
                obs_context,
                event_name=event_name,
                signal_event_type=signal_event_type,
                signal_seq=signal_seq,
                wake_reason="journal_append_worker_fact"
                if signal_event_type == "worker_fact"
                else "journal_append_other",
            )
            if is_stale_journal_wake(wake_fact, baseline_journal_seq=baseline_journal_seq):
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_idle_resume.signal_ignored",
                    obs_context,
                    event_name=event_name,
                    signal_event_type=signal_event_type,
                    signal_seq=signal_seq,
                    baseline_journal_seq=baseline_journal_seq,
                    ignored_reason="baseline_journal_seq",
                )
                return None, baseline_pending_revision, baseline_journal_seq

            baseline_journal_seq = max(baseline_journal_seq, signal_seq)
            ctx.set_cache(METABOLIC_IDLE_JOURNAL_SEQ, baseline_journal_seq)

            if wake_fact.handling == RuntimeWakeHandling.IGNORE:
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_idle_resume.signal_ignored",
                    obs_context,
                    event_name=event_name,
                    signal_event_type=signal_event_type,
                    signal_seq=signal_seq,
                    ignored_reason="ignored_event_type",
                )
                return None, baseline_pending_revision, baseline_journal_seq

            if wake_fact.source_type in {
                RuntimeWakeSource.PERCEPTION_UPDATE,
                RuntimeWakeSource.METABOLIC_PULSE,
            }:
                self._mark_context_sensor_dirty_filters(ctx, signal_data)
                if signal_event_type == JOURNAL_EVENT_TYPE_METABOLIC_PULSE:
                    await self._maybe_auto_compact_idle_context(
                        ctx=ctx,
                        nodes=nodes,
                        processor_map=processor_map,
                        context_builder=context_builder,
                    )
                await self._prewarm_idle_context_delta(
                    ctx=ctx,
                    nodes=nodes,
                    processor_map=processor_map,
                    context_builder=context_builder,
                )
                if wake_fact.handling == RuntimeWakeHandling.RESUME:
                    emit_delegate_obs(
                        logger,
                        "info",
                        "delegate.parent_idle_resume.resume_attempted",
                        obs_context,
                        wake_reason="journal_append_other",
                        signal_event_type=signal_event_type,
                        signal_seq=signal_seq,
                    )
                    resume_result = await self._resume_from_journal_pulse(
                        ctx=ctx,
                        state=state,
                        nodes=nodes,
                        processor_map=processor_map,
                        context_builder=context_builder,
                    )
                    emit_delegate_obs(
                        logger,
                        "info",
                        "delegate.parent_idle_resume.resume_result",
                        obs_context,
                        wake_reason="journal_append_other",
                        signal_event_type=signal_event_type,
                        signal_seq=signal_seq,
                        resume_outcome="resumed" if resume_result else "returned_false",
                    )
                    return resume_result, baseline_pending_revision, baseline_journal_seq
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_idle_resume.signal_ignored",
                    obs_context,
                    event_name=event_name,
                    signal_event_type=signal_event_type,
                    signal_seq=signal_seq,
                    ignored_reason="metabolic_pulse_without_dirty_filters",
                )
                return None, baseline_pending_revision, baseline_journal_seq

            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.resume_attempted",
                obs_context,
                wake_reason="journal_append_worker_fact"
                if signal_event_type == "worker_fact"
                else "journal_append_other",
                signal_event_type=signal_event_type,
                signal_seq=signal_seq,
            )
            resume_result = await self._resume_from_journal_pulse(
                ctx=ctx,
                state=state,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
            )
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.resume_result",
                obs_context,
                wake_reason="journal_append_worker_fact"
                if signal_event_type == "worker_fact"
                else "journal_append_other",
                signal_event_type=signal_event_type,
                signal_seq=signal_seq,
                resume_outcome="resumed" if resume_result else "returned_false",
            )
            return resume_result, baseline_pending_revision, baseline_journal_seq

        if wake_fact.should_terminate:
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_idle_resume.resume_result",
                base_obs_context,
                wake_reason="cancel_requested"
                if event_name == "cancel_requested"
                else "terminal_runtime_event",
                resume_outcome="returned_false",
                event_name=event_name,
            )
            return False, baseline_pending_revision, baseline_journal_seq

        return None, baseline_pending_revision, baseline_journal_seq

    async def _wait_for_idle_resume(
        self,
        *,
        ctx,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
    ) -> bool:
        timeout_s = self._resolve_idle_resume_timeout_seconds(ctx)
        execution_id = str(getattr(ctx, "execution_id", "") or "").strip()
        if not execution_id:
            return False

        baseline_pending_revision = int(
            self._ctx_get_cache(ctx, METABOLIC_IDLE_PENDING_INPUT_REVISION, 0) or 0
        )
        cached_journal_seq = self._ctx_get_cache(ctx, METABOLIC_IDLE_JOURNAL_SEQ, None)
        if cached_journal_seq is None:
            # Define the first-idle historical boundary before registration. Any
            # commit after this read is recovered by the post-registration durable
            # catch-up even when its Pub/Sub hint races or fails.
            baseline_journal_seq = await self._load_idle_runtime_journal_tail_seq(execution_id)
            ctx.set_cache(METABOLIC_IDLE_JOURNAL_SEQ, baseline_journal_seq)
        else:
            baseline_journal_seq = int(cached_journal_seq or 0)
        base_obs_context = _build_delegate_idle_resume_obs_context(execution_id=execution_id)
        bus = get_event_bus()
        subscription = None
        try:
            async with bus:
                subscription = await self._open_idle_runtime_subscription(
                    execution_id,
                    bus=bus,
                    timeout_s=timeout_s,
                )
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_idle_resume.subscription_started",
                    base_obs_context,
                    baseline_journal_seq=baseline_journal_seq,
                    baseline_pending_revision=baseline_pending_revision,
                    timeout_seconds=timeout_s,
                    outcome="subscribed",
                )

                snapshot = await self._load_idle_runtime_snapshot(execution_id)
                pending_revision = int(snapshot["pending_input_revision"])
                if not is_stale_pending_input_wake(
                    pending_revision=pending_revision,
                    baseline_pending_revision=baseline_pending_revision,
                    has_pending_input=bool(snapshot["pending_input_injections"]),
                ):
                    pending_event = {
                        "event": "execution_pending_input_appended",
                        "data": {
                            "execution_id": execution_id,
                            "revision": pending_revision,
                            "source": "durable_pending_input_catchup",
                        },
                    }
                    result, baseline_pending_revision, baseline_journal_seq = (
                        await self._handle_idle_runtime_event(
                            pending_event,
                            ctx=ctx,
                            state=state,
                            nodes=nodes,
                            processor_map=processor_map,
                            context_builder=context_builder,
                            execution_id=execution_id,
                            baseline_pending_revision=baseline_pending_revision,
                            baseline_journal_seq=baseline_journal_seq,
                            base_obs_context=base_obs_context,
                        )
                    )
                    if result is not None:
                        return result
                else:
                    baseline_pending_revision = max(
                        baseline_pending_revision,
                        pending_revision,
                    )
                    ctx.set_cache(
                        METABOLIC_IDLE_PENDING_INPUT_REVISION,
                        baseline_pending_revision,
                    )

                async def _apply_durable_journal_catchup() -> bool | None:
                    nonlocal baseline_pending_revision, baseline_journal_seq
                    async for event in self._iter_idle_runtime_journal_catchup(
                        execution_id,
                        baseline_journal_seq=baseline_journal_seq,
                    ):
                        result, baseline_pending_revision, baseline_journal_seq = (
                            await self._handle_idle_runtime_event(
                                event,
                                ctx=ctx,
                                state=state,
                                nodes=nodes,
                                processor_map=processor_map,
                                context_builder=context_builder,
                                execution_id=execution_id,
                                baseline_pending_revision=baseline_pending_revision,
                                baseline_journal_seq=baseline_journal_seq,
                                base_obs_context=base_obs_context,
                            )
                        )
                        if result is not None:
                            return result
                    return None

                catchup_result = await _apply_durable_journal_catchup()
                if catchup_result is not None:
                    return catchup_result

                async def _reconcile_live_journal_event(event: Any) -> bool | None:
                    wake_fact = normalize_runtime_wake_event(event)
                    if not wake_fact.is_journal_fact:
                        return None
                    signal_seq = int(wake_fact.journal_seq or 0)
                    if signal_seq <= baseline_journal_seq:
                        return None
                    catchup_result = await _apply_durable_journal_catchup()
                    if catchup_result is not None:
                        return catchup_result
                    if signal_seq > baseline_journal_seq + 1:
                        raise _IdleRuntimeJournalGap(
                            "graph idle live journal gap after durable reconciliation: "
                            f"execution_id={execution_id} expected_seq={baseline_journal_seq + 1} "
                            f"observed_seq={signal_seq}"
                        )
                    return None

                while True:
                    buffered_event = await subscription.get_nowait()
                    if buffered_event is None:
                        break
                    reconcile_result = await _reconcile_live_journal_event(buffered_event)
                    if reconcile_result is not None:
                        return reconcile_result
                    result, baseline_pending_revision, baseline_journal_seq = (
                        await self._handle_idle_runtime_event(
                            buffered_event,
                            ctx=ctx,
                            state=state,
                            nodes=nodes,
                            processor_map=processor_map,
                            context_builder=context_builder,
                            execution_id=execution_id,
                            baseline_pending_revision=baseline_pending_revision,
                            baseline_journal_seq=baseline_journal_seq,
                            base_obs_context=base_obs_context,
                        )
                    )
                    if result is not None:
                        return result

                iterator = subscription.__aiter__()
                while True:
                    try:
                        event = await anext(iterator)
                    except StopAsyncIteration:
                        catchup_result = await _apply_durable_journal_catchup()
                        if catchup_result is not None:
                            return catchup_result
                        return False
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "[GraphExecutor] Idle runtime subscription disconnected; "
                            "checking durable journal before exit: %s",
                            exc,
                        )
                        catchup_result = await _apply_durable_journal_catchup()
                        if catchup_result is not None:
                            return catchup_result
                        raise _IdleRuntimeSubscriptionDisconnected(str(exc)) from exc
                    reconcile_result = await _reconcile_live_journal_event(event)
                    if reconcile_result is not None:
                        return reconcile_result
                    result, baseline_pending_revision, baseline_journal_seq = (
                        await self._handle_idle_runtime_event(
                            event,
                            ctx=ctx,
                            state=state,
                            nodes=nodes,
                            processor_map=processor_map,
                            context_builder=context_builder,
                            execution_id=execution_id,
                            baseline_pending_revision=baseline_pending_revision,
                            baseline_journal_seq=baseline_journal_seq,
                            base_obs_context=base_obs_context,
                        )
                    )
                    if result is not None:
                        return result
        except asyncio.CancelledError:
            raise
        except (_IdleRuntimeJournalGap, _IdleRuntimeSubscriptionDisconnected):
            raise
        except Exception as exc:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.parent_idle_resume.resume_result",
                base_obs_context,
                wake_reason="exception",
                resume_outcome="exception",
                error_class=type(exc).__name__,
            )
            logger.debug("[GraphExecutor] Idle resume subscription stopped: %s", exc)
            raise
        finally:
            await self._close_idle_runtime_subscription(subscription)

    def _build_loop_executor(self, *, node_router=None) -> GraphLoopExecutor:
        runtime_node_router = node_router or self.node_router
        callbacks = GraphLoopExecutorCallbacks(
            get_proc_attr=self._get_proc_attr,
            save_checkpoint=self._save_checkpoint,
            build_edge_context=self._build_edge_context,
            handle_node_error=self._handle_node_error,
            emit_interrupt_event=self._emit_interrupt_event,
            collect_selective_metadata=self._collect_selective_metadata,
            execute_node_stream=self._execute_node_stream,
            process_parallel_block=self._process_parallel_block,
            record_node_completion=self._record_node_completion,
            filter_already_executed=self._filter_already_executed,
            select_next_and_queue_rest=self._select_next_and_queue_rest,
            allow_cyclic_revisit=self._allow_cyclic_revisit,
            wait_for_idle_resume=self._wait_for_idle_resume,
        )
        return GraphLoopExecutor(
            edge_manager=self.edge_manager,
            node_router=runtime_node_router,
            parallel_executor=self.parallel_executor,
            checkpoint_manager=self.checkpoint_manager,
            interrupt_manager=self.interrupt_manager,
            callbacks=callbacks,
        )
