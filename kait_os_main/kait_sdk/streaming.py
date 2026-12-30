"""
KAIT SDK SSE Streaming Helper

Parses Server-Sent Events (SSE) from KAIT API responses.
"""

import json
import logging
from collections.abc import AsyncGenerator

from kait_os_main.kait_sdk.models import SSEEvent

logger = logging.getLogger(__name__)


async def parse_sse_stream(response) -> AsyncGenerator[SSEEvent, None]:
    """
    SSE 스트림을 파싱하여 SSEEvent 객체로 변환

    KAIT backend uses a specific format:
    data: {"event": "...", "data": {...}}

    Args:
        response: httpx.Response object with streaming enabled

    Yields:
        SSEEvent: 파싱된 SSE 이벤트
    """
    buffer = ""

    try:
        async for chunk in response.aiter_text():
            buffer += chunk

            # SSE 이벤트는 \r\n\r\n 또는 \n\n으로 구분됨 (Windows/Unix)
            # Normalize to \n\n for consistent handling
            buffer = buffer.replace("\r\n", "\n")

            while "\n\n" in buffer:
                event_text, buffer = buffer.split("\n\n", 1)

                # KAIT SSE 이벤트 파싱
                # Format: data: {"event": "...", "data": {...}}
                for line in event_text.split("\n"):
                    line = line.strip()

                    if not line or line.startswith(":"):
                        # 빈 줄이나 주석은 무시
                        continue

                    if line.startswith("data: "):
                        data_str = line[6:].strip()
                        try:
                            # Parse the JSON wrapper
                            wrapper = json.loads(data_str)

                            # KAIT format: {"event": "...", "data": {...}}
                            if isinstance(wrapper, dict) and "event" in wrapper and "data" in wrapper:
                                yield SSEEvent(event=wrapper["event"], data=wrapper["data"])
                            else:
                                # Fallback: treat as plain data
                                logger.warning(f"Unexpected SSE format: {data_str[:100]}")

                        except json.JSONDecodeError as e:
                            logger.warning(f"Failed to parse SSE data as JSON: {e}")
                            logger.debug(f"Data: {data_str[:200]}")

    except Exception as e:
        logger.error(f"Error parsing SSE stream: {e}")
        raise


def parse_sse_line(line: str) -> tuple[str | None, str | None]:
    """
    단일 SSE 라인 파싱 (동기 헬퍼)

    Args:
        line: SSE 라인 문자열

    Returns:
        (field, value) 튜플
    """
    line = line.strip()

    if not line or line.startswith(":"):
        return None, None

    if ":" in line:
        field, value = line.split(":", 1)
        return field.strip(), value.strip()

    return line, ""
