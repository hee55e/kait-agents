#!/usr/bin/env python3
"""Trigger delivery repro harness.

Reproduces the production scenario:
- 5-minute schedule trigger on one AI
- concurrent streaming load on another AI

Observation points:
1) `/api/state-events` -> `session_updated` (source=trigger)
2) `/api/v1/triggers/scheduler/status`
3) `/api/v1/conversation/sessions/{ai_id}` message_count snapshots
4) Concurrent load stream latency percentiles (first event / terminal p95,p99)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

TERMINAL_EXECUTION_STATUSES = {"completed", "error", "hitl"}
FINAL_DELIVERY_STATUSES = {"persisted", "failed"}
_MAX_LATENCY_SAMPLES = 50_000


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def normalize_status(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def normalize_non_empty_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _format_optional_ms(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    return f"{float(value):.2f}"


def _coerce_non_negative_float(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    resolved = float(value)
    if resolved < 0:
        return None
    return resolved


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    rank = (len(values) - 1) * q
    lower = int(rank)
    upper = min(lower + 1, len(values) - 1)
    if lower == upper:
        return values[lower]
    weight = rank - lower
    return values[lower] * (1.0 - weight) + values[upper] * weight


def _summarize_latency_distribution(samples_ms: list[float]) -> dict[str, Any]:
    normalized = sorted(float(sample) for sample in samples_ms if isinstance(sample, (int, float)))
    if not normalized:
        return {"count": 0}
    p50 = _percentile(normalized, 0.50)
    p95 = _percentile(normalized, 0.95)
    p99 = _percentile(normalized, 0.99)
    return {
        "count": len(normalized),
        "min_ms": normalized[0],
        "max_ms": normalized[-1],
        "avg_ms": statistics.fmean(normalized),
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
    }


def _extract_latency_percentile(summary: dict[str, Any], key: str, percentile_key: str) -> float | None:
    metric = summary.get(key)
    if not isinstance(metric, dict):
        return None
    return _coerce_non_negative_float(metric.get(percentile_key))


@dataclass
class TriggerSessionState:
    session_id: str
    first_seen_at: str
    last_seen_at: str
    execution_status: str | None = None
    delivery_status: str | None = None
    first_terminal_at: str | None = None
    first_delivery_final_at: str | None = None
    last_message_count: int | None = None
    event_count: int = 0


@dataclass
class SchedulerSnapshot:
    observed_at: str
    active: bool | None
    running: bool | None
    queued_count: int | None
    last_started_at: str | None
    last_finished_at: str | None
    last_error: str | None


@dataclass
class LoadStreamResult:
    success: bool
    failure_kind: str | None = None
    failure_detail: str | None = None
    first_event_latency_ms: float | None = None
    terminal_latency_ms: float | None = None
    terminal_event: str | None = None
    event_count: int = 0


@dataclass
class ProbeStats:
    scenario_started_at: str
    scenario_ended_at: str | None = None
    total_state_events: int = 0
    total_trigger_events: int = 0
    execution_event_counts: Counter[str] = field(default_factory=Counter)
    delivery_event_counts: Counter[str] = field(default_factory=Counter)
    load_attempts: int = 0
    load_successes: int = 0
    load_failures: int = 0
    load_timeout_failures: int = 0
    load_http_failures: int = 0
    load_last_error: str | None = None
    load_stream_terminal_latency_ms: list[float] = field(default_factory=list)
    load_stream_first_event_latency_ms: list[float] = field(default_factory=list)
    sessions: dict[str, TriggerSessionState] = field(default_factory=dict)
    scheduler_snapshots: list[SchedulerSnapshot] = field(default_factory=list)

    def summarize(self, *, schedule_interval_seconds: int, duration_seconds: float) -> dict[str, Any]:
        terminal_sessions = [
            session
            for session in self.sessions.values()
            if (session.execution_status or "") in TERMINAL_EXECUTION_STATUSES
        ]
        persisted_sessions = [
            session
            for session in self.sessions.values()
            if (session.delivery_status or "") == "persisted"
        ]
        failed_sessions = [
            session
            for session in self.sessions.values()
            if (session.delivery_status or "") == "failed"
        ]
        pending_terminal_sessions = [
            session
            for session in terminal_sessions
            if (session.delivery_status or "") not in FINAL_DELIVERY_STATUSES
        ]

        terminal_count = len(terminal_sessions)
        persisted_count = len(persisted_sessions)
        failed_count = len(failed_sessions)
        pending_terminal_count = len(pending_terminal_sessions)

        drop_count = max(0, terminal_count - persisted_count)
        drop_rate = (drop_count / terminal_count) if terminal_count > 0 else 0.0

        expected_runs_floor = 0
        if schedule_interval_seconds > 0 and duration_seconds > 0:
            # Lower-bound estimate with one-tick slack for schedule alignment jitter.
            expected_runs_floor = max(0, int(duration_seconds // schedule_interval_seconds) - 1)
        missing_fire_estimate = max(0, expected_runs_floor - terminal_count)
        terminal_latency_summary = _summarize_latency_distribution(self.load_stream_terminal_latency_ms)
        first_event_latency_summary = _summarize_latency_distribution(self.load_stream_first_event_latency_ms)

        return {
            "total_state_events": self.total_state_events,
            "total_trigger_events": self.total_trigger_events,
            "trigger_sessions_seen": len(self.sessions),
            "terminal_runs": terminal_count,
            "persisted_runs": persisted_count,
            "failed_runs": failed_count,
            "pending_terminal_runs": pending_terminal_count,
            "drop_count": drop_count,
            "drop_rate": drop_rate,
            "expected_runs_floor": expected_runs_floor,
            "missing_fire_estimate": missing_fire_estimate,
            "execution_event_counts": dict(self.execution_event_counts),
            "delivery_event_counts": dict(self.delivery_event_counts),
            "load_attempts": self.load_attempts,
            "load_successes": self.load_successes,
            "load_failures": self.load_failures,
            "load_timeout_failures": self.load_timeout_failures,
            "load_http_failures": self.load_http_failures,
            "load_last_error": self.load_last_error,
            "load_stream_terminal_latency_ms": terminal_latency_summary,
            "load_stream_first_event_latency_ms": first_event_latency_summary,
        }


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[tuple[str, Any]]:
    event_name = "message"
    data_lines: list[str] = []

    async for raw_line in response.aiter_lines():
        line = raw_line.rstrip("\r")
        if not line:
            if data_lines:
                payload_text = "\n".join(data_lines)
                payload_obj: Any = payload_text
                try:
                    payload_obj = json.loads(payload_text)
                except json.JSONDecodeError:
                    payload_obj = payload_text
                yield event_name, payload_obj
            event_name = "message"
            data_lines.clear()
            continue

        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())


class TriggerDeliveryRepro:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.base_url = args.base_url.rstrip("/")
        self.api_v1 = f"{self.base_url}/api/v1"
        self.state_events_url = f"{self.base_url}/api/state-events"
        self.auth_headers = {"Authorization": f"Bearer {args.token}"}
        self.stop_event = asyncio.Event()
        self.stats = ProbeStats(scenario_started_at=utc_now_iso())
        self._stats_lock = asyncio.Lock()
        self._http = httpx.AsyncClient(
            headers=self.auth_headers,
            timeout=httpx.Timeout(connect=10.0, read=20.0, write=20.0, pool=20.0),
            follow_redirects=True,
        )
        self._state_stream_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=None, write=20.0, pool=20.0),
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._http.aclose()
        await self._state_stream_client.aclose()

    async def run(self) -> int:
        await self._assert_ai_exists(self.args.schedule_ai_id)
        await self._assert_ai_exists(self.args.load_ai_id)

        if self.args.upsert_trigger:
            await self._upsert_schedule_trigger()

        await self._reload_triggers()
        await self._verify_trigger_registration()

        tasks = [
            asyncio.create_task(self._state_events_loop(), name="trigger-repro:state-events"),
            asyncio.create_task(self._scheduler_poll_loop(), name="trigger-repro:scheduler"),
            asyncio.create_task(self._session_poll_loop(), name="trigger-repro:sessions"),
            asyncio.create_task(self._summary_loop(), name="trigger-repro:summary"),
        ]
        for worker_index in range(self.args.load_workers):
            tasks.append(
                asyncio.create_task(
                    self._load_stream_worker(worker_index),
                    name=f"trigger-repro:load-worker:{worker_index}",
                )
            )

        try:
            await asyncio.sleep(self.args.duration_minutes * 60.0)
        finally:
            self.stop_event.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        self.stats.scenario_ended_at = utc_now_iso()
        report = self._build_report()
        self._print_final_report(report)
        self._write_report_if_needed(report)
        return self._evaluate_report(report)

    async def _assert_ai_exists(self, ai_instance_id: str) -> None:
        response = await self._http.get(f"{self.api_v1}/ai-instances/{ai_instance_id}")
        response.raise_for_status()

    async def _upsert_schedule_trigger(self) -> None:
        ai_id = self.args.schedule_ai_id
        trigger_id = self.args.trigger_id

        response = await self._http.get(f"{self.api_v1}/ai-instances/{ai_id}")
        response.raise_for_status()
        ai_payload = response.json()

        pipeline = ai_payload.get("cognitive_pipeline") or {}
        if not isinstance(pipeline, dict):
            raise RuntimeError("AI cognitive_pipeline is not a JSON object.")

        triggers = pipeline.get("triggers")
        if not isinstance(triggers, list):
            triggers = []
            pipeline["triggers"] = triggers

        existing_trigger: dict[str, Any] | None = None
        for item in triggers:
            if isinstance(item, dict) and str(item.get("trigger_id", "")).strip() == trigger_id:
                existing_trigger = item
                break

        trigger_config: dict[str, Any] = {}
        if existing_trigger and isinstance(existing_trigger.get("config"), dict):
            trigger_config.update(existing_trigger["config"])

        trigger_config["schedule_kind"] = "interval"
        trigger_config["interval_seconds"] = int(self.args.schedule_interval_seconds)
        trigger_config["timezone"] = self.args.timezone
        trigger_config["retry_attempts"] = int(self.args.retry_attempts)
        trigger_config["retry_delay_seconds"] = float(self.args.retry_delay_seconds)

        if self.args.start_node_id:
            trigger_config["start_node_id"] = self.args.start_node_id
        if self.args.trigger_session_id:
            trigger_config["session_id"] = self.args.trigger_session_id

        input_payload = trigger_config.get("input_payload")
        if not isinstance(input_payload, dict):
            input_payload = {}
        input_payload["user_input"] = self.args.trigger_user_message
        input_payload["input_type"] = "text"
        trigger_config["input_payload"] = input_payload

        if existing_trigger is None:
            new_trigger = {
                "trigger_id": trigger_id,
                "type": "schedule",
                "config": trigger_config,
            }
            triggers.append(new_trigger)
            print(f"[INFO] Added schedule trigger '{trigger_id}' to AI {ai_id}.")
        else:
            existing_trigger["type"] = "schedule"
            existing_trigger["config"] = trigger_config
            print(f"[INFO] Updated schedule trigger '{trigger_id}' on AI {ai_id}.")

        put_resp = await self._http.put(
            f"{self.api_v1}/ai-instances/{ai_id}/pipeline",
            json={"pipeline_graph": pipeline},
        )
        put_resp.raise_for_status()

    async def _reload_triggers(self) -> None:
        ai_id = self.args.schedule_ai_id
        response = await self._http.post(f"{self.api_v1}/triggers/ai-instances/{ai_id}/triggers/reload")
        response.raise_for_status()
        payload = response.json()
        print(f"[INFO] Trigger reload completed: count={payload.get('count')} ai_instance_id={ai_id}")

    async def _verify_trigger_registration(self) -> None:
        ai_id = self.args.schedule_ai_id
        trigger_id = self.args.trigger_id
        response = await self._http.get(f"{self.api_v1}/triggers/ai-instances/{ai_id}/triggers/{trigger_id}")
        response.raise_for_status()
        payload = response.json()
        is_registered = bool(payload.get("is_registered"))
        if not is_registered:
            raise RuntimeError(
                f"Trigger '{trigger_id}' is not registered. "
                "Check scheduler status or run with --upsert-trigger."
            )
        print(
            "[INFO] Trigger registration verified: "
            f"trigger_id={trigger_id} type={payload.get('type')} role={payload.get('role')}"
        )

    async def _state_events_loop(self) -> None:
        reconnect_delay = max(1.0, self.args.state_reconnect_delay_seconds)
        while not self.stop_event.is_set():
            try:
                async with self._state_stream_client.stream(
                    "GET",
                    self.state_events_url,
                    params={"token": self.args.token},
                    headers={"Accept": "text/event-stream"},
                ) as response:
                    response.raise_for_status()
                    async for event_name, payload in iter_sse_events(response):
                        if self.stop_event.is_set():
                            return
                        await self._handle_state_event(event_name, payload)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                print(f"[WARN] state-events reconnect: {exc}")
                await asyncio.sleep(reconnect_delay)

    async def _handle_state_event(self, event_name: str, payload: Any) -> None:
        async with self._stats_lock:
            self.stats.total_state_events += 1

        if event_name != "session_updated":
            return
        if not isinstance(payload, dict):
            return

        source = normalize_status(payload.get("source"))
        if source != "trigger":
            return

        trigger_id = normalize_non_empty_str(payload.get("trigger_id"))
        ai_id = normalize_non_empty_str(payload.get("ai_instance_id"))
        session_id = normalize_non_empty_str(payload.get("session_id"))
        if trigger_id != self.args.trigger_id:
            return
        if ai_id != self.args.schedule_ai_id:
            return
        if not session_id:
            return

        execution_status = normalize_status(payload.get("execution_status") or payload.get("trigger_status"))
        delivery_status = normalize_status(payload.get("delivery_status"))
        message_count = payload.get("message_count")
        now = utc_now_iso()

        async with self._stats_lock:
            self.stats.total_trigger_events += 1
            if execution_status:
                self.stats.execution_event_counts[execution_status] += 1
            if delivery_status:
                self.stats.delivery_event_counts[delivery_status] += 1

            state = self.stats.sessions.get(session_id)
            if state is None:
                state = TriggerSessionState(session_id=session_id, first_seen_at=now, last_seen_at=now)
                self.stats.sessions[session_id] = state

            state.last_seen_at = now
            state.event_count += 1
            if execution_status:
                state.execution_status = execution_status
                if execution_status in TERMINAL_EXECUTION_STATUSES and state.first_terminal_at is None:
                    state.first_terminal_at = now
            if delivery_status:
                state.delivery_status = delivery_status
                if delivery_status in FINAL_DELIVERY_STATUSES and state.first_delivery_final_at is None:
                    state.first_delivery_final_at = now
            if isinstance(message_count, int):
                state.last_message_count = message_count

    async def _scheduler_poll_loop(self) -> None:
        poll_interval = max(1.0, float(self.args.scheduler_poll_seconds))
        job_key = f"{self.args.schedule_ai_id}:{self.args.trigger_id}"

        while not self.stop_event.is_set():
            try:
                response = await self._http.get(f"{self.api_v1}/triggers/scheduler/status")
                response.raise_for_status()
                payload = response.json()
                jobs = payload.get("registered_jobs") if isinstance(payload, dict) else None
                job_meta = jobs.get(job_key) if isinstance(jobs, dict) else None
                if isinstance(job_meta, dict):
                    snapshot = SchedulerSnapshot(
                        observed_at=utc_now_iso(),
                        active=bool(job_meta.get("active")) if "active" in job_meta else None,
                        running=bool(job_meta.get("running")) if "running" in job_meta else None,
                        queued_count=int(job_meta.get("queued_count"))
                        if isinstance(job_meta.get("queued_count"), int)
                        else None,
                        last_started_at=normalize_non_empty_str(job_meta.get("last_started_at")),
                        last_finished_at=normalize_non_empty_str(job_meta.get("last_finished_at")),
                        last_error=normalize_non_empty_str(job_meta.get("last_error")),
                    )
                    async with self._stats_lock:
                        self.stats.scheduler_snapshots.append(snapshot)
                        # Memory guard: keep only the latest 200 snapshots.
                        if len(self.stats.scheduler_snapshots) > 200:
                            self.stats.scheduler_snapshots = self.stats.scheduler_snapshots[-200:]
            except asyncio.CancelledError:
                return
            except Exception as exc:
                print(f"[WARN] scheduler poll error: {exc}")

            await asyncio.sleep(poll_interval)

    async def _session_poll_loop(self) -> None:
        poll_interval = max(5.0, float(self.args.session_poll_seconds))
        while not self.stop_event.is_set():
            try:
                response = await self._http.get(
                    f"{self.api_v1}/conversation/sessions/{self.args.schedule_ai_id}",
                    params={"limit": self.args.session_poll_limit},
                )
                response.raise_for_status()
                payload = response.json()
                sessions = payload.get("sessions") if isinstance(payload, dict) else None
                if isinstance(sessions, list):
                    target_sessions = 0
                    for session in sessions:
                        if not isinstance(session, dict):
                            continue
                        session_id = normalize_non_empty_str(session.get("session_id"))
                        if not session_id:
                            continue
                        async with self._stats_lock:
                            state = self.stats.sessions.get(session_id)
                            if not state:
                                continue
                            msg_count = session.get("message_count")
                            if isinstance(msg_count, int):
                                state.last_message_count = msg_count
                            target_sessions += 1
                    if self.args.verbose and target_sessions > 0:
                        print(f"[OBS] session poll matched trigger sessions={target_sessions}")
            except asyncio.CancelledError:
                return
            except Exception as exc:
                print(f"[WARN] session poll error: {exc}")

            await asyncio.sleep(poll_interval)

    async def _load_stream_worker(self, worker_index: int) -> None:
        session_id = str(uuid4())
        interval = max(0.0, float(self.args.load_interval_seconds))
        while not self.stop_event.is_set():
            attempt_id = int(time.time() * 1000)
            message = (
                f"[LOAD worker={worker_index} attempt={attempt_id}] "
                f"{self.args.load_user_message}"
            )
            stream_result = await self._run_single_stream(
                ai_instance_id=self.args.load_ai_id,
                session_id=session_id,
                user_message=message,
            )

            async with self._stats_lock:
                self.stats.load_attempts += 1
                if stream_result.success:
                    self.stats.load_successes += 1
                    if isinstance(stream_result.terminal_latency_ms, (int, float)):
                        self.stats.load_stream_terminal_latency_ms.append(float(stream_result.terminal_latency_ms))
                        if len(self.stats.load_stream_terminal_latency_ms) > _MAX_LATENCY_SAMPLES:
                            self.stats.load_stream_terminal_latency_ms = self.stats.load_stream_terminal_latency_ms[
                                -_MAX_LATENCY_SAMPLES:
                            ]
                    if isinstance(stream_result.first_event_latency_ms, (int, float)):
                        self.stats.load_stream_first_event_latency_ms.append(float(stream_result.first_event_latency_ms))
                        if len(self.stats.load_stream_first_event_latency_ms) > _MAX_LATENCY_SAMPLES:
                            self.stats.load_stream_first_event_latency_ms = self.stats.load_stream_first_event_latency_ms[
                                -_MAX_LATENCY_SAMPLES:
                            ]
                else:
                    self.stats.load_failures += 1
                    if stream_result.failure_kind == "timeout":
                        self.stats.load_timeout_failures += 1
                    if stream_result.failure_kind == "http":
                        self.stats.load_http_failures += 1
                    self.stats.load_last_error = stream_result.failure_detail

            if interval > 0:
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    return

    async def _run_single_stream(
        self,
        *,
        ai_instance_id: str,
        session_id: str,
        user_message: str,
    ) -> LoadStreamResult:
        payload = {
            "ai_instance_id": ai_instance_id,
            "session_id": session_id,
            "session_seed": session_id,
            "user_message": user_message,
            "input_type": "text",
        }
        request_started_at = time.perf_counter()

        try:
            async with self._http.stream(
                "POST",
                f"{self.api_v1}/conversation/stream",
                json=payload,
                headers={"Accept": "text/event-stream", **self.auth_headers},
            ) as response:
                if response.status_code >= 400:
                    detail = await response.aread()
                    return LoadStreamResult(
                        success=False,
                        failure_kind="http",
                        failure_detail=f"conversation_stream_http_{response.status_code}:{detail[:200]!r}",
                    )

                final_event: str | None = None
                first_event_at: float | None = None
                event_count = 0
                async with asyncio.timeout(self.args.stream_timeout_seconds):
                    async for event_name, event_payload in iter_sse_events(response):
                        event_count += 1
                        if first_event_at is None:
                            first_event_at = time.perf_counter()
                        resolved_event = event_name
                        if resolved_event in {"message", ""} and isinstance(event_payload, dict):
                            inner_event = normalize_status(event_payload.get("event"))
                            if inner_event:
                                resolved_event = inner_event
                        resolved_event = normalize_status(resolved_event) or "message"
                        if resolved_event in {"pipeline_end", "pipeline_complete"}:
                            final_event = resolved_event
                            break
                        if resolved_event in {"pipeline_interrupted", "error"}:
                            final_event = resolved_event
                            break

                terminal_latency_ms = (time.perf_counter() - request_started_at) * 1000.0
                first_event_latency_ms = (
                    (first_event_at - request_started_at) * 1000.0 if isinstance(first_event_at, float) else None
                )
                if final_event in {"pipeline_end", "pipeline_complete"}:
                    return LoadStreamResult(
                        success=True,
                        first_event_latency_ms=first_event_latency_ms,
                        terminal_latency_ms=terminal_latency_ms,
                        terminal_event=final_event,
                        event_count=event_count,
                    )
                return LoadStreamResult(
                    success=False,
                    failure_kind="stream",
                    failure_detail=f"terminal_event={final_event or 'none'}",
                    first_event_latency_ms=first_event_latency_ms,
                    terminal_latency_ms=terminal_latency_ms,
                    terminal_event=final_event,
                    event_count=event_count,
                )
        except asyncio.TimeoutError:
            return LoadStreamResult(
                success=False,
                failure_kind="timeout",
                failure_detail="conversation stream timeout",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return LoadStreamResult(
                success=False,
                failure_kind="exception",
                failure_detail=str(exc),
            )

    async def _summary_loop(self) -> None:
        interval = max(5.0, float(self.args.summary_interval_seconds))
        started = time.monotonic()
        while not self.stop_event.is_set():
            await asyncio.sleep(interval)
            elapsed = time.monotonic() - started
            async with self._stats_lock:
                summary = self.stats.summarize(
                    schedule_interval_seconds=self.args.schedule_interval_seconds,
                    duration_seconds=elapsed,
                )
                scheduler = self.stats.scheduler_snapshots[-1] if self.stats.scheduler_snapshots else None

            scheduler_desc = "n/a"
            if scheduler:
                scheduler_desc = (
                    f"active={scheduler.active} running={scheduler.running} "
                    f"queued={scheduler.queued_count} last_error={scheduler.last_error or '-'}"
                )
            load_terminal_latency = summary.get("load_stream_terminal_latency_ms")
            load_first_event_latency = summary.get("load_stream_first_event_latency_ms")
            load_latency_desc = "term_p95_ms=- term_p99_ms=- ttfb_p95_ms=-"
            if isinstance(load_terminal_latency, dict) and isinstance(load_first_event_latency, dict):
                load_latency_desc = (
                    f"term_p95_ms={_format_optional_ms(load_terminal_latency.get('p95_ms'))} "
                    f"term_p99_ms={_format_optional_ms(load_terminal_latency.get('p99_ms'))} "
                    f"ttfb_p95_ms={_format_optional_ms(load_first_event_latency.get('p95_ms'))}"
                )

            print(
                "[OBS] "
                f"elapsed={elapsed:.1f}s "
                f"trigger_events={summary['total_trigger_events']} "
                f"terminal={summary['terminal_runs']} persisted={summary['persisted_runs']} "
                f"failed={summary['failed_runs']} pending_terminal={summary['pending_terminal_runs']} "
                f"drop_rate={summary['drop_rate']:.4f} "
                f"load_ok={summary['load_successes']}/{summary['load_attempts']} "
                f"{load_latency_desc} "
                f"scheduler=({scheduler_desc})"
            )

    def _build_report(self) -> dict[str, Any]:
        started_at = self.stats.scenario_started_at
        ended_at = self.stats.scenario_ended_at or utc_now_iso()
        started_dt = datetime.fromisoformat(started_at)
        ended_dt = datetime.fromisoformat(ended_at)
        duration_seconds = max(0.0, (ended_dt - started_dt).total_seconds())

        summary = self.stats.summarize(
            schedule_interval_seconds=self.args.schedule_interval_seconds,
            duration_seconds=duration_seconds,
        )

        session_rows = []
        for session in self.stats.sessions.values():
            session_rows.append(asdict(session))
        session_rows.sort(key=lambda row: row.get("first_seen_at") or "")

        scheduler_rows = [asdict(snapshot) for snapshot in self.stats.scheduler_snapshots]

        return {
            "scenario": {
                "started_at": started_at,
                "ended_at": ended_at,
                "duration_seconds": duration_seconds,
                "base_url": self.base_url,
                "schedule_ai_id": self.args.schedule_ai_id,
                "load_ai_id": self.args.load_ai_id,
                "trigger_id": self.args.trigger_id,
                "schedule_interval_seconds": self.args.schedule_interval_seconds,
                "load_workers": self.args.load_workers,
                "load_interval_seconds": self.args.load_interval_seconds,
                "stream_timeout_seconds": self.args.stream_timeout_seconds,
            },
            "summary": summary,
            "sessions": session_rows,
            "scheduler_snapshots": scheduler_rows,
            "thresholds": {
                "max_drop_rate": self.args.max_drop_rate,
                "max_failed_deliveries": self.args.max_failed_deliveries,
                "max_pending_terminal": self.args.max_pending_terminal,
                "max_missing_fire_estimate": self.args.max_missing_fire_estimate,
                "min_terminal_runs": self.args.min_terminal_runs,
                "min_load_latency_samples": self.args.min_load_latency_samples,
                "max_load_stream_terminal_p95_ms": self.args.max_load_stream_terminal_p95_ms,
                "max_load_stream_terminal_p99_ms": self.args.max_load_stream_terminal_p99_ms,
                "max_load_stream_first_event_p95_ms": self.args.max_load_stream_first_event_p95_ms,
                "baseline_report_json": self.args.baseline_report_json,
                "max_load_stream_terminal_p95_regression_ratio": self.args.max_load_stream_terminal_p95_regression_ratio,
                "max_load_stream_terminal_p99_regression_ratio": self.args.max_load_stream_terminal_p99_regression_ratio,
                "max_load_stream_first_event_p95_regression_ratio": self.args.max_load_stream_first_event_p95_regression_ratio,
                "load_latency_regression_absolute_ms": self.args.load_latency_regression_absolute_ms,
            },
        }

    def _evaluate_report(self, report: dict[str, Any]) -> int:
        summary = report.get("summary", {})
        terminal_runs = int(summary.get("terminal_runs", 0))
        drop_rate = float(summary.get("drop_rate", 0.0))
        failed_runs = int(summary.get("failed_runs", 0))
        pending_terminal = int(summary.get("pending_terminal_runs", 0))
        missing_fire = int(summary.get("missing_fire_estimate", 0))
        load_successes = int(summary.get("load_successes", 0))
        load_terminal_p95 = _extract_latency_percentile(summary, "load_stream_terminal_latency_ms", "p95_ms")
        load_terminal_p99 = _extract_latency_percentile(summary, "load_stream_terminal_latency_ms", "p99_ms")
        load_first_event_p95 = _extract_latency_percentile(summary, "load_stream_first_event_latency_ms", "p95_ms")

        if terminal_runs < self.args.min_terminal_runs:
            print(
                "[RESULT] INCONCLUSIVE "
                f"(terminal_runs={terminal_runs} < min_terminal_runs={self.args.min_terminal_runs})"
            )
            return 2

        latency_gate_enabled = any(
            [
                self.args.max_load_stream_terminal_p95_ms > 0,
                self.args.max_load_stream_terminal_p99_ms > 0,
                self.args.max_load_stream_first_event_p95_ms > 0,
                bool(self.args.baseline_report_json),
            ]
        )
        if latency_gate_enabled and load_successes < self.args.min_load_latency_samples:
            print(
                "[RESULT] INCONCLUSIVE "
                f"(load_successes={load_successes} < min_load_latency_samples={self.args.min_load_latency_samples})"
            )
            return 2

        failed_checks: list[str] = []
        if drop_rate > self.args.max_drop_rate:
            failed_checks.append(f"drop_rate={drop_rate:.4f} > {self.args.max_drop_rate:.4f}")
        if failed_runs > self.args.max_failed_deliveries:
            failed_checks.append(f"failed_runs={failed_runs} > {self.args.max_failed_deliveries}")
        if pending_terminal > self.args.max_pending_terminal:
            failed_checks.append(f"pending_terminal={pending_terminal} > {self.args.max_pending_terminal}")
        if missing_fire > self.args.max_missing_fire_estimate:
            failed_checks.append(f"missing_fire_estimate={missing_fire} > {self.args.max_missing_fire_estimate}")
        if self.args.max_load_stream_terminal_p95_ms > 0:
            if load_terminal_p95 is None:
                failed_checks.append("load_stream_terminal_p95_ms=missing")
            elif load_terminal_p95 > self.args.max_load_stream_terminal_p95_ms:
                failed_checks.append(
                    f"load_stream_terminal_p95_ms={load_terminal_p95:.2f} > "
                    f"{self.args.max_load_stream_terminal_p95_ms:.2f}"
                )
        if self.args.max_load_stream_terminal_p99_ms > 0:
            if load_terminal_p99 is None:
                failed_checks.append("load_stream_terminal_p99_ms=missing")
            elif load_terminal_p99 > self.args.max_load_stream_terminal_p99_ms:
                failed_checks.append(
                    f"load_stream_terminal_p99_ms={load_terminal_p99:.2f} > "
                    f"{self.args.max_load_stream_terminal_p99_ms:.2f}"
                )
        if self.args.max_load_stream_first_event_p95_ms > 0:
            if load_first_event_p95 is None:
                failed_checks.append("load_stream_first_event_p95_ms=missing")
            elif load_first_event_p95 > self.args.max_load_stream_first_event_p95_ms:
                failed_checks.append(
                    f"load_stream_first_event_p95_ms={load_first_event_p95:.2f} > "
                    f"{self.args.max_load_stream_first_event_p95_ms:.2f}"
                )

        if self.args.baseline_report_json:
            baseline_path = os.path.abspath(self.args.baseline_report_json)
            try:
                with open(baseline_path, encoding="utf-8") as baseline_fp:
                    baseline_report = json.load(baseline_fp)
            except Exception as exc:
                failed_checks.append(f"baseline_report_load_failed={exc}")
            else:
                baseline_summary = baseline_report.get("summary", {})
                baseline_terminal_p95 = _extract_latency_percentile(
                    baseline_summary,
                    "load_stream_terminal_latency_ms",
                    "p95_ms",
                )
                baseline_terminal_p99 = _extract_latency_percentile(
                    baseline_summary,
                    "load_stream_terminal_latency_ms",
                    "p99_ms",
                )
                baseline_first_event_p95 = _extract_latency_percentile(
                    baseline_summary,
                    "load_stream_first_event_latency_ms",
                    "p95_ms",
                )
                baseline_missing: list[str] = []
                if baseline_terminal_p95 is None:
                    baseline_missing.append("terminal_p95")
                if baseline_terminal_p99 is None:
                    baseline_missing.append("terminal_p99")
                if baseline_first_event_p95 is None:
                    baseline_missing.append("first_event_p95")
                if baseline_missing:
                    failed_checks.append(
                        "baseline_missing_percentiles=" + ",".join(sorted(baseline_missing))
                    )
                else:
                    abs_margin_ms = float(self.args.load_latency_regression_absolute_ms)
                    if load_terminal_p95 is not None:
                        allowed_terminal_p95 = (
                            baseline_terminal_p95 * self.args.max_load_stream_terminal_p95_regression_ratio
                            + abs_margin_ms
                        )
                        if load_terminal_p95 > allowed_terminal_p95:
                            failed_checks.append(
                                f"regression_terminal_p95_ms={load_terminal_p95:.2f} > "
                                f"allowed={allowed_terminal_p95:.2f} "
                                f"(baseline={baseline_terminal_p95:.2f})"
                            )
                    if load_terminal_p99 is not None:
                        allowed_terminal_p99 = (
                            baseline_terminal_p99 * self.args.max_load_stream_terminal_p99_regression_ratio
                            + abs_margin_ms
                        )
                        if load_terminal_p99 > allowed_terminal_p99:
                            failed_checks.append(
                                f"regression_terminal_p99_ms={load_terminal_p99:.2f} > "
                                f"allowed={allowed_terminal_p99:.2f} "
                                f"(baseline={baseline_terminal_p99:.2f})"
                            )
                    if load_first_event_p95 is not None:
                        allowed_first_event_p95 = (
                            baseline_first_event_p95 * self.args.max_load_stream_first_event_p95_regression_ratio
                            + abs_margin_ms
                        )
                        if load_first_event_p95 > allowed_first_event_p95:
                            failed_checks.append(
                                f"regression_first_event_p95_ms={load_first_event_p95:.2f} > "
                                f"allowed={allowed_first_event_p95:.2f} "
                                f"(baseline={baseline_first_event_p95:.2f})"
                            )

        if failed_checks:
            print("[RESULT] FAIL " + " | ".join(failed_checks))
            return 1

        print("[RESULT] PASS")
        return 0

    def _write_report_if_needed(self, report: dict[str, Any]) -> None:
        if not self.args.report_json:
            return
        report_path = os.path.abspath(self.args.report_json)
        report_dir = os.path.dirname(report_path)
        if report_dir:
            os.makedirs(report_dir, exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as fp:
            json.dump(report, fp, ensure_ascii=False, indent=2)
        print(f"[INFO] report written: {report_path}")

    @staticmethod
    def _print_final_report(report: dict[str, Any]) -> None:
        summary = report.get("summary", {})
        scenario = report.get("scenario", {})
        terminal_latency = summary.get("load_stream_terminal_latency_ms")
        first_event_latency = summary.get("load_stream_first_event_latency_ms")
        print("\n=== Trigger Delivery Repro Summary ===")
        print(
            f"window={scenario.get('started_at')} -> {scenario.get('ended_at')} "
            f"({scenario.get('duration_seconds', 0):.1f}s)"
        )
        print(
            f"terminal={summary.get('terminal_runs')} "
            f"persisted={summary.get('persisted_runs')} failed={summary.get('failed_runs')} "
            f"pending_terminal={summary.get('pending_terminal_runs')}"
        )
        print(
            f"drop_count={summary.get('drop_count')} "
            f"drop_rate={summary.get('drop_rate', 0.0):.4f} "
            f"missing_fire_estimate={summary.get('missing_fire_estimate')}"
        )
        print(
            f"load_success={summary.get('load_successes')}/{summary.get('load_attempts')} "
            f"load_failures={summary.get('load_failures')}"
        )
        if isinstance(terminal_latency, dict):
            print(
                "load_terminal_latency_ms "
                f"count={terminal_latency.get('count', 0)} "
                f"p95={_format_optional_ms(terminal_latency.get('p95_ms'))} "
                f"p99={_format_optional_ms(terminal_latency.get('p99_ms'))}"
            )
        if isinstance(first_event_latency, dict):
            print(
                "load_first_event_latency_ms "
                f"count={first_event_latency.get('count', 0)} "
                f"p95={_format_optional_ms(first_event_latency.get('p95_ms'))} "
                f"p99={_format_optional_ms(first_event_latency.get('p99_ms'))}"
            )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    def _env_or(env_name: str, fallback: str) -> str:
        value = os.getenv(env_name)
        if value is None:
            return fallback
        normalized = str(value).strip()
        return normalized if normalized else fallback

    default_base_url = (
        os.getenv("KAIT_STAGING_BASE_URL")
        or os.getenv("KAIT_BASE_URL")
        or "http://localhost:8000"
    )
    default_token = os.getenv("KAIT_STAGING_TOKEN") or os.getenv("KAIT_TOKEN")
    default_schedule_ai_id = os.getenv("KAIT_STAGING_SCHEDULE_AI_ID", "")
    default_load_ai_id = os.getenv("KAIT_STAGING_LOAD_AI_ID", "")
    default_trigger_id = os.getenv("KAIT_STAGING_TRIGGER_ID", "")
    default_baseline_report_json = os.getenv("KAIT_STAGING_BASELINE_REPORT_JSON", "")
    default_duration_minutes = _env_or("KAIT_STAGING_DURATION_MINUTES", "30")
    default_schedule_interval_seconds = _env_or("KAIT_STAGING_SCHEDULE_INTERVAL_SECONDS", "300")
    default_load_workers = _env_or("KAIT_STAGING_LOAD_WORKERS", "1")
    default_load_interval_seconds = _env_or("KAIT_STAGING_LOAD_INTERVAL_SECONDS", "8")
    default_stream_timeout_seconds = _env_or("KAIT_STAGING_STREAM_TIMEOUT_SECONDS", "120")
    default_summary_interval_seconds = _env_or("KAIT_STAGING_SUMMARY_INTERVAL_SECONDS", "30")
    default_scheduler_poll_seconds = _env_or("KAIT_STAGING_SCHEDULER_POLL_SECONDS", "5")
    default_session_poll_seconds = _env_or("KAIT_STAGING_SESSION_POLL_SECONDS", "15")
    default_session_poll_limit = _env_or("KAIT_STAGING_SESSION_POLL_LIMIT", "100")
    default_state_reconnect_delay_seconds = _env_or("KAIT_STAGING_STATE_RECONNECT_DELAY_SECONDS", "1.5")
    default_report_json = _env_or("KAIT_STAGING_REPORT_JSON", "")
    default_max_drop_rate = _env_or("KAIT_STAGING_MAX_DROP_RATE", "0.01")
    default_max_failed_deliveries = _env_or("KAIT_STAGING_MAX_FAILED_DELIVERIES", "0")
    default_max_pending_terminal = _env_or("KAIT_STAGING_MAX_PENDING_TERMINAL", "0")
    default_max_missing_fire_estimate = _env_or("KAIT_STAGING_MAX_MISSING_FIRE_ESTIMATE", "1")
    default_min_terminal_runs = _env_or("KAIT_STAGING_MIN_TERMINAL_RUNS", "2")
    default_min_load_latency_samples = _env_or("KAIT_STAGING_MIN_LOAD_LATENCY_SAMPLES", "30")
    default_max_load_stream_terminal_p95_ms = _env_or("KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P95_MS", "0")
    default_max_load_stream_terminal_p99_ms = _env_or("KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P99_MS", "0")
    default_max_load_stream_first_event_p95_ms = _env_or("KAIT_STAGING_MAX_LOAD_STREAM_FIRST_EVENT_P95_MS", "0")
    default_max_load_stream_terminal_p95_regression_ratio = _env_or(
        "KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P95_REGRESSION_RATIO",
        "1.0",
    )
    default_max_load_stream_terminal_p99_regression_ratio = _env_or(
        "KAIT_STAGING_MAX_LOAD_STREAM_TERMINAL_P99_REGRESSION_RATIO",
        "1.0",
    )
    default_max_load_stream_first_event_p95_regression_ratio = _env_or(
        "KAIT_STAGING_MAX_LOAD_STREAM_FIRST_EVENT_P95_REGRESSION_RATIO",
        "1.0",
    )
    default_load_latency_regression_absolute_ms = _env_or(
        "KAIT_STAGING_LOAD_LATENCY_REGRESSION_ABSOLUTE_MS",
        "0",
    )

    parser = argparse.ArgumentParser(
        description="Reproduce 5-minute schedule + concurrent streaming load and verify trigger delivery drop rate",
    )
    parser.add_argument("--base-url", default=default_base_url, help="KAIT server base URL")
    parser.add_argument(
        "--token",
        default=default_token,
        help="Bearer token (default: KAIT_STAGING_TOKEN or KAIT_TOKEN env)",
    )
    parser.add_argument(
        "--schedule-ai-id",
        default=default_schedule_ai_id,
        help="AI instance ID that owns the schedule trigger (or KAIT_STAGING_SCHEDULE_AI_ID)",
    )
    parser.add_argument(
        "--load-ai-id",
        default=default_load_ai_id,
        help="AI instance ID used for concurrent streaming load (or KAIT_STAGING_LOAD_AI_ID)",
    )
    parser.add_argument(
        "--trigger-id",
        default=default_trigger_id,
        help="Target schedule trigger_id (or KAIT_STAGING_TRIGGER_ID)",
    )
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=default_duration_minutes,
        help="Scenario duration in minutes",
    )
    parser.add_argument(
        "--schedule-interval-seconds",
        type=int,
        default=default_schedule_interval_seconds,
        help="Schedule interval in seconds. Production scenario is 300 (5 minutes).",
    )
    parser.add_argument(
        "--load-workers",
        type=int,
        default=default_load_workers,
        help="Number of concurrent streaming load workers",
    )
    parser.add_argument(
        "--load-interval-seconds",
        type=float,
        default=default_load_interval_seconds,
        help="Delay between worker turns in seconds",
    )
    parser.add_argument("--load-user-message", default="streaming load probe", help="User message text for load turns")
    parser.add_argument(
        "--stream-timeout-seconds",
        type=float,
        default=default_stream_timeout_seconds,
        help="Timeout per load stream request",
    )
    parser.add_argument(
        "--summary-interval-seconds",
        type=float,
        default=default_summary_interval_seconds,
        help="Observation summary log interval",
    )
    parser.add_argument(
        "--scheduler-poll-seconds",
        type=float,
        default=default_scheduler_poll_seconds,
        help="Scheduler status polling interval",
    )
    parser.add_argument(
        "--session-poll-seconds",
        type=float,
        default=default_session_poll_seconds,
        help="Session summary polling interval",
    )
    parser.add_argument(
        "--session-poll-limit",
        type=int,
        default=default_session_poll_limit,
        help="Limit for session polling query",
    )
    parser.add_argument(
        "--state-reconnect-delay-seconds",
        type=float,
        default=default_state_reconnect_delay_seconds,
        help="State-events SSE reconnect delay in seconds",
    )
    parser.add_argument("--report-json", default=default_report_json, help="Optional JSON report path")

    # Trigger upsert options
    parser.add_argument(
        "--upsert-trigger",
        action="store_true",
        help="Create or update trigger as interval schedule before running scenario",
    )
    parser.add_argument("--timezone", default="UTC", help="Timezone for upserted schedule trigger")
    parser.add_argument("--start-node-id", default="", help="start_node_id for upserted trigger")
    parser.add_argument("--trigger-session-id", default="", help="Fixed session_id for upserted trigger")
    parser.add_argument(
        "--trigger-user-message",
        default="[Auto Trigger] delivery repro probe",
        help="input_payload.user_input for upserted trigger",
    )
    parser.add_argument("--retry-attempts", type=int, default=1, help="retry_attempts for upserted trigger")
    parser.add_argument("--retry-delay-seconds", type=float, default=2.0, help="retry_delay_seconds for upserted trigger")

    # Pass/Fail thresholds
    parser.add_argument("--max-drop-rate", type=float, default=default_max_drop_rate, help="Maximum allowed drop_rate")
    parser.add_argument(
        "--max-failed-deliveries",
        type=int,
        default=default_max_failed_deliveries,
        help="Maximum allowed failed deliveries",
    )
    parser.add_argument(
        "--max-pending-terminal",
        type=int,
        default=default_max_pending_terminal,
        help="Maximum allowed pending terminal sessions",
    )
    parser.add_argument(
        "--max-missing-fire-estimate",
        type=int,
        default=default_max_missing_fire_estimate,
        help="Maximum allowed missing fire estimate",
    )
    parser.add_argument("--min-terminal-runs", type=int, default=default_min_terminal_runs, help="Minimum required terminal runs")
    parser.add_argument(
        "--min-load-latency-samples",
        type=int,
        default=default_min_load_latency_samples,
        help="Minimum load stream success samples required when latency gate is enabled",
    )
    parser.add_argument(
        "--max-load-stream-terminal-p95-ms",
        type=float,
        default=default_max_load_stream_terminal_p95_ms,
        help="Maximum allowed terminal latency p95 in ms (0 disables absolute gate)",
    )
    parser.add_argument(
        "--max-load-stream-terminal-p99-ms",
        type=float,
        default=default_max_load_stream_terminal_p99_ms,
        help="Maximum allowed terminal latency p99 in ms (0 disables absolute gate)",
    )
    parser.add_argument(
        "--max-load-stream-first-event-p95-ms",
        type=float,
        default=default_max_load_stream_first_event_p95_ms,
        help="Maximum allowed first-event(TTFB) latency p95 in ms (0 disables absolute gate)",
    )
    parser.add_argument(
        "--baseline-report-json",
        default=default_baseline_report_json,
        help="Baseline report JSON path for no-regression latency gate",
    )
    parser.add_argument(
        "--max-load-stream-terminal-p95-regression-ratio",
        type=float,
        default=default_max_load_stream_terminal_p95_regression_ratio,
        help="Allowed terminal p95 regression ratio over baseline (1.0 = no regression)",
    )
    parser.add_argument(
        "--max-load-stream-terminal-p99-regression-ratio",
        type=float,
        default=default_max_load_stream_terminal_p99_regression_ratio,
        help="Allowed terminal p99 regression ratio over baseline (1.0 = no regression)",
    )
    parser.add_argument(
        "--max-load-stream-first-event-p95-regression-ratio",
        type=float,
        default=default_max_load_stream_first_event_p95_regression_ratio,
        help="Allowed first-event p95 regression ratio over baseline (1.0 = no regression)",
    )
    parser.add_argument(
        "--load-latency-regression-absolute-ms",
        type=float,
        default=default_load_latency_regression_absolute_ms,
        help="Absolute ms margin added to baseline regression gate",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable verbose observation logs")
    args = parser.parse_args(argv)

    if not args.token:
        parser.error("--token or KAIT_STAGING_TOKEN/KAIT_TOKEN environment variable is required.")
    if not args.schedule_ai_id:
        parser.error("--schedule-ai-id or KAIT_STAGING_SCHEDULE_AI_ID environment variable is required.")
    if not args.load_ai_id:
        parser.error("--load-ai-id or KAIT_STAGING_LOAD_AI_ID environment variable is required.")
    if not args.trigger_id:
        parser.error("--trigger-id or KAIT_STAGING_TRIGGER_ID environment variable is required.")
    if args.duration_minutes <= 0:
        parser.error("--duration-minutes must be > 0")
    if args.schedule_interval_seconds <= 0:
        parser.error("--schedule-interval-seconds must be > 0")
    if args.load_workers <= 0:
        parser.error("--load-workers must be > 0")
    if args.max_drop_rate < 0:
        parser.error("--max-drop-rate must be >= 0")
    if args.min_load_latency_samples <= 0:
        parser.error("--min-load-latency-samples must be > 0")
    if args.max_load_stream_terminal_p95_ms < 0:
        parser.error("--max-load-stream-terminal-p95-ms must be >= 0")
    if args.max_load_stream_terminal_p99_ms < 0:
        parser.error("--max-load-stream-terminal-p99-ms must be >= 0")
    if args.max_load_stream_first_event_p95_ms < 0:
        parser.error("--max-load-stream-first-event-p95-ms must be >= 0")
    if args.max_load_stream_terminal_p95_regression_ratio < 0:
        parser.error("--max-load-stream-terminal-p95-regression-ratio must be >= 0")
    if args.max_load_stream_terminal_p99_regression_ratio < 0:
        parser.error("--max-load-stream-terminal-p99-regression-ratio must be >= 0")
    if args.max_load_stream_first_event_p95_regression_ratio < 0:
        parser.error("--max-load-stream-first-event-p95-regression-ratio must be >= 0")
    if args.load_latency_regression_absolute_ms < 0:
        parser.error("--load-latency-regression-absolute-ms must be >= 0")
    return args


async def _async_main(args: argparse.Namespace) -> int:
    repro = TriggerDeliveryRepro(args)
    try:
        return await repro.run()
    finally:
        await repro.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    sys.exit(main())
