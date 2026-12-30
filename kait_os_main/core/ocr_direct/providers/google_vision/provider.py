"""
Google Cloud Vision OCR Provider

Uses Google Cloud Vision API for text detection.
Supports multiple languages and provides detailed bounding box information.

Reference: https://cloud.google.com/vision/docs/ocr
"""

import asyncio

from kait_os_main.core.ocr_direct.base import (
    BaseOCRProvider,
    OCRBlock,
    OCRBoundingBox,
    OCRResult,
)


class GoogleVisionOCRProvider(BaseOCRProvider):
    """
    Google Cloud Vision OCR provider.

    Features:
    - High accuracy multi-language text detection
    - Detailed bounding box information
    - Document text detection (optimized for dense text)
    - Handwriting recognition
    """

    def __init__(self, api_key: str, **kwargs):
        super().__init__(api_key, **kwargs)
        self._client = None

    @property
    def provider_name(self) -> str:
        return "google_vision"

    def _get_client(self):
        """Lazy initialization of Vision client"""
        if self._client is None:
            try:
                from google.cloud import vision

                # An explicit key belongs to this client; otherwise retain SDK ADC discovery.
                if self.api_key:
                    self._client = vision.ImageAnnotatorClient(client_options={"api_key": self.api_key})
                else:
                    self._client = vision.ImageAnnotatorClient()
            except ImportError:
                raise ImportError("google-cloud-vision package required. Install with: pip install google-cloud-vision")
        return self._client

    async def extract_text(
        self, image: bytes | str, languages: list[str] | None = None, use_document_detection: bool = False, **kwargs
    ) -> OCRResult:
        """
        Extract text from image using Google Cloud Vision.

        Args:
            image: Image bytes or file path
            languages: Language hints (e.g., ["en", "ko"])
            use_document_detection: Use document text detection (better for dense text)
        """
        from google.cloud import vision

        client = self._get_client()

        # Prepare image
        if isinstance(image, str):
            with open(image, "rb") as f:
                content = f.read()
        else:
            content = image

        vision_image = vision.Image(content=content)

        # Set language hints if provided
        image_context = None
        if languages:
            image_context = vision.ImageContext(language_hints=languages)

        # Choose detection method
        loop = asyncio.get_event_loop()

        if use_document_detection:
            response = await loop.run_in_executor(
                None, lambda: client.document_text_detection(image=vision_image, image_context=image_context)
            )
        else:
            response = await loop.run_in_executor(
                None, lambda: client.text_detection(image=vision_image, image_context=image_context)
            )

        # Process response
        if response.error.message:
            raise Exception(f"Vision API error: {response.error.message}")

        # Dense-document text is authoritative even when legacy annotations are empty.
        full_text = ""
        if use_document_detection:
            document = getattr(response, "full_text_annotation", None)
            full_text = getattr(document, "text", None)
            if not isinstance(full_text, str):
                raise ValueError("Vision document response requires full_text_annotation.text as a string")
        elif response.text_annotations:
            full_text = response.text_annotations[0].description

        # Extract blocks with bounding boxes
        blocks = []
        detected_languages = set()

        for annotation in response.text_annotations[1:]:  # Skip first (full text)
            vertices = annotation.bounding_poly.vertices
            if vertices:
                x_coords = [v.x for v in vertices]
                y_coords = [v.y for v in vertices]

                bbox = OCRBoundingBox(
                    x=min(x_coords),
                    y=min(y_coords),
                    width=max(x_coords) - min(x_coords),
                    height=max(y_coords) - min(y_coords),
                    vertices=[(v.x, v.y) for v in vertices],
                )
            else:
                bbox = None

            # Get language if available
            lang = None
            if hasattr(annotation, "locale") and annotation.locale:
                lang = annotation.locale
                detected_languages.add(lang)

            blocks.append(
                OCRBlock(
                    text=annotation.description,
                    confidence=0.9,  # Vision API doesn't always provide per-word confidence
                    bounding_box=bbox,
                    block_type="word",
                    language=lang,
                )
            )

        # Calculate overall confidence
        overall_confidence = 0.9  # Default high confidence for Google Vision
        if hasattr(response, "full_text_annotation"):
            fta = response.full_text_annotation
            if hasattr(fta, "pages") and fta.pages:
                # Average confidence from pages
                confidences = []
                for page in fta.pages:
                    if hasattr(page, "confidence"):
                        confidences.append(page.confidence)
                if confidences:
                    overall_confidence = sum(confidences) / len(confidences)

        return OCRResult(
            text=full_text.strip(),
            confidence=overall_confidence,
            blocks=blocks,
            languages_detected=list(detected_languages),
            metadata={
                "provider": self.provider_name,
                "detection_type": "document" if use_document_detection else "text",
            },
        )

    async def extract_text_from_pdf(
        self, pdf: bytes | str, pages: list[int] | None = None, languages: list[str] | None = None, **kwargs
    ) -> list[OCRResult]:
        """Extract text from PDF using Google Cloud Vision"""
        # Google Vision supports PDF through async batch processing
        # For simplicity, convert to images first
        raise NotImplementedError(
            "PDF processing requires google-cloud-vision async batch API. "
            "Consider using document AI or convert PDF to images first."
        )
