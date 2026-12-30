# 파일명: tools/handlers/native_handler.py
"""
네이티브 도구 핸들러
Bash, Session History Search, World Session, Self-Modify 등 특수 도구 처리

NativeToolsHandler는 Composite Handler 패턴을 사용합니다.
모든 native provider_type 도구는 이 핸들러로 라우팅됩니다.

지원 핸들러:
- bash_executor: Bash 명령 실행
- search_session_history: 세션 히스토리 검색 (PostgreSQL FTS)
- world_session_handler: World Session 도구
- self_modify: AI Self-Modification 도구
- self_trigger: AI Self Trigger 도구
- input_to_self: AI 자기 입력 (턴 전환)
- filesystem/*: 파일시스템 도구 (20개)
- dynamic module: provider.module/function으로 동적 로딩

Dynamic Module Loading:
    UTCP 도구에서 provider.module과 provider.function을 지정하면
    해당 모듈의 함수를 동적으로 로드하여 실행합니다.
    예: viewport_handler, terminal_handler 등
"""

import asyncio
import importlib
import inspect
import logging
from typing import Any

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload

from kait_os_main.services.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS,
)

from . import dynamic_import_policy

from ..base import BaseHandler, HandlerContext
from ..session_history import SessionHistoryHandler
logger = logging.getLogger(__name__)


_RUNTIME_CONTEXT_PASSTHROUGH_KEYS = tuple(
    dict.fromkeys(
        (
            "runtime_mounts",
            "mounts",
            "project_root",
            "workspace_root",
            "workspace_path",
            "root_path",
            "cwd",
            "working_directory",
            "workspace",
            "processor_id",
            "current_processor_id",
            "policy_snapshot",
            "filesystem_config",
            "_category_filesystem_scope_snapshot",
            "project_working_directory",
            "filesystem_config_json",
            "shell_config",
            "shell_config_json",
            "terminal_config",
            "terminal_config_json",
            "_user_env_cache",
            "_user_env_cache_loaded",
            "subagent_worker",
            "_server_owned_tool_narrowing",
            "node_id",
            "subagent_current_turn",
            # Tool-Gate/checkpoint approval state for handler-local approval checks.
            "skip_hitl",
            "approved_actions",
            "approved_tool_names",
            "run_cache",
            "owner_input_attestation",
            "_active_exact_action_approval",

            "_active_authorization_decision",
            *CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS,
        )
    )
)


def _copy_runtime_context_passthrough(ctx_dict: dict[str, Any], *sources: dict[str, Any] | None) -> None:
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in _RUNTIME_CONTEXT_PASSTHROUGH_KEYS:
            if key in source and key not in ctx_dict:
                value = source[key]
                ctx_dict[key] = dict(value) if key == "_user_env_cache" and isinstance(value, dict) else value


# Filesystem handler function names
FILESYSTEM_HANDLERS = {
    # Reading operations (8)
    "list_directory",
    "list_allowed_directories",
    "read_file",
    "read_multiple_files",
    "read_media_file",
    "get_file_info",
    "directory_tree",
    # Writing operations (3)
    "write_file",
    "edit_file",
    "create_directory",
    # Management operations (4)
    "move_file",
    "copy_file",
    "delete_file",
    "export_attachment_to_workspace",
    # Search operations (3)
    "search_files",
    "grep",
    "glob_files",
    # Phase 2 extensions
    "patch_tx",
    "bulk_edit_files",
    "workspace_snapshot",
}


