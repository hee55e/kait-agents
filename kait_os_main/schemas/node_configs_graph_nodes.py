"""Graph node config schemas and validation helpers."""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.common.node_types import resolve_node_type
from kait_os_main.core.config import Config

logger = logging.getLogger(__name__)


class LLMNodeConfig(BaseModel):
    """LLM 노드 설정 스키마."""

    model: str | None = None
    provider: Literal["openai", "anthropic", "google", "custom", "mock"] | None = None
    system_prompt: str | None = None
    user_prompt: str | None = None
    input_template: str | None = None
    temperature: float | str | None = None
    max_tokens: int | str | None = None
    top_p: float | str | None = None
    enable_tool_recursion: bool = False
    max_iterations: int | str | None = None
    tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] | None = None
    thinking_budget_tokens: int | str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_model_provider(self):
        return self

    @model_validator(mode="after")
    def normalize_tool_fields(self):
        if self.allowed_tools and not self.tools:
            self.tools = list(self.allowed_tools)
        if self.allowed_tools is not None:
            self.allowed_tools = None
        return self


class LLMNodeFullConfig(BaseModel):
    """LLM 노드 전체 설정 (node_data 레벨)."""

    type: Literal["llm_node", "llm"] = "llm_node"
    llm_config: LLMNodeConfig | None = None
    model: str | None = None
    model_name: str | None = None
    provider: Literal["openai", "anthropic", "google", "custom", "mock"] | None = None
    config: dict[str, Any] | None = None
    name: str | None = None
    label: str | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_llm_source(self):
        has_llm_config = self.llm_config is not None and (self.llm_config.model or self.llm_config.provider)
        has_node_level = (self.model or self.model_name) and self.provider
        if not has_llm_config and not has_node_level:
            raise ValueError("LLM 노드에는 llm_config 또는 model+provider가 필요합니다. 설정을 확인해주세요.")
        return self


class ToolNodeConfig(BaseModel):
    """Tool 노드 설정 스키마."""

    model_config = ConfigDict(extra="allow")


class ToolNodeFullConfig(BaseModel):
    """Tool 노드 전체 설정 (node_data 레벨)."""

    type: Literal["tool_node", "tool"] = "tool_node"
    tool_name: str = Field(..., min_length=1)
    tool_config: dict[str, Any] | None = Field(default_factory=dict)
    name: str | None = None
    label: str | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("tool_name")
    @classmethod
    def validate_tool_name(cls, value):
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("tool_name은 비어있지 않은 문자열이어야 합니다")
        return value.strip()


class APINodeConfig(BaseModel):
    """API 노드 설정 스키마."""

    url: str = Field(..., min_length=1)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    headers: dict[str, Any] = Field(default_factory=dict)
    body: Any | None = None
    query_params: dict[str, Any] = Field(default_factory=dict)
    response_type: Literal["json", "text", "binary"] = "json"
    error_handling: Literal["raise", "return_error", "retry"] = "raise"
    timeout_seconds: int | str = Field(default_factory=lambda: Config.API_NODE_DEFAULT_TIMEOUT)

    model_config = ConfigDict(extra="allow")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if not value or not isinstance(value, str):
            raise ValueError("url은 비어있지 않은 문자열이어야 합니다")
        if not value.startswith("${") and not value.startswith(("http://", "https://")):
            raise ValueError("url은 http:// 또는 https://로 시작하거나 ${...} 표현식이어야 합니다")
        return value


class ScriptNodeConfig(BaseModel):
    """Script 노드 설정 스키마."""

    code: str = Field(..., min_length=1)
    input_variables: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int | float | str = Field(default_factory=lambda: Config.SANDBOX_TIMEOUT_SECONDS)
    use_isolation: bool = False

    model_config = ConfigDict(extra="allow")

    @field_validator("code")
    @classmethod
    def validate_code(cls, value):
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("code는 비어있지 않은 문자열이어야 합니다")
        try:
            compile(value, "<string>", "exec")
        except SyntaxError as e:
            raise ValueError(f"Python 문법 오류 (라인 {e.lineno}): {e.msg}")
        if "def execute(" not in value and "def execute (" not in value:
            raise ValueError("Script는 'execute' 함수를 정의해야 합니다. 예: def execute(input_data, ctx, **kwargs):")
        return value


