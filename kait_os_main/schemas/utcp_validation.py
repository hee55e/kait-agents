# 파일명: schemas/utcp_validation.py
"""
UTCP 도구 스키마 검증 시스템

원칙:
1. 도구 로드 시점에서 검증 (빠른 실패)
2. 명확한 에러 메시지 (사용자가 디버깅 가능)
3. 일관된 Pydantic 패턴 (jsonb_validation.py와 동일)
4. provider_type별 특화 검증
5. 런타임 입출력 스키마 검증 (불일치 조기 감지)
"""

import logging
import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    KNOWN_TOOL_OUTPUT_TYPES,
    validate_tool_output_type,
)

logger = logging.getLogger(__name__)


# ============================================================
# 1. URL/Body 템플릿 패턴 검증
# ============================================================

# URL 경로 파라미터: {param}
URL_PATH_PARAM_PATTERN = re.compile(r"\{([a-zA-Z0-9_]+)\}")

# Body/Header 템플릿 변수: ${inputs.param}, ${env.VAR}, ${attachments.images[0].url}
TEMPLATE_VAR_PATTERN = re.compile(r"\$\{(inputs|env|attachments)\.([^}]+)\}")

# 잘못된 패턴: URL에 ${inputs.xxx} 사용
WRONG_URL_PATTERN = re.compile(r"\$\{inputs\.[^}]+\}")


def validate_url_template(url: str, tool_name: str) -> list[str]:
    """
    URL 템플릿 검증

    올바른 패턴: {param}
    잘못된 패턴: ${inputs.param}
    """
    errors = []

    # 잘못된 패턴 검출
    wrong_matches = WRONG_URL_PATTERN.findall(url)
    if wrong_matches:
        for match in WRONG_URL_PATTERN.finditer(url):
            var_name = match.group(0)
            # ${inputs.xxx} → {xxx}로 변환 제안
            suggested = var_name.replace("${inputs.", "{").replace("}", "}")
            errors.append(
                f"[{tool_name}] URL에 잘못된 패턴 사용: '{var_name}' → '{suggested}'로 변경하세요. "
                f"URL 경로 파라미터는 {{param}} 형식을 사용합니다."
            )

    return errors


def validate_body_template(body: Any, tool_name: str, path: str = "body_template") -> list[str]:
    """
    Body 템플릿 검증 (재귀)

    올바른 패턴: ${inputs.param}, ${env.VAR}, ${attachments...}
    """
    errors = []

    if isinstance(body, str):
        # URL 패턴이 body에 있으면 경고 (의도적일 수 있으므로 warning만)
        url_params = URL_PATH_PARAM_PATTERN.findall(body)
        # 단순 {param}만 있고 ${inputs.param}이 없으면 경고
        if url_params and not TEMPLATE_VAR_PATTERN.search(body):
            # JSON 문자열 내부의 {param}일 수 있으므로 warning만
            pass

    elif isinstance(body, dict):
        for key, value in body.items():
            errors.extend(validate_body_template(value, tool_name, f"{path}.{key}"))

    elif isinstance(body, list):
        for i, item in enumerate(body):
            errors.extend(validate_body_template(item, tool_name, f"{path}[{i}]"))

    return errors


# ============================================================
# 2. Async Operation 검증
# ============================================================


class AsyncOperationConfig(BaseModel):
    """LRO (Long-Running Operation) 설정 검증"""

    enabled: bool = False
    poll_url_template: str | None = None
    operation_path: str = "name"
    completion_field: str = "done"
    failure_path: str | None = None
    result_path: str | None = None
    result_url_template: str | None = None
    download_result: bool = False
    download_url_template: str | None = None
    error_message_path: str | None = None
    poll_interval_seconds: int = Field(10, ge=1, le=60)
    max_wait_seconds: int = Field(300, ge=10, le=3600)

    @model_validator(mode="after")
    def validate_async_config(self):
        if self.enabled and not self.poll_url_template:
            raise ValueError(
                "async_operation.enabled=true일 때 poll_url_template은 필수입니다. "
                "예: 'https://api.example.com/${operation_name}'"
            )
        return self


