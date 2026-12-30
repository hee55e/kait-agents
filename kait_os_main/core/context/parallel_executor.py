# 파일명: core/context/parallel_executor.py
"""
Context Filter Parallel Executor - DAG 기반 병렬 실행

원칙:
1. 명확한 순서 보장 (의존성이 있는 경우 순차 실행)
2. 병렬 실행 최대화 (의존성이 없는 경우 동시 실행)
3. 설정 기반 (manifest의 dependencies 선언)
"""

import asyncio
import logging
import time
from collections import OrderedDict, defaultdict, deque
from typing import Any

from kait_os_main.core.common.error_taxonomy import classify_exception
from kait_os_main.core.common.observability import record_latency_probe, resolve_latency_threshold_ms
from kait_os_main.schemas.filter_manifest import FilterManifest

logger = logging.getLogger(__name__)


_EXECUTION_PLAN_CACHE_LIMIT = 128


class FilterDependencyGraph:
    """
    필터 의존성 그래프 관리

    예시:
    - chat_history → user_prompt (히스토리 먼저, 그 다음 사용자 입력)
    - system_prompt → (독립적)
    - corpus → (독립적)
    - time → (독립적)

    결과 레벨:
    Level 0: [system_prompt, corpus, time] (병렬 실행)
    Level 1: [chat_history] (순차 실행)
    Level 2: [user_prompt] (chat_history 의존)
    """

    def __init__(self, filter_manifests: dict[str, dict[str, Any]]):
        """
        Args:
            filter_manifests: available_filters (filter_type → manifest)
        """
        self.manifests = filter_manifests
        self.adjacency_list: dict[str, list[str]] = defaultdict(list)
        self.in_degree: dict[str, int] = defaultdict(int)
        self._dependency_cache: dict[str, tuple[int, tuple[str, ...], tuple[str, ...]]] = {}

    @staticmethod
    def _normalize_dependency_values(raw_dependencies: Any) -> tuple[str, ...]:
        if raw_dependencies is None:
            return ()
        if isinstance(raw_dependencies, str):
            raw_items = [raw_dependencies]
        elif isinstance(raw_dependencies, (list, tuple, set, frozenset)):
            raw_items = list(raw_dependencies)
        else:
            return ()

        normalized: list[str] = []
        seen: set[str] = set()
        for dep in raw_items:
            text = str(dep).strip() if dep is not None else ""
            if not text or text in seen:
                continue
            seen.add(text)
            normalized.append(text)
        return tuple(normalized)

    def _get_manifest_dependencies(self, filter_name: str) -> list[str]:
        manifest = self.manifests.get(filter_name, {})
        if not manifest:
            self._dependency_cache.pop(filter_name, None)
            return []

        manifest_identity = id(manifest)
        raw_dependencies = manifest.get("dependencies", []) if isinstance(manifest, dict) else []
        raw_signature = self._normalize_dependency_values(raw_dependencies)
        cached = self._dependency_cache.get(filter_name)
        if cached and cached[0] == manifest_identity and cached[1] == raw_signature:
            return list(cached[2])

        try:
            dependencies = tuple(FilterManifest.model_validate(manifest).dependencies)
        except Exception as exc:
            logger.warning("Invalid filter manifest while resolving dependencies for '%s': %s", filter_name, exc)
            dependencies = raw_signature

        self._dependency_cache[filter_name] = (manifest_identity, raw_signature, dependencies)
        return list(dependencies)

    def build_graph(self, filter_order: list[str]) -> None:
        """
        필터 순서에서 의존성 그래프 구축

        Args:
            filter_order: 실행할 필터 목록 (순서 포함)
        """
        # 초기화
        self.adjacency_list = defaultdict(list)
        self.in_degree = {f: 0 for f in filter_order}
        filter_order_set = set(filter_order)

        # manifest에서 dependencies 추출
        for filter_name in filter_order:
            dependencies = self._get_manifest_dependencies(filter_name)

            for dep in dependencies:
                if dep == filter_name:
                    logger.warning("Ignoring self dependency for filter '%s'", filter_name)
                    continue
                if dep not in filter_order_set:
                    logger.warning(
                        "Ignoring unknown dependency '%s' declared by filter '%s'", dep, filter_name
                    )
                    continue

                # dep → filter_name 간선 추가
                self.adjacency_list[dep].append(filter_name)
                self.in_degree[filter_name] += 1
                logger.debug(f"Dependency: {dep} → {filter_name}")

        logger.info(f"Built dependency graph: {len(self.adjacency_list)} edges")

    def topological_sort_with_levels(self, filter_order: list[str]) -> list[list[str]]:
        """
        위상 정렬 + 레벨 분리 (병렬 실행 가능한 그룹)

        Returns:
            List[List[str]]: 각 레벨별 필터 목록

        예시:
        Level 0: [A, B, C] → 병렬 실행
        Level 1: [D, E]    → Level 0 완료 후 병렬 실행
        Level 2: [F]       → Level 1 완료 후 실행
        """
        levels: list[list[str]] = []
        in_degree_copy = self.in_degree.copy()

        # 큐 초기화: in_degree가 0인 노드들 (의존성 없음)
        queue = deque([f for f in filter_order if in_degree_copy[f] == 0])

        while queue:
            # 현재 레벨의 모든 노드 수집 (병렬 실행 가능)
            level_size = len(queue)
            current_level = []

            for _ in range(level_size):
                node = queue.popleft()
                current_level.append(node)

                # 후속 노드들의 in_degree 감소
                for neighbor in self.adjacency_list[node]:
                    in_degree_copy[neighbor] -= 1
                    if in_degree_copy[neighbor] == 0:
                        queue.append(neighbor)

            levels.append(current_level)
            logger.debug(f"Level {len(levels) - 1}: {current_level}")

        # 순환 의존성 검사
        visited_count = sum(len(level) for level in levels)
        if visited_count != len(filter_order):
            unvisited = set(filter_order) - {f for level in levels for f in level}
            logger.error(f"⚠️ Cyclic dependency detected! Unvisited filters: {unvisited}")
            # 순환 의존성이 있으면 원래 순서대로 반환 (안전장치)
            return [[f] for f in filter_order]

        return levels


