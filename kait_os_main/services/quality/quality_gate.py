# 파일명: services/quality_gate.py
"""
Quality Gate Service

Phase 5: Self-Modification
수정 승인/거부 결정 로직
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.modification import GraphModification, ModificationPolicy
from kait_os_main.services.execution.sandbox_executor import SandboxRecommendation, SandboxResult

logger = logging.getLogger(__name__)


class ApprovalMethod(Enum):
    """승인 방식"""

    AUTO = "auto"  # 자동 승인
    MANUAL = "manual"  # 수동 승인
    HITL = "hitl"  # Human-In-The-Loop


class DecisionReason(Enum):
    """결정 이유"""

    # 승인 사유
    QUALITY_IMPROVED = "quality_improved"
    QUALITY_MAINTAINED = "quality_maintained"
    ALL_TESTS_PASSED = "all_tests_passed"
    USER_APPROVED = "user_approved"

    # 거부 사유
    VALIDATION_FAILED = "validation_failed"
    TESTS_FAILED = "tests_failed"
    QUALITY_DEGRADED = "quality_degraded"
    POLICY_VIOLATION = "policy_violation"
    USER_REJECTED = "user_rejected"
    RATE_LIMIT_EXCEEDED = "rate_limit_exceeded"
    DANGEROUS_MODIFICATION = "dangerous_modification"

    # 대기 사유
    REQUIRES_HUMAN_APPROVAL = "requires_human_approval"
    QUALITY_UNCERTAIN = "quality_uncertain"


@dataclass
class GateDecision:
    """게이트 결정"""

    approved: bool | None  # True=승인, False=거부, None=대기
    reason: DecisionReason
    method: ApprovalMethod
    details: dict[str, Any] = field(default_factory=dict)
    prompt: str | None = None  # HITL 요청 시 사용자에게 보여줄 프롬프트

    @property
    def is_pending(self) -> bool:
        return self.approved is None

    def to_dict(self) -> dict:
        return {
            "approved": self.approved,
            "reason": self.reason.value,
            "method": self.method.value,
            "details": self.details,
            "prompt": self.prompt,
        }


@dataclass
class PolicyConfig:
    """정책 설정"""

    auto_approve_on_improvement: bool = True
    auto_approve_on_maintain: bool = True
    quality_threshold: float = 0.1  # 품질 하락 임계값
    allowed_modification_types: list = field(default_factory=list)
    max_modifications_per_day: int = 10
    require_sandbox_test: bool = True
    auto_rollback_enabled: bool = True
    auto_rollback_threshold: float = 0.15

    @classmethod
    def from_db(cls, policy: ModificationPolicy | None) -> "PolicyConfig":
        """DB 정책에서 생성"""
        if not policy:
            return cls()

        return cls(
            auto_approve_on_improvement=policy.auto_approve_on_improvement,
            auto_approve_on_maintain=policy.auto_approve_on_maintain,
            quality_threshold=policy.quality_threshold,
            allowed_modification_types=policy.allowed_modification_types or [],
            max_modifications_per_day=int(policy.max_modifications_per_day),
            require_sandbox_test=policy.require_sandbox_test,
            auto_rollback_enabled=policy.auto_rollback_enabled,
            auto_rollback_threshold=policy.auto_rollback_threshold,
        )


class QualityGate:
    """
    수정 승인/거부 결정

    정책:
    - auto: 샌드박스 테스트 통과 + 품질 유지/향상 시 자동 승인
    - manual: 항상 인간 승인 필요
    - hitl: 특정 조건에서만 인간 승인
    """

    # 위험한 수정 타입 (항상 HITL 필요)
    DANGEROUS_MODIFICATIONS = {"remove_entry_node", "update_entry_node", "remove_all_nodes", "clear_pipeline"}

    def __init__(self, db: AsyncSession):
        self.db = db

    async def evaluate(
        self,
        modification: GraphModification,
        sandbox_result: SandboxResult,
        policy_override: ApprovalMethod | None = None,
    ) -> GateDecision:
        """
        수정 승인 여부 결정

        Args:
            modification: GraphModification 레코드
            sandbox_result: SandboxExecutor 테스트 결과
            policy_override: 정책 재정의 (optional)

        Returns:
            GateDecision
        """
        # 1. 정책 로드
        policy = await self._get_policy(modification.ai_instance_id)

        # 2. 정책 재정의 처리
        if policy_override:
            if policy_override == ApprovalMethod.MANUAL:
                return GateDecision(
                    approved=None,
                    reason=DecisionReason.REQUIRES_HUMAN_APPROVAL,
                    method=ApprovalMethod.MANUAL,
                    prompt=self._generate_approval_prompt(modification, sandbox_result),
                )

        # 3. 위험한 수정 검사
        if modification.modification_type in self.DANGEROUS_MODIFICATIONS:
            return GateDecision(
                approved=None,
                reason=DecisionReason.DANGEROUS_MODIFICATION,
                method=ApprovalMethod.HITL,
                prompt=self._generate_danger_prompt(modification),
                details={"modification_type": modification.modification_type},
            )

        # 4. 허용된 수정 타입 검사
        if policy.allowed_modification_types:
            if modification.modification_type not in policy.allowed_modification_types:
                return GateDecision(
                    approved=False,
                    reason=DecisionReason.POLICY_VIOLATION,
                    method=ApprovalMethod.AUTO,
                    details={
                        "modification_type": modification.modification_type,
                        "allowed_types": policy.allowed_modification_types,
                    },
                )

        # 5. 일일 수정 횟수 검사
        daily_count = await self._get_daily_modification_count(modification.ai_instance_id)
        if daily_count >= policy.max_modifications_per_day:
            return GateDecision(
                approved=False,
                reason=DecisionReason.RATE_LIMIT_EXCEEDED,
                method=ApprovalMethod.AUTO,
                details={"daily_count": daily_count, "limit": policy.max_modifications_per_day},
            )

        # 6. 샌드박스 결과 검사
        if not sandbox_result.success:
            return GateDecision(
                approved=False,
                reason=DecisionReason.VALIDATION_FAILED,
                method=ApprovalMethod.AUTO,
                details={"sandbox_reason": sandbox_result.reason},
            )

        # 7. 테스트 결과 검사
        if sandbox_result.test_results:
            if not sandbox_result.test_results.all_passed:
                if sandbox_result.test_results.success_rate < 0.5:
                    return GateDecision(
                        approved=False,
                        reason=DecisionReason.TESTS_FAILED,
                        method=ApprovalMethod.AUTO,
                        details=sandbox_result.test_results.to_dict(),
                    )
                else:
                    # 일부 테스트 실패 시 HITL
                    return GateDecision(
                        approved=None,
                        reason=DecisionReason.REQUIRES_HUMAN_APPROVAL,
                        method=ApprovalMethod.HITL,
                        prompt=self._generate_test_failure_prompt(modification, sandbox_result),
                        details=sandbox_result.test_results.to_dict(),
                    )

        # 8. 품질 비교 검사
        quality = sandbox_result.quality_comparison
        if quality:
            # 품질 향상
            if quality.improved:
                if policy.auto_approve_on_improvement:
                    return GateDecision(
                        approved=True,
                        reason=DecisionReason.QUALITY_IMPROVED,
                        method=ApprovalMethod.AUTO,
                        details={
                            "quality_before": quality.before,
                            "quality_after": quality.after,
                            "change_percent": quality.change_percent,
                        },
                    )

            # 품질 유지
            if quality.maintained:
                if policy.auto_approve_on_maintain:
                    return GateDecision(
                        approved=True,
                        reason=DecisionReason.QUALITY_MAINTAINED,
                        method=ApprovalMethod.AUTO,
                        details={
                            "quality_before": quality.before,
                            "quality_after": quality.after,
                            "change_percent": quality.change_percent,
                        },
                    )

            # 심각한 품질 하락
            if quality.degradation_significant:
                return GateDecision(
                    approved=False,
                    reason=DecisionReason.QUALITY_DEGRADED,
                    method=ApprovalMethod.AUTO,
                    details={
                        "quality_before": quality.before,
                        "quality_after": quality.after,
                        "change_percent": quality.change_percent,
                        "threshold": policy.quality_threshold,
                    },
                )

            # 경미한 품질 하락 → HITL
            if quality.degraded:
                return GateDecision(
                    approved=None,
                    reason=DecisionReason.QUALITY_UNCERTAIN,
                    method=ApprovalMethod.HITL,
                    prompt=self._generate_quality_prompt(modification, sandbox_result),
                    details={
                        "quality_before": quality.before,
                        "quality_after": quality.after,
                        "change_percent": quality.change_percent,
                    },
                )

        # 9. 샌드박스 권고사항 기반 결정
        recommendation = sandbox_result.recommendation
        if recommendation == SandboxRecommendation.APPROVE:
            return GateDecision(approved=True, reason=DecisionReason.ALL_TESTS_PASSED, method=ApprovalMethod.AUTO)
        elif recommendation == SandboxRecommendation.REJECT:
            return GateDecision(approved=False, reason=DecisionReason.VALIDATION_FAILED, method=ApprovalMethod.AUTO)
        elif recommendation == SandboxRecommendation.REVIEW:
            return GateDecision(
                approved=None,
                reason=DecisionReason.REQUIRES_HUMAN_APPROVAL,
                method=ApprovalMethod.HITL,
                prompt=self._generate_approval_prompt(modification, sandbox_result),
            )

        # 10. 기본: HITL
        return GateDecision(
            approved=None,
            reason=DecisionReason.REQUIRES_HUMAN_APPROVAL,
            method=ApprovalMethod.MANUAL,
            prompt=self._generate_approval_prompt(modification, sandbox_result),
        )

    async def handle_user_decision(
        self, modification_id: UUID, approved: bool, user_id: UUID, note: str | None = None
    ) -> GateDecision:
        """
        사용자 결정 처리

        Args:
            modification_id: 수정 ID
            approved: 사용자 승인 여부
            user_id: 사용자 ID
            note: 사용자 메모

        Returns:
            GateDecision
        """
        if approved:
            return GateDecision(
                approved=True,
                reason=DecisionReason.USER_APPROVED,
                method=ApprovalMethod.HITL,
                details={"user_id": str(user_id), "note": note},
            )
        else:
            return GateDecision(
                approved=False,
                reason=DecisionReason.USER_REJECTED,
                method=ApprovalMethod.HITL,
                details={"user_id": str(user_id), "note": note},
            )

    async def _get_policy(self, ai_instance_id: UUID) -> PolicyConfig:
        """AI Instance의 수정 정책 로드"""
        from sqlalchemy.future import select

        try:
            result = await self.db.execute(
                select(ModificationPolicy).where(ModificationPolicy.ai_instance_id == ai_instance_id)
            )
            policy = result.scalar_one_or_none()
            return PolicyConfig.from_db(policy)
        except Exception as e:
            logger.warning(f"[QualityGate] Policy load failed: {e}")
            return PolicyConfig()

    async def _get_daily_modification_count(self, ai_instance_id: UUID) -> int:
        """오늘 수정 횟수 조회"""
        from datetime import datetime

        from sqlalchemy import func
        from sqlalchemy.future import select

        try:
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)

            result = await self.db.execute(
                select(func.count(GraphModification.modification_id)).where(
                    GraphModification.ai_instance_id == ai_instance_id, GraphModification.created_at >= today_start
                )
            )
            return result.scalar() or 0
        except Exception as e:
            logger.warning(f"[QualityGate] Count query failed: {e}")
            return 0

    def _generate_approval_prompt(self, modification: GraphModification, sandbox_result: SandboxResult) -> str:
        """HITL 승인 요청 프롬프트 생성"""
        quality_info = ""
        if sandbox_result.quality_comparison:
            q = sandbox_result.quality_comparison
            quality_info = f"""
