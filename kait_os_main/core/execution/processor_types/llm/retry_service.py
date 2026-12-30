from __future__ import annotations

import asyncio
import copy
import logging
import math
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.backoff import compute_backoff_delay
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.error_taxonomy import classify_exception
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.common.session_compaction_llm_provenance import (
    has_runtime_owned_frozen_summary_llm_clone_provenance,
)
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError
from kait_os_main.core.runtime.service_ports import (
    get_provider_oauth_runtime_api,
    get_provider_oauth_service,
)


def get_oauth_account_selector():
    """Resolve the selector lazily so processor discovery cannot create an OAuth import cycle."""

    return get_provider_oauth_runtime_api().get_selector()


logger = logging.getLogger(__name__)

_TRANSPORT_RESET_MARKERS = (
    "econnreset",
    "connection reset",
    "server disconnected",
    "remoteprotocolerror",
    "broken pipe",
    "epipe",
    "stream closed",
)

# 타입명으로도 같은 판정을 받아야 하는 전송 계층 예외들. 메시지가 비어 있거나
# SDK가 문구를 일반화해도("Connection error.") 체인 안에 이 타입이 있으면
# 스트림이 잘린 것이다.
_TRANSPORT_RESET_TYPE_NAMES = frozenset(
    {
        "remoteprotocolerror",
        "readerror",
        "connecterror",
        "writeerror",
        "transporterror",
        "networkerror",
        "protocolerror",
        "connectionerror",
        "connectionreseterror",
        "connectionrefusederror",
        "connectionabortederror",
        "brokenpipeerror",
    }
)

_PROVIDER_OVERLOAD_CODES = frozenset({"server_is_overloaded"})

# Generic provider-side server faults. Deliberately NOT merged into the overload
# set: an overloaded provider is a capacity signal (back off and the queue
# drains), while these are "the request died inside the provider" and can clear
# on an immediate re-issue. Same budget/backoff machinery, different name and
# different classification, so receipts stay truthful.
#
# Measured 2026-07-29 on Codex OAuth (`gpt-5.6-sol`): in-band `error` events
# arrive with either `server_is_overloaded` (already handled) or `server_error`
# (previously unhandled, so it fell straight through to execution failure).
_PROVIDER_SERVER_ERROR_CODES = frozenset({"server_error"})

# Plain HTTP 5xx server faults. Same fault class as ``server_error`` above, only
# the wire shape differs: OpenAI-compatible providers (vLLM / AIEEV) put the
# integer status in ``code``, so ``_extract_provider_error_code`` returns "503"
# and can never match a semantic code set. Measured 2026-12-09 against
# ``deepseek-v4-1-flash-poc-1017``: a 503 fell through every retry branch and
# the turn ended with no retry and no fallback model configured anywhere.
# 529 stays out (overload, capacity signal) and so does 429 (rate limit).
_PROVIDER_SERVER_FAULT_STATUS_CODES = frozenset({500, 502, 503, 504})


@dataclass(slots=True)
class RetryResolution:
    action: str
    llm: Any
    model_name: str
    processor_config: dict[str, Any]
    delay_seconds: float = 0.0
    transition_reason: str | None = None
    details: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class _OAuthRefreshOutcomeAdapter:
    kind: str
    token: Any = None
    failure: Any = None


class OAuthTokenPreflightError(RuntimeError):
    """Raised before transport invocation when no current OAuth token is usable."""

    code = "oauth_token_preflight_unavailable"


