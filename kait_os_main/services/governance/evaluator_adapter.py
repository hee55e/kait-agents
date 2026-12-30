from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import extract_text
from kait_os_main.utils.json_utils import safe_json_dumps

SUPERVISOR_EVALUATOR_SYSTEM_PROMPT = """You are a KAIT Governance Supervisor evaluator.
Your only job is classification for session governance.
Decide whether the governed AI should receive one synthetic same-session follow-up turn.
Do not continue the task yourself.
Do not claim you performed actions.
Do not use tools, browse, inspect files, write code, delegate, or cause side effects.
Return exactly one JSON object. No markdown. No code fences. No prose.
Allowed actions are only: noop or inject.
If action=inject, include a concrete follow-up message for the governed AI.
If uncertain, return noop.
"""


SUPERVISOR_EVALUATOR_OUTPUT_CONTRACT = {
    "action": "noop|inject",
    "confidence": "0.0-1.0",
    "reason": "short_reason",
    "message": "required only when action=inject",
    "metadata": {},
}

_HTTP_URL_PATTERN = re.compile(r"https?://[^\s<>'\"\]\)]+")
_LOCAL_ASSET_PATTERN = re.compile(r"/(?:files/attachments|api/v1/(?:image-search|video-search)/assets)/[^\s<>'\"]+")


def _clip_text(value: str, *, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _sanitize_prompt_text(value: Any, *, max_chars: int) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = _HTTP_URL_PATTERN.sub("<url omitted>", text)
    text = _LOCAL_ASSET_PATTERN.sub("<local_asset omitted>", text)
    return _clip_text(text, max_chars=max_chars)


def _content_excerpt(value: Any, *, max_chars: int = 600) -> str:
    text = extract_text(value)
    if text:
        return _sanitize_prompt_text(text, max_chars=max_chars)
    if value in (None, "", [], {}):
        return ""
    return _sanitize_prompt_text("[non-text content omitted]", max_chars=max_chars)


def build_supervisor_prompt_context(context: dict[str, Any]) -> dict[str, Any]:
    raw = dict(context or {})

    prompt_context: dict[str, Any] = {
        "session_id": raw.get("session_id"),
        "user_id": raw.get("user_id"),
        "target_ai_instance_id": raw.get("target_ai_instance_id"),
        "supervisor_ai_instance_id": raw.get("supervisor_ai_instance_id"),
        "reviewed_turn_id": raw.get("reviewed_turn_id"),
        "reviewed_execution_id": raw.get("reviewed_execution_id"),
        "cycle_index": raw.get("cycle_index"),
        "remaining_cycles": raw.get("remaining_cycles"),
        "latest_assistant_text": _content_excerpt(
            raw.get("latest_assistant_text") or raw.get("latest_assistant_output"),
            max_chars=2200,
        ),
        "latest_user_text": _content_excerpt(
            raw.get("latest_user_text") or raw.get("latest_user_input"),
            max_chars=400,
        ),
        "supervision_focus": {
            "primary_signal": "latest_assistant_text",
            "secondary_signal": "latest_user_text",
            "instruction": "Judge mainly from the governed AI's final assistant response. Use user text only as minimal intent hint.",
        },
        "governance_allowed_actions": ["noop", "inject"],
        "governance_role": "decision_only",
        "governance_expected_output": "json_object_only",
    }
    return prompt_context


def build_supervisor_evaluator_prompt(context: dict[str, Any]) -> str:
    return "\n".join(
        [
            "Supervisor context:",
            safe_json_dumps(build_supervisor_prompt_context(context), ensure_ascii=False),
            "",
            "KAIT Governance evaluator task.",
            "Decide whether to inject one synthetic supervisor follow-up turn into the same session.",
            "Do not solve the task yourself.",
            "Do not use tools or claim tool execution.",
            "Return JSON only.",
            "Output contract:",
            json.dumps(SUPERVISOR_EVALUATOR_OUTPUT_CONTRACT, ensure_ascii=False),
        ]
    )


def build_supervisor_evaluator_input(
    context: dict[str, Any],
    *,
    override_system_prompt: str = SUPERVISOR_EVALUATOR_SYSTEM_PROMPT,
) -> str:
    prompt = build_supervisor_evaluator_prompt(context)
    system_prompt = str(override_system_prompt or "").strip()
    if not system_prompt:
        return prompt
    return f"{system_prompt}\n\n{prompt}"


def build_supervisor_evaluator_filter_params(
    *,
    override_system_prompt: str = SUPERVISOR_EVALUATOR_SYSTEM_PROMPT,
) -> dict[str, Any]:
    return {
        "override_system_prompt": override_system_prompt,
        "request_metadata": {
            "governance_evaluator": True,
            "mode": "supervisor",
            "structured_output_expected": True,
            "prompt_compacted": True,
        },
    }


def build_supervisor_evaluator_call_kwargs(
    context: dict[str, Any],
    *,
    override_system_prompt: str = SUPERVISOR_EVALUATOR_SYSTEM_PROMPT,
) -> dict[str, Any]:
    return {
        "prompt": build_supervisor_evaluator_input(
            context,
            override_system_prompt=override_system_prompt,
        ),
        "override_system_prompt": override_system_prompt,
        "filter_params": build_supervisor_evaluator_filter_params(
            override_system_prompt=override_system_prompt,
        ),
    }


async def evaluate_with_orchestrator_one_shot(
    *,
    db: Any,
    orchestrator: Any,
    supervisor_ai_instance_id: UUID,
    context: dict[str, Any],
    override_system_prompt: str = SUPERVISOR_EVALUATOR_SYSTEM_PROMPT,
) -> Any:
    """Evaluate supervisor decision through process_one_shot without session persistence.

    The safety invariant is explicit: session_id and world_session_id are not
    supplied, so the evaluator cannot write into the primary personal session.
    Caller still must parse the result with decision_parser.
    """

    process_one_shot = getattr(orchestrator, "process_one_shot", None)
    if not callable(process_one_shot):
        raise TypeError("orchestrator must expose process_one_shot")

    call_kwargs = build_supervisor_evaluator_call_kwargs(
        context,
        override_system_prompt=override_system_prompt,
    )
    return await process_one_shot(
        db=db,
        ai_instance_id=supervisor_ai_instance_id,
        prompt=call_kwargs["prompt"],
        override_system_prompt=call_kwargs["override_system_prompt"],
        session_id=None,
        world_session_id=None,
        input_type="text",
        filter_params=call_kwargs["filter_params"],
    )


async def build_orchestrator_one_shot_evaluator(
    *,
    db: Any,
    orchestrator_factory: Callable[[UUID], Awaitable[Any]],
    supervisor_ai_instance_id: UUID,
) -> Callable[[dict[str, Any]], Awaitable[Any]]:
    orchestrator = await orchestrator_factory(supervisor_ai_instance_id)

    async def evaluator(context: dict[str, Any]) -> Any:
        return await evaluate_with_orchestrator_one_shot(
            db=db,
            orchestrator=orchestrator,
            supervisor_ai_instance_id=supervisor_ai_instance_id,
            context=context,
        )

    return evaluator
