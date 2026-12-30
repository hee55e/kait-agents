"""Claude Harness processor: delegate the agent loop to the Claude Agent SDK.

The SDK runs the Claude Code binary as a library: it owns the agent loop, tool
execution, permissions and sessions. This processor owns only the KAIT node
contract — prompt in, normalized KAIT events out, terminal ``_internal_result``
envelope — and the owner-scoped credential lookup.

KAIT's own context builder, perception filters, UTCP tool binding and
compaction do NOT run for this processor type (see
``processor_type_normalizer.HARNESS_PROCESSOR_TYPES``). The processor's
hard-bound ``allowed_tools`` are still reachable from the harness loop: they
are exposed over an in-process MCP server (``harness.mcp_bridge``) and every
call runs through KAIT's own tool gate. ``config.tools`` / ``config.allowed_tools``
remain Claude Code tool names and never grant KAIT tool authority.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.execution.processor_configs_parts.contracts.claude_harness import (
    ClaudeHarnessProcessorConfig,
)
from kait_os_main.core.execution.processor_types.harness import events
from kait_os_main.core.execution.processor_types.harness.base import HarnessProcessorType
from kait_os_main.core.execution.processor_types.harness.mcp_bridge import (
    HarnessMcpBridge,
    is_bridged_tool_name,
)

logger = logging.getLogger(__name__)


class ClaudeHarnessProcessorType(HarnessProcessorType):
    harness_name = "claude"

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[Any, None]:
        resolved = ClaudeHarnessProcessorConfig.model_validate(config)
        prompt = _prompt_text(input_data)
        if not prompt.strip():
            raise ValueError("Claude harness needs a prompt: input text is empty")
        api_key = await _owner_api_key(context, resolved.api_key_env)
        step = context.get("step")
        # The harness loop runs inside the SDK. A bridged KAIT tool call happens in
        # an SDK control-request task while query() is still awaiting, so gate
        # events (including approval cards) are pumped through a queue: Studio sees
        # them as they happen instead of after the run finishes.
        queue: asyncio.Queue[Any] = asyncio.Queue()
        bridge = HarnessMcpBridge(
            processor=context.get("processor"),
            processor_config=_gate_processor_config(resolved, executor_config=context.get("executor_config")),
            context=context,
            step=step,
            emit=queue.put,
        )
        options = _with_bridge(_build_options(resolved, api_key), bridge)

        from claude_agent_sdk import query

        deadline = resolved.timeout if isinstance(resolved.timeout, int) and resolved.timeout > 0 else None
        tool_names: dict[str, str] = {}
        streamed_text: list[str] = []
        done = object()

        async def _pump() -> None:
            try:
                async for message in query(prompt=prompt, options=options):
                    for event in _map_message(
                        message,
                        step=step,
                        partial_streaming=resolved.include_partial_messages,
                        tool_names=tool_names,
                        streamed_text=streamed_text,
                    ):
                        await queue.put(event)
            finally:
                queue.put_nowait(done)

        async def _consume() -> AsyncGenerator[Any, None]:
            task = asyncio.create_task(_pump())
            try:
                while True:
                    item = await queue.get()
                    if item is done:
                        break
                    yield item
                await task  # re-raises whatever the SDK loop raised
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
            "model", "fallback_model", "tools", "allowed_tools", "disallowed_tools",
            "permission_mode", "system_prompt", "append_system_prompt", "resume",
            "continue_conversation", "max_turns", "max_budget_usd", "setting_sources",
            "strict_mcp_config", "sdk_skills", "include_partial_messages",
            "max_buffer_size", "cli_path", "add_dirs", "api_key_env", "timeout",
        ]


def _prompt_text(input_data: dict[str, Any]) -> str:
    from kait_os_main.core.common.content import extract_text

    text = input_data.get("text")
    if isinstance(text, str) and text.strip():
        return text
    # A graph predecessor may hand over a structured value (dict/list) rather
    # than a plain string; extract_text understands those shapes.
    extracted = extract_text(text) if text is not None else ""
    if extracted:
        return extracted
    return extract_text(input_data.get("multimodal_content")) or ""


async def _owner_api_key(context: dict[str, Any], env_key: str) -> str:
    """Resolve the credential from the authenticated runtime owner only.

    Never from processor config or a config user_id: the same rule the System
    One processor applies to owner-scoped connectors.
    """
    from kait_os_main.services.system.user_env_service import UserEnvService

    owner = extract_user_id_candidate(context.get("user"))
    if owner is None:
        raise ValueError("Claude harness requires an authenticated runtime owner")
    owner_id = UUID(str(owner))
    unit_of_work = context.get("unit_of_work")
    if unit_of_work is not None:
        async with unit_of_work.open("processor.claude_harness.credentials") as db:
            api_key = await UserEnvService.get_env(db, owner_id, env_key)
    elif context.get("db") is not None:
        api_key = await UserEnvService.get_env(context["db"], owner_id, env_key)
    else:
        raise ValueError("Claude harness requires an owner-scoped credential session")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError(f"Connect Claude with an API key before running the Claude harness ({env_key})")
    return api_key


def _gate_processor_config(
    resolved: ClaudeHarnessProcessorConfig, *, executor_config: Any = None
) -> dict[str, Any]:
    """Config handed to the KAIT tool gate.

    ``tools`` / ``allowed_tools`` are Claude Code tool names. The gate merges
    ``config.tools`` as a legacy binding mirror, so they must not travel with it:
    the gate's allow-list is ``ProcessorUnit.allowed_tools`` only. The executor's
    HITL timeout policy does travel: without it an approval wait would have no
    bound at all, because the harness config itself forbids extra keys.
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


