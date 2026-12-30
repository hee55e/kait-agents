# 파일명: kait_os_main/core/context/filters/external_data_filter.py

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class ExternalDataFilter(BaseContextFilter):
    """
    프로세서 설정에 정의된 UTCP 도구를 호출하여 외부 데이터를 가져오고,
    그 결과를 컨텍스트에 주입하는 범용 필터입니다.
    """
    filter_type = "external_data"

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any], user_id: UUID = None) -> list[ContextPart]:
        """
        설정에 따라 외부 API(도구)를 호출하고 결과를 컨텍스트 파트로 변환합니다.
        """
        tool_name = "unknown"
        try:
            # 1. 프로세서 설정에서 필터 구성을 읽어옵니다.
            cfg = getattr(processor, "config", {}).get("external_data_filter", {})
            if not cfg.get("enabled", False):
                return []

            tool_name = cfg.get("tool_name")
            tool_args = cfg.get("tool_args", {})
            display_title = cfg.get("display_title", tool_name)
            display_format = cfg.get("display_format", "{content}")

            if not tool_name:
                logger.warning("ExternalDataFilter is enabled but tool_name is not specified.")
                return []

            # 2. ToolExecutorService를 통해 지정된 UTCP 도구를 호출합니다.
            tool_executor = get_tool_executor_factory().create(
                db=self.db,
                user=pipeline_state.get("user"),
            )
            tool_result = await tool_executor.execute_tool_by_name(
                tool_name=tool_name,
                tool_args=tool_args,
                pipeline_state=pipeline_state,
            )

            # 3. 도구 실행 결과를 포맷팅하여 컨텍스트 파트를 생성합니다.
            content_data = tool_result.get("result", "Error: Failed to fetch data from the external source.")

            formatted_content = f"## 🌐 External Context: {display_title}\n"
            formatted_content += display_format.format(content=content_data)

            # TODO: 캐싱 로직 추가 (cache_duration_seconds 설정값 활용)

            return [
                ContextPart(
                    type="system_prompt",
                    content=formatted_content,
                    metadata={"source_filter": "external_data_filter", "tool_name": tool_name},
                )
            ]

        except Exception as e:
            logger.error(f"ExternalDataFilter failed for tool '{tool_name}': {e}", exc_info=True)
            return [
                ContextPart(
                    type="system_prompt",
                    content=f"## 🌐 External Context: {tool_name}\nError: Could not fetch data due to an internal error.",
                    metadata={"source_filter": "external_data_filter", "tool_name": tool_name, "status": "error"},
                )
            ]
