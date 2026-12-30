from __future__ import annotations

import asyncio
import copy
import logging
import os
import time
from functools import lru_cache
from typing import Any, Literal

from kait_os_main.core.common.asset_scope import get_asset_role, is_asset_visible_to_scope

logger = logging.getLogger(__name__)

# Snapshot reuse window. Rebuilding re-reads and re-parses the whole asset
# metadata document (3.4MB / 3655 entries) on every request, so a grid load that
# polls stats/items repeatedly paid that parse each time and competed with
# thumbnail CPU for the GIL. Asset mutations already call
# invalidate_gallery_inventory_snapshot(), so a short TTL cannot serve stale
# listings after upload/delete; it only absorbs repeated reads.
_DEFAULT_GALLERY_SNAPSHOT_TTL_SECONDS = float(os.getenv("KAIT_GALLERY_SNAPSHOT_TTL_SECONDS", "3"))
_SOURCE_LABELS: dict[str, tuple[str, str]] = {
    "dalle_generate_image": ("DALL-E", "ai_tool"),
    "gemini_imagen": ("Gemini Imagen", "provider_native"),
    "openai_native": ("GPT Native", "provider_native"),
    "Local Upload": ("Upload", "user"),
    "manual": ("Manual Download", "user"),
    "veo_generate_video": ("Veo", "ai_tool"),
    "video_upload": ("Video Upload", "user"),
    "kling_text_to_audio": ("Kling Audio", "ai_tool"),
    "audio_upload": ("Audio Upload", "user"),
}
# Gallery cards should stay on derived previews for performance, but 320px
# visibly softens larger masonry/square cards on high-DPI displays.
_GALLERY_CARD_IMAGE_MAX_EDGE = 768
_GALLERY_CARD_VIDEO_POSTER_MAX_EDGE = 768
_GALLERY_CARD_AUDIO_WAVEFORM_WIDTH = 768
_GALLERY_CARD_AUDIO_WAVEFORM_HEIGHT = 192
_GALLERY_CARD_PREVIEW_FORMAT = "webp"

GalleryMediaType = Literal["image", "video", "audio", "document", "all"]


