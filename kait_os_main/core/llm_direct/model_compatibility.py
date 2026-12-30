"""
Model Compatibility Layer
각 모델의 API 차이를 흡수하는 호환성 레이어

2025년 주요 변경사항:
- GPT-5: max_tokens → max_completion_tokens
- GPT-5: reasoning_effort, verbosity 파라미터 추가
- Claude Opus 4.1: thinking_budget 파라미터
- Gemini 2.5 Pro: 1M 토큰 컨텍스트
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


class ModelCompatibility:
    """모델별 API 호환성 관리

    IMPORTANT: 하드코딩 금지!
    - 특정 모델명을 하드코딩하지 마세요
    - 모든 설정은 ProcessorUnit config에서 관리
    - 이 클래스는 API 파라미터 변환만 담당
    """

    # 모든 모델별 특성은 config에서 처리
    # 예시: config.use_max_completion_tokens = true
    #      config.supports_reasoning = true

    @classmethod
    def is_gpt5_model(cls, model_name: str) -> bool:
        """GPT-5 모델인지 확인 (구식 호환성용)"""
        if not model_name:
            return False
        model_lower = model_name.lower()
        return "gpt-5" in model_lower or "gpt5" in model_lower

    @classmethod
    def is_reasoning_model(cls, model_name: str) -> bool:
        """추론 모델인지 확인 (구식 호환성용)"""
        if not model_name:
            return False
        model_lower = model_name.lower()
        return "o1" in model_lower or "o3" in model_lower or "thinking" in model_lower

    @classmethod
    def should_show_reasoning(cls, model_name: str, config: dict[str, Any]) -> bool:
        """
        추론 과정을 UI에 표시할지 결정

        IMPORTANT: Config 기반 결정
        - config.show_reasoning: 명시적 설정
        - config.supports_reasoning: 모델이 추론 지원하는 경우
        """
        # Config에서 명시적으로 설정한 경우 최우선
        if "show_reasoning" in config:
            return config["show_reasoning"]

        reasoning_cfg = config.get("reasoning")
        if isinstance(reasoning_cfg, dict) and "show_reasoning" in reasoning_cfg:
            return reasoning_cfg.get("show_reasoning")

        # supports_reasoning이 true면 표시
        if config.get("supports_reasoning"):
            logger.debug("[ModelCompat] Showing reasoning based on config.supports_reasoning")
            return True

        # 구식 호환성 (경고와 함께)
        if cls.is_reasoning_model(model_name):
            logger.warning(
                f"[ModelCompat] Deprecated reasoning detection for {model_name}. "
                + "Add config.show_reasoning or config.supports_reasoning instead"
            )
            return True

        return False

    @classmethod
    def cleanup_config_for_reasoning(cls, config: dict[str, Any], model_name: str) -> dict[str, Any]:
        """
        추론 모델에 맞게 설정 정리

        IMPORTANT: Config 기반 정리
        - config.unsupported_params: 제거할 파라미터 목록
        - config.supports_reasoning + config.remove_sampling_params: 샘플링 파라미터 제거
        """
        cleaned = config.copy()

        # 1. Config에서 지정한 unsupported_params 제거
        unsupported = config.get("unsupported_params", [])
        for param in unsupported:
            cleaned.pop(param, None)

        # 2. 추론 모델이고 remove_sampling_params가 true면 샘플링 파라미터 제거
        if config.get("supports_reasoning") and config.get("remove_sampling_params"):
            sampling_params = ["temperature", "top_p", "presence_penalty", "frequency_penalty"]
            for param in sampling_params:
                cleaned.pop(param, None)
            logger.debug("[ModelCompat] Removed sampling params based on config")

        # 구식 호환성 (경고와 함께)
        if not config.get("unsupported_params") and cls.is_reasoning_model(model_name):
            model_lower = model_name.lower()
            if "o1" in model_lower:
                logger.warning(
                    f"[ModelCompat] Deprecated param cleanup for {model_name}. "
                    + "Add config.unsupported_params or config.remove_sampling_params instead"
                )
                params_to_remove = ["temperature", "top_p", "presence_penalty", "frequency_penalty"]
                for param in params_to_remove:
                    cleaned.pop(param, None)

        return cleaned


# 싱글톤 인스턴스
_compat = ModelCompatibility()


def is_gpt5_model(model_name: str) -> bool:
    """GPT-5 모델인지 확인"""
    return _compat.is_gpt5_model(model_name)


def is_reasoning_model(model_name: str) -> bool:
    """추론 모델인지 확인"""
    return _compat.is_reasoning_model(model_name)


def should_show_reasoning(model_name: str, config: dict[str, Any]) -> bool:
    """추론 과정 표시 여부"""
    return _compat.should_show_reasoning(model_name, config)


def cleanup_config_for_reasoning(config: dict[str, Any], model_name: str) -> dict[str, Any]:
    """추론 모델용 설정 정리"""
    return _compat.cleanup_config_for_reasoning(config, model_name)
