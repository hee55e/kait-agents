"""
AI Content Service
AI 생성 콘텐츠 관리 서비스
"""

from __future__ import annotations

import base64
import io
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile
from PIL import Image

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.modules.common.storage_metadata_store import StorageMetadataStore, ensure_storage_key
from kait_os_main.services.system.storage_factory import get_storage_router

logger = logging.getLogger(__name__)


class AIContentService:
    """AI 생성 콘텐츠 관리 서비스"""

    def __init__(self, storage: StorageInterface | None = None) -> None:
        if storage is None:
            storage = get_storage_router().get_storage("ai_content")
        self._storage = storage
        self._metadata_key = "metadata.json"
        self._metadata_store = StorageMetadataStore(storage=self._storage, metadata_key=self._metadata_key)
        self._root = getattr(self._storage, "_root", None)

    def _local_path_for_key(self, key: str) -> str:
        if isinstance(self._root, Path):
            return str(self._root / key)
        return f"storage://ai_content/{key}"

    async def load_metadata(self) -> dict[str, Any]:
        """AI 생성 콘텐츠 메타데이터 로드"""
        return await self._metadata_store.load()

    async def save_metadata(self, metadata: dict[str, Any]) -> None:
        """AI 생성 콘텐츠 메타데이터 저장"""
        await self._metadata_store.save(metadata)

    async def register_ai_content(
        self,
        ai_instance_id: str,
        processor_id: str,
        title: str,
        image_base64: str,
        description: str | None = None,
        content_type: str = "image",
        prompt: str | None = None,
        model: str | None = None,
        tags: list[str] | None = None,
        metadata: dict | None = None,
    ) -> dict[str, Any]:
        """AI가 생성한 콘텐츠를 영구 에셋으로 등록"""
        content_id = str(uuid.uuid4())

        if not image_base64:
            raise HTTPException(status_code=400, detail="No image data provided")

        image_data = base64.b64decode(image_base64)

        img = Image.open(io.BytesIO(image_data))
        img_format = img.format.lower() if img.format else "png"

        local_filename = f"{content_id}.{img_format}"

        await self._storage.write_bytes(local_filename, image_data)

        file_size = len(image_data)

        content_metadata = {
            "id": content_id,
            "title": title,
            "description": description,
            "content_type": content_type,
            "local_path": self._local_path_for_key(local_filename),
            "storage_key": local_filename,
            "source": "ai_generated",
            "generation_details": {
                "creator_ai_instance_id": ai_instance_id,
                "creator_processor_id": processor_id,
                "prompt": prompt,
                "model": model,
                "timestamp": datetime.now().isoformat(),
            },
            "tags": tags or [],
            "metadata": metadata or {},
            "file_size": file_size,
            "created_at": datetime.now().isoformat(),
        }

        await self._metadata_store.upsert_entry(entry_id=content_id, entry=content_metadata)

        return {
            "success": True,
            "content_id": content_id,
            "local_path": content_metadata["local_path"],
            "metadata": content_metadata,
            "message": "AI generated content registered successfully",
        }

    async def save_ai_content_file(
        self,
        file: UploadFile,
        title: str,
        description: str | None = None,
        content_type: str = "image",
        prompt: str | None = None,
        model: str | None = None,
        tags: list[str] | None = None,
        metadata: dict | None = None,
    ) -> dict[str, Any]:
        """AI 생성 콘텐츠 파일 저장 (레거시 - 파일 업로드 방식)"""
        content_id = str(uuid.uuid4())

        file_extension = file.filename.split(".")[-1] if "." in file.filename else "bin"
        local_filename = f"{content_id}.{file_extension}"

        total_size = 0
        async with self._storage.open_write(local_filename) as writer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                await writer.write(chunk)

        content_metadata = {
            "id": content_id,
            "title": title,
            "description": description,
            "content_type": content_type,
            "prompt": prompt,
            "model": model,
            "tags": tags or [],
            "metadata": metadata or {},
            "local_path": self._local_path_for_key(local_filename),
            "storage_key": local_filename,
            "file_size": total_size,
            "created_at": datetime.now().isoformat(),
            "original_filename": file.filename,
        }

        await self._metadata_store.upsert_entry(entry_id=content_id, entry=content_metadata)

        return {
            "success": True,
            "content_id": content_id,
            "local_path": content_metadata["local_path"],
            "message": "AI generated content saved successfully",
        }

    async def get_ai_contents(self) -> dict[str, Any]:
        """AI 생성 콘텐츠 목록 조회"""
        all_metadata = await self.load_metadata()
        contents = list(all_metadata.values())

        contents.sort(key=lambda x: x.get("created_at", ""), reverse=True)

        return {"success": True, "contents": contents, "count": len(contents)}

    async def get_ai_content_path(self, content_id: str) -> Path:
        """AI 생성 콘텐츠 파일 경로 반환"""
        all_metadata = await self.load_metadata()
        if content_id not in all_metadata:
            raise HTTPException(status_code=404, detail="Content not found")

        content_meta = all_metadata[content_id]
        storage_key = ensure_storage_key(content_meta)
        if not storage_key:
            raise HTTPException(status_code=404, detail="File not found")

        if not await self._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="File not found")

        if not isinstance(self._root, Path):
            raise HTTPException(status_code=501, detail="Storage backend does not provide local file paths")

        return self._root / storage_key

    async def get_ai_content_info(self, content_id: str) -> dict[str, Any]:
        """AI 생성 콘텐츠 정보 조회"""
        all_metadata = await self.load_metadata()
        if content_id not in all_metadata:
            raise HTTPException(status_code=404, detail="Content not found")

        return all_metadata[content_id]

    async def delete_ai_content(self, content_id: str) -> dict[str, Any]:
        """AI 생성 콘텐츠 삭제"""
        all_metadata = await self.load_metadata()
        if content_id not in all_metadata:
            raise HTTPException(status_code=404, detail="Content not found")

        content_meta = all_metadata[content_id]
        storage_key = ensure_storage_key(content_meta)
        if not storage_key:
            raise HTTPException(status_code=404, detail="File not found")

        if await self._storage.exists(storage_key):
            await self._storage.delete(storage_key)

        await self._metadata_store.delete_entry(entry_id=content_id)

        return {"success": True, "message": "AI generated content deleted successfully"}
