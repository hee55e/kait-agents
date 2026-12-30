"""OpenAI provider tool conversion/building helpers (logic-preserving extraction)."""

import logging
import re
import warnings
from typing import Any
from collections.abc import Mapping
from urllib.parse import urlparse

from kait_os_main.core.common.env_flags import coerce_optional_bool_flag
from kait_os_main.core.llm_direct.utils import sanitize_tool_schema_for_model
from kait_os_main.utils.json_utils import clone_json_value

from ..compatibility import OpenAICompatibility

logger = logging.getLogger(__name__)


def _extract_tool_object_field_names(tool: Any) -> list[str]:
    model_fields = getattr(type(tool), "model_fields", None)
    if isinstance(model_fields, dict):
        return [
            name
            for name in model_fields
            if isinstance(name, str) and not name.startswith("_")
        ]

    # Pydantic v2.11 deprecates reading model_fields from model instances.
    # Preserve support for non-Pydantic custom objects that expose an instance
    # model_fields mapping without reintroducing the Pydantic warning path.
    if not callable(getattr(tool, "model_dump", None)):
        model_fields = getattr(tool, "model_fields", None)
        if isinstance(model_fields, dict):
            return [
                name
                for name in model_fields
                if isinstance(name, str) and not name.startswith("_")
            ]

    annotations = getattr(tool, "__annotations__", None)
    if isinstance(annotations, dict):
        return [
            name
            for name in annotations
            if isinstance(name, str) and not name.startswith("_")
        ]

    raw_dict = getattr(tool, "__dict__", None)
    if isinstance(raw_dict, dict):
        return [
            name
            for name in raw_dict
            if isinstance(name, str) and not name.startswith("_")
        ]

    return []


def _extract_tool_object_dict(tool: Any) -> dict[str, Any] | None:
    field_names = _extract_tool_object_field_names(tool)
    if not field_names:
        return None

    normalized: dict[str, Any] = {}
    for field_name in field_names:
        try:
            value = getattr(tool, field_name)
        except Exception:
            continue
        if value is None or callable(value):
            continue
        normalized[field_name] = normalize_openai_tool_definition(value)

    return normalized or None


def _call_tool_exporter(exporter: Any, **kwargs: Any) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return exporter(**kwargs)


def normalize_openai_tool_definition(tool: Any) -> Any:
    """Collapse SDK tool objects to plain dicts before request serialization."""
    if isinstance(tool, dict):
        return {
            key: normalize_openai_tool_definition(value) for key, value in tool.items()
        }

    if isinstance(tool, list):
        return [normalize_openai_tool_definition(item) for item in tool]

    if isinstance(tool, tuple):
        return [normalize_openai_tool_definition(item) for item in tool]

    extracted = _extract_tool_object_dict(tool)
    if isinstance(extracted, dict):
        return extracted

    model_dump = getattr(tool, "model_dump", None)
    if callable(model_dump):
        for kwargs in (
            {"mode": "python", "by_alias": True, "exclude_none": True},
            {},
        ):
            try:
                dumped = _call_tool_exporter(model_dump, **kwargs)
            except TypeError:
                continue
            if isinstance(dumped, (dict, list, tuple)):
                return normalize_openai_tool_definition(dumped)

    to_dict = getattr(tool, "to_dict", None)
    if callable(to_dict):
        try:
            dumped = _call_tool_exporter(to_dict)
        except TypeError:
            dumped = None
        if isinstance(dumped, (dict, list, tuple)):
            return normalize_openai_tool_definition(dumped)

    as_dict = getattr(tool, "dict", None)
    if callable(as_dict):
        try:
            dumped = _call_tool_exporter(as_dict)
        except TypeError:
            dumped = None
        if isinstance(dumped, (dict, list, tuple)):
            return normalize_openai_tool_definition(dumped)

    return tool


