"""
KAIT Message Schema - Core Data Structure (Layer 0)
Standardized message format used across all layers.
"""

import logging
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.enums import ContentPartType

from kait_os_main.core.common.tool_content_authority import (
    TOOL_CONTENT_AUTHORITY_METADATA_KEY,
    TOOL_PRESENTATION_RESULT_METADATA_KEY,
)

logger = logging.getLogger(__name__)


@dataclass
class Message:
    """KAIT 자체 메시지 구조 - 항상 멀티모달 형식 사용"""

    role: str  # "system", "user", "assistant", "tool"
    content: Any
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None  # 사용자/AI 이름
    metadata: dict[str, Any] | None = None  # 추가 메타데이터
    is_error: bool = False  # tool 메시지 에러 플래그

    # Keep this provider-extension field last so existing positional Message(...)
    # construction retains its historical metadata/is_error argument ordering.
    tools: list[dict[str, Any]] | None = None

    def __post_init__(self):
        """Normalize content while preserving tool-result transport contracts."""
        if self.role == "tool":
            if self.content is None:
                self.content = ""
            return

        if isinstance(self.content, str):
            self.content = [{"type": ContentPartType.TEXT.value, "text": self.content}]
        elif self.content is None:
            self.content = []
        elif isinstance(self.content, list):
            return
        else:
            self.content = [{"type": ContentPartType.TEXT.value, "text": str(self.content)}]

    @classmethod
    def system(
        cls,
        content: Any = None,
        *,
        tools: list[dict[str, Any]] | None = None,
    ):
        return cls(role="system", content=content, tools=tools)

    @classmethod
    def user(
        cls,
        content: Any,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        return cls(role="user", content=content, name=name, metadata=metadata)

    @classmethod
    def assistant(
        cls,
        content: Any,
        tool_calls=None,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        return cls(role="assistant", content=content, tool_calls=tool_calls, name=name, metadata=metadata)

    @classmethod
    def tool(
        cls,
        content: Any,
        tool_call_id: str,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
        is_error: bool = False,
    ):
        return cls(
            role="tool",
            content=content,
            tool_call_id=tool_call_id,
            name=name,
            metadata=metadata,
            is_error=is_error,
        )

    def to_dict(
        self,
        provider: str = None,
        *,
        include_internal_metadata: bool = False,
    ) -> dict[str, Any]:
        base = {"role": self.role}
        if self.tools is None or self.content not in (None, []):
            base["content"] = self.content
        if self.tool_calls:
            base["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            base["tool_call_id"] = self.tool_call_id
        if self.name:
            base["name"] = self.name

        if self.tools is not None:
            base["tools"] = self.tools
        if self.metadata:
            projected_metadata = dict(self.metadata)
            if not include_internal_metadata:
                projected_metadata.pop(TOOL_CONTENT_AUTHORITY_METADATA_KEY, None)
                projected_metadata.pop(TOOL_PRESENTATION_RESULT_METADATA_KEY, None)
            if projected_metadata:
                base["metadata"] = projected_metadata
        if self.is_error:
            base["is_error"] = True
        return base

    @classmethod
    def from_dict(cls, data: dict[str, Any]):
        return cls(
            role=data.get("role", "user"),
            content=data.get(
                "content",
                None if data.get("tools") is not None else "",
            ),
            tool_calls=data.get("tool_calls"),
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),

            tools=data.get("tools"),
            metadata=data.get("metadata"),
            is_error=bool(data.get("is_error", False)),
        )

    def __str__(self):
        text_content = extract_text(self.content)
        preview = text_content[:100] if text_content else "(no text)"
        if self.name:
            return f"{self.name} ({self.role}): {preview}"
        return f"{self.role}: {preview}"

    @property
    def type(self):
        return f"{self.role}_message"

    def dict(
        self,
        provider: str = None,
        *,
        include_internal_metadata: bool = False,
    ):
        return self.to_dict(
            provider=provider,
            include_internal_metadata=include_internal_metadata,
        )
