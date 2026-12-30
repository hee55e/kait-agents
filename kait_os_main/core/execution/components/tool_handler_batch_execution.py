from __future__ import annotations

import logging
from typing import Any

from kait_os_main.config.provider_contract import normalize_provider_type
from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    resolve_tool_output_type,
)
from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.interrupts import InterruptInfo
from kait_os_main.core.common.payload_sanitizer import (
    sanitize_multimodal_payload,
)
from kait_os_main.core.common.tool_result_normalizer import (
    materialize_tool_result_content,
    normalize_tool_result_value,
    project_tool_result_for_summary,
    project_tool_result_public_payload,
)
from kait_os_main.core.common.tool_result_summary import summarize_tool_result
from kait_os_main.core.common.tool_events import (
    OWNER_AUTHORIZATION_SNAPSHOT_DENIED,
    TOOL_EVENT_ERROR,
    TOOL_EVENT_EXECUTE_ON_CLIENT,
    TOOL_EVENT_HITL_INTERRUPT,
    TOOL_EVENT_RESULT,
    compact_tool_event_data,
)
from kait_os_main.core.runtime.service_ports import (
    get_tool_permission_error_type,
    should_require_db_serialization,
)
from kait_os_main.tools.execution_lock_policy import resolve_tool_execution_lock_spec
from kait_os_main.tools.handlers.filesystem.contracts import compact_filesystem_result_for_display
from kait_os_main.tools.handlers.agent.network_projection import project_ai_network_live_tool_result
from kait_os_main.utils.logger import redact_sensitive_text
from .client_tool_manager import ClientToolExecutionManager, is_client_side_tool
from .tool_handler_media import process_audio_output, process_image_output, process_video_output
from .tool_handler_visual import (
    build_artifact_metadata_for_event,
    compact_visual_args_for_event,
    compact_visual_result_for_tool_result,
)

logger = logging.getLogger(__name__)


def _is_tool_permission_denial(exc: BaseException) -> bool:
    """True only for the tool permission gate, never for an OS-level denial.

    The tool error subclasses ``PermissionError``, so an isinstance check against
    the builtin would also swallow a genuine filesystem denial.
    """

    try:
        return isinstance(exc, get_tool_permission_error_type())
    except Exception:  # pragma: no cover - classification must never break logging
        return False
_EXCLUSIVE_PROVIDER_TYPES = frozenset(
    {
        "cli",
        "file",
        "gemini_computer_use",
        "python_sandbox",
        "shell",
        "terminal",
    }
)


