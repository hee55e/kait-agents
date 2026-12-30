# text.py - 텍스트 입력 파서
"""
기본 텍스트 입력 파서

텍스트 입력을 분석하여 구조화된 데이터로 변환합니다.
이 파서는 입력의 의미를 해석하지 않으며, 순수하게 형식(syntax)을 분석하여
텍스트와 첨부파일을 분리하고 기본 메타데이터를 생성하는 책임만 가집니다.
"""

import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class TextParser(BaseInputParser):
    """
    기본 텍스트 파서

    모든 텍스트 입력을 파싱하여 ParsedInput으로 변환합니다.
    이것이 가장 기본적인 파서이며, 필수입니다.
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        텍스트 입력을 파싱하여 구조화된 데이터로 변환

        Args:
            raw_input: 원시 텍스트 입력
            attachments: 첨부파일 (있을 경우)

        Returns:
            ParsedInput 객체
        """
        text = ""
        final_attachments = list(attachments) if attachments else []
        input_type = "text"

        if isinstance(raw_input, list):
            input_type = "multimodal"
            text_parts: list[str] = []
            for part in raw_input:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    text_parts.append(part.get("text", ""))
                elif part.get("type") == "image_url":
                    url = part.get("image_url", {}).get("url")
                    if isinstance(url, str) and url.startswith("data:"):
                        try:
                            header, encoded = url.split(",", 1)
                            mime_type = header.split(":", 1)[1].split(";", 1)[0]
                            final_attachments.append(
                                {
                                    "filename": f"image_{len(final_attachments)}",
                                    "mime": mime_type,
                                    "content_base64": encoded,
                                }
                            )
                        except Exception as exc:
                            logger.debug("Failed to normalize data URL part: %s", exc)
            text = " ".join(text_parts).strip()
        else:
            text = str(raw_input).strip()

        return ParsedInput(
            text=text,
            input_type=input_type,
            source="user",
            timestamp=datetime.now(),
            language=None,
            intent=None,
            entities=None,
            attachments=final_attachments,
            parser_metadata={"length": len(text)},
        )

    def can_parse(self, raw_input: Any) -> bool:
        """
        텍스트 파서는 모든 것을 문자열로 변환 가능
        """
        try:
            text = str(raw_input)
            # 기본 크기 제한
            return len(text) < 1_000_000  # 1MB 제한
        except Exception:
            return False
