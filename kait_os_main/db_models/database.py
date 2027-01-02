# 파일명: db_models/database.py

import asyncio
import logging
import os
import time
import traceback
from contextlib import suppress
from contextvars import ContextVar
from typing import Any, Awaitable, TypeVar
from urllib.parse import quote

from anyio import CancelScope
from sqlalchemy import event
from sqlalchemy.exc import IllegalStateChangeError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import NullPool

from kait_os_main.core.common.observability import emit_execution_trace

# core.config가 존재하는지 확인하고 import
try:
    from kait_os_main.core.config import config

    use_config = True
except ImportError:
    # config 모듈이 없으면 기존 방식 사용
    from kait_os_main.config.bootstrap import load_env

    load_env()
    use_config = False

# SQLAlchemy Base 클래스 생성
Base = declarative_base()

# A column the database recomputes on UPDATE (``onupdate=func.now()``) is expired
# at flush time even with ``expire_on_commit=False``, and the next synchronous
# read on an async session raises MissingGreenlet. Installing the policy here,
# at the one place Base is created, covers every model module that imports it.
from kait_os_main.db_models.server_default_eager_load import (  # noqa: E402
    install_eager_server_defaults,
)

install_eager_server_defaults(Base)

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

# These are a deliberately bounded vocabulary, not request/session identifiers.
# Unknown caller text becomes ``other`` so tracing cannot create high-cardinality
# dimensions through a convenience argument on the shared session factory.
_DB_SESSION_PURPOSE_ALIASES = {
    "": "unspecified",
    "default": "unspecified",
    "execution.prepare": "execution_prepare",
    "execution_prepare": "execution_prepare",
    "execution.progress": "execution_progress",
    "execution_progress": "execution_progress",
    "execution.journal_batch": "execution_journal",
    "execution_journal": "execution_journal",
    "conversation.stream": "conversation_stream",
    "conversation_stream": "conversation_stream",
    "context_sensor.corpus_signature": "context_sensor_corpus_signature",
    "context_sensor_corpus_signature": "context_sensor_corpus_signature",
    "tool.user_env_prefetch": "tool_policy_snapshot",
    "tool.policy_snapshot": "tool_policy_snapshot",
    "tool_policy_snapshot": "tool_policy_snapshot",
    "tool.operation": "tool_operation",
    "tool_operation": "tool_operation",
    "trigger.admission": "trigger_admission",
    "trigger_admission": "trigger_admission",
    # Callers below pass a fixed label that the bounded vocabulary did not
    # admit, so their sessions all collapsed into ``other`` and a long hold
    # could not be attributed to any of them. These are fixed strings, not
    # caller text, so the dimension stays bounded.
    "auxiliary.session_title_eligible": "auxiliary_session_title_eligible",
    "auxiliary.session_title_sync": "auxiliary_session_title_sync",
    "auxiliary.session_title_apply": "auxiliary_session_title_apply",
    "compaction_persistence_canary.verify": "compaction_persistence_canary_verify",
    "compaction_persistence_canary.prior_flush": "compaction_persistence_canary_prior_flush",
    "execution.journal_denial_readback": "execution_journal_denial_readback",
    "execution_pending_input_snapshot": "execution_pending_input_snapshot",
    "trigger.preview": "trigger_preview",
    # Every orchestration unit-of-work caller passes a fixed label; before these
    # were admitted their sessions all collapsed into ``other`` (86 labels), so a
    # long hold could not be attributed to any of them. Fixed strings, bounded.
    "browser_login.detached_input": "browser_login_detached_input",
    "browser_login.save_attempt": "browser_login_save_attempt",
    "browser_login.save_proof": "browser_login_save_proof",
    "conversation.executor_config": "conversation_executor_config",
    "conversation.resume_load": "conversation_resume_load",
    "conversation.session_relay": "conversation_session_relay",
    "conversation.stage_result": "conversation_stage_result",
    "conversation.terminal": "conversation_terminal",
    "conversation.terminal_session_update": "conversation_terminal_session_update",
    # user_prompt_runtime_suffix_persistence.py passes this fixed label; it was
    # outside the vocabulary, so its sessions collapsed into ``other``.
    "conversation.runtime_suffix_persist": "conversation_runtime_suffix_persist",
    # write_core.py's queued session-turn search projection refresh opens its
    # own session; without this label a 6.4s hold landed in ``unspecified``.
    "session.turn_search_projection": "session_turn_search_projection",
    "execution.actor_input_command.catch_up": "execution_actor_input_command_catch_up",
    "execution.actor_input_command.consumed_check": "execution_actor_input_command_consumed_check",
    "execution.actor_input_command.live_reread": "execution_actor_input_command_live_reread",
    "execution.actor_input_command.terminal_disposition": "execution_actor_input_command_terminal_disposition",
    "execution.browser_auth_wait.consume": "execution_browser_auth_wait_consume",
    "execution.browser_auth_wait.load_resume": "execution_browser_auth_wait_load_resume",
    "execution.browser_auth_wait.prompt": "execution_browser_auth_wait_prompt",
    "execution.browser_auth_wait.verify_park": "execution_browser_auth_wait_verify_park",
    "execution.browser_auth_wait.park": "execution_browser_auth_wait_park",
    "execution.browser_auth_wait.admit": "execution_browser_auth_wait_admit",
    "execution.owner_input_wait.consume": "execution_owner_input_wait_consume",
    "execution.owner_input_wait.park": "execution_owner_input_wait_park",
    "execution.owner_input_wait.admit": "execution_owner_input_wait_admit",
    "execution.browser_login_input.scope": "execution_browser_login_input_scope",
    "execution.compaction_adoption.predecessor": "execution_compaction_adoption_predecessor",
    "execution.durable_transition.commit": "execution_durable_transition_commit",
    "execution.durable_transition.validate": "execution_durable_transition_validate",
    "execution.durable_transition.verify": "execution_durable_transition_verify",
    "execution.execution_terminal.validate_lease": "execution_execution_terminal_validate_lease",
    "execution.graph_hitl_resume_heartbeat": "execution_graph_hitl_resume_heartbeat",
    "execution.graph_hitl_resume_state_load": "execution_graph_hitl_resume_state_load",
    "execution.graph_hitl_resume_terminal": "execution_graph_hitl_resume_terminal",
    "execution.managed_restart_ack.catch_up_check": "execution_managed_restart_ack_catch_up_check",
    "execution.managed_restart_preservation_recovery": "execution_managed_restart_preservation_recovery",
    "execution.managed_restart_request.catch_up": "execution_managed_restart_request_catch_up",
    "execution.managed_restart_request.coordinator_verify": "execution_managed_restart_request_coordinator_verify",
    "execution.managed_restart_request.live_reread": "execution_managed_restart_request_live_reread",
    "execution.park.load_resume": "execution_park_load_resume",
    "execution.recursion_hitl_decision.checkpoint_load": "execution_recursion_hitl_decision_checkpoint_load",
    "execution.recursion_hitl_decision.replay_load": "execution_recursion_hitl_decision_replay_load",
    "execution.recursion_hitl_resume.barrier_check": "execution_recursion_hitl_resume_barrier_check",
    "execution.recursion_hitl_resume.consumer_lease": "execution_recursion_hitl_resume_consumer_lease",
    "execution.recursion_hitl_resume.evidence_load": "execution_recursion_hitl_resume_evidence_load",
    "execution.recursion_hitl_resume.fresh_result": "execution_recursion_hitl_resume_fresh_result",
    "execution.recursion_hitl_resume.side_effect_fence": "execution_recursion_hitl_resume_side_effect_fence",
    "execution.semantic_budget.browser_auth_link": "execution_semantic_budget_browser_auth_link",
    "execution.semantic_budget.owner_boundary": "execution_semantic_budget_owner_boundary",
    "execution.semantic_budget.park_link": "execution_semantic_budget_park_link",
    "execution.semantic_budget.read": "execution_semantic_budget_read",
    "external.execution_admission": "external_execution_admission",
    "llm.user_tool_binding": "llm_user_tool_binding",
    "orchestration.category_filesystem_scope": "orchestration_category_filesystem_scope",
    "orchestration.checkpoint_save": "orchestration_checkpoint_save",
    "orchestration.connector_profile_snapshot": "orchestration_connector_profile_snapshot",
    "orchestration.execution_user_load": "orchestration_execution_user_load",
    "orchestration.graph_load": "orchestration_graph_load",
    "orchestration.idle_compaction_load": "orchestration_idle_compaction_load",
    "orchestration.idle_context_prewarm": "orchestration_idle_context_prewarm",
    "orchestration.resume_delete": "orchestration_resume_delete",
    "orchestration.resume_graph_load": "orchestration_resume_graph_load",
    "orchestration.resume_load": "orchestration_resume_load",
    "orchestration.skill_preflight": "orchestration_skill_preflight",
    "orchestration.subgraph_load": "orchestration_subgraph_load",
    "orchestration.workspace_authority": "orchestration_workspace_authority",
    "owner_login_offer.atomic_vault_save": "owner_login_offer_atomic_vault_save",
    "owner_login_offer.issue": "owner_login_offer_issue",
    "owner_login_offer.live_notice": "owner_login_offer_live_notice",
    "owner_login_offer.protected_binding": "owner_login_offer_protected_binding",
    "owner_login_offer.record_evidence": "owner_login_offer_record_evidence",
    "owner_login_offer.scan": "owner_login_offer_scan",
    "owner_login_offer.settle": "owner_login_offer_settle",
    "processor.claude_harness.credentials": "processor_claude_harness_credentials",
    "processor.codex_harness.credentials": "processor_codex_harness_credentials",
    "processor.compaction_board_handoff": "processor_compaction_board_handoff",
    "processor.context_build": "processor_context_build",
    "processor.cost_control.budget": "processor_cost_control_budget",
    "processor.cost_control.close": "processor_cost_control_close",
    "processor.cost_control.expire": "processor_cost_control_expire",
    "processor.cost_control.expire.scan": "processor_cost_control_expire_scan",
    "processor.cost_control.heartbeat": "processor_cost_control_heartbeat",
    "processor.cost_control.mark_invoking": "processor_cost_control_mark_invoking",
    "processor.cost_control.policy": "processor_cost_control_policy",
    "processor.cost_control.provision": "processor_cost_control_provision",
    "processor.cost_control.reserve": "processor_cost_control_reserve",
    "processor.cost_control.settle": "processor_cost_control_settle",
    "processor.delegated_work_snapshot": "processor_delegated_work_snapshot",
    "processor.executor_config": "processor_executor_config",
    "processor.system_one.credentials": "processor_system_one_credentials",
    "voice.realtime_config": "voice_realtime_config",
    "voice.realtime_provider": "voice_realtime_provider",
    "voice.stt_provider_load": "voice_stt_provider_load",
    "voice.tts_provider_load": "voice_tts_provider_load",
}
_DB_SESSION_PURPOSES = frozenset(
    {
        "unspecified",
        "request",
        "execution",
        "execution_prepare",
        "execution_progress",
        "execution_journal",
        "conversation_stream",
        "context_sensor_corpus_signature",
        "tool_policy_snapshot",
        "tool_operation",
        "trigger_admission",
        "auxiliary_session_title_eligible",
        "auxiliary_session_title_sync",
        "auxiliary_session_title_apply",
        "compaction_persistence_canary_verify",
        "compaction_persistence_canary_prior_flush",
        "execution_journal_denial_readback",
        "execution_pending_input_snapshot",
        "trigger_preview",
        "browser_login_detached_input",
        "browser_login_save_attempt",
        "browser_login_save_proof",
        "conversation_executor_config",
        "conversation_resume_load",
        "conversation_session_relay",
        "conversation_stage_result",
        "conversation_terminal",
        "conversation_terminal_session_update",
        "conversation_runtime_suffix_persist",
        "session_turn_search_projection",
        "execution_actor_input_command_catch_up",
        "execution_actor_input_command_consumed_check",
        "execution_actor_input_command_live_reread",
        "execution_actor_input_command_terminal_disposition",
        "execution_browser_auth_wait_consume",
        "execution_browser_auth_wait_load_resume",
        "execution_browser_auth_wait_prompt",
        "execution_browser_auth_wait_verify_park",
        "execution_browser_auth_wait_park",
        "execution_browser_auth_wait_admit",
        "execution_owner_input_wait_consume",
        "execution_owner_input_wait_park",
        "execution_owner_input_wait_admit",
        "execution_browser_login_input_scope",
        "execution_compaction_adoption_predecessor",
        "execution_durable_transition_commit",
        "execution_durable_transition_validate",
        "execution_durable_transition_verify",
        "execution_execution_terminal_validate_lease",
        "execution_graph_hitl_resume_heartbeat",
        "execution_graph_hitl_resume_state_load",
        "execution_graph_hitl_resume_terminal",
        "execution_managed_restart_ack_catch_up_check",
        "execution_managed_restart_preservation_recovery",
        "execution_managed_restart_request_catch_up",
        "execution_managed_restart_request_coordinator_verify",
        "execution_managed_restart_request_live_reread",
        "execution_park_load_resume",
        "execution_recursion_hitl_decision_checkpoint_load",
        "execution_recursion_hitl_decision_replay_load",
        "execution_recursion_hitl_resume_barrier_check",
        "execution_recursion_hitl_resume_consumer_lease",
        "execution_recursion_hitl_resume_evidence_load",
        "execution_recursion_hitl_resume_fresh_result",
        "execution_recursion_hitl_resume_side_effect_fence",
        "execution_semantic_budget_browser_auth_link",
        "execution_semantic_budget_owner_boundary",
        "execution_semantic_budget_park_link",
        "execution_semantic_budget_read",
        "external_execution_admission",
        "llm_user_tool_binding",
        "orchestration_category_filesystem_scope",
        "orchestration_checkpoint_save",
        "orchestration_connector_profile_snapshot",
        "orchestration_execution_user_load",
        "orchestration_graph_load",
        "orchestration_idle_compaction_load",
        "orchestration_idle_context_prewarm",
        "orchestration_resume_delete",
        "orchestration_resume_graph_load",
        "orchestration_resume_load",
        "orchestration_skill_preflight",
        "orchestration_subgraph_load",
        "orchestration_workspace_authority",
        "owner_login_offer_atomic_vault_save",
        "owner_login_offer_issue",
        "owner_login_offer_live_notice",
        "owner_login_offer_protected_binding",
        "owner_login_offer_record_evidence",
        "owner_login_offer_scan",
        "owner_login_offer_settle",
        "processor_claude_harness_credentials",
        "processor_codex_harness_credentials",
        "processor_compaction_board_handoff",
        "processor_context_build",
        "processor_cost_control_budget",
        "processor_cost_control_close",
        "processor_cost_control_expire",
        "processor_cost_control_expire_scan",
        "processor_cost_control_heartbeat",
        "processor_cost_control_mark_invoking",
        "processor_cost_control_policy",
        "processor_cost_control_provision",
        "processor_cost_control_reserve",
        "processor_cost_control_settle",
        "processor_delegated_work_snapshot",
        "processor_executor_config",
        "processor_system_one_credentials",
        "voice_realtime_config",
        "voice_realtime_provider",
        "voice_stt_provider_load",
        "voice_tts_provider_load",
        "background",
        "maintenance",
        "migration",
        "test",
        "other",
    }
)
_DB_TRACE_PURPOSE: ContextVar[str] = ContextVar("kait_db_trace_purpose", default="unspecified")
_DB_TRACE_CALLSITE: ContextVar[str | None] = ContextVar("kait_db_trace_callsite", default=None)
_POOL_CHECKOUT_STARTED_AT = "kait_db_trace_checkout_started_at"
_POOL_CHECKOUT_PURPOSE = "kait_db_trace_checkout_purpose"
_POOL_CHECKOUT_CALLSITE = "kait_db_trace_checkout_callsite"


