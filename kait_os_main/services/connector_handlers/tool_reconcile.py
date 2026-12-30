"""Connector-owned user-tool provenance and idempotent reconcile helpers."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

PROVENANCE_CONTRACT_VERSION = 1
SYNC_CREATED = "created"
SYNC_UPDATED = "updated"
SYNC_UNCHANGED = "unchanged"
SYNC_CONFLICT = "conflict"
SYNC_REMOVED = "removed"


@dataclass(frozen=True, slots=True)
class ToolReconcileResult:
    status: str
    tool_id: str | None = None
    tool_name: str | None = None
    definition_hash: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": self.status,
            "tool_id": self.tool_id,
            "tool_name": self.tool_name,
            "definition_hash": self.definition_hash,
        }
        if self.message:
            result["message"] = self.message
        return result


def canonical_definition_hash(definition: dict[str, Any]) -> str:
    """Hash a secret-free UTCP definition using deterministic JSON."""
    payload = deepcopy(definition or {})
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("connector_provenance", None)
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def attach_connector_provenance(
    definition: dict[str, Any],
    *,
    connector_id: str,
    connector_type: str,
    original_tool_name: str,
) -> str:
    metadata = definition.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
        definition["metadata"] = metadata

    definition_hash = canonical_definition_hash(definition)
    metadata["connector_provenance"] = {
        "contract_version": PROVENANCE_CONTRACT_VERSION,
        "definition_id": connector_id,
        "connector_type": connector_type,
        "original_tool_name": original_tool_name,
        "definition_hash": definition_hash,
    }
    return definition_hash


def get_connector_provenance(definition: dict[str, Any] | None) -> dict[str, Any] | None:
    metadata = (definition or {}).get("metadata")
    if not isinstance(metadata, dict):
        return None
    provenance = metadata.get("connector_provenance")
    return provenance if isinstance(provenance, dict) else None


def validate_connector_provenance(
    definition: dict[str, Any] | None,
    *,
    connector_id: str,
    connector_type: str | None = None,
    original_tool_name: str | None = None,
) -> bool:
    """Validate stored provenance against the current secret-free definition."""
    provenance = get_connector_provenance(definition)
    if not provenance:
        return False
    if provenance.get("contract_version") != PROVENANCE_CONTRACT_VERSION:
        return False
    if provenance.get("definition_id") != connector_id:
        return False
    if connector_type is not None and provenance.get("connector_type") != connector_type:
        return False
    stored_original_name = provenance.get("original_tool_name")
    if not isinstance(stored_original_name, str) or not stored_original_name.strip():
        return False
    if original_tool_name is not None and stored_original_name != original_tool_name:
        return False

    stored_hash = provenance.get("definition_hash")
    if not isinstance(stored_hash, str) or not stored_hash:
        return False
    return stored_hash == canonical_definition_hash(definition or {})


def get_definition_hash(definition: dict[str, Any] | None) -> str | None:
    provenance = get_connector_provenance(definition)
    if not provenance:
        return None
    value = provenance.get("definition_hash")
    return str(value) if value else None


def classify_removal_target(
    *,
    existing: Any,
    connector_id: str,
    connector_type: str | None = None,
    original_tool_name: str | None = None,
) -> str:
    """Authorize a connector-owned removal only with intact exact provenance."""
    existing_definition = existing.definition if isinstance(getattr(existing, "definition", None), dict) else {}
    existing_metadata = existing_definition.get("metadata") if isinstance(existing_definition, dict) else {}
    existing_connector_id = existing_metadata.get("connector_id") if isinstance(existing_metadata, dict) else None
    resolved_original_name = original_tool_name or (
        existing_metadata.get("original_tool_name") if isinstance(existing_metadata, dict) else None
    )

    if existing_connector_id != connector_id:
        return SYNC_CONFLICT
    if not validate_connector_provenance(
        existing_definition,
        connector_id=connector_id,
        connector_type=connector_type,
        original_tool_name=str(resolved_original_name) if resolved_original_name else None,
    ):
        return SYNC_CONFLICT
    return SYNC_REMOVED


def classify_existing_tool(
    *,
    existing: Any,
    connector_id: str,
    desired_definition: dict[str, Any],
) -> str:
    """Classify connector reconcile without silently adopting unproven tools."""
    existing_definition = existing.definition if isinstance(getattr(existing, "definition", None), dict) else {}
    existing_metadata = existing_definition.get("metadata") if isinstance(existing_definition, dict) else {}
    desired_provenance = get_connector_provenance(desired_definition)
    expected_type = desired_provenance.get("connector_type") if desired_provenance else None
    expected_original_name = desired_provenance.get("original_tool_name") if desired_provenance else None
    existing_connector_id = existing_metadata.get("connector_id") if isinstance(existing_metadata, dict) else None

    if existing_connector_id != connector_id:
        return SYNC_CONFLICT
    if not desired_provenance or desired_provenance.get("definition_id") != connector_id:
        return SYNC_CONFLICT
    if not validate_connector_provenance(
        existing_definition,
        connector_id=connector_id,
        connector_type=str(expected_type) if expected_type else None,
        original_tool_name=str(expected_original_name) if expected_original_name else None,
    ):
        return SYNC_CONFLICT

    desired_hash = canonical_definition_hash(desired_definition)
    existing_hash = canonical_definition_hash(existing_definition)
    return SYNC_UNCHANGED if existing_hash == desired_hash else SYNC_UPDATED
