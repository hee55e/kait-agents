"""Long-context pricing conditions: which models reprice a request by its prompt size.

WHY THIS EXISTS
---------------
Several verified rate cards price a request DIFFERENTLY once its prompt crosses a
size threshold, and the surcharge applies to the FULL request, not the excess:

* OpenAI GPT-5.6 model cards: "Prompts with >272K input tokens are priced at 2x
  input and 1.5x output for the full request." The cards do not state a long-context
  rate for cached input, so cached tokens keep the base rate here — a deliberate
  under-claim rather than an invented number.
* OpenAI GPT-5.5 model card: same >272K clause ("... for the full session for
  standard, batch, and flex").
* xAI pricing: two-row tables per model (for example, "grok-4.7 (< 200k
  prompt tokens)" / "grok-4.7 (>= 200k prompt tokens)") with input, cached
  input AND output all doubled,
  and the footnote "requests whose prompt reaches the listed token threshold are
  billed at the higher rate for all tokens in the request".

Snapshots for every clause above live in
``workbench/reports/dashboard-control-plane/official-rate-card-provenance-20260731/`` and are
pinned by sha256 in ``rate_card_provenance.py``.
The additive Grok 4.6 pricing snapshot lives separately in
``workbench/reports/dashboard-control-plane/official-rate-card-provenance-20260812/`` and is
pinned by the same provenance SSOT.
The additive Grok 4.7 pricing snapshot lives separately in
``workbench/reports/dashboard-control-plane/official-rate-card-provenance-20260929/`` and is
pinned by the same provenance SSOT.

THE AGGREGATION PROBLEM, AND THE PARTITION
------------------------------------------
The condition is decidable only per REQUEST, so a token sum over a 30-day window
cannot be priced correctly on its own — that is exactly the
``aggregate_lost_request_pricing_conditions`` accuracy reason. The fix is to carry a
*partition* next to every aggregate: "of these tokens, this many came from requests
that individually crossed the threshold". Summing partitions is valid because each
request's surcharge is linear in its own tokens.

One ledger entry is NOT always one request. Live streaming writes one entry per
recursion iteration (entry == request), but recovery/rollup paths write one entry per
TURN whose ``token_usage.iterations`` array holds the per-request records and whose
row totals equal the array's sum (measured on the live window: 3,621 of 3,621 such
entries matched the sum exactly; zero ambiguous). ``extract_request_usage_records``
encodes that discriminator and fails to ``None`` — never to a guess — when an entry
carries an iterations array it cannot reconcile.

THE DRIFT GUARD
---------------
Stored partitions are only as good as the vocabulary that produced them (model sets,
thresholds, boundary semantics). ``LONG_CONTEXT_PARTITION_RULES_VERSION`` fingerprints
exactly that vocabulary: editing any of it changes the version and marks previously
stamped rows detectably stale. Multipliers are deliberately EXCLUDED from the
fingerprint — they are applied at read time by the pricing SSOT, so changing a
multiplier must not invalidate stored partitions.
"""

from __future__ import annotations

import json
from hashlib import blake2b
from typing import Any, Final

# Boundary semantics are part of the verified card text: OpenAI charges strictly
# ABOVE 272K ("prompts with >272K"), xAI charges AT the threshold ("reaches the
# listed token threshold" / ">= 200k prompt tokens").
_BOUNDARY_EXCLUSIVE: Final[str] = "exclusive"
_BOUNDARY_INCLUSIVE: Final[str] = "inclusive"

