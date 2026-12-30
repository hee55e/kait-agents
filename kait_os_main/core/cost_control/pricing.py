from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_CEILING
from typing import Any, Mapping

from kait_os_main.core.common.token_billing_parts.contracts.cache_write import (
    cache_write_multiplier_for,
    cache_write_rate_source,
    modern_openai_pricing_adjustments,
)
from kait_os_main.core.common.token_billing_parts.contracts.constants import (
    _RATE_CARD_VERSION,
    ADDITIVE_CACHE_PROVIDERS,
    TIME_OF_DAY_CEILING_PROVIDERS,
    TRANSPORT_PROVIDER_LABELS,
)
from kait_os_main.core.common.token_billing_parts.contracts.long_context import (
    get_long_context_rule,
    long_context_applies,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_card_provenance import (
    get_rate_card_provenance,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_schedule import (
    billing_date,
    get_rate_window,
)
from kait_os_main.core.common.token_billing_parts.runtime.rate_card import _resolve_rate_card

from .contracts import AttemptUsageReceipt, MonetaryRateSnapshot, PricingQuote

_ADDITIVE_CACHE_PROVIDERS = ADDITIVE_CACHE_PROVIDERS


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.normalize(), "f")


def _ceil_microusd(tokens: int, rate_per_million: Decimal | None) -> int:
    if tokens <= 0 or rate_per_million is None:
        return 0
    # USD-per-million numerically equals micro-USD-per-token.
    return int((Decimal(tokens) * rate_per_million).to_integral_value(rounding=ROUND_CEILING))


def resolve_rate_snapshot(
    *,
    provider: str | None,
    model: str,
    prompt_tokens_estimate: int,
    as_of: date | datetime | None = None,
    request_conditions: dict[str, Any] | None = None,
) -> MonetaryRateSnapshot:
    billing_day = billing_date(as_of)
    raw_rates, resolved_provider, model_key, source = _resolve_rate_card(
        provider, model, as_of=billing_day
    )
    provider_key = str(resolved_provider or provider or "unknown").strip().lower() or "unknown"
    if not raw_rates:
        return MonetaryRateSnapshot(
            provider=provider_key,
            requested_model=model,
            resolved_model_key=model_key,
            pricing_status="unpriced_model",
            rate_card_version=_RATE_CARD_VERSION,
            rate_card_source=source,
            input_per_million=None,
            output_per_million=None,
        )

    input_rate = _decimal(raw_rates.get("input_per_million"))
    output_rate = _decimal(raw_rates.get("output_per_million"))
    cached_rate = _decimal(raw_rates.get("cached_input_per_million"))
    explicit_write_rate = _decimal(raw_rates.get("cache_write_per_million"))

    # Complete an unlisted cache-write column from the card's own rule, using the
    # SHARED definition the display engine uses (contracts/cache_write.py). Copying
    # the card verbatim is what let six Anthropic models settle their cache writes at
    # zero while the dashboard billed them at 1.25x input — a 10.1x gap on identical
    # usage. Derived from the BASE input rate, before the long-context block below
    # can multiply it.
    cache_write_rate = explicit_write_rate
    write_multiplier = cache_write_multiplier_for(provider_key)
    if cache_write_rate is None and write_multiplier is not None and input_rate is not None:
        cache_write_rate = input_rate * Decimal(write_multiplier)

    conditions: dict[str, Any] = {
        "cache_write_rate_source": cache_write_rate_source(
            provider_key, explicit_rate=explicit_write_rate
        ),
    }
    openai_adjustment = modern_openai_pricing_adjustments(provider_key, model_key, request_conditions)
    if openai_adjustment:
        factor = Decimal(openai_adjustment["tier_multiplier"]) * Decimal(openai_adjustment["regional_multiplier"])
        input_rate = input_rate * factor if input_rate is not None else None
        output_rate = output_rate * factor if output_rate is not None else None
        cached_rate = cached_rate * factor if cached_rate is not None else None
        cache_write_rate = (cache_write_rate * factor * Decimal(openai_adjustment["write_ttl_multiplier"])) if cache_write_rate is not None else None
        conditions["terra" if model_key == "gpt-6.1-terra" else "openai_modern"] = openai_adjustment
    # The WINDOW is recorded here, never the billing date. This snapshot is persisted
    # on the attempt row and compared field-for-field when a reservation is replayed
    # (repository._attempt_matches); a value that changes at every midnight would turn
    # an ordinary overnight retry into a CostControlConflictError. The window id is
    # stable except at an actual cutover — where the rates differ anyway, so the
    # conflict is the correct answer. The display payload, which is recomputed on
    # every read and never compared, does carry the date.
    effective_window = (
        None if source == "override" else get_rate_window(provider_key, model_key, as_of=billing_day)
    )
    if effective_window is not None:
        conditions["rate_effective_window"] = effective_window["window_id"]
        conditions["rate_effective_window_ends_on"] = effective_window["ends_on"]
    # Long-context repricing comes from the shared rules SSOT (contracts/long_context.py)
    # so the quote layer can never disagree with the billing layer about which models
    # reprice, at what threshold, with which boundary, or by how much.
    long_context_rule = get_long_context_rule(provider_key, model_key)
    if long_context_rule is not None and long_context_applies(long_context_rule, prompt_tokens_estimate):
        input_multiplier = Decimal(str(long_context_rule["input_multiplier"]))
        cached_multiplier = Decimal(str(long_context_rule["cached_multiplier"]))
        output_multiplier = Decimal(str(long_context_rule["output_multiplier"]))
        input_rate = input_rate * input_multiplier if input_rate is not None else None
        cached_rate = cached_rate * cached_multiplier if cached_rate is not None else None
        output_rate = output_rate * output_multiplier if output_rate is not None else None
        cache_write_rate = cache_write_rate * Decimal(long_context_rule.get("cache_write_multiplier", "1")) if cache_write_rate is not None else None
        conditions.update(
            {
                "long_context_applied": True,
                "long_context_threshold_tokens": int(long_context_rule["threshold_tokens"]),
                "long_context_boundary": str(long_context_rule["boundary"]),
                "long_context_input_multiplier": str(long_context_rule["input_multiplier"]),
                "long_context_cached_multiplier": str(long_context_rule["cached_multiplier"]),
                "long_context_output_multiplier": str(long_context_rule["output_multiplier"]),
            }
        )
    else:
        conditions["long_context_applied"] = False

    provenance = None if source == "override" else get_rate_card_provenance(provider_key, model_key)
    exact = source == "default_exact" and provenance is not None
    if provider_key in TIME_OF_DAY_CEILING_PROVIDERS:
        # The card holds DeepSeek's PEAK row while the real charge depends on a daily
        # time-of-day window this repository cannot model. The number is an upper
        # bound, so it must not be published as a final price — and the display
        # engine raises the same condition, so the two cannot disagree about it.
        exact = False
        conditions["time_of_day_rate_window_modeled"] = False
    if (provider or "").strip().lower() in TRANSPORT_PROVIDER_LABELS:
        # Priced at the VENDOR's rate reached through a transport label; the reseller's
        # markup is not verifiable here, so this is not the invoiced amount.
        exact = False
        conditions["rate_source_is_vendor_not_reseller"] = True
    if openai_adjustment and openai_adjustment["accuracy_reasons"]:
        exact = False
    pricing_status = "final" if exact else "estimated_family_rate"
    # The hold ceiling takes the dearest input-side bucket. Now that an unlisted
    # cache-write rate is resolved rather than dropped, that ceiling covers a
    # write-heavy prompt for these models instead of under-reserving by 25%.
    candidate_rates = [rate for rate in (input_rate, cached_rate, cache_write_rate) if rate is not None]
    worst_case_input = max(candidate_rates) if candidate_rates else None
    return MonetaryRateSnapshot(
        provider=provider_key,
        requested_model=model,
        resolved_model_key=model_key,
        pricing_status=pricing_status,
        rate_card_version=_RATE_CARD_VERSION,
        rate_card_source=source,
        input_per_million=_decimal_text(input_rate),
        output_per_million=_decimal_text(output_rate),
        cached_input_per_million=_decimal_text(cached_rate),
        cache_write_per_million=_decimal_text(cache_write_rate),
        worst_case_input_per_million=_decimal_text(worst_case_input),
        additive_cache=provider_key in _ADDITIVE_CACHE_PROVIDERS,
        pricing_conditions=conditions,
        provenance=provenance,
    )


def build_pricing_quote(
    *,
    provider: str | None,
    model: str,
    prompt_tokens_estimate: int,
    max_output_tokens: int | None,
    output_cap_verified: bool,
    known_surcharge_microusd: int = 0,
    as_of: date | datetime | None = None,
    request_conditions: dict[str, Any] | None = None,
) -> PricingQuote:
    if prompt_tokens_estimate < 0:
        raise ValueError("prompt_tokens_estimate must be non-negative")
    if max_output_tokens is not None and max_output_tokens < 0:
        raise ValueError("max_output_tokens must be non-negative")
    if known_surcharge_microusd < 0:
        raise ValueError("known_surcharge_microusd must be non-negative")

    snapshot = resolve_rate_snapshot(
        provider=provider,
        model=model,
        prompt_tokens_estimate=prompt_tokens_estimate,
        as_of=as_of,
        request_conditions=request_conditions,
    )
    if snapshot.pricing_status == "unpriced_model":
        return PricingQuote(
            rate_snapshot=snapshot,
            prompt_tokens_estimate=prompt_tokens_estimate,
            max_output_tokens=max_output_tokens,
            output_cap_verified=output_cap_verified,
            input_ceiling_microusd=0,
            output_ceiling_microusd=0,
            known_surcharge_microusd=known_surcharge_microusd,
            hold_microusd=None,
            unavailable_reason="unpriced_model",
        )

    input_ceiling = _ceil_microusd(
        prompt_tokens_estimate,
        _decimal(snapshot.worst_case_input_per_million),
    )
    output_ceiling = _ceil_microusd(
        max_output_tokens or 0,
        _decimal(snapshot.output_per_million),
    )
    unavailable_reason = None
    hold: int | None = input_ceiling + output_ceiling + known_surcharge_microusd
    if max_output_tokens is None or not output_cap_verified:
        unavailable_reason = "output_cap_unverified"
        hold = None
    return PricingQuote(
        rate_snapshot=snapshot,
        prompt_tokens_estimate=prompt_tokens_estimate,
        max_output_tokens=max_output_tokens,
        output_cap_verified=output_cap_verified,
        input_ceiling_microusd=input_ceiling,
        output_ceiling_microusd=output_ceiling,
        known_surcharge_microusd=known_surcharge_microusd,
        hold_microusd=hold,
        unavailable_reason=unavailable_reason,
    )


def settlement_microusd(
    *,
    rate_snapshot: Mapping[str, Any],
    usage: AttemptUsageReceipt,
    input_ceiling_microusd: int,
    output_ceiling_microusd: int,
    known_surcharge_microusd: int = 0,
) -> int:
    if usage.quality == "missing_after_transport":
        return input_ceiling_microusd + output_ceiling_microusd + known_surcharge_microusd
    if usage.quality == "not_started":
        return 0

    provider = str(rate_snapshot.get("provider") or "").lower()
    additive_cache = bool(rate_snapshot.get("additive_cache")) or provider in _ADDITIVE_CACHE_PROVIDERS
    input_rate = _decimal(rate_snapshot.get("input_per_million"))
    output_rate = _decimal(rate_snapshot.get("output_per_million"))
    cached_rate = _decimal(rate_snapshot.get("cached_input_per_million"))
    write_rate = _decimal(rate_snapshot.get("cache_write_per_million"))

    # Snapshots are PERSISTED and replayed at settlement time, so this path still
    # meets rows quoted before the derivation existed. Completing the rate here — from
    # the same shared rule — is what keeps a stored `None` from being spent as the
    # `or Decimal("0")` below, which is exactly how these writes were billed at zero.
    # The stored input rate is the base rate for every provider in
    # CACHE_WRITE_DEFAULT_PROVIDERS: none of them carries a long-context rule, so
    # nothing was multiplied into it at quote time. That invariant is asserted in
    # tests/test_billing_engine_equivalence_contract.py rather than assumed here.
    if write_rate is None and input_rate is not None:
        write_multiplier = cache_write_multiplier_for(provider)
        if write_multiplier is not None:
            write_rate = input_rate * Decimal(write_multiplier)

    # Re-adjudicate the long-context boundary against the PROVIDER-REPORTED prompt
    # size. The quote adjudicated it against an estimate and baked the multipliers
    # into the snapshot rates; settling from that verbatim would let an 11% estimate
    # error near the threshold move the settled amount ~2x in either direction.
    # The snapshot's stored flag tells us which way the rates were baked, so the
    # correction is exact — multiply or divide by the SSOT multipliers.
    long_context_rule = get_long_context_rule(
        provider, str(rate_snapshot.get("resolved_model_key") or "")
    )
    if long_context_rule is not None and usage.input_tokens is not None:
        quoted_conditions = rate_snapshot.get("pricing_conditions")
        quoted_applied = bool(
            (quoted_conditions or {}).get("long_context_applied")
            if isinstance(quoted_conditions, Mapping)
            else False
        )
        actual_applied = long_context_applies(long_context_rule, max(int(usage.input_tokens), 0))
        if actual_applied != quoted_applied:
            input_multiplier = Decimal(str(long_context_rule["input_multiplier"]))
            cached_multiplier = Decimal(str(long_context_rule["cached_multiplier"]))
            output_multiplier = Decimal(str(long_context_rule["output_multiplier"]))
            write_multiplier = Decimal(str(long_context_rule.get("cache_write_multiplier", "1")))
            if actual_applied:
                input_rate = input_rate * input_multiplier if input_rate is not None else None
                cached_rate = cached_rate * cached_multiplier if cached_rate is not None else None
                output_rate = output_rate * output_multiplier if output_rate is not None else None
                write_rate = write_rate * write_multiplier if write_rate is not None else None
            else:
                input_rate = input_rate / input_multiplier if input_rate is not None else None
                cached_rate = cached_rate / cached_multiplier if cached_rate is not None else None
                output_rate = output_rate / output_multiplier if output_rate is not None else None
                write_rate = write_rate / write_multiplier if write_rate is not None else None

    if usage.quality == "partial_reported":
        input_complete = (
            usage.input_tokens is not None
            and usage.cached_tokens is not None
            and usage.cache_creation_tokens is not None
        )
        output_complete = usage.output_tokens is not None
    else:
        input_complete = usage.input_tokens is not None
        output_complete = usage.output_tokens is not None

    if input_complete:
        input_tokens = max(int(usage.input_tokens or 0), 0)
        cached_tokens = max(int(usage.cached_tokens or 0), 0)
        cache_creation_tokens = max(int(usage.cache_creation_tokens or 0), 0)
        if additive_cache:
            non_cached_input = input_tokens
        else:
            # Subset semantics, mirroring build_token_billing_payload: cache buckets
            # are portions OF input, so they can never be billed beyond it.
            cached_tokens = min(cached_tokens, input_tokens)
            cache_creation_tokens = min(
                cache_creation_tokens, max(input_tokens - cached_tokens, 0)
            )
            cached_subset = cached_tokens if cached_rate is not None else 0
            write_subset = cache_creation_tokens if write_rate is not None else 0
            non_cached_input = max(input_tokens - cached_subset - write_subset, 0)
        input_cost = Decimal(non_cached_input) * (input_rate or Decimal("0"))
        input_cost += Decimal(cached_tokens) * (cached_rate or Decimal("0"))
        input_cost += Decimal(cache_creation_tokens) * (write_rate or Decimal("0"))
        input_microusd = int(input_cost.to_integral_value(rounding=ROUND_CEILING))
    else:
        input_microusd = input_ceiling_microusd

    if output_complete:
        output_microusd = _ceil_microusd(max(int(usage.output_tokens or 0), 0), output_rate)
    else:
        output_microusd = output_ceiling_microusd
    return input_microusd + output_microusd + known_surcharge_microusd


__all__ = [
    "build_pricing_quote",
    "resolve_rate_snapshot",
    "settlement_microusd",
]
