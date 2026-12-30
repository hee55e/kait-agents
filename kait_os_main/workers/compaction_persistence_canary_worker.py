"""Isolated PostgreSQL canary for compaction current-turn persistence.

This worker is intentionally registered on a harness-provided unique ARQ queue.
It exercises production execution claim, process-generation/runnable-slot
binding, ``StreamingHandler._save_ai_response``, and atomic compaction adoption
without invoking a model or competing with the normal graph-worker fleet.
"""

from __future__ import annotations
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import compaction_turn_persistence as turn_persistence

import hashlib
import json
import os
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.common.observability.execution_trace import (
    close_execution_trace_handles,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    is_compaction_summary_payload,
)
from kait_os_main.core.execution.durable_transition_contract import (
    DurableTransitionReceipt,
    transition_receipt_to_dict,
)
from kait_os_main.core.execution.processor_types.llm import (
    execution_pipeline as execution_pipeline_module,
)
from kait_os_main.core.execution.response_modes import StreamingHandler
from kait_os_main.core.llm_direct import Message
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.db_models.session_runnable_slot import SessionRunnableSlot
from kait_os_main.services.execution.execution_runner import (
    _prepare_execution_run_start,
    update_execution_status,
)
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.orchestration_uow import (
    SQLAlchemyOrchestrationUnitOfWork,
)
from kait_os_main.services.execution.process_identity import (
    bind_execution_process_identity,
    build_execution_process_identity,
    reset_execution_process_identity,
)
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt,
    bind_session_runnable_slot_receipt,
    reset_session_runnable_slot_receipt,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.workers.graph_worker import (
    WorkerSettings as GraphWorkerSettings,
    resolve_graph_worker_queue_name,
    shutdown as graph_worker_shutdown,
    startup as graph_worker_startup,
)

ROOT = Path(__file__).resolve().parents[2]
CANARY_ROOT = (ROOT / ".kait-runtime" / "compaction-persistence-canary").resolve()
READY_FILE_ENV = "KAIT_COMPACTION_PERSISTENCE_CANARY_READY_FILE"
TASK_NAME = "run_compaction_persistence_canary"
_PROCESS_IMPORTED_AT = datetime.now(UTC).isoformat()


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _bounded_text(value: Any, *, limit: int = 4000) -> str:
    normalized = str(value or "")
    return normalized if len(normalized) <= limit else normalized[:limit] + "..."


def _owned_path(value: Any, *, field: str) -> Path:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"{field} is required")
    path = Path(raw).resolve()
    try:
        path.relative_to(CANARY_ROOT)
    except ValueError:
        raise ValueError(f"{field} must be inside {CANARY_ROOT}") from None
    return path


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tool_turn(
    *,
    execution_id: str,
    turn_id: str,
    boundary_id: str,
    occurrence_group: str,
    call_id: str,
    text: str,
) -> tuple[Message, Message]:
    trace_metadata = {
        "execution_id": execution_id,
        "turn_id": turn_id,
        "trace_key": f"execution_id:{execution_id}",
        "trace_key_source": "execution_id",
        "assistant_boundary_id": boundary_id,
        "recursion_occurrence_group": occurrence_group,
        "recursion_occurrence_index": 0,
        "compaction_persistence_canary": True,
    }
    tool_call = {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "read_file",
            "arguments": json.dumps({"path": "README.md"}, separators=(",", ":")),
        },
    }
    assistant = Message.assistant(
        content=[
            {
                "type": "tool_use",
                "id": call_id,
                "name": "read_file",
                "input": {"path": "README.md"},
            },
            {"type": "text", "text": text},
        ],
        tool_calls=[tool_call],
        metadata=trace_metadata,
    )
    tool = Message.tool(
        content={"content": f"{text}-tool-result"},
        tool_call_id=call_id,
        name="read_file",
        metadata={**trace_metadata, "recursion_occurrence_index": 1},
    )
    return assistant, tool


