"""
RequestManager - 월드 세션 요청 관리
진행 중인 모든 요청을 추적하고 취소 기능을 제공
"""

import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID

from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class RequestManager:
    """월드 세션 내의 모든 활성 요청을 관리

    책임:
    - 진행 중인 요청 추적
    - 일괄 취소 기능
    - 타임아웃 관리
    - 요청 상태 모니터링
    """

    def __init__(self, session_id: UUID):
        """
        Args:
            session_id: 월드 세션 ID
        """
        self.session_id = session_id
        self._active_requests: set[asyncio.Task] = set()
        self._cancellation_token = asyncio.Event()
        self._cancellation_token.set()  # 초기 상태: 취소되지 않음
        self._request_metadata: dict[asyncio.Task, dict[str, Any]] = {}

    def register_task(self, task: asyncio.Task, metadata: dict[str, Any] | None = None) -> None:
        """활성 태스크 등록

        Args:
            task: 등록할 태스크
            metadata: 태스크 메타데이터 (AI ID, 요청 타입 등)
        """
        self._active_requests.add(task)

        # 메타데이터 저장
        if metadata:
            self._request_metadata[task] = {**metadata, "started_at": datetime.utcnow(), "task_name": task.get_name()}

        # 완료 시 자동 제거
        task.add_done_callback(self._on_task_complete)

        logger.debug(f"[RequestManager] Task registered: {task.get_name()} for session {self.session_id}")

    def _on_task_complete(self, task: asyncio.Task) -> None:
        """태스크 완료 시 콜백"""
        self._active_requests.discard(task)
        self._request_metadata.pop(task, None)

        if task.cancelled():
            logger.info(f"[RequestManager] Task cancelled: {task.get_name()}")
        elif task.exception():
            logger.error(f"[RequestManager] Task failed: {task.get_name()}, error: {task.exception()}")
        else:
            logger.debug(f"[RequestManager] Task completed: {task.get_name()}")

    async def cancel_all(self) -> dict[str, Any]:
        """모든 진행 중인 요청 취소

        Returns:
            취소 결과 정보
        """
        cancelled_count = 0
        cancelled_tasks = []

        # 취소 신호 설정
        self._cancellation_token.clear()

        # 모든 활성 태스크 취소
        for task in self._active_requests.copy():
            if not task.done():
                metadata = self._request_metadata.get(task, {})
                task.cancel()
                cancelled_count += 1
                cancelled_tasks.append(
                    {
                        "task_name": task.get_name(),
                        "ai_id": metadata.get("ai_id"),
                        "request_type": metadata.get("request_type"),
                        "started_at": metadata.get("started_at"),
                    }
                )
                logger.info(f"[RequestManager] Cancelling task: {task.get_name()}")

        # 잠시 대기하여 취소가 처리되도록 함
        if cancelled_count > 0:
            await asyncio.sleep(0.1)

        # 취소 토큰 재설정
        self._cancellation_token.set()
        self._active_requests.clear()
        self._request_metadata.clear()

        result = {
            "cancelled_count": cancelled_count,
            "cancelled_tasks": cancelled_tasks,
            "timestamp": datetime.utcnow().isoformat(),
        }

        logger.info(f"[RequestManager] Cancelled {cancelled_count} requests for session {self.session_id}")
        return result

    def is_cancelled(self) -> bool:
        """취소 요청 확인

        Returns:
            취소 요청이 있으면 True
        """
        return not self._cancellation_token.is_set()

    def get_active_count(self) -> int:
        """활성 요청 수 반환"""
        return len([t for t in self._active_requests if not t.done()])

    def get_active_requests(self) -> list[dict[str, Any]]:
        """활성 요청 정보 반환"""
        active = []
        for task in self._active_requests:
            if not task.done():
                metadata = self._request_metadata.get(task, {})
                active.append(
                    {
                        "task_name": task.get_name(),
                        "ai_id": metadata.get("ai_id"),
                        "request_type": metadata.get("request_type"),
                        "started_at": metadata.get("started_at"),
                        "duration": (datetime.utcnow() - metadata["started_at"]).total_seconds()
                        if metadata.get("started_at")
                        else 0,
                    }
                )
        return active

    async def wait_for_all(self, timeout: float | None = None) -> bool:
        """모든 요청이 완료될 때까지 대기

        Args:
            timeout: 타임아웃 (초)

        Returns:
            모든 요청이 완료되면 True, 타임아웃이면 False
        """
        if not self._active_requests:
            return True

        try:
            await asyncio.wait_for(asyncio.gather(*self._active_requests, return_exceptions=True), timeout=timeout)
            return True
        except TimeoutError:
            logger.warning(f"[RequestManager] Timeout waiting for requests in session {self.session_id}")
            return False
