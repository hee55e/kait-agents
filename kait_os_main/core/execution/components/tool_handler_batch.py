from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.observability import record_latency_probe, resolve_latency_threshold_ms
from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_RESULT, compact_tool_event_data
from kait_os_main.tools.allowed_tools import resolve_effective_allowed_tool_names
from kait_os_main.utils.logger import summarize_tool_args

from .tool_handler_batch_execution import ToolHandlerBatchExecutionMixin

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ValidatedToolTask:
    tool_call: dict[str, Any]
    tool_id: str
    tool_name: str
    lookup_name: str
    tool_args: dict[str, Any]
    manual: dict[str, Any] | None
    concurrency_safe: bool


class ToolHandlerBatchMixin(ToolHandlerBatchExecutionMixin):
    """도구 배치 실행 책임."""

    @staticmethod
    def _is_kimi_web_search_arguments_echo(tool_call: Any) -> bool:
        if not isinstance(tool_call, dict) or tool_call.get("name") != "$web_search":
            return False
        marker = tool_call.get("provider_builtin")
        return (
            isinstance(marker, dict)
            and marker.get("provider") == "kimi"
            and marker.get("type") == "builtin_function"
            and marker.get("name") == "$web_search"
            and marker.get("result_mode") == "arguments_echo"
        )

    def _build_provider_builtin_echo_event(
        self,
        *,
        tool_call: dict[str, Any],
        processor,
        processor_id: str | None,
        step: int,
        iteration: int,
        recursion_id: str | None,
    ) -> dict[str, Any] | None:
        if not self._is_kimi_web_search_arguments_echo(tool_call):
            return None

        display_name = "$web_search"
        tool_id = self._resolve_tool_id(
            tool_call=tool_call,
            display_name=display_name,
            iteration=iteration,
        )
        tool_args, invalid_tool_arguments = self._parse_tool_args_with_error(tool_call.get("args", {}))
        if invalid_tool_arguments:
            return self._build_invalid_tool_arguments_event(
                step=step,
                processor_name=str(getattr(processor, "name", None) or "unknown"),
                processor_id=processor_id,
                display_name=display_name,
                tool_id=tool_id,
                invalid_tool_arguments=invalid_tool_arguments,
                recursion_id=recursion_id,
            )

        event_data: dict[str, Any] = {
            "step": step,
            "processor_name": str(getattr(processor, "name", None) or "unknown"),
            "processor_id": processor_id,
            "tool_name": display_name,
            "tool_call_id": tool_id,
            "tool_args": tool_args,
            "result": tool_args,
            "is_error": False,
            "success": True,
            "status": "completed",
        }
        if recursion_id:
            event_data["recursion_id"] = recursion_id
        return {"event": TOOL_EVENT_RESULT, "data": compact_tool_event_data(event_data)}

    @staticmethod
    def _extract_invalid_tool_arguments(tool_call: dict[str, Any]) -> dict[str, Any] | None:
        candidate = tool_call.get("invalid_tool_arguments")
        return dict(candidate) if isinstance(candidate, dict) and candidate else None

    @staticmethod
    def _build_invalid_tool_arguments_result(*, raw_payload: dict[str, Any]) -> dict[str, Any]:
        wrapped = raw_payload.get("wrapped")
        if isinstance(wrapped, dict) and wrapped:
            return dict(wrapped)

        raw_value = raw_payload.get("raw")
        if isinstance(raw_value, str):
            return {"INVALID_JSON": raw_value}
        return {"INVALID_JSON": ""}

    def _build_unintercepted_tool_fold_event(
        self,
        *,
        step: int,
        processor_name: str,
        processor_id: str | None,
        display_name: str,
        tool_id: str,
        recursion_id: str | None,
    ) -> dict[str, Any]:
        error = "Folded tool envelopes must be handled by the finalized-call interceptor before execution."
        event_data: dict[str, Any] = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "tool_name": display_name,
            "tool_call_id": tool_id,
            "tool_args": {},
            "is_error": True,
            "success": False,
            "status": "error",
            "error": error,
            "error_code": "tool_fold_interceptor_required",
            "message": error,
            "result": {"success": False, "error_code": "tool_fold_interceptor_required"},
        }
        if recursion_id:
            event_data["recursion_id"] = recursion_id
        logger.error("[ToolHandler] Rejected unintercepted Tool Fold envelope: tool=%s id=%s", display_name, tool_id)
        return {"event": TOOL_EVENT_RESULT, "data": compact_tool_event_data(event_data)}

    def _build_invalid_tool_arguments_event(
        self,
        *,
        step: int,
        processor_name: str,
        processor_id: str | None,
        display_name: str,
        tool_id: str,
        invalid_tool_arguments: dict[str, Any],
        recursion_id: str | None,
    ) -> dict[str, Any]:
        reason = str(invalid_tool_arguments.get("reason") or "invalid_json").strip() or "invalid_json"
        error = str(
            invalid_tool_arguments.get("error")
            or "Tool arguments were incomplete or malformed during fine-grained streaming."
        ).strip()
        event_data: dict[str, Any] = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "tool_name": display_name,
            "tool_call_id": tool_id,
            "tool_args": {},
            "invalid_tool_arguments": invalid_tool_arguments,
            "is_error": True,
            "success": False,
            "status": "error",
            "error": error,
            "error_code": "invalid_tool_arguments",
            "message": error,
            "result": self._build_invalid_tool_arguments_result(raw_payload=invalid_tool_arguments),
        }
        if recursion_id:
            event_data["recursion_id"] = recursion_id
        logger.warning(
            "[ToolHandler] Skipping tool '%s' due to malformed streamed arguments (%s)",
            display_name,
            reason,
        )
        return {"event": TOOL_EVENT_RESULT, "data": compact_tool_event_data(event_data)}

    async def execute_tool_calls(
        self,
        tool_calls: list[dict],
        processor,
        processor_config: dict,
        step: int,
        iteration: int,
        streaming_enabled: bool = True,
        recursion_id: str | None = None,
        skip_hitl: bool = False,
        prestarted_tasks: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        import time

        if not tool_calls:
            return []

        from kait_os_main.tools.tool_context import set_current_processor

        set_current_processor(processor)
        processor_user_id = getattr(processor, "user_id", None)
        if processor_user_id is not None:
            self.tool_executor.update_context(user_id=str(processor_user_id))
        events: list[dict[str, Any]] = []
        batch_started_at = time.perf_counter()
        batch_id = f"batch_{iteration}_{int(time.time() * 1000)}"
        self._log_batch_started(batch_id=batch_id, tool_calls=tool_calls)

        valid_tasks = self._collect_valid_tool_tasks(
            tool_calls=tool_calls,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            recursion_id=recursion_id,
            events=events,
        )
        if not valid_tasks:
            return events

        try:
            await self.tool_executor.prefetch_user_env()
        except Exception as exc:
            logger.debug("[ToolHandler] Failed to prefetch user env: %s", exc)

        db_lock, user_id = self._get_execution_lock_and_user()
        tool_results: list[Any] = []
        for task_batch in self._partition_valid_tool_tasks(valid_tasks):
            tool_results.extend(
                await self._execute_task_batch(
                    task_batch=task_batch,
                    prestarted_tasks=prestarted_tasks,
                    processor=processor,
                    step=step,
                    recursion_id=recursion_id,
                    skip_hitl=skip_hitl,
                    batch_id=batch_id,
                    db_lock=db_lock,
                    user_id=user_id,
                )
            )

        batch_success = self._append_batch_results(events, tool_results)
        self._log_batch_completed(
            batch_id=batch_id,
            batch_success=batch_success,
            result_count=len(tool_results),
            valid_task_count=len(valid_tasks),
            duration_ms=max(0, int((time.perf_counter() - batch_started_at) * 1000)),
        )
        return events

    async def _execute_task_batch(
        self,
        *,
        task_batch: list[ValidatedToolTask],
        prestarted_tasks: dict[str, Any] | None,
        processor,
        step: int,
        recursion_id: str | None,
        skip_hitl: bool,
        batch_id: str,
        db_lock,
        user_id: str | None,
    ) -> list[Any]:
        import asyncio

        if not task_batch:
            return []

        if len(task_batch) == 1 or not task_batch[0].concurrency_safe:
            results: list[Any] = []
            for task in task_batch:
                results.append(
                    await self._await_validated_tool_task(
                        task=task,
                        prestarted_tasks=prestarted_tasks,
                        processor=processor,
                        step=step,
                        recursion_id=recursion_id,
                        skip_hitl=skip_hitl,
                        batch_id=batch_id,
                        db_lock=db_lock,
                        user_id=user_id,
                    )
                )
            return results

        max_parallel = self.get_max_parallel_tool_batch_size()
        results: list[Any] = []
        for index in range(0, len(task_batch), max_parallel):
            batch_slice = task_batch[index : index + max_parallel]
            results.extend(
                await asyncio.gather(
                    *[
                        self._await_validated_tool_task(
                            task=task,
                            prestarted_tasks=prestarted_tasks,
                            processor=processor,
                            step=step,
                            recursion_id=recursion_id,
                            skip_hitl=skip_hitl,
                            batch_id=batch_id,
                            db_lock=db_lock,
                            user_id=user_id,
                        )
                        for task in batch_slice
                    ],
                    return_exceptions=False,
                )
            )
        return results

    async def _await_validated_tool_task(
        self,
        *,
        task: ValidatedToolTask,
        prestarted_tasks: dict[str, Any] | None,
        processor,
        step: int,
        recursion_id: str | None,
        skip_hitl: bool,
        batch_id: str,
        db_lock,
        user_id: str | None,
    ) -> Any:
        prestarted_task = None
        if isinstance(prestarted_tasks, dict):
            prestarted_task = prestarted_tasks.get(task.tool_id)
        if prestarted_task is not None:
            logger.debug(
                "[ToolHandler] Reusing prestarted streaming tool task: %s (%s)",
                task.tool_name,
                task.tool_id,
            )
            try:
                return await prestarted_task
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                parent_cancelling = int(current_task.cancelling()) if current_task is not None else 0
                child_cancelled = bool(getattr(prestarted_task, "cancelled", lambda: False)())
                logger.warning(
                    "[ToolHandler] Prestarted tool task cancelled: tool=%s tool_id=%s "
                    "child_cancelled=%s parent_cancelling=%s",
                    task.tool_name,
                    task.tool_id,
                    child_cancelled,
                    parent_cancelling,
                )
                if parent_cancelling > 0 or not child_cancelled:
                    raise

                message = (
                    f"Prestarted tool task '{task.tool_name}' was cancelled without cancelling "
                    "the parent execution."
                )
                event_data: dict[str, Any] = {
                    "step": step,
                    "processor_name": str(getattr(processor, "name", None) or "unknown"),
                    "processor_id": str(getattr(processor, "processor_id", "") or "").strip() or None,
                    "tool_name": task.tool_name,
                    "tool_call_id": task.tool_id,
                    "tool_args": task.tool_args,
                    "is_error": True,
                    "success": False,
                    "status": "interrupted",
                    "error": message,
                    "message": message,
                    "error_code": "prestarted_tool_task_cancelled",
                    "reason": "prestarted_tool_task_cancelled",
                    "cancellation_scope": "tool_child",
                    "batch_id": batch_id,
                }
                if recursion_id:
                    event_data["recursion_id"] = recursion_id
                return {"event": TOOL_EVENT_ERROR, "data": compact_tool_event_data(event_data)}
        return await self._execute_single_tool_task(
            task=task,
            processor=processor,
            step=step,
            recursion_id=recursion_id,
            skip_hitl=skip_hitl,
            batch_id=batch_id,
            db_lock=db_lock,
            user_id=user_id,
        )

    @staticmethod
    def _partition_valid_tool_tasks(valid_tasks: list[ValidatedToolTask]) -> list[list[ValidatedToolTask]]:
        partitions: list[list[ValidatedToolTask]] = []
        safe_batch: list[ValidatedToolTask] = []
        for task in valid_tasks:
            if task.concurrency_safe:
                safe_batch.append(task)
                continue
            if safe_batch:
                partitions.append(safe_batch)
                safe_batch = []
            partitions.append([task])
        if safe_batch:
            partitions.append(safe_batch)
        return partitions

    def _collect_valid_tool_tasks(
        self,
        *,
        tool_calls: list[dict[str, Any]],
        processor,
        processor_config: dict[str, Any],
        step: int,
        iteration: int,
        recursion_id: str | None,
        events: list[dict[str, Any]],
    ) -> list[ValidatedToolTask]:
        valid_tasks: list[ValidatedToolTask] = []
        processor_id = str(getattr(processor, "processor_id", "") or "").strip() or None
        for tool_call in tool_calls:
            builtin_event = self._build_provider_builtin_echo_event(
                tool_call=tool_call,
                processor=processor,
                processor_id=processor_id,
                step=step,
                iteration=iteration,
                recursion_id=recursion_id,
            )
            if builtin_event is not None:
                events.append(builtin_event)
                continue
            task = self._build_validated_tool_task(
                tool_call=tool_call,
                processor=processor,
                processor_config=processor_config,
                step=step,
                iteration=iteration,
                recursion_id=recursion_id,
                processor_id=processor_id,
                events=events,
            )
            if task is None:
                continue
            valid_tasks.append(task)
            if self.debug_tool_calls:
                logger.debug(
                    "[ToolHandler][Debug] Queued tool call: name=%s id=%s args=%s",
                    task.tool_name,
                    task.tool_id,
                    summarize_tool_args(task.tool_args),
                )

        return valid_tasks

    def resolve_streaming_tool_concurrency_safe(
        self,
        *,
        tool_call: dict[str, Any],
        processor,
        processor_config: dict[str, Any],
        step: int,
        iteration: int,
        recursion_id: str | None = None,
    ) -> bool | None:
        events: list[dict[str, Any]] = []
        processor_id = str(getattr(processor, "processor_id", "") or "").strip() or None
        if self._is_kimi_web_search_arguments_echo(tool_call):
            return False
        task = self._build_validated_tool_task(
            tool_call=tool_call,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            recursion_id=recursion_id,
            processor_id=processor_id,
            events=events,
        )
        if task is None:
            return None
        return task.concurrency_safe

    def _build_validated_tool_task(
        self,
        *,
        tool_call: dict[str, Any],
        processor,
        processor_config: dict[str, Any],
        step: int,
        iteration: int,
        recursion_id: str | None,
        processor_id: str | None,
        events: list[dict[str, Any]],
    ) -> ValidatedToolTask | None:
        from kait_os_main.tools.tool_registry import get_utcp_manual

        display_name = tool_call.get("name", "")
        tool_id = self._resolve_tool_id(tool_call=tool_call, display_name=display_name, iteration=iteration)

        if not display_name:
            error_msg = f"Invalid tool call: Tool name is empty. (ID: {tool_id})"
            logger.warning("[ToolHandler] %s", error_msg)
            events.append(
                {
                    "event": TOOL_EVENT_ERROR,
                    "data": compact_tool_event_data(
                        {
                            "step": step,
                            "processor_name": processor.name,
                            "processor_id": processor_id,
                            "tool_name": "unknown",
                            "tool_call_id": tool_id,
                            "error": error_msg,
                        }
                    ),
                }
            )
            return None

        lookup_name = tool_call.get("original_name") or display_name
        invalid_tool_arguments = self._extract_invalid_tool_arguments(tool_call)
        if invalid_tool_arguments:
            events.append(
                self._build_invalid_tool_arguments_event(
                    step=step,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    display_name=display_name,
                    tool_id=tool_id,
                    invalid_tool_arguments=invalid_tool_arguments,
                    recursion_id=recursion_id,
                )
            )
            return None
        tool_args, parsed_invalid_tool_arguments = self._parse_tool_args_with_error(tool_call.get("args", {}))
        if parsed_invalid_tool_arguments:
            events.append(
                self._build_invalid_tool_arguments_event(
                    step=step,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    display_name=display_name,
                    tool_id=tool_id,
                    invalid_tool_arguments=parsed_invalid_tool_arguments,
                    recursion_id=recursion_id,
                )
            )
            return None

        from kait_os_main.core.execution.processor_types.llm.tool_fold import is_fold_envelope

        if is_fold_envelope(tool_args):
            events.append(
                self._build_unintercepted_tool_fold_event(
                    step=step,
                    processor_name=str(getattr(processor, "name", None) or "unknown"),
                    processor_id=processor_id,
                    display_name=display_name,
                    tool_id=tool_id,
                    recursion_id=recursion_id,
                )
            )
            return None

        allowed_filter_started_at = time.perf_counter()
        allowed_tools = resolve_effective_allowed_tool_names(
            getattr(processor, "allowed_tools", None),
            processor_config if isinstance(processor_config, dict) else None,
        )
        # Server-owned narrowing (subagent worker): the effective list above
        # re-adds implicit surface tools (skill_manage/invoke_skill/subagent)
        # from config flags, so it is narrowed again at dispatch.
        from kait_os_main.core.execution.tool_exposure_narrowing import (
            narrow_tool_names,
            resolve_tool_exposure_narrowing,
        )

        dispatch_narrowing = resolve_tool_exposure_narrowing(
            processor_config if isinstance(processor_config, dict) else None,
            getattr(processor, "config", None),
        )
        if dispatch_narrowing is not None:
            allowed_tools = narrow_tool_names(allowed_tools, dispatch_narrowing)

        allowed = self._is_tool_allowed(lookup_name, allowed_tools)
        if not allowed and lookup_name != display_name:
            allowed = self._is_tool_allowed(display_name, allowed_tools)
        record_latency_probe(
            logger,
            phase="tool_allowed_filter",
            operation=lookup_name or display_name or "unknown_tool",
            duration_ms=(time.perf_counter() - allowed_filter_started_at) * 1000,
            warning_threshold_ms=resolve_latency_threshold_ms(
                "KAIT_TOOL_ALLOWED_FILTER_WARNING_MS",
                50.0,
            ),
            notice_threshold_ms=resolve_latency_threshold_ms(
                "KAIT_TOOL_ALLOWED_FILTER_NOTICE_MS",
                10.0,
            ),
            extra_fields={
                "tool_name": display_name,
                "processor_id": str(processor_id or ""),
                "allowed": bool(allowed),
                "allowed_tool_count": len(allowed_tools or []),
            },
        )
        if not allowed:
            events.append(
                self._build_disallowed_tool_event(
                    step=step,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    display_name=display_name,
                    tool_id=tool_id,
                    allowed_tools=allowed_tools,
                    recursion_id=recursion_id,
                )
            )
            return None

        manual = get_utcp_manual(lookup_name)
        return ValidatedToolTask(
            tool_call=tool_call,
            tool_id=tool_id,
            tool_name=display_name,
            lookup_name=lookup_name,
            tool_args=tool_args,
            manual=manual,
            concurrency_safe=self._is_tool_execution_concurrency_safe(
                manual=manual,
                tool_args=tool_args,
            ),
        )

    def _resolve_tool_id(self, *, tool_call: dict[str, Any], display_name: str, iteration: int) -> str:
        import time

        tool_id = tool_call.get("tool_use_id") or tool_call.get("id")
        if tool_id:
            return str(tool_id)

        safe_name = display_name or "unknown"
        generated = f"tool_{iteration}_{safe_name}_{int(time.time() * 1000)}"
        logger.warning("[ToolHandler] Tool call ID not found, generated temporary ID: %s", generated)
        return generated

    def _build_disallowed_tool_event(
        self,
        *,
        step: int,
        processor_name: str,
        processor_id: str | None,
        display_name: str,
        tool_id: str,
        allowed_tools: list[str] | None,
        recursion_id: str | None,
    ) -> dict[str, Any]:
        error_msg = (
            f"Tool '{display_name}' is not allowed for this processor. "
            f"Allowed tools: {', '.join(allowed_tools or [])}"
        )
        logger.warning("[ToolHandler] %s", error_msg)

        event_data = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "tool_name": display_name,
            "tool_call_id": tool_id,
            "error": error_msg,
        }
        if recursion_id:
            event_data["recursion_id"] = recursion_id
        return {"event": TOOL_EVENT_ERROR, "data": event_data}

    def _get_execution_lock_and_user(self):
        import asyncio

        from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

        ctx = get_tool_execution_context()
        db_lock = ctx.get("db_lock") if ctx else None
        user_id = ctx.get("user_id") if ctx else None
        if db_lock is not None:
            return db_lock, user_id

        db_lock = asyncio.Lock()
        try:
            update_tool_execution_context({"db_lock": db_lock})
        except Exception as lock_err:  # pragma: no cover
            logger.debug("[ToolHandler] Failed to set fallback db_lock in context: %s", lock_err)
        return db_lock, user_id

    def _append_batch_results(self, events: list[dict[str, Any]], tool_results: list[Any]) -> bool:
        batch_success = True
        for result in tool_results:
            if isinstance(result, list):
                events.extend(result)
                if any(isinstance(item, dict) and item.get("event") == TOOL_EVENT_ERROR for item in result):
                    batch_success = False
                continue

            events.append(result)
            if isinstance(result, dict) and result.get("event") == TOOL_EVENT_ERROR:
                batch_success = False
        return batch_success

    def _log_batch_started(self, *, batch_id: str, tool_calls: list[dict[str, Any]]) -> None:
        logger.debug(
            "[ToolHandler] stage=tool_batch_started tool_name=- batch_id=%s success=%s error_code=%s duration_ms=%s",
            batch_id,
            False,
            "-",
            0,
        )
        logger.debug("[ToolHandler] Executing %d tools with explicit concurrency partitioning", len(tool_calls))

    def _log_batch_completed(
        self,
        *,
        batch_id: str,
        batch_success: bool,
        result_count: int,
        valid_task_count: int,
        duration_ms: int,
    ) -> None:
        logger.debug(
            "[ToolHandler] stage=tool_batch_completed tool_name=- batch_id=%s success=%s error_code=%s duration_ms=%s valid_task_count=%s result_count=%s",
            batch_id,
            batch_success,
            "-" if batch_success else "tool_error_in_batch",
            duration_ms,
            valid_task_count,
            result_count,
        )
        logger.debug("[ToolHandler] Completed %d tool executions in %dms", result_count, duration_ms)
