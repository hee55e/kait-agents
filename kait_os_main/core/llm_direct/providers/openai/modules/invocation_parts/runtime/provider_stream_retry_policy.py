"""Provider stream retry budgets before the visible-payload cliff.

SSOT for how many times a provider Responses stream may be recreated *before
any user-visible payload*, how long to wait between attempts, and the maximum
wall-clock window for the API retry loop. ``responses_stream`` owns error
classification and enforcement; ``core/common/backoff`` owns delay arithmetic.

The retry cliff is not negotiable here. These budgets apply only while
``has_emitted_payload`` is false; after visible output ``Transport_Reliability_SSOT.md``
§5.3 forbids blind recreate no matter how much budget is left.

Every budget resolves as provider config -> ``KAIT_LLM_*`` env -> default via
``provider_runtime_config``, so no call site carries a literal. Reason-specific
limits fall back to the legacy generic API limit override, preserving existing
provider configuration without retaining the former 10-recreation default.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kait_os_main.core.common.backoff import compute_backoff_delay

from .provider_runtime_config import (
    coerce_non_negative_int,
    coerce_positive_float,
    resolve_provider_setting,
)

# Retry attempts allowed before any user-visible payload. Provider overload is a
# capacity signal rather than a request-specific blip, so its budget stays tight;
# 3 is what the wall-clock window below actually admits. Measured 2026-07-30 on
# `gpt-5.6-sol` overload: one attempt costs 3.5-5.1s of provider time, so a
# 2-attempt budget was exhausted at ~9.2s elapsed with ~4.8s of the 15s window
# still unspent (`attempt_budget_exhausted=True`, `wall_clock_budget_exhausted=False`
# on every rejection that day). Raising this past 3 requires raising the window
# too, or the extra attempt is unreachable.
PROVIDER_API_OVERLOAD_RETRY_LIMIT_DEFAULT = 3
PROVIDER_API_SERVER_ERROR_RETRY_LIMIT_DEFAULT = 3
PROVIDER_API_OTHER_RETRY_LIMIT_DEFAULT = 1
# Backward-compatible alias for callers that mean the generic/other bucket.
PROVIDER_API_RETRY_LIMIT_DEFAULT = PROVIDER_API_OTHER_RETRY_LIMIT_DEFAULT
WEBSOCKET_TRANSPORT_RETRY_LIMIT_DEFAULT = 5
HTTP_SSE_TRANSPORT_RETRY_LIMIT_DEFAULT = 1

# Backoff and total elapsed window between provider API-error retries.
API_RETRY_BASE_DELAY_SECONDS_DEFAULT = 0.5
API_RETRY_MAX_DELAY_SECONDS_DEFAULT = 8.0
API_RETRY_WALL_CLOCK_SECONDS_DEFAULT = 15.0
API_RETRY_BACKOFF_FACTOR = 2.0
API_RETRY_JITTER = 0.2
# Width of the random window the first (otherwise immediate) retry spreads over.
# Small enough to keep that retry effectively immediate, wide enough that streams
# which failed in the same instant do not re-enter the provider in lockstep.
API_RETRY_FIRST_ATTEMPT_JITTER_SECONDS_DEFAULT = 0.3

_RETRY_CONFIG_SECTIONS = ("retry",)
_PROVIDER_API_RETRY_REASON_CONFIG: dict[str, tuple[tuple[str, ...], tuple[str, ...], int]] = {
    "overload": (
        (
            "provider_stream_api_overload_retry_limit",
            "stream_api_overload_retry_limit",
        ),
        ("STREAM_API_OVERLOAD_RETRY_LIMIT",),
        PROVIDER_API_OVERLOAD_RETRY_LIMIT_DEFAULT,
    ),
    "server_error": (
        (
            "provider_stream_api_server_error_retry_limit",
            "stream_api_server_error_retry_limit",
        ),
        ("STREAM_API_SERVER_ERROR_RETRY_LIMIT",),
        PROVIDER_API_SERVER_ERROR_RETRY_LIMIT_DEFAULT,
    ),
    "provider_api_error": (
        (
            "provider_stream_api_other_retry_limit",
            "stream_api_other_retry_limit",
        ),
        ("STREAM_API_OTHER_RETRY_LIMIT",),
        PROVIDER_API_OTHER_RETRY_LIMIT_DEFAULT,
    ),
}


def resolve_provider_api_retry_limit(
    provider: Any,
    *,
    reason: str = "provider_api_error",
) -> int:
    """Max API retries for one normalized error reason before visible payload.

    A reason-specific provider/deployment override wins within its source. The
    legacy generic API retry limit remains the fallback override for all reasons.
    """
    normalized_reason = reason if reason in _PROVIDER_API_RETRY_REASON_CONFIG else "provider_api_error"
    specific_keys, specific_env_suffixes, default = _PROVIDER_API_RETRY_REASON_CONFIG[normalized_reason]
    return resolve_provider_setting(
        provider,
        config_keys=(
            *specific_keys,
            "provider_stream_api_retry_limit",
            "stream_api_retry_limit",
        ),
        env_suffixes=(
            *specific_env_suffixes,
            "STREAM_API_RETRY_LIMIT",
        ),
        coerce=coerce_non_negative_int,
        default=default,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def resolve_transport_retry_limit(provider: Any, *, is_http_sse: bool) -> int:
    """Max transport reconnects for one stream call, before visible payload.

    HTTP/SSE keeps a tighter budget than a provider-owned socket transport: an
    SSE reconnect re-issues the request, while a WebSocket transport reopens a
    socket the provider still associates with the same response.
    """
    if is_http_sse:
        return resolve_provider_setting(
            provider,
            config_keys=(
                "provider_stream_http_sse_transport_retry_limit",
                "stream_http_sse_transport_retry_limit",
            ),
            env_suffixes=("STREAM_HTTP_SSE_TRANSPORT_RETRY_LIMIT",),
            coerce=coerce_non_negative_int,
            default=HTTP_SSE_TRANSPORT_RETRY_LIMIT_DEFAULT,
            sections=_RETRY_CONFIG_SECTIONS,
        )
    return resolve_provider_setting(
        provider,
        config_keys=(
            "provider_stream_transport_retry_limit",
            "stream_transport_retry_limit",
        ),
        env_suffixes=("STREAM_TRANSPORT_RETRY_LIMIT",),
        coerce=coerce_non_negative_int,
        default=WEBSOCKET_TRANSPORT_RETRY_LIMIT_DEFAULT,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def resolve_api_retry_base_delay_seconds(provider: Any) -> float:
    return resolve_provider_setting(
        provider,
        config_keys=(
            "provider_stream_api_retry_base_delay_seconds",
            "stream_api_retry_base_delay_seconds",
        ),
        env_suffixes=("STREAM_API_RETRY_BASE_DELAY_SECONDS",),
        coerce=coerce_positive_float,
        default=API_RETRY_BASE_DELAY_SECONDS_DEFAULT,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def resolve_api_retry_max_delay_seconds(provider: Any) -> float:
    return resolve_provider_setting(
        provider,
        config_keys=(
            "provider_stream_api_retry_max_delay_seconds",
            "stream_api_retry_max_delay_seconds",
        ),
        env_suffixes=("STREAM_API_RETRY_MAX_DELAY_SECONDS",),
        coerce=coerce_positive_float,
        default=API_RETRY_MAX_DELAY_SECONDS_DEFAULT,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def resolve_api_retry_wall_clock_seconds(provider: Any) -> float:
    """Maximum elapsed retry window, including request time and scheduled waits."""
    return resolve_provider_setting(
        provider,
        config_keys=(
            "provider_stream_api_retry_wall_clock_seconds",
            "stream_api_retry_wall_clock_seconds",
        ),
        env_suffixes=("STREAM_API_RETRY_WALL_CLOCK_SECONDS",),
        coerce=coerce_positive_float,
        default=API_RETRY_WALL_CLOCK_SECONDS_DEFAULT,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def resolve_api_retry_first_attempt_jitter_seconds(provider: Any) -> float:
    """Width of the random window the first, otherwise-immediate retry spreads over."""
    return resolve_provider_setting(
        provider,
        config_keys=(
            "provider_stream_api_retry_first_attempt_jitter_seconds",
            "stream_api_retry_first_attempt_jitter_seconds",
        ),
        env_suffixes=("STREAM_API_RETRY_FIRST_ATTEMPT_JITTER_SECONDS",),
        coerce=coerce_positive_float,
        default=API_RETRY_FIRST_ATTEMPT_JITTER_SECONDS_DEFAULT,
        sections=_RETRY_CONFIG_SECTIONS,
    )


def _first_attempt_jitter_delay(
    provider: Any,
    *,
    base_delay: float,
    rng: Callable[[], float] | None,
) -> float:
    """Uniform ``[0, cap)`` spread for the first retry.

    ``cap`` is bounded by one backoff step as well as by its own knob, so the
    first retry stays *effectively* immediate: shrinking the backoff (tests,
    tight deployments) shrinks this window with it instead of quietly making the
    "immediate" attempt the slowest one.

    ``core/common/backoff`` stays the delay-arithmetic owner — a half-width base
    with full symmetric jitter is exactly a uniform draw over ``[0, cap)``.
    """
    cap = min(resolve_api_retry_first_attempt_jitter_seconds(provider), base_delay)
    if cap <= 0:
        return 0.0
    return compute_backoff_delay(
        0,
        base_delay=cap / 2.0,
        factor=1.0,
        jitter=1.0,
        jitter_mode="symmetric",
        rng=rng,
    )


def resolve_api_retry_delay_seconds(
    provider: Any,
    *,
    attempt: int,
    retry_after: float | None = None,
    rng: Callable[[], float] | None = None,
) -> float:
    """Delay before API-error retry ``attempt`` (1-based).

    A provider-supplied ``retry_after`` wins verbatim. Otherwise the first retry
    stays effectively immediate — measured 2026-07-29, a Codex ``server_error``
    blip cleared on an immediate retry in 3 of 5 samples, so waiting a full
    backoff step first would only slow the common case — but it is spread over a
    short random window instead of firing at exactly 0.0. Measured 2026-07-30,
    concurrent executions took the same ``server_is_overloaded`` within 166ms and
    then all retried in lockstep, because jitter only reached attempt 2 and up.
    Backoff proper begins once a retry has already failed: exponential from the
    configured base, capped at the configured max, with upper jitter so
    concurrent streams do not resynchronize on the same provider blip.
    """
    if retry_after is not None:
        resolved = coerce_positive_float(retry_after)
        if resolved is not None:
            return resolved

    attempt_number = max(int(attempt), 1)
    base_delay = resolve_api_retry_base_delay_seconds(provider)
    if attempt_number <= 1:
        return _first_attempt_jitter_delay(provider, base_delay=base_delay, rng=rng)

    return compute_backoff_delay(
        attempt_number - 2,
        base_delay=base_delay,
        factor=API_RETRY_BACKOFF_FACTOR,
        max_delay=resolve_api_retry_max_delay_seconds(provider),
        jitter=API_RETRY_JITTER,
        jitter_mode="upper",
        rng=rng,
    )


def extract_retry_after_seconds(error: Exception) -> float | None:
    """Best-effort provider Retry-After hint from an exception or its response."""
    direct = coerce_positive_float(getattr(error, "retry_after", None))
    if direct is not None:
        return direct
    headers = getattr(getattr(error, "response", None), "headers", None)
    if headers is None:
        return None
    try:
        raw = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:
        return None
    return coerce_positive_float(raw)


def describe_retry_policy(provider: Any, *, is_http_sse: bool) -> dict[str, Any]:
    """Resolved budgets for diagnostics/traces, so receipts show the live values."""
    api_retry_limits = {
        reason: resolve_provider_api_retry_limit(provider, reason=reason)
        for reason in _PROVIDER_API_RETRY_REASON_CONFIG
    }
    return {
        # Compatibility field: the generic/other retry bucket.
        "api_retry_limit": api_retry_limits["provider_api_error"],
        "api_retry_limits": api_retry_limits,
        "api_retry_wall_clock_seconds": resolve_api_retry_wall_clock_seconds(provider),
        "transport_retry_limit": resolve_transport_retry_limit(provider, is_http_sse=is_http_sse),
        "api_retry_base_delay_seconds": resolve_api_retry_base_delay_seconds(provider),
        "api_retry_max_delay_seconds": resolve_api_retry_max_delay_seconds(provider),
        "api_retry_first_attempt_jitter_seconds": resolve_api_retry_first_attempt_jitter_seconds(provider),
    }


__all__ = [
    "API_RETRY_BACKOFF_FACTOR",
    "API_RETRY_BASE_DELAY_SECONDS_DEFAULT",
    "API_RETRY_FIRST_ATTEMPT_JITTER_SECONDS_DEFAULT",
    "API_RETRY_JITTER",
    "API_RETRY_MAX_DELAY_SECONDS_DEFAULT",
    "API_RETRY_WALL_CLOCK_SECONDS_DEFAULT",
    "HTTP_SSE_TRANSPORT_RETRY_LIMIT_DEFAULT",
    "PROVIDER_API_OTHER_RETRY_LIMIT_DEFAULT",
    "PROVIDER_API_OVERLOAD_RETRY_LIMIT_DEFAULT",
    "PROVIDER_API_RETRY_LIMIT_DEFAULT",
    "PROVIDER_API_SERVER_ERROR_RETRY_LIMIT_DEFAULT",
    "WEBSOCKET_TRANSPORT_RETRY_LIMIT_DEFAULT",
    "describe_retry_policy",
    "extract_retry_after_seconds",
    "resolve_api_retry_base_delay_seconds",
    "resolve_api_retry_delay_seconds",
    "resolve_api_retry_first_attempt_jitter_seconds",
    "resolve_api_retry_max_delay_seconds",
    "resolve_api_retry_wall_clock_seconds",
    "resolve_provider_api_retry_limit",
    "resolve_transport_retry_limit",
]
