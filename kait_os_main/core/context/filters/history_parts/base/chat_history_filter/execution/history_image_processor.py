"""
HistoryImageProcessor - ChatHistoryFilter를 위한 이미지 처리 전담 클래스.

책임:
1. 파일 읽기 및 캐싱 (File I/O)
2. 이미지 리사이징 (Image Processing)
3. 이미지 경로 자동 복구 (Path Healing)
4. 이미지 제한 정책 적용 (Limit Policy)
"""

import asyncio
import base64
import hashlib
import io
import logging
import os
from pathlib import Path
from typing import Any

try:
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from kait_os_main.core.config import config as kait_config
from kait_os_main.schemas.cognitive_architecture import PerceptionConfig

logger = logging.getLogger(__name__)


class HistoryImageProcessor:
    """
    이미지 처리, 캐싱, 경로 복구, 리사이징을 담당합니다.
    """

    # ✅ Static Caches: 인스턴스 간 공유 (메모리 효율성)
    _file_cache: dict[str, tuple[float, bytes]] = {}  # filepath -> (mtime, bytes)
    _resize_cache: dict[str, dict[str, Any]] = {}  # hash(url+dim) -> reduced image part

    # 캐시 제한
    FILE_CACHE_LIMIT = 50
    RESIZE_CACHE_LIMIT = 100

    def resolve_config(self, perception_config: PerceptionConfig) -> dict[str, Any]:
        """
        이미지 관련 설정을 해석합니다.
        """
        # image_limit=0 keeps every image at original quality. Any aging policy
        # (downscale or drop) rewrites an old part whose position moves forward
        # every turn, so the provider prompt-cache prefix diverges each turn and
        # the saved bytes cost more to re-send than they save. Preservation also
        # stops the model from reading small type in a reduced copy as "garbled".
        defaults = {"image_limit": 0, "resize_old_images": True, "old_image_max_dimension": 512}

        cfg = perception_config
        if not cfg:
            return defaults

        # Canonical owner first: Studio persists filter settings under
        # perception_config.filter_configs[<filter_key>]. The flat
        # perception_config.chat_history_filter key is a pre-refactor legacy
        # shape and nothing writes it, so reading only that key made every
        # image setting inert (the resolved value always came from defaults).
        filter_cfg: dict[str, Any] = {}
        filter_configs = cfg.get("filter_configs") if isinstance(cfg, dict) else getattr(cfg, "filter_configs", None)
        if isinstance(filter_configs, dict):
            nested = filter_configs.get("chat_history_filter")
            if isinstance(nested, dict):
                filter_cfg = nested
        if not filter_cfg:
            legacy = cfg.get("chat_history_filter") if isinstance(cfg, dict) else getattr(cfg, "chat_history_filter", None)
            if isinstance(legacy, dict):
                filter_cfg = legacy

        result = {}

        # image_limit
        image_limit = filter_cfg.get("image_limit")
        if image_limit is None and isinstance(cfg, dict):
            image_limit = cfg.get("image_limit")
        if isinstance(image_limit, int) and image_limit >= 0:
            result["image_limit"] = min(image_limit, 100)  # 최대 100
        else:
            result["image_limit"] = defaults["image_limit"]

        # resize_old_images
        resize_old = filter_cfg.get("resize_old_images")
        if resize_old is None and isinstance(cfg, dict):
            resize_old = cfg.get("resize_old_images")
        if isinstance(resize_old, bool):
            result["resize_old_images"] = resize_old
        else:
            result["resize_old_images"] = defaults["resize_old_images"]

        # old_image_max_dimension
        max_dim = filter_cfg.get("old_image_max_dimension")
        if max_dim is None and isinstance(cfg, dict):
            max_dim = cfg.get("old_image_max_dimension")
        if isinstance(max_dim, int) and 64 <= max_dim <= 2048:
            result["old_image_max_dimension"] = max_dim
        else:
            result["old_image_max_dimension"] = defaults["old_image_max_dimension"]

        return result

    async def read_file_async(self, filepath: str) -> bytes | None:
        """
        파일을 비동기적으로 읽기 (이벤트 루프 블로킹 방지) + 캐싱 적용
        """
        # 1. 파일 경로 정규화
        filepath = str(filepath)

        # 2. 캐시 확인
        try:
            if os.path.exists(filepath):
                stat = os.stat(filepath)
                current_mtime = stat.st_mtime

                cached = self._file_cache.get(filepath)
                if cached:
                    cached_mtime, data = cached
                    if cached_mtime == current_mtime:
                        return data
        except Exception as e:
            logger.warning(f"[HistoryImageProcessor] Cache check failed for {filepath}: {e}")

        # 3. 실제 읽기 및 캐시 업데이트
        def _sync_read() -> bytes | None:
            try:
                with open(filepath, "rb") as f:
                    data = f.read()

                if len(self._file_cache) >= self.FILE_CACHE_LIMIT:
                    self._file_cache.clear()
                    logger.debug("[HistoryImageProcessor] File cache cleared (limit reached)")

                try:
                    stat = os.stat(filepath)
                    self._file_cache[filepath] = (stat.st_mtime, data)
                except Exception as e:
                    logger.debug(f"[HistoryImageProcessor] Failed to update file cache for {filepath}: {e}")

                return data
            except Exception as e:
                logger.error(f"[HistoryImageProcessor] Failed to read file {filepath}: {e}")
                return None

        return await asyncio.to_thread(_sync_read)

    async def read_media_file_with_healing(self, filepath_str: str) -> bytes | None:
        """
        경로 복구(Healing) 로직을 포함하여 미디어 파일을 읽습니다.
        """
        if not filepath_str:
            return None

        filepath = Path(filepath_str)

        # 🔄 [Path Self-Healing]
        if not filepath.exists():
            logger.debug(f"[HistoryImageProcessor] 🔍 Path not found: {filepath_str}. Attempting relative resolution.")

            # 1. assets/images
            if "assets/images" in filepath_str:
                relative_part = filepath_str.split("assets/images")[-1].lstrip("\\/")
                new_filepath = kait_config.ASSETS_DIR / relative_part
                if new_filepath.exists():
                    filepath = new_filepath
                    logger.info(f"[HistoryImageProcessor] 🩹 Healed image path (assets): {filepath}")

            # 2. ai_generated
            elif "assets/ai_generated" in filepath_str:
                relative_part = filepath_str.split("assets/ai_generated")[-1].lstrip("\\/")
                new_filepath = kait_config.AI_CONTENT_DIR / relative_part
                if new_filepath.exists():
                    filepath = new_filepath
                    logger.info(f"[HistoryImageProcessor] 🩹 Healed image path (ai_generated): {filepath}")

        if filepath.exists():
            return await self.read_file_async(str(filepath))

        logger.warning(f"[HistoryImageProcessor] ❌ Media file still not found after healing: {filepath_str}")
        return None

    def apply_limits(self, messages: list[dict[str, Any]], image_config: dict[str, Any]) -> list[dict[str, Any]]:
        """
        메시지 리스트에 이미지 제한/리사이즈를 적용합니다.
        """
        image_limit = image_config.get("image_limit", 0)
        resize_old = image_config.get("resize_old_images", True)
        max_dimension = image_config.get("old_image_max_dimension", 512)

        if image_limit == 0:
            return messages

        # 1. 모든 이미지 위치 수집
        image_locations: list[tuple[int, int]] = []
        for msg_idx, msg in enumerate(messages):
            content = msg.get("content", [])
            if not isinstance(content, list):
                continue

            for content_idx, part in enumerate(content):
                if part.get("type") == "image_url":
                    image_locations.append((msg_idx, content_idx))

        total_images = len(image_locations)
        if total_images <= image_limit:
            return messages

        logger.info(f"[HistoryImageProcessor] Applying image limit: {total_images} images, limit={image_limit}")

        recent_indices = set(image_locations[-image_limit:])
        old_indices = [loc for loc in image_locations if loc not in recent_indices]

        for msg_idx, content_idx in old_indices:
            content = messages[msg_idx]["content"]
            image_part = content[content_idx]

            if resize_old and PIL_AVAILABLE:
                resized = self._resize_image_part(image_part, max_dimension)
                if resized:
                    content[content_idx] = resized
                    # A reduced preview is not the generated original. Say so, or a
                    # model reading small type in the downscaled copy reports
                    # "garbled text" about an output that is actually correct.
                    projection = resized.get("historical_observation_projection")
                    if isinstance(projection, dict):
                        content.append({
                            "type": "text",
                            "text": (
                                "[이전 이미지 미리보기: 원본을 "
                                f"{projection.get('max_dimension')}px 기준으로 축소한 사본이다. "
                                "작은 글자·세부는 판독 불가일 수 있으므로 이 사본만으로 "
                                "글자 깨짐·오탈자를 단정하지 말고, 판정이 필요하면 원본을 다시 확인한다.]"
                            ),
                        })
                    logger.debug(f"[HistoryImageProcessor] Resized old image at msg[{msg_idx}][{content_idx}]")
                else:
                    # A failed downscale must never destroy the image. The resizer only
                    # decodes data: URLs, so a stored attachment reference such as
                    # /files/attachments/<owner>/<name> always "fails" there and the old
                    # branch replaced it with a text placeholder -- a size policy silently
                    # became deletion of the owner's own attachment. Keep the original part
                    # and leave the omission decision to the explicit resize_old switch.
                    logger.debug(
                        "[HistoryImageProcessor] Kept original image at msg[%s][%s]: not reducible",
                        msg_idx,
                        content_idx,
                    )
            else:
                content[content_idx] = {"type": "text", "text": "[이전 이미지 생략]"}
                logger.debug(f"[HistoryImageProcessor] Removed old image at msg[{msg_idx}][{content_idx}]")

        return messages

    def _resize_image_part(self, image_part: dict[str, Any], max_dimension: int) -> dict[str, Any] | None:
        """
        이미지 파트를 리사이즈합니다.
        """
        if not PIL_AVAILABLE:
            return None

        try:
            image_url = image_part.get("image_url", {})
            url = image_url.get("url", "")

            if not url.startswith("data:"):
                return None

            cache_key = hashlib.md5(
                f"{url}_{max_dimension}".encode(), usedforsecurity=False
            ).hexdigest()

            if cache_key in self._resize_cache:
                return dict(self._resize_cache[cache_key])

            header, b64_data = url.split(",", 1)
            mime_type = header.split(":")[1].split(";")[0]

            img_bytes = base64.b64decode(b64_data)
            img = Image.open(io.BytesIO(img_bytes))

            width, height = img.size
            if width <= max_dimension and height <= max_dimension:
                return image_part

            ratio = min(max_dimension / width, max_dimension / height)
            new_width = int(width * ratio)
            new_height = int(height * ratio)

            resized_img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

            output_buffer = io.BytesIO()
            img_format = "JPEG" if "jpeg" in mime_type or "jpg" in mime_type else "PNG"
            resized_img.save(output_buffer, format=img_format, quality=85)
            output_buffer.seek(0)

            new_b64 = base64.b64encode(output_buffer.read()).decode("utf-8")
            new_url = f"data:{mime_type};base64,{new_b64}"

            reduced_part = {
                "type": "image_url",
                "image_url": {"url": new_url, "detail": "low"},
                "historical_observation_projection": {
                    "max_dimension": max_dimension,
                    "original_width": width,
                    "original_height": height,
                },
            }

            if len(self._resize_cache) >= self.RESIZE_CACHE_LIMIT:
                self._resize_cache.clear()

            self._resize_cache[cache_key] = reduced_part

            logger.info(f"[HistoryImageProcessor] Resized image from {width}x{height} to {new_width}x{new_height}")

            return dict(reduced_part)

        except Exception as e:
            logger.warning(f"[HistoryImageProcessor] Failed to resize image: {e}")
            return None
