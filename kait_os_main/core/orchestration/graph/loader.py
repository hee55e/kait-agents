# 파일명: core/orchestration/graph/loader.py
# Fixed inline node type detection: 2025-12-30
"""
GraphLoader - 그래프 로딩 및 계약 검증을 담당
AI 인스턴스의 파이프라인을 로드하고 canonical graph 계약을 확인

프레임워크 모드:
    Repository를 직접 주입하여 DB 없이 그래프 로드 가능

    # 프로덕션 (기존 방식)
    loader = GraphLoader(db=db_session)

    # 테스트 (InMemory)
    from .repositories import InMemoryGraphRepository, MockAIInstance
    repo = InMemoryGraphRepository()
    repo.ai_instances.add(MockAIInstance(...))
    loader = GraphLoader(repository=repo)
"""

import copy
import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_DNS, UUID, uuid5

from kait_os_main.core.common.node_types import canonical_graph_node_type
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.typed_contracts import GraphDefinition
from kait_os_main.core.config import Config
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.core.orchestration.graph.path_resolution import resolve_graph_path_node_ids

from .analyzer import GraphAnalyzer
from .contracts import find_disallowed_graph_contract_issues
from .runtime_contracts import ExtractedNodeRuntimeConfig, InlineRuntimeConfig

if TYPE_CHECKING:
    from .repositories.protocols import AIInstanceRepository, GraphRepository, ProcessorRepository

logger = logging.getLogger(__name__)


_INLINE_RUNTIME_REQUIRED_KEYS = frozenset({"processor_type", "name_keys", "config_keys", "name_fallback_prefix"})
_INLINE_RUNTIME_NAMESPACE = UUID(str(uuid5(NAMESPACE_DNS, "kait-os-main-inline-processor")))
_LEGACY_SCRIPT_PROCESSOR_TYPE = "script"


def _normalize_inline_runtime_config(
    inline_runtime: dict[str, Any],
    *,
    manifest_path: Path,
) -> InlineRuntimeConfig | None:
    missing_keys = _INLINE_RUNTIME_REQUIRED_KEYS - set(inline_runtime.keys())
    if missing_keys:
        logger.warning(
            "[GraphLoader] Skip invalid inline_runtime in %s: missing keys=%s",
            manifest_path,
            sorted(missing_keys),
        )
        return None

    processor_type = inline_runtime.get("processor_type")
    name_keys = inline_runtime.get("name_keys")
    config_keys = inline_runtime.get("config_keys")
    name_fallback_prefix = inline_runtime.get("name_fallback_prefix")

    if not isinstance(processor_type, str) or not processor_type:
        logger.warning("[GraphLoader] Skip invalid inline_runtime in %s: invalid processor_type", manifest_path)
        return None
    if (
        not isinstance(name_keys, list)
        or not name_keys
        or not all(isinstance(key, str) and key for key in name_keys)
    ):
        logger.warning("[GraphLoader] Skip invalid inline_runtime in %s: invalid name_keys", manifest_path)
        return None
    if (
        not isinstance(config_keys, list)
        or not config_keys
        or not all(isinstance(key, str) and key for key in config_keys)
    ):
        logger.warning("[GraphLoader] Skip invalid inline_runtime in %s: invalid config_keys", manifest_path)
        return None
    if not isinstance(name_fallback_prefix, str) or not name_fallback_prefix:
        logger.warning(
            "[GraphLoader] Skip invalid inline_runtime in %s: invalid name_fallback_prefix",
            manifest_path,
        )
        return None

    return InlineRuntimeConfig(
        processor_type=processor_type,
        name_keys=tuple(name_keys),
        config_keys=tuple(config_keys),
        name_fallback_prefix=name_fallback_prefix,
        manifest_path=str(manifest_path),
    )


def _resolve_inline_runtime_config(node_type: str) -> InlineRuntimeConfig | None:
    canonical_type = canonical_graph_node_type(node_type)
    if not canonical_type:
        return None

    # SSOT: inline_runtime contract lives in the node manifest already loaded by NodeTypeRegistry.
    from .nodes.registry import NodeTypeRegistry

    manifest = NodeTypeRegistry.get_initialized_instance().get_manifest(canonical_type)
    if not isinstance(manifest, dict):
        return None

    inline_runtime = manifest.get("inline_runtime")
    if not isinstance(inline_runtime, dict):
        return None

    manifest_path = manifest.get("_manifest_path")
    manifest_ref = Path(str(manifest_path)) if manifest_path else Path(f"<{canonical_type}>")
    return _normalize_inline_runtime_config(inline_runtime, manifest_path=manifest_ref)


