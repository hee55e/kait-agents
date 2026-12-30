"""
User Executor Config Schemas
사용자별 실행기 설정 스키마
"""

import re
from datetime import datetime
from typing import Any, Iterable, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kait_os_main.contracts.execution_limits import (
    TOOL_RECURSION_CONFIG_MAX_ITERATIONS,
    clamp_configured_tool_iteration_limit,
)


class UserExecutorConfigBase(BaseModel):
    """기본 설정 스키마"""

    # 실행 제한 - 0 = 무제한 sentinel, 양수는 설정값 그대로 사용
    max_iterations: int | None = Field(0, ge=0, le=TOOL_RECURSION_CONFIG_MAX_ITERATIONS)
    max_recursive_iterations: int | None = Field(0, ge=0, le=10000)  # 별도 재귀 깊이 설정: 0 = 무제한
    max_self_invokes: int | None = Field(100, ge=1, le=1000)
    max_message_preview_length: int | None = Field(200, ge=50, le=1000)

    # 메시지 제한 - 사실상 제한 없음
    max_log_summary_length: int | None = Field(50000, ge=100, le=500000)  # 최대 500KB
    max_tool_result_length: int | None = Field(1000000, ge=100, le=10000000)  # 최대 10MB

    # 타임아웃 - 0 = 무제한 (unlimited)
    tool_execution_timeout: int | None = Field(30, ge=0)
    llm_request_timeout: int | None = Field(600, ge=0)

    # 스트리밍
    streaming_chunk_size: int | None = Field(100, ge=10, le=1000)
    streaming_enabled: bool | None = True  # True = 스트리밍 켜짐 (기본값)

    # 디버깅
    debug_messages: bool | None = False
    debug_tool_calls: bool | None = False
    debug_execution_logs: bool | None = False

    # 첨부파일 파싱
    persist_attachments: bool | None = True  # 첨부파일 자동 파싱 마스터 토글
    save_parsed_to_history: bool | None = False  # 파싱 결과를 히스토리에 저장

    # 추가 설정
    custom_settings: dict[str, Any] | None = Field(default_factory=dict)  # parser_settings 포함


class UserExecutorConfigCreate(UserExecutorConfigBase):
    """설정 생성 스키마"""

    # api_keys REMOVED - use env_variables/encrypted_secrets via /user-env API instead


class UserExecutorConfigUpdate(BaseModel):
    """설정 업데이트 스키마"""

    # 모든 필드를 Optional로 유지한다. max_iterations=0은 무제한 sentinel이다.
    max_iterations: int | None = Field(None, ge=0, le=TOOL_RECURSION_CONFIG_MAX_ITERATIONS)
    max_recursive_iterations: int | None = Field(None, ge=0, le=10000)  # 별도 재귀 깊이 설정: 0 = 무제한
    max_self_invokes: int | None = Field(None, ge=1, le=1000)
    max_message_preview_length: int | None = Field(None, ge=50, le=1000)

    max_log_summary_length: int | None = Field(None, ge=100, le=500000)  # 최대 500KB
    max_tool_result_length: int | None = Field(None, ge=100, le=10000000)  # 최대 10MB

    tool_execution_timeout: int | None = Field(None, ge=0)
    llm_request_timeout: int | None = Field(None, ge=0)

    streaming_chunk_size: int | None = Field(None, ge=10, le=1000)
    streaming_enabled: bool | None = None

    debug_messages: bool | None = None
    debug_tool_calls: bool | None = None
    debug_execution_logs: bool | None = None

    persist_attachments: bool | None = None
    save_parsed_to_history: bool | None = None

    # api_keys REMOVED - use env_variables/encrypted_secrets via /user-env API instead
    custom_settings: dict[str, Any] | None = None


class UserExecutorConfigResponse(UserExecutorConfigBase):
    """설정 응답 스키마"""

    config_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime | None

    @field_validator("max_iterations", mode="before")
    @classmethod
    def clamp_legacy_max_iterations(cls, value: Any) -> Any:
        """Project legacy stored values to the public config bound."""
        return clamp_configured_tool_iteration_limit(value)

    model_config = ConfigDict(from_attributes=True)


