from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.context.sensor_events import (
    DEFAULT_SENSOR_FILTER_NAMES,
    JOURNAL_EVENT_TYPE_METABOLIC_PULSE,
    JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
)
from kait_os_main.core.runtime.service_ports import append_execution_journal_event_isolated
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger("kait_os_main.core.context.sensors")

WORKSPACE_SENSOR_INTERVAL_SEC = 0.25
TIME_SENSOR_INTERVAL_SEC = 60.0
CORPUS_SENSOR_INTERVAL_SEC = 2.0
DEFAULT_INTERNAL_PULSE_INTERVAL_SEC = 120.0
SENSOR_RUNTIME_IDLE_TTL_SEC = 3600.0


def _resolve_uuid(value: Any) -> UUID | None:
    normalized = coerce_optional_text(value)
    if not normalized:
        return None
    try:
        return UUID(normalized)
    except Exception:
        return None


@dataclass(slots=True)
class _ExecutionObservationState:
    execution_id: str
    loop: asyncio.AbstractEventLoop | None = None
    processor_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    workspace_config: dict[str, Any] | None = None
    corpus_enabled: bool = False
    internal_pulse_interval_sec: float = DEFAULT_INTERNAL_PULSE_INTERVAL_SEC
    last_touched_at: float = field(default_factory=time.monotonic)
    last_signatures: dict[str, str] = field(default_factory=dict)
    tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)