def _extract_node_config(
    node: dict[str, Any],
    node_type: str,
    node_id: str,
    *,
    inline_runtime_config: InlineRuntimeConfig | None = None,
) -> ExtractedNodeRuntimeConfig:
    """
    노드에서 name, config, processor_type을 추출합니다.

    DSL 준비: node manifest의 inline_runtime 계약 기반 설정 조회를 사용합니다.

    Args:
        node: 노드 데이터
        node_type: 노드 타입 문자열
        node_id: 노드 ID (폴백 이름 생성용)

    Returns:
        (name, config, processor_type) 튜플
    """
    return ExtractedNodeRuntimeConfig.from_node(
        node=node,
        node_type=node_type,
        node_id=node_id,
        inline_runtime_config=inline_runtime_config or _resolve_inline_runtime_config(node_type),
    )


def _build_inline_runtime_identity(*, seed: str, namespace: UUID | None = None) -> UUID:
    return uuid5(namespace or _INLINE_RUNTIME_NAMESPACE, seed)


def _normalize_processor_type_loose(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


def _resolve_visibility_overrides(source: dict[str, Any]) -> tuple[dict[str, Any] | None, bool | None]:
    if not isinstance(source, dict):
        return None, None

    response_segments = source.get("response_segments")
    if isinstance(response_segments, dict):
        normalized_response_segments = copy.deepcopy(response_segments)
    else:
        visibility = source.get("context_visibility")
        visibility_segments = visibility.get("response_segments") if isinstance(visibility, dict) else None
        normalized_response_segments = copy.deepcopy(visibility_segments) if isinstance(visibility_segments, dict) else None

    capture_content = source.get("capture_content_segments")
    if capture_content is None:
        visibility = source.get("context_visibility")
        if isinstance(visibility, dict):
            capture_content = visibility.get("capture_content_segments")

    if capture_content is not None:
        capture_content = bool(capture_content)

    return normalized_response_segments, capture_content


def _build_script_node_from_legacy_processor(
    *,
    node_data: dict[str, Any],
    processor: Any,
) -> dict[str, Any]:
    migrated = dict(node_data)
    processor_config = copy.deepcopy(getattr(processor, "config", {}) or {})
    existing_config = migrated.get("config")
    node_config = copy.deepcopy(existing_config) if isinstance(existing_config, dict) else {}

    script_code = (
        processor_config.get("script_code")
        or processor_config.get("code")
        or node_config.get("code")
        or ""
    )
    if script_code:
        node_config["code"] = script_code

    if "timeout_seconds" not in node_config:
        if processor_config.get("timeout_seconds") is not None:
            node_config["timeout_seconds"] = processor_config.get("timeout_seconds")
        elif processor_config.get("max_execution_time") is not None:
            node_config["timeout_seconds"] = processor_config.get("max_execution_time")

    if "use_isolation" not in node_config:
        if processor_config.get("use_isolation") is not None:
            node_config["use_isolation"] = processor_config.get("use_isolation")
        elif processor_config.get("sandbox_enabled") is not None:
            node_config["use_isolation"] = bool(processor_config.get("sandbox_enabled"))

    if "input_variables" not in node_config and isinstance(processor_config.get("context_dict"), dict):
        node_config["input_variables"] = copy.deepcopy(processor_config["context_dict"])

    for passthrough_key in ("allowed_modules", "max_memory_mb"):
        if passthrough_key not in node_config and processor_config.get(passthrough_key) is not None:
            node_config[passthrough_key] = copy.deepcopy(processor_config[passthrough_key])

    response_segments, capture_content_segments = _resolve_visibility_overrides(processor_config)
    if "response_segments" not in migrated and response_segments:
        migrated["response_segments"] = response_segments
    if "capture_content_segments" not in migrated and capture_content_segments is not None:
        migrated["capture_content_segments"] = capture_content_segments

    if "content" not in node_config:
        if isinstance(migrated.get("response_segments"), dict) and migrated["response_segments"].get("content") is not None:
            node_config["content"] = bool(migrated["response_segments"]["content"])
        elif capture_content_segments is not None:
            node_config["content"] = bool(capture_content_segments)

    migrated["type"] = "script_node"
    migrated["config"] = node_config
    migrated.pop("processor_id", None)
    migrated.pop("processor_type", None)

    if not migrated.get("name") and getattr(processor, "name", None):
        migrated["name"] = processor.name
    if not migrated.get("description") and getattr(processor, "description", None):
        migrated["description"] = processor.description

    return migrated


def _migrate_legacy_script_processor_nodes(
    pipeline_graph: dict[str, Any],
    processor_map: dict[str, ProcessorUnit],
) -> tuple[dict[str, Any], dict[str, ProcessorUnit], int]:
    """
    [DEPRECATED 2026-04-19] Legacy script ProcessorUnit nodes to graph-only script_node runtime migration.

    NOTE: 2026-04-19 전수 조사 결과 활성 데이터 중 레거시 script 타입은 0건으로 확인되었습니다.
    이 로직은 과거 자산과의 일시적 호환성을 위해 유지되나, 향후 제거될 예정입니다.
    레거시 감지 시 즉시 'script_node' 규격으로 수동 변환을 권장합니다.
    """
    nodes = pipeline_graph.get("nodes")
    if not isinstance(nodes, dict) or not processor_map:
        return pipeline_graph, processor_map, 0

    migrated_graph = dict(pipeline_graph)
    migrated_nodes: dict[str, Any] = {}
    migrated_processor_ids: set[str] = set()
    migrated_count = 0

    for node_id, node_data in nodes.items():
        if not isinstance(node_data, dict):
            migrated_nodes[node_id] = node_data
            continue

        processor_id = node_data.get("processor_id")
        processor = processor_map.get(str(processor_id)) if processor_id else None
        processor_type = _normalize_processor_type_loose(getattr(processor, "processor_type", None))

        if processor and processor_type == _LEGACY_SCRIPT_PROCESSOR_TYPE:
            migrated_nodes[node_id] = _build_script_node_from_legacy_processor(
                node_data=node_data,
                processor=processor,
            )
            migrated_processor_ids.add(str(processor_id))
            migrated_count += 1
            continue

        migrated_nodes[node_id] = dict(node_data)

    if migrated_count == 0:
        return pipeline_graph, processor_map, 0

    # 레거시 감지 시 강력한 경고 발생
    record_path_usage(
        "graph_legacy_migration",
        "GraphLoader._migrate_legacy_script_processor_nodes",
        detail="legacy_script_processor_auto_migrated",
    )
    logger.error(
        f"[CRITICAL_LEGACY_DRIFT] {migrated_count} legacy 'script' nodes detected and auto-migrated. "
        "This support is deprecated and will be removed. Please convert these nodes to 'script_node' immediately."
    )

    migrated_graph["nodes"] = migrated_nodes
    migrated_processor_map = {
        processor_id: processor
        for processor_id, processor in processor_map.items()
        if processor_id not in migrated_processor_ids
    }
    return migrated_graph, migrated_processor_map, migrated_count


def _extract_valid_processor_ids(nodes: dict[str, Any]) -> list[UUID]:
    """Extract unique processor UUIDs from graph nodes with defensive parsing.

    invalid processor IDs are skipped and logged individually so a malformed
    single node does not abort graph load.
    """
    processor_ids: list[UUID] = []
    seen: set[UUID] = set()

    for node_id, node in nodes.items():
        if not isinstance(node, dict):
            continue

        raw_processor_id = node.get("processor_id")
        if not raw_processor_id:
            continue

        try:
            processor_id = raw_processor_id if isinstance(raw_processor_id, UUID) else UUID(str(raw_processor_id))
        except (TypeError, ValueError, AttributeError):
            logger.warning(
                "[GraphLoader] Skip invalid processor_id for node=%s: processor_id=%r",
                node_id,
                raw_processor_id,
            )
            continue

        if processor_id in seen:
            continue

        seen.add(processor_id)
        processor_ids.append(processor_id)

    return processor_ids


class GraphLoader:
    """
    그래프 로딩 및 정규화를 담당하는 클래스

    주요 책임:
    1. AI 인스턴스 로드
    2. 파이프라인 계약 검증 (disallowed contract fail-closed)
    3. 프로세서 배치 로딩
    4. InputGate 처리

    사용 방식:
    1. 기존 방식 (DB 세션 직접 전달):
        loader = GraphLoader(db=db_session)

    2. Repository 주입 (테스트/프레임워크):
        loader = GraphLoader(repository=repo)
    """

    def __init__(
        self,
        db=None,
        repository: "GraphRepository" = None,
        ai_instance_repo: "AIInstanceRepository" = None,
        processor_repo: "ProcessorRepository" = None,
    ):
        """
        Args:
            db: 데이터베이스 세션 (기존 호환성)
            repository: GraphRepository (프레임워크 모드)
            ai_instance_repo: AIInstanceRepository (개별 주입)
            processor_repo: ProcessorRepository (개별 주입)

        Note:
            우선순위: repository > ai_instance_repo/processor_repo > db
        """
        self.db = db
        self._repository = repository
        self._ai_instance_repo = ai_instance_repo
        self._processor_repo = processor_repo

    @property
    def ai_instance_repo(self) -> "AIInstanceRepository":
        """AI 인스턴스 Repository 반환"""
        if self._repository:
            return self._repository.ai_instances
        if self._ai_instance_repo:
            return self._ai_instance_repo
        # 기존 방식: SQLAlchemy Repository 자동 생성
        if self.db:
            from .repositories.sqlalchemy_impl import SQLAlchemyAIInstanceRepository

            return SQLAlchemyAIInstanceRepository(self.db)
        raise ValueError("No database session or repository provided")

    @property
    def processor_repo(self) -> "ProcessorRepository":
        """프로세서 Repository 반환"""
        if self._repository:
            return self._repository.processors
        if self._processor_repo:
            return self._processor_repo
        # 기존 방식: SQLAlchemy Repository 자동 생성
        if self.db:
            from .repositories.sqlalchemy_impl import SQLAlchemyProcessorRepository

            return SQLAlchemyProcessorRepository(self.db)
        raise ValueError("No database session or repository provided")

    async def load_graph(
        self,
        ai_instance_id: UUID,
        input_type: str = "text",
        start_node_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, ProcessorUnit], list[ProcessorUnit]]:
        """
        AI 인스턴스의 파이프라인을 로드하고 그래프 구조로 반환

        Args:
            ai_instance_id: AI 인스턴스 ID
            input_type: 입력 타입 (InputGate 처리용)

        Returns:
            (그래프 구조, 프로세서 맵, 프로세서 리스트) 튜플
            로드 실패 시 (None, {}, [])
        """
        # AI 인스턴스 로드 (Repository 사용)
        ai_instance = await self.ai_instance_repo.get(ai_instance_id)

        if not ai_instance:
            logger.error(f"AI 인스턴스를 찾을 수 없습니다: {ai_instance_id}")
            return None, {}, []

        if not ai_instance.cognitive_pipeline:
            logger.error(f"AI 인스턴스에 파이프라인이 없습니다: {ai_instance_id}")
            return None, {}, []

        if not isinstance(ai_instance.cognitive_pipeline, dict):
            logger.error(
                f"[GraphLoader] Invalid pipeline format: expected dict (graph), got {type(ai_instance.cognitive_pipeline)}"
            )
            return None, {}, []

        nodes = ai_instance.cognitive_pipeline.get("nodes", {})
        processors_list = await self.load_processors(_extract_valid_processor_ids(nodes))
        return self.prepare_graph(
            ai_instance.cognitive_pipeline,
            processors_list,
            input_type=input_type,
            graph_seed=str(ai_instance_id),
            start_node_id=start_node_id,
        )

    def prepare_graph(
        self,
        pipeline_graph: GraphDefinition,
        processors: list[ProcessorUnit],
        *,
        input_type: str = "text",
        graph_seed: str | None = None,
        start_node_id: str | None = None,
    ) -> tuple[GraphDefinition | None, dict[str, ProcessorUnit], list[ProcessorUnit]]:
        """Canonical graph preparation shared by root and nested graph execution."""
        prepared_graph = copy.deepcopy(pipeline_graph)
        disallowed_issues = find_disallowed_graph_contract_issues(prepared_graph)
        if disallowed_issues:
            logger.error("[GraphLoader] Graph contract violation: %s", disallowed_issues)
            return None, {}, []

        processor_map = {str(processor.processor_id): processor for processor in processors}
        prepared_graph, processor_map, migrated_script_nodes = _migrate_legacy_script_processor_nodes(
            prepared_graph,
            processor_map,
        )
        if migrated_script_nodes:
            logger.warning(
                "[GraphLoader] Migrated %s legacy script ProcessorUnit node(s) to graph-only script_node runtime",
                migrated_script_nodes,
            )

        nodes = prepared_graph.get("nodes", {})
        capability_processors = self._get_processors_in_path(
            prepared_graph,
            processor_map,
            input_type,
            graph_seed=graph_seed,
            start_node_override=start_node_id,
            traversal="reachable",
        )
        logger.info(
            "[GraphLoader] Prepared graph with %s nodes and %s reachable capability processors",
            len(nodes),
            len(capability_processors),
        )
        return prepared_graph, processor_map, capability_processors

    async def load_processors(self, processor_ids: list[UUID]) -> list[ProcessorUnit]:
        """
        프로세서들을 배치로 로드 (Repository 사용)

        Args:
            processor_ids: 프로세서 ID 리스트

        Returns:
            프로세서 리스트
        """
        if not processor_ids:
            return []

        return await self.processor_repo.get_batch(processor_ids)

    def _get_processors_in_path(
        self,
        pipeline_graph: dict[str, Any],
        processor_map: dict[str, ProcessorUnit],
        input_type: str,
        graph_seed: str | None = None,
        start_node_override: str | None = None,
        traversal: str = "linear",
    ) -> list[ProcessorUnit]:
        """Resolve processors for the requested traversal view.

        ``linear`` is the display/progress preview contract. Authoritative capability
        admission must request ``reachable`` so alternate reachable branches are not
        omitted.
        """
        graph_analyzer = GraphAnalyzer(pipeline_graph, processor_map)
        nodes = pipeline_graph.get("nodes", {})

        # start_node_override가 제공된 경우 검증
        if start_node_override:
            start_node_id = start_node_override
        else:
            # entry_node_id 사용 또는 input_type 기반 탐색
            start_node_id = pipeline_graph.get("entry_node_id")
            preferred_start = graph_analyzer.find_entry_node(input_type)
            if preferred_start:
                start_node_id = preferred_start

        path_resolution = resolve_graph_path_node_ids(
            pipeline_graph,
            start_node_id,
            max_iterations=Config.GRAPH_TRAVERSAL_MAX_NODES,
            traversal=traversal,
        )

        if path_resolution.reason_code:
            logger.debug("[GraphLoader] Graph path resolution reason: %s", path_resolution.reason_code)

        node_ids = path_resolution.node_ids

        # 실행 경로의 프로세서만 수집
        pipeline_processors = []
        for node_id in node_ids:
            node = nodes.get(node_id)
            if not node:
                continue

            proc_id = node.get("processor_id")
            node_type = node.get("type", "")
            inline_runtime_config = _resolve_inline_runtime_config(node_type)

            if proc_id and str(proc_id) in processor_map:
                pipeline_processors.append(processor_map[str(proc_id)])
                continue

            if inline_runtime_config:
                # 인라인 노드를 위한 가상 프로세서 생성 (manifest inline_runtime 기반)
                # 선언적 설정에서 name, config, processor_type 추출
                extracted = _extract_node_config(
                    node,
                    node_type,
                    node_id,
                    inline_runtime_config=inline_runtime_config,
                )

                node_seed = (
                    f"{graph_seed or ''}|{node_id}|{node_type}|"
                    f"{extracted.name}|{extracted.processor_type}"
                )
                virtual_processor = ProcessorUnit(
                    processor_id=_build_inline_runtime_identity(
                        seed=f"processor|{node_seed}"
                    ),
                    user_id=_build_inline_runtime_identity(seed=f"user|{node_seed}"),  # deterministic in-memory identity
                    name=extracted.name,
                    processor_type=extracted.processor_type,
                    description=node.get("description", ""),
                    config=extracted.config,
                    created_at=datetime.now(),
                    updated_at=datetime.now(),
                )
                pipeline_processors.append(virtual_processor)

        if pipeline_processors:
            return pipeline_processors

        logger.warning(
            "[GraphLoader] No processors resolved in execution path for start_node_id=%s",
            start_node_id,
        )
        return []
