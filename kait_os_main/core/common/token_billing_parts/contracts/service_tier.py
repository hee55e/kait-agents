"""Service-tier pricing: what a non-Standard request costs, per model and per tier.

WHY THIS EXISTS
---------------
OpenAI publishes a SEPARATE PRICE TABLE per service tier (Standard, Fast, Batch,
Flex, Ultrafast). The engines already knew how to apply a tier multiplier — both
multiply input, output, cached and cache-write rates by it — but the multiplier was
a three-entry dict guarded by a four-model gate, so 9 of the 13 priced models
silently billed every Fast request at the Standard rate.

The gate was not the only defect. The multiplier itself was assumed uniform
("fast": "2"). Reading the pinned card row by row falsifies that:

    tier          distinct input-price ratios across the card
    standard      1.0                      (every model, by definition)
    batch         0.5                      (uniform — a single constant is correct)
    flex          0.5                      (uniform — a single constant is correct)
    fast          1.666667 / 1.7 / 1.75 / 2.0 / 2.5   (NOT uniform)
    ultrafast     3.0 / 6.0                (NOT uniform, and dated — see below)

So Fast must be a per-model value. A single 2.0 constant under-bills `gpt-5.5`
Fast by 20% (2.5x official) while still stamping the receipt "exact" — a wrong
number wearing a correct badge, which is the worst combination this billing layer
can produce.

WHY A MODEL ABSENT FROM THE TABLE IS NOT 1.0
--------------------------------------------
Every entry below is transcribed from a row the card actually publishes. A model
that is missing from a tier's entry has NO published price for that tier — the card
lists `gpt-5.5-pro`, `gpt-5.4-pro`, `gpt-5.4-nano` and `gpt-5.2-pro` under Batch and
Flex but not under Fast. Returning "1" for those would be an invented rate that
looks like a measured one. They return ``None`` instead, and the caller keeps the
Standard multiplier while disclosing that the tier was not priced.

ULTRAFAST IS DELIBERATELY ABSENT
--------------------------------
The card prices Ultrafast at 3.0x for `gpt-6.2-astra`/`gpt-6.2-sol` (a promotion
ending 2027-02-28 Pacific) and 6.0x for `gpt-6-astra`/`gpt-6.1-sol`, with
`gpt-6.3-astra` unsupported. Modelling that requires a dated window in
``rate_schedule.py``, which does not exist yet, and a promotion modelled as an
undated constant would keep charging 3.0x after it expires. Until the window is
built, Ultrafast stays unmodelled and every affected receipt says so through
``accuracy_reasons`` rather than quietly charging the wrong multiple.

WHY THE MULTIPLIERS ARE STRINGS
-------------------------------
Same contract as ``long_context.py`` and ``cache_write.py``: the display engine
prices in float and the settlement engine in Decimal, so each converts this exact
decimal literal itself. Handing one of them a float would let a display artifact
become a billed amount.
"""

from __future__ import annotations

from typing import Final

# Standard is the base row every other tier is a ratio OF, so its multiplier is 1
# for every model by definition rather than by transcription.
STANDARD_TIER_MULTIPLIER: Final[str] = "1"

