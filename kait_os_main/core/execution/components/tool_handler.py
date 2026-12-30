"""
Tool Handler - 도구 실행 및 재귀 처리 관리
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from kait_os_main.core.execution.config import DEFAULT_CONFIG
from kait_os_main.core.common.payload_sanitizer import _is_probable_base64_blob
from kait_os_main.tools.allowed_tools import is_tool_name_allowed
from kait_os_main.tools.tool_aliases import canonicalize_tool_name
from kait_os_main.utils.logger import summarize_tool_args

from .tool_handler_batch import ToolHandlerBatchMixin

logger = logging.getLogger(__name__)
_TOOL_KEY_RE = re.compile(r"(?<!^)(?=[A-Z])")
_TOOL_RESULT_MULTIMODAL_PARENTS = {
    "inline_data",
    "image",
    "image_url",
    "input_image",
    "audio",
    "input_audio",
    "video",
    "media",
    "attachment",
}
_MAX_TOOL_RESULT_BUDGET_ITEMS = 20
_TOOL_RESULT_MULTIMODAL_KEYS = {"data", "source", "uri", "url", "content"}
_TOOL_RESULT_RAW_BLOB_KEYS = {
    "content_base64",
    "base64",
    "b64",
    "b64_json",
    "image_base64",
    "audio_base64",
    "video_base64",
    "binary",
    "bytes",
    "blob",
    "raw_bytes",
}


def _normalize_payload_key(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    return _TOOL_KEY_RE.sub("_", text).replace("-", "_").lower()


class ToolHandler(ToolHandlerBatchMixin):
    """도구 실행 및 재귀 처리를 담당하는 핸들러"""

    def __init__(
        self,
        tool_executor,
        max_tool_result_length: int | None = None,
        debug_tool_calls: bool = False,
    ):
        self.tool_executor = tool_executor
        self.max_tool_result_length = (
            max_tool_result_length
            if isinstance(max_tool_result_length, int) and max_tool_result_length > 0
            else DEFAULT_CONFIG.MAX_TOOL_RESULT_LENGTH
        )
        self.debug_tool_calls = bool(debug_tool_calls)

    def set_runtime_options(
        self,
        *,
        max_tool_result_length: int | None = None,
        debug_tool_calls: bool | None = None,
    ) -> None:
        """Update request-scoped runtime options safely."""
        if isinstance(max_tool_result_length, int) and max_tool_result_length > 0:
            self.max_tool_result_length = max_tool_result_length
        if isinstance(debug_tool_calls, bool):
            self.debug_tool_calls = debug_tool_calls

    @staticmethod
    def _new_tool_result_budget() -> dict[str, Any]:
        return {
            "truncated": False,
            "omitted": False,
            "items": [],
            "additional_items": 0,
        }

    @staticmethod
    def _record_tool_result_budget_item(
        budget: dict[str, Any] | None,
        *,
        action: str,
        path: str,
        original_length: int,
        max_length: int | None = None,
        kind: str | None = None,
    ) -> None:
        if not isinstance(budget, dict):
            return
        if action == "truncated":
            budget["truncated"] = True
        if action == "omitted":
            budget["omitted"] = True
        item = {
            "action": action,
            "path": path or "$",
            "original_length": original_length,
        }
        if max_length is not None:
            item["max_length"] = max_length
        if kind:
            item["kind"] = kind
        items = budget.setdefault("items", [])
        if isinstance(items, list) and len(items) < _MAX_TOOL_RESULT_BUDGET_ITEMS:
            items.append(item)
        else:
            budget["additional_items"] = int(budget.get("additional_items") or 0) + 1

    @staticmethod
    def _build_tool_result_budget_metadata(budget: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(budget, dict):
            return None
        if not budget.get("truncated") and not budget.get("omitted"):
            return None
        metadata = {
            "truncated": bool(budget.get("truncated")),
            "omitted": bool(budget.get("omitted")),
            "items": list(budget.get("items") or []),
            "policy": "tool_result_output_budget",
        }
        additional_items = int(budget.get("additional_items") or 0)
        if additional_items:
            metadata["additional_items"] = additional_items
        return metadata

    @staticmethod
    def _tool_result_blob_placeholder(*, kind: str, length: int) -> str:
        return f"[tool-result {kind} omitted ({length} chars); use asset/reference output for binary data]"

    @staticmethod
    def _detect_tool_result_blob_string(text: str) -> str | None:
        if text.startswith("data:") and ";base64," in text:
            return "data-url"
        if _is_probable_base64_blob(text, min_len=512):
            return "base64"
        return None

    @staticmethod
    def _should_preserve_tool_result_string(
        text: str,
        field_key: str | None = None,
        parent_field_key: str | None = None,
        multimodal_parent_key: str | None = None,
    ) -> bool:
        if not text:
            return False

        key = _normalize_payload_key(field_key)
        parent_key = _normalize_payload_key(parent_field_key)
        multimodal_parent = _normalize_payload_key(multimodal_parent_key)
        has_explicit_multimodal_parent = (
            parent_key in _TOOL_RESULT_MULTIMODAL_PARENTS
            or multimodal_parent in _TOOL_RESULT_MULTIMODAL_PARENTS
        )
        if not has_explicit_multimodal_parent:
            return False

        if key in _TOOL_RESULT_MULTIMODAL_KEYS or key in _TOOL_RESULT_RAW_BLOB_KEYS:
            return text.startswith("data:") and ";base64," in text or _is_probable_base64_blob(text, min_len=128)

        if key.endswith("_base64") or key.startswith("base64_"):
            return _is_probable_base64_blob(text, min_len=128)

        return False

    def _truncate_tool_result_payload(
        self,
        value: Any,
        *,
        field_key: str | None = None,
        parent_field_key: str | None = None,
        multimodal_parent_key: str | None = None,
        budget: dict[str, Any] | None = None,
        field_path: str = "$",
    ) -> Any:
        if isinstance(value, dict) and value.get("__type__") == "INPUT_INJECTION":
            # Control-plane payloads such as invoke_skill inline bodies are not
            # display-only tool output. They become the next user message in
            # the recursion loop, so generic tool-result display budgeting must
            # not silently truncate their `content`/`text`/`user_message`.
            # Size safety is owned earlier by SkillExecutionService
            # max_skill_body_chars/max_skill_argument_chars.
            return value

        if isinstance(value, str):
            if self._should_preserve_tool_result_string(
                value,
                field_key=field_key,
                parent_field_key=parent_field_key,
                multimodal_parent_key=multimodal_parent_key,
            ):
                return value
            blob_kind = self._detect_tool_result_blob_string(value)
            key = _normalize_payload_key(field_key)
            is_explicit_blob_field = (
                key in _TOOL_RESULT_RAW_BLOB_KEYS
                or key.endswith("_base64")
                or key.startswith("base64_")
            )
            # Generic textual tool output is provider-visible truth once the
            # result event is converted into a tool-role message. Do not apply
            # display/output budgets here; context trimming is owned by the LLM
            # budget manager/segment trimmer. Only explicit raw blob fields are
            # omitted. This prevents ordinary text fields such as filesystem
            # `content` from being misclassified as base64 merely because the
            # text alphabet happens to be base64-compatible.
            if blob_kind and (blob_kind == "data-url" or is_explicit_blob_field):
                self._record_tool_result_budget_item(
                    budget,
                    action="omitted",
                    path=field_path,
                    original_length=len(value),
                    kind=blob_kind,
                )
                return self._tool_result_blob_placeholder(kind=blob_kind, length=len(value))
            return value

        if isinstance(value, (bytes, bytearray, memoryview)):
            byte_len = len(value)
            self._record_tool_result_budget_item(
                budget,
                action="omitted",
                path=field_path,
                original_length=byte_len,
                kind="binary",
            )
            return f"[tool-result binary omitted ({byte_len} bytes); use asset/reference output for binary data]"

        if isinstance(value, dict):
            current_type = _normalize_payload_key(value.get("type"))
            next_multimodal_parent = (
                current_type
                if current_type in _TOOL_RESULT_MULTIMODAL_PARENTS
                else multimodal_parent_key
            )
            return {
                key: self._truncate_tool_result_payload(
                    child_value,
                    field_key=str(key),
                    parent_field_key=field_key,
                    multimodal_parent_key=next_multimodal_parent,
                    budget=budget,
                    field_path=f"{field_path}.{key}" if field_path else str(key),
                )
                for key, child_value in value.items()
            }

        if isinstance(value, list):
            child_parent = parent_field_key or field_key
            return [
                self._truncate_tool_result_payload(
                    item,
                    parent_field_key=child_parent,
                    multimodal_parent_key=multimodal_parent_key,
                    budget=budget,
                    field_path=f"{field_path}[{index}]",
                )
                for index, item in enumerate(value)
            ]

        if isinstance(value, tuple):
            child_parent = parent_field_key or field_key
            return tuple(
                self._truncate_tool_result_payload(
                    item,
                    parent_field_key=child_parent,
                    multimodal_parent_key=multimodal_parent_key,
                    budget=budget,
                    field_path=f"{field_path}[{index}]",
                )
                for index, item in enumerate(value)
            )

        if isinstance(value, set):
            child_parent = parent_field_key or field_key
            return {
                self._truncate_tool_result_payload(
                    item,
                    parent_field_key=child_parent,
                    multimodal_parent_key=multimodal_parent_key,
                    budget=budget,
                    field_path=f"{field_path}[*]",
                )
                for item in value
            }

        return value

    def _log_tool_execution(
        self,
        *,
        stage: str,
        tool_name: str,
        batch_id: str,
        success: bool,
        duration_ms: int,
        error_code: str | None = None,
        level: int = logging.INFO,
    ) -> None:
        logger.log(
            level,
            (
                "[ToolHandler] stage=%s tool_name=%s batch_id=%s "
                "success=%s error_code=%s duration_ms=%s"
            ),
            stage,
            tool_name,
            batch_id,
            success,
            error_code or "-",
            duration_ms,
        )

    @staticmethod
    def _extract_error_code_from_exception(exc: Exception) -> str | None:
        context = getattr(exc, "context", None)
        if not isinstance(context, dict):
            return None

        error_code = context.get("error_code")
        if error_code:
            return str(error_code)

        result = context.get("result")
        if isinstance(result, dict) and result.get("error_code"):
            return str(result.get("error_code"))

        return None

    def _inspect_result_failure(self, result: Any) -> tuple[bool, str | None, str | None]:
        inspector = getattr(self.tool_executor, "inspect_result_contract", None)
        if not callable(inspector):
            return False, None, None

        try:
            inspection = inspector(result)
        except Exception:
            return False, None, None

        if not isinstance(inspection, dict):
            return False, None, None

        failed = bool(inspection.get("failed"))
        error_code = inspection.get("error_code")
        error_message = inspection.get("error_message")

        return failed, str(error_code) if error_code else None, str(error_message) if error_message else None

    @staticmethod
    def _extract_result_failure_metadata(result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            return {}

        metadata: dict[str, Any] = {}
        for key in ("retry_after_ms", "retryable", "scope", "scope_key", "target", "hints", "hint"):
            if key in result:
                metadata[key] = result.get(key)

        error_obj = result.get("error")
        if isinstance(error_obj, dict):
            details = error_obj.get("details")
            if isinstance(details, dict):
                metadata.setdefault("error_details", dict(details))
                if "target" in details and "target" not in metadata:
                    metadata["target"] = details.get("target")
                nested_hints = details.get("hints")
                if isinstance(nested_hints, dict) and "hints" not in metadata:
                    metadata["hints"] = nested_hints
            error_hint = error_obj.get("hint")
            if isinstance(error_hint, str) and error_hint.strip():
                metadata.setdefault("hint", error_hint)

        error_details = result.get("error_details")
        if isinstance(error_details, dict):
            metadata["error_details"] = dict(error_details)
        return metadata

    @staticmethod
    def _build_invalid_tool_args_metadata(
        *,
        raw_value: Any,
        reason: str,
        error: str,
    ) -> dict[str, Any]:
        raw_text = raw_value if isinstance(raw_value, str) else str(raw_value)
        return {
            "reason": reason,
            "raw": raw_text,
            "wrapped": {"INVALID_JSON": raw_text},
            "error": error,
        }

    def _parse_tool_args_with_error(self, tool_args_raw: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Parse tool args and surface malformed/non-object payloads as executable blockers.

        Provider-specific stream parsers normally attach ``invalid_tool_arguments`` before
        execution. This fallback keeps the generic ToolHandler fail-closed when a provider
        emits raw JSON strings directly or omits that metadata.
        """
        if tool_args_raw is None:
            return {}, None
        if isinstance(tool_args_raw, dict):
            return dict(tool_args_raw), None

        if isinstance(tool_args_raw, str):
            try:
                parsed = json.loads(tool_args_raw)
                logger.debug(
                    "[ToolHandler] Parsed tool args from JSON string: %s",
                    summarize_tool_args(parsed),
                )
            except json.JSONDecodeError as exc:
                logger.error("[ToolHandler] Failed to parse tool args JSON: %s", exc)
                return {}, self._build_invalid_tool_args_metadata(
                    raw_value=tool_args_raw,
                    reason="invalid_json",
                    error=str(exc),
                )

            if isinstance(parsed, dict):
                return parsed, None
            return {}, self._build_invalid_tool_args_metadata(
                raw_value=tool_args_raw,
                reason="invalid_shape",
                error=f"Tool arguments must decode to a JSON object; got {type(parsed).__name__}.",
            )

        return {}, self._build_invalid_tool_args_metadata(
            raw_value=tool_args_raw,
            reason="invalid_shape",
            error=f"Tool arguments must be a JSON object or JSON string; got {type(tool_args_raw).__name__}.",
        )

    def _parse_tool_args(self, tool_args_raw: Any) -> dict:
        """도구 인자 파싱

        Args:
            tool_args_raw: 원시 도구 인자 (str 또는 dict)

        Returns:
            Dict: 파싱된 도구 인자. Malformed/non-object values return an empty
            dict for backward-compatible direct callers; execution paths must use
            _parse_tool_args_with_error to fail closed.
        """
        tool_args, _invalid = self._parse_tool_args_with_error(tool_args_raw)
        return tool_args

    def _is_tool_allowed(self, tool_name: str, allowed_tools: list[str] | None) -> bool:
        """
        도구 사용 허용 여부 확인

        Args:
            tool_name: 도구 이름
            allowed_tools: 허용된 도구 리스트

        Returns:
            bool: 도구 사용 허용 여부
        """
        return is_tool_name_allowed(tool_name, allowed_tools)

    def _resolve_tool_executor(self, *, db_override: Any | None = None):
        if db_override is None:
            return self.tool_executor

        base_executor = self.tool_executor
        if getattr(base_executor, "db", None) is db_override:
            return base_executor

        executor_cls = base_executor.__class__
        try:
            isolated_executor = executor_cls(
                timeout_seconds=getattr(base_executor, "timeout_seconds", 120),
                db=db_override,
                user=getattr(base_executor, "user", None),
                session_id=getattr(base_executor, "session_id", None),
                ai_instance_id=getattr(base_executor, "ai_instance_id", None),
                unit_of_work=getattr(base_executor, "unit_of_work", None),
            )
        except Exception as exc:
            logger.warning("[ToolHandler] Failed to clone tool executor with isolated DB session: %s", exc)
            return base_executor

        if hasattr(base_executor, "api_key_manager"):
            isolated_executor.api_key_manager = getattr(base_executor, "api_key_manager", None)
        return isolated_executor

    async def _execute_utcp_tool(
        self,
        tool_name: str,
        tool_args: dict,
        skip_hitl: bool = False,
        db_override: Any | None = None,
    ) -> Any:
        """
        UTCP 도구 실행

        Args:
            tool_name: 도구 이름
            tool_args: 도구 인자
            skip_hitl: HITL 승인 체크를 건너뛸지 여부 (이미 승인된 호출)

        Returns:
            Any: 도구 실행 결과
        """
        executor = self._resolve_tool_executor(db_override=db_override)
        normalized_tool_name = canonicalize_tool_name(tool_name)
        from kait_os_main.tools.tool_registry import get_utcp_manual

        manual = get_utcp_manual(normalized_tool_name)
        if manual is None and normalized_tool_name != tool_name:
            manual = get_utcp_manual(tool_name)
        if manual:
            logger.info("[ToolHandler] Executing UTCP tool: %s (skip_hitl=%s)", normalized_tool_name, skip_hitl)
            from kait_os_main.tools.tool_context import get_tool_execution_context

            exec_context = get_tool_execution_context() or {}
            if skip_hitl:
                exec_context = {**exec_context, "skip_hitl": True}
            return await executor.execute(manual, tool_args, context=exec_context)

        from kait_os_main.tools.tool_context import get_tool_execution_context

        ctx = get_tool_execution_context()
        db = ctx.get("db") if ctx else None
        if db is None:
            db = db_override if db_override is not None else getattr(executor, "db", None)
        user_id = ctx.get("user_id") if ctx else None
        if not user_id:
            executor_user = getattr(executor, "user", None)
            try:
                user_id = getattr(executor_user, "user_id", None)
            except Exception:
                user_id = None
        if not user_id:
            try:
                user_id = getattr(executor, "user_id", None)
            except Exception:
                user_id = None

        user_tool_definition = None
        if user_id:
            try:
                from uuid import UUID

                if isinstance(user_id, str):
                    user_id = UUID(user_id)

                from kait_os_main.crud.user import get_user_tool_by_name

                if db is not None:
                    user_tool = await get_user_tool_by_name(db, user_id, tool_name)
                    if user_tool and user_tool.definition:
                        user_tool_definition = user_tool.definition
                else:
                    unit_of_work = None
                    if isinstance(ctx, dict):
                        unit_of_work = ctx.get("unit_of_work") or ctx.get("uow")
                    if unit_of_work is None:
                        unit_of_work = getattr(executor, "unit_of_work", None)
                    open_phase = getattr(unit_of_work, "open", None)
                    if callable(open_phase):
                        async with open_phase("tool.user_tool_lookup") as lookup_db:
                            user_tool = await get_user_tool_by_name(lookup_db, user_id, tool_name)
                            if user_tool and user_tool.definition:
                                user_tool_definition = user_tool.definition

            except Exception as exc:
                logger.warning("[ToolHandler] Failed to load UserTool '%s' from DB: %s", tool_name, exc)

        if user_tool_definition:
            # Lookup is best-effort; execution is not. Preserve approval/denial
            # and provider errors exactly as for registry-resolved tools.
            logger.info("[ToolHandler] ⚡ Hot-executing UserTool from DB: %s", tool_name)
            exec_context = ctx or {}
            if skip_hitl:
                exec_context = {**exec_context, "skip_hitl": True}
            return await executor.execute(user_tool_definition, tool_args, context=exec_context)

        from kait_os_main.core.execution.processor_types.mixins.binders.registry import BinderRegistry

        dynamic_tool_def = await BinderRegistry.get_tool_definition(tool_name, ctx or {})
        if dynamic_tool_def:
            logger.info("[ToolHandler] 🔗 Executing Dynamic Binder Tool: %s", tool_name)
            return await self._execute_dynamic_tool(dynamic_tool_def, tool_args, ctx)

        logger.error("[ToolHandler] Tool '%s' not found in UTCP registry, UserTool DB, or Binders", tool_name)
        return f"Tool '{tool_name}' not found in available tools"

    async def _execute_dynamic_tool(self, tool_def: dict, args: dict, context: dict) -> Any:
        """
        Execute a dynamically generated binder tool.
        Handles internal logic based on '__binder__' metadata.
        """
        binder_meta = tool_def.get("__binder__", {})
        action_type = binder_meta.get("type")

        if action_type == "edge_navigation":
            target_option = binder_meta.get("target_option")
            logger.info("[ToolHandler] 🧭 Executing navigation to: %s", target_option)

            from kait_os_main.schemas.context_keys import SELECTED_ROUTES
            from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY

            run_cache = context.get(RUN_CACHE_KEY, {})
            if run_cache is not None:
                selected = run_cache.get(SELECTED_ROUTES, [])
                if target_option not in selected:
                    selected.append(target_option)
                run_cache[SELECTED_ROUTES] = selected
                return f"Successfully selected route: {target_option}"

            return "Error: Execution context (run_cache) unavailable for navigation."

        return f"Dynamic tool executed: {tool_def['name']}"
