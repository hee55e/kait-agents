# 파일명: kait_os_main/core/context/filters/processor_unit_filter.py
from html import escape
from typing import Any

from kait_os_main.schemas.context import ContextPart
from kait_os_main.tools.allowed_tools import resolve_effective_processor_tool_names
from kait_os_main.tools.tool_aliases import normalize_tool_name_list

from kait_os_main.core.context.filters.base import BaseContextFilter


class ProcessorUnitFilter(BaseContextFilter):
    """
    ProcessorUnitFilter는 현재 모듈의 정체성과 실행 제약을 명시합니다.
    RoleFilter(오케스트레이션 역할)와 직교되도록,
    아래 항목에 집중합니다.
    - 어떤 모듈인가 (name/type/category)
    - 이 모듈이 해야 할 일 (description)
    - 실행 제약은 무엇인가 (allowed_tools, exclude_from_final_context)
    """
    filter_type = "processor_unit"
    requires_database = False

    _MAX_PREVIEW_ITEMS = 12

    def __init__(self, db_connection):
        super().__init__(db_connection)

    @staticmethod
    def _to_safe_text(value: Any, fallback: str) -> str:
        text = str(value).strip() if value is not None else ""
        return text or fallback

    @classmethod
    def _preview_list(cls, items: list[str]) -> str:
        if not items:
            return "none"
        preview = items[: cls._MAX_PREVIEW_ITEMS]
        preview_text = ", ".join(preview)
        if len(items) > cls._MAX_PREVIEW_ITEMS:
            preview_text += f", ... (+{len(items) - cls._MAX_PREVIEW_ITEMS} more)"
        return preview_text

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """현재 활성화된 ProcessorUnit 계약 정보를 컨텍스트로 생성합니다."""
        if not processor:
            return []

        name = self._to_safe_text(getattr(processor, "name", None), "Unnamed Processor")
        description = self._to_safe_text(getattr(processor, "description", None), "No description provided.")
        processor_type = self._to_safe_text(getattr(processor, "processor_type", None), "unknown")
        category = self._to_safe_text(getattr(processor, "category", None), "_uncategorized")

        allowed_tools = normalize_tool_name_list(resolve_effective_processor_tool_names(processor))
        exclude_from_final_context = bool(getattr(processor, "exclude_from_final_context", False))

        config = getattr(processor, "config", {}) or {}
        config_keys = sorted(str(k) for k in config.keys()) if isinstance(config, dict) else []

        tools_preview = self._preview_list(allowed_tools)
        config_keys_preview = self._preview_list(config_keys)

        prompt = (
            "<processor_unit_contract>\n"
            "  <identity>\n"
            f"    <name>{escape(name)}</name>\n"
            f"    <processor_type>{escape(processor_type)}</processor_type>\n"
            f"    <category>{escape(category)}</category>\n"
            "  </identity>\n"
            "  <mission>\n"
            f"    <description>{escape(description)}</description>\n"
            "  </mission>\n"
            "  <constraints>\n"
            f"    <allowed_tools>{escape(tools_preview)}</allowed_tools>\n"
            f"    <exclude_from_final_context>{str(exclude_from_final_context).lower()}</exclude_from_final_context>\n"
            f"    <config_keys>{escape(config_keys_preview)}</config_keys>\n"
            "  </constraints>\n"
            "  <policy>\n"
            "    <rule>현재 모듈 임무를 우선하고, 모듈 경계를 넘는 추론/행동은 자제한다.</rule>\n"
            "    <rule>허용된 도구 범위와 런타임 정책을 함께 따른다.</rule>\n"
            "  </policy>\n"
            "</processor_unit_contract>"
        )

        return [
            ContextPart(
                type="system_prompt",
                content=prompt,
                metadata={
                    "source_filter": "processor_unit_filter",
                    "processor_type": processor_type,
                    "exclude_from_final_context": exclude_from_final_context,
                    "allowed_tools_count": len(allowed_tools),
                },
            )
        ]
