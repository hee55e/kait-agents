# 파일명: services/sandbox_executor.py
"""
Sandbox Executor Service

Phase 5: Self-Modification
수정된 그래프를 격리된 환경에서 테스트합니다.
"""

import copy
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.quality.modification_tracker import ModificationDelta

logger = logging.getLogger(__name__)


class SandboxRecommendation(Enum):
    """샌드박스 결과 권고사항"""

    APPROVE = "approve"  # 품질 향상/유지 - 자동 승인 권고
    REVIEW = "review"  # 품질 변화 미미 - 검토 권고
    REJECT = "reject"  # 품질 하락 - 거부 권고
    MANUAL = "manual"  # 판단 불가 - 수동 검토 필요


@dataclass
class QualityComparison:
    """품질 비교 결과"""

    before: float
    after: float
    change: float  # after - before
    change_percent: float  # (after - before) / before * 100
    improved: bool
    maintained: bool  # 변화 < threshold
    degraded: bool
    degradation_significant: bool  # 하락이 임계값 초과

    @classmethod
    def calculate(
        cls,
        before: float,
        after: float,
        maintain_threshold: float = 0.02,  # 2% 이내 변화는 유지로 간주
        degradation_threshold: float = 0.1,  # 10% 이상 하락은 심각
    ) -> "QualityComparison":
        """품질 변화 계산"""
        change = after - before
        change_percent = (change / before * 100) if before > 0 else 0

        return cls(
            before=before,
            after=after,
            change=change,
            change_percent=change_percent,
            improved=change > maintain_threshold,
            maintained=abs(change) <= maintain_threshold,
            degraded=change < -maintain_threshold,
            degradation_significant=change < -degradation_threshold,
        )


@dataclass
class TestCaseResult:
    """테스트 케이스 결과"""

    test_id: str
    name: str
    passed: bool
    error_message: str | None = None
    execution_time_ms: float = 0.0


@dataclass
class TestSuiteResult:
    """테스트 스위트 결과"""

    total: int = 0
    passed: int = 0
    failed: int = 0
    error_details: list[dict] = field(default_factory=list)

    @property
    def all_passed(self) -> bool:
        return self.passed == self.total and self.total > 0

    @property
    def success_rate(self) -> float:
        return self.passed / self.total if self.total > 0 else 0.0

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "success_rate": self.success_rate,
            "error_details": self.error_details,
        }


@dataclass
class TestCase:
    """테스트 케이스 정의"""

    test_id: str
    name: str
    input_data: dict[str, Any]
    expected_output: dict[str, Any] | None = None  # None이면 실행만 검증
    timeout_seconds: float = 30.0


@dataclass
class SandboxResult:
    """샌드박스 실행 결과"""

    success: bool
    reason: str
    modified_graph: dict | None = None
    validation_issues: list[Any] = field(default_factory=list)
    test_results: TestSuiteResult | None = None
    quality_comparison: QualityComparison | None = None
    recommendation: SandboxRecommendation = SandboxRecommendation.MANUAL
    execution_time_ms: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "reason": self.reason,
            "modified_graph": self.modified_graph,
            "validation_issues": [
                {
                    "severity": str(i.severity.value) if hasattr(i.severity, "value") else str(i.severity),
                    "code": i.code,
                    "message": i.message,
                    "location": i.location,
                    "suggestion": i.suggestion,
                }
                for i in self.validation_issues
            ]
            if self.validation_issues
            else [],
            "test_results": self.test_results.to_dict() if self.test_results else None,
            "quality_comparison": {
                "before": self.quality_comparison.before,
                "after": self.quality_comparison.after,
                "change": self.quality_comparison.change,
                "change_percent": self.quality_comparison.change_percent,
                "improved": self.quality_comparison.improved,
                "maintained": self.quality_comparison.maintained,
                "degraded": self.quality_comparison.degraded,
            }
            if self.quality_comparison
            else None,
            "recommendation": self.recommendation.value,
            "execution_time_ms": self.execution_time_ms,
            "details": self.details,
        }


