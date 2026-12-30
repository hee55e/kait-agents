"""Line-level output watch for background shell commands (``notify_pattern``).

A background command started with ``notify_pattern`` wakes its parent execution
while it is still running: every complete stdout/stderr line matching the
pattern is delivered as a ``shell_output_match`` journal fact. Matches that
arrive close together are coalesced into one notification, and the number of
notifications per command is bounded by ``notify_limit`` so a noisy process
cannot flood the parent session. The terminal result is never delivered here;
it stays owned by the ``shell_background_task`` terminal fact.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_NOTIFY_LIMIT = 10
MAX_NOTIFY_LIMIT = 100
MAX_NOTIFY_PATTERN_CHARS = 500
MAX_MATCH_LINE_CHARS = 2000
MAX_LINES_PER_NOTIFICATION = 20
MAX_PARTIAL_LINE_CHARS = 64_000
NOTIFICATION_COALESCE_SECONDS = 0.5

ShellOutputMatchEmitter = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class ShellOutputWatchSpec:
    pattern_text: str
    pattern: re.Pattern[str]
    limit: int


def parse_shell_output_watch_spec(args: dict[str, Any]) -> tuple[ShellOutputWatchSpec | None, str | None]:
    """Return ``(spec, None)``, ``(None, None)`` when unused, or ``(None, error)``."""

    raw_pattern = args.get("notify_pattern")
    raw_limit = args.get("notify_limit")
    if raw_pattern in (None, ""):
        if raw_limit is not None:
            return None, "notify_limit requires notify_pattern"
        return None, None
    if not isinstance(raw_pattern, str):
        return None, "notify_pattern must be a string"
    if len(raw_pattern) > MAX_NOTIFY_PATTERN_CHARS:
        return None, f"notify_pattern must be at most {MAX_NOTIFY_PATTERN_CHARS} characters"
    try:
        pattern = re.compile(raw_pattern)
    except re.error as exc:
        return None, f"Invalid notify_pattern regex: {exc}"
    if raw_limit is None:
        limit = DEFAULT_NOTIFY_LIMIT
    elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        return None, "notify_limit must be an integer"
    else:
        limit = raw_limit
    if limit < 1 or limit > MAX_NOTIFY_LIMIT:
        return None, f"notify_limit must be between 1 and {MAX_NOTIFY_LIMIT}"
    return ShellOutputWatchSpec(pattern_text=raw_pattern, pattern=pattern, limit=limit), None


class ShellOutputWatch:
    """Per-command matcher that turns decoded output chunks into notifications."""

    def __init__(
        self,
        *,
        command_id: str,
        spec: ShellOutputWatchSpec,
        emit: ShellOutputMatchEmitter,
        coalesce_seconds: float = NOTIFICATION_COALESCE_SECONDS,
    ) -> None:
        self._command_id = command_id
        self._spec = spec
        self._emit = emit
        self._coalesce_seconds = max(0.0, float(coalesce_seconds))
        self._partial_lines: dict[str, str] = {}
        self._pending: list[dict[str, str]] = []
        self._reserved_notifications = 0
        self._sent_notifications = 0
        self._matched_lines = 0
        self._suppressed_lines = 0
        self._last_error: str | None = None
        self._closed = False
        self._close_requested = asyncio.Event()
        self._emit_lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None

    def feed(self, stream: str, text: str) -> None:
        """Consume one decoded chunk; chunks may split lines anywhere."""

        if self._closed or not text:
            return
        *complete_lines, remainder = (self._partial_lines.get(stream, "") + text).split("\n")
        if len(remainder) > MAX_PARTIAL_LINE_CHARS:
            complete_lines.append(remainder)
            remainder = ""
        self._partial_lines[stream] = remainder
        for line in complete_lines:
            self._consider_line(stream, line)
        self._schedule_flush()

    async def close(self) -> None:
        """Flush trailing partial lines and pending matches before the terminal fact."""

        if self._closed:
            return
        for stream, remainder in list(self._partial_lines.items()):
            if remainder:
                self._consider_line(stream, remainder)
        self._partial_lines.clear()
        self._closed = True
        self._close_requested.set()
        flush_task = self._flush_task
        if flush_task is not None:
            await asyncio.gather(flush_task, return_exceptions=True)
        await self._flush()

    def summary(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "notify_pattern": self._spec.pattern_text,
            "notify_limit": self._spec.limit,
            "matched_lines": self._matched_lines,
            "notifications_sent": self._sent_notifications,
            "suppressed_lines": self._suppressed_lines,
        }
        if self._last_error:
            summary["last_error"] = self._last_error
        return summary

    def _consider_line(self, stream: str, line: str) -> None:
        # Progress bars redraw with carriage returns; the visible text is the last segment.
        visible = line.rstrip("\r").rsplit("\r", 1)[-1][:MAX_MATCH_LINE_CHARS]
        if not self._spec.pattern.search(visible):
            return
        self._matched_lines += 1
        if not self._pending:
            if self._reserved_notifications >= self._spec.limit:
                self._suppressed_lines += 1
                return
            self._reserved_notifications += 1
        elif len(self._pending) >= MAX_LINES_PER_NOTIFICATION:
            self._suppressed_lines += 1
            return
        self._pending.append({"stream": stream, "text": visible})

    def _schedule_flush(self) -> None:
        if self._pending and self._flush_task is None and not self._closed:
            self._flush_task = asyncio.get_running_loop().create_task(self._flush_after_coalesce_window())

    async def _flush_after_coalesce_window(self) -> None:
        try:
            await asyncio.wait_for(self._close_requested.wait(), timeout=self._coalesce_seconds)
        except TimeoutError:
            pass
        self._flush_task = None
        await self._flush()
        self._schedule_flush()

    async def _flush(self) -> None:
        async with self._emit_lock:
            if not self._pending:
                return
            lines, self._pending = self._pending, []
            notification_seq = self._sent_notifications + 1
            payload = {
                "command_id": self._command_id,
                "pattern": self._spec.pattern_text,
                "notify_limit": self._spec.limit,
                "notification_seq": notification_seq,
                "lines": lines,
                "matched_lines_total": self._matched_lines,
                "suppressed_lines": self._suppressed_lines,
            }
            try:
                await self._emit(payload)
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "[ShellOutputWatch] match notification failed for %s: %s",
                    self._command_id,
                    self._last_error,
                )
                return
            self._sent_notifications = notification_seq


__all__ = [
    "DEFAULT_NOTIFY_LIMIT",
    "MAX_NOTIFY_LIMIT",
    "ShellOutputMatchEmitter",
    "ShellOutputWatch",
    "ShellOutputWatchSpec",
    "parse_shell_output_watch_spec",
]
