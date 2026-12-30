"""
TerminalViewportSession - Adapter for existing TerminalRuntimeService

기존 services/terminal/ 인프라를 위임하는 어댑터 세션입니다.
중복 구현 없이 통합 Viewport 인터페이스를 제공합니다.

이 세션은 다음을 위임합니다:
- TerminalRuntimeService: 프로세스 생명주기 관리
- OutputBuffer: 재연결 지원
- ANSIParser: 출력 모드

직접 PTY 구현 대신 기존 서비스를 재사용합니다.
"""

import logging
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.runtime.service_ports import (
    append_terminal_enter,
    build_terminal_config,
    get_terminal_ansi_mode_enum,
    get_terminal_capacity_error_type,
    get_terminal_runtime as _get_terminal_runtime_port,
    get_terminal_spawn_error_type,
    resolve_terminal_shell,
)
from ...base import BaseViewportSession, ViewportSessionStatus

logger = logging.getLogger(__name__)
_SYSTEM_USER_ID = UUID("00000000-0000-0000-0000-000000000000")

# Lazy import to avoid circular dependencies
_terminal_runtime = None


def get_terminal_runtime():
    """Lazy import of TerminalRuntimeService."""
    global _terminal_runtime
    if _terminal_runtime is None:
        _terminal_runtime = _get_terminal_runtime_port()
    return _terminal_runtime


