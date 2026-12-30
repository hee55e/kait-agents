"""
Video Storage Service
비디오 저장 및 관리 서비스
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path
from threading import RLock
from typing import Any
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException, UploadFile

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.state_emitter import emit_to_global_channel
from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.core.common.asset_gallery_events import build_gallery_asset_event_payload
from kait_os_main.modules.common.derivative_storage import (
    DEFAULT_VIDEO_POSTER_FORMAT,
    DEFAULT_VIDEO_POSTER_MAX_EDGE,
    build_derivative_prefix,
    build_video_poster_key,
    derivative_image_mime_type,
    normalize_derivative_image_format,
)
from kait_os_main.modules.common.storage_metadata_store import StorageMetadataStore
from kait_os_main.services.system.storage_factory import get_storage_router
from kait_os_main.utils.json_utils import clone_json_value

from ..config import config
from .storage_download import download_video_with_redirects
from .storage_payloads import (
    build_downloaded_video_metadata,
    build_generated_video_metadata,
    build_saved_video_response,
    build_uploaded_video_metadata,
)
from .storage_poster_ops import build_video_poster_bytes

logger = logging.getLogger(__name__)

_LOCAL_ASSETS_CACHE_TTL_SECONDS = 3.0


class StorageService:
    """비디오 저장 및 관리 서비스"""

    _MAX_REDIRECTS = 10
    _STREAM_CHUNK_SIZE = 1024 * 1024
    _local_assets_cache_lock = RLock()
    _local_assets_cache: dict[str, tuple[float, dict[str, Any]]] = {}
    _poster_cache_lock = RLock()
    _poster_cache: dict[str, tuple[float, tuple[bytes, str]]] = {}

    def __init__(self, storage: StorageInterface | None = None) -> None:
        if storage is None:
            storage = get_storage_router().get_storage("videos")
        self._storage = storage
        self._metadata_key = "metadata.json"
        self._metadata_store = StorageMetadataStore(storage=self._storage, metadata_key=self._metadata_key)

    def _local_assets_cache_key(self) -> str:
        return self._metadata_store.cache_identity()

    def _get_cached_local_assets(self) -> dict[str, Any] | None:
        cache_key = self._local_assets_cache_key()
        now = time.monotonic()
        with self._local_assets_cache_lock:
            cached = self._local_assets_cache.get(cache_key)
            if cached is None:
                return None
            expires_at, payload = cached
            if expires_at <= now:
                self._local_assets_cache.pop(cache_key, None)
                return None
            return clone_json_value(payload)

    def _set_cached_local_assets(self, payload: dict[str, Any]) -> None:
        cache_key = self._local_assets_cache_key()
        with self._local_assets_cache_lock:
            self._local_assets_cache[cache_key] = (
                time.monotonic() + _LOCAL_ASSETS_CACHE_TTL_SECONDS,
                clone_json_value(payload),
            )

    def _invalidate_cached_local_assets(self) -> None:
        cache_key = self._local_assets_cache_key()
        with self._local_assets_cache_lock:
            self._local_assets_cache.pop(cache_key, None)
        try:
            from kait_os_main.services.data.gallery_inventory import invalidate_gallery_inventory_snapshot

            invalidate_gallery_inventory_snapshot()
        except Exception:
            pass

    def _poster_cache_key(self, video_id: str, *, max_edge: int, output_format: str) -> str:
        return f"{self._metadata_store.cache_identity()}:poster:{video_id}:{int(max_edge)}:{str(output_format).lower()}"

    def _get_cached_poster_bytes(self, video_id: str, *, max_edge: int, output_format: str) -> tuple[bytes, str] | None:
        cache_key = self._poster_cache_key(video_id, max_edge=max_edge, output_format=output_format)
        now = time.monotonic()
        with self._poster_cache_lock:
            cached = self._poster_cache.get(cache_key)
            if cached is None:
                return None
            expires_at, payload = cached
            if expires_at <= now:
                self._poster_cache.pop(cache_key, None)
                return None
            data, mime = payload
            return bytes(data), str(mime)

    def _set_cached_poster_bytes(
        self,
        video_id: str,
        *,
        max_edge: int,
        output_format: str,
        payload: tuple[bytes, str],
    ) -> None:
        cache_key = self._poster_cache_key(video_id, max_edge=max_edge, output_format=output_format)
        data, mime = payload
        with self._poster_cache_lock:
            self._poster_cache[cache_key] = (
                time.monotonic() + _LOCAL_ASSETS_CACHE_TTL_SECONDS,
                (bytes(data), str(mime)),
            )

    def _schedule_asset_created_event(
        self,
        *,
        user_id: str | None,
        video_id: str,
        source: str,
        metadata: dict[str, Any],
        tags: list[str] | None = None,
    ) -> None:
        if not user_id:
            return
        event_payload = build_gallery_asset_event_payload(
            asset_id=video_id,
            media_type="video",
            source=source,
            tags=tags,
            metadata=metadata,
        )
        asyncio.create_task(
            emit_to_global_channel(
                user_id=user_id,
                event_type=EventType.ASSET_CREATED,
                data=event_payload,
            )
        )

    def _invalidate_cached_posters(self, video_id: str | None = None) -> None:
        prefix = f"{self._metadata_store.cache_identity()}:poster:"
        if video_id:
            prefix = f"{prefix}{video_id}:"
        with self._poster_cache_lock:
            stale_keys = [key for key in self._poster_cache if key.startswith(prefix)]
            for key in stale_keys:
                self._poster_cache.pop(key, None)

    async def _delete_derivative_files(self, video_id: str) -> None:
        derivative_prefix = build_derivative_prefix("video", video_id)
        derivative_keys = await self._storage.list(derivative_prefix)
        for derivative_key in derivative_keys:
            await self._storage.delete(derivative_key)

    async def _prepare_default_poster(self, video_id: str) -> None:
        try:
            await self.read_poster_bytes(
                video_id,
                max_edge=DEFAULT_VIDEO_POSTER_MAX_EDGE,
                output_format=DEFAULT_VIDEO_POSTER_FORMAT,
            )
        except Exception as exc:
            logger.warning(
                "[VideoPoster] prebuild_failed=true video_id=%s max_edge=%s format=%s error=%s",
                video_id,
                DEFAULT_VIDEO_POSTER_MAX_EDGE,
                DEFAULT_VIDEO_POSTER_FORMAT,
                exc,
            )

    async def load_metadata(self) -> dict[str, Any]:
        """비디오 메타데이터 로드"""
        return await self._metadata_store.load()

    async def save_metadata(self, metadata: dict[str, Any]) -> None:
        """비디오 메타데이터 저장"""
        await self._metadata_store.save(metadata)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_posters()

    async def _upsert_metadata_entry(self, video_id: str, entry: dict[str, Any]) -> None:
        """메타데이터 항목을 원자적으로 추가/갱신합니다."""
        await self._metadata_store.upsert_entry(entry_id=video_id, entry=entry)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_posters(video_id)

    async def _delete_metadata_entry(self, video_id: str) -> bool:
        """메타데이터 항목을 원자적으로 제거합니다."""
        deleted = await self._metadata_store.delete_entry(entry_id=video_id)
        if deleted:
            self._invalidate_cached_local_assets()
            self._invalidate_cached_posters(video_id)
        return deleted

    async def _prune_metadata_entries(self, video_ids: set[str]) -> None:
        """주어진 비디오 ID들을 metadata에서 원자적으로 제거합니다."""
        await self._metadata_store.prune_entries(entry_ids=video_ids)
        self._invalidate_cached_local_assets()
        for video_id in video_ids:
            self._invalidate_cached_posters(str(video_id))

    async def download_video(self, video_url: str, storage_key: str, headers: dict | None = None) -> bool:
        """비디오 다운로드 (비동기)"""
        return await download_video_with_redirects(
            storage=self._storage,
            video_url=video_url,
            storage_key=storage_key,
            headers=headers,
            max_redirects=self._MAX_REDIRECTS,
            stream_chunk_size=self._STREAM_CHUNK_SIZE,
            logger=logger,
        )

    async def save_downloaded_video(
        self,
        video_url: str,
        title: str,
        description: str | None = None,
        source: str = "unknown",
        prompt: str | None = None,
        model: str | None = None,
        duration_seconds: float | None = None,
        resolution: str | None = None,
        headers: dict | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "gallery_item",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        """URL에서 비디오 다운로드 및 저장"""
        video_id = str(uuid.uuid4())
        file_extension = "mp4"

        url_path = video_url.split("?")[0]
        if "." in url_path.split("/")[-1]:
            ext = url_path.split(".")[-1].lower()
            if f".{ext}" in config.ALLOWED_EXTENSIONS:
                file_extension = ext

        local_filename = f"{video_id}.{file_extension}"

        success = await self.download_video(video_url, local_filename, headers)

        if not success:
            raise HTTPException(status_code=500, detail="Failed to download video")

        stat = await self._storage.stat(local_filename)
        file_size = stat["size"]

        metadata = build_downloaded_video_metadata(
            video_id=video_id,
            video_url=video_url,
            storage_key=local_filename,
            title=title,
            description=description,
            source=source,
            prompt=prompt,
            model=model,
            duration_seconds=duration_seconds,
            resolution=resolution,
            file_size=file_size,
            owner_user_id=user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            created_by_ai_instance_id=created_by_ai_instance_id,
            session_id=session_id,
            project_id=project_id,
            source_execution_id=source_execution_id,
            asset_role=asset_role,
            visibility=visibility,
        )

        await self._upsert_metadata_entry(video_id, metadata)
        await self._prepare_default_poster(video_id)

        logger.info(f"[VideoStorage] Saved video: {video_id} (source={source}, size={file_size})")
        self._schedule_asset_created_event(user_id=user_id, video_id=video_id, source=source, metadata=metadata)

        return build_saved_video_response(video_id=video_id, message="Video downloaded successfully")

    async def save_video_bytes(
        self,
        video_bytes: bytes,
        source: str,
        title: str | None = None,
        description: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
        duration_seconds: float | None = None,
        resolution: str | None = None,
        file_extension: str = "mp4",
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "generated_output",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        """바이트 데이터로 비디오 저장"""
        try:
            video_id = str(uuid.uuid4())
            local_filename = f"{video_id}.{file_extension}"

            await self._storage.write_bytes(local_filename, video_bytes)

            file_size = len(video_bytes)

            metadata = build_generated_video_metadata(
                video_id=video_id,
                source=source,
                storage_key=local_filename,
                title=title,
                description=description,
                prompt=prompt,
                model=model,
                duration_seconds=duration_seconds,
                resolution=resolution,
                file_size=file_size,
                owner_user_id=user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                created_by_ai_instance_id=created_by_ai_instance_id,
                session_id=session_id,
                project_id=project_id,
                source_execution_id=source_execution_id,
                asset_role=asset_role,
                visibility=visibility,
            )

            await self._upsert_metadata_entry(video_id, metadata)
            await self._prepare_default_poster(video_id)

            logger.info(f"[VideoStorage] Saved video bytes: {video_id} (source={source})")
            self._schedule_asset_created_event(user_id=user_id, video_id=video_id, source=source, metadata=metadata)

            return build_saved_video_response(video_id=video_id, message="Video saved successfully")

        except Exception as e:
            logger.error(f"[VideoStorage] Failed to save video bytes: {e}")
            return {"success": False, "error": str(e), "message": "Failed to save video"}

    async def save_uploaded_video(
        self,
        file: UploadFile,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "gallery_item",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        """업로드된 비디오 저장"""
        file_extension = Path(file.filename).suffix.lower()

        if file_extension not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail="지원하지 않는 파일 형식입니다")

        if file.size and file.size > config.MAX_FILE_SIZE:
            raise HTTPException(status_code=400, detail="파일 크기는 500MB를 초과할 수 없습니다")

        video_id = str(uuid.uuid4())
        local_filename = f"{video_id}{file_extension}"

        total_size = 0
        async with self._storage.open_write(local_filename) as writer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > config.MAX_FILE_SIZE:
                    raise HTTPException(status_code=400, detail="파일 크기는 500MB를 초과할 수 없습니다")
                await writer.write(chunk)

        file_size = file.size or total_size

        metadata = build_uploaded_video_metadata(
            video_id=video_id,
            storage_key=local_filename,
            original_filename=file.filename,
            title=title,
            description=description,
            tags=tags,
            file_size=file_size,
            owner_user_id=user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            created_by_ai_instance_id=created_by_ai_instance_id,
            session_id=session_id,
            project_id=project_id,
            source_execution_id=source_execution_id,
            asset_role=asset_role,
            visibility=visibility,
        )

        await self._upsert_metadata_entry(video_id, metadata)
        await self._prepare_default_poster(video_id)
        self._schedule_asset_created_event(user_id=user_id, video_id=video_id, source="upload", metadata=metadata, tags=tags or [])

        return build_saved_video_response(video_id=video_id, message="비디오가 성공적으로 업로드되었습니다")

    async def get_local_assets(self) -> dict[str, Any]:
        """로컬 비디오 에셋 목록 조회"""
        cached = self._get_cached_local_assets()
        if cached is not None:
            return cached

        metadata = await self.load_metadata()
        assets = []
        stale_video_ids: set[str] = set()

        for video_id, meta in list(metadata.items()):
            storage_key = self._metadata_store.ensure_storage_key(meta)
            if not storage_key:
                stale_video_ids.add(video_id)
                continue

            if await self._storage.exists(storage_key):
                stat = await self._storage.stat(storage_key)
                meta["file_size"] = stat["size"]
                meta["local_path"] = None  # Abstraction
                assets.append(meta)
            else:
                stale_video_ids.add(video_id)

        # stale 정리는 최신 metadata 기준으로 원자적 prune 처리
        if stale_video_ids:
            await self._prune_metadata_entries(stale_video_ids)

        response = {"success": True, "assets": assets, "count": len(assets)}
        if stale_video_ids:
            self._invalidate_cached_local_assets()
        else:
            self._set_cached_local_assets(response)
        return clone_json_value(response)

    @asynccontextmanager
    async def open_asset_stream(self, video_id: str) -> AsyncIterator[Any]:
        """비디오 파일 스트림 제공 (Context Manager)"""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        async with self._storage.open_read(storage_key) as stream:
            yield stream

    async def get_asset_extension(self, video_id: str) -> str:
        """비디오 확장자 반환"""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            return ".mp4"

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if storage_key and "." in storage_key:
            return "." + storage_key.split(".")[-1]
        return ".mp4"

    async def read_asset_bytes(self, video_id: str) -> bytes:
        """비디오 파일 바이트 반환"""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if not storage_key:
            raise HTTPException(status_code=404, detail="Video file not found")

        if not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        return await self._storage.read_bytes(storage_key)

    async def get_asset_info(self, video_id: str) -> dict[str, Any]:
        """비디오 메타데이터 조회"""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")
        return metadata[video_id]

    async def get_asset_stat(self, video_id: str) -> dict[str, Any]:
        """Return authoritative storage metadata without reading the asset body."""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        return await self._storage.stat(storage_key)

    async def read_poster_bytes(
        self,
        video_id: str,
        *,
        max_edge: int = 512,
        output_format: str = "webp",
    ) -> tuple[bytes, str]:
        started_at = time.perf_counter()
        normalized_max_edge = max(32, min(int(max_edge), 2048))
        normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_VIDEO_POSTER_FORMAT)
        cached = self._get_cached_poster_bytes(
            video_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
        )
        if cached is not None:
            logger.info(
                "[VideoPoster] cache_source=%s video_id=%s max_edge=%s format=%s total_ms=%s",
                "memory",
                video_id,
                normalized_max_edge,
                normalized_format,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return cached

        derivative_key = build_video_poster_key(
            video_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
        )
        if await self._storage.exists(derivative_key):
            persistent_payload = (
                await self._storage.read_bytes(derivative_key),
                derivative_image_mime_type(normalized_format, default=DEFAULT_VIDEO_POSTER_FORMAT),
            )
            self._set_cached_poster_bytes(
                video_id,
                max_edge=normalized_max_edge,
                output_format=normalized_format,
                payload=persistent_payload,
            )
            logger.info(
                "[VideoPoster] cache_source=%s video_id=%s max_edge=%s format=%s derivative_key=%s total_ms=%s",
                "persistent",
                video_id,
                normalized_max_edge,
                normalized_format,
                derivative_key,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return persistent_payload

        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        build_started_at = time.perf_counter()
        async with self._storage.as_local_file(storage_key) as local_path:
            poster_payload = await build_video_poster_bytes(
                local_path,
                max_edge=normalized_max_edge,
                output_format=normalized_format,
            )
        build_ms = round((time.perf_counter() - build_started_at) * 1000, 2)
        persist_ms = 0.0
        persist_started_at = time.perf_counter()
        try:
            await self._storage.write_bytes(derivative_key, poster_payload[0])
            persist_ms = round((time.perf_counter() - persist_started_at) * 1000, 2)
        except Exception as exc:
            logger.warning(
                "[VideoPoster] persist_failed=true video_id=%s max_edge=%s format=%s derivative_key=%s error=%s",
                video_id,
                normalized_max_edge,
                normalized_format,
                derivative_key,
                exc,
            )
        self._set_cached_poster_bytes(
            video_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
            payload=poster_payload,
        )
        logger.info(
            "[VideoPoster] cache_source=%s video_id=%s max_edge=%s format=%s derivative_key=%s build_ms=%s persist_ms=%s total_ms=%s",
            "built",
            video_id,
            normalized_max_edge,
            normalized_format,
            derivative_key,
            build_ms,
            persist_ms,
            round((time.perf_counter() - started_at) * 1000, 2),
        )
        return poster_payload

    async def delete_asset(self, video_id: str) -> dict[str, Any]:
        """비디오 에셋 삭제"""
        metadata = await self.load_metadata()
        if video_id not in metadata:
            raise HTTPException(status_code=404, detail="Video not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[video_id])
        if not storage_key:
            await self._delete_derivative_files(video_id)
            await self._delete_metadata_entry(video_id)
            return {"success": True, "message": "Metadata deleted (file key missing)"}

        if await self._storage.exists(storage_key):
            await self._storage.delete(storage_key)
        await self._delete_derivative_files(video_id)

        await self._delete_metadata_entry(video_id)
        return {"success": True, "message": "Video deleted successfully"}
