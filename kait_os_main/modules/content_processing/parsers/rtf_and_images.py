from __future__ import annotations

import io

from .base import ParserResult


class RtfParser:
    name = "rtf"
    priority = 15

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".rtf"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            from striprtf.striprtf import rtf_to_text  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        from striprtf.striprtf import rtf_to_text

        return ParserResult(text=rtf_to_text(content.decode("utf-8", errors="replace")), mime_hint="application/rtf")


class ImageOcrParser:
    name = "image_ocr"
    priority = 5

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import pytesseract  # noqa: F401
            from PIL import Image  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        import pytesseract
        from PIL import Image

        try:
            img = Image.open(io.BytesIO(content))
            text = pytesseract.image_to_string(img)
        except Exception:
            text = ""
        mime_hint = f"image/{filename.lower().split('.')[-1]}"
        return ParserResult(text=text or "", mime_hint=mime_hint)
