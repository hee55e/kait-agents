import json
import logging
import os
import re
from typing import Any

from kait_os_main.core.common.utils import filter_attachments_by_type, normalize_attachment_fields

logger = logging.getLogger(__name__)


class HTTPTemplateMixin:
    """Template and attachment expression resolution for HTTP payloads."""

    def _find_unresolved_expressions(self, data: Any, path: str = "") -> list[str]:
        """
        데이터 내에서 미해석된 ${...} 표현식을 찾아 경로와 함께 반환합니다.

        Returns:
            ["path.to.field: ${unresolved.expression}", ...]
        """
        unresolved: list[str] = []
        pattern = re.compile(r"\$\{[^}]+\}")

        if isinstance(data, str):
            matches = pattern.findall(data)
            if matches:
                for match in matches:
                    unresolved.append(f"{path}: {match}" if path else match)
            return unresolved

        if isinstance(data, dict):
            for key, value in data.items():
                current_path = f"{path}.{key}" if path else key
                unresolved.extend(self._find_unresolved_expressions(value, current_path))
            return unresolved

        if isinstance(data, list):
            for i, item in enumerate(data):
                current_path = f"{path}[{i}]"
                unresolved.extend(self._find_unresolved_expressions(item, current_path))

        return unresolved

    def _get_context_attachments(self) -> list[dict[str, Any]]:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_ctx = get_tool_execution_context()
        raw_attachments = tool_ctx.get("_resolved_attachments")
        if not isinstance(raw_attachments, list):
            raw_attachments = tool_ctx.get("attachments", []) or []

        normalized: list[dict[str, Any]] = []
        for item in raw_attachments:
            normalized_item = normalize_attachment_fields(item)
            if normalized_item:
                normalized.append(normalized_item)
        return normalized

    def _resolve_attachment_expression(self, var_path: str) -> str | None:
        """
        ${attachments...} 표현식을 해석합니다.

        지원 패턴:
        - attachments[0].base64 → 첫 번째 첨부파일의 base64 데이터
        - attachments.images[0].base64 → 첫 번째 이미지의 base64 데이터
        - attachments[0].url, .mime, .filename 등

        Returns:
            해석된 값 또는 빈 문자열 (첨부파일 없음)
        """
        attachments = self._get_context_attachments()

        if not attachments:
            logger.debug("[HTTP] No attachments in context for: %s", var_path)
            return ""

        pattern = re.compile(r"attachments(?:\.(\w+))?(?:\[(\d+)\])?(?:\.(\w+))?")
        match = pattern.match(var_path)

        if not match:
            logger.warning("[HTTP] Invalid attachment expression: %s", var_path)
            return ""

        type_filter = match.group(1)
        index_str = match.group(2)
        property_name = match.group(3)
        index = int(index_str) if index_str else 0

        if type_filter:
            attachments = filter_attachments_by_type(attachments, type_filter)

        if not attachments or index >= len(attachments):
            logger.debug("[HTTP] No attachment at index %s (filter=%s)", index, type_filter)
            return ""

        attachment = attachments[index]
        if property_name:
            actual_key = "content_base64" if property_name == "base64" else property_name
            value = attachment.get(actual_key, "")
            logger.debug("[HTTP] Resolved attachment expression: %s -> %s[%s chars]", var_path, property_name, len(str(value)))
            return str(value) if value else ""

        return json.dumps(attachment, ensure_ascii=False)

    def _render_template(self, template: Any, args: dict[str, Any]) -> Any:
        """
        재귀적으로 템플릿 변수를 치환합니다.
        ${inputs.key} 또는 ${inputs.array[0]} 형식 지원
        ${env.XXX} 형식으로 환경변수 접근 지원
        ${attachments.XXX} 형식으로 첨부파일 접근 지원
        타입 보존 및 None 값 필터링
        """
        if isinstance(template, str):
            full_match = re.fullmatch(r"\$\{([^}]+)\}", template)
            if full_match:
                var_path = full_match.group(1)

                if var_path.startswith("env."):
                    env_key = var_path[4:]
                    env_value = os.environ.get(env_key)
                    if env_value:
                        return env_value
                    return None

                if var_path.startswith("attachments"):
                    return self._resolve_attachment_expression(var_path)

                if var_path.startswith("inputs."):
                    var_path = var_path[7:]

                if "[" in var_path and "]" in var_path:
                    key, index_str = var_path.split("[", 1)
                    index = int(index_str.rstrip("]"))
                    value = args.get(key, [])
                    if isinstance(value, list) and 0 <= index < len(value):
                        return value[index]
                    return None

                return args.get(var_path)

            def replacer(match: re.Match[str]) -> str:
                path = match.group(1)

                if path.startswith("env."):
                    env_key = path[4:]
                    env_value = os.environ.get(env_key)
                    if env_value:
                        return env_value
                    return match.group(0)

                if path.startswith("attachments"):
                    result = self._resolve_attachment_expression(path)
                    return result if result else ""

                if path.startswith("inputs."):
                    path = path[7:]

                value = args.get(path)
                if value is None:
                    return match.group(0)
                return str(value)

            return re.sub(r"\$\{([^}]+)\}", replacer, template)

        if isinstance(template, dict):
            result: dict[str, Any] = {}
            for key, value in template.items():
                rendered = self._render_template(value, args)
                if rendered is not None and not (isinstance(rendered, str) and rendered.startswith("${inputs.")):
                    result[key] = rendered
            return result

        if isinstance(template, list):
            return [self._render_template(item, args) for item in template]

        return template