# Verified 2026-12-12 against the pinned card
# (``official-rate-card-provenance-20261212/openai_pricing_ko-KR.md``), whose
# per-tier tables were parsed row by row and divided against the Standard row.
#
# ``gpt-4o-mini`` Fast is the card's own $0.15 -> $0.25, i.e. 5/3. The literal is
# that ratio at six decimals; the residual is below 3e-7 relative, far under the
# micro-USD the settlement engine rounds to.
#
# Batch and Flex are 0.5 for every row that publishes them, which is why they are a
# single literal here and not a per-model transcription: the card's own uniformity
# is the evidence. Their ABSENCE from an entry is still meaningful (gpt-6.2/6.3
# publish no Flex row at all).
_TIER_MULTIPLIERS: Final[dict[str, dict[str, dict[str, str]]]] = {
    "openai": {
        "gpt-4.1": {"fast": "1.75", "batch": "0.5"},
        "gpt-4.1-mini": {"fast": "1.75", "batch": "0.5"},
        "gpt-4o": {"fast": "1.7", "batch": "0.5"},
        "gpt-4o-mini": {"fast": "1.666667", "batch": "0.5"},
        "gpt-5.1": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.2": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.2-pro": {"batch": "0.5"},
        # Published in the card's 5-column grouped table, not the 11-column tier
        # tables: "Codex | gpt-5.3-codex | $3.50 | $28.00 | $0.35" under Fast against
        # $1.75 Standard. A parser that reads only the wide tables misses it.
        "gpt-5.3-codex": {"fast": "2"},
        "gpt-5.4": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.4-mini": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.4-nano": {"batch": "0.5", "flex": "0.5"},
        "gpt-5.4-pro": {"batch": "0.5", "flex": "0.5"},
        "gpt-5.5": {"fast": "2.5", "batch": "0.5", "flex": "0.5"},
        "gpt-5.5-pro": {"batch": "0.5", "flex": "0.5"},
        "gpt-5.6-luna": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.6-sol": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-5.6-terra": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-6-astra": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-6-luna": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-6-sol": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-6.1-sol": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        "gpt-6.1-terra": {"fast": "2", "batch": "0.5", "flex": "0.5"},
        # 6.2/6.3 publish no Flex row; 6.3 publishes no Ultrafast row either.
        "gpt-6.2-astra": {"fast": "2", "batch": "0.5"},
        "gpt-6.2-sol": {"fast": "2", "batch": "0.5"},
        "gpt-6.3-astra": {"fast": "2", "batch": "0.5"},
    },
}

# The API value OpenAI actually receives for a Fast request. `service_tier` on the
# wire is `priority`; "Fast" is the product and pricing name for that same mode
# (`_resolve_service_tier` performs this alias on the way out). Pricing must apply
# the same alias, or a Fast request arrives labelled `priority` and matches no row.
FAST_WIRE_ALIAS: Final[str] = "priority"


def _normalize_provider(provider: str | None) -> str:
    return str(provider or "").strip().lower()


def _normalize_model(model_key: str | None) -> str:
    return str(model_key or "").strip().lower()


def normalize_pricing_tier(tier: str | None) -> str | None:
    """Map a wire/observation tier onto the name the card prices it under.

    ``priority`` is the wire spelling of Fast, so it prices as ``fast`` for every
    model — not only the GPT-6 ones. ``default`` is the card's Standard row.
    """

    if not isinstance(tier, str):
        return None
    key = tier.strip().lower()
    if not key:
        return None
    if key == "default":
        return "standard"
    if key == FAST_WIRE_ALIAS:
        return "fast"
    return key


def service_tier_multiplier(
    provider: str | None,
    model_key: str | None,
    tier: str | None,
) -> str | None:
    """The card's price ratio for this model at this tier, or ``None`` if unpublished.

    ``None`` means the card publishes no row for this model at this tier. It is NOT
    the same as 1.0: the caller must keep the Standard multiplier and disclose that
    the tier went unpriced, because inventing a ratio would be indistinguishable
    from having verified one.
    """

    normalized_tier = normalize_pricing_tier(tier)
    if normalized_tier is None:
        return None
    if normalized_tier == "standard":
        # Standard is the base row for every model that has any published rate.
        rates = _TIER_MULTIPLIERS.get(_normalize_provider(provider))
        if not rates or _normalize_model(model_key) not in rates:
            return None
        return STANDARD_TIER_MULTIPLIER
    rates = _TIER_MULTIPLIERS.get(_normalize_provider(provider))
    if not rates:
        return None
    return rates.get(_normalize_model(model_key), {}).get(normalized_tier)


def modeled_service_tier_models(provider: str | None) -> frozenset[str]:
    """Models whose service tiers this module can price."""

    return frozenset(_TIER_MULTIPLIERS.get(_normalize_provider(provider), {}))


def modeled_service_tiers(provider: str | None, model_key: str | None) -> frozenset[str]:
    """Tiers the card publishes for one model, Standard included."""

    rates = _TIER_MULTIPLIERS.get(_normalize_provider(provider), {})
    entry = rates.get(_normalize_model(model_key))
    if not entry:
        return frozenset()
    return frozenset({"standard", *entry})


__all__ = [
    "FAST_WIRE_ALIAS",
    "STANDARD_TIER_MULTIPLIER",
    "modeled_service_tier_models",
    "modeled_service_tiers",
    "normalize_pricing_tier",
    "service_tier_multiplier",
]
