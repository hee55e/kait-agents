from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from kait_os_main.core.common.token_billing_parts.contracts.cache_write import (
    cache_write_multiplier_for,
    cache_write_rate_source,
    modern_openai_pricing_adjustments,
    modern_openai_request_observations,
)
from kait_os_main.core.common.token_billing_parts.contracts.constants import (
    _MILLION,
    _RATE_CARD_VERSION,
    ADDITIVE_CACHE_PROVIDERS,
    TIME_OF_DAY_CEILING_PROVIDERS,
    TRANSPORT_PROVIDER_LABELS,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_schedule import (
    billing_date,
    get_rate_window,
    model_has_rate_schedule,
)

from kait_os_main.core.common.token_billing_parts.contracts.long_context import (
    compute_long_context_partition,
    get_long_context_rule,
    long_context_applies,
)
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    conditions_proven_at_base as _observed_conditions_at_base,
    normalize_request_conditions,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_card_provenance import (
    get_rate_card_provenance,
)
from kait_os_main.core.common.token_billing_parts.core.cost_formatting import _format_usd
from kait_os_main.core.common.token_billing_parts.core.scalar_parsing import _safe_float, _safe_int
from kait_os_main.core.common.token_billing_parts.runtime.model_resolution import (
    _extract_model_from_token_usage,
    _infer_provider_from_model,
)
from kait_os_main.core.common.token_billing_parts.runtime.rate_card import _resolve_rate_card
from kait_os_main.core.common.token_usage import normalize_usage_payload

# Additive vs subset cache semantics live in contracts.constants so the billing
# payload and the cost-control settlement consume one definition. For additive
# providers input_tokens already EXCLUDES cache buckets; for subset providers the
# read (and, with an explicit write rate, write) buckets must come out of fresh
# input before pricing.
_ADDITIVE_CACHE_PROVIDERS: frozenset[str] = ADDITIVE_CACHE_PROVIDERS

# The cache-write default that completes a card entry with no write column lives in
# contracts/cache_write.py, NOT here. It used to live here, which meant the Decimal
# settlement engine never saw it and billed those writes at zero.

_REQUEST_SCOPES: frozenset[str] = frozenset({"response"})

# Source-condition slugs (rate_card_provenance) that a long-context partition
# actually preserves. Every other aggregate-sensitive condition remains
# unpreserved even with a partition, and must keep saying so.
_LONG_CONTEXT_SOURCE_CONDITIONS: frozenset[str] = frozenset(
    {"input_over_272k", "prompt_at_least_200k"}
)

_AGGREGATE_SENSITIVE_CONDITIONS: frozenset[str] = frozenset(
    {
        "input_over_272k",
        "cache_write_1.25x",
        "cache_ttl",
        "batch",
        "fast_mode",
        "inference_geo",
        "prompt_at_least_200k",
        "priority",
        "server_side_tools",
        "regional_uplift_10pct",
        # A dated rate is decidable per REQUEST (one request has one date) and lost by
        # an aggregate that straddles the cutover. It was declared in
        # rate_card_provenance.py and listed nowhere here, so it produced no signal at
        # all — the one thing that would have flagged Sonnet 5's 2026-09-01 change.
        # It is filtered back out below for models whose rate is not dated at all.
        "effective_date",
    }
)


def _provider_uses_additive_cache(provider: str | None) -> bool:
    return str(provider or "").strip().lower() in _ADDITIVE_CACHE_PROVIDERS


def _build_missing_usage_payload(
    *,
    scope: str,
    model_name: str | None,
    token_usage: dict[str, Any] | None,
    provider: str | None,
) -> dict[str, Any]:
    resolved_model = model_name or _extract_model_from_token_usage(token_usage)
    resolved_provider = provider or _infer_provider_from_model(resolved_model)
    return {
        "version": "v1",
        "scope": scope,
        "status": "missing_usage",
        "accuracy_status": "missing_usage",
        "accuracy_reasons": ["usage_not_observed"],
        "pricing_conditions": {},
        "rate_card_provenance": None,
        "currency": "USD",
        "cost_usd": None,
        "display_cost_usd": None,
        "model": resolved_model,
        "provider": resolved_provider,
        "rate_card_version": _RATE_CARD_VERSION,
    }


def _build_cost_components(
    *,
    usage_input: int,
    usage_output: int,
    usage_cached: int,
    usage_cache_write: int,
    input_rate: float,
    output_rate: float,
    cached_rate: float | None,
    cache_write_rate: float | None,
    cached_is_additive: bool,
    component_suffix: str = "",
) -> tuple[list[dict[str, Any]], float]:
    if cached_is_additive:
        # Anthropic-style: input_tokens already excludes cache reads/writes.
        non_cached_input = usage_input
    else:
        # Subset-style providers include cache reads and, when reported with a
        # verified write rate, cache writes inside input_tokens.
        cached_subset = usage_cached if cached_rate is not None else 0
        write_subset = usage_cache_write if cache_write_rate is not None else 0
        non_cached_input = max(usage_input - cached_subset - write_subset, 0)

    input_cost = (non_cached_input * input_rate) / _MILLION
    cached_cost = ((usage_cached * cached_rate) / _MILLION) if cached_rate is not None else 0.0
    write_cost = ((usage_cache_write * cache_write_rate) / _MILLION) if cache_write_rate is not None else 0.0
    output_cost = (usage_output * output_rate) / _MILLION
    total_cost = float(input_cost + cached_cost + write_cost + output_cost)

    components: list[dict[str, Any]] = [
        {
            "key": f"input{component_suffix}",
            "tokens": non_cached_input,
            "rate_per_million": input_rate,
            "cost_usd": round(input_cost, 12),
        },
    ]
    if cached_rate is not None and usage_cached > 0:
        components.append(
            {
                "key": f"cached_input{component_suffix}",
                "tokens": usage_cached,
                "rate_per_million": cached_rate,
                "cost_usd": round(cached_cost, 12),
            }
        )
    if cache_write_rate is not None and usage_cache_write > 0:
        components.append(
            {
                "key": f"cache_write{component_suffix}",
                "tokens": usage_cache_write,
                "rate_per_million": cache_write_rate,
                "cost_usd": round(write_cost, 12),
            }
        )
    components.append(
        {
            "key": f"output{component_suffix}",
            "tokens": usage_output,
            "rate_per_million": output_rate,
            "cost_usd": round(output_cost, 12),
        }
    )

    return components, total_cost


def _build_partitioned_cost_components(
    *,
    usage_input: int,
    usage_output: int,
    usage_cached: int,
    priced_cache_write: int,
    partition: dict[str, int],
    input_rate: float,
    output_rate: float,
    cached_rate: float | None,
    cache_write_rate: float | None,
    cached_is_additive: bool,
    lc_input_multiplier: float,
    lc_cached_multiplier: float,
    lc_output_multiplier: float,
) -> tuple[list[dict[str, Any]], float]:
    """Price an aggregate whose long-context share is known, without double-counting.

    Every token is priced exactly once: the aggregate splits into a base bucket and a
    long-context bucket, cached reads are removed from each bucket's own fresh input,
    and cache-write tokens (a subset of input with no per-request attribution) reduce
    base fresh first and overflow into the long-context bucket's fresh input. The
    write premium itself is priced once at the UNMULTIPLIED write rate — the cards do
    not state how cache writes interact with long-context repricing, which is exactly
    what the ``long_context_cache_write_order_unverified`` accuracy reason discloses.
    """

    lc_input = min(partition["input_tokens"], usage_input)
    lc_output = min(partition["output_tokens"], usage_output)
    lc_cached = min(partition["cached_tokens"], usage_cached, lc_input if not cached_is_additive else partition["cached_tokens"])

    base_input = usage_input - lc_input
    base_output = usage_output - lc_output
    base_cached = usage_cached - lc_cached

    if cached_is_additive:
        base_fresh = base_input
        lc_fresh = lc_input
        write_tokens = priced_cache_write
    else:
        base_cached = min(base_cached, base_input)
        cached_priced = cached_rate is not None
        base_fresh = base_input - (base_cached if cached_priced else 0)
        lc_fresh = lc_input - (lc_cached if cached_priced else 0)
        write_tokens = priced_cache_write if cache_write_rate is not None else 0
        write_in_base = min(write_tokens, max(base_fresh, 0))
        lc_fresh = max(lc_fresh - (write_tokens - write_in_base), 0)
        base_fresh = max(base_fresh - write_in_base, 0)

    lc_input_rate = input_rate * lc_input_multiplier
    lc_output_rate = output_rate * lc_output_multiplier
    lc_cached_rate = (cached_rate * lc_cached_multiplier) if cached_rate is not None else None

    base_fresh = max(base_fresh, 0)
    lc_fresh = max(lc_fresh, 0)
    base_cost = (base_fresh * input_rate) / _MILLION
    base_cached_cost = ((base_cached * cached_rate) / _MILLION) if cached_rate is not None else 0.0
    write_cost = (
        (write_tokens * cache_write_rate) / _MILLION
        if cache_write_rate is not None and write_tokens > 0
        else 0.0
    )
    base_output_cost = (base_output * output_rate) / _MILLION
    lc_cost = (lc_fresh * lc_input_rate) / _MILLION
    lc_cached_cost = ((lc_cached * lc_cached_rate) / _MILLION) if lc_cached_rate is not None else 0.0
    lc_output_cost = (lc_output * lc_output_rate) / _MILLION

    components: list[dict[str, Any]] = [
        {
            "key": "input",
            "tokens": base_fresh,
            "rate_per_million": input_rate,
            "cost_usd": round(base_cost, 12),
        }
    ]
    if cached_rate is not None and base_cached > 0:
        components.append(
            {
                "key": "cached_input",
                "tokens": base_cached,
                "rate_per_million": cached_rate,
                "cost_usd": round(base_cached_cost, 12),
            }
        )
    if cache_write_rate is not None and write_tokens > 0:
        components.append(
            {
                "key": "cache_write",
                "tokens": write_tokens,
                "rate_per_million": cache_write_rate,
                "cost_usd": round(write_cost, 12),
            }
        )
    components.append(
        {
            "key": "output",
            "tokens": base_output,
            "rate_per_million": output_rate,
            "cost_usd": round(base_output_cost, 12),
        }
    )
    components.append(
        {
            "key": "input_long_context",
            "tokens": lc_fresh,
            "rate_per_million": lc_input_rate,
            "cost_usd": round(lc_cost, 12),
        }
    )
    if lc_cached_rate is not None and lc_cached > 0:
        components.append(
            {
                "key": "cached_input_long_context",
                "tokens": lc_cached,
                "rate_per_million": lc_cached_rate,
                "cost_usd": round(lc_cached_cost, 12),
            }
        )
    components.append(
        {
            "key": "output_long_context",
            "tokens": lc_output,
            "rate_per_million": lc_output_rate,
            "cost_usd": round(lc_output_cost, 12),
        }
    )

    total_cost = float(
        base_cost + base_cached_cost + write_cost + base_output_cost
        + lc_cost + lc_cached_cost + lc_output_cost
    )
    return components, total_cost


def _normalize_partition(partition: Mapping[str, object] | None) -> dict[str, int] | None:
    if not isinstance(partition, Mapping):
        return None
    result = {
        "input_tokens": max(_safe_int(partition.get("input_tokens")), 0),
        "output_tokens": max(_safe_int(partition.get("output_tokens")), 0),
        "cached_tokens": max(_safe_int(partition.get("cached_tokens")), 0),
        "request_count": max(_safe_int(partition.get("request_count")), 0),
    }
    if "cache_creation_tokens" in partition:
        result["cache_creation_tokens"] = max(_safe_int(partition.get("cache_creation_tokens")), 0)
    return result


def _resolve_preserved_pricing_conditions(
    *,
    source_conditions: list[str],
    proven_at_base: frozenset[str],
    long_context_condition_preserved: bool,
    has_rate_schedule: bool,
    is_request_scope: bool,
) -> tuple[list[str], list[str]]:
    """Classify which request-level pricing conditions survive this payload.

    Long-context conditions survive when the request itself is the pricing unit or
    an aggregate carries an explicit partition. Other conditions survive only when
    every contributing request proved the base case. ``effective_date`` is decided
    by the model schedule and request date rather than by a request observation.
    """

    preserved_conditions: list[str] = []
    if long_context_condition_preserved:
        preserved_conditions.extend(
            condition
            for condition in source_conditions
            if condition in _LONG_CONTEXT_SOURCE_CONDITIONS
        )
    preserved_conditions.extend(
        condition
        for condition in source_conditions
        if condition in proven_at_base and condition not in preserved_conditions
    )

    aggregate_sensitive_conditions = _AGGREGATE_SENSITIVE_CONDITIONS
    if not has_rate_schedule:
        aggregate_sensitive_conditions = aggregate_sensitive_conditions - {"effective_date"}
    elif is_request_scope and "effective_date" in source_conditions:
        preserved_conditions.append("effective_date")

    unpreserved_conditions = [
        condition
        for condition in source_conditions
        if condition in aggregate_sensitive_conditions and condition not in preserved_conditions
    ]
    return preserved_conditions, unpreserved_conditions


def _resolve_accuracy_status(*, source: str, accuracy_reasons: list[str]) -> str:
    if source == "override":
        accuracy_reasons.insert(0, "environment_override_has_no_verified_provenance")
        return "unverified_override"
    if accuracy_reasons:
        return "conditional_estimate"
    return "exact"


def _build_priced_components(
    *,
    use_partitioned_pricing: bool,
    usage_input: int,
    usage_output: int,
    usage_cached: int,
    priced_cache_write: int,
    partition: dict[str, int] | None,
    input_rate: float,
    output_rate: float,
    cached_rate: float | None,
    cache_write_rate: float | None,
    cached_is_additive: bool,
    lc_input_multiplier: float,
    lc_cached_multiplier: float,
    lc_output_multiplier: float,
) -> tuple[list[dict[str, Any]], float]:
    if use_partitioned_pricing and partition is not None:
        return _build_partitioned_cost_components(
            usage_input=usage_input,
            usage_output=usage_output,
            usage_cached=usage_cached,
            priced_cache_write=priced_cache_write,
            partition=partition,
            input_rate=input_rate,
            output_rate=output_rate,
            cached_rate=cached_rate,
            cache_write_rate=cache_write_rate,
            cached_is_additive=cached_is_additive,
            lc_input_multiplier=lc_input_multiplier,
            lc_cached_multiplier=lc_cached_multiplier,
            lc_output_multiplier=lc_output_multiplier,
        )
    return _build_cost_components(
        usage_input=usage_input,
        usage_output=usage_output,
        usage_cached=usage_cached,
        usage_cache_write=priced_cache_write,
        input_rate=input_rate,
        output_rate=output_rate,
        cached_rate=cached_rate,
        cache_write_rate=cache_write_rate,
        cached_is_additive=cached_is_additive,
    )


def build_token_billing_payload(
    *,
    usage: dict[str, Any] | None,
    token_usage: dict[str, Any] | None = None,
    model_name: str | None = None,
    provider: str | None = None,
    scope: str = "response",
    long_context_usage: dict[str, Any] | None = None,
    long_context_unresolved_rows: int = 0,
    conditions_proven_at_base: frozenset[str] | set[str] | None = None,
    as_of: date | datetime | None = None,
) -> dict[str, Any] | None:
    """Price one usage record — a response, a ledger entry, or a window aggregate.

    ``long_context_usage`` carries the PARTITION for aggregate scopes: of ``usage``,
    the share contributed by requests that individually crossed the provider's
    long-context threshold (see ``contracts/long_context.py``). Passing it lets an
    aggregate keep the per-request pricing condition instead of losing it to
    summation. For non-request scopes where ``token_usage`` is available (a single
    ledger entry), the partition is derived internally when not supplied.
    ``long_context_unresolved_rows`` discloses how many contributing entries could
    NOT be partitioned; their tokens are priced at the base rate and the payload
    says so rather than guessing.

    ``conditions_proven_at_base`` names the per-request surcharges every contributing
    entry RECORDED as absent (see ``contracts/request_conditions.py``). It can only
    ever remove an accuracy caveat, never change a rate: proving a surcharge did not
    apply is what makes the base rate exact rather than a floor. Conditions left out
    stay unpreserved, so an empty set reproduces the previous behaviour exactly.

    ``as_of`` is the billing date this usage is priced ON, defaulting to today (UTC).
    It selects between a model's SCHEDULED rate windows (see
    ``contracts/rate_schedule.py``) — Claude Sonnet 5 costs $2/$10 through
    2026-08-31 and $3/$15 after — so callers holding a real timestamp (a ledger
    entry's ``created_at``) should pass it. It does not otherwise make the card
    historical.
    """

    normalized_usage = normalize_usage_payload(usage if isinstance(usage, dict) else {})
    if not normalized_usage:
        return _build_missing_usage_payload(
            scope=scope,
            model_name=model_name,
            token_usage=token_usage,
            provider=provider,
        )

    usage_input = _safe_int(normalized_usage.get("input_tokens"))
    usage_output = _safe_int(normalized_usage.get("output_tokens"))
    usage_cache_read = _safe_int(normalized_usage.get("cached_tokens"))
    usage_cache_write = _safe_int(normalized_usage.get("cache_creation_tokens"))

    resolved_model = model_name or _extract_model_from_token_usage(token_usage)
    # Resolve the day ONCE: the card lookup and the window disclosure below must not
    # be able to land on different sides of a midnight cutover.
    billing_day = billing_date(as_of)
    rate_card, resolved_provider, resolved_model_key, source = _resolve_rate_card(
        provider, resolved_model, as_of=billing_day
    )
    cached_is_additive = _provider_uses_additive_cache(resolved_provider)

    payload: dict[str, Any] = {
        "version": "v1",
        "scope": scope,
        "currency": "USD",
        "model": resolved_model,
        "provider": resolved_provider,
        "model_key": resolved_model_key,
        "rate_card_version": _RATE_CARD_VERSION,
    }

    if not rate_card:
        payload["status"] = "unpriced_model"
        payload["accuracy_status"] = "unpriced"
        payload["accuracy_reasons"] = ["rate_card_unavailable"]
        payload["pricing_conditions"] = {}
        payload["rate_card_provenance"] = None
        payload["cost_usd"] = None
        payload["display_cost_usd"] = None
        payload["rate_card_source"] = source
        payload["note"] = "No rate card for this model/provider."
        return payload

    input_rate = float(rate_card["input_per_million"])
    output_rate = float(rate_card["output_per_million"])
    cached_rate = _safe_float(rate_card.get("cached_input_per_million"))
    explicit_write_rate = _safe_float(rate_card.get("cache_write_per_million"))
    usage_cached = usage_cache_read if cached_is_additive else min(usage_cache_read, usage_input)

    # One definition, shared with the settlement engine. Resolved from the CARD rate
    # (before any long-context multiplier) and independent of how many write tokens
    # this particular usage carries — a rate that changes with the usage cannot be
    # compared against the rate the other engine quoted before the usage existed.
    cache_write_rate: float | None = explicit_write_rate
    write_rate_multiplier = cache_write_multiplier_for(resolved_provider)
    if cache_write_rate is None and write_rate_multiplier is not None:
        cache_write_rate = input_rate * float(write_rate_multiplier)

    priced_cache_write = usage_cache_write
    if not cached_is_additive and cache_write_rate is not None:
        priced_cache_write = min(usage_cache_write, max(usage_input - usage_cached, 0))

    provenance = None if source == "override" else get_rate_card_provenance(resolved_provider, resolved_model_key)
    source_conditions = list(provenance.get("pricing_conditions") or []) if provenance else []
    pricing_conditions: dict[str, Any] = {"source_conditions": source_conditions}
    # A derived cache-write rate is legible AS derived, in both engines' conditions.
    # The silent derivation is what let them disagree by 10x without anything failing.
    pricing_conditions["cache_write_rate_source"] = cache_write_rate_source(
        resolved_provider, explicit_rate=explicit_write_rate
    )
    pricing_conditions["rate_effective_date"] = billing_day.isoformat()
    effective_window = (
        None if source == "override" else get_rate_window(resolved_provider, resolved_model_key, as_of=billing_day)
    )
    if effective_window is not None:
        pricing_conditions["rate_effective_window"] = effective_window["window_id"]
        pricing_conditions["rate_effective_window_ends_on"] = effective_window["ends_on"]
    accuracy_reasons: list[str] = []
    write_partition_accuracy_reason = (
        "terra_long_context_cache_write_partition_unpreserved" if resolved_model_key == "gpt-6.1-terra"
        else "openai_modern_long_context_cache_write_partition_unpreserved"
    )
    openai_adjustment = modern_openai_pricing_adjustments(
        resolved_provider, resolved_model_key,
        modern_openai_request_observations(token_usage),
    )
    if openai_adjustment:
        factor = float(openai_adjustment["tier_multiplier"]) * float(openai_adjustment["regional_multiplier"])
        input_rate *= factor
        output_rate *= factor
        if cached_rate is not None:
            cached_rate *= factor
        if cache_write_rate is not None:
            cache_write_rate *= factor * float(openai_adjustment["write_ttl_multiplier"])
        accuracy_reasons.extend(openai_adjustment["accuracy_reasons"])
        pricing_conditions["terra" if resolved_model_key == "gpt-6.1-terra" else "openai_modern"] = openai_adjustment

    is_request_scope = scope in _REQUEST_SCOPES
    long_context_rule = get_long_context_rule(resolved_provider, resolved_model_key)
    lc_input_multiplier = float(long_context_rule["input_multiplier"]) if long_context_rule else 1.0
    lc_cached_multiplier = float(long_context_rule["cached_multiplier"]) if long_context_rule else 1.0
    lc_output_multiplier = float(long_context_rule["output_multiplier"]) if long_context_rule else 1.0
    lc_write_multiplier = float(long_context_rule.get("cache_write_multiplier", "1")) if long_context_rule else 1.0

    partition: dict[str, int] | None = None
    unresolved_rows = max(int(long_context_unresolved_rows or 0), 0)
    long_context_applied = False

    if long_context_rule is not None:
        if is_request_scope:
            # A request IS the pricing unit: the surcharge covers the full request.
            long_context_applied = long_context_applies(long_context_rule, usage_input)
            if long_context_applied:
                input_rate *= lc_input_multiplier
                output_rate *= lc_output_multiplier
                if cached_rate is not None:
                    cached_rate *= lc_cached_multiplier
                if cache_write_rate is not None:
                    cache_write_rate *= lc_write_multiplier
        else:
            invalid_raw_modern_partition = False
            if openai_adjustment and long_context_usage is not None:
                required = ("input_tokens", "output_tokens", "cached_tokens", "request_count")
                invalid_raw_modern_partition = (
                    not isinstance(long_context_usage, Mapping)
                    or any(key not in long_context_usage for key in required)
                    or any(type(value) is not int or value < 0
                           for key, value in long_context_usage.items()
                           if key in (*required, "cache_creation_tokens"))
                )
            partition = None if invalid_raw_modern_partition else _normalize_partition(long_context_usage)
            if invalid_raw_modern_partition:
                unresolved_rows += 1
            if partition is None and not invalid_raw_modern_partition and isinstance(token_usage, dict):
                derived = compute_long_context_partition(
                    provider=resolved_provider,
                    model_key=resolved_model_key,
                    row_usage=normalized_usage,
                    token_usage=token_usage,
                )
                if derived is None:
                    unresolved_rows += 1
                else:
                    partition = _normalize_partition(derived)
            if partition is not None and openai_adjustment:
                lc_i, lc_c = partition["input_tokens"], partition["cached_tokens"]
                lc_w = partition.get("cache_creation_tokens")
                invalid = (
                    lc_i > usage_input or partition["output_tokens"] > usage_output
                    or lc_c > min(lc_i, usage_cached)
                    or usage_cached - lc_c > usage_input - lc_i
                    or (lc_w is not None and (
                        lc_w > min(priced_cache_write, max(lc_i - lc_c, 0))
                        or priced_cache_write - lc_w > max(usage_input - lc_i - (usage_cached - lc_c), 0)
                    ))
                )
                if invalid:
                    partition = None
                    unresolved_rows += 1
            if partition is not None:
                # Clamp to the aggregate so a stale or inconsistent partition can
                # never mint a negative base bucket.
                partition["input_tokens"] = min(partition["input_tokens"], usage_input)
                partition["output_tokens"] = min(partition["output_tokens"], usage_output)
                partition["cached_tokens"] = min(partition["cached_tokens"], usage_cached)
                long_context_applied = partition["input_tokens"] > 0 or partition["request_count"] > 0

        pricing_conditions.update(
            {
                "long_context_threshold_tokens": int(long_context_rule["threshold_tokens"]),
                "long_context_boundary": str(long_context_rule["boundary"]),
                "long_context_applied": long_context_applied,
                "long_context_input_multiplier": lc_input_multiplier if long_context_applied else 1.0,
                "long_context_cached_multiplier": lc_cached_multiplier if long_context_applied else 1.0,
                "long_context_output_multiplier": lc_output_multiplier if long_context_applied else 1.0,
            }
        )
        # Publish a cache-write multiplier ONLY when this model's verified card
        # actually states a write rate (gpt-5.6-* do; gpt-5.5's card has no
        # cache-write clause). The value is derived from that card, never assumed.
        base_input_rate = float(rate_card["input_per_million"])
        if explicit_write_rate is not None and base_input_rate > 0:
            pricing_conditions["cache_write_multiplier"] = explicit_write_rate / base_input_rate
        if partition is not None:
            pricing_conditions["long_context_request_count"] = partition["request_count"]
            pricing_conditions["long_context_input_tokens"] = partition["input_tokens"]
        if unresolved_rows:
            pricing_conditions["long_context_unresolved_rows"] = unresolved_rows
            accuracy_reasons.append("long_context_partition_unresolved")
        if long_context_applied and priced_cache_write > 0:
            # The cards publish a write premium for the long-context bucket, but the
            # engine can only reprice it when the model's long-context rule states the
            # write multiplier. Without one, write tokens keep the short-context write
            # rate while the input bucket was repriced, so the ordering is unverified —
            # and that holds for gated models too, not only for ungated ones. Tying
            # this disclosure to the absence of an adjustment silently certified an
            # understated write rate as soon as the tier gate widened.
            write_multiplier_declared = (
                long_context_rule is not None and "cache_write_multiplier" in long_context_rule
            )
            if not write_multiplier_declared:
                accuracy_reasons.append("long_context_cache_write_order_unverified")
            if openai_adjustment and not is_request_scope and (partition is None or "cache_creation_tokens" not in partition):
                accuracy_reasons.append(write_partition_accuracy_reason)

    if openai_adjustment and not is_request_scope and priced_cache_write > 0 and partition is None:
        accuracy_reasons.append(write_partition_accuracy_reason)

    # Which per-request source conditions does this payload actually preserve?
    proven_at_base = frozenset(conditions_proven_at_base or ())
    if not proven_at_base and isinstance(token_usage, dict):
        # Single entries carry their own observations; deriving them here mirrors how
        # the long-context partition is recovered for one ledger entry, so a
        # per-response receipt and the window that contains it agree on the caveats.
        observations = normalize_request_conditions(
            token_usage.get("request_conditions"), provider=resolved_provider
        )
        if observations:
            proven_at_base = _observed_conditions_at_base(
                provider=resolved_provider, observations=observations
            )
    preserved_conditions, unpreserved_conditions = _resolve_preserved_pricing_conditions(
        source_conditions=source_conditions,
        proven_at_base=proven_at_base,
        long_context_condition_preserved=(
            long_context_rule is not None and (is_request_scope or partition is not None)
        ),
        has_rate_schedule=model_has_rate_schedule(resolved_provider, resolved_model_key),
        is_request_scope=is_request_scope,
    )
    if openai_adjustment and not openai_adjustment["accuracy_reasons"]:
        for condition in ("cache_ttl", "service_tier", "regional_uplift_10pct"):
            if condition not in preserved_conditions:
                preserved_conditions.append(condition)
        unpreserved_conditions = [c for c in unpreserved_conditions if c not in preserved_conditions]
    if source_conditions:
        pricing_conditions["preserved_conditions"] = preserved_conditions
        pricing_conditions["unpreserved_conditions"] = unpreserved_conditions
    if is_request_scope:
        pricing_conditions.setdefault("request_scope_preserved", True)
    else:
        pricing_conditions["request_scope_preserved"] = bool(
            preserved_conditions or not source_conditions
        )
    if unpreserved_conditions and not is_request_scope:
        accuracy_reasons.append("aggregate_lost_request_pricing_conditions")

    # These providers price a request by properties the token sums do not carry. The
    # caveat is raised only for the ones this payload could not account for: a blanket
    # flag fired even when every contributing request had recorded the base value,
    # which made the estimate badge say nothing about the estimate.
    if resolved_provider == "grok":
        service_tier_preserved = "priority" in proven_at_base
        pricing_conditions["service_tier_preserved"] = service_tier_preserved
        if not service_tier_preserved:
            accuracy_reasons.append("service_tier_not_preserved")

    if resolved_provider == "anthropic":
        cache_ttl_preserved = "cache_ttl" in proven_at_base
        service_mode_preserved = "fast_mode" in proven_at_base
        pricing_conditions["cache_ttl_preserved"] = cache_ttl_preserved
        pricing_conditions["service_mode_preserved"] = service_mode_preserved
        if not (cache_ttl_preserved and service_mode_preserved):
            accuracy_reasons.append("anthropic_pricing_conditions_not_preserved")

    if usage_cache_write > 0 and cache_write_rate is None:
        accuracy_reasons.append("cache_write_rate_unavailable")
    # DeepSeek publishes a DAILY time-of-day rate window, not a dated promotion:
    # peak is 01:00-04:00 and 06:00-10:00 UTC Mon-Fri and off-peak is HALF of it.
    # contracts/rate_schedule.py can express only date-based windows, so the card
    # stores the PEAK row and this cost is a CEILING, not the exact charge — an
    # off-peak call really bills at half. Disclosing that is the difference between
    # an honest upper bound and a fabricated exact price.
    if resolved_provider in TIME_OF_DAY_CEILING_PROVIDERS:
        pricing_conditions["time_of_day_rate_window_modeled"] = False
        accuracy_reasons.append("deepseek_peak_offpeak_window_not_modeled")

    # A transport label ("custom", "openrouter") resolves to the vendor named by the
    # model, so the cost is the VENDOR's published rate. What that rate cannot say is
    # what the reseller adds on top — so the number is disclosed as the vendor rate,
    # not as the amount actually invoiced.
    if (provider or "").strip().lower() in TRANSPORT_PROVIDER_LABELS:
        pricing_conditions["rate_source_is_vendor_not_reseller"] = True
        accuracy_reasons.append("reseller_markup_unverified")

    if source in {"default_family", "default_provider"}:
        accuracy_reasons.append("model_or_provider_family_rate_used")
    elif source == "default_exact" and provenance is None:
        accuracy_reasons.append("verified_rate_card_provenance_missing")

    accuracy_status = _resolve_accuracy_status(
        source=source,
        accuracy_reasons=accuracy_reasons,
    )

    use_partitioned_pricing = (
        partition is not None
        and long_context_rule is not None
        and any(
            partition[key] > 0
            for key in ("input_tokens", "output_tokens", "cached_tokens")
        )
    )
    components, total_cost = _build_priced_components(
        use_partitioned_pricing=use_partitioned_pricing,
        usage_input=usage_input,
        usage_output=usage_output,
        usage_cached=usage_cached,
        priced_cache_write=priced_cache_write,
        partition=partition,
        input_rate=input_rate,
        output_rate=output_rate,
        cached_rate=cached_rate,
        cache_write_rate=cache_write_rate,
        cached_is_additive=cached_is_additive,
        lc_input_multiplier=lc_input_multiplier,
        lc_cached_multiplier=lc_cached_multiplier,
        lc_output_multiplier=lc_output_multiplier,
    )

    if openai_adjustment and partition is not None and "cache_creation_tokens" in partition:
        lc_input = min(partition["input_tokens"], usage_input)
        base_input = usage_input - lc_input
        lc_cached = min(partition["cached_tokens"], usage_cached, lc_input)
        base_cached = min(usage_cached - lc_cached, base_input)
        lc_write = min(partition["cache_creation_tokens"], priced_cache_write, max(lc_input - lc_cached, 0))
        base_write = min(priced_cache_write - lc_write, max(base_input - base_cached, 0))
        base_components, base_cost = _build_cost_components(
            usage_input=base_input, usage_output=usage_output - min(partition["output_tokens"], usage_output),
            usage_cached=base_cached, usage_cache_write=base_write,
            input_rate=input_rate, output_rate=output_rate, cached_rate=cached_rate,
            cache_write_rate=cache_write_rate, cached_is_additive=False,
        )
        lc_components, lc_cost = _build_cost_components(
            usage_input=lc_input, usage_output=min(partition["output_tokens"], usage_output),
            usage_cached=lc_cached, usage_cache_write=lc_write,
            input_rate=input_rate * lc_input_multiplier, output_rate=output_rate * lc_output_multiplier,
            cached_rate=cached_rate * lc_cached_multiplier if cached_rate is not None else None,
            cache_write_rate=cache_write_rate * lc_write_multiplier if cache_write_rate is not None else None,
            cached_is_additive=False, component_suffix="_long_context",
        )
        components, total_cost = base_components + lc_components, base_cost + lc_cost

    # Preserve the legacy status enum, but reserve `final` for an exact model rate
    # whose source and request-level pricing conditions are verifiable.
    payload["status"] = "final" if accuracy_status == "exact" else "estimated_family_rate"
    payload["accuracy_status"] = accuracy_status
    payload["accuracy_reasons"] = list(dict.fromkeys(accuracy_reasons))
    payload["pricing_conditions"] = pricing_conditions
    payload["rate_card_provenance"] = provenance
    payload["rate_card_source"] = source
    payload["rate_card"] = {
        "input_per_million": input_rate,
        "output_per_million": output_rate,
        "cached_input_per_million": cached_rate,
        "cache_write_per_million": cache_write_rate,
    }
    payload["components"] = components
    payload["cost_usd"] = round(total_cost, 12)
    payload["display_cost_usd"] = _format_usd(total_cost)

    return payload


def build_session_billing_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    total_entries = len(entries)
    priced_entries = 0
    final_entries = 0
    estimated_entries = 0
    unpriced_entries = 0
    total_cost = 0.0
    currency = "USD"

    for entry in entries:
        billing = entry.get("billing") if isinstance(entry, dict) else None
        if not isinstance(billing, dict):
            unpriced_entries += 1
            continue

        status = str(billing.get("status") or "")
        cost = billing.get("cost_usd")
        currency = str(billing.get("currency") or currency)

        if isinstance(cost, (int, float)):
            priced_entries += 1
            total_cost += float(cost)
            if status == "final":
                final_entries += 1
            elif status == "estimated_family_rate":
                estimated_entries += 1
            else:
                estimated_entries += 1
        else:
            unpriced_entries += 1

    if total_entries == 0:
        status = "empty"
    elif unpriced_entries == 0 and estimated_entries == 0:
        status = "final"
    elif priced_entries > 0:
        status = "partial"
    else:
        status = "unpriced"

    cost_value = round(total_cost, 12) if priced_entries > 0 else None
    coverage = round((priced_entries / total_entries) * 100.0, 2) if total_entries > 0 else 0.0

    return {
        "version": "v1",
        "scope": "session",
        "status": status,
        "currency": currency,
        "cost_usd": cost_value,
        "display_cost_usd": _format_usd(cost_value),
        "priced_entries": priced_entries,
        "final_entries": final_entries,
        "estimated_entries": estimated_entries,
        "unpriced_entries": unpriced_entries,
        "total_entries": total_entries,
        "coverage_percent": coverage,
        "rate_card_version": _RATE_CARD_VERSION,
    }


__all__ = [
    "build_token_billing_payload",
    "build_session_billing_summary",
]