class SandboxExecutor:
    """
    수정된 그래프를 격리된 환경에서 테스트

    특징:
    - 원본 그래프 영향 없음 (deep copy)
    - Phase 4 GraphValidator 재사용
    - 테스트 케이스 실행
    - 품질 메트릭 비교
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def test_modification(
        self, ai_instance_id: UUID, modification: ModificationDelta, test_cases: list[TestCase] | None = None
    ) -> SandboxResult:
        """
        수정 사항을 샌드박스에서 테스트

        Args:
            ai_instance_id: AI Instance ID
            modification: 적용할 수정 사항
            test_cases: 테스트 케이스 (없으면 검증만)

        Returns:
            SandboxResult
        """
        import time

        start_time = time.time()

        try:
            # 1. 현재 그래프 복제
            cloned_graph = await self._clone_graph(ai_instance_id)
            if cloned_graph is None:
                return SandboxResult(
                    success=False, reason="ai_instance_not_found", details={"ai_instance_id": str(ai_instance_id)}
                )

            # 2. 수정 적용 (복제본에)
            modified_graph = self._apply_modification(cloned_graph, modification)

            # 3. 유효성 검증 (Phase 4 GraphValidator)
            validation_result = await self._validate_graph(modified_graph)
            if not validation_result.is_valid:
                return SandboxResult(
                    success=False,
                    reason="validation_failed",
                    modified_graph=modified_graph,
                    validation_issues=validation_result.issues,
                    execution_time_ms=(time.time() - start_time) * 1000,
                )

            # 4. 현재 품질 점수 가져오기
            quality_before = await self._get_quality_score(ai_instance_id)

            # 5. 테스트 케이스 실행 (있는 경우)
            test_results = None
            quality_after = quality_before  # 기본값

            if test_cases:
                test_results, quality_after = await self._run_tests(modified_graph, test_cases)
            else:
                # 테스트 없으면 구조적 품질만 평가
                quality_after = self._estimate_structural_quality(cloned_graph, modified_graph)

            # 6. 품질 비교
            quality_comparison = QualityComparison.calculate(before=quality_before, after=quality_after)

            # 7. 권고사항 생성
            recommendation = self._generate_recommendation(validation_result, test_results, quality_comparison)

            return SandboxResult(
                success=True,
                reason="sandbox_test_complete",
                modified_graph=modified_graph,
                validation_issues=validation_result.issues,
                test_results=test_results,
                quality_comparison=quality_comparison,
                recommendation=recommendation,
                execution_time_ms=(time.time() - start_time) * 1000,
                details={"modification_type": modification.type, "target_path": modification.target_path},
            )

        except Exception as e:
            logger.error(f"[SandboxExecutor] Test failed: {e}", exc_info=True)
            return SandboxResult(
                success=False,
                reason="sandbox_error",
                execution_time_ms=(time.time() - start_time) * 1000,
                details={"error": str(e)},
            )

    async def _clone_graph(self, ai_instance_id: UUID) -> dict | None:
        """
        AI Instance의 그래프 복제 및 정규화

        경계에서 스키마 검증을 수행하여:
        1. None → 빈 그래프로 정규화
        2. 불완전한 구조 → 기본값으로 보완
        3. 내부 함수는 정규화된 구조를 신뢰할 수 있음
        """
        from kait_os_main.crud.ai import crud_cognitive_architecture

        # 정규화된 빈 그래프 (스키마 최소 요건 충족)
        EMPTY_GRAPH = {"nodes": {}, "edges": [], "entry_node_id": None}

        try:
            ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id)
            if not ai_instance:
                return None

            # 원본이 None이거나 dict가 아니면 빈 그래프
            pipeline = ai_instance.cognitive_pipeline
            if not pipeline or not isinstance(pipeline, dict):
                logger.debug(f"[SandboxExecutor] AI Instance {ai_instance_id} has no pipeline, using empty graph")
                return copy.deepcopy(EMPTY_GRAPH)

            # 정규화: 필수 필드 보장
            normalized = copy.deepcopy(pipeline)

            # nodes: dict 보장
            if "nodes" not in normalized or not isinstance(normalized.get("nodes"), dict):
                normalized["nodes"] = {}

            # edges: list 보장
            if "edges" not in normalized or not isinstance(normalized.get("edges"), list):
                normalized["edges"] = []

            # entry_node_id: 존재하지 않으면 None
            if "entry_node_id" not in normalized:
                normalized["entry_node_id"] = None

            return normalized

        except Exception as e:
            logger.error(f"[SandboxExecutor] Clone failed: {e}")
            return None

    def _apply_modification(self, graph: dict, modification: ModificationDelta) -> dict:
        """
        수정 사항을 그래프에 적용 (복사본)

        전제조건: graph는 _clone_graph()에서 정규화된 구조
        후조건: 반환값도 정규화된 구조 (nodes: dict, edges: list)
        """
        modified = copy.deepcopy(graph)

        # 정규화 보장 (방어적 - _clone_graph 외부 호출 대비)
        if "nodes" not in modified or not isinstance(modified.get("nodes"), dict):
            modified["nodes"] = {}
        if "edges" not in modified or not isinstance(modified.get("edges"), list):
            modified["edges"] = []

        # metadata 정규화
        metadata = modification.metadata if isinstance(modification.metadata, dict) else {}

        if modification.type == "add_node":
            # node_id를 metadata에서 가져오거나 target_path에서 추출
            node_id = metadata.get("node_id")
            if not node_id and modification.target_path:
                # target_path가 "nodes.new_node_id" 형식이면 추출
                parts = modification.target_path.split(".")
                if len(parts) >= 2 and parts[0] == "nodes":
                    node_id = parts[1]
            if node_id:
                if "nodes" not in modified:
                    modified["nodes"] = {}
                modified["nodes"][node_id] = modification.new_value

        elif modification.type == "remove_node":
            node_id = metadata.get("node_id")
            if not node_id and modification.target_path:
                parts = modification.target_path.split(".")
                if len(parts) >= 2 and parts[0] == "nodes":
                    node_id = parts[1]
            if node_id and modified.get("nodes", {}).get(node_id):
                del modified["nodes"][node_id]
                # 연관 엣지 제거
                edges = modified.get("edges", [])
                modified["edges"] = [
                    e
                    for e in edges
                    if isinstance(e, dict) and e.get("source") != node_id and e.get("target") != node_id
                ]

        elif modification.type == "update_node":
            node_id = metadata.get("node_id")
            if not node_id and modification.target_path:
                parts = modification.target_path.split(".")
                if len(parts) >= 2 and parts[0] == "nodes":
                    node_id = parts[1]
            nodes = modified.get("nodes", {})
            if node_id and node_id in nodes:
                if isinstance(modification.new_value, dict):
                    nodes[node_id].update(modification.new_value)
                else:
                    nodes[node_id] = modification.new_value

        elif modification.type == "update_config":
            # target_path 파싱 (예: nodes.classifier.llm_config.temperature)
            if modification.target_path:
                parts = modification.target_path.split(".")
                target = modified
                path_valid = True
                for part in parts[:-1]:
                    if target is None:
                        path_valid = False
                        break
                    if isinstance(target, dict):
                        # 중간 경로가 없으면 빈 dict 생성
                        if part not in target:
                            target[part] = {}
                        target = target.get(part)
                    elif isinstance(target, list) and part.isdigit():
                        idx = int(part)
                        if idx < len(target):
                            target = target[idx]
                        else:
                            path_valid = False
                            break
                    else:
                        path_valid = False
                        break
                if path_valid and isinstance(target, dict) and parts:
                    target[parts[-1]] = modification.new_value

        elif modification.type == "add_edge":
            if "edges" not in modified:
                modified["edges"] = []
            if modification.new_value:
                modified["edges"].append(modification.new_value)

        elif modification.type == "remove_edge":
            edge_index = metadata.get("edge_index")
            edges = modified.get("edges", [])
            if edge_index is not None and edge_index < len(edges):
                edges.pop(edge_index)

        elif modification.type == "update_entry_node":
            modified["entry_node_id"] = modification.new_value

        return modified

    async def _validate_graph(self, graph: dict) -> Any:
        """Phase 4 GraphValidator로 검증"""
        from kait_os_main.services.ai.graph_validator import GraphValidator

        validator = GraphValidator(self.db)
        return await validator.validate(graph)

    async def _get_quality_score(self, ai_instance_id: UUID) -> float:
        """현재 AI Instance의 품질 점수"""
        try:
            from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer

            collector = MetricsCollector(self.db)
            metrics = await collector.collect_graph_metrics(ai_instance_id)

            scorer = QualityScorer()
            return scorer.calculate_score(metrics)
        except Exception as e:
            logger.debug(f"[SandboxExecutor] Quality score failed: {e}")
            return 0.5  # 기본값

    async def _run_tests(self, graph: dict, test_cases: list[TestCase]) -> tuple[TestSuiteResult, float]:
        """
        테스트 케이스 실행

        실제 그래프 실행 대신 시뮬레이션으로 품질 추정
        """
        results = TestSuiteResult(total=len(test_cases))
        error_details = []

        # 각 테스트 케이스 검증
        for tc in test_cases:
            try:
                # 테스트 시뮬레이션 (실제 실행 없이 구조 검증)
                passed = await self._simulate_test(graph, tc)
                if passed:
                    results.passed += 1
                else:
                    results.failed += 1
                    error_details.append({"test_id": tc.test_id, "name": tc.name, "error": "Test simulation failed"})
            except Exception as e:
                results.failed += 1
                error_details.append({"test_id": tc.test_id, "name": tc.name, "error": str(e)})

        results.error_details = error_details

        # 테스트 결과 기반 품질 추정
        quality_after = 0.5 + (results.success_rate * 0.4)  # 0.5 ~ 0.9

        return results, quality_after

    async def _simulate_test(self, graph: dict, test_case: TestCase) -> bool:
        """
        테스트 케이스 시뮬레이션

        실제 그래프 실행 대신:
        1. 필요한 노드 존재 확인
        2. 입력 형식 호환성 확인
        3. 출력 경로 검증

        전제조건: graph는 정규화된 구조
        """
        entry_node = graph.get("entry_node_id")
        nodes = graph.get("nodes", {})

        # 기본 검증: entry_node 존재
        if not entry_node or entry_node not in nodes:
            return False

        # 입력 데이터 형식 검증
        if not isinstance(test_case.input_data, dict):
            return False

        # 예상 출력이 있으면 터미널 노드 존재 확인
        if test_case.expected_output:
            terminal_nodes = self._find_terminal_nodes(graph)
            if not terminal_nodes:
                return False

        return True

    def _find_terminal_nodes(self, graph: dict) -> list[str]:
        """
        터미널 노드 (아웃바운드 엣지 없는 노드) 찾기

        전제조건: graph는 정규화된 구조 (nodes: dict, edges: list)
        """
        # 정규화된 구조 신뢰 (빈 graph면 빈 리스트)
        nodes = set(graph.get("nodes", {}).keys())
        sources = set()

        for edge in graph.get("edges", []):
            # 엣지가 dict가 아닌 경우 스킵 (데이터 오염)
            if isinstance(edge, dict) and edge.get("source"):
                sources.add(edge["source"])

        return list(nodes - sources)

    def _estimate_structural_quality(self, original: dict, modified: dict) -> float:
        """
        구조적 품질 추정

        수정 전후 그래프 구조 비교:
        - 노드 수 변화
        - 연결성
        - 복잡도

        전제조건: 두 그래프 모두 정규화된 구조
        """
        # 정규화된 구조에서 직접 추출
        original_nodes = len(original.get("nodes", {}))
        modified_nodes = len(modified.get("nodes", {}))
        original_edges = len(original.get("edges", []))
        modified_edges = len(modified.get("edges", []))

        # 기본 점수 0.5
        score = 0.5

        # 노드 추가는 약간 긍정적 (기능 확장)
        if modified_nodes > original_nodes:
            score += 0.05
        # 노드 제거는 중립 (단순화 가능)
        elif modified_nodes < original_nodes:
            score += 0.02

        # 연결성 유지 확인
        if modified_edges >= original_edges:
            score += 0.03

        # entry_node 유효성
        entry = modified.get("entry_node_id")
        modified_nodes_dict = modified.get("nodes", {})
        if entry and entry in modified_nodes_dict:
            score += 0.05
        else:
            score -= 0.2  # entry_node 문제는 심각

        return min(1.0, max(0.0, score))

    def _generate_recommendation(
        self, validation_result: Any, test_results: TestSuiteResult | None, quality_comparison: QualityComparison
    ) -> SandboxRecommendation:
        """
        권고사항 생성

        결정 로직:
        1. 검증 실패 → REJECT
        2. 테스트 실패 → REJECT
        3. 품질 심각 하락 → REJECT
        4. 품질 향상 → APPROVE
        5. 품질 유지 → APPROVE (경미한 변화)
        6. 품질 하락 (경미) → REVIEW
        7. 기타 → MANUAL
        """
        # 검증 에러가 있으면 거부
        if validation_result.errors:
            return SandboxRecommendation.REJECT

        # 테스트 전부 실패하면 거부
        if test_results and test_results.success_rate < 0.5:
            return SandboxRecommendation.REJECT

        # 품질 심각 하락이면 거부
        if quality_comparison.degradation_significant:
            return SandboxRecommendation.REJECT

        # 품질 향상이면 승인
        if quality_comparison.improved:
            return SandboxRecommendation.APPROVE

        # 품질 유지면 승인
        if quality_comparison.maintained:
            return SandboxRecommendation.APPROVE

        # 경미한 하락이면 검토
        if quality_comparison.degraded:
            return SandboxRecommendation.REVIEW

        return SandboxRecommendation.MANUAL


class SandboxTestRunner:
    """
    실제 그래프 실행을 통한 고급 테스트

    향후 확장:
    - 실제 LLM 호출 모킹
    - 도구 실행 시뮬레이션
    - 성능 프로파일링
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def run_integration_test(self, graph: dict, test_case: TestCase) -> TestCaseResult:
        """
        통합 테스트 실행

        TODO: 실제 그래프 실행 (모킹 환경)
        """
        import time

        start = time.time()

        try:
            # 현재는 구조 검증만
            entry_node = graph.get("entry_node_id")
            if not entry_node:
                return TestCaseResult(
                    test_id=test_case.test_id,
                    name=test_case.name,
                    passed=False,
                    error_message="No entry node",
                    execution_time_ms=(time.time() - start) * 1000,
                )

            return TestCaseResult(
                test_id=test_case.test_id,
                name=test_case.name,
                passed=True,
                execution_time_ms=(time.time() - start) * 1000,
            )
        except Exception as e:
            return TestCaseResult(
                test_id=test_case.test_id,
                name=test_case.name,
                passed=False,
                error_message=str(e),
                execution_time_ms=(time.time() - start) * 1000,
            )