def _resolve_db_trace_callsite() -> str | None:
    """Resolve one bounded code location only for explicit local diagnostics."""

    enabled = str(os.getenv("KAIT_DB_TRACE_CALLSITE", "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not enabled:
        return None
    for frame in reversed(traceback.extract_stack(limit=24)[:-1]):
        normalized = frame.filename.replace("\\", "/")
        marker = "/kait_os_main/"
        if marker not in normalized:
            continue
        if (
            normalized.endswith("/db_models/database.py")
            or normalized.endswith("/services/execution/orchestration_uow.py")
            or normalized.endswith("/utils/db_session_state.py")
            or "/sqlalchemy/" in normalized
        ):
            continue
        relative = normalized.split(marker, 1)[1]
        return f"kait_os_main/{relative}:{frame.name}:{frame.lineno}"
    return None


def _normalize_db_session_purpose(value: Any) -> str:
    try:
        normalized = str(value or "").strip().lower().replace("-", "_")
    except Exception:
        return "other"
    normalized = _DB_SESSION_PURPOSE_ALIASES.get(normalized, normalized)
    return normalized if normalized in _DB_SESSION_PURPOSES else "other"


def _emit_db_trace(phase: str, **fields: Any) -> None:
    """Emit a DB lifecycle trace through the sink's best-effort boundary."""
    emit_execution_trace(phase, **fields)


def _trace_pool_checkout(dbapi_connection: Any, connection_record: Any, connection_proxy: Any) -> None:
    del dbapi_connection, connection_proxy
    purpose = _normalize_db_session_purpose(_DB_TRACE_PURPOSE.get())
    callsite = _DB_TRACE_CALLSITE.get()
    connection_record.info[_POOL_CHECKOUT_STARTED_AT] = time.perf_counter()
    connection_record.info[_POOL_CHECKOUT_PURPOSE] = purpose
    connection_record.info[_POOL_CHECKOUT_CALLSITE] = callsite
    _emit_db_trace("db.pool.checkout", purpose=purpose, callsite=callsite)


def _trace_pool_checkin(dbapi_connection: Any, connection_record: Any) -> None:
    del dbapi_connection
    started_at = connection_record.info.pop(_POOL_CHECKOUT_STARTED_AT, None)
    purpose = _normalize_db_session_purpose(connection_record.info.pop(_POOL_CHECKOUT_PURPOSE, None))
    callsite = connection_record.info.pop(_POOL_CHECKOUT_CALLSITE, None)
    duration_ms = None
    if isinstance(started_at, (int, float)):
        duration_ms = max(0, int((time.perf_counter() - started_at) * 1000))
    _emit_db_trace("db.pool.checkin", purpose=purpose, callsite=callsite, duration_ms=duration_ms)


def _install_db_pool_trace_listeners(async_engine: Any) -> None:
    """Attach lifecycle listeners once per engine pool (including reconfigured engines)."""
    sync_engine = getattr(async_engine, "sync_engine", None)
    pool = getattr(sync_engine, "pool", None)
    if pool is None:
        return
    if not event.contains(pool, "checkout", _trace_pool_checkout):
        event.listen(pool, "checkout", _trace_pool_checkout)
    if not event.contains(pool, "checkin", _trace_pool_checkin):
        event.listen(pool, "checkin", _trace_pool_checkin)


class TracingAsyncSession(AsyncSession):
    """AsyncSession with opt-in, low-cardinality lifecycle tracing.

    The subclass remains usable through SQLAlchemy's normal ``sessionmaker`` API:
    callers can keep invoking/configuring ``AsyncSessionLocal`` and may optionally
    provide a bounded ``purpose=`` label.
    """

    def __init__(self, *args: Any, purpose: str | None = None, **kwargs: Any) -> None:
        self._db_trace_purpose = _normalize_db_session_purpose(purpose)
        self._db_trace_callsite = _resolve_db_trace_callsite()
        self._db_trace_opened_at = time.perf_counter()
        self._db_trace_closed = False
        super().__init__(*args, **kwargs)
        _emit_db_trace(
            "db.session.open",
            purpose=self._db_trace_purpose,
            callsite=self._db_trace_callsite,
        )

    async def _run_with_trace_purpose(self, operation: Awaitable[_T]) -> _T:
        token = _DB_TRACE_PURPOSE.set(self._db_trace_purpose)
        callsite_token = _DB_TRACE_CALLSITE.set(self._db_trace_callsite)
        # SQLAlchemy/asyncpg clean up after one asyncio cancellation. AnyIO
        # streaming scopes cancel again at every await, including that cleanup.
        # Own one serial operation task, cancel it once, and join it before the
        # caller can close/reuse the session. Never leave a detached DB operation.
        operation_task = asyncio.ensure_future(operation)
        try:
            return await asyncio.shield(operation_task)
        except asyncio.CancelledError:
            operation_task.cancel()
            with CancelScope(shield=True):
                while not operation_task.done():
                    try:
                        await asyncio.shield(operation_task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not operation_task.cancelled():
                    cleanup_error = operation_task.exception()
                    if cleanup_error is not None:
                        logger.warning("DB operation cleanup failed after cancellation", exc_info=cleanup_error)
            raise
        finally:
            _DB_TRACE_CALLSITE.reset(callsite_token)
            _DB_TRACE_PURPOSE.reset(token)

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().execute(*args, **kwargs))

    async def scalar(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().scalar(*args, **kwargs))

    async def scalars(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().scalars(*args, **kwargs))

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().stream(*args, **kwargs))

    async def stream_scalars(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().stream_scalars(*args, **kwargs))

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().get(*args, **kwargs))

    async def get_one(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().get_one(*args, **kwargs))

    async def refresh(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().refresh(*args, **kwargs))

    async def merge(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().merge(*args, **kwargs))

    async def delete(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().delete(*args, **kwargs))

    async def flush(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().flush(*args, **kwargs))

    async def commit(self) -> None:
        await self._run_with_trace_purpose(super().commit())

    async def rollback(self) -> None:
        await self._run_with_trace_purpose(super().rollback())

    async def connection(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_trace_purpose(super().connection(*args, **kwargs))

    async def close(self) -> None:
        with CancelScope(shield=True):
            await super().close()
        if not self._db_trace_closed:
            self._db_trace_closed = True
            duration_ms = max(0, int((time.perf_counter() - self._db_trace_opened_at) * 1000))
            _emit_db_trace(
                "db.session.close",
                purpose=self._db_trace_purpose,
                callsite=self._db_trace_callsite,
                duration_ms=duration_ms,
            )


def _create_async_session_factory(async_engine: Any):
    """Return the callable/configurable shared factory with tracing-aware sessions."""
    return sessionmaker(async_engine, class_=TracingAsyncSession, expire_on_commit=False)

if use_config:
    # config 모듈 사용
    DATABASE_URL = config.get_database_url(async_mode=True)
    # SQLAlchemy 엔진 로깅 비활성화 (DEBUG와 무관하게)
    DB_ECHO = False  # config.DEBUG 대신 항상 False
    DB_POOL_SIZE = config.DB_POOL_SIZE
    DB_MAX_OVERFLOW = config.DB_MAX_OVERFLOW
    DB_POOL_TIMEOUT = config.DB_POOL_TIMEOUT
    DB_POOL_RECYCLE = config.DB_POOL_RECYCLE
else:
    # 기존 방식 (환경변수 직접 읽기)
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_NAME = os.getenv("DB_NAME", "kait_os_main_db")
    DB_USER = os.getenv("DB_USER", "postgres")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")
    DATABASE_URL = (
        f"postgresql+asyncpg://{quote(DB_USER, safe='')}:"
        f"{quote(DB_PASSWORD, safe='')}@{DB_HOST}:{DB_PORT}/"
        f"{quote(DB_NAME, safe='')}"
    )
    # SQLAlchemy 로깅을 완전히 비활성화
    DB_ECHO = False  # 강제로 False 설정 (환경변수 무시)
    DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "50"))
    DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "50"))
    DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "60"))
    DB_POOL_RECYCLE = int(os.getenv("DB_POOL_RECYCLE", "1800"))


