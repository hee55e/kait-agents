"""
User Storage Service
사용자 로컬 저장소 관리 (스토리지 추상화 기반)
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.core.storage.router import StorageRouter
from kait_os_main.services.system.storage_factory import get_storage_router

logger = logging.getLogger(__name__)


class SecurityError(Exception):
    """보안 관련 예외"""

    pass


class UserStorageService:
    """사용자 로컬 저장소 서비스"""

    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB
    ALLOWED_TOOL_EXTENSIONS = {".json"}
    ALLOWED_DOC_EXTENSIONS = {".txt", ".md", ".json", ".yaml", ".yml", ".xml", ".csv"}

    def __init__(self, storage: StorageInterface) -> None:
        self._storage = storage
        self._base_ready = False

    def validate_user_id(self, user_id: str) -> str:
        """사용자 ID 검증"""
        try:
            uuid.UUID(user_id)
            return user_id
        except ValueError:
            raise ValueError(f"Invalid user_id format: {user_id}")

    def _join_key(self, *parts: str) -> str:
        cleaned: list[str] = []
        for part in parts:
            if part is None:
                continue
            raw = str(part).replace("\\", "/").strip("/")
            if not raw:
                continue
            if ".." in raw.split("/"):
                raise SecurityError(f"Path traversal detected: {part}")
            cleaned.append(raw)
        return "/".join(cleaned)

    def _user_key(self, user_id: str, *parts: str) -> str:
        user_id = self.validate_user_id(user_id)
        return self._join_key(user_id, *parts)

    def _relative_key(self, user_id: str, key: str) -> str:
        prefix = f"{self.validate_user_id(user_id)}/"
        if key.startswith(prefix):
            return key[len(prefix) :]
        return key

    async def _ensure_base_ready(self) -> None:
        if self._base_ready:
            return
        await self._maybe_write_gitignore()
        self._base_ready = True

    async def _maybe_write_gitignore(self) -> None:
        if os.getenv("KAIT_ENV") != "development":
            return
        gitignore_key = ".gitignore"
        if await self._storage.exists(gitignore_key):
            return
        await self._storage.write_bytes(gitignore_key, b"# User storage - ignore all\n*\n!.gitignore\n!README.md\n")

    async def _ensure_user_storage(self, user_id: str) -> str:
        await self._ensure_base_ready()
        config_key = self._user_key(user_id, ".storage_config.json")
        if not await self._storage.exists(config_key):
            await self._initialize_user_storage(user_id)
        return user_id

    async def _initialize_user_storage(self, user_id: str) -> None:
        """사용자 저장소 초기 구조 생성"""
        config_key = self._user_key(user_id, ".storage_config.json")
        if not await self._storage.exists(config_key):
            config = {
                "version": "1.0",
                "created_at": datetime.now().isoformat(),
                "settings": {"auto_backup": True, "max_file_size_mb": 10},
            }
            await self._storage.write_bytes(config_key, json.dumps(config, indent=2).encode("utf-8"))

        readme_key = self._user_key(user_id, "README.md")
        if not await self._storage.exists(readme_key):
            content = (
                "# User Storage\n\n"
                "This is your personal KAIT storage directory.\n\n"
                "## Structure\n"
                "- `tools/` - Your custom tools\n"
                "- `documents/` - Your documents\n"
                "- `templates/` - Your templates\n"
                "- `exports/` - Exported/shared items\n"
            )
            await self._storage.write_bytes(readme_key, content.encode("utf-8"))

    async def _copy_key(self, source_key: str, dest_key: str) -> None:
        async with self._storage.open_read(source_key) as reader:
            async with self._storage.open_write(dest_key) as writer:
                while True:
                    chunk = await reader.read(1024 * 1024)
                    if not chunk:
                        break
                    await writer.write(chunk)

    async def _move_key(self, source_key: str, dest_key: str) -> None:
        await self._copy_key(source_key, dest_key)
        await self._storage.delete(source_key)

    def _to_display_path(self, key: str) -> str:
        parts = PurePosixPath(key).parts
        return str(Path(*parts))

    def _storage_path_for_user(self, user_id: str) -> str:
        root = getattr(self._storage, "_root", None)
        if isinstance(root, Path):
            return str(root / user_id)
        return f"storage://user/{self.validate_user_id(user_id)}"

    async def load_user_tools(self, user_id: str) -> list[dict]:
        """사용자 도구 로드"""
        await self._ensure_user_storage(user_id)
        tools_prefix = self._user_key(user_id, "tools")

        tools: list[dict] = []

        categories_meta: dict[str, Any] = {}
        meta_key = self._join_key(tools_prefix, "_categories.json")
        if await self._storage.exists(meta_key):
            try:
                categories_meta = json.loads(await self._storage.read_bytes(meta_key))
            except json.JSONDecodeError as e:
                logger.warning(f"Failed to parse _categories.json: {e}")

        keys = await self._storage.list(f"{tools_prefix}/")
        for key in keys:
            rel_key = self._relative_key(user_id, key)
            rel_path = PurePosixPath(rel_key)

            if rel_path.suffix != ".json":
                continue
            if rel_path.name.startswith("_") or rel_path.name.startswith("."):
                continue

            try:
                if not await self._storage.exists(key):
                    continue

                category = rel_path.parent.name
                if category == "tools":
                    category = "uncategorized"

                async with self._storage.open_read(key) as stream:
                    content = await stream.read()
                tool = json.loads(content)

                stat = await self._storage.stat(key)
                tool["_storage"] = {
                    "path": self._to_display_path(rel_key),
                    "category": category,
                    "modified": datetime.fromtimestamp(stat["mtime"]).isoformat(),
                    "size": stat["size"],
                }

                tool_name = tool.get("name", rel_path.stem)
                tool["_namespace"] = f"user.{category}.{tool_name}"

                if category in categories_meta:
                    tool["_category_meta"] = categories_meta[category]

                tools.append(tool)

            except Exception as e:
                logger.warning(f"Failed to load tool {key}: {e}")
                continue

        return sorted(tools, key=lambda x: (x["_storage"]["category"], x.get("name", "")))

    async def create_tool(self, user_id: str, category: str, tool_name: str, tool_data: dict) -> dict:
        """도구 생성/업데이트"""
        await self._ensure_user_storage(user_id)

        if not category or "/" in category or "\\" in category or ".." in category:
            raise ValueError(f"Invalid category name: {category}")

        if not tool_name or "/" in tool_name or "\\" in tool_name or ".." in tool_name:
            raise ValueError(f"Invalid tool name: {tool_name}")

        tool_key = self._user_key(user_id, "tools", category, f"{tool_name}.json")

        existed = await self._storage.exists(tool_key)
        if existed:
            backup_key = self._user_key(
                user_id,
                ".backups",
                datetime.now().strftime("%Y%m%d"),
                f"{tool_name}_{datetime.now().strftime('%H%M%S')}.json",
            )
            await self._copy_key(tool_key, backup_key)

        tool_data["name"] = tool_name
        metadata = tool_data.setdefault("_metadata", {})
        created_at = metadata.get("created_at")
        if not existed or not created_at:
            created_at = datetime.now().isoformat()
        metadata.update(
            {
                "created_at": created_at,
                "updated_at": datetime.now().isoformat(),
                "version": metadata.get("version", 0) + 1,
            }
        )

        await self._storage.write_bytes(tool_key, json.dumps(tool_data, indent=2, ensure_ascii=False).encode("utf-8"))

        return {
            "status": "created" if not existed else "updated",
            "namespace": f"user.{category}.{tool_name}",
            "path": self._to_display_path(self._relative_key(user_id, tool_key)),
        }

    async def delete_tool(self, user_id: str, category: str, tool_name: str) -> dict:
        """도구 삭제"""
        await self._ensure_user_storage(user_id)
        tool_key = self._user_key(user_id, "tools", category, f"{tool_name}.json")

        if not await self._storage.exists(tool_key):
            return {"status": "not_found"}

        trash_key = self._user_key(
            user_id,
            ".trash",
            datetime.now().strftime("%Y%m%d_%H%M%S"),
            f"{category}_{tool_name}.json",
        )

        await self._move_key(tool_key, trash_key)

        return {"status": "deleted", "backup": self._to_display_path(self._relative_key(user_id, trash_key))}

    async def load_tool_file(self, user_id: str, category: str, tool_name: str) -> dict[str, Any]:
        """특정 도구 파일 내용을 반환합니다."""
        await self._ensure_user_storage(user_id)
        tool_key = self._user_key(user_id, "tools", category, f"{tool_name}.json")

        if not await self._storage.exists(tool_key):
            raise FileNotFoundError(f"Tool '{category}/{tool_name}' not found")

        async with self._storage.open_read(tool_key) as stream:
            content = await stream.read()
            definition = json.loads(content)

        return {
            "category": category,
            "name": tool_name,
            "path": self._to_display_path(self._relative_key(user_id, tool_key)),
            "definition": definition,
        }

    async def export_tools(self, user_id: str, category: str | None = None) -> dict:
        """도구 내보내기"""
        await self._ensure_user_storage(user_id)
        tools = await self.load_user_tools(user_id)

        if category:
            tools = [t for t in tools if t["_storage"]["category"] == category]

        export_data = {"version": "1.0", "exported_at": datetime.now().isoformat(), "user_id": user_id, "tools": []}

        for tool in tools:
            export_tool = {k: v for k, v in tool.items() if not k.startswith("_")}
            export_tool["category"] = tool["_storage"]["category"]
            export_data["tools"].append(export_tool)

        export_key = self._user_key(
            user_id,
            "exports",
            f"tools_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json",
        )

        await self._storage.write_bytes(export_key, json.dumps(export_data, indent=2, ensure_ascii=False).encode("utf-8"))

        return {
            "status": "exported",
            "path": self._to_display_path(self._relative_key(user_id, export_key)),
            "tool_count": len(export_data["tools"]),
        }

    async def import_tools(self, user_id: str, import_data: dict) -> dict:
        """도구 가져오기"""
        imported = 0
        failed = 0

        tools = import_data.get("tools", [])
        for tool in tools:
            try:
                category = tool.pop("category", "imported")
                tool_name = tool.get("name", f"imported_{imported + failed}")

                await self.create_tool(user_id, category, tool_name, tool)
                imported += 1
            except Exception as e:
                logger.error(f"Failed to import tool: {e}")
                failed += 1

        return {"status": "completed", "imported": imported, "failed": failed}

    async def get_storage_stats(self, user_id: str) -> dict:
        """저장소 통계"""
        await self._ensure_user_storage(user_id)

        stats: dict[str, Any] = {
            "total_size": 0,
            "tools": {"count": 0, "categories": set(), "size": 0},
            "documents": {"count": 0, "size": 0},
            "templates": {"count": 0, "size": 0},
            "storage_path": self._storage_path_for_user(user_id),
        }

        keys = await self._storage.list(f"{user_id}/")
        for key in keys:
            rel_key = self._relative_key(user_id, key)
            rel_path = PurePosixPath(rel_key)

            if not rel_path.parts:
                continue
            if rel_path.name.startswith("."):
                continue

            stat = await self._storage.stat(key)
            size = stat["size"]
            stats["total_size"] += size

            if rel_path.parts[0] == "tools":
                stats["tools"]["count"] += 1
                stats["tools"]["size"] += size
                if len(rel_path.parts) > 1:
                    stats["tools"]["categories"].add(rel_path.parts[1])
            elif rel_path.parts[0] == "documents":
                stats["documents"]["count"] += 1
                stats["documents"]["size"] += size
            elif rel_path.parts[0] == "templates":
                stats["templates"]["count"] += 1
                stats["templates"]["size"] += size

        stats["tools"]["categories"] = sorted(list(stats["tools"]["categories"]))

        for key in ["total_size", "tools", "documents", "templates"]:
            if isinstance(stats[key], dict):
                stats[key]["size_mb"] = round(stats[key]["size"] / (1024 * 1024), 2)
            else:
                stats[f"{key}_mb"] = round(stats[key] / (1024 * 1024), 2)

        return stats

    # ============================================================================
    # 필터 관리 (Filters Management)
    # ============================================================================

    async def load_user_filters(self, user_id: str) -> list[dict]:
        """
        사용자 필터 로드 (tools 패턴과 동일)

        Returns:
            List[Dict]: 필터 정의 리스트
        """
        await self._ensure_user_storage(user_id)
        filters_prefix = self._user_key(user_id, "filters")

        filters: list[dict] = []

        keys = await self._storage.list(f"{filters_prefix}/")
        for key in keys:
            rel_key = self._relative_key(user_id, key)
            rel_path = PurePosixPath(rel_key)

            if rel_path.suffix != ".json":
                continue
            if rel_path.name.startswith("_") or rel_path.name.startswith("."):
                continue

            try:
                if not await self._storage.exists(key):
                    continue

                category = rel_path.parent.name
                if category == "filters":
                    category = "custom"

                async with self._storage.open_read(key) as stream:
                    content = await stream.read()
                    filter_def = json.loads(content)

                stat = await self._storage.stat(key)
                filter_def["_storage"] = {
                    "path": self._to_display_path(rel_key),
                    "category": category,
                    "modified": datetime.fromtimestamp(stat["mtime"]).isoformat(),
                    "size": stat["size"],
                }

                filters.append(filter_def)

            except Exception as e:
                logger.warning(f"Failed to load filter {key}: {e}")
                continue

        return sorted(filters, key=lambda x: (x["_storage"]["category"], x.get("filter_type", "")))

    async def create_filter(self, user_id: str, category: str, filter_type: str, filter_data: dict) -> dict:
        """
        필터 생성/업데이트

        Args:
            user_id: 사용자 ID
            category: 카테고리 (예: "custom", "emotion", "analysis")
            filter_type: 필터 타입 (고유 식별자)
            filter_data: 필터 정의 데이터

        Returns:
            Dict: 생성된 필터 정보
        """
        await self._ensure_user_storage(user_id)

        if not category or "/" in category or "\\" in category or ".." in category:
            raise ValueError(f"Invalid category name: {category}")

        if not filter_type or "/" in filter_type or "\\" in filter_type or ".." in filter_type:
            raise ValueError(f"Invalid filter type: {filter_type}")

        filter_key = self._user_key(user_id, "filters", category, f"{filter_type}.json")

        if await self._storage.exists(filter_key):
            backup_key = self._user_key(
                user_id,
                ".backups",
                datetime.now().strftime("%Y%m%d"),
                f"{filter_type}_{datetime.now().strftime('%H%M%S')}.json",
            )
            await self._move_key(filter_key, backup_key)
            logger.info(f"Backed up existing filter to {backup_key}")

        await self._storage.write_bytes(filter_key, json.dumps(filter_data, indent=2, ensure_ascii=False).encode("utf-8"))

        stat = await self._storage.stat(filter_key)
        logger.info(f"Filter created/updated: {filter_key}")

        return {
            "filter_type": filter_type,
            "category": category,
            "path": self._to_display_path(self._relative_key(user_id, filter_key)),
            "size": stat["size"],
        }

    async def get_filter(self, user_id: str, filter_type: str) -> dict | None:
        """
        특정 필터 조회

        Args:
            user_id: 사용자 ID
            filter_type: 필터 타입

        Returns:
            Optional[Dict]: 필터 정의 또는 None
        """
        filters = await self.load_user_filters(user_id)
        for filter_def in filters:
            if filter_def.get("filter_type") == filter_type:
                return filter_def
        return None

    async def delete_filter(self, user_id: str, filter_type: str) -> bool:
        """
        필터 삭제

        Args:
            user_id: 사용자 ID
            filter_type: 필터 타입

        Returns:
            bool: 삭제 성공 여부
        """
        await self._ensure_user_storage(user_id)
        filters_prefix = self._user_key(user_id, "filters")

        keys = await self._storage.list(f"{filters_prefix}/")
        for key in keys:
            rel_key = self._relative_key(user_id, key)
            rel_path = PurePosixPath(rel_key)
            if rel_path.name != f"{filter_type}.json":
                continue

            try:
                backup_key = self._user_key(
                    user_id,
                    ".backups",
                    "deleted",
                    datetime.now().strftime("%Y%m%d"),
                    f"{filter_type}_{datetime.now().strftime('%H%M%S')}.json",
                )

                await self._move_key(key, backup_key)
                logger.info(f"Filter deleted (backed up to {backup_key}): {key}")
                return True

            except Exception as e:
                logger.error(f"Failed to delete filter {key}: {e}")
                return False

        return False


def build_user_storage_service(
    storage: StorageInterface | None = None,
    *,
    router: StorageRouter | None = None,
) -> UserStorageService:
    if storage is None:
        router = router or get_storage_router()
        storage = router.get_storage("user")
    return UserStorageService(storage=storage)


# 싱글톤 인스턴스
user_storage_service = build_user_storage_service()
