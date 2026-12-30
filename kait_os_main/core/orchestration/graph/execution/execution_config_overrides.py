"""Execution-scoped processor config overrides (e.g. a trigger-selected preset).

The override set travels in server-owned execution input, is projected into
pipeline_state, and is merged into the matching processor node's node_config
for that execution only. The persisted processor config and the graph node
definition are never mutated.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

# Server-owned execution input key: {processor_id: config}
EXECUTION_CONFIG_OVERRIDES_KEY = "execution_config_overrides"


def resolve_execution_node_config(
    *,
    node_data: dict[str, Any],
    processor: Any,
    overrides: Any,
) -> dict[str, Any]:
    """Return node_config with this execution's override applied, if any.

    ``ProcessorConfigBuilder`` merges ``config_overrides`` last, so the
    execution-scoped preset wins over both the processor config and the node's
    own ``config`` for this run only.
    """

    if not isinstance(overrides, dict) or not overrides:
        return node_data
    processor_id = getattr(processor, "processor_id", None)
    if processor_id is None:
        processor_id = node_data.get("processor_id")
    if processor_id is None:
        return node_data
    override = overrides.get(str(processor_id))
    if not isinstance(override, dict) or not override:
        return node_data
    merged = dict(node_data)
    merged["config_overrides"] = deepcopy(override)
    return merged
