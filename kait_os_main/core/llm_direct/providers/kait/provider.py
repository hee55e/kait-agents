"""KAIT provider — llm_direct consumed through the KAIT Control Plane.

The gateway wire is the CP canonical shape (KAIT_CONTROL_PLANE
contracts, spec §16.7): one project credential serves every underlying
provider, and every call lands in the CP usage ledger / evidence plane.
Structurally this is llm_direct proxying itself: this provider → CP
gateway (policy/metering) → provider runner → llm_direct → provider.

Credential resolution order: explicit api_key → bearer/oauth token in
config → KAIT_API_KEY env (APIKeyManager convention) → device-flow
stored token (~/.kait/credentials.json; see oauth.py).
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, AsyncGenerator

import httpx

from kait_os_main.core.llm_direct.base import BaseLLMProvider
from kait_os_main.core.llm_direct.providers.kait.oauth import load_stored_token
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://localhost:8080"
GATEWAY_PATH = "/v1/gateway/chat/completions"


class KaitProvider(BaseLLMProvider):
    """Chat completion via the KAIT Control Plane gateway."""

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)
        self.base_url = (
            self.config.get("base_url")
            or os.getenv("KAIT_BASE_URL")
            or DEFAULT_BASE_URL
        ).rstrip("/")
        if not self.api_key:
            self.api_key = (
                self.bearer_token
                or os.getenv("KAIT_API_KEY")
                or load_stored_token()
            )
        # Test seam: contract tests inject an httpx.MockTransport here.
        self._transport = self.config.get("_transport")

    # --- BaseLLMProvider contract -------------------------------------

    def _convert_utcp_to_native(self, tool: dict[str, Any]) -> Any:
        utcp = self._normalize_tool_to_utcp(tool)
        if not utcp:
            return {}
        return {
            "name": utcp["name"],
            "description": utcp.get("description", ""),
            "input_schema": utcp.get("inputs") or {"type": "object"},
        }

    async def ainvoke(self, messages: list[Message]) -> Message:
        payload = self._build_payload(messages)
        data = await self._post(payload)
        return self._to_message(data)

    async def astream(self, messages: list[Message]) -> AsyncGenerator[dict[str, Any], None]:
        """The gateway is non-streaming (CP contract v1); emit the standard
        event sequence from the buffered response."""
        response = await self.ainvoke(messages)
        text = _text_of(response.content)
        if text:
            yield {"type": "content", "content": text}
        for tc in response.tool_calls or []:
            yield {"type": "tool_call", "id": tc.get("id"), "name": tc.get("name"), "args": tc.get("args")}
        usage = (response.metadata or {}).get("usage")
        if usage:
            yield {"type": "usage_metadata", "usage": usage}

    # --- wire mapping ---------------------------------------------------

    def _convert_messages_for_api(self, messages: list[Any]) -> Any:
        return [{"role": m.role, "content": _text_of(m.content)} for m in messages]

    def _build_payload(self, messages: list[Message]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._wire_model(),
            "messages": self._convert_messages_for_api(messages),
        }
        for key in ("max_tokens", "temperature", "reasoning_effort", "tool_choice"):
            if self.config.get(key) is not None:
                payload[key] = self.config[key]
        tools = [
            native
            for t in (self.config.get("tools") or [])
            if (native := self._convert_utcp_to_native(t))
        ]
        if tools:
            payload["tools"] = tools
        options = self._provider_options()
        if options:
            payload["provider_options"] = options
        return payload

    def _wire_model(self) -> str:
        """Catalog canonical name as-is, or the dynamic form
        kait/{upstream_provider}/{upstream_model} when Studio selected an
        upstream provider+model (spec §16.7 full-model-space promise)."""
        upstream = self.config.get("upstream") or {}
        provider = upstream.get("provider")
        model = upstream.get("model")
        if provider and model:
            return f"kait/{provider}/{model}"
        return self.model

    # Config keys the kait provider itself consumes (transport identity,
    # first-class wire fields, internal seams). Everything else is
    # provider-native configuration and passes through verbatim.
    _RESERVED_CONFIG_KEYS = frozenset({
        "base_url", "api_key", "bearer_token", "oauth_token", "auth_mode",
        "oauth_profile_id", "api_key_env",
        "max_tokens", "temperature", "reasoning_effort", "tool_choice",
        "tools", "allowed_tools", "system_prompt", "user_prompt",
        "upstream", "upstream_provider", "upstream_model", "provider", "model",
        "_transport",
    })

    def _provider_options(self) -> dict[str, Any]:
        """Provider-native options pass through verbatim — the KAIT
        provider never flattens the upstream parameter surface; llm_direct
        (behind the gateway) validates them.

        Two sources merge: every non-reserved flat config key (so Studio
        stores parameters exactly as it would for the upstream provider),
        then explicit upstream.options overrides."""
        options: dict[str, Any] = {
            k: v
            for k, v in self.config.items()
            if k not in self._RESERVED_CONFIG_KEYS and not k.startswith("__") and v is not None
        }
        upstream = self.config.get("upstream") or {}
        explicit = upstream.get("options") or {}
        if isinstance(explicit, dict):
            options.update(explicit)
        return options

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            raise RuntimeError(
                "kait provider has no credential — set KAIT_API_KEY, pass api_key, "
                "or run the device-flow connect (core.llm_direct.providers.kait.oauth.connect)"
            )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Idempotency-Key": f"kait-os-{uuid.uuid4().hex}",
        }
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180.0, connect=5.0), transport=self._transport
        ) as client:
            resp = await client.post(self.base_url + GATEWAY_PATH, json=payload, headers=headers)
        if resp.status_code != 200:
            code, message = _safe_error(resp)
            raise RuntimeError(f"kait gateway error [{code}]: {message}")
        return resp.json()

    def _to_message(self, data: dict[str, Any]) -> Message:
        tool_calls = [
            {"id": tc.get("id", ""), "name": tc.get("name", ""), "args": tc.get("arguments") or {}}
            for tc in (data.get("tool_calls") or [])
        ] or None
        usage = data.get("usage") or {}
        return Message(
            role="assistant",
            content=[{"type": "text", "text": data.get("content", "")}],
            tool_calls=tool_calls,
            metadata={
                "usage": {
                    "input_tokens": usage.get("input_tokens", 0),
                    "output_tokens": usage.get("output_tokens", 0),
                },
                "kait_request_id": data.get("request_id"),
                "kait_usage_event_id": data.get("usage_event_id"),
                "kait_provider_id": data.get("provider_id"),
            },
        )


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


def _safe_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        body = resp.json()
        return body.get("code", str(resp.status_code)), body.get("message", "gateway call failed")
    except Exception:  # noqa: BLE001 — non-JSON error body
        return str(resp.status_code), "gateway call failed"
