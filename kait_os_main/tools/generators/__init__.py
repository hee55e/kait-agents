# 파일명: tools/generators/__init__.py
"""
UTCP 도구 자동 생성기 모듈

Zero-Touch 도구 온보딩을 위한 자동 변환기들을 제공합니다.
OpenAPI, cURL, 자연어 설명 등을 UTCP v4.1 규격으로 변환합니다.

사용법:
    from kait_os_main.tools.generators import UniversalConverter, OpenAPIConverter

    # LLM 기반 범용 변환
    converter = UniversalConverter()
    utcp_json = await converter.convert(api_description)

    # OpenAPI 직접 변환
    openapi_converter = OpenAPIConverter()
    utcp_json = openapi_converter.from_spec(openapi_spec)
"""

from .base import BaseConverter, ConversionResult
from .openapi_to_utcp import OpenAPIConverter
from .universal_converter import UniversalConverter

__all__ = [
    "BaseConverter",
    "ConversionResult",
    "OpenAPIConverter",
    "UniversalConverter",
]
