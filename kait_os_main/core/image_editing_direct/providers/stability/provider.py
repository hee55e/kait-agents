"""
Stability AI Image Editing Provider

Stability AI의 이미지 편집 API를 사용하는 Provider.
Stable Diffusion 3 기반의 고품질 이미지 편집을 제공합니다.

지원 Operation:
- inpaint: 마스크 영역 재생성
- outpaint: 이미지 외부 확장
- remove_obj: 객체 제거 (search_prompt 사용)
- remove_bg: 배경 제거
- img2img: 스타일/컨셉 변환
- upscale: 해상도 증가

API Docs: https://platform.stability.ai/docs/api-reference
"""

import logging
import os
import time

try:
    import httpx

    HTTPX_AVAILABLE = True
except ImportError:
    HTTPX_AVAILABLE = False

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import (
    BaseImageEditingProvider,
    ImageEditOperation,
    ImageEditResult,
    MaskFormat,
    ProviderAPIError,
    ProviderConstraints,
)

logger = logging.getLogger(__name__)


class StabilityProvider(BaseImageEditingProvider):
    """
    Stability AI 이미지 편집 Provider

    Usage:
        provider = StabilityProvider(api_key="sk-...")
        result = await provider.edit(
            ImageEditOperation.INPAINT,
            image_bytes,
            mask=mask_bytes,
            prompt="A beautiful garden"
        )
    """

    API_BASE = "https://api.stability.ai/v2beta"

    # API 엔드포인트 매핑
    ENDPOINTS = {
        ImageEditOperation.INPAINT: "/stable-image/edit/inpaint",
        ImageEditOperation.OUTPAINT: "/stable-image/edit/outpaint",
        ImageEditOperation.REMOVE_OBJECT: "/stable-image/edit/search-and-replace",
        ImageEditOperation.REMOVE_BG: "/stable-image/edit/remove-background",
        ImageEditOperation.IMG2IMG: "/stable-image/generate/sd3",
        ImageEditOperation.UPSCALE: "/stable-image/upscale/fast",
    }

    def __init__(self, api_key: str | None = None, **kwargs):
        if not HTTPX_AVAILABLE:
            raise ImportError("httpx is required for StabilityProvider. Install with: pip install httpx")

        super().__init__(api_key, **kwargs)

        # API 키가 없으면 canonical resolver(3-tier)에서 로드
        if not self.api_key:
            self.api_key = APIKeyManager.get_api_key_sync("stability", api_key_env="STABILITY_API_KEY")

    @property
    def provider_name(self) -> str:
        return "stability"

    @property
    def supported_operations(self) -> set[ImageEditOperation]:
        return {
            ImageEditOperation.INPAINT,
            ImageEditOperation.OUTPAINT,
            ImageEditOperation.REMOVE_OBJECT,
            ImageEditOperation.REMOVE_BG,
            ImageEditOperation.IMG2IMG,
            ImageEditOperation.UPSCALE,
        }

    @property
    def mask_format(self) -> MaskFormat:
        # Stability AI: 흰색 = 수정할 영역
        return MaskFormat.WHITE_EDIT

    @property
    def constraints(self) -> ProviderConstraints:
        return ProviderConstraints(
            max_width=1536,
            max_height=1536,
            min_width=64,
            min_height=64,
            requires_square=False,
            size_multiple=64,
            supported_formats=["png", "jpeg", "webp"],
        )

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
            image: 원본 이미지 bytes
            mask: 마스크 이미지 (inpaint/outpaint에 필요)
            prompt: 편집 프롬프트
            negative_prompt: 제외할 요소
            strength: 원본 유지 정도 (0=원본, 1=완전 변환)
            num_outputs: 생성할 이미지 수 (Fast upscale은 1만 지원)
            scale: Fast upscale 고정 배율 4 (None도 4; 다른 값은 요청 전 거부)
            **kwargs: 추가 옵션
                - search_prompt: remove_obj에서 제거할 객체
                - seed: 시드값

        Returns:
            ImageEditResult
        """
        self.validate_operation(operation)
        start_time = time.time()

        # Operation별 핸들러 호출
        if operation == ImageEditOperation.INPAINT:
            result = await self._inpaint(image, mask, prompt, negative_prompt, strength, **kwargs)
        elif operation == ImageEditOperation.OUTPAINT:
            result = await self._outpaint(image, prompt, **kwargs)
        elif operation == ImageEditOperation.REMOVE_OBJECT:
            result = await self._remove_object(image, prompt, **kwargs)
        elif operation == ImageEditOperation.REMOVE_BG:
            result = await self._remove_bg(image, **kwargs)
        elif operation == ImageEditOperation.IMG2IMG:
            result = await self._img2img(image, prompt, negative_prompt, strength, **kwargs)
        elif operation == ImageEditOperation.UPSCALE:
            if isinstance(num_outputs, bool) or num_outputs != 1:
                raise ValueError("Stability Fast upscale requires num_outputs=1; requests are not multiplied")
            result = await self._upscale(image, scale, **kwargs)
        else:
            raise NotImplementedError(f"Operation {operation} not implemented")

        result.processing_time = time.time() - start_time
        return result

    async def _inpaint(
        self,
        image: bytes,
        mask: bytes | None,
        prompt: str | None,
        negative_prompt: str | None,
        strength: float,
        **kwargs,
    ) -> ImageEditResult:
        """Inpainting: 마스크 영역 재생성"""
        if not mask:
            raise ValueError("Mask is required for inpaint operation")
        if not prompt:
            raise ValueError("Prompt is required for inpaint operation")

        files = {
            "image": ("image.png", image, "image/png"),
            "mask": ("mask.png", mask, "image/png"),
        }
        data = {
            "prompt": prompt,
            "output_format": "png",
        }
        if negative_prompt:
            data["negative_prompt"] = negative_prompt
        if "seed" in kwargs:
            data["seed"] = kwargs["seed"]

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.INPAINT], files=files, data=data)

        return ImageEditResult(
            images=[response],
            metadata={
                "operation": "inpaint",
                "prompt": prompt,
            },
        )

    async def _outpaint(self, image: bytes, prompt: str | None, **kwargs) -> ImageEditResult:
        """Outpainting: 이미지 외부 확장"""
        files = {
            "image": ("image.png", image, "image/png"),
        }
        data = {
            "output_format": "png",
            # 확장 방향 및 크기 (기본값)
            "left": kwargs.get("left", 0),
            "right": kwargs.get("right", 256),
            "up": kwargs.get("up", 0),
            "down": kwargs.get("down", 0),
        }
        if prompt:
            data["prompt"] = prompt

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.OUTPAINT], files=files, data=data)

        return ImageEditResult(
            images=[response],
            metadata={
                "operation": "outpaint",
                "directions": {
                    "left": data["left"],
                    "right": data["right"],
                    "up": data["up"],
                    "down": data["down"],
                },
            },
        )

    async def _remove_object(self, image: bytes, prompt: str | None, **kwargs) -> ImageEditResult:
        """Search and Replace: 객체 찾아서 제거/교체"""
        search_prompt = kwargs.get("search_prompt", prompt)
        replace_prompt = kwargs.get("replace_prompt", "empty background")

        if not search_prompt:
            raise ValueError("search_prompt or prompt is required for remove_object")

        files = {
            "image": ("image.png", image, "image/png"),
        }
        data = {
            "prompt": replace_prompt,
            "search_prompt": search_prompt,
            "output_format": "png",
        }

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.REMOVE_OBJECT], files=files, data=data)

        return ImageEditResult(
            images=[response],
            metadata={
                "operation": "remove_object",
                "search_prompt": search_prompt,
                "replace_prompt": replace_prompt,
            },
        )

    async def _remove_bg(self, image: bytes, **kwargs) -> ImageEditResult:
        """배경 제거"""
        files = {
            "image": ("image.png", image, "image/png"),
        }
        data = {
            "output_format": "png",
        }

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.REMOVE_BG], files=files, data=data)

        return ImageEditResult(images=[response], metadata={"operation": "remove_bg"})

    async def _img2img(
        self, image: bytes, prompt: str | None, negative_prompt: str | None, strength: float, **kwargs
    ) -> ImageEditResult:
        """Image-to-Image: 스타일/컨셉 변환"""
        if not prompt:
            raise ValueError("Prompt is required for img2img operation")

        files = {
            "image": ("image.png", image, "image/png"),
        }
        data = {
            "prompt": prompt,
            "strength": strength,
            "output_format": "png",
            "mode": "image-to-image",
        }
        if negative_prompt:
            data["negative_prompt"] = negative_prompt
        if "seed" in kwargs:
            data["seed"] = kwargs["seed"]

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.IMG2IMG], files=files, data=data)

        return ImageEditResult(
            images=[response],
            metadata={
                "operation": "img2img",
                "prompt": prompt,
                "strength": strength,
            },
        )

    async def _upscale(self, image: bytes, scale: float | None, **kwargs) -> ImageEditResult:
        """Fast upscale has a fixed 4x factor, not a request-selectable scale."""
        if scale is not None and scale != 4:
            raise ValueError("Stability Fast upscale requires scale=4 (or None for the fixed default)")
        files = {
            "image": ("image.png", image, "image/png"),
        }
        data = {
            "output_format": "png",
        }

        response = await self._make_request(self.ENDPOINTS[ImageEditOperation.UPSCALE], files=files, data=data)

        return ImageEditResult(
            images=[response],
            metadata={
                "operation": "upscale",
                "scale": 4,
                "num_outputs": 1,
            },
        )

    async def _make_request(
        self,
        endpoint: str,
        files: dict,
        data: dict,
    ) -> bytes:
        """API 요청 실행"""
        if not self.api_key:
            raise ProviderAPIError(
                self.provider_name, None, "API key not configured. Set STABILITY_API_KEY environment variable."
            )

        url = f"{self.API_BASE}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "image/*",
        }

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    url,
                    headers=headers,
                    files=files,
                    data=data,
                )

                if response.status_code != 200:
                    error_text = response.text
                    raise ProviderAPIError(self.provider_name, response.status_code, error_text)

                return response.content

        except httpx.TimeoutException:
            raise ProviderAPIError(self.provider_name, None, "Request timed out")
        except httpx.RequestError as e:
            raise ProviderAPIError(self.provider_name, None, f"Request failed: {str(e)}")
