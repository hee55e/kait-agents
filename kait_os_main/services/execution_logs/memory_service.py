# 파일명: services/execution_logs/memory_service.py
# 메모리 기반 실행 로그 서비스 (DB 저장 없음, 턴 완료시 즉시 해제)

import asyncio
import logging
import threading
from collections import defaultdict
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)


class MemoryExecutionLogService:
    """
    메모리 전용 실행 로그 서비스
    - DB 저장 없음
    - 턴 완료시 즉시 메모리 해제
    """

    def __init__(self):
        self.active_sessions: dict[str, list[dict[str, Any]]] = {}
        self.locks = defaultdict(asyncio.Lock)
        self.stats = {"total_sessions_processed": 0, "current_active_sessions": 0, "peak_active_sessions": 0}

        logger.info("[MemoryExecutionLogs] Service initialized - memory only, no DB storage")

    async def add_log(self, session_id: str, log_entry: dict[str, Any], recursion_id: str | None = None) -> None:
        async with self.locks[session_id]:
            if session_id not in self.active_sessions:
                self.active_sessions[session_id] = []
                self.stats["current_active_sessions"] += 1
                if self.stats["current_active_sessions"] > self.stats["peak_active_sessions"]:
                    self.stats["peak_active_sessions"] = self.stats["current_active_sessions"]
                logger.debug(f"[MemoryExecutionLogs] New session started: {session_id}")

            if "timestamp" not in log_entry:
                log_entry["timestamp"] = datetime.now().isoformat()

            if recursion_id:
                log_entry["recursion_id"] = recursion_id
                logger.debug(f"[MemoryExecutionLogs] Log entry added with recursion_id: {recursion_id}")

            self.active_sessions[session_id].append(log_entry)

            if log_entry.get("type") == "tool_call":
                logger.debug(
                    f"[MemoryExecutionLogs] Tool call recorded: {log_entry.get('tool_name')}"
                    + (f" (recursion: {recursion_id})" if recursion_id else "")
                )

    async def get_logs(self, session_id: str, recursion_id: str | None = None) -> list[dict[str, Any]]:
        logs = self.active_sessions.get(session_id, [])
        if recursion_id:
            filtered_logs = [log for log in logs if log.get("recursion_id") == recursion_id]
            logger.debug(
                f"[MemoryExecutionLogs] Filtered logs for recursion {recursion_id}: {len(filtered_logs)}/{len(logs)}"
            )
            return filtered_logs
        return logs

    async def get_recursion_summary(self, session_id: str, recursion_id: str) -> dict[str, Any]:
        logs = await self.get_logs(session_id, recursion_id)

        if not logs:
            return {"recursion_id": recursion_id, "found": False, "total_logs": 0}

        tool_calls = [log for log in logs if log.get("type") == "tool_call"]
        ai_responses = [log for log in logs if log.get("is_ai_response", False)]
        timestamps = [log.get("timestamp") for log in logs if log.get("timestamp")]
        if timestamps:
            start_time = min(timestamps)
            end_time = max(timestamps)
        else:
            start_time = end_time = None

        return {
            "recursion_id": recursion_id,
            "found": True,
            "total_logs": len(logs),
            "tool_calls": len(tool_calls),
            "ai_responses": len(ai_responses),
            "tool_names": list(set(log.get("tool_name") for log in tool_calls if log.get("tool_name"))),
            "start_time": start_time,
            "end_time": end_time,
            "iterations": max((log.get("iteration", 0) for log in logs), default=0),
        }

    async def complete_turn(self, session_id: str) -> dict[str, Any]:
        """
        턴 완료 - observability 통계만 반환 후 즉시 메모리 해제
        """
        async with self.locks[session_id]:
            logs = self.active_sessions.get(session_id, [])
            stats = {
                "total_logs": len(logs),
                "tool_calls": sum(1 for log in logs if log.get("type") == "tool_call"),
                "processors": len(set(log.get("processor_name") for log in logs if log.get("processor_name"))),
            }

            if session_id in self.active_sessions:
                del self.active_sessions[session_id]
                self.stats["current_active_sessions"] -= 1
                self.stats["total_sessions_processed"] += 1
                logger.info(f"[MemoryExecutionLogs] Session completed and cleaned: {session_id}")
                logger.debug(f"[MemoryExecutionLogs] Stats: {stats}")

            if session_id in self.locks:
                del self.locks[session_id]

            return {"stats": stats}

    async def cleanup_session(self, session_id: str) -> None:
        async with self.locks[session_id]:
            if session_id in self.active_sessions:
                del self.active_sessions[session_id]
                self.stats["current_active_sessions"] -= 1
                logger.warning(f"[MemoryExecutionLogs] Session force cleaned: {session_id}")
            if session_id in self.locks:
                del self.locks[session_id]

    def get_global_stats(self) -> dict[str, Any]:
        return {
            **self.stats,
            "active_session_ids": list(self.active_sessions.keys()),
            "memory_sessions_count": len(self.active_sessions),
        }


# 싱글톤 인스턴스 (스레드 안전)
_instance: MemoryExecutionLogService | None = None
_instance_lock = threading.Lock()


def get_memory_execution_log_service() -> MemoryExecutionLogService:
    """
    싱글톤 서비스 인스턴스 반환 (스레드 안전)
    """
    global _instance

    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = MemoryExecutionLogService()
    return _instance
