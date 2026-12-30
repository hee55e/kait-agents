"""
Image Editing Direct - Base Interfaces

이미지 편집 Provider를 위한 추상화 레이어.
다양한 백엔드(OpenAI, Stability, Google 등)를 통합 인터페이스로 제공합니다.

핵심 추상화:
- 사용자가 마스크를 한 번 그리면
- 시스템이 각 Provider의 요구 형식으로 자동 변환
- 동일한 입력이 모든 Provider에서 올바르게 작동
"""

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# =============================================================================
# Enums
# =============================================================================


class ImageEditOperation(str, Enum):
    """지원하는 이미지 편집 작업"""

    # === 영역 기반 편집 ===
    INPAINT = "inpaint"  # 마스크 영역 재생성
    OUTPAINT = "outpaint"  # 이미지 외부 확장 (캔버스 확장)

    # === 분리/분해 ===
    SEGMENT = "segment"  # 객체/배경 분리 마스크 생성
    REMOVE_BG = "remove_bg"  # 배경 제거 (투명)
    LAYER_DECOMPOSE = "layer"  # RGBA 레이어 분해

    # === 객체 편집 ===
    REMOVE_OBJECT = "remove_obj"  # 객체 제거 + 배경 채우기

    # === 전체 이미지 변환 ===
    IMG2IMG = "img2img"  # 스타일/컨셉 변환
    UPSCALE = "upscale"  # 해상도 증가
    RESTORE_FACE = "face"  # 얼굴 복원
    COLORIZE = "colorize"  # 흑백 → 컬러


class MaskFormat(str, Enum):
    """
    마스크 해석 방식

    KAIT 표준: WHITE_EDIT (흰색 = 수정할 영역)
    Provider별로 요구 형식이 다르므로 자동 변환됨
    """

    WHITE_EDIT = "white_edit"  # 흰색 = 수정할 영역 (대부분)
    BLACK_EDIT = "black_edit"  # 검은색 = 수정할 영역
    TRANSPARENT_EDIT = "transparent"  # 투명 = 수정할 영역 (DALL-E)


class ImageFormat(str, Enum):
    """지원 이미지 포맷"""

    PNG = "png"
    JPEG = "jpeg"
    JPG = "jpg"
    WEBP = "webp"
    GIF = "gif"


# =============================================================================
# Dataclasses
# =============================================================================


@dataclass
class LayerInfo:
    """
    레이어 분해 결과

    이미지를 여러 RGBA 레이어로 분해했을 때 각 레이어의 정보
    """

    image: bytes  # RGBA 이미지 bytes
    index: int  # 레이어 순서 (0 = 최하단)
    name: str | None = None
    opacity: float = 1.0
    blend_mode: str = "normal"

    # 레이어의 바운딩 박스 (원본 이미지 기준)
    bounds: tuple[int, int, int, int] | None = None  # (x, y, width, height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "opacity": self.opacity,
            "blend_mode": self.blend_mode,
            "bounds": self.bounds,
            "image_size": len(self.image),
        }


@dataclass
class SegmentInfo:
    """
    세그먼테이션 결과

    이미지에서 객체/영역을 분할했을 때 각 세그먼트의 정보
    """

    mask: bytes  # 바이너리 마스크 (흰색 = 해당 영역)
    label: str | None = None
    confidence: float = 1.0

    # 세그먼트의 바운딩 박스
    bounds: tuple[int, int, int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "confidence": self.confidence,
            "bounds": self.bounds,
            "mask_size": len(self.mask),
        }


