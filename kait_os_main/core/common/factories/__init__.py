"""
Common Factories - 객체 생성 중앙화
중복 코드 제거 및 일관된 객체 생성 패턴 제공
"""

from .handler_factory import HandlerFactory

# SessionFactory는 별도로 import하여 순환 참조 방지
__all__ = ["HandlerFactory"]