def _auto_compaction(
    *,
    snapshot_id: str,
    cutoff: int,
    summarized_source_messages: tuple[Message, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        summary_text=f"## Current boundary\n{snapshot_id}",
        original_user_prompt="continue the compaction persistence canary",
        origin_request=None,
        preserved_state=None,
        snapshot_id=snapshot_id,
        cutoff_message_order=cutoff,
        summarized_source_messages=summarized_source_messages,
        mode="auto",
        trigger_reason="compaction_persistence_canary",
        created_at=datetime.now(UTC),
        active_prompt_compaction_count=None,
        generation_diagnostics=None,
        board_projection_descriptors=(),
    )


def _summary_snapshot_id(row: ChatMessage) -> str | None:
    metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
    if not is_compaction_summary_payload(metadata=metadata, content=row.content):
        return None
    value = metadata.get("session_compaction_snapshot_id")
    return str(value).strip() if value not in (None, "") else None


def _contains_text(content: Any, expected: str) -> bool:
    if isinstance(content, str):
        return expected in content
    if not isinstance(content, list):
        return False
    return any(
        isinstance(part, dict)
        and part.get("type") == "text"
        and expected in str(part.get("text") or "")
        for part in content
    )


async def _load_persistence_snapshot(
    *,
    execution_id: UUID,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
) -> dict[str, Any]:
    async with AsyncSessionLocal(purpose="compaction_persistence_canary.verify") as db:
        state = await db.get(ExecutionState, execution_id)
        chat_rows = list(
            (
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == session_id)
                    .order_by(ChatMessage.message_order.asc())
                )
            ).scalars()
        )
        journal_rows = list(
            (
                await db.execute(
                    select(ExecutionEventJournal)
                    .where(ExecutionEventJournal.execution_id == execution_id)
                    .order_by(ExecutionEventJournal.seq.asc())
                )
            ).scalars()
        )
        slot = await db.get(
            SessionRunnableSlot,
            {
                "user_id": user_id,
                "session_id": session_id,
                "ai_instance_id": ai_instance_id,
            },
        )

    compaction_facts = [row for row in journal_rows if row.event_type == "compaction_fact"]
    return {
        "execution": {
            "status": getattr(state, "status", None),
            "lease_owner": getattr(state, "lease_owner", None),
            "process_generation": getattr(state, "process_generation", None),
            "lease_expires_at": (
                state.lease_expires_at.isoformat()
                if state is not None and state.lease_expires_at is not None
                else None
            ),
        },
        "chat": {
            "count": len(chat_rows),
            "roles": [str(row.sender_type) for row in chat_rows],
            "message_ids": [str(row.message_id) for row in chat_rows],
            "message_orders": [int(row.message_order) for row in chat_rows],
            "summary_snapshot_ids": [
                snapshot_id
                for row in chat_rows
                if (snapshot_id := _summary_snapshot_id(row)) is not None
            ],
            "assistant_boundary_ids": [
                (
                    row.message_metadata.get("assistant_boundary_id")
                    if isinstance(row.message_metadata, dict)
                    else None
                )
                for row in chat_rows
                if str(row.sender_type) in {"assistant", "tool"}
            ],
            "occurrence_groups": [
                (
                    row.message_metadata.get("recursion_occurrence_group")
                    if isinstance(row.message_metadata, dict)
                    else None
                )
                for row in chat_rows
            ],
            "durable_actor_input_boundary_orders": [
                int(row.message_order)
                for row in chat_rows
                if isinstance(row.message_metadata, dict)
                and row.message_metadata.get("durable_actor_input_boundary") is True
            ],
            "summary_cutoffs": [
                int(row.message_metadata.get("session_compaction_cutoff_order"))
                for row in chat_rows
                if is_compaction_summary_payload(
                    metadata=row.message_metadata if isinstance(row.message_metadata, dict) else {},
                    content=row.content,
                )
                and isinstance(
                    (row.message_metadata if isinstance(row.message_metadata, dict) else {}).get(
                        "session_compaction_cutoff_order"
                    ),
                    int,
                )
            ],
            "contains_predecessor_text": any(
                str(row.sender_type) == "assistant"
                and _contains_text(row.content, "canary recursion before summary 1")
                for row in chat_rows
            ),
            "contains_successor_text": any(
                str(row.sender_type) == "assistant"
                and _contains_text(row.content, "canary recursion between summaries")
                for row in chat_rows
            ),
        },
        "journal": {
            "count": len(journal_rows),
            "seqs": [int(row.seq) for row in journal_rows],
            "event_types": [str(row.event_type) for row in journal_rows],
            "compaction_fact_count": len(compaction_facts),
            "compaction_fact_seqs": [int(row.seq) for row in compaction_facts],
            "compaction_fact_idempotency_keys": [
                str(row.idempotency_key) for row in compaction_facts
            ],
            "prior_flush_receipts": [
                clone_json_value(row.payload.get("data", {}).get("projection_coverage_receipt"))
                for row in journal_rows
                if row.event_type == "assistant_stream_progress"
                and row.source == "recursion_input_injection_flush"
                and isinstance(row.payload, dict)
                and isinstance(row.payload.get("data"), dict)
                and isinstance(
                    row.payload.get("data", {}).get("projection_coverage_receipt"),
                    dict,
                )
            ],
        },
        "slot": (
            {
                "state": slot.state,
                "owner_execution_id": (
                    str(slot.owner_execution_id) if slot.owner_execution_id else None
                ),
                "owner_lease_owner": slot.owner_lease_owner,
                "owner_process_generation": slot.owner_process_generation,
                "owner_epoch": int(slot.owner_epoch),
            }
            if slot is not None
            else None
        ),
    }