@dataclass
class ImageEditResult:
    """이미지 편집 결과"""

    # 결과 이미지 (단일 또는 다중)
    images: list[bytes]

    # 생성된 마스크 (segmentation 등)
    masks: list[bytes] | None = None

    # 세그먼테이션 결과
    segments: list[SegmentInfo] | None = None

    # 레이어 분해 시 레이어 정보
    layers: list[LayerInfo] | None = None

    # 수정된 프롬프트 (DALL-E 등에서 반환)
    revised_prompt: str | None = None

    # Provider별 메타데이터
    metadata: dict[str, Any] = field(default_factory=dict)

    # 처리 시간 (초)
    processing_time: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_count": len(self.images),
            "has_masks": self.masks is not None and len(self.masks) > 0,
            "segment_count": len(self.segments) if self.segments else 0,
            "layer_count": len(self.layers) if self.layers else 0,
            "revised_prompt": self.revised_prompt,
            "processing_time": self.processing_time,
            "metadata": self.metadata,
        }

    @property
    def primary_image(self) -> bytes | None:
        """첫 번째 결과 이미지"""
        return self.images[0] if self.images else None


@dataclass
class ProviderConstraints:
    """Provider별 제약 조건"""

    max_width: int = 4096
    max_height: int = 4096
    min_width: int = 64
    min_height: int = 64

    # 정사각형만 지원하는 경우 (DALL-E 등)
    requires_square: bool = False

    # 지원하는 이미지 포맷
    supported_formats: list[str] = field(default_factory=lambda: ["png", "jpg", "jpeg", "webp"])

    # 최대 파일 크기 (bytes, None = 무제한)
    max_file_size: int | None = None

    # 이미지 크기 배수 제약 (예: 64의 배수)
    size_multiple: int | None = None

    def validate_size(self, width: int, height: int) -> tuple[bool, str | None]:
        """이미지 크기 유효성 검증"""
        if width < self.min_width or height < self.min_height:
            return False, f"Image too small: {width}x{height}, minimum: {self.min_width}x{self.min_height}"

        if width > self.max_width or height > self.max_height:
            return False, f"Image too large: {width}x{height}, maximum: {self.max_width}x{self.max_height}"

        if self.requires_square and width != height:
            return False, f"Image must be square, got: {width}x{height}"

        if self.size_multiple:
            if width % self.size_multiple != 0 or height % self.size_multiple != 0:
                return False, f"Image dimensions must be multiple of {self.size_multiple}, got: {width}x{height}"

        return True, None


# =============================================================================
# Exceptions
# =============================================================================


class ImageEditingError(Exception):
    """Base exception for image editing errors"""

    pass


class UnsupportedOperationError(ImageEditingError):
    """Provider가 해당 operation을 지원하지 않음"""

    def __init__(self, provider: str, operation: ImageEditOperation, supported: list[ImageEditOperation]):
        self.provider = provider
        self.operation = operation
        self.supported = supported
        super().__init__(
            f"{provider} does not support '{operation.value}'. Supported operations: {[op.value for op in supported]}"
        )


class ImageConstraintError(ImageEditingError):
    """이미지가 Provider 제약을 만족하지 않음"""

    pass


class ProviderAPIError(ImageEditingError):
    """Provider API 호출 실패"""

    def __init__(self, provider: str, status_code: int | None, message: str):
        self.provider = provider
        self.status_code = status_code
        super().__init__(f"[{provider}] API error ({status_code}): {message}")


# =============================================================================
# Base Provider
# =============================================================================


