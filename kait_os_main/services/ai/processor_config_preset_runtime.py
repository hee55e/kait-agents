"""Per-execution Processor config preset resolution.

A trigger may select one of the processor's named config presets for a single
execution. The persisted processor config is never mutated: the preset snapshot
is carried in server-owned execution input and applied to the matching
processor node's node_config for that execution only.

Mirrors ``processor_config_presets.activate_preset`` for credential handling so
a same-provider preset keeps the processor's current credentials.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy.future import select

from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES
from kait_os_main.core.orchestration.graph.analyzer import GraphAnalyzer
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.services.ai.processor_config_preset_support import (
    PresetConfigUnverifiableError,
    preserve_same_provider_credentials,
)
from kait_os_main.tools.allowed_tools import normalize_allowed_tool_names

TRIGGER_CONFIG_PRESET_CONFIG_KEY = "config_preset_id"


class TriggerPresetResolutionError(ValueError):
    """Fail-closed trigger preset resolution failure with a stable reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _normalize_preset_id(value: Any) -> str:
    return str(value or "").strip()


def _resolve_start_node_id(
    pipeline: dict[str, Any],
    nodes: dict[str, Any],
    *,
    start_node_id: str | None,
    input_type: str,
) -> str | None:
    explicit = str(start_node_id or "").strip()
    if explicit:
        if explicit not in nodes:
            raise TriggerPresetResolutionError(
                "trigger_preset_start_node_missing",
                f"start_node_id '{explicit}' is not part of the cognitive pipeline",
            )
        return explicit
    analyzer = GraphAnalyzer(pipeline, {})
    return analyzer.find_entry_node(input_type)


def _build_execution_config(processor: ProcessorUnit, preset_config: dict[str, Any]) -> dict[str, Any]:
    config = deepcopy(preset_config) if isinstance(preset_config, dict) else {}
    if processor.processor_type not in CONTEXT_FREE_PROCESSOR_TYPES:
        try:
            config = preserve_same_provider_credentials(config, processor.config)
        except PresetConfigUnverifiableError as exc:
            raise TriggerPresetResolutionError(
                "trigger_preset_config_unverifiable",
                str(exc),
            ) from exc
        config["tools"] = normalize_allowed_tool_names(processor.allowed_tools)
    return config


async def resolve_trigger_preset_overrides(
    *,
    db: Any,
    ai_instance: Any,
    trigger_config: dict[str, Any] | None,
    input_type: str,
) -> dict[str, dict[str, Any]]:
    """Resolve the trigger's selected preset into ``{processor_id: config}``.

    Returns an empty mapping when the trigger selects no preset.
    Raises ``TriggerPresetResolutionError`` when a selected preset cannot be
    resolved: a trigger must not silently run with the processor default.
    """

    config = trigger_config if isinstance(trigger_config, dict) else {}
    preset_id = _normalize_preset_id(config.get(TRIGGER_CONFIG_PRESET_CONFIG_KEY))
    if not preset_id:
        return {}

    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    if not isinstance(pipeline, dict):
        raise TriggerPresetResolutionError(
            "trigger_preset_graph_missing",
            "AI instance has no cognitive pipeline to resolve a preset processor from",
        )
    nodes = pipeline.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        raise TriggerPresetResolutionError(
            "trigger_preset_graph_missing",
            "AI instance cognitive pipeline has no nodes",
        )

    node_id = _resolve_start_node_id(
        pipeline,
        nodes,
        start_node_id=config.get("start_node_id"),
        input_type=input_type,
    )
    node = nodes.get(node_id) if node_id else None
    processor_id_raw = str((node or {}).get("processor_id") or "").strip()
    if not processor_id_raw:
        raise TriggerPresetResolutionError(
            "trigger_preset_processor_not_found",
            "Trigger start node is not a processor node; a config preset cannot be applied",
        )

    from kait_os_main.core.common.uuid_utils import coerce_uuid

    processor_id = coerce_uuid(processor_id_raw)
    if processor_id is None:
        raise TriggerPresetResolutionError(
            "trigger_preset_processor_not_found",
            f"Start node processor_id '{processor_id_raw}' is not a valid processor identifier",
        )

    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id))
    processor = result.scalar_one_or_none()
    if processor is None:
        raise TriggerPresetResolutionError(
            "trigger_preset_processor_not_found",
            "Processor referenced by the trigger start node was not found",
        )
    owner_id = getattr(ai_instance, "user_id", None)
    if owner_id is not None and str(getattr(processor, "user_id", "")) != str(owner_id):
        raise TriggerPresetResolutionError(
            "trigger_preset_processor_not_owned",
            "Processor referenced by the trigger start node belongs to another owner",
        )

    presets = getattr(processor, "config_presets", None)
    preset = None
    if isinstance(presets, list):
        for item in presets:
            if isinstance(item, dict) and _normalize_preset_id(item.get("preset_id")) == preset_id:
                preset = item
                break
    if preset is None:
        raise TriggerPresetResolutionError(
            "trigger_preset_not_found",
            f"Config preset '{preset_id}' does not belong to the trigger's processor",
        )

    execution_config = _build_execution_config(processor, preset.get("config") or {})
    return {str(processor_id): execution_config}
