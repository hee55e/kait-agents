"""Layer 2 fork runner — runs a forked agent type as a durable worker turn.

This is the piece the Skill contract has been waiting on. ``SkillExecutionService``
stops at a ``fork_ready`` handoff payload on purpose; this module takes that
payload and runs the worker.

How isolation is achieved
-------------------------
A forked worker is NOT a new AIInstance. It is the *caller's* AI running one
turn on a child ``ChatSession`` of its own, with a server-owned worker contract
that swaps the system prompt for the agent definition body and narrows the
executable tools to the definition's policy. The child session is what makes
it isolated: the worker's intermediate reasoning and tool traffic land in its
own transcript, never in the parent context. Only the persisted final output
comes back.

The turn is an ordinary ``ExecutionState`` enqueued through the execution
backend, executed by the runner, and journaled like any other turn. That is
why it survives restarts and why the same worker can later be resumed,
inspected, or cancelled through the ``subagent`` surface by ``worker_id``.

What this deliberately does NOT do
----------------------------------
- No AIInstance is created. The Skill contract forbids frontmatter spawning one.
- No ticket, no obligation, no delegation ledger entry. A fork is a call that
  returns, not an accountable outcome. Obligations are ``ai_network``'s job.
- No tool *authority* is granted. The definition's ``tools`` list only narrows
  the caller's effective tools; the Tool Execution Gate remains the sole owner
  of what may actually run.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.agents.contracts import AgentTypeDefinition
from kait_os_main.core.agents.file_sources import load_agent_body

logger = logging.getLogger(__name__)

# A worker that returns nothing is a failure, not an empty success: the caller
# asked for a verdict or an artifact and got neither.
_EMPTY_OUTPUT_ERROR = "Forked agent returned no output"


@dataclass(frozen=True)
class ForkRunResult:
    """Outcome of one forked agent run."""

    agent_name: str
    status: str  # "completed" | "failed" | "partial" | "cancelled" | "timeout" | "background_running"
    output: str | None = None
    error: str | None = None
    error_code: str | None = None
    worker_id: str | None = None
    execution_id: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.status == "completed"

    def as_metadata(self) -> dict[str, Any]:
        """Compact record for the tool result. Never includes the system prompt."""
        return {
            "agent": self.agent_name,
            "status": self.status,
            "error": self.error,
            "error_code": self.error_code,
            "output_chars": len(self.output or ""),
            "worker_id": self.worker_id,
            "execution_id": self.execution_id,
        }


class ForkRunError(RuntimeError):
    """The fork could not be run at all (as opposed to running and failing)."""

    error_code = "fork_run_failed"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        if error_code:
            self.error_code = error_code


async def run_fork_agent(
    *,
    db: Any,
    context: Mapping[str, Any],
    definition: AgentTypeDefinition,
    task_prompt: str,
    attachments: list[Any] | None = None,
    wait_timeout_seconds: float | None = None,
    max_depth: int | None = None,
    max_concurrent_workers: int | None = None,
) -> ForkRunResult:
    """Run one forked agent in the foreground and return only its final output.

    ``context`` is the handler context of the calling turn; caller identity is
    taken from its runtime-owned keys only. Raises ForkRunError when the run
    could not be started. A run that starts and then does not complete comes
    back as a ForkRunResult with a truthful non-completed status, so the caller
    can tell "could not dispatch" apart from "worker did not succeed".
    """
    from kait_os_main.core.agents.worker_contract import DEFAULT_MAX_CONCURRENT_WORKERS, DEFAULT_MAX_SPAWN_DEPTH
    from kait_os_main.services.execution import subagent_worker_service as workers

    # The worker's system prompt is read here, at fork time, from the source owner
    # recorded on the definition — never carried through the catalog or handoff.
    if definition.body:
        system_prompt = str(definition.body)
    else:
        try:
            system_prompt = load_agent_body(definition)
        except (OSError, ValueError) as exc:
            raise ForkRunError(f"Could not load agent type body: {exc}") from exc

    if not str(system_prompt or "").strip():
        raise ForkRunError(f"Agent type '{definition.name}' has an empty system prompt")
    if db is None:
        raise ForkRunError("Fork execution requires a database session in handler context")

    try:
        caller = workers.resolve_worker_caller(context)
    except workers.SubagentWorkerError as exc:
        raise ForkRunError(str(exc), error_code=exc.error_code) from exc

    try:
        receipt = await workers.spawn_worker(
            db,
            caller=caller,
            definition=definition,
            system_prompt=system_prompt,
            prompt=task_prompt,
            parent_tool_names=workers.resolve_parent_tool_names(context),
            background=False,
            fork_context=bool(definition.fork_context),
            max_depth=max_depth if max_depth is not None else DEFAULT_MAX_SPAWN_DEPTH,
            max_concurrent_workers=(
                max_concurrent_workers if max_concurrent_workers is not None else DEFAULT_MAX_CONCURRENT_WORKERS
            ),
            attachments=attachments,
        )
    except workers.SubagentWorkerError as exc:
        raise ForkRunError(str(exc), error_code=exc.error_code) from exc

    timeout = wait_timeout_seconds if wait_timeout_seconds is not None else workers.DEFAULT_FOREGROUND_WAIT_SECONDS
    state = await workers.wait_for_worker_terminal(receipt.execution_id, timeout_seconds=timeout)
    outcome = workers.describe_execution_outcome(state) if state is not None else None
    if outcome is None or not outcome["terminal"]:
        flipped = await workers.mark_worker_turn_background(receipt.execution_id)
        if not flipped:
            # Finished between the wait timeout and the flip: read the result.
            state = await workers.wait_for_worker_terminal(receipt.execution_id, timeout_seconds=0)
            outcome = workers.describe_execution_outcome(state) if state is not None else None
        if flipped or outcome is None or not outcome["terminal"]:
            return ForkRunResult(
                agent_name=definition.name,
                status="background_running" if flipped else "failed",
                error=(
                    f"Foreground wait of {int(timeout)}s elapsed; the worker keeps running in the background"
                    if flipped
                    else "worker turn is neither terminal nor movable to the background"
                ),
                error_code="fork_worker_still_running" if flipped else "fork_worker_background_flip_failed",
                worker_id=str(receipt.worker_id),
                execution_id=str(receipt.execution_id),
            )

    view = workers.WorkerView.for_turn(receipt=receipt, caller=caller, state=state)
    text = str(workers.describe_worker_result(view).get("content") or "").strip()
    status = outcome["status"]
    if status == workers.WORKER_STATUS_COMPLETED and not text:
        return ForkRunResult(
            agent_name=definition.name,
            status="failed",
            error=_EMPTY_OUTPUT_ERROR,
            error_code="fork_empty_output",
            worker_id=str(receipt.worker_id),
            execution_id=str(receipt.execution_id),
        )
    if status != workers.WORKER_STATUS_COMPLETED:
        logger.warning(
            "[ForkRunner] agent=%s ended with status=%s reason=%s", definition.name, status, outcome.get("reason")
        )
        return ForkRunResult(
            agent_name=definition.name,
            status=status,
            output=text or None,
            error=outcome.get("reason") or f"worker ended with status {status}",
            error_code="fork_worker_error" if status == workers.WORKER_STATUS_FAILED else f"fork_worker_{status}",
            worker_id=str(receipt.worker_id),
            execution_id=str(receipt.execution_id),
        )
    return ForkRunResult(
        agent_name=definition.name,
        status="completed",
        output=text,
        worker_id=str(receipt.worker_id),
        execution_id=str(receipt.execution_id),
    )