class BaseImageEditingProvider(ABC):
    """
    이미지 편집 Provider 기본 클래스

    모든 Provider는 이 클래스를 상속하여 구현합니다.
    핵심 책임:
    1. 지원 operation 명시
    2. 마스크 형식 명시 (자동 변환됨)
    3. edit() 메서드 구현
    """

    # 클래스 레벨 manifest 캐시
    _manifest_cache: dict[str, dict[str, Any]] = {}

    def __init__(self, api_key: str | None = None, **kwargs):
        self.api_key = api_key
        self.config = kwargs

    # -------------------------------------------------------------------------
    # Abstract Properties (구현 필수)
    # -------------------------------------------------------------------------

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Provider 고유 식별자 (예: 'stability', plugin provider id)"""
        pass

    @property
    @abstractmethod
    def supported_operations(self) -> set[ImageEditOperation]:
        """이 Provider가 지원하는 작업 목록"""
        pass

    # -------------------------------------------------------------------------
    # Optional Properties (오버라이드 가능)
    # -------------------------------------------------------------------------

    @property
    def mask_format(self) -> MaskFormat:
        """
        마스크 해석 방식

        기본값: WHITE_EDIT (흰색 = 수정할 영역)
        DALL-E 등 투명 방식은 TRANSPARENT_EDIT로 오버라이드
        """
        return MaskFormat.WHITE_EDIT

    @property
    def constraints(self) -> ProviderConstraints:
        """Provider 제약 조건"""
        return ProviderConstraints()

    @property
    def display_name(self) -> str:
        """UI에 표시할 이름"""
        return self.provider_name.replace("_", " ").title()

    # -------------------------------------------------------------------------
    # Abstract Methods (구현 필수)
    # -------------------------------------------------------------------------

    @abstractmethod
    async def edit(
        self,
        operation: ImageEditOperation,
        image: bytes,
        *,
        mask: bytes | None = None,
        prompt: str | None = None,
        negative_prompt: str | None = None,
        strength: float = 0.8,
        num_outputs: int = 1,
        num_layers: int | None = None,
        scale: float | None = None,
        **kwargs,
    ) -> ImageEditResult:
        """
        이미지 편집 실행

        Args:
            operation: 수행할 작업
            image: 원본 이미지 bytes (KAIT에서 리사이즈/포맷 변환 완료)
            mask: 마스크 이미지 (Provider 형식으로 자동 변환됨)
            prompt: 편집 프롬프트
            negative_prompt: 제외할 요소
            strength: 원본 유지 정도 (0=원본, 1=완전 변환)
            num_outputs: 생성할 이미지 수
            num_layers: 레이어 분해 수 (layer 작업용)
            scale: 스케일 배율 (upscale 작업용)
            **kwargs: Provider별 추가 옵션

        Returns:
            ImageEditResult

        Raises:
            UnsupportedOperationError: 지원하지 않는 작업
            ImageConstraintError: 이미지 제약 위반
            ProviderAPIError: API 호출 실패
        """
        pass

    # -------------------------------------------------------------------------
    # Utility Methods
    # -------------------------------------------------------------------------

    def supports(self, operation: ImageEditOperation) -> bool:
        """특정 작업 지원 여부"""
        return operation in self.supported_operations

    def validate_operation(self, operation: ImageEditOperation) -> None:
        """작업 지원 여부 검증, 미지원 시 예외 발생"""
        if not self.supports(operation):
            raise UnsupportedOperationError(
                provider=self.provider_name, operation=operation, supported=list(self.supported_operations)
            )

    def _get_manifest(self) -> dict[str, Any] | None:
        """
        Provider manifest.json 로드 (캐싱)

        manifest는 providers/{provider_name}/manifest.json에 위치
        """
        if self.provider_name in self._manifest_cache:
            return self._manifest_cache[self.provider_name]

        manifest_path = Path(__file__).parent / "providers" / self.provider_name.split("_")[0] / "manifest.json"

        if not manifest_path.exists():
            logger.debug(f"[{self.provider_name}] Manifest not found: {manifest_path}")
            self._manifest_cache[self.provider_name] = None
            return None

        try:
            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)
                self._manifest_cache[self.provider_name] = manifest
                logger.debug(f"[{self.provider_name}] Manifest loaded")
                return manifest
        except Exception as e:
            logger.warning(f"[{self.provider_name}] Failed to load manifest: {e}")
            self._manifest_cache[self.provider_name] = None
            return None

    def __repr__(self) -> str:
        ops = [op.value for op in self.supported_operations]
        return f"<{self.__class__.__name__} provider={self.provider_name} operations={ops}>"
