from __future__ import annotations

from typing import Any

JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE = "perception_update"
JOURNAL_EVENT_TYPE_METABOLIC_PULSE = "metabolic_pulse"
SENSOR_TARGET_FILTER_ALIASES = {"time": "user_prompt"}
DEFAULT_SENSOR_FILTER_NAMES = ("workspace", "user_prompt", "corpus")


def canonicalize_context_sensor_filter_name(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if not normalized:
        return ""
    return SENSOR_TARGET_FILTER_ALIASES.get(normalized, normalized)


def _iter_sensor_payload_candidates(signal_data: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    candidates: list[dict[str, Any]] = [signal_data]

    data = signal_data.get("data")
    if isinstance(data, dict):
        candidates.append(data)

    payload = signal_data.get("payload")
    if isinstance(payload, dict):
        payload_data = payload.get("data")
        if isinstance(payload_data, dict):
            candidates.append(payload_data)
        candidates.append(payload)

    return tuple(candidates)


def resolve_context_sensor_filter_names(signal_data: dict[str, Any] | None) -> tuple[str, ...]:
    if not isinstance(signal_data, dict):
        return ()

    normalized: list[str] = []
    seen: set[str] = set()

    for candidate in _iter_sensor_payload_candidates(signal_data):
        raw_filter_names = candidate.get("filter_names")
        if isinstance(raw_filter_names, (list, tuple, set)):
            for item in raw_filter_names:
                text = canonicalize_context_sensor_filter_name(item)
                if not text or text in seen:
                    continue
                seen.add(text)
                normalized.append(text)
            if normalized:
                return tuple(normalized)

    for candidate in _iter_sensor_payload_candidates(signal_data):
        for key in ("filter_name", "sensor_type"):
            text = canonicalize_context_sensor_filter_name(candidate.get(key))
            if not text or text in seen:
                continue
            seen.add(text)
            normalized.append(text)

    event_type = ""
    for candidate in _iter_sensor_payload_candidates(signal_data):
        event_type = str(candidate.get("event_type") or "").strip().lower()
        if event_type:
            break
    if event_type == JOURNAL_EVENT_TYPE_METABOLIC_PULSE and not normalized:
        return DEFAULT_SENSOR_FILTER_NAMES

    return tuple(normalized)


__all__ = [
    "DEFAULT_SENSOR_FILTER_NAMES",
    "JOURNAL_EVENT_TYPE_METABOLIC_PULSE",
    "JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE",
    "SENSOR_TARGET_FILTER_ALIASES",
    "canonicalize_context_sensor_filter_name",
    "resolve_context_sensor_filter_names",
]
