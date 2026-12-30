"""Codex Harness processor: delegate the agent loop to ``codex app-server``.

The Codex app-server owns the agent loop, built-in tools, sandbox and sessions.
This processor owns only the KAIT node contract — prompt in, normalized KAIT
events out, terminal ``_internal_result`` envelope — and the owner-scoped
credential lookup.

KAIT's own context builder, perception filters, UTCP tool binding and compaction
do NOT run for this processor type (``processor_type_normalizer.HARNESS_PROCESSOR_TYPES``).
The processor's hard-bound ``allowed_tools`` are still reachable from the Codex
loop: they are declared as Codex dynamic tools (``dynamic_tools.CodexDynamicToolBridge``)
and every call runs through KAIT's own tool gate.

Protocol contract (codex-cli 0.178.0-alpha.5):
``initialize`` -> ``initialized`` -> ``thread/start`` (or ``thread/resume``) ->
``turn/start`` -> notifications until ``turn/completed``.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.execution.processor_configs_parts.contracts.codex_harness import (
    CodexHarnessProcessorConfig,
)
from kait_os_main.core.execution.processor_types.harness import events
from kait_os_main.core.execution.processor_types.harness.base import HarnessProcessorType

from .app_server import (
    STREAM_CLOSED_METHOD,
    CodexAppServerClient,
    CodexAppServerError,
    build_app_server_env,
    build_thread_resume_params,
    build_thread_start_params,
    build_turn_start_params,
    prepare_codex_home,
    remove_codex_home,
    resolve_codex_cli,
)
from .dynamic_tools import CodexDynamicToolBridge

logger = logging.getLogger(__name__)


class CodexHarnessProcessorType(HarnessProcessorType):
    harness_name = "codex"

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[Any, None]:
        resolved = CodexHarnessProcessorConfig.model_validate(config)
        prompt = _prompt_text(input_data)
        if not prompt.strip():
            raise ValueError("Codex harness needs a prompt: input text is empty")
        api_key = await _owner_api_key(context, resolved.api_key_env)
        step = context.get("step")

        cli_path = resolve_codex_cli(resolved.cli_path)
        codex_home = prepare_codex_home(
            codex_home=resolved.codex_home,
            model_provider=resolved.model_provider,
            base_url=resolved.provider_base_url,
            env_key=resolved.api_key_env,
            persist=not resolved.ephemeral,
        )
        env = build_app_server_env(
            codex_home=codex_home.path, env_key=resolved.api_key_env, env_value=api_key
        )

        # A KAIT tool call arrives as a server->client request handled in its own
        # task while the turn is still streaming, so gate events (including
        # approval cards) are pumped through a queue: Studio sees them as they
        # happen instead of after the run finishes.
        queue: asyncio.Queue[Any] = asyncio.Queue()
        run_state = _RunState()
        bridge = CodexDynamicToolBridge(
            processor=context.get("processor"),
            processor_config=_gate_processor_config(resolved, executor_config=context.get("executor_config")),
            context=context,
            step=step,
            emit=queue.put,
            item_lookup=run_state.item,
        )
        client = CodexAppServerClient(
            cli_path=cli_path,
            extra_args=codex_home.extra_args,
            cwd=resolved.cwd,
            env=env,
            server_request_handler=bridge.handle_server_request,
        )

        deadline = resolved.timeout if isinstance(resolved.timeout, int) and resolved.timeout > 0 else None
        done = object()
        # An explicit config value wins; otherwise a non-ephemeral run continues
        # the thread this session already owns (its rollout lives in the durable
        # CODEX_HOME). An ephemeral run leaves nothing to resume.
        stored_thread_id = None
        if not resolved.ephemeral and not resolved.resume_thread_id:
            from kait_os_main.core.execution.processor_types.harness.thread_store import (
                load_harness_thread,
            )

            stored_thread_id = await load_harness_thread(context)
        resume_thread_id = resolved.resume_thread_id or stored_thread_id

        async def _pump() -> None:
            try:
                await client.start()
                await client.initialize(experimental=True)
                resumed_thread = False
                if resume_thread_id:
                    try:
                        resumed = await client.request(
                            "thread/resume", build_thread_resume_params(resolved, resume_thread_id)
                        )
                        resumed_thread = True
                    except CodexAppServerError:
                        # Only a *stored* thread may fall back: its rollout can be
                        # gone (home pruned, thread deleted) and the session must
                        # still run. An explicit resume_thread_id is a config
                        # value, so its failure is a real error and propagates.
                        if stored_thread_id is None:
                            raise
                        logger.warning(
                            "[CodexHarness] Stored thread %s could not be resumed; starting a new thread.",
                            resume_thread_id,
                        )
                        resumed = None
                    if resumed_thread:
                        thread = resumed.get("thread") if isinstance(resumed.get("thread"), dict) else {}
                        thread_id = str(thread.get("id") or resume_thread_id)
                if not resumed_thread:
                    started = await client.request(
                        "thread/start", build_thread_start_params(resolved, bridge.specs())
                    )
                    thread = started.get("thread") if isinstance(started.get("thread"), dict) else {}
                    thread_id = str(thread.get("id") or "")
                    run_state.model = started.get("model") or run_state.model
                    run_state.model_provider = started.get("modelProvider") or run_state.model_provider
                if not thread_id:
                    raise RuntimeError("Codex app-server did not return a thread id")
                run_state.thread_id = thread_id
                run_state.session_id = str(thread.get("sessionId") or thread_id)
                run_state.cli_version = thread.get("cliVersion")
                if not resolved.ephemeral:
                    from kait_os_main.core.execution.processor_types.harness.thread_store import (
                        save_harness_thread,
                    )

                    run_state.thread_stored = await save_harness_thread(context, thread_id)

                turn_response = await client.request(
                    "turn/start", build_turn_start_params(resolved, thread_id, prompt)
                )
                turn = turn_response.get("turn") if isinstance(turn_response.get("turn"), dict) else {}
                run_state.turn_id = str(turn.get("id") or "")

                while True:
                    notification = await client.next_notification()
                    if notification is None:
                        continue
                    method = str(notification.get("method") or "")
                    if method == STREAM_CLOSED_METHOD:
                        raise RuntimeError(
                            "Codex app-server closed the connection before the turn completed"
                        )
                    params = notification.get("params") if isinstance(notification.get("params"), dict) else {}
                    for event in _map_notification(method, params, step=step, state=run_state):
                        await queue.put(event)
                    if method == "turn/completed":
                        break
                if run_state.error:
                    raise RuntimeError(f"Codex harness turn failed: {run_state.error}")
                if run_state.status and run_state.status != "completed":
                    raise RuntimeError(f"Codex harness turn ended with status '{run_state.status}'")
                final_text = run_state.final_text or "".join(run_state.streamed_text)
                output = {
                    "text": final_text,
                    "thread_id": run_state.thread_id,
                    "session_id": run_state.session_id,
                    "status": run_state.status,
                }
                metadata: dict[str, Any] = {
                    "harness": "codex",
                    "thread_id": run_state.thread_id,
                    "session_id": run_state.session_id,
                    "turn_id": run_state.turn_id,
                    "model": run_state.model,
                    "model_provider": run_state.model_provider,
                    "cli_version": run_state.cli_version,
                    "status": run_state.status,
                    "duration_ms": run_state.duration_ms,
                }
                if run_state.usage:
                    metadata["usage"] = run_state.usage
                if bridge.exposed:
                    metadata["exposed_tools"] = bridge.exposed
                await queue.put(events.result(output, metadata))
            finally:
                with contextlib.suppress(Exception):
                    await client.close()
                remove_codex_home(codex_home)
                queue.put_nowait(done)

        async def _consume() -> AsyncGenerator[Any, None]:
            task = asyncio.create_task(_pump())
            try:
                while True:
                    item = await queue.get()
                    if item is done:
                        break
                    yield item
                await task  # re-raises whatever the pump raised
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task

        if deadline is None:
            async for event in _consume():
                yield event
        else:
            async with asyncio.timeout(deadline):
                async for event in _consume():
                    yield event

    def get_required_config_keys(self) -> list[str]:
        return ["cwd"]

    def get_optional_config_keys(self) -> list[str]:
        return [
            "model", "model_provider", "provider_base_url", "approval_policy", "sandbox",
            "ephemeral", "resume_thread_id", "developer_instructions", "base_instructions",
            "reasoning_effort", "service_tier", "cli_path", "codex_home", "api_key_env",
            "timeout",
        ]


class _RunState:
    """Mutable per-turn state accumulated from the notification stream."""

    def __init__(self) -> None:
        self.thread_id: str | None = None
        self.session_id: str | None = None
        self.turn_id: str | None = None
        self.model: str | None = None
        self.model_provider: str | None = None
        self.cli_version: str | None = None
        self.status: str | None = None
        self.thread_stored: bool = False
        self.duration_ms: Any = None
        self.error: str | None = None
        self.usage: dict[str, Any] | None = None
        self.final_text: str = ""
        self.streamed_text: list[str] = []
        self.streamed_items: set[str] = set()
        # Items seen in the notification stream, so an approval request that
        # names an item (file change) can show what that item actually is.
        self.items: dict[str, dict[str, Any]] = {}

    def item(self, item_id: str) -> dict[str, Any] | None:
        return self.items.get(str(item_id or ""))


def _prompt_text(input_data: dict[str, Any]) -> str:
    from kait_os_main.core.common.content import extract_text

    text = input_data.get("text")
    if isinstance(text, str) and text.strip():
        return text
    extracted = extract_text(text) if text is not None else ""
    if extracted:
        return extracted
    return extract_text(input_data.get("multimodal_content")) or ""


async def _owner_api_key(context: dict[str, Any], env_key: str) -> str:
    """Resolve the credential from the authenticated runtime owner only."""
    from kait_os_main.services.system.user_env_service import UserEnvService

    owner = extract_user_id_candidate(context.get("user"))
    if owner is None:
        raise ValueError("Codex harness requires an authenticated runtime owner")
    owner_id = UUID(str(owner))
    unit_of_work = context.get("unit_of_work")
    if unit_of_work is not None:
        async with unit_of_work.open("processor.codex_harness.credentials") as db:
            api_key = await UserEnvService.get_env(db, owner_id, env_key)
    elif context.get("db") is not None:
        api_key = await UserEnvService.get_env(context["db"], owner_id, env_key)
    else:
        raise ValueError("Codex harness requires an owner-scoped credential session")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError(
            f"Connect OpenAI with an API key before running the Codex harness ({env_key})"
        )
    return api_key


def _gate_processor_config(
    resolved: CodexHarnessProcessorConfig, *, executor_config: Any = None
) -> dict[str, Any]:
    """Config handed to the KAIT tool gate.

    The gate's allow-list is ``ProcessorUnit.allowed_tools`` only; harness tool
    name keys must never travel with the gate config. The executor's HITL
    timeout policy does travel: without it an approval wait would have no bound
    at all, because the harness config itself forbids extra keys.
    """
    from kait_os_main.core.execution.executor_config_access import (
        resolve_executor_hitl_timeout_override,
    )

    payload = resolved.model_dump()
    for key in ("tools", "allowed_tools", "disallowed_tools", "sdk_skills"):
        payload.pop(key, None)
    timeout_specified, executor_hitl_timeout = resolve_executor_hitl_timeout_override(executor_config)
    if timeout_specified and executor_hitl_timeout is not None:
        payload["hitl_timeout_seconds"] = executor_hitl_timeout
    return payload


def _map_notification(
    method: str, params: dict[str, Any], *, step: Any, state: _RunState
) -> list[dict[str, Any]]:
    """Translate one app-server notification into KAIT stream events.

    Text is streamed from ``item/agentMessage/delta``; the completed
    ``agentMessage`` item is then used only as the authoritative final text, so
    the UI never sees the same text twice. A KAIT dynamic tool call is announced
    and settled by the KAIT gate itself (``tool_call`` / ``tool_result`` /
    approval cards), so ``dynamicToolCall`` items are skipped here.
    """
    if method == "item/agentMessage/delta":
        delta = params.get("delta") or ""
        if not delta:
            return []
        item_id = str(params.get("itemId") or "")
        if item_id:
            state.streamed_items.add(item_id)
        state.streamed_text.append(delta)
        return [events.llm_token(delta, step=step)]

    if method in ("item/reasoning/textDelta", "item/reasoning/summaryTextDelta"):
        delta = params.get("delta") or ""
        if not delta:
            return []
        item_id = str(params.get("itemId") or "")
        if item_id:
            state.streamed_items.add(item_id)
        return [events.thinking(delta, step=step)]

    if method == "item/started":
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        if item.get("id"):
            state.items[str(item["id"])] = item
        return _map_item_started(item, step=step)

    if method == "item/completed":
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        if item.get("id"):
            state.items[str(item["id"])] = item
        return _map_item_completed(item, step=step, state=state)

    if method == "thread/tokenUsage/updated":
        usage = params.get("tokenUsage")
        if isinstance(usage, dict):
            state.usage = usage
        return []

    if method == "error":
        error = params.get("error") if isinstance(params.get("error"), dict) else {}
        message = str(error.get("message") or "")
        if params.get("willRetry"):
            logger.debug("[CodexHarness] Retrying after error: %s", message[:200])
            return []
        if message:
            state.error = message
        return []

    if method == "turn/completed":
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        state.status = str(turn.get("status") or state.status or "")
        state.duration_ms = turn.get("durationMs")
        error = turn.get("error")
        if isinstance(error, dict) and error.get("message"):
            state.error = str(error["message"])
        return []

    return []


def _map_item_started(item: dict[str, Any], *, step: Any) -> list[dict[str, Any]]:
    item_type = str(item.get("type") or "")
    item_id = str(item.get("id") or "")
    if item_type == "commandExecution":
        return [
            events.tool_call(
                "codex_command",
                {"command": item.get("command"), "cwd": item.get("cwd")},
                item_id,
                step=step,
            )
        ]
    if item_type == "fileChange":
        return [events.tool_call("codex_file_change", {"changes": item.get("changes")}, item_id, step=step)]
    if item_type == "mcpToolCall":
        return [
            events.tool_call(
                str(item.get("tool") or "mcp_tool"),
                item.get("arguments") if isinstance(item.get("arguments"), dict) else {},
                item_id,
                step=step,
            )
        ]
    if item_type == "webSearch":
        return [events.tool_call("codex_web_search", {"query": item.get("query")}, item_id, step=step)]
    return []


def _map_item_completed(item: dict[str, Any], *, step: Any, state: _RunState) -> list[dict[str, Any]]:
    item_type = str(item.get("type") or "")
    item_id = str(item.get("id") or "")

    if item_type == "agentMessage":
        text = str(item.get("text") or "")
        if text:
            state.final_text = text
        if text and item_id not in state.streamed_items:
            state.streamed_text.append(text)
            return [events.llm_token(text, step=step)]
        return []

    if item_type == "reasoning":
        if item_id in state.streamed_items:
            return []
        parts: list[str] = []
        for key in ("summary", "content"):
            values = item.get(key)
            if isinstance(values, list):
                parts.extend(str(v) for v in values if v)
        if parts:
            return [events.thinking("\n".join(parts), step=step)]
        return []

    if item_type == "commandExecution":
        status = str(item.get("status") or "")
        return [
            events.tool_output(
                "codex_command",
                item.get("aggregatedOutput") or "",
                item_id,
                is_success=status == "completed",
                error=None if status == "completed" else status or "command failed",
                step=step,
            )
        ]

    if item_type == "fileChange":
        status = str(item.get("status") or "")
        return [
            events.tool_output(
                "codex_file_change",
                item.get("changes") or [],
                item_id,
                is_success=status == "completed",
                error=None if status == "completed" else status or "file change failed",
                step=step,
            )
        ]

    if item_type == "mcpToolCall":
        status = str(item.get("status") or "")
        return [
            events.tool_output(
                str(item.get("tool") or "mcp_tool"),
                item.get("result") if item.get("result") is not None else item.get("error"),
                item_id,
                is_success=status == "completed",
                error=None if status == "completed" else str(item.get("error") or status),
                step=step,
            )
        ]

    if item_type == "webSearch":
        return [
            events.tool_output(
                "codex_web_search",
                item.get("results") or item.get("query") or "",
                item_id,
                is_success=True,
                step=step,
            )
        ]

    # dynamicToolCall: announced/settled by the KAIT gate itself.
    return []
