"""
Base Viewport Controller

모든 뷰포트 컨트롤러(Electron Browser, Terminal, Code Editor 등)의
기본 클래스입니다. WebSocket 통신 인프라와 생명주기를 관리합니다.
"""

import asyncio
import logging
from abc import ABC
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ViewportCommand:
    """공통 Viewport 제어 명령"""

    command_type: str
    viewport_id: str
    params: dict[str, Any] = field(default_factory=dict)
    command_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "command_type": self.command_type,
            "viewport_id": self.viewport_id,
            "params": self.params,
        }


@dataclass
class ViewportResponse:
    """공통 Viewport 명령 응답"""

    success: bool
    command_id: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class BaseViewportController(ABC):
    """
    모든 Viewport Controller의 기본 클래스.
    WebSocket 통신 인프라 및 생명주기를 관리합니다.
    """

    def __init__(self, viewport_id: str):
        self.viewport_id = viewport_id
        self._connected = False
        self._command_counter = 0
        self._pending_commands: dict[str, asyncio.Future] = {}
        self._send_callback: Callable | None = None
        self._event_listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_send_callback(self, callback: Callable):
        """WebSocket 전송 콜백 설정 (라우터에서 호출)"""
        self._send_callback = callback
        self._connected = True
        logger.info(f"[{self.__class__.__name__}] Connected: {self.viewport_id}")

    def add_event_listener(self, listener: Callable[[dict[str, Any]], None]):
        """이벤트 리스너 추가"""
        if listener not in self._event_listeners:
            self._event_listeners.append(listener)

    def remove_event_listener(self, listener: Callable[[dict[str, Any]], None]):
        """이벤트 리스너 제거"""
        if listener in self._event_listeners:
            self._event_listeners.remove(listener)

    def handle_event(self, event_data: dict[str, Any]):
        """이벤트 처리 (라우터에서 호출)"""
        for listener in self._event_listeners:
            try:
                listener(event_data)
            except Exception as e:
                logger.error(f"[{self.__class__.__name__}] Error in event listener: {e}")

    def disconnect(self):
        """연결 해제"""
        self._connected = False
        self._send_callback = None
        self._event_listeners.clear()

        # 대기 중인 명령 취소
        for future in self._pending_commands.values():
            if not future.done():
                future.set_exception(Exception("Connection closed"))
        self._pending_commands.clear()

        logger.info(f"[{self.__class__.__name__}] Disconnected: {self.viewport_id}")

    def _generate_command_id(self) -> str:
        self._command_counter += 1
        return f"cmd_{self.viewport_id}_{self._command_counter}"

    async def send_command(
        self,
        command_type: str,
        params: dict[str, Any] = None,
        timeout: float = 30.0,
    ) -> ViewportResponse:
        """명령 전송 및 응답 대기 (Low-level)"""
        if not self._connected or not self._send_callback:
            raise RuntimeError(f"Not connected to {self.__class__.__name__}")

        command_id = self._generate_command_id()
        command = ViewportCommand(
            command_type=command_type,
            viewport_id=self.viewport_id,
            params=params or {},
            command_id=command_id,
        )

        # 응답 대기 Future 생성
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_commands[command_id] = future

        try:
            # 명령 전송
            await self._send_callback(command.to_dict())

            # 응답 대기
            response_data = await asyncio.wait_for(future, timeout=timeout)
            return ViewportResponse(
                success=response_data.get("success", False),
                command_id=command_id,
                data=response_data.get("data", {}),
                error=response_data.get("error"),
            )

        except TimeoutError:
            logger.error(f"[{self.__class__.__name__}] Command timeout: {command_type}")
            return ViewportResponse(
                success=False,
                command_id=command_id,
                error="Command timeout",
            )
        finally:
            self._pending_commands.pop(command_id, None)

    def handle_response(self, response: dict[str, Any]):
        """WebSocket 응답 처리 (라우터에서 호출)"""
        command_id = response.get("command_id")
        if command_id and command_id in self._pending_commands:
            future = self._pending_commands[command_id]
            if not future.done():
                future.set_result(response)


# -----------------------------------------------------------------------------
# Registry Base Class
# -----------------------------------------------------------------------------

class BaseViewportControllerRegistry(ABC):
    """
    Viewport Controller 레지스트리 기본 클래스.
    Singleton 패턴을 강제하지는 않으나, 하위 클래스에서 보통 Singleton으로 구현됨.
    """
    _controllers: dict[str, BaseViewportController]

    def __init__(self):
        self._controllers = {}

    def get(self, viewport_id: str) -> BaseViewportController | None:
        """컨트롤러 가져오기"""
        return self._controllers.get(viewport_id)

    def remove(self, viewport_id: str):
        """컨트롤러 제거"""
        if viewport_id in self._controllers:
            self._controllers[viewport_id].disconnect()
            del self._controllers[viewport_id]

    def list_viewports(self) -> list[str]:
        """등록된 viewport 목록"""
        return list(self._controllers.keys())

    def get_connected_viewports(self) -> list[str]:
        """연결된 viewport 목록"""
        return [vid for vid, ctrl in self._controllers.items() if ctrl.is_connected]