class ParallelFilterExecutor:
    """
    병렬 필터 실행기

    기능:
    1. 의존성 그래프 분석
    2. 위상 정렬로 실행 레벨 계산
    3. 각 레벨 내 필터들을 asyncio.gather()로 병렬 실행
    """

    def __init__(self, filter_classes: dict[str, type], filter_manifests: dict[str, dict[str, Any]]):
        """
        Args:
            filter_classes: filter_type → FilterClass
            filter_manifests: filter_type → manifest (dependencies 포함)
        """
        self.filter_classes = filter_classes
        self.manifests = filter_manifests
        self.dependency_graph = FilterDependencyGraph(filter_manifests)
        self._execution_plan_cache: OrderedDict[
            tuple[tuple[str, tuple[str, ...]], ...], tuple[tuple[str, ...], ...]
        ] = OrderedDict()

    def _build_execution_plan_key(self, filter_order: list[str]) -> tuple[tuple[str, tuple[str, ...]], ...]:
        return tuple(
            (filter_name, tuple(self.dependency_graph._get_manifest_dependencies(filter_name)))
            for filter_name in filter_order
        )

    def _get_execution_levels(self, filter_order: list[str]) -> list[list[str]]:
        plan_key = self._build_execution_plan_key(filter_order)
        cached_levels = self._execution_plan_cache.get(plan_key)
        if cached_levels is not None:
            self._execution_plan_cache.move_to_end(plan_key)
            logger.debug("Reusing cached filter execution plan for %d filters", len(filter_order))
            return [list(level) for level in cached_levels]

        self.dependency_graph.build_graph(filter_order)
        execution_levels = self.dependency_graph.topological_sort_with_levels(filter_order)
        self._execution_plan_cache[plan_key] = tuple(tuple(level) for level in execution_levels)
        if len(self._execution_plan_cache) > _EXECUTION_PLAN_CACHE_LIMIT:
            self._execution_plan_cache.popitem(last=False)
        return execution_levels

    async def execute_filters_parallel(
        self,
        db_session,
        filter_order: list[str],
        processor,
        pipeline_state: dict[str, Any],
        session_id,
        perception_config,
        user_id,
        ai_instance_id,
        # 필터 실행 함수 (기존 _execute_single_filter 로직)
        execute_single_filter_func,
        perception_config_dict: dict[str, Any] | None = None,
        cacheable_filters: set[str] | None = None,
        allow_partial_failures: bool = False,
    ) -> list[Any]:
        """
        필터들을 의존성 그래프 기반으로 병렬 실행

        Args:
            filter_order: 실행할 필터 목록
            execute_single_filter_func: 단일 필터 실행 함수

        Returns:
            List[ContextPart]: 모든 필터 결과 (★ 원래 filter_order 순서 보장)
        """
        # 1. 의존성 그래프 기반 실행 레벨 계산 (캐시 재사용)
        execution_levels = self._get_execution_levels(filter_order)

        logger.info(f"🚀 Parallel execution: {len(execution_levels)} levels, {len(filter_order)} filters")

        # 3. 각 레벨별로 병렬 실행 + 결과를 filter_name으로 매핑 (순서 보장용)
        results_by_filter: dict[str, list[Any]] = {}
        execution_errors: list[tuple[str, Exception]] = []

        for level_idx, level_filters in enumerate(execution_levels):
            level_start = time.monotonic()
            logger.info(f"📊 Level {level_idx}: Executing {len(level_filters)} filters in parallel: {level_filters}")

            # 병렬 실행 태스크 생성
            tasks = []
            for filter_name in level_filters:
                task = execute_single_filter_func(
                    db_session=db_session,
                    filter_name=filter_name,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    perception_config=perception_config,
                    perception_config_dict=perception_config_dict,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    cacheable_filters=cacheable_filters,
                )
                tasks.append(task)

            # asyncio.gather()로 동시 실행
            level_results = await asyncio.gather(*tasks, return_exceptions=True)

            # 결과를 filter_name으로 매핑 (에러 처리)
            for filter_name, result in zip(level_filters, level_results):
                if isinstance(result, Exception):
                    classification = classify_exception(result)
                    logger.error(
                        "Filter %s failed: %s",
                        filter_name,
                        result,
                        extra={
                            **classification.to_dict(),
                            "phase": "context_filter_parallel",
                            "operation": filter_name,
                            "status": classification.severity.value,
                            "filter_name": filter_name,
                        },
                    )
                    results_by_filter[filter_name] = []
                    execution_errors.append((filter_name, result))
                else:
                    results_by_filter[filter_name] = result if isinstance(result, list) else [result]

            record_latency_probe(
                logger,
                phase="context_filter_parallel_level",
                operation=f"level_{level_idx}",
                duration_ms=(time.monotonic() - level_start) * 1000,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_FILTER_LEVEL_WARNING_MS",
                    750.0,
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CONTEXT_FILTER_LEVEL_NOTICE_MS",
                    150.0,
                ),
                extra_fields={
                    "filter_count": len(level_filters),
                    "filters_preview": level_filters[:8],
                },
            )

            if execution_errors and not allow_partial_failures:
                failed_filters = ", ".join(filter_name for filter_name, _ in execution_errors)
                first_filter, first_error = execution_errors[0]
                raise RuntimeError(
                    "Parallel filter execution failed "
                    f"(failed_filters={failed_filters}; first_error={first_filter}:{type(first_error).__name__}: {first_error})"
                ) from first_error

        # 4. ★ 원래 filter_order 순서대로 결과 재조립 (순서 보장)
        all_results = []
        for filter_name in filter_order:
            filter_results = results_by_filter.get(filter_name, [])
            all_results.extend(filter_results)

        logger.info(f"✅ Parallel execution complete: {len(all_results)} context parts (order preserved)")
        return all_results
