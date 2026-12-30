# 파일명: core/orchestration/graph/recovery/knowledge_loop.py
"""
Failure to Knowledge Loop - 실패에서 지식으로의 승화

Phase 5: 복구된 경험을 자동으로 Corpus에 기록하여
"실패 → 복구 → 지식"의 자가 진화 순환을 구현합니다.

이 시스템은:
1. 성공적인 복구 경험을 수집
2. 구조화된 지식으로 변환
3. Memory/Corpus 시스템에 저장
4. 향후 유사 에러 발생 시 참조 가능하게 함
"""

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from .engine import RecoveryResult
from .patterns import MatchResult

logger = logging.getLogger(__name__)


class KnowledgeType(Enum):
    """지식 유형"""

    ERROR_PATTERN = "error_pattern"  # 새로운 에러 패턴
    RECOVERY_STRATEGY = "recovery_strategy"  # 복구 전략
    FAILURE_CONTEXT = "failure_context"  # 실패 컨텍스트
    SUCCESS_PATH = "success_path"  # 성공 경로
    ANTI_PATTERN = "anti_pattern"  # 피해야 할 패턴


@dataclass
class RecoveryExperience:
    """복구 경험 기록"""

    # 식별 (필수)
    experience_id: str
    timestamp: str

    # 에러 정보 (필수)
    error_type: str
    error_message: str
    error_category: str

    # 컨텍스트 (필수)
    node_id: str
    node_type: str
    node_label: str

    # 복구 정보 (필수)
    recovery_action: str
    strategy_used: str
    attempts: int
    success: bool

    # 선택적 필드들 (기본값 있음) - 반드시 필수 필드 뒤에 위치
    pipeline_context: dict[str, Any] = field(default_factory=dict)
    resolution_summary: str = ""
    transformed_input: dict[str, Any] | None = None
    fallback_value: Any | None = None
    duration_ms: float = 0.0
    http_code: int | None = None
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_knowledge_text(self) -> str:
        """지식 텍스트로 변환 (임베딩용)"""
        parts = [
            f"에러 유형: {self.error_type}",
            f"에러 메시지: {self.error_message}",
            f"카테고리: {self.error_category}",
            f"노드: {self.node_label} ({self.node_type})",
            f"복구 액션: {self.recovery_action}",
            f"사용된 전략: {self.strategy_used}",
            f"성공 여부: {'성공' if self.success else '실패'}",
            f"시도 횟수: {self.attempts}",
        ]
        if self.resolution_summary:
            parts.append(f"해결 요약: {self.resolution_summary}")
        return "\n".join(parts)


@dataclass
class KnowledgeEntry:
    """지식 항목"""

    knowledge_id: str
    knowledge_type: KnowledgeType
    title: str
    content: str
    embedding_text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    source_experiences: list[str] = field(default_factory=list)  # experience_ids
    created_at: str = ""
    updated_at: str = ""
    access_count: int = 0
    effectiveness_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["knowledge_type"] = self.knowledge_type.value
        return result


