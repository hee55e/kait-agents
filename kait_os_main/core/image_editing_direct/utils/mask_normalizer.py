"""
Mask Normalizer

마스크 형식 정규화 유틸리티.

핵심 역할:
- KAIT 표준 마스크 (흰색=수정) → Provider별 형식으로 자동 변환
- 사용자는 한 번만 마스크를 그리면 모든 Provider에서 작동

KAIT 표준:
- 흰색 (255) = 수정할 영역
- 검은색 (0) = 유지할 영역

Provider별 요구 형식:
- Stability AI, Google Imagen: 흰색 = 수정 (표준과 동일)
- OpenAI DALL-E: 투명 = 수정 (변환 필요)
- 일부 모델: 검은색 = 수정 (반전 필요)
"""

import io
import logging

try:
    from PIL import Image, ImageOps

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from ..base import MaskFormat

logger = logging.getLogger(__name__)


class MaskNormalizer:
    """
    마스크 형식 정규화

    Usage:
        # Provider의 mask_format에 맞게 자동 변환
        converted_mask = MaskNormalizer.to_provider_format(
            mask=user_drawn_mask,
            target_format=provider.mask_format
        )
    """

    @staticmethod
    def _ensure_pil() -> None:
        """PIL 설치 확인"""
        if not PIL_AVAILABLE:
            raise ImportError("Pillow is required for mask operations. Install with: pip install Pillow")

    @staticmethod
    def to_provider_format(mask: bytes, target_format: MaskFormat, *, preserve_alpha: bool = False) -> bytes:
        """
        KAIT 표준 마스크 → Provider 형식 변환

        Args:
            mask: KAIT 표준 마스크 (흰색=수정)
            target_format: 대상 Provider의 마스크 형식
            preserve_alpha: RGBA 마스크의 알파 채널 보존 여부

        Returns:
            변환된 마스크 bytes (PNG 포맷)

        Example:
            # DALL-E용 투명 마스크로 변환
            dalle_mask = MaskNormalizer.to_provider_format(
                user_mask,
                MaskFormat.TRANSPARENT_EDIT
            )
        """
        MaskNormalizer._ensure_pil()

        img = Image.open(io.BytesIO(mask))

        if target_format == MaskFormat.WHITE_EDIT:
            # KAIT 표준과 동일 - 변환 불필요
            # 단, 그레이스케일로 정규화
            if img.mode != "L":
                img = img.convert("L")
            return MaskNormalizer._to_png_bytes(img)

        elif target_format == MaskFormat.BLACK_EDIT:
            # 반전: 흰색↔검은색
            gray = img.convert("L")
            inverted = ImageOps.invert(gray)
            return MaskNormalizer._to_png_bytes(inverted)

        elif target_format == MaskFormat.TRANSPARENT_EDIT:
            # DALL-E 방식: 흰색 영역 → 투명
            return MaskNormalizer._to_transparent_mask(img)

        # 알 수 없는 형식은 원본 반환
        logger.warning(f"Unknown mask format: {target_format}, returning original")
        return mask

    @staticmethod
    def _to_transparent_mask(img: Image.Image) -> bytes:
        """
        흰색 영역을 투명으로 변환 (DALL-E 형식)

        DALL-E의 마스크 해석:
        - 투명 (alpha=0) 영역 = 수정할 부분
        - 불투명 영역 = 유지할 부분
        """
        MaskNormalizer._ensure_pil()

        rgba = img.convert("RGBA")
        data = rgba.getdata()

        # 흰색 영역을 투명으로, 검은색 영역을 불투명으로
        new_data = []
        for item in data:
            r, g, b = item[0], item[1], item[2]

            # 흰색 (수정 영역) → 투명
            if r > 200 and g > 200 and b > 200:
                new_data.append((0, 0, 0, 0))
            # 검은색 (유지 영역) → 불투명 검은색
            else:
                new_data.append((0, 0, 0, 255))

        rgba.putdata(new_data)
        return MaskNormalizer._to_png_bytes(rgba)

    @staticmethod
    def from_provider_format(mask: bytes, source_format: MaskFormat) -> bytes:
        """
        Provider 형식 → KAIT 표준 변환 (역변환)

        Provider에서 반환된 마스크를 KAIT 표준으로 변환

        Args:
            mask: Provider 형식의 마스크
            source_format: 원본 마스크의 형식

        Returns:
            KAIT 표준 마스크 (흰색=수정)
        """
        MaskNormalizer._ensure_pil()

        img = Image.open(io.BytesIO(mask))

        if source_format == MaskFormat.WHITE_EDIT:
            # 이미 표준 형식
            gray = img.convert("L")
            return MaskNormalizer._to_png_bytes(gray)

        elif source_format == MaskFormat.BLACK_EDIT:
            # 반전
            gray = img.convert("L")
            inverted = ImageOps.invert(gray)
            return MaskNormalizer._to_png_bytes(inverted)

        elif source_format == MaskFormat.TRANSPARENT_EDIT:
            # 투명 영역 → 흰색
            return MaskNormalizer._from_transparent_mask(img)

        return mask

    @staticmethod
    def _from_transparent_mask(img: Image.Image) -> bytes:
        """투명 마스크 → 흰색=수정 형식 변환"""
        MaskNormalizer._ensure_pil()

        rgba = img.convert("RGBA")
        gray = Image.new("L", rgba.size, 0)

        data = rgba.getdata()
        new_data = []

        for item in data:
            alpha = item[3] if len(item) > 3 else 255
            # 투명 → 흰색 (수정 영역)
            if alpha < 128:
                new_data.append(255)
            # 불투명 → 검은색 (유지 영역)
            else:
                new_data.append(0)

        gray.putdata(new_data)
        return MaskNormalizer._to_png_bytes(gray)

    @staticmethod
    def resize_to_match(mask: bytes, target_image: bytes) -> bytes:
        """
        마스크를 원본 이미지 크기에 맞춤

        마스크가 원본 이미지와 크기가 다를 경우 리사이즈

        Args:
            mask: 마스크 이미지
            target_image: 원본 이미지

        Returns:
            리사이즈된 마스크
        """
        MaskNormalizer._ensure_pil()

        mask_img = Image.open(io.BytesIO(mask))
        target_img = Image.open(io.BytesIO(target_image))

        if mask_img.size != target_img.size:
            logger.debug(f"Resizing mask from {mask_img.size} to {target_img.size}")
            mask_img = mask_img.resize(target_img.size, Image.Resampling.LANCZOS)

        return MaskNormalizer._to_png_bytes(mask_img)

    @staticmethod
    def get_mask_bounds(mask: bytes) -> tuple[int, int, int, int] | None:
        """
        마스크의 편집 영역 바운딩 박스 계산

        Returns:
            (x, y, width, height) 또는 편집 영역이 없으면 None
        """
        MaskNormalizer._ensure_pil()

        img = Image.open(io.BytesIO(mask)).convert("L")

        # 흰색 픽셀(수정 영역)의 바운딩 박스 찾기
        bbox = img.getbbox()

        if bbox:
            x1, y1, x2, y2 = bbox
            return (x1, y1, x2 - x1, y2 - y1)

        return None

    @staticmethod
    def create_from_selection(width: int, height: int, selection: tuple[int, int, int, int]) -> bytes:
        """
        사각형 선택 영역으로 마스크 생성

        Args:
            width: 이미지 너비
            height: 이미지 높이
            selection: (x, y, w, h) 선택 영역

        Returns:
            마스크 이미지 bytes
        """
        MaskNormalizer._ensure_pil()

        # 검은색 배경 (유지 영역)
        mask = Image.new("L", (width, height), 0)

        # 선택 영역을 흰색으로 (수정 영역)
        x, y, w, h = selection
        for px in range(x, min(x + w, width)):
            for py in range(y, min(y + h, height)):
                mask.putpixel((px, py), 255)

        return MaskNormalizer._to_png_bytes(mask)

    @staticmethod
    def apply_feather(mask: bytes, radius: int = 5) -> bytes:
        """
        마스크 경계에 페더(부드러운 블러) 적용

        자연스러운 편집 경계를 위해 마스크 가장자리를 흐리게

        Args:
            mask: 마스크 이미지
            radius: 페더 반경 (픽셀)

        Returns:
            페더 적용된 마스크
        """
        MaskNormalizer._ensure_pil()
        from PIL import ImageFilter

        img = Image.open(io.BytesIO(mask)).convert("L")
        blurred = img.filter(ImageFilter.GaussianBlur(radius=radius))

        return MaskNormalizer._to_png_bytes(blurred)

    @staticmethod
    def _to_png_bytes(img: Image.Image) -> bytes:
        """PIL Image → PNG bytes 변환"""
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    @staticmethod
    def get_coverage_ratio(mask: bytes) -> float:
        """
        마스크의 편집 영역 비율 계산

        Returns:
            0.0 ~ 1.0 (전체 이미지 대비 편집 영역 비율)
        """
        MaskNormalizer._ensure_pil()

        img = Image.open(io.BytesIO(mask)).convert("L")
        data = list(img.getdata())
        total = len(data)
        white = sum(1 for p in data if p > 128)

        return white / total if total > 0 else 0.0
