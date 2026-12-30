from __future__ import annotations

from typing import Any

from kait_os_main.core.common.token_usage_parts.contracts.constants import _USAGE_ALIASES


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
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


def normalize_usage_payload(raw_usage: dict[str, Any] | None) -> dict[str, int]:
    """Provider별 usage 메타데이터를 공통 스키마로 정규화합니다."""
    if not isinstance(raw_usage, dict):
        return {}

    normalized: dict[str, int] = {}

    for target_key, aliases in _USAGE_ALIASES.items():
        value = None
        for alias in aliases:
            if alias in raw_usage:
                value = _safe_int(raw_usage.get(alias))
                if value is not None:
                    break
        if value is not None:
            normalized[target_key] = max(0, value)

    if "total_tokens" not in normalized:
        input_tokens = normalized.get("input_tokens")
        output_tokens = normalized.get("output_tokens")
        if input_tokens is not None and output_tokens is not None:
            normalized["total_tokens"] = input_tokens + output_tokens

    return normalized


def normalize_observed_usage_payload(raw_usage: dict[str, Any] | None) -> dict[str, int]:
    """Normalize usage for durable telemetry owners.

    `total_tokens` without an observed input/output component is incomplete telemetry.
    Keep any other observed fields, but never persist total-only usage as authoritative.
    """
    normalized = normalize_usage_payload(raw_usage if isinstance(raw_usage, dict) else {})
    input_tokens = int(normalized.get("input_tokens", 0) or 0)
    output_tokens = int(normalized.get("output_tokens", 0) or 0)
    has_observed_io = input_tokens > 0 or output_tokens > 0
    if not has_observed_io:
        normalized = {
            key: value
            for key, value in normalized.items()
            if key not in {"input_tokens", "output_tokens", "total_tokens"}
        }
    return normalized


def usage_has_observed_io(raw_usage: dict[str, Any] | None) -> bool:
    normalized = normalize_observed_usage_payload(raw_usage if isinstance(raw_usage, dict) else {})
    return int(normalized.get("input_tokens", 0) or 0) > 0 or int(normalized.get("output_tokens", 0) or 0) > 0


def usage_is_total_only(raw_usage: dict[str, Any] | None) -> bool:
    normalized = normalize_usage_payload(raw_usage if isinstance(raw_usage, dict) else {})
    return (
        int(normalized.get("total_tokens", 0) or 0) > 0
        and int(normalized.get("input_tokens", 0) or 0) <= 0
        and int(normalized.get("output_tokens", 0) or 0) <= 0
    )


def merge_usage_totals(base: dict[str, Any] | None, incoming: dict[str, Any] | None) -> dict[str, int]:
    """usage 합산 병합."""
    base_usage = normalize_usage_payload(base if isinstance(base, dict) else {})
    incoming_usage = normalize_usage_payload(incoming if isinstance(incoming, dict) else {})

    if not base_usage:
        return incoming_usage
    if not incoming_usage:
        return base_usage

    merged: dict[str, int] = {}
    for key in set(base_usage.keys()) | set(incoming_usage.keys()):
        merged[key] = int(base_usage.get(key, 0) + incoming_usage.get(key, 0))

    if "total_tokens" not in merged:
        merged["total_tokens"] = int(merged.get("input_tokens", 0) + merged.get("output_tokens", 0))

    return merged


def merge_usage_snapshots(base: dict[str, Any] | None, incoming: dict[str, Any] | None) -> dict[str, int]:
    """usage 스냅샷 병합(단조 증가 max-by-key, 중복 합산 방지)."""
    base_usage = normalize_usage_payload(base if isinstance(base, dict) else {})
    incoming_usage = normalize_usage_payload(incoming if isinstance(incoming, dict) else {})

    if not base_usage:
        return incoming_usage
    if not incoming_usage:
        return base_usage

    merged: dict[str, int] = {key: int(value) for key, value in base_usage.items()}
    for key, value in incoming_usage.items():
        merged[key] = max(int(merged.get(key, 0)), int(value))

    input_tokens = merged.get("input_tokens")
    output_tokens = merged.get("output_tokens")
    if input_tokens is not None and output_tokens is not None:
        io_sum = int(input_tokens + output_tokens)
        merged["total_tokens"] = max(int(merged.get("total_tokens", 0)), io_sum)

    return merged


def extract_usage_from_metadata(metadata: dict[str, Any] | None) -> dict[str, int]:
    """metadata 어디에 있든 usage를 추출해 정규화합니다."""
    if not isinstance(metadata, dict):
        return {}

    candidates: list[dict[str, Any]] = []

    token_usage = metadata.get("token_usage")
    token_usage_authoritative: dict[str, int] = {}
    if isinstance(token_usage, dict):
        token_usage_totals = token_usage.get("totals")
        if isinstance(token_usage_totals, dict):
            token_usage_authoritative = normalize_usage_payload(token_usage_totals)
        elif isinstance(token_usage.get("usage"), dict):
            token_usage_usage = token_usage.get("usage")
            token_usage_authoritative = normalize_usage_payload(token_usage_usage)
        if token_usage_authoritative:
            candidates.append(token_usage_authoritative)

    usage_root = metadata.get("usage")
    if isinstance(usage_root, dict):
        candidates.append(usage_root)

    merged: dict[str, int] = {}
    seen: set[tuple[tuple[str, int], ...]] = set()
    for usage in candidates:
        normalized = normalize_usage_payload(usage)
        if not normalized:
            continue
        signature = tuple(sorted((key, int(value)) for key, value in normalized.items()))
        if signature in seen:
            continue
        seen.add(signature)
        merged = merge_usage_snapshots(merged, normalized)

    # token_usage.totals/usage를 SSOT로 간주합니다.
    # usage는 참고치로 병합하되, token_usage 핵심 키(input/output/total)가 우선합니다.
    if token_usage_authoritative:
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            if key in token_usage_authoritative:
                merged[key] = int(token_usage_authoritative[key])
        input_tokens = merged.get("input_tokens")
        output_tokens = merged.get("output_tokens")
        if input_tokens is not None and output_tokens is not None:
            io_sum = int(input_tokens + output_tokens)
            merged["total_tokens"] = max(int(merged.get("total_tokens", 0)), io_sum)
    return merged


def extract_observed_usage_from_metadata(metadata: dict[str, Any] | None) -> dict[str, int]:
    """Extract durable usage only.

    This fail-closes on total-only snapshots so downstream owners do not store
    `input=0/output=0/total>0` pollution.
    """
    usage = extract_usage_from_metadata(metadata)
    return normalize_observed_usage_payload(usage)


__all__ = [
    "_safe_int",
    "normalize_usage_payload",
    "normalize_observed_usage_payload",
    "usage_has_observed_io",
    "usage_is_total_only",
    "merge_usage_totals",
    "merge_usage_snapshots",
    "extract_usage_from_metadata",
    "extract_observed_usage_from_metadata",
]


def metadata_has_total_only_usage(metadata: dict[str, object] | None) -> bool:
    """Return whether persisted message metadata carries only a total token count without input/output split."""
    if not isinstance(metadata, dict):
        return False
    token_usage = metadata.get("token_usage")
    if isinstance(token_usage, dict):
        for candidate in (token_usage.get("totals"), token_usage.get("usage")):
            if isinstance(candidate, dict) and usage_is_total_only(candidate):
                return True
    usage_root = metadata.get("usage")
    return isinstance(usage_root, dict) and usage_is_total_only(usage_root)
