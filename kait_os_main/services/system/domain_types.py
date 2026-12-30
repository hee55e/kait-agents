
from __future__ import annotations
import importlib.util
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

@dataclass(frozen=True)
class DomainManifest:
    name: str
    version: str
    description: str
    icon: str
    path: Path

@dataclass
class DomainWorkflow:
    domain: str
    workflow_id: str
    file_path: Path
    file_type: str  # json | py
    metadata: dict[str, Any] = field(default_factory=dict)

    def load_graph(self) -> dict[str, Any]:
        if self.file_type == "json":
            with self.file_path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        else:
            payload = self._load_python_workflow()

        if isinstance(payload, dict) and "graph" in payload:
            return payload["graph"]
        return payload

    def _load_python_workflow(self) -> dict[str, Any]:
        spec = importlib.util.spec_from_file_location(self.workflow_id, self.file_path)
        if not spec or not spec.loader:
            raise RuntimeError(f"Unable to load workflow module: {self.file_path}")

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[attr-defined]

        if hasattr(module, "get_workflow"):
            return module.get_workflow()
        if hasattr(module, "WORKFLOW"):
            return module.WORKFLOW
        raise RuntimeError(f"Python workflow must define get_workflow() or WORKFLOW: {self.file_path}")