class ContextSensorRuntime:
    """Execution-scoped background observers for high-frequency context filters."""

    def __init__(self) -> None:
        self._states: dict[str, _ExecutionObservationState] = {}
        self._lock = threading.RLock()

    async def ensure_execution_observation_mode(
        self,
        *,
        processor: Any,
        filter_order: list[str],
        pipeline_state: dict[str, Any],
        session_id: UUID | str | None,
        ai_instance_id: UUID | str | None,
        user_id: UUID | str | None,
    ) -> None:
        execution_id = coerce_optional_text(
            pipeline_state.get("execution_id") if isinstance(pipeline_state, dict) else None
        )
        if not execution_id:
            return
        current_loop = asyncio.get_running_loop()

        filter_names = {str(name or "").strip().lower() for name in filter_order if str(name or "").strip()}
        processor_config = getattr(processor, "config", None)
        if not isinstance(processor_config, dict):
            processor_config = {}

        workspace_config = self._resolve_workspace_config(processor_config, enabled="workspace" in filter_names)
        corpus_enabled = self._resolve_corpus_enabled(processor_config, enabled="corpus" in filter_names)
        time_enabled = self._resolve_user_prompt_time_enabled(processor_config, enabled="user_prompt" in filter_names)
        pulse_interval = self._resolve_internal_pulse_interval(processor_config, pipeline_state)
        processor_id = coerce_optional_text(getattr(processor, "processor_id", None))

        stale_state: _ExecutionObservationState | None = None
        with self._lock:
            state = self._states.get(execution_id)
            if state is not None and state.loop is not None and state.loop is not current_loop:
                stale_state = self._states.pop(execution_id, None)
                state = None
        if stale_state is not None:
            await self._stop_state(stale_state)

        with self._lock:
            state = self._states.get(execution_id)
            if state is None:
                state = _ExecutionObservationState(
                    execution_id=execution_id,
                    loop=current_loop,
                )
                self._states[execution_id] = state

            state.last_touched_at = time.monotonic()
            state.loop = current_loop
            state.processor_id = processor_id
            state.session_id = coerce_optional_text(session_id)
            state.ai_instance_id = coerce_optional_text(ai_instance_id)
            state.user_id = coerce_optional_text(user_id)
            state.workspace_config = workspace_config
            state.corpus_enabled = corpus_enabled
            state.internal_pulse_interval_sec = pulse_interval

            self._sync_task(state, name="workspace", enabled=workspace_config is not None, runner=self._run_workspace_sensor)
            self._sync_task(state, name="time", enabled=time_enabled, runner=self._run_time_sensor)
            self._sync_task(state, name="corpus", enabled=corpus_enabled, runner=self._run_corpus_sensor)
            self._sync_task(state, name="pulse", enabled=True, runner=self._run_metabolic_pulse_sensor)

    async def shutdown(self, execution_id: str | None = None) -> None:
        with self._lock:
            if execution_id is None:
                targets = list(self._states.values())
                self._states.clear()
            else:
                state = self._states.pop(str(execution_id), None)
                targets = [state] if state is not None else []

        for state in targets:
            await self._stop_state(state)

    def _sync_task(
        self,
        state: _ExecutionObservationState,
        *,
        name: str,
        enabled: bool,
        runner,
    ) -> None:
        existing = state.tasks.get(name)
        if enabled:
            if existing is None or existing.done() or existing.get_loop() is not state.loop:
                state.tasks[name] = asyncio.create_task(runner(state.execution_id), name=f"context_sensor_{name}_{state.execution_id}")
            return
        if existing is not None:
            existing.cancel()
            state.tasks.pop(name, None)

    async def _stop_state(self, state: _ExecutionObservationState | None) -> None:
        if state is None:
            return
        state.stop_event.set()
        tasks = list(state.tasks.values())
        state.tasks.clear()
        current_loop: asyncio.AbstractEventLoop | None = None
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        current_task = asyncio.current_task()
        for task in tasks:
            if task is current_task:
                continue
            task.cancel()
        for task in tasks:
            if task is current_task:
                continue
            task_loop = task.get_loop()
            if task_loop.is_closed() or (current_loop is not None and task_loop is not current_loop):
                continue
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _maybe_expire_state(self, execution_id: str) -> _ExecutionObservationState | None:
        with self._lock:
            state = self._states.get(execution_id)
            if state is None:
                return None
            if state.stop_event.is_set():
                self._states.pop(execution_id, None)
                return None
            if time.monotonic() - state.last_touched_at <= SENSOR_RUNTIME_IDLE_TTL_SEC:
                return state
            self._states.pop(execution_id, None)

        await self._stop_state(state)
        return None

    @staticmethod
    async def _wait_for_stop(stop_event: asyncio.Event, timeout_s: float) -> bool:
        if timeout_s <= 0:
            return stop_event.is_set()
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=timeout_s)
            return True
        except asyncio.TimeoutError:
            return False

    @staticmethod
    def _resolve_workspace_config(processor_config: dict[str, Any], *, enabled: bool) -> dict[str, Any] | None:
        if not enabled:
            return None
        try:
            from kait_os_main.core.context.filters.system_prompt_parts.base.workspace_filter.workspace_filter import (
                WorkspaceFilter,
            )

            filter_instance = WorkspaceFilter(None)
            workspace_cfg = filter_instance._resolve_workspace_config(processor_config.get("workspace_filter"))
        except Exception as exc:
            logger.debug("[ContextSensor] Workspace config resolution skipped: %s", exc)
            return None

        if not workspace_cfg.get("enabled"):
            return None
        root_path = str(workspace_cfg.get("root_path") or "").strip()
        if not root_path:
            return None
        workspace_cfg["root_path"] = root_path
        return workspace_cfg

    @staticmethod
    def _resolve_corpus_enabled(processor_config: dict[str, Any], *, enabled: bool) -> bool:
        if not enabled:
            return False
        corpus_cfg = processor_config.get("corpus_filter")
        if not isinstance(corpus_cfg, dict):
            return True
        enabled_value = corpus_cfg.get("enabled")
        if isinstance(enabled_value, bool):
            return enabled_value
        return True

    @staticmethod
    def _resolve_user_prompt_time_enabled(processor_config: dict[str, Any], *, enabled: bool) -> bool:
        if not enabled:
            return False
        user_prompt_cfg = processor_config.get("user_prompt_filter")
        if not isinstance(user_prompt_cfg, dict):
            return True
        enabled_value = user_prompt_cfg.get("time_block_enabled")
        if isinstance(enabled_value, bool):
            return enabled_value
        return True

    @staticmethod
    def _resolve_internal_pulse_interval(processor_config: dict[str, Any], pipeline_state: dict[str, Any]) -> float:
        raw_value = None
        if isinstance(pipeline_state, dict):
            raw_value = pipeline_state.get("internal_pulse_interval")
            if raw_value is None:
                raw_value = pipeline_state.get("_internal_pulse_interval_sec")
        if raw_value is None and isinstance(processor_config, dict):
            raw_value = processor_config.get("internal_pulse_interval")
        try:
            resolved = float(raw_value)
        except (TypeError, ValueError):
            resolved = DEFAULT_INTERNAL_PULSE_INTERVAL_SEC
        return max(resolved, 0.01)

    async def _run_workspace_sensor(self, execution_id: str) -> None:
        while True:
            state = await self._maybe_expire_state(execution_id)
            if state is None:
                return

            signature, summary = self._compute_workspace_signature(state.workspace_config)
            if signature and signature != state.last_signatures.get("workspace"):
                is_initial = "workspace" not in state.last_signatures
                state.last_signatures["workspace"] = signature
                if not is_initial:
                    await self._append_sensor_event(
                        state=state,
                        event_type=JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
                        sensor_type="workspace",
                        filter_names=("workspace",),
                        signature=signature,
                        summary=summary,
                    )

            if await self._wait_for_stop(state.stop_event, WORKSPACE_SENSOR_INTERVAL_SEC):
                return

    async def _run_time_sensor(self, execution_id: str) -> None:
        while True:
            state = await self._maybe_expire_state(execution_id)
            if state is None:
                return

            bucket = int(time.time() // TIME_SENSOR_INTERVAL_SEC)
            signature = f"time:{bucket}"
            if signature != state.last_signatures.get("time"):
                is_initial = "time" not in state.last_signatures
                state.last_signatures["time"] = signature
                if not is_initial:
                    await self._append_sensor_event(
                        state=state,
                        event_type=JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
                        sensor_type="time",
                        filter_names=("user_prompt",),
                        signature=signature,
                        summary={"bucket": bucket},
                    )

            if await self._wait_for_stop(state.stop_event, max(TIME_SENSOR_INTERVAL_SEC / 4.0, 0.1)):
                return

    async def _run_corpus_sensor(self, execution_id: str) -> None:
        while True:
            state = await self._maybe_expire_state(execution_id)
            if state is None:
                return

            signature = await self._load_corpus_signature(state)
            if signature and signature != state.last_signatures.get("corpus"):
                is_initial = "corpus" not in state.last_signatures
                state.last_signatures["corpus"] = signature
                if not is_initial:
                    await self._append_sensor_event(
                        state=state,
                        event_type=JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
                        sensor_type="corpus",
                        filter_names=("corpus",),
                        signature=signature,
                        summary=None,
                    )

            if await self._wait_for_stop(state.stop_event, CORPUS_SENSOR_INTERVAL_SEC):
                return

    async def _run_metabolic_pulse_sensor(self, execution_id: str) -> None:
        while True:
            state = await self._maybe_expire_state(execution_id)
            if state is None:
                return

            if await self._wait_for_stop(state.stop_event, state.internal_pulse_interval_sec):
                return

            state = await self._maybe_expire_state(execution_id)
            if state is None:
                return

            pulse_bucket = int(time.time() // state.internal_pulse_interval_sec)
            await self._append_sensor_event(
                state=state,
                event_type=JOURNAL_EVENT_TYPE_METABOLIC_PULSE,
                sensor_type="internal_pulse",
                filter_names=DEFAULT_SENSOR_FILTER_NAMES,
                signature=f"pulse:{pulse_bucket}",
                summary={"bucket": pulse_bucket},
            )

    def _compute_workspace_signature(self, workspace_config: dict[str, Any] | None) -> tuple[str | None, dict[str, Any] | None]:
        if not isinstance(workspace_config, dict):
            return None, None

        try:
            from kait_os_main.core.context.filters.system_prompt_parts.base.workspace_filter.workspace_filter import (
                WorkspaceFilter,
            )

            root_path, entries, status = WorkspaceFilter(None).resolve_sensor_dependency_entries(
                workspace_config
            )
        except Exception as exc:
            logger.debug("[ContextSensor] Workspace dependency resolution skipped: %s", exc)
            return None, None

        if root_path is None or not entries:
            return None, None
        digest = hashlib.sha256(
            safe_json_dumps(
                {"root_path": str(root_path), "entries": entries, "status": status},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        return digest, {
            "root_path": str(root_path),
            "sample_size": len(entries),
            "dependency_status": status,
        }

    @staticmethod
    def _add_workspace_file(
        target: list[Path],
        seen: set[str],
        file_path: Path,
        root_path: Path,
        file_extensions: set[str],
    ) -> None:
        suffix = file_path.suffix.strip().lower()
        if file_extensions and suffix not in file_extensions:
            return
        try:
            rel_key = str(file_path.relative_to(root_path)).lower()
        except ValueError:
            rel_key = str(file_path).lower()
        if rel_key in seen:
            return
        seen.add(rel_key)
        target.append(file_path)

    @staticmethod
    def _iter_workspace_files(
        *,
        candidate_root: Path,
        root_path: Path,
        file_extensions: set[str],
        exclude_patterns: set[str],
        max_files: int,
        max_depth: int,
    ):
        stack: list[tuple[Path, int]] = [(candidate_root, 0)]
        yielded = 0
        while stack and yielded < max_files:
            current, depth = stack.pop()
            try:
                children = sorted(current.iterdir(), key=lambda item: item.name.lower(), reverse=True)
            except OSError:
                continue

            for child in children:
                name = child.name.strip().lower()
                if name in exclude_patterns:
                    continue
                try:
                    is_dir = child.is_dir()
                except OSError:
                    continue
                if is_dir:
                    if depth + 1 < max_depth:
                        stack.append((child, depth + 1))
                    continue
                if file_extensions and child.suffix.strip().lower() not in file_extensions:
                    continue
                try:
                    is_file = child.is_file()
                except OSError:
                    continue
                if not is_file:
                    continue
                try:
                    child.relative_to(root_path)
                except ValueError:
                    continue
                yielded += 1
                yield child
                if yielded >= max_files:
                    return

    async def _load_corpus_signature(self, state: _ExecutionObservationState) -> str | None:
        processor_id = _resolve_uuid(state.processor_id)
        user_id = _resolve_uuid(state.user_id)
        if processor_id is None or user_id is None:
            return None

        try:
            from kait_os_main.crud.corpus import crud_corpus
            from kait_os_main.db_models.database import AsyncSessionLocal

            async with AsyncSessionLocal(purpose="context_sensor.corpus_signature") as db:
                imprints = await crud_corpus.list_imprint_observation_rows(
                    db=db, processor_id=processor_id, user_id=user_id
                )
        except Exception as exc:
            logger.debug("[ContextSensor] Corpus observation skipped: %s", exc)
            return None

        payload: list[tuple[str, Any, Any, Any, Any]] = []
        for imprint in imprints or []:
            payload.append(
                (
                    str(getattr(imprint, "imprint_id", "") or ""),
                    bool(getattr(imprint, "is_on", False)),
                    str(getattr(imprint, "context_projection", "content" if bool(getattr(imprint, "is_on", False)) else "index") or ("content" if bool(getattr(imprint, "is_on", False)) else "index")),
                    bool(getattr(imprint, "embed_enabled", False)),
                    str(getattr(imprint, "embedding_status", "") or ""),
                    str(getattr(imprint, "updated_at", "") or getattr(imprint, "modified_at", "") or ""),
                )
            )

        return hashlib.sha256(safe_json_dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    async def _append_sensor_event(
        self,
        *,
        state: _ExecutionObservationState,
        event_type: str,
        sensor_type: str,
        filter_names: tuple[str, ...],
        signature: str,
        summary: dict[str, Any] | None,
    ) -> None:
        payload = {
            "sensor_type": sensor_type,
            "filter_names": list(filter_names),
            "filter_name": filter_names[0] if filter_names else sensor_type,
            "processor_id": state.processor_id,
            "observation_signature": signature,
            "observed_at": datetime.now(UTC).isoformat(),
        }
        if summary:
            payload["summary"] = summary

        try:
            row = await append_execution_journal_event_isolated(
                execution_id=state.execution_id,
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                source=f"context_sensor:{sensor_type}",
                event_type=event_type,
                idempotency_key=f"context_sensor:{sensor_type}:{signature}",
                data=payload,
            )
            if row is None:
                # The journal owner re-checks ExecutionState under the same
                # transaction lock as the append. A non-RUNNING result seals
                # this execution and stops every generic context sensor.
                await self.shutdown(state.execution_id)
        except Exception as exc:
            logger.debug("[ContextSensor] Failed to append %s journal event: %s", event_type, exc)
