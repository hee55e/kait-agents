"""OpenAI provider image persistence helpers (logic-preserving extraction)."""

import base64
import hashlib
import logging
import tempfile
import time
from pathlib import Path
from typing import Any

from kait_os_main.core.common.asset_gallery_events import build_gallery_asset_event_payload
from kait_os_main.core.common.markdown_media import build_image_markdown
from kait_os_main.core.llm_direct.runtime_scope import resolve_runtime_scope_value

logger = logging.getLogger(__name__)


class OpenAIProviderImageMixin:
    def _native_image_provider_name(self) -> str:
        getter = getattr(self, "get_provider_name", None)
        if callable(getter):
            try:
                value = getter()
            except Exception:
                value = None
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
        return "openai"

    def _native_image_source_name(self) -> str:
        return f"{self._native_image_provider_name()}_native"

    def _native_image_display_name(self) -> str:
        provider_name = self._native_image_provider_name().replace("_", " ").strip()
        return provider_name.title() if provider_name else "OpenAI"

    async def _save_generated_image(self, b64_data: str, mime_type: str = "image/png") -> dict[str, Any] | None:
        """
        생성된 이미지를 파일로 저장하고 image_generation 이벤트 데이터 반환

        Gallery에 영구 저장하여 히스토리에서 다시 참조할 수 있도록 함

        Returns:
            {
                "markdown": "![image](/api/v1/image-search/assets/...)",
                "event": {
                    "type": "image_generation",
                    "image": {"filename": ..., "filepath": ..., "mime_type": ..., "url": ...}
                }
            }
            또는 실패 시 None
        """
        try:
            # 해시로 중복 체크. Cache identity must include runtime scope;
            # Gallery metadata is user/AI scoped, so byte-identical images in
            # different owner scopes cannot reuse one previous asset row/event.
            image_hash = hashlib.md5(
                b64_data.encode() if isinstance(b64_data, str) else b64_data,
                usedforsecurity=False,
            ).hexdigest()
            user_id = resolve_runtime_scope_value(self.config, "user_id", "runtime_user_id")
            ai_instance_id = resolve_runtime_scope_value(self.config, "ai_instance_id", "runtime_ai_instance_id")
            session_id = resolve_runtime_scope_value(self.config, "session_id", "runtime_session_id")
            image_cache_key = (image_hash, str(user_id or ""), str(ai_instance_id or ""), str(session_id or ""))

            # 이미 저장된 이미지면 같은 owner scope의 캐시에서만 반환
            if image_cache_key in self._image_cache:
                cached = self._image_cache[image_cache_key]
                logger.info(f"[OpenAI] Skipping duplicate image (hash: {image_hash[:8]}...), using scoped cached")
                return cached

            # Observe provider response bytes before persistence; never resample.
            dimensions: dict[str, Any] = {}
            try:
                from kait_os_main.modules.image_manager.services.storage_image_ops import extract_image_info
                info = extract_image_info(base64.b64decode(b64_data))
                dimensions = {"width": info["width"], "height": info["height"], "size_source": "provider_response_bytes"}
            except Exception:
                pass  # Invalid/unknown payload stays unverified, not request-sized.

            source_name = self._native_image_source_name()
            display_name = self._native_image_display_name()

            # ✅ StorageService를 사용하여 영구 저장 (Gallery에서 관리)
            try:
                from kait_os_main.modules.image_manager.services.storage import StorageService

                storage = StorageService()
                storage_result = await storage.save_base64_image(
                    b64_data=b64_data,
                    source=source_name,
                    title=f"{display_name} Image {int(time.time() * 1000)}",
                    model=self.model,
                    mime_type=mime_type,
                    user_id=user_id,
                    owner_ai_instance_id=ai_instance_id,
                    created_by_ai_instance_id=ai_instance_id,
                    session_id=session_id,
                    asset_role="generated_output",
                )

                if storage_result.get("success"):
                    file_url = storage_result["url"]
                    gallery_event_payload = build_gallery_asset_event_payload(
                        asset_id=storage_result["image_id"],
                        media_type="image",
                        source=source_name,
                        metadata={
                            "owner_user_id": user_id,
                            "owner_ai_instance_id": ai_instance_id,
                            "created_by_ai_instance_id": ai_instance_id,
                            "session_id": session_id,
                            "asset_role": "generated_output",
                            "visibility": "ai_scoped" if ai_instance_id else ("private_user" if user_id else "legacy_unscoped"),
                            "scope_kind": "ai" if ai_instance_id else ("user" if user_id else "legacy_unscoped"),
                        },
                    )
                    image_payload = {
                        **gallery_event_payload["asset"],
                        "image_id": storage_result["image_id"],
                        "filepath": storage_result["local_path"],
                        "mime_type": mime_type,
                        **dimensions,
                    }
                    result = {
                        "markdown": build_image_markdown(file_url),
                        "event": {
                            "type": "image_generation",
                            "image": image_payload,
                            "asset": gallery_event_payload["asset"],
                        },
                    }
                    self._image_cache[image_cache_key] = result
                    logger.info(
                        f"[OpenAI] Saved image to Gallery: {storage_result['image_id']} (hash: {image_hash[:8]}...)"
                    )
                    return result
                else:
                    logger.warning(
                        f"[OpenAI] StorageService failed: {storage_result.get('error')}, falling back to temp"
                    )
            except Exception as storage_exc:
                logger.warning(f"[OpenAI] StorageService unavailable: {storage_exc}, falling back to temp")

            # Fallback: 임시 디렉토리에 저장 (StorageService 실패 시)
            temp_dir = Path(tempfile.gettempdir()) / "kait_openai_images"
            temp_dir.mkdir(exist_ok=True)

            ext = mime_type.split("/")[-1] if "/" in mime_type else "png"
            filename = f"openai_image_{int(time.time() * 1000)}.{ext}"
            filepath = temp_dir / filename

            with open(filepath, "wb") as f:
                f.write(base64.b64decode(b64_data))

            file_url = f"/api/v1/static/openai_images/{filename}"

            result = {
                "markdown": build_image_markdown(file_url),
                "event": {
                    "type": "image_generation",
                    "image": {
                        "filename": filename,
                        **dimensions,
                        "filepath": str(filepath),
                        "mime_type": mime_type,
                        "url": file_url,
                        "source": source_name,
                    },
                },
            }

            # 캐시에 저장
            self._image_cache[image_cache_key] = result

            logger.info(f"[OpenAI] Saved to temp (fallback): {filename} ({mime_type}), hash: {image_hash[:8]}...")
            return result

        except Exception as exc:
            logger.error(f"[OpenAI] Failed to save generated image: {exc}")
            return None
