"""
Filter Checker - Context Filter 활성화 상태 확인
"""

import json
import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.system.path_provider import get_package_root

logger = logging.getLogger(__name__)

# 📦 글로벌 캐시: 앱 전체에서 1회만 로드
_FILTER_MANIFEST_CACHE: dict[str, dict[str, Any]] | None = None


class FilterChecker:
    """Context Filter의 활성화 상태를 확인하는 핸들러"""

    def __init__(self, db):
        self.db = db
        self.available_filters: dict[str, dict[str, Any]] = {}
        self._load_filter_manifests()

    def _load_filter_manifests(self):
        """
        시스템에 존재하는 모든 필터 manifest를 스캔하여 메모리에 로드합니다.
        ContextBuilder의 로직을 차용하되, 클래스 로딩은 제외하고 순수 정보만 수집합니다.

        ✨ 캐싱: 앱 전체에서 1회만 실행, 이후 메모리 캐시 사용
        """
        global _FILTER_MANIFEST_CACHE

        # 캐시가 이미 있으면 재사용
        if _FILTER_MANIFEST_CACHE is not None:
            self.available_filters = _FILTER_MANIFEST_CACHE
            logger.debug(f"[FilterChecker] ✅ Using cached manifests: {len(self.available_filters)} filters")
            return

        # 첫 실행: 디스크에서 로드
        logger.info("[FilterChecker] Initializing manifest-based filter discovery...")
        project_root = get_package_root()

        search_paths: list[Path] = []
        seen_paths: set[Path] = set()

        def register_path(raw_path: Path) -> None:
            try:
                resolved = raw_path.resolve()
            except Exception as e:
                logger.debug(f"Failed to resolve path {raw_path}: {e}")
                resolved = raw_path
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                search_paths.append(resolved)

        core_filters_root = project_root / "core" / "context" / "filters"
        register_path(core_filters_root)

        custom_paths_value = getattr(config, "CUSTOM_FILTERS_PATHS", "")
        if custom_paths_value:
            for path_str in custom_paths_value.split(","):
                path_str = path_str.strip()
                if not path_str:
                    continue
                candidate = Path(path_str).expanduser()
                if not candidate.is_absolute():
                    candidate = (project_root / candidate).resolve()
                register_path(candidate)

        for path in search_paths:
            if not path.exists():
                continue
            for manifest_file in path.rglob("manifest.json"):
                try:
                    manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
                    filter_type = manifest_data.get("filter_type")
                    if filter_type and filter_type not in self.available_filters:
                        self.available_filters[filter_type] = manifest_data
                except Exception as exc:
                    logger.error(f"[FilterChecker] Failed to load manifest {manifest_file}: {exc}")

        logger.info(f"[FilterChecker] Discovered {len(self.available_filters)} available filters.")

        # 글로벌 캐시에 저장
        _FILTER_MANIFEST_CACHE = self.available_filters

    async def check_filter_by_output_type_enabled(self, processor, output_type: str) -> bool:
        """
        Processor의 perception_pipeline에 특정 output_type의 필터가 있는지 확인합니다.
        """
        try:
            # perception_pipeline 확인 (UUID 리스트)
            if hasattr(processor, "perception_pipeline") and processor.perception_pipeline:
                from kait_os_main.crud.ai import crud_context_filter

                # Bulk query로 한 번에 조회 (N+1 문제 해결)
                try:
                    filter_objs = await crud_context_filter.get_filters_bulk(self.db, processor.perception_pipeline)

                    # 각 필터의 output_type 확인
                    for filter_obj in filter_objs:
                        filter_type = filter_obj.filter_type
                        manifest = self.available_filters.get(filter_type)

                        if manifest and manifest.get("output_type") == output_type:
                            logger.info(
                                f"[Filter Check] Found filter '{filter_type}' with output_type '{output_type}' -> ENABLED"
                            )
                            return True

                    logger.info(
                        f"[Filter Check] No filter with output_type '{output_type}' found in perception_pipeline -> DISABLED"
                    )
                    return False
                except Exception as e:
                    logger.debug(f"Could not check filters by output_type: {e}")
                    return False

            # 기본값 처리
            return self._get_default_enabled(output_type)

        except Exception as e:
            logger.warning(f"[FilterChecker] Error checking for output_type '{output_type}': {e}")
            # 에러 시에도 기본값 로직 사용
            return self._get_default_enabled(output_type)

    def _get_default_enabled(self, output_type: str) -> bool:
        """특정 output_type에 대한 기본 활성화 상태를 반환합니다."""
        # 기본적으로 활성화할 필터 타입 정의
        default_enabled_types = ["history_parts", "user_prompt_parts"]
        is_enabled = output_type in default_enabled_types

        if is_enabled:
            logger.info(f"[FilterChecker] Using default ENABLED for '{output_type}'")
        else:
            logger.warning(
                f"[FilterChecker] Using default DISABLED for '{output_type}'. "
                f"Consider adding explicit configuration. "
                f"Known types: {default_enabled_types}"
            )

        return is_enabled

    # ... (기존 메서드들은 유지) ...
    async def check_chat_history_filter_enabled(self, processor) -> bool:
        return await self.check_filter_by_output_type_enabled(processor, "history_parts")

    async def check_user_prompt_filter_enabled(self, processor) -> bool:
        return await self.check_filter_by_output_type_enabled(processor, "user_prompt_parts")

    async def check_filter_enabled(self, processor, filter_type: str) -> bool:
        """
        특정 필터 타입의 활성화 여부를 확인하는 범용 메서드
        """
        try:
            # 1. perception_pipeline 확인 (UUID 리스트)
            if hasattr(processor, "perception_pipeline") and processor.perception_pipeline is not None:
                if isinstance(processor.perception_pipeline, list) and len(processor.perception_pipeline) == 0:
                    return False

                from kait_os_main.crud.ai import crud_context_filter

                for filter_id in processor.perception_pipeline:
                    try:
                        filter_obj = await crud_context_filter.get_filter(self.db, filter_id)
                        if filter_obj and filter_obj.filter_type == filter_type:
                            return True
                    except Exception as e:
                        logger.debug(f"Failed to get filter {filter_id}: {e}")
                return False

            # 2. 기본값 - 단순화
            return self._is_default_enabled_filter(filter_type)

        except Exception as e:
            logger.warning(f"[FilterChecker] Error checking {filter_type} filter: {e}")
            return self._is_default_enabled_filter(filter_type)

    def _is_default_enabled_filter(self, filter_type: str) -> bool:
        """특정 filter_type이 기본적으로 활성화되어야 하는지 확인합니다."""
        return filter_type in ["system_prompt", "chat_history", "user_prompt"]
