"""
Audio Storage Service
오디오 저장 및 관리 서비스
"""

from __future__ import annotations

import asyncio
import base64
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
    DEFAULT_AUDIO_COVER_FORMAT,
    DEFAULT_AUDIO_WAVEFORM_FORMAT,
    DEFAULT_AUDIO_WAVEFORM_HEIGHT,
    DEFAULT_AUDIO_WAVEFORM_WIDTH,
    build_audio_cover_key,
    build_audio_waveform_key,
    build_derivative_prefix,
    derivative_image_mime_type,
    normalize_derivative_image_format,
)
from kait_os_main.modules.common.storage_metadata_store import StorageMetadataStore
from kait_os_main.services.system.storage_factory import get_storage_router
from kait_os_main.utils.json_utils import clone_json_value

from ..config import config
from .storage_download import download_audio_with_redirects
from .storage_payloads import (
    build_downloaded_audio_metadata,
    build_generated_audio_metadata,
    build_saved_audio_response,
    build_uploaded_audio_metadata,
)
from .storage_preview_ops import AudioCoverNotFoundError, build_audio_cover_bytes, build_audio_waveform_bytes

logger = logging.getLogger(__name__)

_LOCAL_ASSETS_CACHE_TTL_SECONDS = 3.0


def _extension_from_mime_type(mime_type: str | None) -> str:
    normalized = str(mime_type or "").strip().lower()
    return {
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/mp4": "m4a",
        "audio/m4a": "m4a",
        "audio/aac": "aac",
        "audio/ogg": "ogg",
        "audio/flac": "flac",
    }.get(normalized, "mp3")