class ToolHandlerBatchExecutionMixin:
    """단일 도구 실행 및 결과 이벤트 조립 책임."""

    @staticmethod
    def _resolve_max_parallel_tool_batch_size() -> int:
        raw = getattr(RuntimeExecutorConfig, "MAX_PARALLEL_TOOL_BATCH_SIZE", 10)
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            return 1
        return parsed if parsed > 0 else 1

    def get_max_parallel_tool_batch_size(self) -> int:
        return self._resolve_max_parallel_tool_batch_size()

    @staticmethod
    def _extract_manual_metadata(manual: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(manual, dict):
            return {}
        metadata = manual.get("metadata")
        return metadata if isinstance(metadata, dict) else {}

    @staticmethod
    def _extract_manual_provider_types(manual: dict[str, Any] | None) -> set[str]:
        if not isinstance(manual, dict):
            return set()
        tool_provider = manual.get("tool_provider")
        if not isinstance(tool_provider, dict):
            return set()
        provider_type = tool_provider.get("provider_type")
        if isinstance(provider_type, list):
            return {
                normalize_provider_type(item if isinstance(item, str) else None)
                for item in provider_type
                if normalize_provider_type(item if isinstance(item, str) else None)
            }
        normalized = normalize_provider_type(provider_type if isinstance(provider_type, str) else None)
        return {normalized} if normalized else set()

    @staticmethod
    def _build_tool_lock_context() -> dict[str, Any] | None:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        context = get_tool_execution_context()
        if not isinstance(context, dict):
            return None
        return dict(context)

    def _is_tool_execution_concurrency_safe(
        self,
        *,
        manual: dict[str, Any] | None,
        tool_args: dict[str, Any] | None,
    ) -> bool:
        if not RuntimeExecutorConfig.ENABLE_PARALLEL_TOOLS:
            return False
        if not isinstance(manual, dict):
            return False
        if is_client_side_tool(manual):
            return False

        metadata = self._extract_manual_metadata(manual)
        if (
            bool(metadata.get("share_db_session"))
            or bool(metadata.get("disable_db_session_isolation"))
            or bool(metadata.get("no_db_session_isolation"))
        ):
            return False

        provider_types = self._extract_manual_provider_types(manual)
        if provider_types & _EXCLUSIVE_PROVIDER_TYPES:
            return False

        if resolve_tool_execution_lock_spec(
            manual=manual,
            args=tool_args,
            context=self._build_tool_lock_context(),
            tool_name=str(manual.get("name") or "").strip() or None,
        ) is not None:
            return False

        return True

    async def _execute_single_tool_task(
        self,
        *,
        task: Any,
        processor,
        step: int,
        recursion_id: str | None,
        skip_hitl: bool,
        batch_id: str,
        db_lock,
        user_id: str | None,
    ) -> dict[str, Any]:
        import time
        from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context

        started_at = time.perf_counter()
        processor_id = str(getattr(processor, "processor_id", "") or "").strip() or None
        manual = getattr(task, "manual", None)
        if manual is None:
            from kait_os_main.tools.tool_registry import get_utcp_manual

            manual = get_utcp_manual(task.lookup_name)
        execution_tool_args = dict(task.tool_args) if isinstance(task.tool_args, dict) else {}
        safe_tool_args = sanitize_multimodal_payload(execution_tool_args, max_text_len=self.max_tool_result_length)
        self._log_tool_execution(
            stage="tool_execution_started",
            tool_name=task.lookup_name,
            batch_id=batch_id,
            success=False,
            error_code=None,
            duration_ms=0,
        )

        tool_context = get_tool_execution_context() or {}
        if not isinstance(tool_context, dict):
            tool_context = {}
        scoped_tool_context = dict(tool_context)
        scoped_tool_context["tool_call_id"] = task.tool_id
        scoped_tool_context["tool_name"] = task.lookup_name
        scoped_tool_context["processor"] = processor
        scoped_tool_context["processor_config"] = dict(getattr(processor, "config", None) or {})
        set_tool_execution_context(scoped_tool_context)

        try:
            try:
                client_event = await self._maybe_build_client_tool_event(
                    manual=manual,
                    task=task,
                    tool_args=execution_tool_args,
                    safe_tool_args=safe_tool_args,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    step=step,
                    recursion_id=recursion_id,
                    batch_id=batch_id,
                )
                if client_event is not None:
                    return client_event

                result = await self._execute_server_side_tool(
                    lookup_name=task.lookup_name,
                    tool_args=execution_tool_args,
                    manual=manual,
                    skip_hitl=skip_hitl,
                    db_lock=db_lock,
                )
                failure_event = self._build_contract_failure_event(
                    result=result,
                    task=task,
                    manual=manual,
                    safe_tool_args=safe_tool_args,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    step=step,
                    recursion_id=recursion_id,
                    batch_id=batch_id,
                    started_at=started_at,
                )
                if failure_event:
                    return failure_event

                return await self._build_success_event(
                    task=task,
                    result=result,
                    manual=manual,
                    safe_tool_args=safe_tool_args,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    step=step,
                    recursion_id=recursion_id,
                    batch_id=batch_id,
                    started_at=started_at,
                    user_id=user_id,
                )
            except Exception as exc:
                return self._build_exception_event(
                    exc=exc,
                    task=task,
                    processor_name=processor.name,
                    processor_id=processor_id,
                    step=step,
                    recursion_id=recursion_id,
                    batch_id=batch_id,
                    started_at=started_at,
                )
        finally:
            set_tool_execution_context(tool_context)

    async def _maybe_build_client_tool_event(
        self,
        *,
        manual: dict[str, Any] | None,
        task: Any,
        tool_args: dict[str, Any],
        safe_tool_args: dict[str, Any],
        processor_name: str,
        step: int,
        recursion_id: str | None,
        batch_id: str,
        processor_id: str | None = None,
    ) -> dict[str, Any] | None:
        if not (manual and is_client_side_tool(manual)):
            return None

        logger.info("[ToolHandler] Client-side tool detected: %s", task.lookup_name)
        execution = await ClientToolExecutionManager.create_pending_execution(
            tool_call_id=task.tool_id,
            tool_name=task.lookup_name,
            tool_args=tool_args,
            manual=manual,
        )
        return {
            "event": TOOL_EVENT_EXECUTE_ON_CLIENT,
            "data": compact_tool_event_data(
                {
                    "request_id": execution.request_id,
                    "tool_call_id": task.tool_id,
                    "tool_name": task.tool_name,
                    "tool_args": safe_tool_args if isinstance(safe_tool_args, dict) else {},
                    "tool_provider": manual.get("tool_provider", {}),
                    "step": step,
                    "processor_name": processor_name,
                    "processor_id": processor_id,
                    "recursion_id": recursion_id,
                    "batch_id": batch_id,
                }
            ),
        }

    async def _execute_server_side_tool(
        self,
        *,
        lookup_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any] | None,
        skip_hitl: bool,
        db_lock,
    ) -> Any:
        from kait_os_main.tools.handlers.filesystem.search.runtime import (
            requires_search_admission,
            search_admission,
        )

        requires_serialization = self._requires_db_serialization(manual=manual, tool_args=tool_args)

        async def _run_tool() -> Any:
            return await self._execute_utcp_tool(lookup_name, tool_args, skip_hitl=skip_hitl)

        async def _run_with_db_policy() -> Any:
            if db_lock is not None and requires_serialization:
                async with db_lock:
                    return await _run_tool()
            return await _run_tool()

        if requires_search_admission(lookup_name=lookup_name, tool_args=tool_args):
            async with search_admission(op_name=lookup_name):
                return await _run_with_db_policy()

        return await _run_with_db_policy()

    @staticmethod
    def _requires_db_serialization(*, manual: dict[str, Any] | None, tool_args: dict[str, Any] | None = None) -> bool:
        """
        Decide whether tool execution must be serialized on shared DB session.

        Standard policy:
        - Parallel mode keeps concurrent execution by default.
        - Serialization is opt-in via tool metadata.
        """
        return should_require_db_serialization(
            manual=manual,
            tool_args=tool_args,
        )

    def _build_contract_failure_event(
        self,
        *,
        result: Any,
        task: Any,
        manual: dict[str, Any] | None = None,
        safe_tool_args: dict[str, Any] | None = None,
        processor_name: str,
        step: int,
        recursion_id: str | None,
        batch_id: str,
        started_at: float,
        processor_id: str | None = None,
    ) -> dict[str, Any] | None:
        import time

        is_failed, error_code, error_message = self._inspect_result_failure(result)
        if not is_failed:
            return None

        duration_ms = int((time.perf_counter() - started_at) * 1000)
        self._log_tool_execution(
            stage="tool_execution_failed",
            tool_name=task.lookup_name,
            batch_id=batch_id,
            success=False,
            error_code=error_code,
            duration_ms=duration_ms,
            level=logging.WARNING,
        )
        failure_metadata = self._extract_result_failure_metadata(result)
        normalized_error = error_message or f"Tool '{task.lookup_name}' reported failure"
        data = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "tool_name": task.tool_name,
            "tool_call_id": task.tool_id,
            "tool_args": safe_tool_args if isinstance(safe_tool_args, dict) else {},
            "is_error": True,
            "success": False,
            "status": "error",
            "error": normalized_error,
            "message": normalized_error,
            "error_code": error_code,
            "batch_id": batch_id,
            **failure_metadata,
        }
        passthrough = getattr(self.tool_executor, "_should_passthrough_structured_failure", None)
        if isinstance(result, dict) and callable(passthrough) and passthrough(manual):
            data["is_error"] = True
            data["result"] = self._project_passthrough_failure_result(result)
            if recursion_id:
                data["recursion_id"] = recursion_id
            return {"event": TOOL_EVENT_RESULT, "data": compact_tool_event_data(data)}
        if recursion_id:
            data["recursion_id"] = recursion_id
        return {"event": TOOL_EVENT_ERROR, "data": compact_tool_event_data(data)}

    async def _build_success_event(
        self,
        *,
        task: Any,
        result: Any,
        manual: dict[str, Any] | None,
        safe_tool_args: dict[str, Any],
        processor_name: str,
        step: int,
        recursion_id: str | None,
        batch_id: str,
        started_at: float,
        user_id: str | None,
        processor_id: str | None = None,
    ) -> dict[str, Any]:
        import time

        tool_metadata = manual.get("metadata", {}) if manual else {}
        output_type = resolve_tool_output_type(
            tool_metadata,
            action=safe_tool_args.get("action"),
            fallback=DEFAULT_TOOL_OUTPUT_TYPE,
        )
        break_recursion = tool_metadata.get("break_recursion", False)
        hide_tool_call = tool_metadata.get("hide_tool_call", output_type != DEFAULT_TOOL_OUTPUT_TYPE)

        tool_result_content, saved_images, saved_videos, saved_audios = await self._render_tool_result(
            result=result,
            tool_name=task.tool_name,
            tool_call_id=task.tool_id,
            output_type=output_type,
            tool_metadata=tool_metadata,
            user_id=user_id,
        )
        tool_result_content = project_ai_network_live_tool_result(
            tool_name=task.tool_name,
            tool_args=safe_tool_args,
            result=tool_result_content,
        )
        tool_result_budget = self._new_tool_result_budget()
        tool_result_content = self._truncate_tool_result_payload(
            tool_result_content,
            budget=tool_result_budget,
        )
        tool_result_budget_metadata = self._build_tool_result_budget_metadata(tool_result_budget)
        tool_result_summary = summarize_tool_result(
            tool_result_content,
            max_len=self.max_tool_result_length,
        )
        # `tool_result_summary` is for debug/state/log surfaces only. The
        # authoritative event result below must keep semantic text intact; blob
        # omission is handled by `_truncate_tool_result_payload` above.

        event_data = self._build_success_event_data(
            step=step,
            processor_name=processor_name,
            processor_id=processor_id,
            task=task,
            tool_result_content=tool_result_content,
            output_type=output_type,
            break_recursion=break_recursion,
            hide_tool_call=hide_tool_call,
            safe_tool_args=safe_tool_args,
            recursion_id=recursion_id,
            batch_id=batch_id,
            tool_result_budget=tool_result_budget_metadata,
        )
        if saved_images:
            event_data["saved_images"] = saved_images
        if saved_videos:
            event_data["saved_videos"] = saved_videos
        if saved_audios:
            event_data["saved_audios"] = saved_audios

        tool_app_artifact = self._build_tool_app_event_data(
            task=task,
            manual=manual,
            result=result,
        )
        if output_type in ("artifact", "app") and isinstance(result, dict):
            event_data["artifact_data"] = self._build_artifact_event_data(result=result)
            if tool_app_artifact:
                event_data["artifact_data"]["tool_app"] = tool_app_artifact
            logger.info(
                "[ToolHandler] Artifact/App output: viewport_id=%s, type=%s",
                event_data["artifact_data"].get("viewport_id"),
                event_data["artifact_data"].get("artifact_type"),
            )
        elif tool_app_artifact:
            event_data["artifact_data"] = {
                "tool_app": tool_app_artifact,
            }

        duration_ms = int((time.perf_counter() - started_at) * 1000)
        self._log_tool_execution(
            stage="tool_execution_succeeded",
            tool_name=task.lookup_name,
            batch_id=batch_id,
            success=True,
            error_code=None,
            duration_ms=duration_ms,
        )
        if self.debug_tool_calls:
            logger.info(
                "[ToolHandler][Debug] Tool result summary: name=%s, id=%s, len=%s",
                task.tool_name,
                task.tool_id,
                len(tool_result_summary),
            )
        return {"event": TOOL_EVENT_RESULT, "data": compact_tool_event_data(event_data)}

    async def _render_tool_result(
        self,
        *,
        result: Any,
        tool_name: str,
        tool_call_id: str,
        output_type: str,
        tool_metadata: dict[str, Any],
        user_id: str | None,
    ) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        saved_images: list[dict[str, Any]] = []
        saved_videos: list[dict[str, Any]] = []
        saved_audios: list[dict[str, Any]] = []
        result = normalize_tool_result_value(result)
        result = compact_filesystem_result_for_display(result)
        # Live tool-result output budget owns raw-blob omission and budget
        # metadata. Do not pre-sanitize here, or explicit blob fields are
        # replaced before `_truncate_tool_result_payload` can attach a
        # recoverable `tool_result_budget` receipt.
        result = materialize_tool_result_content(result, sanitize_payloads=False)

        if output_type == "image":
            try:
                content, saved_images = await process_image_output(
                    result=result,
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    user_id=user_id,
                )
                logger.info("[ToolHandler] Processed image output: %d images saved", len(saved_images))
                return content, saved_images, saved_videos, saved_audios
            except Exception as exc:
                logger.error("[ToolHandler] Image processing failed: %s", exc)

        if output_type == "video":
            try:
                content, saved_videos = await process_video_output(
                    result=result,
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    tool_metadata=tool_metadata,
                    user_id=user_id,
                )
                logger.info("[ToolHandler] Processed video output: %d videos saved", len(saved_videos))
                return content, saved_images, saved_videos, saved_audios
            except Exception as exc:
                logger.error("[ToolHandler] Video processing failed: %s", exc)

        if output_type == "audio":
            try:
                content, saved_audios = await process_audio_output(
                    result=result,
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    tool_metadata=tool_metadata,
                    user_id=user_id,
                )
                logger.info("[ToolHandler] Processed audio output: %d audios saved", len(saved_audios))
                return content, saved_images, saved_videos, saved_audios
            except Exception as exc:
                logger.error("[ToolHandler] Audio processing failed: %s", exc)

        if isinstance(result, dict):
            if output_type in ("artifact", "app"):
                compact_result = compact_visual_result_for_tool_result(result)
                return compact_result, saved_images, saved_videos, saved_audios
            return result, saved_images, saved_videos, saved_audios
        if isinstance(result, list):
            return result, saved_images, saved_videos, saved_audios
        if isinstance(result, bytes):
            return result.decode("utf-8"), saved_images, saved_videos, saved_audios
        if result is None:
            return "", saved_images, saved_videos, saved_audios
        return result, saved_images, saved_videos, saved_audios

    @staticmethod
    def _project_passthrough_failure_result(result: dict[str, Any]) -> Any:
        projected = normalize_tool_result_value(result)
        projected = compact_filesystem_result_for_display(projected)
        return project_tool_result_public_payload(projected)

    def _build_success_event_data(
        self,
        *,
        step: int,
        processor_name: str,
        task: Any,
        tool_result_content: Any,
        output_type: str,
        break_recursion: bool,
        hide_tool_call: bool,
        safe_tool_args: dict[str, Any],
        recursion_id: str | None,
        batch_id: str,
        processor_id: str | None = None,
        tool_result_budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event_tool_args = safe_tool_args
        if output_type in ("artifact", "app"):
            event_tool_args = compact_visual_args_for_event(safe_tool_args)

        event_data = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "result": tool_result_content,
            "tool_name": task.tool_name,
            "tool_call_id": task.tool_id,
            "tool_args": event_tool_args,
            "output_type": output_type,
            "break_recursion": break_recursion,
            "hide_tool_call": hide_tool_call,
            "batch_id": batch_id,
        }
        if recursion_id:
            event_data["recursion_id"] = recursion_id
        if tool_result_budget:
            event_data["tool_result_budget"] = tool_result_budget

        return compact_tool_event_data(event_data)

    def _build_artifact_event_data(self, *, result: dict[str, Any]) -> dict[str, Any]:
        visual_block = result.get("__visual_block__")
        if isinstance(visual_block, dict):
            return build_artifact_metadata_for_event(result=result, visual_block=visual_block)
        return build_artifact_metadata_for_event(result=result)

    def _build_tool_app_event_data(
        self,
        *,
        task: Any,
        manual: dict[str, Any] | None,
        result: Any,
    ) -> dict[str, Any] | None:
        if not isinstance(manual, dict):
            return None
        provider_type = str((manual.get("tool_provider") or {}).get("provider_type", "")).strip().lower()
        tool_metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        resource_uri = self._extract_tool_app_resource_uri(tool_metadata)
        if not resource_uri:
            return None

        tool_app_data: dict[str, Any] = {
            "resource_uri": resource_uri,
            "tool_name": task.tool_name,
            "tool_call_id": task.tool_id,
            "input": normalize_tool_result_value(task.tool_args if isinstance(task.tool_args, dict) else {}),
            "result": project_tool_result_for_summary(result),
            "bridge_kind": provider_type or "unknown",
        }
        input_schema = manual.get("inputs")
        if not isinstance(input_schema, dict):
            input_schema = manual.get("parameters")
        if isinstance(input_schema, dict):
            tool_app_data["input_schema"] = input_schema

        tool_app_meta: dict[str, Any] = {}
        if isinstance(tool_metadata.get("tool_app"), dict):
            tool_app_meta = tool_metadata.get("tool_app") or {}
        elif isinstance(tool_metadata.get("mcp_app"), dict):
            tool_app_meta = tool_metadata.get("mcp_app") or {}

        visibility = tool_app_meta.get("visibility")
        if isinstance(visibility, list):
            normalized_visibility = [item for item in visibility if isinstance(item, str) and item.strip()]
            if normalized_visibility:
                tool_app_data["visibility"] = normalized_visibility

        return tool_app_data

    @staticmethod
    def _extract_tool_app_resource_uri(tool_metadata: dict[str, Any]) -> str | None:
        tool_app_meta: dict[str, Any] = {}
        if isinstance(tool_metadata.get("tool_app"), dict):
            tool_app_meta = tool_metadata.get("tool_app") or {}
        elif isinstance(tool_metadata.get("mcp_app"), dict):
            tool_app_meta = tool_metadata.get("mcp_app") or {}

        resource_uri = tool_app_meta.get("resource_uri")
        if isinstance(resource_uri, str) and resource_uri.strip():
            return resource_uri.strip()

        descriptor = tool_metadata.get("mcp_descriptor")
        if not isinstance(descriptor, dict):
            return None
        descriptor_meta = descriptor.get("_meta")
        if not isinstance(descriptor_meta, dict):
            return None

        ui_meta = descriptor_meta.get("ui")
        if isinstance(ui_meta, dict):
            uri = ui_meta.get("resourceUri")
            if isinstance(uri, str) and uri.strip():
                return uri.strip()
        for alias_key in ("ui/resourceUri", "openai/outputTemplate"):
            uri = descriptor_meta.get(alias_key)
            if isinstance(uri, str) and uri.strip():
                return uri.strip()
        return None

    def _build_exception_event(
        self,
        *,
        exc: Exception,
        task: Any,
        processor_name: str,
        step: int,
        recursion_id: str | None,
        batch_id: str,
        started_at: float,
        processor_id: str | None = None,
    ) -> dict[str, Any]:
        import time

        from kait_os_main.core.permissions.approval_policy import HITLInterrupt
        from kait_os_main.core.exceptions import ToolExecutionError

        duration_ms = int((time.perf_counter() - started_at) * 1000)
        if isinstance(exc, HITLInterrupt):
            self._log_tool_execution(
                stage="tool_execution_interrupted",
                tool_name=task.lookup_name,
                batch_id=batch_id,
                success=False,
                error_code="hitl_interrupt",
                duration_ms=duration_ms,
                level=logging.INFO,
            )
            interrupt_info: InterruptInfo = exc.to_interrupt_info()
            interrupt_info.update(
                {
                    "tool_call_id": task.tool_id,
                    "tool_args": task.tool_args,
                    "processor_name": processor_name,
                    "processor_id": processor_id,
                    "batch_id": batch_id,
                }
            )
            if recursion_id:
                interrupt_info["recursion_id"] = recursion_id
            return {"event": TOOL_EVENT_HITL_INTERRUPT, "data": compact_tool_event_data(interrupt_info)}

        if isinstance(exc, ToolExecutionError):
            context_payload = exc.context if isinstance(exc.context, dict) else {}
            result_payload = context_payload.get("result")
            result_failed, result_error_code, result_error_message = self._inspect_result_failure(result_payload)
            failure_metadata = self._extract_result_failure_metadata(result_payload)
            if isinstance(result_payload, dict) and (result_failed or result_error_code):
                normalized_error = result_error_message or f"Tool '{task.lookup_name}' reported failure"
                self._log_tool_execution(
                    stage="tool_execution_failed",
                    tool_name=task.lookup_name,
                    batch_id=batch_id,
                    success=False,
                    error_code=result_error_code,
                    duration_ms=duration_ms,
                    level=logging.WARNING,
                )
                data = {
                    "step": step,
                    "processor_name": processor_name,
                    "processor_id": processor_id,
                    "tool_name": task.tool_name,
                    "tool_call_id": task.tool_id,
                    "error": normalized_error,
                    "message": normalized_error,
                    "error_code": result_error_code,
                    "batch_id": batch_id,
                    **failure_metadata,
                }
                if recursion_id:
                    data["recursion_id"] = recursion_id
                return {"event": TOOL_EVENT_ERROR, "data": compact_tool_event_data(data)}

        error_msg = redact_sensitive_text(f"Error executing tool '{task.tool_name}': {str(exc)}")
        permission_denied = _is_tool_permission_denial(exc)
        if permission_denied:
            # The permission gate doing its job is not a defect. The turn survives
            # and the model receives a normal tool error, so logging this at ERROR
            # buries real failures. Still worth seeing: a model repeatedly hitting
            # a wall usually means the profile is misconfigured.
            logger.warning("[ToolHandler] %s", error_msg)
        else:
            logger.error("[ToolHandler] %s", error_msg)
        pre_dispatch_denial = permission_denied and (
            getattr(exc, "authorization_snapshot_rejected_before_dispatch", False) is True
        )
        error_code = (
            OWNER_AUTHORIZATION_SNAPSHOT_DENIED
            if pre_dispatch_denial
            else self._extract_error_code_from_exception(exc)
        )
        self._log_tool_execution(
            stage="tool_execution_failed",
            tool_name=task.lookup_name,
            batch_id=batch_id,
            success=False,
            error_code=error_code,
            duration_ms=duration_ms,
            level=logging.ERROR,
        )
        data = {
            "step": step,
            "processor_name": processor_name,
            "processor_id": processor_id,
            "tool_name": task.tool_name,
            "tool_call_id": task.tool_id,
            "error": error_msg,
            "error_code": error_code,
            "server_pre_dispatch_denial": True if pre_dispatch_denial else None,
            "batch_id": batch_id,
        }
        if recursion_id:
            data["recursion_id"] = recursion_id
        return {"event": TOOL_EVENT_ERROR, "data": compact_tool_event_data(data)}
