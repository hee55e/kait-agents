"""
Context XML renderer.

필터의 원문 콘텐츠는 유지하고, 컨텍스트 "구분자"만 XML로 일관화합니다.
"""

from __future__ import annotations

import re
from typing import Any
from xml.sax.saxutils import escape

from kait_os_main.schemas.context import ContextPart

_INVALID_IDENTIFIER = re.compile(r"[^a-zA-Z0-9._-]+")
_XML_ATTR_ESCAPE = {'"': "&quot;"}


class ContextXmlRenderer:
    """ContextPart를 XML 구분자 형식으로 렌더링합니다."""

    def infer_source(self, part: ContextPart) -> str:
        metadata = part.metadata or {}
        raw = metadata.get("source_filter") or metadata.get("source") or metadata.get("filter_type") or part.type
        return self._normalize_identifier(str(raw))

    def render_contract(
        self,
        *,
        system_prompt_sections: int,
        history_messages: int,
        user_prompt_parts: int,
        pre_input_context_parts: int = 0,
        late_context_parts: int = 0,
    ) -> str:
        return (
            "<context_contract>\n"
            f"  <system_prompt_sections>{system_prompt_sections}</system_prompt_sections>\n"
            f"  <history_messages>{history_messages}</history_messages>\n"
            f"  <pre_input_context_parts>{pre_input_context_parts}</pre_input_context_parts>\n"
            f"  <user_prompt_parts>{user_prompt_parts}</user_prompt_parts>\n"
            f"  <late_context_parts>{late_context_parts}</late_context_parts>\n"
            "</context_contract>"
        )

    def render_section(
        self,
        *,
        part_type: str,
        source: str,
        order: int,
        total: int,
        content: str,
    ) -> str:
        attrs = {
            "type": self._normalize_identifier(part_type),
            "source": self._normalize_identifier(source),
            "order": str(order),
            "total": str(total),
        }
        attr_text = self._attrs_to_text(attrs)
        cdata_content = self._to_cdata(content)
        return (
            f"<context_section{attr_text}>\n"
            f"  <content><![CDATA[{cdata_content}]]></content>\n"
            "</context_section>"
        )

    def _attrs_to_text(self, attrs: dict[str, str]) -> str:
        if not attrs:
            return ""
        items = [f'{key}="{escape(value, _XML_ATTR_ESCAPE)}"' for key, value in attrs.items()]
        return " " + " ".join(items)

    def _normalize_identifier(self, value: str) -> str:
        normalized = _INVALID_IDENTIFIER.sub("_", value).strip("_")
        return normalized or "unknown"

    def _to_cdata(self, value: str | Any) -> str:
        text = str(value) if value is not None else ""
        return text.replace("]]>", "]]]]><![CDATA[>")
