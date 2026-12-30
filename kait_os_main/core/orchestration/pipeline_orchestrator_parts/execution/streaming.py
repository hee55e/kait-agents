"""Streaming execution responsibilities for pipeline orchestrator."""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.skills.contracts import ProcessorSkillProfile, normalize_skill_name
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.execution.identity_invariants import ensure_execution_identity_metadata
from kait_os_main.core.common.events import (
    get_event_trace_context,
    normalize_event_envelope,
    reset_event_trace_context,
    set_event_trace_context,
)
from kait_os_main.core.context.provider import require_context_builder_instance as _require_context_builder_instance
from kait_os_main.core.input import normalize_attachments as normalize_request_attachments
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    METABOLIC_IDLE_TIMEOUT_SEC,
)
from kait_os_main.core.orchestration.graph.pipeline_validator import PipelineValidator
from kait_os_main.core.permissions.workspace_authority import resolve_workspace_authority_metadata
from kait_os_main.core.skills.request_snapshot import (
    build_request_skill_filter_params,
    merge_user_skill_manifests,
)
from kait_os_main.core.skills.search_mode import resolve_graph_skill_context_mode
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.sse_helper import sse

from ...graph import GraphExecutor, GraphLoader
from ...graph.events import ExecutionEvent

logger = logging.getLogger("kait_os_main.core.orchestration.pipeline_orchestrator")

# Server-owned pipeline_state/filter_params key carrying the resolved Skill
# disclosure mode. Advisory telemetry for downstream consumers only: authority
# is always recomputed from hard-bound allowed_tools.
SKILL_CONTEXT_MODE_KEY = "skill_context_mode"


