# 파일명: core/orchestration/graph/recovery/engine.py
"""
RecoveryEngine - 글로벌 에러 복구 엔진

에러 발생 시 패턴 매칭과 복구 전략을 조율하여 자동 복구를 시도합니다.
"""

import logging
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

from kait_os_main.core.config import config

from .inspectors import ContextInspector, MultimodalInspector
from .patterns import ErrorCategory, ErrorPattern, MatchResult, PatternMatcher
from .strategies import (
    FallbackStrategy,
    ModelFallbackStrategy,
    RateLimitStrategy,
    RecoveryContext,
    RecoveryStrategy,
    RetryStrategy,
    SkipStrategy,
    TransformStrategy,
)

logger = logging.getLogger(__name__)


class RecoveryAction(Enum):
    """복구 액션 타입"""

    RETRY = auto()  # 재시도
    FALLBACK = auto()  # 대체 값/노드 사용
    SKIP = auto()  # 노드 건너뛰기
    TRANSFORM = auto()  # 입력 변환 후 재시도
    WAIT = auto()  # 대기 후 재시도
    MODEL_SWITCH = auto()  # 모델 변경
    FAIL = auto()  # 실패 (복구 불가)
    CONTINUE = auto()  # 에러 무시하고 계속


@dataclass
class RecoveryResult:
    """복구 시도 결과"""

    success: bool
    action: RecoveryAction
    message: str
    output: Any | None = None
    modified_input: Any | None = None
    modified_config: dict[str, Any] | None = None
    should_continue: bool = True
    attempts: int = 0
    strategies_tried: list[str] = field(default_factory=list)
    error_category: ErrorCategory = ErrorCategory.UNKNOWN
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """딕셔너리 변환"""
        return {
            "success": self.success,
            "action": self.action.name,
            "message": self.message,
            "output": str(self.output)[:200] if self.output else None,
            "should_continue": self.should_continue,
            "attempts": self.attempts,
            "strategies_tried": self.strategies_tried,
            "error_category": self.error_category.name,
            "metadata": self.metadata,
        }


