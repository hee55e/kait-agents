# base.py - Input Parser 베이스 인터페이스
"""
Input Parser 시스템 - 원시 입력을 파싱하여 파이프라인용 구조화된 데이터로 변환

각 파서는 특정 입력 형식(text, voice, screen 등)을 담당하며,
모든 입력을 ProcessorUnit이 이해할 수 있는 표준 형식으로 파싱합니다.

핵심 개념: Input Type = Parser (입력 타입 = 파서)
- 음성 입력 → VoiceParser → 텍스트 + 메타데이터
- 화면 캡처 → ScreenParser → 구조화된 설명 + 이미지
- API 호출 → APIParser → 정규화된 요청
"""

import logging
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

from pydantic import BaseModel, field_validator, ConfigDict

from kait_os_main.core.common.utils import normalize_attachment_fields

logger = logging.getLogger(__name__)


class ParsedInput(BaseModel):
    """
    모든 파서의 표준 출력 형식

    파서가 원시 입력을 처리한 후 생성하는 구조화된 데이터.
    이것이 파이프라인을 통해 흐르는 실제 데이터입니다.
    """

    # 핵심 콘텐츠 (모든 입력은 궁극적으로 텍스트 생산)
    text: str  # 파싱된 텍스트 (음성→텍스트, 화면→설명, API→명령)

    # 입력 식별 정보
    input_type: str  # "text", "voice", "screen", "api", etc.
    source: str = "user"  # "user", "system", "api", "terminal"
    timestamp: datetime = None

    # 파싱 결과 메타데이터
    language: str | None = None  # 감지된 언어
    confidence: float | None = None  # 파싱 신뢰도 (STT, OCR 등)
    intent: str | None = None  # 의도 파악 (질문, 명령, 대화 등)
    sentiment: str | None = None  # 감정 분석 결과
    entities: list[dict] | None = None  # 추출된 엔티티들

    # 멀티모달 콘텐츠 (별도 유지)
    attachments: list[Any] | None = None  # 첨부파일들 (Dict or Attachment)
    images: list[str] | None = None  # 이미지 data URLs
    documents: dict[str, str] | None = None  # 파싱된 문서들

    # 파서별 특수 메타데이터
    parser_metadata: dict[str, Any] | None = None  # 파서 고유 정보
    original_format: str | None = None  # 원본 형식 (wav, png 등)

    @field_validator("attachments", mode="before")
    @classmethod
    def normalize_attachments(cls, v):
        """Attachment 객체를 dict로 자동 변환"""
        if v is None:
            return None

        normalized = []
        for att in v:
            normalized_attachment = normalize_attachment_fields(att)
            if normalized_attachment:
                normalized.append(normalized_attachment)
                continue
            normalized.append({"data": str(att)})

        return normalized if normalized else None

    model_config = ConfigDict()


class BaseInputParser(ABC):
    """
    모든 입력 파서의 베이스 인터페이스

    파서는 원시 입력을 받아 ParsedInput을 생성합니다.
    각 파서는 특정 입력 형식 처리에 특화되어 있습니다.
    """

    @abstractmethod
    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        원시 입력을 파싱하여 구조화된 데이터로 변환

        Args:
            raw_input: 원시 입력 (문자열, 바이트, 파일 등)
            attachments: 첨부파일 리스트 (있을 경우)

        Returns:
            ParsedInput: 파싱된 구조화 데이터
        """
        pass

    def can_parse(self, raw_input: Any) -> bool:
        """
        이 파서가 해당 입력을 처리할 수 있는지 확인

        Returns:
            bool: 파싱 가능 여부
        """
        return True  # 기본적으로 모두 처리 가능

    def get_parser_name(self) -> str:
        """
        파서 이름 반환
        """
        return self.__class__.__name__.replace("Parser", "").lower()
