#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import statistics
import sys
import time
import tracemalloc
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Callable
from uuid import UUID, uuid4

import kait_os_main.core.orchestration.dependencies as deps_module
import kait_os_main.core.plugins.runtime_watch_service as runtime_watch_service_module
import kait_os_main.services.execution.orchestrator_manager as manager_module
from kait_os_main.core.orchestration.dependencies import OrchestrationDependencies
from kait_os_main.core.plugins.runtime_watch_service import PluginRuntimeWatchService
from kait_os_main.services.execution.journal_recovery import recover_execution_snapshot_from_events
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.tools.handlers.mcp.user_mcp_handler import UserMCPManager, UserSSEClient


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * q
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _summarize_samples_ms(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "min_ms": round(ordered[0], 3) if ordered else 0.0,
        "avg_ms": round(statistics.fmean(ordered), 3) if ordered else 0.0,
        "p50_ms": round(_percentile(ordered, 0.50), 3) if ordered else 0.0,
        "p95_ms": round(_percentile(ordered, 0.95), 3) if ordered else 0.0,
        "max_ms": round(ordered[-1], 3) if ordered else 0.0,
    }


async def _measure_async(
    *,
    label: str,
    warmups: int,
    iterations: int,
    fn: Callable[[], Any],
) -> dict[str, Any]:
    for _ in range(max(warmups, 0)):
        await fn()

    gc.collect()
    tracemalloc.start()
    start_current, _ = tracemalloc.get_traced_memory()
    samples: list[float] = []
    last_result: Any = None

    for _ in range(iterations):
        gc.collect()
        started = time.perf_counter()
        last_result = await fn()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        samples.append(elapsed_ms)

    gc.collect()
    end_current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "label": label,
        "iterations": iterations,
        "warmups": warmups,
        "timing": _summarize_samples_ms(samples),
        "memory": {
            "retained_kib": round((end_current - start_current) / 1024.0, 3),
            "peak_kib": round(peak / 1024.0, 3),
        },
        "last_result": last_result,
    }


def _measure_sync(
    *,
    label: str,
    warmups: int,
    iterations: int,
    fn: Callable[[], Any],
) -> dict[str, Any]:
    for _ in range(max(warmups, 0)):
        fn()

    gc.collect()
    tracemalloc.start()
    start_current, _ = tracemalloc.get_traced_memory()
    samples: list[float] = []
    last_result: Any = None

    for _ in range(iterations):
        gc.collect()
        started = time.perf_counter()
        last_result = fn()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        samples.append(elapsed_ms)

    gc.collect()
    end_current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "label": label,
        "iterations": iterations,
        "warmups": warmups,
        "timing": _summarize_samples_ms(samples),
        "memory": {
            "retained_kib": round((end_current - start_current) / 1024.0, 3),
            "peak_kib": round(peak / 1024.0, 3),
        },
        "last_result": last_result,
    }


class _FakeExecutionLogFactory:
    def create_for_request(self, session_id: str, user_id: str | None = None) -> dict[str, str | None]:
        return {"session_id": session_id, "user_id": user_id}


class _FakeProcessorRunnerFactory:
    def create(self, db: Any, user: Any, execution_log_service: Any | None = None) -> dict[str, Any]:
        return {
            "db": db,
            "user": user,
            "execution_log_service": execution_log_service,
        }


class _FakeOrchestrator:
    def __init__(self, user: Any) -> None:
        self.user = user

    def bind_user(self, user: Any) -> None:
        self.user = user


def _make_user(user_id: UUID) -> dict[str, str]:
    return {"user_id": str(user_id), "request_tag": "profile"}


async def _profile_orchestrator_manager(*, cycles: int, warmups: int, iterations: int) -> dict[str, Any]:
    original_orchestrator_cls = manager_module.CognitiveOrchestratorService
    deps_module.set_orchestration_dependencies_provider(
        lambda: OrchestrationDependencies(
            execution_log_factory=_FakeExecutionLogFactory(),
            processor_runner_factory=_FakeProcessorRunnerFactory(),
        )
    )
    manager_module.CognitiveOrchestratorService = _FakeOrchestrator

    async def _run_batch() -> dict[str, Any]:
        ai_instance_id = uuid4()
        user_id = uuid4()
        user = _make_user(user_id)
        for _ in range(cycles):
            await OrchestratorManager.get_orchestrator(ai_instance_id=ai_instance_id, user=user)
            await OrchestratorManager.invalidate(ai_instance_id=ai_instance_id, user_id=user_id)
        return {
            "cycles": cycles,
            "cached_entries": len(OrchestratorManager._entries),
            "cleanup_task_is_none": OrchestratorManager._cleanup_task is None,
        }

    try:
        await OrchestratorManager.clear_all()
        OrchestratorManager._global_lock = asyncio.Lock()
        result = await _measure_async(
            label="orchestrator_manager_idle_cleanup_lifecycle",
            warmups=warmups,
            iterations=iterations,
            fn=_run_batch,
        )
        result["last_result"]["avg_ms_per_cycle"] = round(
            result["timing"]["avg_ms"] / float(cycles),
            6,
        )
        return result
    finally:
        await OrchestratorManager.clear_all()
        OrchestratorManager._global_lock = asyncio.Lock()
        deps_module.set_orchestration_dependencies_provider(None)
        manager_module.CognitiveOrchestratorService = original_orchestrator_cls


