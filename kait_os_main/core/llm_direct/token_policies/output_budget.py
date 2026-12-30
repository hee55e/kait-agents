"""Provider-neutral adaptive output-token budget policy."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

DEFAULT_UNKNOWN_OUTPUT_TOKENS = 20_000
DEFAULT_OUTPUT_HEADROOM_TOKENS = 10_000


def parse_positive_int(value: Any) -> int | None:
    """Return a positive integer or ``None`` for unset/invalid values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def resolve_adaptive_output_budget(
    *,
    explicit_values: Iterable[Any] = (),
    model_max_output: Any = None,
    unknown_fallback: int = DEFAULT_UNKNOWN_OUTPUT_TOKENS,
    headroom_tokens: int = DEFAULT_OUTPUT_HEADROOM_TOKENS,
) -> int:
    """Resolve explicit-first output budget with model-aware defaults.

    Policy:
    - first positive explicit value wins;
    - known model maximum uses ``maximum - 10,000``;
    - for maxima below 20,000, retain half the capacity instead of allowing the
      fixed reserve to collapse the budget to zero;
    - unknown model maximum falls back to 20,000.
    """
    for candidate in explicit_values:
        parsed = parse_positive_int(candidate)
        if parsed is not None:
            return parsed

    model_max = parse_positive_int(model_max_output)
    if model_max is not None:
        headroom = max(0, int(headroom_tokens))
        if headroom == 0:
            return model_max
        return max(model_max - headroom, model_max // 2, 1)

    return parse_positive_int(unknown_fallback) or DEFAULT_UNKNOWN_OUTPUT_TOKENS


def resolve_manifest_model_max_output(
    manifest: Any,
    model_name: str | None,
) -> int | None:
    """Resolve a model's output maximum from a provider manifest."""
    if not isinstance(manifest, dict):
        return None

    normalized_model = _normalize_model_identifier(model_name)
    if not normalized_model:
        return None

    for model_info in _iter_manifest_model_entries(manifest):
        if not _manifest_model_matches(model_info, normalized_model):
            continue
        for key in ("max_output_tokens", "max_tokens", "max_output"):
            parsed = parse_positive_int(model_info.get(key))
            if parsed is not None:
                return parsed
    return None


def _iter_manifest_model_entries(manifest: dict[str, Any]):
    supported_models = manifest.get("supported_models")
    if isinstance(supported_models, list):
        yield from (item for item in supported_models if isinstance(item, dict))

    supported_by_auth = manifest.get("supported_models_by_auth_mode")
    if isinstance(supported_by_auth, dict):
        for model_list in supported_by_auth.values():
            if isinstance(model_list, list):
                yield from (item for item in model_list if isinstance(item, dict))


def _manifest_model_matches(model_info: dict[str, Any], model_name: str) -> bool:
    candidates: list[Any] = [model_info.get("id"), model_info.get("api_alias")]
    aliases = model_info.get("aliases")
    if isinstance(aliases, list):
        candidates.extend(aliases)
    cloud_ids = model_info.get("cloud_ids")
    if isinstance(cloud_ids, dict):
        candidates.extend(cloud_ids.values())

    for candidate in candidates:
        normalized_candidate = _normalize_model_identifier(candidate)
        if not normalized_candidate:
            continue
        if model_name == normalized_candidate or model_name.startswith(f"{normalized_candidate}-"):
            return True
    return False


def _normalize_model_identifier(model_name: Any) -> str:
    normalized = str(model_name or "").strip().lower()
    for prefix in ("models/", "tunedmodels/"):
        if normalized.startswith(prefix):
            return normalized[len(prefix) :]
    return normalized