def _with_bridge(options: Any, bridge: HarnessMcpBridge) -> Any:
    """Attach the processor's bound KAIT tools to the SDK options as an in-process MCP server."""
    if not bridge.exposed:
        return options
    # The in-process server carries the processor's hard-bound UTCP tools. They are
    # pre-approved at the Claude Code layer because approval for a KAIT tool is
    # KAIT's own gate (HITL); a second prompt would ask the Owner twice.
    options.mcp_servers = dict(bridge.server_config() or {})
    options.allowed_tools = [*options.allowed_tools, *bridge.claude_tool_names()]
    return options


def _build_options(resolved: ClaudeHarnessProcessorConfig, api_key: str) -> Any:
    from claude_agent_sdk import ClaudeAgentOptions

    if resolved.system_prompt:
        system_prompt: Any = resolved.system_prompt
    elif resolved.append_system_prompt:
        # The SDK no longer applies Claude Code's prompt by default; keep the
        # preset and append the node's extra instruction.
        system_prompt = {
            "type": "preset",
            "preset": "claude_code",
            "append": resolved.append_system_prompt,
        }
    else:
        system_prompt = {"type": "preset", "preset": "claude_code"}

    return ClaudeAgentOptions(
        cwd=resolved.cwd,
        model=resolved.model,
        fallback_model=resolved.fallback_model,
        tools=resolved.tools,
        allowed_tools=list(resolved.allowed_tools),
        disallowed_tools=list(resolved.disallowed_tools),
        permission_mode=resolved.permission_mode,
        system_prompt=system_prompt,
        resume=resolved.resume,
        continue_conversation=resolved.continue_conversation,
        max_turns=resolved.max_turns,
        max_budget_usd=resolved.max_budget_usd,
        setting_sources=list(resolved.setting_sources),
        strict_mcp_config=resolved.strict_mcp_config,
        skills=resolved.sdk_skills,
        include_partial_messages=resolved.include_partial_messages,
        max_buffer_size=resolved.max_buffer_size,
        cli_path=resolved.cli_path,
        add_dirs=list(resolved.add_dirs),
        # Owner-scoped key overrides any ambient credential in the subprocess.
        env={"ANTHROPIC_API_KEY": api_key},
    )