async def _profile_mcp_sse_contention(*, concurrency: int, warmups: int, iterations: int) -> dict[str, Any]:
    async def _measure_create() -> dict[str, Any]:
        manager = UserMCPManager()
        connect_calls = {"count": 0}

        class _FakeStreamableHTTPClient:
            def __init__(self, url: str, headers: dict[str, str], query_params: dict[str, str]) -> None:
                self.url = url
                self.headers = headers
                self.query_params = query_params

            async def connect(self) -> bool:
                connect_calls["count"] += 1
                await asyncio.sleep(0)
                return True

            async def ping(self):
                return {"ok": True}

            async def disconnect(self) -> None:
                return None

        fake_module = ModuleType("kait_os_main.tools.handlers.mcp.mcp_sse_handler")
        fake_module.MCPStreamableHTTPClient = _FakeStreamableHTTPClient
        original_module = sys.modules.get("kait_os_main.tools.handlers.mcp.mcp_sse_handler")
        sys.modules["kait_os_main.tools.handlers.mcp.mcp_sse_handler"] = fake_module

        async def _fake_prepare_headers(server_config, user_id, db):
            _ = server_config
            _ = user_id
            _ = db
            return {}

        async def _fake_prepare_query(server_config, user_id, db):
            _ = server_config
            _ = user_id
            _ = db
            return {}

        manager._prepare_http_headers = _fake_prepare_headers  # type: ignore[method-assign]
        manager._prepare_http_query_params = _fake_prepare_query  # type: ignore[method-assign]

        try:
            clients = await asyncio.gather(
                *[
                    manager._get_or_create_sse_client(
                        user_id="user-create",
                        server_name="server-a",
                        server_config={"url": "https://example.com/mcp"},
                        db=None,
                    )
                    for _ in range(concurrency)
                ]
            )
            return {
                "connect_calls": connect_calls["count"],
                "unique_client_objects": len({id(client) for client in clients}),
                "active_clients": len(manager._sse_clients),
            }
        finally:
            await manager.shutdown()
            if original_module is None:
                sys.modules.pop("kait_os_main.tools.handlers.mcp.mcp_sse_handler", None)
            else:
                sys.modules["kait_os_main.tools.handlers.mcp.mcp_sse_handler"] = original_module

    async def _measure_reconnect() -> dict[str, Any]:
        manager = UserMCPManager()
        reconnect_calls = {"count": 0}

        class _ReconnectingClient:
            def __init__(self) -> None:
                self.connected = False

            async def ping(self):
                return {"ok": True} if self.connected else None

            async def connect(self) -> bool:
                reconnect_calls["count"] += 1
                await asyncio.sleep(0)
                self.connected = True
                return True

            async def disconnect(self) -> None:
                self.connected = False
                return None

        cache_key = "user-reconnect:server-a"
        manager._sse_clients[cache_key] = UserSSEClient(
            server_name="server-a",
            user_id="user-reconnect",
            client=_ReconnectingClient(),
            is_connected=True,
        )

        try:
            clients = await asyncio.gather(
                *[
                    manager._get_or_create_sse_client(
                        user_id="user-reconnect",
                        server_name="server-a",
                        server_config={"url": "https://example.com/mcp"},
                        db=None,
                    )
                    for _ in range(concurrency)
                ]
            )
            return {
                "reconnect_calls": reconnect_calls["count"],
                "unique_client_objects": len({id(client) for client in clients}),
                "active_clients": len(manager._sse_clients),
            }
        finally:
            await manager.shutdown()

    create_profile = await _measure_async(
        label="mcp_sse_concurrent_create",
        warmups=warmups,
        iterations=iterations,
        fn=_measure_create,
    )
    reconnect_profile = await _measure_async(
        label="mcp_sse_concurrent_reconnect",
        warmups=warmups,
        iterations=iterations,
        fn=_measure_reconnect,
    )
    return {
        "concurrency": concurrency,
        "create": create_profile,
        "reconnect": reconnect_profile,
    }


def _build_journal_event(*, execution_id: str, seq: int, event_type: str, data: dict[str, Any], turn_id: str) -> dict[str, Any]:
    return {
        "execution_id": execution_id,
        "payload": {
            "execution_id": execution_id,
            "session_id": "session-profile",
            "turn_id": turn_id,
            "seq": seq,
            "event_type": event_type,
            "data": data,
        },
    }