# ============================================================
# 3. Provider Type별 설정 검증
# ============================================================


class HTTPProviderConfig(BaseModel):
    """HTTP/HTTPS provider 설정"""

    provider_type: Literal["http", "https"]
    url_template: str | None = Field(None, alias="url")
    http_method: str = Field("GET", alias="method")
    headers: dict[str, str] | None = None
    body_template: Any | None = None
    payload: dict[str, Any] | None = None
    async_operation: AsyncOperationConfig | None = None

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @field_validator("http_method")
    @classmethod
    def validate_method(cls, v):
        valid_methods = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
        if v.upper() not in valid_methods:
            raise ValueError(f"유효하지 않은 HTTP 메서드: {v}. 가능한 값: {valid_methods}")
        return v.upper()


class WebSocketProviderConfig(BaseModel):
    """WebSocket provider 설정"""

    provider_type: Literal["websocket", "ws", "wss"]
    url_template: str | None = Field(None, alias="url")
    headers: dict[str, str] | None = None
    payload: Any | None = None
    message_template: Any | None = None
    send_message: bool | None = None
    body_preprocessor: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @model_validator(mode="after")
    def validate_websocket_resolution(self):
        if not (self.url_template or "").strip():
            raise ValueError("url_template 또는 url 중 하나는 필수입니다.")
        return self


class NativeProviderConfig(BaseModel):
    """Native provider 설정"""

    provider_type: Literal["native"]
    handler: str | None = None
    module: str | None = None
    function: str | None = None

    @model_validator(mode="after")
    def validate_native_resolution(self):
        has_handler = bool((self.handler or "").strip())
        has_module_function = bool((self.module or "").strip()) and bool((self.function or "").strip())
        if not has_handler and not has_module_function:
            raise ValueError("handler 또는 (module + function) 중 하나는 필수입니다.")
        return self

    model_config = ConfigDict(extra="allow")


class MCPProviderConfig(BaseModel):
    """MCP provider 설정"""

    provider_type: Literal["mcp"]
    server_name: str | None = None
    tool_name: str | None = None
    config: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_mcp_resolution(self):
        has_server_name = bool((self.server_name or "").strip())
        has_config_servers = bool(
            isinstance(self.config, dict)
            and isinstance(self.config.get("mcpServers"), dict)
            and len(self.config.get("mcpServers") or {}) > 0
        )
        if not has_server_name and not has_config_servers:
            raise ValueError("server_name 또는 config.mcpServers 중 하나는 필수입니다.")
        return self

    model_config = ConfigDict(extra="allow")


# ============================================================
# 4. UTCP Metadata 검증
# ============================================================


class UrlTransformConfig(BaseModel):
    """URL 변환 설정"""

    remove_patterns: list[str] | None = None  # 제거할 패턴 리스트
    add_query_params: dict[str, str] | None = None  # 추가할 쿼리 파라미터
    base_url_prefix: str | None = None  # 상대 경로일 때 붙일 기본 URL

    model_config = ConfigDict(extra="allow")


class DownloadAuthConfig(BaseModel):
    """미디어 다운로드 인증 설정"""

    header_name: str  # 예: "x-goog-api-key", "Authorization"
    env_key: str  # 예: "GOOGLE_API_KEY", "OPENAI_API_KEY"
    url_transform: UrlTransformConfig | None = None  # URL 변환 규칙

    @field_validator("header_name")
    @classmethod
    def validate_header_name(cls, v):
        if not v or not v.strip():
            raise ValueError("header_name은 비어있을 수 없습니다")
        return v

    @field_validator("env_key")
    @classmethod
    def validate_env_key(cls, v):
        if not v or not v.strip():
            raise ValueError("env_key는 비어있을 수 없습니다")
        return v


