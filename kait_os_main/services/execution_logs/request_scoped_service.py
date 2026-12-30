# 파일명: services/execution_logs/request_scoped_service.py
# 요청 스코프 실행 로그 서비스 (동시성 안전, 사용자별 완전 격리)

import logging
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

from kait_os_main.core.execution.config import DEFAULT_CONFIG


class RequestScopedExecutionLog:
    """
    요청 범위 실행 로그 서비스

    특징:
    - 각 요청마다 새로 생성 (완전 격리)
    - 락 불필요 (단일 요청 내에서만 사용)
    - 자동 GC (요청 종료 시)
    - 10K+ 사용자 지원
    """

    def __init__(self, session_id: str, user_id: str | None = None, max_log_summary_length: int | None = None):
        self.session_id = session_id
        self.user_id = user_id
        self.logs: list[dict[str, Any]] = []
        self.created_at = datetime.now()
        self.max_log_summary_length = (
            max_log_summary_length
            if isinstance(max_log_summary_length, int) and max_log_summary_length > 0
            else DEFAULT_CONFIG.MAX_LOG_SUMMARY_LENGTH
        )

        logger.debug(f"[RequestExecutionLog] Created for session: {session_id}, user: {user_id}")

    def set_limits(self, *, max_log_summary_length: int | None = None) -> None:
        """Update truncation limits for summaries."""
        if isinstance(max_log_summary_length, int) and max_log_summary_length > 0:
            self.max_log_summary_length = max_log_summary_length

    def _add_log_sync(self, session_id: str = None, log_entry: dict[str, Any] = None) -> None:
        if isinstance(session_id, dict) and log_entry is None:
            log_entry = session_id
            session_id = self.session_id
        elif log_entry is None:
            return

        if "timestamp" not in log_entry:
            log_entry["timestamp"] = datetime.now().isoformat()

        log_entry["session_id"] = self.session_id
        self.logs.append(log_entry)

        if log_entry.get("type") == "tool_call":
            logger.debug(f"[RequestExecutionLog] Tool call: {log_entry.get('tool_name')}")

    async def add_log(self, session_id: str = None, log_entry: dict[str, Any] = None) -> None:
        self._add_log_sync(session_id, log_entry)

    def get_logs(self) -> list[dict[str, Any]]:
        return self.logs

    def complete_turn(self) -> dict[str, Any]:
        """
        턴 완료 - execution observability 통계만 반환

        Returns:
            통계 데이터
        """
        stats = {
            "total_logs": len(self.logs),
            "tool_calls": sum(1 for log in self.logs if log.get("type") == "tool_call"),
            "processors": len(set(log.get("processor_name") for log in self.logs if log.get("processor_name"))),
            "session_id": self.session_id,
            "user_id": self.user_id,
            "duration_ms": int((datetime.now() - self.created_at).total_seconds() * 1000),
        }

        logger.info(f"[RequestExecutionLog] Turn completed - {stats['total_logs']} logs, {stats['duration_ms']}ms")
        return {"stats": stats}

    def get_memory_stats(self) -> dict[str, Any]:
        estimated_size_bytes = len(str(self.logs))

        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "log_count": len(self.logs),
            "estimated_memory_kb": round(estimated_size_bytes / 1024, 2),
            "age_seconds": int((datetime.now() - self.created_at).total_seconds()),
        }


class ExecutionLogFactory:
    """
    실행 로그 팩토리 (요청마다 새 인스턴스 생성)

    싱글톤이 아님! 각 요청이 이 팩토리를 통해 새 인스턴스를 생성
    """

    @staticmethod
    def create_for_request(
        session_id: str, user_id: str | None = None, max_log_summary_length: int | None = None
    ) -> RequestScopedExecutionLog:
        return RequestScopedExecutionLog(session_id, user_id, max_log_summary_length=max_log_summary_length)

    @staticmethod
    def create_for_async_request(
        session_id: str, user_id: str | None = None, max_log_summary_length: int | None = None
    ) -> "AsyncRequestExecutionLog":
        return AsyncRequestExecutionLog(session_id, user_id, max_log_summary_length=max_log_summary_length)


class AsyncRequestExecutionLog(RequestScopedExecutionLog):
    """
    비동기 요청용 실행 로그 (필요시 사용)

    Note: 단일 요청 내에서만 사용되므로 asyncio.Lock 불필요
    """

    async def add_log_async(self, log_entry: dict[str, Any]) -> None:
        self._add_log_sync(log_entry=log_entry)

    async def complete_turn_async(self) -> dict[str, Any]:
        return self.complete_turn()


# MemoryExecutionLogServiceCompat has been removed
# Use RequestScopedExecutionLog directly


def migrate_to_request_scoped(old_service) -> RequestScopedExecutionLog:
    """
    기존 서비스에서 요청 스코프로 마이그레이션

    Args:
        old_service: 기존 MemoryExecutionLogService 인스턴스

    Returns:
        새 RequestScopedExecutionLog 인스턴스
    """
    import uuid

    return RequestScopedExecutionLog(str(uuid.uuid4()))