class UserExecutorConfigWithKeys(UserExecutorConfigResponse):
    """
    DEPRECATED since 2025-01-14

    이 스키마는 더 이상 API 키를 포함하지 않습니다.
    UserExecutorConfigResponse와 동일하며, 백워드 호환성만 유지합니다.

    마이그레이션:
    - 암호화된 시크릿 관리: /api/v1/user-env 엔드포인트 사용
    - 실행기 설정 조회: UserExecutorConfigResponse 사용

    향후 버전에서 제거될 예정입니다.
    """

    pass


class AttachmentSchemaField(BaseModel):
    """첨부/링크 파싱 타겟 단일 필드 스키마"""

    key: str
    type: str
    default: bool
    label: str
    description: str
    path: str
    field_group: str = Field(default="file_attachment")


class AttachmentTextLimitSchema(BaseModel):
    """첨부/URL 파싱 텍스트 제한 설정 스키마"""

    min: int
    unlimited_value: None = None
    default: None = None
    path: str
    description: str | None = None


class AttachmentSchemaResponse(BaseModel):
    """첨부/링크 파싱 설정 UI 스키마 응답"""

    version: int
    group: str
    text_limit: AttachmentTextLimitSchema | None = None
    fields: list[AttachmentSchemaField] = Field(default_factory=list)


# ============================================================================
# Segment Style Schemas
# ============================================================================


class SegmentStyleVariables(BaseModel):
    """CSS 변수 값들"""

    model_config = ConfigDict(extra="allow")  # 동적 변수명 허용


class SegmentStyle(BaseModel):
    """세그먼트 스타일 설정"""

    variables: dict[str, str] = Field(default_factory=dict)
    customCss: str = Field(default="")


class SegmentStyleUpdate(BaseModel):
    """세그먼트 스타일 업데이트 요청"""

    variables: dict[str, str] | None = None
    customCss: str | None = None


class StylePreset(BaseModel):
    """사용자 정의 스타일 프리셋"""

    id: str
    name: str
    segmentType: str
    variables: dict[str, str] = Field(default_factory=dict)
    customCss: str = Field(default="")


class StylePresetCreate(BaseModel):
    """스타일 프리셋 생성 요청"""

    name: str = Field(..., min_length=1, max_length=50)
    segmentType: str
    variables: dict[str, str] = Field(default_factory=dict)
    customCss: str = Field(default="")


class StylePresetUpdate(BaseModel):
    """스타일 프리셋 업데이트 요청"""

    name: str | None = Field(None, min_length=1, max_length=50)
    variables: dict[str, str] | None = None
    customCss: str | None = None


# ============================================================================
# Tool authorization policy schemas
# ============================================================================


ToolAuthorizationEffect = Literal["allow", "ask", "deny"]


class ToolAuthorizationRule(BaseModel):
    """One canonical Owner policy selector."""

    model_config = ConfigDict(extra="forbid")

    connector_instance_id: UUID | None = None
    tool_name: str | None = Field(default=None, min_length=1, max_length=255)
    action: str | None = Field(default=None, min_length=1, max_length=255)
    effect: ToolAuthorizationEffect


class ToolAuthorizationDocument(BaseModel):
    """Active revision stored in UserExecutorConfig.custom_settings."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    schema_: Literal["kait.tool-authorization.v1"] = Field(alias="schema")
    schema_version: Literal[1]
    revision: int = Field(ge=0)
    baseline: ToolAuthorizationEffect
    rules: list[ToolAuthorizationRule] = Field(default_factory=list, max_length=1000)
    digest: str
    updated_at: str | None = None
    updated_by_user_id: UUID | None = None


class ToolAuthorizationDocumentResponse(BaseModel):
    document: ToolAuthorizationDocument


class ToolAuthorizationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    baseline: ToolAuthorizationEffect
    rules: list[ToolAuthorizationRule] = Field(default_factory=list, max_length=1000)


class ToolAuthorizationEffectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_instance_id: UUID | None = None
    tool_name: str = Field(min_length=1, max_length=255)
    action: str | None = Field(default=None, min_length=1, max_length=255)


class ToolAuthorizationEquivalentTarget(BaseModel):
    """Another name of the same capability (tools/tool_aliases.py pairs)."""

    tool_name: str
    action: str | None = None


class ToolAuthorizationEquivalentRestriction(BaseModel):
    """An ask/deny rule found on an equivalent name. It can only tighten."""

    equivalent_target: ToolAuthorizationEquivalentTarget
    effect: ToolAuthorizationEffect
    matched_scope: str
    rule: ToolAuthorizationRule | None = None
    policy_source: Literal["user_policy", "session_override"]
    policy_revision: int = Field(ge=0)
    policy_digest: str


class ToolAuthorizationEffectiveResponse(BaseModel):
    effect: ToolAuthorizationEffect
    matched_scope: str
    policy_revision: int = Field(ge=0)
    policy_digest: str
    rule: ToolAuthorizationRule | None = None
    # Set when the decision was tightened by a rule on an equivalent name
    # (matched_scope/rule then describe that rule).
    equivalent_target: ToolAuthorizationEquivalentTarget | None = None
    equivalent_restrictions: list[ToolAuthorizationEquivalentRestriction] = Field(default_factory=list)


# ============================================================================
# Auxiliary intelligence settings (user-global task model routing)
# ============================================================================

AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY = "auxiliary_intelligence"
AUXILIARY_MODEL_ID_PATTERN = r"^[a-f0-9]{64}$"
_AUXILIARY_MODEL_ID_RE = re.compile(AUXILIARY_MODEL_ID_PATTERN)

# The settings contract derives from this tuple. Each task still needs a
# consumer, input/output policy, application guard and its own UI.
AUXILIARY_TASK_IDS: tuple[str, ...] = ("session_title",)


def is_auxiliary_model_id(value: object) -> bool:
    """True only for a canonical 64-char lowercase hex model id."""

    return isinstance(value, str) and _AUXILIARY_MODEL_ID_RE.fullmatch(value) is not None


def read_auxiliary_intelligence_settings(custom_settings: object) -> dict[str, Any]:
    """Project stored ``custom_settings`` into the canonical settings object.

    Total by design: unset, non-dict, wrong-typed or unknown-task data projects to
    OFF/null. A stored ``model`` that is present but not a canonical id is an explicit
    corrupt override, so that task fails closed (OFF) instead of inheriting
    ``default_model`` and sending an unintended model. Absent/None still inherits.
    """

    raw: object = None
    if isinstance(custom_settings, dict):
        raw = custom_settings.get(AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY)

    default_model: str | None = None
    raw_tasks: dict[str, Any] = {}
    if isinstance(raw, dict):
        if is_auxiliary_model_id(raw.get("default_model")):
            default_model = raw["default_model"]
        if isinstance(raw.get("tasks"), dict):
            raw_tasks = raw["tasks"]

    tasks: dict[str, dict[str, Any]] = {}
    for task_id in AUXILIARY_TASK_IDS:
        entry = raw_tasks.get(task_id)
        enabled = False
        model: str | None = None
        if isinstance(entry, dict):
            enabled = entry.get("enabled") is True
            stored_model = entry.get("model")
            if is_auxiliary_model_id(stored_model):
                model = stored_model
            elif stored_model is not None:
                enabled = False  # explicit corrupt override: fail closed
        tasks[task_id] = {"enabled": enabled, "model": model}

    return {"default_model": default_model, "tasks": tasks}


def resolve_auxiliary_model_id(custom_settings: object, task_id: str) -> str | None:
    """Resolve the model id one auxiliary task must use, or None when it is off.

    Returns ``task.model`` when enabled and pinned, else the global ``default_model``.
    Unset, disabled, unknown-task, wrong-typed or malformed state returns None, which
    callers must read as "run without an auxiliary model", never "pick any model".
    Call this against a freshly loaded config: a cached snapshot is not authority.
    """

    if not isinstance(task_id, str) or task_id not in AUXILIARY_TASK_IDS:
        return None

    settings = read_auxiliary_intelligence_settings(custom_settings)
    task = settings["tasks"].get(task_id)
    if not isinstance(task, dict) or task.get("enabled") is not True:
        return None

    resolved = task.get("model") or settings.get("default_model")
    return resolved if is_auxiliary_model_id(resolved) else None


def auxiliary_task_descriptors() -> list[dict[str, str]]:
    """Response ``tasks`` projection: one descriptor per supported task id."""

    return [{"id": task_id} for task_id in AUXILIARY_TASK_IDS]


class AuxiliarySettingsValidationError(ValueError):
    """Semantic settings rejection that the API maps to 422."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_auxiliary_intelligence_settings(
    settings: dict[str, Any],
    *,
    stored: dict[str, Any],
    allowed_model_ids: Iterable[str],
) -> None:
    """Validate one canonical settings object against the Owner's model enumeration.

    An enabled task must resolve to a model (task model, else default model) that is
    in ``allowed_model_ids``. A model outside the enumeration is tolerated only when
    it is already stored in that same slot, so a disconnected model can be kept or
    switched off but never newly selected, and an unrelated edit is not blocked by
    state the Owner did not change. Such a task resolves to nothing at call time.
    """

    allowed = frozenset(allowed_model_ids)
    baseline = stored if isinstance(stored, dict) else read_auxiliary_intelligence_settings(None)
    baseline_tasks = baseline.get("tasks") if isinstance(baseline.get("tasks"), dict) else {}
    baseline_default = baseline.get("default_model")

    incoming_default = settings.get("default_model")
    if (
        incoming_default is not None
        and incoming_default not in allowed
        and incoming_default != baseline_default
    ):
        raise AuxiliarySettingsValidationError(
            "auxiliary_model_unknown",
            "default_model is not one of the Owner's available auxiliary models.",
        )

    incoming_tasks = settings.get("tasks") if isinstance(settings.get("tasks"), dict) else {}
    for task_id in AUXILIARY_TASK_IDS:
        entry = incoming_tasks.get(task_id)
        entry = entry if isinstance(entry, dict) else {}
        task_model = entry.get("model")
        baseline_entry = baseline_tasks.get(task_id)
        baseline_entry = baseline_entry if isinstance(baseline_entry, dict) else {}
        baseline_model = baseline_entry.get("model")

        if task_model is not None and task_model not in allowed and task_model != baseline_model:
            raise AuxiliarySettingsValidationError(
                "auxiliary_model_unknown",
                f"tasks.{task_id}.model is not one of the Owner's available auxiliary models.",
            )

        if entry.get("enabled") is not True:
            continue

        effective = task_model or incoming_default
        if effective is None:
            raise AuxiliarySettingsValidationError(
                "auxiliary_model_required",
                f"tasks.{task_id} cannot be enabled without a model or a default_model.",
            )
        if effective in allowed:
            continue

        # Unchanged (still enabled, same now-unavailable model) is tolerated so an
        # unrelated edit is not blocked; a new enable/pin is not.
        baseline_effective = baseline_model or baseline_default
        if baseline_entry.get("enabled") is True and baseline_effective == effective:
            continue

        raise AuxiliarySettingsValidationError(
            "auxiliary_model_unknown",
            f"tasks.{task_id} resolves to a model that is not currently available to the Owner.",
        )


class AuxiliaryTaskSetting(BaseModel):
    """One auxiliary task routing entry. Omitted fields stay OFF/null."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, strict=True)
    model: str | None = Field(default=None, pattern=AUXILIARY_MODEL_ID_PATTERN)


class AuxiliaryIntelligenceSettings(BaseModel):
    """PUT body and response ``settings`` value: the settings object itself."""

    model_config = ConfigDict(extra="forbid")

    default_model: str | None = Field(default=None, pattern=AUXILIARY_MODEL_ID_PATTERN)
    tasks: dict[str, AuxiliaryTaskSetting] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _canonicalize_tasks(self) -> "AuxiliaryIntelligenceSettings":
        unknown = sorted(set(self.tasks) - set(AUXILIARY_TASK_IDS))
        if unknown:
            raise ValueError(f"unknown auxiliary task id(s): {', '.join(unknown)}")
        # Canonical order and explicit defaults for every supported task id.
        self.tasks = {
            task_id: self.tasks.get(task_id) or AuxiliaryTaskSetting() for task_id in AUXILIARY_TASK_IDS
        }
        return self


class AuxiliaryModelOption(BaseModel):
    """A candidate connection, never the source processor's private config."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=AUXILIARY_MODEL_ID_PATTERN)
    provider: str
    model: str
    label: str


class AuxiliaryTaskDescriptor(BaseModel):
    """One supported auxiliary task id."""

    model_config = ConfigDict(extra="forbid")

    id: str


class AuxiliaryIntelligenceSettingsResponse(BaseModel):
    """Exact GET/PUT response: settings + model enumeration + task ids."""

    model_config = ConfigDict(extra="forbid")

    settings: AuxiliaryIntelligenceSettings
    models: list[AuxiliaryModelOption] = Field(default_factory=list)
    tasks: list[AuxiliaryTaskDescriptor] = Field(default_factory=list)
