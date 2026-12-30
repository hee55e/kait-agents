# image.py - 이미지 입력 파서
"""
이미지 입력 파서 - 원본 데이터를 그대로 전달

이 파서는 이미지의 '의미'를 해석하지 않습니다.
단순히 이미지 데이터를 추출하여 ParsedInput.attachments에 담고,
관련 메타데이터를 생성하는 책임만 가집니다.
"""

import base64
import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class ImageParser(BaseInputParser):
    """
    이미지 입력을 처리하는 파서

    지원 형식:
    - jpg, jpeg, png, gif, webp, bmp, svg
    - Base64 인코딩된 이미지 데이터
    """

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        이미지를 파싱하여 원본 데이터를 attachments에 추가합니다.
        """
        try:
            final_attachments = list(attachments) if attachments else []
            image_data, image_format, filename = await self._extract_image_data(raw_input, final_attachments)

            # 이미지를 attachments에 추가 (중복 방지)
            if image_data and not any(att.get("mime", "").startswith("image/") for att in final_attachments):
                final_attachments.append(
                    {
                        "filename": filename or f"image.{image_format or 'bin'}",
                        "mime": f"image/{image_format or 'unknown'}",
                        "content_base64": base64.b64encode(image_data).decode("utf-8"),
                    }
                )

            text = ""
            if isinstance(raw_input, list):
                text_parts = [
                    part.get("text", "") for part in raw_input if isinstance(part, dict) and part.get("type") == "text"
                ]
                text = " ".join(text_parts).strip()
            elif isinstance(raw_input, str) and not raw_input.startswith("data:image"):
                text = raw_input

            return ParsedInput(
                text=text,
                input_type="image",
                source="user",
                timestamp=datetime.now(),
                language=None,
                intent=None,
                attachments=final_attachments,
                parser_metadata={"format": image_format, "image_bytes": len(image_data) if image_data else 0},
            )

        except Exception as e:
            logger.error(f"Image parsing failed: {e}")
            # 의미없는 fallback 대신 실제 에러 발생
            raise ValueError(f"Image parsing failed: {str(e)}")

    async def _extract_image_data(self, raw_input: Any, attachments: list) -> (bytes | None, str | None, str | None):
        """이미지 데이터, 포맷, 파일명을 추출"""
        # 첨부파일에서 찾기
        for att in attachments:
            if isinstance(att, dict):
                mime = att.get("mime", "")
                if mime.startswith("image/"):
                    content = att.get("content_base64") or att.get("data")
                    if content:
                        data = base64.b64decode(content) if isinstance(content, str) else content
                        fmt = mime.split("/")[-1]
                        fname = att.get("filename")
                        return data, fmt, fname

        # raw_input에서 찾기 (멀티모달)
        if isinstance(raw_input, list):
            for part in raw_input:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = part.get("image_url", {}).get("url", "")
                    if url.startswith("data:image"):
                        header, b64_data = url.split(",", 1)
                        fmt = header.split("/")[1].split(";")[0]
                        return base64.b64decode(b64_data), fmt, f"image.{fmt}"

        # 직접 바이트 데이터
        if isinstance(raw_input, bytes):
            fmt = self._detect_format(raw_input)
            return raw_input, fmt, f"image.{fmt}"

        # Base64 문자열
        if isinstance(raw_input, str) and raw_input.startswith("data:image"):
            header, b64_data = raw_input.split(",", 1)
            fmt = header.split("/")[1].split(";")[0]
            return base64.b64decode(b64_data), fmt, f"image.{fmt}"

        return None, None, None

    def _detect_format(self, data: bytes) -> str:
        """이미지 포맷 감지"""
        if data.startswith(b"\xff\xd8\xff"):
            return "jpeg"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "png"
        if data.startswith(b"GIF8"):
            return "gif"
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return "webp"
        if data.startswith(b"BM"):
            return "bmp"
        if b"<svg" in data[:100]:
            return "svg+xml"
        return "unknown"

    def can_parse(self, raw_input: Any) -> bool:
        """이미지 데이터인지 확인"""
        if isinstance(raw_input, bytes):
            return self._detect_format(raw_input) != "unknown"
        if isinstance(raw_input, str) and raw_input.startswith("data:image"):
            return True
        if isinstance(raw_input, list):
            return any(p.get("type") == "image_url" for p in raw_input if isinstance(p, dict))
        return False
