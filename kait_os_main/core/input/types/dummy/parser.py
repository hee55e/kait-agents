# dummy.py - 더미 파서 (폴백용)
"""
더미 파서 - 텍스트 파서가 없을 때 사용되는 최소한의 파서

시스템이 시작될 수 없는 상황을 방지하기 위한 안전장치입니다.
실제로는 사용되지 않아야 합니다.
"""

import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class DummyParser(BaseInputParser):
    """
    최소한의 더미 파서

    텍스트 파서가 로드되지 않았을 때 사용됩니다.
    시스템이 완전히 멈추는 것을 방지합니다.
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        최소한의 파싱만 수행
        """
        logger.warning("DummyParser is being used - TextParser should be loaded instead!")

        text = str(raw_input)

        return ParsedInput(
            text=text,
            input_type="text",
            source="user",
            timestamp=datetime.now(),
            attachments=attachments,
            parser_metadata={"warning": "Parsed by DummyParser - no analysis performed"},
        )

    def can_parse(self, raw_input: Any) -> bool:
        """
        자동 감지에서 제외 (명시적 호출시에만 작동)
        """
        return False
