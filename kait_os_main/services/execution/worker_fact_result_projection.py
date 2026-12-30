"""Materialize a worker-fact result without owning fact delivery or transactions.

Binding runs at producer entry so domain imports and function identities retain
their pre-authority-read timing. Materialization runs only after authorization;
it may update the original state's final_output, exactly like its former caller.
"""
from __future__ import annotations

from collections.abc import MutableMapping
from typing import Protocol
from uuid import UUID


class WorkerVerdictContract(Protocol):
    def worker_machine_verdict_expected(self, input_data: object) -> bool: ...

    def attach_worker_machine_verdict(
        self, payload: MutableMapping[str, object], *, expected: bool,
    ) -> None: ...


class WorkerResultState(Protocol):
    """The existing execution-state fields consumed by domain result builders."""

    user_id: object
    execution_id: object
    ai_instance_id: object
    session_id: object
    status: object
    final_output: object
    error_info: object
    error_traceback: object
    input_data: object

class WorkerFactResultMaterializer(Protocol):
    async def __call__(
        self, *, db: object, execution_id: str, state: WorkerResultState,
    ) -> tuple[dict[str, object], str | None]: ...


def _is_backend_restart_interrupted_state(state: object) -> bool:
    if str(getattr(state, "status", None) or "").strip().lower() != "interrupted":
        return False
    error_info = getattr(state, "error_info", None)
    if not isinstance(error_info, dict):
        return False
    code = error_info.get("code")
    normalized_code = None if code is None else str(code).strip() or None
    return normalized_code == "EXECUTION_INTERRUPTED_BY_BACKEND_RESTART"


def bind_worker_fact_result_materializer(
    worker_runtime_contract: WorkerVerdictContract,
) -> WorkerFactResultMaterializer:
    """Bind existing domain functions now, without reading or retaining state."""
    from kait_os_main.tools.handlers.agent.delegation.runtime import (
        detect_incomplete_reason,
        load_execution_result_projection_for_user,
    )
    from kait_os_main.tools.handlers.agent.delegation.sanitizer import (
        build_delegation_summary,
        build_state_payload,
        extract_output_text,
        is_tool_call_only_output,
        prune_redundant_output_text,
    )

    async def materialize(
        *, db: object, execution_id: str, state: WorkerResultState,
    ) -> tuple[dict[str, object], str | None]:
        payload = build_state_payload(
            state=state,
            include_process_trace=False,
            include_output_text=False,
        )
        execution_projection = await load_execution_result_projection_for_user(
            db=db,
            ticket_id=UUID(execution_id),
            user_id=state.user_id,
            state=state,
        )
        # Restart recovery can persist useful partial UI output, not a completed
        # delegated result. Keep lookup, but do not promote that projection.
        allow_projection_fallback = not _is_backend_restart_interrupted_state(state)
        if allow_projection_fallback and isinstance(execution_projection, dict):
            projected_final_output = execution_projection.get("final_output")
            if projected_final_output not in (None, "", []) and not is_tool_call_only_output(projected_final_output):
                payload["final_output"] = projected_final_output
                state.final_output = projected_final_output
            projected_output_text = execution_projection.get("output_text")
            if isinstance(projected_output_text, str) and projected_output_text.strip():
                payload["output_text"] = projected_output_text
            for key in ("prior_result_revisions", "prior_result_revisions_window_truncated"):
                if key in execution_projection:
                    payload[key] = execution_projection[key]
        output_text = extract_output_text(payload.get("final_output"))
        if (not isinstance(output_text, str) or not output_text.strip()) and isinstance(payload.get("output_text"), str):
            output_text = payload.get("output_text")
        incomplete_reason = detect_incomplete_reason(state=state, output_text=output_text)
        if incomplete_reason:
            payload["incomplete"] = True
            payload["incomplete_reason"] = incomplete_reason
        prune_redundant_output_text(payload=payload, include_output_text=True)
        worker_runtime_contract.attach_worker_machine_verdict(
            payload,
            expected=worker_runtime_contract.worker_machine_verdict_expected(getattr(state, "input_data", None)),
        )
        payload["summary"] = build_delegation_summary(payload=payload)
        return payload, incomplete_reason

    return materialize
