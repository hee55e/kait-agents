
from __future__ import annotations
from pathlib import Path
from typing import Any
from kait_os_main.core.common.registry_base import RegistryBase
from .domain_types import DomainManifest, DomainWorkflow

class DomainRegistry(RegistryBase[DomainManifest]):
    """
    Registry for Domain Manifests.
    """
    _base_class = DomainManifest

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        # DomainLoader handles discovery manually
        return []

    def register_domain(self, manifest: DomainManifest) -> None:
        self.register(self._domain_key(manifest.name), manifest)

    def list_domains(self) -> list[DomainManifest]:
        return list(self._registry.values())

    @staticmethod
    def _domain_key(name: str) -> str:
        return name.lower().replace(" ", "_")


class DomainWorkflowRegistry(RegistryBase[DomainWorkflow]):
    """
    Registry for Domain Workflows.
    """
    _base_class = DomainWorkflow

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def register_workflow(self, workflow: DomainWorkflow) -> None:
        self.register(workflow.workflow_id, workflow)

    def list_workflows(self, domain_name: str | None = None) -> list[DomainWorkflow]:
        if not domain_name:
            return list(self._registry.values())
        
        domain_key = domain_name.lower().replace(" ", "_")
        prefix = f"{domain_key}."
        return [wf for wf in self._registry.values() if wf.workflow_id.startswith(prefix)]

    def get_workflow(self, workflow_id: str) -> DomainWorkflow | None:
        return self.get(workflow_id, create_instance=False)

    def get_workflow_graph(self, workflow_id: str) -> dict[str, Any] | None:
        workflow = self.get_workflow(workflow_id)
        if not workflow:
            return None
        return workflow.load_graph()

domain_registry = DomainRegistry.get_instance()
workflow_registry = DomainWorkflowRegistry.get_instance()
