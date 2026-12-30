from __future__ import annotations

from typing import Any

from kait_os_main.schemas.generate_binding import (
    GENERATE_OUTPUT_SLOTS,
    GenerateBindingSetCreate,
    normalize_engine_env_key_refs,
    normalize_engine_options,
)


DEFAULT_BINDING_SET_NAME = "generate_default"

_LEGACY_SLOT_PRIORITY: dict[str, tuple[str, ...]] = {
    "IMAGE": ("TEXT->IMAGE", "IMAGE->IMAGE"),
    "VIDEO": ("TEXT->VIDEO", "IMAGE->VIDEO", "VIDEO->VIDEO"),
    "AUDIO": ("TEXT->AUDIO",),
    "TTS": ("TEXT->TTS",),
    "STT": ("AUDIO->STT",),
}


def _coerce_engine_id(value: Any) -> tuple[str | None, bool]:
    from .registry import get_generate_registry

    if isinstance(value, str):
        engine_id = value.strip()
        return (engine_id or None, False)
    if not isinstance(value, dict):
        return (None, False)
    engine_id = str(value.get("engine_id") or "").strip()
    if engine_id:
        return (engine_id, False)
    target_ref = str(value.get("target_ref") or "").strip()
    if target_ref:
        return (get_generate_registry().engine_id_for_target_ref(target_ref), True)
    return (None, False)


def infer_slot_selections_from_legacy_bindings(raw_bindings: Any) -> dict[str, str]:
    if not isinstance(raw_bindings, dict):
        return {}
    inferred: dict[str, str] = {}
    from .registry import get_generate_registry

    registry = get_generate_registry()
    for slot, transforms in _LEGACY_SLOT_PRIORITY.items():
        for transform in transforms:
            refs = raw_bindings.get(transform)
            if not isinstance(refs, list) or not refs:
                continue
            first = refs[0]
            if not isinstance(first, dict):
                continue
            target_ref = str(first.get("target_ref") or "").strip()
            engine_id = registry.engine_id_for_target_ref(target_ref)
            if engine_id:
                inferred[slot] = engine_id
                break
    return inferred


def normalize_slot_selections_payload(raw_value: Any) -> tuple[dict[str, str], str]:
    if isinstance(raw_value, dict) and isinstance(raw_value.get("slot_selections"), dict):
        return normalize_slot_selections_payload(raw_value.get("slot_selections"))

    if not isinstance(raw_value, dict):
        return {}, "slot_engine_ids"

    normalized: dict[str, str] = {}
    used_target_fallback = False
    for slot in GENERATE_OUTPUT_SLOTS:
        engine_id, used_target = _coerce_engine_id(raw_value.get(slot))
        if engine_id:
            normalized[slot] = engine_id
            used_target_fallback = used_target_fallback or used_target

    if normalized:
        if used_target_fallback:
            return normalized, "legacy_slot_targets"
        return normalized, "slot_engine_ids"

    if any("->" in str(key) for key in raw_value.keys()):
        return infer_slot_selections_from_legacy_bindings(raw_value), "legacy_transform_bindings"

    return {}, "slot_engine_ids"


def normalize_engine_env_key_refs_payload(raw_value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(raw_value, dict):
        return {}

    nested_refs = raw_value.get("engine_env_key_refs")
    if isinstance(nested_refs, dict):
        return normalize_engine_env_key_refs(nested_refs)

    # Current storage envelopes always own slot selections separately. When the
    # optional env-ref field is absent, treating the whole envelope as an
    # engine->env map corrupts the projection into {"slot_selections": {...}}.
    if isinstance(raw_value.get("slot_selections"), dict):
        return {}

    return normalize_engine_env_key_refs(raw_value)


def normalize_engine_options_payload(raw_value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_value, dict):
        return {}
    nested_options = raw_value.get("engine_options")
    if isinstance(nested_options, dict):
        return normalize_engine_options(nested_options)
    return {}


def normalize_binding_set_storage(raw_value: Any) -> dict[str, Any]:
    """Normalize stored binding JSON into the current nested binding-set shape."""
    slot_selections, _storage_contract = normalize_slot_selections_payload(raw_value)
    return {
        "slot_selections": slot_selections,
        "engine_env_key_refs": normalize_engine_env_key_refs_payload(raw_value),
        "engine_options": normalize_engine_options_payload(raw_value),
    }


def build_binding_storage_payload(
    *,
    slot_selections: dict[str, str] | None = None,
    engine_env_key_refs: dict[str, dict[str, str]] | None = None,
    engine_options: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    storage: dict[str, Any] = {"slot_selections": dict(slot_selections or {})}
    refs = normalize_engine_env_key_refs_payload(engine_env_key_refs or {})
    options = normalize_engine_options(engine_options or {})
    if refs:
        storage["engine_env_key_refs"] = refs
    if options:
        storage["engine_options"] = options
    return storage


def build_default_binding_set_payload() -> GenerateBindingSetCreate:
    return GenerateBindingSetCreate(
        name=DEFAULT_BINDING_SET_NAME,
        display_name="Generate Default",
        is_default=True,
        slot_selections={
            "IMAGE": "openai_gpt_image_2",
            "VIDEO": "veo",
            "AUDIO": "kling_audio",
            "TTS": "kling_tts",
        },
        engine_env_key_refs={},
        engine_options={},
    )


def binding_set_to_payload(record: Any) -> dict[str, Any]:
    raw_slot_selections = getattr(record, "slot_selections", None)
    if raw_slot_selections is None:
        raw_slot_selections = getattr(record, "bindings", None)
    slot_selections, storage_contract = normalize_slot_selections_payload(raw_slot_selections)
    engine_env_key_refs = normalize_engine_env_key_refs_payload(raw_slot_selections)
    engine_options = normalize_engine_options_payload(raw_slot_selections)
    return {
        "binding_set_id": str(getattr(record, "binding_set_id", "")),
        "name": getattr(record, "name", None),
        "display_name": getattr(record, "display_name", None),
        "description": getattr(record, "description", None),
        "slot_selections": dict(slot_selections),
        "engine_env_key_refs": engine_env_key_refs,
        "engine_options": engine_options,
        "storage_contract": storage_contract,
        "is_default": bool(getattr(record, "is_default", False)),
        "is_active": bool(getattr(record, "is_active", True)),
    }