class GalleryInventoryService:
    @staticmethod
    def _build_image_thumbnail_url(asset_id: str) -> str:
        return (
            f"/api/v1/image-search/assets/{asset_id}/thumbnail"
            f"?max_edge={_GALLERY_CARD_IMAGE_MAX_EDGE}&output_format={_GALLERY_CARD_PREVIEW_FORMAT}"
        )

    @staticmethod
    def _build_video_poster_url(asset_id: str) -> str:
        return (
            f"/api/v1/video-search/assets/{asset_id}/poster"
            f"?max_edge={_GALLERY_CARD_VIDEO_POSTER_MAX_EDGE}&output_format={_GALLERY_CARD_PREVIEW_FORMAT}"
        )

    @staticmethod
    def _build_audio_waveform_url(asset_id: str) -> str:
        return (
            f"/api/v1/audio-search/assets/{asset_id}/waveform"
            f"?max_width={_GALLERY_CARD_AUDIO_WAVEFORM_WIDTH}"
            f"&height={_GALLERY_CARD_AUDIO_WAVEFORM_HEIGHT}"
            f"&output_format={_GALLERY_CARD_PREVIEW_FORMAT}"
        )

    def __init__(
        self,
        *,
        image_storage: Any | None = None,
        video_storage: Any | None = None,
        audio_storage: Any | None = None,
        snapshot_ttl_seconds: float | None = None,
    ) -> None:
        self._image_storage = image_storage
        self._video_storage = video_storage
        self._audio_storage = audio_storage
        self._snapshot_ttl_seconds = max(0.0, float(
            _DEFAULT_GALLERY_SNAPSHOT_TTL_SECONDS if snapshot_ttl_seconds is None else snapshot_ttl_seconds
        ))
        self._snapshot_lock = asyncio.Lock()
        self._snapshot_expires_at = 0.0
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_generation = 0

    def invalidate_snapshot(self) -> None:
        """Invalidate cached and in-flight gallery aggregates after asset mutations."""
        self._snapshot_generation += 1
        self._snapshot_expires_at = 0.0
        self._snapshot = None

    def _get_image_storage(self) -> Any:
        if self._image_storage is None:
            from kait_os_main.modules.image_manager.services.storage import StorageService

            self._image_storage = StorageService()
        return self._image_storage

    def _get_video_storage(self) -> Any:
        if self._video_storage is None:
            from kait_os_main.modules.video_manager.services.storage import StorageService

            self._video_storage = StorageService()
        return self._video_storage

    def _get_audio_storage(self) -> Any:
        if self._audio_storage is None:
            from kait_os_main.modules.audio_manager.services.storage import StorageService

            self._audio_storage = StorageService()
        return self._audio_storage

    @staticmethod
    def _normalize_image_asset(asset: dict[str, Any]) -> dict[str, Any] | None:
        tags = asset.get("tags", []) or []
        gen_info = asset.get("generation_info", {}) if isinstance(asset.get("generation_info"), dict) else {}
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id:
            return None

        return {
            "id": asset_id,
            "media_type": "image",
            "title": asset.get("title"),
            "description": asset.get("description"),
            "source": asset.get("source", "unknown"),
            "url": f"/api/v1/image-search/assets/{asset_id}",
            "thumbnail_url": GalleryInventoryService._build_image_thumbnail_url(asset_id),
            "created_at": asset.get("downloaded_at") or asset.get("created_at") or "",
            "file_size": asset.get("file_size"),
            "prompt": gen_info.get("prompt") or asset.get("description"),
            "model": gen_info.get("model"),
            "tags": tags if isinstance(tags, list) else [],
            "width": asset.get("width"),
            "height": asset.get("height"),
            "owner_user_id": asset.get("owner_user_id"),
            "owner_ai_instance_id": asset.get("owner_ai_instance_id"),
            "created_by_ai_instance_id": asset.get("created_by_ai_instance_id"),
            "session_id": asset.get("session_id"),
            "project_id": asset.get("project_id"),
            "source_execution_id": asset.get("source_execution_id"),
            "asset_role": get_asset_role(asset),
            "visibility": asset.get("visibility"),
            "scope_kind": asset.get("scope_kind"),
        }

    @staticmethod
    def _normalize_video_asset(asset: dict[str, Any]) -> dict[str, Any] | None:
        gen_info = asset.get("generation_info", {}) if isinstance(asset.get("generation_info"), dict) else {}
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id:
            return None
        return {
            "id": asset_id,
            "media_type": "video",
            "title": asset.get("title"),
            "description": asset.get("description"),
            "source": asset.get("source", "unknown"),
            "url": f"/api/v1/video-search/assets/{asset_id}",
            "thumbnail_url": GalleryInventoryService._build_video_poster_url(asset_id),
            "created_at": asset.get("created_at") or "",
            "file_size": asset.get("file_size"),
            "prompt": gen_info.get("prompt") or asset.get("description"),
            "model": gen_info.get("model"),
            "tags": asset.get("tags", []),
            "owner_user_id": asset.get("owner_user_id"),
            "owner_ai_instance_id": asset.get("owner_ai_instance_id"),
            "created_by_ai_instance_id": asset.get("created_by_ai_instance_id"),
            "session_id": asset.get("session_id"),
            "project_id": asset.get("project_id"),
            "source_execution_id": asset.get("source_execution_id"),
            "asset_role": get_asset_role(asset),
            "visibility": asset.get("visibility"),
            "scope_kind": asset.get("scope_kind"),
        }

    @staticmethod
    def _normalize_audio_asset(asset: dict[str, Any]) -> dict[str, Any] | None:
        gen_info = asset.get("generation_info", {}) if isinstance(asset.get("generation_info"), dict) else {}
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id:
            return None
        return {
            "id": asset_id,
            "media_type": "audio",
            "title": asset.get("title"),
            "description": asset.get("description"),
            "source": asset.get("source", "unknown"),
            "url": f"/api/v1/audio-search/assets/{asset_id}",
            "thumbnail_url": GalleryInventoryService._build_audio_waveform_url(asset_id),
            "created_at": asset.get("created_at") or "",
            "file_size": asset.get("file_size"),
            "prompt": gen_info.get("prompt") or asset.get("description"),
            "model": gen_info.get("model"),
            "tags": asset.get("tags", []),
            "owner_user_id": asset.get("owner_user_id"),
            "owner_ai_instance_id": asset.get("owner_ai_instance_id"),
            "created_by_ai_instance_id": asset.get("created_by_ai_instance_id"),
            "session_id": asset.get("session_id"),
            "project_id": asset.get("project_id"),
            "source_execution_id": asset.get("source_execution_id"),
            "asset_role": get_asset_role(asset),
            "visibility": asset.get("visibility"),
            "scope_kind": asset.get("scope_kind"),
        }

    async def _build_snapshot_unlocked(self) -> dict[str, Any]:
        started_at = time.perf_counter()
        image_result, video_result, audio_result = await asyncio.gather(
            self._get_image_storage().get_local_assets(),
            self._get_video_storage().get_local_assets(),
            self._get_audio_storage().get_local_assets(),
        )

        items: list[dict[str, Any]] = []
        for asset in image_result.get("assets", []):
            normalized = self._normalize_image_asset(asset)
            if normalized is not None:
                items.append(normalized)
        for asset in video_result.get("assets", []):
            normalized = self._normalize_video_asset(asset)
            if normalized is not None:
                items.append(normalized)
        for asset in audio_result.get("assets", []):
            normalized = self._normalize_audio_asset(asset)
            if normalized is not None:
                items.append(normalized)

        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)

        by_type: dict[str, int] = {}
        by_source: dict[str, int] = {}
        for item in items:
            media_type = str(item.get("media_type") or "unknown")
            source = str(item.get("source") or "unknown")
            by_type[media_type] = by_type.get(media_type, 0) + 1
            by_source[source] = by_source.get(source, 0) + 1

        sources = self._build_sources(items)
        duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logger.info(
            "[GalleryInventory] snapshot_build_ms=%s image_assets=%s video_assets=%s audio_assets=%s total_items=%s",
            duration_ms,
            len(image_result.get("assets", [])),
            len(video_result.get("assets", [])),
            len(audio_result.get("assets", [])),
            len(items),
        )
        return {
            "items": items,
            "stats": {
                "total_items": len(items),
                "by_type": by_type,
                "by_source": by_source,
            },
            "sources": sources,
        }

    async def get_snapshot(self) -> dict[str, Any]:
        started_at = time.perf_counter()
        now = time.monotonic()
        cached = self._snapshot
        if self._snapshot_ttl_seconds > 0 and cached is not None and self._snapshot_expires_at > now:
            logger.info(
                "[GalleryInventory] snapshot_cache_source=%s total_ms=%s",
                "memory",
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return copy.deepcopy(cached)

        request_generation = self._snapshot_generation
        async with self._snapshot_lock:
            now = time.monotonic()
            cached = self._snapshot
            if cached is not None:
                cache_is_fresh = self._snapshot_ttl_seconds > 0 and self._snapshot_expires_at > now
                cache_was_built_for_waiting_request = request_generation < self._snapshot_generation
                if cache_is_fresh or cache_was_built_for_waiting_request:
                    logger.info(
                        "[GalleryInventory] snapshot_cache_source=%s total_ms=%s",
                        "memory" if cache_is_fresh else "single_flight",
                        round((time.perf_counter() - started_at) * 1000, 2),
                    )
                    return copy.deepcopy(cached)

            snapshot = await self._build_snapshot_unlocked()
            self._snapshot_generation += 1
            self._snapshot = snapshot
            if self._snapshot_ttl_seconds > 0:
                self._snapshot_expires_at = time.monotonic() + self._snapshot_ttl_seconds
            else:
                # TTL=0 remains freshness-first for sequential requests. The snapshot is
                # retained only so callers already queued on this build can share it.
                self._snapshot_expires_at = 0.0
            logger.info(
                "[GalleryInventory] snapshot_cache_source=%s total_ms=%s",
                "built",
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return copy.deepcopy(snapshot)

    @staticmethod
    def _build_stats(items: list[dict[str, Any]]) -> dict[str, Any]:
        by_type: dict[str, int] = {}
        by_source: dict[str, int] = {}
        for item in items:
            media_type = str(item.get("media_type") or "unknown")
            source = str(item.get("source") or "unknown")
            by_type[media_type] = by_type.get(media_type, 0) + 1
            by_source[source] = by_source.get(source, 0) + 1
        return {
            "total_items": len(items),
            "by_type": by_type,
            "by_source": by_source,
        }

    async def query_items(
        self,
        *,
        media_type: GalleryMediaType = "all",
        source: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
        owner_user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        include_legacy_unscoped: bool = False,
        include_profile_assets: bool = False,
    ) -> dict[str, Any]:
        started_at = time.perf_counter()
        snapshot = await self.get_snapshot()
        filtered: list[dict[str, Any]] = []
        search_lower = str(search or "").strip().lower()

        for item in snapshot["items"]:
            if not is_asset_visible_to_scope(
                item,
                owner_user_id=owner_user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                include_legacy_unscoped=include_legacy_unscoped,
                include_profile_assets=include_profile_assets,
            ):
                continue
            if media_type != "all" and item.get("media_type") != media_type:
                continue
            if source and item.get("source") != source:
                continue
            if search_lower:
                title = str(item.get("title") or "").lower()
                desc = str(item.get("description") or "").lower()
                if search_lower not in title and search_lower not in desc:
                    continue
            filtered.append(item)

        total = len(filtered)
        paged_items = filtered[offset : offset + limit]
        duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logger.info(
            "[GalleryInventory] query_items_ms=%s media_type=%s source=%s search=%s total=%s limit=%s offset=%s returned=%s",
            duration_ms,
            media_type,
            source or "all",
            bool(search_lower),
            total,
            limit,
            offset,
            len(paged_items),
        )
        return {
            "items": paged_items,
            "total": total,
            "stats": self._build_stats(filtered),
        }

    @staticmethod
    def _build_sources(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_source: dict[str, dict[str, Any]] = {}
        for item in items:
            source_id = str(item.get("source") or "unknown")
            media_type = str(item.get("media_type") or "unknown")
            label, category = _SOURCE_LABELS.get(source_id, (source_id, "unknown"))
            bucket = by_source.setdefault(
                source_id,
                {
                    "id": source_id,
                    "name": label,
                    "type": media_type,
                    "category": category,
                    "_types": {media_type},
                },
            )
            bucket["_types"].add(media_type)
            if len(bucket["_types"]) > 1:
                bucket["type"] = "mixed"

        sources = []
        for payload in by_source.values():
            normalized = dict(payload)
            normalized.pop("_types", None)
            sources.append(normalized)
        sources.sort(key=lambda item: (str(item.get("category") or ""), str(item.get("name") or "")))
        return sources

    async def get_stats(
        self,
        *,
        owner_user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        include_legacy_unscoped: bool = False,
        include_profile_assets: bool = False,
    ) -> dict[str, Any]:
        snapshot = await self.get_snapshot()
        scoped_items = [
            item
            for item in snapshot["items"]
            if is_asset_visible_to_scope(
                item,
                owner_user_id=owner_user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                include_legacy_unscoped=include_legacy_unscoped,
                include_profile_assets=include_profile_assets,
            )
        ]
        return self._build_stats(scoped_items)

    async def get_sources(
        self,
        *,
        owner_user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        include_legacy_unscoped: bool = False,
        include_profile_assets: bool = False,
    ) -> list[dict[str, Any]]:
        snapshot = await self.get_snapshot()
        scoped_items = [
            item
            for item in snapshot["items"]
            if is_asset_visible_to_scope(
                item,
                owner_user_id=owner_user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                include_legacy_unscoped=include_legacy_unscoped,
                include_profile_assets=include_profile_assets,
            )
        ]
        return self._build_sources(scoped_items)


@lru_cache(maxsize=1)
def get_gallery_inventory_service() -> GalleryInventoryService:
    return GalleryInventoryService()


def invalidate_gallery_inventory_snapshot() -> None:
    get_gallery_inventory_service().invalidate_snapshot()


__all__ = [
    "GalleryInventoryService",
    "get_gallery_inventory_service",
    "invalidate_gallery_inventory_snapshot",
]