class TerminalViewportSession(BaseViewportSession):
    """
    기존 TerminalRuntimeService를 위임하는 Viewport 어댑터.

    이 클래스는 직접 PTY를 관리하지 않고,
    services/terminal/의 완성된 구현을 재사용합니다.

    장점:
    1. 코드 중복 없음
    2. 기존 터미널 기능 그대로 사용 (재연결, ANSI 파싱 등)
    3. Viewport 통합 인터페이스 제공
    """

    slot_type = "terminal"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._terminal_id: UUID | None = None
        self._user_id: UUID | None = kwargs.get("user_id")
        self._runtime = None
        self._stream_offset = 0
        self._owns_terminal = True
        self._attached_existing_terminal = False

    def _resolve_ansi_mode(self, value: Any):
        """Best-effort ANSI mode normalization with safe fallback."""
        ANSIMode = get_terminal_ansi_mode_enum()

        if isinstance(value, ANSIMode):
            return value

        candidate = str(value or "raw").strip().lower()
        if candidate == "plain":
            candidate = "plain_text"

        try:
            return ANSIMode(candidate)
        except ValueError:
            logger.warning("[TerminalViewportSession] Invalid ansi_mode '%s'. Falling back to raw.", value)
            return ANSIMode.RAW

    @staticmethod
    def _coerce_terminal_uuid(value: Any) -> UUID | None:
        """Normalize a runtime terminal identifier from viewport config/state."""
        if isinstance(value, UUID):
            return value
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        if not normalized:
            return None
        try:
            return UUID(normalized)
        except (TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _config_bool(config: dict[str, Any], key: str, default: bool = False) -> bool:
        value = config.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on"}:
                return True
            if normalized in {"0", "false", "no", "off"}:
                return False
        return default

    def _resolve_session_shell(self, session: Any) -> str:
        """Resolve shell name/path without relying on TerminalSession private APIs."""
        config_shell = str(getattr(getattr(session, "config", None), "shell", "") or "").strip()
        if config_shell:
            return config_shell

        to_dict = getattr(session, "to_dict", None)
        if callable(to_dict):
            try:
                shell = to_dict().get("shell")
                if isinstance(shell, str) and shell.strip():
                    return shell.strip()
            except Exception:
                pass

        try:
            return resolve_terminal_shell("")
        except Exception:
            return "powershell.exe" if os.name == "nt" else "/bin/sh"

    async def start(self) -> None:
        """기존 TerminalRuntimeService를 통해 터미널 생성"""
        TerminalCapacityError = get_terminal_capacity_error_type()
        TerminalSpawnError = get_terminal_spawn_error_type()

        self._runtime = get_terminal_runtime()
        await self._runtime.start()

        if self._user_id is None:
            if self.user_id is not None:
                self._user_id = self.user_id
            elif self.config.get("user_id"):
                try:
                    self._user_id = UUID(str(self.config["user_id"]))
                except Exception:
                    self._user_id = _SYSTEM_USER_ID
            else:
                logger.warning("[TerminalViewportSession] user_id missing; using system scope user")
                self._user_id = _SYSTEM_USER_ID

        shell_value = str(self.config.get("shell", "") or "").strip()
        if shell_value.lower() in {"auto", "default"}:
            shell_value = ""
        shell_mode = str(self.config.get("shell_mode", "auto") or "auto").strip()
        env_vars = self.config.get("env_vars") or self.config.get("env") or {}
        if not isinstance(env_vars, dict):
            env_vars = {}

        # Viewport config를 Terminal config로 변환
        ansi_mode = self._resolve_ansi_mode(self.config.get("ansi_mode", "raw"))
        config = build_terminal_config(
            shell=shell_value,
            shell_mode=shell_mode,
            working_dir=self.config.get("cwd"),
            env_vars=env_vars,
            cols=self.config.get("cols", 120),
            rows=self.config.get("rows", 30),
            ansi_mode=ansi_mode,
        )

        requested_terminal_id = self._coerce_terminal_uuid(self.config.get("terminal_id"))
        attach_existing = self._config_bool(self.config, "attach_existing_terminal", requested_terminal_id is not None)
        close_runtime_on_stop = self._config_bool(self.config, "close_runtime_on_stop", not attach_existing)

        # 기존 runtime 터미널을 뷰포트 세션으로 승격/attach.
        # TerminalRuntimeService가 프로세스 truth이고, viewport는 표시/제어 어댑터만 소유한다.
        session = None
        if attach_existing and requested_terminal_id is not None:
            session = await self._runtime.get_terminal(requested_terminal_id, self._user_id)
            if session is None:
                raise RuntimeError(f"Runtime terminal not found or unauthorized: {requested_terminal_id}")
            self._owns_terminal = close_runtime_on_stop
            self._attached_existing_terminal = True

        if session is None:
            # 기존 서비스로 터미널 생성
            try:
                session = await self._runtime.spawn_terminal(user_id=self._user_id, config=config)
            except TerminalCapacityError as e:
                raise RuntimeError(str(e)) from e
            except TerminalSpawnError as e:
                raise RuntimeError(str(e)) from e
            self._owns_terminal = True
            self._attached_existing_terminal = False

        self._terminal_id = session.terminal_id
        self._running = True
        self.status = ViewportSessionStatus.RUNNING

        # 상태 동기화
        self.update_state(
            terminal_id=str(self._terminal_id),
            shell=self._resolve_session_shell(session),
            shell_mode=str(getattr(getattr(session, "config", None), "shell_mode", shell_mode) or shell_mode),
            cwd=session.config.working_dir,
            cols=session.config.cols,
            rows=session.config.rows,
            status=session.status.value,
            ansi_mode=ansi_mode.value,
            exit_code=getattr(session, "exit_code", None),
            runtime_attach_mode="attached_existing" if self._attached_existing_terminal else "spawned_by_viewport",
            close_runtime_on_stop=self._owns_terminal,
        )

        logger.info(
            "Terminal viewport session started: %s -> terminal:%s (%s)",
            self.session_id,
            self._terminal_id,
            "attached" if self._attached_existing_terminal else "spawned",
        )

    async def stop(self) -> None:
        """터미널 뷰포트 세션 종료.

        Viewport가 생성한 런타임 터미널은 함께 종료한다. 기존 runtime 터미널을
        attach한 세션은 기본적으로 viewport shell만 분리하여 runtime truth를 보존한다.
        """
        terminal_id = self._terminal_id
        if self._runtime and terminal_id and self._user_id and self._owns_terminal:
            await self._runtime.close_terminal(terminal_id=terminal_id, user_id=self._user_id, force=False)

        self._terminal_id = None
        self._running = False
        self.status = ViewportSessionStatus.STOPPED
        self.update_state(
            status="stopped",
            terminal_id=str(terminal_id) if terminal_id else None,
            runtime_attach_mode="detached" if self._attached_existing_terminal and not self._owns_terminal else self.state.get("runtime_attach_mode"),
            close_runtime_on_stop=self._owns_terminal,
        )
        logger.info(
            "Terminal viewport session stopped: %s (terminal=%s, owns_terminal=%s)",
            self.session_id,
            terminal_id,
            self._owns_terminal,
        )

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """
        기존 TerminalRuntimeService의 스트림을 Viewport 형식으로 변환.

        기존 서비스의 stream_output을 감싸서 Viewport 통합 이벤트로 제공합니다.
        """
        if not self._runtime or not self._terminal_id or not self._user_id:
            yield {"type": "error", "timestamp": datetime.now(UTC).isoformat(), "message": "Terminal not initialized"}
            return

        ansi_mode = self._resolve_ansi_mode(self.config.get("ansi_mode", "raw"))

        try:
            async for event in self._runtime.stream_output(
                terminal_id=self._terminal_id,
                offset=self._stream_offset,
                ansi_mode=ansi_mode,
                user_id=self._user_id,
            ):
                event_type = event.get("event", "terminal_output")
                data = event.get("data", {})

                # 기존 이벤트를 Viewport 형식으로 변환
                if event_type == "terminal_output":
                    self._stream_offset = data.get("offset", self._stream_offset)
                    yield {
                        "type": "terminal_output",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "output": data.get("data", ""),
                        "offset": self._stream_offset,
                        "is_stderr": data.get("is_stderr", False),
                        "ansi_mode": data.get("ansi_mode", "raw"),
                    }

                elif event_type == "terminal_reconnect":
                    self._stream_offset = data.get("offset", self._stream_offset)
                    yield {
                        "type": "terminal_reconnect",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "output": data.get("data", ""),
                        "offset": self._stream_offset,
                        "ansi_mode": data.get("ansi_mode", "raw"),
                    }

                elif event_type == "terminal_exit":
                    self._running = False
                    self.status = ViewportSessionStatus.STOPPED
                    self.update_state(
                        status=data.get("status", "exited"),
                        exit_code=data.get("exit_code", -1),
                    )
                    yield {
                        "type": "terminal_exit",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "exit_code": data.get("exit_code", -1),
                        "status": data.get("status", "exited"),
                    }
                    break

                elif event_type == "terminal_keepalive":
                    yield {
                        "type": "terminal_keepalive",
                        "timestamp": datetime.now(UTC).isoformat(),
                    }

                elif event_type == "terminal_error":
                    yield {
                        "type": "error",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "message": data.get("message", "Unknown error"),
                    }
                    break

        except Exception as e:
            logger.error(f"Terminal stream error: {e}")
            yield {"type": "error", "timestamp": datetime.now(UTC).isoformat(), "message": str(e)}

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """기존 TerminalRuntimeService에 액션 위임"""
        if not self._runtime or not self._terminal_id or not self._user_id:
            return {"success": False, "error": "Terminal not initialized"}

        try:
            if action in {"write", "execute", "run"}:
                if action == "write":
                    text = params.get("text", "")
                    add_newline = params.get("add_newline", False)
                else:
                    # Backward-compatible aliases for older frontend payloads
                    text = params.get("command") or params.get("text") or params.get("input") or ""
                    add_newline = params.get("add_newline", True)
                text = append_terminal_enter(str(text or ""), add_newline=bool(add_newline))

                success = await self._runtime.send_input(
                    terminal_id=self._terminal_id,
                    data=text,
                    user_id=self._user_id,
                )
                return {
                    "success": success,
                    "written": len(text),
                    "terminal_id": str(self._terminal_id),
                }

            elif action == "resize":
                cols = params.get("cols", 120)
                rows = params.get("rows", 30)

                success = await self._runtime.resize_terminal(
                    terminal_id=self._terminal_id,
                    cols=cols,
                    rows=rows,
                    user_id=self._user_id,
                )
                if success:
                    self.update_state(cols=cols, rows=rows)
                return {"success": success, "cols": cols, "rows": rows}

            elif action == "signal":
                # SIGINT는 PTY 입력으로 전달하고, 종료 신호는 close로 대체
                signal_name = params.get("signal", "SIGINT")
                if signal_name in ("SIGINT", "SIGBREAK"):
                    success = await self._runtime.send_input(
                        terminal_id=self._terminal_id,
                        data="\x03",
                        user_id=self._user_id,
                    )
                    return {"success": success, "signal": signal_name}
                if signal_name in ("SIGTERM", "SIGKILL"):
                    force = signal_name == "SIGKILL"
                    await self._runtime.close_terminal(
                        terminal_id=self._terminal_id,
                        user_id=self._user_id,
                        force=force,
                    )
                    return {"success": True, "signal": signal_name}
                return {"success": False, "error": f"Signal {signal_name} not supported via adapter"}

            elif action == "get_info":
                session = await self._runtime.get_terminal(self._terminal_id, self._user_id)
                if session:
                    return {"success": True, "info": session.to_dict()}
                return {"success": False, "error": "Terminal not found"}

            elif action == "read_buffer":
                offset = params.get("offset", 0)
                result = await self._runtime.read_output(
                    terminal_id=self._terminal_id,
                    offset=offset,
                    user_id=self._user_id,
                )
                if result:
                    data, next_offset = result
                    return {
                        "success": True,
                        "data": data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data,
                        "offset": next_offset,
                    }
                return {"success": False, "error": "Failed to read buffer"}

            else:
                return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error(f"Terminal action '{action}' failed: {e}")
            return {"success": False, "error": str(e)}

    def get_state_snapshot(self) -> dict[str, Any]:
        """현재 상태 스냅샷"""
        snapshot = super().get_state_snapshot()
        snapshot["terminal_info"] = {
            "terminal_id": str(self._terminal_id) if self._terminal_id else self.state.get("terminal_id"),
            "stream_offset": self._stream_offset,
            "adapter_mode": True,  # 어댑터 모드임을 표시
            "delegated_to": "services/terminal/TerminalRuntimeService",
            "attached_existing_terminal": self._attached_existing_terminal,
            "owns_terminal": self._owns_terminal,
        }
        return snapshot

    def set_user_id(self, user_id: UUID) -> None:
        """사용자 ID 설정 (세션 생성 후 설정 가능)"""
        self._user_id = user_id

    @property
    def terminal_id(self) -> UUID | None:
        """위임된 터미널의 ID"""
        return self._terminal_id

    # =========================================================================
    # Binding AI Integration (Optional Interface Domain; Layer outside core stack)
    # Reference: docs/BINDING_AI_ARCHITECTURE.md
    # =========================================================================

    async def get_binding_context_async(self) -> dict[str, Any]:
        """
        Binding AI용 Context 생성 (비동기).

        Terminal Viewport는 다음 정보를 제공합니다:
        - cwd (현재 작업 디렉토리)
        - 최근 출력 (마지막 N줄)
        - 터미널 크기 (cols, rows)
        - 실행 상태

        Returns:
            dict: BindingContext 생성에 필요한 데이터
        """
        context = super().get_binding_context()

        if not self._runtime or not self._terminal_id or not self._user_id:
            return context

        try:
            # 터미널 세션 정보 가져오기
            session = await self._runtime.get_terminal(self._terminal_id, self._user_id)

            if session:
                context["state"]["cwd"] = session.config.working_dir
                context["state"]["shell"] = self._resolve_session_shell(session)
                context["state"]["cols"] = session.config.cols
                context["state"]["rows"] = session.config.rows
                context["state"]["status"] = session.status.value

            # 최근 출력 가져오기 (마지막 2000 바이트)
            try:
                result = await self._runtime.read_output(
                    terminal_id=self._terminal_id,
                    offset=max(0, self._stream_offset - 2000),
                    user_id=self._user_id,
                )
                if result:
                    data, _ = result
                    last_output = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
                    # 마지막 50줄만
                    lines = last_output.split("\n")
                    context["state"]["last_output"] = "\n".join(lines[-50:])
            except Exception as e:
                logger.warning(f"Failed to get last output: {e}")

            # 터미널은 스크린샷 불필요
            context["screenshot_base64"] = None

            # 포커스 요소: 터미널 입력 자체
            context["focus_element"] = {
                "element_id": "terminal_input",
                "element_type": "terminal",
                "current_value": None,  # 터미널은 현재 입력 없음
                "placeholder": f"$ (cwd: {session.config.working_dir if session else 'unknown'})",
            }

        except Exception as e:
            logger.error(f"Failed to build binding context: {e}")

        return context

    async def apply_binding_output_async(self, payload: Any, payload_type: str = "text") -> bool:
        """
        Binding AI 결과를 Terminal에 적용 (비동기).

        명령어를 터미널에 입력합니다.

        Args:
            payload: AI가 생성한 명령어
            payload_type: 값 타입

        Returns:
            bool: 적용 성공 여부
        """
        if not self._runtime or not self._terminal_id or not self._user_id:
            return False

        try:
            if payload_type == "text":
                # 명령어를 터미널에 입력 (자동 실행하지 않음 - 사용자가 Enter)
                if isinstance(payload, str):
                    command = payload
                elif isinstance(payload, (bytes, bytearray, memoryview)):
                    command = bytes(payload).decode("utf-8", errors="replace")
                else:
                    logger.warning(
                        "[TerminalBinding] Unsupported payload type for command injection: %s",
                        type(payload).__name__,
                    )
                    return False

                success = await self._runtime.send_input(
                    terminal_id=self._terminal_id,
                    data=command,
                    user_id=self._user_id,
                )

                logger.info(f"[TerminalBinding] Applied command: {command[:50]}...")
                return success

            else:
                logger.warning(f"Unsupported payload type for terminal: {payload_type}")
                return False

        except Exception as e:
            logger.error(f"Failed to apply binding output: {e}")
            return False