class StorageService:
    """오디오 저장 및 관리 서비스"""

    _MAX_REDIRECTS = 10
    _STREAM_CHUNK_SIZE = 1024 * 1024
    _local_assets_cache_lock = RLock()
    _local_assets_cache: dict[str, tuple[float, dict[str, Any]]] = {}
    _waveform_cache_lock = RLock()
    _waveform_cache: dict[str, tuple[float, tuple[bytes, str]]] = {}
    _cover_cache_lock = RLock()
    _cover_cache: dict[str, tuple[float, tuple[bytes, str]]] = {}

    def __init__(self, storage: StorageInterface | None = None) -> None:
        if storage is None:
            storage = get_storage_router().get_storage("audios")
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

    def _schedule_asset_created_event(
        self,
        *,
        user_id: str | None,
        audio_id: str,
        source: str,
        metadata: dict[str, Any],
        tags: list[str] | None = None,
    ) -> None:
        if not user_id:
            return
        event_payload = build_gallery_asset_event_payload(
            asset_id=audio_id,
            media_type="audio",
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

    def _waveform_cache_key(self, audio_id: str, *, max_width: int, height: int, output_format: str) -> str:
        return (
            f"{self._metadata_store.cache_identity()}:waveform:{audio_id}:"
            f"{int(max_width)}:{int(height)}:{str(output_format).lower()}"
        )

    def _get_cached_waveform_bytes(
        self,
        audio_id: str,
        *,
        max_width: int,
        height: int,
        output_format: str,
    ) -> tuple[bytes, str] | None:
        cache_key = self._waveform_cache_key(
            audio_id,
            max_width=max_width,
            height=height,
            output_format=output_format,
        )
        now = time.monotonic()
        with self._waveform_cache_lock:
            cached = self._waveform_cache.get(cache_key)
            if cached is None:
                return None
            expires_at, payload = cached
            if expires_at <= now:
                self._waveform_cache.pop(cache_key, None)
                return None
            data, mime = payload
            return bytes(data), str(mime)

    def _set_cached_waveform_bytes(
        self,
        audio_id: str,
        *,
        max_width: int,
        height: int,
        output_format: str,
        payload: tuple[bytes, str],
    ) -> None:
        cache_key = self._waveform_cache_key(
            audio_id,
            max_width=max_width,
            height=height,
            output_format=output_format,
        )
        data, mime = payload
        with self._waveform_cache_lock:
            self._waveform_cache[cache_key] = (
                time.monotonic() + _LOCAL_ASSETS_CACHE_TTL_SECONDS,
                (bytes(data), str(mime)),
            )

    def _invalidate_cached_waveforms(self, audio_id: str | None = None) -> None:
        prefix = f"{self._metadata_store.cache_identity()}:waveform:"
        if audio_id:
            prefix = f"{prefix}{audio_id}:"
        with self._waveform_cache_lock:
            stale_keys = [key for key in self._waveform_cache if key.startswith(prefix)]
            for key in stale_keys:
                self._waveform_cache.pop(key, None)

    def _cover_cache_key(self, audio_id: str, *, max_edge: int, output_format: str) -> str:
        return (
            f"{self._metadata_store.cache_identity()}:cover:{audio_id}:"
            f"{int(max_edge)}:{str(output_format).lower()}"
        )

    def _get_cached_cover_bytes(
        self,
        audio_id: str,
        *,
        max_edge: int,
        output_format: str,
    ) -> tuple[bytes, str] | None:
        cache_key = self._cover_cache_key(audio_id, max_edge=max_edge, output_format=output_format)
        now = time.monotonic()
        with self._cover_cache_lock:
            cached = self._cover_cache.get(cache_key)
            if cached is None:
                return None
            expires_at, payload = cached
            if expires_at <= now:
                self._cover_cache.pop(cache_key, None)
                return None
            data, mime = payload
            return bytes(data), str(mime)

    def _set_cached_cover_bytes(
        self,
        audio_id: str,
        *,
        max_edge: int,
        output_format: str,
        payload: tuple[bytes, str],
    ) -> None:
        cache_key = self._cover_cache_key(audio_id, max_edge=max_edge, output_format=output_format)
        data, mime = payload
        with self._cover_cache_lock:
            self._cover_cache[cache_key] = (
                time.monotonic() + _LOCAL_ASSETS_CACHE_TTL_SECONDS,
                (bytes(data), str(mime)),
            )

    def _invalidate_cached_covers(self, audio_id: str | None = None) -> None:
        prefix = f"{self._metadata_store.cache_identity()}:cover:"
        if audio_id:
            prefix = f"{prefix}{audio_id}:"
        with self._cover_cache_lock:
            stale_keys = [key for key in self._cover_cache if key.startswith(prefix)]
            for key in stale_keys:
                self._cover_cache.pop(key, None)

    async def _delete_derivative_files(self, audio_id: str) -> None:
        derivative_prefix = build_derivative_prefix("audio", audio_id)
        derivative_keys = await self._storage.list(derivative_prefix)
        for derivative_key in derivative_keys:
            await self._storage.delete(derivative_key)

    async def _prepare_default_waveform(self, audio_id: str) -> None:
        try:
            await self.read_waveform_bytes(
                audio_id,
                max_width=DEFAULT_AUDIO_WAVEFORM_WIDTH,
                height=DEFAULT_AUDIO_WAVEFORM_HEIGHT,
                output_format=DEFAULT_AUDIO_WAVEFORM_FORMAT,
            )
        except Exception as exc:
            logger.warning(
                "[AudioWaveform] prebuild_failed=true audio_id=%s width=%s height=%s format=%s error=%s",
                audio_id,
                DEFAULT_AUDIO_WAVEFORM_WIDTH,
                DEFAULT_AUDIO_WAVEFORM_HEIGHT,
                DEFAULT_AUDIO_WAVEFORM_FORMAT,
                exc,
            )

    async def load_metadata(self) -> dict[str, Any]:
        return await self._metadata_store.load()

    async def save_metadata(self, metadata: dict[str, Any]) -> None:
        await self._metadata_store.save(metadata)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_waveforms()
        self._invalidate_cached_covers()

    async def _upsert_metadata_entry(self, audio_id: str, entry: dict[str, Any]) -> None:
        await self._metadata_store.upsert_entry(entry_id=audio_id, entry=entry)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_waveforms(audio_id)
        self._invalidate_cached_covers(audio_id)

    async def _delete_metadata_entry(self, audio_id: str) -> bool:
        deleted = await self._metadata_store.delete_entry(entry_id=audio_id)
        if deleted:
            self._invalidate_cached_local_assets()
            self._invalidate_cached_waveforms(audio_id)
            self._invalidate_cached_covers(audio_id)
        return deleted

    async def _prune_metadata_entries(self, audio_ids: set[str]) -> None:
        await self._metadata_store.prune_entries(entry_ids=audio_ids)
        self._invalidate_cached_local_assets()
        for audio_id in audio_ids:
            self._invalidate_cached_waveforms(str(audio_id))
            self._invalidate_cached_covers(str(audio_id))

    async def save_downloaded_audio(
        self,
        audio_url: str,
        title: str,
        description: str | None = None,
        source: str = "unknown",
        prompt: str | None = None,
        model: str | None = None,
        duration_seconds: float | None = None,
        mime_type: str | None = None,
        headers: dict[str, str] | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "gallery_item",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        audio_id = str(uuid.uuid4())
        file_extension = _extension_from_mime_type(mime_type)

        url_path = audio_url.split("?", 1)[0]
        if "." in url_path.split("/")[-1]:
            ext = url_path.rsplit(".", 1)[-1].lower()
            if f".{ext}" in config.ALLOWED_EXTENSIONS:
                file_extension = ext

        storage_key = f"{audio_id}.{file_extension}"
        download_result = await download_audio_with_redirects(
            storage=self._storage,
            audio_url=audio_url,
            storage_key=storage_key,
            headers=headers,
            max_redirects=self._MAX_REDIRECTS,
            stream_chunk_size=self._STREAM_CHUNK_SIZE,
            logger=logger,
        )
        if not download_result:
            raise HTTPException(status_code=500, detail="Failed to download audio")

        stat = await self._storage.stat(storage_key)
        resolved_mime_type = download_result.get("content_type") or mime_type
        metadata = build_downloaded_audio_metadata(
            audio_id=audio_id,
            audio_url=audio_url,
            storage_key=storage_key,
            title=title,
            description=description,
            source=source,
            prompt=prompt,
            model=model,
            duration_seconds=duration_seconds,
            mime_type=resolved_mime_type,
            file_size=stat["size"],
            owner_user_id=user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            created_by_ai_instance_id=created_by_ai_instance_id,
            session_id=session_id,
            project_id=project_id,
            source_execution_id=source_execution_id,
            asset_role=asset_role,
            visibility=visibility,
        )
        await self._upsert_metadata_entry(audio_id, metadata)
        await self._prepare_default_waveform(audio_id)
        logger.info("[AudioStorage] Saved audio: %s (source=%s, size=%s)", audio_id, source, stat["size"])
        self._schedule_asset_created_event(user_id=user_id, audio_id=audio_id, source=source, metadata=metadata)
        return build_saved_audio_response(audio_id=audio_id, message="Audio downloaded successfully")

    async def save_audio_bytes(
        self,
        *,
        audio_bytes: bytes,
        source: str,
        title: str | None = None,
        description: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
        duration_seconds: float | None = None,
        mime_type: str | None = None,
        file_extension: str | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "generated_output",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        try:
            audio_id = str(uuid.uuid4())
            resolved_extension = file_extension or _extension_from_mime_type(mime_type)
            storage_key = f"{audio_id}.{resolved_extension}"
            await self._storage.write_bytes(storage_key, audio_bytes)

            metadata = build_generated_audio_metadata(
                audio_id=audio_id,
                source=source,
                storage_key=storage_key,
                title=title,
                description=description,
                prompt=prompt,
                model=model,
                duration_seconds=duration_seconds,
                mime_type=mime_type,
                file_size=len(audio_bytes),
                owner_user_id=user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                created_by_ai_instance_id=created_by_ai_instance_id,
                session_id=session_id,
                project_id=project_id,
                source_execution_id=source_execution_id,
                asset_role=asset_role,
                visibility=visibility,
            )
            await self._upsert_metadata_entry(audio_id, metadata)
            await self._prepare_default_waveform(audio_id)
            logger.info("[AudioStorage] Saved audio bytes: %s (source=%s)", audio_id, source)
            self._schedule_asset_created_event(user_id=user_id, audio_id=audio_id, source=source, metadata=metadata)
            return build_saved_audio_response(audio_id=audio_id, message="Audio saved successfully")
        except Exception as exc:
            logger.error("[AudioStorage] Failed to save audio bytes: %s", exc)
            return {"success": False, "error": str(exc), "message": "Failed to save audio"}

    async def save_base64_audio(
        self,
        *,
        b64_data: str,
        source: str,
        title: str | None = None,
        description: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
        duration_seconds: float | None = None,
        mime_type: str | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "generated_output",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        audio_bytes = base64.b64decode(b64_data)
        return await self.save_audio_bytes(
            audio_bytes=audio_bytes,
            source=source,
            title=title,
            description=description,
            prompt=prompt,
            model=model,
            duration_seconds=duration_seconds,
            mime_type=mime_type,
            user_id=user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            created_by_ai_instance_id=created_by_ai_instance_id,
            session_id=session_id,
            project_id=project_id,
            source_execution_id=source_execution_id,
            asset_role=asset_role,
            visibility=visibility,
        )

    async def save_uploaded_audio(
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
        file_extension = Path(file.filename or "").suffix.lower()
        if file_extension not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail="지원하지 않는 파일 형식입니다")
        if file.size and file.size > config.MAX_FILE_SIZE:
            raise HTTPException(status_code=400, detail="파일 크기는 50MB를 초과할 수 없습니다")

        audio_id = str(uuid.uuid4())
        storage_key = f"{audio_id}{file_extension}"

        total_size = 0
        async with self._storage.open_write(storage_key) as writer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > config.MAX_FILE_SIZE:
                    raise HTTPException(status_code=400, detail="파일 크기는 50MB를 초과할 수 없습니다")
                await writer.write(chunk)

        metadata = build_uploaded_audio_metadata(
            audio_id=audio_id,
            storage_key=storage_key,
            original_filename=file.filename or f"{audio_id}{file_extension}",
            title=title,
            description=description,
            tags=tags,
            file_size=file.size or total_size,
            owner_user_id=user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            created_by_ai_instance_id=created_by_ai_instance_id,
            session_id=session_id,
            project_id=project_id,
            source_execution_id=source_execution_id,
            asset_role=asset_role,
            visibility=visibility,
        )
        await self._upsert_metadata_entry(audio_id, metadata)
        await self._prepare_default_waveform(audio_id)
        self._schedule_asset_created_event(user_id=user_id, audio_id=audio_id, source="upload", metadata=metadata, tags=tags or [])
        return build_saved_audio_response(audio_id=audio_id, message="오디오가 성공적으로 업로드되었습니다")

    async def get_local_assets(self) -> dict[str, Any]:
        cached = self._get_cached_local_assets()
        if cached is not None:
            return cached

        metadata = await self.load_metadata()
        assets = []
        stale_audio_ids: set[str] = set()

        for audio_id, meta in list(metadata.items()):
            storage_key = self._metadata_store.ensure_storage_key(meta)
            if not storage_key:
                stale_audio_ids.add(audio_id)
                continue
            if await self._storage.exists(storage_key):
                stat = await self._storage.stat(storage_key)
                meta["file_size"] = stat["size"]
                meta["local_path"] = None
                assets.append(meta)
            else:
                stale_audio_ids.add(audio_id)

        if stale_audio_ids:
            await self._prune_metadata_entries(stale_audio_ids)

        response = {"success": True, "assets": assets, "count": len(assets)}
        if stale_audio_ids:
            self._invalidate_cached_local_assets()
        else:
            self._set_cached_local_assets(response)
        return clone_json_value(response)

    @asynccontextmanager
    async def open_asset_stream(
        self, audio_id: str, *, expected_info: dict[str, Any] | None = None,
    ) -> AsyncIterator[Any]:
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")
        if expected_info is not None and metadata[audio_id] != expected_info:
            raise HTTPException(status_code=409, detail="Audio metadata changed before read")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        async with self._storage.open_read(storage_key) as stream:
            yield stream

    async def get_asset_extension(self, audio_id: str) -> str:
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            return ".mp3"

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if storage_key and "." in storage_key:
            return "." + storage_key.rsplit(".", 1)[-1]
        return ".mp3"

    async def get_asset_info(self, audio_id: str) -> dict[str, Any]:
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")
        return metadata[audio_id]

    async def get_asset_stat(self, audio_id: str) -> dict[str, Any]:
        """Return authoritative storage metadata without reading the asset body."""
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        return await self._storage.stat(storage_key)

    async def read_asset_bytes(self, audio_id: str) -> bytes:
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        return await self._storage.read_bytes(storage_key)

    async def read_waveform_bytes(
        self,
        audio_id: str,
        *,
        max_width: int = 1024,
        height: int = 256,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        started_at = time.perf_counter()
        normalized_width = max(64, min(int(max_width), 4096))
        normalized_height = max(32, min(int(height), 1024))
        normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_AUDIO_WAVEFORM_FORMAT)
        cached = self._get_cached_waveform_bytes(
            audio_id,
            max_width=normalized_width,
            height=normalized_height,
            output_format=normalized_format,
        )
        if cached is not None:
            logger.info(
                "[AudioWaveform] cache_source=%s audio_id=%s width=%s height=%s format=%s total_ms=%s",
                "memory",
                audio_id,
                normalized_width,
                normalized_height,
                normalized_format,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return cached

        derivative_key = build_audio_waveform_key(
            audio_id,
            max_width=normalized_width,
            height=normalized_height,
            output_format=normalized_format,
        )
        if await self._storage.exists(derivative_key):
            persistent_payload = (
                await self._storage.read_bytes(derivative_key),
                derivative_image_mime_type(normalized_format, default=DEFAULT_AUDIO_WAVEFORM_FORMAT),
            )
            self._set_cached_waveform_bytes(
                audio_id,
                max_width=normalized_width,
                height=normalized_height,
                output_format=normalized_format,
                payload=persistent_payload,
            )
            logger.info(
                "[AudioWaveform] cache_source=%s audio_id=%s width=%s height=%s format=%s derivative_key=%s total_ms=%s",
                "persistent",
                audio_id,
                normalized_width,
                normalized_height,
                normalized_format,
                derivative_key,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return persistent_payload

        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        build_started_at = time.perf_counter()
        async with self._storage.as_local_file(storage_key) as local_path:
            waveform_payload = await build_audio_waveform_bytes(
                local_path,
                max_width=normalized_width,
                height=normalized_height,
                output_format=normalized_format,
            )
        build_ms = round((time.perf_counter() - build_started_at) * 1000, 2)
        persist_ms = 0.0
        persist_started_at = time.perf_counter()
        try:
            await self._storage.write_bytes(derivative_key, waveform_payload[0])
            persist_ms = round((time.perf_counter() - persist_started_at) * 1000, 2)
        except Exception as exc:
            logger.warning(
                "[AudioWaveform] persist_failed=true audio_id=%s width=%s height=%s format=%s derivative_key=%s error=%s",
                audio_id,
                normalized_width,
                normalized_height,
                normalized_format,
                derivative_key,
                exc,
            )
        self._set_cached_waveform_bytes(
            audio_id,
            max_width=normalized_width,
            height=normalized_height,
            output_format=normalized_format,
            payload=waveform_payload,
        )
        logger.info(
            "[AudioWaveform] cache_source=%s audio_id=%s width=%s height=%s format=%s derivative_key=%s build_ms=%s persist_ms=%s total_ms=%s",
            "built",
            audio_id,
            normalized_width,
            normalized_height,
            normalized_format,
            derivative_key,
            build_ms,
            persist_ms,
            round((time.perf_counter() - started_at) * 1000, 2),
        )
        return waveform_payload

    async def read_cover_bytes(
        self,
        audio_id: str,
        *,
        max_edge: int = 1024,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        started_at = time.perf_counter()
        normalized_edge = max(64, min(int(max_edge), 2048))
        normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_AUDIO_COVER_FORMAT)
        cached = self._get_cached_cover_bytes(
            audio_id,
            max_edge=normalized_edge,
            output_format=normalized_format,
        )
        if cached is not None:
            logger.info(
                "[AudioCover] cache_source=%s audio_id=%s max_edge=%s format=%s total_ms=%s",
                "memory",
                audio_id,
                normalized_edge,
                normalized_format,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return cached

        derivative_key = build_audio_cover_key(
            audio_id,
            max_edge=normalized_edge,
            output_format=normalized_format,
        )
        if await self._storage.exists(derivative_key):
            persistent_payload = (
                await self._storage.read_bytes(derivative_key),
                derivative_image_mime_type(normalized_format, default=DEFAULT_AUDIO_COVER_FORMAT),
            )
            self._set_cached_cover_bytes(
                audio_id,
                max_edge=normalized_edge,
                output_format=normalized_format,
                payload=persistent_payload,
            )
            logger.info(
                "[AudioCover] cache_source=%s audio_id=%s max_edge=%s format=%s derivative_key=%s total_ms=%s",
                "persistent",
                audio_id,
                normalized_edge,
                normalized_format,
                derivative_key,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return persistent_payload

        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        try:
            build_started_at = time.perf_counter()
            async with self._storage.as_local_file(storage_key) as local_path:
                cover_payload = await build_audio_cover_bytes(
                    local_path,
                    max_edge=normalized_edge,
                    output_format=normalized_format,
                )
            build_ms = round((time.perf_counter() - build_started_at) * 1000, 2)
        except AudioCoverNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Audio cover art not found") from exc

        persist_ms = 0.0
        persist_started_at = time.perf_counter()
        try:
            await self._storage.write_bytes(derivative_key, cover_payload[0])
            persist_ms = round((time.perf_counter() - persist_started_at) * 1000, 2)
        except Exception as exc:
            logger.warning(
                "[AudioCover] persist_failed=true audio_id=%s max_edge=%s format=%s derivative_key=%s error=%s",
                audio_id,
                normalized_edge,
                normalized_format,
                derivative_key,
                exc,
            )

        self._set_cached_cover_bytes(
            audio_id,
            max_edge=normalized_edge,
            output_format=normalized_format,
            payload=cover_payload,
        )
        logger.info(
            "[AudioCover] cache_source=%s audio_id=%s max_edge=%s format=%s derivative_key=%s build_ms=%s persist_ms=%s total_ms=%s",
            "built",
            audio_id,
            normalized_edge,
            normalized_format,
            derivative_key,
            build_ms,
            persist_ms,
            round((time.perf_counter() - started_at) * 1000, 2),
        )
        return cover_payload

    async def delete_asset(self, audio_id: str) -> dict[str, Any]:
        metadata = await self.load_metadata()
        if audio_id not in metadata:
            raise HTTPException(status_code=404, detail="Audio not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[audio_id])
        if not storage_key:
            await self._delete_derivative_files(audio_id)
            await self._delete_metadata_entry(audio_id)
            return {"success": True, "message": "Metadata deleted (file key missing)"}

        if await self._storage.exists(storage_key):
            await self._storage.delete(storage_key)
        await self._delete_derivative_files(audio_id)
        await self._delete_metadata_entry(audio_id)
        return {"success": True, "message": "Audio deleted successfully"}