class NativeToolsHandler(BaseHandler):
    @staticmethod
    def clear_stable_dynamic_module_cache(module_name: str | None = None) -> None:
        """Runtime-refresh compatibility hook; RegistryBase owns module replacement.

        Native dispatch uses Python's canonical module cache, not a second cache
        of module objects. Invalidating finders must never evict loaded services.
        """
        importlib.invalidate_caches()

    _import_dynamic_module = staticmethod(dynamic_import_policy.import_dynamic_module)

    """
    네이티브 도구 실행 핸들러 (Composite Pattern)

    provider.handler 또는 provider.function 필드로 라우팅합니다.
    모든 native 도구를 통합 관리하여 tool_executor의 복잡성을 제거합니다.

    지원 핸들러:
    - bash / bash_executor: Bash 명령 실행
    - search_session_history: 세션 히스토리 검색
    - world_session_handler: World Session 도구
    - self_modify: AI Self-Modification 도구
    - self_trigger: AI Self Trigger 도구
    """


    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"native"}
    CATEGORY = "context"  # db, user_id 필요한 핸들러 포함

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> Any:
        """
        Native 핸들러 디스패치

        provider.handler 또는 provider.function으로 라우팅합니다.
        """
        # handler 필드 우선, function 필드 fallback
        handler_name = provider.get("handler", "") or provider.get("function", "")
        tool_name = manual.get("name", "")

        # Context dict 준비 (기존 인터페이스 호환)
        ctx_dict = None
        if context:
            ctx_dict = {
                "db": context.db,
                "unit_of_work": context.unit_of_work,
                # Pass the user object, not only the extracted id. Tools that
                # compose internal dependencies (e.g. world) build a nested
                # ToolExecutorService whose user-env loader calls
                # extract_user_id_candidate(user); a bare uuid string yields
                # None there, so user-env keys (SERPER/TAVILY) would appear
                # missing even when registered.
                "user": context.user,
                "user_id": context.user_id,
                "current_ai_id": context.ai_instance_id,
                "session_id": context.session_id,
                "ai_instance_id": context.ai_instance_id,
            }
            extras = context.extras if isinstance(context.extras, dict) else {}
            runtime_tool_context: dict[str, Any] = {}
            try:
                from kait_os_main.tools.tool_context import get_tool_execution_context

                runtime_tool_context = get_tool_execution_context() or {}
                if not isinstance(runtime_tool_context, dict):
                    runtime_tool_context = {}
            except Exception:
                runtime_tool_context = {}

            if extras.get("sse_callback"):
                ctx_dict["sse_callback"] = extras["sse_callback"]

            execution_id = extras.get("execution_id") or runtime_tool_context.get("execution_id")
            trace_id = (
                extras.get("trace_id")
                or runtime_tool_context.get("trace_id")
                or execution_id
                or extras.get("request_id")
                or runtime_tool_context.get("request_id")
            )
            request_id = extras.get("request_id") or runtime_tool_context.get("request_id")
            tool_call_id = extras.get("tool_call_id") or runtime_tool_context.get("tool_call_id")
            runtime_tool_name = extras.get("tool_name") or runtime_tool_context.get("tool_name")
            if execution_id:
                ctx_dict["execution_id"] = str(execution_id)
            if trace_id:
                ctx_dict["trace_id"] = str(trace_id)
            if request_id:
                ctx_dict["request_id"] = str(request_id)
            if tool_call_id:
                ctx_dict["tool_call_id"] = str(tool_call_id)
            if runtime_tool_name:
                ctx_dict["tool_name"] = str(runtime_tool_name)
            for key in (
                "skill_manifest_snapshot",
                "skill_manifest_conflicts",
                "processor",
                "processor_config",
                "request_metadata",
                "filter_params",
            ):
                if key in extras:
                    ctx_dict[key] = extras[key]
            _copy_runtime_context_passthrough(ctx_dict, extras, runtime_tool_context)
            if isinstance(ctx_dict.get("request_metadata"), dict):
                request_metadata = dict(ctx_dict["request_metadata"])
                _copy_runtime_context_passthrough(request_metadata, extras, runtime_tool_context)
                ctx_dict["request_metadata"] = request_metadata

        dispatch_map = {
            "bash": lambda: self.execute_bash(args, context=context, tool_name=tool_name),
            "bash_executor": lambda: self.execute_bash(args, context=context, tool_name=tool_name),
            "search_session_history": lambda: self.execute_search_session_history(args, ctx_dict),
            "read_long_input": lambda: self.execute_read_long_input(args, ctx_dict),
            "world_session_handler": lambda: self._execute_world_session(tool_name, args, ctx_dict),
            "self_modify": lambda: self._execute_self_modify(tool_name, args, ctx_dict),
            "self_trigger": lambda: self._execute_self_trigger(tool_name, args, ctx_dict),
            "input_to_self": lambda: self._execute_input_to_self(args, ctx_dict),
        }

        route = dispatch_map.get(handler_name)
        if route is not None:
            return await route()

        # Filesystem handlers (from tools/handlers/filesystem/)
        if handler_name in FILESYSTEM_HANDLERS:
            return await self._execute_filesystem(handler_name, args, ctx_dict)

        # Dynamic Module Loading (for extensible native handlers)
        # Supports UTCP tools with provider.module and provider.function
        if provider.get("module"):
            return await self._execute_dynamic_module(provider, args, ctx_dict, manual=manual)

        # 알 수 없는 핸들러: 커스텀 확장 가능
        logger.warning(f"[Native] Unknown handler: {handler_name}")
        return self._build_native_error(
            area="Native",
            error_message=f"Unknown handler: {handler_name}",
            error_code="native_unknown_handler",
            detail={"handler": handler_name, "tool_name": tool_name},
        )

    async def execute_search_session_history(self, args: dict[str, Any], context: dict[str, Any] | None = None) -> str:
        """Legacy native route; implementation is owned by SessionHistoryHandler."""
        handler = SessionHistoryHandler(timeout_seconds=self.timeout_seconds)
        return await handler.execute_search_session_history(args=args, context=context)

    async def execute_read_long_input(
        self,
        args: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Native adapter for the conversation-owned durable long-input reader."""
        from kait_os_main.services.conversation.long_input_assets import (
            ConversationLongInputReadError,
            ConversationLongInputUnavailableError,
            read_long_input_asset,
        )

        ctx = context if isinstance(context, dict) else {}
        try:
            return await read_long_input_asset(
                handle=(args or {}).get("handle"),
                offset=(args or {}).get("offset", 0),
                max_chars=(args or {}).get("max_chars"),
                db=ctx.get("db"),
                user_id=ctx.get("user_id"),
                ai_instance_id=ctx.get("ai_instance_id") or ctx.get("current_ai_id"),
                session_id=ctx.get("session_id"),
                execution_id=ctx.get("execution_id"),
                run_cache=ctx.get("run_cache"),
            )
        except ConversationLongInputUnavailableError:
            # Unknown handles and every owner/scope mismatch deliberately share
            # one non-enumerating public response.
            return self._build_native_error(
                area="LongInput",
                error_message="Long input is unavailable",
                error_code=ConversationLongInputUnavailableError.code,
            )
        except ConversationLongInputReadError as exc:
            return self._build_native_error(
                area="LongInput",
                error_message=str(exc),
                error_code=exc.code,
            )

        except Exception:
            logger.exception("[Native] Unexpected durable long-input reader failure")
            return self._build_native_error(
                area="LongInput",
                error_message="Long input read failed",
                error_code=ConversationLongInputReadError.code,
            )


    @staticmethod
    def _build_native_error(
        *,
        area: str,
        error_message: str,
        error_code: str,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        area_label = str(area or "Native").strip() or "Native"
        message = str(error_message or "Native tool failed").strip() or "Native tool failed"
        payload: dict[str, Any] = {
            "success": False,
            "ok": False,
            "status": "error",
            "error_code": str(error_code or "native_execution_error"),
            "error": f"[{area_label}] {message}",
            "error_message": message,
        }
        if isinstance(detail, dict) and detail:
            payload["detail"] = dict(detail)
            payload["error_detail"] = dict(detail)
            payload["error_details"] = dict(detail)
        return payload

    @staticmethod
    def _is_planning_dynamic_module(
        *,
        provider: dict[str, Any],
        manual: dict[str, Any] | None,
        module_path: str,
        function_name: str,
    ) -> bool:
        category = str((manual or {}).get("category") or "").strip().lower()
        if category == "planning" or category.startswith("planning/"):
            return True

        metadata = (manual or {}).get("metadata")
        if isinstance(metadata, dict) and str(metadata.get("output_type") or "").strip().lower() == "planning":
            return True

        if str((manual or {}).get("name") or "").strip().lower() == "plan":
            return True

        provider_module = str(provider.get("module") or module_path or "").strip().lower()
        provider_function = str(provider.get("function") or function_name or "").strip().lower()
        return ".planning." in provider_module or provider_module.endswith(".planning.manager") or provider_function == "plan"

    @staticmethod
    def _build_native_dynamic_error(
        *,
        function_name: str,
        error_message: str,
        error_code: str,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return NativeToolsHandler._build_native_error(
            area="Native",
            error_message=f"Error executing {function_name}: {error_message}",
            error_code=error_code,
            detail=detail,
        )

    def _coerce_dynamic_module_exception(
        self,
        *,
        provider: dict[str, Any],
        manual: dict[str, Any] | None,
        module_path: str,
        function_name: str,
        exc: Exception,
    ) -> dict[str, Any]:
        from kait_os_main.core.exceptions import ToolExecutionError

        if isinstance(exc, ToolExecutionError):
            context = exc.context if isinstance(exc.context, dict) else {}
            result = context.get("result")
            if isinstance(result, dict):
                return result

        if self._is_planning_dynamic_module(
            provider=provider,
            manual=manual,
            module_path=module_path,
            function_name=function_name,
        ):
            from kait_os_main.tools.handlers.planning.common import _classify_planning_exception

            classified = _classify_planning_exception(exc, operation=function_name or "plan")
            if classified is not None:
                projected = project_tool_result_public_payload(classified)
                return projected if isinstance(projected, dict) else classified

        normalized = normalize_error_payload(exc, default_code="native_dynamic_execution_error")
        message = str(normalized.get("message") or "Unknown error").strip() or "Unknown error"
        detail = {
            "module": module_path,
            "function": function_name,
            "exception_type": exc.__class__.__name__,
            "exception_message": str(exc).strip() or message,
        }
        return self._build_native_dynamic_error(
            function_name=function_name,
            error_message=message,
            error_code=str(normalized.get("code") or "native_dynamic_execution_error"),
            detail=detail,
        )

    async def _execute_world_session(self, tool_name: str, args: dict[str, Any], context: dict[str, Any] | None) -> Any:
        """World Session 핸들러 실행"""
        if not context or not context.get("db"):
            return self._build_native_error(
                area="World",
                error_message="Database connection required for world session tools",
                error_code="native_world_db_required",
            )

        try:
            from ..world_session_handler import WorldSessionHandler

            world_handler = WorldSessionHandler(context["db"])
            handler_context = {
                "session_id": context.get("session_id"),
                "sender_id": context.get("ai_instance_id"),
                "processor_id": context.get("ai_instance_id"),
            }
            return await world_handler.execute(tool_name, args, handler_context)
        except ImportError:
            logger.error("[Native] WorldSessionHandler not available")
            return self._build_native_error(
                area="World",
                error_message="Handler not available",
                error_code="native_world_handler_not_available",
            )
        except Exception as e:
            logger.error(f"[World] Execution error: {e}", exc_info=True)
            return self._build_native_error(
                area="World",
                error_message=str(e),
                error_code="native_world_execution_error",
                detail={"exception_type": e.__class__.__name__},
            )

    async def _execute_self_modify(
        self, tool_name: str, args: dict[str, Any], context: dict[str, Any] | None
    ) -> str | dict[str, Any]:
        """Self-Modify 핸들러 실행"""
        if not context or not context.get("db"):
            return self._build_native_error(
                area="Self-Modify",
                error_message="Database connection required for self-modification tools",
                error_code="native_self_modify_db_required",
            )

        if not context.get("ai_instance_id"):
            return self._build_native_error(
                area="Self-Modify",
                error_message="AI Instance ID required for self-modification",
                error_code="native_self_modify_ai_instance_required",
            )

        try:
            from ..self_modify_handler import SelfModifyHandler

            self_modify_handler = SelfModifyHandler()

            # 도구 이름에 해당하는 메서드 호출
            method_name = f"execute_{tool_name}"
            if hasattr(self_modify_handler, method_name):
                method = getattr(self_modify_handler, method_name)
                return await method(args, context)
            else:
                return self._build_native_error(
                    area="Self-Modify",
                    error_message=f"Unknown tool: {tool_name}",
                    error_code="native_self_modify_unknown_tool",
                    detail={"tool_name": tool_name},
                )

        except ImportError:
            logger.error("[Native] SelfModifyHandler not available")
            return self._build_native_error(
                area="Self-Modify",
                error_message="Handler not available",
                error_code="native_self_modify_handler_not_available",
            )
        except Exception as e:
            logger.error(f"[Self-Modify] Execution error: {e}", exc_info=True)
            return self._build_native_error(
                area="Self-Modify",
                error_message=str(e),
                error_code="native_self_modify_execution_error",
                detail={"exception_type": e.__class__.__name__},
            )

    async def _execute_self_trigger(
        self, tool_name: str, args: dict[str, Any], context: dict[str, Any] | None
    ) -> str | dict[str, Any]:
        """Self-Trigger 핸들러 실행"""
        if not context or not context.get("db"):
            return self._build_native_error(
                area="Self-Trigger",
                error_message="Database connection required for trigger tools",
                error_code="native_self_trigger_db_required",
            )

        if not context.get("ai_instance_id"):
            return self._build_native_error(
                area="Self-Trigger",
                error_message="AI Instance ID required for trigger tools",
                error_code="native_self_trigger_ai_instance_required",
            )

        try:
            module = self._import_dynamic_module("kait_os_main.tools.handlers.self_trigger_handler")
            SelfTriggerHandler = getattr(module, "SelfTriggerHandler", None)
            if SelfTriggerHandler is None:
                return self._build_native_error(
                    area="Self-Trigger",
                    error_message="Handler not available",
                    error_code="native_self_trigger_handler_not_available",
                )

            if tool_name != "self_trigger":
                return self._build_native_error(
                    area="Self-Trigger",
                    error_message="Use canonical tool: self_trigger",
                    error_code="native_self_trigger_noncanonical_tool",
                    detail={"tool_name": tool_name, "canonical_tool": "self_trigger"},
                )

            trigger_handler = SelfTriggerHandler()
            return await trigger_handler.execute_self_trigger(args, context)

        except ImportError:
            logger.error("[Native] SelfTriggerHandler not available")
            return self._build_native_error(
                area="Self-Trigger",
                error_message="Handler not available",
                error_code="native_self_trigger_handler_not_available",
            )
        except Exception as e:
            logger.error(f"[Self-Trigger] Execution error: {e}", exc_info=True)
            return self._build_native_error(
                area="Self-Trigger",
                error_message=str(e),
                error_code="native_self_trigger_execution_error",
                detail={"exception_type": e.__class__.__name__},
            )

    async def _execute_filesystem(self, handler_name: str, args: dict[str, Any], context: dict[str, Any] | None) -> Any:
        """
        Filesystem 핸들러 실행

        tools/handlers/filesystem/ 패키지의 함수를 동적으로 호출합니다.
        """
        from ..filesystem.contracts import ensure_filesystem_envelope, start_timer
        from ..filesystem.core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED

        started_at = start_timer()
        trace_id = None
        if isinstance(context, dict):
            trace_id = (
                context.get("trace_id")
                or context.get("execution_id")
                or context.get("request_id")
            )
            trace_id = str(trace_id) if trace_id else None

        try:
            filesystem_module_name = "kait_os_main.tools.handlers.filesystem"
            filesystem_module = self._import_dynamic_module(filesystem_module_name)

            handler_map = {
                name: getattr(filesystem_module, name)
                for name in FILESYSTEM_HANDLERS
                if hasattr(filesystem_module, name)
            }

            # 핸들러 함수 매핑

            handler_func = handler_map.get(handler_name)
            if not handler_func:
                return ensure_filesystem_envelope(
                    {
                        "error": f"Unknown filesystem handler: {handler_name}",
                        "error_code": FS_VALIDATION_FAILED,
                    },
                    started_at=started_at,
                    trace_id=trace_id,
                )

            # 파일시스템 함수 호출 (params, context 시그니처)
            result = await handler_func(args, context)
            return ensure_filesystem_envelope(
                result,
                started_at=started_at,
                trace_id=trace_id,
            )

        except ImportError as e:
            logger.error(f"[Filesystem] Import error: {e}")
            return ensure_filesystem_envelope(
                {
                    "error": f"Filesystem handler import failed: {e}",
                    "error_code": FS_INTERNAL_ERROR,
                },
                started_at=started_at,
                trace_id=trace_id,
            )
        except Exception as e:
            logger.error(f"[Filesystem] Execution error: {e}", exc_info=True)
            return ensure_filesystem_envelope(
                {
                    "error": f"Filesystem execution error: {e}",
                    "error_code": FS_INTERNAL_ERROR,
                },
                started_at=started_at,
                trace_id=trace_id,
            )

    async def _execute_input_to_self(
        self, args: dict[str, Any], context: dict[str, Any] | None
    ) -> Any:
        """
        Input Handler 실행 - AI가 자신에게 입력을 보냄

        현재 응답을 종료하고 새 입력으로 다음 턴을 시작합니다.
        INPUT_INJECTION 타입의 특수 반환값을 반환합니다.

        Args:
            args: {
                "text": str,           # 다음 턴에 전달할 텍스트 (필수)
                "attachments": List[str]  # 첨부파일 경로 리스트 (선택)
            }
            context: 실행 컨텍스트

        Returns:
            INPUT_INJECTION 특수 반환값 (dict) - Orchestrator가 감지하여 처리
        """
        try:
            from ..input_handler import input_to_self

            # context 정보를 args에 포함하지 않고 별도로 전달
            result = await input_to_self(args, context)

            # INPUT_INJECTION 결과는 dict 그대로 반환 (JSON 직렬화하지 않음)
            # Orchestrator가 __type__ 필드로 감지
            if isinstance(result, dict) and result.get("__type__") == "INPUT_INJECTION":
                logger.info(
                    f"[InputHandler] Returning INPUT_INJECTION result: "
                    f"text_len={len(result.get('text', ''))}, "
                    f"attachments={len(result.get('attachments', []))}"
                )
                return result

            if isinstance(result, bytes):
                return result.decode("utf-8")
            if result is None:
                return ""
            return result

        except ImportError as e:
            logger.error(f"[InputHandler] Import error: {e}")
            return self._build_native_error(
                area="InputHandler",
                error_message=f"Handler not available: {e}",
                error_code="native_input_handler_not_available",
                detail={"exception_type": e.__class__.__name__},
            )
        except Exception as e:
            logger.error(f"[InputHandler] Execution error: {e}", exc_info=True)
            return self._build_native_error(
                area="InputHandler",
                error_message=str(e),
                error_code="native_input_handler_execution_error",
                detail={"exception_type": e.__class__.__name__},
            )

    async def _execute_dynamic_module(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        context: dict[str, Any] | None,
        manual: dict[str, Any] | None = None,
    ) -> Any:
        """
        Dynamic module loading for extensible native handlers.

        Supports UTCP tools that specify:
        - provider.module: Python module path (e.g., "tools.handlers.viewport_handler")
        - provider.function: Function name to call (e.g., "create_viewport")

        This allows adding new native handlers without modifying this file.

        Args:
            provider: UTCP tool_provider config with module/function
            args: Tool arguments
            context: Execution context

        Returns:
            Function result (구조 payload 우선)
        """
        module_path = provider.get("module", "")
        function_name = provider.get("function", "")

        if not module_path or not function_name:
            return self._build_native_error(
                area="Native",
                error_message="Dynamic handler requires both 'module' and 'function' fields",
                error_code="native_dynamic_handler_invalid_config",
            )

        try:
            resolved_module_path = dynamic_import_policy.canonical_dynamic_module_name(module_path)
            try:
                module = self._import_dynamic_module(resolved_module_path)
            except ModuleNotFoundError as error:
                # Retry absent legacy targets, never broken dependencies or symbols.
                if resolved_module_path.startswith("kait_os_main.") or not (
                    dynamic_import_policy.module_not_found_targets_request(error, resolved_module_path)
                ):
                    raise
                resolved_module_path = f"kait_os_main.{resolved_module_path}"
                module = self._import_dynamic_module(resolved_module_path)
            resolved_module_path = getattr(module, "__name__", resolved_module_path)

            # Skill expansion helpers are not alternative native handlers. Route
            # only registered entrypoints, including after legacy import aliases.
            skill_module = resolved_module_path.removeprefix('kait_os_main.')
            if skill_module.startswith('tools.handlers.skills.') and function_name != {
                'tools.handlers.skills.skill_search': 'skill_search',
                'tools.handlers.skills.skill_invoke': 'invoke_skill',
                'tools.handlers.skills.skill_manage': 'skill_manage',
            }.get(skill_module):
                return self._build_native_error(
                    area='Native', error_message='Unsupported Skill entrypoint',
                    error_code='native_skill_entrypoint_denied',
                )
            handler_func = getattr(module, function_name, None)

            if handler_func is None:
                return self._build_native_dynamic_error(
                    function_name=function_name,
                    error_message=f"Function '{function_name}' not found in module '{resolved_module_path}'",
                    error_code="native_handler_function_not_found",
                    detail={"module": resolved_module_path, "function": function_name},
                )

            if not callable(handler_func):
                return self._build_native_dynamic_error(
                    function_name=function_name,
                    error_message=f"'{function_name}' in '{resolved_module_path}' is not callable",
                    error_code="native_handler_not_callable",
                    detail={"module": resolved_module_path, "function": function_name},
                )

            # Call function with signature-aware argument binding.
            # Supports both legacy `(params, context)` and explicit kwarg styles.
            result = await self._invoke_dynamic_handler(handler_func, args, context)

            if isinstance(result, (dict, list)):
                return result
            if isinstance(result, bytes):
                return result.decode("utf-8")
            if result is None:
                return ""
            return result

        except ImportError as e:
            failure = dynamic_import_policy.classify_dynamic_import_failure(
                e,
                requested_module=module_path,
                resolved_module=resolved_module_path,
            )
            logger.error(
                "[Native] Failed to import module '%s' (%s): %s",
                module_path,
                failure.error_code,
                e,
            )
            return self._build_native_dynamic_error(
                function_name=function_name or "dynamic_module",
                error_message=failure.error_message,
                error_code=failure.error_code,
                detail={**failure.detail, "function": function_name},
            )
        except Exception as e:
            # Handler-local approval requests must reach the execution layer as
            # HITL interrupts. Converting them into ordinary native errors hides
            # the approval UI and makes an approved retry impossible.
            from kait_os_main.core.permissions.approval_policy import HITLInterrupt

            if isinstance(e, HITLInterrupt):
                raise
            logger.error(f"[Native] Dynamic handler error: {e}", exc_info=True)
            return self._coerce_dynamic_module_exception(
                provider=provider,
                manual=manual,
                module_path=module_path,
                function_name=function_name,
                exc=e,
            )

    async def _invoke_dynamic_handler(
        self,
        handler_func: Any,
        args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> Any:
        """Invoke dynamic handler with robust signature-aware binding."""
        try:
            signature = inspect.signature(handler_func)
            parameters = signature.parameters
        except Exception:
            # Signature inspection failure: fallback to historical behavior.
            if asyncio.iscoroutinefunction(handler_func):
                return await handler_func(**args, _context=context)
            result = handler_func(**args, _context=context)
            if inspect.isawaitable(result):
                return await result
            return result

        accepts_var_kwargs = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values())
        accepts_params = "params" in parameters
        accepts_context = "context" in parameters
        accepts__context = "_context" in parameters

        normalized_args = dict(args or {})
        adaptive_kwargs = normalized_args.pop("_adaptive_kwargs", None)
        if isinstance(adaptive_kwargs, dict):
            for key, value in adaptive_kwargs.items():
                normalized_args.setdefault(str(key), value)
        request_payload = normalized_args.pop("request", None)
        if isinstance(request_payload, dict):
            for key, value in request_payload.items():
                normalized_args.setdefault(str(key), value)

        call_kwargs: dict[str, Any] = {}

        if accepts_params:
            call_kwargs["params"] = normalized_args
        elif accepts_var_kwargs:
            call_kwargs.update(normalized_args)
        else:
            for name, param in parameters.items():
                if name in {"context", "_context", "params"}:
                    continue
                if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
                    if name in normalized_args:
                        call_kwargs[name] = normalized_args[name]

            ignored_args = sorted(set(normalized_args.keys()) - set(call_kwargs.keys()))
            if ignored_args:
                handler_name = getattr(handler_func, "__name__", str(handler_func))
                allowed_args = sorted(
                    name
                    for name, param in parameters.items()
                    if name not in {"context", "_context", "params"}
                    and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                )
                return NativeToolsHandler._build_native_error(
                    area="Native",
                    error_message=f"Unsupported arguments for dynamic handler '{handler_name}': {', '.join(ignored_args)}",
                    error_code="native_unsupported_arguments",
                    detail={
                        "function": handler_name,
                        "unsupported_args": ignored_args,
                        "allowed_args": allowed_args,
                    },
                )

        if accepts__context:
            call_kwargs["_context"] = context
        elif accepts_context:
            call_kwargs["context"] = context
        elif accepts_var_kwargs and context is not None:
            call_kwargs["_context"] = context

        if asyncio.iscoroutinefunction(handler_func):
            return await handler_func(**call_kwargs)
        result = handler_func(**call_kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    async def execute_bash(
        self,
        args: dict[str, Any],
        *,
        context: HandlerContext | None = None,
        tool_name: str = "bash",
    ) -> Any:
        """Compatibility adapter for the legacy native Bash manual.

        The canonical Shell handler owns command validation, cwd/env resolution,
        sandboxing, process supervision, timeout handling, and result auditing.
        This adapter only maps the legacy argument/result surface.
        """
        command = str(args.get("command") or "").strip()
        if not command:
            return self._build_native_error(
                area="Bash",
                error_message="No command provided",
                error_code="native_bash_missing_command",
            )

        shell_args: dict[str, Any] = {
            "action": "run_and_wait",
            "command": command,
            "timeout": args.get("timeout", 30),
            "return_logs_tail": 200000,
            "view": "full",
        }
        working_directory = args.get("working_directory")
        if working_directory not in (None, ""):
            shell_args["cwd"] = working_directory

        try:
            from kait_os_main.tools.handlers.terminal.command_runner import CommandRunnerHandler

            shell_result = await CommandRunnerHandler(timeout_seconds=self.timeout_seconds).execute(
                provider={"provider_type": "shell"},
                args=shell_args,
                manual={"name": str(tool_name or "bash")},
                context=context,
            )
        except Exception as exc:
            logger.error("[Bash] Canonical Shell execution error: %s", exc)
            return self._build_native_error(
                area="Bash",
                error_message=str(exc),
                error_code="native_bash_execution_error",
                detail={"exception_type": exc.__class__.__name__},
            )

        if not isinstance(shell_result, dict):
            return self._build_native_error(
                area="Bash",
                error_message="Canonical Shell returned an invalid result",
                error_code="native_bash_execution_error",
            )

        if shell_result.get("timeout") is True or str(shell_result.get("status") or "").lower() == "timeout":
            timeout_seconds = args.get("timeout", 30)
            return self._build_native_error(
                area="Bash",
                error_message=f"Command timed out after {timeout_seconds} seconds",
                error_code="native_bash_timeout",
                detail={
                    "timeout_seconds": timeout_seconds,
                    "shell_result": shell_result,
                },
            )

        exit_code = shell_result.get("exit_code")
        command_success = shell_result.get("command_success")
        if command_success is False or (
            isinstance(exit_code, int)
            and not isinstance(exit_code, bool)
            and exit_code != 0
        ):
            stdout = str(shell_result.get("stdout") or shell_result.get("stdout_tail") or "")
            stderr = str(shell_result.get("stderr") or shell_result.get("stderr_tail") or "")
            output_parts: list[str] = []
            if stdout:
                output_parts.extend(("=== STDOUT ===", stdout.strip()))
            if stderr:
                output_parts.extend(("\n=== STDERR ===", stderr.strip()))
            if exit_code is not None:
                output_parts.append(f"\n=== Exit Code: {exit_code} ===")
            return self._build_native_error(
                area="Bash",
                error_message=f"Command failed with exit code {exit_code}",
                error_code="native_bash_command_failed",
                detail={
                    "returncode": exit_code,
                    "stdout": stdout,
                    "stderr": stderr,
                    "output": "\n".join(output_parts),
                    "shell_result": shell_result,
                },
            )

        stdout = str(shell_result.get("stdout") or shell_result.get("stdout_tail") or "")
        stderr = str(shell_result.get("stderr") or shell_result.get("stderr_tail") or "")
        output_parts: list[str] = []
        if stdout:
            output_parts.extend(("=== STDOUT ===", stdout.strip()))
        if stderr:
            output_parts.extend(("\n=== STDERR ===", stderr.strip()))
        if not output_parts:
            return "[Bash] Command executed successfully (no output)"
        return "\n".join(output_parts)



    # NOTE: _extract_text_from_content removed - use extract_text from kait_os_main.core.common.content instead
    # This follows UCF consistency pattern (2026-01-09)
