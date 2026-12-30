"""
Client-side Tool Execution Manager

클라이언트 사이드 도구 실행을 위한 대기/결과 관리 시스템.
execution_location: "client"인 도구는 서버에서 실행하지 않고
클라이언트(브라우저/VSCode)에서 실행 후 결과를 받습니다.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.env_flags import is_truthy_env_var

logger = logging.getLogger(__name__)

# 대기 중인 클라이언트 도구 실행 요청
_pending_executions: dict[str, "ClientToolExecution"] = {}
_pending_lock = asyncio.Lock()


@dataclass
class ClientToolExecution:
    """클라이언트 도구 실행 요청"""

    request_id: str
    tool_call_id: str
    tool_name: str
    tool_args: dict[str, Any]
    manual: dict[str, Any]

    # 상태
    created_at: datetime = field(default_factory=datetime.now)
    completed_at: datetime | None = None
    result: Any | None = None
    error: str | None = None

    # 대기 메커니즘
    future: asyncio.Future = field(default_factory=lambda: asyncio.get_event_loop().create_future())

    @property
    def is_completed(self) -> bool:
        return self.completed_at is not None

    @property
    def is_expired(self) -> bool:
        """5분 타임아웃"""
        return datetime.now() - self.created_at > timedelta(minutes=5)


class ClientToolExecutionManager:
    """
    클라이언트 사이드 도구 실행 관리자

    흐름:
    1. create_pending_execution() - 대기 요청 생성
    2. 클라이언트가 SSE로 tool_execute_on_client 이벤트 수신
    3. 클라이언트가 로컬에서 실행 후 POST /api/tool/client-result
    4. complete_execution()이 결과 저장 및 future 완료
    5. wait_for_result()가 결과 반환
    """

    @staticmethod
    async def create_pending_execution(
        tool_call_id: str, tool_name: str, tool_args: dict[str, Any], manual: dict[str, Any]
    ) -> ClientToolExecution:
        """
        클라이언트 실행 대기 요청 생성

        Args:
            tool_call_id: LLM이 생성한 도구 호출 ID
            tool_name: 도구 이름
            tool_args: 도구 인자
            manual: UTCP 매뉴얼

        Returns:
            ClientToolExecution 객체
        """
        request_id = str(uuid4())

        execution = ClientToolExecution(
            request_id=request_id, tool_call_id=tool_call_id, tool_name=tool_name, tool_args=tool_args, manual=manual
        )

        async with _pending_lock:
            _pending_executions[request_id] = execution

        logger.info(f"[ClientTool] Created pending execution: {request_id} for tool {tool_name}")
        return execution

    @staticmethod
    async def complete_execution(request_id: str, result: Any = None, error: str | None = None) -> bool:
        """
        클라이언트 실행 완료 처리

        Args:
            request_id: 요청 ID
            result: 실행 결과
            error: 에러 메시지 (실패 시)

        Returns:
            성공 여부
        """
        async with _pending_lock:
            execution = _pending_executions.get(request_id)

            if not execution:
                logger.warning(f"[ClientTool] Execution not found: {request_id}")
                return False

            if execution.is_completed:
                logger.warning(f"[ClientTool] Execution already completed: {request_id}")
                return False

            # 결과 저장
            execution.completed_at = datetime.now()
            execution.result = result
            execution.error = error

            # Future 완료 (대기 중인 코루틴 깨우기)
            if not execution.future.done():
                if error:
                    execution.future.set_exception(Exception(error))
                else:
                    execution.future.set_result(result)

            logger.info(f"[ClientTool] Completed execution: {request_id}")
            return True

    @staticmethod
    async def wait_for_result(
        request_id: str,
        timeout_seconds: float = 300,  # 5분 기본 타임아웃
    ) -> Any:
        """
        클라이언트 실행 결과 대기

        Args:
            request_id: 요청 ID
            timeout_seconds: 타임아웃 (초)

        Returns:
            실행 결과

        Raises:
            TimeoutError: 타임아웃
            Exception: 실행 에러
        """
        async with _pending_lock:
            execution = _pending_executions.get(request_id)

        if not execution:
            raise ValueError(f"Execution not found: {request_id}")

        try:
            result = await asyncio.wait_for(execution.future, timeout=timeout_seconds)
            return result
        except TimeoutError:
            logger.error(f"[ClientTool] Timeout waiting for execution: {request_id}")
            raise TimeoutError(f"Client tool execution timed out after {timeout_seconds}s")
        finally:
            # 완료된 실행은 정리
            async with _pending_lock:
                _pending_executions.pop(request_id, None)

    @staticmethod
    async def get_pending_execution(request_id: str) -> ClientToolExecution | None:
        """대기 중인 실행 조회"""
        async with _pending_lock:
            return _pending_executions.get(request_id)

    @staticmethod
    async def cleanup_expired():
        """만료된 실행 요청 정리"""
        async with _pending_lock:
            expired = [rid for rid, exe in _pending_executions.items() if exe.is_expired]
            for rid in expired:
                exe = _pending_executions.pop(rid)
                if not exe.future.done():
                    exe.future.set_exception(TimeoutError("Execution expired"))
                logger.warning(f"[ClientTool] Cleaned up expired execution: {rid}")

            return len(expired)


def is_client_side_tool(manual: dict[str, Any]) -> bool:
    """
    도구가 클라이언트 사이드 실행인지 확인

    Args:
        manual: UTCP 매뉴얼

    Returns:
        True if execution_location == "client"
    """
    if manual.get("execution_location", "server").lower() != "client":
        return False

    # Client-side execution requires explicit enablement.
    # Without a client handler, waiting here causes indefinite loading.
    return is_truthy_env_var("KAIT_ENABLE_CLIENT_TOOL_EXECUTION", default="false")
