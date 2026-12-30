"""Cache-write pricing: what an UNLISTED cache-write bucket costs, and who may derive it.

WHY THIS EXISTS
---------------
The sha-pinned Anthropic snapshot publishes a 5m-cache-write column for every model
it lists AND the rule that generates it: "5-minute cache write | 1.25x base input
price" (``anthropic_pricing.md``, pinned in ``rate_card_provenance.py``). Six cards
in ``constants.py`` were transcribed without that column, so the rate has to be
derived at read time.

It was derived in ONE of the two engines. The dashboard (float,
``flows/payloads.py``) applied the 1.25x default; the settlement engine (Decimal,
``core/cost_control/pricing.py``) read the missing key as ``None`` and priced every
cache-write token at ZERO — 55,500 vs 5,500 micro-USD on identical claude-haiku-4-5
usage, a 10.1x gap between the number shown and the number billed. A fallback that
lives inside one consumer is not a rule; it is that consumer's private opinion. It
lives here now, and both engines ask this module.

WHY THE MULTIPLIER IS A STRING
------------------------------
The engines price in different numeric types on purpose: float for display, Decimal
for money. Handing them a float would make the settlement engine round a display
artifact into a billed amount. Each converts this exact decimal literal itself —
the same contract ``long_context.py`` already uses for its multipliers.

WHY NOT EVERY PROVIDER
----------------------
1.25x is a clause in Anthropic's card, not an industry constant. Providers whose
cards publish no cache-write price get ``None`` here, and under subset semantics
their cache-creation tokens stay inside fresh input, where they are already billed
once at the input rate. Inventing a surcharge for them would be the mirror image of
the bug above.
"""

from __future__ import annotations

from typing import Final

