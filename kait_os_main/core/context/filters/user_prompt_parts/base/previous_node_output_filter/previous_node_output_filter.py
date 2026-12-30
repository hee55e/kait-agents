"""
Previous Node Output Filter - Graph 파이프라인용 직전 입력/출력 필터

핵심 원칙:
- 로그 파싱보다 pipeline_state.current_input / previous_output를 우선 사용
- 필요 시 템플릿 표현식(${...})과 :multimodal을 통해 User Prompt를 정교하게 구성
"""

from __future__ import annotations

import json
import re
from typing import Any

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from kait_os_main.schemas.context import ContextPart
from kait_os_main.schemas.context_keys import NODE_OUTPUTS, PIPELINE_STATE_RUN_CACHE

from kait_os_main.core.context.filters.base import BaseContextFilter

_TEXT_TYPE = ContentPartType.TEXT.value
_DEFAULT_SOURCE_MODE = "current_input_then_previous_output"
_SOURCE_MODES = {
    "current_input_then_previous_output",
    "previous_output_then_current_input",
    "current_input_only",
    "previous_output_only",
}
_ASSET_URL_PATTERN = re.compile(
    r"/api/v1/assets/[a-f0-9\-]+|/api/v1/(?:image|video)-search/assets/[a-f0-9\-]+"
)


