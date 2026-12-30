"""
OpenAI Codex OAuth Provider

ChatGPT OAuth access token으로 Codex backend-api를 호출하는 전용 transport.
기존 OpenAI Responses API 로직/포맷터는 재사용하고, 전송 계층만 Codex 경로에 맞춘다.
"""

from __future__ import annotations

import inspect
import logging
import os
import platform
import threading
import uuid
from typing import Any

from openai import AsyncOpenAI, DefaultAsyncHttpxClient, omit

from kait_os_main.core.common.error_payload import (
    normalize_websocket_close_receipt,
    resolve_websocket_close_code,
)
from kait_os_main.core.common.session_compaction_llm_provenance import (
    has_runtime_owned_frozen_summary_llm_clone_provenance,
)

from ...base import BaseLLMProvider, SemanticStablePrefixHint
from ...runtime_scope import resolve_runtime_scope_value
from ...utils import ClientPool, make_pool_key, shared_verify_context
from ..openai.modules import (
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    OpenAIProviderInvocationMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
)
from ..openai.persistent_reasoning import request_uses_persistent_reasoning
from . import persistent
from .responses_websocket import (
    CodexResponsesWebSocketTransport,
    build_codex_websocket_url,
    prepare_codex_websocket_wire_body,
    should_use_codex_websocket_transport,
)
from .wire_images import recursion_scope

logger = logging.getLogger(__name__)

# A watched file can change before its sibling. Validate the callable bound
# by the transport before the registry publishes this generation, not in a turn.
if hasattr(CodexResponsesWebSocketTransport, "bind_request_sources"):
    try:
        inspect.signature(prepare_codex_websocket_wire_body).bind(
            {}, source_messages=None, provider_config=None, wire_images=None,
        )
    except TypeError as exc:
        raise ImportError(f"Incompatible Codex WebSocket prepare_codex_websocket_wire_body: {exc}") from exc

_client_pool: ClientPool[AsyncOpenAI] = ClientPool("openai-codex-oauth")

_CODEX_FAST_MODE_MODELS = frozenset(
    {
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        # 6.3 Astra supports Fast mode (only Ultrafast is unsupported). Its Codex
        # credit multiplier is undocumented, so membership here grants the tier
        # request, not a stated multiplier.
        "gpt-6.3-astra",
        "gpt-6-astra",
        "gpt-5.6",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
        "gpt-5.5",
        "gpt-5.4",
    }
)

# 인증 identity(token+account)당 1회만 발급되는 Codex Session_id 캐시.
# Session_id는 client default_headers를 거쳐 pool_key에 들어가므로, per-call
# 휘발성 값이면 ClientPool이 영원히 미스나 LLM 호출마다 새 AsyncOpenAI
# (=SSL 컨텍스트 빌드 ~1s, 이벤트루프 동결)를 만들고 풀에 무한 적재된다.
_codex_session_ids: dict[str, str] = {}
_codex_session_ids_lock = threading.Lock()


