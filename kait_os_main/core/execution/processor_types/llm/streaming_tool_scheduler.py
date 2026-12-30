from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


def _capture_tool_execution_context_snapshot() -> dict[str, Any]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    context = get_tool_execution_context()
    if not isinstance(context, dict):
        return {}
    snapshot = dict(context)
    for key in (
        "filter_params",
        "processor_config",
        "request_metadata",
        "skill_manifest_conflicts",
        "skill_manifest_snapshot",
        "skill_manifest_snapshot_fingerprint",
    ):
        if key in snapshot:
            snapshot[key] = copy.deepcopy(snapshot[key])
    return snapshot


def _payload_item_count(value: Any) -> int:
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return len(value)
    return 0


def _normalize_runtime_identifier(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _resolve_streaming_tool_call_id(tool_call: Any) -> str:
    """Resolve a tool call id across provider shapes (OpenAI id / Anthropic tool_use_id)."""
    if not isinstance(tool_call, dict):
        return ""
    return str(
        tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id") or ""
    ).strip()


@dataclass(frozen=True, slots=True)
class StreamingToolExecutionKey:
    session_id: str | None
    execution_id: str | None
    recursion_id: str | None
    step: int
    iteration: int

    @classmethod
    def from_runtime(
        cls,
        *,
        session_id: Any,
        execution_id: Any,
        recursion_id: Any,
        step: Any,
        iteration: Any,
    ) -> "StreamingToolExecutionKey":
        return cls(
            session_id=_normalize_runtime_identifier(session_id),
            execution_id=_normalize_runtime_identifier(execution_id),
            recursion_id=_normalize_runtime_identifier(recursion_id),
            step=int(step or 0),
            iteration=int(iteration or 0),
        )


class StreamingToolExecutionRuntime:
    """Own eager streaming-tool execution for exactly one turn/runtime key."""

    def __init__(
        self,
        *,
        key: StreamingToolExecutionKey,
        tool_handler: Any,
        processor: Any,
        processor_config: dict[str, Any],
        step: int,
        iteration: int,
        streaming_enabled: bool,
        recursion_id: str | None,
    ) -> None:
        self.key = key
        self.tool_handler = tool_handler
        self.processor = processor
        self.processor_config = processor_config
        self.step = step
        self.iteration = iteration
        self.streaming_enabled = streaming_enabled
        self.recursion_id = recursion_id
        self._seen_tool_ids: set[str] = set()
        self._observed_tasks: dict[str, "_ObservedStreamingToolTask"] = {}
        self._task_sequence: list["_ObservedStreamingToolTask"] = []
        self._queue_guard = asyncio.Lock()
        self.tool_context_snapshot = _capture_tool_execution_context_snapshot()
        logger.debug(
            (
                "[StreamingToolExecutionRuntime] Captured tool context snapshot: "
                "key=%s skill_manifest_snapshot_size=%s skill_manifest_conflict_count=%s"
            ),
            self.key,
            _payload_item_count(self.tool_context_snapshot.get("skill_manifest_snapshot")),
            _payload_item_count(self.tool_context_snapshot.get("skill_manifest_conflicts")),
        )

    def _resolve_tool_concurrency_safe(self, tool_call: dict[str, Any]) -> bool:
        resolver = getattr(self.tool_handler, "resolve_streaming_tool_concurrency_safe", None)
        if not callable(resolver):
            return False
        try:
            resolved = resolver(
                tool_call=tool_call,
                processor=self.processor,
                processor_config=self.processor_config,
                step=self.step,
                iteration=self.iteration,
                recursion_id=self.recursion_id,
            )
        except Exception:
            logger.exception(
                "[StreamingToolExecutionRuntime] Failed to resolve streaming tool concurrency safety for key=%s",
                self.key,
            )
            return False
        return bool(resolved) if resolved is not None else False

    def _should_prestart_tool_call(self, tool_call: dict[str, Any]) -> bool:
        plan = getattr(self.processor, "tool_fold_plan", None)
        # Fresh folded authority can veto the entire finalized batch, including
        # ordinary siblings observed before the folded call arrives.
        if getattr(plan, "authorities", None):
            return False

        resolver = getattr(self.tool_handler, "should_prestart_streaming_tool_call", None)
        if callable(resolver):
            try:
                resolved = resolver(
                    tool_call=tool_call,
                    processor=self.processor,
                    processor_config=self.processor_config,
                    step=self.step,
                    iteration=self.iteration,
                    recursion_id=self.recursion_id,
                )
            except Exception:
                logger.exception(
                    "[StreamingToolExecutionRuntime] Streaming prestart admission failed closed for key=%s",
                    self.key,
                )
                return False
            if resolved is not None:
                return bool(resolved)

        return True

    def _resolve_max_parallel_batch_size(self) -> int:
        resolver = getattr(self.tool_handler, "get_max_parallel_tool_batch_size", None)
        if not callable(resolver):
            return 1
        try:
            resolved = int(resolver())
        except Exception:
            logger.exception(
                "[StreamingToolExecutionRuntime] Failed to resolve streaming tool batch size for key=%s",
                self.key,
            )
            return 1
        return resolved if resolved > 0 else 1

    def _schedule_queue_processing(self) -> None:
        try:
            asyncio.create_task(self._process_queue())
        except RuntimeError:
            logger.debug(
                "[StreamingToolExecutionRuntime] Event loop closed while scheduling queue processing for key=%s",
                self.key,
            )

    def _can_execute_task(self, *, concurrency_safe: bool) -> bool:
        executing = [task for task in self._task_sequence if task.status in {"starting", "executing"}]
        if not executing:
            return True
        if not concurrency_safe:
            return False
        if not all(task.concurrency_safe for task in executing):
            return False
        return len(executing) < self._resolve_max_parallel_batch_size()

    async def _process_queue(self) -> None:
        async with self._queue_guard:
            for observed in self._task_sequence:
                if observed.status != "queued":
                    continue
                if self._can_execute_task(concurrency_safe=observed.concurrency_safe):
                    observed.start_execution()
                    continue
                if not observed.concurrency_safe:
                    break

    async def _run_observed_tool(self, observed: "_ObservedStreamingToolTask") -> list[dict[str, Any]]:
        from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context

        previous_tool_context = get_tool_execution_context()
        restored_context = dict(self.tool_context_snapshot)
        if isinstance(previous_tool_context, dict):
            for key, value in previous_tool_context.items():
                restored_context.setdefault(key, value)
        logger.debug(
            (
                "[StreamingToolExecutionRuntime] Restored captured tool context: "
                "tool=%s tool_id=%s key=%s skill_manifest_snapshot_size=%s "
                "skill_manifest_conflict_count=%s previous_context_had_snapshot=%s"
            ),
            observed.tool_name,
            observed.tool_id,
            self.key,
            _payload_item_count(restored_context.get("skill_manifest_snapshot")),
            _payload_item_count(restored_context.get("skill_manifest_conflicts")),
            isinstance(previous_tool_context, dict) and "skill_manifest_snapshot" in previous_tool_context,
        )
        set_tool_execution_context(restored_context)
        try:
            await observed.wait_until_started()
            return await self.tool_handler.execute_tool_calls(
                [copy.deepcopy(observed.tool_call)],
                self.processor,
                self.processor_config,
                self.step,
                self.iteration,
                self.streaming_enabled,
                recursion_id=self.recursion_id,
            )
        except asyncio.CancelledError:
            observed.status = "cancelled"
            raise
        finally:
            set_tool_execution_context(previous_tool_context if isinstance(previous_tool_context, dict) else {})
            if observed.status not in {"cancelled", "completed"}:
                observed.status = "completed"
            self._schedule_queue_processing()

    def observe_tool_call(self, tool_call: dict[str, Any]) -> None:
        tool_id = _resolve_streaming_tool_call_id(tool_call)
        tool_name = str(tool_call.get("name") or "").strip()
        if not tool_id or not tool_name or tool_id in self._seen_tool_ids:
            return

        if not self._should_prestart_tool_call(tool_call):
            # Mark the finalized provider call id as observed so duplicate partial
            # chunks cannot repeatedly trigger admission/activation work. The call
            # itself remains unscheduled and is handled only after finalization.
            self._seen_tool_ids.add(tool_id)
            logger.debug(
                "[StreamingToolExecutionRuntime] Excluded tool from eager prestart: %s (%s) key=%s",
                tool_name,
                tool_id,
                self.key,
            )
            return

        observed = _ObservedStreamingToolTask(
            tool_id=tool_id,
            tool_name=tool_name,
            tool_call=copy.deepcopy(tool_call),
            concurrency_safe=self._resolve_tool_concurrency_safe(tool_call),
        )
        observed.task = asyncio.create_task(self._run_observed_tool(observed))
        self._seen_tool_ids.add(tool_id)
        self._observed_tasks[tool_id] = observed
        self._task_sequence.append(observed)
        self._schedule_queue_processing()
        logger.info(
            "[StreamingToolExecutionRuntime] Scheduled streaming tool execution: %s (%s) key=%s concurrency_safe=%s",
            tool_name,
            tool_id,
            self.key,
            observed.concurrency_safe,
        )

    def consume_prestarted_tasks(self, tool_calls: list[dict[str, Any]] | None) -> dict[str, asyncio.Task[Any]]:
        if not tool_calls:
            return {}

        consumed: dict[str, asyncio.Task[Any]] = {}
        for tool_call in tool_calls:
            tool_call_id = _resolve_streaming_tool_call_id(tool_call)
            if not tool_call_id:
                continue
            observed = self._observed_tasks.pop(tool_call_id, None)
            if observed is not None:
                consumed[tool_call_id] = observed.task
        return consumed

    async def finalize(self, tool_calls: list[dict[str, Any]] | None) -> None:
        claimed_ids = {
            _resolve_streaming_tool_call_id(tool_call)
            for tool_call in (tool_calls or [])
            if isinstance(tool_call, dict)
        }
        claimed_ids.discard("")
        unclaimed_ids = [tool_id for tool_id in self._observed_tasks if tool_id not in claimed_ids]
        if not unclaimed_ids:
            await self._process_queue()
            return

        logger.warning(
            "[StreamingToolExecutionRuntime] Discarding unclaimed prestarted tool tasks for key=%s ids=%s",
            self.key,
            unclaimed_ids,
        )
        await self._cancel_ids(unclaimed_ids)
        await self._process_queue()

    async def cancel_pending(self) -> None:
        await self._cancel_ids(list(self._observed_tasks.keys()))

    async def _cancel_ids(self, tool_ids: list[str]) -> None:
        pending: list[asyncio.Task[Any]] = []
        for tool_id in tool_ids:
            observed = self._observed_tasks.pop(tool_id, None)
            if observed is None:
                continue
            observed.cancel()
            if observed.task is not None and not observed.task.done():
                pending.append(observed.task)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def has_started_side_effect(self) -> bool:
        """Return whether any eager tool task reached starting/executing/completed state."""
        return any(
            observed.status in {"starting", "executing", "completed"}
            for observed in self._task_sequence
        )

    def is_exhausted(self) -> bool:
        return not self._observed_tasks


@dataclass(slots=True)
class _ObservedStreamingToolTask:
    tool_id: str
    tool_name: str
    tool_call: dict[str, Any]
    concurrency_safe: bool
    task: asyncio.Task[Any] | None = None
    status: str = "queued"
    _start_event: asyncio.Event = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._start_event = asyncio.Event()

    async def wait_until_started(self) -> None:
        await self._start_event.wait()
        self.status = "executing"

    def start_execution(self) -> None:
        if self.status != "queued":
            return
        self.status = "starting"
        self._start_event.set()

    def cancel(self) -> None:
        self.status = "cancelled"
        if self.task is not None:
            self.task.cancel()


class StreamingToolExecutionRuntimeStore:
    """Store eager streaming-tool runtimes by turn key to avoid cross-turn leakage."""

    def __init__(self) -> None:
        self._runtimes: dict[StreamingToolExecutionKey, StreamingToolExecutionRuntime] = {}

    def start(self, runtime: StreamingToolExecutionRuntime) -> StreamingToolExecutionRuntime:
        self._runtimes[runtime.key] = runtime
        return runtime

    def consume_prestarted_tasks(
        self,
        key: StreamingToolExecutionKey,
        tool_calls: list[dict[str, Any]] | None,
    ) -> dict[str, asyncio.Task[Any]]:
        runtime = self._runtimes.get(key)
        if runtime is None:
            return {}
        consumed = runtime.consume_prestarted_tasks(tool_calls)
        if runtime.is_exhausted():
            self._runtimes.pop(key, None)
        return consumed

    async def finalize_runtime(
        self,
        runtime: StreamingToolExecutionRuntime | None,
        tool_calls: list[dict[str, Any]] | None,
    ) -> None:
        if runtime is None:
            return
        stored = self._runtimes.get(runtime.key)
        if stored is None:
            return
        await stored.finalize(tool_calls)
        if stored.is_exhausted():
            self._runtimes.pop(runtime.key, None)

    async def cancel_runtime(self, runtime: StreamingToolExecutionRuntime | None) -> None:
        if runtime is None:
            return
        stored = self._runtimes.pop(runtime.key, None)
        if stored is None:
            return
        await stored.cancel_pending()


__all__ = [
    "StreamingToolExecutionKey",
    "StreamingToolExecutionRuntime",
    "StreamingToolExecutionRuntimeStore",
]
