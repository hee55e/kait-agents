# api.py - API 호출 입력 타입
"""
API 호출 형태의 입력 처리

JSON 페이로드, Webhook, REST API 파라미터 등을
파이프라인이 이해할 수 있는 텍스트로 변환합니다.
"""

import json
import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class APIParser(BaseInputParser):
    """
    API 호출 입력 처리기

    JSON 페이로드, Webhook, REST API 파라미터를
    텍스트로 변환하여 AI가 이해할 수 있게 합니다.
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        API 입력을 파싱하여 ParsedInput으로 변환

        Args:
            raw_input: API 호출 데이터 (dict, JSON string, etc.)
            attachments: 첨부파일 (있을 경우)

        Returns:
            ParsedInput: 파싱된 구조화 데이터
        """
        # 문자열이면 JSON 파싱 시도
        if isinstance(raw_input, str):
            try:
                raw_input = json.loads(raw_input)
            except json.JSONDecodeError:
                # JSON이 아니면 텍스트로 처리
                return ParsedInput(
                    text=raw_input,
                    input_type="api",
                    source="api",
                    timestamp=datetime.now(),
                    attachments=attachments,
                    parser_metadata={"parse_type": "raw_string"},
                )

        # dict 형태 처리
        if isinstance(raw_input, dict):
            endpoint = raw_input.get("endpoint", raw_input.get("url", "/unknown"))
            method = raw_input.get("method", "GET")
            params = raw_input.get("params", raw_input.get("data", {}))
            body = raw_input.get("body", {})

            # 자연어 변환
            text_parts = [f"API 요청: {method} {endpoint}"]

            if params:
                text_parts.append(f"파라미터: {json.dumps(params, ensure_ascii=False, indent=2)}")

            if body:
                text_parts.append(f"본문: {json.dumps(body, ensure_ascii=False, indent=2)}")

            text = "\n".join(text_parts)

            return ParsedInput(
                text=text,
                input_type="api",
                source="api",
                timestamp=datetime.now(),
                attachments=attachments,
                parser_metadata={
                    "endpoint": endpoint,
                    "method": method,
                    "params": params,
                    "body": body,
                    "original_input": raw_input,
                },
            )

        # 기타 타입은 문자열로 변환
        return ParsedInput(
            text=str(raw_input),
            input_type="api",
            source="api",
            timestamp=datetime.now(),
            attachments=attachments,
            parser_metadata={"parse_type": "fallback"},
        )

    def can_parse(self, raw_input: Any) -> bool:
        """API 호출 구조 검증"""
        if isinstance(raw_input, dict):
            # API 호출 특유의 키가 있는지 확인
            api_keys = {"endpoint", "url", "method", "api_call", "params", "body"}
            return bool(api_keys & set(raw_input.keys()))

        if isinstance(raw_input, str):
            # JSON 문자열인지 확인
            try:
                parsed = json.loads(raw_input)
                return isinstance(parsed, dict)
            except json.JSONDecodeError:
                return False

        return False
