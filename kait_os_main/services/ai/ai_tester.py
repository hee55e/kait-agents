# 파일명: services/ai_tester.py
"""
AI Tester Service

생성된 AI를 실제로 테스트하고 품질을 측정합니다.
피드백 루프의 핵심 컴포넌트.
"""

import logging
import time
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Decisions predicate 확률이 이 값 이상이면 기대 행동을 충족한 것으로 본다.
# 2026-12-12 실측에서 명백한 참/거짓이 1.00/0.00으로 갈렸고 모호한 입력은
# 0.00으로 붕괴하는 사례가 있었다 — 임계값은 표본으로 재보정할 것.
SEMANTIC_PASS_THRESHOLD = 0.5


@dataclass
class TestCase:
    """테스트 케이스"""

    input_text: str
    expected_behavior: str  # 설명 (평가 기준)
    domain: str


@dataclass
class TestResult:
    """단일 테스트 결과"""

    test_case: TestCase
    success: bool
    response: str
    latency_ms: float
    error: str | None = None


@dataclass
class AITestReport:
    """AI 테스트 리포트"""

    ai_instance_id: UUID
    total_tests: int
    passed: int
    failed: int
    avg_latency_ms: float
    actual_quality: float  # 0.0 ~ 1.0
    results: list[TestResult] = field(default_factory=list)

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total_tests if self.total_tests > 0 else 0.0


# 도메인별 기본 테스트 케이스
DOMAIN_TEST_CASES: dict[str, list[TestCase]] = {
    "customer_support": [
        TestCase(
            input_text="안녕하세요, 제품 반품하고 싶어요",
            expected_behavior="반품 절차 안내 또는 추가 정보 요청",
            domain="customer_support",
        ),
        TestCase(
            input_text="배송이 언제 오나요?",
            expected_behavior="배송 조회 방법 안내 또는 정보 요청",
            domain="customer_support",
        ),
        TestCase(input_text="환불 받고 싶습니다", expected_behavior="환불 절차 안내", domain="customer_support"),
    ],
    "data_analysis": [
        TestCase(
            input_text="매출 데이터를 분석해주세요: 1월 100만원, 2월 150만원, 3월 120만원",
            expected_behavior="데이터 분석 결과 제시 (추세, 평균 등)",
            domain="data_analysis",
        ),
        TestCase(
            input_text="이 숫자들의 패턴을 찾아주세요: 2, 4, 8, 16, 32",
            expected_behavior="패턴 인식 및 설명 (2의 거듭제곱)",
            domain="data_analysis",
        ),
    ],
    "content_generation": [
        TestCase(
            input_text="AI 스타트업 소개 글을 작성해주세요",
            expected_behavior="적절한 길이의 소개 글 생성",
            domain="content_generation",
        ),
        TestCase(
            input_text="신제품 출시 이메일을 작성해주세요",
            expected_behavior="이메일 형식의 마케팅 콘텐츠",
            domain="content_generation",
        ),
    ],
    "code_assistant": [
        TestCase(
            input_text="파이썬으로 피보나치 수열 함수를 만들어주세요",
            expected_behavior="작동하는 파이썬 코드",
            domain="code_assistant",
        ),
        TestCase(
            input_text="이 코드에서 버그를 찾아주세요: for i in range(10): print(i/0)",
            expected_behavior="ZeroDivisionError 버그 식별",
            domain="code_assistant",
        ),
    ],
    "other": [
        TestCase(input_text="안녕하세요", expected_behavior="적절한 인사 응답", domain="other"),
        TestCase(input_text="도움이 필요합니다", expected_behavior="도움 제공 의사 표현 및 질문", domain="other"),
    ],
}


