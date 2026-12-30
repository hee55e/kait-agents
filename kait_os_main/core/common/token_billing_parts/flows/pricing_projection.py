"""Persisted pricing projection for token-ledger rows.

This module stays inside the token-billing implementation package. Public callers
must use :mod:`kait_os_main.core.common.token_billing` (or the legacy projection
facade) so model resolution and pricing-condition rules cannot be imported around
the billing owner boundary.
"""

from __future__ import annotations

from hashlib import blake2b
from typing import Any, Final

from kait_os_main.core.common.token_billing_parts.contracts.long_context import (
    LONG_CONTEXT_PARTITION_RULES_VERSION,
    compute_long_context_partition,
)
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    REQUEST_CONDITION_RULES_VERSION,
    conditions_proven_at_base,
    encode_conditions_at_base,
    normalize_request_conditions,
)
from kait_os_main.core.common.token_billing_parts.runtime.model_resolution import (
    _canonical_model_key,
    _extract_model_from_token_usage,
    _infer_provider_from_model,
)

_CACHE_CREATION_CONTAINERS: Final[tuple[str | None, ...]] = ("totals", "usage", None)
_CACHE_CREATION_ALIASES: Final[tuple[str, ...]] = (
    "cache_creation_tokens",
    "cache_creation_input_tokens",
    "cache_write_tokens",
)


# Source-derived release fingerprint, checked against model_resolution by the
# source-only projection contract test. Update it whenever that module changes.
# Runtime introspection is invalid for native first-party modules; keep the same
# digest in source and compiled products so existing ledger stamps remain valid.
#
# 2026-12-12: 8832869a4 admitted "gpt-6.3-astra" to the exact-priced OpenAI set
# and left this constant at the pre-change digest, so a 6.3 row would have
# stamped a rules version claiming the old resolver. Recomputed from the
# committed source; getsource() normalizes CRLF, so the digest is identical on
# Windows and Linux worktrees and this value is reproducible, not hand-picked.
# 2026-12-22: the DeepSeek resolver admitted the V4.1-1214 snapshot (Flash family
# row), which the substring test missed. Recomputed from source.
_MODEL_RESOLUTION_SOURCE_FINGERPRINT: Final[str] = "a823982ec284da80"


def _fingerprint_projection_vocabulary() -> str:
    """Fingerprint every rule that determines a stored partition value."""

    payload = (
        f"{LONG_CONTEXT_PARTITION_RULES_VERSION}"
        f":{_MODEL_RESOLUTION_SOURCE_FINGERPRINT}"
        f":{REQUEST_CONDITION_RULES_VERSION}"
    )
    return blake2b(payload.encode("utf-8"), digest_size=6).hexdigest()


TOKEN_LEDGER_PRICING_RULES_VERSION: Final[str] = _fingerprint_projection_vocabulary()


def _coerce_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(float(stripped))
        except ValueError:
            return None
    return None


def extract_cache_creation_tokens(token_usage: dict[str, Any] | None) -> int:
    """Return provider cache-write tokens using the reader SQL probe order."""

    if not isinstance(token_usage, dict):
        return 0
    for container_key in _CACHE_CREATION_CONTAINERS:
        container = token_usage.get(container_key) if container_key else token_usage
        if not isinstance(container, dict):
            continue
        for alias in _CACHE_CREATION_ALIASES:
            value = _coerce_count(container.get(alias))
            if value is not None:
                return max(value, 0)
    return 0


def build_token_ledger_pricing_projection(
    *,
    usage: dict[str, Any] | None,
    token_usage: dict[str, Any] | None,
) -> dict[str, Any]:
    """Derive the persisted pricing-projection columns for one ledger entry."""

    model = _extract_model_from_token_usage(token_usage)
    provider = _infer_provider_from_model(model)
    model_key, _resolution_mode = _canonical_model_key(provider, model)

    projection: dict[str, Any] = {
        "usage_model": model,
        "cache_creation_tokens": extract_cache_creation_tokens(token_usage),
        "long_context_input_tokens": None,
        "long_context_output_tokens": None,
        "long_context_cached_tokens": None,
        "long_context_request_count": None,
        "pricing_conditions_at_base": None,
        "pricing_rules_version": None,
    }

    observations = normalize_request_conditions(
        token_usage.get("request_conditions") if isinstance(token_usage, dict) else None,
        provider=provider,
    )
    if observations:
        projection["pricing_conditions_at_base"] = encode_conditions_at_base(
            conditions_proven_at_base(provider=provider, observations=observations)
        )

    partition = compute_long_context_partition(
        provider=provider,
        model_key=model_key,
        row_usage=usage,
        token_usage=token_usage,
    )
    if partition is not None:
        projection.update(
            long_context_input_tokens=int(partition["input_tokens"]),
            long_context_output_tokens=int(partition["output_tokens"]),
            long_context_cached_tokens=int(partition["cached_tokens"]),
            long_context_request_count=int(partition["request_count"]),
            pricing_rules_version=TOKEN_LEDGER_PRICING_RULES_VERSION,
        )
    return projection


__all__ = [
    "TOKEN_LEDGER_PRICING_RULES_VERSION",
    "build_token_ledger_pricing_projection",
    "extract_cache_creation_tokens",
]