품질 변화:
- 수정 전: {q.before:.2f}
- 수정 후: {q.after:.2f}
- 변화: {q.change_percent:+.1f}%
"""

        test_info = ""
        if sandbox_result.test_results:
            t = sandbox_result.test_results
            test_info = f"""
테스트 결과:
- 전체: {t.total}개
- 통과: {t.passed}개
- 실패: {t.failed}개
"""

        return f"""## 수정 승인 요청

### 수정 내용
- 타입: {modification.modification_type}
- 이유: {modification.reason}
- 제안자: {modification.suggested_by}

### 샌드박스 테스트 결과
- 성공: {sandbox_result.success}
- 권고: {sandbox_result.recommendation.value}
{quality_info}
{test_info}
### 결정
이 수정을 승인하시겠습니까?
"""

    def _generate_danger_prompt(self, modification: GraphModification) -> str:
        """위험 수정 경고 프롬프트"""
        return f"""## ⚠️ 위험한 수정 감지

### 경고
이 수정은 시스템에 중대한 영향을 미칠 수 있습니다.

### 수정 내용
- 타입: {modification.modification_type}
- 이유: {modification.reason}

### 주의사항
- entry_node 변경은 전체 파이프라인 실행에 영향을 미칩니다.
- 신중하게 검토 후 결정해 주세요.

