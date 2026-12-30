"""System One processor: typed TypeSafe evaluation, or a tool loop over bound tools.

``evaluate`` makes one evaluation of the current graph state with configured
questions. ``tool_loop`` compiles questions per tick from the processor's bound
UTCP tools (``allowed_tools``, like LLM processors) and drives them through the
ordinary tool gate. Credentials and transport keep their owners in both modes.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.execution.processor_configs import SystemOneProcessorConfig
from kait_os_main.core.execution.processor_types.base import ProcessorType


_DECIDE_ATTEMPTS = 3
_TRANSIENT_DECIDER_CODES = frozenset({"invalid_response", "rate_limited", "overloaded", "provider_error", "timeout", "transport_error"})


class SystemOneProcessorType(ProcessorType):
    async def execute(self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        from kait_os_main.core.system_one_direct.contracts import SystemOneRequest

        resolved = SystemOneProcessorConfig.model_validate(config)
        if resolved.execution_strategy != "evaluate":
            raise ValueError("execution_strategy='tool_loop' runs only through the streaming path")
        state = resolved.state if resolved.state_source == "override" else input_data.get("state")
        request = SystemOneRequest(state=state, questions=resolved.questions, model=resolved.model)
        provider = await _provider(context, resolved)
        # Cancellation and errors propagate to the existing graph error path; no
        # fake answer, retry loop, fallback LLM, or policy threshold is introduced.
        async with asyncio.timeout(resolved.timeout):
            result = await provider.evaluate(request)
        return {"output": result, "metadata": {
            "provider": resolved.provider, "model": result["model"], "usage": result["usage"],
        }}

    def supports_streaming(self) -> bool:
        return True

    async def stream(self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]) -> AsyncGenerator[Any, None]:
        resolved = SystemOneProcessorConfig.model_validate(config)
        if resolved.execution_strategy == "evaluate":
            from kait_os_main.core.execution.processor_router import build_result_event

            # Same call and failure-envelope contract as the router's non-stream path.
            result = await self.execute(input_data=input_data, context=context, config=config)
            yield json.dumps(build_result_event(result), ensure_ascii=False)
            return
        async for event in self._tool_loop(input_data, context, config, resolved):
            yield event

    async def _tool_loop(
        self,
        input_data: dict[str, Any],
        context: dict[str, Any],
        config: dict[str, Any],
        resolved: SystemOneProcessorConfig,
    ) -> AsyncGenerator[Any, None]:
        from kait_os_main.core.execution.processor_configs_parts.contracts.system_one import SystemOneLoopPolicy
        from kait_os_main.core.system_one_direct import SystemOneError
        from kait_os_main.core.system_one_direct.contracts import SystemOneRequest

        from .runtime_gate import SystemOneRuntimeGate
        from .tool_loop import DecisionUnavailable, run_tool_loop

        processor = context.get("processor")
        manuals, bindings = _bound_tools(processor)
        state = _loop_state(resolved.state if resolved.state_source == "override" else input_data.get("state"))
        provider = await _provider(context, resolved)
        usage = {"input_tokens": 0, "output_tokens": 0}
        served = {"model": resolved.model, "decisions": 0}

        async def decide(state_payload: dict[str, Any], questions: dict[str, dict[str, Any]]) -> Mapping[str, Any]:
            # A long loop must not die on one odd tick: a decision is independent and
            # re-askable, so transient failures get bounded retries; persistent ones
            # stop the loop with a report instead of failing the whole execution.
            request = SystemOneRequest(state=state_payload, questions=questions, model=resolved.model)
            for attempt in range(_DECIDE_ATTEMPTS):
                try:
                    async with asyncio.timeout(resolved.timeout):
                        result = await provider.evaluate(request)
                    break
                except (SystemOneError, TimeoutError) as exc:
                    code = getattr(exc, "code", "timeout")
                    if code not in _TRANSIENT_DECIDER_CODES or attempt == _DECIDE_ATTEMPTS - 1:
                        raise DecisionUnavailable(f"{code}: {exc}") from None
                    retry_after = getattr(exc, "retry_after_seconds", None)
                    await asyncio.sleep(min(retry_after if retry_after is not None else 1.0 + attempt, 10.0))
            served["model"] = result["model"]
            served["decisions"] += 1
            for key in usage:
                usage[key] += int(result["usage"].get(key) or 0)
            return result["answers"]

        gate = SystemOneRuntimeGate(
            processor=processor,
            processor_config=dict(config),
            context=context,
            manuals=manuals,
            step=int(context.get("step") or 1),
        )
        async for event in run_tool_loop(
            state,
            bindings=bindings,
            decide=decide,
            gate=gate,
            policy=resolved.loop or SystemOneLoopPolicy(),
        ):
            if event["type"] == "stream":
                item = event["event"]
                yield item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        # ``text`` is the visible answer the conversation layer and delegating AIs
        # read (the same content/text/output keys its normalizer accepts); the
        # structured fields stay available to downstream graph nodes.
        output = {
            "text": _report(state),
            "status": state.status,
            "stop_reason": state.stop_reason,
            "summary": _summary(state),
            "goal": state.goal,
            "steps": [step.model_dump() for step in state.steps],
            "last_decision": state.last_decision,
            "context": state.context,
        }
        yield _result_event(output, {
            "provider": resolved.provider,
            "model": served["model"],
            "usage": usage,
            "decisions": served["decisions"],
        })

    def get_required_config_keys(self) -> list[str]:
        return []

    def get_optional_config_keys(self) -> list[str]:
        return ["provider", "model", "connector_id", "execution_strategy", "questions", "loop", "state_source", "state", "timeout"]


async def _provider(context: dict[str, Any], resolved: SystemOneProcessorConfig) -> Any:
    from kait_os_main.core.system_one_direct import get_system_one_provider
    from kait_os_main.services.system.user_env_service import UserEnvService

    # Only the authenticated runtime user, never a config/processor user_id,
    # selects owner-scoped connector credentials.
    owner = extract_user_id_candidate(context.get("user"))
    if owner is None:
        raise ValueError("System One requires an authenticated runtime owner")
    owner_id = UUID(str(owner))
    unit_of_work = context.get("unit_of_work")
    if unit_of_work is not None:
        async with unit_of_work.open("processor.system_one.credentials") as db:
            api_key = await UserEnvService.get_env(db, owner_id, "TYPESAFE_API_KEY")
    elif context.get("db") is not None:
        api_key = await UserEnvService.get_env(context["db"], owner_id, "TYPESAFE_API_KEY")
    else:
        raise ValueError("System One requires an owner-scoped credential session")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("Connect TypeSafe with an API key before running System One")
    return get_system_one_provider(provider=resolved.provider, api_key=api_key)


def _bound_tools(processor: Any) -> tuple[dict[str, dict[str, Any]], list[Any]]:
    """Bound UTCP manuals that declare choice operations, with their compiled bindings."""
    from kait_os_main.tools.tool_registry import get_utcp_manual

    from .binding import load_binding

    manuals: dict[str, dict[str, Any]] = {}
    bindings: list[Any] = []
    for name in list(getattr(processor, "allowed_tools", None) or []):
        manual = get_utcp_manual(str(name))
        if not isinstance(manual, dict):
            continue
        binding = load_binding(manual)
        if binding.operations or binding.observation is not None:
            manuals[binding.tool] = manual
            bindings.append(binding)
    if not any(binding.operations for binding in bindings):
        raise ValueError("tool_loop needs a bound tool that declares x-kait-choice-actions (for example browser)")
    return manuals, bindings


def _loop_state(value: Any) -> Any:
    """Goal, prepared text slots and loop context from the processor input."""
    from kait_os_main.core.common.content import extract_text

    from .tool_loop import LoopState

    payload = value if isinstance(value, (str, Mapping)) else extract_text(value)
    if isinstance(payload, str) and payload.strip().startswith("{"):
        parsed = _leading_json_object(payload.strip())
        if parsed is not None:
            payload = parsed
    if isinstance(payload, Mapping):
        goal, slots, loop_context = payload.get("goal"), payload.get("slots") or {}, payload.get("context") or {}
    else:
        goal, slots, loop_context = payload, {}, {}
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("tool_loop needs a goal: text input or {'goal': ..., 'slots'?: ..., 'context'?: ...}")
    if not isinstance(slots, Mapping) or not isinstance(loop_context, Mapping):
        raise ValueError("tool_loop slots and context must be objects")
    normalized_slots = {
        str(key): [values] if isinstance(values, str) else [item for item in values if isinstance(item, str)]
        for key, values in slots.items()
        if isinstance(values, (str, list))
    }
    normalized_context = {str(key): item for key, item in loop_context.items() if isinstance(item, (str, int))}
    return LoopState(goal=goal.strip(), slots=normalized_slots, context=normalized_context)


def _leading_json_object(text: str) -> dict[str, Any] | None:
    """A JSON object input, allowing only the runtime-appended worker contract after it."""
    try:
        parsed, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return None
    rest = text[end:].strip()
    if not isinstance(parsed, dict) or (rest and not rest.startswith("[Worker Runtime Contract]")):
        return None
    return parsed


def _summary(state: Any) -> str:
    acting = [step for step in state.steps if not step.idle]
    done = sum(1 for step in acting if step.ok)
    waits = sum(step.repeat for step in state.steps if step.idle)
    reasons = {
        "done": "Goal reached",
        "low_confidence": "Stopped: not confident enough about the next step",
        "no_operation": "Stopped: no available operation fits the current state",
        "budget": "Stopped: step budget exhausted",
        "stalled": "Stopped: recent steps made no progress",
        "denied": "Stopped: the user rejected an action",
        "observation_failed": "Stopped: could not observe the current state",
        "bootstrap_failed": "Stopped: no session was given and none could be opened",
        "no_observation": "Stopped: no bound tool can observe state",
        "idle_budget": "Stopped: waited for the world to change longer than the idle budget",
        "decider_error": "Stopped: the decision model gave no usable answer after retries",
    }
    waited = f", {waits} wait(s)" if waits else ""
    return f"{reasons.get(state.stop_reason or '', 'Stopped')} after {len(acting)} step(s), {done} succeeded{waited}."


def _report(state: Any) -> str:
    """Owner- and LLM-readable account of what the loop did and why it stopped."""
    lines = [f"Goal: {state.goal}", f"Result: {_summary(state)}"]
    for index, step in enumerate(state.steps, 1):
        target = f" -> {step.target}" if step.target else ""
        times = f" x{step.repeat}" if step.repeat > 1 else ""
        outcome = "ok" if step.ok else f"failed: {step.error}"
        lines.append(f"{index}. {step.operation}{times}{target} ({outcome}, confidence {step.confidence:.2f})")
    last = state.last_decision
    if last and last.get("error"):
        lines.append(f"Last judgment: unavailable ({last['error']})")
    elif last:
        target = f" -> {last['target']}" if last.get("target") else ""
        confidence = last.get("confidence")
        lines.append(
            f"Last judgment: next {last.get('operation') or 'none'}{target}"
            + (f" (confidence {confidence:.2f})" if isinstance(confidence, (int, float)) else "")
            + f", goal-done probability {last['done']:.2f}"
        )
    for key, value in state.context.items():
        lines.append(f"{key}: {value}")
    return "\n".join(lines)


def _result_event(output: Any, metadata: Mapping[str, Any]) -> str:
    return json.dumps({"event": InternalEventType.RESULT.value, "data": {"output": output, "metadata": dict(metadata)}}, ensure_ascii=False)
