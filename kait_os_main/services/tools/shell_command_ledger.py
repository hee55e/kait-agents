from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.shell_result_semantics import (
    SHELL_FINAL_STATUS_SET,
    derive_shell_terminal_status,
    resolve_shell_command_success,
)
from kait_os_main.db_models import database as db_runtime
from kait_os_main.db_models.shell_command_event import ShellCommandEvent
from kait_os_main.db_models.shell_command_state import ShellCommandState
from kait_os_main.services.tools.shell_process_identity import process_identity_alive


_STREAM_EVENT_TYPES = {"stdout_chunk", "stderr_chunk"}
_STDIN_CONTROL_EVENT_TYPES = {"stdin_requested", "stdin_claimed", "stdin_applied", "stdin_failed"}


class ShellCommandLedgerService:
    """Durable owner for shell background command state and append-only events."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession] | None = None,
        owner_instance_id: str,
        lease_seconds: int = 30,
        output_tail_chars: int = 200000,
    ) -> None:
        self._session_factory = session_factory or db_runtime.AsyncSessionLocal
        self._owner_instance_id = str(owner_instance_id or "").strip() or "shell-command-ledger"
        self._lease_seconds = max(5, int(lease_seconds))
        self._output_tail_chars = max(1024, int(output_tail_chars))

    @asynccontextmanager
    async def _session_scope(self):
        session = self._session_factory()
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    @staticmethod
    def _utcnow() -> datetime:
        return datetime.now(timezone.utc)

    def _lease_expires_at(self, now: datetime | None = None) -> datetime:
        started = now or self._utcnow()
        return started + timedelta(seconds=self._lease_seconds)

    @staticmethod
    def _aware_datetime(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _timestamp(cls, value: datetime | None) -> float | None:
        normalized = cls._aware_datetime(value)
        if normalized is None:
            return None
        return normalized.timestamp()

    @staticmethod
    def _copy_json(value: Any) -> Any:
        if isinstance(value, (dict, list)):
            return deepcopy(value)
        return value

    def _clip_tail(self, existing: str | None, addition: str) -> str:
        text = f"{existing or ''}{addition or ''}"
        if len(text) <= self._output_tail_chars:
            return text
        return text[-self._output_tail_chars :]

    @staticmethod
    def _normalized_status(status: str | None) -> str:
        normalized = str(status or "pending").strip().lower() or "pending"
        if normalized in {"completed", "ok", "success"}:
            return "done"
        if normalized in {"error", "non_zero_exit"}:
            return "failed"
        return normalized

    @staticmethod
    def _row_matches_user(row: ShellCommandState | None, user_id: str | None) -> bool:
        if row is None or user_id is None:
            return False
        return str(row.user_id or "") == str(user_id)

    def _final_status(
        self,
        *,
        exit_code: int | None,
        command_text: str | None,
        platform: str | None,
        stderr_text: str | None,
        terminated_by_user: bool,
        timed_out: bool,
    ) -> str:
        return derive_shell_terminal_status(
            exit_code=exit_code,
            command_text=command_text,
            platform=platform,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
            timed_out=timed_out,
        )

    def _serialize_event(self, row: ShellCommandEvent) -> dict[str, Any]:
        return {
            "seq": int(row.seq),
            "stream": row.stream,
            "chunk": row.chunk or "",
            "ts": self._timestamp(row.created_at) or 0.0,
        }

    def _snapshot(self, row: ShellCommandState | None, *, durability_mode: str = "ledger") -> dict[str, Any] | None:
        if row is None:
            return None
        snapshot: dict[str, Any] = {
            "command_id": row.command_id,
            "user_id": row.user_id,
            "session_id": row.session_id,
            "ai_instance_id": row.ai_instance_id,
            "tool_name": row.tool_name,
            "action": row.action,
            "command_text": row.command_text,
            "cwd": row.cwd,
            "requested_cwd": row.requested_cwd,
            "effective_cwd": row.effective_cwd,
            "profile": row.profile,
            "platform": row.platform,
            "encoding_hint": row.encoding_hint,
            "command_hint": row.command_hint,
            "process_pid": row.process_pid,
            "process_identity": self._copy_json(row.process_identity) or None,
            "process_tree": self._copy_json(row.process_tree) or None,
            "status": row.status,
            "exit_code": row.exit_code,
            "command_success": row.command_success,
            "terminated_by_user": bool(row.terminated_by_user),
            "timed_out": bool(row.timed_out),
            "owner_instance_id": row.owner_instance_id,
            "lease_expires_at": self._timestamp(row.lease_expires_at),
            "started_at": self._timestamp(row.started_at),
            "finished_at": self._timestamp(row.finished_at),
            "created_at": self._timestamp(row.created_at),
            "updated_at": self._timestamp(row.updated_at),
            "capture_path": row.capture_path,
            "capture_error": row.capture_error,
            "shell_classification": self._copy_json(row.shell_classification) or None,
            "shell_validation": self._copy_json(row.shell_validation) or None,
            "shell_ui": self._copy_json(row.shell_ui) or None,
            "shell_sandbox": self._copy_json(row.shell_sandbox) or None,
            "stdout_tail": row.stdout_tail or "",
            "stderr_tail": row.stderr_tail or "",
            "seq_next": int(row.seq_next or 0),
            "base_seq": int(row.base_seq or 0),
            "durability_mode": durability_mode,
        }
        return snapshot

    async def create_started_command(
        self,
        *,
        command_id: str,
        command_text: str,
        requested_cwd: str | None,
        effective_cwd: str | None,
        profile: str | None,
        platform: str | None,
        encoding_hint: str | None,
        command_hint: str | None,
        capture_path: str | None,
        capture_error: str | None,
        shell_classification: dict[str, Any] | None,
        shell_validation: dict[str, Any] | None,
        shell_ui: dict[str, Any] | None,
        shell_sandbox: dict[str, Any] | None,
        user_id: str | None,
        session_id: str | None,
        ai_instance_id: str | None,
        tool_name: str = "shell",
        action: str = "run",
        process_pid: int | None = None,
        process_identity: dict[str, Any] | None = None,
        process_tree: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = self._utcnow()
        async with self._session_scope() as session:
            row = ShellCommandState(
                command_id=command_id,
                user_id=user_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                tool_name=tool_name,
                action=action,
                command_text=command_text,
                cwd=effective_cwd or requested_cwd,
                requested_cwd=requested_cwd,
                effective_cwd=effective_cwd,
                profile=profile,
                platform=platform,
                encoding_hint=encoding_hint,
                command_hint=command_hint,
                process_pid=process_pid,
                process_identity=self._copy_json(process_identity),
                process_tree=self._copy_json(process_tree),
                status="running",
                exit_code=None,
                command_success=False,
                terminated_by_user=False,
                timed_out=False,
                owner_instance_id=self._owner_instance_id,
                lease_expires_at=self._lease_expires_at(now),
                started_at=now,
                finished_at=None,
                capture_path=capture_path,
                capture_error=capture_error,
                shell_classification=self._copy_json(shell_classification),
                shell_validation=self._copy_json(shell_validation),
                shell_ui=self._copy_json(shell_ui),
                shell_sandbox=self._copy_json(shell_sandbox),
                stdout_tail="",
                stderr_tail="",
                seq_next=2,
                base_seq=0,
            )
            session.add(row)
            session.add_all(
                [
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=0,
                        event_type="command_created",
                        payload={
                            "status": "pending",
                            "tool_name": tool_name,
                            "action": action,
                            "owner_instance_id": self._owner_instance_id,
                        },
                    ),
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=1,
                        event_type="command_started",
                        payload={
                            "status": "running",
                            "process_pid": process_pid,
                            "process_identity": self._copy_json(process_identity),
                            "process_tree": self._copy_json(process_tree),
                            "owner_instance_id": self._owner_instance_id,
                        },
                    ),
                ]
            )
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row) or {"command_id": command_id, "status": "running", "durability_mode": "ledger"}

    async def renew_lease(
        self,
        command_id: str,
        *,
        user_id: str,
        owner_instance_id: str | None = None,
        event_type: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None
            if row.status in SHELL_FINAL_STATUS_SET:
                return self._snapshot(row)
            owner = str(owner_instance_id or self._owner_instance_id or "").strip() or self._owner_instance_id
            row.owner_instance_id = owner
            row.lease_expires_at = self._lease_expires_at()
            if event_type:
                seq = int(row.seq_next or 0)
                session.add(
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=seq,
                        event_type=event_type,
                        payload=self._copy_json(payload) or {"owner_instance_id": owner},
                    )
                )
                row.seq_next = seq + 1
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def append_stream_chunk(
        self,
        command_id: str,
        *,
        user_id: str,
        stream: str,
        chunk: str,
    ) -> dict[str, Any] | None:
        event_type = "stderr_chunk" if str(stream).strip().lower() == "stderr" else "stdout_chunk"
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None
            seq = int(row.seq_next or 0)
            session.add(
                ShellCommandEvent(
                    command_id=command_id,
                    seq=seq,
                    event_type=event_type,
                    stream=stream,
                    chunk=chunk,
                    payload=None,
                )
            )
            row.seq_next = seq + 1
            if event_type == "stderr_chunk":
                row.stderr_tail = self._clip_tail(row.stderr_tail, chunk)
            else:
                row.stdout_tail = self._clip_tail(row.stdout_tail, chunk)
            if row.status not in SHELL_FINAL_STATUS_SET:
                row.owner_instance_id = self._owner_instance_id
                row.lease_expires_at = self._lease_expires_at()
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def append_control_request(
        self,
        command_id: str,
        *,
        user_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        applied_event_type: str | None = None,
        applied_payload: dict[str, Any] | None = None,
        renew_lease: bool = False,
        append_request: bool = True,
    ) -> dict[str, Any] | None:
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None
            if append_request:
                seq = int(row.seq_next or 0)
                session.add(
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=seq,
                        event_type=event_type,
                        payload=self._copy_json(payload),
                    )
                )
                row.seq_next = seq + 1
            if applied_event_type:
                applied_seq = int(row.seq_next or 0)
                session.add(
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=applied_seq,
                        event_type=applied_event_type,
                        payload=self._copy_json(applied_payload),
                    )
                )
                row.seq_next = applied_seq + 1
            if renew_lease and row.status not in SHELL_FINAL_STATUS_SET:
                row.owner_instance_id = self._owner_instance_id
                row.lease_expires_at = self._lease_expires_at()
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def claim_pending_stdin_request(
        self,
        command_id: str,
        *,
        user_id: str,
        owner_instance_id: str,
    ) -> dict[str, Any] | None:
        """Atomically claim the next stdin request addressed to the live process owner."""
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id, with_for_update=True)
            if not self._row_matches_user(row, user_id) or row.status in SHELL_FINAL_STATUS_SET:
                return None
            if str(row.owner_instance_id or "") != str(owner_instance_id or ""):
                return None

            result = await session.execute(
                select(ShellCommandEvent)
                .where(
                    ShellCommandEvent.command_id == command_id,
                    ShellCommandEvent.event_type.in_(_STDIN_CONTROL_EVENT_TYPES),
                )
                .order_by(ShellCommandEvent.seq.asc())
            )
            events = list(result.scalars().all())
            terminal_request_ids: set[str] = set()
            claimed_request_ids: set[str] = set()
            requests: list[ShellCommandEvent] = []
            for event in events:
                payload = event.payload if isinstance(event.payload, dict) else {}
                request_id = str(payload.get("request_id") or "").strip()
                if not request_id:
                    continue
                if event.event_type in {"stdin_applied", "stdin_failed"}:
                    terminal_request_ids.add(request_id)
                elif event.event_type == "stdin_claimed":
                    claimed_request_ids.add(request_id)
                elif event.event_type == "stdin_requested":
                    requests.append(event)

            for event in requests:
                payload = event.payload if isinstance(event.payload, dict) else {}
                request_id = str(payload.get("request_id") or "").strip()
                target_owner = str(payload.get("target_owner_instance_id") or "").strip()
                if (
                    not request_id
                    or target_owner != str(owner_instance_id or "")
                    or request_id in terminal_request_ids
                    or request_id in claimed_request_ids
                ):
                    continue
                seq = int(row.seq_next or 0)
                session.add(
                    ShellCommandEvent(
                        command_id=command_id,
                        seq=seq,
                        event_type="stdin_claimed",
                        payload={"request_id": request_id, "owner_instance_id": owner_instance_id},
                    )
                )
                row.seq_next = seq + 1
                row.lease_expires_at = self._lease_expires_at()
                await session.flush()
                claimed = self._copy_json(payload) or {}
                claimed["request_seq"] = int(event.seq)
                return claimed
            return None

    async def complete_stdin_request(
        self,
        command_id: str,
        *,
        user_id: str,
        owner_instance_id: str,
        request_id: str,
        applied: bool,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        """Record the terminal result of one claimed stdin request without duplicating it."""
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id, with_for_update=True)
            if not self._row_matches_user(row, user_id):
                return None
            result = await session.execute(
                select(ShellCommandEvent)
                .where(
                    ShellCommandEvent.command_id == command_id,
                    ShellCommandEvent.event_type.in_({"stdin_claimed", "stdin_applied", "stdin_failed"}),
                )
                .order_by(ShellCommandEvent.seq.asc())
            )
            claimed_by_owner = False
            for event in result.scalars().all():
                payload = event.payload if isinstance(event.payload, dict) else {}
                if str(payload.get("request_id") or "") != request_id:
                    continue
                if event.event_type in {"stdin_applied", "stdin_failed"}:
                    return self._snapshot(row)
                if event.event_type == "stdin_claimed" and str(payload.get("owner_instance_id") or "") == owner_instance_id:
                    claimed_by_owner = True
            if not claimed_by_owner:
                return None
            seq = int(row.seq_next or 0)
            event_payload: dict[str, Any] = {"request_id": request_id, "owner_instance_id": owner_instance_id}
            if error:
                event_payload["error"] = str(error)[:1000]
            session.add(
                ShellCommandEvent(
                    command_id=command_id,
                    seq=seq,
                    event_type="stdin_applied" if applied else "stdin_failed",
                    payload=event_payload,
                )
            )
            row.seq_next = seq + 1
            if applied and row.status not in SHELL_FINAL_STATUS_SET:
                row.lease_expires_at = self._lease_expires_at()
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def get_stdin_request_result(
        self,
        command_id: str,
        *,
        user_id: str,
        request_id: str,
    ) -> dict[str, Any] | None:
        """Return applied/failed evidence for a user-owned stdin request."""
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None
            result = await session.execute(
                select(ShellCommandEvent)
                .where(
                    ShellCommandEvent.command_id == command_id,
                    ShellCommandEvent.event_type.in_({"stdin_applied", "stdin_failed"}),
                )
                .order_by(ShellCommandEvent.seq.desc())
            )
            for event in result.scalars().all():
                payload = event.payload if isinstance(event.payload, dict) else {}
                if str(payload.get("request_id") or "") == request_id:
                    return {
                        "status": "applied" if event.event_type == "stdin_applied" else "failed",
                        "error": payload.get("error"),
                        "seq": int(event.seq),
                    }
            return None

    async def mark_command_finished(
        self,
        command_id: str,
        *,
        user_id: str,
        exit_code: int | None,
        terminated_by_user: bool = False,
        timed_out: bool = False,
        capture_error: str | None = None,
        process_tree: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        now = self._utcnow()
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id, with_for_update=True)
            if not self._row_matches_user(row, user_id):
                return None
            status = self._final_status(
                exit_code=exit_code,
                command_text=row.command_text,
                platform=row.platform,
                stderr_text=row.stderr_tail,
                terminated_by_user=terminated_by_user,
                timed_out=timed_out,
            )
            row.status = status
            row.exit_code = exit_code
            row.command_success = resolve_shell_command_success(
                status=status,
                exit_code=exit_code,
                command_text=row.command_text,
                platform=row.platform,
                stderr_text=row.stderr_tail,
                terminated_by_user=bool(terminated_by_user),
            )
            row.terminated_by_user = bool(terminated_by_user)
            row.timed_out = bool(timed_out)
            row.finished_at = now
            if capture_error:
                row.capture_error = capture_error
            if process_tree is not None:
                row.process_tree = self._copy_json(process_tree)
            seq = int(row.seq_next or 0)
            final_event_type = {
                "done": "command_completed",
                "failed": "command_failed",
                "timeout": "command_failed",
                "terminated": "command_terminated",
            }.get(status, "command_completed")
            session.add(
                ShellCommandEvent(
                    command_id=command_id,
                    seq=seq,
                    event_type=final_event_type,
                    payload={
                        "status": status,
                        "exit_code": exit_code,
                        "terminated_by_user": bool(terminated_by_user),
                        "timed_out": bool(timed_out),
                        "process_tree": self._copy_json(process_tree),
                    },
                )
            )
            row.seq_next = seq + 1
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def mark_lost_if_needed(
        self,
        command_id: str,
        *,
        user_id: str,
        live_process: bool,
    ) -> dict[str, Any] | None:
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id, with_for_update=True)
            if not self._row_matches_user(row, user_id):
                return None
            if row.status in SHELL_FINAL_STATUS_SET:
                return self._snapshot(row)
            if live_process or process_identity_alive(self._copy_json(row.process_identity)):
                row.owner_instance_id = self._owner_instance_id if live_process else row.owner_instance_id
                row.lease_expires_at = self._lease_expires_at()
                await session.flush()
                await session.refresh(row)
                return self._snapshot(row)
            expires_at = self._aware_datetime(row.lease_expires_at)
            if expires_at is None or expires_at > self._utcnow():
                return self._snapshot(row)
            row.status = "lost"
            row.command_success = False
            row.finished_at = self._utcnow()
            seq = int(row.seq_next or 0)
            session.add(
                ShellCommandEvent(
                    command_id=command_id,
                    seq=seq,
                    event_type="owner_lost",
                    payload={
                        "status": "lost",
                        "owner_instance_id": row.owner_instance_id,
                    },
                )
            )
            row.seq_next = seq + 1
            await session.flush()
            await session.refresh(row)
            return self._snapshot(row)

    async def get_snapshot(
        self,
        command_id: str,
        *,
        user_id: str,
        live_process: bool = False,
    ) -> dict[str, Any] | None:
        snapshot = await self.mark_lost_if_needed(command_id, user_id=user_id, live_process=live_process)
        if snapshot is not None:
            return snapshot
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None
            return self._snapshot(row)

    async def read_logs(
        self,
        command_id: str,
        *,
        user_id: str,
        cursor: int | None,
        limit: int,
    ) -> dict[str, Any] | None:
        async with self._session_scope() as session:
            row = await session.get(ShellCommandState, command_id)
            if not self._row_matches_user(row, user_id):
                return None

            count_stmt = select(func.count(ShellCommandEvent.id)).where(
                ShellCommandEvent.command_id == command_id,
                ShellCommandEvent.event_type.in_(_STREAM_EVENT_TYPES),
            )
            total_count = int((await session.execute(count_stmt)).scalar() or 0)

            if cursor is None:
                stmt = (
                    select(ShellCommandEvent)
                    .where(
                        ShellCommandEvent.command_id == command_id,
                        ShellCommandEvent.event_type.in_(_STREAM_EVENT_TYPES),
                    )
                    .order_by(ShellCommandEvent.seq.desc())
                    .limit(limit)
                )
                rows = list((await session.execute(stmt)).scalars().all())
                rows.reverse()
                mode = "tail"
                dropped_head_count = max(total_count - len(rows), 0)
            else:
                stmt = (
                    select(ShellCommandEvent)
                    .where(
                        ShellCommandEvent.command_id == command_id,
                        ShellCommandEvent.event_type.in_(_STREAM_EVENT_TYPES),
                        ShellCommandEvent.seq >= cursor,
                    )
                    .order_by(ShellCommandEvent.seq.asc())
                    .limit(limit)
                )
                rows = list((await session.execute(stmt)).scalars().all())
                mode = "cursor"
                head_stmt = select(func.count(ShellCommandEvent.id)).where(
                    ShellCommandEvent.command_id == command_id,
                    ShellCommandEvent.event_type.in_(_STREAM_EVENT_TYPES),
                    ShellCommandEvent.seq < cursor,
                )
                dropped_head_count = int((await session.execute(head_stmt)).scalar() or 0)

            logs = [self._serialize_event(item) for item in rows]
            if rows:
                cursor_next = int(rows[-1].seq) + 1
                start_seq = int(rows[0].seq)
                end_seq = int(rows[-1].seq)
            else:
                fallback_cursor = int(cursor or row.seq_next or 0)
                cursor_next = fallback_cursor
                start_seq = None
                end_seq = None
            dropped_tail_count = max(total_count - dropped_head_count - len(rows), 0)
            truncated = bool(dropped_tail_count > 0 or (cursor is None and dropped_head_count > 0))
            return {
                "logs": logs,
                "cursor_next": cursor_next,
                "truncated": truncated,
                "logs_meta": {
                    "mode": mode,
                    "requested_cursor": cursor,
                    "available_count": total_count,
                    "returned_count": len(rows),
                    "start_seq": start_seq,
                    "end_seq": end_seq,
                    "dropped_head_count": dropped_head_count,
                    "dropped_tail_count": dropped_tail_count,
                },
                "snapshot": self._snapshot(row),
            }