class OpenAICodexOAuthProvider(
    OpenAIProviderConfigMixin,
    OpenAIProviderImageMixin,
    OpenAIProviderReasoningMixin,
    OpenAIProviderResponsesMixin,
    OpenAIProviderToolsMixin,
    OpenAIProviderInvocationMixin,
    BaseLLMProvider,
):
    """ChatGPT Codex OAuth transport provider."""

    DEFAULT_BASE_URL = "https://chatgpt.com/backend-api/codex"
    _CODEX_ORIGINATOR = "pi"

    def get_provider_name(self) -> str:
        override = getattr(self, "_provider_name_override", None)
        if isinstance(override, str) and override.strip():
            return override.strip()
        return "openai-codex-oauth"

    # The shared model manifest advertises video. This endpoint rejected the
    # tool itself (HTTP and WS, client and server); inline audio still works.
    video_read_block_reason = "video_read_unsupported_by_codex_oauth"

    # The Codex backend-api has no Files API route (files.create returns 404),
    # so the audio-understanding upload path cannot run here. Inline
    # input_audio is the only shape this transport sends, and it works.
    audio_upload_block_reason = "audio_upload_unsupported_by_codex_oauth"

    def supports_capability(self, capability: str) -> bool:
        if capability == "video_read" and self.video_read_block_reason:
            return False
        return super().supports_capability(capability)

    @staticmethod
    def restore_round_transport_policy(invocation, request):
        # Construction consumes the marker. Restore only the policy of this invocation.
        if invocation.get("disable_codex_websocket_for_request") is True:
            request["disable_codex_websocket_for_request"] = True

    def supports_stream_admission(self, messages: list[Any]) -> bool:
        # Only a local-only preparation path may defer the start of metering.
        return bool(self.audio_upload_block_reason and self.video_read_block_reason
                    and self._should_use_responses_api(messages)
                    and getattr(CodexResponsesWebSocketTransport, 'supports_local_admission', None) is True
                    and callable(getattr(self, '_local_response_adapter', None))
                    and self._local_response_adapter() is not None
                    and '_admission' in inspect.signature(self.astream).parameters)

    async def measure_stream_request(self, messages):
        """Run the same local encoder as the first stream round. Never open a transport."""
        import asyncio

        can_measure = getattr(CodexResponsesWebSocketTransport, 'supports_measurement', None)
        if (not self.supports_stream_admission(messages) or not should_use_codex_websocket_transport(self)
                or not callable(can_measure) or not can_measure()):
            return None
        prepare, rounds = self._local_response_adapter()
        args = prepare(self, messages, stream_default=True, log_prefix='[Local admission]')
        if args.get('disable_codex_websocket_for_request') is True:
            return None
        request, sources, video, clock = await rounds.prepare_initial_response_round(self, args, messages)
        if video or not sources:
            return None
        state = rounds.ResponsesStreamState(client_clock=clock, request_attempt=1)
        transport = self.create_responses_stream_transport(request, stream_state=state)
        if not isinstance(transport, CodexResponsesWebSocketTransport):
            return None
        transport.bind_request_sources(sources)
        return await asyncio.to_thread(transport.measure_first_request)

    def supports_responses_retrieve_recovery(self) -> bool:
        """Codex backend-api does not expose the public Responses retrieve contract."""
        return False

    def requires_streaming(self) -> bool:
        """ChatGPT Codex backend rejects non-stream Responses create calls."""
        return True

    def _resolve_codex_fast_mode_setting(self) -> bool | None:
        """Read the processor-scoped Codex Fast mode opt-in without coercion."""
        if not isinstance(self.config, dict):
            return None

        nested_config = self.config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}
        for source in (self.config, nested_config):
            if "codex_fast_mode" not in source:
                continue
            value = source.get("codex_fast_mode")
            if isinstance(value, bool):
                return value
            logger.warning(
                "[OpenAI Codex OAuth] Ignoring non-boolean codex_fast_mode=%r; "
                "Fast mode remains disabled",
                value,
            )
            return False
        return None

    def _resolve_service_tier(self) -> str | None:
        """Map the explicit OAuth Fast-mode toggle to the Codex wire tier.

        Public OpenAI API ``service_tier`` state is intentionally not inherited:
        an API-key processor that switches to OAuth must remain Standard until
        the OAuth-only toggle is explicitly enabled.
        """
        if self._resolve_codex_fast_mode_setting() is not True:
            return None

        normalized_model = self._normalize_model_identifier(self.model)
        if normalized_model not in _CODEX_FAST_MODE_MODELS:
            logger.warning(
                "[OpenAI Codex OAuth] Ignoring codex_fast_mode=true for unsupported model=%s; "
                "supported models=%s",
                self.model,
                sorted(_CODEX_FAST_MODE_MODELS),
            )
            return None
        return "priority"

    def _apply_responses_request_defaults(self, responses_kwargs: dict[str, Any]) -> None:
        """Make the OAuth toggle authoritative over any stale/request tier value."""
        responses_kwargs.pop("service_tier", None)
        super()._apply_responses_request_defaults(responses_kwargs)
        if request_uses_persistent_reasoning(responses_kwargs):
            responses_kwargs.pop("background", None)
            responses_kwargs.pop("background_options", None)

    persistent_turn_context = staticmethod(persistent.turn_context)

    def _resolve_previous_persistent_deadline(self, messages: Any) -> None:
        # A public Responses deadline is not a Codex session receipt.
        return None

    def _apply_persistent_reasoning_request_contract(
        self, responses_kwargs: dict[str, Any], *, suppress_tools: bool = False,
    ) -> None:
        configured = self.config.get("tool_choice")
        # A prefix-preserving summary clone blocks tool *selection* while keeping
        # the main request's tool list (including the clock namespace). Dropping
        # the clock here would change the tool list and break the cached prefix.
        prefix_preserving_block = (
            self.config.get("_kait_prefix_preserving_tool_block") is True
        )
        persistent.apply_request(
            responses_kwargs, model=self.model,
            suppress_tools=suppress_tools
            or (configured not in (None, "", "auto") and not prefix_preserving_block),
            keep_clock=prefix_preserving_block,
        )

    @staticmethod
    def create_client_clock(stream_kwargs: dict[str, Any], request: dict[str, Any]) -> persistent.CodexClock | None:
        if not request_uses_persistent_reasoning(stream_kwargs):
            return None
        deadline = stream_kwargs.get("_persistent_previous_deadline") or persistent.resolve_turn_deadline([])
        return persistent.CodexClock(deadline, request)

    @staticmethod
    def _parse_positive_int(value: Any) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            parsed = int(str(value).replace(",", "").replace("_", "").strip())
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def _resolve_transport_context_window_ceiling(self, processor_config: dict[str, Any]) -> int | None:
        """Resolve explicit Codex transport context-window ceiling, if configured.

        Default is intentionally unlimited/unknown so KAIT observes the provider's
        real prompt-overflow contract.  This hook only applies an operator- or
        processor-declared ceiling for this provider transport.
        """
        processor_config = processor_config if isinstance(processor_config, dict) else {}
        token_settings = processor_config.get("token_settings")
        if not isinstance(token_settings, dict):
            token_settings = {}
        llm_provider = processor_config.get("llm_provider")
        if not isinstance(llm_provider, dict):
            llm_provider = {}
        nested_provider_config = llm_provider.get("config")
        if not isinstance(nested_provider_config, dict):
            nested_provider_config = {}
        provider_config = self.config if isinstance(self.config, dict) else {}
        nested_self_config = provider_config.get("config")
        if not isinstance(nested_self_config, dict):
            nested_self_config = {}

        for source in (
            token_settings,
            processor_config,
            llm_provider,
            nested_provider_config,
            provider_config,
            nested_self_config,
        ):
            raw_value = source.get("codex_oauth_context_window") or source.get("chatgpt_codex_context_window")
            parsed = self._parse_positive_int(raw_value)
            if parsed is not None:
                return parsed

        return self._parse_positive_int(os.getenv("KAIT_OPENAI_CODEX_OAUTH_CONTEXT_WINDOW"))

    def resolve_provider_transport_prompt_budget_ceiling(
        self,
        *,
        processor_config: dict[str, Any],
        input_limit: int | None,
        prompt_budget: int | None,
        output_reserve: int | None,
        model_name: str,
        processor_name: str,
    ) -> tuple[int | None, int | None, dict[str, Any] | None]:
        transport_context_window = self._resolve_transport_context_window_ceiling(processor_config)
        if not isinstance(transport_context_window, int) or transport_context_window <= 0:
            return input_limit, prompt_budget, None

        reserve = output_reserve if isinstance(output_reserve, int) and output_reserve > 0 else 0
        effective_input_limit = (
            min(input_limit, transport_context_window)
            if isinstance(input_limit, int) and input_limit > 0
            else transport_context_window
        )
        effective_prompt_budget = (
            max(1, effective_input_limit - reserve)
            if reserve and reserve < effective_input_limit
            else effective_input_limit
        )
        if isinstance(prompt_budget, int) and prompt_budget > 0 and prompt_budget <= effective_prompt_budget:
            return input_limit, prompt_budget, None

        diagnostic = {
            "provider_transport": "chatgpt_codex_oauth_responses_compatible",
            "model": model_name,
            "processor_name": processor_name,
            "configured_input_limit": input_limit,
            "configured_prompt_budget": prompt_budget,
            "transport_context_window": transport_context_window,
            "output_reserve": reserve,
            "effective_input_limit": effective_input_limit,
            "effective_prompt_budget": effective_prompt_budget,
            "reason": "codex_oauth_context_window_preflight_ceiling",
        }
        return effective_input_limit, effective_prompt_budget, diagnostic

    def use_codex_websocket_transport(self) -> bool:
        """Prefer Codex Responses WebSocket transport for OAuth streams.

        Official Responses WebSocket mode is built for long-running, tool-call-heavy
        agentic workflows and is compatible with `store=false`. Keep explicit
        env/config opt-out for emergency rollback. A post-payload WebSocket
        cutoff is current-response evidence only: preserve partial output and
        report `stream_error`, but keep later requests on the WebSocket default
        unless an operator explicitly disables WebSocket transport.
        """
        raw = os.getenv("KAIT_OPENAI_CODEX_OAUTH_WEBSOCKET")
        if raw is None and isinstance(self.config, dict):
            nested = self.config.get("config") if isinstance(self.config.get("config"), dict) else {}
            for source in (self.config, nested):
                for key in ("codex_websocket_transport", "use_codex_websocket_transport"):
                    if key in source:
                        raw = source.get(key)
                        break
                if raw is not None:
                    break
        if isinstance(raw, bool):
            return raw
        if raw is not None:
            normalized = str(raw).strip().lower()
            if normalized in {"0", "false", "no", "off", "http", "sse"}:
                return False
            if normalized in {"1", "true", "yes", "on", "websocket", "ws"}:
                return True
        return True

    def supports_request_local_codex_websocket_override(self) -> bool:
        """Declare support for one-request HTTP/SSE fallback without global demotion."""
        return True

    def describe_frozen_stream_transport_retry(
        self,
        diagnostic: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Admit the exact frozen-summary WebSocket cutoff retry contract."""
        if not has_runtime_owned_frozen_summary_llm_clone_provenance(self):
            return None
        try:
            public_provider = str(self.get_provider_name() or "").strip().lower()
            provider_transport = str(
                self.resolve_responses_stream_transport_label(active_transport="codex_websocket") or ""
            ).strip().lower()
            if (
                public_provider not in {"openai", "openai-codex-oauth"}
                or provider_transport != "chatgpt_codex_oauth_responses_websocket"
                or self.use_codex_websocket_transport() is not True
                or self.requires_streaming() is not True
                or self.supports_responses_retrieve_recovery() is not False
                or self.supports_request_local_codex_websocket_override() is not True
                or not isinstance(self.config, dict)
                or self.config.get("disable_previous_response_id") is not True
            ):
                return None
        except Exception:
            return None

        close_code = resolve_websocket_close_code(diagnostic)
        if close_code is None:
            return None
        normalized = normalize_websocket_close_receipt(diagnostic)
        response_id = str(normalized.get("openai_response_id") or "").strip()
        emitted_payload_count = normalized.get("emitted_payload_count")
        if isinstance(emitted_payload_count, bool) or not isinstance(emitted_payload_count, int):
            return None
        if (
            str(normalized.get("provider") or "").strip().lower() != public_provider
            or str(normalized.get("provider_transport") or "").strip().lower() != provider_transport
            or not response_id
            or str(normalized.get("response_status") or "").strip().lower() != "in_progress"
            or normalized.get("terminal_event_observed") is not False
            or str(normalized.get("stream_cutoff_fault_domain") or "").strip().lower()
            != "provider_or_network_transport"
            or str(normalized.get("stream_cutoff_kind") or "").strip().lower()
            != "provider_stream_transport_closed"
            or close_code not in {1006, 1011}
            or str(normalized.get("same_response_recovery_result") or "").strip().lower()
            != "unsupported"
            or normalized.get("terminal_recovery_supported") is not False
            or str(normalized.get("terminal_recovery_skip_reason") or "").strip().lower()
            != "provider_transport_does_not_support_responses_retrieve"
            or normalized.get("partial_output_preserved") is not True
            or emitted_payload_count <= 0
            or normalized.get("safe_to_non_stream_recreate") is not False
        ):
            return None

        detail_keys = (
            "provider",
            "provider_transport",
            "openai_response_id",
            "response_status",
            "terminal_event_observed",
            "stream_cutoff_fault_domain",
            "stream_cutoff_kind",
            "codex_websocket_close_code",
            "codex_websocket_close_reason",
            "same_response_recovery_result",
            "terminal_recovery_supported",
            "terminal_recovery_skip_reason",
            "emitted_payload_count",
            "partial_output_preserved",
            "safe_to_non_stream_recreate",
            "retry_provenance",
        )
        details = {key: normalized.get(key) for key in detail_keys if normalized.get(key) is not None}
        details.update(
            {
                "frozen_retry_physical_provider": "openai-codex-oauth",
                "frozen_retry_public_provider": public_provider,
                "frozen_retry_transport": "chatgpt_codex_oauth_responses_compatible",
                "frozen_retry_websocket_enabled": False,
            }
        )
        return {
            "public_provider": public_provider,
            "details": details,
        }

    def prepare_frozen_stream_transport_retry(self) -> bool:
        """Switch only the trusted frozen summary clone to HTTP/SSE, or roll back."""
        if not has_runtime_owned_frozen_summary_llm_clone_provenance(self):
            return False
        if not isinstance(self.config, dict):
            return False
        original_config = self.config
        try:
            retry_config = dict(original_config)
            retry_config["codex_websocket_transport"] = False
            retry_config["use_codex_websocket_transport"] = False
            self.config = retry_config
            if self.use_codex_websocket_transport() is False:
                return True
        except Exception:
            logger.debug(
                "Frozen Codex summary clone rejected the HTTP retry transport override",
                exc_info=True,
            )
        try:
            self.config = original_config
        except Exception:
            logger.warning(
                "Failed to roll back frozen Codex summary clone transport config",
                exc_info=True,
            )
        return False

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        """A content-prefix hint is not a Codex conversation binding."""
        _ = hint

    def recursion_projection_scope(self, **identity):
        return recursion_scope(self, **identity)

    def _resolve_conversation_cache_key(self) -> str | None:
        """Use the graph's active principal/session only when the provider binding agrees."""
        if (
            self._semantic_stable_prefix_cache_opted_out()
            or self.config.get("codex_image_generation_only") is True
        ):
            return None
        from kait_os_main.tools.tool_context import get_tool_execution_context

        runtime = get_tool_execution_context()
        try:
            user_id = uuid.UUID(str(runtime.get("user_id")))
            session_id = uuid.UUID(str(runtime.get("session_id")))
            bound_user_id = uuid.UUID(str(resolve_runtime_scope_value(self.config, "runtime_user_id")))
            bound_session_id = uuid.UUID(str(resolve_runtime_scope_value(self.config, "runtime_session_id")))
        except ValueError:
            return None
        if not user_id.int or not session_id.int or (user_id, session_id) != (bound_user_id, bound_session_id):
            return None
        if str(self.client.base_url).rstrip("/") != self.DEFAULT_BASE_URL:
            return None
        # The WS transport can resolve an override independently of the pooled HTTP client.
        try:
            if build_codex_websocket_url(self) != "wss://chatgpt.com/backend-api/codex/responses":
                return None
        except ValueError:
            return None
        account_id = self.client.default_headers.get("Chatgpt-Account-Id")
        if not account_id or account_id != self._resolve_account_id():
            return None

        # No content, execution ID, or token: stable across turns, retries, and token refresh.
        scope = f"kait:codex:conversation:v1:{user_id}:{session_id}:{account_id}"
        return str(uuid.uuid5(uuid.NAMESPACE_URL, scope))

    def create_responses_stream_transport(
        self,
        request_kwargs: dict[str, Any],
        *,
        stream_state: Any,
        emit_trace: Any | None = None,
        trace_fields_factory: Any | None = None,
    ) -> CodexResponsesWebSocketTransport | None:
        """Return the provider-owned Responses WebSocket stream, or ``None`` for HTTP/SSE.

        The generic OpenAI stream loop owns event normalization and retry safety;
        this provider owns Codex WebSocket admission and request/connection
        mechanics.
        """
        transport_context = getattr(stream_state, "provider_transport_context", None)
        if not isinstance(transport_context, dict):
            transport_context = {}
            stream_state.provider_transport_context = transport_context
        request_local_http_sse = request_kwargs.pop(
            "disable_codex_websocket_for_request",
            None,
        ) is True
        if request_local_http_sse:
            transport_context["request_local_http_sse"] = True
        if transport_context.get("request_local_http_sse") is True:
            return None
        if not should_use_codex_websocket_transport(self):
            return None
        return CodexResponsesWebSocketTransport(
            self,
            request_kwargs,
            stream_state,
            session_id=(request_kwargs.get("extra_headers") or {}).get("session-id"),
            emit_trace=emit_trace,
            trace_fields_factory=trace_fields_factory,
        )

    def resolve_responses_stream_transport_label(self, *, active_transport: str | None = None) -> str:
        if active_transport == "codex_websocket":
            return "chatgpt_codex_oauth_responses_websocket"
        return "chatgpt_codex_oauth_responses_compatible"

    async def ainvoke(self, messages: list[Any]) -> Any:
        raise ValueError(
            "OpenAI Codex OAuth transport requires Responses streaming. "
            "Set streaming_enabled=True or use auth_mode='api_key' for non-stream invocations."
        )

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)

        access_token = self.bearer_token or api_key
        if not access_token:
            raise ValueError("OpenAI Codex OAuth access token is required")

        base_url = self._extract_base_url() or self.DEFAULT_BASE_URL
        if "api.openai.com" in base_url.lower():
            logger.warning(
                "[OpenAI Codex OAuth] base_url=%s 는 Codex OAuth와 호환되지 않아 %s 로 강제 전환합니다.",
                base_url,
                self.DEFAULT_BASE_URL,
            )
            base_url = self.DEFAULT_BASE_URL

        headers = self._build_codex_headers()

        # Codex backend는 previous_response_id 체인 최적화를 사용하지 않는다.
        self.config.setdefault("disable_previous_response_id", True)

        pool_key = make_pool_key(access_token, base_url, tuple(sorted(headers.items())))

        def create_client():
            logger.info("[OpenAI Codex OAuth] Using endpoint: %s", base_url)
            return AsyncOpenAI(
                api_key=access_token,
                base_url=base_url,
                default_headers=headers,
                # 공유 SSL 컨텍스트: cold construction의 CA 로드(~1s 동기) 제거
                http_client=DefaultAsyncHttpxClient(verify=shared_verify_context()),
            )

        self.client = _client_pool.get_or_create(pool_key, create_client)
        self._image_cache: dict[str, str] = {}
        self.formatter = self._init_formatter(
            "openai",
            provider_config=self.config,
            base_url=base_url,
            preserve_input_image_dimensions=self._preserves_supported_input_images(),
        )

    def _resolve_account_id(self) -> str | None:
        cfg = self.config if isinstance(self.config, dict) else {}
        nested = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}

        for key in ("oauth_account_id", "account_id", "chatgpt_account_id"):
            value = cfg.get(key) or nested.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        env_value = os.getenv("OPENAI_OAUTH_ACCOUNT_ID")
        if env_value and env_value.strip():
            return env_value.strip()
        return None

    def _resolve_codex_identity_value(
        self,
        keys: tuple[str, ...],
        env_key: str,
        default: str | None = None,
    ) -> str | None:
        cfg = self.config if isinstance(self.config, dict) else {}
        nested = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}

        for key in keys:
            value = cfg.get(key) or nested.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        env_value = os.getenv(env_key)
        if env_value and env_value.strip():
            return env_value.strip()
        return default

    @staticmethod
    def _default_codex_user_agent() -> str:
        system = platform.system() or "unknown"
        release = platform.release() or "unknown"
        machine = platform.machine() or "unknown"
        return f"pi ({system} {release}; {machine})"

    def _resolve_codex_session_id(self) -> str:
        """인증 identity당 프로세스 수명 동안 안정적인 Session_id를 반환한다.

        헤더가 pool_key 재료이므로 identity 안에서는 값이 흔들리면 안 된다
        (모듈 상단 _codex_session_ids 주석 참조).
        """
        identity = make_pool_key(
            self.bearer_token or self.api_key,
            self._resolve_account_id(),
        )
        with _codex_session_ids_lock:
            session_id = _codex_session_ids.get(identity)
            if session_id is None:
                session_id = str(uuid.uuid4())
                _codex_session_ids[identity] = session_id
            return session_id

    def _build_codex_headers(self) -> dict[str, str]:
        client_version = self._resolve_codex_identity_value(
            ("codex_client_version", "client_version"),
            "OPENAI_CODEX_CLIENT_VERSION",
        )
        originator = self._resolve_codex_identity_value(
            ("codex_originator", "originator"),
            "OPENAI_CODEX_ORIGINATOR",
            self._CODEX_ORIGINATOR,
        ) or self._CODEX_ORIGINATOR
        user_agent = self._resolve_codex_identity_value(
            ("codex_user_agent", "user_agent"),
            "OPENAI_CODEX_USER_AGENT",
            self._default_codex_user_agent(),
        ) or self._default_codex_user_agent()

        headers = {
            "Session_id": self._resolve_codex_session_id(),
            "Originator": originator,
            "User-Agent": user_agent,
            "Connection": "Keep-Alive",
        }
        if client_version:
            headers["Version"] = client_version

        account_id = self._resolve_account_id()
        if account_id:
            headers["Chatgpt-Account-Id"] = account_id

        return headers

    @staticmethod
    def _normalize_codex_input_items(input_items: Any) -> Any:
        """
        Codex backend compatibility:
        - system role is rejected on input items; developer must be used instead.
        """
        if not isinstance(input_items, list):
            return input_items

        normalized_items: list[Any] = []
        changed = False
        for item in input_items:
            if not isinstance(item, dict):
                normalized_items.append(item)
                continue

            role = item.get("role")
            if role != "system":
                normalized_items.append(item)
                continue

            normalized_item = dict(item)
            normalized_item["role"] = "developer"
            normalized_items.append(normalized_item)
            changed = True

        return normalized_items if changed else input_items

    def _force_responses_input_image_jpeg(self) -> bool:
        # Do not recompress an upstream model-input derivative or force smaller
        # dimensions on supported inline images. The WS byte budget remains
        # independently enforced at the send boundary.
        if self._preserves_supported_input_images():
            return False
        return super()._force_responses_input_image_jpeg()

    def _preserves_supported_input_images(self) -> bool:
        return self.model in {"gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra"}

    def _prepare_responses_kwargs(
        self,
        kwargs: dict[str, Any],
        *,
        allow_previous_response_id: bool = True,
    ) -> dict[str, Any]:
        """
        Codex backend-api 호환성 보정.
        - unsupported sampling/token-limit fields 제거
        - previous_response_id 최적화 비활성화
        - instructions 기본값 보장
        """
        responses_kwargs = super()._prepare_responses_kwargs(
            kwargs,
            allow_previous_response_id=False,
        )

        original_input = responses_kwargs.get("input")
        removed_keys: list[str] = []
        for key in (
            "previous_response_id",
            "prompt_cache_key",
            "prompt_cache_retention",
            "prompt_cache_options",
            "safety_identifier",
            "max_output_tokens",
            "max_completion_tokens",
            "max_tokens",
            "truncation",
            # Untrusted caller headers/query are discarded; the provider may
            # subsequently add its own wire-scoped affinity header.
            "extra_headers",
            "extra_query",
        ):
            if key in responses_kwargs:
                removed_keys.append(key)
                responses_kwargs.pop(key, None)

        # chatgpt.com/backend-api/codex는 Multi-agent(beta)를 지원하지 않는다.
        # 기능성(behavioral) 옵션은 조용히 제거하면 사용자가 단일-agent로 강등된
        # 사실을 모른 채 쓰게 되므로, 최적화 knobs(prompt cache 등)와 달리
        # 명확한 오류로 fail-fast한다.
        extra_body = responses_kwargs.get("extra_body")
        if isinstance(extra_body, dict) and "prompt_cache_key" in extra_body:
            extra_body = {key: value for key, value in extra_body.items() if key != "prompt_cache_key"}
            responses_kwargs["extra_body"] = extra_body
            removed_keys.append("extra_body.prompt_cache_key")
        if isinstance(extra_body, dict) and "multi_agent" in extra_body:
            raise ValueError(
                "Multi-agent(beta)는 ChatGPT Codex OAuth 백엔드에서 지원되지 않습니다. "
                "multi_agent 설정을 끄거나, 이 AI의 인증을 auth_mode='api_key'(공개 OpenAI API)로 "
                "전환한 뒤 사용하세요."
            )

        # Only dedicated image jobs opt into this boundary. A live canonical
        # counterfactual succeeded with reasoning OMITTED, while explicit
        # none/low/medium/high were inherited as unsupported image complexity.
        # Preserve agent reasoning and explicit image-tool complexity unchanged.
        if self.config.get("codex_image_generation_only") is True:
            image_tools = (
                extra_body.get("tools")
                if isinstance(extra_body, dict) and "tools" in extra_body
                else responses_kwargs.get("tools")
            )
            if not isinstance(image_tools, list) or not image_tools or any(
                not isinstance(tool, dict) or tool.get("type") != "image_generation"
                for tool in image_tools
            ):
                raise ValueError("codex_image_generation_only requires only image_generation tools")
            if responses_kwargs.pop("reasoning", None) is not None:
                removed_keys.append("reasoning(image_generation_only)")
            if isinstance(extra_body, dict) and "reasoning" in extra_body:
                extra_body = dict(extra_body)
                extra_body.pop("reasoning")
                responses_kwargs["extra_body"] = extra_body
                removed_keys.append("extra_body.reasoning(image_generation_only)")
        # 공용 OpenAI API의 GPT-5.6 pro mode는 Codex OAuth backend에서 거부된다.
        # 공개 API 계약은 보존하되, 선택된 transport의 최종 request boundary에서만
        # mode를 제거하고 effort/summary는 그대로 유지한다.
        reasoning = responses_kwargs.get("reasoning")
        if isinstance(reasoning, dict) and "mode" in reasoning:
            normalized_reasoning = dict(reasoning)
            removed_mode = normalized_reasoning.pop("mode", None)
            removed_keys.append("reasoning.mode")
            if normalized_reasoning:
                responses_kwargs["reasoning"] = normalized_reasoning
            else:
                responses_kwargs.pop("reasoning", None)
            logger.warning(
                "[OpenAI Codex OAuth] reasoning.mode=%s is unsupported by the Codex backend; "
                "dropping it. Use auth_mode='api_key' to retain Pro mode.",
                removed_mode,
            )

        # chatgpt.com/backend-api/codex는 공용 OpenAI Responses API보다 좁은 계약을 가진다.
        # 특히 sampling knobs는 모델 호환성 정리 이후에도 잔존할 수 있으므로 transport 경계에서 fail-close 한다.
        for unsupported_key in (
            "temperature",
            "top_p",
            "logprobs",
            "presence_penalty",
            "frequency_penalty",
        ):
            if unsupported_key in responses_kwargs:
                removed_keys.append(unsupported_key)
                responses_kwargs.pop(unsupported_key, None)

        # chatgpt.com/backend-api/codex는 store=false를 강제한다.
        responses_kwargs["store"] = False

        if "instructions" not in responses_kwargs:
            responses_kwargs["instructions"] = ""

        normalized_input = self._normalize_codex_input_items(original_input)
        normalized_system_to_developer = normalized_input is not original_input
        if normalized_system_to_developer:
            responses_kwargs["input"] = normalized_input

        conversation_key = self._resolve_conversation_cache_key()
        if conversation_key is not None:
            responses_kwargs["prompt_cache_key"] = conversation_key
            # Request-local override: the default header and pool remain unchanged.
            # The official ChatGPT client uses the hyphenated affinity header.
            responses_kwargs["extra_headers"] = {"Session_id": omit, "session-id": conversation_key}

        request_diagnostic = {
            "request_id": uuid.uuid4().hex[:12],
            "model": self.model,
            "base_url": str(getattr(self.client, "base_url", self.DEFAULT_BASE_URL)),
            "auth_mode": (self.config or {}).get("auth_mode") if isinstance(self.config, dict) else None,
            "message_count": len(kwargs.get("messages") or []) if isinstance(kwargs.get("messages"), list) else 0,
            "input_count": len(responses_kwargs.get("input")) if isinstance(responses_kwargs.get("input"), list) else None,
            "removed_keys": removed_keys,
            "normalized_system_to_developer": normalized_system_to_developer,
            "store": responses_kwargs.get("store"),
            "account_header_present": "Chatgpt-Account-Id" in self._build_codex_headers(),
            "disable_previous_response_id": bool((self.config or {}).get("disable_previous_response_id")) if isinstance(self.config, dict) else False,
            "allow_previous_response_id_requested": bool(allow_previous_response_id),
        }
        logger.info("[OpenAI Codex OAuth] Per-request diagnostic: %s", request_diagnostic)

        return responses_kwargs
