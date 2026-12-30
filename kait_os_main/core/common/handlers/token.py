"""
Token Handler - 토큰 카운팅 및 메트릭 처리
"""

import logging
from typing import Any

from kait_os_main.core.runtime.service_ports import get_token_counter

logger = logging.getLogger(__name__)


class TokenHandler:
    """토큰 카운팅 및 메트릭 처리 핸들러"""

    def __init__(self):
        self.token_counter = get_token_counter()

    def calculate_token_metrics(
        self, processor_name: str, model_name: str, messages: list[Any], execution_logs: list[dict]
    ) -> dict[str, Any] | None:
        """
        토큰 메트릭 계산

        Args:
            processor_name: 프로세서 이름
            model_name: 모델 이름
            messages: 메시지 리스트
            execution_logs: 실행 로그

        Returns:
            토큰 메트릭 딕셔너리 또는 None
        """
        if not self.token_counter:
            return None

        try:
            token_metrics = self.token_counter.create_token_metrics(
                processor_name=processor_name, model_name=model_name, messages=messages, execution_logs=execution_logs
            )

            # 로깅
            logger.info(
                f"[TokenHandler] Token usage for {processor_name}: "
                f"{token_metrics['used_tokens']}/{token_metrics['context_limit']} "
                f"({token_metrics['usage_ratio']:.1%})"
            )

            return token_metrics

        except Exception as e:
            logger.warning(f"[TokenHandler] Failed to calculate token metrics: {e}")
            return None

    def log_token_usage_before_llm(
        self, processor_name: str, model_name: str, messages: list[Any], execution_logs: list[dict]
    ) -> dict[str, Any] | None:
        """
        LLM 호출 전 토큰 사용량 로깅

        Args:
            processor_name: 프로세서 이름
            model_name: 모델 이름
            messages: 메시지 리스트
            execution_logs: 실행 로그

        Returns:
            토큰 메트릭 딕셔너리 또는 None
        """
        if not self.token_counter:
            return None

        token_metrics = self.calculate_token_metrics(
            processor_name=processor_name, model_name=model_name, messages=messages, execution_logs=execution_logs
        )

        if token_metrics:
            logger.info(
                f"[TokenHandler] Pre-LLM token usage: "
                f"{token_metrics['used_tokens']}/{token_metrics['context_limit']} "
                f"({token_metrics['usage_ratio']:.1%})"
            )

        return token_metrics

    def log_token_usage_after_response(
        self, processor_name: str, model_name: str, messages: list[Any], execution_logs: list[dict], ai_text: Any = None
    ) -> dict[str, Any] | None:
        """
        AI 응답 후 토큰 사용량 로깅

        Args:
            processor_name: 프로세서 이름
            model_name: 모델 이름
            messages: 메시지 리스트
            execution_logs: 실행 로그
            ai_text: AI 응답 텍스트

        Returns:
            업데이트된 토큰 메트릭 딕셔너리 또는 None
        """
        if not self.token_counter or not ai_text:
            return None

        updated_metrics = self.calculate_token_metrics(
            processor_name=processor_name, model_name=model_name, messages=messages, execution_logs=execution_logs
        )

        if updated_metrics:
            logger.debug(
                f"[TokenHandler] Post-response token usage: "
                f"{updated_metrics['used_tokens']}/{updated_metrics['context_limit']} "
                f"({updated_metrics['usage_ratio']:.1%})"
            )

        return updated_metrics

    def check_token_limit_exceeded(self, token_metrics: dict[str, Any], threshold: float = 0.9) -> bool:
        """
        토큰 한계 초과 여부 체크

        Args:
            token_metrics: 토큰 메트릭
            threshold: 경고 임계값 (기본 90%)

        Returns:
            한계 초과 여부
        """
        if not token_metrics:
            return False

        usage_ratio = token_metrics.get("usage_ratio", 0)
        if usage_ratio >= threshold:
            logger.warning(
                f"[TokenHandler] Token usage approaching limit: "
                f"{token_metrics['used_tokens']}/{token_metrics['context_limit']} "
                f"({usage_ratio:.1%})"
            )
            return True

        return False

    def get_remaining_tokens(self, token_metrics: dict[str, Any]) -> int:
        """
        남은 토큰 수 계산

        Args:
            token_metrics: 토큰 메트릭

        Returns:
            남은 토큰 수
        """
        if not token_metrics:
            return 0

        context_limit = token_metrics.get("context_limit", 0)
        used_tokens = token_metrics.get("used_tokens", 0)
        return max(0, context_limit - used_tokens)

    def format_token_info(self, token_metrics: dict[str, Any]) -> str:
        """
        토큰 정보를 포맷팅된 문자열로 반환

        Args:
            token_metrics: 토큰 메트릭

        Returns:
            포맷팅된 토큰 정보 문자열
        """
        if not token_metrics:
            return "Token metrics unavailable"

        return (
            f"Tokens: {token_metrics['used_tokens']}/{token_metrics['context_limit']} "
            f"({token_metrics['usage_ratio']:.1%}) | "
            f"Remaining: {self.get_remaining_tokens(token_metrics)}"
        )

    def should_optimize_context(self, token_metrics: dict[str, Any], optimization_threshold: float = 0.8) -> bool:
        """
        컨텍스트 최적화가 필요한지 판단

        Args:
            token_metrics: 토큰 메트릭
            optimization_threshold: 최적화 시작 임계값 (기본 80%)

        Returns:
            최적화 필요 여부
        """
        if not token_metrics:
            return False

        usage_ratio = token_metrics.get("usage_ratio", 0)
        if usage_ratio >= optimization_threshold:
            logger.info(f"[TokenHandler] Context optimization recommended: Usage at {usage_ratio:.1%}")
            return True

        return False

    def estimate_tokens_for_content(self, content: Any, model_name: str = "gpt-4") -> int:
        """
        컨텐츠의 예상 토큰 수 계산

        Args:
            content: 컨텐츠 (텍스트 또는 멀티모달)
            model_name: 모델 이름

        Returns:
            예상 토큰 수
        """
        if not self.token_counter or not content:
            return 0

        try:
            # TokenCounter의 estimate 메서드 사용 (있다면)
            if hasattr(self.token_counter, "estimate_tokens"):
                return self.token_counter.estimate_tokens(content, model_name)

            # 간단한 추정 (대략 4글자당 1토큰)
            if isinstance(content, str):
                return len(content) // 4
            elif isinstance(content, list):
                # 멀티모달 컨텐츠
                total_tokens = 0
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        total_tokens += len(part.get("text", "")) // 4
                    elif isinstance(part, dict) and part.get("type") == "image":
                        # 이미지는 대략 765 토큰 (OpenAI 기준)
                        total_tokens += 765
                return total_tokens

            return 0

        except Exception as e:
            logger.debug(f"[TokenHandler] Failed to estimate tokens: {e}")
            return 0
