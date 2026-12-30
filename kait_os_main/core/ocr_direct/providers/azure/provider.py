"""
Azure Computer Vision OCR Provider

Uses Azure Cognitive Services Computer Vision for text extraction.
Supports Read API for better accuracy with documents.

Reference: https://docs.microsoft.com/azure/cognitive-services/computer-vision/
"""

import asyncio
import math

from kait_os_main.core.ocr_direct.base import (
    BaseOCRProvider,
    OCRBlock,
    OCRBoundingBox,
    OCRResult,
)


class AzureOCRProvider(BaseOCRProvider):
    """
    Azure Computer Vision OCR provider.

    Features:
    - Read API for printed and handwritten text
    - Multi-language support
    - Line and word level detection
    - High accuracy for documents
    """

    def __init__(self, api_key: str, endpoint: str = None, **kwargs):
        super().__init__(api_key, **kwargs)
        self.endpoint = endpoint or kwargs.get("endpoint")
        if not self.endpoint:
            raise ValueError("Azure endpoint is required")
        self._client = None

    @property
    def provider_name(self) -> str:
        return "azure"

    def _get_client(self):
        """Lazy initialization of Azure client"""
        if self._client is None:
            try:
                from azure.cognitiveservices.vision.computervision import ComputerVisionClient
                from msrest.authentication import CognitiveServicesCredentials

                self._client = ComputerVisionClient(self.endpoint, CognitiveServicesCredentials(self.api_key))
            except ImportError:
                raise ImportError(
                    "azure-cognitiveservices-vision-computervision package required. "
                    "Install with: pip install azure-cognitiveservices-vision-computervision"
                )
        return self._client

    async def extract_text(self, image: bytes | str, languages: list[str] | None = None, **kwargs) -> OCRResult:
        """
        Extract text from image using Azure Read API.

        Args:
            image: Image bytes or file path
            languages: Language hints (optional, Azure auto-detects)
            poll_timeout_seconds: Positive finite local polling deadline (default 300),
                overridable here or in constructor config. Not a vendor completion SLA;
                timeout/cancellation does not terminate an in-flight synchronous SDK call.
        """
        try:
            poll_timeout = float(kwargs.get("poll_timeout_seconds", self.config.get("poll_timeout_seconds", 300)))
        except (TypeError, ValueError, OverflowError):
            raise ValueError("poll_timeout_seconds must be positive and finite") from None
        if not math.isfinite(poll_timeout) or poll_timeout <= 0:
            raise ValueError("poll_timeout_seconds must be positive and finite")
        client = self._get_client()

        # Prepare image
        if isinstance(image, str):
            with open(image, "rb") as f:
                content = f.read()
        else:
            content = image

        loop = asyncio.get_event_loop()

        # Start read operation
        from io import BytesIO

        image_stream = BytesIO(content)

        read_response = await loop.run_in_executor(None, lambda: client.read_in_stream(image_stream, raw=True))

        # Get operation location
        operation_location = read_response.headers["Operation-Location"]
        operation_id = operation_location.split("/")[-1]

        # Bound polling with the loop's monotonic clock, including SDK-await time.
        # The already-submitted remote operation and executor thread are not cancelled remotely.
        async with asyncio.timeout_at(loop.time() + poll_timeout):
            while True:
                result = await loop.run_in_executor(None, lambda: client.get_read_result(operation_id))
                status = getattr(result, "status", None)
                status = status.lower() if isinstance(status, str) else None
                if status == "succeeded":
                    break
                if status == "failed":
                    raise RuntimeError("Azure OCR operation failed")
                if status not in ("notstarted", "running"):
                    raise RuntimeError("Azure OCR returned an unknown operation status")
                await asyncio.sleep(1)

        # Only an explicit succeeded status may reach result projection.

        full_text_parts = []
        blocks = []
        detected_languages = set()

        if result.analyze_result and result.analyze_result.read_results:
            for page in result.analyze_result.read_results:
                for line in page.lines:
                    full_text_parts.append(line.text)

                    # Get bounding box
                    bbox = None
                    if line.bounding_box:
                        # Azure returns [x1,y1,x2,y2,x3,y3,x4,y4]
                        bb = line.bounding_box
                        x_coords = [bb[i] for i in range(0, 8, 2)]
                        y_coords = [bb[i] for i in range(1, 8, 2)]

                        bbox = OCRBoundingBox(
                            x=int(min(x_coords)),
                            y=int(min(y_coords)),
                            width=int(max(x_coords) - min(x_coords)),
                            height=int(max(y_coords) - min(y_coords)),
                            vertices=[(int(bb[i]), int(bb[i + 1])) for i in range(0, 8, 2)],
                        )

                    # Get language if available
                    lang = getattr(line, "language", None)
                    if lang:
                        detected_languages.add(lang)

                    blocks.append(
                        OCRBlock(
                            text=line.text,
                            confidence=getattr(line, "confidence", 0.9),
                            bounding_box=bbox,
                            block_type="line",
                            language=lang,
                        )
                    )

                    # Also add word-level blocks
                    if hasattr(line, "words"):
                        for word in line.words:
                            word_bbox = None
                            if word.bounding_box:
                                wb = word.bounding_box
                                wx = [wb[i] for i in range(0, 8, 2)]
                                wy = [wb[i] for i in range(1, 8, 2)]

                                word_bbox = OCRBoundingBox(
                                    x=int(min(wx)),
                                    y=int(min(wy)),
                                    width=int(max(wx) - min(wx)),
                                    height=int(max(wy) - min(wy)),
                                )

                            blocks.append(
                                OCRBlock(
                                    text=word.text,
                                    confidence=getattr(word, "confidence", 0.9),
                                    bounding_box=word_bbox,
                                    block_type="word",
                                )
                            )

        full_text = "\n".join(full_text_parts)

        # Calculate overall confidence
        confidences = [b.confidence for b in blocks if b.block_type == "line"]
        overall_confidence = sum(confidences) / len(confidences) if confidences else 0.9

        return OCRResult(
            text=full_text.strip(),
            confidence=overall_confidence,
            blocks=blocks,
            languages_detected=list(detected_languages),
            metadata={
                "provider": self.provider_name,
                "api": "read",
            },
        )