class PipelineOrchestratorStreamingMixin:
    async def stream_turn(
        self,
        db,
        ai_instance_id: UUID,
        user_input: UniversalContent,
        unit_of_work=None,
        session_id: UUID | None = None,
        input_type: str = "text",
        attachments: list | None = None,
        world_session_id: UUID | None = None,
        start_node_id: str | None = None,
        filter_params: dict | None = None,
        execution_id: str | None = None,
        request_input_data: dict[str, Any] | None = None,
        yield_original_event: bool = False,
    ) -> AsyncGenerator[str | ExecutionEvent, None]:
        """
        스트리밍 실행 - 적절한 SSE 이벤트와 함께

        Args:
            db: 데이터베이스 세션
            ai_instance_id: AI 인스턴스 ID
            user_input: 사용자 입력
            session_id: 세션 ID
            input_type: 입력 타입
            attachments: 첨부파일
            world_session_id: 월드 세션 ID
            start_node_id: 그래프 실행 시작 노드 (기본 entry 노드 대체)

        Yields:
            SSE 형식의 스트리밍 응답
        """
        state = {"graph_executor": None}
        trace_token = self._bind_stream_trace_context(execution_id=execution_id)
        try:
            try:
                async for output in self._stream_turn_impl(
                    db=db,
                    unit_of_work=unit_of_work,
                    ai_instance_id=ai_instance_id,
                    user_input=user_input,
                    session_id=session_id,
                    input_type=input_type,
                    attachments=attachments,
                    world_session_id=world_session_id,
                    start_node_id=start_node_id,
                    filter_params=filter_params,
                    execution_id=execution_id,
                    request_input_data=request_input_data,
                    yield_original_event=yield_original_event,
                    state=state,
                ):
                    yield output

            except asyncio.CancelledError:
                logger.info("[stream_turn] ⚠️ Runtime task cancelled for AI %s", ai_instance_id)
                interrupted_event = self._build_interrupted_event_payload(
                    graph_executor=state["graph_executor"],
                    reason="system_cancelled",
                )
                if interrupted_event is not None:
                    yield interrupted_event
                raise
            except Exception as e:
                error_message = extract_error_message(e)
                logger.error("스트리밍 중 오류: %s", error_message)
                logger.error(traceback.format_exc())
                interrupted_event = self._build_interrupted_event_payload(
                    graph_executor=state["graph_executor"],
                    reason="error",
                    error=e,
                )
                if interrupted_event is not None:
                    yield interrupted_event
                yield sse.error(error_message)
        finally:
            reset_event_trace_context(trace_token)

    @staticmethod
    def _bind_stream_trace_context(*, execution_id: str | None):
        return PipelineOrchestratorStreamingMixin._bind_trace_context(execution_id=execution_id)

    @staticmethod
    def _bind_trace_context(*, execution_id: str | None = None, turn_id: str | None = None):
        current_trace = get_event_trace_context()
        resolved_execution_id = str(execution_id).strip() if execution_id else current_trace.get("execution_id")
        resolved_turn_id = turn_id or current_trace.get("turn_id") or str(uuid4())
        return set_event_trace_context(
            execution_id=resolved_execution_id,
            turn_id=resolved_turn_id,
            assistant_boundary_id=current_trace.get("assistant_boundary_id"),
        )

    async def _stream_turn_impl(
        self,
        *,
        db,
        unit_of_work,
        ai_instance_id: UUID,
        user_input: UniversalContent,
        session_id: UUID | None,
        input_type: str,
        attachments: list | None,
        world_session_id: UUID | None,
        start_node_id: str | None,
        filter_params: dict | None,
        execution_id: str | None,
        request_input_data: dict[str, Any] | None,
        yield_original_event: bool,
        state: dict[str, Any],
    ) -> AsyncGenerator[str | ExecutionEvent, None]:
        self._log_stream_start(ai_instance_id=ai_instance_id, world_session_id=world_session_id)
        attachments = self._normalize_attachments(attachments)
        run_cache = {}
        # A reclaimed or continued execution keeps the grants its own earlier
        # skill_search earned. Only the grant bucket is restored, into the
        # execution-owned run_cache: no prompt, profile or snapshot byte changes.
        if execution_id:
            try:
                from kait_os_main.core.skills.turn_grants import (
                    load_durable_search_grants,
                    merge_search_grants,
                )

                durable_grants = await load_durable_search_grants(execution_id)
                if durable_grants:
                    merge_search_grants(run_cache, durable_grants, execution_id=execution_id)
            except Exception as exc:  # noqa: BLE001 - restore is advisory, never fatal
                logger.debug("[stream_turn] Durable skill grant restore skipped (%s)", type(exc).__name__)
        if isinstance(filter_params, dict):
            if METABOLIC_IDLE_TIMEOUT_SEC in filter_params:
                run_cache[METABOLIC_IDLE_TIMEOUT_SEC] = filter_params.get(METABOLIC_IDLE_TIMEOUT_SEC)
        filter_params = dict(filter_params) if isinstance(filter_params, dict) else {}
        filter_params.pop("skill_manifest_snapshot", None)
        filter_params.pop("skill_manifest_conflicts", None)
        filter_params.pop("skill_manifest_snapshot_fingerprint", None)
        # Server-owned binding fact. Remove any caller-supplied value first; the
        # authoritative value is derived below from hard-bound allowed_tools.
        filter_params.pop(SKILL_CONTEXT_MODE_KEY, None)
        # This is server-owned request state. Remove any caller-supplied value,
        # then use the already-authenticated row snapshot when it is complete.
        filter_params.pop("_authenticated_user_profile", None)
        authenticated_profile = self._capture_authenticated_user_profile_snapshot()
        if authenticated_profile is not None:
            filter_params["_authenticated_user_profile"] = authenticated_profile
        normalized_request_input_data = self._normalize_request_input_data_for_execution(
            request_input_data=request_input_data,
            user_id=self._user_id_str,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            user_input=user_input,
            input_type=input_type,
            attachments=attachments,
            world_session_id=world_session_id,
        )
        logger.info("[stream_turn] Runtime cache minimal - ensuring processor independence")

        session_id_str = str(session_id or uuid4())
        execution_log_service = self._create_request_execution_log(session_id_str)

        # Server-owned subagent worker contract (never from filter_params).
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_input_data

        worker_contract = extract_worker_contract_from_input_data(normalized_request_input_data)

        if unit_of_work is None:
            load_result = await self._load_pipeline_for_stream(
                db=db,
                ai_instance_id=ai_instance_id,
                input_type=input_type,
                start_node_id=start_node_id,
                worker_contract=worker_contract,
            )
        else:
            async with unit_of_work.open("orchestration.graph_load") as graph_load_db:
                load_result = await self._load_pipeline_for_stream(
                    db=graph_load_db,
                    ai_instance_id=ai_instance_id,
                    input_type=input_type,
                    start_node_id=start_node_id,
                    worker_contract=worker_contract,
                )
        if load_result["error_event"]:
            yield load_result["error_event"]
            return

        pipeline_graph = load_result["pipeline_graph"]
        processor_map = load_result["processor_map"]
        pipeline_processors = load_result["pipeline_processors"]

        # GraphLoader keeps repository-backed instances in processor_map and
        # appends synthetic inline instances only to the reachable list. Preserve
        # that provenance by object identity, never by caller-controlled IDs/config.
        persisted_instances = {id(processor) for processor in processor_map.values()}
        trusted_metadata, workspace_reason = await resolve_workspace_authority_metadata(
            metadata=normalized_request_input_data.get("metadata"),
            processors=[processor for processor in pipeline_processors if id(processor) in persisted_instances],
            user_id=self._user_id_str,
            db=db,
            unit_of_work=unit_of_work,
        )
        if worker_contract is not None and worker_contract.worktree:
            # Subagent worker with isolation: worktree. The authority above
            # admitted the repository root; the worker's project_root/mount
            # now point at its own checkout under that root (server-written).
            from kait_os_main.services.execution.subagent_worker_worktree import (
                bind_worker_worktree_metadata,
                worktree_is_bound,
            )

            trusted_metadata = bind_worker_worktree_metadata(trusted_metadata, worker_contract)
            if not worktree_is_bound(trusted_metadata, worker_contract):
                yield sse.error(
                    "subagent worker worktree could not be bound to the trusted workspace "
                    f"(reason={(trusted_metadata.get('workspace_authority') or {}).get('reason') or workspace_reason})"
                )
                return
        normalized_request_input_data["metadata"] = trusted_metadata
        if workspace_reason:
            logger.info("Workspace project capabilities disabled reason=%s", workspace_reason)

        skill_snapshot_required, allowed_skill_names = self._resolve_skill_snapshot_preflight_scope(
            pipeline_processors
        )
        # Publish the resolved mode for downstream consumers (SkillContextFilter
        # already recomputes it; invoke_skill revalidates it). Advisory only: no
        # consumer may treat this value as execution authority.
        filter_params[SKILL_CONTEXT_MODE_KEY] = resolve_graph_skill_context_mode(pipeline_processors)
        skill_merge_kwargs = {
            "user_id": self._user_id_str,
            "request_metadata": normalized_request_input_data.get("metadata")
            if isinstance(normalized_request_input_data.get("metadata"), dict)
            else None,
            "skill_snapshot_required": skill_snapshot_required,
            "allowed_skill_names": allowed_skill_names,
        }
        if unit_of_work is None or not skill_snapshot_required:
            # required=False clears the request cache without touching a database.
            loaded_skill_count = await self._merge_user_skills_for_stream(db=db, **skill_merge_kwargs)
        else:
            async with unit_of_work.open("orchestration.skill_preflight") as skill_db:
                loaded_skill_count = await self._merge_user_skills_for_stream(db=skill_db, **skill_merge_kwargs)
        if skill_snapshot_required:
            filter_params.update(self._capture_request_skill_filter_params())
            logger.info(
                "✅ Loaded %s bound skill manifest(s) for execution-path processors (allowed_scope=%s)",
                loaded_skill_count,
                "all" if allowed_skill_names is None else len(allowed_skill_names),
            )
        else:
            logger.debug("⏭️ Skipped Skill preflight: no execution-path processor requires a Skill catalog")

        if not pipeline_graph.get("nodes"):
            yield sse.error("파이프라인 구조를 찾을 수 없습니다.")
            return

        pipeline_graph, graph_warnings, graph_error = self._validate_pipeline_graph(pipeline_graph)
        for warning_event in graph_warnings:
            yield warning_event
        if graph_error:
            yield graph_error
            return

        graph_executor = self._create_graph_executor(
            None if unit_of_work is not None else db,
            unit_of_work=unit_of_work,
        )
        state["graph_executor"] = graph_executor

        execution_result = await self._execute_stream_graph(
            graph_executor=graph_executor,
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            user_input=user_input,
            db=db,
            unit_of_work=unit_of_work,
            ai_instance_id=ai_instance_id,
            input_type=input_type,
            attachments=attachments,
            run_cache=run_cache,
            world_session_id=world_session_id,
            start_node_id=start_node_id,
            filter_params=filter_params,
            execution_id=execution_id,
            request_input_data=normalized_request_input_data,
            execution_log_service=execution_log_service,
            session_id_str=session_id_str,
            yield_original_event=yield_original_event,
        )
        async for output in execution_result["stream"]:
            yield output

        if execution_result["state"]["was_interrupted"]:
            logger.info(
                "[stream_turn] Pipeline interrupted (HITL/Cancelled) - Skipping idle status emission for %s",
                session_id_str,
            )
            return

        yield self._build_pipeline_idle_event(
            graph_executor=graph_executor,
            execution_log_service=execution_log_service,
            user_input=user_input,
            session_id_str=session_id_str,
        )
        logger.info("[stream_turn] Streaming completed successfully")

    @staticmethod
    def _capture_request_skill_filter_params() -> dict[str, Any]:
        return build_request_skill_filter_params()

    @staticmethod
    async def _merge_user_skills_for_stream(
        *,
        db: Any,
        user_id: Any,
        request_metadata: dict[str, Any] | None,
        skill_snapshot_required: bool,
        allowed_skill_names: list[str] | None,
    ) -> int:
        import time

        start = time.perf_counter()
        try:
            return await merge_user_skill_manifests(
                db=db,
                user_id=user_id,
                include_body=False,
                request_metadata=request_metadata,
                required=skill_snapshot_required,
                allowed_skill_names=allowed_skill_names,
            )
        except Exception as exc:
            logger.exception("[PipelineOrchestrator] Failed to load user skills")
            raise RuntimeError("Failed to load user skills") from exc
        finally:
            from kait_os_main.core.common.observability import record_performance_budget_probe

            record_performance_budget_probe(
                logger,
                budget_name="skill_preflight",
                duration_ms=(time.perf_counter() - start) * 1000,
                extra_fields={
                    "skill_preflight_include_body": False,
                    "skill_preflight_required": bool(skill_snapshot_required),
                    "skill_preflight_skipped": not bool(skill_snapshot_required),
                    "skill_preflight_allowed_skill_count": (
                        len(allowed_skill_names) if isinstance(allowed_skill_names, list) else None
                    ),
                },
            )

    @staticmethod
    def _resolve_skill_snapshot_preflight_scope(
        pipeline_processors: list[ProcessorUnit] | None,
    ) -> tuple[bool, list[str] | None]:
        """Return whether this graph turn needs a Skill snapshot and its scope.

        Skill snapshot loading is owned by ProcessorUnit runtime binding, not by
        user storage inventory. If no execution-path processor enables skills,
        preflight must skip and leave the request fail-closed. If any enabled
        profile has an empty allowlist, preserve the existing "all skills"
        semantics by returning ``allowed_skill_names=None``.

        A pure search-mode graph also skips: it discovers Skills through
        ``skill_search``, so materializing a catalog here would be work no model
        reads. ``invoke_skill`` revalidates its own resolver at call time, so the
        omission cannot widen invocation authority.
        """
        if not pipeline_processors:
            return False, []

        if resolve_graph_skill_context_mode(pipeline_processors) == "search":
            return False, []

        required = False
        all_skills_allowed = False
        allowed_names: set[str] = set()
        for processor in pipeline_processors:
            try:
                profile = ProcessorSkillProfile.from_processor_config(getattr(processor, "config", {}) or {})
            except Exception:
                skills_config = getattr(processor, "config", {}) or {}
                if not isinstance(skills_config, dict):
                    continue
                raw_profile = skills_config.get("skills")
                if not (isinstance(raw_profile, dict) and bool(raw_profile.get("enabled"))):
                    continue
                required = True
                all_skills_allowed = True
                continue

            if not profile.enabled:
                continue
            required = True
            if not profile.allowed_skills:
                all_skills_allowed = True
                continue
            for raw_name in profile.allowed_skills:
                try:
                    allowed_names.add(normalize_skill_name(str(raw_name)))
                except ValueError:
                    continue

        if not required:
            return False, []
        if all_skills_allowed:
            return True, None
        return True, sorted(allowed_names)

    @staticmethod
    def _normalize_request_input_data_for_execution(
        *,
        request_input_data: dict[str, Any] | None,
        user_id: str | None,
        ai_instance_id: UUID,
        session_id: UUID | None,
        user_input: UniversalContent,
        input_type: str,
        attachments: list | None,
        world_session_id: UUID | None,
    ) -> dict[str, Any]:
        base_input = dict(request_input_data) if isinstance(request_input_data, dict) else {}
        base_input.setdefault("ai_instance_id", str(ai_instance_id))
        if session_id is not None:
            base_input.setdefault("session_id", str(session_id))
        if world_session_id is not None:
            base_input.setdefault("world_session_id", str(world_session_id))
        base_input.setdefault("user_message", user_input)
        base_input.setdefault("input_type", input_type)
        if attachments is not None:
            base_input.setdefault("attachments", attachments)
        if user_id not in (None, ""):
            return ensure_execution_identity_metadata(
                base_input,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                origin=str(base_input.get("source") or "human_input"),
            )
        return base_input

    def _log_stream_start(self, *, ai_instance_id: UUID, world_session_id: UUID | None) -> None:
        logger.info("[stream_turn] Starting streaming for AI %s", ai_instance_id)
        logger.info("[stream_turn] 🌍 world_session_id: %s (type: %s)", world_session_id, type(world_session_id))

        if world_session_id:
            logger.info("🌍✅ [PipelineOrchestrator] WORLD SESSION ACTIVE: %s", world_session_id)
            return
        logger.info("🌍❌ [PipelineOrchestrator] NO WORLD SESSION (value: %s)", world_session_id)

    def _normalize_attachments(self, attachments: list | None) -> list | None:
        if not attachments:
            return attachments

        normalized_attachments = normalize_request_attachments(attachments)

        logger.debug("[stream_turn] Normalized %d attachments to dicts", len(normalized_attachments))
        return normalized_attachments

    def _create_request_execution_log(self, session_id_str: str):
        user_id = self._user_id_str
        execution_log_service = self.execution_log_factory.create_for_request(session_id_str, user_id)
        logger.info("[stream_turn] Created request-scoped execution log for session %s", session_id_str)
        return execution_log_service

    async def _load_pipeline_for_stream(
        self,
        *,
        db,
        ai_instance_id: UUID,
        input_type: str,
        start_node_id: str | None,
        worker_contract: Any = None,
    ) -> dict[str, Any]:
        graph_loader = GraphLoader(db)
        pipeline_graph, processor_map, pipeline_processors = await graph_loader.load_graph(
            ai_instance_id=ai_instance_id,
            input_type=input_type,
            start_node_id=start_node_id,
        )

        error_event = None
        if not pipeline_graph:
            error_event = sse.error(f"AI 인스턴스 또는 파이프라인을 찾을 수 없습니다: {ai_instance_id}")
        elif not pipeline_processors:
            error_event = sse.error(
                "파이프라인에 프로세서가 없습니다.",
                {"error_type": "pipeline_no_processor"},
            )
        elif worker_contract is not None:
            # Subagent worker turn: bind the run to the invoking LLM processor
            # only. Entry side-effect nodes and downstream branches of the
            # parent graph never execute for a worker; the persisted pipeline
            # is untouched (invocation-local copy through the canonical owner).
            from kait_os_main.core.agents.worker_graph_scope import (
                WorkerGraphScopeError,
                scope_pipeline_graph_to_worker,
            )

            try:
                scoped_graph, scoped_node_id, scoped_processor = scope_pipeline_graph_to_worker(
                    pipeline_graph, processor_map, worker_contract
                )
            except WorkerGraphScopeError as exc:
                error_event = sse.error(f"subagent worker refused: {exc} ({exc.error_code})")
            else:
                pipeline_graph, processor_map, pipeline_processors = graph_loader.prepare_graph(
                    scoped_graph,
                    [scoped_processor],
                    input_type=input_type,
                    graph_seed=str(ai_instance_id),
                    start_node_id=scoped_node_id,
                )
                if not pipeline_graph or not pipeline_processors:
                    error_event = sse.error("subagent worker refused: scoped pipeline could not be prepared")

        return {
            "pipeline_graph": pipeline_graph,
            "processor_map": processor_map,
            "pipeline_processors": pipeline_processors,
            "error_event": error_event,
        }

    def _validate_pipeline_graph(
        self,
        pipeline_graph: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str], str | None]:
        warnings: list[str] = []

        from kait_os_main.schemas.jsonb_validation import safe_validate_cognitive_pipeline

        validated_graph, error = safe_validate_cognitive_pipeline(pipeline_graph)
        if not validated_graph:
            logger.warning("[Schema Validation] Graph validation failed: %s", error)
            warnings.append(sse.warning("Graph schema validation failed", {"details": error}))
        else:
            pipeline_graph = validated_graph.model_dump(exclude_unset=True)
            logger.info("[Schema Validation] Graph schema validated & normalized")

        is_valid, messages, cleaned_graph = PipelineValidator.validate_pipeline_graph(pipeline_graph)

        if not is_valid:
            logger.error("[Pipeline Validation] Fatal errors: %s", messages)
            return pipeline_graph, warnings, sse.error("Invalid pipeline structure", {"errors": messages})

        if messages:
            logger.info("[Pipeline Validation] Warnings: %s", messages)

        return pipeline_graph, warnings, None

    def _create_graph_executor(self, db, checkpoint_store=None, unit_of_work=None) -> GraphExecutor:
        return GraphExecutor(db, checkpoint_store=checkpoint_store, unit_of_work=unit_of_work)

    async def _execute_stream_graph(
        self,
        *,
        graph_executor: GraphExecutor,
        pipeline_graph: dict[str, Any],
        processor_map: dict[str, ProcessorUnit],
        user_input: UniversalContent,
        db,
        unit_of_work,
        ai_instance_id: UUID,
        input_type: str,
        attachments: list | None,
        run_cache: dict[str, Any],
        world_session_id: UUID | None,
        start_node_id: str | None,
        filter_params: dict | None,
        execution_id: str | None,
        request_input_data: dict[str, Any] | None,
        execution_log_service,
        session_id_str: str,
        yield_original_event: bool,
    ) -> dict[str, Any]:
        context_builder = _require_context_builder_instance()
        processor_runner = self._get_processor_runner(
            db,
            execution_log_service,
            unit_of_work=unit_of_work,
        )
        state = {"was_interrupted": False}

        async def _stream_outputs():
            async for event in graph_executor.execute_graph(
                pipeline_graph=pipeline_graph,
                processor_map=processor_map,
                initial_input=user_input,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                session_id=session_id_str,
                ai_instance_id=ai_instance_id,
                input_type=input_type,
                attachments=attachments,
                run_cache=run_cache,
                world_session_id=world_session_id,
                user_id=self._user_id_str,
                start_node_id=start_node_id,
                filter_params=filter_params,
                execution_id=execution_id,
                request_input_data=request_input_data,
            ):
                converted, interrupted = self._serialize_graph_event(
                    event,
                    yield_original_event=yield_original_event,
                )
                state["was_interrupted"] = state["was_interrupted"] or interrupted
                for output in converted:
                    yield output

        return {
            "stream": _stream_outputs(),
            "state": state,
        }

    def _build_pipeline_idle_event(
        self,
        *,
        graph_executor: GraphExecutor,
        execution_log_service,
        user_input: UniversalContent,
        session_id_str: str,
    ) -> str:
        turn_result = execution_log_service.complete_turn()
        # This is a transport/status heartbeat emitted after the real terminal
        # event has already carried the assistant response. It must not repeat
        # terminal content, metadata, or executed-processor snapshots: those are
        # assistant-turn payloads and can contain user-owned input in fallback or
        # debug state. Re-emitting them here caused the idle event to append the
        # user's prompt into the live assistant bubble when no GraphExecutor
        # ``final_output`` attribute existed.
        payload = {
            "status": "idle",
            "pipeline_status": "idle",
            "session_id": session_id_str,
        }

        logger.info(
            "[🧹 Memory Cleanup] Pipeline entered idle for session %s... - stats=%s",
            session_id_str[:8],
            turn_result.get("stats") if isinstance(turn_result, dict) else None,
        )
        return sse.create_event("pipeline_status_update", payload)

    def _build_interrupted_event_payload(
        self,
        *,
        graph_executor: GraphExecutor | None,
        reason: str,
        error: BaseException | None = None,
    ) -> str | None:
        if graph_executor is None:
            return None

        interrupted_event = graph_executor.build_interrupted_event(reason=reason, error=error)
        if not interrupted_event:
            return None

        if isinstance(interrupted_event, ExecutionEvent):
            logger.info("[stream_turn] 🔄 Yielding pipeline_interrupted event for auto-save")
            return interrupted_event.to_sse()

        logger.info("[stream_turn] 🔄 Yielding pipeline_interrupted dict event for auto-save")
        normalized = (
            normalize_event_envelope(interrupted_event)
            if isinstance(interrupted_event, dict)
            else interrupted_event
        )
        return safe_json_dumps(normalized, ensure_ascii=False)
