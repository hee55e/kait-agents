from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


TransformSource = Literal["TEXT", "IMAGE", "VIDEO", "AUDIO"]
TransformTarget = Literal["IMAGE", "VIDEO", "AUDIO", "TTS", "STT"]
TargetType = Literal["utcp_tool", "direct_provider"]
CapabilityStatus = Literal["available", "configured_but_blocked", "supported_but_unconfigured", "unsupported"]


@dataclass(frozen=True, slots=True)
class GenerateSourceDescriptor:
    kind: str
    value: str
    role: str = "primary"
    target_type: str = "auto"


@dataclass(frozen=True, slots=True)
class GenerateRouteDescriptor:
    route_id: str
    engine_id: str
    target_type: TargetType
    target_ref: str
    dependency_manual_name: str | None
    from_modality: TransformSource
    to_modality: TransformTarget
    output_segment_type: str
    output_modality: str
    prompt_supported: bool = True
    prompt_required: bool = False
    source_kind: str = "TEXT"
    min_source_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def transform(self) -> str:
        return f"{self.from_modality}->{self.to_modality}"

    def supports(self, from_modality: str, to_modality: str) -> bool:
        return self.from_modality == from_modality and self.to_modality == to_modality


@dataclass(frozen=True, slots=True)
class GenerateEngineDescriptor:
    engine_id: str
    slot: TransformTarget
    display_name: str
    route_bindings: tuple[tuple[str, str], ...]
    metadata: dict[str, Any] = field(default_factory=dict)
    slots: tuple[TransformTarget, ...] = ()
    operation_route_bindings: tuple[tuple[str, str, str], ...] = ()

    @property
    def supported_slots(self) -> tuple[TransformTarget, ...]:
        values = self.slots or (self.slot,)
        return tuple(dict.fromkeys(values))

    @property
    def supported_transforms(self) -> tuple[str, ...]:
        values = [transform for transform, _route_id in self.route_bindings]
        values.extend(transform for transform, _operation, _route_id in self.operation_route_bindings)
        return tuple(dict.fromkeys(values))

    def supports_slot(self, slot: str) -> bool:
        return str(slot or "").strip().upper() in self.supported_slots

    def supports_transform(self, transform: str) -> bool:
        return transform in self.supported_transforms

    def operations_for_transform(self, transform: str) -> tuple[str, ...]:
        return tuple(
            operation
            for bound_transform, operation, _route_id in self.operation_route_bindings
            if bound_transform == transform
        )

    def route_id_for_transform(self, transform: str, *, operation: str | None = None) -> str | None:
        normalized_operation = str(operation or "").strip().lower()
        if normalized_operation and self.operation_route_bindings:
            for bound_transform, bound_operation, route_id in self.operation_route_bindings:
                if bound_transform == transform and bound_operation == normalized_operation:
                    return route_id
            return None

        if normalized_operation:
            descriptor_operation = str((self.metadata or {}).get("operation") or "").strip().lower()
            if descriptor_operation and descriptor_operation != normalized_operation:
                return None

        for bound_transform, route_id in self.route_bindings:
            if bound_transform == transform:
                return route_id
        operation_bindings = [
            route_id
            for bound_transform, _bound_operation, route_id in self.operation_route_bindings
            if bound_transform == transform
        ]
        if len(operation_bindings) == 1:
            return operation_bindings[0]
        return None