def _assert_persistence_snapshot(
    snapshot: dict[str, Any],
    *,
    expected_snapshot_ids: list[str],
    expected_generation: str,
) -> None:
    expected_roles = ["assistant", "tool", "user", "assistant", "tool", "user"]
    chat = snapshot["chat"]
    journal = snapshot["journal"]
    execution = snapshot["execution"]
    if chat["roles"] != expected_roles:
        raise RuntimeError(f"unexpected durable role order: {chat['roles']}")
    if chat["summary_snapshot_ids"] != expected_snapshot_ids:
        raise RuntimeError(
            "unexpected summary snapshot order: "
            f"{chat['summary_snapshot_ids']} != {expected_snapshot_ids}"
        )
    if not chat["contains_predecessor_text"] or not chat["contains_successor_text"]:
        raise RuntimeError("durable assistant prose is missing across the worker actor boundary")
    prior_receipts = journal["prior_flush_receipts"]
    if len(prior_receipts) != 1:
        raise RuntimeError(f"expected one verified prior flush receipt: {prior_receipts}")
    prior_rows = prior_receipts[0].get("persisted_rows")
    if not isinstance(prior_rows, list) or len(prior_rows) != 2:
        raise RuntimeError(f"prior flush receipt does not own exactly two rows: {prior_receipts[0]}")
    prior_orders = [int(row.get("message_order")) for row in prior_rows]
    if prior_receipts[0].get("coverage_verified") is not True:
        raise RuntimeError(f"prior flush receipt is not verified: {prior_receipts[0]}")
    if chat["summary_cutoffs"] != [prior_orders[-1]]:
        raise RuntimeError(
            f"compaction cutoffs did not resolve from the prior receipt: cutoffs={chat['summary_cutoffs']} prior={prior_orders}"
        )
    actor_orders = chat["durable_actor_input_boundary_orders"]
    if len(actor_orders) != 1 or actor_orders[0] <= prior_orders[-1]:
        raise RuntimeError(
            f"durable actor boundary is not after the prior receipt: actor={actor_orders} prior={prior_orders}"
        )
    pre_group = chat["occurrence_groups"][0]
    if not pre_group or chat["occurrence_groups"].count(pre_group) != 2:
        raise RuntimeError(
            f"prior assistant/tool rows were duplicated or lost: {chat['occurrence_groups']}"
        )
    if journal["compaction_fact_count"] != 1:
        raise RuntimeError(
            f"expected one compaction fact, observed {journal['compaction_fact_count']}"
        )
    fact_seqs = journal["compaction_fact_seqs"]
    if len(fact_seqs) != 1 or fact_seqs[0] <= 0:
        raise RuntimeError(f"compaction journal identity is invalid: {fact_seqs}")
    if execution["status"] != ExecutionStatus.RUNNING:
        raise RuntimeError(f"execution left RUNNING before controlled terminalization: {execution}")
    if execution["process_generation"] != expected_generation:
        raise RuntimeError(
            "claimed execution generation differs from worker generation: "
            f"{execution['process_generation']} != {expected_generation}"
        )
    slot = snapshot["slot"]
    if not isinstance(slot, dict) or slot.get("state") != "owned":
        raise RuntimeError(f"session runnable slot is not owned during persistence: {slot}")
    if slot.get("owner_process_generation") != expected_generation:
        raise RuntimeError(f"slot generation differs from worker generation: {slot}")


