"""Manifest-declared MCP tool admission checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class MCPDeclaredToolAdmissionMixin:
    @staticmethod
    def _declared_tool_admission_contract(
        connector_config: dict[str, Any],
    ) -> tuple[set[str], dict[str, bool]] | None:
        """Return an opt-in exact tool/annotation admission contract from manifest metadata."""
        metadata = connector_config.get("metadata")
        if not isinstance(metadata, Mapping):
            return None
        capability_surface = metadata.get("capability_surface")
        if not isinstance(capability_surface, Mapping) or "expected_tools" not in capability_surface:
            return None

        raw_expected_tools = capability_surface.get("expected_tools")
        if not isinstance(raw_expected_tools, list) or not raw_expected_tools:
            raise ValueError(
                "MCP tool admission contract requires a non-empty "
                "metadata.capability_surface.expected_tools list"
            )

        expected_tools: list[str] = []
        for raw_name in raw_expected_tools:
            if not isinstance(raw_name, str) or not raw_name:
                raise ValueError("MCP expected_tools entries must be non-empty strings")
            if raw_name != raw_name.strip():
                raise ValueError("MCP expected_tools entries must not contain surrounding whitespace")
            expected_tools.append(raw_name)
        if len(set(expected_tools)) != len(expected_tools):
            raise ValueError("MCP expected_tools entries must be unique")

        raw_required_annotations = capability_surface.get("required_tool_annotations")
        if raw_required_annotations is None:
            return set(expected_tools), {}
        if not isinstance(raw_required_annotations, Mapping) or not raw_required_annotations:
            raise ValueError("MCP required_tool_annotations must be a non-empty object when declared")

        required_annotations: dict[str, bool] = {}
        for raw_key, raw_value in raw_required_annotations.items():
            if not isinstance(raw_key, str) or not raw_key.strip() or not isinstance(raw_value, bool):
                raise ValueError("MCP required_tool_annotations must map non-empty names to booleans")
            required_annotations[raw_key.strip()] = raw_value
        return set(expected_tools), required_annotations

    @classmethod
    def _enforce_declared_tool_admission(
        cls,
        *,
        connector_id: str,
        connector_config: dict[str, Any],
        discovered_tools: list[dict[str, Any]],
    ) -> None:
        """Fail closed before projection when an opt-in manifest contract is violated."""
        contract = cls._declared_tool_admission_contract(connector_config)
        if contract is None:
            return
        expected_tools, required_annotations = contract

        discovered_by_name: dict[str, dict[str, Any]] = {}
        duplicate_names: set[str] = set()
        invalid_names: list[str] = []
        for tool_info in discovered_tools:
            raw_name = tool_info.get("name") if isinstance(tool_info, Mapping) else None
            if not isinstance(raw_name, str) or not raw_name or raw_name != raw_name.strip():
                invalid_names.append(repr(raw_name))
                continue
            if raw_name in discovered_by_name:
                duplicate_names.add(raw_name)
            else:
                discovered_by_name[raw_name] = tool_info

        discovered_names = set(discovered_by_name)
        missing = sorted(expected_tools - discovered_names)
        unexpected = sorted(discovered_names - expected_tools)
        if missing or unexpected or duplicate_names or invalid_names:
            raise ValueError(
                f"MCP tool admission rejected for connector '{connector_id}': exact tool set mismatch "
                f"(missing={missing}, unexpected={unexpected}, duplicates={sorted(duplicate_names)}, "
                f"invalid_names={invalid_names})"
            )

        annotation_violations: list[str] = []
        if required_annotations:
            for tool_name in sorted(expected_tools):
                annotations = discovered_by_name[tool_name].get("annotations")
                if not isinstance(annotations, Mapping):
                    annotation_violations.append(f"{tool_name}:annotations_missing")
                    continue
                for annotation_name, expected_value in required_annotations.items():
                    actual_value = annotations.get(annotation_name)
                    if actual_value is not expected_value:
                        annotation_violations.append(
                            f"{tool_name}:{annotation_name}={actual_value!r} expected {expected_value!r}"
                        )
        if annotation_violations:
            raise ValueError(
                f"MCP tool admission rejected for connector '{connector_id}': unsafe tool annotations "
                f"({'; '.join(annotation_violations)})"
            )
