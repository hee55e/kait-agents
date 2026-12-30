"""
Google Gemini CLI OAuth Provider (HTTP transport via cloudcode-pa).

OAuth 모드에서 google-genai SDK 대신 HTTP 기반 경로를 사용한다.
OpenClaw의 gemini-cli OAuth 흐름과 동일한 엔드포인트/헤더를 맞추기 위한 구현.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import random
import time
import uuid
from typing import Any, AsyncGenerator

import httpx

from kait_os_main.core.common.google_code_assist import (
    build_gemini_cli_headers,
    get_default_tier,
    is_vpc_sc_affected,
    poll_operation,
)
from kait_os_main.core.llm_direct.providers.antigravity.provider import AntigravityProvider
from kait_os_main.core.llm_direct.providers.common import (
    build_finish_reason_event,
    extract_google_finish_reason,
)
from kait_os_main.core.llm_direct.schema_dialects.gemini import convert_json_schema_to_gemini_schema
from kait_os_main.core.llm_direct.utils import (
    clamp_level_to_supported,
    normalize_thinking_effort,
    resolve_budget_from_effort,
)

_CODE_ASSIST_ENDPOINT = "https://cloudcode-pa.googleapis.com"
_GEMINI_TIER_FREE = "free-tier"
_GEMINI_TIER_LEGACY = "legacy-tier"
_GEMINI_TIER_STANDARD = "standard-tier"

logger = logging.getLogger(__name__)


class GoogleGeminiCliOAuthProvider(AntigravityProvider):
    """Gemini CLI OAuth 전용 HTTP 트랜스포트."""

    BASE_URLS = [
        "https://cloudcode-pa.googleapis.com",
    ]

    ANTIGRAVITY_SYSTEM_INSTRUCTION = ""
    CLAUDE_TOOL_SYSTEM_INSTRUCTION = ""
    MODEL_ALIASES: dict[str, str] = {}
    DEFAULT_PROJECT_ID = ""
    _DEBUG_STREAM_SAMPLE_LIMIT = 2
    _DEBUG_RAW_SAMPLE_LIMIT = 2

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)
        self._stream_debug_samples = 0
        self._stream_debug_raw_samples = 0
        self._last_request_at = 0.0

    def _get_effective_model(self) -> str:
        return self.model

    def _action_paths_for_base(self, base_url: str, stream: bool) -> list[str]:
        # cloudcode-pa only supports v1internal endpoints
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return [f"/v1internal:{action}"]

    async def _resolve_auth(self, db=None, user_id=None, force: bool = False):
        # Keep lightweight: use config/user env only, no connector registry.
        if not force and self._token:
            return

        config = self.config or {}
        nested_cfg = config.get("config") if isinstance(config, dict) else {}
        if not isinstance(nested_cfg, dict):
            nested_cfg = {}

        # Token (OAuth access token)
        self._token = (
            config.get("oauth_token")
            or config.get("bearer_token")
            or nested_cfg.get("oauth_token")
            or nested_cfg.get("bearer_token")
            or self.bearer_token
            or self.api_key
        )

        # Project ID is optional: use explicit config or stored OAuth profile if available.
        self._project_id = config.get("project_id") or nested_cfg.get("project_id")
        if not self._project_id and user_id:
            try:
                from kait_os_main.core.runtime.service_ports import get_provider_oauth_service

                provider_oauth_service = get_provider_oauth_service()
                provider_name = self.get_provider_name()
                auth_mode = config.get("auth_mode") or nested_cfg.get("auth_mode")

                profile_id = config.get("oauth_profile_id") or config.get("oauth_profile")
                token = provider_oauth_service.get_access_token_sync(
                    provider_name,
                    user_id,
                    profile_id=profile_id,
                    auth_mode=auth_mode,
                )
                if token and token.project_id:
                    self._project_id = token.project_id
                if token and token.access_token and not self._token:
                    self._token = token.access_token
            except Exception as exc:
                logger.debug(
                    "[GeminiCLI OAuth] Failed to load OAuth token/project from profile. user_id=%s: %s",
                    user_id,
                    exc,
                )

        if not self._project_id:
            self._project_id = (
                os.getenv("GOOGLE_GEMINI_CLI_OAUTH_PROJECT_ID")
                or os.getenv("GOOGLE_CLOUD_PROJECT")
                or os.getenv("GOOGLE_CLOUD_PROJECT_ID")
            )

        # Final attempt: discover project_id using OAuth token (OpenClaw 방식)
        if not self._project_id and self._token:
            try:
                self._project_id = await self._discover_project_id(self._token)
            except Exception as exc:
                logger.debug("[GeminiCLI OAuth] Failed to discover project_id from token: %s", exc)
                self._project_id = self._project_id or ""

        # Optional override base_url (debug/proxy)
        self._base_url = config.get("base_url") or nested_cfg.get("base_url") or self._base_url

        if not self._token:
            raise ValueError("OAuth access token is required for google-gemini-cli (oauth mode).")

        if not self._project_id:
            raise ValueError(
                "OAuth project_id not resolved. Reconnect OAuth or set GOOGLE_CLOUD_PROJECT/GOOGLE_CLOUD_PROJECT_ID."
            )

    def _get_headers(self) -> dict[str, str]:
        model = self._get_effective_model() or "unknown"
        return build_gemini_cli_headers(self._token, model=model)

    async def astream(self, messages: list[Any]) -> AsyncGenerator[Any, None]:
        await self._resolve_auth()

        payload = self._prepare_payload(messages)
        headers = self._get_headers()
        headers["Accept"] = "text/event-stream"

        last_error: Exception | None = None
        force_retry_auth = False
        effective_model = self._get_effective_model()
        base_candidates = self._candidate_base_urls()
        retryable_statuses = {429, 500, 502, 503, 504}
        max_retries = int(self.config.get("retry_count", 2)) if isinstance(self.config, dict) else 2
        emitted_payload_count = 0
        terminal_observed = False

        async with httpx.AsyncClient() as client:
            for base in base_candidates:
                actions = self._action_paths_for_base(base, stream=True)
                for action in actions:
                    url = f"{base}{action}"
                    for variant in self._payload_variants(payload, effective_model, base_url=base):
                        retry_attempt = 0
                        while True:
                            if isinstance(self.config, dict):
                                min_interval_ms = self.config.get("min_request_interval_ms")
                            else:
                                min_interval_ms = None
                            if isinstance(min_interval_ms, (int, float)) and min_interval_ms > 0:
                                elapsed = time.monotonic() - self._last_request_at if self._last_request_at else None
                                if elapsed is not None and elapsed < (min_interval_ms / 1000.0):
                                    sleep_for = (min_interval_ms / 1000.0) - elapsed
                                    logger.debug(
                                        "[GeminiCLI OAuth] Throttling: sleep %.2fs to respect min_request_interval_ms=%s",
                                        sleep_for,
                                        min_interval_ms,
                                    )
                                    await asyncio.sleep(sleep_for)
                            self._last_request_at = time.monotonic()
                            try:
                                async with client.stream("POST", url, headers=headers, json=variant, timeout=180.0) as stream:
                                    if stream.status_code in (401, 403) and not force_retry_auth:
                                        await self._resolve_auth(force=True)
                                        headers = self._get_headers()
                                        headers["Accept"] = "text/event-stream"
                                        force_retry_auth = True
                                        await stream.aread()
                                        continue

                                    if stream.status_code in retryable_statuses:
                                        err_text = await stream.aread()
                                        err_body = err_text.decode("utf-8", errors="replace")
                                        retry_after = stream.headers.get("retry-after")
                                        delay = None
                                        if retry_after:
                                            try:
                                                delay = float(retry_after)
                                            except (TypeError, ValueError):
                                                delay = None
                                        if delay is None:
                                            base_delay = min(1.0 * (2**retry_attempt), 8.0)
                                            delay = base_delay + (base_delay * 0.2 * random.random())

                                        if retry_attempt < max_retries:
                                            logger.warning(
                                                "[GeminiCLI OAuth] Retryable stream error %s (attempt %d/%d). Sleeping %.2fs. body=%s",
                                                stream.status_code,
                                                retry_attempt + 1,
                                                max_retries,
                                                delay,
                                                err_body[:600],
                                            )
                                            retry_attempt += 1
                                            await asyncio.sleep(delay)
                                            continue

                                        last_error = Exception(
                                            f"Gemini CLI OAuth Stream Error {stream.status_code} at {url}: {err_body}"
                                        )
                                        break

                                    if stream.status_code != 200:
                                        err_text = await stream.aread()
                                        err_body = err_text.decode("utf-8", errors="replace")
                                        last_error = Exception(
                                            f"Gemini CLI OAuth Stream Error {stream.status_code} at {url}: {err_body}"
                                        )
                                        break

                                    self._base_url = base
                                    logger.debug(
                                        "[GeminiCLI OAuth] Stream opened: status=%s content-type=%s",
                                        stream.status_code,
                                        stream.headers.get("content-type"),
                                    )
                                    data_buffer: list[str] = []
                                    raw_buffer = ""
                                    pending_metadata: list[dict[str, Any]] = []
                                    done_observed = False
                                    decoder = codecs.getincrementaldecoder("utf-8")("strict")
                                    async for raw in stream.aiter_raw():
                                        if raw and self._stream_debug_raw_samples < self._DEBUG_RAW_SAMPLE_LIMIT:
                                            preview = raw[:1200]
                                            preview_text = preview.decode("utf-8", errors="replace")
                                            logger.debug(
                                                "[GeminiCLI OAuth] Raw chunk sample %d: %s",
                                                self._stream_debug_raw_samples + 1,
                                                preview_text,
                                            )
                                            self._stream_debug_raw_samples += 1

                                        if not raw:
                                            continue
                                        raw_buffer += decoder.decode(raw, final=False)

                                        while "\n" in raw_buffer:
                                            line, raw_buffer = raw_buffer.split("\n", 1)
                                            line = line.rstrip("\r")
                                            if not line:
                                                if not data_buffer:
                                                    continue
                                                chunk_raw = "\n".join(data_buffer).strip()
                                                data_buffer.clear()
                                                if not chunk_raw:
                                                    continue
                                                if self._stream_debug_samples < self._DEBUG_STREAM_SAMPLE_LIMIT:
                                                    logger.debug(
                                                        "[GeminiCLI OAuth] SSE chunk sample %d: %s",
                                                        self._stream_debug_samples + 1,
                                                        chunk_raw[:1200],
                                                    )
                                                    self._stream_debug_samples += 1
                                                if chunk_raw == "[DONE]":
                                                    done_observed = True
                                                    terminal_observed = True
                                                    break
                                                async for event in self._emit_stream_events(chunk_raw):
                                                    if self._is_terminal_metadata_event(event):
                                                        terminal_observed = True
                                                    if self._is_substantive_stream_event(event):
                                                        emitted_payload_count += 1
                                                        for buffered_event in pending_metadata:
                                                            yield buffered_event
                                                        pending_metadata.clear()
                                                        yield event
                                                    elif emitted_payload_count > 0 or terminal_observed:
                                                        yield event
                                                    else:
                                                        pending_metadata.append(event)
                                                continue

                                            if line.startswith("data:"):
                                                data_buffer.append(line[5:].lstrip())
                                                continue
                                            if line.startswith("event:") or line.startswith(":"):
                                                continue
                                            # Some gateways return raw JSON without SSE prefixes.
                                            data_buffer.append(line.strip())

                                        if done_observed:
                                            break

                                    # Flush remaining buffered chunk if stream ended without blank line.
                                    if not done_observed:
                                        raw_buffer += decoder.decode(b"", final=True)
                                        tail = raw_buffer.strip("\r")
                                        if tail:
                                            if tail.startswith("data:"):
                                                data_buffer.append(tail[5:].lstrip())
                                            elif tail.startswith("event:") or tail.startswith(":"):
                                                pass
                                            else:
                                                data_buffer.append(tail.strip())

                                    if data_buffer:
                                        chunk_raw = "\n".join(data_buffer).strip()
                                        data_buffer.clear()
                                        if chunk_raw:
                                            if self._stream_debug_samples < self._DEBUG_STREAM_SAMPLE_LIMIT:
                                                logger.debug(
                                                    "[GeminiCLI OAuth] SSE chunk sample %d: %s",
                                                    self._stream_debug_samples + 1,
                                                    chunk_raw[:1200],
                                                )
                                                self._stream_debug_samples += 1
                                            if chunk_raw != "[DONE]":
                                                async for event in self._emit_stream_events(chunk_raw):
                                                    if self._is_terminal_metadata_event(event):
                                                        terminal_observed = True
                                                    if self._is_substantive_stream_event(event):
                                                        emitted_payload_count += 1
                                                        for buffered_event in pending_metadata:
                                                            yield buffered_event
                                                        pending_metadata.clear()
                                                        yield event
                                                    elif emitted_payload_count > 0 or terminal_observed:
                                                        yield event
                                                    else:
                                                        pending_metadata.append(event)
                                            else:
                                                terminal_observed = True

                                    if terminal_observed:
                                        for buffered_event in pending_metadata:
                                            yield buffered_event
                                        return

                                    last_error = RuntimeError(
                                        "Gemini CLI OAuth stream closed before a terminal finish event"
                                    )
                                    if emitted_payload_count > 0:
                                        yield self._build_stream_error_event(
                                            last_error,
                                            emitted_payload_count=emitted_payload_count,
                                        )
                                        return
                                    break
                            except Exception as e:
                                last_error = e
                                if terminal_observed:
                                    return
                                if emitted_payload_count > 0:
                                    yield self._build_stream_error_event(
                                        e,
                                        emitted_payload_count=emitted_payload_count,
                                    )
                                    return
                                break
        raise last_error or Exception(f"Could not reach Gemini CLI OAuth streaming at {self._base_url}")

    async def _emit_stream_events(self, chunk_raw: str) -> AsyncGenerator[dict[str, Any], None]:
        chunk_data = json.loads(chunk_raw)

        payload = chunk_data
        if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
            payload = payload["result"]

        emitted = False
        async for event in self._iter_stream_events(payload):
            emitted = True
            yield event

        if not emitted:
            fallback_text = self._extract_text_fallback(chunk_data)
            if fallback_text:
                yield {"type": "content", "content": fallback_text}

    def _convert_utcp_to_native(self, tool: dict[str, Any]) -> Any:
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return None

        inputs = utcp_tool.get("inputs", {"type": "object", "properties": {}})
        if not isinstance(inputs, dict):
            inputs = {"type": "object", "properties": {}}
        defs = (
            (inputs or {}).get("$defs")
            or (inputs or {}).get("definitions")
            or utcp_tool.get("$defs")
            or utcp_tool.get("definitions")
            or {}
        )

        uppercase_types = True
        # Gemini CLI OAuth requires functionDeclaration parameters to be OBJECT.
        sanitized = convert_json_schema_to_gemini_schema(
            inputs,
            defs,
            uppercase_types=uppercase_types,
            keep_empty_object=True,
        )
        sanitized = self._ensure_claude_object_schema(sanitized, uppercase_types=uppercase_types)

        return {
            "name": utcp_tool.get("name"),
            "description": utcp_tool.get("description"),
            "parameters": sanitized,
        }

    async def _iter_stream_events(self, chunk_data: dict[str, Any]) -> AsyncGenerator[dict[str, Any], None]:
        """
        Cloud Code Assist(Gemini CLI) 스트림 파서.
        - thoughtSignature만으로 thinking으로 분류하지 않는다.
        - 명시적 thought/thinking/type=thinking일 때만 thinking 이벤트로 처리한다.
        """
        if not isinstance(chunk_data, dict):
            return

        payload = chunk_data.get("response", chunk_data)
        if not isinstance(payload, dict):
            return

        usage = payload.get("usageMetadata")
        if isinstance(usage, dict) and usage:
            yield {"type": "usage_metadata", "usage": usage}

        candidates = payload.get("candidates", [])
        for cand in candidates or []:
            content = cand.get("content", {}) if isinstance(cand, dict) else {}
            parts = content.get("parts", []) if isinstance(content, dict) else []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                part_type = part.get("type")
                is_thought = bool(part.get("thought"))
                if isinstance(part_type, str) and part_type.lower() in {"thought", "thinking"}:
                    is_thought = True

                if "text" in part:
                    text = part.get("text") or ""
                    if text:
                        if is_thought:
                            yield {"type": "thinking", "provider": "google", "content": text}
                        else:
                            yield {"type": "content", "content": text}

                if "inlineData" in part:
                    id_data = part.get("inlineData")
                    if isinstance(id_data, dict):
                        m_type = id_data.get("mimeType")
                        m_data = id_data.get("data")
                        if m_type and m_data:
                            prefix = "image" if m_type.startswith("image") else "file"
                            yield {
                                "type": prefix if prefix != "file" else "content",
                                "content": [{"type": "image_url", "image_url": {"url": f"data:{m_type};base64,{m_data}"}}]
                                if prefix == "image"
                                else f"[File: {m_type}]",
                            }

                if "functionCall" in part:
                    fc = part.get("functionCall") or {}
                    if isinstance(fc, dict):
                        tool_id = fc.get("id") or f"antigravity_{uuid.uuid4()}"
                        yield {
                            "type": "tool_call",
                            "id": tool_id,
                            "name": fc.get("name", ""),
                            "args": fc.get("args", {}) or {},
                        }

        finish_event = build_finish_reason_event(extract_google_finish_reason(payload))
        if finish_event is not None:
            yield finish_event

    def _extract_text_fallback(self, payload: dict[str, Any]) -> str | None:
        if not isinstance(payload, dict):
            return None
        for key in ("text", "content", "output", "delta", "message"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val
            if isinstance(val, dict):
                inner = val.get("text") or val.get("content") or val.get("message")
                if isinstance(inner, str) and inner.strip():
                    return inner

        response = payload.get("response")
        if isinstance(response, dict):
            for key in ("text", "content", "output", "delta", "message"):
                val = response.get(key)
                if isinstance(val, str) and val.strip():
                    return val
                if isinstance(val, dict):
                    inner = val.get("text") or val.get("content") or val.get("message")
                    if isinstance(inner, str) and inner.strip():
                        return inner

        result = payload.get("result")
        if isinstance(result, dict):
            for key in ("text", "content", "output", "delta", "message"):
                val = result.get(key)
                if isinstance(val, str) and val.strip():
                    return val
                if isinstance(val, dict):
                    inner = val.get("text") or val.get("content") or val.get("message")
                    if isinstance(inner, str) and inner.strip():
                        return inner

        return None

    def _prepare_payload(self, messages: list[Any]) -> dict[str, Any]:
        real_model = self._get_effective_model()

        contents = []
        system_instructions: list[dict[str, Any]] = []
        signature = self._get_thought_signature()

        non_system_messages = []
        for m in messages:
            role = self._get_attr_or_item(m, "role", "user")
            content = self._get_attr_or_item(m, "content", "")
            if role == "system":
                if content:
                    system_text = ""
                    if isinstance(content, str):
                        system_text = content
                    elif isinstance(content, list):
                        text_chunks = [
                            part.get("text", "")
                            for part in content
                            if isinstance(part, dict) and isinstance(part.get("text"), str)
                        ]
                        system_text = "\n".join(chunk for chunk in text_chunks if chunk).strip()
                    elif isinstance(content, dict) and isinstance(content.get("text"), str):
                        system_text = content.get("text", "")
                    else:
                        raise ValueError(
                            f"Unsupported system message content type: {type(content).__name__}. "
                            "Automatic string serialization is disabled."
                        )
                    if system_text:
                        system_instructions.append({"text": system_text})
                continue
            non_system_messages.append(m)

        processed_messages = []
        pending_tool_parts: list[dict[str, Any]] = []
        for m in non_system_messages:
            role = self._get_attr_or_item(m, "role", "user")
            content = self._get_attr_or_item(m, "content", "")

            parts = []
            is_tool_response = (role == "tool" or self._get_attr_or_item(m, "tool_call_id"))
            embedded_tool_ids: set[str] = set()
            embedded_tool_signatures: set[str] = set()

            if is_tool_response:
                tool_call_id = self._get_attr_or_item(m, "tool_call_id")
                response_payload = {"result": self._normalize_tool_response_payload(content)}
                fr_payload = {
                    "name": self._get_attr_or_item(m, "name", "")
                    or self._get_attr_or_item(m, "tool_name", "")
                    or "tool",
                    "response": response_payload,
                }
                if tool_call_id:
                    fr_payload["id"] = tool_call_id
                pending_tool_parts.append({"functionResponse": fr_payload})
                continue

            # flush batched tool responses before non-tool message
            if pending_tool_parts:
                processed_messages.append({"role": "user", "parts": pending_tool_parts})
                pending_tool_parts = []

            if not is_tool_response:
                embedded_tool_ids, embedded_tool_signatures = self._append_gemini_transport_content_parts(
                    parts=parts,
                    content=content,
                    default_signature=signature,
                )

            tool_calls = self._get_attr_or_item(m, "tool_calls")
            if tool_calls:
                for tc in tool_calls:
                    normalized = self._normalize_tool_call(tc)
                    if not normalized:
                        continue
                    normalized_id = normalized.get("id")
                    if isinstance(normalized_id, str) and normalized_id.strip() in embedded_tool_ids:
                        continue
                    if self._tool_call_signature(
                        normalized.get("name", ""),
                        normalized.get("args", {}) or {},
                    ) in embedded_tool_signatures:
                        continue
                    parts.append(
                        self._build_function_call_part(
                            name=normalized.get("name", ""),
                            args=normalized.get("args", {}) or {},
                            call_id=normalized_id,
                            thought_signature=signature,
                        )
                    )

            gemini_role = "model" if role in ["assistant", "model"] else "user"

            if parts:
                processed_messages.append({"role": gemini_role, "parts": parts})

        if pending_tool_parts:
            processed_messages.append({"role": "user", "parts": pending_tool_parts})

        contents = processed_messages

        nested_cfg = self.config.get("config") or {}
        gen_cfg = {
            "temperature": self.config.get("temperature", nested_cfg.get("temperature", 0.7)),
            "maxOutputTokens": self._resolve_max_tokens(real_model),
        }

        reasoning_config = self.config.get("reasoning") or nested_cfg.get("reasoning") or {}
        if not isinstance(reasoning_config, dict):
            reasoning_config = {}

        reasoning_effort = (
            self.config.get("reasoning_effort")
            or nested_cfg.get("reasoning_effort")
            or reasoning_config.get("effort")
        )
        raw_show_reasoning = self.config.get("show_reasoning", nested_cfg.get("show_reasoning"))
        if raw_show_reasoning is None:
            raw_show_reasoning = reasoning_config.get("show_reasoning")
        thinking_budget = self.config.get("thinking_budget")
        if thinking_budget is None:
            thinking_budget = nested_cfg.get("thinking_budget")

        model_lower = (real_model or "").lower()
        is_gemini3 = "gemini-3" in model_lower
        is_gemini25 = "gemini-2.5" in model_lower
        supports_thinking = self.supports_capability("thinking")
        known_model_capabilities = self._model_supports is not None
        inferred_thinking_capable = supports_thinking or (
            not known_model_capabilities and (is_gemini3 or is_gemini25 or "thinking" in model_lower)
        )
        show_reasoning = (
            raw_show_reasoning
            if isinstance(raw_show_reasoning, bool)
            else inferred_thinking_capable
        )
        normalized_effort = (
            normalize_thinking_effort(reasoning_effort, default="auto")
            if reasoning_effort is not None
            else None
        )

        if known_model_capabilities and not supports_thinking:
            if normalized_effort is not None or thinking_budget is not None:
                logger.warning(
                    "[Gemini CLI OAuth] Model '%s' does not support thinking; ignoring reasoning config",
                    real_model,
                )
        else:
            if is_gemini3 and normalized_effort:
                if normalized_effort in {"auto", "none"}:
                    budget = -1 if normalized_effort == "auto" else 0
                    gen_cfg["thinkingConfig"] = {
                        "thinkingBudget": budget,
                        "includeThoughts": bool(show_reasoning),
                    }
                else:
                    supported_levels = ("minimal", "low", "medium", "high") if "flash" in model_lower else ("low", "high")
                    level = clamp_level_to_supported(normalized_effort, supported_levels)
                    gen_cfg["thinkingConfig"] = {
                        "thinkingLevel": level,
                        "includeThoughts": bool(show_reasoning),
                    }
            elif is_gemini25 or thinking_budget is not None or "thinking" in model_lower or normalized_effort:
                if isinstance(thinking_budget, int):
                    budget = thinking_budget
                elif normalized_effort:
                    budget = resolve_budget_from_effort(
                        normalized_effort,
                        min_budget=0,
                        max_budget=32768,
                        dynamic_allowed=True,
                        zero_allowed=True,
                        default_effort="medium",
                    )
                else:
                    budget = 8192
                if "gemini-2.5-flash" in model_lower and budget > 24576:
                    budget = 24576
                gen_cfg["thinkingConfig"] = {
                    "thinkingBudget": budget,
                    "includeThoughts": bool(show_reasoning),
                }
                if isinstance(budget, int) and budget > 0 and gen_cfg.get("maxOutputTokens") is not None:
                    if gen_cfg["maxOutputTokens"] <= budget:
                        gen_cfg["maxOutputTokens"] = budget + 2048

        request_body = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }

        if system_instructions:
            system_text = "\n\n".join(
                s["text"] for s in system_instructions if isinstance(s, dict) and s.get("text")
            )
            if system_text:
                request_body["systemInstruction"] = {
                    "role": "user",
                    "parts": [{"text": system_text}],
                }

        if self.tools:
            tool_defs = [self._convert_utcp_to_native(t) for t in self.tools]
            request_body["tools"] = [{"functionDeclarations": tool_defs}]

        session_id = self.config.get("session_id")
        if session_id:
            request_body["sessionId"] = str(session_id)

        return request_body

    def _payload_variants(self, request_body: dict[str, Any], real_model: str, *, base_url: str) -> list[dict[str, Any]]:
        # cloudcode-pa expects wrapped payload (project/model/request)
        project_id = self._project_id or self.config.get("project_id")
        return [
            {
                "project": str(project_id),
                "model": real_model,
                "request": request_body,
                "requestType": "agent",
                "userAgent": "gemini-cli",
                "requestId": f"gemini-cli-{uuid.uuid4()}",
            }
        ]

    async def _discover_project_id(self, access_token: str) -> str:
        env_project = os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT_ID")
        headers = build_gemini_cli_headers(access_token, model="unknown")

        load_body: dict[str, Any] = {
            "cloudaicompanionProject": env_project,
            "metadata": {
                "ideType": "IDE_UNSPECIFIED",
                "platform": "PLATFORM_UNSPECIFIED",
                "pluginType": "GEMINI",
                "duetProject": env_project,
            },
        }

        data: dict[str, Any] = {}
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{_CODE_ASSIST_ENDPOINT}/v1internal:loadCodeAssist",
                headers=headers,
                json=load_body,
                timeout=30,
            )
            if not response.is_success:
                error_payload = None
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = None
                if is_vpc_sc_affected(error_payload):
                    data = {"currentTier": {"id": _GEMINI_TIER_STANDARD}}
                else:
                    raise RuntimeError(
                        f"loadCodeAssist failed: {response.status_code} {response.reason_phrase}"
                    )
            else:
                data = response.json()

        if isinstance(data.get("currentTier"), dict):
            project = data.get("cloudaicompanionProject")
            if isinstance(project, str) and project:
                return project
            if isinstance(project, dict) and project.get("id"):
                return str(project["id"])
            if env_project:
                return env_project
            raise RuntimeError(
                "This account requires GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID to be set."
            )

        tier = get_default_tier(data.get("allowedTiers"), legacy_tier_id=_GEMINI_TIER_LEGACY)
        tier_id = tier.get("id") or _GEMINI_TIER_FREE
        if tier_id != _GEMINI_TIER_FREE and not env_project:
            raise RuntimeError(
                "This account requires GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID to be set."
            )

        onboard_body: dict[str, Any] = {
            "tierId": tier_id,
            "metadata": {
                "ideType": "IDE_UNSPECIFIED",
                "platform": "PLATFORM_UNSPECIFIED",
                "pluginType": "GEMINI",
            },
        }
        if tier_id != _GEMINI_TIER_FREE and env_project:
            onboard_body["cloudaicompanionProject"] = env_project
            onboard_body["metadata"]["duetProject"] = env_project

        async with httpx.AsyncClient() as client:
            onboard_response = await client.post(
                f"{_CODE_ASSIST_ENDPOINT}/v1internal:onboardUser",
                headers=headers,
                json=onboard_body,
                timeout=30,
            )
            if not onboard_response.is_success:
                raise RuntimeError(
                    f"onboardUser failed: {onboard_response.status_code} {onboard_response.reason_phrase}"
                )
            lro = onboard_response.json()

        if not lro.get("done") and lro.get("name"):
            lro = await poll_operation(lro["name"], headers, endpoint=_CODE_ASSIST_ENDPOINT)

        project = lro.get("response", {}).get("cloudaicompanionProject", {})
        project_id = project.get("id") if isinstance(project, dict) else None
        if project_id:
            return str(project_id)
        if env_project:
            return env_project

        raise RuntimeError(
            "Could not discover or provision a Google Cloud project. Set GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID."
        )
