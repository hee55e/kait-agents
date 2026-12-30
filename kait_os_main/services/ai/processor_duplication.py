"""Build the create payload that turns one owned Processor into an independent copy.

A duplicate is a *true copy*: every behavioural field of the source Processor
(model config, hard-bound tools, skills and sub-agent approvals stored inside
``config``, context filters, perception config, category) moves to the new row,
and the new row owns it. Nothing stays shared with the source afterwards, so
editing one Processor never changes the other.

Three things are deliberately not carried over verbatim:

- ``config_presets`` receive fresh ``preset_id`` values, because those ids are
  Processor-owned snapshot keys, and ``active_config_preset_id`` is remapped onto
  the copied snapshot so the duplicate opens on the same preset the source used.
- the name is caller-controlled; two Processors cannot be told apart in the
  explorer under one label.
- ``description`` is only replaced when the caller actually sends one, so an
  omitted description keeps the source text instead of silently blanking it.

Credentials stay as they are. The source config is copied for the same owner, so
this creates no new exposure, and a duplicate that could not run without
re-entering a key would not be a copy at all.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.schemas.cognitive_architecture import ProcessorUnitCreate

DUPLICATE_NAME_SUFFIX = " (copy)"
_FALLBACK_BASE_NAME = "Processor"


@dataclass(frozen=True)
class ProcessorDuplicatePayload:
    """Everything the create path needs, plus the Processor-owned preset pair."""

    create: ProcessorUnitCreate
    config_presets: list[dict[str, Any]] = field(default_factory=list)
    active_config_preset_id: str | None = None


def _normalize_duplicate_name(requested: str | None, source_name: str) -> str:
    candidate = str(requested or "").strip()
    if candidate:
        return candidate
    base = str(source_name or "").strip() or _FALLBACK_BASE_NAME
    return f"{base}{DUPLICATE_NAME_SUFFIX}"


def _remap_config_presets(source: Any) -> tuple[list[dict[str, Any]], str | None]:
    raw_presets = getattr(source, "config_presets", None)
    if not isinstance(raw_presets, list):
        return [], None

    active_source_id = str(getattr(source, "active_config_preset_id", None) or "").strip()
    presets: list[dict[str, Any]] = []
    active_remapped: str | None = None

    for item in raw_presets:
        if not isinstance(item, dict):
            continue
        source_preset_id = str(item.get("preset_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not source_preset_id or not name:
            continue
        try:
            UUID(source_preset_id)
        except (TypeError, ValueError):
            continue

        new_preset_id = str(uuid4())
        copied = deepcopy(item)
        copied["preset_id"] = new_preset_id
        presets.append(copied)
        if active_source_id and source_preset_id == active_source_id:
            active_remapped = new_preset_id

    return presets, active_remapped


def _uuid_list(value: Any) -> list[UUID]:
    if not isinstance(value, (list, tuple)):
        return []
    resolved: list[UUID] = []
    for item in value:
        if isinstance(item, UUID):
            resolved.append(item)
            continue
        try:
            resolved.append(UUID(str(item)))
        except (TypeError, ValueError, AttributeError):
            # A dangling filter reference must not abort the copy; the create path
            # validates the remaining ids against real filters.
            continue
    return resolved


def build_duplicate_create_payload(
    source: Any,
    *,
    name: str | None = None,
    description: str | None = None,
    description_provided: bool = False,
) -> ProcessorDuplicatePayload:
    """Return the create payload for an independent copy of ``source``."""

    source_name = str(getattr(source, "name", "") or "")
    source_description = getattr(source, "description", None)
    source_config = getattr(source, "config", None)
    source_perception_config = getattr(source, "perception_config", None)
    source_allowed_tools = getattr(source, "allowed_tools", None)

    create = ProcessorUnitCreate(
        name=_normalize_duplicate_name(name, source_name),
        description=description if description_provided else source_description,
        processor_type=str(getattr(source, "processor_type", "") or ""),
        config=deepcopy(source_config) if isinstance(source_config, dict) else {},
        perception_config=deepcopy(source_perception_config) if isinstance(source_perception_config, dict) else None,
        perception_pipeline=_uuid_list(getattr(source, "perception_pipeline", None)),
        allowed_tools=[str(tool) for tool in source_allowed_tools] if isinstance(source_allowed_tools, (list, tuple)) else [],
        exclude_from_final_context=bool(getattr(source, "exclude_from_final_context", False)),
        category=str(getattr(source, "category", "") or ""),
    )

    presets, active_preset_id = _remap_config_presets(source)
    return ProcessorDuplicatePayload(
        create=create,
        config_presets=presets,
        active_config_preset_id=active_preset_id,
    )
