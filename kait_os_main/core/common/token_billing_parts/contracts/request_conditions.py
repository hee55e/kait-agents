"""Measured per-request pricing conditions: proving a surcharge did NOT apply.

WHY THIS EXISTS
---------------
A verified rate card is not enough to price a window exactly. Several cards attach
surcharges to properties of the REQUEST rather than to the token counts:

* Anthropic pricing lists separate rates for 1h cache writes, batch, fast mode and
  non-default inference geography.
* xAI pricing lists separate rates for priority service tier, batch, and
  server-side tool calls.
* The OpenAI GPT-5.5 card lists a regional uplift.

Summing 30 days of tokens throws those properties away, so the aggregate could only
say "conditions not preserved" and mark every affected model a conditional estimate.
That verdict was correct but uninformative: it fired for every Anthropic and xAI row
regardless of what was actually sent, which made the estimate badge carry no signal.

WHAT THIS MODULE ADDS
---------------------
The runtime KNOWS these properties — it builds the request. So each provider records
what it actually sent as a small set of observations, derived from the OUTGOING
REQUEST rather than from configuration lookups, and that record is persisted next to
the usage it explains. A window aggregate can then state, with evidence, "every
request in this window was at the base rate for this condition", and price it exactly.

This proves ABSENCE of a surcharge, never its amount. A condition observed away from
base (a 1h cache write, a priority request) is reported as such and keeps the model a
conditional estimate: the aggregate still cannot say WHICH tokens carried it.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
``cache_write_1.25x`` (OpenAI GPT-5.6 cards) is absent because it is not observable:
those APIs never report how many tokens were written to cache, so no request-side
record can decide it. Leaving it out keeps those models honestly conditional instead
of promoting them on an assumption — the distinction this whole module exists to make.

UNKNOWN IS NOT BASE
-------------------
A row with no stamped observations is unknown, never assumed base. Readers must count
unknown rows and keep the affected condition unpreserved, exactly as a missing
long-context partition keeps its tokens at the base rate with a disclosed count.

THE DRIFT GUARD
---------------
``REQUEST_CONDITION_RULES_VERSION`` fingerprints the vocabulary AND the base values.
Changing what counts as "base" must invalidate previously stamped rows, because their
stored verdicts were computed against the old definition.
"""

from __future__ import annotations

import json
from hashlib import blake2b
from typing import Any, Final

# Marker for a condition whose observations disagree within one persisted entry (a
# turn rollup spanning requests that were not all at base). Distinct from "absent":
# absent means never observed, mixed means observed and NOT uniformly at base.
MIXED_OBSERVATION: Final[str] = "__mixed__"

# The observation each provider records when NO surcharge applies. A condition is
# provable only if it appears here; anything absent stays unpreserved forever, which
# is the honest outcome for properties the provider never discloses.
_BASE_OBSERVATIONS: Final[dict[str, dict[str, Any]]] = {
    "anthropic": {
        # Anthropic prices 1h cache writes above the default 5m ephemeral write.
        "cache_ttl": "5m",
        "batch": False,
        "fast_mode": False,
        "inference_geo": "global",
    },
    "grok": {
        "batch": False,
        "priority": False,
        "server_side_tools": False,
    },
    "openai": {
        "batch": False,
        "regional_uplift_10pct": False,
        # Fast is priced per model (contracts/service_tier.py), so a rate cannot be
        # certified without knowing which tier served the request. "standard" is the
        # base because a request that selects no tier is billed at the card's Standard
        # row — that is the default, not an assumption about the account.
        "service_tier": "standard",
        # The cache-write column doubles under extended retention, and the default
        # window is 30m. Registering it here is what lets the provider record the
        # retention it actually sent; without it normalize_request_conditions would
        # drop that observation and a 12h request would be priced at the 30m write rate.
        "cache_ttl": "30m",
    },
}


