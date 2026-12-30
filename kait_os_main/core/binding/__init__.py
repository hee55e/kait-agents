# Binding AI Core Package
"""
KAIT Binding AI - Optional Interface Domain (Layer outside core stack)

"빈 칸 채우기(Fill in the Blank)" 패러다임의 핵심 모듈.
Viewport Context를 받아 AI가 값을 생성하여 반환합니다.

핵심 철학:
- AI는 "대답"하지 않습니다. "값을 채울" 뿐입니다.
- 모든 인터랙션은 빈 칸 채우기입니다.
- AI/세션 하드코딩 금지 - 사용자가 자유롭게 선택합니다.
"""

from kait_os_main.core.binding.context import BindingContext, BindingFocusElement
from kait_os_main.core.binding.logic import (
    build_system_prompt,
    detect_payload_type,
    extract_response_payload,
)
from kait_os_main.core.binding.request import BindingRequest
from kait_os_main.core.binding.result import BindingAction, BindingResult
from kait_os_main.core.binding.service import BindingService

__all__ = [
    "BindingContext",
    "BindingFocusElement",
    "build_system_prompt",
    "detect_payload_type",
    "extract_response_payload",
    "BindingRequest",
    "BindingResult",
    "BindingAction",
    "BindingService",
]
