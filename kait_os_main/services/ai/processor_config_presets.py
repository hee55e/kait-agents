"""Processor-owned named config preset persistence and activation."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.jsonb_validation import validate_processor_config
from kait_os_main.schemas.processor_config_presets import ProcessorConfigPresetCollection
from kait_os_main.services.ai.processor_config_preset_support import (
    PresetConfigUnverifiableError,
    active_preset_matches_config,
    preserve_same_provider_credentials,
    sanitize_preset_config,
)
from kait_os_main.services.ai.processor_update_support import normalize_llm_config
from kait_os_main.tools.allowed_tools import normalize_allowed_tool_names

_MAX_PRESETS_PER_PROCESSOR = 50


class ProcessorConfigPresetError(ValueError):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _credential_free(config: object, *, processor_type: str | None = None) -> dict[str, object]:
    try:
        return sanitize_preset_config(config, processor_type=processor_type)
    except PresetConfigUnverifiableError as exc:
        raise ProcessorConfigPresetError(str(exc), status_code=422) from exc


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_name(name: str) -> str:
    normalized = str(name or "").strip()
    if not normalized:
        raise ProcessorConfigPresetError("Preset name must not be blank", status_code=422)
    if len(normalized) > 120:
        raise ProcessorConfigPresetError("Preset name must be 120 characters or fewer", status_code=422)
    return normalized


def _normalize_presets(raw_presets: Any, *, processor_type: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(raw_presets, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw_presets:
        if not isinstance(item, dict):
            continue
        preset_id = str(item.get("preset_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not preset_id or not name:
            continue
        try:
            UUID(preset_id)
        except (TypeError, ValueError):
            continue
        created_at = str(item.get("created_at") or "").strip() or _now_iso()
        updated_at = str(item.get("updated_at") or "").strip() or created_at
        normalized.append(
            {
                "preset_id": preset_id,
                "name": name,
                "config": _credential_free(item.get("config"), processor_type=processor_type),
                "created_at": created_at,
                "updated_at": updated_at,
            }
        )
    return normalized


def _collection(processor: ProcessorUnit) -> ProcessorConfigPresetCollection:
    presets = _normalize_presets(
        getattr(processor, "config_presets", None), processor_type=getattr(processor, "processor_type", None)
    )
    active_id = str(getattr(processor, "active_config_preset_id", None) or "").strip() or None
    if active_id and not any(item["preset_id"] == active_id for item in presets):
        active_id = None
    return ProcessorConfigPresetCollection.model_validate(
        {"presets": presets, "active_preset_id": active_id}
    )


def _find_preset_index(presets: list[dict[str, Any]], preset_id: UUID) -> int:
    target = str(preset_id)
    for index, preset in enumerate(presets):
        if preset.get("preset_id") == target:
            return index
    raise ProcessorConfigPresetError("Processor config preset not found", status_code=404)


def _ensure_unique_name(
    presets: list[dict[str, Any]],
    name: str,
    *,
    exclude_preset_id: UUID | None = None,
) -> None:
    target = name.casefold()
    excluded = str(exclude_preset_id) if exclude_preset_id else None
    if any(
        preset.get("preset_id") != excluded
        and str(preset.get("name") or "").strip().casefold() == target
        for preset in presets
    ):
        raise ProcessorConfigPresetError("A preset with this name already exists", status_code=409)


def _validate_snapshot(processor: ProcessorUnit, config: Any) -> dict[str, Any]:
    if processor.processor_type in CONTEXT_FREE_PROCESSOR_TYPES:
        validated = validate_processor_config(config, processor.processor_type)
        return validated.model_dump(mode="json", exclude_none=True)
    sanitized = _credential_free(config, processor_type=processor.processor_type)
    if processor.processor_type == "llm":
        sanitized = normalize_llm_config(sanitized)
    validated = validate_processor_config(sanitized, processor.processor_type)
    return _credential_free(validated.model_dump(exclude_none=True), processor_type=processor.processor_type)


async def _owned_processor(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
) -> ProcessorUnit:
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id))
    processor = result.scalar_one_or_none()
    if processor is None:
        raise ProcessorConfigPresetError("Processor not found", status_code=404)
    if processor.user_id != user_id:
        raise ProcessorConfigPresetError("Processor access denied", status_code=403)
    return processor


async def list_presets(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
) -> ProcessorConfigPresetCollection:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    return _collection(processor)


async def create_preset(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
    name: str,
    config: dict[str, Any],
) -> ProcessorConfigPresetCollection:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    presets = _normalize_presets(processor.config_presets, processor_type=processor.processor_type)
    if len(presets) >= _MAX_PRESETS_PER_PROCESSOR:
        raise ProcessorConfigPresetError(
            f"A Processor can store at most {_MAX_PRESETS_PER_PROCESSOR} config presets",
            status_code=409,
        )
    normalized_name = _normalize_name(name)
    _ensure_unique_name(presets, normalized_name)
    now = _now_iso()
    presets.append(
        {
            "preset_id": str(uuid4()),
            "name": normalized_name,
            "config": _validate_snapshot(processor, config),
            "created_at": now,
            "updated_at": now,
        }
    )
    processor.config_presets = presets
    await db.flush()
    await db.refresh(processor)
    return _collection(processor)


async def save_current_preset(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
    preset_id: UUID,
    config: dict[str, Any],
) -> ProcessorConfigPresetCollection:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    presets = _normalize_presets(processor.config_presets, processor_type=processor.processor_type)
    index = _find_preset_index(presets, preset_id)
    presets[index] = {
        **presets[index],
        "config": _validate_snapshot(processor, config),
        "updated_at": _now_iso(),
    }
    processor.config_presets = presets
    if str(processor.active_config_preset_id or "") == str(preset_id) and not active_preset_matches_config(
        presets,
        preset_id,
        processor.config,
        processor_type=processor.processor_type,
    ):
        processor.active_config_preset_id = None
    await db.flush()
    await db.refresh(processor)
    return _collection(processor)


async def rename_preset(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
    preset_id: UUID,
    name: str,
) -> ProcessorConfigPresetCollection:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    presets = _normalize_presets(processor.config_presets)
    index = _find_preset_index(presets, preset_id)
    normalized_name = _normalize_name(name)
    _ensure_unique_name(presets, normalized_name, exclude_preset_id=preset_id)
    presets[index] = {**presets[index], "name": normalized_name, "updated_at": _now_iso()}
    processor.config_presets = presets
    await db.flush()
    await db.refresh(processor)
    return _collection(processor)


async def activate_preset(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
    preset_id: UUID,
) -> tuple[ProcessorUnit, ProcessorConfigPresetCollection]:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    presets = _normalize_presets(processor.config_presets, processor_type=processor.processor_type)
    index = _find_preset_index(presets, preset_id)
    activated_config = _validate_snapshot(processor, presets[index]["config"])
    if processor.processor_type not in CONTEXT_FREE_PROCESSOR_TYPES:
        try:
            activated_config = preserve_same_provider_credentials(activated_config, processor.config)
        except PresetConfigUnverifiableError as exc:
            raise ProcessorConfigPresetError(str(exc), status_code=422) from exc
        activated_config["tools"] = normalize_allowed_tool_names(processor.allowed_tools)
    processor.config_presets = presets
    processor.config = deepcopy(activated_config)
    processor.active_config_preset_id = str(preset_id)
    await db.flush()
    await db.refresh(processor)
    return processor, _collection(processor)


async def delete_preset(
    *,
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID,
    preset_id: UUID,
) -> ProcessorConfigPresetCollection:
    processor = await _owned_processor(db=db, processor_id=processor_id, user_id=user_id)
    presets = _normalize_presets(processor.config_presets, processor_type=processor.processor_type)
    index = _find_preset_index(presets, preset_id)
    presets.pop(index)
    processor.config_presets = presets
    if str(processor.active_config_preset_id or "") == str(preset_id):
        processor.active_config_preset_id = None
    await db.flush()
    await db.refresh(processor)
    return _collection(processor)