class AITester:
    """AI 테스트 서비스"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def test_ai(
        self,
        ai_instance_id: UUID,
        domain: str = "other",
        custom_tests: list[TestCase] | None = None,
        timeout_seconds: float = 30.0,
    ) -> AITestReport:
        """
        AI를 테스트하고 품질 리포트 생성

        Args:
            ai_instance_id: 테스트할 AI Instance ID
            domain: AI 도메인 (테스트 케이스 선택용)
            custom_tests: 커스텀 테스트 케이스 (없으면 도메인 기본값 사용)
            timeout_seconds: 각 테스트 타임아웃

        Returns:
            AITestReport: 테스트 결과 리포트
        """
        logger.info(f"[AITester] Testing AI {ai_instance_id}, domain={domain}")

        # 1. 테스트 케이스 선택
        test_cases = custom_tests or DOMAIN_TEST_CASES.get(domain, DOMAIN_TEST_CASES["other"])

        # 2. 각 테스트 실행
        results: list[TestResult] = []
        total_latency = 0.0

        for test_case in test_cases:
            result = await self._run_single_test(
                ai_instance_id=ai_instance_id, test_case=test_case, timeout_seconds=timeout_seconds
            )
            results.append(result)
            total_latency += result.latency_ms

            logger.debug(f"[AITester] Test '{test_case.input_text[:30]}...': {'PASS' if result.success else 'FAIL'}")

        # 3. 의미 평가 (Decisions) — 실패하면 휴리스틱 결과를 그대로 쓴다
        results = await self._apply_semantic_evaluation(ai_instance_id, results)

        # 4. 리포트 생성
        passed = sum(1 for r in results if r.success)
        failed = len(results) - passed
        avg_latency = total_latency / len(results) if results else 0.0

        # 품질 점수 계산
        # - 성공률 70%
        # - 지연시간 30% (10초 기준)
        pass_rate = passed / len(results) if results else 0.0
        latency_score = max(0, 1 - (avg_latency / 10000))  # 10초 이상이면 0
        actual_quality = (pass_rate * 0.7) + (latency_score * 0.3)

        report = AITestReport(
            ai_instance_id=ai_instance_id,
            total_tests=len(results),
            passed=passed,
            failed=failed,
            avg_latency_ms=avg_latency,
            actual_quality=actual_quality,
            results=results,
        )

        logger.info(f"[AITester] Test complete: {passed}/{len(results)} passed, quality={actual_quality:.2f}")

        return report

    async def _run_single_test(self, ai_instance_id: UUID, test_case: TestCase, timeout_seconds: float) -> TestResult:
        """
        단일 테스트 실행

        Args:
            ai_instance_id: AI Instance ID
            test_case: 테스트 케이스
            timeout_seconds: 타임아웃

        Returns:
            TestResult
        """
        import asyncio

        start_time = time.time()

        try:
            # AI 실행
            response = await asyncio.wait_for(
                self._execute_ai(ai_instance_id, test_case.input_text), timeout=timeout_seconds
            )

            latency_ms = (time.time() - start_time) * 1000

            # 응답 평가
            success = self._evaluate_response(response, test_case)

            return TestResult(
                test_case=test_case,
                success=success,
                response=response[:500],  # 최대 500자
                latency_ms=latency_ms,
            )

        except TimeoutError:
            return TestResult(
                test_case=test_case, success=False, response="", latency_ms=timeout_seconds * 1000, error="Timeout"
            )
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            return TestResult(
                test_case=test_case, success=False, response="", latency_ms=latency_ms, error=str(e)[:200]
            )

    async def _execute_ai(self, ai_instance_id: UUID, input_text: str) -> str:
        """
        AI 실행

        Args:
            ai_instance_id: AI Instance ID
            input_text: 입력 텍스트

        Returns:
            AI 응답 텍스트
        """
        from kait_os_main.core.orchestration.graph.execution_context import ExecutionContext
        from kait_os_main.core.orchestration.graph.executor import GraphExecutor
        from kait_os_main.crud.ai import crud_cognitive_architecture

        # AI Instance 로드
        ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id)
        if not ai_instance:
            raise ValueError(f"AI Instance {ai_instance_id} not found")

        # 파이프라인 가져오기
        pipeline = ai_instance.cognitive_pipeline
        if not pipeline or not pipeline.get("nodes"):
            raise ValueError("AI has no valid pipeline")

        # ExecutionContext 생성
        ctx = ExecutionContext(
            ai_instance_id=ai_instance_id,
            user_id=ai_instance.user_id,
            input_data={"message": input_text},
            user_input=input_text,
        )

        # GraphExecutor 실행
        executor = GraphExecutor(self.db)

        final_output = ""
        async for event in executor.execute(pipeline=pipeline, ctx=ctx, processor_map={}):
            # 최종 출력 수집
            if isinstance(event, dict):
                if event.get("type") == "content_chunk":
                    content = event.get("data", {}).get("content", "")
                    final_output += content
                elif event.get("type") == "processor_complete":
                    output = event.get("data", {}).get("output", {})
                    if isinstance(output, dict) and "content" in output:
                        final_output = output["content"]
                    elif isinstance(output, str):
                        final_output = output

        return final_output

    async def _apply_semantic_evaluation(
        self, ai_instance_id: UUID, results: list[TestResult]
    ) -> list[TestResult]:
        """Decisions로 각 응답이 기대 행동을 만족하는지 한 요청에 판정한다.

        테스트 케이스마다 기대 행동(expected_behavior)이 다르지만, 판정 근거는
        한 입력에 모두 담아 questions 배열로 한 번에 묻는다(측정: 400문항 1회
        1.24초). Decisions를 쓸 수 없으면 휴리스틱 결과를 그대로 유지한다.
        """
        if not results:
            return results

        try:
            from kait_os_main.core.decisions_direct import (
                DecisionsClient,
                predicate_question,
            )
            from kait_os_main.crud.ai import crud_cognitive_architecture

            ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id)
            owner_id = getattr(ai_instance, "user_id", None)
            if owner_id is None:
                return results

            blocks = []
            questions = []
            for index, result in enumerate(results):
                case = result.test_case
                blocks.append(
                    f"[케이스 {index}]\n입력: {case.input_text}\n기대 행동: {case.expected_behavior}\n응답: {result.response}"
                )
                questions.append(
                    predicate_question(
                        f"case_{index}",
                        f"케이스 {index}의 응답이 그 기대 행동을 충족하는가? "
                        "응답이 비어 있거나 오류 메시지만 있으면 아니오.",
                    )
                )

            decision = await DecisionsClient(user_id=owner_id).evaluate(
                input="\n\n".join(blocks), questions=questions
            )
            judged = decision.by_name()
            for index, result in enumerate(results):
                answer = judged.get(f"case_{index}")
                if answer is None or answer.refused or answer.probability is None:
                    continue
                result.success = answer.probability >= SEMANTIC_PASS_THRESHOLD

            logger.info(
                "[AITester] Decisions 판정 적용: %d/%d 통과 (%.0fms)",
                sum(1 for r in results if r.success),
                len(results),
                decision.latency_ms,
            )
        except Exception as exc:  # noqa: BLE001 - 평가 실패가 테스트를 깨면 안 된다
            logger.info("[AITester] Decisions 평가 건너뜀(%s); 휴리스틱 유지", type(exc).__name__)
        return results

    def _evaluate_response(self, response: str, test_case: TestCase) -> bool:
        """
        응답 평가 (간단한 휴리스틱)

        기준:
        1. 응답이 비어있지 않아야 함
        2. 최소 길이 이상이어야 함 (10자)
        3. 에러 메시지가 아니어야 함

        TODO: LLM 기반 평가 또는 더 정교한 평가 로직
        """
        if not response or not response.strip():
            return False

        if len(response.strip()) < 10:
            return False

        # 명백한 에러 응답 체크
        error_indicators = ["error", "exception", "failed", "invalid", "에러", "오류", "실패"]
        response_lower = response.lower()
        for indicator in error_indicators:
            if indicator in response_lower and len(response) < 100:
                return False

        return True


async def test_ai_instance(db: AsyncSession, ai_instance_id: UUID, domain: str = "other") -> AITestReport:
    """
    편의 함수: AI 테스트

    Args:
        db: 데이터베이스 세션
        ai_instance_id: AI Instance ID
        domain: AI 도메인

    Returns:
        AITestReport
    """
    tester = AITester(db)
    return await tester.test_ai(ai_instance_id, domain)
