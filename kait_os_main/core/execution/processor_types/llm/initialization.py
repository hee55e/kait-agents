import logging
from typing import Any

from kait_os_main.core.execution.config import DEFAULT_CONFIG
from kait_os_main.core.execution.executor_config_access import (
    get_executor_config_value,
    resolve_executor_authorization_document,
    to_timeout_int,
)
from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory
from kait_os_main.core.execution.response_modes import NonStreamingHandler, StreamingHandler

from .binding import ToolBindingManager

logger = logging.getLogger(__name__)

ComponentMessageHandler = None
MultimodalHandler = None
FilterChecker = None
LLMHandler = None
ToolHandler = None


def ToolExecutorService(**kwargs):
    """Backward-compatible constructor seam for tests and runtime overrides."""
    return get_tool_executor_factory().create(**kwargs)


def _resolve_handler_dependencies() -> None:
    global ComponentMessageHandler
    global MultimodalHandler
    global FilterChecker
    global LLMHandler
    global ToolHandler

    if ComponentMessageHandler is None:
        from kait_os_main.core.common.handlers.message import MessageHandler as _ComponentMessageHandler

        ComponentMessageHandler = _ComponentMessageHandler
    if MultimodalHandler is None:
        from kait_os_main.core.common.handlers.multimodal import MultimodalHandler as _MultimodalHandler

        MultimodalHandler = _MultimodalHandler
    if FilterChecker is None:
        from kait_os_main.core.execution.components.filter_checker import FilterChecker as _FilterChecker

        FilterChecker = _FilterChecker
    if LLMHandler is None:
        from kait_os_main.core.execution.processor_types.llm.llm_handler import LLMHandler as _LLMHandler

        LLMHandler = _LLMHandler
    if ToolHandler is None:
        from kait_os_main.core.execution.components.tool_handler import ToolHandler as _ToolHandler

        ToolHandler = _ToolHandler


