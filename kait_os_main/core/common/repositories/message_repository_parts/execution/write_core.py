import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

import kait_os_main.core.runtime.service_ports as service_ports
from kait_os_main.core.common.cognitive_segment import (
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.content import UniversalContent, to_content_parts
from kait_os_main.core.common.message_actor import (
    strip_ingress_actor_from_assistant_metadata,
    with_actor_metadata,
)
from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence
from kait_os_main.core.common.observability import emit_execution_trace, record_latency_probe
from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    build_projection_coverage_receipt,
    is_synthetic_meta_separator_row,
    project_durable_turn_rows,
    reconcile_canonical_turn_transcript,
    require_verified_projection_coverage,
)
from kait_os_main.core.common.token_usage import (
    build_token_grid_payload,
    build_token_usage_payload,
    extract_observed_usage_from_metadata,
    extract_usage_from_metadata,
    normalize_observed_usage_payload,
    usage_has_observed_io,
    usage_is_total_only,
)
from kait_os_main.core.common.tool_turn_repair import (
    normalize_tool_turn_id,
    repair_canonical_tool_turn_transcript,
)
from kait_os_main.core.config import Config
from kait_os_main.core.runtime.service_ports import normalize_canonical_turn_transcript
from kait_os_main.db_models.models import ChatMessage
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

logger = logging.getLogger(__name__)

_PENDING_SESSION_TURN_SEARCH_PROJECTION_REFRESHES_KEY = "kait_pending_session_turn_search_projection_refreshes"
# Turn-level usage payloads are owned by the assistant boundary. Tool rows keep
# the row identity keys (assistant_boundary_id, execution_id, ...) but must not
# carry the usage payload itself: every recursion checkpoint re-projects the
# turn block and the append-only merge never removes keys, so a tool row that
# happened to be last once would keep a permanent copy.
_NON_ASSISTANT_TURN_USAGE_KEYS = ("token_usage", "billing")
_RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS: set[asyncio.Task[Any]] = set()
_RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS_BY_KEY: dict[str, asyncio.Task[Any]] = {}
_DIRTY_SESSION_TURN_SEARCH_PROJECTION_REFRESHES: dict[str, dict[str, Any]] = {}

def _normalize_projection_refresh_selector(selector: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(selector, dict):
        return {}
    normalized: dict[str, str] = {}
    for key, value in selector.items():
        if key not in {"execution_id", "turn_id", "trace_key"}:
            continue
        if value in (None, ""):
            continue
        value_text = str(value).strip()
        if value_text:
            normalized[key] = value_text
    return normalized


def _session_turn_search_projection_refresh_key(
    *,
    session_id: UUID | str | None,
    selector: dict[str, Any] | None,
) -> str | None:
    session_id_text = str(session_id or "").strip()
    normalized_selector = _normalize_projection_refresh_selector(selector)
    if not session_id_text or not normalized_selector:
        return None
    return f"{session_id_text}:{tuple(sorted(normalized_selector.items()))}"


def _queue_session_turn_search_projection_refresh(
    db: Any,
    *,
    session_id: UUID,
    selector: dict[str, Any],
) -> bool:
    """Queue derived search projection refresh until the owning DB transaction commits.

    The projection is a read model. Running it inside the hot persistence
    transaction with ``asyncio.wait_for`` can cancel an in-flight DB operation and
    leave the SQLAlchemy connection in ``PendingRollbackError`` state. Queueing
    it on the sync-session ``after_commit`` hook keeps canonical turn durability
    as the owner and lets the projection refresh use an isolated transaction
    after committed rows are visible.
    """
    normalized_selector = _normalize_projection_refresh_selector(selector)
    if not normalized_selector:
        return False

    sync_session = getattr(db, "sync_session", None)
    info = getattr(sync_session, "info", None)
    if not isinstance(info, dict):
        return False

    pending = info.setdefault(_PENDING_SESSION_TURN_SEARCH_PROJECTION_REFRESHES_KEY, {})
    if not isinstance(pending, dict):
        pending = {}
        info[_PENDING_SESSION_TURN_SEARCH_PROJECTION_REFRESHES_KEY] = pending

    dedupe_key = _session_turn_search_projection_refresh_key(
        session_id=session_id,
        selector=normalized_selector,
    )
    if dedupe_key is None:
        return False
    pending[dedupe_key] = {
        "session_id": str(session_id),
        "selector": clone_json_value(normalized_selector),
    }
    return True


async def _run_queued_session_turn_search_projection_refresh(payload: dict[str, Any]) -> None:
    selector = _normalize_projection_refresh_selector(payload.get("selector") if isinstance(payload, dict) else None)
    if not selector:
        return
    try:
        session_id = UUID(str(payload.get("session_id")))
    except (TypeError, ValueError, AttributeError):
        logger.warning("[MessageRepository] skipped queued session turn search projection with invalid payload: %s", payload)
        return

    timeout_seconds = max(0.1, float(Config.SESSION_TURN_SEARCH_PROJECTION_REFRESH_TIMEOUT_SECONDS or 0.1))
    write_timeout_seconds = max(0.1, float(Config.SESSION_TURN_SEARCH_PROJECTION_WRITE_TIMEOUT_SECONDS or 0.1))
    started_at = time.perf_counter()
    from kait_os_main.core.common.session_turn_search_projection import (
        list_projected_turn_rows_by_trace,
        upsert_session_turn_search_projection,
    )
    from kait_os_main.db_models.database import AsyncSessionLocal

    db = AsyncSessionLocal(purpose="session_turn_search_projection")
    phase = "source_read"
    source_read_ms: float | None = None

    async def _write_and_commit(rows: list[Any]) -> Any:
        # Include commit in the write deadline: it can wait on WAL/locks too.
        # Reuse the sole projection writer; SQLAlchemy suppresses unchanged
        # replay updates, so no cache/second receipt or retry ledger is needed.
        projection = await upsert_session_turn_search_projection(db, rows=rows)
        await db.commit()
        return projection

    try:
        rows = await asyncio.wait_for(
            list_projected_turn_rows_by_trace(db, session_id=session_id, selector=selector),
            timeout=timeout_seconds,
        )
        source_read_ms = (time.perf_counter() - started_at) * 1000.0
        phase = "index_write_commit"
        write_started_at = time.perf_counter()
        # A short source-read budget must not cancel a healthy initial indexed
        # materialization. Keep this isolated, bounded, and single-attempt.
        projection = await asyncio.wait_for(_write_and_commit(rows), timeout=write_timeout_seconds)
        write_commit_ms = (time.perf_counter() - write_started_at) * 1000.0
        # The session-scope vector layer had no live writer: this after_commit
        # refresh updated the postgres projection and stopped there, so the
        # chroma `kait_sessions_*` collection froze at 2026-12-07 (17,429 vectors
        # vs 18,564 rows; measured 2026-12-22). Schedule the embedding here, after
        # the commit, so the vector write is fire-and-forget and can never fail
        # the turn. `schedule_session_turn_search_embedding` returns None when the
        # scope switch is off or there is nothing to embed.
        if projection is not None:
            try:
                from kait_os_main.core.common.session_turn_search_embedding import (
                    schedule_session_turn_search_embedding,
                )

                schedule_session_turn_search_embedding([projection])
            except Exception as exc:  # noqa: BLE001 - indexing must never break turn persistence
                logger.warning(
                    "[MessageRepository] session turn embedding schedule skipped: %s",
                    exc,
                    exc_info=True,
                )
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        record_latency_probe(
            logger,
            phase="session_turn_search_projection",
            operation="refresh_for_trace_after_commit",
            duration_ms=duration_ms,
            warning_threshold_ms=timeout_seconds * 1000.0,
            notice_threshold_ms=250.0,
            extra_fields={
                "session_id": str(session_id),
                "selector_keys": sorted(selector.keys()),
                "timeout_seconds": timeout_seconds,
                "write_timeout_seconds": write_timeout_seconds,
                "source_read_ms": round(source_read_ms, 3),
                "index_write_commit_ms": round(write_commit_ms, 3),
                "projection_refresh_timing": "after_commit_isolated",
            },
        )
    except asyncio.TimeoutError:
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        try:
            await db.rollback()
        except Exception as rollback_exc:
            logger.debug("[MessageRepository] queued projection rollback after timeout skipped: %s", rollback_exc)
        logger.warning(
            "[MessageRepository] queued session turn search projection refresh timed out: session=%s selector=%s phase=%s source_timeout_seconds=%.3f write_timeout_seconds=%.3f",
            session_id,
            selector,
            phase,
            timeout_seconds,
            write_timeout_seconds,
        )
        emit_execution_trace(
            "session_turn_search_projection_refresh",
            status="timeout",
            session_id=str(session_id),
            selector=selector,
            timeout_seconds=timeout_seconds,
            write_timeout_seconds=write_timeout_seconds,
            timeout_phase=phase,
            source_read_ms=round(source_read_ms, 3) if source_read_ms is not None else None,
            duration_ms=round(duration_ms, 3),
            projection_refresh_timing="after_commit_isolated",
        )
    except Exception as exc:
        duration_ms = (time.perf_counter() - started_at) * 1000.0
        try:
            await db.rollback()
        except Exception as rollback_exc:
            logger.debug("[MessageRepository] queued projection rollback skipped: %s", rollback_exc)
        logger.warning(
            "[MessageRepository] queued session turn search projection refresh skipped: session=%s selector=%s error=%s",
            session_id,
            selector,
            exc,
            exc_info=True,
        )
        emit_execution_trace(
            "session_turn_search_projection_refresh",
            status="error",
            session_id=str(session_id),
            selector=selector,
            duration_ms=round(duration_ms, 3),
            error_phase=phase,
            source_read_ms=round(source_read_ms, 3) if source_read_ms is not None else None,
            error_type=type(exc).__name__,
            error_message=str(exc),
            projection_refresh_timing="after_commit_isolated",
        )
    finally:
        try:
            await db.close()
        except Exception as close_exc:
            logger.debug("[MessageRepository] queued projection DB close skipped: %s", close_exc)


async def _run_coalesced_session_turn_search_projection_refresh(
    dedupe_key: str,
    payload: dict[str, Any],
) -> None:
    current_payload: dict[str, Any] | None = clone_json_value(payload)
    while current_payload is not None:
        await _run_queued_session_turn_search_projection_refresh(current_payload)
        current_payload = _DIRTY_SESSION_TURN_SEARCH_PROJECTION_REFRESHES.pop(dedupe_key, None)


def _track_session_turn_search_projection_task(
    task: asyncio.Task[Any],
    *,
    dedupe_key: str | None = None,
) -> None:
    _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS.add(task)

    def _discard(completed: asyncio.Task[Any]) -> None:
        _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS.discard(completed)
        if (
            dedupe_key is not None
            and _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS_BY_KEY.get(dedupe_key) is completed
        ):
            _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS_BY_KEY.pop(dedupe_key, None)
            _DIRTY_SESSION_TURN_SEARCH_PROJECTION_REFRESHES.pop(dedupe_key, None)
        try:
            completed.result()
        except asyncio.CancelledError:
            logger.debug("[MessageRepository] queued session turn search projection task cancelled")
        except Exception as exc:
            logger.warning("[MessageRepository] queued session turn search projection task failed: %s", exc, exc_info=True)

    task.add_done_callback(_discard)


@event.listens_for(Session, "after_commit")
def _schedule_session_turn_search_projection_refreshes_after_commit(session: Session) -> None:
    pending = session.info.pop(_PENDING_SESSION_TURN_SEARCH_PROJECTION_REFRESHES_KEY, None)
    if not pending:
        return
    if isinstance(pending, dict):
        payloads = list(pending.values())
    elif isinstance(pending, list):
        payloads = pending
    else:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("[MessageRepository] No running loop while scheduling session turn search projection refresh")
        return
    if loop.is_closed():
        logger.debug("[MessageRepository] Running loop already closed; skip session turn search projection scheduling")
        return

    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        cloned_payload = clone_json_value(payload)
        dedupe_key = _session_turn_search_projection_refresh_key(
            session_id=cloned_payload.get("session_id"),
            selector=cloned_payload.get("selector"),
        )
        if dedupe_key is None:
            task = loop.create_task(_run_queued_session_turn_search_projection_refresh(cloned_payload))
            _track_session_turn_search_projection_task(task)
            continue

        running_task = _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS_BY_KEY.get(dedupe_key)
        if running_task is not None and not running_task.done():
            _DIRTY_SESSION_TURN_SEARCH_PROJECTION_REFRESHES[dedupe_key] = cloned_payload
            continue

        _DIRTY_SESSION_TURN_SEARCH_PROJECTION_REFRESHES.pop(dedupe_key, None)
        task = loop.create_task(
            _run_coalesced_session_turn_search_projection_refresh(dedupe_key, cloned_payload)
        )
        _RUNNING_SESSION_TURN_SEARCH_PROJECTION_TASKS_BY_KEY[dedupe_key] = task
        _track_session_turn_search_projection_task(task, dedupe_key=dedupe_key)


@event.listens_for(Session, "after_rollback")
def _clear_session_turn_search_projection_refreshes_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_SESSION_TURN_SEARCH_PROJECTION_REFRESHES_KEY, None)