_LONG_CONTEXT_RULES: Final[dict[str, dict[str, Any]]] = {
    "openai": {
        # Verified 2026-12-12 against the official pricing page, which publishes BOTH
        # a short- and a long-context column for every flagship row. Reading the two
        # columns against each other is what corrects this rule:
        #   gpt-5.6-sol  cached 0.50 -> 1.00 (2x), 30m write 6.25 -> 12.50 (2x)
        #   gpt-5.4      cached 0.25 -> 0.50 (2x)
        #   gpt-5.5-pro  input  30   -> 60   (2x), output 180 -> 270 (1.5x)
        # The rule previously held `cached_multiplier` at "1" for gpt-5.6-* on the
        # stated ground that "the cards do not state a long-context rate for cached
        # input". That ground is now false: the page states it for every one of these
        # rows. Keeping cached at base under-billed each cached long-context token by
        # half — the exact under-claim the old comment was trying to avoid became an
        # over-claim of accuracy once the card caught up.
        #
        # `cache_write_multiplier` is deliberately NOT set here, for a reason that is
        # about mechanism rather than money. The key is read in two places:
        #   1. it scales the long-context write bucket, and
        #   2. `compute_long_context_partition` treats its PRESENCE as a demand that
        #      output, cached and write buckets all reconcile per iteration.
        # Job 2 is the problem. OpenAI usage carries no per-request
        # `cache_creation_tokens`, so a multi-iteration rollup becomes "partition
        # unknown", `use_partitioned_pricing` turns False, and the whole turn is
        # priced at the BASE rate — trading away the 2x input and 1.5x output
        # long-context charge to gain a multiplier on a bucket that is always empty.
        # This was measured, not assumed: adding the key to gpt-5.6-sol made the same
        # 3-iteration rollup that gpt-6.1-terra already returned None for.
        #
        # So the long-context write column is disclosed as unobservable instead
        # (`cache_write_rate_unavailable`, and `cache_write_1.25x` stays in
        # unpreserved_conditions), which is the honest reading of a provider that
        # never reports the bucket. The four rows that publish no write price at all
        # (gpt-5.5, gpt-5.5-pro, gpt-5.4, gpt-5.4-pro) therefore behave identically to
        # the ones that do, and that equivalence is intended.
        "models": frozenset(
            {
                "gpt-6.3-astra",
                "gpt-6.2-astra",
                "gpt-6.2-sol",
                "gpt-6.1-terra",
                "gpt-6.1-sol",
                "gpt-6-sol",
                "gpt-6-astra",
                "gpt-6-luna",
                "gpt-5.6-sol",
                "gpt-5.6-terra",
                "gpt-5.6-luna",
                "gpt-5.5",
                "gpt-5.5-pro",
                "gpt-5.4",
                "gpt-5.4-pro",
            }
        ),
        "threshold_tokens": 272_000,
        "boundary": _BOUNDARY_EXCLUSIVE,
        "input_multiplier": "2",
        "cached_multiplier": "2",
        "output_multiplier": "1.5",
    },
    "grok": {
        "models": frozenset(
            {
                "grok-4.7",
                "grok-4.6",
                "grok-4.5",
                "grok-4.3",
                "grok-build-0.1",
                "grok-4.20-0309-reasoning",
                "grok-4.20-0309-non-reasoning",
                "grok-4.20-multi-agent-0309",
            }
        ),
        "threshold_tokens": 200_000,
        "boundary": _BOUNDARY_INCLUSIVE,
        "input_multiplier": "2",
        "cached_multiplier": "2",
        "output_multiplier": "2",
    },
}



# Model-specific overrides precede the historical provider rule.
#
# This table is deliberately limited to the four rows that already carried it. Extending
# `cache_write_multiplier` to more OpenAI rows was tried on 2026-12-12 and REVERTED,
# because that key does two jobs and only one of them is about money:
#   1. it scales the long-context write bucket, and
#   2. `compute_long_context_partition` treats its PRESENCE as a demand that output,
#      cached and write buckets all reconcile per iteration, returning None otherwise.
# Job 2 is what bites. A multi-iteration rollup whose per-iteration records carry no
# `cache_creation_tokens` (the normal shape) becomes "partition unknown",
# `use_partitioned_pricing` turns False, and the WHOLE turn is priced at the base rate —
# losing the 2x input and 1.5x output long-context charge in order to gain a write
# multiplier on a bucket that is usually empty. Measured on one 3-iteration rollup:
# gpt-5.6-sol returned None after the key was added, and gpt-6.1-terra returned None
# because it already had it. The provider rule therefore carries no write multiplier and
# the per-row long-context write column is disclosed as unobservable instead
# (`cache_write_rate_unavailable`, `cache_write_1.25x` in unpreserved_conditions).
_MODEL_LONG_CONTEXT_RULES: Final[dict[tuple[str, str], dict[str, Any]]] = {
    **{
        ("openai", model): {
            "models": frozenset({model}),
            "threshold_tokens": 272_000,
            "boundary": _BOUNDARY_EXCLUSIVE,
            "input_multiplier": "2",
            "cached_multiplier": "2",
            "cache_write_multiplier": "2",
            "output_multiplier": "1.5",
        }
        for model in ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra")
    },
    ("openai", "gpt-6.1-terra"): {
        "models": frozenset({"gpt-6.1-terra"}),
        "threshold_tokens": 272_000,
        "boundary": _BOUNDARY_EXCLUSIVE,
        "input_multiplier": "2",
        "cached_multiplier": "2",
        "cache_write_multiplier": "2",
        "output_multiplier": "1.5",
    },
}