from kait_os_main.core.common.token_billing_parts.contracts.constants import (
    _DEFAULT_RATE_CARD,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_card_provenance import (
    get_rate_card_provenance,
)
from kait_os_main.core.common.token_billing_parts.contracts.service_tier import (
    modeled_service_tier_models,
    normalize_pricing_tier,
    service_tier_multiplier,
)

# "| 5-minute cache write | 1.25x base input price |" — anthropic_pricing.md.
# (The 1h write is 2x, but the billing layer only ever sees a flat cache_creation
# count with no TTL attached, so writes price at the 5m default and the
# `cache_ttl` source condition discloses that the TTL was not preserved.)
CACHE_WRITE_5M_MULTIPLIER: Final[str] = "1.25"

# Providers whose verified card states its cache-write price as a multiple of base
# input, so a card entry that omits the column can be completed instead of dropped.
#
# Deliberately NOT ``ADDITIVE_CACHE_PROVIDERS``. That set answers an ACCOUNTING
# question — does input_tokens already exclude the cache buckets? This one answers a
# PRICING question — does this provider's card let us price a write it did not list?
# They hold the same single member today and are free to diverge without one silently
# redefining the other.
CACHE_WRITE_DEFAULT_PROVIDERS: Final[frozenset[str]] = frozenset({"anthropic"})

RATE_SOURCE_CARD: Final[str] = "rate_card"
RATE_SOURCE_PROVIDER_DEFAULT: Final[str] = "provider_default_5m_multiplier"
RATE_SOURCE_UNAVAILABLE: Final[str] = "unavailable"


def cache_write_multiplier_for(provider: str | None) -> str | None:
    """The base-input multiplier that prices an unlisted cache write, or ``None``.

    Callers multiply in their own numeric type: ``float(...)`` for the display
    engine, ``Decimal(...)`` for the settlement engine.
    """

    key = str(provider or "").strip().lower()
    return CACHE_WRITE_5M_MULTIPLIER if key in CACHE_WRITE_DEFAULT_PROVIDERS else None


def cache_write_rate_source(provider: str | None, *, explicit_rate: object) -> str:
    """Where a resolved cache-write rate came from — the card, the default, or nowhere.

    Published in ``pricing_conditions`` by both engines so a derived rate is legible
    as derived. The silent derivation is what let the two engines disagree unnoticed.
    """

    if explicit_rate is not None:
        return RATE_SOURCE_CARD
    if cache_write_multiplier_for(provider) is not None:
        return RATE_SOURCE_PROVIDER_DEFAULT
    return RATE_SOURCE_UNAVAILABLE


__all__ = [
    "CACHE_WRITE_5M_MULTIPLIER",
    "CACHE_WRITE_DEFAULT_PROVIDERS",
    "RATE_SOURCE_CARD",
    "RATE_SOURCE_PROVIDER_DEFAULT",
    "RATE_SOURCE_UNAVAILABLE",
    "cache_write_multiplier_for",
    "cache_write_rate_source",
]


def modern_openai_pricing_adjustments(provider, model_key, observations=None):
    """Exact decimal literals shared by float display and Decimal settlement.

    Observations must describe the actual request, not a guessed account default.
    Unknown/conflicting values retain Standard/30m reference rates with caveats.
    No multiplication of Fast with Batch/Flex: those are alternative modes.
    """
    if provider != "openai":
        return None
    if model_key not in modeled_service_tier_models(provider):
        return None
    is_gpt62 = model_key in {"gpt-6.2-astra", "gpt-6.2-sol"}
    is_gpt63 = model_key == "gpt-6.3-astra"
    raw = observations if isinstance(observations, dict) else {}

    # Which observations can actually move THIS model's price. The card prices tiers
    # per model (service_tier.py) and charges a cache write, a residency uplift or a
    # batch discount only where it publishes those rows. Demanding an observation that
    # cannot change this model's number would attach a caveat to a rate that is already
    # exact: gpt-4.1 publishes no write column and no residency clause, so requiring
    # cache_ttl/regional_uplift_10pct for it would demote a correct Standard rate to an
    # estimate. Derive each requirement from the card entry instead of from habit.
    rates = _DEFAULT_RATE_CARD.get(provider, {}).get(model_key, {})
    declared = frozenset(
        (get_rate_card_provenance(provider, model_key) or {}).get("pricing_conditions") or ()
    )
    publishes_write_price = "cache_write_per_million" in rates
    charges_regional_uplift = "regional_uplift_10pct" in declared
    required = ["service_tier"]
    if publishes_write_price:
        required.append("cache_ttl")
    if charges_regional_uplift:
        required.append("regional_uplift_10pct")

    ttl = raw.get("cache_ttl")
    ttl = ttl if isinstance(ttl, str) else None
    # An absent observation is the card's DEFAULT, not an unknown. That is factually
    # true for both properties here: every modeled model publishes a Standard row and a
    # request selecting no tier is billed at it, and a request that asks for no cache
    # retention gets the default 30m write window — the column this engine prices.
    # The one way to leave that window is to configure extended retention, and the
    # provider observes the retention it actually sends (see
    # _observe_pricing_conditions), so a 12h request arrives here as "12h" rather than
    # as an absence. A value that IS present but unrecognized ("unknown", a 24h legacy
    # retention) still fails closed below.
    tier = normalize_pricing_tier(raw.get("service_tier")) or "standard"
    batch = raw.get("batch")
    malformed_batch = batch is not None and type(batch) is not bool
    if batch is True:
        tier = "batch" if tier in (None, "batch") else "conflicting"
    elif batch is False and tier == "batch":
        tier = "conflicting"
    regional = raw.get("regional_uplift_10pct")
    known_ttl = (not publishes_write_price) or ttl in (None, "30m", "12h")
    multiplier = service_tier_multiplier(provider, model_key, tier)
    known_tier = multiplier is not None
    if multiplier is None:
        # Unpublished tier: keep the Standard reference rate and disclose the gap.
        multiplier = "1"
    known_region = (not charges_regional_uplift) or type(regional) is bool
    # Regional x tier composition is not stated in the card. Preserve both known
    # values but do not certify an invented combined discount/uplift as exact.
    combined = regional is True and tier in ("batch", "flex", "fast")
    # Return regional separately so each engine composes in its own numeric type.
    # GPT-6.2/6.3 have reference pricing, never an exact monetary claim: per-breakpoint
    # TTLs and discounted completion windows are not preserved end-to-end. GPT-6.2 also
    # carries an unpreserved Pacific Ultrafast cutover; GPT-6.3 has no Ultrafast mode at
    # all, so it must not inherit that condition. Never guess either from a UTC day or
    # aggregate count.
    if is_gpt62:
        reasons = ["gpt62_extended_pricing_conditions_unpreserved"]
    elif is_gpt63:
        reasons = ["gpt63_extended_pricing_conditions_unpreserved"]
    else:
        reasons = []
    if not (known_ttl and known_tier and known_region) or combined or malformed_batch:
        if is_gpt62:
            reasons.append("gpt62_pricing_conditions_not_preserved")
        elif is_gpt63:
            reasons.append("gpt63_pricing_conditions_not_preserved")
        elif model_key == "gpt-6.1-terra":
            reasons.append("terra_pricing_conditions_not_preserved")
        else:
            reasons.append("openai_pricing_conditions_not_preserved")
    return {
        "write_ttl_multiplier": "2" if ttl == "12h" else "1",
        "tier_multiplier": multiplier,
        "regional_multiplier": "1.1" if regional is True and not combined else "1",
        "accuracy_reasons": reasons,
        "reference_estimate_not_guaranteed_ceiling": bool(reasons),
        "observed_conditions": {
            "cache_ttl": ttl,
            "service_tier": tier,
            "regional_uplift_10pct": regional,
            "batch": batch,
        },
        "required_conditions": required,
        "reference_basis": "Standard/30m for unknown conditions; combined regional and nonstandard tier unverified",
    }


def modern_openai_request_observations(token_usage):
    """A rollup's conditions are known only if EVERY priced request observed them.

    Generic legacy merge treats an empty object as accumulator initialization. Do
    not let that upgrade a missing-contributor observation into an exact Terra rate.
    """
    if not isinstance(token_usage, dict):
        return {}
    iterations = token_usage.get("iterations")
    if not isinstance(iterations, list) or len(iterations) < 2:
        raw = token_usage.get("request_conditions")
        return raw if isinstance(raw, dict) else {}
    keys = ("cache_ttl", "service_tier", "regional_uplift_10pct", "batch")
    result = {}
    for key in keys:
        values = [row.get("request_conditions", {}).get(key) if isinstance(row, dict)
                  and isinstance(row.get("request_conditions", {}), dict) else None for row in iterations]
        if values and values[0] is not None and all(v == values[0] and type(v) is type(values[0]) for v in values):
            result[key] = values[0]
    return result


def terra_pricing_adjustments(provider, model_key, observations=None):
    """Compatibility entrypoint; retain Terra-only behavior for existing callers."""
    if model_key != "gpt-6.1-terra":
        return None
    return modern_openai_pricing_adjustments(provider, model_key, observations)


def terra_request_observations(token_usage):
    """Compatibility alias for the shared all-contributors observation contract."""
    return modern_openai_request_observations(token_usage)
