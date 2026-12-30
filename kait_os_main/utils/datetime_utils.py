# 파일명: utils/datetime_utils.py
# KAIT AI OS datetime 유틸리티 함수

from datetime import UTC, datetime


def get_utc_now() -> datetime:
    """
    Python 버전에 관계없이 UTC 시간을 반환합니다.

    모든 Python 버전에서 안전하게 timezone.utc 사용
    """
    try:
        # 먼저 datetime.UTC가 있는지 확인
        if hasattr(datetime, "UTC"):
            return datetime.now(datetime.UTC)
        else:
            # 없으면 timezone.utc 사용
            return datetime.now(UTC)
    except (AttributeError, TypeError):
        # 어떤 이유로든 실패하면 timezone.utc 사용
        return datetime.now(UTC)


def format_utc_timestamp(dt: datetime | None = None) -> str:
    """
    UTC 타임스탬프를 ISO 형식으로 포맷합니다.

    Args:
        dt: 포맷할 datetime 객체 (None이면 현재 시간 사용)

    Returns:
        ISO 형식의 UTC 타임스탬프 문자열
    """
    if dt is None:
        dt = get_utc_now()

    return dt.isoformat()


def parse_utc_timestamp(timestamp_str: str) -> datetime:
    """
    ISO 형식의 UTC 타임스탬프 문자열을 datetime 객체로 파싱합니다.

    Args:
        timestamp_str: ISO 형식의 타임스탬프 문자열

    Returns:
        UTC timezone이 설정된 datetime 객체
    """
    dt = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt
