"""
Quality Scorer - 품질 점수 계산

메트릭을 기반으로 AI Instance/ProcessorUnit의 품질 점수를 계산합니다.
"""

from .metrics_collector import GraphMetrics


class QualityScorer:
    """
    품질 점수 계산기

    점수 공식:
    - 성공률이 가장 중요 (50%)
    - 에러율은 페널티 (20%)
    - 지연시간은 페널티 (20%)
    - 실행 횟수 보너스 (10%)
    """

    # 가중치
    WEIGHT_SUCCESS_RATE = 0.5
    WEIGHT_ERROR_RATE = 0.2
    WEIGHT_LATENCY = 0.2
    WEIGHT_USAGE = 0.1

    # 지연시간 기준 (10초 이상이면 최대 페널티)
    MAX_LATENCY_MS = 10000

    # 최소 실행 횟수 (신뢰할 수 있는 점수를 위해)
    MIN_RUNS_FOR_CONFIDENCE = 5

    def calculate_score(self, metrics: GraphMetrics) -> float:
        """
        품질 점수 계산

        Args:
            metrics: GraphMetrics 객체

        Returns:
            0.0 ~ 1.0 사이의 품질 점수
        """
        if metrics.run_count == 0:
            return 0.5  # 실행 기록 없으면 중립

        # 지연시간 정규화 (0~1, 10초 기준)
        normalized_latency = min(metrics.avg_latency_ms / self.MAX_LATENCY_MS, 1.0)

        # 사용량 보너스 (최대 실행 횟수 100 기준)
        usage_bonus = min(metrics.run_count / 100, 1.0)

        # 점수 계산
        score = (
            self.WEIGHT_SUCCESS_RATE * metrics.success_rate
            - self.WEIGHT_ERROR_RATE * metrics.error_rate
            - self.WEIGHT_LATENCY * normalized_latency
            + self.WEIGHT_USAGE * usage_bonus
        )

        # 0~1 범위 클램프
        return max(0.0, min(1.0, score))

    def get_confidence_level(self, metrics: GraphMetrics) -> str:
        """
        점수 신뢰도 레벨

        Args:
            metrics: GraphMetrics 객체

        Returns:
            "high", "medium", "low", "none"
        """
        if metrics.run_count == 0:
            return "none"
        elif metrics.run_count < self.MIN_RUNS_FOR_CONFIDENCE:
            return "low"
        elif metrics.run_count < 20:
            return "medium"
        else:
            return "high"

    def explain_score(self, metrics: GraphMetrics) -> dict:
        """
        점수 분해 설명

        Args:
            metrics: GraphMetrics 객체

        Returns:
            각 요소별 기여도
        """
        if metrics.run_count == 0:
            return {
                "final_score": 0.5,
                "confidence": "none",
                "breakdown": {"success_contribution": 0, "error_penalty": 0, "latency_penalty": 0, "usage_bonus": 0},
                "message": "실행 기록이 없어 기본 점수(0.5)가 적용됩니다.",
            }

        normalized_latency = min(metrics.avg_latency_ms / self.MAX_LATENCY_MS, 1.0)
        usage_bonus = min(metrics.run_count / 100, 1.0)

        breakdown = {
            "success_contribution": round(self.WEIGHT_SUCCESS_RATE * metrics.success_rate, 3),
            "error_penalty": round(-self.WEIGHT_ERROR_RATE * metrics.error_rate, 3),
            "latency_penalty": round(-self.WEIGHT_LATENCY * normalized_latency, 3),
            "usage_bonus": round(self.WEIGHT_USAGE * usage_bonus, 3),
        }

        final_score = self.calculate_score(metrics)
        confidence = self.get_confidence_level(metrics)

        return {
            "final_score": round(final_score, 3),
            "confidence": confidence,
            "breakdown": breakdown,
            "metrics": {
                "run_count": metrics.run_count,
                "success_rate": round(metrics.success_rate, 3),
                "error_rate": round(metrics.error_rate, 3),
                "avg_latency_ms": round(metrics.avg_latency_ms, 1),
            },
        }