class InitializationManager:
    """Manages initialization of handlers and services for LLMProcessorType."""

    def __init__(self, processor_instance: Any):
        self.processor = processor_instance

    def _extract_runtime_scope(self, context: dict[str, Any]) -> dict[str, Any]:
        executor_config = context.get("executor_config")
        raw_tool_timeout = get_executor_config_value(executor_config, "tool_execution_timeout")
        parsed_tool_timeout = to_timeout_int(raw_tool_timeout)
        tool_timeout_configured = parsed_tool_timeout is not None
        return {
            "db": context.get("db"),

            "unit_of_work": context.get("unit_of_work"),
            "user": context.get("user"),
            "session_id": context.get("session_id"),
            "ai_instance_id": context.get("ai_instance_id"),
            "executor_config": executor_config,
            "trusted_authorization_document": resolve_executor_authorization_document(
                executor_config
            ),
            "execution_log_service": context.get("execution_log_service"),
            "tool_timeout_configured": tool_timeout_configured,
            "tool_timeout_seconds": None if parsed_tool_timeout == 0 else parsed_tool_timeout,
            "max_tool_result_length": get_executor_config_value(executor_config, "max_tool_result_length"),
            "debug_tool_calls": get_executor_config_value(executor_config, "debug_tool_calls"),
            "max_log_summary_length": get_executor_config_value(executor_config, "max_log_summary_length"),
        }

    def _bind_processor_runtime_scope(self, scope: dict[str, Any]) -> None:
        self.processor.db = scope["db"]
        self.processor.unit_of_work = scope["unit_of_work"]
        self.processor.user = scope["user"]
        self.processor.session_id = scope["session_id"]
        self.processor.ai_instance_id = scope["ai_instance_id"]

    def _refresh_request_scoped_dependencies(self, scope: dict[str, Any]) -> None:
        if scope["execution_log_service"]:
            self.processor.execution_log_service = scope["execution_log_service"]

        tool_executor = getattr(self.processor, "tool_executor", None)
        if tool_executor:
            tool_executor.update_context(
                db=scope["db"],
                user=scope["user"],
                session_id=scope["session_id"],
                ai_instance_id=scope["ai_instance_id"],

                unit_of_work=scope["unit_of_work"],
                trusted_authorization_document=scope["trusted_authorization_document"],
            )
            if scope["tool_timeout_configured"]:
                tool_executor.timeout_seconds = scope["tool_timeout_seconds"]

        tool_handler = getattr(self.processor, "tool_handler", None)
        if tool_handler and hasattr(tool_handler, "set_runtime_options"):
            tool_handler.set_runtime_options(
                max_tool_result_length=scope["max_tool_result_length"],
                debug_tool_calls=scope["debug_tool_calls"],
            )

        message_handler = getattr(self.processor, "message_handler", None)
        if message_handler:
            message_handler.db = scope["db"]
            message_handler.session_id = scope["session_id"]
            message_handler.user_id = str(scope["user"].user_id) if scope["user"] else None

        filter_checker = getattr(self.processor, "filter_checker", None)
        if filter_checker:
            filter_checker.db = scope["db"]

    def _build_default_execution_log_service(self, scope: dict[str, Any]):
        from kait_os_main.core.runtime.service_ports import create_request_execution_log

        return create_request_execution_log(
            session_id=scope["session_id"] or "unknown",
            user_id=str(scope["user"].user_id) if scope["user"] else None,
            max_log_summary_length=scope["max_log_summary_length"],
        )

    def _initialize_execution_log_service(self, scope: dict[str, Any]) -> None:
        self.processor.execution_log_service = scope["execution_log_service"]
        if not self.processor.execution_log_service:
            logger.warning("[LLMProcessorType] No execution_log_service in context - creating dummy for compatibility")
            self.processor.execution_log_service = self._build_default_execution_log_service(scope)
            return

        if scope["executor_config"] and hasattr(self.processor.execution_log_service, "set_limits"):
            self.processor.execution_log_service.set_limits(
                max_log_summary_length=scope["max_log_summary_length"]
            )

    def _initialize_handlers_first_time(self, scope: dict[str, Any]) -> None:
        _resolve_handler_dependencies()

        self.processor.tool_executor = ToolExecutorService(
            timeout_seconds=(
                scope["tool_timeout_seconds"]
                if scope["tool_timeout_configured"]
                else DEFAULT_CONFIG.TOOL_EXECUTION_TIMEOUT
            ),
            db=scope["db"],
            user=scope["user"],
            session_id=scope["session_id"],
            ai_instance_id=scope["ai_instance_id"],
            unit_of_work=scope["unit_of_work"],
            trusted_authorization_document=scope["trusted_authorization_document"],
        )

        self._initialize_execution_log_service(scope)
        self.processor.multimodal_handler = MultimodalHandler()
        self.processor.llm_handler = LLMHandler()

        user_id_str = str(scope["user"].user_id) if scope["user"] else None
        self.processor.message_handler = ComponentMessageHandler(scope["session_id"], scope["db"], user_id=user_id_str)
        self.processor.tool_handler = ToolHandler(
            self.processor.tool_executor,
            max_tool_result_length=scope["max_tool_result_length"],
            debug_tool_calls=bool(scope["debug_tool_calls"]),
        )
        self.processor.filter_checker = FilterChecker(scope["db"])
        self.processor.non_streaming_handler = NonStreamingHandler()
        self.processor.streaming_response_handler = StreamingHandler()
        self.processor._binding_manager = ToolBindingManager(self.processor.llm_handler)

        self._bind_processor_runtime_scope(scope)
        self.processor._handlers_initialized = True

    def initialize_handlers(self, context: dict[str, Any]):
        """
        Initialize all handlers and services required for execution.
        Populates attributes on the processor instance.
        """
        scope = self._extract_runtime_scope(context)
        if self.processor._handlers_initialized:
            self._refresh_request_scoped_dependencies(scope)
            self._bind_processor_runtime_scope(scope)
            return

        self._initialize_handlers_first_time(scope)