class UTCPMetadata(BaseModel):
    """도구 메타데이터 검증

    output_type 값에 따른 프론트엔드 렌더링:
    - default: 기본 도구 결과 표시 (DefaultStyle)
    - image/video/audio: 미디어 프리뷰 스켈레톤 + 결과 (MediaStyle)
    - artifact: AI 생성 아티팩트 - HTML, React, SVG 등 (ArtifactStyle)
    - filesystem: 파일 변경 diff 표시 (DiffStyle)
    - terminal: 터미널 출력 with ANSI 색상 (TerminalStyle)
    """

    output_type: str = Field(
        default=DEFAULT_TOOL_OUTPUT_TYPE,
        description=f"UI rendering hint (allowed: {', '.join(KNOWN_TOOL_OUTPUT_TYPES)})",
    )
    break_recursion: bool = False
    hide_tool_call: bool = False
    download_auth: DownloadAuthConfig | None = None  # 미디어 다운로드 인증

    model_config = ConfigDict(extra="allow")

    @field_validator("output_type", mode="before")
    @classmethod
    def validate_output_type(cls, v):
        return validate_tool_output_type(v, allow_unknown=False, fallback=DEFAULT_TOOL_OUTPUT_TYPE)


# ============================================================
# 5. 통합 검증 함수
# ============================================================


def validate_utcp_tool(manual: dict[str, Any]) -> list[str]:
    """
    UTCP 도구 매뉴얼 전체 검증

    Returns:
        에러 메시지 리스트 (빈 리스트 = 유효)
    """
    errors = []
    tool_name = manual.get("name", "unknown")

    # 필수 필드 검증
    if not manual.get("name"):
        errors.append("도구 이름(name)이 필수입니다.")
        return errors

    # tool_provider 검증
    provider = manual.get("tool_provider", {})
    if not provider:
        # Legacy compatibility:
        # - Some manuals still rely on top-level "handler" + inline "implementation"
        # - For these, avoid hard-failing during catalog validation.
        legacy_handler = manual.get("handler")
        legacy_impl = manual.get("implementation")
        if legacy_handler or legacy_impl:
            provider = {
                "provider_type": "native",
                # keep explicit handler when available, otherwise fallback to tool name for schema pass-through
                "handler": str(legacy_handler or tool_name),
            }
        else:
            errors.append(f"[{tool_name}] tool_provider 설정이 필수입니다.")
            return errors

    provider_type = provider.get("provider_type", "").lower()
    if not provider_type:
        errors.append(f"[{tool_name}] tool_provider.provider_type이 필수입니다.")
        return errors

    # Provider type별 검증
    try:
        if provider_type in {"http", "https"}:
            # Pydantic 모델 검증
            HTTPProviderConfig(**provider)

            # URL 템플릿 패턴 검증
            url = provider.get("url_template") or provider.get("url") or ""
            errors.extend(validate_url_template(url, tool_name))

            # Body 템플릿 검증
            if provider.get("body_template"):
                errors.extend(validate_body_template(provider["body_template"], tool_name))

        elif provider_type in {"websocket", "ws", "wss"}:
            WebSocketProviderConfig(**provider)

            url = provider.get("url_template") or provider.get("url") or ""
            errors.extend(validate_url_template(url, tool_name))

            payload_template = provider.get("payload")
            if payload_template is None:
                payload_template = provider.get("message_template")
            if payload_template is not None:
                errors.extend(validate_body_template(payload_template, tool_name, "payload"))

        elif provider_type == "native":
            has_handler = bool(str(provider.get("handler") or "").strip())
            has_module_function = bool(str(provider.get("module") or "").strip()) and bool(
                str(provider.get("function") or "").strip()
            )
            has_inline_implementation = isinstance(manual.get("implementation"), dict)

            # Legacy inline native tools may intentionally omit handler/module+function.
            # Do not emit hard validation errors for that legacy shape.
            if has_handler or has_module_function:
                NativeProviderConfig(**provider)
            elif not has_inline_implementation:
                NativeProviderConfig(**provider)

        elif provider_type == "mcp":
            MCPProviderConfig(**provider)

        # 다른 provider types는 기본 검증만

    except ValidationError as e:
        for error in e.errors():
            field = ".".join(str(x) for x in error["loc"])
            msg = error["msg"]
            errors.append(f"[{tool_name}] tool_provider.{field}: {msg}")

    # Metadata 검증
    metadata = manual.get("metadata", {})
    if metadata:
        try:
            UTCPMetadata(**metadata)
        except ValidationError as e:
            for error in e.errors():
                field = ".".join(str(x) for x in error["loc"])
                msg = error["msg"]
                errors.append(f"[{tool_name}] metadata.{field}: {msg}")

    return errors