class MergeNodeConfig(BaseModel):
    """Merge 노드 설정 스키마."""

    mode: Literal["strategy", "append", "combine", "choose_branch"] = "strategy"
    combine_by: Literal["position", "fields", "all"] = "position"
    match_fields: list[str] = Field(default_factory=list)
    keep_unpaired: bool = False
    combine_clash_mode: Literal["namespaced", "shallow", "deep"] = "namespaced"
    append_flatten_lists: bool = True
    choose_branch: str | None = None
    choose_branch_index: int = 0
    choose_fallback: Literal["first", "error", "empty"] = "first"
    merge_strategy: Literal["dict", "list", "concat", "first", "custom"] = "dict"
    branch_names: list[str] = Field(default_factory=list)
    separator: str = "\n---\n"
    custom_code: str | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("mode", mode="before")
    @classmethod
    def validate_mode(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "strategy"
        if isinstance(value, str) and value.strip() == "chooseBranch":
            return "choose_branch"
        return value.strip() if isinstance(value, str) else value

    @field_validator("merge_strategy", mode="before")
    @classmethod
    def validate_merge_strategy(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "dict"
        if isinstance(value, str) and value.strip() == "dict_merge":
            return "dict"
        return value

    @field_validator("combine_by", mode="before")
    @classmethod
    def validate_combine_by(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "position"
        if not isinstance(value, str):
            return value
        alias_map = {
            "combineByPosition": "position",
            "combine_by_position": "position",
            "combineByFields": "fields",
            "combine_by_fields": "fields",
            "combineAll": "all",
            "combine_all": "all",
        }
        normalized = value.strip()
        return alias_map.get(normalized, normalized)

    @field_validator("match_fields", mode="before")
    @classmethod
    def validate_match_fields(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            return [field.strip() for field in value.replace("\n", ",").split(",") if field.strip()]
        if isinstance(value, list):
            return [str(field).strip() for field in value if str(field).strip()]
        return value

    @field_validator("choose_branch_index", mode="before")
    @classmethod
    def validate_choose_branch_index(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return 0
        if isinstance(value, str):
            return int(value)
        return value

    @model_validator(mode="after")
    def validate_merge_contract(self):
        if self.choose_branch_index < 0:
            raise ValueError("choose_branch_index는 0 이상이어야 합니다.")
        if self.mode == "combine" and self.combine_by == "fields" and not self.match_fields:
            raise ValueError("'combine + fields' 모드에서는 match_fields가 필요합니다.")
        if self.mode == "strategy" and self.merge_strategy == "custom":
            if not self.custom_code or not self.custom_code.strip():
                raise ValueError(
                    "'custom' 병합 전략을 사용하려면 custom_code가 필요합니다. "
                    "def merge(branches): ... 형식으로 작성해주세요."
                )
            try:
                compile(self.custom_code, "<string>", "exec")
            except SyntaxError as e:
                raise ValueError(f"custom_code 문법 오류 (라인 {e.lineno}): {e.msg}")
            if "def merge(" not in self.custom_code and "def merge (" not in self.custom_code:
                raise ValueError("custom_code는 'merge' 함수를 정의해야 합니다. 예: def merge(branches): return {...}")
        return self


class HITLNodeConfig(BaseModel):
    """HITL 노드 설정 스키마."""

    prompt: str = Field("계속 진행하시겠습니까?", min_length=1)
    input_type: Literal["approval", "text", "choice"] = "approval"
    choices: list[str] = Field(default_factory=list)
    timeout_seconds: int | str | None = None
    continue_node_id: str | None = None
    reject_node_id: str | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def normalize_timeout_seconds(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            if not stripped.lstrip("-").isdigit():
                raise ValueError("timeout_seconds는 양의 정수 또는 null이어야 합니다.")
            value = int(stripped)
        if isinstance(value, (int, float)):
            parsed = int(value)
            return parsed if parsed > 0 else None
        raise ValueError("timeout_seconds는 양의 정수 또는 null이어야 합니다.")

    @model_validator(mode="after")
    def validate_choices(self):
        if self.input_type == "choice" and (not self.choices or len(self.choices) < 2):
            raise ValueError("'choice' 입력 타입을 사용하려면 최소 2개의 선택지(choices)가 필요합니다.")
        return self


class SubGraphNodeConfig(BaseModel):
    """SubGraph 노드 설정 스키마."""

    target_pipeline_id: str = Field(..., min_length=1)
    input_mapping: dict[str, Any] = Field(default_factory=dict)
    output_field: str | None = None
    max_depth: int = Field(5, ge=1, le=10)
    inherit_context: bool = True

    model_config = ConfigDict(extra="allow")

    @field_validator("target_pipeline_id")
    @classmethod
    def validate_target_pipeline_id(cls, value):
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("target_pipeline_id는 비어있지 않은 문자열이어야 합니다")
        if value.startswith("${"):
            return value
        import re

        uuid_pattern = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
        if not re.match(uuid_pattern, value.lower()):
            raise ValueError(f"target_pipeline_id는 유효한 UUID 형식이어야 합니다: {value}")
        return value


def _format_validation_error(error: ValidationError, node_type: str) -> dict[str, Any]:
    friendly_errors = []
    for err in error.errors():
        loc = err.get("loc", ())
        field_path = " → ".join(str(item) for item in loc) if loc else "설정"
        friendly_errors.append({"field": field_path, "message": err.get("msg", "")})
    return {
        "success": False,
        "error_type": "validation_error",
        "node_type": node_type,
        "message": f"{node_type} 노드 설정 검증 실패: {len(friendly_errors)}개의 문제 발견",
        "details": friendly_errors,
    }


def validate_node_config(node_type: str, node_data: dict[str, Any]) -> tuple[Any, dict[str, Any] | None]:
    """노드 타입에 맞는 schema로 node_data/config를 검증합니다."""
    resolved_type = resolve_node_type(node_data)
    if resolved_type is None and node_type:
        resolved_type = resolve_node_type({"type": node_type})

    try:
        if resolved_type == NodeType.LLM:
            return LLMNodeFullConfig(**node_data), None
        if resolved_type == NodeType.TOOL:
            return ToolNodeFullConfig(**node_data), None
        if resolved_type == NodeType.API:
            return APINodeConfig(**(node_data.get("config", {}))), None
        if resolved_type == NodeType.SCRIPT:
            return ScriptNodeConfig(**(node_data.get("config", {}))), None
        if resolved_type == NodeType.MERGE:
            return MergeNodeConfig(**(node_data.get("config", {}))), None
        if resolved_type == NodeType.HITL:
            return HITLNodeConfig(**(node_data.get("config", {}))), None
        if resolved_type == NodeType.SUBGRAPH:
            return SubGraphNodeConfig(**(node_data.get("config", {}))), None
        if resolved_type == NodeType.PROCESSOR:
            if not node_data.get("processor_id"):
                return None, {
                    "success": False,
                    "error_type": "validation_error",
                    "message": "processor 노드에는 processor_id가 필요합니다.",
                    "details": [],
                }
            return node_data, None

        logger.debug("Unknown node type for validation: %s", node_type)
        return node_data, None
    except ValidationError as error:
        return None, _format_validation_error(error, node_type)
    except Exception as error:
        return None, {
            "success": False,
            "error_type": "unexpected_error",
            "message": f"검증 중 오류 발생: {str(error)}",
            "details": [],
        }


__all__ = [
    "LLMNodeConfig",
    "LLMNodeFullConfig",
    "ToolNodeConfig",
    "ToolNodeFullConfig",
    "APINodeConfig",
    "ScriptNodeConfig",
    "MergeNodeConfig",
    "HITLNodeConfig",
    "SubGraphNodeConfig",
    "validate_node_config",
]
