from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from functools import lru_cache

from kait_os_main.core.common.token_billing_parts.contracts.constants import (
    _DEFAULT_RATE_CARD,
    _RATE_CARD_ENV_KEY,
    TRANSPORT_PROVIDER_LABELS,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_schedule import (
    get_rate_window,
)
from kait_os_main.core.common.token_billing_parts.core.scalar_parsing import _safe_float
from kait_os_main.core.common.token_billing_parts.runtime.model_resolution import (
    _canonical_model_key,
    _infer_provider_from_model,
)

logger = logging.getLogger("kait_os_main.core.common.token_billing")


@lru_cache(maxsize=1)
def _load_override_rate_card() -> dict[str, dict[str, dict[str, float]]]:
    raw = os.getenv(_RATE_CARD_ENV_KEY, "")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        logger.warning("[token_billing] invalid %s json: %s", _RATE_CARD_ENV_KEY, exc)
        return {}
    if not isinstance(parsed, dict):
        return {}

    normalized: dict[str, dict[str, dict[str, float]]] = {}
    for provider_key, model_table in parsed.items():
        provider = str(provider_key or "").strip().lower()
        if not provider or not isinstance(model_table, dict):
            continue
        provider_map: dict[str, dict[str, float]] = {}
        for model_key, rates in model_table.items():
            model = str(model_key or "").strip().lower()
            if not model or not isinstance(rates, dict):
                continue
            input_rate = _safe_float(rates.get("input_per_million"))
            output_rate = _safe_float(rates.get("output_per_million"))
            cached_rate = _safe_float(rates.get("cached_input_per_million"))
            cache_write_rate = _safe_float(rates.get("cache_write_per_million"))
            if input_rate is None or output_rate is None:
                continue
            model_rates: dict[str, float] = {
                "input_per_million": input_rate,
                "output_per_million": output_rate,
            }
            if cached_rate is not None:
                model_rates["cached_input_per_million"] = cached_rate
            if cache_write_rate is not None:
                model_rates["cache_write_per_million"] = cache_write_rate
            provider_map[model] = model_rates
        if provider_map:
            normalized[provider] = provider_map
    return normalized


def _resolve_rate_card(
    provider_hint: str | None,
    model_name: str | None,
    *,
    as_of: date | datetime | None = None,
) -> tuple[dict[str, float] | None, str | None, str | None, str]:
    """Resolve the rate card in force for this model on ``as_of`` (default: today UTC).

    ``as_of`` only decides which SCHEDULED window of the default card applies (see
    contracts/rate_schedule.py). It does not make the card historical: the rest of
    the card is always the current snapshot.
    """

    provider = (provider_hint or "").strip().lower() or _infer_provider_from_model(model_name)
    if provider in TRANSPORT_PROVIDER_LABELS:
        # A transport label ("custom", "openrouter") says HOW the request was carried,
        # not WHO priced it. Resolve the vendor from the model so the receipt and the
        # dashboard price the same tokens the same way; the caller still discloses
        # that the reseller's markup is unverified.
        provider = _infer_provider_from_model(model_name) or provider
    if not provider:
        return None, provider, None, "none"

    canonical_model, resolution_mode = _canonical_model_key(provider, model_name)
    model_key = (model_name or "").strip().lower()
    candidates = [model_key]
    if canonical_model and canonical_model not in candidates:
        candidates.append(canonical_model)
    candidates.append("__default__")

    override = _load_override_rate_card().get(provider, {})
    for candidate in candidates:
        if candidate in override:
            return override[candidate], provider, candidate, "override"

    default = _DEFAULT_RATE_CARD.get(provider, {})
    for candidate in candidates:
        if candidate in default:
            source = "default_exact" if resolution_mode == "exact" else "default_family"
            if candidate == "__default__":
                source = "default_provider"
            # A scheduled window REPLACES the card's row rather than patching it, so
            # the time-boxed price can never inherit a field from the row it stands
            # in for. Overrides are skipped by construction: this branch is only
            # reached when no override matched.
            window = get_rate_window(provider, candidate, as_of=as_of)
            if window is not None:
                return dict(window["rates"]), provider, candidate, source
            return default[candidate], provider, candidate, source

    return None, provider, canonical_model, "none"


__all__ = [
    "_resolve_rate_card",
]