def _is_sqlite(url: str) -> bool:
    url = (url or "").strip().lower()
    # Examples:
    # - sqlite:///path.db
    # - sqlite+aiosqlite:///path.db
    return url.startswith("sqlite")


IS_SQLITE = _is_sqlite(DATABASE_URL)

_ASYNCPG_MANUAL_TRANSACTION_PING_ERROR = "cannot use Connection.transaction() in a manually started transaction"


def _handle_asyncpg_manual_transaction_pre_ping_error(exception_context: Any) -> None:
    """Mark asyncpg pre-ping failures from leaked manual transactions as disconnects."""
    if not bool(getattr(exception_context, "is_pre_ping", False)):
        return

    error_text_parts = []
    for attr_name in ("original_exception", "sqlalchemy_exception"):
        error_value = getattr(exception_context, attr_name, None)
        if error_value is not None:
            error_text_parts.append(str(error_value))

    if _ASYNCPG_MANUAL_TRANSACTION_PING_ERROR not in "\n".join(error_text_parts):
        return

    exception_context.is_disconnect = True
    logger.warning(
        "[DB] Invalidating asyncpg connection stuck in manual transaction state during pool pre-ping"
    )


def _install_asyncpg_pre_ping_guard(async_engine: Any) -> None:
    sync_engine = getattr(async_engine, "sync_engine", None)
    if sync_engine is None:
        return
    event.listen(sync_engine, "handle_error", _handle_asyncpg_manual_transaction_pre_ping_error)


