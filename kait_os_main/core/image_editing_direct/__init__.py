"""
Image Editing Direct

다양한 이미지 편집 Provider를 통합 인터페이스로 제공하는 추상화 레이어.

핵심 추상화:
- 사용자가 마스크를 한 번 그리면
- 시스템이 각 Provider의 요구 형식으로 자동 변환
- 동일한 입력이 OpenAI/Google/Stability 등 모든 Provider에서 올바르게 작동

지원 Operation:
- inpaint: 마스크 영역 재생성
- outpaint: 이미지 외부 확장
- segment: 객체/배경 분리
- remove_bg: 배경 제거
- layer: 레이어 분해 (Qwen)
- remove_obj: 객체 제거
- img2img: 스타일 변환
- upscale: 해상도 증가
- face: 얼굴 복원
- colorize: 흑백→컬러

Usage:
    from kait_os_main.core.image_editing_direct import (
        edit_image,
        ImageEditOperation,
        get_provider,
        get_provider_for_operation,
    )

    # High-Level API (자동 Provider 선택 + 정규화)
    result = await edit_image(
        ImageEditOperation.INPAINT,
        image_bytes,
        mask=mask_bytes,
        prompt="Replace with flowers"
    )

    # Provider 직접 사용
    provider = get_provider("stability", api_key="...")
    result = await provider.edit(
        ImageEditOperation.INPAINT,
        image,
        mask=mask,
        prompt="..."
    )
"""

# Base types
from .base import (
    # Base class
    BaseImageEditingProvider,
    ImageConstraintError,
    # Exceptions
    ImageEditingError,
    # Enums
    ImageEditOperation,
    # Dataclasses
    ImageEditResult,
    ImageFormat,
    LayerInfo,
    MaskFormat,
    ProviderAPIError,
    ProviderConstraints,
    SegmentInfo,
    UnsupportedOperationError,
)

# Factory functions
from .factory import (
    edit_image,
    get_provider,
    get_provider_for_operation,
    get_provider_info,
    list_providers,
    list_providers_for_operation,
)

# Utilities
from .utils import ImageResizer, MaskNormalizer

__all__ = [
    # Enums
    "ImageEditOperation",
    "MaskFormat",
    "ImageFormat",
    # Dataclasses
    "ImageEditResult",
    "LayerInfo",
    "SegmentInfo",
    "ProviderConstraints",
    # Base class
    "BaseImageEditingProvider",
    # Exceptions
    "ImageEditingError",
    "UnsupportedOperationError",
    "ImageConstraintError",
    "ProviderAPIError",
    # Factory
    "get_provider",
    "get_provider_for_operation",
    "list_providers",
    "list_providers_for_operation",
    "get_provider_info",
    "edit_image",
    # Utilities
    "MaskNormalizer",
    "ImageResizer",
]