### 결정
정말로 이 수정을 승인하시겠습니까?
"""

    def _generate_test_failure_prompt(self, modification: GraphModification, sandbox_result: SandboxResult) -> str:
        """테스트 실패 프롬프트"""
        test_info = ""
        if sandbox_result.test_results:
            t = sandbox_result.test_results
            test_info = f"""
### 테스트 결과
- 성공률: {t.success_rate:.1%}
- 통과: {t.passed}/{t.total}

### 실패 상세
"""
            for err in t.error_details[:3]:  # 최대 3개만
                test_info += f"- {err.get('name', 'Unknown')}: {err.get('error', '')}\n"

        return f"""## 일부 테스트 실패

### 수정 내용
- 타입: {modification.modification_type}
- 이유: {modification.reason}
{test_info}
### 결정
일부 테스트가 실패했습니다. 수정을 승인하시겠습니까?
"""

    def _generate_quality_prompt(self, modification: GraphModification, sandbox_result: SandboxResult) -> str:
        """품질 변화 프롬프트"""
        q = sandbox_result.quality_comparison
        return f"""## 품질 변화 감지

### 수정 내용
- 타입: {modification.modification_type}
- 이유: {modification.reason}

### 품질 변화
- 수정 전: {q.before:.2f}
- 수정 후: {q.after:.2f}
- 변화: {q.change_percent:+.1f}%

### 분석
품질이 약간 하락했지만 임계값 이내입니다.
이 수정이 장기적으로 도움이 될 수 있습니다.

### 결정
이 수정을 승인하시겠습니까?
"""