_DATABASE_POOL_MODES = frozenset({"pooled", "null"})


def _resolve_database_pool_mode() -> str:
    pool_mode = str(os.environ.get("KAIT_DB_POOL_MODE", "pooled") or "pooled").strip().lower()
    if pool_mode not in _DATABASE_POOL_MODES:
        raise RuntimeError(
            "KAIT_DB_POOL_MODE must be one of "
            f"{sorted(_DATABASE_POOL_MODES)}, got {pool_mode!r}"
        )
    return pool_mode


def _create_engine(database_url: str):
    """
    Create an async SQLAlchemy engine.

    - Postgres: keep production-grade pooling/timeout settings.
    - SQLite (client_local): use a simple, local-file-friendly configuration.
    """

    if _is_sqlite(database_url):
        # SQLite is used for client/local packaging. Avoid postgres-specific connect args.
        async_engine = create_async_engine(
            database_url,
            echo=False,
            poolclass=NullPool,
        )
        _install_db_pool_trace_listeners(async_engine)
        return async_engine

    # Default: Postgres asyncpg. Short-lived process owners may explicitly
    # opt out of pooling so socket closure stays inside the owning event loop.
    pool_mode = _resolve_database_pool_mode()
    engine_options: dict[str, Any] = {
        "echo": DB_ECHO,
        "pool_pre_ping": True,  # 연결 상태 확인
        "connect_args": {
            "server_settings": {
                "jit": "off",  # JIT 최적화 비활성화 (안정성)
                # Generic plans cannot fold ``plainto_tsquery(<param>)`` into a
                # constant, so a cached FTS statement loses its GIN index and falls
                # back to scanning every row for the user. Measured on
                # session_turn_search_documents (17,392 rows), same connection, only
                # this setting changed: the 6th execution of an identical statement
                # took 14,768ms under the default ``auto`` (Index Scan on user_id,
                # 16,209 rows removed by filter) versus 134ms with a custom plan
                # (Bitmap Index Scan on the tsvector GIN). Re-planning these
                # statements costs well under a millisecond. The hazard is systemic
                # to every FTS predicate in this codebase, not one query.
                "plan_cache_mode": "force_custom_plan",
            },
            "command_timeout": 60,
            "timeout": 60,
        },
        "pool_reset_on_return": "commit",  # 연결 반환 시 커밋
    }
    if pool_mode == "null":
        engine_options["poolclass"] = NullPool
    else:
        engine_options.update(
            pool_size=DB_POOL_SIZE,
            max_overflow=DB_MAX_OVERFLOW,
            pool_recycle=DB_POOL_RECYCLE,  # 30분마다 연결 재생성
            pool_timeout=DB_POOL_TIMEOUT,  # 60초 타임아웃
        )
    async_engine = create_async_engine(database_url, **engine_options)
    _install_asyncpg_pre_ping_guard(async_engine)
    _install_db_pool_trace_listeners(async_engine)
    return async_engine


