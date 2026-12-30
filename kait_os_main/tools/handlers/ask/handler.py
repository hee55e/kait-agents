"""ASK native handler.

Two-pass tool. The first invocation validates the question set and raises an
``AskInterrupt``; the recursion loop parks the turn on the HITL registry and
re-invokes this handler once the owner resolves. The second invocation finds the
resolution in the scoped tool execution context and returns it as the tool
result, so the model receives the answer in the same turn it asked.

The answer travels through the tool execution context, not through the tool
arguments. ``modified_args`` means "the owner edited what this tool will do",
which is an approval concept; rewriting ``questions`` to smuggle an answer back
would make a replayed turn re-ask a question that was already settled.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Any

from kait_os_main.tools.tool_context import get_tool_execution_context

from .contracts import (
    RESOLUTION_ANSWERED,
    RESOLUTION_CANCELLED,
    TOOL_NAME,
    AskContractError,
    AskInterrupt,
    normalize_answer,
    normalize_questions,
)

logger = logging.getLogger(__name__)

# Context key owned by the recursion loop's question branch.
ASK_RESOLUTIONS_CONTEXT_KEY = "_ask_resolutions"

# An ephemeral completion is not an action approval. Only the verified question
# lifecycle issues it, after its durable/lease fence; JSON context cannot forge it.
ASK_COMPLETION_CONTEXT_KEY = "_ask_resolution_completion"
_COMPLETION_SEAL = object()
_COMPLETION_LOCK = Lock()
_COMPLETION_BINDINGS = ("user_id", "ai_instance_id", "session_id", "execution_id")


@dataclass(slots=True)
class _QuestionCompletion:
    tool_call_id: str
    action_fingerprint: str
    resolution: dict[str, Any]
    binding: tuple[str, ...]
    seal: object
    consumed: bool = False


def issue_question_completion(*, context: dict[str, Any], tool_call_id: str,
                              tool_args: dict[str, Any], resolution: dict[str, Any]) -> object | None:
    """Bind one already-resolved ASK to its response-only second invocation."""
    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

    binding = tuple(str(context.get(key) or "").strip() for key in _COMPLETION_BINDINGS)
    if not tool_call_id or not all(binding):
        return None
    try:
        questions = normalize_questions(tool_args)
        outcome = resolution.get("resolution")
        if outcome == RESOLUTION_ANSWERED:
            normalize_answer(resolution.get("answer"), questions)
        elif outcome != RESOLUTION_CANCELLED:
            return None
        fingerprint = ApprovalPolicyService().fingerprint_action(TOOL_NAME, tool_args)
    except (AskContractError, ValueError, TypeError):
        return None
    return _QuestionCompletion(tool_call_id, fingerprint, deepcopy(resolution), binding, _COMPLETION_SEAL)


def claim_question_completion(*, tool_name: str, tool_args: dict[str, Any],
                              manual: dict[str, Any], context: dict[str, Any] | None) -> bool:
    """Consume before awaiting policy; still require every explicit denial check.

    Only the canonical native ASK implementation may return the stored answer.
    Changed calls, arguments, identities, resolutions and provider overrides fail
    closed and spend this completion; they cannot receive a reusable approval.
    """
    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

    if not isinstance(context, dict):
        return False
    completion = context.get(ASK_COMPLETION_CONTEXT_KEY)
    if not isinstance(completion, _QuestionCompletion) or completion.seal is not _COMPLETION_SEAL:
        return False
    with _COMPLETION_LOCK:
        if completion.consumed:
            return False
        completion.consumed = True
    provider = manual.get("tool_provider") or {}
    if (tool_name != TOOL_NAME or manual.get("name") != TOOL_NAME
            or provider.get("provider_type") != "native"
            or provider.get("module") != "tools.handlers.ask.handler"
            or provider.get("function") != "ask"
            or context.get("tool_call_id") != completion.tool_call_id
            or tuple(str(context.get(key) or "").strip() for key in _COMPLETION_BINDINGS) != completion.binding):
        return False
    resolutions = context.get(ASK_RESOLUTIONS_CONTEXT_KEY)
    if not isinstance(resolutions, dict) or resolutions.get(completion.tool_call_id) != completion.resolution:
        return False
    try:
        return ApprovalPolicyService().fingerprint_action(tool_name, tool_args) == completion.action_fingerprint
    except (ValueError, TypeError):
        return False


_CANCELLED_GUIDANCE = (
    "The owner dismissed the question without choosing. Nothing was decided. "
    "Continue with an explicitly stated assumption, or do the work that does not "
    "depend on the answer. Do not re-ask the same question in this turn."
)


def _error(*, code: str, message: str, path: str | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if path:
        error["path"] = path
    return {
        "status": "error",
        "ok": False,
        "success": False,
        "error_code": code,
        "error": error,
        "error_message": message,
        "tool_name": TOOL_NAME,
    }


def _resolve_tool_call_id(context: dict[str, Any] | None) -> str:
    for source in (context, get_tool_execution_context()):
        if isinstance(source, dict):
            value = str(source.get("tool_call_id") or "").strip()
            if value:
                return value
    return ""


def _read_resolution(context: dict[str, Any] | None, tool_call_id: str) -> dict[str, Any] | None:
    """Find the owner's resolution for this exact tool call.

    Keyed by tool_call_id so two ask calls in one batch cannot read each other's
    answer, and so a stale resolution from an earlier iteration is not replayed.
    """
    if not tool_call_id:
        return None
    for source in (context, get_tool_execution_context()):
        if not isinstance(source, dict):
            continue
        resolutions = source.get(ASK_RESOLUTIONS_CONTEXT_KEY)
        if not isinstance(resolutions, dict):
            continue
        resolution = resolutions.get(tool_call_id)
        if isinstance(resolution, dict):
            return resolution
    return None


def _build_answered_result(
    questions: list[dict[str, Any]], raw_answer: Any
) -> dict[str, Any]:
    answers = normalize_answer(raw_answer, questions)
    by_header: dict[str, list[str]] = {}
    for answer in answers:
        selected = list(answer["selected"])
        other = answer.get("other")
        if other:
            selected.append(other)
        by_header[answer["header"]] = selected
    return {
        "status": "ok",
        "ok": True,
        "success": True,
        "tool_name": TOOL_NAME,
        "resolution": RESOLUTION_ANSWERED,
        "answers": answers,
        "by_header": by_header,
    }


def _build_unanswered_result(questions: list[dict[str, Any]], resolution: str) -> dict[str, Any]:
    return {
        "status": "ok",
        "ok": True,
        "success": True,
        "tool_name": TOOL_NAME,
        "resolution": resolution,
        "answers": [],
        "by_header": {},
        "message": _CANCELLED_GUIDANCE,
        "asked": [
            {"header": question["header"], "question": question["question"]}
            for question in questions
        ],
    }


async def ask(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Put a structured decision to the owner and return their selection."""

    try:
        questions = normalize_questions(params)
    except AskContractError as exc:
        # Shape errors never reach the owner. The model gets told what to fix.
        return _error(code=exc.code, message=exc.message, path=exc.path)

    tool_call_id = _resolve_tool_call_id(context)
    resolution = _read_resolution(context, tool_call_id)

    if resolution is None:
        logger.info(
            "[Ask] Raising question interrupt: questions=%d, tool_call_id=%s",
            len(questions),
            tool_call_id or "unbound",
        )
        raise AskInterrupt(questions=questions, tool_call_id=tool_call_id or None)

    outcome = str(resolution.get("resolution") or RESOLUTION_ANSWERED).strip().lower()
    if outcome == RESOLUTION_CANCELLED:
        return _build_unanswered_result(questions, outcome)

    try:
        return _build_answered_result(questions, resolution.get("answer"))
    except AskContractError as exc:
        # A resolution that does not bind to the posed questions is a resolver
        # defect. Reporting it as an error beats inventing a selection.
        logger.warning("[Ask] Rejected resolution payload: %s", exc.message)
        return _error(code=exc.code, message=exc.message, path=exc.path)


__all__ = ["ASK_RESOLUTIONS_CONTEXT_KEY", "ask"]