def validate_and_log(manual: dict[str, Any], raise_on_error: bool = False) -> bool:
    """
    검증 수행 및 로깅

    Args:
        manual: UTCP 매뉴얼
        raise_on_error: True면 에러 시 예외 발생

    Returns:
        유효 여부
    """
    errors = validate_utcp_tool(manual)

    if errors:
        tool_name = manual.get("name", "unknown")
        error_msg = f"[UTCP Validation] {tool_name} 도구 설정 오류:\n" + "\n".join(f"  - {e}" for e in errors)

        if raise_on_error:
            raise ValueError(error_msg)
        else:
            logger.error(error_msg)
            return False

    return True


# ============================================================
# 6. 런타임 입출력 스키마 검증 (IO Validation)
# ============================================================


@dataclass
class IOValidationResult:
    """입출력 검증 결과"""

    valid: bool
    errors: list[str] = dataclass_field(default_factory=list)
    warnings: list[str] = dataclass_field(default_factory=list)

    def __bool__(self) -> bool:
        return self.valid

    def log_if_invalid(self, tool_name: str, phase: str = "input") -> None:
        """불일치 발견 시 로그 출력"""
        if not self.valid:
            error_msg = f"[UTCP IO Validation] {tool_name} {phase} schema mismatch:\n"
            error_msg += "\n".join(f"  ❌ {e}" for e in self.errors)
            logger.error(error_msg)

        if self.warnings:
            warn_msg = f"[UTCP IO Validation] {tool_name} {phase} warnings:\n"
            warn_msg += "\n".join(f"  ⚠️ {w}" for w in self.warnings)
            logger.warning(warn_msg)