# 비동기 엔진 생성
engine = _create_engine(DATABASE_URL)

# 비동기 세션 팩토리 생성
AsyncSessionLocal = _create_async_session_factory(engine)


def reconfigure_database_runtime(database_url: str | None = None) -> str:
    """Rebind database runtime globals from the current env/explicit URL.

    This is primarily used by packaged client-local entrypoints that must force
    SQLite runtime defaults before broader app imports consume stale module-level
    database state.
    """
    global DATABASE_URL, IS_SQLITE, engine, AsyncSessionLocal

    resolved_url = str(database_url or "").strip()
    if not resolved_url:
        if use_config:
            resolved_url = config.get_database_url(async_mode=True)
        else:
            resolved_url = DATABASE_URL

    if not resolved_url:
        raise RuntimeError("database_url must not be empty when reconfiguring database runtime")

    DATABASE_URL = resolved_url
    IS_SQLITE = _is_sqlite(DATABASE_URL)
    engine = _create_engine(DATABASE_URL)
    AsyncSessionLocal = _create_async_session_factory(engine)
    logger.info("✅ Database runtime reconfigured (%s)", "sqlite" if IS_SQLITE else "non-sqlite")
    return DATABASE_URL


async def dispose_database_engine() -> None:
    """Dispose the currently bound global async engine before its event loop closes."""

    await engine.dispose()


