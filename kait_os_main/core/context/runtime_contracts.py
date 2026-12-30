from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ContextBuildSignature(Mapping[str, Any]):
    """Typed cache-boundary model for context build signatures."""

    processor_id: str
    session_id: str
    ai_instance_id: str
    filter_order: tuple[str, ...]
    previous_output: str
    execution_logs: str
    attachments: str
    request_metadata: str
    current_input: str
    original_user_input: str

    @classmethod
    def from_runtime_value(cls, value: Any) -> "ContextBuildSignature | None":
        if not isinstance(value, Mapping):
            return None
        filter_order = value.get("filter_order")
        if not isinstance(filter_order, (list, tuple)):
            return None
        try:
            return cls(
                processor_id=str(value.get("processor_id") or ""),
                session_id=str(value.get("session_id") or ""),
                ai_instance_id=str(value.get("ai_instance_id") or ""),
                filter_order=tuple(str(item or "") for item in filter_order if str(item or "")),
                previous_output=str(value.get("previous_output") or ""),
                execution_logs=str(value.get("execution_logs") or ""),
                attachments=str(value.get("attachments") or ""),
                request_metadata=str(value.get("request_metadata") or ""),
                current_input=str(value.get("current_input") or ""),
                original_user_input=str(value.get("original_user_input") or ""),
            )
        except Exception:
            return None

    def to_runtime_value(self) -> dict[str, Any]:
        return {
            "processor_id": self.processor_id,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "filter_order": list(self.filter_order),
            "previous_output": self.previous_output,
            "execution_logs": self.execution_logs,
            "attachments": self.attachments,
            "request_metadata": self.request_metadata,
            "current_input": self.current_input,
            "original_user_input": self.original_user_input,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_runtime_value()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_runtime_value())

    def __len__(self) -> int:
        return len(self.to_runtime_value())

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ContextBuildSignature):
            return self.to_runtime_value() == other.to_runtime_value()
        if isinstance(other, Mapping):
            return self.to_runtime_value() == dict(other.items())
        return False


@dataclass(frozen=True, slots=True)
class ContextSensorDirtySnapshot:
    """One optimistic-consumption snapshot of sensor-driven dirty targets."""

    filters: frozenset[str] = field(default_factory=frozenset)
    epoch: int = 0


@dataclass(frozen=True, slots=True)
class ContextDirtyFilterState:
    """Typed boundary for dirty-filter resolution around run_cache state.

    ``dirty_reasons`` is observational provenance only.  It records why each
    filter entered the dirty set without becoming a second invalidation owner.
    """

    dirty_filters: frozenset[str] = field(default_factory=frozenset)
    build_signature: ContextBuildSignature | None = None
    sensor_dirty_filters: frozenset[str] = field(default_factory=frozenset)
    dirty_reasons: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @staticmethod
    def normalize_filter_names(value: Any) -> frozenset[str]:
        from kait_os_main.core.context.sensor_events import (
            canonicalize_context_sensor_filter_name,
        )

        if not isinstance(value, (list, tuple, set, frozenset)):
            return frozenset()
        normalized = {
            canonicalize_context_sensor_filter_name(item)
            for item in value
        }
        normalized.discard("")
        return frozenset(normalized)

    @property
    def all_dirty_filters(self) -> frozenset[str]:
        return self.dirty_filters | self.sensor_dirty_filters

    def sorted_all_dirty_filters(self) -> list[str]:
        return sorted(self.all_dirty_filters)

    def reasons_for(self, filter_name: str) -> list[str]:
        reasons = self.dirty_reasons.get(str(filter_name or ""), ())
        return [str(reason) for reason in reasons if str(reason or "").strip()]

    def to_reason_map(self) -> dict[str, list[str]]:
        return {
            filter_name: self.reasons_for(filter_name)
            for filter_name in self.sorted_all_dirty_filters()
            if self.reasons_for(filter_name)
        }

    def __iter__(self):
        yield set(self.all_dirty_filters)
        yield self.build_signature


__all__ = [
    "ContextBuildSignature",
    "ContextDirtyFilterState",
    "ContextSensorDirtySnapshot",
]
