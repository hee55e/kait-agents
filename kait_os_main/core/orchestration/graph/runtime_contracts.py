from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class InlineRuntimeConfig(Mapping[str, Any]):
    """Typed inline-runtime manifest contract used at graph load boundaries."""

    processor_type: str
    name_keys: tuple[str, ...]
    config_keys: tuple[str, ...]
    name_fallback_prefix: str
    manifest_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "processor_type": self.processor_type,
            "name_keys": list(self.name_keys),
            "config_keys": list(self.config_keys),
            "name_fallback_prefix": self.name_fallback_prefix,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __len__(self) -> int:
        return len(self.to_dict())

    def __eq__(self, other: object) -> bool:
        if isinstance(other, InlineRuntimeConfig):
            return (
                self.processor_type,
                self.name_keys,
                self.config_keys,
                self.name_fallback_prefix,
            ) == (
                other.processor_type,
                other.name_keys,
                other.config_keys,
                other.name_fallback_prefix,
            )
        if isinstance(other, Mapping):
            return self.to_dict() == dict(other.items())
        return False


@dataclass(frozen=True, slots=True)
class ExtractedNodeRuntimeConfig:
    """Typed node-runtime extraction result used before virtual processor creation."""

    name: str
    config: dict[str, Any]
    processor_type: str
    raw_config: Any = None
    config_was_coerced: bool = False

    def __iter__(self):
        yield self.name
        yield self.config
        yield self.processor_type

    @staticmethod
    def _coerce_config_payload(raw_config: Any) -> tuple[dict[str, Any], bool]:
        if isinstance(raw_config, dict):
            return dict(raw_config), False
        if raw_config in (None, ""):
            return {}, False
        return {}, True

    @classmethod
    def from_node(
        cls,
        *,
        node: Mapping[str, Any],
        node_type: str,
        node_id: str,
        inline_runtime_config: InlineRuntimeConfig | None = None,
    ) -> "ExtractedNodeRuntimeConfig":
        if inline_runtime_config is not None:
            resolved_name = None
            for key in inline_runtime_config.name_keys:
                candidate = node.get(key)
                if candidate:
                    resolved_name = candidate
                    break
            if not resolved_name:
                resolved_name = f"{inline_runtime_config.name_fallback_prefix}_{node_id}"

            raw_config = None
            for key in inline_runtime_config.config_keys:
                candidate = node.get(key)
                if candidate is not None:
                    raw_config = candidate
                    break
            config, config_was_coerced = cls._coerce_config_payload(raw_config)
            return cls(
                name=str(resolved_name),
                config=config,
                processor_type=inline_runtime_config.processor_type,
                raw_config=raw_config,
                config_was_coerced=config_was_coerced,
            )

        fallback_name = node.get("name") or node.get("label") or f"{node_type}_{node_id}"
        raw_config = node.get("config", {})
        config, config_was_coerced = cls._coerce_config_payload(raw_config)
        return cls(
            name=str(fallback_name),
            config=config,
            processor_type=node_type.replace("_node", ""),
            raw_config=raw_config,
            config_was_coerced=config_was_coerced,
        )


__all__ = ["InlineRuntimeConfig", "ExtractedNodeRuntimeConfig"]