def _fingerprint_condition_vocabulary() -> str:
    """Fingerprint of which conditions are provable and what counts as base.

    Both halves matter: adding a condition changes which rows can be promoted, and
    editing a base value changes the verdict a stored observation implies.
    """

    payload = json.dumps(_BASE_OBSERVATIONS, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return blake2b(payload.encode("utf-8"), digest_size=6).hexdigest()


REQUEST_CONDITION_RULES_VERSION: Final[str] = _fingerprint_condition_vocabulary()


def measurable_conditions(provider: str | None) -> frozenset[str]:
    """Conditions this provider's request path is able to observe."""

    return frozenset(_BASE_OBSERVATIONS.get(str(provider or "").strip().lower(), {}))


def _normalize_value(value: Any) -> Any:
    """Reduce an observation to a JSON-stable scalar, or None if unusable."""

    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        stripped = value.strip().lower()
        return stripped or None
    if isinstance(value, (int, float)):
        return value
    return None


def normalize_request_conditions(
    raw: Any,
    *,
    provider: str | None = None,
) -> dict[str, Any]:
    """Keep only observations this provider is defined to be able to make.

    Filtering by provider is what stops a client-supplied blob from minting a verdict
    for a condition the request path never inspects.
    """

    if not isinstance(raw, dict):
        return {}

    allowed = measurable_conditions(provider) if provider is not None else None
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        name = key.strip()
        if not name or (allowed is not None and name not in allowed):
            continue
        cleaned = _normalize_value(value)
        if cleaned is None:
            continue
        normalized[name] = cleaned
    return normalized


def merge_request_conditions(
    base: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    """Combine observations from requests that share one persisted entry.

    Disagreement becomes ``MIXED_OBSERVATION`` rather than a winner: when a rollup
    holds one base request and one priority request, neither verdict describes the
    entry, and only "not uniformly base" is true of it.
    """

    left = base if isinstance(base, dict) else {}
    right = incoming if isinstance(incoming, dict) else {}
    if not left:
        return dict(right)
    if not right:
        return dict(left)

    merged: dict[str, Any] = {}
    for name in set(left) | set(right):
        if name not in left or name not in right:
            # Observed for only part of the entry — it cannot speak for the whole.
            merged[name] = MIXED_OBSERVATION
            continue
        merged[name] = left[name] if left[name] == right[name] else MIXED_OBSERVATION
    return merged


def conditions_proven_at_base(
    *,
    provider: str | None,
    observations: dict[str, Any] | None,
) -> frozenset[str]:
    """Conditions this entry proves carried no surcharge."""

    base_values = _BASE_OBSERVATIONS.get(str(provider or "").strip().lower())
    if not base_values or not isinstance(observations, dict):
        return frozenset()

    return frozenset(
        name
        for name, expected in base_values.items()
        if name in observations and observations[name] == expected
    )


# Persisted form: a delimited, sorted membership string. The leading and trailing
# delimiters let a reader test membership with an unambiguous ``LIKE '%|name|%'`` on
# any SQL dialect, without arrays that SQLite lacks. Empty string means "stamped, and
# nothing was proven"; NULL means "never stamped".
#
# The delimiter is deliberately NOT a comma: aggregating the distinct verdicts of a
# window uses ``group_concat(DISTINCT …)``, whose separator SQLite fixes at a comma
# and refuses to override. Sharing that character would make the two nesting levels
# impossible to tell apart when parsing the aggregate back.
_DELIMITER: Final[str] = "|"


def encode_conditions_at_base(conditions: frozenset[str] | set[str] | None) -> str:
    """Render a proven-at-base set for storage."""

    if not conditions:
        return _DELIMITER
    return _DELIMITER + _DELIMITER.join(sorted(conditions)) + _DELIMITER


def decode_conditions_at_base(encoded: str | None) -> frozenset[str] | None:
    """Read a stored membership string; ``None`` means the row was never stamped."""

    if not isinstance(encoded, str):
        return None
    return frozenset(part for part in encoded.split(_DELIMITER) if part)


def intersect_encoded_conditions(encoded_variants: list[str | None] | None) -> frozenset[str]:
    """Conditions proven at base by EVERY row in an aggregate.

    A single unstamped row (``None``) collapses the result to empty: the window can
    only claim a condition when nothing in it is unaccounted for.
    """

    if not encoded_variants:
        return frozenset()

    result: frozenset[str] | None = None
    for encoded in encoded_variants:
        decoded = decode_conditions_at_base(encoded)
        if decoded is None:
            return frozenset()
        result = decoded if result is None else (result & decoded)
        if not result:
            return frozenset()
    return result or frozenset()


def conditions_proven_across_window(
    *,
    aggregated_variants: str | None,
    unstamped_rows: int,
) -> frozenset[str]:
    """Conditions every row of a window aggregate proves were at the base rate.

    ``aggregated_variants`` is the comma-joined set of DISTINCT membership strings the
    grouping query returned. ``unstamped_rows`` counts rows carrying no verdict at
    all; a single one voids every claim, because a window can only assert a surcharge
    was absent when nothing in it is unaccounted for.
    """

    if unstamped_rows > 0 or not isinstance(aggregated_variants, str):
        return frozenset()
    variants = [variant for variant in aggregated_variants.split(",") if variant]
    if not variants:
        return frozenset()
    return intersect_encoded_conditions(list(variants))


__all__ = [
    "MIXED_OBSERVATION",
    "conditions_proven_across_window",
    "REQUEST_CONDITION_RULES_VERSION",
    "conditions_proven_at_base",
    "decode_conditions_at_base",
    "encode_conditions_at_base",
    "intersect_encoded_conditions",
    "measurable_conditions",
    "merge_request_conditions",
    "normalize_request_conditions",
]
