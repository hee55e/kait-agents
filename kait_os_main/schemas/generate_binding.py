from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator


SUPPORTED_GENERATE_TRANSFORMS: tuple[str, ...] = (
    "TEXT->IMAGE",
    "IMAGE->IMAGE",
    "TEXT->VIDEO",
    "IMAGE->VIDEO",
    "VIDEO->VIDEO",
    "TEXT->TTS",
    "TEXT->AUDIO",
    "IMAGE->AUDIO",
    "AUDIO->STT",
)

GENERATE_OUTPUT_SLOTS: tuple[str, ...] = ("IMAGE", "VIDEO", "AUDIO", "TTS", "STT")

SUPPORTED_REASON_CODES: tuple[str, ...] = (
    "no_binding",
    "hidden_by_runtime_profile",
    "required_env_missing",
    "required_option_missing",
    "provider_dependency_missing",
    "target_disabled",
    "unsupported_transform",
    "runtime_unavailable",
    "invalid_source_shape",
    "invalid_configuration",
    "selected_engine_unsupported_transform",
    "missing_operation",
    "invalid_operation",
)

GENERATE_CAPABILITY_STATUSES: tuple[str, ...] = (
    "available",
    "configured_but_blocked",
    "supported_but_unconfigured",
    "unsupported",
)


