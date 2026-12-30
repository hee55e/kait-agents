"""
Image Resizer

Provider별 이미지 크기 제약에 맞게 이미지를 자동 리사이즈.

핵심 역할:
- Provider 제약 (최대/최소 크기, 정사각형 요구, 배수 제약 등) 처리
- 원본 비율 유지하면서 자동 조정
- 마스크도 동일하게 리사이즈
"""

import io
import logging

try:
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from ..base import ProviderConstraints

logger = logging.getLogger(__name__)


class ImageResizer:
    """
    Provider 제약에 맞는 이미지 리사이즈

    Usage:
        # Provider 제약에 맞게 리사이즈
        resized = ImageResizer.fit_constraints(
            image_bytes,
            provider.constraints
        )

        # 정사각형으로 변환 (DALL-E용)
        square = ImageResizer.to_square(image_bytes, 1024)
    """

    @staticmethod
    def _ensure_pil() -> None:
        """PIL 설치 확인"""
        if not PIL_AVAILABLE:
            raise ImportError("Pillow is required for image operations. Install with: pip install Pillow")

    @staticmethod
    def fit_constraints(
        image: bytes, constraints: ProviderConstraints, *, upscale: bool = False, quality: int = 95
    ) -> bytes:
        """
        Provider 제약에 맞게 이미지 리사이즈

        Args:
            image: 원본 이미지 bytes
            constraints: Provider 제약 조건
            upscale: 최소 크기보다 작을 때 확대 여부
            quality: JPEG 품질 (PNG는 무시)

        Returns:
            리사이즈된 이미지 bytes
        """
        ImageResizer._ensure_pil()

        img = Image.open(io.BytesIO(image))
        original_size = img.size
        new_size = original_size

        # 정사각형 요구 시 정사각형으로 변환
        if constraints.requires_square:
            side = max(img.size)
            # 최대 크기 제한 적용
            side = min(side, constraints.max_width, constraints.max_height)
            new_size = (side, side)
            img = ImageResizer._make_square(img, side)
        else:
            # 비율 유지하면서 최대 크기에 맞춤
            new_size = ImageResizer._calculate_fit_size(
                original_size,
                (constraints.max_width, constraints.max_height),
                (constraints.min_width, constraints.min_height) if upscale else None,
            )

        # 배수 제약 적용
        if constraints.size_multiple:
            new_size = ImageResizer._adjust_to_multiple(new_size, constraints.size_multiple)

        # 리사이즈 필요 시 수행
        if new_size != img.size:
            logger.debug(f"Resizing image from {img.size} to {new_size}")
            img = img.resize(new_size, Image.Resampling.LANCZOS)

        # PNG로 출력 (투명도 지원)
        return ImageResizer._to_bytes(img, format="PNG")

    @staticmethod
    def to_square(image: bytes, size: int, *, fill_color: tuple[int, int, int, int] = (0, 0, 0, 0)) -> bytes:
        """
        이미지를 정사각형으로 변환 (패딩 추가)

        Args:
            image: 원본 이미지
            size: 목표 정사각형 크기
            fill_color: 패딩 색상 (RGBA)

        Returns:
            정사각형 이미지
        """
        ImageResizer._ensure_pil()

        img = Image.open(io.BytesIO(image))
        result = ImageResizer._make_square(img, size, fill_color)

        return ImageResizer._to_bytes(result, format="PNG")

    @staticmethod
    def _make_square(img: Image.Image, size: int, fill_color: tuple[int, int, int, int] = (0, 0, 0, 0)) -> Image.Image:
        """이미지를 정사각형으로 변환 (내부 함수)"""
        # 원본 비율 유지하면서 리사이즈
        img.thumbnail((size, size), Image.Resampling.LANCZOS)

        # 정사각형 캔버스 생성
        square = Image.new("RGBA", (size, size), fill_color)

        # 중앙에 배치
        offset = ((size - img.size[0]) // 2, (size - img.size[1]) // 2)
        square.paste(img.convert("RGBA"), offset)

        return square

    @staticmethod
    def resize_pair(image: bytes, mask: bytes, constraints: ProviderConstraints) -> tuple[bytes, bytes]:
        """
        이미지와 마스크를 동일한 크기로 리사이즈

        Args:
            image: 원본 이미지
            mask: 마스크 이미지
            constraints: Provider 제약 조건

        Returns:
            (리사이즈된 이미지, 리사이즈된 마스크)
        """
        ImageResizer._ensure_pil()

        # 먼저 이미지 리사이즈
        resized_image = ImageResizer.fit_constraints(image, constraints)

        # 리사이즈된 이미지 크기 확인
        img = Image.open(io.BytesIO(resized_image))
        target_size = img.size

        # 마스크를 동일한 크기로 리사이즈
        mask_img = Image.open(io.BytesIO(mask))
        if mask_img.size != target_size:
            mask_img = mask_img.resize(target_size, Image.Resampling.LANCZOS)

        resized_mask = ImageResizer._to_bytes(mask_img, format="PNG")

        return resized_image, resized_mask

    @staticmethod
    def get_size(image: bytes) -> tuple[int, int]:
        """이미지 크기 반환"""
        ImageResizer._ensure_pil()
        img = Image.open(io.BytesIO(image))
        return img.size

    @staticmethod
    def get_format(image: bytes) -> str:
        """이미지 포맷 반환"""
        ImageResizer._ensure_pil()
        img = Image.open(io.BytesIO(image))
        return img.format.lower() if img.format else "unknown"

    @staticmethod
    def convert_format(image: bytes, target_format: str = "PNG", quality: int = 95) -> bytes:
        """
        이미지 포맷 변환

        Args:
            image: 원본 이미지
            target_format: 목표 포맷 (PNG, JPEG, WEBP 등)
            quality: JPEG/WEBP 품질

        Returns:
            변환된 이미지
        """
        ImageResizer._ensure_pil()

        img = Image.open(io.BytesIO(image))

        # JPEG는 RGBA 미지원
        if target_format.upper() == "JPEG" and img.mode == "RGBA":
            # 흰색 배경으로 합성
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            img = background

        return ImageResizer._to_bytes(img, format=target_format.upper(), quality=quality)

    @staticmethod
    def crop_to_region(image: bytes, region: tuple[int, int, int, int]) -> bytes:
        """
        이미지의 특정 영역 크롭

        Args:
            image: 원본 이미지
            region: (x, y, width, height)

        Returns:
            크롭된 이미지
        """
        ImageResizer._ensure_pil()

        img = Image.open(io.BytesIO(image))
        x, y, w, h = region

        cropped = img.crop((x, y, x + w, y + h))
        return ImageResizer._to_bytes(cropped, format="PNG")

    @staticmethod
    def expand_canvas(
        image: bytes, direction: str, amount: int, fill_color: tuple[int, int, int, int] = (0, 0, 0, 0)
    ) -> tuple[bytes, tuple[int, int, int, int]]:
        """
        캔버스 확장 (Outpainting 준비)

        Args:
            image: 원본 이미지
            direction: "left", "right", "top", "bottom", "all"
            amount: 확장할 픽셀 수
            fill_color: 확장 영역 색상

        Returns:
            (확장된 이미지, 새 영역 마스크 좌표 (x, y, w, h))
        """
        ImageResizer._ensure_pil()

        img = Image.open(io.BytesIO(image)).convert("RGBA")
        w, h = img.size

        # 새 캔버스 크기 및 원본 위치 계산
        if direction == "left":
            new_w, new_h = w + amount, h
            paste_pos = (amount, 0)
            mask_region = (0, 0, amount, h)
        elif direction == "right":
            new_w, new_h = w + amount, h
            paste_pos = (0, 0)
            mask_region = (w, 0, amount, h)
        elif direction == "top":
            new_w, new_h = w, h + amount
            paste_pos = (0, amount)
            mask_region = (0, 0, w, amount)
        elif direction == "bottom":
            new_w, new_h = w, h + amount
            paste_pos = (0, 0)
            mask_region = (0, h, w, amount)
        elif direction == "all":
            new_w, new_h = w + amount * 2, h + amount * 2
            paste_pos = (amount, amount)
            # 전체 테두리가 마스크
            mask_region = (0, 0, new_w, new_h)  # 단순화
        else:
            raise ValueError(f"Invalid direction: {direction}")

        # 새 캔버스 생성 및 원본 붙이기
        expanded = Image.new("RGBA", (new_w, new_h), fill_color)
        expanded.paste(img, paste_pos)

        return ImageResizer._to_bytes(expanded, format="PNG"), mask_region

    @staticmethod
    def _calculate_fit_size(
        original: tuple[int, int], max_size: tuple[int, int], min_size: tuple[int, int] | None = None
    ) -> tuple[int, int]:
        """비율 유지하면서 최대/최소 크기에 맞는 크기 계산"""
        w, h = original
        max_w, max_h = max_size

        # 최대 크기 초과 시 축소
        if w > max_w or h > max_h:
            ratio = min(max_w / w, max_h / h)
            w = int(w * ratio)
            h = int(h * ratio)

        # 최소 크기 미달 시 확대 (옵션)
        if min_size:
            min_w, min_h = min_size
            if w < min_w or h < min_h:
                ratio = max(min_w / w, min_h / h)
                w = int(w * ratio)
                h = int(h * ratio)

        return (w, h)

    @staticmethod
    def _adjust_to_multiple(size: tuple[int, int], multiple: int) -> tuple[int, int]:
        """크기를 특정 배수로 조정 (내림)"""
        w, h = size
        return ((w // multiple) * multiple, (h // multiple) * multiple)

    @staticmethod
    def _to_bytes(img: Image.Image, format: str = "PNG", quality: int = 95) -> bytes:
        """PIL Image → bytes 변환"""
        buf = io.BytesIO()

        save_kwargs = {}
        if format.upper() in ("JPEG", "JPG", "WEBP"):
            save_kwargs["quality"] = quality

        img.save(buf, format=format, **save_kwargs)
        return buf.getvalue()
