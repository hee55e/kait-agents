# 파일명: tools/generators/base.py
"""
UTCP 도구 생성기 기본 인터페이스

모든 변환기가 구현해야 하는 공통 인터페이스와 데이터 구조를 정의합니다.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from kait_os_main.config.tool_output_type import DEFAULT_TOOL_OUTPUT_TYPE

logger = logging.getLogger(__name__)


class SourceType(Enum):
    """입력 소스 타입"""

    OPENAPI = "openapi"
    CURL = "curl"
    NATURAL_LANGUAGE = "natural_language"
    SWAGGER = "swagger"
    POSTMAN = "postman"
    UNKNOWN = "unknown"


@dataclass
class ConversionResult:
    """변환 결과"""

    success: bool
    utcp_manual: dict[str, Any] | None = None
    source_type: SourceType = SourceType.UNKNOWN
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detected_env_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """딕셔너리 변환"""
        return {
            "success": self.success,
            "utcp_manual": self.utcp_manual,
            "source_type": self.source_type.value,
            "errors": self.errors,
            "warnings": self.warnings,
            "detected_env_keys": self.detected_env_keys,
        }


# UTCP v4.1 스키마 템플릿
UTCP_TEMPLATE = {
    "name": "",
    "display_name": "",
    "description": "",
    "category": "utility",
    "version": "1.0.0",
    "env_keys": [],
    "inputs": {"type": "object", "properties": {}, "required": []},
    "outputs": {"type": "object", "properties": {}},
    "tool_provider": {
        "provider_type": "http",
        "url_template": "",
        "http_method": "GET",
        "headers": {},
        "body_template": {},
    },
    "metadata": {
        "output_type": DEFAULT_TOOL_OUTPUT_TYPE,
        "tags": [],
        "examples": [],
        # preview_hints는 image/video/audio 타입일 때만 추가
        # timing_hints는 long-running operation일 때만 추가
    },
}


class BaseConverter(ABC):
    """
    UTCP 변환기 기본 클래스

    모든 변환기는 이 클래스를 상속받아 구현합니다.
    """

    def __init__(self):
        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    async def convert(self, source: str, **kwargs) -> ConversionResult:
        """
        소스를 UTCP 매뉴얼로 변환

        Args:
            source: 변환할 소스 (OpenAPI spec, cURL, 자연어 등)
            **kwargs: 추가 옵션

        Returns:
            ConversionResult: 변환 결과
        """
        pass

    def detect_source_type(self, source: str) -> SourceType:
        """
        소스 타입 자동 감지

        Args:
            source: 입력 소스 문자열

        Returns:
            SourceType: 감지된 소스 타입
        """
        source_lower = source.strip().lower()

        # OpenAPI/Swagger 감지
        if '"openapi"' in source_lower or "'openapi'" in source_lower:
            return SourceType.OPENAPI
        if '"swagger"' in source_lower or "'swagger'" in source_lower:
            return SourceType.SWAGGER

        # cURL 감지
        if source_lower.startswith("curl ") or "curl -" in source_lower:
            return SourceType.CURL

        # Postman 감지
        if '"info"' in source_lower and '"_postman_id"' in source_lower:
            return SourceType.POSTMAN

        # 자연어로 간주
        return SourceType.NATURAL_LANGUAGE

    def extract_env_keys(self, text: str) -> list[str]:
        """
        텍스트에서 환경변수 키 추출

        ${env.VAR_NAME} 또는 $VAR_NAME 패턴을 찾습니다.

        Args:
            text: 검색할 텍스트

        Returns:
            List[str]: 발견된 환경변수 키 목록
        """
        import re

        env_keys = set()

        # ${env.VAR_NAME} 패턴
        pattern1 = re.findall(r"\$\{env\.([A-Z_][A-Z0-9_]*)\}", text, re.IGNORECASE)
        env_keys.update(k.upper() for k in pattern1)

        # API_KEY, SECRET_KEY 등의 패턴 (대문자 스네이크 케이스)
        pattern2 = re.findall(r"\b([A-Z][A-Z0-9_]*(?:_KEY|_TOKEN|_SECRET|_API_KEY))\b", text)
        env_keys.update(pattern2)

        return sorted(env_keys)

    def validate_utcp(self, manual: dict[str, Any]) -> list[str]:
        """
        UTCP 매뉴얼 유효성 검사

        Args:
            manual: UTCP 매뉴얼 딕셔너리

        Returns:
            List[str]: 에러 메시지 목록 (비어있으면 유효)
        """
        errors = []

        # 필수 필드 검사
        required_fields = ["name", "description", "tool_provider"]
        for field in required_fields:
            if not manual.get(field):
                errors.append(f"Missing required field: {field}")

        # tool_provider 검사
        provider = manual.get("tool_provider", {})
        if not provider.get("provider_type"):
            errors.append("Missing tool_provider.provider_type")

        if provider.get("provider_type") in ("http", "https"):
            if not provider.get("url_template"):
                errors.append("HTTP provider requires url_template")

        # name 형식 검사 (snake_case)
        import re

        name = manual.get("name", "")
        if name and not re.match(r"^[a-z][a-z0-9_]*$", name):
            errors.append(f"Name '{name}' should be snake_case")

        return errors

    def sanitize_name(self, name: str) -> str:
        """
        도구 이름을 snake_case로 변환

        Args:
            name: 원본 이름

        Returns:
            str: snake_case 이름
        """
        import re

        # 공백, 하이픈을 언더스코어로
        name = re.sub(r"[\s\-]+", "_", name)

        # CamelCase를 snake_case로
        name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)

        # 특수문자 제거
        name = re.sub(r"[^a-zA-Z0-9_]", "", name)

        # 소문자로
        name = name.lower()

        # 연속 언더스코어 정리
        name = re.sub(r"_+", "_", name)

        # 앞뒤 언더스코어 제거
        name = name.strip("_")

        return name or "unnamed_tool"
