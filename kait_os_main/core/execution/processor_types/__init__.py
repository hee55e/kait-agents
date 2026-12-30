# processor_types/__init__.py
"""
KAIT Processor Types System

프로세서 타입은 ProcessorUnit의 실행 방식을 정의합니다.
각 타입은 특정 작업에 특화된 독립적인 실행 단위입니다.
"""

from .base import ProcessorType
from .registry import ProcessorTypeRegistry

__all__ = [
    "ProcessorType",
    "ProcessorTypeRegistry",
]

# 타입 레지스트리 초기화
registry = ProcessorTypeRegistry()