class KnowledgeLoop:
    """
    Failure to Knowledge Loop

    복구 경험을 수집하고 지식으로 승화시키는 시스템
    """

    def __init__(
        self,
        corpus_callback: Callable[[KnowledgeEntry], asyncio.Future] | None = None,
        min_experiences_for_pattern: int = 3,
        enable_auto_indexing: bool = True,
    ):
        """
        Args:
            corpus_callback: 지식을 corpus에 저장하는 콜백 함수
            min_experiences_for_pattern: 패턴 인식에 필요한 최소 경험 수
            enable_auto_indexing: 자동 인덱싱 활성화 여부
        """
        self._corpus_callback = corpus_callback
        self._min_experiences = min_experiences_for_pattern
        self._auto_indexing = enable_auto_indexing

        # 경험 버퍼 (메모리에 임시 저장)
        self._experience_buffer: list[RecoveryExperience] = []
        self._experience_index: dict[str, list[str]] = {}  # error_type -> experience_ids

        # 생성된 지식
        self._knowledge_cache: dict[str, KnowledgeEntry] = {}

        logger.info("[KnowledgeLoop] Initialized - Auto indexing: %s", enable_auto_indexing)

    async def record_experience(
        self,
        error: Exception,
        match_result: MatchResult,
        recovery_result: RecoveryResult,
        node_id: str,
        node_data: dict[str, Any],
        duration_ms: float = 0.0,
    ) -> RecoveryExperience:
        """
        복구 경험 기록

        Args:
            error: 원본 예외
            match_result: 패턴 매칭 결과
            recovery_result: 복구 결과
            node_id: 노드 ID
            node_data: 노드 데이터
            duration_ms: 복구 소요 시간

        Returns:
            기록된 경험
        """
        experience_id = self._generate_experience_id(error, node_id)

        experience = RecoveryExperience(
            experience_id=experience_id,
            timestamp=datetime.utcnow().isoformat(),
            error_type=type(error).__name__,
            error_message=str(error)[:500],  # 너무 긴 메시지 방지
            error_category=match_result.category.name if match_result.matched else "UNKNOWN",
            node_id=node_id,
            node_type=node_data.get("nodeType", "unknown"),
            node_label=node_data.get("label", "Unknown"),
            pipeline_context={
                "mode": node_data.get("mode"),
                "processor_id": node_data.get("processor_id"),
                "tool_name": node_data.get("tool_name"),
            },
            recovery_action=recovery_result.action.name,
            strategy_used=recovery_result.strategy_name,
            attempts=recovery_result.attempts,
            success=recovery_result.success,
            resolution_summary=recovery_result.message,
            transformed_input=recovery_result.transformed_input,
            fallback_value=recovery_result.fallback_value,
            duration_ms=duration_ms,
            http_code=match_result.metadata.get("http_code"),
            confidence=match_result.confidence,
        )

        # 버퍼에 추가
        self._experience_buffer.append(experience)

        # 인덱스 업데이트
        error_key = self._get_error_key(experience)
        if error_key not in self._experience_index:
            self._experience_index[error_key] = []
        self._experience_index[error_key].append(experience_id)

        logger.info(
            "[KnowledgeLoop] Recorded experience: %s (%s) - %s",
            experience_id,
            experience.error_type,
            "SUCCESS" if experience.success else "FAILED",
        )

        # 자동 인덱싱: 충분한 경험이 모이면 지식 생성
        if self._auto_indexing:
            await self._try_generate_knowledge(error_key)

        return experience

    async def _try_generate_knowledge(self, error_key: str):
        """충분한 경험이 모이면 지식 생성 시도"""
        experience_ids = self._experience_index.get(error_key, [])

        if len(experience_ids) < self._min_experiences:
            return

        # 이미 지식이 생성되었는지 확인
        knowledge_id = f"pattern_{error_key}"
        if knowledge_id in self._knowledge_cache:
            # 기존 지식 업데이트
            await self._update_knowledge(knowledge_id, experience_ids)
            return

        # 새 지식 생성
        experiences = [exp for exp in self._experience_buffer if exp.experience_id in experience_ids]

        if not experiences:
            return

        knowledge = await self._synthesize_knowledge(experiences)
        if knowledge:
            self._knowledge_cache[knowledge.knowledge_id] = knowledge

            # Corpus에 저장
            if self._corpus_callback:
                try:
                    await self._corpus_callback(knowledge)
                    logger.info("[KnowledgeLoop] Knowledge saved to corpus: %s", knowledge.knowledge_id)
                except Exception as e:
                    logger.error("[KnowledgeLoop] Failed to save knowledge: %s", e)

    async def _synthesize_knowledge(self, experiences: list[RecoveryExperience]) -> KnowledgeEntry | None:
        """경험들을 종합하여 지식 생성"""
        if not experiences:
            return None

        # 통계 계산
        success_count = sum(1 for e in experiences if e.success)
        total_count = len(experiences)
        success_rate = success_count / total_count if total_count > 0 else 0

        # 가장 효과적인 전략 찾기
        strategy_stats: dict[str, dict[str, int]] = {}
        for exp in experiences:
            strategy = exp.strategy_used
            if strategy not in strategy_stats:
                strategy_stats[strategy] = {"success": 0, "total": 0}
            strategy_stats[strategy]["total"] += 1
            if exp.success:
                strategy_stats[strategy]["success"] += 1

        best_strategy = max(
            strategy_stats.keys(),
            key=lambda s: strategy_stats[s]["success"] / strategy_stats[s]["total"]
            if strategy_stats[s]["total"] > 0
            else 0,
        )
        best_strategy_rate = (
            (strategy_stats[best_strategy]["success"] / strategy_stats[best_strategy]["total"])
            if strategy_stats[best_strategy]["total"] > 0
            else 0
        )

        # 대표 에러 정보
        sample = experiences[0]
        error_types = list(set(e.error_type for e in experiences))
        node_types = list(set(e.node_type for e in experiences))

        # 지식 유형 결정
        if success_rate >= 0.8:
            knowledge_type = KnowledgeType.RECOVERY_STRATEGY
        elif success_rate < 0.3:
            knowledge_type = KnowledgeType.ANTI_PATTERN
        else:
            knowledge_type = KnowledgeType.ERROR_PATTERN

        # 제목 생성
        title = f"{sample.error_category} 에러 복구 패턴 ({error_types[0]})"

        # 내용 생성
        content = self._generate_knowledge_content(
            experiences=experiences,
            success_rate=success_rate,
            best_strategy=best_strategy,
            best_strategy_rate=best_strategy_rate,
            strategy_stats=strategy_stats,
        )

        # 임베딩 텍스트
        embedding_text = f"""
에러 패턴: {error_types}
노드 타입: {node_types}
카테고리: {sample.error_category}
권장 전략: {best_strategy}
성공률: {success_rate:.1%}
{content}
"""

        knowledge = KnowledgeEntry(
            knowledge_id=f"pattern_{self._get_error_key(sample)}",
            knowledge_type=knowledge_type,
            title=title,
            content=content,
            embedding_text=embedding_text,
            metadata={
                "error_types": error_types,
                "node_types": node_types,
                "error_category": sample.error_category,
                "success_rate": success_rate,
                "best_strategy": best_strategy,
                "best_strategy_rate": best_strategy_rate,
                "sample_count": total_count,
            },
            source_experiences=[e.experience_id for e in experiences],
            created_at=datetime.utcnow().isoformat(),
            updated_at=datetime.utcnow().isoformat(),
            effectiveness_score=success_rate,
        )

        logger.info(
            "[KnowledgeLoop] Synthesized knowledge: %s (type=%s, success_rate=%.1f%%)",
            knowledge.knowledge_id,
            knowledge_type.value,
            success_rate * 100,
        )

        return knowledge

    def _generate_knowledge_content(
        self,
        experiences: list[RecoveryExperience],
        success_rate: float,
        best_strategy: str,
        best_strategy_rate: float,
        strategy_stats: dict[str, dict[str, int]],
    ) -> str:
        """지식 내용 생성"""
        sample = experiences[0]

        lines = [
            f"## {sample.error_category} 에러 복구 지식",
            "",
            "### 에러 특성",
            f"- 유형: {sample.error_type}",
            f"- 카테고리: {sample.error_category}",
            f"- 일반적인 메시지 패턴: {sample.error_message[:100]}...",
            "",
            "### 복구 통계",
            f"- 전체 시도: {len(experiences)}회",
            f"- 성공률: {success_rate:.1%}",
            "",
            "### 전략별 효과",
        ]

        for strategy, stats in sorted(
            strategy_stats.items(),
            key=lambda x: x[1]["success"] / x[1]["total"] if x[1]["total"] > 0 else 0,
            reverse=True,
        ):
            rate = stats["success"] / stats["total"] if stats["total"] > 0 else 0
            lines.append(f"- {strategy}: {rate:.1%} ({stats['success']}/{stats['total']})")

        lines.extend(
            [
                "",
                "### 권장 사항",
                f"- **권장 전략**: {best_strategy} (성공률 {best_strategy_rate:.1%})",
            ]
        )

        # 성공 사례에서 공통 패턴 추출
        success_cases = [e for e in experiences if e.success]
        if success_cases:
            common_actions = list(set(e.recovery_action for e in success_cases))
            lines.append(f"- 성공한 액션 유형: {', '.join(common_actions)}")

        # 실패 사례에서 경고 추출
        failure_cases = [e for e in experiences if not e.success]
        if failure_cases and success_rate < 0.5:
            lines.extend(
                [
                    "",
                    "### ⚠️ 주의사항",
                    "- 이 에러 유형은 복구 성공률이 낮습니다.",
                    "- 가능하면 사전 방지 조치를 고려하세요.",
                ]
            )

        return "\n".join(lines)

    async def _update_knowledge(self, knowledge_id: str, new_experience_ids: list[str]):
        """기존 지식 업데이트"""
        knowledge = self._knowledge_cache.get(knowledge_id)
        if not knowledge:
            return

        # 새 경험 추가
        for exp_id in new_experience_ids:
            if exp_id not in knowledge.source_experiences:
                knowledge.source_experiences.append(exp_id)

        # 경험 다시 수집하여 재종합
        experiences = [exp for exp in self._experience_buffer if exp.experience_id in knowledge.source_experiences]

        if experiences:
            # 통계 재계산
            success_count = sum(1 for e in experiences if e.success)
            total_count = len(experiences)
            success_rate = success_count / total_count if total_count > 0 else 0

            knowledge.effectiveness_score = success_rate
            knowledge.updated_at = datetime.utcnow().isoformat()
            knowledge.metadata["success_rate"] = success_rate
            knowledge.metadata["sample_count"] = total_count

            logger.debug(
                "[KnowledgeLoop] Updated knowledge: %s (samples=%d, success=%.1f%%)",
                knowledge_id,
                total_count,
                success_rate * 100,
            )

    def get_relevant_knowledge(self, error: Exception, limit: int = 3) -> list[KnowledgeEntry]:
        """관련 지식 검색"""
        relevant = []
        for knowledge in self._knowledge_cache.values():
            # 에러 타입 매칭
            if type(error).__name__ in knowledge.metadata.get("error_types", []):
                relevant.append(knowledge)

        # 효과 점수로 정렬
        relevant.sort(key=lambda k: k.effectiveness_score, reverse=True)

        return relevant[:limit]

    def get_statistics(self) -> dict[str, Any]:
        """통계 정보 반환"""
        total_experiences = len(self._experience_buffer)
        success_experiences = sum(1 for e in self._experience_buffer if e.success)

        return {
            "total_experiences": total_experiences,
            "success_experiences": success_experiences,
            "success_rate": success_experiences / total_experiences if total_experiences > 0 else 0,
            "knowledge_entries": len(self._knowledge_cache),
            "indexed_error_types": len(self._experience_index),
        }

    def _generate_experience_id(self, error: Exception, node_id: str) -> str:
        """경험 ID 생성"""
        content = f"{type(error).__name__}_{str(error)[:100]}_{node_id}_{datetime.utcnow().isoformat()}"
        return hashlib.sha256(content.encode()).hexdigest()[:16]

    def _get_error_key(self, experience: RecoveryExperience) -> str:
        """에러 키 생성 (그룹핑용)"""
        # 에러 타입 + 카테고리 + 노드 타입으로 그룹핑
        return f"{experience.error_type}_{experience.error_category}_{experience.node_type}"


# 싱글톤 인스턴스 (선택적)
_default_knowledge_loop: KnowledgeLoop | None = None


def get_default_knowledge_loop() -> KnowledgeLoop:
    """기본 KnowledgeLoop 인스턴스 반환"""
    global _default_knowledge_loop
    if _default_knowledge_loop is None:
        _default_knowledge_loop = KnowledgeLoop()
    return _default_knowledge_loop


def set_corpus_callback(callback: Callable[[KnowledgeEntry], asyncio.Future]):
    """Corpus 콜백 설정"""
    loop = get_default_knowledge_loop()
    loop._corpus_callback = callback