def _fingerprint_partition_vocabulary() -> str:
    """Fingerprint of everything that decides WHICH tokens land in the partition.

    Covers model membership, thresholds and boundary semantics; excludes multipliers,
    which only decide what the partition COSTS and are applied at read time.
    """

    payload = json.dumps(
        {
            provider: {
                "models": sorted(rule["models"]),
                "threshold_tokens": rule["threshold_tokens"],
                "boundary": rule["boundary"],
            }
            for provider, rule in sorted({
                **_LONG_CONTEXT_RULES,
                **{f"{provider}/{model}": rule for (provider, model), rule in _MODEL_LONG_CONTEXT_RULES.items()},
            }.items())
        },
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return blake2b(payload.encode("utf-8"), digest_size=6).hexdigest()


LONG_CONTEXT_PARTITION_RULES_VERSION: Final[str] = _fingerprint_partition_vocabulary()


def get_long_context_rule(provider: str | None, model_key: str | None) -> dict[str, Any] | None:
    """Return the long-context rule for a RESOLVED (provider, model_key), or None."""

    provider_key = str(provider or "").strip().lower()
    model = str(model_key or "").strip().lower()
    rule = _MODEL_LONG_CONTEXT_RULES.get((provider_key, model)) or _LONG_CONTEXT_RULES.get(provider_key)
    if not rule:
        return None
    if str(model_key or "").strip().lower() not in rule["models"]:
        return None
    return rule


def long_context_applies(rule: dict[str, Any] | None, input_tokens: int) -> bool:
    """Whether a single request with this prompt size is billed at the long-context rate."""

    if not rule:
        return False
    threshold = int(rule["threshold_tokens"])
    if rule["boundary"] == _BOUNDARY_INCLUSIVE:
        return input_tokens >= threshold
    return input_tokens > threshold


def extract_request_usage_records(
    *,
    row_usage: dict[str, Any] | None,
    token_usage: dict[str, Any] | None,
) -> list[dict[str, int]] | None:
    """Split one ledger entry into its per-REQUEST usage records.

    Returns:
    * ``[entry usage]`` when the entry is a single request (no iterations array).
    * the normalized per-iteration totals when the entry is a turn rollup — accepted
      ONLY when the iteration inputs sum exactly to the entry's input, the invariant
      every observed rollup satisfies.
    * ``None`` when an iterations array exists but cannot be reconciled. Callers must
      treat that as "partition unknown", never as "one big request": misreading a
      rollup as a single request would bill an entire turn at the long-context rate
      because its SUM crossed the threshold, which is precisely the error this module
      exists to prevent.
    """

    # Resolve the public facade on use: its payload builders also depend on billing.
    from kait_os_main.core.common.token_usage import normalize_usage_payload

    normalized_row = normalize_usage_payload(row_usage if isinstance(row_usage, dict) else {})
    iterations = token_usage.get("iterations") if isinstance(token_usage, dict) else None

    if not isinstance(iterations, list) or len(iterations) < 2:
        return [normalized_row] if normalized_row else None

    records: list[dict[str, int]] = []
    for element in iterations:
        if not isinstance(element, dict):
            return None
        totals = element.get("totals")
        normalized = normalize_usage_payload(totals if isinstance(totals, dict) else {})
        if not normalized:
            return None
        records.append(normalized)

    if not records:
        return None

    iterations_input_sum = sum(int(record.get("input_tokens", 0) or 0) for record in records)
    row_input = int(normalized_row.get("input_tokens", 0) or 0)
    if iterations_input_sum != row_input:
        return None
    return records


def compute_long_context_partition(
    *,
    provider: str | None,
    model_key: str | None,
    row_usage: dict[str, Any] | None,
    token_usage: dict[str, Any] | None,
) -> dict[str, int] | None:
    """Sum the tokens of this entry's requests that individually cross the threshold.

    Returns ``{"input_tokens", "output_tokens", "cached_tokens", "request_count"}``,
    all zero when the model has no long-context condition (vacuously exact), or
    ``None`` when the entry's request records cannot be reconstructed — the caller
    must persist NULLs so readers can count the entry as unresolved instead of
    silently pricing it at the base rate.
    """

    rule = get_long_context_rule(provider, model_key)
    if rule is None:
        return {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "request_count": 0}

    records = extract_request_usage_records(row_usage=row_usage, token_usage=token_usage)
    if records is None:
        return None

    if "cache_write_multiplier" in rule:
        # Terra exact attribution requires every priced bucket, not merely input,
        # to reconcile. Missing per-iteration writes are unknown, never zero.
        from kait_os_main.core.common.token_usage import normalize_usage_payload
        normalized_row = normalize_usage_payload(row_usage or {})
        iterations = token_usage.get("iterations") if isinstance(token_usage, dict) else None
        if isinstance(iterations, list) and len(iterations) >= 2:
            for key in ("output_tokens", "cached_tokens", "cache_creation_tokens"):
                if any(key not in record for record in records):
                    return None
                if sum(int(record.get(key, 0) or 0) for record in records) != int(normalized_row.get(key, 0) or 0):
                    return None

    partition = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "request_count": 0}
    tracks_writes = "cache_write_multiplier" in rule
    if tracks_writes:
        partition["cache_creation_tokens"] = 0
    for record in records:
        input_tokens = int(record.get("input_tokens", 0) or 0)
        if not long_context_applies(rule, input_tokens):
            continue
        partition["input_tokens"] += input_tokens
        partition["output_tokens"] += int(record.get("output_tokens", 0) or 0)
        partition["cached_tokens"] += max(int(record.get("cached_tokens", 0) or 0), 0)
        if tracks_writes:
            cached = min(max(int(record.get("cached_tokens", 0) or 0), 0), input_tokens)
            partition["cache_creation_tokens"] += min(
                max(int(record.get("cache_creation_tokens", 0) or 0), 0), max(input_tokens - cached, 0)
            )
        partition["request_count"] += 1
    return partition


__all__ = [
    "LONG_CONTEXT_PARTITION_RULES_VERSION",
    "compute_long_context_partition",
    "extract_request_usage_records",
    "get_long_context_rule",
    "long_context_applies",
]
