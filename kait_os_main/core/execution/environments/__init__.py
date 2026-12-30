# environments/__init__.py
"""
KAIT Execution Environments

실행 환경은 프로세서가 실행되는 격리 수준과 방식을 정의합니다.
현재는 기본 환경만 제공하며, 추후 샌드박스 등이 추가될 예정입니다.
"""

from .base import ExecutionEnvironment
from .standard import StandardEnvironment

__all__ = [
    "ExecutionEnvironment",
    "StandardEnvironment",
]

# 기본 환경 설정
default_environment = StandardEnvironment()
