"""OpenAI provider config/message helpers (logic-preserving extraction)."""

import json
import logging
import os
from typing import Any

from ...common import extract_base_url_from_provider_config
from ....message import Message

from ....token_policies import resolve_adaptive_output_budget, resolve_manifest_model_max_output

logger = logging.getLogger(__name__)


class OpenAIProviderConfigMixin:
    def _extract_base_url(self) -> str | None:
        return extract_base_url_from_provider_config(self.config)

    def _resolve_max_tokens(self) -> int:
        """Return explicit-first, model-aware output budget for OpenAI requests."""
        model_max = resolve_manifest_model_max_output(
            getattr(self, "manifest", None),
            self.model,
        )
        if model_max is None:
            from ..compatibility import OpenAICompatibility

            model_max = OpenAICompatibility.get_model_capabilities(self.model).get("max_output")

        return resolve_adaptive_output_budget(
            explicit_values=(
                self.config.get("max_tokens"),
                self.config.get("output_token_limit"),
                self.config.get("max_output_tokens"),
                os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS"),
            ),
            model_max_output=model_max,
        )

    def _build_messages(
        self,
        messages: list[Message],
        *,
        preserve_tool_content: bool = False,
    ) -> list[dict[str, Any]]:
        """
        KAIT 메시지 목록을 OpenAI API가 요구하는 딕셔너리 목록으로 안전하게 변환합니다.
        OpenAIMessageFormatter를 사용하여 변환 책임을 위임합니다.
        """
        if preserve_tool_content:
            try:
                return self.formatter.format_messages(messages, preserve_tool_content=True)
            except TypeError:
                pass
        return self.formatter.format_messages(messages)

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        """응답에서 도구 호출 추출"""
        if hasattr(response, "choices") and response.choices:
            msg = response.choices[0].message
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                return [
                    {"id": tc.id, "name": tc.function.name, "args": json.loads(tc.function.arguments)}
                    for tc in msg.tool_calls
                ]
        return None

    def _convert_messages_for_api(self, messages: list[Message]) -> list[dict[str, Any]]:
        """
        KAIT 메시지를 OpenAI API 형식으로 변환

        OpenAI는 Message.to_dict(provider="openai")를 통해:
        - tool_use: content에 그대로 전달 (OpenAI native format)
        - tool_result: {"role": "tool", "tool_call_id": "...", "content": "..."}
        형식으로 자동 변환됨
        """
        return self._build_messages(messages)
