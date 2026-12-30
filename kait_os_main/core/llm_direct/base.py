"""
Base LLM Provider Abstract Class
모든 LLM 제공자가 구현해야 하는 기본 인터페이스
"""

import hashlib
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.core.llm_direct.utils import sanitize_tool_schema_for_model
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


@asynccontextmanager
async def stream_lifetime(resource: AbstractAsyncContextManager):
    """Close a stream scope without replacing its primary failure or cancellation."""
    value = await resource.__aenter__()
    primary: BaseException | None = None
    try:
        yield value
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            await resource.__aexit__(
                type(primary) if primary is not None else None, primary,
                primary.__traceback__ if primary is not None else None,
            )
        except Exception:
            if primary is None:
                raise
            logger.debug("Stream cleanup failed while preserving the primary outcome", exc_info=True)


@dataclass(frozen=True, slots=True)
class SemanticStablePrefixHint:
    """Provider-neutral identity for a semantically stable request prefix.

    This advisory does not declare a cache write or hit. Providers may map it
    to a supported request-local routing key, or safely ignore it.
    """

    namespace: str
    schema_version: str
    prefix_digest: str


class BaseLLMProvider(ABC):
    """LLM 제공자 기본 클래스"""

    # 클래스 레벨 manifest 캐시 (Provider별로 한 번만 로드)
    _manifest_cache: dict[str, dict[str, Any]] = {}

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        self.model = model
        self.api_key = api_key
        self.config = config or {}
        self._provider_name_override = self.config.get("__provider_name_override")
        manifest_override = self.config.get("__provider_manifest_override")
        self._manifest_override = manifest_override if isinstance(manifest_override, dict) else None
        
        # ✅ Auth Context (Bearer Token vs API Key)
        # config에 bearer_token이 주입된 경우 이를 최우선으로 취급
        self.bearer_token = self.config.get("bearer_token") or self.config.get("oauth_token")
        
        self.tools = []
        self.response_schema: dict[str, Any] | None = None
        self._model_supports: list[str] | None = None
        self._load_model_supports()

    def get_auth_context(self) -> dict[str, Any]:
        """
        인증 컨텍스트 반환
        - Bearer Token이 있으면 'token' 반환
        - 없으면 'api_key' 반환
        """
        if self.bearer_token:
            return {"type": "bearer", "value": self.bearer_token}
        return {"type": "api_key", "value": self.api_key}

    def apply_semantic_stable_prefix_hint(
        self,
        hint: SemanticStablePrefixHint,
        /,
    ) -> None:
        """Best-effort stable-prefix advisory; unsupported providers no-op."""
        _ = hint

    @staticmethod
    def _semantic_stable_prefix_config_scopes(config: Any) -> tuple[dict[str, Any], ...]:
        if not isinstance(config, dict):
            return ()

        scopes: list[dict[str, Any]] = [config]
        nested = config.get("config")
        if isinstance(nested, dict):
            scopes.append(nested)
        for scope in tuple(scopes):
            responses = scope.get("responses")
            if isinstance(responses, dict):
                scopes.append(responses)
        return tuple(scopes)

    def _semantic_stable_prefix_cache_opted_out(self) -> bool:
        disable_tokens = {"0", "disable", "disabled", "false", "no", "none", "off"}
        for scope in self._semantic_stable_prefix_config_scopes(self.config):
            caching = scope.get("caching")
            if isinstance(caching, dict) and caching.get("enabled") is False:
                return True

            for field in ("cache_control", "prompt_cache_retention", "prompt_cache_key"):
                candidate = scope.get(field)
                if candidate is False:
                    return True
                if isinstance(candidate, str) and candidate.strip().lower() in disable_tokens:
                    return True
        return False

    @staticmethod
    def _derive_semantic_stable_prefix_key(
        provider_namespace: str,
        hint: SemanticStablePrefixHint,
    ) -> str | None:
        parts = (
            str(provider_namespace or "").strip().lower(),
            str(hint.namespace or "").strip(),
            str(hint.schema_version or "").strip(),
            str(hint.prefix_digest or "").strip().lower(),
        )
        if not all(parts):
            return None
        digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()
        return f"kait-sp-{digest[:56]}"

    @property
    def manifest(self) -> dict[str, Any] | None:
        """
        Provider manifest accessor (cached).

        Exposes manifest data for provider-specific logic.
        """
        provider_name = self.get_provider_name().lower()
        return self._get_manifest(provider_name)

    @abstractmethod
    async def ainvoke(self, messages: list[Any]) -> Any:
        """비동기 호출 (비스트리밍)"""
        pass

    @abstractmethod
    async def astream(self, messages: list[Any]) -> AsyncGenerator:
        """비동기 스트리밍"""
        pass

    def bind_tools(self, tools: list[dict[str, Any]]):
        """도구 바인딩"""
        if not self.config:
            self.config = {}
        self.config["tools"] = tools
        return self

    def get_prompt_tools_payload(self, messages: list[Any], *, streaming: bool = True) -> Any:
        """Pure bound-tool projection for local capacity estimates, never a call.

        Providers with native tools or request suppression override this with
        their existing request tool builder. Message.tools is not an implicit
        global override: only a provider which transmits it may consume it.
        """
        if not self.supports_tools():
            return None
        tools = (self.config or {}).get("tools")
        return [self._convert_utcp_to_native(tool) for tool in tools] if tools else None

    @abstractmethod
    def _convert_utcp_to_native(self, tool: dict[str, Any]) -> Any:
        """UTCP 도구를 제공자 형식으로 변환"""
        pass

    def _parse_tool_call(self, response: Any) -> list[dict[str, Any]] | None:
        """OpenAI 호환 응답에서 도구 호출 추출 기본 구현."""
        choices = getattr(response, "choices", None)
        if not choices:
            return None
        message = getattr(choices[0], "message", None)
        tool_calls = getattr(message, "tool_calls", None) if message is not None else None
        if not tool_calls:
            return None
        return [
            {"id": tc.id, "name": tc.function.name, "args": json.loads(tc.function.arguments)}
            for tc in tool_calls
        ]

    def set_response_schema(self, schema: dict[str, Any]) -> "BaseLLMProvider":
        """
        응답 스키마 설정 (Structured Output 활성화)

        Structured Output은 LLM에게 응답 형식(JSON Schema)을 강제합니다.
        Tool Calling과 달리 한 번의 호출로 텍스트 + visual_block 혼합 출력이 가능합니다.

        Args:
            schema: JSON Schema 형식의 응답 스키마

        Returns:
            self (체이닝 지원)

        Example:
            provider.set_response_schema({
                "type": "object",
                "properties": {
                    "segments": {
                        "type": "array",
                        "items": {...}
                    }
                },
                "required": ["segments"]
            })
        """
        self.response_schema = schema
        return self

    def _load_model_supports(self) -> None:
        """
        Manifest에서 현재 모델의 supports 배열 로드

        Provider manifest의 supported_models에서 현재 모델을 찾아
        supports 배열을 로드합니다.
        """
        provider_name = self.get_provider_name().lower()
        manifest = self._get_manifest(provider_name)

        if not manifest:
            return

        supported_models = manifest.get("supported_models", [])
        model_lower = self._normalize_model_identifier(self.model)

        for model_info in supported_models:
            model_id = self._normalize_model_identifier(model_info.get("id", ""))
            # 정확 매칭만 허용 (prefix 매칭은 flash vs flash-image 오탐 유발)
            if model_id and model_id == model_lower:
                self._model_supports = model_info.get("supports", [])
                logger.debug(f"[{provider_name}] Model '{self.model}' supports: {self._model_supports}")
                return

        # 모델을 찾지 못한 경우
        logger.debug(f"[{provider_name}] Model '{self.model}' not found in manifest")

    @staticmethod
    def _normalize_model_identifier(model_name: str | None) -> str:
        normalized = str(model_name or "").strip().lower()
        for prefix in ("models/", "tunedmodels/"):
            if normalized.startswith(prefix):
                return normalized[len(prefix) :]
        return normalized

    def supports_capability(self, capability: str) -> bool:
        """Manifest에서 로드된 모델 capability 지원 여부."""
        if not isinstance(capability, str):
            return False
        if self._model_supports is None:
            return False
        return capability in self._model_supports

    def _get_manifest(self, provider_name: str) -> dict[str, Any] | None:
        """
        Provider manifest 로드 (캐싱)

        Args:
            provider_name: 프로바이더 이름 (소문자)

        Returns:
            manifest dict 또는 None
        """
        if isinstance(self._manifest_override, dict):
            self._manifest_cache[provider_name] = self._manifest_override
            return self._manifest_override

        # 클래스에 manifest가 주입된 경우 우선 사용 (플러그인/레지스트리 등록용)
        class_manifest = getattr(self.__class__, "_manifest", None)
        if isinstance(class_manifest, dict):
            self._manifest_cache[provider_name] = class_manifest
            return class_manifest

        if provider_name in self._manifest_cache:
            return self._manifest_cache[provider_name]

        # manifest.json 경로 찾기
        base_path = Path(__file__).parent / "providers" / provider_name / "manifest.json"

        if not base_path.exists():
            logger.debug(f"[{provider_name}] Manifest not found: {base_path}")
            self._manifest_cache[provider_name] = None
            return None

        try:
            with open(base_path, encoding="utf-8") as f:
                manifest = json.load(f)
                self._manifest_cache[provider_name] = manifest
                logger.debug(f"[{provider_name}] Manifest loaded")
                return manifest
        except Exception as e:
            logger.warning(f"[{provider_name}] Failed to load manifest: {e}")
            self._manifest_cache[provider_name] = None
            return None

    def supports_structured_output(self) -> bool:
        """
        Structured Output 지원 여부 (manifest 기반 자동 판단)

        Manifest의 supported_models[].supports 배열에 "structured_outputs"가
        포함되어 있으면 True 반환.

        하위 Provider에서 오버라이드 가능.
        """
        if self._model_supports:
            return "structured_outputs" in self._model_supports
        return False

    @abstractmethod
    def _convert_messages_for_api(self, messages: list[Any]) -> Any:
        """
        KAIT 통합 메시지 형식을 프로바이더별 API 형식으로 변환

        각 프로바이더는 이 메서드를 구현하여:
        - tool_use/tool_result를 자신의 형식으로 변환
        - 이미지/멀티모달 콘텐츠 변환
        - role 매핑 (assistant->model 등)

        Args:
            messages: KAIT Message 객체 리스트

        Returns:
            프로바이더 API가 요구하는 형식의 메시지 리스트
        """
        pass

    def get_provider_name(self) -> str:
        """제공자 이름 반환"""
        if isinstance(self._provider_name_override, str) and self._provider_name_override.strip():
            return self._provider_name_override
        return self.__class__.__name__.replace("Provider", "")

    def supports_streaming(self) -> bool:
        """스트리밍 지원 여부 - config 우선"""
        if self.config and "supports_streaming" in self.config:
            return self.config["supports_streaming"]
        return True  # 기본값: 지원

    def requires_streaming(self) -> bool:
        """Whether this provider transport has no non-stream invocation contract."""
        return False

    def supports_tools(self) -> bool:
        """도구 호출 지원 여부 - config 우선"""
        if self.config and "supports_tools" in self.config:
            return self.config["supports_tools"]
        return True  # 기본값: 지원

    def _resolve_formatter_name(self, fallback: str | None = None) -> str | None:
        """Resolve formatter name from provider manifest or fallback."""
        manifest = self.manifest or {}
        return manifest.get("formatter") or fallback

    def _init_formatter(self, fallback: str | None = None, **kwargs: Any):
        """Create formatter instance via FormatterRegistry (protocol layer)."""
        formatter_name = self._resolve_formatter_name(fallback)
        if not formatter_name:
            return None
        from kait_os_main.core.llm_direct.formatters.registry import FormatterRegistry

        registry = FormatterRegistry.get_instance()
        return registry.create_formatter(formatter_name, **kwargs)

    def supports_vision(self) -> bool:
        """비전 (이미지) 지원 여부 - config 우선"""
        if self.config and "supports_vision" in self.config:
            return self.config["supports_vision"]

        # 기본값 설정 (config에서 multimodal 플래그도 체크)
        if self.config and "multimodal" in self.config:
            return self.config["multimodal"] != False

        return True  # 기본값: 지원 (최신 모델들은 대부분 지원)

    def validate_config(self) -> bool:
        """설정 검증"""
        if not self.api_key and self.get_provider_name() != "Custom":
            logger.warning(f"{self.get_provider_name()} API key not provided")
            return False
        return True

    @staticmethod
    def _get_attr_or_item(obj: Any, key: str, default: Any = None) -> Any:
        """
        Helper to get attribute from object or dict.
        Handles both Pydantic models (with attributes) and plain dicts.

        Args:
            obj: Object or dict to access
            key: Key/attribute name
            default: Default value if not found

        Returns:
            Value at key or default
        """
        if obj is None:
            return default

        # Try object attribute access first
        if hasattr(obj, key):
            return getattr(obj, key, default)

        # Try dict-style access
        if isinstance(obj, dict):
            return obj.get(key, default)

        return default

    def _normalize_tool_to_utcp(self, tool: Any) -> dict[str, Any] | None:
        """
        다양한 도구 형식을 UTCP (Universal Tool Calling Protocol) 형식으로 정규화

        지원 형식:
        - dict (이미 UTCP 형식)
        - StructuredTool (LangChain 호환)
        - Pydantic BaseModel을 args_schema로 가진 객체

        Returns:
            UTCP 형식 dict: {"name": str, "description": str, "inputs": {...}}
            또는 정규화 실패 시 None
        """
        def _finalize(normalized: dict[str, Any]) -> dict[str, Any]:
            finalized = dict(normalized)
            inputs = finalized.get("inputs")
            if isinstance(inputs, dict):
                finalized["inputs"] = sanitize_tool_schema_for_model(inputs)
            else:
                finalized["inputs"] = {"type": "object", "properties": {}}
            input_examples = finalized.get("input_examples")
            if isinstance(input_examples, list):
                finalized["input_examples"] = clone_json_value(input_examples)
            elif "input_examples" in finalized:
                finalized.pop("input_examples", None)
            return finalized

        # 이미 dict 형식인 경우
        if isinstance(tool, dict):
            # UTCP 형식 확인 (inputs 키 존재)
            if "inputs" in tool:
                return _finalize(tool)
            # OpenAI 형식 (function 키 존재)
            if "function" in tool:
                func = tool["function"]
                normalized = {
                    "name": func.get("name", ""),
                    "description": func.get("description", ""),
                    "inputs": func.get("parameters", {"type": "object", "properties": {}}),
                }
                if "allowed_callers" in tool:
                    normalized["allowed_callers"] = tool.get("allowed_callers")
                return _finalize(normalized)
            # Anthropic 형식 (input_schema 키 존재)
            if "input_schema" in tool:
                normalized = {
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "inputs": tool.get("input_schema", {"type": "object", "properties": {}}),
                }
                if "input_examples" in tool:
                    normalized["input_examples"] = tool.get("input_examples")
                if "allowed_callers" in tool:
                    normalized["allowed_callers"] = tool.get("allowed_callers")
                return _finalize(normalized)
            # 이미 name/description만 있는 경우 (parameters 키 사용하는 경우도 처리)
            if "name" in tool:
                normalized = {
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "inputs": tool.get("parameters", tool.get("inputs", {"type": "object", "properties": {}})),
                }
                if "input_examples" in tool:
                    normalized["input_examples"] = tool.get("input_examples")
                if "allowed_callers" in tool:
                    normalized["allowed_callers"] = tool.get("allowed_callers")
                return _finalize(normalized)
            return None

        # StructuredTool 또는 유사 객체
        if hasattr(tool, "name") and hasattr(tool, "description"):
            normalized = {
                "name": tool.name,
                "description": tool.description,
                "inputs": {"type": "object", "properties": {}, "required": []},
            }

            # StructuredTool에 원본 JSON Schema가 있으면 최우선 사용(oneOf/action 계약 보존).
            raw_schema = self._get_attr_or_item(tool, "raw_schema")
            if isinstance(raw_schema, dict):
                normalized["inputs"] = clone_json_value(raw_schema)
                return _finalize(normalized)

            # args_schema 처리 (Pydantic 모델)
            if hasattr(tool, "args_schema") and tool.args_schema:
                schema = tool.args_schema
                try:
                    from pydantic import BaseModel

                    if isinstance(schema, type) and issubclass(schema, BaseModel):
                        # Pydantic v2
                        if hasattr(schema, "model_json_schema"):
                            schema_dict = schema.model_json_schema()
                        # Pydantic v1
                        elif hasattr(schema, "schema"):
                            schema_dict = schema.schema()
                        else:
                            schema_dict = {}

                        if schema_dict:
                            normalized["inputs"] = {
                                "type": "object",
                                "properties": schema_dict.get("properties", {}),
                                "required": schema_dict.get("required", []),
                                # ✅ FIX: $defs 포함 (Gemini $ref 해석에 필요)
                                "$defs": schema_dict.get("$defs", {}),
                                "definitions": schema_dict.get("definitions", {}),
                            }
                except Exception as e:
                    logger.debug(f"[{self.get_provider_name()}] Failed to extract args_schema: {e}")

            return _finalize(normalized)

        logger.warning(f"[{self.get_provider_name()}] Could not normalize tool: {type(tool)}")
        return None
