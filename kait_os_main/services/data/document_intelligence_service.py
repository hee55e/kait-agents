from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from kait_os_main.modules.content_processing.parsers import UniversalFileParser
from kait_os_main.services.system.storage_factory import get_storage_router


@dataclass
class DocumentParseResult:
    filename: str
    mime_hint: str
    text: str
    metadata: dict[str, Any]
    document: dict[str, Any] | None = None


class DocumentIntelligenceService:
    """High-level wrapper that turns arbitrary files into normalized text blocks.

    - Uses UniversalFileParser underneath (soft deps, robust fallbacks)
    - Provides helpers to render context-ready blocks
    """

    def parse_bytes(self, filename: str, content: bytes) -> DocumentParseResult:
        result = UniversalFileParser.parse_result(filename, content)
        meta: dict[str, Any] = dict(result.metadata or {})
        meta.setdefault("length", len(result.text or ""))
        document = meta.get("document") if isinstance(meta.get("document"), dict) else None
        return DocumentParseResult(
            filename=filename,
            mime_hint=result.mime_hint,
            text=result.text or "",
            metadata=meta,
            document=document,
        )

    async def parse_url(self, url: str, filename_hint: str | None = None) -> DocumentParseResult:
        """Parse a URL. Supports:
        - local static files served under /files (via abstract storage)
        - remote web pages / YouTube links via URL parsers
        """
        try:
            if url.startswith("/files/"):
                # Map to abstract storage 'files' domain
                import os

                # url is like /files/subdir/file.txt -> relative is subdir/file.txt
                relative_path = url.replace("/files/", "", 1).lstrip("/")
                
                try:
                    storage = get_storage_router().get_storage("files")
                    if await storage.exists(relative_path):
                        raw = await storage.read_bytes(relative_path)
                        name = filename_hint or os.path.basename(relative_path)
                        return self.parse_bytes(name, raw)
                except Exception:
                    # 스토리지 읽기 실패 - URL fallback으로 진행
                    pass
            
            # Fallback to URL parser via pseudo extension routing.
            # URL parsing may perform blocking network IO, so keep it off the event loop.
            from kait_os_main.services.data.file_parser_service import FileParserService

            text, mime = await asyncio.to_thread(FileParserService.parse_url, url)
            return DocumentParseResult(
                filename=filename_hint or url,
                mime_hint=mime or "text/plain",
                text=text or "",
                metadata={"source": url},
            )
        except Exception as e:
            return DocumentParseResult(
                filename=filename_hint or url,
                mime_hint="text/plain",
                text=f"[URL parse failed] {e}",
                metadata={"source": url},
            )

    def to_context_block(
        self,
        result: DocumentParseResult,
        include_header: bool = True,
        max_chars: int | None = None,
    ) -> str:
        """Render a document parse result into a context string block.

        - include_header: prepend filename/mime header
        - max_chars: optional cap to protect context size (None = no cap)
        """
        body = (
            result.text
            if max_chars is None
            else (result.text[:max_chars] + ("..." if len(result.text) > max_chars else ""))
        )
        if include_header:
            header = f"--- [첨부문서 전체] {result.filename} ({result.mime_hint}) ---"
            return f"{header}\n{body}" if body else header
        return body


document_intelligence_service = DocumentIntelligenceService()
