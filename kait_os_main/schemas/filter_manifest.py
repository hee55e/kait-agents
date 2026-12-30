from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _normalize_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if item is None:
            continue
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def _normalize_string_mapping(value: Any) -> dict[str, str] | None:
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict):
        return None

    normalized: dict[str, str] = {}
    for raw_key, raw_path in value.items():
        key = str(raw_key).strip() if raw_key is not None else ""
        path = str(raw_path).strip() if raw_path is not None else ""
        if not key or not path:
            continue
        normalized[key] = path

    return normalized or None


class ApplySignature(BaseModel):
    """Defines how a filter's apply() method should be called."""

    type: Literal[
        "basic",  # (processor, pipeline_state)
        "pipeline_only",  # (pipeline_state)
        "user_aware",  # (processor, pipeline_state, user_id)
        "configurable",  # (processor, pipeline_state, user_id, config)
        "history",  # (session_id, perception_config, user_id, ai_instance_id, attachments, pipeline_state)
        "pipeline_state_aware",  # (processor, pipeline_state) - pipeline_state에서 확장 정보 사용
        "custom",  # params-defined argument list
    ] = "basic"

    params: list[str] | None = None
    config_source: str | None = None
    param_mappings: dict[str, str] | None = None

    @field_validator("params", mode="before")
    @classmethod
    def normalize_params(cls, value: Any) -> list[str] | None:
        normalized = _normalize_string_list(value)
        return normalized or None

    @field_validator("config_source", mode="before")
    @classmethod
    def normalize_config_source(cls, value: Any) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        return text or None

    @field_validator("param_mappings", mode="before")
    @classmethod
    def normalize_param_mappings(cls, value: Any) -> dict[str, str] | None:
        return _normalize_string_mapping(value)


class CachingConfig(BaseModel):
    """Defines caching behavior and context-assembly volatility for a context filter.

    ``cacheable`` controls reusable ContextBuilder run_cache eligibility.
    ``cache_scope`` declares effective-context volatility/provenance. It does not
    create a positive global/session cache owner; the active runtime boundary is
    negative: ``volatile_runtime`` forces ContextBuilder to bypass filter result
    reuse for that filter.
    """

    cacheable: bool = False
    cache_key_includes: list[str] = Field(default_factory=lambda: ["processor_id", "session_id"])
    condition: str | None = None
    cache_scope: Literal[
        "global_static",
        "processor_static",
        "session_memoized",
        "request_dynamic",
        "volatile_runtime",
    ] | None = None

    @field_validator("cache_key_includes", mode="before")
    @classmethod
    def normalize_cache_key_includes(cls, value: Any) -> list[str]:
        normalized = _normalize_string_list(value)
        return normalized or ["processor_id", "session_id"]

    @field_validator("condition", mode="before")
    @classmethod
    def normalize_condition(cls, value: Any) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        return text or None

    @field_validator("cache_scope", mode="before")
    @classmethod
    def normalize_cache_scope(cls, value: Any) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        return text or None


class FilterRuntimeValidation(BaseModel):
    """Compat-first validation policy for runtime filter execution."""

    mode: Literal["compat", "strict"] = "compat"
    normalize_legacy_context_part_aliases: bool = True
    enforce_output_bucket: bool = True
    drop_invalid_results_in_compat_mode: bool = True


class FilterRuntimeContract(BaseModel):
    """Explicit runtime contract surface for context filters."""

    input_contract: Literal["manifest_apply_signature_kwargs"] = "manifest_apply_signature_kwargs"
    output_contract: Literal["context_part_or_list"] = "context_part_or_list"
    dependency_shape: Literal["filter_type_names"] = "filter_type_names"
    database_requirement: Literal["required", "none", "dynamic"] | None = None
    validation: FilterRuntimeValidation = Field(default_factory=FilterRuntimeValidation)


class MaterializedProjectionBudgetConfig(BaseModel):
    """Optional token-budget policy for materialized context projections."""

    max_tokens: int | None = None
    overflow: Literal["truncate_middle", "error", "none"] = "truncate_middle"
    chars_per_token: int = 4

    @field_validator("max_tokens", mode="before")
    @classmethod
    def normalize_max_tokens(cls, value: Any) -> int | None:
        if value in (None, "", 0, "0"):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    @field_validator("chars_per_token", mode="before")
    @classmethod
    def normalize_chars_per_token(cls, value: Any) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return 4
        return max(1, parsed)


class MaterializedProjectionConfig(BaseModel):
    """Opt-in manifest contract for revision-indexed materialized projections.

    Missing/disabled config is inert and must not change filter execution.
    """

    enabled: bool = False
    revision_dependencies: list[str] = Field(default_factory=list)
    identity_dependencies: list[str] = Field(default_factory=list)
    query_dependencies: list[str] = Field(default_factory=list)
    projection_dependencies: list[str] = Field(default_factory=list)
    materializer_version: str = "v1"
    cache_scope: Literal["run_cache"] = "run_cache"
    budget: MaterializedProjectionBudgetConfig = Field(default_factory=MaterializedProjectionBudgetConfig)

    @field_validator(
        "revision_dependencies",
        "identity_dependencies",
        "query_dependencies",
        "projection_dependencies",
        mode="before",
    )
    @classmethod
    def normalize_dependency_lists(cls, value: Any) -> list[str]:
        return _normalize_string_list(value)

    @field_validator("materializer_version", mode="before")
    @classmethod
    def normalize_materializer_version(cls, value: Any) -> str:
        text = str(value or "").strip()
        return text or "v1"


class FilterManifest(BaseModel):
    """Schema wrapper for filter manifest entries (extensible)."""

    name: str
    filter_type: str
    output_type: str
    entry_point: str
    class_name: str

    selection_policy: Literal["selectable", "derived"] = "selectable"
    # Only audited first-party sources are eligible, even when this is true.
    session_pinnable: bool = Field(default=False, strict=True)

    #: Declares that this filter belongs to a contract every processor shares,
    #: rather than to a processor-local capability. ``perception_pipeline`` is
    #: authoritative when a processor declares one, so a filter absent from it
    #: never runs; ``always_active`` is the only declaration that overrides that
    #: absence. Its sole consumer is ``ContextBuilderOrdering._apply_manifest_always_active``.
    always_active: bool = False
    dependencies: list[str] = Field(default_factory=list)
    apply_signature: ApplySignature = Field(default_factory=ApplySignature)
    caching: CachingConfig = Field(default_factory=CachingConfig)
    runtime_contract: FilterRuntimeContract = Field(default_factory=FilterRuntimeContract)
    materialized_projection: MaterializedProjectionConfig = Field(default_factory=MaterializedProjectionConfig)

    model_config = ConfigDict(extra="allow")

    @field_validator("name", "filter_type", "output_type", "entry_point", "class_name", mode="before")
    @classmethod
    def normalize_required_strings(cls, value: Any) -> str:
        text = str(value).strip() if value is not None else ""
        if not text:
            raise ValueError("value must not be blank")
        return text

    @field_validator("dependencies", mode="before")
    @classmethod
    def normalize_dependencies(cls, value: Any) -> list[str]:
        return _normalize_string_list(value)

    @model_validator(mode="after")
    def validate_runtime_contract(self) -> FilterManifest:
        self.output_type = str(self.output_type).strip()
        return self
