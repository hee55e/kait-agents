"""`park` — suspend this turn until the owner moves, or the deadline expires.

This is the tool surface for the ``owner_input`` park kind. It is deliberately
the *only* thing the model-facing layer owns: it reads the exact occurrence it
is running as from the tool context, builds the wait, and hands it to
:func:`offer_park_wait`, which raises to suspend the turn. It never returns a
tool result on the parking path, because a parked turn has no result yet.

Two shapes are the same wait seen from two angles:

* **watched** -- a server-side ``http_json`` condition is polled by the park
  watcher, which wakes the turn with ``condition_met``. Nobody has to call in.
* **unwatched** -- the owner's next message is the evidence. The mandatory
  deadline is what keeps that from becoming a zombie.

Nothing here publishes evidence. Activation is intentionally empty: the watcher
and the owner's next message are the producers, so this tool has no verdict of
its own to commit.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.execution.park_kinds.owner_input import owner_input_wait
from kait_os_main.core.execution.park_wait import ParkWaitOffer, offer_park_wait

# The tool context keys this handler cannot work without. A park that guessed any
# of these would either suspend the wrong occurrence or name a wait nobody can
# resume, so a missing one is a refusal, not a default.
_REQUIRED_CONTEXT_KEYS = (
    "execution_id",
    "session_id",
    "user_id",
    "tool_call_id",
    "recursion_id",
    "iteration",
)


def _error(code: str, message: str, hint: str) -> dict[str, Any]:
    return {
        "success": False,
        "status": "error",
        "message": message,
        "error": {"code": code, "message": message, "hint": hint},
    }


async def _activate(_accept_evidence: Any) -> None:
    """Publish nothing: the watcher and the owner's next message settle this wait."""
    return None


async def park(
    action: str,
    deadline_seconds: int,
    condition: dict[str, Any] | None = None,
    interval_seconds: int | None = None,
    *,
    context: dict[str, Any] | None = None,
) -> Any:
    """Park this turn on one exact tool occurrence.

    Raises ``ParkWaitOffered`` through ``offer_park_wait`` on success; the
    recursion boundary validates the offer and the runner commits the park.
    """
    from kait_os_main.tools.tool_context import get_tool_execution_context

    # Two sources, and neither alone is enough. The dispatch context carries the
    # call identity (execution_id, tool_call_id) built at the native boundary,
    # while recursion_id and iteration are projected into the request-scoped tool
    # context by the loop. Merge only the values the dispatch context actually
    # has: it builds its dict with every key present, so a plain update() would
    # overwrite a live identity with the None it uses for "absent".
    ctx: dict[str, Any] = dict(get_tool_execution_context() or {})
    if isinstance(context, dict):
        for key, value in context.items():
            if value is not None and value != "":
                ctx[key] = value
    missing = [key for key in _REQUIRED_CONTEXT_KEYS if ctx.get(key) in (None, "")]
    if missing:
        return _error(
            "park_context_incomplete",
            f"park has no exact occurrence to suspend: missing {', '.join(missing)}",
            "Call park from inside an active recursion turn; it cannot park a turn it is not running in.",
        )

    try:
        execution_id = UUID(str(ctx["execution_id"]))
        session_id = UUID(str(ctx["session_id"]))
        user_id = UUID(str(ctx["user_id"]))
        tool_call_id = str(ctx["tool_call_id"])
        recursion_id = str(ctx["recursion_id"])
        iteration = int(ctx["iteration"])
    except (TypeError, ValueError):
        return _error(
            "park_context_invalid",
            "park context does not describe a usable occurrence",
            "This is a runtime wiring defect, not a call-shape problem.",
        )

    try:
        wait = owner_input_wait(
            source_execution_id=execution_id,
            wait_id=uuid4(),
            tool_call_id=tool_call_id,
            recursion_id=recursion_id,
            iteration=iteration,
            deadline_seconds=deadline_seconds,
            condition=condition,
            interval_seconds=interval_seconds,
        )
    except Exception as exc:  # ParkVerificationRequired and argument-shape refusals
        return _error(
            "park_arguments_rejected",
            str(exc) or "park arguments were rejected",
            "deadline_seconds is required (1-3600). condition and interval_seconds travel "
            "together: pass both for a watched park, neither for an owner-message park.",
        )

    # No producer and no verdict: this tool publishes no evidence, so the runner
    # must never commit one on its behalf.
    offer_park_wait(
        ParkWaitOffer(
            wait,
            None,
            None,
            user_id,
            session_id,
            _activate,
        )
    )
