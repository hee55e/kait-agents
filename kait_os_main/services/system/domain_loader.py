
"""
Domain discovery and registry.

Core never imports domains directly; this service scans domain metadata and
registers workflows/capabilities via lazy file paths.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kait_os_main.tools.tool_registry import register_utcp_manuals
from .domain_types import DomainManifest, DomainWorkflow
from .domain_registry import domain_registry, workflow_registry

logger = logging.getLogger(__name__)


class DomainLoader:
    def __init__(self, base_path: Path | None = None) -> None:
        from kait_os_main.services.system.app_paths import get_package_root

        self.base_path = base_path or get_package_root() / "domains"

    def discover_domains(self) -> list[DomainManifest]:
        if not self.base_path.exists():
            return []

        manifests: list[DomainManifest] = []
        for path in sorted(self.base_path.iterdir()):
            if not path.is_dir():
                continue
            manifest_path = path / "manifest.json"
            if not manifest_path.exists():
                continue

            try:
                with manifest_path.open("r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except Exception as exc:
                logger.warning("Failed to read domain manifest: %s (%s)", manifest_path, exc)
                continue

            manifests.append(
                DomainManifest(
                    name=data.get("name") or path.name,
                    version=data.get("version", "0.0.0"),
                    description=data.get("description", ""),
                    icon=data.get("icon", ""),
                    path=path,
                )
            )

        return manifests

    def load(self, *, manifests: Iterable[DomainManifest] | None = None) -> list[DomainManifest]:
        manifests = list(manifests) if manifests is not None else self.discover_domains()
        for manifest in manifests:
            domain_registry.register_domain(manifest)
            self._register_workflows(manifest)
            self._register_capabilities(manifest)
        return manifests

    def _register_workflows(self, manifest: DomainManifest) -> None:
        workflows_path = manifest.path / "workflows"
        if not workflows_path.exists():
            return

        domain_key = domain_registry._domain_key(manifest.name)
        for workflow_path in self._iter_files(workflows_path, [".json", ".py"]):
            workflow_id = f"{domain_key}.{workflow_path.stem}"
            workflow_registry.register_workflow(
                DomainWorkflow(
                    domain=domain_key,
                    workflow_id=workflow_id,
                    file_path=workflow_path,
                    file_type=workflow_path.suffix.lstrip("."),
                )
            )

    def _register_capabilities(self, manifest: DomainManifest) -> None:
        capabilities_path = manifest.path / "capabilities"
        if not capabilities_path.exists():
            return

        domain_key = domain_registry._domain_key(manifest.name)
        manuals: dict[str, dict[str, Any]] = {}
        file_paths: dict[str, str] = {}
        for tool_path in self._iter_files(capabilities_path, [".json"]):
            try:
                with tool_path.open("r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except Exception as exc:
                logger.warning("Failed to read domain tool: %s (%s)", tool_path, exc)
                continue

            name = data.get("name") or tool_path.stem
            data["name"] = name
            data["_domain"] = domain_key
            manuals[name] = data
            file_paths[name] = str(tool_path)

        if manuals:
            added = register_utcp_manuals(
                manuals,
                source=f"domain:{domain_key}",
                file_paths=file_paths,
                category=f"domain.{domain_key}",
            )
            logger.info(
                "[DomainLoader] Registered %s tools for domain '%s'",
                added,
                manifest.name,
            )

    @staticmethod
    def _iter_files(root: Path, suffixes: Iterable[str]) -> Iterable[Path]:
        for path in root.rglob("*"):
            if path.is_file() and path.suffix in suffixes:
                yield path


def load_domains(
    *,
    base_path: Path | None = None,
    manifests: Iterable[DomainManifest] | None = None,
) -> list[DomainManifest]:
    loader = DomainLoader(base_path=base_path)
    return loader.load(manifests=manifests)


def build_workflow_execution(workflow_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Resolve a domain workflow into (pipeline_graph, processor_map).

    Domain workflows should avoid processor nodes unless they manage processor_map
    externally. This helper returns an empty processor_map by default.
    """
    graph = workflow_registry.get_workflow_graph(workflow_id)
    if not graph:
        raise ValueError(f"Domain workflow not found: {workflow_id}")
    return graph, {}
