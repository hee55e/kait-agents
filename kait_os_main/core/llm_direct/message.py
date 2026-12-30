"""
KAIT 자체 메시지 시스템 (Layer 5 Wrapper)
✅ 리팩토링 완료 (2026-01-26): 실제 구현은 kait_os_main.schemas.message (Layer 0)로 이동되었습니다.

이 모듈은 하위 호환성을 위해 유지됩니다.
"""

from kait_os_main.schemas.message import Message as _Message

# Layer 0에서 정의된 코어 클래스 재노출
Message = _Message

# 타입 별칭 (호환성 유지)
SystemMessage = lambda content: Message.system(content)
HumanMessage = lambda content: Message.user(content)
AIMessage = lambda content, **kwargs: Message.assistant(content, **kwargs)
ToolMessage = lambda content, tool_call_id: Message.tool(content, tool_call_id)
