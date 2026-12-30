# video.py - 영상 입력 파서
"""
영상 입력 파서 - 원본 데이터를 그대로 전달

이 파서는 영상의 '의미'를 해석하지 않습니다.
단순히 영상 데이터를 추출하여 ParsedInput.attachments에 담고,
관련 메타데이터를 생성하는 책임만 가집니다.
"""

import base64
import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class VideoParser(BaseInputParser):
    """
    영상 입력을 처리하는 파서

    지원 형식:
    - mp4, avi, mov, webm, mkv
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        영상을 파싱하여 원본 데이터를 attachments에 추가합니다.
        """
        try:
            final_attachments = list(attachments) if attachments else []
            video_data, video_format, filename = await self._extract_video_data(raw_input, final_attachments)

            # 영상을 attachments에 추가 (중복 방지)
            if video_data and not any(att.get("mime", "").startswith("video/") for att in final_attachments):
                final_attachments.append(
                    {
                        "filename": filename or f"video.{video_format or 'bin'}",
                        "mime": f"video/{video_format or 'unknown'}",
                        "content_base64": base64.b64encode(video_data).decode("utf-8"),
                    }
                )

            text = ""
            if isinstance(raw_input, str) and not raw_input.startswith("data:video"):
                text = raw_input

            return ParsedInput(
                text=text,
                input_type="video",
                source="user",
                timestamp=datetime.now(),
                language=None,
                intent=None,
                attachments=final_attachments,
                parser_metadata={"format": video_format, "video_bytes": len(video_data) if video_data else 0},
            )

        except Exception as e:
            logger.error(f"Video parsing failed: {e}")
            # 의미없는 fallback 대신 실제 에러 발생
            raise ValueError(f"Video parsing failed: {str(e)}")

    async def _extract_video_data(self, raw_input: Any, attachments: list) -> (bytes | None, str | None, str | None):
        """영상 데이터, 포맷, 파일명을 추출"""
        # 첨부파일에서 찾기
        for att in attachments:
            if isinstance(att, dict):
                mime = att.get("mime", "")
                if mime.startswith("video/"):
                    content = att.get("content_base64") or att.get("data")
                    if content:
                        data = base64.b64decode(content) if isinstance(content, str) else content
                        fmt = mime.split("/")[-1]
                        fname = att.get("filename")
                        return data, fmt, fname

        # 직접 바이트 데이터
        if isinstance(raw_input, bytes):
            fmt = self._detect_format(raw_input)
            return raw_input, fmt, f"video.{fmt}"

        # Base64 문자열
        if isinstance(raw_input, str) and raw_input.startswith("data:video"):
            header, b64_data = raw_input.split(",", 1)
            fmt = header.split("/")[1].split(";")[0]
            return base64.b64decode(b64_data), fmt, f"video.{fmt}"

        return None, None, None

    def _detect_format(self, data: bytes) -> str:
        """간단한 영상 포맷 감지"""
        if data[4:8] in (b"ftypmp42", b"ftypisom", b"ftypavc1"):
            return "mp4"
        if data.startswith(b"RIFF") and data[8:12] == b"AVI ":
            return "avi"
        if data[4:8] == b"ftypqt":
            return "mov"
        if data.startswith(b"\x1aE\xdf\xa3"):
            return "webm"
        return "unknown"

    def can_parse(self, raw_input: Any) -> bool:
        """영상 데이터인지 확인"""
        if isinstance(raw_input, bytes):
            return self._detect_format(raw_input) != "unknown"
        if isinstance(raw_input, str) and raw_input.startswith("data:video"):
            return True
        return False