class RecoveryEngine:
    """
    글로벌 에러 복구 엔진

    그래프 실행 중 발생하는 에러를 자동으로 분류하고 복구를 시도합니다.

    주요 기능:
    1. 에러 패턴 매칭: 에러를 카테고리별로 분류
    2. 복구 전략 선택: 카테고리에 맞는 복구 전략 선택
    3. 자동 복구 시도: 우선순위 순으로 복구 전략 실행
    4. 복구 결과 보고: 복구 시도 결과 및 권장 액션 반환

    사용법:
        engine = RecoveryEngine()

        # 에러 발생 시
        result = await engine.try_recover(
            error=exception,
            node_id="node_1",
            node_data={"type": "llm_node", ...},
            execution_context=ctx,
        )

        if result.success:
            if result.action == RecoveryAction.RETRY:
                # 재시도
            elif result.action == RecoveryAction.FALLBACK:
                # 대체 값 사용: result.output
            elif result.action == RecoveryAction.SKIP:
                # 노드 건너뛰기
    """

    def __init__(
        self,
        custom_patterns: list[ErrorPattern] | None = None,
        custom_strategies: list[RecoveryStrategy] | None = None,
        max_recovery_attempts: int | None = None,
    ):
        """
        Args:
            custom_patterns: 추가 에러 패턴
            custom_strategies: 추가 복구 전략
            max_recovery_attempts: 최대 복구 시도 횟수 (None이면 config에서 로드)
        """
        self.pattern_matcher = PatternMatcher(custom_patterns)
        # config.py에서 임계치 로드 (failure_classifier threshold)
        self.max_recovery_attempts = max_recovery_attempts or config.RECOVERY_MAX_ATTEMPTS

        # 기본 복구 전략 등록 (config 기반 파라미터)
        self._strategies: list[RecoveryStrategy] = [
            RateLimitStrategy(
                initial_wait=config.RECOVERY_RATE_LIMIT_INITIAL_WAIT,
                max_wait=config.RECOVERY_RATE_LIMIT_MAX_WAIT,
            ),
            ModelFallbackStrategy(),  # 모델 폴백
            RetryStrategy(
                max_retries=self.max_recovery_attempts,
                base_delay=config.RECOVERY_RETRY_BASE_DELAY,
                max_delay=config.RECOVERY_RETRY_MAX_DELAY,
                exponential_base=config.RECOVERY_RETRY_EXPONENTIAL_BASE,
            ),
            TransformStrategy(),  # 입력 변환
            FallbackStrategy(),  # 폴백 값
            SkipStrategy(),  # 스킵
        ]

        # 커스텀 전략 추가
        if custom_strategies:
            self._strategies.extend(custom_strategies)

        # 우선순위로 정렬
        self._strategies.sort(key=lambda s: -s.priority)

        # 노드별 시도 횟수 추적 (실행 스코프 키 — 아래 _resolve_attempt_key 참조)
        self._attempt_counts: dict[str, int] = {}
        self._attempt_scopes: deque[str] = deque()

        # Context Inspectors (진단 도구)
        self._inspectors: list[ContextInspector] = [
            MultimodalInspector(),
        ]

        logger.info("[RecoveryEngine] Initialized with %d strategies", len(self._strategies))

    def add_strategy(self, strategy: RecoveryStrategy):
        """복구 전략 추가"""
        self._strategies.append(strategy)
        self._strategies.sort(key=lambda s: -s.priority)

    def add_pattern(self, pattern: ErrorPattern):
        """에러 패턴 추가"""
        self.pattern_matcher.add_pattern(pattern)

    _ATTEMPT_SCOPE_LIMIT = 128

    def _resolve_attempt_key(self, node_id: str, execution_context: Any | None) -> tuple[str, str | None]:
        """복구 예산을 실행 단위로 한정한다.

        이 엔진은 프로세스 전역 싱글턴이고 그래프는 실행마다 같은 node_id 를
        재사용한다. node_id 만으로 카운터를 쌓으면 이전 실행이 소진한 예산이
        다음 실행으로 새어, 첫 오류에서 곧바로 예산 초과로 죽는다.
        (2026-12-18 07:03:30Z 실행 bbb7c711: 첫 오류인데 'Max recovery
        attempts (3) reached' — 앞선 세 실행이 같은 node_id 로 이미 3회를 썼다.)
        """
        execution_id = str(getattr(execution_context, "execution_id", "") or "").strip()
        if not execution_id:
            return node_id, None
        return f"{execution_id}::{node_id}", execution_id

    def _remember_attempt_scope(self, execution_scope: str | None) -> None:
        if not execution_scope or execution_scope in self._attempt_scopes:
            return
        self._attempt_scopes.append(execution_scope)
        while len(self._attempt_scopes) > self._ATTEMPT_SCOPE_LIMIT:
            stale = self._attempt_scopes.popleft()
            prefix = f"{stale}::"
            for key in [k for k in self._attempt_counts if k.startswith(prefix)]:
                self._attempt_counts.pop(key, None)

    def reset_attempts(self, node_id: str | None = None):
        """시도 횟수 초기화"""
        if node_id:
            suffix = f"::{node_id}"
            for key in [k for k in self._attempt_counts if k == node_id or k.endswith(suffix)]:
                self._attempt_counts.pop(key, None)
        else:
            self._attempt_counts.clear()
            self._attempt_scopes.clear()

    def analyze_error(self, error: Exception) -> MatchResult:
        """에러 분석 (패턴 매칭)"""
        return self.pattern_matcher.match(error)

    async def try_recover(
        self,
        error: Exception,
        node_id: str,
        node_data: dict[str, Any],
        execution_context: Any | None = None,
        http_code: int | None = None,
    ) -> RecoveryResult:
        """
        에러 복구 시도

        Args:
            error: 발생한 예외
            node_id: 에러가 발생한 노드 ID
            node_data: 노드 데이터
            execution_context: 실행 컨텍스트 (ExecutionContext)
            http_code: HTTP 상태 코드 (있는 경우)

        Returns:
            RecoveryResult: 복구 결과
        """
        # 시도 횟수 증가 (실행 스코프)
        attempt_key, execution_scope = self._resolve_attempt_key(node_id, execution_context)
        self._remember_attempt_scope(execution_scope)
        attempt = self._attempt_counts.get(attempt_key, 0)
        self._attempt_counts[attempt_key] = attempt + 1

        # 최대 시도 횟수 초과 확인
        if attempt >= self.max_recovery_attempts:
            logger.warning(
                "[RecoveryEngine] Max recovery attempts (%d) reached for node '%s'", self.max_recovery_attempts, node_id
            )
            return RecoveryResult(
                success=False,
                action=RecoveryAction.FAIL,
                message=f"최대 복구 시도 횟수 ({self.max_recovery_attempts}) 초과",
                should_continue=False,
                attempts=attempt + 1,
                error_category=ErrorCategory.FATAL,
            )

        # 에러 분석
        match_result = self.pattern_matcher.match(error, http_code=http_code)

        error_category = match_result.category
        is_recoverable = match_result.metadata.get("recoverable", True)

        logger.info(
            "[RecoveryEngine] Analyzing error for node '%s': category=%s, recoverable=%s, attempt=%d",
            node_id,
            error_category.name,
            is_recoverable,
            attempt + 1,
        )

        # recoverable=False 는 패턴 매칭 여부와 무관하게 자동 복구를 시도하면 안 된다.
        # 특히 validation/auth/content-filter 계열에서 skip/fallback 로 흐르면
        # 실패가 completed 로 마감되고 원본 입력이 출력처럼 저장되는 오염 경로가 생긴다.
        if not is_recoverable:
            return RecoveryResult(
                success=False,
                action=RecoveryAction.FAIL,
                message=f"복구 불가능한 에러: {type(error).__name__}",
                should_continue=False,
                attempts=attempt + 1,
                error_category=error_category,
                metadata={
                    "error_type": type(error).__name__,
                    "matched_pattern": match_result.pattern.name if match_result.pattern else None,
                },
            )

        # Metadata 병합 (Flatten) & 진단 실행 (Diagnostics)
        context_metadata = {
            "match_result": match_result,
            "http_code": http_code,
        }
        if match_result.matched and match_result.metadata:
            context_metadata.update(match_result.metadata)

        # 4. Context Inspection (Deep Diagnostics)
        # 에러 발생 시점의 컨텍스트를 스캔하여 추가 진단 정보 수집
        diagnostic_issues = []
        # 임시 컨텍스트 객체 생성 (Inspector용)
        temp_ctx = type(
            "TempCtx", (), {"execution_context": execution_context, "node_data": node_data, "error": error}
        )()

        for inspector in self._inspectors:
            try:
                # 비동기 실행
                issues = await inspector.inspect(temp_ctx)
                if issues:
                    diagnostic_issues.extend([i.to_dict() for i in issues])
                    logger.info(f"[RecoveryEngine] Inspector '{inspector.name}' found {len(issues)} issues.")
            except Exception as e:
                logger.warning(f"[RecoveryEngine] Inspector '{inspector.name}' failed: {e}")

        if diagnostic_issues:
            context_metadata["diagnostics"] = diagnostic_issues

        # 복구 컨텍스트 생성
        recovery_ctx = RecoveryContext(
            error=error,
            error_category=error_category,
            node_id=node_id,
            node_data=node_data,
            attempt=attempt,
            max_attempts=self.max_recovery_attempts,
            execution_context=execution_context,
            metadata=context_metadata,
        )

        # 복구 전략 시도
        strategies_tried = []

        for strategy in self._strategies:
            if not strategy.can_handle(recovery_ctx):
                continue

            strategies_tried.append(strategy.name)

            try:
                logger.info("[RecoveryEngine] Trying strategy '%s' for node '%s'", strategy.name, node_id)

                result = await strategy.execute(recovery_ctx)

                if result.success:
                    action = self._map_action(result.action_taken)

                    logger.info("[RecoveryEngine] Strategy '%s' succeeded: action=%s", strategy.name, action.name)

                    # 전략 실행 결과 메타데이터와 컨텍스트 메타데이터 병합
                    final_metadata = {}
                    if recovery_ctx.metadata:
                        final_metadata.update(recovery_ctx.metadata)
                    if result.metadata:
                        final_metadata.update(result.metadata)

                    return RecoveryResult(
                        success=True,
                        action=action,
                        message=result.message or f"복구 성공: {strategy.name}",
                        output=result.output,
                        modified_input=result.modified_input,
                        modified_config=result.modified_config,
                        should_continue=result.should_continue,
                        attempts=attempt + 1,
                        strategies_tried=strategies_tried,
                        error_category=error_category,
                        metadata=final_metadata,
                    )

            except Exception as e:
                logger.warning("[RecoveryEngine] Strategy '%s' raised exception: %s", strategy.name, e)
                continue

        # 전략 소진. "시도했지만 다 실패"와 "애초에 받아준 전략이 없음"은 원인이
        # 다르므로 같은 문구로 보고하지 않는다. 후자는 카테고리에 해당하는 전략이
        # 등록되지 않았다는 뜻이고, 로그가 이를 실패로 뭉개면 복구 계층이 동작한
        # 것처럼 읽혀서 빈 방어선이 그대로 방치된다.
        if strategies_tried:
            logger.warning(
                "[RecoveryEngine] All recovery strategies failed for node '%s'. Tried: %s", node_id, strategies_tried
            )
            message = "모든 복구 전략 실패"
        else:
            logger.warning(
                "[RecoveryEngine] No recovery strategy accepted node '%s' (category=%s); none was tried.",
                node_id,
                error_category.name,
            )
            message = f"카테고리 {error_category.name}를 처리할 복구 전략 없음"

        return RecoveryResult(
            success=False,
            action=RecoveryAction.FAIL,
            message=message,
            should_continue=False,
            attempts=attempt + 1,
            strategies_tried=strategies_tried,
            error_category=error_category,
        )

    def _map_action(self, action_taken: str) -> RecoveryAction:
        """전략 액션을 RecoveryAction으로 매핑"""
        mapping = {
            "retry": RecoveryAction.RETRY,
            "fallback_value": RecoveryAction.FALLBACK,
            "fallback_config": RecoveryAction.RETRY,
            "fallback_node": RecoveryAction.FALLBACK,
            "skip": RecoveryAction.SKIP,
            "truncate": RecoveryAction.TRANSFORM,
            "transform": RecoveryAction.TRANSFORM,
            "rate_limit_wait": RecoveryAction.WAIT,
            "model_fallback": RecoveryAction.MODEL_SWITCH,
        }
        return mapping.get(action_taken, RecoveryAction.CONTINUE)

    def get_suggested_actions(self, error: Exception) -> list[str]:
        """에러에 대한 권장 액션 목록"""
        return self.pattern_matcher.get_recovery_actions(error)

    def is_recoverable(self, error: Exception) -> bool:
        """에러가 복구 가능한지 판단"""
        return self.pattern_matcher.is_recoverable(error)


# 싱글톤 인스턴스 (선택적 사용)
_default_engine: RecoveryEngine | None = None


def get_default_engine() -> RecoveryEngine:
    """기본 복구 엔진 반환"""
    global _default_engine
    if _default_engine is None:
        _default_engine = RecoveryEngine()
    return _default_engine


def reset_default_engine():
    """기본 복구 엔진 초기화"""
    global _default_engine
    _default_engine = None
