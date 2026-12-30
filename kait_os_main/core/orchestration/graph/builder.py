"""
GraphBuilder - lightweight helper for assembling graph dicts.

Designed for domain workflows to compose graphs without DB dependencies.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from kait_os_main.core.common.enums import EdgeType, NodeType


class GraphBuilder:
    def __init__(self, name: str | None = None) -> None:
        self._graph: dict[str, Any] = {
            "nodes": {},
            "edges": [],
            "entry_node_id": None,
        }
        if name:
            self._graph["name"] = name

    def set_entry_node(self, node_id: str) -> None:
        self._graph["entry_node_id"] = node_id

    def add_node(self, node_id: str, node_data: dict[str, Any], *, set_entry: bool = False) -> str:
        self._graph["nodes"][node_id] = node_data
        if set_entry or not self._graph.get("entry_node_id"):
            self._graph["entry_node_id"] = node_id
        return node_id

    def add_script_node(
        self,
        node_id: str,
        *,
        code: str,
        name: str | None = None,
        config: dict[str, Any] | None = None,
        set_entry: bool = False,
    ) -> str:
        node_config = {"code": code}
        if config:
            node_config.update(config)
        return self.add_node(
            node_id,
            node_id,
            {
                "type": NodeType.SCRIPT.value,
                "name": name or node_id,
                "config": node_config,
            },
            set_entry=set_entry,
        )

    def add_tool_node(
        self,
        node_id: str,
        *,
        tool_name: str,
        inputs: dict[str, Any] | None = None,
        name: str | None = None,
        set_entry: bool = False,
    ) -> str:
        return self.add_node(
            node_id,
            node_id,
            {
                "type": NodeType.TOOL.value,
                "name": name or node_id,
                "tool_name": tool_name,
                "inputs": inputs or {},
            },
            set_entry=set_entry,
        )

    def add_llm_node(
        self,
        node_id: str,
        *,
        prompt: str,
        model: str,
        provider: str | None = None,
        name: str | None = None,
        config: dict[str, Any] | None = None,
        set_entry: bool = False,
    ) -> str:
        node_data = {
            "type": NodeType.LLM.value,
            "name": name or node_id,
            "prompt": prompt,
            "model": model,
        }
        if provider:
            node_data["provider"] = provider
        if config:
            node_data["config"] = config
        return self.add_node(node_id, node_data, set_entry=set_entry)

    def add_processor_node(
        self,
        node_id: str,
        *,
        processor_id: str,
        name: str | None = None,
        set_entry: bool = False,
    ) -> str:
        return self.add_node(
            node_id,
            node_id,
            {
                "type": NodeType.PROCESSOR.value,
                "name": name or node_id,
                "processor_id": processor_id,
            },
            set_entry=set_entry,
        )

    def connect(
        self,
        source: str,
        target: str,
        *,
        edge_type: str = EdgeType.LINEAR.value,
        data: dict[str, Any] | None = None,
    ) -> None:
        edge: dict[str, Any] = {"type": edge_type, "source": source, "target": target}
        if data:
            edge["data"] = data
        self._graph["edges"].append(edge)

    def build(self) -> dict[str, Any]:
        return deepcopy(self._graph)
