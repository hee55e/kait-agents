"""
Lazy Tool Registry - 런타임 동적 로딩 구현
메타데이터만 미리 로드하고, 실제 구현은 필요할 때 로드
"""

import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.config.provider_contract import is_unsafe_provider
from kait_os_main.tools.processing.schema_utils import get_input_schema
from kait_os_main.tools.tool_naming import (
    build_custom_tool_aliases,
    build_custom_tool_name_for_category,
)
from kait_os_main.tools.tool_aliases import coerce_aliases
from kait_os_main.tools.tool_registry_loader import collect_utcp_manuals

from kait_os_main.tools.tool_visibility import is_public_tool_metadata

logger = logging.getLogger(__name__)


from kait_os_main.core.common.registry_base import RegistryBase
@dataclass
class ToolMetadata:
    """도구 메타데이터 (가벼운 정보만)"""

    name: str
    description: str
    inputs: dict[str, Any] | None = None  # 파라미터 스키마 추가
    aliases: list[str] | None = None  # 도구 별칭 리스트
    category: str | None = None
    file_path: str | None = None
    is_loaded: bool = False
    _full_data: dict[str, Any] | None = None
    _last_mtime: float = 0.0

    internal_generate_dependency: bool = False


class LazyToolRegistry(RegistryBase[ToolMetadata]):
    """
    런타임 동적 도구 레지스트리

    특징:
    1. 시작 시: 메타데이터만 로드 (name, description)
    2. LLM 바인딩: 메타데이터 제공
    3. 실행 시: 전체 구현 로드
    """
    _base_class = ToolMetadata

    def _get_discovery_paths(self) -> list[Path]:
        """LazyToolRegistry는 자체적인 스캔 로직을 사용하므로 빈 리스트 반환"""
        return []

    def __init__(self):
        super().__init__()
        # 메타데이터 저장소 - RegistryBase._registry를 사용하도록 매핑 가능하지만, 
        # 기존 코드 호환성을 위해 metadata_registry를 유지하거나 alias 처리
        self.metadata_registry: dict[str, ToolMetadata] = {}
        # 실제 구현 캐시 (필요할 때만)
        self.implementation_cache: dict[str, dict[str, Any]] = {}
        # 캐시된 파일의 수정 시간 (파일 변경 감지용)
        self._cache_mtime: dict[str, float] = {}
        # 카테고리 인덱스
        self.categories: dict[str, list[str]] = {}
        # 동시성 안전을 위한 Lock (reload_all 보호)
        self._lock = threading.Lock()
        
        self._complete_init()

    def _initialize(self) -> None:
        """RegistryBase 초기화 시 디스크에서 메타데이터 로드"""
        # load_metadata_from_disk internally uses _lock
        self.load_metadata_from_disk()
        super()._initialize()

    def _ensure_initialized(self) -> None:
        """호환성을 위한 초기화 보장 메서드"""
        if not getattr(self, "_initialized", False):
            self._initialize()

    def load_metadata_from_disk(self, base_dir: str | None = None) -> int:
        """
        디스크에서 메타데이터만 로드

        Returns:
            로드된 도구 수
        """
        if not base_dir:
            base_dir = os.path.dirname(os.path.dirname(__file__))

        utcp_dir = os.path.join(base_dir, "utcp")
        loaded_count = 0
        try:
            loaded_manuals, file_paths, _, _ = collect_utcp_manuals(
                utcp_dir,
                is_unsafe_provider=is_unsafe_provider,
                logger=logger,
                include_extensions=True,
                include_direct_tools=True,
            )

            for name, manual in loaded_manuals.items():
                if not isinstance(manual, dict) or not name:
                    continue

                try:
                    description = str(manual.get("description", "") or "")
                    inputs = manual.get("inputs") or manual.get("parameters")
                    raw_category = manual.get("category")
                    resolved_category = str(raw_category).strip() if isinstance(raw_category, str) else ""
                    source_category = str(manual.get("_category") or "").strip()
                    category = resolved_category or source_category or None

                    aliases = coerce_aliases(manual.get("aliases"))

                    manual_metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
                    internal_generate_dependency = manual_metadata.get("internal_generate_dependency") is True

                    if source_category.startswith("custom"):
                        original_name = str(manual.get("_original_name") or manual.get("name") or "").strip()
                        if original_name and original_name != name:
                            alias_buffer = list(aliases or [])
                            for alias in build_custom_tool_aliases(
                                canonical_name=name,
                                original_name=original_name,
                            ):
                                if alias not in alias_buffer:
                                    alias_buffer.append(alias)
                            aliases = alias_buffer

                    self.register_metadata(
                        name=name,
                        description=description,
                        inputs=inputs,
                        category=category,
                        file_path=file_paths.get(name),
                        aliases=aliases,
                        internal_generate_dependency=internal_generate_dependency,
                    )

                    if source_category and category and source_category != category:
                        if source_category not in self.categories:
                            self.categories[source_category] = []
                        if name not in self.categories[source_category]:
                            self.categories[source_category].append(name)

                    loaded_count += 1
                except Exception as e:
                    logger.debug(f"[LazyRegistry] Failed to register metadata for {name}: {e}")
                    continue

            logger.info(f"[LazyRegistry] Loaded metadata for {loaded_count} tools")
            logger.info(f"[LazyRegistry] Categories: {list(self.categories.keys())}")
            return loaded_count
        except Exception as e:
            logger.error("Failed to load tool metadata from disk: %s", e)
            return 0

    def _extract_metadata(self, json_file: str) -> ToolMetadata | None:
        """
        JSON 파일에서 메타데이터만 추출

        전체 파일을 파싱하지 않고 필요한 부분만 읽기
        """
        try:
            mtime = os.path.getmtime(json_file)

            # 빠른 스캔: 첫 몇 줄만 읽어서 name/description 찾기
            with open(json_file, encoding="utf-8") as f:
                # 일단은 전체 로드하지만, 메타데이터만 저장
                data = json.load(f)

                name = data.get("name")
                description = data.get("description", "")

                if not name:
                    return None

                # inputs 및 aliases 메타데이터 포함
                inputs = data.get("inputs") or data.get("parameters")
                aliases = data.get("aliases", [])

                manual_metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                internal_generate_dependency = manual_metadata.get("internal_generate_dependency") is True
                raw_category = data.get("category")
                category = str(raw_category).strip() if isinstance(raw_category, str) else None
                if category == "":
                    category = None

                return ToolMetadata(
                    name=name,
                    description=description,
                    inputs=inputs,
                    aliases=aliases,
                    category=category,
                    file_path=json_file,
                    is_loaded=False,
                    _last_mtime=mtime,
                    internal_generate_dependency=internal_generate_dependency,
                )

        except json.JSONDecodeError as e:
            logger.debug(f"[LazyRegistry] Invalid JSON in {json_file}: {e}")
            return None
        except Exception as e:
            logger.error(f"[LazyRegistry] Unexpected error extracting metadata from {json_file}: {e}")
            return None

    def register_metadata(
        self,
        *,
        name: str,
        description: str = "",
        inputs: dict[str, Any] | None = None,
        category: str | None = None,
        file_path: str | None = None,
        aliases: list[str] | None = None,
        internal_generate_dependency: bool = False,
    ) -> None:
        """Register tool metadata without loading the full implementation."""
        if not name:
            return

        mtime = 0.0
        if file_path and os.path.exists(file_path):
            try:
                mtime = os.path.getmtime(file_path)
            except OSError:
                pass

        metadata = ToolMetadata(
            name=name,
            description=description or "",
            inputs=inputs,
            aliases=aliases,
            category=category,
            file_path=file_path,
            is_loaded=False,
            _last_mtime=mtime,
            internal_generate_dependency=bool(internal_generate_dependency),
        )
        self.metadata_registry[name] = metadata

        if category:
            if category not in self.categories:
                self.categories[category] = []
            if name not in self.categories[category]:
                self.categories[category].append(name)

    def sync_metadata_registry(
        self,
        manuals: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """Replace metadata cache with exactly the provided manual map."""
        with self._lock:
            previous_count = len(self.metadata_registry)
            previous_tools = set(self.metadata_registry.keys())

            self.metadata_registry.clear()
            self.implementation_cache.clear()
            self._cache_mtime.clear()
            self.categories.clear()

            for name, manual in manuals.items():
                if not isinstance(manual, dict) or not name:
                    continue

                category = str(manual.get("_category") or manual.get("category") or "").strip() or None
                file_path = str(manual.get("_file_path") or "").strip() or None
                if not file_path and "file_path" in manual:
                    file_path_value = manual.get("file_path")
                    if isinstance(file_path_value, str):
                        file_path = file_path_value.strip() or None

                if file_path:
                    self.register_metadata(
                        name=name,
                        description=str(manual.get("description", "") or ""),
                        inputs=(manual.get("inputs") or manual.get("parameters")),
                        category=category,
                        file_path=file_path,
                        aliases=coerce_aliases(manual.get("aliases")),
                        internal_generate_dependency=(manual.get("metadata") or {}).get("internal_generate_dependency") is True
                        if isinstance(manual.get("metadata"), dict)
                        else False,
                    )
                    continue

                self.register_implementation(
                    name=name,
                    manual=dict(manual),
                    description=str(manual.get("description", "") or ""),
                    inputs=(manual.get("inputs") or manual.get("parameters")),
                    category=category,
                    aliases=coerce_aliases(manual.get("aliases")),
                    internal_generate_dependency=(manual.get("metadata") or {}).get("internal_generate_dependency") is True
                    if isinstance(manual.get("metadata"), dict)
                    else False,
                )

            current_count = len(self.metadata_registry)
            current_tools = set(self.metadata_registry.keys())
            added = sorted(current_tools - previous_tools)
            removed = sorted(previous_tools - current_tools)

        return {
            "previous_count": previous_count,
            "current_count": current_count,
            "added": added,
            "removed": removed,
            "added_count": len(added),
            "removed_count": len(removed),
        }

    def get_tools_for_llm(self, allowed_tools: list[str] = None) -> list[dict[str, str]]:
        """
        LLM 바인딩을 위한 가벼운 도구 목록 반환

        Args:
            allowed_tools: 허용된 도구 이름/패턴 리스트

        Returns:
            [{name, description}, ...] 형태의 메타데이터
        """
        self._ensure_initialized()

        tools = []

        for name, metadata in self.metadata_registry.items():
            # 필터링

            if not is_public_tool_metadata(metadata):
                continue
            if allowed_tools:
                if not self._matches_allowed(name, allowed_tools):
                    continue

            # 메타데이터만 반환 (가벼움)
            tools.append(
                {
                    "name": metadata.name,
                    "description": metadata.description,
                    "type": "function",  # LLM 호환성
                }
            )

        logger.info(f"[LazyRegistry] Providing {len(tools)} tools to LLM (metadata only)")
        return tools

    def _matches_allowed(self, tool_name: str, allowed_patterns: list[str]) -> bool:
        """도구 이름이 허용 패턴과 매치되는지 확인"""
        for pattern in allowed_patterns:
            if pattern == "*":
                return True
            elif pattern.endswith("*"):
                # 와일드카드
                prefix = pattern[:-1]
                if tool_name.startswith(prefix):
                    return True
            elif pattern == tool_name:
                return True
        return False

    def _resolve_metadata_by_name(self, tool_name: str) -> tuple[str, ToolMetadata | None]:
        """Resolve metadata by canonical name first, then alias."""
        metadata = self.metadata_registry.get(tool_name)
        if metadata:
            return metadata.name, metadata

        for canonical_name, meta in self.metadata_registry.items():
            if meta.aliases and tool_name in meta.aliases:
                return canonical_name, meta
        return tool_name, None

    def resolve_tool_name(self, tool_name: str) -> str | None:
        """Return canonical tool name for request input, or None when unresolved."""
        _, metadata = self._resolve_metadata_by_name(tool_name)
        if metadata is None:
            return None
        return metadata.name

    def _remove_tool_from_categories(self, tool_name: str) -> None:
        for category in list(self.categories.keys()):
            bucket = self.categories.get(category)
            if not isinstance(bucket, list) or tool_name not in bucket:
                continue
            self.categories[category] = [item for item in bucket if item != tool_name]
            if not self.categories[category]:
                self.categories.pop(category, None)

    def _maybe_relocate_tool_file(self, canonical_name: str, metadata: ToolMetadata) -> bool:
        file_path = str(metadata.file_path or "").strip()
        if not file_path:
            return False
        if os.path.exists(file_path):
            return True

        try:
            from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest

            relocated_path = find_utcp_tool_manifest(canonical_name)
        except Exception as exc:
            logger.debug("[LazyRegistry] Failed to search relocated manifest for %s: %s", canonical_name, exc)
            return False

        if relocated_path is None or not relocated_path.exists():
            return False

        metadata.file_path = str(relocated_path)
        try:
            metadata._last_mtime = os.path.getmtime(relocated_path)
        except OSError:
            pass

        try:
            with open(relocated_path, encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            payload = None

        if isinstance(payload, dict):
            resolved_category = str(payload.get("category") or metadata.category or "").strip() or metadata.category
            if resolved_category != metadata.category:
                self._remove_tool_from_categories(canonical_name)
                metadata.category = resolved_category
                if resolved_category:
                    self.categories.setdefault(resolved_category, [])
                    if canonical_name not in self.categories[resolved_category]:
                        self.categories[resolved_category].append(canonical_name)

            merged_aliases = list(metadata.aliases or [])
            for alias in coerce_aliases(payload.get("aliases")) or []:
                if alias not in merged_aliases:
                    merged_aliases.append(alias)
            metadata.aliases = merged_aliases or None

        logger.info("[LazyRegistry] Relocated manifest for %s -> %s", canonical_name, relocated_path)
        return True

    @staticmethod
    def _attach_authoritative_file_provenance(
        manual: dict[str, Any],
        metadata: ToolMetadata,
    ) -> dict[str, Any]:
        """Project registry-owned package identity into a loaded file-backed manual."""
        if metadata.file_path:
            manual.setdefault("_file_path", str(Path(metadata.file_path).resolve()))
        if metadata.category:
            manual.setdefault("_category", metadata.category)
        return manual

    def load_implementation(self, tool_name: str) -> dict[str, Any] | None:
        """
        도구의 실제 구현을 로드 (런타임 동적 로딩)

        Args:
            tool_name: 도구 이름

        Returns:
            전체 도구 정의 (구현 포함)
        """
        self._ensure_initialized()

        canonical_name, metadata = self._resolve_metadata_by_name(tool_name)

        try:
            from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
            from kait_os_main.tools.tool_policy import should_skip_loading_tool

            active_profile = get_active_capability_profile()
            category = metadata.category if metadata else None
            if should_skip_loading_tool(tool_name=canonical_name, category=category, profile=active_profile):
                return None
        except ImportError:
            # 권한 시스템 없음 - 도구 접근 허용
            pass

        if not metadata:
            logger.debug(f"[LazyRegistry] Tool not found (alias check failed): {tool_name}")
            return None

        # In-memory implementation (no file_path)
        if not metadata.file_path:
            if canonical_name in self.implementation_cache:
                return self.implementation_cache[canonical_name]
            if metadata._full_data:
                manual_data = metadata._full_data
                if metadata.category and metadata.category.startswith("custom"):
                    original_name = str(manual_data.get("name") or "").strip()
                    if original_name and original_name != canonical_name:
                        manual_data.setdefault("_original_name", original_name)
                    manual_data["name"] = canonical_name
                    manual_data.setdefault("_category", metadata.category)
                    manual_data.setdefault("_source", "custom")
                self.implementation_cache[canonical_name] = manual_data
                metadata.is_loaded = True
                return manual_data

        if metadata.file_path and not os.path.exists(metadata.file_path):
            if not self._maybe_relocate_tool_file(canonical_name, metadata):
                logger.debug("[LazyRegistry] Tool manifest missing and relocation failed: %s", canonical_name)
                return None

        # 파일 수정 시간 확인하여 캐시 무효화
        if metadata.file_path and os.path.exists(metadata.file_path):
            current_mtime = os.path.getmtime(metadata.file_path)
            cached_mtime = self._cache_mtime.get(canonical_name, 0)

            # 캐시가 있고 파일이 변경되지 않았으면 캐시 사용
            if canonical_name in self.implementation_cache and current_mtime <= cached_mtime:
                logger.debug(f"[LazyRegistry] Using cached implementation for {canonical_name}")
                return self._attach_authoritative_file_provenance(
                    self.implementation_cache[canonical_name],
                    metadata,
                )

            # 파일에서 전체 구현 로드 (캐시 없거나 파일 변경됨)
            try:
                with open(metadata.file_path, encoding="utf-8") as f:
                    full_data = json.load(f)

                full_data = self._attach_authoritative_file_provenance(full_data, metadata)

                # 커스텀 도구 execution_location 검증
                if metadata.category and metadata.category.startswith("custom"):
                    # 위험한 provider는 서버 실행 차단 (클라이언트로 강제)
                    if is_unsafe_provider(full_data):
                        logger.warning(f"Custom tool {canonical_name} has unsafe provider, will be blocked")
                        # 이미 tool_registry에서 차단되므로 여기서는 로그만

                    # 안전한 provider는 사용자 선택 허용, 기본값만 설정
                    if "execution_location" not in full_data:
                        full_data["execution_location"] = "server"

                    original_name = str(full_data.get("name") or "").strip()
                    if original_name and original_name != canonical_name:
                        full_data.setdefault("_original_name", original_name)
                    full_data["name"] = canonical_name
                    full_data.setdefault("_category", metadata.category)
                    full_data.setdefault("_source", "custom")

                # 캐시에 저장 + 수정 시간 기록
                self.implementation_cache[canonical_name] = full_data
                self._cache_mtime[canonical_name] = current_mtime
                metadata.is_loaded = True
                metadata._full_data = full_data
                metadata._last_mtime = current_mtime  # 메타데이터 타임스탬프도 업데이트

                if current_mtime > cached_mtime and cached_mtime > 0:
                    logger.info(f"[LazyRegistry] Reloaded {canonical_name} (file changed)")
                else:
                    logger.info(f"[LazyRegistry] Loaded full implementation for {canonical_name}")
                return full_data

            except Exception as e:
                logger.error(f"Failed to load implementation for {canonical_name}: {e}")
                return None

        return None

    def register_implementation(
        self,
        *,
        name: str,
        manual: dict[str, Any],
        description: str = "",
        inputs: dict[str, Any] | None = None,
        category: str | None = None,
        aliases: list[str] | None = None,
        internal_generate_dependency: bool | None = None,
    ) -> None:
        """Register in-memory tool implementation (no file)."""
        if not name:
            return

        manual_metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        resolved_internal_generate_dependency = (
            manual_metadata.get("internal_generate_dependency") is True
            if internal_generate_dependency is None
            else bool(internal_generate_dependency)
        )

        metadata = ToolMetadata(
            name=name,
            description=description or manual.get("description", ""),
            inputs=inputs or get_input_schema(manual),
            category=category,
            aliases=aliases,
            file_path=None,
            is_loaded=True,
            _last_mtime=0.0,
            _full_data=dict(manual),
            internal_generate_dependency=resolved_internal_generate_dependency,
        )
        self.metadata_registry[name] = metadata
        self.implementation_cache[name] = dict(manual)

        if category:
            if category not in self.categories:
                self.categories[category] = []
            if name not in self.categories[category]:
                self.categories[category].append(name)

    def get_tool_manual(self, tool_name: str) -> dict[str, Any] | None:
        """
        도구 매뉴얼 가져오기 (필요시 로드)

        기존 get_utcp_manual 대체
        """
        return self.load_implementation(tool_name)

    def convert_to_structured_tools(self, tool_names: list[str]) -> list:
        """
        도구 이름 리스트를 StructuredTool 리스트로 변환

        LLM 바인딩용 - 메타데이터만 사용
        """
        from kait_os_main.tools.tool_registry import create_tool_from_manual

        self._ensure_initialized()

        tools = []
        for name in tool_names:
            canonical_name, metadata = self._resolve_metadata_by_name(name)

            # ✅ 자동 리로드: 파일이 변경되었으면 메타데이터 갱신
            if metadata and metadata.file_path and os.path.exists(metadata.file_path):
                try:
                    current_mtime = os.path.getmtime(metadata.file_path)
                    if current_mtime > metadata._last_mtime:
                        logger.info(f"[LazyRegistry] Tool '{canonical_name}' file changed, reloading metadata...")
                        if self.reload_tool(canonical_name):
                            metadata = self.metadata_registry.get(canonical_name)
                except OSError:
                    pass

            if not metadata:
                continue

            # 메타데이터로 임시 매뉴얼 생성 (args_schema 생성용)

            if not is_public_tool_metadata(metadata):
                continue
            temp_manual = {
                "name": metadata.name,
                "description": metadata.description,
                "inputs": metadata.inputs or {"type": "object", "properties": {}, "required": []},
            }

            # create_tool_from_manual 사용하여 올바른 args_schema 포함된 도구 생성
            tool = create_tool_from_manual(canonical_name, temp_manual)
            tools.append(tool)

        return tools

    def get_memory_usage(self) -> dict[str, Any]:
        """현재 메모리 사용량 통계"""
        return {
            "metadata_count": len(self.metadata_registry),
            "loaded_implementations": len(self.implementation_cache),
            "categories": len(self.categories),
            "memory_saved": f"{(1 - len(self.implementation_cache) / max(len(self.metadata_registry), 1)) * 100:.1f}%",
        }

    def reload_all(self) -> dict[str, Any]:
        """
        모든 도구 메타데이터를 다시 로드합니다.
        새로 추가된 도구도 인식됩니다.

        동시성 안전: Lock으로 보호되어 reload 중 다른 요청의 접근을 차단합니다.

        Returns:
            리로드 결과 통계
        """
        with self._lock:
            old_count = len(self.metadata_registry)
            old_tools = set(self.metadata_registry.keys())

            # 캐시 및 레지스트리 초기화
            self.metadata_registry.clear()
            self.implementation_cache.clear()
            self._cache_mtime.clear()
            self.categories.clear()

            # 다시 로드
            new_count = self.load_metadata_from_disk()
            new_tools = set(self.metadata_registry.keys())

            # 변경 사항 계산
            added = new_tools - old_tools
            removed = old_tools - new_tools

            result = {
                "previous_count": old_count,
                "current_count": new_count,
                "added": list(added),
                "removed": list(removed),
                "added_count": len(added),
                "removed_count": len(removed),
            }

            logger.info(f"[LazyRegistry] Reloaded: {old_count} -> {new_count} tools, +{len(added)} -{len(removed)}")
            if added:
                logger.info(f"[LazyRegistry] New tools: {list(added)}")

            return result

    def reload_tool(self, tool_name: str) -> bool:
        """
        특정 도구만 다시 로드합니다.
        도구 정의가 수정된 경우 사용합니다.

        동시성 안전: Lock으로 보호되어 메타데이터 수정 중 다른 요청의 접근을 차단합니다.

        Args:
            tool_name: 리로드할 도구 이름

        Returns:
            성공 여부
        """
        with self._lock:
            # 캐시에서 제거
            self.implementation_cache.pop(tool_name, None)

            # 메타데이터 확인
            metadata = self.metadata_registry.get(tool_name)
            if not metadata or not metadata.file_path:
                logger.warning(f"[LazyRegistry] Tool not found for reload: {tool_name}")
                return False

            # 파일이 존재하는지 확인
            if not os.path.exists(metadata.file_path):
                if not self._maybe_relocate_tool_file(tool_name, metadata):
                    # 파일이 삭제됨 - 레지스트리에서도 제거
                    self._remove_tool_from_categories(tool_name)
                    self.metadata_registry.pop(tool_name, None)
                    logger.info(f"[LazyRegistry] Tool removed (file deleted): {tool_name}")
                    return True

            # 메타데이터 다시 추출
            new_metadata = self._extract_metadata(metadata.file_path)
            if new_metadata:
                self._remove_tool_from_categories(tool_name)
                resolved_category = str(new_metadata.category or metadata.category or "").strip()
                new_metadata.category = resolved_category or metadata.category
                # 원래 등록된 정규화된 이름(키)을 유지
                if tool_name != new_metadata.name:
                    aliases = list(new_metadata.aliases or [])
                    if new_metadata.name and new_metadata.name not in aliases:
                        aliases.append(new_metadata.name)
                    for existing_alias in metadata.aliases or []:
                        if existing_alias not in aliases:
                            aliases.append(existing_alias)
                    new_metadata.aliases = aliases or None
                new_metadata.name = tool_name

                try:
                    with open(new_metadata.file_path, encoding="utf-8") as f:
                        reloaded_payload = json.load(f)
                except Exception:
                    reloaded_payload = {}
                reloaded_metadata = (
                    reloaded_payload.get("metadata")
                    if isinstance(reloaded_payload, dict) and isinstance(reloaded_payload.get("metadata"), dict)
                    else {}
                )
                new_metadata.internal_generate_dependency = (
                    reloaded_metadata.get("internal_generate_dependency") is True
                )
                self.metadata_registry[tool_name] = new_metadata
                if new_metadata.category:
                    self.categories.setdefault(new_metadata.category, [])
                    if tool_name not in self.categories[new_metadata.category]:
                        self.categories[new_metadata.category].append(tool_name)
                logger.info(f"[LazyRegistry] Tool reloaded: {tool_name}")
                return True

            return False

    def add_tool_from_file(self, json_file: str, category: str = "custom") -> str | None:
        """
        새 도구 파일을 레지스트리에 추가합니다.

        동시성 안전: Lock으로 보호되어 메타데이터 추가 중 다른 요청의 접근을 차단합니다.

        Args:
            json_file: JSON 파일 경로
            category: 도구 카테고리

        Returns:
            추가된 도구 이름 또는 None
        """
        if not os.path.exists(json_file):
            logger.error(f"[LazyRegistry] File not found: {json_file}")
            return None

        metadata = self._extract_metadata(json_file)
        if not metadata:
            return None

        with self._lock:
            original_name = metadata.name
            effective_category = category
            full_name = original_name
            aliases = list(metadata.aliases or [])
            if category.startswith("custom"):
                full_name, effective_category = build_custom_tool_name_for_category(category, original_name)
                for alias in build_custom_tool_aliases(canonical_name=full_name, original_name=original_name):
                    if alias not in aliases:
                        aliases.append(alias)
                metadata.aliases = aliases or None

            metadata.category = effective_category
            # 메타데이터 이름 갱신 및 등록
            metadata.name = full_name
            self.metadata_registry[full_name] = metadata

            # 카테고리 인덱스 업데이트
            if effective_category not in self.categories:
                self.categories[effective_category] = []
            if full_name not in self.categories[effective_category]:
                self.categories[effective_category].append(full_name)

            logger.info(f"[LazyRegistry] Tool added: {full_name} (category: {effective_category})")
            return full_name


# 글로벌 레지스트리 인스턴스
lazy_registry = LazyToolRegistry()


# 시작 시 메타데이터만 로드
def initialize_lazy_registry():
    """애플리케이션 시작 시 호출"""
    result = lazy_registry.reload_all()
    logger.info(f"[LazyRegistry] Initialized with {result['current_count']} tools (metadata only)")
    return result["current_count"]


# 기존 시스템과의 호환성 함수들
def get_utcp_manual_lazy(name: str) -> dict[str, Any] | None:
    """기존 get_utcp_manual 대체"""
    return lazy_registry.get_tool_manual(name)


def get_tools_for_llm_binding(allowed_tools: list[str] = None) -> list[dict]:
    """LLM 바인딩용 가벼운 도구 목록"""
    return lazy_registry.get_tools_for_llm(allowed_tools)


# 사용 예시
"""
# 1. 애플리케이션 시작
initialize_lazy_registry()  # 메타데이터만 로드 (빠름!)

# 2. LLM 바인딩
tools_metadata = get_tools_for_llm_binding(["workspace.*", "search.*"])
llm.bind_tools(tools_metadata)  # 가벼운 메타데이터만 전달

# 3. 실제 실행 시
if tool_call:
    # 이때 실제 구현 로드!
    implementation = lazy_registry.load_implementation(tool_call.name)
    result = await execute_tool(implementation, tool_call.args)
"""