async def ensure_database_schema() -> None:
    """
    Ensure local database schema exists.

    Only used for SQLite-based client/local runs. Cloud/server setups should rely on migrations.
    """

    if not IS_SQLITE:
        return

    # Ensure all models are imported and registered on Base.metadata
    import kait_os_main.db_models.models  # noqa: F401

    async with engine.begin() as conn:
        # sqlite3/aiosqlite legacy transaction control does not BEGIN for DDL.
        # Acquire the bootstrap write transaction before any schema inspection
        # or CREATE/ALTER so a failed upgrade rolls back the entire schema.
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        await conn.run_sync(Base.metadata.create_all)
        await _ensure_sqlite_compat(conn)
        from kait_os_main.services.execution.session_runnable_slot import (
            ensure_sqlite_session_runnable_slot_bootstrap,
        )

        session_runnable_mode = await ensure_sqlite_session_runnable_slot_bootstrap(
            conn
        )
    logger.info(
        "✅ SQLite schema ensured (session_runnable_mode=%s)",
        session_runnable_mode,
    )


async def _ensure_sqlite_compat(conn) -> None:
    """
    Backfill missing columns for SQLite when migrations are not applied.
    """
    # Client-local SQLite without Alembic. Missing legacy hashes are not approval.
    columns = (await conn.exec_driver_sql("PRAGMA table_info(user_skills)")).fetchall()
    if columns and not any(row[1] == 'body_sha256' for row in columns):
        await conn.exec_driver_sql('ALTER TABLE user_skills ADD COLUMN body_sha256 VARCHAR(64)')
    if columns:
        import hashlib
        while True:
            legacy = (await conn.exec_driver_sql(
                'SELECT skill_id, body FROM user_skills WHERE body_sha256 IS NULL LIMIT 100'
            )).fetchall()
            if not legacy:
                break
            await conn.exec_driver_sql(
                'UPDATE user_skills SET body_sha256=? WHERE skill_id=? AND body_sha256 IS NULL',
                [(hashlib.sha256((body or '').encode()).hexdigest(), key) for key, body in legacy],
            )
    result = await conn.exec_driver_sql("PRAGMA table_info(users)")
    columns = {row[1] for row in result.fetchall()}
    if columns and "profile_image_urls" not in columns:
        await conn.exec_driver_sql("ALTER TABLE users ADD COLUMN profile_image_urls JSON")
        logger.info("SQLite schema updated: users.profile_image_urls")
    # user_tools.slot_config (added 2026-01-31)
    result = await conn.exec_driver_sql("PRAGMA table_info(user_tools)")
    columns = [row[1] for row in result.fetchall()]
    if "slot_config" not in columns:
        await conn.exec_driver_sql("ALTER TABLE user_tools ADD COLUMN slot_config TEXT")
        logger.info("✅ SQLite schema updated: user_tools.slot_config")

    # token_ledger.entry_key (idempotent owner key, added 2026-04-15).
    # A prior failed upgrade may already have added the column: retry the data
    # backfill and uniqueness independently. Never report ready on either failure.
    result = await conn.exec_driver_sql("PRAGMA table_info(token_ledger)")
    columns = [row[1] for row in result.fetchall()]
    if columns:
        if "entry_key" not in columns:
            await conn.exec_driver_sql("ALTER TABLE token_ledger ADD COLUMN entry_key TEXT")
        await conn.exec_driver_sql(
            """
            UPDATE token_ledger
            SET entry_key =
                session_id || ':' ||
                COALESCE(message_id, 'turn:' || COALESCE(CAST(turn_index AS TEXT), 'na')) || ':' ||
                COALESCE(CAST(iteration AS TEXT), '0')
            WHERE entry_key IS NULL
            """
        )
        indexes = (await conn.exec_driver_sql("PRAGMA index_list(token_ledger)")).fetchall()
        has_entry_key_unique = False
        for index in indexes:
            if not index[2] or index[4]:  # require whole-table, single-column uniqueness
                continue
            index_name = index[1].replace('"', '""')
            indexed_columns = (await conn.exec_driver_sql(
                f'PRAGMA index_info("{index_name}")'
            )).fetchall()
            if [row[2] for row in indexed_columns] == ["entry_key"]:
                has_entry_key_unique = True
                break
        if not has_entry_key_unique:
            await conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_token_ledger_entry_key ON token_ledger(entry_key)")
        logger.info("✅ SQLite schema ensured: token_ledger.entry_key")

        # Explicit nullable projections admitted by the two 2026-08-01 migrations.
        # Read types from the model; preserve NULL as unknown and never rewrite rows.
        from sqlalchemy.schema import CreateColumn
        from kait_os_main.db_models.token_ledger import TokenLedgerEntry

        for name in (
            "usage_model", "cache_creation_tokens", "long_context_input_tokens",
            "long_context_output_tokens", "long_context_cached_tokens",
            "long_context_request_count", "pricing_rules_version", "pricing_conditions_at_base",
        ):
            if name not in columns:
                column = TokenLedgerEntry.__table__.c[name]
                definition = str(CreateColumn(column).compile(dialect=conn.dialect))
                await conn.exec_driver_sql(f"ALTER TABLE token_ledger ADD COLUMN {definition}")

    # ai_instances.purpose (model-facing collaboration hint, added after early client-local SQLite schemas)
    result = await conn.exec_driver_sql("PRAGMA table_info(ai_instances)")
    columns = [row[1] for row in result.fetchall()]
    if columns and "purpose" not in columns:
        await conn.exec_driver_sql("ALTER TABLE ai_instances ADD COLUMN purpose TEXT")
        logger.info("✅ SQLite schema updated: ai_instances.purpose")
    if columns and "triggers_enabled" not in columns:
        await conn.exec_driver_sql("ALTER TABLE ai_instances ADD COLUMN triggers_enabled BOOLEAN NOT NULL DEFAULT 1")
    if columns and "trigger_gate_changed_at" not in columns:
        await conn.exec_driver_sql("ALTER TABLE ai_instances ADD COLUMN trigger_gate_changed_at DATETIME")

    # chat_sessions pin state (added 2026-12-18). Existing local sessions stay unpinned.
    result = await conn.exec_driver_sql("PRAGMA table_info(chat_sessions)")
    session_columns = [row[1] for row in result.fetchall()]
    if session_columns and "is_pinned" not in session_columns:
        await conn.exec_driver_sql("ALTER TABLE chat_sessions ADD COLUMN is_pinned BOOLEAN NOT NULL DEFAULT 0")
        logger.info("SQLite schema updated: chat_sessions.is_pinned")
    if session_columns and "pinned_at" not in session_columns:
        await conn.exec_driver_sql("ALTER TABLE chat_sessions ADD COLUMN pinned_at DATETIME")

    # Connector Profile revisions are append-only. This is a fail-closed
    # compatibility install for client/local databases created before the
    # SQLite trigger was added; new create_all schemas also install it through
    # the model table's after_create DDL event.
    result = await conn.exec_driver_sql("PRAGMA table_info(connector_profile_revisions)")
    if result.fetchall():
        from kait_os_main.db_models.connector_profile import (
            SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_DDL,
        )

        await conn.exec_driver_sql(SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_DDL)
        logger.info("✅ SQLite schema ensured: connector_profile_revisions are immutable")


    # Existing local schemas may predate same-profile pin ownership. Installing
    # triggers avoids relying on connection-specific PRAGMA foreign_keys state.
    revision_result = await conn.exec_driver_sql(
        "PRAGMA table_info(connector_profile_revisions)"
    )
    assignment_result = await conn.exec_driver_sql(
        "PRAGMA table_info(ai_connector_profile_assignments)"
    )
    if revision_result.fetchall() and assignment_result.fetchall():
        from kait_os_main.db_models.connector_profile import (
            SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_DDL,
            SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_DDL,
        )

        await conn.exec_driver_sql(SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_DDL)
        await conn.exec_driver_sql(SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_DDL)
        logger.info("✅ SQLite schema ensured: pinned Profile revisions keep their Profile owner")