class UTCPIOValidator:
    """
    UTCP 입출력 스키마 검증기

    JSON Schema 형식의 inputs/outputs 스키마와 실제 데이터를 비교하여
    불일치를 조기에 감지합니다.

    사용법:
        # 입력 검증
        result = UTCPIOValidator.validate_input(args, schema, "tool_name")
        result.log_if_invalid("tool_name", "input")

        # 출력 검증
        result = UTCPIOValidator.validate_output(output, schema, "tool_name")
        result.log_if_invalid("tool_name", "output")
    """

    # JSON Schema 타입 → Python 타입 매핑
    TYPE_MAP = {
        "string": (str,),
        "number": (int, float),
        "integer": (int,),
        "boolean": (bool,),
        "array": (list,),
        "object": (dict,),
        "null": (type(None),),
    }

    @classmethod
    def validate_input(
        cls, args: dict[str, Any], schema: dict[str, Any], tool_name: str, strict: bool = False
    ) -> IOValidationResult:
        """
        입력 인자를 inputs 스키마와 비교 검증

        Args:
            args: 실제 입력 인자
            schema: UTCP inputs 스키마 (JSON Schema 형식)
            tool_name: 도구 이름 (에러 메시지용)
            strict: True면 스키마에 없는 필드도 에러로 처리

        Returns:
            IOValidationResult
        """
        errors = []
        warnings = []

        if not schema:
            return IOValidationResult(valid=True)

        properties = schema.get("properties", {})
        required = set(schema.get("required", []))

        # 1. 필수 필드 검증
        for field in required:
            if field not in args:
                errors.append(f"Required field '{field}' is missing")
            elif args[field] is None:
                # None이지만 필수인 경우
                warnings.append(f"Required field '{field}' is None")

        # 2. 타입 검증 및 스키마에 없는 필드 검출
        for field, value in args.items():
            if field not in properties:
                if strict:
                    errors.append(f"Unexpected field '{field}' not in schema")
                else:
                    warnings.append(f"Field '{field}' not defined in schema (extra field)")
                continue

            field_schema = properties[field]
            type_error = cls._check_type(field, value, field_schema)
            if type_error:
                errors.append(type_error)

        return IOValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)

    @classmethod
    def validate_output(
        cls, result: Any, schema: dict[str, Any], tool_name: str, strict: bool = False
    ) -> IOValidationResult:
        """
        출력 결과를 outputs 스키마와 비교 검증

        Args:
            result: 실제 출력 결과
            schema: UTCP outputs 스키마 (JSON Schema 형식)
            tool_name: 도구 이름 (에러 메시지용)
            strict: True면 스키마에 없는 필드도 에러로 처리

        Returns:
            IOValidationResult
        """
        errors = []
        warnings = []

        if not schema:
            return IOValidationResult(valid=True)

        schema_type = schema.get("type", "object")

        # 결과가 문자열인 경우 (에러 메시지 등)
        if isinstance(result, str):
            if schema_type == "object":
                # 문자열이지만 object 스키마인 경우 - JSON 파싱 시도
                if result.startswith("{") or result.startswith("["):
                    import json

                    try:
                        result = json.loads(result)
                    except json.JSONDecodeError:
                        warnings.append("Output is string but looks like JSON, parse failed")
                        return IOValidationResult(valid=True, warnings=warnings)
                else:
                    # 순수 문자열 결과 (에러 메시지 등)
                    warnings.append("Output is plain string, expected object")
                    return IOValidationResult(valid=True, warnings=warnings)
            elif schema_type == "string":
                return IOValidationResult(valid=True)

        # dict 결과 검증
        if schema_type == "object" and isinstance(result, dict):
            properties = schema.get("properties", {})
            additional_properties = schema.get("additionalProperties")
            allows_extra_fields = additional_properties is True or isinstance(
                additional_properties, dict
            )

            # 스키마에 정의된 필드 vs 실제 반환된 필드
            schema_fields = set(properties.keys())
            result_fields = set(result.keys())

            # 스키마에 있지만 결과에 없는 필드
            missing_fields = schema_fields - result_fields - {"error"}  # error는 특수 필드
            if missing_fields:
                warnings.append(f"Schema fields missing in output: {missing_fields}")

            # 결과에 있지만 스키마에 없는 필드
            extra_fields = result_fields - schema_fields - {"error"}  # error는 특수 필드
            if extra_fields and not allows_extra_fields:
                if strict:
                    errors.append(f"Output fields not in schema: {extra_fields}")
                else:
                    warnings.append(f"Output fields not in schema: {extra_fields}")

            # 타입 검증
            for field, value in result.items():
                if field in properties:
                    field_schema = properties[field]
                    type_error = cls._check_type(field, value, field_schema)
                    if type_error:
                        errors.append(type_error)

        return IOValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)

    @classmethod
    def _check_type(cls, field: str, value: Any, schema: dict[str, Any]) -> str | None:
        """
        필드 값의 타입을 스키마와 비교

        Returns:
            에러 메시지 또는 None
        """
        if value is None:
            # null 허용 여부 확인
            if "null" in schema.get("type", []) if isinstance(schema.get("type"), list) else False:
                return None
            # nullable 속성 확인
            if schema.get("nullable", False):
                return None
            # required가 아니면 None 허용
            return None

        schema_type = schema.get("type")

        if not schema_type:
            return None  # 타입 미정의면 통과

        # oneOf 처리
        if "oneOf" in schema:
            for sub_schema in schema["oneOf"]:
                if cls._check_type(field, value, sub_schema) is None:
                    return None
            return f"Field '{field}' does not match any schema in oneOf"

        # 다중 타입 처리
        if isinstance(schema_type, list):
            for t in schema_type:
                expected_types = cls.TYPE_MAP.get(t, ())
                if isinstance(value, expected_types):
                    return None
            return f"Field '{field}' must be one of {schema_type}, got {type(value).__name__}"

        # 단일 타입 처리
        expected_types = cls.TYPE_MAP.get(schema_type, ())
        if not expected_types:
            return None  # 알 수 없는 타입은 통과

        # integer 타입 특수 처리: float이지만 정수값인 경우 허용
        if schema_type == "integer" and isinstance(value, float):
            if value.is_integer():
                return None
            return f"Field '{field}' must be integer, got float {value}"

        if not isinstance(value, expected_types):
            return f"Field '{field}' must be {schema_type}, got {type(value).__name__}"

        return None


