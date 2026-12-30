"""
TerminalRuntimeService - Singleton managing all terminal sessions.

UI-independent terminal process management with:
- User-scoped terminal pools (isolation)
- TTL-based auto-cleanup
- Output buffering for reconnection
- Process survival independent of frontend
"""

import asyncio
import logging
import sys
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Optional
from uuid import UUID, uuid4

if sys.platform != "win32":
    import fcntl
    import struct
    import termios

from .ansi_parser import ANSIMode, ANSIParser
from .runtime_parts import (
    TerminalCapacityError,
    TerminalRuntimeConfig,
    TerminalSpawnError,
    UserTerminalPool,
    build_runtime_stats,
)
from .session import TerminalConfig, TerminalSession, TerminalStatus

logger = logging.getLogger(__name__)


class TerminalRuntimeService:
    """
    Singleton service managing all terminal sessions.

    Features:
    - User-scoped terminal pools (isolation)
    - TTL-based auto-cleanup
    - Output buffering for reconnection
    - Process survival independent of frontend

    Pattern reference: UserMCPManager from kait_os_main/tools/handlers/mcp/user_mcp_handler.py
    """

    _instance: Optional["TerminalRuntimeService"] = None
    _lock = asyncio.Lock()

    def __new__(cls, *args, **kwargs):
        """Singleton pattern."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, config: TerminalRuntimeConfig | None = None):
        """Initialize runtime service (only once due to singleton)."""
        if self._initialized:
            return

        self.config = config or TerminalRuntimeConfig()

        # User pools: user_id -> UserTerminalPool
        self._user_pools: dict[UUID, UserTerminalPool] = {}

        # All sessions for quick lookup: terminal_id -> TerminalSession
        self._sessions: dict[UUID, TerminalSession] = {}

        # Locks per terminal for concurrent access
        self._session_locks: dict[UUID, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._send_locks: dict[UUID, asyncio.Lock] = defaultdict(asyncio.Lock)

        # ANSI parser (shared)
        self._ansi_parser = ANSIParser()

        # Cleanup task
        self._cleanup_task: asyncio.Task | None = None
        self._shutdown = False
        self._lifecycle_lock = asyncio.Lock()

        self._initialized = True
        logger.info("TerminalRuntimeService initialized")

    async def start(self) -> None:
        """Start the runtime service (cleanup task)."""
        async with self._lifecycle_lock:
            if self._cleanup_task is None or self._cleanup_task.done():
                self._shutdown = False
                self._cleanup_task = asyncio.create_task(self._cleanup_loop())
                logger.info("Terminal cleanup task started")

    async def stop(self) -> None:
        """Stop the runtime service and clean up all terminals."""
        async with self._lifecycle_lock:
            self._shutdown = True

            cleanup_task = self._cleanup_task
            if cleanup_task:
                cleanup_task.cancel()
                try:
                    await cleanup_task
                except asyncio.CancelledError:
                    pass
                finally:
                    if self._cleanup_task is cleanup_task:
                        self._cleanup_task = None

            # Close all terminals
            for terminal_id in list(self._sessions.keys()):
                try:
                    await self.close_terminal(terminal_id, force=True)
                except Exception as e:
                    logger.error(f"Error closing terminal {terminal_id}: {e}")

            logger.info("TerminalRuntimeService stopped")

    async def _cleanup_loop(self) -> None:
        """Periodic cleanup of expired terminals."""
        while not self._shutdown:
            try:
                await asyncio.sleep(self.config.cleanup_interval)
                await self._cleanup_expired()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cleanup loop error: {e}")

    async def _cleanup_expired(self) -> int:
        """Clean up expired terminals. Returns count of cleaned terminals."""
        now = time.time()
        expired: list[UUID] = []

        for terminal_id, session in self._sessions.items():
            # Check TTL
            idle_time = now - session.last_activity
            if idle_time > self.config.terminal_ttl_seconds:
                expired.append(terminal_id)
                logger.info(f"Terminal {terminal_id} expired (idle {idle_time:.0f}s)")

            # Clean up already exited terminals after some time
            if session.status in (TerminalStatus.EXITED, TerminalStatus.ERROR):
                if session.exited_at and (now - session.exited_at) > 300:  # 5 min
                    expired.append(terminal_id)

        for terminal_id in expired:
            try:
                await self.close_terminal(terminal_id, force=True)
            except Exception as e:
                logger.error(f"Error cleaning up terminal {terminal_id}: {e}")

        if expired:
            logger.info(f"Cleaned up {len(expired)} expired terminals")

        return len(expired)

    def _get_user_pool(self, user_id: UUID) -> UserTerminalPool:
        """Get or create user's terminal pool."""
        if user_id not in self._user_pools:
            self._user_pools[user_id] = UserTerminalPool(
                user_id=user_id, max_terminals=self.config.max_terminals_per_user
            )
        return self._user_pools[user_id]

    async def spawn_terminal(
        self,
        user_id: UUID,
        config: TerminalConfig | None = None,
        terminal_id: UUID | None = None,
    ) -> TerminalSession:
        """
        Spawn a new terminal for user.

        Args:
            user_id: Owner user ID
            config: Terminal configuration
            terminal_id: Optional specific ID (for resumption)

        Returns:
            TerminalSession if successful

        Raises:
            TerminalCapacityError: When user terminal pool is full
            TerminalSpawnError: When process fails to start
        """
        pool = self._get_user_pool(user_id)

        # Check capacity
        if pool.count >= self.config.max_terminals_per_user:
            logger.warning(f"User {user_id} at terminal capacity ({pool.count})")
            raise TerminalCapacityError("Terminal limit reached. Close existing terminals first.")

        # Create session
        tid = terminal_id or uuid4()
        session = TerminalSession(
            terminal_id=tid,
            user_id=user_id,
            config=config,
            buffer_size=self.config.buffer_size,
        )

        # Add to pool
        if not pool.add(session):
            return None

        self._sessions[tid] = session

        # Start the process
        success = await session.spawn()
        if not success:
            pool.remove(tid)
            del self._sessions[tid]
            reason = session.last_error or "Unknown error while starting terminal process."
            raise TerminalSpawnError(f"Terminal spawn failed: {reason}")

        logger.info(f"Spawned terminal {tid} for user {user_id}")
        return session

    async def get_terminal(
        self,
        terminal_id: UUID,
        user_id: UUID | None = None,
    ) -> TerminalSession | None:
        """
        Get terminal by ID.

        Args:
            terminal_id: Terminal ID
            user_id: Optional user ID for authorization check

        Returns:
            TerminalSession if found and authorized
        """
        session = self._sessions.get(terminal_id)

        if session and user_id and session.user_id != user_id:
            logger.warning(f"User {user_id} attempted to access terminal {terminal_id} owned by {session.user_id}")
            return None

        return session

    @staticmethod
    def _payload_size(payload: str | bytes) -> int:
        if isinstance(payload, bytes):
            return len(payload)
        return len(str(payload).encode("utf-8"))

    def _payload_exceeds_limit(self, terminal_id: UUID, payload: str | bytes) -> bool:
        if self.config.max_input_size <= 0:
            return False
        payload_size = self._payload_size(payload)
        if payload_size > self.config.max_input_size:
            logger.warning(f"Input too large for terminal {terminal_id}: {payload_size} bytes")
            return True
        return False

    async def send_input(
        self,
        terminal_id: UUID,
        data: str,
        user_id: UUID | None = None,
    ) -> bool:
        """
        Send line/text-mode input to terminal.

        Args:
            terminal_id: Terminal ID
            data: Input data
            user_id: Optional user ID for authorization

        Returns:
            True if sent successfully
        """
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        if self._payload_exceeds_limit(terminal_id, data):
            return False

        async with self._send_locks[terminal_id]:
            return await session.send(data)

    async def send_raw_input(
        self,
        terminal_id: UUID,
        data: str,
        user_id: UUID | None = None,
    ) -> bool:
        """Send raw string input without line-mode normalization."""
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        if self._payload_exceeds_limit(terminal_id, data):
            return False

        async with self._send_locks[terminal_id]:
            return await session.send_raw(data)

    async def send_bytes(
        self,
        terminal_id: UUID,
        payload: bytes,
        user_id: UUID | None = None,
    ) -> bool:
        """Send raw bytes to terminal when supported by the backend."""
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        if self._payload_exceeds_limit(terminal_id, payload):
            return False

        async with self._send_locks[terminal_id]:
            return await session.send_bytes(payload)

    async def send_key(
        self,
        terminal_id: UUID,
        key: str,
        *,
        repeat: int = 1,
        user_id: UUID | None = None,
    ) -> bool:
        """Send a named raw keyboard key/chord to the terminal PTY."""
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        async with self._send_locks[terminal_id]:
            return await session.send_key(key, repeat=repeat)

    async def read_output(
        self,
        terminal_id: UUID,
        offset: int = 0,
        wait_ms: int = 0,
        user_id: UUID | None = None,
    ) -> tuple | None:
        """
        Read buffered output from terminal.

        Args:
            terminal_id: Terminal ID
            offset: Starting offset
            wait_ms: Wait up to N ms for new output before reading
            user_id: Optional user ID for authorization

        Returns:
            (data, next_offset) or None if not found
        """
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return None

        try:
            safe_offset = max(0, int(offset))
        except (TypeError, ValueError):
            safe_offset = 0

        try:
            wait_limit = max(1000, min(int(getattr(self.config, "max_wait_ms", 300000)), 300000))
        except (TypeError, ValueError):
            wait_limit = 300000

        try:
            safe_wait_ms = max(0, min(int(wait_ms), wait_limit))
        except (TypeError, ValueError):
            safe_wait_ms = 0

        if safe_wait_ms > 0:
            await session.wait_for_output_since(safe_offset, safe_wait_ms)

        return await session.read_from(safe_offset)

    async def stream_output(
        self,
        terminal_id: UUID,
        offset: int = 0,
        ansi_mode: ANSIMode = ANSIMode.INTERPRETED,
        user_id: UUID | None = None,
        client_id: str | None = None,
    ) -> AsyncIterator[dict]:
        """
        Stream terminal output as events.

        Yields SSE-compatible event dictionaries:
        - {"event": "terminal_output", "data": {...}}
        - {"event": "terminal_exit", "data": {...}}
        - {"event": "terminal_reconnect", "data": {...}}

        Args:
            terminal_id: Terminal ID
            offset: Starting offset for reconnection
            ansi_mode: ANSI parsing mode
            user_id: Optional user ID for authorization
            client_id: Optional client ID for tracking
        """
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            yield {
                "event": "terminal_error",
                "data": {"message": "Terminal not found", "terminal_id": str(terminal_id)},
            }
            return

        # Register client
        cid = client_id or str(uuid4())
        session.add_client(cid)
        parser_context_key = f"stream:{terminal_id}:{cid}"

        try:
            # Send buffered data first (offset=0 means replay from beginning).
            if offset >= 0:
                data, new_offset = await session.read_from(offset)
                if data:
                    parsed = self._ansi_parser.parse(
                        data,
                        ansi_mode,
                        context_key=parser_context_key if ansi_mode == ANSIMode.PLAIN_TEXT else None,
                        columns=int(session.config.cols),
                        rows=int(session.config.rows),
                        offset=offset if ansi_mode == ANSIMode.PLAIN_TEXT else None,
                    )
                    yield {
                        "event": "terminal_reconnect",
                        "data": {
                            "terminal_id": str(terminal_id),
                            "data": parsed.decode("utf-8", errors="replace") if isinstance(parsed, bytes) else parsed,
                            "offset": new_offset,
                            "ansi_mode": ansi_mode.value,
                        },
                    }

            # Stream live output
            while session.is_alive or not session._output_queue.empty():
                try:
                    event = await asyncio.wait_for(session.get_output_event(), timeout=30.0)

                    if event is None:
                        # Stream ended
                        break

                    data, is_stderr, event_offset = event
                    parsed = self._ansi_parser.parse(
                        data,
                        ansi_mode,
                        context_key=parser_context_key if ansi_mode == ANSIMode.PLAIN_TEXT else None,
                        columns=int(session.config.cols),
                        rows=int(session.config.rows),
                        offset=event_offset if ansi_mode == ANSIMode.PLAIN_TEXT else None,
                    )

                    yield {
                        "event": "terminal_output",
                        "data": {
                            "terminal_id": str(terminal_id),
                            "data": parsed.decode("utf-8", errors="replace") if isinstance(parsed, bytes) else parsed,
                            "offset": event_offset + len(data),
                            "is_stderr": is_stderr,
                            "ansi_mode": ansi_mode.value,
                        },
                    }

                except TimeoutError:
                    # Send keepalive
                    yield {"event": "terminal_keepalive", "data": {"terminal_id": str(terminal_id)}}

            # Send exit event
            yield {
                "event": "terminal_exit",
                "data": {
                    "terminal_id": str(terminal_id),
                    "exit_code": session.exit_code,
                    "status": session.status.value,
                },
            }

        finally:
            session.remove_client(cid)
            try:
                self._ansi_parser.clear_plain_text_state(parser_context_key)
            except Exception:
                logger.debug("Terminal parser state cleanup failed", exc_info=True)

    async def close_terminal(
        self,
        terminal_id: UUID,
        user_id: UUID | None = None,
        force: bool = False,
    ) -> bool:
        """
        Close terminal.

        Args:
            terminal_id: Terminal ID
            user_id: Optional user ID for authorization
            force: Kill immediately if True

        Returns:
            True if closed successfully
        """
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        async with self._session_locks[terminal_id]:
            await session.close(force=force)
            try:
                self._ansi_parser.clear_plain_text_state_by_prefix(f"stream:{terminal_id}:")
                self._ansi_parser.clear_plain_text_state(f"{session.user_id}:{terminal_id}")
            except Exception:
                logger.debug(
                    "Terminal parser state cleanup failed while closing %s",
                    terminal_id,
                    exc_info=True,
                )

            # Remove from pool
            pool = self._user_pools.get(session.user_id)
            if pool:
                pool.remove(terminal_id)

            # Remove from sessions
            self._sessions.pop(terminal_id, None)
            self._session_locks.pop(terminal_id, None)
            self._send_locks.pop(terminal_id, None)

        logger.info(f"Closed terminal {terminal_id}")
        return True

    async def list_terminals(
        self,
        user_id: UUID,
    ) -> list[dict]:
        """
        List user's terminals.

        Args:
            user_id: User ID

        Returns:
            List of terminal info dictionaries
        """
        pool = self._user_pools.get(user_id)
        if not pool:
            return []

        return [session.to_dict() for session in pool.list_all()]

    async def resize_terminal(
        self,
        terminal_id: UUID,
        cols: int,
        rows: int,
        user_id: UUID | None = None,
    ) -> bool:
        """
        Resize terminal.

        Note: Full PTY resize requires platform-specific implementation.
        This updates config for informational purposes.

        Args:
            terminal_id: Terminal ID
            cols: New column count
            rows: New row count
            user_id: Optional user ID for authorization

        Returns:
            True if resized
        """
        session = await self.get_terminal(terminal_id, user_id)
        if not session:
            return False

        session.config.cols = cols
        session.config.rows = rows
        session.last_activity = time.time()

        # Real PTY resize
        try:
            if sys.platform == "win32":
                # pywinpty resize (API differs by version/object shape)
                if hasattr(session, "_pty_proc") and session._pty_proc:
                    resized = self._resize_windows_pty(session._pty_proc, cols=cols, rows=rows)
                    if not resized:
                        logger.warning(
                            "Failed to resize PTY for terminal %s: unsupported PTY resize API on %s",
                            terminal_id,
                            type(session._pty_proc).__name__,
                        )
            else:
                # Unix ioctl resize
                if hasattr(session, "_master_fd") and session._master_fd is not None:
                    winsize = struct.pack("HHHH", rows, cols, 0, 0)
                    fcntl.ioctl(session._master_fd, termios.TIOCSWINSZ, winsize)
        except Exception as e:
            logger.warning(f"Failed to resize PTY for terminal {terminal_id}: {e}")

        return True

    @staticmethod
    def _resize_windows_pty(pty_proc: object, cols: int, rows: int) -> bool:
        """
        Resize Windows PTY across known API variants.

        Supported patterns:
        - PtyProcess.setwinsize(rows, cols)  (pywinpty PtyProcess)
        - PTY.set_size(cols, rows)           (native PTY object)
        - PtyProcess.pty.set_size(cols, rows)
        """
        if hasattr(pty_proc, "setwinsize"):
            pty_proc.setwinsize(rows, cols)
            return True

        if hasattr(pty_proc, "set_size"):
            pty_proc.set_size(cols, rows)
            return True

        inner_pty = getattr(pty_proc, "pty", None)
        if inner_pty and hasattr(inner_pty, "set_size"):
            inner_pty.set_size(cols, rows)
            return True

        return False

    def get_stats(self) -> dict:
        """Get service statistics."""
        return build_runtime_stats(
            config=self.config,
            sessions=self._sessions,
            user_pool_count=len(self._user_pools),
        )


# Global instance getter
_runtime_service: TerminalRuntimeService | None = None


def get_terminal_runtime(config: TerminalRuntimeConfig | None = None) -> TerminalRuntimeService:
    """Get or create the terminal runtime service singleton."""
    global _runtime_service
    if _runtime_service is None:
        _runtime_service = TerminalRuntimeService(config)
    return _runtime_service
