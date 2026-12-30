# document.py - 문서 입력 파서
"""
문서 입력 파서 - PDF, Word, Excel 등의 문서 처리

문서 파일을 텍스트로 변환하는 파서입니다.
기본적으로 메타데이터만 제공하며,
추후 실제 문서 파싱 라이브러리 통합 가능합니다.
"""

import logging
from datetime import datetime
from typing import Any

from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class DocumentParser(BaseInputParser):
    """
    문서 입력을 처리하는 파서

    지원 형식:
    - PDF, DOC, DOCX, XLS, XLSX, PPT, PPTX
    - TXT, MD, CSV
    """

    def __init__(self):
        # 추후 문서 파싱 라이브러리 초기화
        pass

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        문서를 파싱하여 텍스트 추출

        현재는 기본 메타데이터만 제공합니다.
        """
        try:
            # 문서 정보 추출
            doc_info = await self._extract_document_info(raw_input, attachments)

            # 사용자가 함께 보낸 메시지
            user_text = ""
            if isinstance(raw_input, str):
                user_text = raw_input

            # 문서 설명 텍스트 생성
            if doc_info:
                text = f"[{doc_info['format']} 문서 첨부: {doc_info.get('filename', 'untitled')}]"
                if user_text:
                    text = f"{user_text}\n{text}"
            else:
                text = user_text or "[문서 첨부]"

            return ParsedInput(
                text=text,
                input_type="document",
                source="user",
                timestamp=datetime.now(),
                language="ko",
                intent="document_share",
                parser_metadata=doc_info or {},
            )

        except Exception as e:
            logger.error(f"Document parsing failed: {e}")
            # 의미없는 fallback 대신 실제 에러 발생
            raise ValueError(f"Document parsing failed: {str(e)}")

    async def _extract_document_info(self, raw_input: Any, attachments: list | None) -> dict:
        """문서 메타데이터 추출"""
        doc_info = {}

        if attachments:
            for att in attachments:
                if isinstance(att, dict):
                    mime = att.get("mime", "")
                    filename = att.get("filename", "")

                    # 문서 타입 확인
                    if self._is_document_mime(mime):
                        doc_info = {"format": self._get_format_from_mime(mime), "mime": mime, "filename": filename}
                        break

                    # 파일 확장자로 확인
                    elif filename:
                        ext = filename.lower().split(".")[-1] if "." in filename else ""
                        if ext in ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv"]:
                            doc_info = {"format": ext.upper(), "filename": filename}
                            break

        return doc_info

    def _is_document_mime(self, mime: str) -> bool:
        """문서 MIME 타입인지 확인"""
        return mime in [
            "application/pdf",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.ms-excel",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-powerpoint",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "text/plain",
            "text/markdown",
            "text/csv",
        ]

    def _get_format_from_mime(self, mime: str) -> str:
        """MIME 타입에서 포맷 추출"""
        mime_map = {
            "application/pdf": "PDF",
            "application/msword": "DOC",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
            "application/vnd.ms-excel": "XLS",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "XLSX",
            "application/vnd.ms-powerpoint": "PPT",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PPTX",
            "text/plain": "TXT",
            "text/markdown": "MD",
            "text/csv": "CSV",
        }
        return mime_map.get(mime, "Document")

    def can_parse(self, raw_input: Any) -> bool:
        """문서 데이터인지 확인"""
        # PDF 매직 바이트
        if isinstance(raw_input, bytes):
            if raw_input.startswith(b"%PDF"):
                return True
        return False
