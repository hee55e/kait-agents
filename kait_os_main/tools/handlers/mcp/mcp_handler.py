# MCP Handler with Synchronous Subprocess (Windows Compatible)
"""
Windows 호환 MCP 핸들러 - 동기 subprocess 사용
asyncio subprocess 문제를 우회하기 위한 구현
"""

import json
import logging
import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import uuid4

from kait_os_main.config.core.mcp import MCPConfig
from kait_os_main.utils.json_utils import to_json_compatible

logger = logging.getLogger(__name__)


class MCPTransport(Enum):
    """MCP 전송 방식"""

    STDIO = "stdio"
    HTTP = "http"


@dataclass
class MCPSession:
    """MCP 서버 세션 정보"""

    server_name: str
    transport: MCPTransport
    process: subprocess.Popen | None = None
    url: str | None = None
    initialized: bool = False
    capabilities: dict[str, Any] = None
    protocol_version: str = MCPConfig.PROTOCOL_VERSION
    input_queue: queue.Queue | None = None
    output_queue: queue.Queue | None = None


class MCPHandler:
    """
    Windows 호환 MCP Handler - 동기 subprocess 사용
    """

    def __init__(self, timeout_seconds: int = MCPConfig.DEFAULT_TIMEOUT):
        self.timeout = timeout_seconds
        self.mcp_sessions: dict[str, MCPSession] = {}
        self.protocol_version = MCPConfig.PROTOCOL_VERSION

    def _make_json_serializable(self, obj: Any, seen=None) -> Any:
        """SSOT json compatibility helper wrapper."""
        _ = seen
        return to_json_compatible(obj, circular_value=None)

    async def execute(self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any]) -> Any:
        """MCP 도구 실행 (비동기 래퍼)"""
        # 동기 함수를 별도 스레드에서 실행
        import asyncio

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._execute_sync, provider, args, manual)

    def _execute_sync(self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any]) -> Any:
        """동기적으로 MCP 도구 실행"""
        try:
            # MCP 서버 설정 추출
            mcp_config = provider.get("config", {})
            mcp_servers = mcp_config.get("mcpServers", {})

            if not mcp_servers:
                return "[MCP Error] No MCP servers configured"

            # 서버 선택
            server_name = list(mcp_servers.keys())[0]
            server_config = mcp_servers[server_name]

            # tools/call 메소드인 경우에만 실제 도구 이름을 확인하고 매핑합니다.
            # tools/list 나 initialize 같은 표준 메소드는 이 로직이 필요 없습니다.
            if provider.get("method") == "tools/call":
                # 실제 MCP 도구 이름 가져오기 (provider config에 저장됨)
                actual_tool_name = mcp_config.get("tool_name")
                if actual_tool_name:
                    logger.info(f"Using actual MCP tool name: {actual_tool_name} (was: {manual.get('name')})")
                    # manual에 실제 도구 이름 설정
                    manual = {**manual, "name": actual_tool_name}
                else:
                    # 이 로그는 이제 실제 tool_name override가 필요한데 없을 때만 나타나므로 유용합니다.
                    logger.debug(f"No tool_name override in provider config, using manual name: {manual.get('name')}")

            # 세션 가져오기 또는 생성
            session = self._get_or_create_session_sync(server_name, server_config)

            # 초기화
            if not session.initialized:
                success = self._initialize_session_sync(session, server_config)
                if not success:
                    return "[MCP Error] Failed to initialize MCP session"

            # 도구 실행
            if session.transport == MCPTransport.STDIO:
                result = self._call_tool_stdio_sync(session, args, manual)
            else:
                # HTTP는 기존 비동기 코드 사용
                result = "[MCP Error] HTTP transport not supported in sync mode"

            return result

        except TimeoutError as e:  # <--- TimeoutError를 구체적으로 잡음
            logger.error(f"MCP execution failed due to Timeout: {e}", exc_info=True)
            return "[MCP HANDLER DIAGNOSTIC] CRITICAL_ERROR: Timeout occurred. The MCP process started (evidence: Chrome window) but failed to respond. The root cause is a communication failure with the subprocess."
        except Exception as e:  # <--- 그 외 모든 예외를 잡음
            logger.error(f"MCP execution failed with an unexpected error: {e}", exc_info=True)
            return f"[MCP HANDLER DIAGNOSTIC] CRITICAL_ERROR: An unexpected error occurred: {str(e)}"

    def _get_or_create_session_sync(self, server_name: str, server_config: dict[str, Any]) -> MCPSession:
        """동기적으로 세션 생성"""
        if server_name in self.mcp_sessions:
            session = self.mcp_sessions[server_name]
            # 프로세스가 죽었는지 확인
            if session.process and session.process.poll() is not None:
                logger.warning(f"MCP process died for {server_name}, recreating...")
                del self.mcp_sessions[server_name]
            else:
                return session

        # 새 세션 생성
        transport = MCPTransport(server_config.get("transport", "stdio"))

        session = MCPSession(
            server_name=server_name,
            transport=transport,
            url=server_config.get("url") if transport != MCPTransport.STDIO else None,
        )

        # stdio인 경우 프로세스 시작
        if transport == MCPTransport.STDIO:
            command = server_config.get("command")
            cmd_args = server_config.get("args", [])
            env = server_config.get("env", {})

            if not command:
                raise ValueError("No command specified for stdio transport")

            # 환경변수 처리
            full_env = dict(os.environ)
            for key, value in env.items():
                if value.startswith("${") and value.endswith("}"):
                    env_key = value[2:-1]
                    value = os.getenv(env_key, value)
                full_env[key] = value

            # Windows에서 npx를 npx.cmd로 변경
            if sys.platform == "win32" and command == "npx":
                command = "npx.cmd"

            # Windows에서 동기 subprocess 생성
            full_command = [command] + cmd_args

            if sys.platform == "win32":
                # Windows: CREATE_NO_WINDOW 플래그 사용
                session.process = subprocess.Popen(
                    full_command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=full_env,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    text=False,  # 바이너리 모드
                )
            else:
                session.process = subprocess.Popen(
                    full_command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=full_env,
                    text=False,
                )

            logger.info(f"Started MCP process for {server_name}: {' '.join(full_command)}")

        self.mcp_sessions[server_name] = session
        return session

    def _initialize_session_sync(self, session: MCPSession, server_config: dict[str, Any]) -> bool:
        """동기적으로 세션 초기화"""
        # Initialize 요청
        init_request = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "initialize",
            "params": {
                "protocolVersion": self.protocol_version,
                "capabilities": {"tools": {}, "resources": {}},
                "clientInfo": {"name": "KAIT-UTCP-Bridge", "version": "1.0.0"},
            },
        }

        try:
            if session.transport == MCPTransport.STDIO:
                response = self._send_stdio_request_sync(session, init_request)

                if "error" in response:
                    logger.error(f"MCP initialization error: {response['error']}")
                    return False

                # 능력 저장
                result = response.get("result", {})
                session.capabilities = result.get("capabilities", {})
                session.protocol_version = result.get("protocolVersion", self.protocol_version)

                # 도구 목록 별도로 요청
                tools_request = {"jsonrpc": "2.0", "id": str(uuid4()), "method": "tools/list", "params": {}}

                tools_response = self._send_stdio_request_sync(session, tools_request)
                if "result" in tools_response:
                    tools = tools_response["result"].get("tools", [])
                    # capabilities에 도구 목록 저장
                    if not session.capabilities:
                        session.capabilities = {}
                    session.capabilities["tools"] = {tool["name"]: tool for tool in tools}

                # initialized 알림 전송
                initialized_notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}

                # 알림 전송 (응답 기다리지 않음)
                notification_line = json.dumps(initialized_notification) + "\n"
                session.process.stdin.write(notification_line.encode())
                session.process.stdin.flush()

                session.initialized = True
                logger.info(f"MCP session initialized for {session.server_name}")
                return True

        except Exception as e:
            logger.error(f"Failed to initialize MCP session: {e}", exc_info=True)
            return False

    def _send_stdio_request_sync(self, session: MCPSession, request: dict[str, Any]) -> dict[str, Any]:
        """동기적으로 stdio 요청 전송 및 응답 수신"""
        if not session.process:
            raise RuntimeError("MCP process not started")

        # 요청 전송
        request_line = json.dumps(request) + "\n"
        session.process.stdin.write(request_line.encode())
        session.process.stdin.flush()

        # 응답 읽기 (타임아웃 있음)
        request_id = request.get("id")

        # 여러 줄을 읽어서 매칭되는 응답 찾기
        import time

        start_time = time.time()

        while time.time() - start_time < self.timeout:
            # stdout에서 한 줄 읽기
            line = session.process.stdout.readline()
            if not line:
                time.sleep(0.1)
                continue

            try:
                response = json.loads(line.decode())

                # ID가 매칭되는 응답 찾기
                if response.get("id") == request_id:
                    return response

                # 알림이나 다른 메시지는 무시
                if "method" in response:
                    logger.debug(f"Received notification: {response}")
                    continue

            except json.JSONDecodeError:
                continue

        raise TimeoutError(f"No response after {self.timeout} seconds")

    def _call_tool_stdio_sync(self, session: MCPSession, args: dict[str, Any], manual: dict[str, Any]) -> Any:
        """동기적으로 도구 호출"""
        tool_name = manual.get("name")
        logger.info(f"Calling MCP tool: {tool_name} with args: {args}")

        # args를 JSON 직렬화 가능한 형태로 변환
        clean_args = self._make_json_serializable(args)

        request = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": clean_args},
        }

        response = self._send_stdio_request_sync(session, request)

        if "error" in response:
            error = response["error"]
            return f"[MCP Error] {error.get('message', 'Unknown error')}"

        return response.get("result", {})

    async def cleanup(self):
        """모든 세션 정리 (비동기 래퍼)"""
        import asyncio

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._cleanup_sync)

    def _cleanup_sync(self):
        """모든 세션 정리 (동기)"""
        for session in self.mcp_sessions.values():
            if session.process:
                try:
                    session.process.terminate()
                    session.process.wait(timeout=5)
                except (ProcessLookupError, TimeoutError) as e:
                    logger.debug(f"Error terminating MCP process: {e}")

        self.mcp_sessions.clear()
        logger.info("All MCP sessions cleaned up")


# ========================================
# 글로벌 싱글톤 인스턴스
# ========================================

_global_mcp_handler: MCPHandler | None = None
_mcp_handler_lock = threading.Lock()


def get_mcp_handler(timeout_seconds: int = 30) -> MCPHandler:
    """
    글로벌 MCP Handler 싱글톤 인스턴스 반환

    Args:
        timeout_seconds: 타임아웃 (첫 생성 시만 적용)

    Returns:
        MCPHandler 싱글톤 인스턴스
    """
    global _global_mcp_handler

    if _global_mcp_handler is None:
        with _mcp_handler_lock:
            if _global_mcp_handler is None:
                _global_mcp_handler = MCPHandler(timeout_seconds)
                logger.info("[MCP] Global MCP Handler singleton created")

    return _global_mcp_handler
