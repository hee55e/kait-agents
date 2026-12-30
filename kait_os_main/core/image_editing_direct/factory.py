"""
Image Editing Provider Factory

Provider 자동 발견 및 인스턴스 생성.

KAIT의 Manifest 기반 자동 발견 패턴을 따릅니다:
- providers/{provider_name}/manifest.json에서 메타데이터 로드
- 동적 임포트로 Provider 클래스 로드
- Operation별 기본 Provider 매핑
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from .base import (
    BaseImageEditingProvider,
    ImageEditOperation,
)
from kait_os_main.core.common.registry_base import RegistryBase

if TYPE_CHECKING:
    from .base import ImageEditResult

logger = logging.getLogger(__name__)


# =============================================================================
# Provider Registry
# =============================================================================


class ProviderRegistry(RegistryBase[type[BaseImageEditingProvider]]):
    """
    Image Editing Provider Registry (RegistryBase 기반).

    manifest.json 기반 자동 발견으로 Provider 클래스를 등록/관리합니다.
    """

    _instance: ClassVar[ProviderRegistry | None] = None

    _base_class: ClassVar[type] = BaseImageEditingProvider
    _manifest_required_keys: ClassVar[set[str]] = {"provider", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "provider"

    def __init__(self) -> None:
        if hasattr(self, "_operation_defaults"):
            return
        super().__init__()
        self._operation_defaults: dict[ImageEditOperation, str] = {}
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "providers"]

    def _initialize(self) -> None:
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return

            self._discover_from_manifests()
            self._setup_defaults()
            self._initialized = True

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Return class, not instance."""
        return cls

    def _setup_defaults(self) -> None:
        """Operation별 기본 Provider 설정"""
        # 우선순위: 가장 범용적이고 안정적인 Provider를 기본으로
        self._operation_defaults = {
            # 영역 기반 편집
            ImageEditOperation.INPAINT: "stability",
            ImageEditOperation.OUTPAINT: "stability",
            # 분리/분해
            ImageEditOperation.SEGMENT: "replicate_sam",
            ImageEditOperation.REMOVE_BG: "replicate_rembg",
            ImageEditOperation.LAYER_DECOMPOSE: "qwen_layered",
            # 객체 편집
            ImageEditOperation.REMOVE_OBJECT: "stability",
            # 전체 이미지 변환
            ImageEditOperation.IMG2IMG: "stability",
            ImageEditOperation.UPSCALE: "replicate_esrgan",
            ImageEditOperation.RESTORE_FACE: "replicate_gfpgan",
            ImageEditOperation.COLORIZE: "replicate_colorize",
        }

    def get_provider_class(self, provider_name: str) -> type[BaseImageEditingProvider]:
        """
        Provider 클래스 가져오기 (lazy loading)

        Args:
            provider_name: Provider 이름 (예: "stability" 또는 plugin provider id)

        Returns:
            Provider 클래스

        Raises:
            ValueError: Provider를 찾을 수 없음
        """
        provider_class = self.get_class(provider_name)
        if provider_class:
            return provider_class

        available = self.list_providers()
        logger.warning(f"[image_editing] Provider '{provider_name}' not in registry. Available: {available}")
        raise ValueError(f"Provider '{provider_name}' not found. Available: {available}")

    def list_providers(self) -> list[str]:
        """등록된 Provider 목록"""
        return self.list_types()

    def get_default_for_operation(self, operation: ImageEditOperation) -> str | None:
        """Operation의 기본 Provider 이름"""
        return self._operation_defaults.get(operation)

    def get_providers_for_operation(self, operation: ImageEditOperation) -> list[str]:
        """해당 Operation을 지원하는 모든 Provider 목록"""
        result = []
        for name, manifest in self._manifests.items():
            supported_ops = manifest.get("supported_operations", [])
            if operation.value in supported_ops:
                result.append(name)
        return result


def _get_registry() -> ProviderRegistry:
    """RegistryBase singleton을 image editing provider SSOT로 사용한다."""
    return ProviderRegistry.get_instance()


def get_provider(provider_name: str, api_key: str | None = None, **kwargs) -> BaseImageEditingProvider:
    """
    Provider 인스턴스 생성

    Args:
        provider_name: Provider 이름 (예: "stability" 또는 plugin provider id)
        api_key: API 키 (None이면 환경변수에서 자동 로드)
        **kwargs: Provider별 추가 설정

    Returns:
        Provider 인스턴스

    Example:
        provider = get_provider("stability", api_key="sk-...")
        result = await provider.edit(
            ImageEditOperation.INPAINT,
            image_bytes,
            mask=mask_bytes,
            prompt="Replace with flowers"
        )
    """
    registry = _get_registry()
    provider_class = registry.get_provider_class(provider_name)
    return provider_class(api_key=api_key, **kwargs)


