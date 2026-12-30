# 파일명: core/openai_compat/__init__.py
"""
OpenAI API 호환 레이어

KAIT와 OpenAI API 형식 간의 변환을 담당합니다.
"""

from .request_converter import openai_to_kait
from .response_converter import kait_to_openai_response, kait_to_openai_stream

__all__ = [
    "openai_to_kait",
    "kait_to_openai_stream",
    "kait_to_openai_response",
]
