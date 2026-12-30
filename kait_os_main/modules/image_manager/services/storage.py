"""
Image Storage Service
이미지 저장 및 관리 서비스
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import RLock
from typing import Any
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import HTTPException, UploadFile

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.state_emitter import emit_to_global_channel
from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.modules.common.derivative_storage import (
    DEFAULT_IMAGE_THUMB_FORMAT,
    DEFAULT_IMAGE_THUMB_MAX_EDGE,
    build_derivative_prefix,
    build_image_thumbnail_key,
    derivative_image_mime_type,
    normalize_derivative_image_format,
)
from kait_os_main.modules.common.storage_metadata_store import StorageMetadataStore
from kait_os_main.services.system.storage_factory import get_storage_router
from kait_os_main.utils.json_utils import clone_json_value

from ..config import config
from .storage_image_ops import build_thumbnail_bytes, encode_base64_if_needed, extract_image_info, resolve_image_format
from .storage_payloads import (
    build_asset_created_event_payload,
    build_base64_metadata,
    build_downloaded_metadata,
    build_prompt_text,
    build_saved_image_response,
    build_uploaded_metadata,
)

logger = logging.getLogger(__name__)

_LOCAL_ASSETS_CACHE_TTL_SECONDS = 3.0

# Upper bound on concurrent exists()/stat() probes while listing local assets.
# Each probe is a worker-thread syscall; unbounded fan-out would flood the
# default thread pool that also serves every other blocking filesystem call.
_LOCAL_ASSETS_PROBE_CONCURRENCY = 16

# PIL decode/downscale/encode is CPU-bound and holds a worker for a long time.
# Sharing the default executor with blocking filesystem calls starved every
# other request: a trivial to_thread hop measured 0.17ms idle and 1578ms while
# 80 thumbnails were building, which is why /gallery/stats took ~12s during a
# grid load. Image CPU work gets its own bounded executor so filesystem and
# request I/O keep their own workers.
_THUMBNAIL_MAX_WORKERS = 4
_THUMBNAIL_EXECUTOR = ThreadPoolExecutor(
    max_workers=_THUMBNAIL_MAX_WORKERS,
    thread_name_prefix="kait-thumbnail",
)


class StorageService:
    """이미지 저장 및 관리 서비스"""

    _local_assets_cache_lock = RLock()
    _local_assets_cache: dict[str, tuple[float, dict[str, Any]]] = {}
    _thumbnail_cache_lock = RLock()
    _thumbnail_cache: dict[str, tuple[float, tuple[bytes, str]]] = {}

    def __init__(self, storage: StorageInterface | None = None) -> None:
        if storage is None:
            storage = get_storage_router().get_storage("assets")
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

    def _thumbnail_cache_key(self, image_id: str, *, max_edge: int, output_format: str) -> str:
        return f"{self._metadata_store.cache_identity()}:thumbnail:{image_id}:{int(max_edge)}:{str(output_format).lower()}"

    def _get_cached_thumbnail_bytes(self, image_id: str, *, max_edge: int, output_format: str) -> tuple[bytes, str] | None:
        cache_key = self._thumbnail_cache_key(image_id, max_edge=max_edge, output_format=output_format)
        now = time.monotonic()
        with self._thumbnail_cache_lock:
            cached = self._thumbnail_cache.get(cache_key)
            if cached is None:
                return None
            expires_at, payload = cached
            if expires_at <= now:
                self._thumbnail_cache.pop(cache_key, None)
                return None
            data, mime = payload
            return bytes(data), str(mime)

    def _set_cached_thumbnail_bytes(
        self,
        image_id: str,
        *,
        max_edge: int,
        output_format: str,
        payload: tuple[bytes, str],
    ) -> None:
        cache_key = self._thumbnail_cache_key(image_id, max_edge=max_edge, output_format=output_format)
        data, mime = payload
        with self._thumbnail_cache_lock:
            self._thumbnail_cache[cache_key] = (
                time.monotonic() + _LOCAL_ASSETS_CACHE_TTL_SECONDS,
                (bytes(data), str(mime)),
            )

    def _invalidate_cached_thumbnails(self, image_id: str | None = None) -> None:
        prefix = f"{self._metadata_store.cache_identity()}:thumbnail:"
        if image_id:
            prefix = f"{prefix}{image_id}:"
        with self._thumbnail_cache_lock:
            stale_keys = [key for key in self._thumbnail_cache if key.startswith(prefix)]
            for key in stale_keys:
                self._thumbnail_cache.pop(key, None)

    async def _delete_derivative_files(self, image_id: str) -> None:
        derivative_prefix = build_derivative_prefix("image", image_id)
        derivative_keys = await self._storage.list(derivative_prefix)
        for derivative_key in derivative_keys:
            await self._storage.delete(derivative_key)

    async def _prepare_default_thumbnail(self, image_id: str) -> None:
        try:
            await self.read_thumbnail_bytes(
                image_id,
                max_edge=DEFAULT_IMAGE_THUMB_MAX_EDGE,
                output_format=DEFAULT_IMAGE_THUMB_FORMAT,
            )
        except Exception as exc:
            logger.warning(
                "[ImageThumbnail] prebuild_failed=true image_id=%s max_edge=%s format=%s error=%s",
                image_id,
                DEFAULT_IMAGE_THUMB_MAX_EDGE,
                DEFAULT_IMAGE_THUMB_FORMAT,
                exc,
            )

    async def get_metadata_entry(self, image_id: str) -> dict[str, Any] | None:
        """Read one metadata entry without cloning the whole metadata document.

        Observation capture reads back a single ``storage_key`` immediately
        after registering an image; ``load_metadata`` cloned all 2.9MB (~24ms)
        for that one field.
        """
        entry = await self._metadata_store.get_entry(image_id)
        if entry is None:
            return None
        return self._coerce_metadata_entry(image_id, entry)

    async def load_metadata(self) -> dict[str, Any]:
        """로컬 이미지 메타데이터 로드"""
        return await self._metadata_store.load()

    async def save_metadata(self, metadata: dict[str, Any]) -> None:
        """로컬 이미지 메타데이터 저장"""
        await self._metadata_store.save(metadata)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_thumbnails()

    async def _upsert_metadata_entry(self, image_id: str, entry: dict[str, Any]) -> None:
        """메타데이터 항목을 원자적으로 추가/갱신합니다."""
        await self._metadata_store.upsert_entry(entry_id=image_id, entry=entry)
        self._invalidate_cached_local_assets()
        self._invalidate_cached_thumbnails(image_id)

    async def _delete_metadata_entry(self, image_id: str) -> bool:
        """메타데이터 항목을 원자적으로 제거합니다."""
        deleted = await self._metadata_store.delete_entry(entry_id=image_id)
        if deleted:
            self._invalidate_cached_local_assets()
            self._invalidate_cached_thumbnails(image_id)
        return deleted

    async def _prune_metadata_entries(self, image_ids: set[str]) -> None:
        """주어진 이미지 ID들을 metadata에서 원자적으로 제거합니다."""
        await self._metadata_store.prune_entries(entry_ids=image_ids)
        self._invalidate_cached_local_assets()
        for image_id in image_ids:
            self._invalidate_cached_thumbnails(str(image_id))

    @staticmethod
    def _coerce_metadata_entry(image_id: str, entry: Any) -> dict[str, Any]:
        if isinstance(entry, dict):
            normalized = dict(entry)
        else:
            normalized = {}
        normalized.setdefault("id", image_id)
        return normalized

    async def download_image(self, image_url: str, storage_key: str) -> bool:
        """이미지 다운로드 (비동기)"""
        async with httpx.AsyncClient() as client:
            async with client.stream("GET", image_url) as response:
                if response.status_code != 200:
                    return False
                async with self._storage.open_write(storage_key) as writer:
                    async for chunk in response.aiter_bytes():
                        await writer.write(chunk)
                return True

    async def save_downloaded_image(
        self,
        image_url: str,
        title: str,
        description: str | None = None,
        source: str = "unknown",
        prompt: str | None = None,
        model: str | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "gallery_item",
        visibility: str | None = None,
    ) -> dict[str, Any]:
        """URL에서 이미지 다운로드 및 저장"""
        image_id = str(uuid.uuid4())
        file_extension = "jpg"

        if "." in image_url.split("/")[-1]:
            file_extension = image_url.split(".")[-1].split("?")[0]

        local_filename = f"{image_id}.{file_extension}"

        success = await self.download_image(image_url, local_filename)
        if not success:
            raise HTTPException(status_code=500, detail="Failed to download image")

        stat = await self._storage.stat(local_filename)

        metadata = build_downloaded_metadata(
            image_id=image_id,
            image_url=image_url,
            storage_key=local_filename,
            title=title,
            description=description,
            source=source,
            prompt=prompt,
            model=model,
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

        await self._upsert_metadata_entry(image_id, metadata)
        await self._prepare_default_thumbnail(image_id)

        if user_id:
            event_payload = build_asset_created_event_payload(asset_id=image_id, source=source, tags=[], metadata=metadata)
            asyncio.create_task(
                emit_to_global_channel(
                    user_id=user_id,
                    event_type=EventType.ASSET_CREATED,
                    data=event_payload,
                )
            )

        return build_saved_image_response(image_id=image_id, message="Image downloaded successfully")

    async def save_uploaded_image(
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
        """업로드된 이미지 저장"""
        file_extension = Path(file.filename).suffix.lower()

        if file_extension not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail="지원하지 않는 파일 형식입니다")

        if file.size and file.size > config.MAX_FILE_SIZE:
            raise HTTPException(status_code=400, detail="파일 크기는 10MB를 초과할 수 없습니다")

        image_id = str(uuid.uuid4())
        local_filename = f"{image_id}{file_extension}"

        total_size = 0
        async with self._storage.open_write(local_filename) as writer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > config.MAX_FILE_SIZE:
                    raise HTTPException(status_code=400, detail="파일 크기는 10MB를 초과할 수 없습니다")
                await writer.write(chunk)

        file_size = file.size or total_size

        metadata = build_uploaded_metadata(
            image_id=image_id,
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

        await self._upsert_metadata_entry(image_id, metadata)
        await self._prepare_default_thumbnail(image_id)

        if user_id:
            event_payload = build_asset_created_event_payload(
                asset_id=image_id,
                source="upload",
                tags=tags or [],
                metadata=metadata,
            )
            asyncio.create_task(
                emit_to_global_channel(
                    user_id=user_id,
                    event_type=EventType.ASSET_CREATED,
                    data=event_payload,
                )
            )

        return build_saved_image_response(image_id=image_id, message="이미지가 성공적으로 업로드되었습니다")

    async def save_base64_image(
        self,
        b64_data: str,
        source: str,
        title: str | None = None,
        description: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
        mime_type: str | None = None,
        user_id: str | None = None,
        owner_ai_instance_id: str | None = None,
        created_by_ai_instance_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        source_execution_id: str | None = None,
        asset_role: str = "generated_output",
        visibility: str | None = None,
        prepare_thumbnail: bool = True,
    ) -> dict[str, Any]:
        """Base64 인코딩된 이미지 저장 (Provider 네이티브 이미지 생성용)

        ``prepare_thumbnail=False`` skips the eager 512px derivative prebuild for
        callers whose asset is never shown as a gallery tile (for example
        ``internal_cache`` observation captures). The thumbnail is still built
        lazily on the first ``read_thumbnail_bytes`` request, so no reader loses
        the ability to obtain one.
        """
        try:
            is_svg = str(mime_type or "").split(";", 1)[0].strip().lower() == "image/svg+xml"
            if is_svg:
                from .storage_image_ops import MAX_STATIC_SVG_BYTES
                if len(b64_data) > 4 * ((MAX_STATIC_SVG_BYTES + 2) // 3):
                    raise ValueError("SVG exceeds the encoded admission limit")
            image_data = base64.b64decode(b64_data, validate=is_svg)
            img_format = resolve_image_format(
                image_data=image_data,
                mime_type=mime_type,
                allowed_extensions=config.ALLOWED_EXTENSIONS,
            )

            image_id = str(uuid.uuid4())
            local_filename = f"{image_id}.{img_format}"

            await self._storage.write_bytes(local_filename, image_data)

            metadata = build_base64_metadata(
                image_id=image_id,
                source=source,
                storage_key=local_filename,
                title=title,
                description=description,
                prompt=prompt,
                model=model,
                mime_type=mime_type,
                file_size=len(image_data),
                owner_user_id=user_id,
                owner_ai_instance_id=owner_ai_instance_id,
                created_by_ai_instance_id=created_by_ai_instance_id,
                session_id=session_id,
                project_id=project_id,
                source_execution_id=source_execution_id,
                asset_role=asset_role,
                visibility=visibility,
            )

            await self._upsert_metadata_entry(image_id, metadata)
            if img_format != "svg" and prepare_thumbnail:
                await self._prepare_default_thumbnail(image_id)

            logger.info(f"[StorageService] Saved base64 image: {image_id} (source={source})")

            if user_id:
                event_payload = build_asset_created_event_payload(asset_id=image_id, source=source, tags=[], metadata=metadata)
                asyncio.create_task(
                    emit_to_global_channel(
                        user_id=user_id,
                        event_type=EventType.ASSET_CREATED,
                        data=event_payload,
                    )
                )

            return build_saved_image_response(image_id=image_id, message="Image saved successfully", include_url=True)

        except Exception as e:
            logger.error(f"[StorageService] Failed to save base64 image: {e}")
            return {"success": False, "error": str(e), "message": "Failed to save image"}

    async def get_local_assets(self) -> dict[str, Any]:
        """로컬 이미지 에셋 목록 조회"""
        cached = self._get_cached_local_assets()
        if cached is not None:
            return cached

        metadata = await self.load_metadata()
        assets = []
        stale_image_ids: set[str] = set()

        # Preferred path: one directory read answers existence plus size for
        # every key. The per-key path below costs an admission check and two
        # syscalls per asset, which dominated the first gallery listing
        # (3655 assets -> ~7.3k calls, ~8s of event-loop CPU). Providers that
        # cannot enumerate cheaply return None and keep the old behaviour.
        scanned: dict[str, int] | None = None
        scan = getattr(self._storage, "scan_with_sizes", None)
        if callable(scan):
            # The scan only enumerates one directory level. A nested storage key
            # would therefore look absent and be pruned as stale, which deletes
            # real metadata. Only take the scan path when every key is flat.
            keys_are_flat = True
            for raw_meta in metadata.values():
                probe = self._coerce_metadata_entry("", raw_meta)
                probe_key = self._metadata_store.ensure_storage_key(probe)
                if probe_key and "/" in probe_key.replace("\\", "/"):
                    keys_are_flat = False
                    break

            if keys_are_flat:
                try:
                    scanned = await scan()
                except Exception as exc:
                    logger.warning("[ImageStorage] scan_with_sizes failed, falling back: %s", exc)
                    scanned = None

        if scanned is not None:
            for image_id, raw_meta in list(metadata.items()):
                meta = self._coerce_metadata_entry(str(image_id), raw_meta)
                storage_key = self._metadata_store.ensure_storage_key(meta)
                if not storage_key:
                    stale_image_ids.add(image_id)
                    continue

                size = scanned.get(Path(storage_key).name)
                if size is None:
                    stale_image_ids.add(image_id)
                    continue

                meta["file_size"] = size
                meta["local_path"] = None  # Abstraction
                assets.append(meta)
        else:
            # Each entry costs an exists() plus a stat(). Bounded concurrency
            # keeps the thread pool and disk queue from being flooded while
            # removing the serial wait.
            probe_semaphore = asyncio.Semaphore(_LOCAL_ASSETS_PROBE_CONCURRENCY)

            async def _probe_entry(image_id: str, raw_meta: Any) -> tuple[str, dict[str, Any] | None]:
                meta = self._coerce_metadata_entry(str(image_id), raw_meta)
                storage_key = self._metadata_store.ensure_storage_key(meta)
                if not storage_key:
                    return image_id, None

                async with probe_semaphore:
                    if not await self._storage.exists(storage_key):
                        return image_id, None
                    stat = await self._storage.stat(storage_key)

                meta["file_size"] = stat["size"]
                meta["local_path"] = None  # Abstraction
                return image_id, meta

            probed = await asyncio.gather(
                *(_probe_entry(image_id, raw_meta) for image_id, raw_meta in list(metadata.items()))
            )
            for image_id, meta in probed:
                if meta is None:
                    stale_image_ids.add(image_id)
                else:
                    assets.append(meta)

        # stale 정리는 최신 metadata 기준으로 원자적 prune 처리
        if stale_image_ids:
            await self._prune_metadata_entries(stale_image_ids)

        response = {"success": True, "assets": assets, "count": len(assets)}
        if stale_image_ids:
            self._invalidate_cached_local_assets()
        else:
            self._set_cached_local_assets(response)
        return clone_json_value(response)

    @asynccontextmanager
    async def open_asset_stream(self, image_id: str) -> AsyncIterator[Any]:
        """이미지 파일 스트림 제공 (Context Manager)"""
        metadata = await self.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata.get(image_id))
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Image file not found")

        async with self._storage.open_read(storage_key) as stream:
            yield stream

    async def get_asset_stat(self, image_id: str) -> dict[str, Any]:
        """Return authoritative storage metadata without reading the asset body."""
        metadata = await self.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata.get(image_id))
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Image file not found")

        return await self._storage.stat(storage_key)

    async def read_asset_bytes(self, image_id: str) -> bytes:
        """이미지 파일 바이트 반환"""
        metadata = await self.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata.get(image_id))
        if not storage_key or not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Image file not found")

        return await self._storage.read_bytes(storage_key)

    async def read_thumbnail_bytes(
        self,
        image_id: str,
        *,
        max_edge: int = 512,
        output_format: str = "webp",
    ) -> tuple[bytes, str]:
        started_at = time.perf_counter()
        normalized_max_edge = max(32, min(int(max_edge), 2048))
        normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_IMAGE_THUMB_FORMAT)
        cached = self._get_cached_thumbnail_bytes(
            image_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
        )
        if cached is not None:
            logger.info(
                "[ImageThumbnail] cache_source=%s image_id=%s max_edge=%s format=%s total_ms=%s",
                "memory",
                image_id,
                normalized_max_edge,
                normalized_format,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return cached

        derivative_key = build_image_thumbnail_key(
            image_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
        )
        if await self._storage.exists(derivative_key):
            persistent_payload = (
                await self._storage.read_bytes(derivative_key),
                derivative_image_mime_type(normalized_format, default=DEFAULT_IMAGE_THUMB_FORMAT),
            )
            self._set_cached_thumbnail_bytes(
                image_id,
                max_edge=normalized_max_edge,
                output_format=normalized_format,
                payload=persistent_payload,
            )
            logger.info(
                "[ImageThumbnail] cache_source=%s image_id=%s max_edge=%s format=%s derivative_key=%s total_ms=%s",
                "persistent",
                image_id,
                normalized_max_edge,
                normalized_format,
                derivative_key,
                round((time.perf_counter() - started_at) * 1000, 2),
            )
            return persistent_payload

        image_data = await self.read_asset_bytes(image_id)
        build_started_at = time.perf_counter()
        # Decode + downscale + encode is pure CPU work (PIL). Running it inline
        # inside this coroutine serialises the event loop, so a grid that asks
        # for many tiles at once stalls every other request behind image work.
        thumbnail_payload = await asyncio.get_running_loop().run_in_executor(
            _THUMBNAIL_EXECUTOR,
            partial(
                build_thumbnail_bytes,
                image_data,
                max_edge=normalized_max_edge,
                output_format=normalized_format,
            ),
        )
        build_ms = round((time.perf_counter() - build_started_at) * 1000, 2)
        persist_ms = 0.0
        persist_started_at = time.perf_counter()
        try:
            await self._storage.write_bytes(derivative_key, thumbnail_payload[0])
            persist_ms = round((time.perf_counter() - persist_started_at) * 1000, 2)
        except Exception as exc:
            logger.warning(
                "[ImageThumbnail] persist_failed=true image_id=%s max_edge=%s format=%s derivative_key=%s error=%s",
                image_id,
                normalized_max_edge,
                normalized_format,
                derivative_key,
                exc,
            )
        self._set_cached_thumbnail_bytes(
            image_id,
            max_edge=normalized_max_edge,
            output_format=normalized_format,
            payload=thumbnail_payload,
        )
        logger.info(
            "[ImageThumbnail] cache_source=%s image_id=%s max_edge=%s format=%s derivative_key=%s build_ms=%s persist_ms=%s total_ms=%s",
            "built",
            image_id,
            normalized_max_edge,
            normalized_format,
            derivative_key,
            build_ms,
            persist_ms,
            round((time.perf_counter() - started_at) * 1000, 2),
        )
        return thumbnail_payload

    async def delete_asset(self, image_id: str) -> dict[str, Any]:
        """로컬 이미지 에셋 삭제"""
        metadata = await self.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        storage_key = self._metadata_store.ensure_storage_key(metadata[image_id])
        if not storage_key:
            await self._delete_derivative_files(image_id)
            await self._delete_metadata_entry(image_id)
            return {"success": True, "message": "Metadata deleted (file key missing)"}

        if await self._storage.exists(storage_key):
            await self._storage.delete(storage_key)
        await self._delete_derivative_files(image_id)

        await self._delete_metadata_entry(image_id)
        return {"success": True, "message": "Image deleted successfully"}

    async def analyze_image(self, image_id: str, include_base64: bool = False) -> dict[str, Any]:
        """이미지 분석"""
        # read_asset_bytes 내부에서 존재 여부 체크 함
        image_data = await self.read_asset_bytes(image_id)

        return {
            "image_id": image_id,
            "image_info": extract_image_info(image_data),
            "base64_data": encode_base64_if_needed(image_data=image_data, include_base64=include_base64),
        }

    async def generate_prompt(self, image_id: str, prompt_type: str = "description") -> dict[str, Any]:
        """이미지 기반 프롬프트 생성"""
        metadata = await self.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        image_meta = self._coerce_metadata_entry(image_id, metadata.get(image_id))
        prompt = build_prompt_text(image_meta=image_meta, prompt_type=prompt_type)

        return {
            "image_id": image_id,
            "prompt_type": prompt_type,
            "generated_prompt": prompt,
            "image_info": {
                "title": image_meta.get("title", ""),
                "description": image_meta.get("description", ""),
                "tags": image_meta.get("tags", []),
                "source": image_meta.get("source", "unknown"),
            },
        }