# ============================================================
# 7. 디버그 모드 설정
# ============================================================

import os

# 전역 디버그 모드 플래그 (환경변수 또는 설정으로 제어)
_DEBUG_IO_VALIDATION: bool | None = None  # None = 미초기화


def _init_debug_mode() -> bool:
    """환경변수에서 디버그 모드 초기화 (UTCP_IO_VALIDATION_DEBUG=1)"""
    env_value = os.getenv("UTCP_IO_VALIDATION_DEBUG", "").lower()
    return env_value in ("1", "true", "yes", "on")


def set_io_validation_debug(enabled: bool) -> None:
    """IO 검증 디버그 모드 설정"""
    global _DEBUG_IO_VALIDATION
    _DEBUG_IO_VALIDATION = enabled
    if enabled:
        logger.info("[UTCP] IO validation debug mode enabled")


def is_io_validation_debug() -> bool:
    """IO 검증 디버그 모드 확인"""
    global _DEBUG_IO_VALIDATION
    if _DEBUG_IO_VALIDATION is None:
        _DEBUG_IO_VALIDATION = _init_debug_mode()
    return _DEBUG_IO_VALIDATION


def validate_tool_io(
    tool_name: str,
    manual: dict[str, Any],
    args: dict[str, Any] | None = None,
    result: Any = None,
    phase: Literal["input", "output", "both"] = "both",
) -> IOValidationResult:
    """
    도구 입출력 통합 검증 (편의 함수)

    Args:
        tool_name: 도구 이름
        manual: UTCP 매뉴얼
        args: 입력 인자 (phase가 input 또는 both일 때)
        result: 출력 결과 (phase가 output 또는 both일 때)
        phase: 검증 단계

    Returns:
        IOValidationResult
    """
    combined_errors = []
    combined_warnings = []

    if phase in ("input", "both") and args is not None:
        input_schema = manual.get("inputs") or manual.get("parameters", {})
        input_result = UTCPIOValidator.validate_input(args, input_schema, tool_name)
        combined_errors.extend(input_result.errors)
        combined_warnings.extend(input_result.warnings)

        if _DEBUG_IO_VALIDATION:
            input_result.log_if_invalid(tool_name, "input")

    if phase in ("output", "both") and result is not None:
        output_schema = manual.get("outputs", {})
        output_result = UTCPIOValidator.validate_output(result, output_schema, tool_name)
        combined_errors.extend(output_result.errors)
        combined_warnings.extend(output_result.warnings)

        if _DEBUG_IO_VALIDATION:
            output_result.log_if_invalid(tool_name, "output")

    return IOValidationResult(valid=len(combined_errors) == 0, errors=combined_errors, warnings=combined_warnings)