class LLMRetryService:
    """Central retry ownership for model-call retries that must stay outside providers."""

    def __init__(self) -> None:
        self._fallback_retry_budget = 1
        self._oauth_retry_budget = 1

        self._oauth_failover_budget = 1
        self._transport_retry_budget = 1
        self._overload_retry_budget = 2
        self._server_error_retry_budget = 2

    @staticmethod
    @asynccontextmanager
    async def _processor_db_phase(processor_type: Any, purpose: str):
        db = getattr(processor_type, "db", None)
        if db is not None:
            yield db
            return
        unit_of_work = getattr(processor_type, "unit_of_work", None)
        if unit_of_work is None:
            yield None
            return
        async with unit_of_work.open(purpose) as phase_db:
            yield phase_db

    @staticmethod
    def _record_retry_decision(
        *,
        action: str,
        exc: Exception,
        provider: str,
        model_name: str,
        details: dict[str, Any] | None,
        retry_state: dict[str, int],
    ) -> None:
        classification = classify_exception(exc)
        error_category = classification.category.value
        if error_category == "unknown" and provider:
            error_category = "provider"
        extra = {
            "trace_event": "provider_retry_state_machine",
            "phase": "provider_retry_state_machine",
            "operation": action,
            "status": "warning",
            "provider": provider,
            "model_name": model_name,
            "error_category": error_category,
            "error_type": classification.error_type,
            "recoverable": classification.recoverable,
            "classification_code": classification.code,
            "retry_state": dict(retry_state or {}),
            "retry_details": dict(details or {}),
        }
        logger.warning(
            "[LLMRetryService] provider retry decision: action=%s provider=%s model=%s error_category=%s error_type=%s",
            action,
            provider,
            model_name,
            error_category,
            classification.error_type,
            extra=extra,
        )
        emit_execution_trace(
            "provider_retry_state_machine",
            status="warning",
            action=action,
            provider=provider,
            model_name=model_name,
            error_category=error_category,
            error_type=classification.error_type,
            recoverable=classification.recoverable,
            classification_code=classification.code,
            retry_state=dict(retry_state or {}),
            retry_details=dict(details or {}),
        )

    @staticmethod
    def _normalize_uuid(value: Any):
        from uuid import UUID

        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value)) if value else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _build_oauth_selection_context(
        cls,
        *,
        provider: str,
        processor_type: Any,
        processor_config: dict[str, Any],
    ) -> Any | None:
        auth_mode = processor_config.get("auth_mode") or processor_config.get("auth_method")
        raw_policy = processor_config.get("oauth_account_policy")
        profile_id = processor_config.get("oauth_selected_profile_id") or processor_config.get("oauth_profile_id")
        if not auth_mode or (not profile_id and not isinstance(raw_policy, dict)):
            return None
        user = getattr(processor_type, "user", None)
        user_id = cls._normalize_uuid(
            processor_config.get("runtime_user_id")
            or processor_config.get("user_id")
            or getattr(user, "user_id", None)
        )
        if user_id is None:
            return None
        return get_provider_oauth_runtime_api().build_selection_context(
            user_id=user_id,
            provider=provider,
            auth_mode=str(auth_mode),
            raw_policy=raw_policy,
            profile_id=str(profile_id) if profile_id else None,
            model=str(processor_config.get("model") or "") or None,
            invocation_id=str(
                processor_config.get("oauth_invocation_id")
                or processor_config.get("invocation_id")
                or processor_config.get("request_id")
                or ""
            ) or None,
            session_id=str(processor_config.get("oauth_session_id") or processor_config.get("session_id") or "") or None,
            continuation_id=str(
                processor_config.get("oauth_continuation_id")
                or processor_config.get("openai_previous_response_id")
                or processor_config.get("previous_response_id")
                or ""
            ) or None,
            websocket_id=str(
                processor_config.get("oauth_websocket_id")
                or processor_config.get("websocket_id")
                or ""
            ) or None,
            sticky_attempt_profile_id=str(
                processor_config.get("oauth_sticky_attempt_profile_id") or ""
            ) or None,
            sticky_expected_active_profile_id=str(
                processor_config.get("oauth_sticky_expected_active_profile_id") or ""
            ) or None,
        )

    @staticmethod
    def _is_oauth_auth_mode(processor_config: dict[str, Any]) -> bool:
        auth_mode = str(
            processor_config.get("auth_mode") or processor_config.get("auth_method") or ""
        ).strip().lower()
        return (
            auth_mode in {"oauth", "device_code"}
            or auth_mode.startswith("oauth_")
            or auth_mode.endswith("_oauth")
            or auth_mode.startswith("device_")
        )

    @staticmethod
    def _current_llm_oauth_token(llm: Any) -> str | None:
        """Read the credential frozen into the current provider instance."""

        provider_target = getattr(llm, "provider", None)
        for candidate in (provider_target, llm):
            if candidate is None or isinstance(candidate, str):
                continue
            for attribute in ("bearer_token", "api_key"):
                value = getattr(candidate, attribute, None)
                if isinstance(value, str) and value:
                    return value
            config = getattr(candidate, "config", None)
            if isinstance(config, dict):
                for key in ("bearer_token", "oauth_token"):
                    value = config.get(key)
                    if isinstance(value, str) and value:
                        return value
        return None

    @staticmethod
    def _oauth_token_is_expired(token_result: Any) -> bool:
        raw_expires_at = getattr(token_result, "expires_at", None)
        try:
            expires_at = int(raw_expires_at)
        except (TypeError, ValueError):
            return False
        if expires_at <= 0:
            return False
        # ProviderOAuthService uses epoch milliseconds. Accept epoch seconds
        # as well for compatible service-port implementations.
        if expires_at < 100_000_000_000:
            expires_at *= 1000
        return int(time.time() * 1000) >= expires_at

    async def resolve_oauth_call_preflight(
        self,
        *,
        llm: Any,
        model_name: str,
        provider: str,
        processor_type: Any,
        processor: Any,
        processor_config: dict[str, Any],
    ) -> RetryResolution | None:
        """Refresh an expiring token and replace a stale provider before I/O.

        Provider instances freeze their bearer token at construction time. This
        preflight asks the OAuth lifecycle owner for the current token on every
        model-call boundary; the lifecycle owner performs a network refresh only
        when its expiry buffer says one is due.
        """

        if not self._is_oauth_auth_mode(processor_config):
            return None
        user = getattr(processor_type, "user", None)
        user_id = getattr(user, "user_id", None)
        if user_id is None:
            return None
        frozen_access_token = self._current_llm_oauth_token(llm)
        if frozen_access_token is None:
            # Test doubles and non-standard OAuth wrappers may not own the
            # transport credential. Only replace providers whose frozen token
            # can be compared to the lifecycle owner's current token.
            return None

        auth_mode = processor_config.get("auth_mode") or processor_config.get("auth_method")
        profile_id = (
            processor_config.get("oauth_selected_profile_id")
            or processor_config.get("oauth_profile_id")
            or processor_config.get("oauth_profile")
        )
        token_result = get_provider_oauth_service().get_access_token_sync(
            provider,
            user_id,
            profile_id=profile_id,
            auth_mode=auth_mode,
        )
        access_token = getattr(token_result, "access_token", None)
        if not isinstance(access_token, str) or not access_token:
            raise OAuthTokenPreflightError(
                f"OAuth token for profile '{profile_id or 'default'}' is unavailable before provider call."
            )
        if self._oauth_token_is_expired(token_result):
            raise OAuthTokenPreflightError(
                f"OAuth token for profile '{profile_id or 'default'}' remained expired after call-time refresh."
            )
        if frozen_access_token == access_token:
            return None

        next_llm, next_model_name, next_config = await self._rebuild_llm(
            current_llm=llm,
            current_model_name=model_name,
            processor_type=processor_type,
            processor=processor,
            processor_config=processor_config,
            oauth_token=access_token,
        )
        logger.info(
            "[LLMRetryService] Rebuilt OAuth provider with current call-time token "
            "(provider=%s auth_mode=%s profile_id=%s)",
            provider,
            auth_mode,
            profile_id or "default",
        )
        return RetryResolution(
            action="oauth_call_time_token_sync",
            llm=next_llm,
            model_name=next_model_name,
            processor_config=next_config,
            details={
                "provider": provider,
                "profile_id": profile_id or "default",
                "token_rotated": True,
            },
        )

    @staticmethod
    def _is_safe_oauth_failover_failure(exc: Exception) -> bool:
        status_code = LLMRetryService._extract_status_code(exc)
        if status_code in {401, 403, 408, 409, 429} or (status_code is not None and status_code >= 500):
            return True
        if LLMRetryService._is_transport_reset(exc):
            return True
        return "timeout" in type(exc).__name__.lower()

    async def _resolve_oauth_account_failover(
        self,
        *,
        exc: Exception,
        emitted_any_event: bool,
        tool_side_effect_started: bool,
        llm: Any,
        model_name: str,
        provider: str,
        processor_type: Any,
        processor: Any,
        processor_config: dict[str, Any],
        state: dict[str, int],
    ) -> RetryResolution | None:
        if not self._is_oauth_auth_mode(processor_config):
            return None
        context = self._build_oauth_selection_context(
            provider=provider,
            processor_type=processor_type,
            processor_config=processor_config,
        )
        if context is None or context.effective_policy().strategy == "fixed":
            return None
        if self._extract_status_code(exc) in {401, 403} and state.get("oauth_refresh", 0) < self._oauth_retry_budget:
            return None
        if state.get("oauth_failover", 0) >= self._oauth_failover_budget:
            return None
        failed_profile_id = str(
            processor_config.get("oauth_selected_profile_id")
            or processor_config.get("oauth_profile_id")
            or ""
        ).strip()
        if not failed_profile_id:
            return None
        oauth_runtime_api = get_provider_oauth_runtime_api()
        if context.effective_policy().strategy == "sticky_failover":
            safe_to_failover = oauth_runtime_api.is_sticky_failover_failure(
                exc,
                model=model_name,
            )
        else:
            safe_to_failover = self._is_safe_oauth_failover_failure(exc)
        if not safe_to_failover or emitted_any_event or tool_side_effect_started or context.continuation_id or context.websocket_id:
            return None

        # Consume the bounded alternate-attempt budget before selector or rebuild
        # side effects. A failed alternate preparation must not admit another account.
        state["oauth_failover"] = state.get("oauth_failover", 0) + 1

        selection_error_type = oauth_runtime_api.get_selection_error_type()

        try:
            selected = get_oauth_account_selector().select_failover_sync(
                context,
                failed_profile_id=failed_profile_id,
                safe_to_failover=True,
                output_started=False,
                tool_side_effect_started=False,
            )
        except selection_error_type:
            return None

        clone = copy.copy(processor)
        next_config = dict(processor_config or {})
        next_config["oauth_profile_id"] = selected.profile_id
        next_config["oauth_selected_profile_id"] = selected.profile_id
        next_config["oauth_selected_profile_uuid"] = str(selected.oauth_profile_id)
        next_config["oauth_selected_account_audit"] = selected.as_audit_dict()
        sticky_expected_active_profile_id = getattr(
            selected,
            "sticky_expected_active_profile_id",
            None,
        )
        if sticky_expected_active_profile_id:
            next_config["oauth_sticky_attempt_profile_id"] = selected.profile_id
            next_config["oauth_sticky_expected_active_profile_id"] = (
                sticky_expected_active_profile_id
            )
            next_config["_oauth_sticky_retry_attempt"] = True
        next_config.pop("oauth_token", None)
        next_config.pop("bearer_token", None)
        next_config.pop("oauth_account_id", None)
        if selected.provider_account_id:
            next_config["oauth_selected_provider_account_id"] = selected.provider_account_id
        else:
            next_config.pop("oauth_selected_provider_account_id", None)
        clone.config = next_config
        async with self._processor_db_phase(processor_type, "processor.oauth_failover") as phase_db:
            if phase_db is not None:
                await oauth_runtime_api.record_failure_from_exception(
                    phase_db,
                    context.user_id,
                    provider,
                    context.auth_mode,
                    failed_profile_id,
                    exc,
                    model=model_name,
                )
                commit = getattr(phase_db, "commit", None)
                if callable(commit):
                    result = commit()
                    if hasattr(result, "__await__"):
                        await result
            next_llm, next_model_name, _streaming_enabled, prepared_config = (
                await processor_type.llm_handler.prepare_llm_instance(
                    clone,
                    db=phase_db,
                )
            )
        self._rebind_bound_tools(llm, next_llm)
        details = {
            "from_profile_id": failed_profile_id,
            "to_profile_id": selected.profile_id,
            "status_code": self._extract_status_code(exc),
            "safe_to_failover": True,
            "output_started": False,
            "tool_side_effect_started": False,
        }
        self._record_retry_decision(
            action="oauth_account_failover_retry",
            exc=exc,
            provider=provider,
            model_name=model_name,
            details=details,
            retry_state=state,
        )
        return RetryResolution(
            action="oauth_account_failover_retry",
            llm=next_llm,
            model_name=next_model_name,
            processor_config=prepared_config,
            transition_reason=RuntimeTransitionReason.OAUTH_ACCOUNT_FAILOVER_RETRY.value,
            details=details,
        )

    async def resolve_retry(
        self,
        *,
        exc: Exception,
        emitted_any_event: bool,
        llm: Any,
        model_name: str,
        provider: str,
        processor_type: Any,
        processor: Any,
        processor_config: dict[str, Any],
        state: dict[str, int],
        tool_side_effect_started: bool = False,
    ) -> RetryResolution | None:
        if emitted_any_event:
            return None

        status_code = self._extract_status_code(exc)
        if status_code in {401, 403} and self._is_oauth_auth_mode(processor_config):
            if state.get("oauth_refresh", 0) >= self._oauth_retry_budget:
                return None
            refresh_outcome = self._refresh_provider_oauth_token(
                provider=provider,
                processor_type=processor_type,
                processor_config=processor_config,
            )
            refresh_kind = str(getattr(refresh_outcome, "kind", "") or "")
            refresh_token_result = getattr(refresh_outcome, "token", None)
            refreshed = getattr(refresh_token_result, "access_token", None)
            if refresh_kind == "terminal_failure":
                state["oauth_refresh"] = state.get("oauth_refresh", 0) + 1
                return await self._resolve_oauth_account_failover(
                    exc=exc,
                    emitted_any_event=emitted_any_event,
                    tool_side_effect_started=tool_side_effect_started,
                    llm=llm,
                    model_name=model_name,
                    provider=provider,
                    processor_type=processor_type,
                    processor=processor,
                    processor_config=processor_config,
                    state=state,
                )
            if refresh_kind != "success" or not refreshed:
                return None
            state["oauth_refresh"] = state.get("oauth_refresh", 0) + 1
            next_llm, next_model_name, next_config = await self._rebuild_llm(
                current_llm=llm,
                current_model_name=model_name,
                processor_type=processor_type,
                processor=processor,
                processor_config=processor_config,
                oauth_token=str(refreshed),
            )
            details = {"provider": provider, "status_code": status_code}
            self._record_retry_decision(
                action="oauth_refresh_retry",
                exc=exc,
                provider=provider,
                model_name=model_name,
                details=details,
                retry_state=state,
            )
            return RetryResolution(
                action="oauth_refresh_retry",
                llm=next_llm,
                model_name=next_model_name,
                processor_config=next_config,
                transition_reason=RuntimeTransitionReason.OAUTH_REFRESH_RETRY.value,
                details=details,
            )

        if self._is_overload_failure(exc):
            provider_error_code = self._extract_provider_error_code(exc)
            fallback_model = str(processor_config.get("fallback_model") or "").strip() or None
            if (
                fallback_model
                and fallback_model != model_name
                and state.get("fallback_model", 0) < self._fallback_retry_budget
            ):
                state["fallback_model"] = state.get("fallback_model", 0) + 1
                next_llm, next_model_name, next_config = await self._rebuild_llm(
                    current_llm=llm,
                    current_model_name=model_name,
                    processor_type=processor_type,
                    processor=processor,
                    processor_config=processor_config,
                    override_model=fallback_model,
                )
                details = {"from_model": model_name, "to_model": fallback_model}
                if status_code is not None:
                    details["status_code"] = status_code
                if provider_error_code is not None:
                    details["provider_error_code"] = provider_error_code
                self._record_retry_decision(
                    action="fallback_model_retry",
                    exc=exc,
                    provider=provider,
                    model_name=model_name,
                    details=details,
                    retry_state=state,
                )
                return RetryResolution(
                    action="fallback_model_retry",
                    llm=next_llm,
                    model_name=next_model_name,
                    processor_config=next_config,
                    transition_reason=RuntimeTransitionReason.FALLBACK_MODEL_RETRY.value,
                    details=details,
                )

            return self.resolve_overload_retry(
                exc=exc,
                llm=llm,
                model_name=model_name,
                provider=provider,
                processor_config=processor_config,
                state=state,
            )

        server_error_resolution = self.resolve_server_error_retry(
            exc=exc,
            llm=llm,
            model_name=model_name,
            provider=provider,
            processor_config=processor_config,
            state=state,
        )
        if server_error_resolution is not None:
            return server_error_resolution

        if self._is_transport_reset(exc):
            if state.get("transport_reset", 0) >= self._transport_retry_budget:
                return None
            state["transport_reset"] = state.get("transport_reset", 0) + 1
            next_llm, next_model_name, next_config = await self._rebuild_llm(
                current_llm=llm,
                current_model_name=model_name,
                processor_type=processor_type,
                processor=processor,
                processor_config=processor_config,
            )
            details = {"error": type(exc).__name__}
            details["processor_termination"] = build_processor_termination_payload(
                ProcessorTerminationClass.PROVIDER_TRANSPORT_RESET_PRE_OUTPUT,
                details=details,
            )
            self._record_retry_decision(
                action="transport_reset_retry",
                exc=exc,
                provider=provider,
                model_name=model_name,
                details=details,
                retry_state=state,
            )
            return RetryResolution(
                action="transport_reset_retry",
                llm=next_llm,
                model_name=next_model_name,
                processor_config=next_config,
                transition_reason=RuntimeTransitionReason.TRANSPORT_RESET_RETRY.value,
                details=details,
            )

        return None

    async def maybe_sleep(self, resolution: RetryResolution) -> None:
        if resolution.delay_seconds > 0:
            await asyncio.sleep(resolution.delay_seconds)


    def _resolve_coded_provider_retry(
        self,
        *,
        exc: Exception,
        llm: Any,
        model_name: str,
        provider: str,
        processor_config: dict[str, Any],
        state: dict[str, int],
        state_key: str,
        action: str,
        transition_reason: str,
        default_budget: int,
        max_retries: int | None = None,
        extra_details: dict[str, Any] | None = None,
    ) -> RetryResolution | None:
        """Shared budget/backoff/receipt machinery for coded provider faults.

        Each fault class keeps its own name, transition reason, and budget slot
        so a receipt says which fault was retried; only the mechanics are shared.
        """
        retry_budget = default_budget
        if isinstance(max_retries, int):
            retry_budget = min(retry_budget, max(max_retries, 0))
        if state.get(state_key, 0) >= retry_budget:
            return None

        state[state_key] = state.get(state_key, 0) + 1
        delay_seconds = self._retry_after_seconds(exc, attempt=state[state_key])
        details: dict[str, Any] = dict(extra_details) if isinstance(extra_details, dict) else {}
        details["delay_seconds"] = delay_seconds
        status_code = self._extract_status_code(exc)
        if status_code is not None:
            details["status_code"] = status_code
        provider_error_code = self._extract_provider_error_code(exc)
        if provider_error_code is not None:
            details["provider_error_code"] = provider_error_code
        self._record_retry_decision(
            action=action,
            exc=exc,
            provider=provider,
            model_name=model_name,
            details=details,
            retry_state=state,
        )
        return RetryResolution(
            action=action,
            llm=llm,
            model_name=model_name,
            processor_config=processor_config,
            delay_seconds=delay_seconds,
            transition_reason=transition_reason,
            details=details,
        )

    @staticmethod
    def _resolve_frozen_stream_retry_target(
        frozen_invocation: Any,
    ) -> tuple[Any, str, Any, Any, Any] | None:
        """Resolve a trusted frozen invocation exposing provider-owned retry hooks."""
        llm = getattr(frozen_invocation, "llm", None)
        if llm is None:
            return None
        provider_target = getattr(llm, "provider", None)
        if provider_target is None or isinstance(provider_target, str):
            provider_target = llm
        if not has_runtime_owned_frozen_summary_llm_clone_provenance(llm):
            return None
        if not has_runtime_owned_frozen_summary_llm_clone_provenance(provider_target):
            return None
        describe_retry = getattr(provider_target, "describe_frozen_stream_transport_retry", None)
        prepare_retry = getattr(provider_target, "prepare_frozen_stream_transport_retry", None)
        if not callable(describe_retry) or not callable(prepare_retry):
            return None
        model_name = str(getattr(frozen_invocation, "model_name", "") or getattr(llm, "model", "") or "")
        return llm, model_name, provider_target, describe_retry, prepare_retry

    def resolve_frozen_summary_semantic_retry(
        self,
        *,
        exc: Exception,
        frozen_invocation: Any,
        processor_config: dict[str, Any],
        state: dict[str, int],
        max_retries: int = 1,
    ) -> RetryResolution | None:
        """Retry one exact frozen summary after a missing anchor or thinking-only completion."""

        reason = str(getattr(exc, "reason", "") or "").strip()
        if reason == "llm_empty_output" and isinstance(exc, CompactionSummaryGenerationError):
            diagnostic = exc.as_diagnostic()
            thinking = diagnostic.get("summary_thinking_event_count")
            metadata = diagnostic.get("summary_metadata_event_count")
            if not (
                type(thinking) is int and thinking > 0
                and type(metadata) is int and metadata >= 0
                and diagnostic.get("summary_chunk_count") == 0
                and diagnostic.get("summary_stream_event_count") == thinking + metadata
            ):
                return None
        elif reason != "continuation_anchor_omitted":
            return None
        retry_budget = min(1, max(max_retries, 0)) if isinstance(max_retries, int) else 1
        if state.get("frozen_summary_semantic_retry", 0) >= retry_budget:
            return None
        llm = getattr(frozen_invocation, "llm", None)
        if llm is None or not has_runtime_owned_frozen_summary_llm_clone_provenance(llm):
            return None
        model_name = str(
            getattr(frozen_invocation, "model_name", "") or getattr(llm, "model", "") or ""
        )
        state["frozen_summary_semantic_retry"] = (
            state.get("frozen_summary_semantic_retry", 0) + 1
        )
        details = {
            "delay_seconds": 0.0,
            "summary_failure_reason": reason,
        }
        self._record_retry_decision(
            action="frozen_summary_semantic_retry",
            exc=exc,
            provider="summary",
            model_name=model_name,
            details=details,
            retry_state=state,
        )
        return RetryResolution(
            action="frozen_summary_semantic_retry",
            llm=llm,
            model_name=model_name,
            processor_config=processor_config,
            delay_seconds=0.0,
            details=details,
        )

    def resolve_frozen_stream_transport_retry(
        self,
        *,
        exc: Exception,
        frozen_invocation: Any,
        processor_config: dict[str, Any],
        state: dict[str, int],
        max_retries: int = 1,
    ) -> RetryResolution | None:
        """Delegate transport admission to the frozen provider and own the retry budget."""

        if str(getattr(exc, "reason", "") or "").strip() != "llm_stream_transport_cutoff":
            return None
        diagnostic_getter = getattr(exc, "as_diagnostic", None)
        diagnostic = diagnostic_getter() if callable(diagnostic_getter) else None
        if not isinstance(diagnostic, dict):
            return None
        retry_target = self._resolve_frozen_stream_retry_target(frozen_invocation)
        if retry_target is None:
            return None
        llm, model_name, _provider_target, describe_retry, prepare_retry = retry_target
        try:
            retry_contract = describe_retry(diagnostic)
        except Exception:
            logger.debug("Frozen provider retry admission hook failed closed", exc_info=True)
            return None
        if not isinstance(retry_contract, dict):
            return None
        public_provider = str(retry_contract.get("public_provider") or "").strip().lower()
        retry_details = retry_contract.get("details")
        if not public_provider or not isinstance(retry_details, dict):
            return None
        retry_budget = min(1, max(max_retries, 0)) if isinstance(max_retries, int) else 1
        if state.get("frozen_stream_transport_retry", 0) >= retry_budget:
            return None
        try:
            retry_prepared = prepare_retry()
        except Exception:
            logger.debug("Frozen provider retry preparation hook failed closed", exc_info=True)
            return None
        if retry_prepared is not True:
            return None

        return self._resolve_coded_provider_retry(
            exc=exc,
            llm=llm,
            model_name=model_name,
            provider=public_provider,
            processor_config=processor_config,
            state=state,
            state_key="frozen_stream_transport_retry",
            action="frozen_stream_transport_retry",
            transition_reason=RuntimeTransitionReason.TRANSPORT_RESET_RETRY.value,
            default_budget=1,
            max_retries=max_retries,
            extra_details=copy.deepcopy(retry_details),
        )

    def resolve_overload_retry(
        self,
        *,
        exc: Exception,
        llm: Any,
        model_name: str,
        provider: str,
        processor_config: dict[str, Any],
        state: dict[str, int],
        max_retries: int | None = None,
        required_provider_code: str | None = None,
    ) -> RetryResolution | None:
        if required_provider_code is not None:
            normalized_required_code = str(required_provider_code or "").strip().lower()
            if self._extract_provider_error_code(exc) != normalized_required_code:
                return None
        elif not self._is_overload_failure(exc):
            return None

        return self._resolve_coded_provider_retry(
            exc=exc,
            llm=llm,
            model_name=model_name,
            provider=provider,
            processor_config=processor_config,
            state=state,
            state_key="overload_retry",
            action="overloaded_retry",
            transition_reason=RuntimeTransitionReason.OVERLOADED_RETRY.value,
            default_budget=self._overload_retry_budget,
            max_retries=max_retries,
        )

    def resolve_server_error_retry(
        self,
        *,
        exc: Exception,
        llm: Any,
        model_name: str,
        provider: str,
        processor_config: dict[str, Any],
        state: dict[str, int],
        max_retries: int | None = None,
    ) -> RetryResolution | None:
        """Retry a generic provider-side server fault, separate from overload.

        Layer 5 already spends its own pre-payload budget on these; this is the
        second-tier budget for when the provider keeps failing across whole
        model calls.
        """
        if not self._is_retryable_server_failure(exc):
            return None

        return self._resolve_coded_provider_retry(
            exc=exc,
            llm=llm,
            model_name=model_name,
            provider=provider,
            processor_config=processor_config,
            state=state,
            state_key="server_error_retry",
            action="provider_server_error_retry",
            transition_reason=RuntimeTransitionReason.PROVIDER_SERVER_ERROR_RETRY.value,
            default_budget=self._server_error_retry_budget,
            max_retries=max_retries,
        )

    @staticmethod
    def _iter_exception_chain(exc: Exception):
        current: Exception | None = exc
        seen: set[int] = set()
        for _ in range(16):
            if current is None or id(current) in seen:
                return
            seen.add(id(current))
            yield current
            cause = getattr(current, "__cause__", None)
            context = getattr(current, "__context__", None)
            current = cause if isinstance(cause, Exception) else (
                context if isinstance(context, Exception) else None
            )

    @classmethod
    def _extract_status_code(cls, exc: Exception) -> int | None:
        for error in cls._iter_exception_chain(exc):
            for candidate in (
                getattr(error, "status_code", None),
                getattr(getattr(error, "response", None), "status_code", None),
                getattr(error, "status", None),
            ):
                if isinstance(candidate, int) and candidate > 0:
                    return candidate
        return None

    @classmethod
    def _extract_provider_error_code(cls, exc: Exception) -> str | None:
        for error in cls._iter_exception_chain(exc):
            for candidate in (
                getattr(error, "code", None),
                getattr(error, "error_code", None),
                getattr(error, "provider_error_code", None),
            ):
                normalized = str(candidate or "").strip().lower()
                if normalized:
                    return normalized
        return None

    @classmethod
    def _is_overload_failure(cls, exc: Exception) -> bool:
        return (
            cls._extract_status_code(exc) == 529
            or cls._extract_provider_error_code(exc) in _PROVIDER_OVERLOAD_CODES
        )

    @classmethod
    def _is_retryable_server_failure(cls, exc: Exception) -> bool:
        """Generic provider-side server fault, explicitly not an overload signal.

        Two wire shapes carry the same fault class and both must classify here:

        - semantic provider error codes (``server_error``) — the Codex OAuth
          in-band shape.
        - plain HTTP 5xx status codes — the OpenAI-compatible shape, where the
          provider reports the status itself and no semantic code exists.

        Status is checked as its own branch rather than folded into the code set
        so a numeric code string (``"503"``) is never mistaken for a semantic
        code, and so 529/429 keep their own classification.
        """
        if cls._is_overload_failure(exc):
            return False
        if cls._extract_provider_error_code(exc) in _PROVIDER_SERVER_ERROR_CODES:
            return True
        return cls._extract_status_code(exc) in _PROVIDER_SERVER_FAULT_STATUS_CODES

    @staticmethod
    def _retry_after_seconds(exc: Exception, *, attempt: int) -> float:
        retry_after = getattr(exc, "retry_after", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            parsed_retry_after = float(retry_after)
            if math.isfinite(parsed_retry_after):
                return parsed_retry_after
        headers = getattr(getattr(exc, "response", None), "headers", None)
        if headers is not None:
            raw = headers.get("retry-after") or headers.get("Retry-After")
            try:
                if raw is not None:
                    parsed = float(raw)
                    if math.isfinite(parsed) and parsed > 0:
                        return parsed
            except (TypeError, ValueError, OverflowError):
                pass
        return compute_backoff_delay(max(attempt - 1, 0), base_delay=1.0, factor=2.0, max_delay=8.0)

    @staticmethod
    def _is_transport_reset(exc: Exception) -> bool:
        # openai SDK는 스트림 중단을 APIConnectionError("Connection error.")로 감싸고
        # 실제 원인(h11/httpcore2/httpx2 RemoteProtocolError, "incomplete chunked read")은
        # __cause__ 체인에만 남긴다. 최상위 문자열만 보면 어떤 마커도 걸리지 않아
        # transport_reset_retry 분기가 실행되지 않는다 (2026-12-21 12:31Z 실행 3건 FAILED).
        # 상태 코드와 provider 코드는 이미 _iter_exception_chain을 돌고 있었다.
        for error in LLMRetryService._iter_exception_chain(exc):
            text = str(error).strip().lower()
            if not text:
                text = type(error).__name__.lower()
            if any(marker in text for marker in _TRANSPORT_RESET_MARKERS):
                return True
            if type(error).__name__.lower() in _TRANSPORT_RESET_TYPE_NAMES:
                return True
        return False

    @staticmethod
    def _refresh_provider_oauth_token(
        *,
        provider: str,
        processor_type: Any,
        processor_config: dict[str, Any],
    ) -> Any:
        user = getattr(processor_type, "user", None)
        user_id = getattr(user, "user_id", None)
        if user_id is None:
            return None

        auth_mode = processor_config.get("auth_mode") or processor_config.get("auth_method")
        profile_id = processor_config.get("oauth_profile_id") or processor_config.get("oauth_profile")
        oauth_service = get_provider_oauth_service()
        typed_refresh = getattr(oauth_service, "get_access_token_refresh_outcome_sync", None)
        if callable(typed_refresh):
            outcome = typed_refresh(
                provider,
                user_id,
                profile_id=profile_id,
                auth_mode=auth_mode,
            )
        else:
            token_result = oauth_service.get_access_token_sync(
                provider,
                user_id,
                force_refresh=True,
                profile_id=profile_id,
                auth_mode=auth_mode,
            )
            outcome = _OAuthRefreshOutcomeAdapter(
                kind=(
                    "success"
                    if token_result is not None and getattr(token_result, "access_token", None)
                    else "no_token"
                ),
                token=token_result,
            )
        if str(getattr(outcome, "kind", "") or "") != "success":
            logger.warning(
                "[LLMRetryService] OAuth refresh outcome=%s (provider=%s auth_mode=%s profile_id=%s)",
                getattr(outcome, "kind", None),
                provider,
                auth_mode,
                profile_id,
            )
        return outcome

    @staticmethod
    def _bound_tools_from_llm(llm: Any) -> list[Any] | None:
        """Read bound function tools from the live LLM instance.

        DirectLLM.bind_tools writes provider.config["tools"] while DirectLLM.config
        stays a separate dict. Read the provider config first and fall back to the
        wrapper config for plain test doubles.
        """
        candidates = (
            getattr(getattr(llm, "provider", None), "config", None),
            getattr(llm, "config", None),
        )
        for candidate in candidates:
            if isinstance(candidate, dict):
                maybe_tools = candidate.get("tools")
                if isinstance(maybe_tools, list) and maybe_tools:
                    return copy.deepcopy(maybe_tools)
        return None

    @classmethod
    def _rebind_bound_tools(cls, source_llm: Any, target_llm: Any) -> None:
        tools = cls._bound_tools_from_llm(source_llm)
        if tools and hasattr(target_llm, "bind_tools"):
            target_llm.bind_tools(tools)

    async def _rebuild_llm(
        self,
        *,
        current_llm: Any,
        current_model_name: str,
        processor_type: Any,
        processor: Any,
        processor_config: dict[str, Any],
        override_model: str | None = None,
        oauth_token: str | None = None,
    ) -> tuple[Any, str, dict[str, Any]]:
        clone = copy.copy(processor)
        clone_config = dict(getattr(processor, "config", None) or {})
        clone_config.update(dict(processor_config or {}))
        if override_model:
            clone_config["model"] = override_model
        if oauth_token:
            clone_config["oauth_token"] = oauth_token
            clone_config["bearer_token"] = oauth_token
        clone.config = clone_config

        async with self._processor_db_phase(processor_type, "processor.llm_retry_prepare") as phase_db:
            llm, next_model_name, _streaming_enabled, prepared_config = (
                await processor_type.llm_handler.prepare_llm_instance(
                    clone,
                    db=phase_db,
                )
            )

        self._rebind_bound_tools(current_llm, llm)

        response_schema = getattr(getattr(current_llm, "provider", None), "response_schema", None)
        if isinstance(response_schema, dict) and hasattr(llm, "set_response_schema"):
            llm.set_response_schema(copy.deepcopy(response_schema))

        if override_model and next_model_name != override_model:
            next_model_name = override_model
        elif not next_model_name:
            next_model_name = current_model_name
        return llm, next_model_name, prepared_config
