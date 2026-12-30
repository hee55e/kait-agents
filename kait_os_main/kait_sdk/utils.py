"""
KAIT SDK Utility Functions
"""

import logging


def setup_logging(level: str = "INFO") -> None:
    """
    SDK 로깅 설정

    Args:
        level: 로그 레벨 (DEBUG, INFO, WARNING, ERROR, CRITICAL)
    """
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )


def get_logger(name: str | None = None) -> logging.Logger:
    """
    로거 반환

    Args:
        name: 로거 이름 (None이면 kait_sdk)

    Returns:
        Logger 인스턴스
    """
    return logging.getLogger(name or "kait_sdk")
