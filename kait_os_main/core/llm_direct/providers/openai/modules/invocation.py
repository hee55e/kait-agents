"""OpenAI provider invoke/stream facade."""

from __future__ import annotations

import inspect
import warnings
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

from kait_os_main.core.llm_direct.base import stream_lifetime

from ....message import Message
from .invocation_parts import (
    build_openai_native_tool_event,
    map_openai_native_tool_name,
    prepare_openai_input_token_count_kwargs,
    prepare_openai_request_kwargs,
    resolve_openai_compatible_provider_name,
    run_non_stream_invoke,
    stream_chat_completions,
    stream_responses_api,
)
from .invocation_parts.runtime.provider_concurrency import provider_concurrency_gate

__all__ = [
    "OpenAIProviderInvocationMixin",
    "resolve_openai_compatible_provider_name",
]


class OpenAIProviderInvocationMixin:
    def get_prompt_tools_payload(self, messages: list[Message], *, streaming: bool = True) -> Any:
        from .invocation_parts.runtime.shared import _allow_tools_in_request, _build_tools, _request_disables_tools

        if _request_disables_tools(messages):
            return None
        tools, choice, _, _ = _build_tools(self)
        if not _allow_tools_in_request(self, tools=tools, log_prefix="[OpenAI Local Count]"):
            return None
        if self._should_use_responses_api(messages):
            from ..persistent_reasoning import (
                build_persistent_reasoning_payload,
                resolve_persistent_reasoning_settings,
                supports_persistent_reasoning,
            )

            payload = {"tools": tools} if tools else {}
            self._normalize_responses_tooling_request_kwargs(payload)
            if supports_persistent_reasoning(self.model) and resolve_persistent_reasoning_settings(self.config)["enabled"]:
                # Tool-only projection; avoid formatting the entire chat a second time.
                payload.update(reasoning=build_persistent_reasoning_payload(), input=[], tool_choice=choice)
                self._apply_persistent_reasoning_request_contract(payload)
            return payload.get("extra_body", {}).get("tools", payload.get("tools"))
        return tools

    async def ainvoke(self, messages: list[Message]) -> Message:
        async with provider_concurrency_gate(self, "invoke") as lease:
            message = await run_non_stream_invoke(self, messages)
        if lease is not None:
            metadata = dict(getattr(message, "metadata", None) or {})
            metadata["provider_concurrency"] = lease.to_metadata()
            message.metadata = metadata
        return message

    async def acount_input_tokens(
        self,
        messages: list[Message],
        **request_overrides: Any,
    ) -> dict[str, Any]:
        count_kwargs = prepare_openai_input_token_count_kwargs(
            self,
            messages,
            log_prefix="[OpenAI Token Count]",
            request_overrides=request_overrides or None,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            response = await self.client.responses.input_tokens.count(**count_kwargs)
        return self._normalize_input_token_count_response(response)

    @staticmethod
    def _local_response_adapter():
        # Only the exact loop bound to this invocation can vouch for its
        # preparation. A freshly imported sibling may be a different generation.
        from .invocation_parts.execution import responses_stream as rounds

        if (stream_responses_api is not rounds.stream_responses_api
                or not callable(getattr(rounds, 'prepare_initial_response_round', None))
                or 'admission' not in inspect.signature(stream_responses_api).parameters):
            return None
        return prepare_openai_request_kwargs, rounds

    async def astream(self, messages: list[Message], *, _admission=None) -> AsyncGenerator[dict[str, Any], None]:
        stream_kwargs = prepare_openai_request_kwargs(
            self,
            messages,
            stream_default=True,
            log_prefix="[OpenAI Stream]",
            log_multimodal_messages=True,
        )

        async with provider_concurrency_gate(self, "stream") as lease:
            if lease is not None:
                yield {"type": "response_metadata", "provider_concurrency": lease.to_metadata()}

            responses = self._should_use_responses_api(messages)
            if _admission is not None and (not responses or self._local_response_adapter() is None):
                # A hot refresh while waiting for the concurrency lease must
                # never turn a real invocation into an unmetered one.
                await _admission.start()
                _admission = None
            child = (
                stream_responses_api(
                    self, stream_kwargs, source_messages=messages,
                    **({"admission": _admission} if _admission is not None else {}),
                    provider_concurrency=lease.to_metadata() if lease is not None else None,
                )
                if responses
                else stream_chat_completions(self, stream_kwargs)
            )
            async with stream_lifetime(aclosing(child)):
                async for event in child:
                    yield event

    @staticmethod
    def _map_openai_native_tool_name(function_name: str | None) -> str | None:
        return map_openai_native_tool_name(function_name)

    def _build_openai_native_tool_event(
        self,
        *,
        event_type: str,
        function_name: str | None,
        data: Any | None = None,
    ) -> dict[str, Any] | None:
        return build_openai_native_tool_event(
            event_type=event_type,
            function_name=function_name,
            data=data,
        )
