"""
Failure Classifier - 구조적 실패 vs 일시적 실패 분류

실행 실패 패턴을 분석하여 재시도 가능 여부를 판단합니다.
- 구조적 실패: 그래프/노드 자체의 문제 (재시도 무의미)
- 일시적 실패: 네트워크, API, 일시적 오류 (재시도 가치 있음)
"""

from collections import Counter
from enum import Enum
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class FailureType(str, Enum):
    """실패 유형"""

    STRUCTURAL = "structural"  # 그래프/노드 구조 문제 (수정 필요)
    TRANSIENT = "transient"  # 일시적 문제 (재시도로 해결 가능)
    UNKNOWN = "unknown"  # 판단 불가


class FailureClassifier:
    """
    구조적 실패 vs 일시적 실패 분류

    - 구조적 실패: 그래프/노드 자체의 문제
    - 일시적 실패: 네트워크, API, 일시적 오류
    """

    # 일시적 에러 (재시도 가치 있음)
    TRANSIENT_ERROR_PATTERNS = {
        "timeout",
        "network_error",
        "network",
        "rate_limit",
        "rate limit",
        "api_unavailable",
        "connection_refused",
        "connection refused",
        "connection error",
        "502",
        "503",
        "504",
        "gateway timeout",
        "service unavailable",
        "temporarily unavailable",
        "overloaded",
        "too many requests",
        "retry",
        "ECONNRESET",
        "ETIMEDOUT",
    }

    # 구조적 에러 (수정 필요)
    STRUCTURAL_ERROR_PATTERNS = {
        "validation_error",
        "validation error",
        "schema_error",
        "schema error",
        "infinite_loop",
        "infinite loop",
        "missing_node",
        "missing node",
        "invalid_edge",
        "invalid edge",
        "tool_not_found",
        "tool not found",
        "node not found",
        "processor not found",
        "invalid configuration",
        "config error",
        "type error",
        "key error",
        "attribute error",
        "permission denied",
        "unauthorized",
        "forbidden",
        "invalid json",
        "parse error",
        "syntax error",
    }

    def __init__(self, db: AsyncSession):
        self.db = db

    async def classify(self, ai_instance_id: UUID, min_failures: int = 3) -> FailureType:
        """
        최근 실패 패턴을 분석하여 실패 유형 판단

        Args:
            ai_instance_id: AI Instance ID
            min_failures: 판단에 필요한 최소 실패 수

        Returns:
            FailureType (STRUCTURAL, TRANSIENT, UNKNOWN)
        """
        from kait_os_main.db_models.execution_state import ExecutionState

        # 최근 실패 조회
        result = await self.db.execute(
            select(ExecutionState)
            .where(ExecutionState.ai_instance_id == ai_instance_id, ExecutionState.status == "failed")
            .order_by(ExecutionState.created_at.desc())
            .limit(10)
        )
        failed_runs = result.scalars().all()

        if len(failed_runs) < min_failures:
            return FailureType.UNKNOWN  # 데이터 부족

        # 에러 타입 수집
        error_types = []
        for run in failed_runs:
            error_type = self._extract_error_type(run.error_info, run.error_traceback)
            if error_type:
                error_types.append(error_type)

        if not error_types:
            return FailureType.UNKNOWN

        # 가장 빈번한 에러 패턴 분석
        error_counts = Counter(error_types)
        most_common = error_counts.most_common(1)[0]
        dominant_type, count = most_common

        # 과반수 이상이 같은 타입이면 해당 타입으로 분류
        if count >= len(error_types) * 0.5:
            return dominant_type

        # 구조적 에러가 더 많으면 구조적 문제
        structural_count = sum(1 for t in error_types if t == FailureType.STRUCTURAL)
        transient_count = sum(1 for t in error_types if t == FailureType.TRANSIENT)

        if structural_count > transient_count:
            return FailureType.STRUCTURAL
        elif transient_count > structural_count:
            return FailureType.TRANSIENT
        else:
            return FailureType.UNKNOWN

    def _extract_error_type(self, error_info: dict | None, error_traceback: str | None) -> FailureType | None:
        """
        에러 정보에서 실패 유형 추출

        Args:
            error_info: JSONB 에러 정보
            error_traceback: 스택 트레이스

        Returns:
            FailureType 또는 None
        """
        # error_info에서 타입 추출
        if error_info:
            error_type = error_info.get("type", "")
            error_message = error_info.get("message", "")
            combined = f"{error_type} {error_message}".lower()

            # 패턴 매칭
            for pattern in self.STRUCTURAL_ERROR_PATTERNS:
                if pattern in combined:
                    return FailureType.STRUCTURAL

            for pattern in self.TRANSIENT_ERROR_PATTERNS:
                if pattern in combined:
                    return FailureType.TRANSIENT

        # error_traceback에서 추가 분석
        if error_traceback:
            traceback_lower = error_traceback.lower()

            for pattern in self.STRUCTURAL_ERROR_PATTERNS:
                if pattern in traceback_lower:
                    return FailureType.STRUCTURAL

            for pattern in self.TRANSIENT_ERROR_PATTERNS:
                if pattern in traceback_lower:
                    return FailureType.TRANSIENT

        return None

    def classify_single_error(self, error_info: dict | None, error_traceback: str | None = None) -> FailureType:
        """
        단일 에러를 즉시 분류 (DB 조회 없음)

        Args:
            error_info: 에러 정보 딕셔너리
            error_traceback: 스택 트레이스

        Returns:
            FailureType
        """
        result = self._extract_error_type(error_info, error_traceback)
        return result if result else FailureType.UNKNOWN

    async def get_failure_summary(self, ai_instance_id: UUID, limit: int = 20) -> dict:
        """
        실패 요약 정보 반환

        Args:
            ai_instance_id: AI Instance ID
            limit: 분석할 실패 수

        Returns:
            실패 요약 딕셔너리
        """
        from kait_os_main.db_models.execution_state import ExecutionState

        result = await self.db.execute(
            select(ExecutionState)
            .where(ExecutionState.ai_instance_id == ai_instance_id, ExecutionState.status == "failed")
            .order_by(ExecutionState.created_at.desc())
            .limit(limit)
        )
        failed_runs = result.scalars().all()

        if not failed_runs:
            return {
                "total_failures": 0,
                "structural_count": 0,
                "transient_count": 0,
                "unknown_count": 0,
                "dominant_type": None,
                "common_errors": [],
            }

        # 분류 수행
        classifications = []
        error_messages = []
        for run in failed_runs:
            failure_type = self._extract_error_type(run.error_info, run.error_traceback)
            classifications.append(failure_type or FailureType.UNKNOWN)

            if run.error_info:
                msg = run.error_info.get("message", run.error_info.get("type", "Unknown"))
                error_messages.append(msg[:100] if msg else "Unknown")

        # 통계
        structural_count = sum(1 for c in classifications if c == FailureType.STRUCTURAL)
        transient_count = sum(1 for c in classifications if c == FailureType.TRANSIENT)
        unknown_count = sum(1 for c in classifications if c == FailureType.UNKNOWN)

        # 지배적 타입 결정
        if structural_count > transient_count and structural_count > unknown_count:
            dominant = FailureType.STRUCTURAL
        elif transient_count > structural_count and transient_count > unknown_count:
            dominant = FailureType.TRANSIENT
        else:
            dominant = FailureType.UNKNOWN

        # 빈번한 에러 메시지
        error_counts = Counter(error_messages)
        common_errors = [{"message": msg, "count": cnt} for msg, cnt in error_counts.most_common(5)]

        return {
            "total_failures": len(failed_runs),
            "structural_count": structural_count,
            "transient_count": transient_count,
            "unknown_count": unknown_count,
            "dominant_type": dominant.value,
            "common_errors": common_errors,
        }