class MessageRepositoryWriteCoreMixin:
    """Message write/update/upsert core behaviors."""

    @staticmethod
    def _coerce_projection_uuid(value: Any) -> UUID | None:
        if isinstance(value, UUID):
            return value
        if value in (None, ""):
            return None
        try:
            return UUID(str(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _is_stream_progress_metadata(metadata: dict[str, Any] | None) -> bool:
        if not isinstance(metadata, dict):
            return False
        stage = metadata.get("persistence_stage")
        return isinstance(stage, str) and stage.strip().lower() == "stream_progress"

    @staticmethod
    def _resolve_token_metadata_source(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(metadata, dict):
            return None
        return metadata

    @staticmethod
    def _resolve_ledger_owner_path(owner_path: str | None, *, default: str) -> str:
        normalized = str(owner_path or "").strip()
        return normalized or default

    @classmethod
    def _build_ledger_append_log_context(
        cls,
        *,
        owner_path: str,
        session_id: UUID,
        message_id: UUID | None,
        sender_type: str,
        message_order: int | None,
        turn_index: int | None,
        iteration: int | None,
        metadata: dict[str, Any] | None,
        raw_total_only: bool,
        has_observed_io: bool,
    ) -> dict[str, Any]:
        source_metadata = metadata if isinstance(metadata, dict) else {}
        return {
            "owner_path": owner_path,
            "session_id": session_id,
            "message_id": message_id,
            "sender_type": sender_type,
            "message_order": message_order,
            "turn_index": turn_index,
            "iteration": iteration,
            "raw_total_only": bool(raw_total_only),
            "has_observed_io": bool(has_observed_io),
            "has_execution_id": bool(source_metadata.get("execution_id")),
            "has_turn_id": bool(source_metadata.get("turn_id")),
            "has_trace_key": bool(source_metadata.get("trace_key")),
            "has_canonical_turn_transcript": bool(
                isinstance(source_metadata.get("canonical_turn_transcript"), list)
                and source_metadata.get("canonical_turn_transcript")
            ),
            "ledger_scope": "token_usage",
            "chat_projection_status": "not_applicable",
            "interrupted": bool(source_metadata.get("interrupted")),
            "synthetic_interrupted": bool(source_metadata.get("synthetic_interrupted")),
            "persistence_stage": str(source_metadata.get("persistence_stage") or "").strip() or "<missing>",
            "has_session_compaction_snapshot": bool(source_metadata.get("session_compaction_snapshot_id")),
        }

    @classmethod
    def _log_ledger_append_event(
        cls,
        event_name: str,
        *,
        owner_path: str,
        session_id: UUID,
        message_id: UUID | None,
        sender_type: str,
        message_order: int | None,
        turn_index: int | None,
        iteration: int | None,
        metadata: dict[str, Any] | None,
        raw_total_only: bool,
        has_observed_io: bool,
        level: int = logging.INFO,
        exc: Exception | None = None,
    ) -> None:
        context = cls._build_ledger_append_log_context(
            owner_path=owner_path,
            session_id=session_id,
            message_id=message_id,
            sender_type=sender_type,
            message_order=message_order,
            turn_index=turn_index,
            iteration=iteration,
            metadata=metadata,
            raw_total_only=raw_total_only,
            has_observed_io=has_observed_io,
        )
        suffix = "" if exc is None else " error=%s"
        args: list[Any] = [
            event_name,
            context["owner_path"],
            context["session_id"],
            context["message_id"],
            context["sender_type"],
            context["message_order"],
            context["turn_index"],
            context["iteration"],
            context["raw_total_only"],
            context["has_observed_io"],
            context["has_execution_id"],
            context["has_turn_id"],
            context["has_trace_key"],
            context["has_canonical_turn_transcript"],
            context["ledger_scope"],
            context["chat_projection_status"],
            context["interrupted"],
            context["synthetic_interrupted"],
            context["persistence_stage"],
            context["has_session_compaction_snapshot"],
        ]
        if exc is not None:
            args.append(exc)
        logger.log(
            level,
            "[MessageRepository] %s owner_path=%s session_id=%s message_id=%s sender_type=%s "
            "message_order=%s turn_index=%s iteration=%s raw_total_only=%s has_observed_io=%s "
            "has_execution_id=%s has_turn_id=%s has_trace_key=%s has_canonical_turn_transcript=%s "
            "ledger_scope=%s chat_projection_status=%s "
            "interrupted=%s synthetic_interrupted=%s persistence_stage=%s has_session_compaction_snapshot=%s" + suffix,
            *args,
        )

    @staticmethod
    def _estimate_json_payload_size_bytes(payload: Any) -> int:
        if payload is None:
            return 0
        if MessageRepositoryWriteCoreMixin._has_circular_reference(payload):
            return -1
        try:
            raw = safe_json_dumps(payload, ensure_ascii=False, separators=(",", ":"))
            return len(raw.encode("utf-8"))
        except Exception:
            return -1

    @staticmethod
    def _has_circular_reference(payload: Any, _seen: set[int] | None = None) -> bool:
        seen = _seen if isinstance(_seen, set) else set()
        if isinstance(payload, dict):
            payload_id = id(payload)
            if payload_id in seen:
                return True
            seen.add(payload_id)
            try:
                for key, value in payload.items():
                    if MessageRepositoryWriteCoreMixin._has_circular_reference(key, seen):
                        return True
                    if MessageRepositoryWriteCoreMixin._has_circular_reference(value, seen):
                        return True
            finally:
                seen.discard(payload_id)
            return False
        if isinstance(payload, (list, tuple, set)):
            payload_id = id(payload)
            if payload_id in seen:
                return True
            seen.add(payload_id)
            try:
                for item in payload:
                    if MessageRepositoryWriteCoreMixin._has_circular_reference(item, seen):
                        return True
            finally:
                seen.discard(payload_id)
            return False
        return False

    @classmethod
    def _build_assistant_upsert_perf_metrics(
        cls,
        values: dict[str, Any] | None,
        *,
        source_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = values if isinstance(values, dict) else {}
        metadata = payload.get("message_metadata")
        metadata_dict = metadata if isinstance(metadata, dict) else None

        metadata_bytes = cls._estimate_json_payload_size_bytes(metadata_dict)
        content_bytes = cls._estimate_json_payload_size_bytes(payload.get("content"))
        tool_calls_bytes = cls._estimate_json_payload_size_bytes(payload.get("tool_calls"))
        payload_bytes = sum(
            size
            for size in (
                metadata_bytes,
                content_bytes,
                tool_calls_bytes,
            )
            if isinstance(size, int) and size > 0
        )

        stage = "unknown"
        stage_candidates = []
        if isinstance(metadata_dict, dict):
            stage_candidates.append(metadata_dict.get("persistence_stage"))
        if isinstance(source_metadata, dict):
            stage_candidates.append(source_metadata.get("persistence_stage"))
        for persistence_stage in stage_candidates:
            if isinstance(persistence_stage, str) and persistence_stage.strip():
                stage = persistence_stage.strip().lower()
                break

        return {
            "metadata_bytes": metadata_bytes,
            "content_bytes": content_bytes,
            "tool_calls_bytes": tool_calls_bytes,
            "payload_bytes": payload_bytes,
            "stage": stage,
            "stream_progress": cls._is_stream_progress_metadata(metadata_dict)
            or cls._is_stream_progress_metadata(source_metadata),
        }

    @classmethod
    def _log_assistant_upsert_perf(
        cls,
        *,
        operation: str,
        session_id: UUID,
        message_id: UUID | None,
        values: dict[str, Any] | None,
        source_metadata: dict[str, Any] | None,
        elapsed_ms: float,
        success: bool,
        error: Exception | None = None,
    ) -> None:
        if success and not logger.isEnabledFor(logging.DEBUG):
            return
        if not success and not logger.isEnabledFor(logging.WARNING):
            return

        metrics = cls._build_assistant_upsert_perf_metrics(values, source_metadata=source_metadata)
        if success:
            logger.debug(
                "[MessageRepository][Perf] assistant_upsert op=%s session_id=%s message_id=%s "
                "stage=%s stream_progress=%s metadata_bytes=%s payload_bytes=%s "
                "content_bytes=%s tool_calls_bytes=%s elapsed_ms=%.2f",
                operation,
                session_id,
                message_id,
                metrics["stage"],
                metrics["stream_progress"],
                metrics["metadata_bytes"],
                metrics["payload_bytes"],
                metrics["content_bytes"],
                metrics["tool_calls_bytes"],
                elapsed_ms,
            )
            return

        logger.warning(
            "[MessageRepository][Perf] assistant_upsert_failed op=%s session_id=%s message_id=%s "
            "stage=%s stream_progress=%s metadata_bytes=%s payload_bytes=%s "
            "content_bytes=%s tool_calls_bytes=%s elapsed_ms=%.2f error=%s",
            operation,
            session_id,
            message_id,
            metrics["stage"],
            metrics["stream_progress"],
            metrics["metadata_bytes"],
            metrics["payload_bytes"],
            metrics["content_bytes"],
            metrics["tool_calls_bytes"],
            elapsed_ms,
            type(error).__name__ if error is not None else "unknown",
        )

    async def _persist_token_ledger_entry(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        message_id: UUID | None,
        sender_type: str,
        message_order: int | None,
        metadata: dict[str, Any] | None,
        turn_index: int | None = None,
        ledger_owner_path: str | None = None,
        raw_metadata: dict[str, Any] | None = None,
    ) -> None:
        normalized_sender = str(sender_type or "").lower()
        if normalized_sender not in {"ai", "assistant"}:
            return

        raw_source_metadata = self._resolve_token_metadata_source(raw_metadata) or self._resolve_token_metadata_source(metadata)
        if not isinstance(raw_source_metadata, dict):
            return

        raw_usage = extract_usage_from_metadata(raw_source_metadata)
        raw_total_only = usage_is_total_only(raw_usage)
        source_token_usage = raw_source_metadata.get("token_usage")
        if not raw_total_only and isinstance(source_token_usage, dict):
            for candidate in (source_token_usage.get("totals"), source_token_usage.get("usage")):
                if isinstance(candidate, dict) and usage_is_total_only(candidate):
                    raw_total_only = True
                    break

        persisted_source_metadata = self._resolve_token_metadata_source(metadata)
        if not isinstance(persisted_source_metadata, dict):
            persisted_source_metadata = raw_source_metadata

        persisted_metadata = sanitize_message_metadata_for_persistence(persisted_source_metadata)
        usage = extract_observed_usage_from_metadata(persisted_metadata)
        token_usage = persisted_metadata.get("token_usage")
        if not isinstance(token_usage, dict):
            token_usage = build_token_usage_payload(usage=usage or None)

        normalized_usage = normalize_observed_usage_payload(usage if isinstance(usage, dict) else {})
        inferred_turn_index = turn_index
        if not isinstance(inferred_turn_index, int) and isinstance(message_order, int):
            inferred_turn_index = (message_order // 2) + 1

        token_grid = (
            build_token_grid_payload(
                token_usage,
                processor_name=None,
            )
            if isinstance(token_usage, dict)
            else None
        )

        iteration = None
        if isinstance(token_usage, dict) and isinstance(token_usage.get("iteration"), int):
            iteration = int(token_usage["iteration"])

        has_observed_io = usage_has_observed_io(normalized_usage)
        owner_path = self._resolve_ledger_owner_path(
            ledger_owner_path,
            default="save_message" if message_id is not None else "assistant_upsert",
        )
        self._log_ledger_append_event(
            "ledger_append_attempt",
            owner_path=owner_path,
            session_id=session_id,
            message_id=message_id,
            sender_type=normalized_sender,
            message_order=message_order,
            turn_index=inferred_turn_index,
            iteration=iteration,
            metadata=raw_source_metadata,
            raw_total_only=raw_total_only,
            has_observed_io=has_observed_io,
            level=logging.INFO,
        )
        if not has_observed_io:
            self._log_ledger_append_event(
                "ledger_append_skip_total_only" if raw_total_only else "ledger_append_skip_missing_observed_io",
                owner_path=owner_path,
                session_id=session_id,
                message_id=message_id,
                sender_type=normalized_sender,
                message_order=message_order,
                turn_index=inferred_turn_index,
                iteration=iteration,
                metadata=raw_source_metadata,
                raw_total_only=raw_total_only,
                has_observed_io=has_observed_io,
                level=logging.WARNING if raw_total_only else logging.INFO,
            )
            return

        try:
            from ...token_ledger_repository import TokenLedgerRepository

            token_repo = TokenLedgerRepository(self.db)
            ledger_entry = await token_repo.upsert_entry(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                sender_type=normalized_sender,
                message_id=message_id,
                message_order=message_order,
                turn_index=inferred_turn_index,
                iteration=iteration,
                usage=normalized_usage,
                token_usage=token_usage if isinstance(token_usage, dict) else None,
                token_grid=token_grid if isinstance(token_grid, dict) else None,
            )
            if ledger_entry is None:
                self._log_ledger_append_event(
                    "ledger_append_fail_open",
                    owner_path=owner_path,
                    session_id=session_id,
                    message_id=message_id,
                    sender_type=normalized_sender,
                    message_order=message_order,
                    turn_index=inferred_turn_index,
                    iteration=iteration,
                    metadata=raw_source_metadata,
                    raw_total_only=raw_total_only,
                    has_observed_io=has_observed_io,
                    level=logging.WARNING,
                    exc=RuntimeError("token ledger upsert returned no entry"),
                )
                return
            self._log_ledger_append_event(
                "ledger_append_success",
                owner_path=owner_path,
                session_id=session_id,
                message_id=message_id,
                sender_type=normalized_sender,
                message_order=message_order,
                turn_index=inferred_turn_index,
                iteration=iteration,
                metadata=raw_source_metadata,
                raw_total_only=raw_total_only,
                has_observed_io=has_observed_io,
                level=logging.INFO,
            )
        except Exception as exc:
            self._log_ledger_append_event(
                "ledger_append_fail_open",
                owner_path=owner_path,
                session_id=session_id,
                message_id=message_id,
                sender_type=normalized_sender,
                message_order=message_order,
                turn_index=inferred_turn_index,
                iteration=iteration,
                metadata=raw_source_metadata,
                raw_total_only=raw_total_only,
                has_observed_io=has_observed_io,
                level=logging.WARNING,
                exc=exc,
            )

    def _build_message_metadata_for_save(
        self,
        *,
        content_parts: list[dict[str, Any]],
        attachments: list[dict] | None,
        metadata: dict | None,
        sender_type: str,
        sender_id: UUID | str | None = None,
        ai_instance_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        actor_enriched_metadata = with_actor_metadata(
            metadata,
            sender_type=sender_type,
            sender_id=sender_id,
            ai_instance_id=ai_instance_id,
        )
        final_metadata = sanitize_message_metadata_for_persistence(actor_enriched_metadata)
        attachments_from_content = self._extract_attachments_from_content_parts(content_parts)
        attachments_from_request = self._sanitize_attachments_for_metadata(attachments)
        existing_attachments = self._sanitize_attachments_for_metadata(final_metadata.get("attachments"))
        merged_attachments = self._merge_attachment_metadata(
            existing_attachments,
            attachments_from_request,
            attachments_from_content,
        )
        if merged_attachments:
            final_metadata["attachments"] = merged_attachments
            logger.debug("Extracted %d attachments metadata for message.", len(merged_attachments))

        if sender_type == "user":
            user_input_segments = self._merge_user_input_segments(
                canonical_segments=self._build_user_input_segments(content_parts, merged_attachments),
                existing_segments=final_metadata.get("user_input_segments"),
            )
            if user_input_segments:
                final_metadata["user_input_segments"] = user_input_segments
        return final_metadata

    def _sanitize_message_fields(
        self,
        *,
        prepared_content: list[dict[str, Any]],
        metadata: dict[str, Any],
        tool_calls: list[dict] | None,
        tool_call_id: str | None,
        nul_counter: list[int],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict] | None, str | None]:
        clean_content = self._strip_nul_chars(prepared_content, nul_counter)
        clean_metadata = self._strip_nul_chars(metadata, nul_counter)
        clean_tool_calls = self._strip_nul_chars(tool_calls, nul_counter)
        clean_tool_call_id = self._strip_nul_chars(tool_call_id, nul_counter)
        return clean_content, clean_metadata, clean_tool_calls, clean_tool_call_id

    @staticmethod
    def _extract_canonical_turn_transcript(canonical_turn_transcript: Any) -> list[dict[str, Any]]:
        if not isinstance(canonical_turn_transcript, list):
            return []
        return normalize_canonical_turn_transcript(canonical_turn_transcript)

    @staticmethod
    def _metadata_has_tool_activity(metadata: dict[str, Any] | None) -> bool:
        if not isinstance(metadata, dict):
            return False

        for segment in materialize_cognitive_segments_from_metadata(metadata):
            if not isinstance(segment, dict):
                continue
            segment_type = segment.get("type")
            if is_tool_call_segment_type(segment_type) or is_tool_result_segment_type(segment_type):
                return True
        return False

    @classmethod
    def _requires_canonical_turn_transcript(
        cls,
        *,
        tool_calls: list[dict] | None,
        metadata: dict[str, Any] | None,
        canonical_turn_transcript: list[dict[str, Any]] | None,
    ) -> bool:
        if cls._extract_canonical_turn_transcript(canonical_turn_transcript):
            return False
        return bool(tool_calls) or cls._metadata_has_tool_activity(metadata)

    @staticmethod
    def _normalize_canonical_turn_message_role(message: dict[str, Any]) -> str:
        return str(message.get("role") or "").strip().lower()

    @staticmethod
    def _normalize_canonical_tool_turn_id(value: Any) -> str:
        return normalize_tool_turn_id(value)

    @classmethod
    def _collect_assistant_canonical_tool_turn_ids(cls, item: dict[str, Any]) -> list[str]:
        tool_turn_ids: list[str] = []
        seen_ids: set[str] = set()

        raw_tool_calls = item.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            for tool_call in raw_tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                tool_turn_id = cls._normalize_canonical_tool_turn_id(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                )
                if not tool_turn_id or tool_turn_id in seen_ids:
                    continue
                seen_ids.add(tool_turn_id)
                tool_turn_ids.append(tool_turn_id)

        for part in to_content_parts(item.get("content")):
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_turn_id = cls._normalize_canonical_tool_turn_id(
                part.get("id")
                or part.get("tool_call_id")
                or part.get("tool_use_id")
            )
            if not tool_turn_id or tool_turn_id in seen_ids:
                continue
            seen_ids.add(tool_turn_id)
            tool_turn_ids.append(tool_turn_id)
        return tool_turn_ids

    @classmethod
    def _collect_unresolved_canonical_tool_turn_ids(
        cls,
        canonical_turn_transcript: list[dict[str, Any]],
    ) -> list[str]:
        unresolved_tool_turn_ids: list[str] = []
        pending_tool_turn_ids: set[str] = set()
        for item in canonical_turn_transcript:
            role = cls._normalize_canonical_turn_message_role(item)
            if role == "assistant":
                for tool_turn_id in cls._collect_assistant_canonical_tool_turn_ids(item):
                    if tool_turn_id in pending_tool_turn_ids:
                        continue
                    pending_tool_turn_ids.add(tool_turn_id)
                    unresolved_tool_turn_ids.append(tool_turn_id)
                continue
            if role != "tool":
                continue
            tool_turn_id = cls._normalize_canonical_tool_turn_id(
                item.get("tool_call_id")
                or item.get("tool_use_id")
            )
            if tool_turn_id and tool_turn_id in pending_tool_turn_ids:
                pending_tool_turn_ids.remove(tool_turn_id)
                unresolved_tool_turn_ids = [
                    pending_id for pending_id in unresolved_tool_turn_ids if pending_id != tool_turn_id
                ]
        return unresolved_tool_turn_ids

    @staticmethod
    def _extract_canonical_turn_trace_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(metadata, dict):
            return {}

        trace_metadata: dict[str, Any] = {}
        for key in ("execution_id", "turn_id", "trace_key", "trace_key_source"):
            value = metadata.get(key)
            if value not in (None, ""):
                trace_metadata[key] = value
        return trace_metadata

    async def _try_refresh_session_turn_search_projection(
        self,
        *,
        session_id: UUID,
        metadata: dict[str, Any] | None,
    ) -> None:
        selector = self._build_canonical_trace_selector(metadata)
        if not selector:
            return
        if _queue_session_turn_search_projection_refresh(
            self.db,
            session_id=session_id,
            selector=selector,
        ):
            return

        timeout_seconds = max(0.1, float(Config.SESSION_TURN_SEARCH_PROJECTION_REFRESH_TIMEOUT_SECONDS or 0.1))
        emit_execution_trace(
            "session_turn_search_projection_refresh",
            status="skipped",
            reason="no_sqlalchemy_after_commit_queue",
            session_id=str(session_id),
            selector=selector,
            timeout_seconds=timeout_seconds,
        )

    @classmethod
    def _validate_canonical_turn_transcript_for_persistence(
        cls,
        canonical_turn_transcript: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not canonical_turn_transcript:
            raise ValueError("Canonical assistant transcript is empty")

        canonical_turn_transcript = repair_canonical_tool_turn_transcript(
            canonical_turn_transcript,
            reason="persistence_canonical_tool_turn_repaired",
        )

        normalized: list[dict[str, Any]] = []
        for idx, item in enumerate(canonical_turn_transcript):
            if not isinstance(item, dict):
                raise ValueError(f"Canonical assistant transcript item at index={idx} is not a dict")
            role = cls._normalize_canonical_turn_message_role(item)
            if role not in {"assistant", "tool"}:
                raise ValueError(
                    f"Canonical assistant transcript item at index={idx} has unsupported role={role!r}"
                )
            normalized.append(clone_json_value(item))

        if cls._normalize_canonical_turn_message_role(normalized[0]) != "assistant":
            raise ValueError("Canonical assistant transcript must start with an assistant message")
        unresolved_tool_turn_ids = cls._collect_unresolved_canonical_tool_turn_ids(normalized)
        if unresolved_tool_turn_ids:
            raise ValueError(
                "Canonical assistant transcript has unresolved tool turn(s): "
                f"{unresolved_tool_turn_ids}"
            )
        return normalized

    async def _get_message_order_by_id(self, message_id: UUID) -> int | None:
        stmt = select(ChatMessage.message_order).where(ChatMessage.message_id == message_id)
        result = await self.db.execute(stmt)
        if hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        return result.scalar()

    async def _get_message_row_by_id(self, message_id: UUID) -> ChatMessage | None:
        stmt = select(ChatMessage).where(ChatMessage.message_id == message_id)
        result = await self.db.execute(stmt)
        if hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        return result.scalar()

    async def _get_session_max_message_order(self, session_id: UUID) -> int | None:
        stmt = select(func.max(ChatMessage.message_order)).where(ChatMessage.session_id == session_id)
        result = await self.db.execute(stmt)
        if hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        return result.scalar()

    async def _list_session_rows_from_order(self, session_id: UUID, start_order: int) -> list[ChatMessage]:
        """Read authoritative committed row state, refreshing long-lived session identities.

        Callers must flush relevant ``ChatMessage`` mutations first. Do not invoke this
        boundary with suppressed autoflush and caller-owned unflushed message state:
        ``populate_existing`` intentionally replaces cached attributes with durable DB values.
        """
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id, ChatMessage.message_order >= start_order)
            .order_by(ChatMessage.message_order)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            scalar_result = scalars()
            if hasattr(scalar_result, "all"):
                return list(scalar_result.all())
        return []

    async def _reload_canonical_turn_rows_by_ids(
        self,
        *,
        session_id: UUID,
        start_order: int,
        message_ids: list[UUID],
    ) -> list[ChatMessage]:
        """Reload the exact written row identities after flush, preserving durable order."""
        if not message_ids:
            return []
        expected_ids = set(message_ids)
        rows = await self._list_session_rows_from_order(session_id, start_order)
        rows_by_id = {
            getattr(row, "message_id", None): row
            for row in rows
            if getattr(row, "message_id", None) in expected_ids
        }
        missing_ids = [message_id for message_id in message_ids if message_id not in rows_by_id]
        if missing_ids:
            raise ValueError(
                "Canonical turn post-write reload missed persisted row identities: "
                f"{[str(message_id) for message_id in missing_ids]}"
            )
        return [rows_by_id[message_id] for message_id in message_ids]

    @staticmethod
    def _normalize_trace_value(value: Any) -> str | None:
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None

    @classmethod
    def _build_canonical_trace_selector(cls, *metadata_candidates: dict[str, Any] | None) -> dict[str, str]:
        selector: dict[str, str] = {}
        for key in ("trace_key", "turn_id", "execution_id"):
            for metadata in metadata_candidates:
                if not isinstance(metadata, dict):
                    continue
                normalized = cls._normalize_trace_value(metadata.get(key))
                if normalized:
                    selector[key] = normalized
                    break
        return selector

    @classmethod
    def _build_canonical_update_selector(
        cls,
        *,
        target_metadata: dict[str, Any] | None,
        incoming_metadata: dict[str, Any] | None,
    ) -> dict[str, str]:
        """Use the durable message target as canonical trace authority when available."""
        durable_selector = cls._build_canonical_trace_selector(target_metadata)
        if durable_selector:
            return durable_selector
        return cls._build_canonical_trace_selector(incoming_metadata)

    @classmethod
    def _rebind_canonical_update_metadata_to_durable_identity(
        cls,
        *,
        incoming_metadata: dict[str, Any] | None,
        target_metadata: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Preserve terminal metadata without letting it redefine a durable turn identity."""
        effective_metadata = clone_json_value(incoming_metadata) if isinstance(incoming_metadata, dict) else {}
        durable_metadata = target_metadata if isinstance(target_metadata, dict) else {}
        conflicting_keys: list[str] = []
        for key in ("execution_id", "turn_id", "trace_key", "trace_key_source"):
            durable_value = cls._normalize_trace_value(durable_metadata.get(key))
            if durable_value is None:
                continue
            incoming_value = cls._normalize_trace_value(effective_metadata.get(key))
            if incoming_value is not None and incoming_value != durable_value:
                conflicting_keys.append(key)
            effective_metadata[key] = durable_value
        return effective_metadata, conflicting_keys

    @classmethod
    def _row_matches_canonical_trace_selector(cls, row: ChatMessage, selector: dict[str, str]) -> bool:
        if not selector:
            return False
        metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
        for key, expected in selector.items():
            if cls._normalize_trace_value(metadata.get(key)) != expected:
                return False
        return True

    @staticmethod
    def _normalize_projection_sender_type(value: Any) -> str:
        normalized = str(value or "").strip().lower()
        if normalized == "ai":
            return "assistant"
        return normalized

    @staticmethod
    def _list_is_prefix(prefix: list[Any], full: list[Any]) -> bool:
        if len(prefix) > len(full):
            return False
        return all(prefix[idx] == full[idx] for idx in range(len(prefix)))

    @staticmethod
    def _text_part_extends(existing_part: Any, incoming_part: Any) -> bool:
        if not isinstance(existing_part, dict) or not isinstance(incoming_part, dict):
            return False
        if str(existing_part.get("type") or "").strip().lower() != "text":
            return False
        if str(incoming_part.get("type") or "").strip().lower() != "text":
            return False
        existing_text = str(existing_part.get("text") or "")
        incoming_text = str(incoming_part.get("text") or "")
        return incoming_text.startswith(existing_text)

    @classmethod
    def _merge_append_only_content(
        cls,
        *,
        existing_content: Any,
        incoming_content: Any,
        field_name: str,
    ) -> list[dict[str, Any]]:
        existing_parts = to_content_parts(existing_content)
        incoming_parts = to_content_parts(incoming_content)

        if not existing_parts:
            return clone_json_value(incoming_parts)
        if not incoming_parts:
            return clone_json_value(existing_parts)
        if existing_parts == incoming_parts:
            return clone_json_value(existing_parts)
        if cls._list_is_prefix(existing_parts, incoming_parts):
            return clone_json_value(incoming_parts)

        prefix_len = 0
        while (
            prefix_len < len(existing_parts)
            and prefix_len < len(incoming_parts)
            and existing_parts[prefix_len] == incoming_parts[prefix_len]
        ):
            prefix_len += 1

        if (
            prefix_len == len(existing_parts) - 1
            and prefix_len < len(incoming_parts)
            and cls._text_part_extends(existing_parts[prefix_len], incoming_parts[prefix_len])
        ):
            merged = clone_json_value(existing_parts[:prefix_len])
            merged.append(clone_json_value(incoming_parts[prefix_len]))
            merged.extend(clone_json_value(incoming_parts[prefix_len + 1 :]))
            return merged

        raise ValueError(
            f"{field_name} diverged from append-only projection; overwrite would discard durable history"
        )

    @classmethod
    def _merge_append_only_list(
        cls,
        *,
        existing_value: Any,
        incoming_value: Any,
    ) -> Any:
        if incoming_value is None:
            return clone_json_value(existing_value)
        if existing_value is None:
            return clone_json_value(incoming_value)
        if not isinstance(existing_value, list) or not isinstance(incoming_value, list):
            return clone_json_value(incoming_value)
        if existing_value == incoming_value:
            return clone_json_value(existing_value)
        if cls._list_is_prefix(existing_value, incoming_value):
            return clone_json_value(incoming_value)
        if cls._list_is_prefix(incoming_value, existing_value):
            return clone_json_value(existing_value)

        merged = clone_json_value(existing_value)
        for item in incoming_value:
            if item not in merged:
                merged.append(clone_json_value(item))
        return merged

    @classmethod
    def _merge_append_only_metadata(
        cls,
        *,
        existing_metadata: dict[str, Any] | None,
        incoming_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not isinstance(existing_metadata, dict):
            existing_metadata = {}
        if not isinstance(incoming_metadata, dict):
            return clone_json_value(existing_metadata)

        merged = clone_json_value(existing_metadata)
        for key, incoming_value in incoming_metadata.items():
            if incoming_value is None:
                continue

            existing_value = merged.get(key)
            if key == "recursion_tool_batch" and key in merged:
                if existing_value != incoming_value:
                    merged[key] = False  # conflicting arrival orders cannot be combined
                continue
            if existing_value in (None, "", [], {}):
                merged[key] = clone_json_value(incoming_value)
                continue
            if existing_value == incoming_value:
                continue

            if key in {
                "execution_id",
                "turn_id",
                "trace_key",
                "trace_key_source",
                "assistant_boundary_id",
            }:
                raise ValueError(f"metadata.{key} diverged from append-only projection")

            if isinstance(existing_value, dict) and isinstance(incoming_value, dict):
                merged[key] = cls._merge_append_only_metadata(
                    existing_metadata=existing_value,
                    incoming_metadata=incoming_value,
                )
                continue
            if isinstance(existing_value, list) and isinstance(incoming_value, list):
                merged[key] = cls._merge_append_only_list(
                    existing_value=existing_value,
                    incoming_value=incoming_value,
                )
                continue

            merged[key] = clone_json_value(incoming_value)
        return merged

    @staticmethod
    def _merge_processing_time_ms(*, existing_value: Any, incoming_value: Any) -> int | None:
        if not isinstance(incoming_value, int):
            return existing_value if isinstance(existing_value, int) else None
        if not isinstance(existing_value, int):
            return incoming_value
        return max(existing_value, incoming_value)

    async def _merge_existing_message_row(
        self,
        *,
        row: ChatMessage,
        values: dict[str, Any],
        field_name: str,
    ) -> None:
        if "content" in values:
            row.content = self._merge_append_only_content(
                existing_content=row.content,
                incoming_content=values.get("content"),
                field_name=field_name,
            )
        if "message_metadata" in values:
            row.message_metadata = sanitize_message_metadata_for_persistence(
                self._merge_append_only_metadata(
                    existing_metadata=row.message_metadata if isinstance(row.message_metadata, dict) else {},
                    incoming_metadata=values.get("message_metadata"),
                )
            )
        if "tool_calls" in values:
            row.tool_calls = self._merge_append_only_list(
                existing_value=row.tool_calls,
                incoming_value=values.get("tool_calls"),
            )
        if "tool_call_id" in values and values.get("tool_call_id") not in (None, ""):
            if getattr(row, "tool_call_id", None) not in (None, "", values.get("tool_call_id")):
                raise ValueError(f"{field_name} changed tool_call_id under append-only projection")
            row.tool_call_id = values.get("tool_call_id")
        if "processing_time_ms" in values:
            row.processing_time_ms = self._merge_processing_time_ms(
                existing_value=row.processing_time_ms,
                incoming_value=values.get("processing_time_ms"),
            )

    async def _reconcile_existing_canonical_turn_row(
        self,
        *,
        row: ChatMessage,
        values: dict[str, Any],
        row_index: int,
    ) -> None:
        expected_sender_type = values["sender_type"]
        if self._normalize_projection_sender_type(row.sender_type) != self._normalize_projection_sender_type(
            expected_sender_type
        ):
            raise ValueError(
                f"Canonical turn row {row_index} changed sender_type from {row.sender_type!r} to {expected_sender_type!r}"
            )
        await self._merge_existing_message_row(
            row=row,
            values=values,
            field_name=f"canonical turn row {row_index}",
        )

    def _apply_verified_reconciled_canonical_turn_row(
        self,
        *,
        row: ChatMessage,
        values: dict[str, Any],
        row_index: int,
    ) -> None:
        """Apply a pre-verified lossless target without changing durable row identity."""
        expected_sender_type = values["sender_type"]
        if self._normalize_projection_sender_type(row.sender_type) != self._normalize_projection_sender_type(
            expected_sender_type
        ):
            raise ValueError(
                f"Verified canonical turn row {row_index} changed sender_type from {row.sender_type!r} to {expected_sender_type!r}"
            )

        existing_tool_call_id = str(getattr(row, "tool_call_id", None) or "").strip()
        target_tool_call_id = str(values.get("tool_call_id") or "").strip()
        if existing_tool_call_id and target_tool_call_id != existing_tool_call_id:
            raise ValueError(
                f"Verified canonical turn row {row_index} changed exact tool_call_id "
                f"from {existing_tool_call_id!r} to {target_tool_call_id!r}"
            )

        row.content = clone_json_value(to_content_parts(values.get("content")))
        if values.get("tool_calls") is not None:
            row.tool_calls = clone_json_value(values.get("tool_calls"))
        if target_tool_call_id:
            row.tool_call_id = target_tool_call_id
        if "message_metadata" in values:
            row.message_metadata = sanitize_message_metadata_for_persistence(
                self._merge_append_only_metadata(
                    existing_metadata=row.message_metadata if isinstance(row.message_metadata, dict) else {},
                    incoming_metadata=values.get("message_metadata"),
                )
            )
        if "processing_time_ms" in values:
            row.processing_time_ms = self._merge_processing_time_ms(
                existing_value=row.processing_time_ms,
                incoming_value=values.get("processing_time_ms"),
            )

    async def _resolve_existing_canonical_turn_rows(
        self,
        *,
        session_id: UUID,
        message_id: UUID | str,
        ai_metadata: dict[str, Any] | None,
    ) -> tuple[list[ChatMessage], bool]:
        target_row = await self._get_message_row_by_id(message_id)
        if target_row is None:
            raise ValueError(f"Assistant message_id={message_id} does not exist for canonical transcript update")
        if target_row.session_id != session_id:
            raise ValueError(f"Assistant message_id={message_id} does not belong to session_id={session_id}")

        start_order = target_row.message_order
        if not isinstance(start_order, int):
            raise ValueError(f"Assistant message_id={message_id} has invalid message_order for canonical transcript update")

        session_rows = await self._list_session_rows_from_order(session_id, start_order)
        if not session_rows:
            return [target_row], False

        target_message_identity = str(message_id).strip()
        first_row = session_rows[0]
        first_row_identity = str(getattr(first_row, "message_id", None) or "").strip()
        if first_row_identity != target_message_identity:
            session_rows = [
                target_row,
                *[
                    row
                    for row in session_rows
                    if str(getattr(row, "message_id", None) or "").strip() != target_message_identity
                ],
            ]

        selector = self._build_canonical_update_selector(
            target_metadata=target_row.message_metadata if isinstance(target_row.message_metadata, dict) else None,
            incoming_metadata=ai_metadata,
        )

        existing_rows: list[ChatMessage] = [session_rows[0]]
        last_projected_index = 0
        if selector:
            for index, row in enumerate(session_rows[1:], start=1):
                if is_synthetic_meta_separator_row(row):
                    continue
                if row.sender_type not in {"assistant", "tool"}:
                    break
                if not self._row_matches_canonical_trace_selector(row, selector):
                    break
                existing_rows.append(row)
                last_projected_index = index

        has_following_rows = last_projected_index + 1 < len(session_rows)
        return existing_rows, has_following_rows

    async def _following_rows_are_all_meta_separators(
        self,
        *,
        session_id: UUID,
        last_projected_order: int,
    ) -> bool:
        """True only when every row after the projected turn is a synthetic separator.

        Fails closed: if the follower rows cannot be listed, the caller must
        keep refusing the append (the original tail-row guard behavior).
        """
        try:
            following_rows = await self._list_session_rows_from_order(
                session_id,
                last_projected_order + 1,
            )
        except Exception:
            return False
        if not following_rows:
            # The caller proved followers exist; an empty listing is an
            # inconsistency, not permission. Fail closed.
            return False
        return all(is_synthetic_meta_separator_row(row) for row in following_rows)

    def _build_canonical_turn_message_values(
        self,
        *,
        message_data: dict[str, Any],
        is_last: bool,
        ai_metadata: dict[str, Any] | None,
        processing_time_ms: int | None,
        nul_counter: list[int],
        user_id: UUID | str | None,
        ai_instance_id: UUID | str | None,
        canonical_turn_transcript_owner: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        role = self._normalize_canonical_turn_message_role(message_data)
        sender_type = "tool" if role == "tool" else "assistant"
        raw_content = message_data.get("content", "")
        if sender_type == "tool":
            from kait_os_main.tools.handlers.agent.network_projection import (
                project_ai_network_tool_result_from_tool_calls,
            )

            raw_content = project_ai_network_tool_result_from_tool_calls(
                tool_calls=message_data.get("paired_tool_calls") or message_data.get("tool_calls"),
                tool_call_id=message_data.get("tool_call_id"),
                result=raw_content,
            )
            raw_content = self._materialize_tool_content_for_storage(raw_content)

        prepared_content = self._strip_nul_chars(
            self._prepare_multimodal_content(raw_content),
            nul_counter,
        )

        message_metadata: dict[str, Any] = self._extract_canonical_turn_trace_metadata(ai_metadata)
        if is_last and isinstance(ai_metadata, dict):
            turn_metadata = sanitize_message_metadata_for_persistence(
                ai_metadata,
                canonical_turn_transcript_owner=canonical_turn_transcript_owner,
            )
            if sender_type != "assistant":
                # A recursion checkpoint ends with a tool result and every
                # checkpoint re-projects the whole block through this builder.
                # Copying the turn-level usage payload onto whichever row is
                # last at that moment leaves a durable copy on each tool row
                # (append-only merge never removes keys), so a long turn
                # accumulates tens of MB of duplicated token_usage traces that
                # no consumer reads from tool rows. The row identity keys
                # (assistant_boundary_id, execution_id, ...) stay.
                for usage_key in _NON_ASSISTANT_TURN_USAGE_KEYS:
                    turn_metadata.pop(usage_key, None)
            message_metadata.update(turn_metadata)
        if isinstance(message_data.get("metadata"), dict):
            message_metadata.update(sanitize_message_metadata_for_persistence(message_data["metadata"]))

        if sender_type == "assistant":
            message_metadata = strip_ingress_actor_from_assistant_metadata(message_metadata)

        message_metadata = with_actor_metadata(
            message_metadata,
            sender_type=sender_type,
            sender_id=user_id,
            ai_instance_id=ai_instance_id,
        )
        message_metadata = sanitize_message_metadata_for_persistence(message_metadata)

        return {
            "sender_type": sender_type,
            "content": prepared_content,
            "tool_calls": self._strip_nul_chars(message_data.get("tool_calls"), nul_counter),
            "tool_call_id": self._strip_nul_chars(message_data.get("tool_call_id"), nul_counter),
            "message_metadata": self._strip_nul_chars(message_metadata, nul_counter),
            "processing_time_ms": processing_time_ms if is_last else None,
        }

    async def _insert_canonical_turn_message(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        message_order: int,
        values: dict[str, Any],
    ) -> UUID:
        message = ChatMessage(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            sender_type=values["sender_type"],
            message_order=message_order,
            content=values["content"],
            tool_calls=values.get("tool_calls"),
            tool_call_id=values.get("tool_call_id"),
            message_metadata=values.get("message_metadata", {}),
            processing_time_ms=values.get("processing_time_ms"),
        )
        self.db.add(message)
        await self.db.flush()
        return message.message_id

    @staticmethod
    def _normalize_recursion_occurrence_group(value: Any) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None

    @classmethod
    def _extract_incoming_occurrence_identity(
        cls,
        *,
        ai_metadata: dict[str, Any] | None,
        incoming_transcript: list[dict[str, Any]],
    ) -> tuple[str, str] | None:
        """Return the ``(execution_id, recursion_occurrence_group)`` of an incoming block."""
        execution_id: str | None = None
        occurrence_group: str | None = None
        for message_data in incoming_transcript:
            metadata = message_data.get("metadata") if isinstance(message_data, dict) else None
            if not isinstance(metadata, dict):
                continue
            if execution_id is None:
                execution_id = cls._normalize_trace_value(metadata.get("execution_id"))
            if occurrence_group is None:
                occurrence_group = cls._normalize_recursion_occurrence_group(
                    metadata.get("recursion_occurrence_group")
                )
            if execution_id and occurrence_group:
                break
        if execution_id is None and isinstance(ai_metadata, dict):
            execution_id = cls._normalize_trace_value(ai_metadata.get("execution_id"))
        if not execution_id or not occurrence_group:
            return None
        return execution_id, occurrence_group

    async def _resolve_canonical_turn_anchor_by_occurrence_block(
        self,
        *,
        session_id: UUID,
        ai_metadata: dict[str, Any] | None,
        incoming_transcript: list[dict[str, Any]],
    ) -> tuple[UUID | None, bool]:
        """Bind an anchorless re-submission to the durable head of its recursion block.

        ``resolve_first_assistant_message_id_by_trace`` requires both ``execution_id``
        and ``turn_id``, but recursion tail flushes stamp ``execution_id`` plus
        ``recursion_occurrence_group`` and never ``turn_id``. Those rows are therefore
        unanchorable by trace, so an anchorless caller would re-INSERT an already
        durable block at the session tail instead of reconciling it in place.

        Returns ``(anchor_message_id, occurrence_block_is_durable)``. The anchor is the
        lowest-ordered durable assistant row of the block; the flag stays ``True`` even
        when only non-assistant rows survive, so callers can fail closed rather than
        silently duplicating durable rows.
        """
        identity = self._extract_incoming_occurrence_identity(
            ai_metadata=ai_metadata,
            incoming_transcript=incoming_transcript,
        )
        if identity is None:
            return None, False
        execution_id, occurrence_group = identity

        # Bound the lookup by the already-known occurrence identity and select identity
        # columns only.  Session-wide metadata materialization can detoast and transfer
        # hundreds of MB for long-lived sessions even though unrelated rows cannot own
        # this block.
        stmt = (
            select(
                ChatMessage.message_id,
                ChatMessage.message_order,
                ChatMessage.sender_type,
            )
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.message_metadata["execution_id"].as_string() == execution_id,
                ChatMessage.message_metadata["recursion_occurrence_group"].as_string()
                == occurrence_group,
            )
            .order_by(ChatMessage.message_order)
        )
        result = await self.db.execute(stmt)
        rows = getattr(result, "all", None)
        candidate_rows = list(rows()) if callable(rows) else []

        anchor_message_id: UUID | None = None
        occurrence_block_is_durable = False
        for row_message_id, row_message_order, row_sender_type in candidate_rows:
            occurrence_block_is_durable = True
            if self._normalize_projection_sender_type(row_sender_type) != "assistant":
                continue
            if not isinstance(row_message_id, UUID) or not isinstance(row_message_order, int):
                continue
            if anchor_message_id is None:
                anchor_message_id = row_message_id
        return anchor_message_id, occurrence_block_is_durable

    async def _resolve_canonical_turn_anchor_by_missing_turn_structure(
        self,
        *,
        session_id: UUID,
        ai_metadata: dict[str, Any] | None,
        incoming_transcript: list[dict[str, Any]],
    ) -> UUID | None:
        """Recover one durable turn only when missing-turn structural proof is unique.

        Compaction can resubmit a granular recursion block after its request-scoped
        ``turn_id`` has been lost.  A prior consolidated projection of that same turn
        then has ``execution_id`` + ``turn_id`` but no occurrence metadata, so neither
        trace anchoring nor occurrence anchoring can reach it.

        This fallback is deliberately narrower than execution-wide deduplication.  It
        requires an occurrence-bearing incoming block with no turn identity, considers
        only contiguous durable assistant/tool blocks with the same execution, an
        explicit turn identity, and no occurrence identity, and accepts exactly one
        block whose lossless reconciliation adds no rows and verifies complete durable
        and incoming coverage.  Zero or ambiguous matches preserve the normal append.
        """
        identity = self._extract_incoming_occurrence_identity(
            ai_metadata=ai_metadata,
            incoming_transcript=incoming_transcript,
        )
        if identity is None:
            return None
        execution_id, _occurrence_group = identity

        if isinstance(ai_metadata, dict) and self._normalize_trace_value(ai_metadata.get("turn_id")):
            return None
        for message_data in incoming_transcript:
            metadata = message_data.get("metadata") if isinstance(message_data, dict) else None
            if isinstance(metadata, dict) and self._normalize_trace_value(metadata.get("turn_id")):
                return None

        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.message_metadata["execution_id"].as_string() == execution_id,
            )
            .order_by(ChatMessage.message_order)
        )
        result = await self.db.execute(stmt)
        scalar_rows = getattr(result, "scalars", None)
        session_rows = list(scalar_rows().all()) if callable(scalar_rows) else []

        candidate_blocks: list[list[ChatMessage]] = []
        current_block: list[ChatMessage] = []
        current_turn_id: str | None = None
        previous_order: int | None = None
        for row in session_rows:
            metadata = row.message_metadata if isinstance(getattr(row, "message_metadata", None), dict) else {}
            row_execution_id = self._normalize_trace_value(metadata.get("execution_id"))
            row_turn_id = self._normalize_trace_value(metadata.get("turn_id"))
            row_occurrence_group = self._normalize_recursion_occurrence_group(
                metadata.get("recursion_occurrence_group")
            )
            row_sender_type = self._normalize_projection_sender_type(row.sender_type)
            row_order = getattr(row, "message_order", None)
            is_candidate_row = (
                row_execution_id == execution_id
                and row_turn_id is not None
                and row_occurrence_group is None
                and row_sender_type in {"assistant", "tool"}
                and isinstance(row_order, int)
                and not isinstance(row_order, bool)
            )
            if not is_candidate_row:
                if current_block:
                    candidate_blocks.append(current_block)
                current_block = []
                current_turn_id = None
                previous_order = None
                continue
            if current_block and (
                row_turn_id != current_turn_id
                or previous_order is None
                or row_order != previous_order + 1
            ):
                candidate_blocks.append(current_block)
                current_block = []
            if not current_block:
                current_turn_id = row_turn_id
            current_block.append(row)
            previous_order = row_order
        if current_block:
            candidate_blocks.append(current_block)

        matching_anchors: list[UUID] = []
        for candidate_rows in candidate_blocks:
            anchor_row = candidate_rows[0]
            anchor_message_id = getattr(anchor_row, "message_id", None)
            if (
                self._normalize_projection_sender_type(anchor_row.sender_type) != "assistant"
                or not isinstance(anchor_message_id, UUID)
            ):
                continue
            durable_transcript = project_durable_turn_rows(candidate_rows)
            if not durable_transcript or len(durable_transcript) != len(candidate_rows):
                continue
            reconciled_transcript, reconciled_incoming = reconcile_canonical_turn_transcript(
                durable_transcript=durable_transcript,
                incoming_transcript=incoming_transcript,
            )
            if len(reconciled_transcript) != len(durable_transcript):
                continue
            coverage_receipt = build_projection_coverage_receipt(
                durable_transcript=durable_transcript,
                incoming_transcript=reconciled_incoming,
                persisted_transcript=reconciled_transcript,
            )
            if (
                coverage_receipt.get("coverage_verified") is not True
                or coverage_receipt.get("durable_row_count") != len(durable_transcript)
                or coverage_receipt.get("persisted_row_count") != len(durable_transcript)
            ):
                continue
            matching_anchors.append(anchor_message_id)

        if len(matching_anchors) == 1:
            return matching_anchors[0]
        if len(matching_anchors) > 1:
            logger.warning(
                "[MessageRepository] Refused ambiguous missing-turn canonical anchor recovery: "
                "session_id=%s execution_id=%s candidate_count=%s",
                session_id,
                execution_id,
                len(matching_anchors),
            )
        return None

    @classmethod
    def _normalize_persisted_recursion_occurrence_indices(
        cls,
        rows: list[ChatMessage],
    ) -> bool:
        """Assign occurrence indexes from the rows that actually reached storage.

        Runtime messages can temporarily contain duplicate/replayed projections that
        reconciliation later removes.  Their pre-persistence occurrence indexes are
        therefore only local ordering hints and may contain gaps.  The canonical turn
        writer owns the durable occurrence order, so it must rebase each persisted
        group by ``message_order`` before issuing the exact-row receipt.
        """

        rows_by_group: dict[str, list[ChatMessage]] = {}
        invalid_groups: set[str] = set()
        for row in rows:
            metadata = (
                row.message_metadata
                if isinstance(getattr(row, "message_metadata", None), dict)
                else {}
            )
            occurrence_group = cls._normalize_recursion_occurrence_group(
                metadata.get("recursion_occurrence_group")
            )
            if not occurrence_group:
                continue
            message_id = str(getattr(row, "message_id", None) or "").strip()
            message_order = getattr(row, "message_order", None)
            if (
                not message_id
                or not isinstance(message_order, int)
                or isinstance(message_order, bool)
            ):
                invalid_groups.add(occurrence_group)
                continue
            rows_by_group.setdefault(occurrence_group, []).append(row)

        changed = False
        for occurrence_group, group_rows in rows_by_group.items():
            if occurrence_group in invalid_groups:
                continue
            ordered_rows = sorted(group_rows, key=lambda row: row.message_order)
            identities = {
                (str(row.message_id), row.message_order)
                for row in ordered_rows
            }
            if len(identities) != len(ordered_rows):
                continue
            for occurrence_index, row in enumerate(ordered_rows):
                metadata = (
                    row.message_metadata
                    if isinstance(getattr(row, "message_metadata", None), dict)
                    else {}
                )
                if metadata.get("recursion_occurrence_index") == occurrence_index:
                    continue
                updated_metadata = dict(metadata)
                updated_metadata["recursion_occurrence_index"] = occurrence_index
                # An expected-row receipt made from a previous ordering can no longer
                # attest this row set.  Rebuild it only after the rebased rows flush.
                updated_metadata.pop("recursion_occurrence_expected_rows", None)
                row.message_metadata = sanitize_message_metadata_for_persistence(
                    updated_metadata
                )
                changed = True
        return changed

    @classmethod
    def _build_recursion_occurrence_row_receipts(
        cls,
        rows: list[ChatMessage],
    ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        persisted_row_receipts: list[dict[str, Any]] = []
        rows_by_group: dict[str, dict[int, dict[str, Any]]] = {}
        identities_by_group: dict[str, set[tuple[str, int]]] = {}
        invalid_groups: set[str] = set()
        for row in rows:
            message_id = str(getattr(row, "message_id", None) or "").strip()
            message_order = getattr(row, "message_order", None)
            row_identity = {
                "message_id": message_id,
                "message_order": message_order,
            }
            row_receipt: dict[str, Any] = dict(row_identity)
            metadata = row.message_metadata if isinstance(getattr(row, "message_metadata", None), dict) else {}
            occurrence_group = cls._normalize_recursion_occurrence_group(
                metadata.get("recursion_occurrence_group")
            )
            if occurrence_group:
                occurrence_index = metadata.get("recursion_occurrence_index")
                row_receipt["recursion_occurrence_group"] = occurrence_group
                if isinstance(occurrence_index, int) and not isinstance(occurrence_index, bool):
                    row_receipt["recursion_occurrence_index"] = occurrence_index
                if (
                    not message_id
                    or not isinstance(message_order, int)
                    or isinstance(message_order, bool)
                    or not isinstance(occurrence_index, int)
                    or isinstance(occurrence_index, bool)
                    or occurrence_index < 0
                ):
                    invalid_groups.add(occurrence_group)
                elif occurrence_group not in invalid_groups:
                    identity = (message_id, message_order)
                    group_identities = identities_by_group.setdefault(occurrence_group, set())
                    group_rows = rows_by_group.setdefault(occurrence_group, {})
                    if occurrence_index in group_rows or identity in group_identities:
                        invalid_groups.add(occurrence_group)
                    else:
                        group_identities.add(identity)
                        group_rows[occurrence_index] = row_identity
            persisted_row_receipts.append(row_receipt)

        expected_rows_by_group: dict[str, list[dict[str, Any]]] = {}
        for occurrence_group, group_rows in rows_by_group.items():
            if (
                occurrence_group in invalid_groups
                or not group_rows
                or set(group_rows) != set(range(len(group_rows)))
            ):
                continue
            expected_rows_by_group[occurrence_group] = clone_json_value(
                [group_rows[index] for index in range(len(group_rows))]
            )
        return persisted_row_receipts, expected_rows_by_group

    @staticmethod
    def _stamp_recursion_occurrence_expected_rows(
        rows: list[ChatMessage],
        expected_rows_by_group: dict[str, list[dict[str, Any]]],
    ) -> bool:
        changed = False
        for row in rows:
            metadata = row.message_metadata if isinstance(getattr(row, "message_metadata", None), dict) else {}
            occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            expected_rows = expected_rows_by_group.get(occurrence_group)
            if not occurrence_group or not expected_rows:
                continue
            normalized_expected_rows = clone_json_value(expected_rows)
            if metadata.get("recursion_occurrence_expected_rows") == normalized_expected_rows:
                continue
            updated_metadata = dict(metadata)
            updated_metadata["recursion_occurrence_expected_rows"] = normalized_expected_rows
            row.message_metadata = sanitize_message_metadata_for_persistence(updated_metadata)
            changed = True
        return changed

    @staticmethod
    def _stamp_persisted_canonical_turn_transcript(
        rows: list[ChatMessage],
        persisted_transcript: list[dict[str, Any]],
    ) -> bool:
        """Seal the actual durable row identities into the persisted transcript owner."""
        if not rows or not persisted_transcript:
            return False
        row = rows[-1]
        metadata = row.message_metadata if isinstance(getattr(row, "message_metadata", None), dict) else {}
        normalized_transcript = clone_json_value(persisted_transcript)
        if metadata.get("canonical_turn_transcript") == normalized_transcript:
            return False
        updated_metadata = dict(metadata)
        updated_metadata["canonical_turn_transcript"] = normalized_transcript
        persisted_metadata = sanitize_message_metadata_for_persistence(updated_metadata)
        # General runtime metadata sanitization must continue to reject transcript
        # inputs. Only this writer-owned seal may reattach the transcript after it
        # has been rebuilt from the rows that were actually flushed and reloaded.
        persisted_metadata["canonical_turn_transcript"] = clone_json_value(normalized_transcript)
        row.message_metadata = persisted_metadata
        return True

    async def _persist_canonical_turn_transcript(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        message_id: UUID | str | None,
        canonical_turn_transcript: list[dict[str, Any]],
        ai_metadata: dict[str, Any] | None,
        processing_time_ms: int | None,
        nul_counter: list[int],
    ) -> tuple[UUID, dict[str, Any] | None, dict[str, Any]]:
        normalized_messages = self._validate_canonical_turn_transcript_for_persistence(canonical_turn_transcript)
        effective_ai_metadata = ai_metadata
        existing_rows: list[ChatMessage] = []
        has_following_rows = False

        if message_id is None:
            # An anchorless caller must never re-INSERT an already durable recursion
            # block. Trace anchoring cannot reach these rows (they carry execution_id
            # and recursion_occurrence_group but no turn_id), so bind the block to its
            # durable head here; otherwise the write falls through to a session-tail
            # append and duplicates rows that are already persisted.
            resolved_anchor, occurrence_block_is_durable = (
                await self._resolve_canonical_turn_anchor_by_occurrence_block(
                    session_id=session_id,
                    ai_metadata=ai_metadata,
                    incoming_transcript=normalized_messages,
                )
            )
            if resolved_anchor is not None:
                logger.info(
                    "[MessageRepository] Bound anchorless canonical transcript to durable "
                    "recursion occurrence head: session_id=%s message_id=%s",
                    session_id,
                    resolved_anchor,
                )
                message_id = resolved_anchor
            elif occurrence_block_is_durable:
                raise ValueError(
                    "Canonical assistant transcript re-submission matches a durable recursion "
                    "occurrence block that has no assistant anchor row"
                )

        if message_id is None:
            resolved_anchor = await self._resolve_canonical_turn_anchor_by_missing_turn_structure(
                session_id=session_id,
                ai_metadata=ai_metadata,
                incoming_transcript=normalized_messages,
            )
            if resolved_anchor is not None:
                logger.info(
                    "[MessageRepository] Recovered unique durable canonical turn anchor for "
                    "missing-turn compaction persistence: session_id=%s message_id=%s",
                    session_id,
                    resolved_anchor,
                )
                message_id = resolved_anchor

        if message_id is not None:
            existing_rows, has_following_rows = await self._resolve_existing_canonical_turn_rows(
                session_id=session_id,
                message_id=message_id,
                ai_metadata=ai_metadata,
            )
            effective_ai_metadata, conflicting_identity_keys = (
                self._rebind_canonical_update_metadata_to_durable_identity(
                    incoming_metadata=ai_metadata,
                    target_metadata=(
                        existing_rows[0].message_metadata
                        if existing_rows and isinstance(existing_rows[0].message_metadata, dict)
                        else None
                    ),
                )
            )
            if conflicting_identity_keys:
                logger.warning(
                    "[MessageRepository] Rebound canonical assistant transcript update to durable target identity: "
                    "session_id=%s message_id=%s conflicting_keys=%s",
                    session_id,
                    message_id,
                    conflicting_identity_keys,
                )

        durable_transcript = project_durable_turn_rows(existing_rows)
        reconciled_messages, reconciled_incoming = reconcile_canonical_turn_transcript(
            durable_transcript=durable_transcript,
            incoming_transcript=normalized_messages,
        )
        # The incoming projection is validated before reconciliation, but the
        # durable base may predate that invariant (or have been written by a
        # failed/legacy projection path). Reconciliation deliberately never
        # deletes durable rows, so close any inherited dangling call by
        # appending a synthetic result rather than letting it poison a later
        # terminal receipt.
        reconciled_messages = repair_canonical_tool_turn_transcript(
            reconciled_messages,
            reason="reconciled_durable_tool_turn_repaired",
        )
        if not reconciled_messages:
            raise ValueError("Canonical assistant transcript reconciliation produced no persistable rows")

        append_past_meta_separators = False
        if existing_rows and has_following_rows and len(reconciled_messages) > len(existing_rows):
            last_projected_order = existing_rows[-1].message_order
            if isinstance(last_projected_order, int) and await self._following_rows_are_all_meta_separators(
                session_id=session_id,
                last_projected_order=last_projected_order,
            ):
                append_past_meta_separators = True
            else:
                raise ValueError(
                    "Canonical assistant transcript update requires the target turn projection to reach the tail row before appending new rows"
                )

        written_message_ids: list[UUID] = []
        next_order: int | None = None
        if existing_rows:
            start_order = existing_rows[0].message_order
            if not isinstance(start_order, int):
                raise ValueError("Canonical turn anchor has invalid message_order")
        else:
            start_order = await self._get_next_message_order(session_id)
            next_order = start_order

        last_index = len(reconciled_messages) - 1
        last_seen_tool_calls: list[dict[str, Any]] | None = None
        for idx, message_data in enumerate(reconciled_messages):
            if self._normalize_canonical_turn_message_role(message_data) == "assistant":
                tool_calls_for_message = message_data.get("tool_calls")
                if isinstance(tool_calls_for_message, list):
                    last_seen_tool_calls = tool_calls_for_message
            elif last_seen_tool_calls and not isinstance(message_data.get("paired_tool_calls"), list):
                message_data = {**message_data, "paired_tool_calls": last_seen_tool_calls}

            values = self._build_canonical_turn_message_values(
                message_data=message_data,
                is_last=idx == last_index,
                ai_metadata=effective_ai_metadata,
                processing_time_ms=processing_time_ms,
                nul_counter=nul_counter,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                canonical_turn_transcript_owner=reconciled_messages,
            )
            if idx < len(existing_rows):
                row = existing_rows[idx]
                self._apply_verified_reconciled_canonical_turn_row(
                    row=row,
                    values=values,
                    row_index=idx,
                )
                written_message_ids.append(row.message_id)
                continue

            if next_order is None:
                if append_past_meta_separators:
                    next_order = await self._get_next_message_order(session_id)
                else:
                    last_existing_order = existing_rows[-1].message_order
                    if not isinstance(last_existing_order, int):
                        raise ValueError("Canonical turn tail has invalid message_order")
                    next_order = last_existing_order + 1

            inserted_id = await self._insert_canonical_turn_message(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                message_order=next_order,
                values=values,
            )
            written_message_ids.append(inserted_id)
            next_order += 1

        await self.db.flush()
        persisted_rows = await self._reload_canonical_turn_rows_by_ids(
            session_id=session_id,
            start_order=start_order,
            message_ids=written_message_ids,
        )
        if self._normalize_persisted_recursion_occurrence_indices(persisted_rows):
            await self.db.flush()
            persisted_rows = await self._reload_canonical_turn_rows_by_ids(
                session_id=session_id,
                start_order=start_order,
                message_ids=written_message_ids,
            )
        persisted_row_receipts, expected_rows_by_group = self._build_recursion_occurrence_row_receipts(
            persisted_rows
        )
        if self._stamp_recursion_occurrence_expected_rows(persisted_rows, expected_rows_by_group):
            await self.db.flush()
            persisted_rows = await self._reload_canonical_turn_rows_by_ids(
                session_id=session_id,
                start_order=start_order,
                message_ids=written_message_ids,
            )
            persisted_row_receipts, expected_rows_by_group = self._build_recursion_occurrence_row_receipts(
                persisted_rows
            )
        persisted_transcript = project_durable_turn_rows(persisted_rows)
        if self._stamp_persisted_canonical_turn_transcript(persisted_rows, persisted_transcript):
            await self.db.flush()
            persisted_rows = await self._reload_canonical_turn_rows_by_ids(
                session_id=session_id,
                start_order=start_order,
                message_ids=written_message_ids,
            )
            persisted_row_receipts, expected_rows_by_group = self._build_recursion_occurrence_row_receipts(
                persisted_rows
            )
            persisted_transcript = project_durable_turn_rows(persisted_rows)
        coverage_receipt = build_projection_coverage_receipt(
            durable_transcript=durable_transcript,
            incoming_transcript=reconciled_incoming,
            persisted_transcript=persisted_transcript,
            persisted_rows=persisted_row_receipts,
        )
        require_verified_projection_coverage(coverage_receipt, require_persisted_rows=True)
        return written_message_ids[0], effective_ai_metadata, coverage_receipt

    async def save_message(
        self,
        session_id: UUID,
        sender_id: UUID,
        content: UniversalContent,
        sender_type: str = "user",
        ai_instance_id: UUID | None = None,
        attachments: list[dict] | None = None,
        metadata: dict | None = None,
        processing_time_ms: int | None = None,
        tool_calls: list[dict] | None = None,
        tool_call_id: str | None = None,
        ledger_owner_path: str | None = None,
        message_id: UUID | None = None,
        rollback_on_error: bool = True,
    ) -> ChatMessage:
        """메시지 저장 - 모든 세션 타입 공통.

        ``rollback_on_error=False`` is reserved for callers that own a nested
        transaction/savepoint and need to preserve the surrounding unit of work.
        """
        try:
            message_order = await self._get_next_message_order(session_id)
            raw_content = content
            if sender_type == "tool":
                raw_content = self._materialize_tool_content_for_storage(content)
            prepared_content = self._prepare_multimodal_content(raw_content)
            content_parts = to_content_parts(content)
            final_metadata = self._build_message_metadata_for_save(
                content_parts=content_parts,
                attachments=attachments,
                metadata=metadata,
                sender_type=sender_type,
                sender_id=sender_id,
                ai_instance_id=ai_instance_id,
            )

            nul_counter = [0]
            prepared_content, final_metadata, tool_calls, tool_call_id = self._sanitize_message_fields(
                prepared_content=prepared_content,
                metadata=final_metadata,
                tool_calls=tool_calls,
                tool_call_id=tool_call_id,
                nul_counter=nul_counter,
            )
            if nul_counter[0] > 0:
                logger.warning(
                    "[MessageRepository] Removed %d NUL character(s) before save_message (session_id=%s, sender_type=%s)",
                    nul_counter[0],
                    session_id,
                    sender_type,
                )
            if tool_calls or tool_call_id:
                logger.debug(
                    "[MessageRepository] Saving message with tool data: sender_type=%s, tool_calls_count=%d, tool_call_id=%s",
                    sender_type,
                    len(tool_calls) if tool_calls else 0,
                    tool_call_id,
                )

            message_identity = {"message_id": message_id} if message_id is not None else {}
            message = ChatMessage(
                **message_identity,
                session_id=session_id,
                user_id=sender_id,
                ai_instance_id=ai_instance_id,
                content=prepared_content,
                sender_type=sender_type,
                message_order=message_order,
                message_metadata=final_metadata,
                processing_time_ms=processing_time_ms,
                tool_calls=tool_calls,
                tool_call_id=tool_call_id,
            )
            self.db.add(message)
            await self.db.flush()
            await self._persist_token_ledger_entry(
                session_id=session_id,
                user_id=sender_id,
                ai_instance_id=ai_instance_id,
                message_id=message.message_id,
                sender_type=sender_type,
                message_order=message_order,
                metadata=final_metadata,
                ledger_owner_path=self._resolve_ledger_owner_path(ledger_owner_path, default="save_message"),
                raw_metadata=metadata if isinstance(metadata, dict) else None,
            )
            logger.debug(
                "Saved message %s to session %s (order=%d, tools=%d)",
                message.message_id,
                session_id,
                message_order,
                len(tool_calls or []),
            )
            return message
        except Exception as e:
            if rollback_on_error:
                await self.db.rollback()
            logger.error("Failed to save message: %s", e)
            raise

    async def update_message(
        self, message_id: UUID, content: UniversalContent | None = None, metadata: dict[str, Any] | None = None,
        *, if_current: Callable[[ChatMessage], bool] | None = None,
    ) -> None:
        """Update one row; a conditional enrichment must see the latest locked version."""
        try:
            values: dict[str, Any] = {}
            nul_counter = [0]
            if content is not None:
                values["content"] = self._strip_nul_chars(self._prepare_multimodal_content(content), nul_counter)
            if metadata is not None:
                sanitized_meta = sanitize_message_metadata_for_persistence(metadata)
                values["message_metadata"] = self._strip_nul_chars(sanitized_meta, nul_counter)
            if not values:
                return

            if if_current is None:
                row = await self._get_message_row_by_id(message_id)
            else:
                # Do not base a terminal update on the identity map from turn start.
                # The lock lasts through the caller's commit, not through generation.
                row = await self.db.get(ChatMessage, message_id, populate_existing=True, with_for_update=True)
            if row is None:
                raise ValueError(f"Cannot update missing message_id={message_id}")
            if if_current is not None and not if_current(row):
                return
            if "content" in values:
                row.content = values["content"]
            if "message_metadata" in values:
                row.message_metadata = values["message_metadata"]
            await self.db.flush()
            if nul_counter[0] > 0:
                logger.warning(
                    "[MessageRepository] Removed %d NUL character(s) before update_message (message_id=%s)",
                    nul_counter[0],
                    message_id,
                )
            logger.debug("Updated message %s", message_id)
        except Exception as e:
            await self.db.rollback()
            logger.error("Failed to update message %s: %s", message_id, e)
            raise

    def _build_upsert_assistant_values(
        self,
        *,
        content: UniversalContent | None,
        tool_calls: list[dict] | None,
        ai_metadata: dict[str, Any] | None,
        processing_time_ms: int | None,
        nul_counter: list[int],
        user_id: UUID | str | None = None,
        ai_instance_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        if content is not None:
            values["content"] = self._strip_nul_chars(self._prepare_multimodal_content(content), nul_counter)
        if tool_calls is not None:
            values["tool_calls"] = self._strip_nul_chars(tool_calls, nul_counter)
        if processing_time_ms is not None:
            values["processing_time_ms"] = processing_time_ms

        if ai_metadata is None:
            return values

        actor_enriched_metadata = with_actor_metadata(
            ai_metadata,
            sender_type="assistant",
            sender_id=user_id,
            ai_instance_id=ai_instance_id,
        )
        sanitized_meta = sanitize_message_metadata_for_persistence(actor_enriched_metadata)
        cleaned_meta = self._strip_nul_chars(sanitized_meta, nul_counter)
        values["message_metadata"] = cleaned_meta
        return values

    async def upsert_assistant_message(
        self,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        message_id: UUID | str | None = None,
        content: UniversalContent | None = None,
        tool_calls: list[dict] | None = None,
        ai_metadata: dict[str, Any] | None = None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
        processing_time_ms: int | None = None,
        ledger_owner_path: str | None = None,
        rollback_on_error: bool = True,
        projection_coverage_receipts: list[dict[str, Any]] | None = None,
        refresh_session_turn_search_projection: bool = True,
    ) -> UUID:
        """AI 메시지 점진적 업데이트 (Incremental Upsert).

        ``rollback_on_error=False`` is reserved for callers that contain this
        write in their own savepoint (e.g. the journal writer's transactional
        projection) and must not lose the surrounding unit of work.
        """
        started_at = time.perf_counter()
        values: dict[str, Any] | None = None
        operation = "update" if message_id else "insert"
        try:
            nul_counter = [0]
            normalized_canonical_turn_transcript = self._extract_canonical_turn_transcript(canonical_turn_transcript)
            if normalized_canonical_turn_transcript:
                saved_id, effective_ai_metadata, coverage_receipt = await self._persist_canonical_turn_transcript(
                    session_id=session_id,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    message_id=message_id,
                    canonical_turn_transcript=normalized_canonical_turn_transcript,
                    ai_metadata=ai_metadata,
                    processing_time_ms=processing_time_ms,
                    nul_counter=nul_counter,
                )
                saved_order = await self._get_message_order_by_id(saved_id)
                await self._persist_token_ledger_entry(
                    session_id=session_id,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    message_id=saved_id,
                    sender_type="assistant",
                    message_order=saved_order,
                    metadata=effective_ai_metadata if isinstance(effective_ai_metadata, dict) else None,
                    ledger_owner_path=self._resolve_ledger_owner_path(
                        ledger_owner_path,
                        default="assistant_upsert.canonical_transcript",
                    ),
                    raw_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
                )
                if refresh_session_turn_search_projection:
                    await self._try_refresh_session_turn_search_projection(
                        session_id=session_id,
                        metadata=effective_ai_metadata,
                    )
                if projection_coverage_receipts is not None:
                    projection_coverage_receipts.append(clone_json_value(coverage_receipt))
                return saved_id

            if self._requires_canonical_turn_transcript(
                tool_calls=tool_calls,
                metadata=ai_metadata,
                canonical_turn_transcript=normalized_canonical_turn_transcript,
            ):
                raise ValueError(
                    "Assistant tool transcript persistence requires canonical_turn_transcript; flat tool activity is invalid"
                )

            values = self._build_upsert_assistant_values(
                content=content,
                tool_calls=tool_calls,
                ai_metadata=ai_metadata,
                processing_time_ms=processing_time_ms,
                nul_counter=nul_counter,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
            )

            if message_id:
                row = await self._get_message_row_by_id(message_id)
                if row is None:
                    raise ValueError(f"Assistant message_id={message_id} does not exist for incremental projection")
                if row.session_id != session_id:
                    raise ValueError(f"Assistant message_id={message_id} does not belong to session_id={session_id}")
                await self._merge_existing_message_row(
                    row=row,
                    values=values,

                    field_name="assistant incremental projection",
                )
                await self.db.flush()
                await self._persist_token_ledger_entry(
                    session_id=session_id,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    message_id=message_id,
                    sender_type="assistant",
                    message_order=getattr(row, "message_order", None),
                    metadata=row.message_metadata if isinstance(row.message_metadata, dict) else None,
                    ledger_owner_path=self._resolve_ledger_owner_path(
                        ledger_owner_path,
                        default="assistant_upsert.update",
                    ),
                    raw_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
                )
                elapsed_ms = (time.perf_counter() - started_at) * 1000
                self._log_assistant_upsert_perf(
                    operation=operation,
                    session_id=session_id,
                    message_id=message_id,
                    values=values,
                    source_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
                    elapsed_ms=elapsed_ms,
                    success=True,
                )
                return message_id

            message_order = await self._get_next_message_order(session_id)
            new_msg = ChatMessage(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                sender_type="assistant",
                message_order=message_order,
                content=values.get("content", []),
                tool_calls=values.get("tool_calls"),
                message_metadata=values.get("message_metadata", {}),
                processing_time_ms=values.get("processing_time_ms"),
            )
            self.db.add(new_msg)
            await self.db.flush()
            await self._persist_token_ledger_entry(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                message_id=new_msg.message_id,
                sender_type="assistant",
                message_order=message_order,
                metadata=values.get("message_metadata") if isinstance(values.get("message_metadata"), dict) else None,
                ledger_owner_path=self._resolve_ledger_owner_path(
                    ledger_owner_path,
                    default="assistant_upsert.insert",
                ),
                raw_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
            )
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            self._log_assistant_upsert_perf(
                operation=operation,
                session_id=session_id,
                message_id=new_msg.message_id,
                values=values,
                source_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
                elapsed_ms=elapsed_ms,
                success=True,
            )
            return new_msg.message_id
        except Exception as e:
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            if rollback_on_error:
                self._log_assistant_upsert_perf(
                    operation=operation,
                    session_id=session_id,
                    message_id=message_id,
                    values=values,
                    source_metadata=ai_metadata if isinstance(ai_metadata, dict) else None,
                    elapsed_ms=elapsed_ms,
                    success=False,
                    error=e,
                )
                await self.db.rollback()
                logger.error("Failed to upsert assistant message: %s", e)
            else:
                # The caller-owned savepoint/transaction is the failure-classification
                # boundary. Keep local traceback evidence at DEBUG without emitting a
                # duplicate problem signal before the owner logs the fail-open outcome.
                logger.debug(
                    "[MessageRepository] Assistant upsert failed inside caller-owned transactional boundary; "
                    "propagating to boundary owner: %s",
                    e,
                    exc_info=True,
                )
            raise

    async def _find_latest_tool_message_by_call_id(
        self,
        *,
        session_id: UUID,
        tool_call_id: str,
    ) -> ChatMessage | None:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.sender_type == "tool",
                ChatMessage.tool_call_id == tool_call_id,
            )
            .order_by(ChatMessage.message_order.desc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def upsert_tool_message(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        tool_call_id: str,
        content: UniversalContent,
        metadata: dict[str, Any] | None = None,
    ) -> UUID:
        normalized_tool_call_id = str(tool_call_id or "").strip()
        if not normalized_tool_call_id:
            raise ValueError("tool_call_id is required for tool message upsert")

        started_at = time.perf_counter()
        try:
            raw_content = self._materialize_tool_content_for_storage(content)
            prepared_content = self._prepare_multimodal_content(raw_content)
            content_parts = to_content_parts(content)
            final_metadata = self._build_message_metadata_for_save(
                content_parts=content_parts,
                attachments=None,
                metadata=metadata,
                sender_type="tool",
                sender_id=user_id,
                ai_instance_id=ai_instance_id,
            )

            nul_counter = [0]
            prepared_content, final_metadata, _tool_calls, clean_tool_call_id = self._sanitize_message_fields(
                prepared_content=prepared_content,
                metadata=final_metadata,
                tool_calls=None,
                tool_call_id=normalized_tool_call_id,
                nul_counter=nul_counter,
            )
            existing = await self._find_latest_tool_message_by_call_id(
                session_id=session_id,
                tool_call_id=clean_tool_call_id or normalized_tool_call_id,
            )
            if existing is not None:
                existing.content = prepared_content
                existing.message_metadata = sanitize_message_metadata_for_persistence(
                    self._merge_append_only_metadata(
                        existing_metadata=existing.message_metadata if isinstance(existing.message_metadata, dict) else {},
                        incoming_metadata=final_metadata,
                    )
                )
                if ai_instance_id is not None:
                    existing.ai_instance_id = ai_instance_id
                existing.tool_call_id = clean_tool_call_id or normalized_tool_call_id
                await self.db.flush()
                return existing.message_id

            saved = await self.save_message(
                session_id=session_id,
                sender_id=user_id,
                content=content,
                sender_type="tool",
                ai_instance_id=ai_instance_id,
                metadata=metadata,
                tool_call_id=clean_tool_call_id or normalized_tool_call_id,
            )
            return saved.message_id
        except Exception as e:
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            logger.error(
                "Failed to upsert tool message for session %s (tool_call_id=%s, elapsed_ms=%.2f): %s",
                session_id,
                normalized_tool_call_id,
                elapsed_ms,
                e,
            )
            await self.db.rollback()
            raise

    async def upsert_incremental_projection(
        self,
        *,
        event_type: str,
        payload: dict[str, Any] | None,
        rollback_on_error: bool = True,
        projection_coverage_receipts: list[dict[str, Any]] | None = None,
        input_projection_receipt: dict[str, str] | None = None,
    ) -> UUID | None:
        normalized_event_type = str(event_type or "").strip().lower()
        envelope = payload if isinstance(payload, dict) else {}
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}

        if normalized_event_type not in {
            "assistant_stream_progress",
            "partial_content",
            "worker_fact",
            "compaction_fact",
            "input_injection",
        }:
            return None

        session_id = self._coerce_projection_uuid(envelope.get("session_id"))
        user_id = self._coerce_projection_uuid(envelope.get("user_id"))
        if session_id is None or user_id is None:
            return None

        if normalized_event_type == "compaction_fact":
            metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else None
            snapshot_id = str(
                data.get("snapshot_id")
                or (metadata.get("session_compaction_snapshot_id") if isinstance(metadata, dict) else "")
                or ""
            ).strip()
            user_message = data.get("user_message")
            if not snapshot_id or user_message in (None, "", []):
                return None

            return await service_ports.project_compaction_summary_message(
                db_session=self.db,
                session_id=session_id,
                ai_instance_id=self._coerce_projection_uuid(envelope.get("ai_instance_id")),
                user_id=user_id,
                user_message=user_message,
                metadata=metadata,
                snapshot_id=snapshot_id,
            )

        if normalized_event_type == "worker_fact":
            # worker_fact terminal payload is owned by the execution_event_journal and,
            # for notify/autowake, by the durable worker_fact_terminal_parent_continuation
            # user/steering input. Do not project it into the original delegate tool row:
            # that row is the launch ACK/ticket handle and mutating it creates duplicate
            # or order-divergent model history.
            return None

        if normalized_event_type == "input_injection":
            injected_user_message = data.get("user_message")
            if injected_user_message is None:
                injected_user_message = data.get("text", "")
            injected_metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
            projection_metadata = {
                **clone_json_value(injected_metadata),
                "execution_id": str(envelope.get("execution_id") or "").strip() or None,
                "turn_id": str(envelope.get("turn_id") or "").strip() or None,
            }
            if isinstance(projection_metadata.get("skill_invocation"), dict):
                projection_metadata.setdefault("canonical_turn_transcript_hint", "skill_input_injection")
                projection_metadata.setdefault("input_injection_owner", "skill")
                projection_metadata.setdefault("is_meta", True)
                projection_metadata.setdefault("visibility", "model_context")
                projection_metadata.setdefault("user_visible_projection", False)
                projection_metadata.setdefault("exclude_from_compaction_original_user_prompt", True)
            saved = await self.save_message(
                session_id=session_id,
                sender_id=user_id,
                ai_instance_id=self._coerce_projection_uuid(envelope.get("ai_instance_id")),
                sender_type="user",
                content=clone_json_value(injected_user_message),
                metadata=projection_metadata,
                rollback_on_error=rollback_on_error,
            )
            if (
                input_projection_receipt is not None
                and projection_metadata.get("durable_owner_input_boundary") is True
                and not projection_metadata.get("durable_actor_input_boundary")
            ):
                # PostgreSQL RETURNING supplies the bubble's server timestamp at
                # flush. Do not trigger async lazy I/O or invent a missing time.
                timestamp = getattr(saved, "__dict__", {}).get("timestamp")
                if isinstance(timestamp, datetime) and timestamp.utcoffset() is not None:
                    input_projection_receipt.update(
                        status="committed", message_id=str(saved.message_id), timestamp=timestamp.isoformat()
                    )
            return saved.message_id

        assistant_metadata = (
            clone_json_value(data.get("metadata"))
            if isinstance(data.get("metadata"), dict)
            else {}
        )
        return await self.upsert_assistant_message(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=self._coerce_projection_uuid(envelope.get("ai_instance_id")),
            message_id=self._coerce_projection_uuid(data.get("message_id")),
            content=data.get("content"),
            ai_metadata=assistant_metadata or None,
            rollback_on_error=rollback_on_error,
            canonical_turn_transcript=(
                data.get("canonical_turn_transcript")
                if isinstance(data.get("canonical_turn_transcript"), list)
                else None
            ),
            processing_time_ms=(
                int(data.get("processing_time_ms"))
                if isinstance(data.get("processing_time_ms"), int)
                else None
            ),
            ledger_owner_path=f"projection.{normalized_event_type}",
            projection_coverage_receipts=projection_coverage_receipts,
            refresh_session_turn_search_projection=normalized_event_type != "assistant_stream_progress",
        )

    async def _get_next_message_order(self, session_id: UUID) -> int:
        max_order = await self._get_session_max_message_order(session_id)
        if isinstance(max_order, int):
            return max_order + 1
        return 0
