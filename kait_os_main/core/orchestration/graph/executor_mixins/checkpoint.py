from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from copy import deepcopy
from typing import Any

from sqlalchemy import select

from kait_os_main.core.common.enums import CheckpointNamespace, CheckpointType
from kait_os_main.core.common.events import event as evt
from kait_os_main.core.common.interrupts import InterruptInfo
from kait_os_main.core.execution.durable_transition_contract import (
    DurableParticipantRef,
    DurableTransitionContext,
    DurableTransitionSpec,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
)
from kait_os_main.core.execution.graph_hitl_transition_contract import (
    GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
    GRAPH_HITL_VALIDATED_RECEIPT_FIELD,
)
from kait_os_main.core.orchestration.graph.edges.selective_metadata import collect_selective_metadata
from kait_os_main.core.orchestration.graph.execution.await_utils import record_node_completion
from kait_os_main.core.orchestration.graph.execution.checkpoint_manager import (
    CheckpointManager,
    CheckpointPersistenceError,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import LAST_ERROR
from kait_os_main.core.orchestration.graph.execution.cyclic_utils import allow_cyclic_revisit
from kait_os_main.core.orchestration.graph.execution.edge_context_builder import build_edge_context
from kait_os_main.core.orchestration.graph.execution.errors import NodeErrorInfo
from kait_os_main.core.orchestration.graph.execution.node_utils import (
    filter_already_executed,
    select_next_and_queue_rest,
)
from kait_os_main.core.runtime.service_ports import (
    commit_durable_transition,
    get_graph_hitl_participant_verifiers,
    terminalize_graph_hitl_resume_actor,
)
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


class GraphExecutorCheckpointMixin:
    """체크포인트/에러 라우팅/노드 기록 책임."""

    async def _save_checkpoint(
        self,
        ctx,
        checkpoint_type: str = CheckpointType.AUTO.value,
        interrupt_info: InterruptInfo | None = None,
    ) -> str | None:
        if checkpoint_type == CheckpointType.INTERRUPT.value:
            if not isinstance(interrupt_info, dict):
                raise CheckpointPersistenceError(
                    "Interrupt checkpoint requires interrupt_info"
                )
            return await self._commit_interrupt_checkpoint(ctx, interrupt_info)

        if self.unit_of_work is not None:
            from kait_os_main.core.common.checkpoints import close_checkpoint_store, get_graph_checkpoint_store

            async with self.unit_of_work.open("orchestration.checkpoint_save") as checkpoint_db:
                checkpoint_store = get_graph_checkpoint_store(db=checkpoint_db)
                try:
                    return await CheckpointManager(checkpoint_store).save(
                        ctx,
                        checkpoint_type,
                        interrupt_info,
                    )
                finally:
                    await close_checkpoint_store(checkpoint_store)
        if not self.checkpoint_manager:
            return None
        return await self.checkpoint_manager.save(ctx, checkpoint_type, interrupt_info)

    async def _commit_interrupt_checkpoint(
        self,
        ctx,
        interrupt_info: dict[str, Any],
    ) -> str:
        """Commit the resumable checkpoint and journal receipt before actionability."""

        if self.unit_of_work is None:
            raise CheckpointPersistenceError(
                "Interrupt actionability requires a durable transition unit of work"
            )

        execution_id = str(getattr(ctx, "execution_id", "") or "").strip()
        if not execution_id:
            raise CheckpointPersistenceError(
                "Interrupt actionability requires an execution_id"
            )

        source_node_id = str(
            interrupt_info.get("source_node_id")
            or interrupt_info.get("node_id")
            or getattr(ctx, "current_node_id", "")
            or ""
        ).strip()
        if not source_node_id:
            raise CheckpointPersistenceError(
                "Interrupt actionability requires a source node identity"
            )

        turn_id = str(getattr(ctx, "turn_id", "") or "").strip() or None
        identity_material = "|".join(
            (
                execution_id,
                str(getattr(ctx, "session_id", "") or ""),
                turn_id or "",
                source_node_id,
                str(interrupt_info.get("step", getattr(ctx, "current_step", 0))),
            )
        )
        identity_digest = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
        transition_id = f"graph_hitl:{identity_digest}"
        checkpoint_id = f"cp_hitl_{identity_digest[:24]}"
        participant_ref = DurableParticipantRef(
            kind="checkpoint_record",
            stable_id=checkpoint_id,
            owner_scope=execution_id,
            expected_version_or_status=CheckpointType.INTERRUPT.value,
        )

        async def _prepare_checkpoint(
            db: Any,
            transition_context: DurableTransitionContext,
        ) -> None:
            receipt = transition_context.candidate_receipt
            receipt_dict = transition_context.receipt_transport()
            checkpoint_interrupt_info = deepcopy(interrupt_info)
            checkpoint_interrupt_info["durable_transition_receipt"] = receipt_dict
            state = CheckpointManager.build_state(
                ctx,
                CheckpointType.INTERRUPT.value,
                checkpoint_interrupt_info,
            )
            json_state = json.loads(safe_json_dumps(state))
            db.add(
                CheckpointRecord(
                    checkpoint_id=checkpoint_id,
                    namespace=CheckpointNamespace.GRAPH.value,
                    session_id=getattr(ctx, "session_id", None),
                    ai_instance_id=getattr(ctx, "ai_instance_id", None),
                    user_id=getattr(ctx, "user_id", None),
                    payload=json_state,
                    metadata_={
                        "transition_kind": receipt.transition_kind,
                        "transition_id": receipt.transition_id,
                    },
                )
            )

        try:
            receipt = await commit_durable_transition(
                DurableTransitionSpec(
                    transition_kind=GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
                    transition_id=transition_id,
                    execution_id=execution_id,
                    event_type="hitl_actionable_wait_committed",
                    idempotency_key=f"graph-hitl:{identity_digest}",
                    data={
                        "checkpoint_id": checkpoint_id,
                        "source_node_id": source_node_id,
                        "current_step": getattr(ctx, "current_step", None),
                        "interrupt_type": interrupt_info.get("interrupt_type", "approval"),
                    },
                    session_id=getattr(ctx, "session_id", None),
                    ai_instance_id=getattr(ctx, "ai_instance_id", None),
                    user_id=getattr(ctx, "user_id", None),
                    turn_id=turn_id,
                    source="graph_hitl",
                    participant_refs=(participant_ref,),
                    require_process_generation=True,
                ),
                unit_of_work=self.unit_of_work,
                participants=(_prepare_checkpoint,),
                participant_verifiers=get_graph_hitl_participant_verifiers(),
            )
        except Exception as exc:
            raise CheckpointPersistenceError(
                "Failed to commit graph HITL actionable wait"
            ) from exc

        receipt_dict = transition_receipt_to_dict(receipt)
        transition_receipt_from_dict(receipt_dict)
        async with self.unit_of_work.open(
            "orchestration.hitl_checkpoint_receipt_verify"
        ) as verify_db:
            result = await verify_db.execute(
                select(CheckpointRecord).where(
                    CheckpointRecord.checkpoint_id == checkpoint_id,
                    CheckpointRecord.namespace == CheckpointNamespace.GRAPH.value,
                ).limit(1)
            )
            committed_checkpoint = result.scalar_one_or_none()
        committed_state = (
            committed_checkpoint.payload
            if committed_checkpoint is not None
            and isinstance(committed_checkpoint.payload, Mapping)
            else None
        )
        committed_interrupt_info = (
            committed_state.get("interrupt_info")
            if isinstance(committed_state, Mapping)
            else None
        )
        stored_receipt_dict = (
            committed_interrupt_info.get("durable_transition_receipt")
            if isinstance(committed_interrupt_info, Mapping)
            else None
        )
        if stored_receipt_dict != receipt_dict:
            raise CheckpointPersistenceError(
                "Committed HITL checkpoint receipt differs from the durable transition receipt"
            )
        interrupt_info["durable_transition_receipt"] = receipt_dict
        interrupt_info[GRAPH_HITL_VALIDATED_RECEIPT_FIELD] = deepcopy(receipt_dict)
        return checkpoint_id

    async def load_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        if not self.checkpoint_manager:
            logger.warning("[GraphExecutor] No checkpoint store configured")
            return None
        return await self.checkpoint_manager.load(checkpoint_id)

    async def resume_from_checkpoint(
        self,
        checkpoint_id: str,
        checkpoint_state: dict[str, Any] | None = None,
        user_decision: str = "approve",
        modified_input: Any | None = None,
        pipeline_graph: dict[str, Any] | None = None,
        processor_map: dict[str, Any] | None = None,
        context_builder=None,
        processor_runner=None,
        execution_log_service=None,
        resume_authority: Any | None = None,
        resume_lifecycle: Any | None = None,
        terminalize_resume_actor: Callable[..., Awaitable[None]] | None = None,
    ) -> AsyncGenerator[str, None]:
        resume_failed = False
        checkpoint_consume_attempted = False
        terminal_settlement_attempted = False

        async def _settle(event: Any) -> None:
            nonlocal terminal_settlement_attempted
            if terminal_settlement_attempted:
                return
            terminal_settlement_attempted = True
            if resume_authority is None:
                return
            if resume_lifecycle is not None:
                await resume_lifecycle.settle(event)
                return
            if terminalize_resume_actor is None:
                if self.unit_of_work is None:
                    raise RuntimeError(
                        "Graph HITL resume authority requires a durable terminal unit of work"
                    )
                await terminalize_graph_hitl_resume_actor(
                    authority=resume_authority,
                    event=event,
                    checkpoint_id=checkpoint_id,
                    unit_of_work=self.unit_of_work,
                )
                return
            await terminalize_resume_actor(
                authority=resume_authority,
                event=event,
                checkpoint_id=checkpoint_id,
            )

        checkpoint_state = checkpoint_state or await self.load_checkpoint(checkpoint_id)
        if not checkpoint_state:
            missing_event = evt.error(
                f"Checkpoint not found: {checkpoint_id}",
                details={
                    "reason": "graph_hitl_resume_checkpoint_missing",
                    "error_info": {
                        "reason": "graph_hitl_resume_checkpoint_missing",
                        "checkpoint_id": checkpoint_id,
                    },
                },
            )
            await _settle(missing_event)
            yield missing_event
            return

        checkpoint_manager = self.checkpoint_manager or CheckpointManager(None)
        next_node_id, state, error_message = checkpoint_manager.prepare_resume_state(
            checkpoint_state, user_decision, modified_input
        )
        logger.info("[GraphExecutor] Resuming from checkpoint %s, decision=%s", checkpoint_id, user_decision)

        try:
            if error_message == "rejection_no_node":
                rejection_event = evt.execution_rejected(
                    checkpoint_id=checkpoint_id,
                    message="Execution rejected by user",
                )
                await _settle(rejection_event)
                yield rejection_event
                return
            if error_message == "no_continue_node":
                no_continue_event = evt.error(
                    "No continue node specified in interrupt info",
                    details={
                        "reason": "graph_hitl_resume_no_continue_node",
                        "error_info": {
                            "reason": "graph_hitl_resume_no_continue_node",
                            "checkpoint_id": checkpoint_id,
                        },
                    },
                )
                await _settle(no_continue_event)
                yield no_continue_event
                return

            yield evt.execution_resumed(
                checkpoint_id=checkpoint_id,
                user_decision=user_decision,
                continue_node_id=next_node_id,
                current_step=checkpoint_state.get("current_step", 0),
            )

            resume_params = checkpoint_manager.build_resume_params(checkpoint_state, state, next_node_id)
            async for event in self.execute_graph(
                pipeline_graph=pipeline_graph,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                **resume_params,
            ):
                event_type = getattr(event, "event_type", None)
                normalized_event_type = str(
                    getattr(event_type, "value", event_type) or ""
                ).strip().lower()
                if normalized_event_type in {
                    "error",
                    "execution_error",
                    "execution_timeout",
                    "execution_rejected",
                    "pipeline_interrupted",
                }:
                    resume_failed = True
                    await _settle(event)
                elif (
                    normalized_event_type in {"pipeline_end", "execution_complete"}
                    and not resume_failed
                    and not checkpoint_consume_attempted
                ):
                    checkpoint_consume_attempted = True
                    if resume_authority is not None:
                        await _settle(event)
                    elif self.unit_of_work is not None:
                        from kait_os_main.core.common.checkpoints import (
                            close_checkpoint_store,
                            get_graph_checkpoint_store,
                        )

                        async with self.unit_of_work.open("orchestration.resume_delete") as delete_db:
                            delete_store = get_graph_checkpoint_store(db=delete_db)
                            try:
                                await delete_store.delete(checkpoint_id)
                            finally:
                                await close_checkpoint_store(delete_store)
                    elif self.checkpoint_manager is not None:
                        await self.checkpoint_manager.delete(checkpoint_id)
                yield event

            if resume_authority is not None and not terminal_settlement_attempted:
                missing_terminal_event = evt.error(
                    "Graph HITL resume ended without a terminal event",
                    details={
                        "reason": "graph_hitl_resume_terminal_missing",
                        "error_info": {
                            "reason": "graph_hitl_resume_terminal_missing",
                            "checkpoint_id": checkpoint_id,
                        },
                    },
                )
                await _settle(missing_terminal_event)
                yield missing_terminal_event
        except GeneratorExit:
            raise
        except BaseException as exc:
            if not terminal_settlement_attempted and resume_authority is not None:
                reason = (
                    "graph_hitl_resume_cancelled"
                    if isinstance(exc, asyncio.CancelledError)
                    else "graph_hitl_resume_exception"
                )
                await _settle(
                    evt.pipeline_interrupted(
                        final_response="",
                        terminal_processors=[],
                        pipeline_state={},
                        reason=reason,
                        error_info={
                            "reason": reason,
                            "message": str(exc) or type(exc).__name__,
                        },
                    )
                )
            raise
        finally:
            if not terminal_settlement_attempted and resume_authority is not None:
                await _settle(
                    evt.pipeline_interrupted(
                        final_response="",
                        terminal_processors=[],
                        pipeline_state={},
                        reason="graph_hitl_resume_consumer_closed",
                        error_info={
                            "reason": "graph_hitl_resume_consumer_closed",
                            "message": "Graph HITL resume stream closed before terminal finality",
                        },
                    )
                )

    async def _record_node_completion(
        self,
        ctx,
        node_id: str,
        output: Any,
        await_ready_queue: list[str],
        executed_nodes: set[str] | None = None,
    ) -> tuple[list[str], list[Any]]:
        return await record_node_completion(
            ctx=ctx,
            node_id=node_id,
            output=output,
            await_ready_queue=await_ready_queue,
            executed_nodes=executed_nodes,
        )

    def _filter_already_executed(
        self,
        next_nodes: list[str],
        executed_nodes: set[str] | None = None,
    ) -> list[str]:
        return filter_already_executed(next_nodes, executed_nodes)

    def _allow_cyclic_revisit(
        self,
        ctx,
        executed_nodes: set[str],
        cyclic_info: dict[str, Any],
    ) -> set[str]:
        return allow_cyclic_revisit(ctx, executed_nodes, cyclic_info)

    def _select_next_and_queue_rest(
        self,
        next_nodes: list[str],
        await_ready_queue: list[str],
        executed_nodes: set[str],
    ) -> str | None:
        return select_next_and_queue_rest(next_nodes, await_ready_queue, executed_nodes)

    def _build_edge_context(
        self,
        ctx,
        current_node_id: str,
        step: int,
        processor: Any | None = None,
        source_node_output: Any | None = None,
    ) -> dict[str, Any]:
        return build_edge_context(
            ctx=ctx,
            current_node_id=current_node_id,
            step=step,
            processor=processor,
            source_node_output=source_node_output,
        )

    async def _handle_node_error(
        self,
        error_info: NodeErrorInfo,
        ctx,
    ) -> list[str] | None:
        logger.error(
            "[GraphExecutor] Node '%s' failed: %s - %s",
            error_info.node_id,
            error_info.error_type,
            error_info.message,
        )

        if not self.edge_manager:
            logger.critical(
                "[GraphExecutor] edge_manager is None during error handling! This represents a critical initialization failure."
            )
            raise RuntimeError("GraphExecutor.edge_manager is not initialized. Cannot handle node error.")

        edge_context = self._build_edge_context(ctx, error_info.node_id, error_info.step)
        error_handler_nodes = await self.edge_manager.get_error_handler(
            error_info.node_id,
            error_info.to_dict(),
            edge_context,
        )

        if error_handler_nodes:
            logger.info("[GraphExecutor] Error handled by error edge -> %s", error_handler_nodes)
            ctx.set_cache(LAST_ERROR, error_info.to_dict())
            return error_handler_nodes

        ctx.set_cache(LAST_ERROR, error_info.to_dict())
        return None

    def _emit_interrupt_event(
        self,
        ctx,
        checkpoint_id: str,
        interrupt_info: dict[str, Any],
        source_node_id: str,
    ):
        return self.interrupt_manager.create_interrupt_requested_event(
            ctx,
            checkpoint_id,
            interrupt_info,
            source_node_id,
        )

    def _collect_selective_metadata(
        self,
        ctx,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return collect_selective_metadata(self.edge_manager, ctx)
