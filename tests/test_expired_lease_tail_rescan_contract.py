"""Regression contract tests for the post-ready expired-lease tail re-scan.

Covers the public client_local fast-restart gap:
- a predecessor lease still live at post-ready startup yields 0 candidates;
- after expiry, the bounded tail re-scan recovers it through the existing
  atomic claim / continuation path;
- the tail never repeats the full startup side effects;
- a live owner, a long lease, and an explicit stop stay protected;
- a second tail pass never duplicates a continuation.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import kait_os_main.db_models.models  # noqa: F401 - register the complete schema
import kait_os_main.services.execution.journal_writer as journal_writer
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.database import Base
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import (
    ExecutionRecoveryDisposition,
    ExecutionState,
    ExecutionStatus,
)
from kait_os_main.db_models.user import User
from kait_os_main.services.execution import execution_recovery
from kait_os_main.services.execution import startup_recovery as startup_recovery_module
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.services.execution.session_runnable_slot import (
    SESSION_RUNNABLE_CONTROL_MODE_ENFORCING,
    acquire_session_runnable_slot,
    ensure_session_runnable_control_row,
)
from kait_os_main.services.execution.startup_recovery import (
    STARTUP_RECOVERY_INPUT_SOURCE,
    recover_expired_lease_tail,
    recover_startup_executions,
)
from kait_os_main.startup import lifecycle as lifecycle_module


def _identity(*, component: str, generation: str | None = None) -> ExecutionProcessIdentity:
    return ExecutionProcessIdentity(
        component=component,
        host="lease-tail-test-host",
        pid=4242,
        process_generation=generation or str(uuid4()),
    )


async def _create_runtime(database_path: Path) -> tuple[object, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path.as_posix()}",
        connect_args={"timeout": 1.0},
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with session_factory() as db:
        await ensure_session_runnable_control_row(
            db,
            mode=SESSION_RUNNABLE_CONTROL_MODE_ENFORCING,
        )
        await db.commit()
    return engine, session_factory


async def _seed_owner_and_session(db: AsyncSession) -> tuple[UUID, UUID, UUID]:
    user_id = uuid4()
    ai_instance_id = uuid4()
    session_id = uuid4()
    db.add(
        User(
            user_id=user_id,
            email=f"lease-tail-{user_id}@example.com",
            hashed_password="[REDACTED]",
        )
    )
    db.add(
        AIInstance(
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            name="lease tail contract AI",
            category="_uncategorized",
            tags=[],
        )
    )
    db.add(
        ChatSession(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
    )
    await db.flush()
    return user_id, ai_instance_id, session_id


async def _seed_running_execution(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_expires_at: datetime,
    input_data: dict[str, Any] | None = None,
) -> ExecutionState:
    state = ExecutionState(
        execution_id=uuid4(),
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        status=ExecutionStatus.RUNNING,
        input_data=dict(input_data or {"source": "human_input"}),
        run_cache={},
        lease_owner=lease_owner,
        process_generation=process_generation,
        lease_expires_at=lease_expires_at,
    )
    db.add(state)
    await db.flush()
    receipt = await acquire_session_runnable_slot(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=state.execution_id,
        lease_owner=lease_owner,
        process_generation=process_generation,
        now=lease_expires_at - timedelta(seconds=60),
    )
    if receipt is None:
        raise AssertionError("fixture could not acquire session slot")
    setattr(state, "_session_runnable_slot_receipt", receipt)
    return state


async def _append_event(
    db: AsyncSession,
    *,
    state: ExecutionState,
    seq: int,
    event_type: str,
    data: dict[str, Any],
) -> None:
    db.add(
        ExecutionEventJournal(
            execution_id=state.execution_id,
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            user_id=state.user_id,
            turn_id="turn-lease-tail",
            seq=seq,
            event_type=event_type,
            source="lease_tail_contract_test",
            idempotency_key=None,
            payload={
                "version": 1,
                "execution_id": str(state.execution_id),
                "session_id": str(state.session_id),
                "ai_instance_id": str(state.ai_instance_id),
                "user_id": str(state.user_id),
                "turn_id": "turn-lease-tail",
                "seq": seq,
                "event_type": event_type,
                "source": "lease_tail_contract_test",
                "created_at": datetime.now(UTC).isoformat(),
                "data": data,
            },
            created_at=datetime.now(UTC),
        )
    )
    await db.flush()


async def _load_links(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    source_execution_id: UUID,
) -> tuple[ExecutionState, list[ExecutionState]]:
    async with session_factory() as db:
        source = await db.get(ExecutionState, source_execution_id)
        links = list(
            (
                await db.execute(
                    select(ExecutionState).where(
                        ExecutionState.recovery_source_execution_id == source_execution_id
                    )
                )
            )
            .scalars()
            .all()
        )
    return source, links


@pytest.mark.asyncio
async def test_live_lease_at_boot_then_expiry_tail_recovers_once_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = await _create_runtime(tmp_path / "lease-tail-live.sqlite3")
    monkeypatch.setattr(
        journal_writer, "_queue_execution_journal_signal_event", lambda *_a, **_k: None
    )
    boot_now = datetime(2026, 12, 30, 14, 21, 1, tzinfo=UTC)
    lease_expires_at = datetime(2026, 12, 30, 14, 21, 35, tzinfo=UTC)
    after_expiry = lease_expires_at + timedelta(seconds=1)
    predecessor_generation = str(uuid4())
    successor = _identity(component="startup-recovery:api")
    enqueued: list[str] = []

    async def _enqueue(execution_id: str) -> None:
        enqueued.append(execution_id)

    try:
        async with session_factory() as db:
            user_id, ai_instance_id, session_id = await _seed_owner_and_session(db)
            source = await _seed_running_execution(
                db,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
                lease_owner="api:predecessor:111",
                process_generation=predecessor_generation,
                lease_expires_at=lease_expires_at,
            )
            await _append_event(
                db,
                state=source,
                seq=1,
                event_type="execution_started",
                data={"status": ExecutionStatus.RUNNING},
            )
            await _append_event(
                db,
                state=source,
                seq=2,
                event_type="assistant_stream_progress",
                data={"content": "durable partial answer"},
            )
            await _append_event(
                db,
                state=source,
                seq=3,
                event_type="runtime_continuity_checkpoint",
                data={
                    "kind": "restart_precommit",
                    "reason": "backend_restart",
                    "interrupt_mode": "save",
                    "message_id": str(uuid4()),
                },
            )
            await db.commit()
            source_execution_id = source.execution_id

        # Post-ready startup scan runs while the predecessor lease is still live.
        startup_report = await recover_startup_executions(
            actor_component="api",
            session_factory=session_factory,
            process_identity=successor,
            enqueue_execution=_enqueue,
            now=boot_now,
        )
        assert startup_report["candidate_count"] == 0
        assert startup_report["claimed_count"] == 0
        assert startup_report["errors"] == []

        # The bounded tail re-runs only the expired-lease scan after expiry.
        tail_report = await recover_expired_lease_tail(
            actor_component="api",
            session_factory=session_factory,
            process_identity=successor,
            enqueue_execution=_enqueue,
            now=after_expiry,
        )
        assert tail_report["mode"] == "expired_lease_tail"
        assert tail_report["candidate_count"] == 1
        assert tail_report["claimed_count"] == 1
        assert tail_report["continuation_count"] == 1
        assert tail_report["hold_count"] == 0
        assert tail_report["enqueued_count"] == 1
        assert tail_report["errors"] == []

        source_state, links = await _load_links(
            session_factory, source_execution_id=source_execution_id
        )
        assert source_state.status == ExecutionStatus.INTERRUPTED
        assert source_state.recovery_disposition == ExecutionRecoveryDisposition.CONTINUATION_CREATED
        assert source_state.lease_owner is None
        assert source_state.process_generation is None
        assert source_state.lease_expires_at is None
        assert len(links) == 1
        continuation = links[0]
        assert continuation.status == ExecutionStatus.PENDING
        assert continuation.input_data["source"] == STARTUP_RECOVERY_INPUT_SOURCE
        assert enqueued == [str(continuation.execution_id)]

        # A second tail pass must not create a duplicate continuation.
        second_tail = await recover_expired_lease_tail(
            actor_component="api",
            session_factory=session_factory,
            process_identity=successor,
            enqueue_execution=_enqueue,
            now=after_expiry + timedelta(seconds=1),
        )
        assert second_tail["candidate_count"] == 0
        assert second_tail["claimed_count"] == 0
        assert second_tail["continuation_count"] == 0
        _, links_after = await _load_links(
            session_factory, source_execution_id=source_execution_id
        )
        assert len(links_after) == 1
        assert enqueued == [str(continuation.execution_id)]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_tail_does_not_repeat_full_startup_side_effects_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = await _create_runtime(tmp_path / "lease-tail-side-effects.sqlite3")
    monkeypatch.setattr(
        journal_writer, "_queue_execution_journal_signal_event", lambda *_a, **_k: None
    )
    now = datetime(2026, 12, 30, 14, 21, 1, tzinfo=UTC)
    lease_expires_at = now - timedelta(seconds=5)
    calls: dict[str, int] = {
        "slot_reconciliation": 0,
        "hitl_bridge": 0,
        "worker_fact_recovery": 0,
        "background_task_reconciliation": 0,
        "direct_pending_recovery": 0,
    }

    from kait_os_main.services.execution import background_task_fact_recovery
    from kait_os_main.services.execution import direct_personal_pending_recovery
    from kait_os_main.services.execution import session_runnable_slot_reconciliation
    from kait_os_main.services.execution import worker_fact_continuation_scheduler

    async def _slot_reconciliation(*_a, **_k):
        calls["slot_reconciliation"] += 1
        return {"status": "already_enforcing", "committed": False}

    async def _hitl_bridge(*_a, **_k):
        calls["hitl_bridge"] += 1
        return {"admitted_count": 0, "enqueued_count": 0, "errors": []}

    async def _worker_fact(*_a, **_k):
        calls["worker_fact_recovery"] += 1
        return {"enqueued_count": 0, "enqueue_failures": []}

    async def _background(*_a, **_k):
        calls["background_task_reconciliation"] += 1
        return {"errors": []}

    async def _direct_pending(*_a, **_k):
        calls["direct_pending_recovery"] += 1
        return {"candidate_count": 0, "settled_count": 0, "skipped_count": 0, "errors": []}

    monkeypatch.setattr(
        session_runnable_slot_reconciliation,
        "run_session_runnable_slot_reconciliation",
        _slot_reconciliation,
    )
    monkeypatch.setattr(
        startup_recovery_module,
        "_bridge_committed_recursion_hitl_decisions_on_startup",
        _hitl_bridge,
    )
    monkeypatch.setattr(
        worker_fact_continuation_scheduler,
        "recover_recoverable_terminal_parent_worker_fact_continuations",
        _worker_fact,
    )
    monkeypatch.setattr(
        background_task_fact_recovery,
        "reconcile_background_task_terminal_fact_continuations",
        _background,
    )
    monkeypatch.setattr(
        direct_personal_pending_recovery,
        "recover_stale_direct_personal_pending_executions",
        _direct_pending,
    )

    async def _enqueue(execution_id: str) -> None:
        return None

    try:
        async with session_factory() as db:
            user_id, ai_instance_id, session_id = await _seed_owner_and_session(db)
            source = await _seed_running_execution(
                db,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
                lease_owner="api:predecessor:222",
                process_generation=str(uuid4()),
                lease_expires_at=lease_expires_at,
            )
            await _append_event(
                db,
                state=source,
                seq=1,
                event_type="execution_started",
                data={"status": ExecutionStatus.RUNNING},
            )
            await db.commit()

        report = await recover_expired_lease_tail(
            actor_component="api",
            session_factory=session_factory,
            process_identity=_identity(component="startup-recovery:api"),
            enqueue_execution=_enqueue,
            now=now,
        )
        assert report["claimed_count"] == 1
        assert report["continuation_count"] == 1
        assert calls == {
            "slot_reconciliation": 0,
            "hitl_bridge": 0,
            "worker_fact_recovery": 0,
            "background_task_reconciliation": 0,
            "direct_pending_recovery": 0,
        }
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_tail_preserves_explicit_stop_and_live_owner_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = await _create_runtime(tmp_path / "lease-tail-protect.sqlite3")
    monkeypatch.setattr(
        journal_writer, "_queue_execution_journal_signal_event", lambda *_a, **_k: None
    )
    now = datetime(2026, 12, 30, 14, 21, 1, tzinfo=UTC)
    successor = _identity(component="startup-recovery:api")
    enqueued: list[str] = []

    async def _enqueue(execution_id: str) -> None:
        enqueued.append(execution_id)

    try:
        async with session_factory() as db:
            user_id, ai_instance_id, session_id = await _seed_owner_and_session(db)
            stopped = await _seed_running_execution(
                db,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
                lease_owner="api:predecessor:333",
                process_generation=str(uuid4()),
                lease_expires_at=now - timedelta(seconds=10),
            )
            await _append_event(
                db,
                state=stopped,
                seq=1,
                event_type="execution_started",
                data={"status": ExecutionStatus.RUNNING},
            )
            await _append_event(
                db,
                state=stopped,
                seq=2,
                event_type="explicit_stop_requested",
                data={"reason": "user_cancelled"},
            )
            # A row owned by the current generation must never be listed.
            own_generation_id = uuid4()
            db.add(
                ExecutionState(
                    execution_id=own_generation_id,
                    session_id=None,
                    ai_instance_id=ai_instance_id,
                    user_id=user_id,
                    status=ExecutionStatus.RUNNING,
                    input_data={"source": "human_input"},
                    run_cache={},
                    lease_owner=successor.lease_owner,
                    process_generation=successor.process_generation,
                    lease_expires_at=now - timedelta(seconds=10),
                )
            )
            await db.commit()
            stopped_id = stopped.execution_id

        async with session_factory() as db:
            listed = await execution_recovery.list_foreign_running_lease_candidates(
                db,
                process_generation=successor.process_generation,
                limit=100,
            )
            listed_ids = {str(row.execution_id) for row in listed}
        assert str(stopped_id) in listed_ids
        assert str(own_generation_id) not in listed_ids

        report = await recover_expired_lease_tail(
            actor_component="api",
            session_factory=session_factory,
            process_identity=successor,
            enqueue_execution=_enqueue,
            now=now,
        )
        assert report["candidate_count"] == 1
        assert report["claimed_count"] == 1
        assert report["continuation_count"] == 0
        assert report["hold_count"] == 1
        assert enqueued == []

        source_state, links = await _load_links(
            session_factory, source_execution_id=stopped_id
        )
        assert source_state.status == ExecutionStatus.INTERRUPTED
        assert source_state.recovery_disposition == ExecutionRecoveryDisposition.VERIFICATION_REQUIRED
        assert links == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_lifecycle_tail_task_bounded_and_backend_scoped_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = await _create_runtime(tmp_path / "lease-tail-lifecycle.sqlite3")
    monkeypatch.setattr(
        journal_writer, "_queue_execution_journal_signal_event", lambda *_a, **_k: None
    )
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_MAX_WAIT_SECONDS", "5")
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_POLL_SECONDS", "0.05")
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_MAX_ROUNDS", "2")
    enqueued: list[str] = []

    async def _enqueue(execution_id: str) -> None:
        enqueued.append(execution_id)

    try:
        async with session_factory() as db:
            user_id, ai_instance_id, session_id = await _seed_owner_and_session(db)
            source = await _seed_running_execution(
                db,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
                lease_owner="api:predecessor:444",
                process_generation=str(uuid4()),
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=0.3),
            )
            await _append_event(
                db,
                state=source,
                seq=1,
                event_type="execution_started",
                data={"status": ExecutionStatus.RUNNING},
            )
            await db.commit()
            source_id = source.execution_id

        # ARQ deployments already have the minutely graph-worker cron.
        monkeypatch.setattr(
            lifecycle_module, "_expired_lease_tail_local_backend_owned", lambda: False
        )
        app = SimpleNamespace(state=SimpleNamespace())
        await lifecycle_module._run_expired_lease_tail_rescan(
            app,
            logging.getLogger("test.lease_tail.arq"),
            session_factory=session_factory,
            enqueue_execution=_enqueue,
        )
        assert app.state.expired_lease_tail_report["status"] == "external_periodic_owner"
        assert enqueued == []

        # In-process client_local backend owns the bounded tail.
        monkeypatch.setattr(
            lifecycle_module, "_expired_lease_tail_local_backend_owned", lambda: True
        )
        app = SimpleNamespace(state=SimpleNamespace())
        await lifecycle_module._run_expired_lease_tail_rescan(
            app,
            logging.getLogger("test.lease_tail.local"),
            session_factory=session_factory,
            enqueue_execution=_enqueue,
        )
        report = app.state.expired_lease_tail_report
        assert report["status"] in {"clear", "rounds_exhausted"}
        assert report["rounds"] >= 1
        assert any(scan["claimed_count"] == 1 for scan in report["scans"])
        source_state, links = await _load_links(
            session_factory, source_execution_id=source_id
        )
        assert source_state.status == ExecutionStatus.INTERRUPTED
        assert len(links) == 1
        assert enqueued == [str(links[0].execution_id)]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_lifecycle_tail_leaves_long_lease_to_next_owner_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = await _create_runtime(tmp_path / "lease-tail-long.sqlite3")
    monkeypatch.setattr(
        journal_writer, "_queue_execution_journal_signal_event", lambda *_a, **_k: None
    )
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_MAX_WAIT_SECONDS", "0.5")
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_POLL_SECONDS", "0.05")
    monkeypatch.setenv("KAIT_EXPIRED_LEASE_TAIL_MAX_ROUNDS", "2")
    monkeypatch.setattr(
        lifecycle_module, "_expired_lease_tail_local_backend_owned", lambda: True
    )

    async def _enqueue(execution_id: str) -> None:
        return None

    try:
        async with session_factory() as db:
            user_id, ai_instance_id, session_id = await _seed_owner_and_session(db)
            source = await _seed_running_execution(
                db,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                session_id=session_id,
                lease_owner="api:predecessor:555",
                process_generation=str(uuid4()),
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            await db.commit()
            source_id = source.execution_id

        app = SimpleNamespace(state=SimpleNamespace())
        await lifecycle_module._run_expired_lease_tail_rescan(
            app,
            logging.getLogger("test.lease_tail.long"),
            session_factory=session_factory,
            enqueue_execution=_enqueue,
        )
        assert app.state.expired_lease_tail_report["status"] == "lease_outlives_tail_window"
        source_state, links = await _load_links(
            session_factory, source_execution_id=source_id
        )
        assert source_state.status == ExecutionStatus.RUNNING
        assert links == []
    finally:
        await engine.dispose()


def test_lifecycle_shutdown_cancels_expired_lease_tail_task_contract() -> None:
    async def _run() -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        started = asyncio.Event()

        async def _blocking():
            started.set()
            await asyncio.Event().wait()

        app.state.execution_lease_tail_task = asyncio.create_task(_blocking())
        await asyncio.wait_for(started.wait(), timeout=0.2)
        await lifecycle_module._cancel_execution_lease_tail_task(
            app, logging.getLogger("test.lease_tail.cancel")
        )
        assert app.state.execution_lease_tail_task.done() is True
        assert app.state.execution_lease_tail_task.cancelled() is True

    asyncio.run(_run())


@pytest.mark.asyncio
async def test_long_lease_cannot_mask_a_due_lease(monkeypatch):
    early = datetime.now(UTC) + timedelta(seconds=1)
    late = early + timedelta(hours=1)

    async def candidates(*args, **kwargs):
        return [SimpleNamespace(lease_expires_at=d) for d in (early, late)]

    from contextlib import nullcontext
    monkeypatch.setattr(execution_recovery, 'list_foreign_running_lease_candidates', candidates)
    assert await lifecycle_module._pending_foreign_lease_deadline(nullcontext) == (2, early)
