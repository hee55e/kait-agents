"""Sign in with ChatGPT OSS: public Responses only, with an explicit owner binding."""
from __future__ import annotations

import json
from contextlib import aclosing
from uuid import UUID

import httpx

from kait_os_main.core.llm_direct.base import BaseLLMProvider
from kait_os_main.core.llm_direct.message import AIMessage
from kait_os_main.services.oauth.flows.openai_siwc import SIWCBinding, get_siwc_service
from kait_os_main.services.oauth.flows.openai_siwc_protocol import RESOURCE, SIWCError


class OpenAISIWCProvider(BaseLLMProvider):
    def __init__(self, model, api_key=None, config=None):
        config = config or {}
        binding = config.get("_siwc_binding")
        if not isinstance(binding, SIWCBinding) or not isinstance(binding.owner, UUID) or not isinstance(binding.account, UUID):
            raise SIWCError("runtime_owner_and_account_required")
        private_registry_keys = {"__provider_name_override", "__provider_manifest_override"}
        if api_key is not None or set(config) - private_registry_keys != {"_siwc_binding"}:
            raise SIWCError("unsupported_runtime_configuration")
        super().__init__(model, config={})
        self.binding = binding

    def get_provider_name(self):
        return "openai-siwc"

    def requires_streaming(self):
        return True

    def supports_streaming(self):
        return True

    def supports_tools(self):
        return False

    def supports_vision(self):
        return False

    def supports_structured_output(self):
        return False

    def _convert_utcp_to_native(self, tool):
        raise SIWCError("unsupported_tools")

    def _convert_messages_for_api(self, messages):
        history = []
        for message in messages:
            item = message if isinstance(message, dict) else message.to_dict()
            role, content = item.get("role"), item.get("content")
            if isinstance(content, list) and content and all(
                isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
                for part in content
            ):
                content = "".join(part["text"] for part in content)
            if role == "system":
                role = "developer"
            # The first-run contract admits text only. Never silently drop tool or media history.
            if (role not in {"developer", "user", "assistant"} or not isinstance(content, str)
                    or item.get("tool_calls") or item.get("tool_call_id")):
                raise SIWCError("unsupported_input")
            history.append({"role": role, "content": content})
        if not history:
            raise SIWCError("input_required")
        return history

    async def astream(self, messages):
        if self.config.get("tools") or self.response_schema is not None:
            raise SIWCError("unsupported_tools_or_schema")
        payload = {"model": self.model, "input": self._convert_messages_for_api(messages), "store": False, "stream": True}
        service = get_siwc_service()
        try:
            async with service.http() as http:
                token, models = await service._catalog(http, self.binding.owner, self.binding.account)
                if self.model not in {m["slug"] for m in models}:
                    raise SIWCError("model_not_in_account_catalog")
                await service.confirm_dispatch(self.binding.owner, self.binding.account, token)
                async with http.stream("POST", RESOURCE + "/responses", json=payload,
                                       headers={"Authorization": "Bearer " + token, "Accept": "text/event-stream"}) as response:
                    request_id = response.headers.get("x-request-id")
                    if response.status_code != 200:
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            raw.extend(chunk[:max(0, 16384 - len(raw))])
                            if len(raw) >= 16384:
                                break
                        try:
                            code = json.loads(raw).get("error", {}).get("code")
                        except (ValueError, AttributeError):
                            code = None
                        raise SIWCError("responses_rejected", status=response.status_code, provider_code=code,
                                        request_id=request_id)
                    if response.headers.get("content-type", "").split(";", 1)[0].strip() != "text/event-stream":
                        raise SIWCError("invalid_responses_stream", request_id=request_id)
                    async with aclosing(self._events(response, request_id)) as events:
                        async for event in events:
                            yield event
        except httpx.HTTPError:
            raise SIWCError("responses_transport_unavailable") from None

    @staticmethod
    async def _events(response, request_id):
        data = []
        size = 0
        async for line in response.aiter_lines():
            if line:
                if line.startswith("data:"):
                    value = line[5:].removeprefix(" ")
                    size += len(value)
                    if size > 2_000_000:
                        raise SIWCError("invalid_responses_stream", request_id=request_id)
                    data.append(value)
                continue
            if not data:
                continue
            try:
                event = json.loads("\n".join(data))
                kind = event["type"]
            except (ValueError, KeyError, TypeError):
                raise SIWCError("invalid_responses_stream", request_id=request_id) from None
            data, size = [], 0
            if kind == "response.output_text.delta" or kind == "response.refusal.delta":
                if not isinstance(event.get("delta"), str):
                    raise SIWCError("invalid_responses_stream", request_id=request_id)
                yield {"type": "content", "content": event["delta"]}
            elif kind == "response.completed":
                complete = event.get("response")
                if isinstance(complete, dict) and complete.get("status", "completed") != "completed":
                    raise SIWCError("invalid_responses_stream", request_id=request_id)
                return
            elif kind == "response.incomplete":
                raise SIWCError("response_incomplete", request_id=request_id)
            elif kind in {"response.failed", "error"}:
                failure = event.get("response")
                error = failure.get("error") if isinstance(failure, dict) else event
                code = error.get("code") if isinstance(error, dict) else None
                raise SIWCError("response_failed", provider_code=code, request_id=request_id)
        raise SIWCError("response_stream_ended_before_completion", request_id=request_id)

    async def ainvoke(self, messages):
        async with aclosing(self.astream(messages)) as events:
            text = "".join([event["content"] async for event in events])
        return AIMessage(text)