class OpenAIProviderToolsMixin:
    _OPENAI_FORBIDDEN_TOP_LEVEL_SCHEMA_KEYS = ("oneOf", "anyOf", "allOf", "enum", "not")
    _CHAT_COMPLETIONS_UNSUPPORTED_NATIVE_TOOL_TYPES = frozenset(
        {
            "web_search",
            "tool_search",
            "file_search",
            "code_interpreter",
            "image_generation",
            "mcp",
            "computer",
            "computer_use_preview",
            "apply_patch",
            "shell",
            "programmatic_tool_calling",
            "video_read",
        }
    )

    def _filter_chat_completions_unsupported_native_tools(
        self,
        tools: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]] | None, list[str]]:
        if not isinstance(tools, list) or not tools:
            return tools, []

        filtered_tools: list[dict[str, Any]] = []
        removed_native_tools: list[str] = []
        seen_removed: set[str] = set()
        for tool in tools:
            if not isinstance(tool, dict):
                filtered_tools.append(tool)
                continue
            tool_type = tool.get("type")
            if tool_type in self._CHAT_COMPLETIONS_UNSUPPORTED_NATIVE_TOOL_TYPES:
                if isinstance(tool_type, str) and tool_type not in seen_removed:
                    seen_removed.add(tool_type)
                    removed_native_tools.append(tool_type)
                continue
            filtered_tools.append(tool)

        return (filtered_tools or None), removed_native_tools

    @staticmethod
    def _schema_type_includes_array(type_value: Any) -> bool:
        if type_value == "array":
            return True
        if isinstance(type_value, list):
            return any(item == "array" for item in type_value if isinstance(item, str))
        return False

    def _normalize_array_schema_items(self, schema: Any) -> None:
        """OpenAI function schema 규약에 맞춰 array 노드가 항상 items를 갖도록 보정한다."""
        if isinstance(schema, list):
            for item in schema:
                self._normalize_array_schema_items(item)
            return
        if not isinstance(schema, dict):
            return

        if self._schema_type_includes_array(schema.get("type")) and not isinstance(
            schema.get("items"), dict
        ):
            schema["items"] = {}

        properties = schema.get("properties")
        if isinstance(properties, dict):
            for prop_schema in properties.values():
                self._normalize_array_schema_items(prop_schema)

        items = schema.get("items")
        if isinstance(items, dict):
            self._normalize_array_schema_items(items)

        additional_properties = schema.get("additionalProperties")
        if isinstance(additional_properties, dict):
            self._normalize_array_schema_items(additional_properties)

        for keyword in ("oneOf", "anyOf", "allOf", "$defs", "definitions"):
            value = schema.get(keyword)
            if isinstance(value, dict):
                for child in value.values():
                    self._normalize_array_schema_items(child)
            elif isinstance(value, list):
                for child in value:
                    self._normalize_array_schema_items(child)

        for keyword in ("if", "then", "else", "not", "contains"):
            nested = schema.get(keyword)
            if isinstance(nested, dict):
                self._normalize_array_schema_items(nested)

    def _sanitize_openai_function_parameters(
        self,
        schema: dict[str, Any] | None,
        *,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        OpenAI Responses function parameters shape에 맞춰 top-level object 스키마를 정규화한다.

        Shared model-facing sanitizer must not silently flatten/remove
        tool-authored oneOf/anyOf/allOf. Provider-specific incompatibilities,
        if any, need their own explicit dialect owner rather than a hidden
        cross-provider rewrite here.
        """
        if not isinstance(schema, dict):
            return {"type": "object", "properties": {}}

        normalized = sanitize_tool_schema_for_model(schema)

        if normalized.get("type") != "object":
            logger.warning(
                "[OpenAI] Tool '%s' schema top-level type=%s is incompatible; forcing object schema.",
                tool_name,
                normalized.get("type"),
            )
            normalized = {
                "type": "object",
                "properties": (
                    normalized.get("properties")
                    if isinstance(normalized.get("properties"), dict)
                    else {}
                ),
            }

        if not isinstance(normalized.get("properties"), dict):
            normalized["properties"] = {}
        if not isinstance(normalized.get("required"), list):
            normalized["required"] = []
        self._normalize_array_schema_items(normalized)

        return normalized

    _ALLOWED_CALLER_VALUES = frozenset({"direct", "programmatic"})

    @classmethod
    def _normalize_allowed_callers(cls, raw_allowed_callers: Any) -> list[str] | None:
        """GPT-5.6 Programmatic Tool Calling: 이 도구를 호출할 수 있는 caller 목록.

        공식 계약 값은 "direct" / "programmatic"이다. 미지의 값은 서버에서
        요청 전체를 거부할 수 있으므로 warning과 함께 제거한다.
        """
        if not isinstance(raw_allowed_callers, list):
            return None

        normalized: list[str] = []
        for candidate in raw_allowed_callers:
            if not isinstance(candidate, str):
                continue
            value = candidate.strip().lower()
            if not value:
                continue
            if value not in cls._ALLOWED_CALLER_VALUES:
                logger.warning(
                    "[OpenAI] Ignoring unsupported allowed_callers value '%s' (expected direct or programmatic)",
                    candidate,
                )
                continue
            if value not in normalized:
                normalized.append(value)

        return normalized or None

    def _build_openai_function_tool(
        self,
        *,
        tool_name: str,
        description: Any,
        parameters: dict[str, Any],
        defer_loading: bool | None = None,
        allowed_callers: Any = None,
        output_schema: Any = None,
    ) -> dict[str, Any]:
        function_def = {
            "name": tool_name,
            "description": description or "",
            "parameters": parameters,
        }
        self._apply_tool_strict_mode(
            tool_name=tool_name,
            payload=function_def,
            parameter_key="parameters",
        )

        normalized_tool = {
            "type": "function",
            "name": tool_name,
            "function": function_def,
        }
        if isinstance(defer_loading, bool):
            normalized_tool["defer_loading"] = defer_loading
        normalized_allowed_callers = self._normalize_allowed_callers(allowed_callers)
        if normalized_allowed_callers:
            normalized_tool["allowed_callers"] = normalized_allowed_callers
        # GPT-5.6 Programmatic Tool Calling: 반환 shape 계약. 프로그램 코드가
        # 반환 필드를 신뢰하고 사용할 수 있게 그대로 전달한다.
        if isinstance(output_schema, dict) and output_schema:
            normalized_tool["output_schema"] = clone_json_value(output_schema)
        return normalized_tool

    def _sanitize_openai_tool_parameters(
        self,
        schema: dict[str, Any] | None,
        *,
        tool_name: str,
    ) -> dict[str, Any]:
        return self._sanitize_openai_function_parameters(schema, tool_name=tool_name)

    def _build_tool_choice(
        self, tool_choice_config: Any, tools: list[dict[str, Any]] | None
    ) -> dict[str, Any] | None:
        """
        tool_choice 설정을 OpenAI API 형식으로 변환

        지원 형식:
        1. "auto" / "none" / "required" (문자열)
        2. {"type": "function", "function": {"name": "tool_name"}} (특정 도구 강제)
        3. {"type": "allowed_tools", "mode": "auto", "tools": [...]} (GPT-5.1 allowed_tools)
        """
        if not tool_choice_config:
            return None

        # 문자열 형식: "auto", "none", "required"
        if isinstance(tool_choice_config, str):
            normalized = tool_choice_config.strip().lower()
            if normalized in ["auto", "none", "required", "any"]:
                # UI/manifest 호환: any -> required
                if normalized == "any":
                    logger.debug("[OpenAI] tool_choice alias any -> required")
                    normalized = "required"
                logger.debug(f"[OpenAI] tool_choice: {normalized}")
                return normalized
            else:
                logger.warning(
                    f"[OpenAI] Invalid tool_choice string: {tool_choice_config}, using 'auto'"
                )
                return "auto"

        # dict 형식
        if isinstance(tool_choice_config, dict):
            choice_type = tool_choice_config.get("type")

            # ✅ GPT-5.1 allowed_tools 지원
            if choice_type == "allowed_tools":
                mode = tool_choice_config.get("mode", "auto")
                allowed_tool_names = tool_choice_config.get("tools", [])

                if not tools:
                    logger.warning(
                        "[OpenAI] allowed_tools specified but no tools provided"
                    )
                    return "auto"

                # allowed_tool_names가 문자열 리스트인 경우 {"type": "function", "name": "..."} 형식으로 변환
                allowed_tools_formatted = []
                for tool_spec in allowed_tool_names:
                    if isinstance(tool_spec, str):
                        allowed_tools_formatted.append(
                            {"type": "function", "name": tool_spec}
                        )
                    elif isinstance(tool_spec, dict):
                        allowed_tools_formatted.append(tool_spec)
                    else:
                        logger.warning(
                            f"[OpenAI] Invalid tool spec in allowed_tools: {tool_spec}"
                        )

                result = {
                    "type": "allowed_tools",
                    "mode": mode,
                    "tools": allowed_tools_formatted,
                }
                logger.info(
                    f"[OpenAI] Using allowed_tools with mode={mode}, {len(allowed_tools_formatted)} tools"
                )
                return result

            # 특정 함수 강제 호출
            elif choice_type == "function":
                function_name = tool_choice_config.get(
                    "name"
                ) or tool_choice_config.get("function", {}).get("name")
                if function_name:
                    logger.info(f"[OpenAI] Forcing tool call: {function_name}")
                    if "function" in tool_choice_config:
                        return {"type": "function", "function": {"name": function_name}}
                    return {"type": "function", "name": function_name}
                else:
                    logger.warning(
                        "[OpenAI] tool_choice type=function but no name provided"
                    )
                    return "auto"

            # Anthropic-style alias 허용
            elif choice_type in ("any", "required"):
                return "required"

        logger.warning(
            f"[OpenAI] Unrecognized tool_choice format: {tool_choice_config}"
        )
        return "auto"

    def _filter_invalid_native_tools(
        self, tools: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """
        네이티브 도구의 필수 파라미터를 검증하고, 유효하지 않은 도구를 필터링.

        필수 파라미터:
        - file_search: vector_store_ids (필수)
        - computer: 추가 파라미터 없음 (GA 계약)
        - computer_use_preview: display_width, display_height, environment (필수)
        - apply_patch: (파라미터 불필요, 항상 유효)
        - shell: (파라미터 불필요, 항상 유효)

        Returns:
            유효한 도구만 포함된 리스트
        """
        if not tools:
            return tools

        valid_tools = []
        removed_tools = []

        for tool in tools:
            tool = normalize_openai_tool_definition(tool)
            if not isinstance(tool, dict):
                valid_tools.append(tool)
                continue

            tool_type = tool.get("type")

            # file_search 검증
            if tool_type == "file_search":
                normalized_file_search_tool = (
                    self._normalize_file_search_tool_definition(tool)
                )
                vector_store_ids = (normalized_file_search_tool or {}).get(
                    "vector_store_ids"
                )
                if not vector_store_ids:
                    removed_tools.append("file_search (vector_store_ids 없음)")
                    logger.warning(
                        "[OpenAI] file_search 도구 제거: vector_store_ids 필요. "
                        "프로세서 설정에서 지정하거나 비활성화하세요."
                    )
                    continue
                valid_tools.append(normalized_file_search_tool)
                logger.info("[OpenAI] Native file_search tool normalized")
                continue

            if tool_type == "tool_search":
                normalized_tool_search_tool = (
                    self._normalize_tool_search_tool_definition(tool)
                )
                if not normalized_tool_search_tool:
                    removed_tools.append("tool_search (정규화 실패)")
                    logger.warning("[OpenAI] tool_search 도구 제거: 구성 정규화 실패")
                    continue
                valid_tools.append(normalized_tool_search_tool)
                logger.info("[OpenAI] Native tool_search tool normalized")
                continue

            # code_interpreter 검증 (특정 모델에서 container 필요할 수 있음)
            elif tool_type == "code_interpreter":
                normalized_code_interpreter_tool = (
                    self._normalize_code_interpreter_tool_definition(tool)
                )
                if not normalized_code_interpreter_tool:
                    removed_tools.append("code_interpreter (container 없음)")
                    logger.warning(
                        "[OpenAI] code_interpreter 도구 제거: container 설정이 비어 있거나 정규화에 실패했습니다."
                    )
                    continue
                if "container" not in normalized_code_interpreter_tool:
                    removed_tools.append("code_interpreter (container 없음)")
                    logger.warning(
                        f"[OpenAI] code_interpreter 도구 제거: "
                        f"모델({self.model})에서 container 파라미터 필요. "
                        f"프로세서 설정에서 지정하거나 비활성화하세요."
                    )
                    continue
                valid_tools.append(normalized_code_interpreter_tool)
                logger.info("[OpenAI] Native code_interpreter tool normalized")
                continue

            # mcp 검증
            elif tool_type == "mcp":
                normalized_mcp_tool = self._normalize_mcp_tool_definition(tool)
                if not normalized_mcp_tool:
                    removed_tools.append("mcp (정규화 실패)")
                    logger.warning("[OpenAI] mcp 도구 제거: 구성 정규화 실패")
                    continue

                has_server_url = bool(normalized_mcp_tool.get("server_url"))
                has_connector_id = bool(normalized_mcp_tool.get("connector_id"))
                if not (has_server_url or has_connector_id):
                    removed_tools.append("mcp (server_url/connector_id 없음)")
                    logger.warning(
                        "[OpenAI] mcp 도구 제거: server_url 또는 connector_id 중 하나가 필요합니다."
                    )
                    continue
                if not normalized_mcp_tool.get("server_label"):
                    removed_tools.append("mcp (server_label 없음)")
                    logger.warning("[OpenAI] mcp 도구 제거: server_label 필요")
                    continue
                if has_connector_id and not normalized_mcp_tool.get("authorization"):
                    removed_tools.append("mcp (connector authorization 없음)")
                    logger.warning(
                        "[OpenAI] mcp 도구 제거: connector_id 사용 시 authorization 필요. "
                        "OAuth access token을 지정하거나 remote MCP server_url을 사용하세요."
                    )
                    continue
                if OpenAICompatibility.is_deep_research_model(
                    self.model
                ) and not self._deep_research_mcp_approval_is_supported(
                    normalized_mcp_tool.get("require_approval")
                ):
                    removed_tools.append(
                        "mcp (deep research requires require_approval=never)"
                    )
                    logger.warning(
                        "[OpenAI] mcp 도구 제거: deep research models require require_approval=never."
                    )
                    continue

                valid_tools.append(normalized_mcp_tool)
                continue

            # computer / computer_use_preview 검증
            elif tool_type in {"computer", "computer_use_preview"}:
                normalized_computer_tool = self._normalize_computer_tool_definition(
                    tool
                )
                if not normalized_computer_tool:
                    removed_tools.append(f"{tool_type} (정규화 실패)")
                    logger.warning("[OpenAI] %s 도구 제거: 구성 정규화 실패", tool_type)
                    continue

                if tool_type == "computer_use_preview":
                    required_params = ["display_width", "display_height", "environment"]
                    missing_params = [
                        p for p in required_params if not normalized_computer_tool.get(p)
                    ]
                    if missing_params:
                        removed_tools.append(
                            f"{tool_type} ({', '.join(missing_params)} 없음)"
                        )
                        logger.warning(
                            f"[OpenAI] {tool_type} 도구 제거: "
                            f"필수 파라미터 누락 ({', '.join(missing_params)}). "
                            f"프로세서 설정에서 지정하거나 비활성화하세요."
                        )
                        continue

                valid_tools.append(normalized_computer_tool)
                logger.info("[OpenAI] Native computer tool normalized")
                continue

            elif tool_type == "shell":
                normalized_shell_tool = self._normalize_shell_tool_definition(tool) or {
                    "type": "shell"
                }
                valid_tools.append(normalized_shell_tool)
                logger.info("[OpenAI] Native shell tool normalized")
                continue

            # ✅ GPT-5.1 새 도구: apply_patch (검증 불필요)
            elif tool_type == "apply_patch":
                logger.info(f"[OpenAI] GPT-5.1 native tool enabled: {tool_type}")
                valid_tools.append(tool)
                continue

            # ✅ GPT-5.6 새 도구: programmatic_tool_calling (검증 불필요)
            elif tool_type == "programmatic_tool_calling":
                logger.info(f"[OpenAI] GPT-5.6 native tool enabled: {tool_type}")
                valid_tools.append(tool)
                continue

            # 유효한 도구만 추가
            valid_tools.append(tool)

        if removed_tools:
            logger.warning(f"[OpenAI] 제거된 네이티브 도구: {', '.join(removed_tools)}")
            logger.info(f"[OpenAI] 유효한 도구 수: {len(valid_tools)}/{len(tools)}")

        return valid_tools if valid_tools else None

    def _validate_tools_for_chat_completions(self, tools: list[dict[str, Any]]) -> None:
        """
        Chat Completions API 사용 시 네이티브 도구가 포함되어 있는지 검증.
        네이티브 도구가 있으면 명확한 오류 메시지와 함께 예외 발생.
        """
        if tools and (self.model or "").strip().lower() == "gpt-6.1-terra":
            raise ValueError(
                f"{self.model} tool calling requires the Responses API, including reasoning effort=none. "
                "Set responses_mode='responses' or 'auto' (responses.mode if configured), "
                "or disable tools for this Chat Completions request."
            )

        if tools and OpenAICompatibility.is_gpt6_model(self.model):
            reasoning_payload = OpenAICompatibility.prepare_api_params(
                self.model, {"config": self.config}
            ).get("reasoning")
            effort = (
                reasoning_payload.get("effort")
                if isinstance(reasoning_payload, dict)
                else None
            )
            if effort != "none":
                raise ValueError(
                    f"{self.model} tool calling requires the Responses API when reasoning is enabled. "
                    "Set responses_mode='responses' or 'auto' (responses.mode if configured), "
                    "or disable tools for this Chat Completions request."
                )

        detected_native_tools = []
        for tool in tools:
            if isinstance(tool, dict):
                tool_type = tool.get("type")
                if tool_type in self._CHAT_COMPLETIONS_UNSUPPORTED_NATIVE_TOOL_TYPES:
                    detected_native_tools.append(tool_type)

        if detected_native_tools:
            error_msg = (
                f"❌ OpenAI 네이티브 도구 ({', '.join(detected_native_tools)})는 "
                f"Chat Completions API에서 지원되지 않습니다.\n\n"
                f"해결 방법:\n"
                f"1. 프로세서 설정에서 네이티브 도구를 비활성화하세요.\n"
                f"2. 또는 Responses API를 지원하는 모델(gpt-5.1, gpt-5, o1 등)을 사용하세요.\n"
                f"3. KAIT OpenAI direct는 현재 search 전용 Chat Completions 모델 경로를 노출하지 않으므로 "
                f"web_search는 Responses API 경로에서만 사용하세요.\n\n"
                f"현재 모델: {self.model}\n"
                f"감지된 네이티브 도구: {detected_native_tools}"
            )
            logger.error(error_msg)
            raise ValueError(error_msg)

    @staticmethod
    def _normalize_domain_filters(raw_domains: Any, *, label: str) -> list[str]:
        """OpenAI domain filter inputs use host-only values without scheme/path."""
        if isinstance(raw_domains, str):
            raw_values = [raw_domains]
        elif isinstance(raw_domains, list):
            raw_values = raw_domains
        else:
            return []

        normalized_domains: list[str] = []
        seen: set[str] = set()

        for raw_value in raw_values:
            if not isinstance(raw_value, str):
                continue

            candidate = raw_value.strip()
            if not candidate:
                continue

            parsed = urlparse(
                candidate if "://" in candidate else f"https://{candidate}"
            )
            host = (parsed.netloc or parsed.path or "").strip().lower()
            if not host:
                continue

            host = host.split("/", 1)[0].rstrip(".")
            if not host or any(ch.isspace() for ch in host):
                continue

            if host in seen:
                continue
            seen.add(host)
            normalized_domains.append(host)

        if len(normalized_domains) > 100:
            raise ValueError(
                f"OpenAI web_search filters.{label} supports at most 100 domains."
            )

        return normalized_domains

    @classmethod
    def _normalize_allowed_domains(cls, raw_domains: Any) -> list[str]:
        return cls._normalize_domain_filters(raw_domains, label="allowed_domains")

    def _resolve_effective_reasoning_effort(self, processor_config: dict[str, Any]) -> str:
        reasoning_config = processor_config.get("reasoning")
        if not isinstance(reasoning_config, dict):
            reasoning_config = {}

        reasoning_toggle: bool | None = None
        if isinstance(reasoning_config.get("enabled"), bool):
            reasoning_toggle = reasoning_config.get("enabled")
        elif isinstance(reasoning_config.get("show_reasoning"), bool):
            reasoning_toggle = reasoning_config.get("show_reasoning")
        elif isinstance(processor_config.get("show_reasoning"), bool):
            reasoning_toggle = processor_config.get("show_reasoning")

        raw_effort = reasoning_config.get("effort")
        if raw_effort is None:
            raw_effort = processor_config.get("reasoning_effort")

        model = str(self.model or "")
        if reasoning_toggle is False:
            if OpenAICompatibility.supports_none_effort(model):
                return "none"
            if OpenAICompatibility.is_gpt5_minimal_model(model):
                return "minimal"
            return "low"

        if raw_effort is None:
            return (
                "none"
                if OpenAICompatibility.defaults_to_none_effort(model)
                else "medium"
            )

        effort = str(raw_effort).strip().lower()
        if effort == "minimal":
            if OpenAICompatibility.is_gpt5_minimal_model(model):
                return "minimal"
            if OpenAICompatibility.supports_none_effort(model):
                return "none"
            return "low"
        return effort

    @staticmethod
    def _normalize_string_list(raw_values: Any) -> list[str]:
        if isinstance(raw_values, str):
            values = [raw_values]
        elif isinstance(raw_values, list):
            values = raw_values
        else:
            return []

        normalized: list[str] = []
        seen: set[str] = set()
        for raw_value in values:
            if not isinstance(raw_value, str):
                continue
            value = raw_value.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            normalized.append(value)
        return normalized

    def _normalize_file_search_ranking_options(
        self, raw_options: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_options, dict):
            return None

        normalized: dict[str, Any] = {}
        ranker = raw_options.get("ranker")
        if isinstance(ranker, str) and ranker.strip():
            normalized["ranker"] = ranker.strip()

        score_threshold = raw_options.get("score_threshold")
        if isinstance(score_threshold, (int, float)) and not isinstance(
            score_threshold, bool
        ):
            normalized["score_threshold"] = float(score_threshold)

        hybrid_search = raw_options.get("hybrid_search")
        if isinstance(hybrid_search, dict):
            normalized_hybrid_search: dict[str, float] = {}
            for key in ("embedding_weight", "text_weight"):
                value = hybrid_search.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    normalized_hybrid_search[key] = float(value)
            if normalized_hybrid_search:
                normalized["hybrid_search"] = normalized_hybrid_search

        return normalized or None

    def _normalize_file_search_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        normalized: dict[str, Any] = {"type": "file_search"}

        vector_store_ids = self._normalize_string_list(
            raw_config.get("vector_store_ids")
            if raw_config.get("vector_store_ids") is not None
            else raw_config.get("vector_store_id")
        )
        if vector_store_ids:
            normalized["vector_store_ids"] = vector_store_ids

        max_num_results = self._normalize_positive_int(
            raw_config.get("max_num_results")
        )
        if max_num_results is not None:
            normalized["max_num_results"] = min(max_num_results, 50)

        filters = raw_config.get("filters")
        if isinstance(filters, dict) and filters:
            normalized["filters"] = clone_json_value(filters)

        ranking_options = self._normalize_file_search_ranking_options(
            raw_config.get("ranking_options")
        )
        if ranking_options:
            normalized["ranking_options"] = ranking_options

        return normalized

    def _normalize_tool_search_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        normalized: dict[str, Any] = {"type": "tool_search"}

        execution = raw_config.get("execution")
        if isinstance(execution, str) and execution.strip():
            normalized_execution = execution.strip().lower()
            if normalized_execution in {"server", "client"}:
                normalized["execution"] = normalized_execution

        for key, value in raw_config.items():
            if key in {"type", "enabled", "execution"}:
                continue
            if isinstance(value, str):
                trimmed = value.strip()
                if trimmed:
                    normalized[key] = trimmed
            elif isinstance(value, (bool, int, float)):
                normalized[key] = value
            elif isinstance(value, (dict, list)) and value:
                normalized[key] = clone_json_value(value)

        return normalized

    def _normalize_namespace_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        name = raw_config.get("name")
        normalized_name = (
            name.strip() if isinstance(name, str) and name.strip() else None
        )
        if not normalized_name:
            return None

        raw_tools = raw_config.get("tools")
        if not isinstance(raw_tools, list):
            return None

        normalized_tools: list[dict[str, Any]] = []
        for raw_tool in raw_tools:
            normalized_tool = self._convert_utcp_to_native(raw_tool)
            if isinstance(normalized_tool, dict):
                normalized_tools.append(normalized_tool)
        if not normalized_tools:
            return None

        normalized: dict[str, Any] = {
            "type": "namespace",
            "name": normalized_name,
            "tools": normalized_tools,
        }

        description = raw_config.get("description")
        if isinstance(description, str) and description.strip():
            normalized["description"] = description.strip()

        defer_loading = raw_config.get("defer_loading")
        if isinstance(defer_loading, bool):
            normalized["defer_loading"] = defer_loading

        return normalized

    def _normalize_mcp_tool_filter(
        self, raw_filter: Any
    ) -> list[str] | dict[str, Any] | None:
        if isinstance(raw_filter, (str, list)):
            tool_names = self._normalize_string_list(raw_filter)
            return tool_names or None

        if not isinstance(raw_filter, dict):
            return None

        normalized: dict[str, Any] = {}
        read_only = raw_filter.get("read_only")
        if isinstance(read_only, bool):
            normalized["read_only"] = read_only

        tool_names = self._normalize_string_list(raw_filter.get("tool_names"))
        if tool_names:
            normalized["tool_names"] = tool_names

        return normalized or None

    def _normalize_mcp_require_approval(
        self, raw_value: Any
    ) -> str | dict[str, Any] | None:
        if isinstance(raw_value, str):
            normalized = raw_value.strip().lower()
            if normalized in {"always", "never"}:
                return normalized
            return None

        if not isinstance(raw_value, dict):
            return None

        normalized: dict[str, Any] = {}
        for mode in ("always", "never"):
            filter_value = self._normalize_mcp_tool_filter(raw_value.get(mode))
            if filter_value:
                normalized[mode] = filter_value

        return normalized or None

    @staticmethod
    def _deep_research_mcp_approval_is_supported(require_approval: Any) -> bool:
        if require_approval == "never":
            return True
        if isinstance(require_approval, dict):
            return {key for key in require_approval if isinstance(key, str)} == {
                "never"
            }
        return False

    @staticmethod
    def _normalize_mcp_headers(raw_headers: Any) -> dict[str, str] | None:
        if not isinstance(raw_headers, dict):
            return None

        normalized: dict[str, str] = {}
        for key, value in raw_headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            normalized_key = key.strip()
            normalized_value = value.strip()
            if not normalized_key or not normalized_value:
                continue
            normalized[normalized_key] = normalized_value

        return normalized or None

    def _normalize_shell_skill_entry(self, raw_skill: Any) -> dict[str, Any] | None:
        if not isinstance(raw_skill, dict):
            return None

        normalized: dict[str, Any] = {}
        for key, value in raw_skill.items():
            if isinstance(value, str):
                trimmed = value.strip()
                if trimmed:
                    normalized[key] = trimmed
            elif isinstance(value, bool):
                normalized[key] = value
            elif isinstance(value, int):
                normalized[key] = value
            elif isinstance(value, dict):
                nested = {}
                for nested_key, nested_value in value.items():
                    if (
                        isinstance(nested_key, str)
                        and isinstance(nested_value, str)
                        and nested_value.strip()
                    ):
                        nested[nested_key] = nested_value.strip()
                if nested:
                    normalized[key] = nested

        if not normalized:
            return None

        skill_type = normalized.get("type")
        if skill_type == "skill_reference" and not normalized.get("skill_id"):
            return None

        if (
            skill_type != "skill_reference"
            and normalized.get("path")
            and normalized.get("name")
        ):
            return normalized

        if skill_type == "skill_reference":
            return normalized

        # Inline/local skill shape may evolve. Keep normalized dict if it has at least one
        # of the identifying fields rather than hard-failing on doc/SDK skew.
        if any(
            normalized.get(key) for key in ("name", "path", "description", "contents")
        ):
            return normalized

        return None

    def _normalize_shell_domain_secret(self, raw_secret: Any) -> dict[str, str] | None:
        if not isinstance(raw_secret, dict):
            return None

        normalized_domain_list = self._normalize_allowed_domains(
            raw_secret.get("domain")
        )
        normalized_domain = (
            normalized_domain_list[0] if normalized_domain_list else None
        )
        name = raw_secret.get("name")
        value = raw_secret.get("value")
        normalized_name = (
            name.strip() if isinstance(name, str) and name.strip() else None
        )
        normalized_value = (
            value.strip() if isinstance(value, str) and value.strip() else None
        )

        if not normalized_domain or not normalized_name or not normalized_value:
            return None

        return {
            "domain": normalized_domain,
            "name": normalized_name,
            "value": normalized_value,
        }

    def _normalize_shell_network_policy(self, raw_policy: Any) -> dict[str, Any] | None:
        if not isinstance(raw_policy, dict):
            return None

        policy_type = raw_policy.get("type")
        normalized_type = (
            policy_type.strip()
            if isinstance(policy_type, str) and policy_type.strip()
            else None
        )
        if not normalized_type:
            return None

        normalized: dict[str, Any] = {"type": normalized_type}
        allowed_domains = self._normalize_allowed_domains(
            raw_policy.get("allowed_domains")
        )
        if allowed_domains:
            normalized["allowed_domains"] = allowed_domains
        elif normalized_type == "allowlist":
            return None

        raw_domain_secrets = raw_policy.get("domain_secrets")
        if isinstance(raw_domain_secrets, list):
            normalized_domain_secrets: list[dict[str, str]] = []
            for raw_secret in raw_domain_secrets:
                normalized_secret = self._normalize_shell_domain_secret(raw_secret)
                if not normalized_secret:
                    continue
                if (
                    allowed_domains
                    and normalized_secret["domain"] not in allowed_domains
                ):
                    continue
                normalized_domain_secrets.append(normalized_secret)
            if normalized_domain_secrets:
                normalized["domain_secrets"] = normalized_domain_secrets

        return normalized

    @staticmethod
    def _normalize_positive_int(raw_value: Any) -> int | None:
        if isinstance(raw_value, bool):
            return None
        if isinstance(raw_value, int) and raw_value > 0:
            return raw_value
        return None

    @staticmethod
    def _normalize_int_in_range(
        raw_value: Any, *, minimum: int, maximum: int
    ) -> int | None:
        if isinstance(raw_value, bool):
            return None
        if isinstance(raw_value, int) and minimum <= raw_value <= maximum:
            return raw_value
        return None

    @staticmethod
    def _normalize_string_choice(
        raw_value: Any, allowed_values: set[str]
    ) -> str | None:
        if not isinstance(raw_value, str):
            return None
        normalized = raw_value.strip().lower()
        if normalized in allowed_values:
            return normalized
        return None

    def _resolve_computer_tool_type(self, raw_config: dict[str, Any]) -> str:
        explicit_type = raw_config.get("type")
        if explicit_type in {"computer", "computer_use_preview"}:
            return explicit_type

        model = str(getattr(self, "model", "") or "").strip().lower()
        if model == "computer-use-preview":
            return "computer_use_preview"
        return "computer"

    def _normalize_computer_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        tool_type = self._resolve_computer_tool_type(raw_config)
        normalized: dict[str, Any] = {"type": tool_type}

        # The GA Responses `computer` tool accepts only its discriminator.
        # Display dimensions and environment belong to the legacy preview tool.
        if tool_type == "computer":
            return normalized

        display_width = self._normalize_positive_int(raw_config.get("display_width"))
        if (
            display_width is None
            and raw_config.get("default_browser_viewport", True) is not False
        ):
            display_width = 1024
        if display_width is not None:
            normalized["display_width"] = display_width

        display_height = self._normalize_positive_int(raw_config.get("display_height"))
        if (
            display_height is None
            and raw_config.get("default_browser_viewport", True) is not False
        ):
            display_height = 768
        if display_height is not None:
            normalized["display_height"] = display_height

        environment = raw_config.get("environment")
        if isinstance(environment, str) and environment.strip():
            normalized["environment"] = environment.strip()
        elif raw_config.get("default_browser_viewport", True) is not False:
            normalized["environment"] = "browser"

        return normalized

    def _normalize_code_interpreter_container(
        self, raw_container: Any
    ) -> str | dict[str, Any] | None:
        if isinstance(raw_container, str):
            normalized_container = raw_container.strip()
            if not normalized_container:
                return None
            if normalized_container.lower() == "auto":
                return {"type": "auto"}
            return normalized_container

        if not isinstance(raw_container, dict):
            return None

        container_type = raw_container.get("type")
        normalized_type = (
            container_type.strip().lower()
            if isinstance(container_type, str) and container_type.strip()
            else "auto"
        )
        if normalized_type != "auto":
            return None

        normalized: dict[str, Any] = {"type": "auto"}
        file_ids = self._normalize_string_list(raw_container.get("file_ids"))
        if file_ids:
            normalized["file_ids"] = file_ids

        memory_limit = raw_container.get("memory_limit")
        if isinstance(memory_limit, str):
            normalized_memory_limit = memory_limit.strip().lower()
            if normalized_memory_limit in {"1g", "4g", "16g", "64g"}:
                normalized["memory_limit"] = normalized_memory_limit

        return normalized

    def _normalize_code_interpreter_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        container = self._normalize_code_interpreter_container(
            raw_config.get("container")
        )
        if not container:
            # OpenAI Code Interpreter supports auto containers. When a user toggles the
            # hosted tool on without advanced config, send the minimal official auto
            # container instead of producing a hollow enabled-but-removed tool.
            container = {"type": "auto"}

        normalized: dict[str, Any] = {
            "type": "code_interpreter",
            "container": container,
        }

        allowed_callers = self._normalize_allowed_callers(
            raw_config.get("allowed_callers")
        )
        if allowed_callers:
            normalized["allowed_callers"] = allowed_callers

        return normalized

    def _resolve_grouped_tool_config(
        self,
        processor_config: dict[str, Any],
        *,
        grouped_key: str,
        enable_key: str | None = None,
        legacy_object_keys: tuple[str, ...] = (),
        legacy_field_map: dict[str, str] | None = None,
        bare_keys: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        raw_grouped = processor_config.get(grouped_key)
        grouped_config = raw_grouped if isinstance(raw_grouped, dict) else {}

        normalized: dict[str, Any] = {}

        for legacy_object_key in legacy_object_keys:
            legacy_object = processor_config.get(legacy_object_key)
            if isinstance(legacy_object, dict):
                normalized.update(legacy_object)

        if legacy_field_map:
            for source_key, target_key in legacy_field_map.items():
                if source_key in processor_config:
                    normalized[target_key] = processor_config.get(source_key)

        for bare_key in bare_keys:
            if bare_key in processor_config:
                normalized[bare_key] = processor_config.get(bare_key)

        normalized.update(grouped_config)

        enabled = coerce_optional_bool_flag(grouped_config.get("enabled"))
        if enabled is None and enable_key:
            enabled = coerce_optional_bool_flag(processor_config.get(enable_key))
        if enabled is None:
            enabled = bool(normalized)
        normalized["enabled"] = enabled
        return normalized

    def _build_code_interpreter_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        code_interpreter_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="code_interpreter",
            enable_key="use_code_interpreter",
            legacy_object_keys=("code_interpreter_config",),
            legacy_field_map={"code_interpreter_container": "container"},
        )
        if code_interpreter_config.get("enabled") is not True:
            return None

        merged = {
            key: value
            for key, value in code_interpreter_config.items()
            if key != "enabled"
        }

        normalized = self._normalize_code_interpreter_tool_definition(merged)
        if not normalized:
            logger.warning(
                "[OpenAI] code_interpreter enabled but container configuration is invalid"
            )
            return None

        return normalized

    def _build_computer_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        computer_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="computer",
            enable_key="use_computer",
            legacy_object_keys=("computer_config",),
        )
        if computer_config.get("enabled") is not True:
            return None

        merged = {
            key: value for key, value in computer_config.items() if key != "enabled"
        }
        resolved_type = self._resolve_computer_tool_type(merged)
        if (
            resolved_type == "computer_use_preview"
            and str(getattr(self, "model", "") or "").strip().lower()
            != "computer-use-preview"
        ):
            logger.warning(
                "[OpenAI] computer_use_preview 도구 제거: 공식 computer use는 model=computer-use-preview에서만 지원됩니다. "
                "GA 모델에는 type='computer'를 사용하세요."
            )
            return None

        return self._normalize_computer_tool_definition(merged)

    def _normalize_shell_environment(
        self, raw_environment: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_environment, dict):
            return None

        env_type = raw_environment.get("type")
        normalized_type = (
            env_type.strip() if isinstance(env_type, str) and env_type.strip() else None
        )
        if not normalized_type:
            return None

        normalized: dict[str, Any] = {"type": normalized_type}
        skills = raw_environment.get("skills")
        if isinstance(skills, list):
            normalized_skills = []
            for raw_skill in skills:
                normalized_skill = self._normalize_shell_skill_entry(raw_skill)
                if normalized_skill:
                    normalized_skills.append(normalized_skill)
            if normalized_skills:
                normalized["skills"] = normalized_skills

        for optional_key in ("cwd", "workdir"):
            optional_value = raw_environment.get(optional_key)
            if isinstance(optional_value, str) and optional_value.strip():
                normalized[optional_key] = optional_value.strip()

        container_id = raw_environment.get("container_id")
        if isinstance(container_id, str) and container_id.strip():
            normalized["container_id"] = container_id.strip()

        network_policy = self._normalize_shell_network_policy(
            raw_environment.get("network_policy")
        )
        if network_policy:
            normalized["network_policy"] = network_policy

        return normalized

    def _normalize_shell_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        normalized: dict[str, Any] = {"type": "shell"}
        environment = self._normalize_shell_environment(raw_config.get("environment"))
        if environment:
            normalized["environment"] = environment

        allowed_callers = self._normalize_allowed_callers(
            raw_config.get("allowed_callers")
        )
        if allowed_callers:
            normalized["allowed_callers"] = allowed_callers

        return normalized

    def _build_shell_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        shell_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="shell",
            enable_key="use_shell",
            legacy_object_keys=("shell_config",),
        )
        if shell_config.get("enabled") is not True:
            return None

        merged = {key: value for key, value in shell_config.items() if key != "enabled"}

        return self._normalize_shell_tool_definition(merged) or {"type": "shell"}

    def _normalize_mcp_tool_definition(self, raw_config: Any) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        server_url = raw_config.get("server_url")
        connector_id = raw_config.get("connector_id")
        server_description = raw_config.get("server_description")
        authorization = raw_config.get("authorization")

        normalized_server_url = (
            server_url.strip()
            if isinstance(server_url, str) and server_url.strip()
            else None
        )
        normalized_connector_id = (
            connector_id.strip()
            if isinstance(connector_id, str) and connector_id.strip()
            else None
        )
        normalized_server_description = (
            server_description.strip()
            if isinstance(server_description, str) and server_description.strip()
            else None
        )
        normalized_authorization = (
            authorization.strip()
            if isinstance(authorization, str) and authorization.strip()
            else None
        )

        server_label = raw_config.get("server_label")
        normalized_server_label = (
            server_label.strip()
            if isinstance(server_label, str) and server_label.strip()
            else None
        )
        if not normalized_server_label and normalized_connector_id:
            normalized_server_label = normalized_connector_id
        if not normalized_server_label and normalized_server_url:
            parsed = urlparse(normalized_server_url)
            host = (parsed.netloc or parsed.path or "").strip().rstrip("/")
            if host:
                normalized_server_label = host

        normalized: dict[str, Any] = {"type": "mcp"}
        if normalized_server_label:
            normalized["server_label"] = normalized_server_label
        if normalized_server_description:
            normalized["server_description"] = normalized_server_description
        if normalized_server_url:
            normalized["server_url"] = normalized_server_url
        if normalized_connector_id:
            normalized["connector_id"] = normalized_connector_id
        if normalized_authorization:
            normalized["authorization"] = normalized_authorization

        allowed_tools = self._normalize_mcp_tool_filter(raw_config.get("allowed_tools"))
        if allowed_tools:
            normalized["allowed_tools"] = allowed_tools

        require_approval = self._normalize_mcp_require_approval(
            raw_config.get("require_approval")
        )
        if require_approval:
            normalized["require_approval"] = require_approval

        headers = self._normalize_mcp_headers(raw_config.get("headers"))
        if headers:
            normalized["headers"] = headers

        defer_loading = raw_config.get("defer_loading")
        if isinstance(defer_loading, bool):
            normalized["defer_loading"] = defer_loading

        allowed_callers = self._normalize_allowed_callers(
            raw_config.get("allowed_callers")
        )
        if allowed_callers:
            normalized["allowed_callers"] = allowed_callers

        return normalized

    def _build_mcp_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        mcp_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="mcp",
            enable_key="use_mcp",
            legacy_object_keys=("mcp_config",),
        )
        if mcp_config.get("enabled") is not True:
            return None

        merged = {key: value for key, value in mcp_config.items() if key != "enabled"}
        normalized = self._normalize_mcp_tool_definition(merged)
        if not normalized:
            logger.warning("[OpenAI] mcp enabled but configuration is invalid")
            return None

        has_server_url = bool(normalized.get("server_url"))
        has_connector_id = bool(normalized.get("connector_id"))
        if not (has_server_url or has_connector_id):
            logger.warning(
                "[OpenAI] mcp enabled but server_url or connector_id is required; skipping native mcp tool"
            )
            return None
        if has_connector_id and not normalized.get("authorization"):
            logger.warning(
                "[OpenAI] mcp connector enabled but authorization is required; skipping native mcp tool"
            )
            return None

        return normalized

    def _build_web_search_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        web_search_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="web_search",
            enable_key="use_web_search",
            legacy_field_map={
                "web_search_context_size": "search_context_size",
                "web_search_user_location": "user_location",
                "web_search_filters": "filters",
                "web_search_allowed_domains": "allowed_domains",
                "web_search_blocked_domains": "blocked_domains",
                "web_search_external_web_access": "external_web_access",
            },
        )
        if web_search_config.get("enabled") is not True:
            return None

        model_lower = str(self.model or "").strip().lower()
        if model_lower.startswith("gpt-4.1-nano"):
            raise ValueError("OpenAI web_search is not supported for gpt-4.1-nano.")
        if (
            OpenAICompatibility.is_gpt5_minimal_model(self.model)
            and self._resolve_effective_reasoning_effort(processor_config) == "minimal"
        ):
            raise ValueError(
                "OpenAI web_search is not supported for GPT-5 with minimal reasoning."
            )

        web_search_tool: dict[str, Any] = {"type": "web_search"}

        search_context_size = web_search_config.get("search_context_size", "low")
        if search_context_size in ["low", "medium", "high"]:
            web_search_tool["search_context_size"] = search_context_size

        user_location = web_search_config.get("user_location")
        if isinstance(user_location, dict) and user_location:
            if OpenAICompatibility.is_deep_research_model(self.model):
                raise ValueError(
                    "OpenAI web_search user_location is not supported for deep research models."
                )
            web_search_tool["user_location"] = user_location

        external_web_access = coerce_optional_bool_flag(web_search_config.get("external_web_access"))
        if external_web_access is not None:
            web_search_tool["external_web_access"] = external_web_access

        raw_filters = web_search_config.get("filters")
        filters = raw_filters if isinstance(raw_filters, dict) else {}
        allowed_domains = self._normalize_domain_filters(
            filters.get("allowed_domains", web_search_config.get("allowed_domains")),
            label="allowed_domains",
        )
        blocked_domains = self._normalize_domain_filters(
            filters.get("blocked_domains", web_search_config.get("blocked_domains")),
            label="blocked_domains",
        )
        if allowed_domains and blocked_domains:
            raise ValueError(
                "OpenAI web_search filters.allowed_domains and filters.blocked_domains cannot both be set."
            )
        if allowed_domains:
            web_search_tool["filters"] = {"allowed_domains": allowed_domains}
        if blocked_domains:
            web_search_tool["filters"] = {"blocked_domains": blocked_domains}

        return web_search_tool

    def _build_file_search_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        file_search_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="file_search",
            enable_key="use_file_search",
            legacy_field_map={
                "file_search_vector_store_ids": "vector_store_ids",
                "file_search_vector_store_id": "vector_store_id",
                "file_search_max_results": "max_num_results",
                "file_search_filters": "filters",
                "file_search_ranking_options": "ranking_options",
            },
            bare_keys=(
                "vector_store_ids",
                "vector_store_id",
                "max_num_results",
                "filters",
                "ranking_options",
            ),
        )
        if file_search_config.get("enabled") is not True:
            return None

        merged = {
            key: value for key, value in file_search_config.items() if key != "enabled"
        }

        normalized = self._normalize_file_search_tool_definition(merged)
        if not normalized or not normalized.get("vector_store_ids"):
            logger.warning("[OpenAI] file_search enabled but vector_store_ids is empty")
            return None

        return normalized

    def _build_tool_search_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        tool_search_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="tool_search",
            enable_key="use_tool_search",
            legacy_object_keys=("tool_search_config",),
        )
        if tool_search_config.get("enabled") is not True:
            return None

        merged = {
            key: value for key, value in tool_search_config.items() if key != "enabled"
        }

        return self._normalize_tool_search_tool_definition(merged)

    def _build_apply_patch_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        apply_patch_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="apply_patch",
            enable_key="use_apply_patch",
        )
        if apply_patch_config.get("enabled") is not True:
            return None

        normalized: dict[str, Any] = {"type": "apply_patch"}
        allowed_callers = self._normalize_allowed_callers(
            apply_patch_config.get("allowed_callers")
        )
        if allowed_callers:
            normalized["allowed_callers"] = allowed_callers
        return normalized

    def _build_programmatic_tool_calling_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        """GPT-5.6 Programmatic Tool Calling built-in tool.

        eligible tool opt-in은 각 function/custom tool의 allowed_callers가 담당하고,
        이 built-in tool 자체는 enablement 이외의 provider-level 파라미터가 없다.
        """
        programmatic_config = self._resolve_grouped_tool_config(
            processor_config,
            grouped_key="programmatic_tool_calling",
            enable_key="use_programmatic_tool_calling",
        )
        if programmatic_config.get("enabled") is not True:
            return None

        return {"type": "programmatic_tool_calling"}

    @staticmethod
    def _normalize_image_generation_size(
        raw_size: Any, *, image_model: str, output_format: str | None = None
    ) -> str | None:
        if not isinstance(raw_size, str):
            return None

        size = raw_size.strip().lower()
        legacy_sizes = {"auto", "1024x1024", "1024x1536", "1536x1024"}
        if size in legacy_sizes:
            return size

        # Requested model IDs do not select a different wire-size dialect.
        # In particular 2.5/2.6/custom IDs must not lose valid portrait sizes.
        if re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", size) is None:
            return None
        raw_width, separator, raw_height = size.partition("x")
        if separator != "x":
            return None
        try:
            width = int(raw_width)
            height = int(raw_height)
        except ValueError:
            return None

        if width <= 0 or height <= 0:
            return None
        if width % 16 != 0 or height % 16 != 0:
            return None
        if output_format == "gif":
            # Per-frame and total pixel budgets are provider-owned, not the
            # legacy static GPT Image 2 budget below.
            return f"{width}x{height}"
        if max(width, height) > 3840:
            return None
        if max(width, height) / min(width, height) > 3:
            return None

        pixel_count = width * height
        if pixel_count < 655_360 or pixel_count > 8_294_400:
            return None

        return f"{width}x{height}"

    def _normalize_image_generation_tool_definition(
        self, raw_config: Any
    ) -> dict[str, Any] | None:
        if not isinstance(raw_config, dict):
            return None

        normalized: dict[str, Any] = {"type": "image_generation"}

        raw_model = raw_config.get("model")
        image_model = raw_model.strip().lower() if isinstance(raw_model, str) else ""
        if isinstance(raw_model, str) and raw_model.strip():
            normalized["model"] = raw_model.strip()

        for key, allowed_values in (
            ("quality", {"auto", "low", "medium", "high", "xhigh", "max"}),
            ("action", {"auto", "generate", "edit"}),
            ("moderation", {"auto", "low"}),
        ):
            normalized_value = self._normalize_string_choice(
                raw_config.get(key), allowed_values
            )
            if normalized_value:
                normalized[key] = normalized_value

        # Explicit image planning effort overrides outer reasoning.effort upstream.
        # Omission must remain omission; invalid explicit values must not disappear.
        if "complexity" in raw_config:
            complexity = raw_config["complexity"]
            if not isinstance(complexity, str) or complexity not in {"low", "medium", "high"}:
                raise ValueError("image_generation.complexity must be one of low, medium, high")
            normalized["complexity"] = complexity

        if "action" not in normalized:
            normalized["action"] = "auto"

        size = self._normalize_image_generation_size(
            raw_config.get("size"), image_model=image_model,
            output_format=raw_config.get("output_format") or raw_config.get("format"),
        )
        if "size" in raw_config and size is None:
            raise ValueError("image_generation.size is malformed or cannot be serialized by this transport")
        if size:
            normalized["size"] = size

        background_allowed_values = (
            {"auto", "opaque"}
            if image_model in {"", "gpt-image-2"}
            else {
                "auto",
                "transparent",
                "opaque",
            }
        )
        background = self._normalize_string_choice(
            raw_config.get("background"), background_allowed_values
        )
        if background:
            normalized["background"] = background

        if image_model and image_model != "gpt-image-2":
            input_fidelity = self._normalize_string_choice(
                raw_config.get("input_fidelity"), {"low", "high"}
            )
            if input_fidelity:
                normalized["input_fidelity"] = input_fidelity

        raw_output_format = raw_config.get("output_format")
        if raw_output_format is None:
            raw_output_format = raw_config.get("format")
        output_format = self._normalize_string_choice(
            raw_output_format, {"png", "jpeg", "webp", "gif"}
        )
        if ("output_format" in raw_config or "format" in raw_config) and output_format is None:
            raise ValueError("image_generation.output_format must be png, jpeg, webp or gif; SVG is not implemented by this hosted transport")
        if output_format:
            normalized["output_format"] = output_format

        for key, minimum, maximum in (("frame_count", 2, 16), ("frame_duration_ms", 20, 2000)):
            if key in raw_config:
                value = raw_config[key]
                if output_format != "gif" or type(value) is not int or not minimum <= value <= maximum:
                    raise ValueError(f"image_generation.{key} requires GIF and an integer {minimum}..{maximum}")
                normalized[key] = value  # Provider owns 10ms duration rounding.
        if output_format == "gif":
            for key in ("output_compression", "compression", "partial_images", "stream", "input_image_mask", "mask"):
                if key in raw_config:
                    raise ValueError(f"image_generation.{key} is incompatible with GIF output")
            if "size" in raw_config and size is None:
                raise ValueError("image_generation GIF size must be auto or positive 16px-multiple WIDTHxHEIGHT")

        raw_output_compression = raw_config.get("output_compression")
        if raw_output_compression is None:
            raw_output_compression = raw_config.get("compression")
        output_compression = self._normalize_int_in_range(
            raw_output_compression,
            minimum=0,
            maximum=100,
        )
        if raw_output_compression is not None:
            if output_format not in {"jpeg", "webp"}:
                raise ValueError("image_generation.output_compression requires jpeg or webp output")
            if output_compression is None:
                raise ValueError("image_generation.output_compression must be an integer 0..100")
            normalized["output_compression"] = output_compression

        partial_images = self._normalize_int_in_range(
            raw_config.get("partial_images"), minimum=0, maximum=3
        )
        if partial_images is not None:
            normalized["partial_images"] = partial_images

        input_image_mask = raw_config.get("input_image_mask")
        if isinstance(input_image_mask, dict) and input_image_mask:
            normalized["input_image_mask"] = clone_json_value(input_image_mask)

        return normalized

    def _build_image_generation_tool_from_config(
        self, processor_config: dict[str, Any]
    ) -> dict[str, Any] | None:
        raw_image_generation_config = processor_config.get("image_generation")
        grouped_image_generation_config = (
            raw_image_generation_config
            if isinstance(raw_image_generation_config, dict)
            else {}
        )
        legacy_image_generation_config = processor_config.get("image_generation_config")
        legacy_image_generation_config = (
            legacy_image_generation_config
            if isinstance(legacy_image_generation_config, dict)
            else {}
        )

        enabled = coerce_optional_bool_flag(grouped_image_generation_config.get("enabled"))
        if enabled is None:
            enabled = coerce_optional_bool_flag(processor_config.get("use_image_generation"))
        if enabled is None:
            enabled = bool(
                grouped_image_generation_config or legacy_image_generation_config
            )
        if enabled is not True:
            return None

        merged: dict[str, Any] = dict(legacy_image_generation_config)
        if coerce_optional_bool_flag(processor_config.get("use_image_generation")) is True:
            for bare_key in (
                "complexity",
                "quality",
                "size",
                "background",
                "action",
                "format",
                "compression",
                "partial_images",
                "input_fidelity",
                "moderation",
                "input_image_mask",
                "output_format",
                "output_compression",
                "frame_count",
                "frame_duration_ms",
            ):
                if bare_key in processor_config:
                    merged[bare_key] = processor_config.get(bare_key)
            for model_alias in ("image_generation_model", "image_model"):
                if model_alias in processor_config:
                    merged["model"] = processor_config.get(model_alias)
                    break

        for key, value in grouped_image_generation_config.items():
            if key == "enabled":
                continue
            merged[key] = value

        return self._normalize_image_generation_tool_definition(merged) or {
            "type": "image_generation"
        }

    def _build_native_tools_from_config(self) -> list[dict[str, Any]]:
        """
        Config flags에서 Native Tools 빌드

        Native Tools 활성화 방법:
        - web_search.enabled=true → web_search 도구 추가 (Responses API 지원 모델 필요)
        - mcp.enabled=true → remote MCP server / connector 도구 추가
        - tool_search.enabled=true → tool_search 도구 추가 (hosted/client mode)
        - file_search.enabled=true → file_search 도구 추가 (vector_store_ids 필요)
        - computer.enabled=true → computer 도구 추가 (display_width/display_height/environment 필요)
        - apply_patch.enabled=true → apply_patch 도구 추가
        - programmatic_tool_calling.enabled=true → programmatic_tool_calling 도구 추가 (GPT-5.6)
        - shell.enabled=true → shell 도구 추가 (environment/skills/network_policy 선택 가능)
        - image_generation.enabled=true → image_generation 도구 추가
        - code_interpreter.enabled=true → code_interpreter 도구 추가

        Returns:
            List[Dict]: OpenAI native tool 객체들
        """
        native_tools = []

        # Config 플래그 확인 (CRUD에서 flattening됨)
        processor_config = self.config.get("config", self.config)
        if not isinstance(processor_config, dict):
            processor_config = {}

        # Web Search (OpenAI Responses API native tool)
        web_search_tool = self._build_web_search_tool_from_config(processor_config)
        if web_search_tool:
            native_tools.append(web_search_tool)
            logger.info("[OpenAI] Native tool enabled: web_search")

        # MCP / Connectors (OpenAI built-in MCP tool)
        mcp_tool = self._build_mcp_tool_from_config(processor_config)
        if mcp_tool:
            native_tools.append(mcp_tool)
            logger.info("[OpenAI] Native tool enabled: mcp")

        # Tool Search
        tool_search_tool = self._build_tool_search_tool_from_config(processor_config)
        if tool_search_tool:
            native_tools.append(tool_search_tool)
            logger.info("[OpenAI] Native tool enabled: tool_search")

        # File Search
        file_search_tool = self._build_file_search_tool_from_config(processor_config)
        if file_search_tool:
            native_tools.append(file_search_tool)
            logger.info(
                "[OpenAI] Native tool enabled: file_search (stores: %s)",
                file_search_tool.get("vector_store_ids"),
            )

        # Computer Use
        computer_tool = self._build_computer_tool_from_config(processor_config)
        if computer_tool:
            native_tools.append(computer_tool)
            logger.info("[OpenAI] Native tool enabled: computer")

        # Image Generation
        image_generation_tool = self._build_image_generation_tool_from_config(
            processor_config
        )
        if image_generation_tool:
            native_tools.append(image_generation_tool)
            logger.info("[OpenAI] Native tool enabled: image_generation")

        # Shell
        shell_tool = self._build_shell_tool_from_config(processor_config)
        if shell_tool:
            native_tools.append(shell_tool)
            logger.info("[OpenAI] Native tool enabled: shell")

        # Apply Patch
        apply_patch_tool = self._build_apply_patch_tool_from_config(processor_config)
        if apply_patch_tool:
            native_tools.append(apply_patch_tool)
            logger.info("[OpenAI] Native tool enabled: apply_patch")

        # Programmatic Tool Calling (GPT-5.6)
        programmatic_tool_calling_tool = self._build_programmatic_tool_calling_tool_from_config(
            processor_config
        )
        if programmatic_tool_calling_tool:
            native_tools.append(programmatic_tool_calling_tool)
            logger.info("[OpenAI] Native tool enabled: programmatic_tool_calling")

        # Code Interpreter
        code_interpreter_tool = self._build_code_interpreter_tool_from_config(
            processor_config
        )
        if code_interpreter_tool:
            native_tools.append(code_interpreter_tool)
            logger.info("[OpenAI] Native tool enabled: code_interpreter")

        if native_tools:
            logger.info(
                f"[OpenAI] Built {len(native_tools)} native tools from config flags"
            )

        # Subagent worker turns: the immutable capability predicate is applied
        # to the *compiled* native tools (canonical identities), after every
        # config resolver above.
        from kait_os_main.core.agents.worker_adapter import filter_worker_native_tools

        return filter_worker_native_tools(self.config, native_tools)

    @staticmethod
    def _schema_declares_nullable(schema: Mapping[str, Any]) -> bool:
        schema_type = schema.get("type")
        if schema_type == "null":
            return True
        if isinstance(schema_type, list) and any(item == "null" for item in schema_type):
            return True
        for keyword in ("anyOf", "oneOf"):
            variants = schema.get(keyword)
            if isinstance(variants, list):
                for variant in variants:
                    if isinstance(variant, Mapping) and variant.get("type") == "null":
                        return True
        return bool(schema.get("nullable") is True)

    @classmethod
    def _schema_property_is_openai_required_compatible(cls, schema: Any) -> bool:
        if not isinstance(schema, Mapping):
            return True
        if cls._schema_declares_nullable(schema):
            return True
        if schema.get("default") is not None:
            return True
        return False

    def _is_strict_compatible_schema(
        self,
        schema: dict[str, Any],
        *,
        property_required: bool = True,
    ) -> bool:
        """Return whether an OpenAI strict-compatible schema can be emitted.

        OpenAI strict function mode requires every object property to appear in
        `required`. Optional tool inputs can still be represented safely when the
        property schema is nullable: the model must emit the key, but may emit
        null. Non-null optional properties with defaults remain non-strict.
        """
        if not isinstance(schema, dict):
            return True

        if not property_required and not self._schema_property_is_openai_required_compatible(schema):
            return False

        if schema.get("if") is not None or schema.get("then") is not None or schema.get("else") is not None:
            return False
        if schema.get("not") is not None:
            return False
        if schema.get("allOf") is not None:
            return False

        schema_type = schema.get("type")
        properties = schema.get("properties")
        if schema_type == "object" or isinstance(properties, dict):
            if isinstance(properties, dict):
                property_keys = set(properties.keys())
                required = schema.get("required", [])
                if not isinstance(required, list):
                    return False
                required_keys = {item for item in required if isinstance(item, str)}
                if not required_keys.issubset(property_keys):
                    return False
                for prop_name, prop_schema in properties.items():
                    child_required = prop_name in required_keys
                    if isinstance(prop_schema, dict):
                        if not child_required and not self._schema_property_is_openai_required_compatible(prop_schema):
                            return False
                        if not self._is_strict_compatible_schema(prop_schema, property_required=True):
                            return False

        if schema_type == "array":
            items = schema.get("items")
            if isinstance(items, dict) and not self._is_strict_compatible_schema(items):
                return False

        for combiner in ("anyOf", "oneOf"):
            variants = schema.get(combiner)
            if isinstance(variants, list):
                for variant in variants:
                    if isinstance(variant, dict) and not self._is_strict_compatible_schema(
                        variant,
                        property_required=property_required,
                    ):
                        return False

        return True

    def _apply_strict_schema_constraints(self, schema: dict[str, Any]) -> None:
        """Apply OpenAI strict object constraints without changing tool semantics."""
        if not isinstance(schema, dict):
            return

        schema_type = schema.get("type")
        properties = schema.get("properties")
        if schema_type == "object" or isinstance(properties, dict):
            if isinstance(properties, dict):
                schema["additionalProperties"] = False
                schema["required"] = list(properties.keys())
                for prop_schema in properties.values():
                    if isinstance(prop_schema, dict):
                        self._apply_strict_schema_constraints(prop_schema)

        if schema_type == "array":
            items = schema.get("items")
            if isinstance(items, dict):
                self._apply_strict_schema_constraints(items)

        for combiner in ("anyOf", "oneOf"):
            variants = schema.get(combiner)
            if isinstance(variants, list):
                for variant in variants:
                    if isinstance(variant, dict):
                        self._apply_strict_schema_constraints(variant)

    def _apply_tool_strict_mode(
        self, *, tool_name: str, payload: dict[str, Any], parameter_key: str
    ) -> bool:
        """가능한 경우에만 strict=true를 적용하고 성공 여부를 반환한다."""
        enabled, strict_source = self._resolve_tools_strict_mode()
        logger.info(
            "[OpenAI] tool strict evaluation tool=%s enabled=%s source=%s parameter_key=%s",
            tool_name,
            enabled,
            strict_source,
            parameter_key,
        )
        if not enabled:
            return False

        params = payload.get(parameter_key)
        if not isinstance(params, dict):
            payload["strict"] = True
            logger.info(
                "[OpenAI] strict mode applied for tool '%s' (no parameter schema dict).",
                tool_name,
            )
            return True

        if not self._is_strict_compatible_schema(params):
            logger.info(
                "[OpenAI] strict mode skipped for tool '%s': optional fields present (schema required set is not full). source=%s",
                tool_name,
                strict_source,
            )
            return False

        payload["strict"] = True
        self._apply_strict_schema_constraints(params)
        logger.info(
            "[OpenAI] strict mode applied for tool '%s'. source=%s",
            tool_name,
            strict_source,
        )
        return True

    @staticmethod
    def _require_openai_tool_name(raw_name: Any, *, tool_type: str) -> str:
        if isinstance(raw_name, str):
            normalized = raw_name.strip()
            if normalized:
                return normalized
        raise ValueError(
            f"OpenAI {tool_type} tool definition requires a non-empty name"
        )

    def _resolve_tools_strict_mode(self) -> tuple[bool, str]:
        explicit = coerce_optional_bool_flag(self.config.get("tools_strict_mode"))
        if explicit is not None:
            return explicit, f"config.tools_strict_mode={explicit}"
        legacy = coerce_optional_bool_flag(self.config.get("strict"))
        if legacy is not None:
            return legacy, f"config.strict={legacy}"
        return False, "default:false"

    def _is_tools_strict_enabled(self) -> bool:
        enabled, _ = self._resolve_tools_strict_mode()
        return enabled

    def bind_tools(self, tools: list[dict[str, Any]]):
        """도구 바인딩"""
        normalized_tools: list[dict[str, Any]] = []
        for tool in tools or []:
            converted = self._convert_utcp_to_native(tool)
            if isinstance(converted, dict):
                normalized_tools.append(converted)
        self.config["tools"] = normalized_tools
        return self

    def _convert_utcp_to_native(self, tool: Any) -> dict[str, Any]:
        """UTCP 도구를 OpenAI Responses-compatible plain dict로 변환한다."""
        if (
            hasattr(tool, "name")
            and hasattr(tool, "description")
            and hasattr(tool, "args_schema")
        ):
            tool_name = self._require_openai_tool_name(
                getattr(tool, "name", None), tool_type="function"
            )
            raw_schema = getattr(tool, "raw_schema", None)
            has_raw_schema = isinstance(raw_schema, dict)
            param_schema = {}
            try:
                if has_raw_schema:
                    param_schema = clone_json_value(raw_schema)
                elif tool.args_schema:
                    param_schema = tool.args_schema.model_json_schema()
                else:
                    param_schema = {"type": "object", "properties": {}}
            except Exception as e:
                logger.error(
                    f"[OpenAI] Failed to generate JSON schema for tool '{tool_name}': {e}"
                )
                param_schema = {"type": "object", "properties": {}}

            return self._build_openai_function_tool(
                tool_name=tool_name,
                description=tool.description,
                parameters=self._sanitize_openai_tool_parameters(
                    param_schema,
                    tool_name=tool_name,
                ),
            )

        # dict 형식 도구 처리
        tool = normalize_openai_tool_definition(tool)
        if isinstance(tool, dict):
            tool_type = tool.get("type")

            if tool_type == "local_shell":
                raise ValueError(
                    "OpenAI legacy local_shell tool is deprecated and not supported by this provider. "
                    "Use the Responses shell tool with environment.type='local' instead."
                )

            # ✅ OpenAI 네이티브 도구 감지 (type 필드만 있고 name/function 필드가 없음)
            native_tool_types = [
                "web_search",
                "tool_search",
                "file_search",
                "code_interpreter",
                "image_generation",
                "mcp",
                "computer",
                "computer_use_preview",
                "apply_patch",
                "shell",  # ✅ GPT-5.1 새 도구
                "programmatic_tool_calling",  # ✅ GPT-5.6 새 도구
                "video_read",  # ✅ GPT-6.3 Astra 비디오 이해 도구
            ]

            if tool_type in native_tool_types:
                # 네이티브 도구는 그대로 반환 (변환 불필요)
                logger.info(
                    f"[OpenAI] Detected native tool: {tool_type}, passing through unchanged"
                )
                return tool

            if tool_type == "namespace":
                namespace_tool = self._normalize_namespace_tool_definition(tool)
                if namespace_tool:
                    logger.info(
                        f"[OpenAI] Detected namespace tool: {namespace_tool.get('name', 'unknown')}"
                    )
                    return namespace_tool
                logger.warning(
                    "[OpenAI] Invalid namespace tool definition detected; passing raw value through"
                )
                return tool

            # ✅ GPT-5.1 Custom tools 지원 (type: "custom")
            if tool_type == "custom":
                custom_name = self._require_openai_tool_name(
                    tool.get("name"), tool_type="custom"
                )
                logger.info(f"[OpenAI] Detected custom tool: {custom_name}")
                custom_tool = {
                    "type": "custom",
                    "name": custom_name,
                    "description": tool.get("description", ""),
                }

                # CFG (Context-Free Grammar) 지원
                if "format" in tool:
                    custom_tool["format"] = tool["format"]
                    logger.debug(
                        f"[OpenAI] Custom tool with format constraint: {tool['format'].get('type')}"
                    )

                if isinstance(tool.get("defer_loading"), bool):
                    custom_tool["defer_loading"] = tool["defer_loading"]

                custom_allowed_callers = self._normalize_allowed_callers(
                    tool.get("allowed_callers")
                )
                if custom_allowed_callers:
                    custom_tool["allowed_callers"] = custom_allowed_callers

                return custom_tool

            # 이미 function 포맷으로 주입된 도구는 parameters를 보존한 채 정규화한다.
            if tool_type == "function":
                raw_function = (
                    tool.get("function")
                    if isinstance(tool.get("function"), dict)
                    else None
                )
                function_name = self._require_openai_tool_name(
                    ((raw_function or {}).get("name") or tool.get("name") or ""),
                    tool_type="function",
                )
                function_description = (
                    (raw_function or {}).get("description")
                    or tool.get("description")
                    or ""
                )

                raw_parameters = (raw_function or {}).get("parameters")
                if not isinstance(raw_parameters, dict):
                    raw_parameters = tool.get("parameters")
                if not isinstance(raw_parameters, dict):
                    raw_parameters = tool.get("inputs")
                if not isinstance(raw_parameters, dict):
                    raw_parameters = {"type": "object", "properties": {}}

                raw_output_schema = (raw_function or {}).get("output_schema")
                if not isinstance(raw_output_schema, dict):
                    raw_output_schema = tool.get("output_schema")

                return self._build_openai_function_tool(
                    tool_name=function_name,
                    description=function_description,
                    parameters=self._sanitize_openai_tool_parameters(
                        raw_parameters,
                        tool_name=function_name or "unknown",
                    ),
                    defer_loading=tool.get("defer_loading"),
                    allowed_callers=tool.get("allowed_callers"),
                    output_schema=raw_output_schema,
                )

            # UTCP 도구 (dict 형식, 일반 function)
            tool_name = self._require_openai_tool_name(
                tool.get("name"), tool_type="function"
            )
            logger.debug(
                f"[OpenAI] Converting UTCP tool '{tool_name}' to function format"
            )
            raw_parameters = tool.get("inputs")
            if not isinstance(raw_parameters, dict):
                raw_parameters = tool.get("parameters")
            if not isinstance(raw_parameters, dict):
                raw_parameters = {"type": "object", "properties": {}}

            return self._build_openai_function_tool(
                tool_name=tool_name,
                description=tool.get("description", ""),
                parameters=self._sanitize_openai_tool_parameters(
                    raw_parameters,
                    tool_name=tool_name or "unknown",
                ),
                defer_loading=tool.get("defer_loading"),
                allowed_callers=tool.get("allowed_callers"),
                output_schema=tool.get("output_schema"),
            )

        # 알 수 없는 형식
        logger.error(f"Unknown tool format: {type(tool)}")
        return tool
