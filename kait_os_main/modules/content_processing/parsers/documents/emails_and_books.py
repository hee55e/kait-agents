from __future__ import annotations

import io

from ..base import ParserResult


class EmlParser:
    name = "eml"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".eml"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import email  # noqa: F401

            import bs4  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import email

        from bs4 import BeautifulSoup

        msg = email.message_from_bytes(content)
        texts: list[str] = []
        subject = msg.get("Subject")
        if subject:
            texts.append(f"Subject: {subject}")
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    texts.append(
                        part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
                    )
                except Exception:
                    continue
            elif ctype == "text/html":
                try:
                    soup = BeautifulSoup(part.get_payload(decode=True), "html.parser")
                    texts.append(soup.get_text("\n"))
                except Exception:
                    continue
        return ParserResult(text="\n".join(texts), mime_hint="message/rfc822")


class EpubParser:
    name = "epub"
    priority = 15

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".epub"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import bs4  # noqa: F401
            from ebooklib import epub  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        from bs4 import BeautifulSoup
        from ebooklib import epub

        book = epub.read_epub(io.BytesIO(content))
        parts: list[str] = []
        for item in book.get_items():
            try:
                # 9 is DOCUMENT type in ebooklib enums
                if getattr(item, "get_type", lambda: None)() == 9:
                    soup = BeautifulSoup(item.get_content(), "html.parser")
                    parts.append(soup.get_text("\n"))
            except Exception:
                continue
        return ParserResult(text="\n".join(parts), mime_hint="application/epub+zip")


class MsgParser:
    name = "msg"
    priority = 15

    @classmethod
    def supported_extensions(cls):
        return {".msg"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import extract_msg  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import os
        import tempfile

        import extract_msg

        # extract_msg currently expects a path; write to a temp file safely
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = os.path.join(tmpdir, "_tmp_msg.msg")
            with open(tmp_path, "wb") as f:
                f.write(content)
            msg = extract_msg.Message(tmp_path)
            parts = []
            try:
                if msg.subject:
                    parts.append(f"Subject: {msg.subject}")
            except Exception:
                pass
            try:
                if msg.body:
                    parts.append(msg.body)
            except Exception:
                pass
            return ParserResult(text="\n".join(parts), mime_hint="application/vnd.ms-outlook")