def normalize_binding_set_name(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("binding set name is required")
    return text.replace(" ", "_")


def normalize_generate_slot(value: str) -> str:
    text = str(value or "").strip().upper()
    if text not in GENERATE_OUTPUT_SLOTS:
        raise ValueError(f"unsupported generate slot: {value}")
    return text


def normalize_engine_id(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("engine_id is required")
    return text



def normalize_env_key_ref(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("env key reference is required")
    return text


def normalize_engine_env_key_refs(value: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    normalized: dict[str, dict[str, str]] = {}
    for engine_id, refs in (value or {}).items():
        normalized_engine_id = normalize_engine_id(str(engine_id))
        if not isinstance(refs, dict):
            continue
        normalized_refs: dict[str, str] = {}
        for default_key, env_key_ref in refs.items():
            normalized_default = normalize_env_key_ref(str(default_key))
            normalized_ref = normalize_env_key_ref(str(env_key_ref))
            normalized_refs[normalized_default] = normalized_ref
        if normalized_refs:
            normalized[normalized_engine_id] = normalized_refs
    return normalized


def normalize_engine_options(value: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    normalized: dict[str, dict[str, Any]] = {}
    for engine_id, options in (value or {}).items():
        normalized_engine_id = normalize_engine_id(str(engine_id))
        if not isinstance(options, dict):
            continue
        normalized_options: dict[str, Any] = {}
        for option_name, option_value in options.items():
            normalized_name = str(option_name or "").strip()
            # Preserve explicit invalid OpenAI image model values for downstream
            # schema validation; dropping them would silently select a new default.
            if normalized_engine_id == "openai_gpt_image_2" and normalized_name == "model":
                normalized_options[normalized_name] = option_value.strip() if isinstance(option_value, str) else option_value
                continue
            if not normalized_name or option_value is None:
                continue
            if isinstance(option_value, str):
                option_value = option_value.strip()
                if not option_value:
                    continue
            normalized_options[normalized_name] = option_value
        if normalized_options:
            normalized[normalized_engine_id] = normalized_options
    return normalized

class GenerateBindingSetBase(BaseModel):
    name: str
    display_name: str | None = None
    description: str | None = None
    slot_selections: dict[str, str] = Field(default_factory=dict)
    engine_env_key_refs: dict[str, dict[str, str]] = Field(default_factory=dict)
    engine_options: dict[str, dict[str, Any]] = Field(default_factory=dict)
    is_default: bool = False
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return normalize_binding_set_name(value)

    @model_validator(mode="after")
    def _validate_slot_selections(self) -> "GenerateBindingSetBase":
        if self.slot_selections is None:
            return self
        normalized: dict[str, str] = {}
        for slot, engine_id in self.slot_selections.items():
            normalized[normalize_generate_slot(slot)] = normalize_engine_id(engine_id)
        self.slot_selections = normalized
        return self

    @model_validator(mode="after")
    def _validate_engine_env_key_refs(self) -> "GenerateBindingSetBase":
        if self.engine_env_key_refs is None:
            return self
        self.engine_env_key_refs = normalize_engine_env_key_refs(self.engine_env_key_refs)
        return self

    @model_validator(mode="after")
    def _validate_engine_options(self) -> "GenerateBindingSetBase":
        if self.engine_options is None:
            return self
        self.engine_options = normalize_engine_options(self.engine_options)
        return self


class GenerateBindingSetCreate(GenerateBindingSetBase):
    slot_selections: dict[str, str] | None = None
    engine_env_key_refs: dict[str, dict[str, str]] | None = None
    engine_options: dict[str, dict[str, Any]] | None = None

    @model_validator(mode="after")
    def _validate_slot_selections(self) -> "GenerateBindingSetCreate":
        if self.slot_selections is None:
            return self
        normalized: dict[str, str] = {}
        for slot, engine_id in self.slot_selections.items():
            normalized[normalize_generate_slot(slot)] = normalize_engine_id(engine_id)
        self.slot_selections = normalized
        return self

    @model_validator(mode="after")
    def _validate_engine_env_key_refs(self) -> "GenerateBindingSetCreate":
        if self.engine_env_key_refs is None:
            return self
        self.engine_env_key_refs = normalize_engine_env_key_refs(self.engine_env_key_refs)
        return self

    @model_validator(mode="after")
    def _validate_engine_options(self) -> "GenerateBindingSetCreate":
        if self.engine_options is None:
            return self
        self.engine_options = normalize_engine_options(self.engine_options)
        return self


class GenerateBindingSetUpdate(BaseModel):
    display_name: str | None = None
    description: str | None = None
    slot_selections: dict[str, str] | None = None
    engine_env_key_refs: dict[str, dict[str, str]] | None = None
    engine_options: dict[str, dict[str, Any]] | None = None
    is_default: bool | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _validate_slot_selections(self) -> "GenerateBindingSetUpdate":
        if self.slot_selections is None:
            return self
        normalized: dict[str, str] = {}
        for slot, engine_id in self.slot_selections.items():
            normalized[normalize_generate_slot(slot)] = normalize_engine_id(engine_id)
        self.slot_selections = normalized
        return self

    @model_validator(mode="after")
    def _validate_engine_env_key_refs(self) -> "GenerateBindingSetUpdate":
        if self.engine_env_key_refs is None:
            return self
        self.engine_env_key_refs = normalize_engine_env_key_refs(self.engine_env_key_refs)
        return self

    @model_validator(mode="after")
    def _validate_engine_options(self) -> "GenerateBindingSetUpdate":
        if self.engine_options is None:
            return self
        self.engine_options = normalize_engine_options(self.engine_options)
        return self


class GenerateBindingSet(GenerateBindingSetBase):
    binding_set_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("binding_set_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class GenerateCapabilityRow(BaseModel):
    transform: str
    from_modality: str = Field(alias="from")
    to_modality: str = Field(alias="to")
    slot: Literal["IMAGE", "VIDEO", "AUDIO", "TTS", "STT"]
    status: Literal["available", "configured_but_blocked", "supported_but_unconfigured", "unsupported"]
    reason_code: str | None = None
    reason: str | None = None
    requires_approval: bool = False
    prompt_supported: bool = True
    prompt_required: bool = False
    selected_engine: dict[str, Any] | None = None
    resolved_route: dict[str, Any] | None = None
    credential_readiness: dict[str, Any] | None = None
    option_readiness: dict[str, Any] | None = None
    selected_options: dict[str, Any] | None = None
    effective_configuration: dict[str, Any] | None = None
    operation_readiness: dict[str, Any] | None = None
    configure_action: dict[str, Any] | None = None
    candidate_engines: list[dict[str, Any]] = Field(default_factory=list)
    output_segment_type: str
    output_modality: str

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("transform")
    @classmethod
    def _validate_transform(cls, value: str) -> str:
        text = str(value or "").strip().upper()
        if text not in SUPPORTED_GENERATE_TRANSFORMS:
            raise ValueError(f"unsupported generate transform: {value}")
        return text

    @field_validator("reason_code")
    @classmethod
    def _validate_reason_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if text not in SUPPORTED_REASON_CODES:
            raise ValueError(f"unsupported reason code: {value}")
        return text