def _map_message(
    message: Any,
    *,
    step: Any,
    partial_streaming: bool,
    tool_names: dict[str, str],
    streamed_text: list[str],
) -> list[dict[str, Any]]:
    """Translate one SDK message into KAIT stream events.

    With ``include_partial_messages`` the SDK emits text/thinking as
    ``StreamEvent`` deltas and then a complete ``AssistantMessage``; the
    complete blocks are then used only for tool calls, so the UI never sees
    the same text twice.

    A bridged KAIT tool (``mcp__kait__<tool>``) is announced and settled by the
    KAIT gate itself (``tool_call`` / ``tool_result`` / approval cards), so the
    harness mapping skips it to avoid emitting the same call twice.
    """
    from claude_agent_sdk import (
        AssistantMessage,
        ResultMessage,
        StreamEvent,
        SystemMessage,
        TextBlock,
        ThinkingBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )

    if isinstance(message, StreamEvent):
        if getattr(message, "parent_tool_use_id", None):
            return []
        raw = getattr(message, "event", None) or {}
        if raw.get("type") != "content_block_delta":
            return []
        delta = raw.get("delta") or {}
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            text = delta.get("text") or ""
            if text:
                streamed_text.append(text)
                return [events.llm_token(text, step=step)]
        elif delta_type == "thinking_delta":
            thinking = delta.get("thinking") or ""
            if thinking:
                return [events.thinking(thinking, step=step)]
        return []

    if isinstance(message, SystemMessage):
        return []

    if isinstance(message, AssistantMessage):
        if getattr(message, "error", None):
            raise RuntimeError(f"Claude harness assistant error: {message.error}")
        out: list[dict[str, Any]] = []
        for block in getattr(message, "content", None) or []:
            if isinstance(block, TextBlock):
                if not partial_streaming and block.text:
                    streamed_text.append(block.text)
                    out.append(events.llm_token(block.text, step=step))
            elif isinstance(block, ThinkingBlock):
                if not partial_streaming and block.thinking:
                    out.append(events.thinking(block.thinking, step=step))
            elif isinstance(block, ToolUseBlock):
                tool_names[block.id] = block.name
                if is_bridged_tool_name(block.name):
                    continue
                out.append(
                    events.tool_call(block.name, dict(block.input or {}), block.id, step=step)
                )
        return out

    if isinstance(message, UserMessage):
        out = []
        content = getattr(message, "content", None)
        if isinstance(content, list):
            for block in content:
                if isinstance(block, ToolResultBlock):
                    if is_bridged_tool_name(tool_names.get(block.tool_use_id)):
                        continue
                    is_error = bool(block.is_error)
                    out.append(
                        events.tool_output(
                            tool_names.get(block.tool_use_id),
                            block.content,
                            block.tool_use_id,
                            is_success=not is_error,
                            error="tool reported an error" if is_error else None,
                            step=step,
                        )
                    )
        return out

    if isinstance(message, ResultMessage):
        if message.is_error:
            detail = "; ".join(str(item) for item in (message.errors or [])) or (message.result or "")
            raise RuntimeError(
                f"Claude harness failed ({message.subtype}"
                + (f", status {message.api_error_status}" if message.api_error_status else "")
                + f"): {detail or message.terminal_reason or 'unknown error'}"
            )
        final_text = message.result if isinstance(message.result, str) and message.result else "".join(streamed_text)
        metadata: dict[str, Any] = {
            "harness": "claude",
            "session_id": message.session_id,
            "num_turns": message.num_turns,
            "duration_ms": message.duration_ms,
            "duration_api_ms": message.duration_api_ms,
            "stop_reason": message.stop_reason,
            "terminal_reason": message.terminal_reason,
            "subtype": message.subtype,
        }
        if message.usage:
            metadata["usage"] = message.usage
        if message.total_cost_usd is not None:
            metadata["total_cost_usd"] = message.total_cost_usd
        if message.permission_denials:
            metadata["permission_denials"] = message.permission_denials
        output = {
            "text": final_text,
            "session_id": message.session_id,
            "stop_reason": message.stop_reason,
            "terminal_reason": message.terminal_reason,
        }
        return [events.result(output, metadata)]

    return []