class PreviousNodeOutputFilter(BaseContextFilter):
    """직전 단계 입력/출력을 user_prompt 파트로 주입하는 필터."""
    filter_type = "previous_node_output"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """
        pipeline_state.current_input / previous_output 기반으로 user_prompt를 구성한다.

        NOTE:
        - Filter activation은 perception_pipeline 포함 여부로 제어됨.
        - source_mode와 user_prompt 설정으로 동작을 세밀 조정할 수 있음.
        """
        if not pipeline_state:
            return []

        config = self._get_filter_config(processor)
        if not self._is_enabled(config):
            return []

        source_mode = self._get_source_mode(config)
        source_value, resolved_from = self._resolve_source_value(
            pipeline_state=pipeline_state,
            source_mode=source_mode,
        )
        if self._is_empty(source_value):
            return []

        template = self._get_template(config)
        if template:
            content_parts = self._build_from_template(template, source_value, pipeline_state)
        else:
            content_parts = self._normalize_to_content_parts(source_value)

        if not content_parts:
            return []

        metadata = {
            "source": "PreviousNodeOutputFilter",
            "source_filter": "previous_node_output_filter",
            "source_mode": source_mode,
            "resolved_from": resolved_from,
            "template_applied": bool(template),
        }
        return [ContextPart(type="user_prompt", content=content_parts, metadata=metadata)]

    @staticmethod
    def _get_filter_config(processor: Any) -> dict[str, Any]:
        """processor.config에서 canonical 키 기반 필터 설정을 추출한다."""
        processor_config = {}
        if isinstance(processor, dict):
            processor_config = processor.get("config") or {}
        else:
            processor_config = getattr(processor, "config", {}) or {}
        if not isinstance(processor_config, dict):
            return {}

        explicit = processor_config.get("previous_node_output_filter")
        if isinstance(explicit, dict):
            return explicit

        return {}

    @staticmethod
    def _is_enabled(config: dict[str, Any]) -> bool:
        enabled = config.get("enabled", True)
        if isinstance(enabled, str):
            return enabled.strip().lower() not in {"0", "false", "off", "no"}
        return bool(enabled)

    @staticmethod
    def _get_source_mode(config: dict[str, Any]) -> str:
        raw = config.get("source_mode", _DEFAULT_SOURCE_MODE)
        mode = str(raw).strip() if raw is not None else _DEFAULT_SOURCE_MODE
        if mode in _SOURCE_MODES:
            return mode
        return _DEFAULT_SOURCE_MODE

    @staticmethod
    def _get_template(config: dict[str, Any]) -> str | None:
        value = config.get("user_prompt")
        if isinstance(value, str) and value.strip():
            return value
        return None

    def _resolve_source_value(
        self,
        *,
        pipeline_state: dict[str, Any],
        source_mode: str,
    ) -> tuple[Any, str]:
        current_input = pipeline_state.get("current_input")
        previous_output = pipeline_state.get("previous_output")

        if source_mode == "current_input_only":
            selected = current_input
            selected_from = "current_input"
        elif source_mode == "previous_output_only":
            selected = previous_output
            selected_from = "previous_output"
        elif source_mode == "previous_output_then_current_input":
            selected = previous_output if not self._is_empty(previous_output) else current_input
            selected_from = "previous_output" if not self._is_empty(previous_output) else "current_input"
        else:
            selected = current_input if not self._is_empty(current_input) else previous_output
            selected_from = "current_input" if not self._is_empty(current_input) else "previous_output"

        if not self._is_empty(selected):
            return selected, selected_from

        return None, "none"

    @staticmethod
    def _is_empty(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, set, dict)):
            return len(value) == 0
        return False

    def _build_from_template(
        self,
        template: str,
        source_value: Any,
        pipeline_state: dict[str, Any],
    ) -> list[dict[str, Any]]:
        context = self._build_expression_context(source_value, pipeline_state)
        text_template = template
        multimodal_parts: list[dict[str, Any]] = []

        for expression in ExpressionResolver.extract_multimodal_expressions(text_template):
            resolved = ExpressionResolver.resolve_multimodal(expression, context)
            multimodal_parts.extend(self._coerce_multimodal_parts(resolved))
            text_template = text_template.replace(expression, "", 1)

        resolved_text = self._substitute_text_expressions(text_template, context)
        text_part = self._to_text_part(resolved_text)

        content_parts: list[dict[str, Any]] = []
        if text_part:
            content_parts.append(text_part)
        content_parts.extend(multimodal_parts)

        if content_parts:
            return content_parts
        return self._normalize_to_content_parts(source_value)

    @staticmethod
    def _substitute_text_expressions(text_template: str, context: dict[str, Any]) -> str:
        if not isinstance(text_template, str):
            return str(text_template)

        def replacer(match: re.Match[str]) -> str:
            expression = (match.group(1) or match.group(2) or "").strip()
            if not expression:
                return match.group(0)
            try:
                resolved = ExpressionResolver._evaluate_expression(expression, context)
            except Exception:
                return match.group(0)
            if resolved is None:
                return match.group(0)
            if isinstance(resolved, (dict, list)):
                try:
                    return json.dumps(resolved, ensure_ascii=False)
                except Exception:
                    return str(resolved)
            return str(resolved)

        resolved = ExpressionResolver.EXPRESSION_PATTERN.sub(replacer, text_template)
        user_input = context.get("user_input")
        if user_input is not None:
            resolved = resolved.replace("${user_input}", str(user_input))
        return resolved

    @staticmethod
    def _build_expression_context(source_value: Any, pipeline_state: dict[str, Any]) -> dict[str, Any]:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE, {})
        if not isinstance(run_cache, dict):
            run_cache = {}

        node_outputs = run_cache.get(NODE_OUTPUTS, {})
        if not isinstance(node_outputs, dict):
            node_outputs = {}

        await_outputs = pipeline_state.get("await_outputs", {})
        if not isinstance(await_outputs, dict):
            await_outputs = {}

        return {
            "current_input": source_value,
            "current_input_raw": pipeline_state.get("current_input"),
            "previous_output": pipeline_state.get("previous_output"),
            "user_input": pipeline_state.get("original_user_input"),
            "step": int(pipeline_state.get("current_step", 1) or 1),
            "run_cache": run_cache,
            "nodes": node_outputs,
            "await_outputs": await_outputs,
        }

    def _coerce_multimodal_parts(self, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []

        if isinstance(value, list):
            parts: list[dict[str, Any]] = []
            for item in value:
                parts.extend(self._coerce_multimodal_parts(item))
            return parts

        if isinstance(value, dict):
            if "type" in value:
                return [value]
            if "image_url" in value:
                image_value = value.get("image_url")
                if isinstance(image_value, dict):
                    return [{"type": "image_url", "image_url": image_value}]
                if image_value:
                    return [{"type": "image_url", "image_url": {"url": str(image_value)}}]
            return []

        if isinstance(value, str):
            parsed = self._try_parse_json(value)
            if parsed is not value:
                return self._coerce_multimodal_parts(parsed)
            return self._extract_asset_parts_from_text(value)

        return []

    @staticmethod
    def _try_parse_json(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            return value
        if not (
            (stripped.startswith("{") and stripped.endswith("}"))
            or (stripped.startswith("[") and stripped.endswith("]"))
        ):
            return value
        try:
            return json.loads(stripped)
        except Exception:
            return value

    @staticmethod
    def _extract_asset_parts_from_text(text: str) -> list[dict[str, Any]]:
        if not isinstance(text, str) or not text:
            return []
        parts: list[dict[str, Any]] = []
        seen: set[str] = set()
        for match in _ASSET_URL_PATTERN.finditer(text):
            url = match.group(0)
            if url in seen:
                continue
            seen.add(url)
            if "/video-search/" in url:
                parts.append({"type": _TEXT_TYPE, "text": f"[Video Source: {url}]"})
            else:
                parts.append({"type": "image_url", "image_url": {"url": url, "detail": "auto"}})
        return parts

    def _normalize_to_content_parts(self, value: Any) -> list[dict[str, Any]]:
        if self._is_empty(value):
            return []

        if isinstance(value, str):
            parsed = self._try_parse_json(value)
            if parsed is not value:
                return self._normalize_to_content_parts(parsed)
            return [{"type": _TEXT_TYPE, "text": value}]

        if isinstance(value, list):
            normalized: list[dict[str, Any]] = []
            for item in value:
                normalized.extend(self._normalize_to_content_parts(item))
            return normalized

        if isinstance(value, dict):
            nested = value.get("content")
            if nested not in (None, "", []):
                nested_parts = self._normalize_to_content_parts(nested)
                if nested_parts:
                    return nested_parts

            if "type" in value:
                return [value]

            if "image_url" in value or "file_url" in value:
                return self._normalize_media_payload(value)

            return [{"type": _TEXT_TYPE, "text": self._to_json_text(value)}]

        scalar_text = self._to_scalar_text(value)
        if scalar_text is None:
            return []
        return [{"type": _TEXT_TYPE, "text": scalar_text}]

    def _normalize_media_payload(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        content_parts: list[dict[str, Any]] = []

        image_url = payload.get("image_url")
        if image_url:
            if isinstance(image_url, dict):
                content_parts.append({"type": "image_url", "image_url": image_url})
            elif isinstance(image_url, str) and image_url.strip():
                content_parts.append({"type": "image_url", "image_url": {"url": image_url}})

        file_url = payload.get("file_url")
        if file_url:
            content_parts.append({"type": _TEXT_TYPE, "text": f"file_url: {file_url}"})

        remaining = {
            key: value
            for key, value in payload.items()
            if key not in {"image_url", "file_url"}
        }
        if remaining:
            details = "\n".join(f"{key}: {value}" for key, value in remaining.items())
            content_parts.append({"type": _TEXT_TYPE, "text": details})

        return content_parts

    @staticmethod
    def _to_json_text(value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, indent=2)
        except Exception:
            return ""

    @staticmethod
    def _to_scalar_text(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8", errors="replace")
        if isinstance(value, (int, float, bool)):
            return json.dumps(value, ensure_ascii=False)
        return None

    def _to_text_part(self, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        if isinstance(value, str):
            text = value
        elif isinstance(value, (dict, list)):
            text = self._to_json_text(value)
        else:
            text = self._to_scalar_text(value) or ""

        normalized = " ".join(text.split())
        if not normalized:
            return None
        return {"type": _TEXT_TYPE, "text": normalized}