def _profile_journal_recovery(*, event_count: int, warmups: int, iterations: int) -> dict[str, Any]:
    execution_id = str(uuid4())
    turn_id = "turn-profile"
    events = [
        _build_journal_event(
            execution_id=execution_id,
            seq=seq,
            event_type="assistant_stream_progress",
            data={
                "content": [{"type": "text", "text": f"partial-{seq}"}],
                "metadata": {
                    "execution_id": execution_id,
                    "turn_id": turn_id,
                },
            },
            turn_id=turn_id,
        )
        for seq in range(1, event_count + 1)
    ]
    events.append(
        _build_journal_event(
            execution_id=execution_id,
            seq=event_count + 1,
            event_type="execution_completed",
            data={
                "status": "completed",
                "final_output": [{"type": "text", "text": "final-profile"}],
            },
            turn_id=turn_id,
        )
    )

    def _run_once() -> dict[str, Any]:
        snapshot = recover_execution_snapshot_from_events(events)
        assert snapshot is not None
        return {
            "event_count": len(events),
            "last_seq": snapshot.last_seq,
            "status": snapshot.status,
            "terminalized": snapshot.terminalized,
        }

    return _measure_sync(
        label="execution_journal_recovery_long_tail",
        warmups=warmups,
        iterations=iterations,
        fn=_run_once,
    )


async def _profile_runtime_watch_burst(*, burst_size: int, warmups: int, iterations: int) -> dict[str, Any]:
    async def _run_once() -> dict[str, Any]:
        service = PluginRuntimeWatchService(
            app=None,
            logger=SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None, error=lambda *a, **k: None, warning=lambda *a, **k: None),
            debounce_seconds=0.0,
        )
        service._loop = asyncio.get_running_loop()
        scheduled_reasons: list[str] = []

        def _schedule_retry(*, reason: str) -> bool:
            scheduled_reasons.append(reason)
            return True

        async def _fake_refresh(*, app, changed_paths, sync_context_filters=True, log=None):
            _ = app
            _ = sync_context_filters
            _ = log
            return SimpleNamespace(
                plugin_refreshed=False,
                plugin_discovered=0,
                handler_reloaded_types=[],
                filter_reloaded_types=[],
                direct_reloaded_types={},
                utcp_reload_mode="none",
                errors=[],
                changed_count=len(changed_paths),
            )

        original_refresh = runtime_watch_service_module.refresh_runtime_hot_assets_for_changes
        runtime_watch_service_module.refresh_runtime_hot_assets_for_changes = _fake_refresh
        try:
            service._schedule_debounced_refresh = _schedule_retry  # type: ignore[method-assign]

            enqueue_started = time.perf_counter()
            for index in range(burst_size):
                service._request_refresh("modified", f"C:/tmp/runtime/burst_{index}.py")
            enqueue_elapsed_ms = (time.perf_counter() - enqueue_started) * 1000.0
            changed_paths_before_flush = len(service._changed_paths)

            flush_started = time.perf_counter()
            await service._debounced_refresh(reason="profile-burst")
            flush_elapsed_ms = (time.perf_counter() - flush_started) * 1000.0

            return {
                "burst_size": burst_size,
                "scheduled_count": len(scheduled_reasons),
                "changed_paths_before_flush": changed_paths_before_flush,
                "changed_paths_after_flush": len(service._changed_paths),
                "enqueue_elapsed_ms": round(enqueue_elapsed_ms, 3),
                "flush_elapsed_ms": round(flush_elapsed_ms, 3),
            }
        finally:
            runtime_watch_service_module.refresh_runtime_hot_assets_for_changes = original_refresh

    return await _measure_async(
        label="runtime_watch_burst_churn_batching",
        warmups=warmups,
        iterations=iterations,
        fn=_run_once,
    )


async def _async_main(args: argparse.Namespace) -> dict[str, Any]:
    report: dict[str, Any] = {
        "meta": {
            "script": str(Path(__file__).name),
            "time_unit": "ms",
            "memory_unit": "KiB",
            "samples": args.iterations,
            "warmups": args.warmups,
        },
        "surfaces": {},
    }

    report["surfaces"]["orchestrator_manager_idle_cleanup"] = await _profile_orchestrator_manager(
        cycles=args.orchestrator_cycles,
        warmups=args.warmups,
        iterations=args.iterations,
    )
    report["surfaces"]["mcp_sse_contention"] = await _profile_mcp_sse_contention(
        concurrency=args.mcp_concurrency,
        warmups=args.warmups,
        iterations=args.iterations,
    )
    report["surfaces"]["execution_journal_recovery_long_tail"] = _profile_journal_recovery(
        event_count=args.journal_event_count,
        warmups=args.warmups,
        iterations=args.iterations,
    )
    report["surfaces"]["runtime_watch_burst_churn"] = await _profile_runtime_watch_burst(
        burst_size=args.runtime_watch_burst_size,
        warmups=args.warmups,
        iterations=args.iterations,
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile high-risk runtime surfaces with time/memory metrics.")
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--iterations", type=int, default=8)
    parser.add_argument("--orchestrator-cycles", type=int, default=200)
    parser.add_argument("--mcp-concurrency", type=int, default=64)
    parser.add_argument("--journal-event-count", type=int, default=2000)
    parser.add_argument("--runtime-watch-burst-size", type=int, default=1000)
    args = parser.parse_args()

    report = asyncio.run(_async_main(args))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
