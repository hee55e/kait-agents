# screen.py - 화면 캡처 입력 파서
"""
화면 캡처 입력 파서 - 원본 데이터를 그대로 전달

이 파서는 화면 캡처의 '의미'를 해석하지 않습니다.
단순히 이미지 데이터를 추출하여 ParsedInput.attachments에 담는 책임만 가집니다.
실질적으로 ImageParser와 거의 동일하게 작동합니다.
"""

from typing import Any

from kait_os_main.core.input.base import ParsedInput
from kait_os_main.core.input.types.image.parser import ImageParser

class ScreenParser(ImageParser):  # ImageParser를 상속하여 로직 재사용
    """
    화면 캡처 입력을 처리하는 파서.
    ImageParser와 거의 동일하지만, input_type을 'screen'으로 지정합니다.
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        화면 캡처를 파싱하여 원본 데이터를 attachments에 추가합니다.
        """
        # ImageParser의 parse 로직을 그대로 호출
        parsed_input = await super().parse(raw_input, attachments)

        parsed_input.input_type = "screen"
        return parsed_input

    def can_parse(self, raw_input: Any) -> bool:
        """
        화면 캡처 데이터인지 확인합니다.
        일반적으로 이미지와 동일한 형식이지만, 컨텍스트에 따라 구분될 수 있습니다.
        여기서는 ImageParser의 can_parse를 그대로 사용합니다.
        """
        return super().can_parse(raw_input)