async def run_compaction_persistence_canary(
    ctx: dict[str, object],
    request: dict[str, Any],
) -> dict[str, Any]:
    """Run the prior-receipt actor-boundary compaction incident in one fresh process."""

    del ctx
    if not isinstance(request, dict):
        raise TypeError("canary request must be an object")

    receipt_path = _owned_path(request.get("receipt_path"), field="receipt_path")
    run_id = str(request.get("run_id") or "").strip()
    execution_id = UUID(str(request.get("execution_id")))
    session_id = UUID(str(request.get("session_id")))
    user_id = UUID(str(request.get("user_id")))
    ai_instance_id = UUID(str(request.get("ai_instance_id")))
    turn_id = str(request.get("turn_id") or "").strip()
    snapshot_ids = [str(value).strip() for value in request.get("snapshot_ids") or ()]
    if not run_id or not turn_id or len(snapshot_ids) != 1 or not all(snapshot_ids):
        raise ValueError("run_id, turn_id, and exactly one snapshot_id are required")
    if receipt_path.parent.name != run_id:
        raise ValueError("receipt path does not belong to the declared run_id")

    pipeline_path = Path(execution_pipeline_module.__file__).resolve()
    process_identity = build_execution_process_identity(
        component="compaction-persistence-canary"
    )
    process_identity_token = bind_execution_process_identity(process_identity)
    slot_token = None
    claimed = False
    persistence_status = "not_started"
    terminalization_status = "not_started"
    persistence_snapshot: dict[str, Any] | None = None
    final_snapshot: dict[str, Any] | None = None
    adoption_receipts: list[dict[str, Any]] = []
    published_terminal_events: list[dict[str, Any]] = []
    failure: dict[str, Any] | None = None
    reset_failures: list[str] = []

    try:
        start_phase = await _prepare_execution_run_start(
            execution_id=str(execution_id),
            runtime_monitor=None,
            process_identity=process_identity,
        )
        if "error" in start_phase:
            raise RuntimeError(f"execution claim failed: {start_phase['error']}")
        if "terminal" in start_phase:
            raise RuntimeError(f"execution terminalized during claim: {start_phase['terminal']}")
        claimed = True

        execution_snapshot = start_phase["execution_snapshot"]
        slot_receipt = start_phase.get("session_runnable_slot_receipt")
        if not isinstance(slot_receipt, SessionRunnableSlotReceipt):
            raise RuntimeError("production claim returned no runnable-slot receipt")
        if slot_receipt.process_generation != process_identity.process_generation:
            raise RuntimeError("claim slot receipt generation differs from process identity")
        slot_token = bind_session_runnable_slot_receipt(slot_receipt)

        service = execution_pipeline_module.LLMExecutionPipelineService()
        processor_type = SimpleNamespace(
            unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
        )
        streaming_handler = StreamingHandler()
        streaming_processor = SimpleNamespace(
            name="compaction-persistence-canary",
            config={},
            allowed_tools=[],
        )
        current_turn_messages: list[Message] = []
        execution_logs: list[dict[str, Any]] = []

        async def _save_execution_log(_entry: Any, _session_id: str) -> None:
            return None

        pre_assistant, pre_tool = _tool_turn(
            execution_id=str(execution_id),
            turn_id=turn_id,
            boundary_id=f"{run_id}:before-worker-boundary",
            occurrence_group=f"{run_id}:occurrence-before-worker-boundary",
            call_id=f"{run_id}:call-before-worker-boundary",
            text="canary recursion before summary 1",
        )
        pre_transcript = turn_persistence._derive_canonical_turn_transcript_for_compaction_persistence(
            pre_assistant,
            source_messages=[pre_assistant, pre_tool],
        )
        if not pre_transcript:
            raise RuntimeError("prior assistant/tool transcript did not materialize")
        async with AsyncSessionLocal(purpose="compaction_persistence_canary.prior_flush") as db:
            prior_flush = await append_execution_event(
                db,
                execution_id=execution_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                turn_id=turn_id,
                event_type="assistant_stream_progress",
                source="recursion_input_injection_flush",
                idempotency_key=f"{run_id}:prior-worker-fact-tail-flush",
                data={
                    "message_id": None,
                    "content": None,
                    "metadata": clone_json_value(pre_assistant.metadata),
                    "canonical_turn_transcript": clone_json_value(pre_transcript),
                    "processing_time_ms": None,
                },
            )
            prior_data = prior_flush.payload.get("data", {}) if isinstance(prior_flush.payload, dict) else {}
            prior_receipt = prior_data.get("projection_coverage_receipt")
            if not isinstance(prior_receipt, dict) or prior_receipt.get("coverage_verified") is not True:
                raise RuntimeError(f"prior flush lacks verified coverage: {prior_receipt}")
            prior_persisted_rows = prior_receipt.get("persisted_rows")
            if not isinstance(prior_persisted_rows, list) or len(prior_persisted_rows) != 2:
                raise RuntimeError(f"prior flush did not persist one assistant/tool pair: {prior_receipt}")
            prior_cutoff = int(prior_persisted_rows[-1]["message_order"])
            worker_boundary = await append_execution_event(
                db,
                execution_id=execution_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                turn_id=turn_id,
                event_type="input_injection",
                source="execution_runner_input_injection_consumed",
                idempotency_key=f"{run_id}:worker-fact-actor-input",
                data={
                    "user_message": [
                        {"type": "text", "text": "<worker_fact_terminal_parent_continuation />"}
                    ],
                    "metadata": {
                        "execution_id": str(execution_id),
                        "turn_id": turn_id,
                        "actor": {
                            "kind": "worker_fact",
                            "origin": "worker_fact_terminal_parent_continuation",
                            "id": f"{run_id}:ticket-worker-boundary",
                        },
                        "projection_kind": "worker_fact_actor_input",
                        "projection_source": "worker_fact_terminal_parent_continuation",
                        "input_injection_owner": "runtime_actor_input",
                        "canonical_turn_transcript_hint": "steering_input",
                        "durable_actor_input_boundary": True,
                        "is_meta": True,
                        "visibility": "model_context",
                        "user_visible_projection": False,
                        "exclude_from_compaction_original_user_prompt": True,
                    },
                },
            )
            if worker_boundary.projected_message_id is None:
                raise RuntimeError("durable worker actor input was not projected")
            await db.commit()

        boundary_specs = (
            {
                "boundary_id": f"{run_id}:after-worker-boundary",
                "occurrence_group": f"{run_id}:occurrence-after-worker-boundary",
                "call_id": f"{run_id}:call-after-worker-boundary",
                "text": "canary recursion between summaries",
                "snapshot_id": snapshot_ids[0],
            },
        )

        for iteration, spec in enumerate(boundary_specs, start=1):
            assistant, tool = _tool_turn(
                execution_id=str(execution_id),
                turn_id=turn_id,
                boundary_id=spec["boundary_id"],
                occurrence_group=spec["occurrence_group"],
                call_id=spec["call_id"],
                text=spec["text"],
            )
            await streaming_handler._save_ai_response(
                ai_message=assistant,
                ai_text=spec["text"],
                tool_calls=list(assistant.tool_calls or []),
                processor=streaming_processor,
                step=1,
                total_steps=1,
                iteration=iteration,
                execution_logs=execution_logs,
                current_turn_messages=current_turn_messages,
                session_id_str=str(session_id),
                save_execution_log_callback=_save_execution_log,
                metadata=assistant.metadata,
            )
            if len(current_turn_messages) != 1:
                raise RuntimeError(
                    "StreamingHandler did not append exactly one assistant message: "
                    f"iteration={iteration} count={len(current_turn_messages)}"
                )
            source_messages = [current_turn_messages[0], tool]
            receipt = await runtime_adoption.commit(
                request=runtime_adoption.AdoptionRequest(
                    read_unit_of_work=lambda: getattr(processor_type, 'unit_of_work', None),
                    session_uuid=session_id,
                    ai_instance_uuid=ai_instance_id,
                    summary_user_id=user_id,
                    auto_compaction=_auto_compaction(snapshot_id=spec['snapshot_id'], cutoff=0, summarized_source_messages=(pre_assistant, pre_tool)),
                    current_turn_messages=current_turn_messages,
                    current_turn_source_messages=source_messages,
                    execution_id=str(execution_id),
                    turn_id=turn_id,
                    source='session_compaction:compaction_persistence_canary',
                ),
            )
            if not isinstance(receipt, DurableTransitionReceipt):
                raise RuntimeError(
                    f"compaction adoption returned an invalid receipt: {type(receipt).__name__}"
                )
            if receipt.process_generation != process_identity.process_generation:
                raise RuntimeError(
                    "adoption receipt generation differs from claimed process generation"
                )
            if receipt.transition_id != spec["snapshot_id"]:
                raise RuntimeError("adoption receipt snapshot identity differs from request")
            if current_turn_messages:
                raise RuntimeError("adoption did not clear the committed current-turn buffer")
            adoption_receipts.append(transition_receipt_to_dict(receipt))

        committed_seqs = [int(receipt["committed_seq"]) for receipt in adoption_receipts]
        if len(committed_seqs) != 1 or committed_seqs[0] <= 0:
            raise RuntimeError(f"adoption receipt sequence is invalid: {committed_seqs}")

        persistence_snapshot = await _load_persistence_snapshot(
            execution_id=execution_id,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
        _assert_persistence_snapshot(
            persistence_snapshot,
            expected_snapshot_ids=snapshot_ids,
            expected_generation=process_identity.process_generation,
        )
        if persistence_snapshot["journal"]["compaction_fact_seqs"] != committed_seqs:
            raise RuntimeError(
                "journal compaction facts do not match validated adoption receipts: "
                f"journal={persistence_snapshot['journal']['compaction_fact_seqs']} "
                f"receipts={committed_seqs}"
            )
        persistence_status = "passed"
    except BaseException as exc:
        persistence_status = "failed"
        failure = {
            "type": type(exc).__name__,
            "message": _bounded_text(exc),
            "traceback": _bounded_text(traceback.format_exc(), limit=12000),
        }
    finally:
        if claimed:
            async def _collect_terminal_event(
                terminal_execution_id: str,
                event: dict[str, Any],
            ) -> None:
                published_terminal_events.append(
                    {
                        "execution_id": terminal_execution_id,
                        "event": str(event.get("event") or ""),
                        "status": event.get("data", {}).get("status")
                        if isinstance(event.get("data"), dict)
                        else None,
                    }
                )

            try:
                await update_execution_status(
                    str(execution_id),
                    ExecutionStatus.INTERRUPTED,
                    _collect_terminal_event,
                    error_info={
                        "code": "COMPACTION_PERSISTENCE_CANARY_CONTROLLED_INTERRUPT",
                        "reason": (
                            "compaction_persistence_canary_verified"
                            if persistence_status == "passed"
                            else "compaction_persistence_canary_failed"
                        ),
                        "reason_category": "canary_controlled",
                        "message": "Controlled terminalization after isolated compaction persistence canary",
                        "recoverable": False,
                    },
                    process_identity=process_identity,
                )
                terminalization_status = "passed"
            except BaseException as terminal_exc:
                terminalization_status = "failed"
                terminal_failure = {
                    "type": type(terminal_exc).__name__,
                    "message": _bounded_text(terminal_exc),
                    "traceback": _bounded_text(
                        traceback.format_exc(),
                        limit=12000,
                    ),
                }
                if failure is None:
                    failure = {"terminalization": terminal_failure}
                else:
                    failure["terminalization"] = terminal_failure

        try:
            if slot_token is not None:
                reset_session_runnable_slot_receipt(slot_token)
        except BaseException as reset_exc:
            reset_failures.append(
                f"slot:{type(reset_exc).__name__}:{_bounded_text(reset_exc, limit=1000)}"
            )
        try:
            reset_execution_process_identity(process_identity_token)
        except BaseException as reset_exc:
            reset_failures.append(
                f"identity:{type(reset_exc).__name__}:{_bounded_text(reset_exc, limit=1000)}"
            )

        try:
            final_snapshot = await _load_persistence_snapshot(
                execution_id=execution_id,
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
            )
        except BaseException as snapshot_exc:
            if failure is None:
                failure = {}
            failure["final_snapshot"] = {
                "type": type(snapshot_exc).__name__,
                "message": _bounded_text(snapshot_exc),
            }

        overall_status = (
            "passed"
            if persistence_status == "passed"
            and terminalization_status == "passed"
            and not reset_failures
            else "failed"
        )
        payload = {
            "schema": "kait.compaction_persistence_canary.receipt.v1",
            "status": overall_status,
            "persistence_status": persistence_status,
            "terminalization_status": terminalization_status,
            "updated_at": _utc_now(),
            "run_id": run_id,
            "queue_name": resolve_graph_worker_queue_name(),
            "worker": {
                "pid": os.getpid(),
                "process_imported_at": _PROCESS_IMPORTED_AT,
                "command": list(sys.argv),
                "process_generation": process_identity.process_generation,
                "lease_owner": process_identity.lease_owner,
                "execution_pipeline_path": str(pipeline_path),
                "execution_pipeline_sha256": _file_sha256(pipeline_path),
                "compaction_turn_persistence_path": str(Path(turn_persistence.__file__).resolve()),
                "compaction_turn_persistence_sha256": _file_sha256(Path(turn_persistence.__file__).resolve()),
                "compaction_runtime_adoption_path": str(Path(runtime_adoption.__file__).resolve()),
                "compaction_runtime_adoption_sha256": _file_sha256(Path(runtime_adoption.__file__).resolve()),
            },
            "scope": {
                "execution_id": str(execution_id),
                "session_id": str(session_id),
                "user_id": str(user_id),
                "ai_instance_id": str(ai_instance_id),
                "turn_id": turn_id,
                "snapshot_ids": snapshot_ids,
            },
            "adoption_receipts": adoption_receipts,
            "persistence_snapshot": persistence_snapshot,
            "final_snapshot": final_snapshot,
            "published_terminal_events": published_terminal_events,
            "reset_failures": reset_failures,
            "failure": failure,
        }
        _write_json_atomic(receipt_path, payload)

    return {
        "status": payload["status"],
        "run_id": run_id,
        "receipt_path": str(receipt_path),
        "execution_id": str(execution_id),
    }


async def startup(ctx: dict[str, object]) -> None:
    await graph_worker_startup(ctx)
    ready_path_raw = str(os.getenv(READY_FILE_ENV) or "").strip()
    if not ready_path_raw:
        raise RuntimeError(f"{READY_FILE_ENV} is required for the isolated canary worker")
    ready_path = _owned_path(ready_path_raw, field=READY_FILE_ENV)
    pipeline_path = Path(execution_pipeline_module.__file__).resolve()
    _write_json_atomic(
        ready_path,
        {
            "schema": "kait.compaction_persistence_canary.worker_ready.v1",
            "status": "ready",
            "ready_at": _utc_now(),
            "pid": os.getpid(),
            "command": list(sys.argv),
            "queue_name": resolve_graph_worker_queue_name(),
            "process_imported_at": _PROCESS_IMPORTED_AT,
            "execution_pipeline_path": str(pipeline_path),
            "execution_pipeline_sha256": _file_sha256(pipeline_path),
            "compaction_turn_persistence_path": str(Path(turn_persistence.__file__).resolve()),
            "compaction_turn_persistence_sha256": _file_sha256(Path(turn_persistence.__file__).resolve()),
            "compaction_runtime_adoption_path": str(Path(runtime_adoption.__file__).resolve()),
            "compaction_runtime_adoption_sha256": _file_sha256(Path(runtime_adoption.__file__).resolve()),
        },
    )


async def shutdown(ctx: dict[str, object]) -> None:
    try:
        await graph_worker_shutdown(ctx)
    finally:
        close_execution_trace_handles()


class WorkerSettings:
    """Single-task ARQ projection for one harness-owned unique queue."""

    redis_settings = GraphWorkerSettings.redis_settings
    functions = [run_compaction_persistence_canary]
    cron_jobs: list[object] = []
    max_jobs = 1
    poll_delay = GraphWorkerSettings.poll_delay
    job_timeout = GraphWorkerSettings.job_timeout
    max_tries = 1
    retry_delay = 1
    on_startup = startup
    on_shutdown = shutdown
    queue_name = resolve_graph_worker_queue_name()
