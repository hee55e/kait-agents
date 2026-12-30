"""
KAIT 자체 메시지 시스템
LangChain 의존성 없는 순수 Python 구현
"""

import json
from dataclasses import dataclass
from typing import Any

from kait_os_main.utils.json_utils import to_json_compatible


def make_json_serializable(obj, seen=None):
    """Legacy compatibility wrapper delegating to SSOT JSON normalizer."""
    _ = seen
    return to_json_compatible(obj, circular_value=None)


@dataclass
class Message:
    """KAIT 자체 메시지 구조"""

    role: str  # "system", "user", "assistant", "tool"
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None  # 사용자/AI 이름 (향후 그룹 채팅용)

    @classmethod
    def system(cls, content: str):
        """시스템 메시지 생성"""
        return cls(role="system", content=content)

    @classmethod
    def user(cls, content: str, name: str | None = None):
        """사용자 메시지 생성"""
        return cls(role="user", content=content, name=name)

    @classmethod
    def assistant(cls, content: str, tool_calls=None, name: str | None = None):
        """AI 메시지 생성"""
        return cls(role="assistant", content=content, tool_calls=tool_calls, name=name)

    @classmethod
    def tool(cls, content: str, tool_call_id: str):
        """도구 메시지 생성"""
        return cls(role="tool", content=content, tool_call_id=tool_call_id)

    def to_dict(self, provider: str = None) -> dict[str, Any]:
        """OpenAI/Anthropic API 형식으로 변환"""
        base = {"role": self.role}

        # content는 항상 포함
        if self.content is not None:
            base["content"] = self.content
        else:
            base["content"] = ""

        # 선택적 필드
        if self.tool_calls:
            # OpenAI 형식으로 변환 필요시
            if provider in ["openai", "custom", "deepseek", "qwen", "xai"]:
                # OpenAI는 특별한 형식을 요구함
                formatted_tool_calls = []
                for tc in self.tool_calls:
                    if isinstance(tc, dict):
                        formatted_tc = {
                            "id": tc.get("id", f"call_{len(formatted_tool_calls)}"),
                            "type": "function",  # OpenAI는 'function' 타입 필요
                            "function": {
                                "name": tc.get("name", ""),
                                "arguments": json.dumps(make_json_serializable(tc.get("args", {})))
                                if isinstance(tc.get("args"), dict)
                                else tc.get("args", "{}"),
                            },
                        }
                        formatted_tool_calls.append(formatted_tc)
                base["tool_calls"] = formatted_tool_calls
            else:
                # 다른 제공자는 원본 형식 유지
                base["tool_calls"] = self.tool_calls

        if self.tool_call_id:
            base["tool_call_id"] = self.tool_call_id
        if self.name:
            base["name"] = self.name

        return base

    @classmethod
    def from_dict(cls, data: dict[str, Any]):
        """딕셔너리에서 Message 생성"""
        return cls(
            role=data.get("role", "user"),
            content=data.get("content", ""),
            tool_calls=data.get("tool_calls"),
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),
        )

    def __str__(self):
        """문자열 표현"""
        if self.name:
            return f"{self.name} ({self.role}): {self.content[:100]}"
        return f"{self.role}: {self.content[:100]}"

    # LangChain 호환 속성들
    @property
    def type(self):
        """LangChain 호환성"""
        return f"{self.role}_message"

    def dict(self, provider: str = None):
        """LangChain 호환성"""
        return self.to_dict(provider=provider)


# 타입 별칭 (호환성)
SystemMessage = lambda content: Message.system(content)
HumanMessage = lambda content: Message.user(content)
AIMessage = lambda content, **kwargs: Message.assistant(content, **kwargs)
ToolMessage = lambda content, tool_call_id: Message.tool(content, tool_call_id)
