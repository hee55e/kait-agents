"""
Tesseract OCR Provider

Uses Tesseract OCR engine for local text extraction.
Open-source and free, no API key required.

Reference: https://github.com/tesseract-ocr/tesseract
"""

import asyncio

from kait_os_main.core.ocr_direct.base import (
    BaseOCRProvider,
    OCRBlock,
    OCRBoundingBox,
    OCRResult,
)


class TesseractOCRProvider(BaseOCRProvider):
    """
    Tesseract OCR provider.

    Features:
    - Open-source and free
    - No API key required
    - Multi-language support (requires language data files)
    - Can run fully offline
    """

    def __init__(self, api_key: str = None, tesseract_cmd: str = None, **kwargs):
        super().__init__(api_key, **kwargs)
        self.tesseract_cmd = tesseract_cmd

    @property
    def provider_name(self) -> str:
        return "tesseract"

    @property
    def supports_language_detection(self) -> bool:
        return False  # Tesseract needs language hint

    # Public OCR aliases are adapter inputs, not Tesseract traineddata names.
    _LANGUAGE_CODES = {
        "en": "eng", "ko": "kor", "ja": "jpn", "zh-CN": "chi_sim", "zh-TW": "chi_tra",
        "es": "spa", "fr": "fra", "de": "deu", "ru": "rus", "ar": "ara",
    }

    @property
    def supported_languages(self) -> list[str]:
        return list(self._LANGUAGE_CODES)

    def _configure_tesseract(self):
        """Configure pytesseract"""
        try:
            import pytesseract

            if self.tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = self.tesseract_cmd

            return pytesseract
        except ImportError:
            raise ImportError(
                "pytesseract package required. "
                "Install with: pip install pytesseract\n"
                "Also install Tesseract OCR: https://github.com/tesseract-ocr/tesseract"
            )

    async def extract_text(self, image: bytes | str, languages: list[str] | None = None, **kwargs) -> OCRResult:
        """
        Extract text from image using Tesseract.

        Args:
            image: Image bytes or file path
            languages: Public OCR aliases (e.g., ["en", "ko"]) or installed
                       Tesseract codes (e.g., ["eng", "kor"]); auto is unsupported.
        """
        codes = [code for language in (languages or ["eng"]) for code in language.split("+")]
        if any(code.lower() == "auto" for code in codes):
            raise ValueError("Tesseract does not support auto language detection; supply installed language codes")
        lang = "+".join(self._LANGUAGE_CODES.get(code, code) for code in codes)
        pytesseract = self._configure_tesseract()

        # Prepare image
        from io import BytesIO

        from PIL import Image

        if isinstance(image, str):
            pil_image = Image.open(image)
        else:
            pil_image = Image.open(BytesIO(image))

        loop = asyncio.get_event_loop()

        # Get full text
        full_text = await loop.run_in_executor(None, lambda: pytesseract.image_to_string(pil_image, lang=lang))

        # Get detailed data with bounding boxes
        data = await loop.run_in_executor(
            None, lambda: pytesseract.image_to_data(pil_image, lang=lang, output_type=pytesseract.Output.DICT)
        )

        # Process blocks
        blocks = []
        confidences = []

        n_boxes = len(data["text"])
        for i in range(n_boxes):
            text = data["text"][i].strip()
            if not text:
                continue

            conf = float(data["conf"][i])
            if conf < 0:  # Tesseract uses -1 for invalid
                conf = 0

            confidences.append(conf / 100)  # Normalize to 0-1

            bbox = OCRBoundingBox(
                x=data["left"][i],
                y=data["top"][i],
                width=data["width"][i],
                height=data["height"][i],
            )

            # Determine block type based on level
            level = data["level"][i]
            if level == 5:
                block_type = "word"
            elif level == 4:
                block_type = "line"
            elif level == 3:
                block_type = "paragraph"
            else:
                block_type = "block"

            blocks.append(
                OCRBlock(
                    text=text,
                    confidence=conf / 100,
                    bounding_box=bbox,
                    block_type=block_type,
                )
            )

        # Calculate overall confidence
        overall_confidence = sum(confidences) / len(confidences) if confidences else 0.0

        return OCRResult(
            text=full_text.strip(),
            confidence=overall_confidence,
            blocks=blocks,
            languages_detected=languages or ["eng"],
            metadata={
                "provider": self.provider_name,
                "tesseract_lang": lang,
            },
        )

    async def extract_text_from_pdf(
        self, pdf: bytes | str, pages: list[int] | None = None, languages: list[str] | None = None, **kwargs
    ) -> list[OCRResult]:
        """Extract text from PDF using Tesseract"""
        try:
            from pdf2image import convert_from_bytes, convert_from_path
        except ImportError:
            raise ImportError("pdf2image package required for PDF OCR. Install with: pip install pdf2image")

        # Convert PDF to images
        if isinstance(pdf, str):
            images = convert_from_path(pdf)
        else:
            images = convert_from_bytes(pdf)

        # Filter pages if specified
        if pages:
            images = [images[i] for i in pages if i < len(images)]

        # OCR each page
        results = []
        for img in images:
            # Convert PIL Image to bytes
            from io import BytesIO

            buffer = BytesIO()
            img.save(buffer, format="PNG")
            img_bytes = buffer.getvalue()

            result = await self.extract_text(img_bytes, languages=languages, **kwargs)
            results.append(result)

        return results
