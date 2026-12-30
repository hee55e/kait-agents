"""Codex OAuth Responses WebSocket transport helpers.

This module is the provider-owned home for ChatGPT/Codex backend WebSocket
transport policy. Generic OpenAI Responses streaming code may call the
provider-agnostic hooks exposed by ``OpenAICodexOAuthProvider``; it must not own
Codex endpoint strings, env keys, or WebSocket request shaping. Post-payload
transport cutoffs preserve partial output but must not demote later requests
away from the WebSocket default.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any
from urllib.parse import urlparse, urlunparse

import websockets

from kait_os_main.core.common.observability import emit_execution_trace as default_emit_execution_trace

from ...utils import shared_verify_context
from . import prompt_continuity as continuity
from .persistent import CodexClock
# An in-place budget reload rebinds the exception in the encoder's globals.
# Look it up on that same module, never by name, attributes or error text.
from . import request_byte_budget
from .request_byte_budget import prepare_codex_websocket_wire_body
from .wire_images import WireImages

logger = logging.getLogger(__name__)

_CODEX_WEBSOCKET_MESSAGE_IDLE_TIMEOUT_SECONDS: float | None = None
_CODEX_WEBSOCKET_CONNECT_TIMEOUT_SECONDS = 5.0
_CODEX_WEBSOCKET_TERMINAL_CLOSE_TIMEOUT_SECONDS = 1.0

TraceFieldsFactory = Callable[[], dict[str, Any]]
EmitTrace = Callable[..., None]


def _provider_name(provider: Any) -> str:
    get_name = getattr(provider, "get_provider_name", None)
    if callable(get_name):
        try:
            name = get_name()
            if isinstance(name, str) and name.strip():
                return name.strip()
        except Exception:
            logger.debug("[OpenAI Codex WebSocket] Provider name hook failed", exc_info=True)
    return str(getattr(provider, "provider", None) or getattr(provider, "name", None) or provider.__class__.__name__).strip().lower()


def _resolve_provider_base_url(provider: Any) -> str | None:
    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    raw_base_url = (
        getattr(provider, "base_url", None)
        or getattr(provider, "_base_url", None)
        or (config.get("base_url") if isinstance(config, dict) else None)
        or nested_config.get("base_url")
        or getattr(getattr(provider, "client", None), "base_url", None)
        or getattr(provider, "DEFAULT_BASE_URL", None)
    )
    if raw_base_url is None:
        return None
    text = str(raw_base_url).strip()
    return text or None


def _coerce_positive_float(value: Any) -> float | None:
    try:
        parsed = float(str(value).replace(",", "").replace("_", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _is_truthy_config_value(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on", "websocket", "ws"}:
            return True
        if normalized in {"0", "false", "no", "off", "http", "sse"}:
            return False
    return None


def resolve_codex_websocket_message_idle_timeout_seconds(provider: Any) -> float | None:
    env_timeout = _coerce_positive_float(os.getenv("KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET_IDLE_TIMEOUT_SECONDS"))
    if env_timeout is not None:
        return env_timeout

    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    for source in (config, nested_config):
        if not isinstance(source, dict):
            continue
        for key in ("codex_websocket_message_idle_timeout_seconds", "codex_websocket_idle_timeout_seconds"):
            if key not in source:
                continue
            parsed = _coerce_positive_float(source.get(key))
            if parsed is not None:
                return parsed

    return _CODEX_WEBSOCKET_MESSAGE_IDLE_TIMEOUT_SECONDS


def resolve_codex_websocket_connect_timeout_seconds(provider: Any) -> float:
    env_timeout = _coerce_positive_float(os.getenv("KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET_CONNECT_TIMEOUT_SECONDS"))
    if env_timeout is not None:
        return env_timeout

    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    for source in (config, nested_config):
        if not isinstance(source, dict):
            continue
        for key in ("codex_websocket_connect_timeout_seconds", "codex_websocket_open_timeout_seconds"):
            if key not in source:
                continue
            parsed = _coerce_positive_float(source.get(key))
            if parsed is not None:
                return parsed

    return _CODEX_WEBSOCKET_CONNECT_TIMEOUT_SECONDS


def resolve_codex_websocket_terminal_close_timeout_seconds(provider: Any) -> float:
    env_timeout = _coerce_positive_float(os.getenv("KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET_TERMINAL_CLOSE_TIMEOUT_SECONDS"))
    if env_timeout is not None:
        return env_timeout

    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    for source in (config, nested_config):
        if not isinstance(source, dict):
            continue
        for key in ("codex_websocket_terminal_close_timeout_seconds", "codex_websocket_close_timeout_seconds"):
            if key not in source:
                continue
            parsed = _coerce_positive_float(source.get(key))
            if parsed is not None:
                return parsed

    return _CODEX_WEBSOCKET_TERMINAL_CLOSE_TIMEOUT_SECONDS


def should_use_codex_websocket_transport(provider: Any) -> bool:
    capability = getattr(provider, "use_codex_websocket_transport", None)
    if callable(capability):
        return bool(capability())

    raw = os.getenv("KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET")
    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    if raw is None:
        for source in (config, nested_config):
            if not isinstance(source, dict):
                continue
            for key in ("codex_websocket_transport", "use_codex_websocket_transport", "codex_transport"):
                if key in source:
                    raw = source.get(key)
                    break
            if raw is not None:
                break
    parsed = _is_truthy_config_value(raw)
    if parsed is False:
        return False
    # Codex OAuth defaults to WebSocket unless an operator/config explicitly opts out.
    # A post-payload WebSocket cutoff is current-response evidence only; it must not
    # become an admission circuit that demotes later requests to HTTP/SSE.
    return True


def build_codex_websocket_url(provider: Any) -> str:
    raw_base_url = (_resolve_provider_base_url(provider) or "https://chatgpt.com/backend-api/codex").strip()
    parsed = urlparse(raw_base_url if "://" in raw_base_url else f"https://{raw_base_url}")
    path = parsed.path.rstrip("/")
    if not path.endswith("/responses"):
        path = f"{path}/responses"
    scheme = "wss" if parsed.scheme != "http" else "ws"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


def build_codex_websocket_headers(provider: Any) -> tuple[dict[str, str], str | None]:
    headers: dict[str, str] = {}
    build_headers = getattr(provider, "_build_codex_headers", None)
    if callable(build_headers):
        try:
            for key, value in dict(build_headers()).items():
                if value is not None and str(value).strip():
                    headers[str(key)] = str(value)
        except Exception:
            logger.exception("[OpenAI Codex WebSocket] Failed to build provider Codex headers; continuing with minimal headers")

    token = getattr(provider, "bearer_token", None) or getattr(provider, "api_key", None)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    headers.setdefault("OpenAI-Beta", "responses_websockets=2026-02-06")
    if "responses_websockets=" not in headers.get("OpenAI-Beta", ""):
        headers["OpenAI-Beta"] = f"{headers['OpenAI-Beta']}, responses_websockets=2026-02-06"

    # websockets.connect has a dedicated user_agent_header parameter. Avoid
    # duplicate User-Agent values between default_headers and the library default.
    user_agent = headers.pop("User-Agent", None)
    headers.pop("Connection", None)
    return headers, user_agent


def build_codex_websocket_body(active_request_kwargs: dict[str, Any], provider: Any) -> dict[str, Any]:
    body: dict[str, Any] = {}
    # WebSocket mode uses a `response.create` event whose payload mirrors the
    # normal Responses create body, but transport-specific HTTP/SSE fields do not
    # belong on the socket payload.
    # extra_headers/extra_query/timeout은 SDK/HTTP transport 옵션이지 Responses
    # body 필드가 아니다. 본문에 실리면 서버가 "Unsupported parameter"로 거부한다.
    websocket_omitted_fields = {
        "stream",
        "stream_options",
        "background",
        "extra_body",
        "extra_headers",
        "extra_query",
        "timeout",
    }
    for key, value in active_request_kwargs.items():
        if key in websocket_omitted_fields:
            continue
        if value is not None:
            body[key] = value

    extra_body = active_request_kwargs.get("extra_body")
    if isinstance(extra_body, dict):
        for key, value in extra_body.items():
            if key in websocket_omitted_fields:
                continue
            if value is not None:
                body[key] = value

    body.setdefault("model", getattr(provider, "model", None))
    body.setdefault("instructions", "")
    body["type"] = "response.create"
    return body


def _abort_codex_websocket_connection(connection: Any) -> bool:
    candidates = [
        getattr(connection, "transport", None),
        getattr(getattr(connection, "protocol", None), "transport", None),
    ]
    for transport in candidates:
        abort = getattr(transport, "abort", None)
        if callable(abort):
            abort()
            return True
    return False


def _is_websockets_connection_closed(value: Any) -> bool:
    value_type = type(value)
    return (
        getattr(value_type, "__module__", "") == "websockets.exceptions"
        and getattr(value_type, "__name__", "").startswith("ConnectionClosed")
    )


def extract_codex_websocket_close_details(source: Any) -> tuple[int | str | None, str | None]:
    """Best-effort close diagnostics from a connection or raised close exception."""
    close_code = getattr(source, "close_code", None)
    close_reason = getattr(source, "close_reason", None)
    protocol = getattr(source, "protocol", None)
    if close_code is None:
        close_code = getattr(protocol, "close_code", None)
    if close_reason is None:
        close_reason = getattr(protocol, "close_reason", None)

    close_rcvd = (
        getattr(source, "close_rcvd", None)
        or getattr(protocol, "close_rcvd", None)
        or getattr(source, "rcvd", None)
    )
    close_sent = getattr(source, "close_sent", None) or getattr(source, "sent", None)
    for close_frame in (close_rcvd, close_sent):
        if close_frame is None:
            continue
        if close_code is None:
            close_code = getattr(close_frame, "code", None)
        if close_reason is None:
            close_reason = getattr(close_frame, "reason", None)

    if close_code is None and close_rcvd is None and close_sent is None and _is_websockets_connection_closed(source):
        # ConnectionClosedError(None, None) represents an abnormal close without
        # a received or sent close frame. Its deprecated ``code`` property reports
        # 1006; preserve that diagnostic without touching the deprecated surface.
        close_code = 1006

    normalized_reason = str(close_reason).strip() if close_reason is not None else None
    return close_code, normalized_reason or None


def _record_codex_websocket_close_context(state: Any, *sources: Any) -> tuple[int | str | None, str | None]:
    close_code: int | str | None = None
    close_reason: str | None = None
    for source in sources:
        if source is None:
            continue
        source_code, source_reason = extract_codex_websocket_close_details(source)
        if close_code is None and source_code is not None:
            close_code = source_code
        if close_reason is None and source_reason:
            close_reason = source_reason
        if close_code is not None and close_reason is not None:
            break

    context = getattr(state, "provider_transport_context", None)
    if not isinstance(context, dict):
        context = {}
        setattr(state, "provider_transport_context", context)
    context["codex_websocket_close_code"] = close_code
    context["codex_websocket_close_reason"] = close_reason
    if close_code == 1009:
        # A size rejection is not transient. Keep this decision on the request
        # state, never on the provider/config (and never assume HTTP accepts it).
        context["transport_retryable"] = False
        context["transport_failure_reason"] = "websocket_message_too_big"
    return close_code, close_reason


def format_codex_websocket_preterminal_close_message(
    *,
    close_code: int | str | None,
    close_reason: str | None,
) -> str:
    message = "codex websocket stream closed before response.completed"
    details: list[str] = []
    if close_code is not None:
        details.append(f"close_code={close_code}")
    if close_reason:
        details.append(f"close_reason={close_reason}")
    if details:
        return f"{message} ({', '.join(details)})"
    return message


class CodexResponsesWebSocketTransport:
    """Async event stream for the Codex OAuth Responses WebSocket transport."""

    active_transport = "codex_websocket"
    supports_local_admission = True

    def __init__(
        self,
        provider: Any,
        request_kwargs: dict[str, Any],
        stream_state: Any,
        *,
        session_id: str | None = None,
        emit_trace: EmitTrace | None = None,
        trace_fields_factory: TraceFieldsFactory | None = None,
    ) -> None:
        self.provider = provider
        self.request_kwargs = request_kwargs
        self.state = stream_state
        self.ws_url = build_codex_websocket_url(provider)
        self.headers, self.user_agent = build_codex_websocket_headers(provider)
        if session_id is not None:
            self.headers.pop("Session_id", None)
            self.headers["session-id"] = session_id
        self.body = build_codex_websocket_body(request_kwargs, provider)
        self._request_sources: list[Any] | None = None
        self._wire_images = WireImages(provider)
        self._observation: continuity.Observation | None = None
        self.message_idle_timeout_seconds = resolve_codex_websocket_message_idle_timeout_seconds(provider)
        self.connect_timeout_seconds = resolve_codex_websocket_connect_timeout_seconds(provider)
        self.terminal_close_timeout_seconds = resolve_codex_websocket_terminal_close_timeout_seconds(provider)
        self.terminal_event_observed = False
        self.terminal_event_type: str | None = None
        self._emit_trace = emit_trace or default_emit_execution_trace
        self._trace_fields_factory = trace_fields_factory
        self._connect_cm: Any = None
        self._conn: Any = None

    def bind_request_sources(self, messages: list[Any]) -> None:
        """Keep media provenance outside provider kwargs, logs and shared state."""
        self._request_sources = messages

    def _trace_fields(self) -> dict[str, Any]:
        if not callable(self._trace_fields_factory):
            return {}
        try:
            fields = self._trace_fields_factory()
        except Exception:
            logger.debug("[OpenAI Codex WebSocket] Trace fields factory failed", exc_info=True)
            return {}
        return dict(fields) if isinstance(fields, dict) else {}

    @staticmethod
    def supports_measurement() -> bool:
        # Check the actual bindings the worker thread would invoke. The old
        # encoder had the same wire_images argument but still published misses.
        for owner in (WireImages, prepare_codex_websocket_wire_body):
            try:
                flag = inspect.signature(owner).parameters.get('read_only')
            except (TypeError, ValueError):
                return False
            if flag is None or flag.kind != flag.KEYWORD_ONLY:
                return False
        return True

    def measure_first_request(self):
        """Only on a detached transport. No connection, lease, observation or cache publication."""
        from ...stream_admission import RequestSize

        if not self.supports_measurement():
            return None
        self._wire_images = WireImages(self.provider, read_only=True)
        try:
            _, receipt, _ = self._prepare_wire()
        except request_byte_budget.CodexRequestByteBudgetExceeded as refusal:
            receipt = refusal.receipt
        finally:
            self._wire_images.finish(False)
        return RequestSize(receipt['codex_websocket_request_bytes'], receipt['codex_websocket_request_byte_budget'])

    def _prepare_wire(self):
        body = self.body
        sources = self._request_sources
        clock = getattr(self.state, "client_clock", None)
        extra = self.request_kwargs.get("extra_body")
        # A validated clock-only continuation is the one stateless round
        # that keeps the exact input prefix. Never sample it as a new turn.
        original_input = (body.get("input") is self.request_kwargs.get("input")
                          and (extra is None or isinstance(extra, dict) and "input" not in extra))
        replay_sources = sources if original_input else None
        if isinstance(clock, CodexClock) and original_input:
            replay_sources = clock.media_sources(body.get("input"), sources)
        key = body.get("prompt_cache_key")
        inspect = bool(sources and key and self.headers.get("session-id") == key
                       and key == self.provider._resolve_conversation_cache_key())
        # An inherited clock media join alone is not a new loop receipt.
        if inspect and original_input and key == self.request_kwargs.get("prompt_cache_key"):
            self._wire_images.bind(
                self.provider, body, sources, account=self.headers.get("Chatgpt-Account-Id"),
                attempt=getattr(self.state, "request_attempt", None), clock=clock,
            )
        wire, receipt = prepare_codex_websocket_wire_body(
            body, source_messages=replay_sources, provider_config=getattr(self.provider, "config", None),
            wire_images=self._wire_images,
            **({'read_only': True} if getattr(self._wire_images, 'read_only', False) else {}),
        )
        receipt["codex_websocket_reused_image_encodes"] = self._wire_images.hits
        sample = None
        if inspect and not getattr(self._wire_images, 'read_only', False):
            try:
                from kait_os_main.tools.tool_context import get_tool_execution_context

                sample = continuity.inspect_wire(
                    wire, sources, key, adjacent=False,
                    account=self.headers.get("Chatgpt-Account-Id") or self.provider._resolve_account_id(),
                    principal=continuity.uuid_text((get_tool_execution_context() or {}).get("user_id")),
                    request_attempt=getattr(self.state, "request_attempt", 0) or 1,
                    clock=getattr(self.state, "client_clock", None),
                )
            except (ValueError, TypeError, AttributeError, RecursionError):
                logger.warning("[Codex WS] Continuity sample unavailable")
        return wire, receipt, sample

    def _finish_observation(self, event=None):
        self._wire_images.finish(continuity.completed_response(event))
        observation, self._observation = self._observation, None
        if observation is not None:
            try:
                observation.finish(self._emit_trace, self.provider, event)
            except (ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
                logger.warning("[Codex WS] Continuity trace unavailable")

    async def __aenter__(self) -> "CodexResponsesWebSocketTransport":
        try:
            return await self._open()
        except BaseException:
            # No __aexit__ on entry failure. A cancelled to_thread worker may
            # still be encoding; revoke its right to stage or publish anything.
            self._wire_images.finish(False)
            raise

    async def _open(self) -> "CodexResponsesWebSocketTransport":
        connect_started = time.perf_counter()
        context = getattr(self.state, "provider_transport_context", None)
        if not isinstance(context, dict):
            context = {}
            self.state.provider_transport_context = context
        try:
            # CPU-bound image encoding must not starve stream/event-loop readers.
            wire_body, preparation, sample = await asyncio.to_thread(self._prepare_wire)
        except request_byte_budget.CodexRequestByteBudgetExceeded as exc:
            context.update(exc.receipt)
            context["transport_retryable"] = False
            context["reason"] = context["transport_failure_reason"] = "request_byte_budget_exceeded"
            context["stream_cutoff_fault_domain"] = "local_request"
            context["stream_cutoff_kind"] = "request_byte_budget_exceeded"
            admission = getattr(self.state, "admission", None)
            if admission is not None and self._request_sources and self.state.request_attempt == 1:
                admission.refuse(exc, exc.receipt["codex_websocket_request_bytes"],
                                 exc.receipt["codex_websocket_request_byte_budget"])
            raise
        context.update(preparation)
        request_body_bytes = preparation["codex_websocket_request_bytes"]
        self._emit_trace(
            "provider.openai.responses_websocket.connect_started",
            **self._trace_fields(),
            provider=_provider_name(self.provider),
            model=getattr(self.provider, "model", None),
            ws_url=self.ws_url,
            connect_timeout_seconds=self.connect_timeout_seconds,
            input_items=len(self.request_kwargs.get("input") or []) if isinstance(self.request_kwargs.get("input"), list) else None,
            tool_count=len((self.request_kwargs.get("extra_body") or {}).get("tools") or self.request_kwargs.get("tools") or [])
            if isinstance(self.request_kwargs.get("extra_body"), dict) or isinstance(self.request_kwargs.get("tools"), list)
            else None,
            # Names and size only: never log prompt, media, or credential values.
            request_body_field_names=sorted(self.body),
            request_body_bytes=request_body_bytes,
            original_request_body_bytes=preparation["codex_websocket_original_request_bytes"],
            request_byte_budget=preparation["codex_websocket_request_byte_budget"],
            lossless_image_replacements=preparation["codex_websocket_lossless_image_replacements"],
            reused_image_encodes=preparation.get("codex_websocket_reused_image_encodes", 0),
            resized_image_replacements=preparation["codex_websocket_resized_image_replacements"],
            resized_jpeg_replacements=preparation["codex_websocket_resized_jpeg_replacements"],
            history_preview_replacements=preparation.get("codex_websocket_history_preview_replacements", 0),
            grouped_preview_replacements=preparation.get("codex_websocket_grouped_preview_replacements", 0),
            budget_long_edge=preparation.get("codex_websocket_budget_long_edge"),
            original_inline_image_bytes=preparation.get("codex_websocket_original_inline_image_bytes"),
            original_inline_audio_bytes=preparation.get("codex_websocket_original_inline_audio_bytes"),
            lossless_audio_replacements=preparation.get("codex_websocket_lossless_audio_replacements", 0),
            audio_preparation_errors=preparation.get("codex_websocket_audio_preparation_errors", 0),
            inline_audio_bytes=preparation.get("codex_websocket_inline_audio_bytes"),
            replay_image_references=preparation.get("codex_websocket_replay_image_references", 0),
            replay_audio_references=preparation.get("codex_websocket_replay_audio_references", 0),
            replay_bytes_saved=preparation.get("codex_websocket_replay_bytes_saved", 0),
            replay_source_users=preparation.get("codex_websocket_replay_source_users"),
            replay_wire_users=preparation.get("codex_websocket_replay_wire_users"),
            replay_synthetic_users=preparation.get("codex_websocket_replay_synthetic_users"),
            replay_video_samples=preparation.get("codex_websocket_replay_video_samples"),
            replay_verified_slots=preparation.get("codex_websocket_replay_verified_slots"),
        )
        connect_kwargs: dict[str, Any] = {
            "additional_headers": self.headers,
            "user_agent_header": self.user_agent,
            "open_timeout": self.connect_timeout_seconds,
            "ping_interval": 20,
            "ping_timeout": 20,
            "close_timeout": max(0.1, self.terminal_close_timeout_seconds),
            "max_size": 52_428_800,
            "max_queue": 2048,
        }
        if self.ws_url.startswith("wss://"):
            # websockets builds a fresh SSLContext (CA bundle load, ~1s sync) per
            # connection unless one is injected; wss-only because ws:// rejects ssl=.
            connect_kwargs["ssl"] = shared_verify_context()
        admission = getattr(self.state, "admission", None)
        if admission is not None:
            await admission.start()
        self._connect_cm = websockets.connect(self.ws_url, **connect_kwargs)
        try:
            self._conn = await self._connect_cm.__aenter__()
            await self._conn.send(wire_body)
            if sample is not None:
                self._observation = continuity.Observation(sample)
        except BaseException as exc:
            partial_connection = self._conn or getattr(self._connect_cm, "connection", None)
            if isinstance(exc, websockets.exceptions.ConnectionClosed):
                _record_codex_websocket_close_context(self.state, exc, partial_connection)
            try:
                _abort_codex_websocket_connection(partial_connection)
            except Exception:
                logger.debug(
                    "[OpenAI Codex WebSocket] Failed to abort connection after entry failure",
                    exc_info=True,
                )
            self._conn = None
            raise
        self._emit_trace(
            "provider.openai.responses_websocket.connect_returned",
            **self._trace_fields(),
            provider=_provider_name(self.provider),
            model=getattr(self.provider, "model", None),
            duration_ms=int((time.perf_counter() - connect_started) * 1000),
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._finish_observation()  # No terminal: a partial send, never a usage baseline.
        if self._connect_cm is None:
            return False
        close_started = time.perf_counter()
        preemptive_abort = False
        try:
            if self.terminal_event_observed:
                # The response is already complete once the terminal event has been
                # observed, and the Codex endpoint does not ack a graceful close
                # handshake, so waiting for one only adds terminal_close_timeout
                # of serial latency to every LLM iteration. Abort the transport
                # first so the library close below resolves locally; keep the
                # timeout as a guard for pathological hangs.
                preemptive_abort = _abort_codex_websocket_connection(self._conn)
                try:
                    result = await asyncio.wait_for(
                        self._connect_cm.__aexit__(exc_type, exc, tb),
                        timeout=self.terminal_close_timeout_seconds,
                    )
                except asyncio.TimeoutError:
                    raise
                except Exception:
                    # The transport was already aborted; a local close error on a
                    # completed response must not fail the turn.
                    logger.debug(
                        "[OpenAI Codex WebSocket] Local close error after preemptive abort",
                        exc_info=True,
                    )
                    result = False
            else:
                result = await self._connect_cm.__aexit__(exc_type, exc, tb)
            self._emit_trace(
                "provider.openai.responses_websocket.close_completed",
                **self._trace_fields(),
                provider=_provider_name(self.provider),
                model=getattr(self.provider, "model", None),
                response_id=getattr(self.state, "response_id", None),
                response_status=getattr(self.state, "response_status", None),
                terminal_event_observed=self.terminal_event_observed,
                terminal_event_type=self.terminal_event_type,
                preemptive_abort=preemptive_abort,
                duration_ms=int((time.perf_counter() - close_started) * 1000),
            )
            return bool(result)
        except asyncio.TimeoutError:
            aborted = _abort_codex_websocket_connection(self._conn)
            diagnostic_status = "info" if self.terminal_event_observed else "warning"
            self._emit_trace(
                "provider.openai.responses_websocket.close_timeout",
                **self._trace_fields(),
                status=diagnostic_status,
                provider=_provider_name(self.provider),
                model=getattr(self.provider, "model", None),
                response_id=getattr(self.state, "response_id", None),
                response_status=getattr(self.state, "response_status", None),
                terminal_event_observed=self.terminal_event_observed,
                terminal_event_type=self.terminal_event_type,
                terminal_close_timeout_seconds=self.terminal_close_timeout_seconds,
                transport_aborted=aborted,
                preemptive_abort=preemptive_abort,
                duration_ms=int((time.perf_counter() - close_started) * 1000),
            )
            log_fn = logger.info if self.terminal_event_observed else logger.warning
            log_fn(
                "[OpenAI Codex WebSocket] Timed out after %.3fs waiting for terminal close handshake; aborted=%s terminal_event_observed=%s terminal_event_type=%s",
                self.terminal_close_timeout_seconds,
                aborted,
                self.terminal_event_observed,
                self.terminal_event_type,
            )
            return False

    def __aiter__(self) -> AsyncGenerator[dict[str, Any], None]:
        return self._iterate()

    async def _iterate(self) -> AsyncGenerator[dict[str, Any], None]:
        if self._conn is None:
            raise ConnectionError("codex websocket stream was not opened")
        iterator = self._conn.__aiter__()
        while True:
            try:
                if self.message_idle_timeout_seconds is None:
                    raw_message = await iterator.__anext__()
                else:
                    raw_message = await asyncio.wait_for(
                        iterator.__anext__(),
                        timeout=self.message_idle_timeout_seconds,
                    )
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError as exc:
                timeout_label = f"{self.message_idle_timeout_seconds:g}s"
                raise ConnectionError(
                    "codex websocket stream idle timeout after "
                    f"{timeout_label} waiting for response event "
                    f"(response_id={getattr(self.state, 'response_id', None) or 'unknown'}, "
                    f"response_status={getattr(self.state, 'response_status', None) or 'unknown'})"
                ) from exc
            except websockets.exceptions.ConnectionClosed as exc:
                # ``async for`` may terminate by raising from ``__anext__`` rather
                # than by clean exhaustion. Normalize the same producer-owned
                # close fields before re-raising so downstream diagnostics and
                # continuation admission don't have to inspect provider_raw_error.
                _record_codex_websocket_close_context(self.state, exc, self._conn)
                raise
            if isinstance(raw_message, bytes):
                raw_text = raw_message.decode("utf-8", errors="replace")
            else:
                raw_text = str(raw_message)
            raw_text = raw_text.strip()
            if not raw_text:
                continue
            try:
                event = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise ConnectionError(f"codex websocket emitted invalid JSON event: {exc}") from exc
            if not isinstance(event, dict):
                continue
            raw_event_type = str(event.get("type") or "").strip()
            if raw_event_type == "codex.rate_limits" and self._observation is not None:
                self._observation.quota(event)
            is_terminal_response_event = raw_event_type in {
                "response.done",
                "response.completed",
                "response.failed",
                "response.incomplete",
            }
            if is_terminal_response_event:
                self.terminal_event_observed = True
                self.terminal_event_type = raw_event_type
                self._finish_observation(event)
                setattr(self.state, "terminal_event_observed", True)
                setattr(self.state, "terminal_event_type", raw_event_type)
            if raw_event_type == "response.done":
                event = dict(event)
                event["type"] = "response.completed"
            yield event
            if is_terminal_response_event:
                return
        if getattr(self.state, "final_response", None) is None:
            close_code, close_reason = _record_codex_websocket_close_context(self.state, self._conn)
            raise ConnectionError(
                format_codex_websocket_preterminal_close_message(
                    close_code=close_code,
                    close_reason=close_reason,
                )
            )


__all__ = [
    "CodexResponsesWebSocketTransport",
    "build_codex_websocket_body",
    "build_codex_websocket_headers",
    "build_codex_websocket_url",
    "resolve_codex_websocket_connect_timeout_seconds",
    "resolve_codex_websocket_message_idle_timeout_seconds",
    "resolve_codex_websocket_terminal_close_timeout_seconds",
    "should_use_codex_websocket_transport",
]