def get_provider_for_operation(
    operation: ImageEditOperation, preferred_provider: str | None = None, api_key: str | None = None, **kwargs
) -> BaseImageEditingProvider:
    """
    Operation을 지원하는 Provider 자동 선택

    Args:
        operation: 수행할 작업
        preferred_provider: 선호 Provider (지원하면 우선 사용)
        api_key: API 키
        **kwargs: Provider별 추가 설정

    Returns:
        해당 Operation을 지원하는 Provider

    Raises:
        ValueError: Operation을 지원하는 Provider 없음

    Example:
        # 자동 선택
        provider = get_provider_for_operation(ImageEditOperation.SEGMENT)

        # 선호 Provider 지정 (지원하면 사용, 아니면 기본)
        provider = get_provider_for_operation(
            ImageEditOperation.INPAINT,
            preferred_provider="stability"
        )
    """
    registry = _get_registry()

    # 선호 Provider가 해당 Operation 지원하면 사용
    if preferred_provider:
        manifest = registry.get_manifest(preferred_provider)
        if manifest:
            supported_ops = manifest.get("supported_operations", [])
            if operation.value in supported_ops:
                return get_provider(preferred_provider, api_key, **kwargs)

            logger.debug(
                f"Preferred provider '{preferred_provider}' doesn't support "
                f"'{operation.value}', falling back to default"
            )

    # 기본 Provider는 현재 registry에 등록되어 있고 해당 operation을 지원할 때만 사용한다.
    # Static defaults may intentionally name optional plugin providers, so a missing
    # default must not block fallback to an installed provider that supports the operation.
    default_provider = registry.get_default_for_operation(operation)
    if default_provider:
        default_manifest = registry.get_manifest(default_provider)
        default_supported_ops = default_manifest.get("supported_operations", []) if default_manifest else []
        if operation.value in default_supported_ops:
            return get_provider(default_provider, api_key, **kwargs)
        logger.warning(
            "[image_editing] Default provider '%s' is unavailable or does not support '%s'; "
            "falling back to an installed provider",
            default_provider,
            operation.value,
        )

    # 지원 Provider 목록에서 첫 번째 사용
    available = registry.get_providers_for_operation(operation)
    if available:
        return get_provider(available[0], api_key, **kwargs)

    raise ValueError(
        f"No provider available for operation '{operation.value}'. Available providers: {registry.list_providers()}"
    )


def list_providers() -> list[str]:
    """등록된 모든 Provider 목록"""
    return _get_registry().list_providers()


def list_providers_for_operation(operation: ImageEditOperation) -> list[str]:
    """해당 Operation을 지원하는 Provider 목록"""
    return _get_registry().get_providers_for_operation(operation)


def get_provider_info(provider_name: str) -> dict[str, Any] | None:
    """Provider의 manifest 정보 반환"""
    return _get_registry().get_manifest(provider_name)


# =============================================================================
# High-Level API
# =============================================================================


async def edit_image(
    operation: ImageEditOperation,
    image: bytes,
    *,
    mask: bytes | None = None,
    prompt: str | None = None,
    provider: str | None = None,
    api_key: str | None = None,
    auto_normalize: bool = True,
    **kwargs,
) -> "ImageEditResult":
    """
    이미지 편집 실행 (High-Level API)

    자동으로 Provider 선택, 마스크 정규화, 이미지 리사이즈를 처리합니다.

    Args:
        operation: 수행할 작업
        image: 원본 이미지 bytes
        mask: 마스크 이미지 (KAIT 표준: 흰색=수정)
        prompt: 편집 프롬프트
        provider: 사용할 Provider (None이면 자동 선택)
        api_key: API 키
        auto_normalize: 마스크/이미지 자동 정규화 여부
        **kwargs: Provider별 추가 옵션

    Returns:
        ImageEditResult

    Example:
        result = await edit_image(
            ImageEditOperation.INPAINT,
            image_bytes,
            mask=mask_bytes,
            prompt="Replace with beautiful sunset",
            provider="stability"  # 또는 None으로 자동 선택
        )

        # 결과 이미지 사용
        edited_image = result.primary_image
    """
    from .utils.image_resizer import ImageResizer
    from .utils.mask_normalizer import MaskNormalizer

    logger.info(
        f"[image_editing] edit_image called: "
        f"operation={operation.value}, provider={provider}, "
        f"has_mask={mask is not None}, has_prompt={prompt is not None}"
    )

    # Provider 가져오기
    editing_provider = get_provider_for_operation(operation, preferred_provider=provider, api_key=api_key)

    logger.info(
        f"[image_editing] Using provider: {editing_provider.provider_name} "
        f"(mask_format={editing_provider.mask_format.value})"
    )

    # 자동 정규화
    if auto_normalize:
        # 이미지를 Provider 제약에 맞게 리사이즈
        image = ImageResizer.fit_constraints(image, editing_provider.constraints)

        # 마스크가 있으면 동일 크기로 리사이즈 + 형식 변환
        if mask:
            mask = MaskNormalizer.resize_to_match(mask, image)
            mask = MaskNormalizer.to_provider_format(mask, editing_provider.mask_format)

    # 편집 실행
    return await editing_provider.edit(operation, image, mask=mask, prompt=prompt, **kwargs)