async def _safe_session_rollback(session: AsyncSession, *, context: str) -> None:
    # Starlette/FastAPI request cancellation is driven by an AnyIO cancel scope.
    # Cleanup must finish before that cancellation is re-raised or asyncpg can leave
    # a checked-out connection for later garbage-collector termination.
    with CancelScope(shield=True):
        try:
            await session.rollback()
        except IllegalStateChangeError as exc:
            logger.warning("[DB] Rollback skipped (%s): %s", context, exc)
            with suppress(Exception):
                await session.invalidate()


async def _safe_session_close(session: AsyncSession, *, context: str) -> None:
    with CancelScope(shield=True):
        try:
            await session.close()
        except IllegalStateChangeError as exc:
            logger.warning("[DB] Close failed (%s): %s", context, exc)
            with suppress(Exception):
                await session.invalidate()
            with suppress(Exception):
                await session.close()


async def get_db():
    """데이터베이스 세션 의존성

    Note: 세션 관리 정책
    - 라우터에서 명시적으로 commit()을 호출해야 합니다
    - 이 함수는 자동 commit하지 않습니다 (이중 커밋 방지)
    - 예외 발생 시 자동 rollback됩니다
    - 세션은 요청 종료 시 자동으로 닫힙니다
    """
    session = AsyncSessionLocal()
    try:
        yield session
        # 자동 commit 제거 - 라우터에서 명시적으로 commit() 호출
        # 이중 커밋으로 인한 "Session is already flushing" 오류 방지
    except BaseException:
        await _safe_session_rollback(session, context="get_db")
        raise
    finally:
        await _safe_session_close(session, context="get_db")
