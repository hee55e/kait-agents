"""Centralised logging configuration for KAIT."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import warnings
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import typing_extensions

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.common.observability.jsonl_writer import append_jsonl_record

VALID_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
ENGINE_PROBLEM_TRACE_FILE_ENV = "KAIT_ENGINE_PROBLEM_TRACE_FILE"
ENGINE_PROBLEM_TRACE_RUN_FILE_ENV = "KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE"
ENGINE_PROBLEM_TRACE_LEVEL_ENV = "KAIT_ENGINE_PROBLEM_TRACE_LEVEL"
ENGINE_OBSERVABILITY_TRACE_FILE_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_FILE"
ENGINE_OBSERVABILITY_TRACE_RUN_FILE_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE"
ENGINE_OBSERVABILITY_TRACE_ENABLED_ENV = "KAIT_ENGINE_OBSERVABILITY_TRACE_ENABLED"
DEFAULT_ENGINE_PROBLEM_TRACE_LEVEL = "WARNING"
_ENGINE_PROBLEM_TRACE_HANDLER_ATTR = "_kait_engine_problem_trace_handler"
_ENGINE_PROBLEM_TRACE_EXCEPTHOOK_ATTR = "_kait_engine_problem_trace_excepthook"
_ENGINE_PROBLEM_TRACE_LEVEL_ALIASES = {"WARN": "WARNING", "WARNNING": "WARNING"}
_ENGINE_PROBLEM_TRACE_EXTRA_FIELDS = (
    "request_id",
    "response_id",
    "openai_response_id",
    "execution_id",
    "session_id",
    "ai_instance_id",
    "user_id",
    "tool_name",
    "tool_action",
    "dispatch_occupancy_class",
    "observer_wait_requested",
    "observer_wait_mode",
    "observer_wait_timeout_seconds",
    "processor_id",
    "node_id",
    "turn_id",
    "trace_id",
    "trace_event",
    "phase",
    "operation",
    "status",
    "event_type",
    "error_category",
    "error_type",
    "severity",
    "classification_code",
    "filter_name",
    "warning_threshold_ms",
    "notice_threshold_ms",
    "latency_severity",
    "event_id",
    "event_index",
    "stream_kind",
    "duration_ms",
    "performance_budget_name",
    "performance_budget_owner",
    "performance_budget_target_ms",
    "source",
    "persisted",
    "chars_delta",
    "live_stream_char_count",
    "segment_count",
    "log_entry_count",
    "ms_per_new_char",
    "phase_collect_ms",
    "phase_transcript_ms",
    "phase_renderable_check_ms",
    "phase_db_session_open_ms",
    "phase_append_checkpoint_ms",
    "phase_append_payload_clone_ms",
    "phase_append_idempotency_key_ms",
    "phase_append_journal_event_ms",
    "phase_append_extract_receipts_ms",
    "phase_commit_ms",
    "phase_unaccounted_ms",
    "chunk_index",
    "provider",
    "model",
    "response_status",
    "interrupt_reason",
    "terminal_reason",
    "ws_connection_id",
)

# Namespaces that should follow the resolved default level unless overridden
# INFO로 유지하여 중요한 이벤트만 로깅
DEFAULT_NAMESPACES = {
    "kait_os_main": None,
    "kait_os_main.core.execution": None,
    "kait_os_main.core.execution.processor_router": "WARNING",  # 라우팅 로그 감소
    "kait_os_main.core.execution.processor_types.llm": "WARNING",  # LLM 상세 로그 감소
    # Input token budget(최대/사용/잔여)는 운영 관측 포인트로 유지
    "kait_os_main.core.execution.processor_types.llm.budget": "INFO",
    # Context composition/debug observability is an explicit runtime owner surface.
    "kait_os_main.core.context.observability": "INFO",
    "kait_os_main.core.execution.response_modes": "WARNING",
    "kait_os_main.core.sessions": "WARNING",
    "kait_os_main.core.llm_direct": "INFO",  # Tool call start/complete만 표시
    "kait_os_main.core.llm_direct.utils.execution.streaming": "INFO",  # 스트리밍 이벤트 (INFO만)
    "kait_os_main.services.multimodal_history_manager": "WARNING",
    "kait_os_main.services.conversation.conversation_service": "WARNING",
    "kait_os_main.services.processor_runner": "WARNING",
}

# Modules that are noisy in normal operation – keep them quiet by default.
NOISY_DEFAULTS = {
    # === 라우터/서비스 ===
    "kait_os_main.routers.conversation": "WARNING",
    "kait_os_main.routers.context_visibility": "WARNING",
    "kait_os_main.services.llm.token_counter": "WARNING",
    "kait_os_main.services.processor_runner": "WARNING",
    # === 오케스트레이션 (핵심 실행 로그만) ===
    "kait_os_main.core.orchestration.pipeline_orchestrator": "WARNING",
    "kait_os_main.core.orchestration.graph.executor": "INFO",  # Step X 로그 유지
    "kait_os_main.core.orchestration.graph.edges.manager": "WARNING",
    "kait_os_main.core.orchestration.graph.analyzer": "WARNING",
    "kait_os_main.core.orchestration.graph.loader": "WARNING",  # 노드 상세 로그 감소
    "kait_os_main.core.orchestration.graph.nodes.registry": "WARNING",  # 등록 로그 감소
    # === 스트리밍/응답 ===
    "kait_os_main.core.execution.response_modes.streaming": "WARNING",
    "kait_os_main.core.common.handlers.multimodal": "WARNING",
    # === 컨텍스트 빌더 (필터 실행 로그 감소) ===
    "kait_os_main.core.context.builder": "WARNING",
    "kait_os_main.core.context.parallel_executor": "WARNING",
    "kait_os_main.core.context.filters": "WARNING",
    # === 이벤트/CRUD (매우 노이지) ===
    "kait_os_main.services.events.event_channel": "WARNING",  # Published to 로그 제거
    "kait_os_main.crud.execution.crud_execution_state": "WARNING",  # 상태 업데이트 로그 제거
    "kait_os_main.services.execution_logs.request_scoped_service": "WARNING",
    # === 레지스트리 (시작 시에만 필요) ===
    "kait_os_main.core.input.registry": "WARNING",
    "kait_os_main.core.sessions.registry": "WARNING",
    "kait_os_main.core.execution.processor_types.registry": "WARNING",
    "kait_os_main.core.llm_direct.providers.registry": "WARNING",
    "kait_os_main.core.llm_direct.formatters.registry": "WARNING",
    "kait_os_main.tools.tool_registry": "WARNING",
    "kait_os_main.tools.lazy_tool_registry": "WARNING",
    "kait_os_main.tools.tool_context": "WARNING",
    # === 컴포넌트 상세 ===
    "kait_os_main.core.execution.processor_types.llm.llm_handler": "WARNING",
    "kait_os_main.core.execution.components.filter_checker": "WARNING",
    # === LLM Provider 상세 (reasoning 이벤트 등) ===
    "kait_os_main.core.llm_direct.providers.openai.provider": "WARNING",  # 매 토큰 reasoning 로그 제거
    "kait_os_main.core.llm_direct.providers": "WARNING",  # Provider 상세 로그 감소
    "kait_os_main.core.llm_direct.base": "WARNING",  # manifest/model 로그 감소
    "kait_os_main.core.llm_direct.utils.runtime.client_pool": "WARNING",  # 클라이언트 생성 로그 감소
}

# Third-party/logging infrastructure defaults.
SUPPRESS_LOGGERS = {
    # === 데이터베이스 ===
    "sqlalchemy": "WARNING",
    "sqlalchemy.engine": "WARNING",
    "sqlalchemy.pool": "WARNING",
    "sqlalchemy.orm": "WARNING",
    "asyncpg": "WARNING",
    # === 웹 서버 ===
    "uvicorn": "INFO",
    "uvicorn.error": "INFO",
    "uvicorn.access": "WARNING",
    "fastapi": "INFO",
    "sse_starlette": "WARNING",
    # === HTTP 클라이언트 ===
    "httpx": "WARNING",
    "httpcore": "WARNING",
    # === Document/PDF parsers ===
    # Per-rule Markdown DEBUG traces can multiply parsing cost by hundreds
    # under root DEBUG. Warnings/errors remain live; explicit overrides win.
    "markdown_it": "WARNING",
    "pdfminer": "WARNING",
    "pdfminer.psparser": "WARNING",
    "pdfminer.pdfinterp": "WARNING",
    # === Browser/CDP runtimes ===
    # cdp_use.client rewrites DEBUG records emitted by websockets.client via a logging.Filter,
    # so cdp_use.client alone is not a sufficient suppression boundary under root DEBUG mode.
    "websockets": "WARNING",
    "websockets.client": "WARNING",
    "cdp_use": "WARNING",
    "cdp_use.client": "WARNING",
    "cdp_use.cdp": "WARNING",
    "cdp_use.connection": "WARNING",
    "browser_use": "WARNING",
    "browser_use.browser": "WARNING",
    "browser_use.browser.watchdogs": "WARNING",
    "browser_use.browser.watchdogs.local_browser_watchdog": "WARNING",
    "bubus": "WARNING",
    # === LLM 프로바이더 SDK ===
    "googleapiclient": "WARNING",
    "google": "WARNING",
    "anthropic": "WARNING",
    "openai": "WARNING",
    "google_genai": "WARNING",
    # "google.genai": "WARNING", # Just in case it uses this namespace
    # === 기타 써드파티 ===
    "grpc": "WARNING",
    "grpc._cython.cygrpc": "WARNING",
    "passlib": "WARNING",
    "passlib.utils": "WARNING",
    "passlib.registry": "WARNING",
    # === 이미지 라이브러리 ===
    "PIL": "INFO",
    "PIL.PngImagePlugin": "INFO",
}



NON_PROPAGATING_CAPTURE_LOGGERS = frozenset(
    logger_name
    for logger_name in (*NOISY_DEFAULTS.keys(), *SUPPRESS_LOGGERS.keys())
    if logger_name.startswith("sqlalchemy") or logger_name.startswith("asyncpg")
)

ENGINE_PROBLEM_TRACE_CAPTURE_LOGGERS = frozenset(
    str(logger_name)
    for logger_name in (*DEFAULT_NAMESPACES.keys(), *NOISY_DEFAULTS.keys(), *SUPPRESS_LOGGERS.keys())
    if str(logger_name).strip()
)

class EngineProblemTraceFormatter(logging.Formatter):
    """JSONL formatter for persistent WARNING/ERROR engine trace files."""

    def format(self, record: logging.LogRecord) -> str:
        from kait_os_main.utils.logger import enrich_log_record_with_correlation_context

        # Correlation enrichment is part of the formatter contract, not an optional
        # sink. Let defects surface through logging.Handler.handleError instead of
        # recursively logging from inside a formatter or silently dropping context.
        enrich_log_record_with_correlation_context(record)
        try:
            from kait_os_main.utils.logger import redact_sensitive_text

            message = redact_sensitive_text(str(record.getMessage()))
        except Exception:  # Never fall back to raw data when redaction fails.
            message = "[REDACTION_FAILED]"

        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat().replace("+00:00", "Z"),
            "level": str(record.levelname or ""),
            "logger": str(record.name or "root"),
            "message": message,
            "run_id": os.getenv("KAIT_RUN_ID") or None,
            "process_name": os.getenv("KAIT_PROCESS_NAME") or str(record.processName or ""),
            "pid": int(record.process),
            "thread": str(record.threadName or ""),
        }

        root = os.getenv("KAIT_ROOT")
        if root:
            payload["root"] = root

        for field_name in _ENGINE_PROBLEM_TRACE_EXTRA_FIELDS:
            value = getattr(record, field_name, None)
            if value is None or value == "":
                continue
            try:
                payload[field_name] = redact_sensitive_text(str(value))
            except Exception:
                payload[field_name] = "[REDACTION_FAILED]"

        if record.exc_info:
            try:
                payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))
            except Exception:  # pragma: no cover - defensive logging path
                payload["exception"] = "<exception formatting failed>"
        if record.stack_info:
            try:
                payload["stack_info"] = redact_sensitive_text(str(record.stack_info))
            except Exception:  # pragma: no cover - defensive logging path
                payload["stack_info"] = "<stack formatting failed>"

        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


class EngineProblemTraceFileHandler(logging.Handler):
    """Process-safe append handler for Start-KAIT warning/error JSONL."""

    def __init__(self, file_path: str, *, level: int) -> None:
        super().__init__(level=level)
        self.baseFilename = os.path.abspath(file_path)
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        setattr(self, _ENGINE_PROBLEM_TRACE_HANDLER_ATTR, True)
        self._kait_problem_trace_emit_marker = f"_kait_engine_problem_trace_emitted_{id(self)}"
        self.write_failures = 0
        self.setFormatter(EngineProblemTraceFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        if bool(getattr(record, self._kait_problem_trace_emit_marker, False)):
            return
        setattr(record, self._kait_problem_trace_emit_marker, True)
        try:
            result = append_jsonl_record(self.baseFilename, self.format(record))
            if result.status != "written":
                raise OSError(f"problem trace append failed: {result.status}")
        except Exception:
            self.write_failures += 1
            self.handleError(record)

    @typing_extensions.override
    def handleError(self, record: logging.LogRecord) -> None:
        # Standard handleError echoes raw msg/args/traceback to stderr.
        # Preserve a bounded failure signal without recursively logging secrets.
        try:
            if self.write_failures & (self.write_failures - 1) == 0:
                sys.stderr.write("[KAIT problem trace write failed; inspect writer_failures_current_process]\n")
        except (OSError, ValueError, AttributeError):
            pass

    def flush(self) -> None:
        return




def _resolve_default_level() -> str:
    dev_mode = is_truthy_env_var("DEV_MODE", default="false")
    env_level = os.getenv("LOG_LEVEL")

    candidate = env_level.upper() if env_level else ("DEBUG" if dev_mode else "INFO")
    if candidate not in VALID_LEVELS:
        candidate = "DEBUG" if dev_mode else "INFO"
    return candidate


def _parse_override_env(env_value: str | None) -> dict[str, str]:
    overrides: dict[str, str] = {}
    if not env_value:
        return overrides

    for pair in env_value.split(","):
        if not pair.strip():
            continue
        if "=" not in pair:
            continue
        name, level = pair.split("=", 1)
        name = name.strip()
        level = level.strip().upper()
        if not name:
            continue
        if level not in VALID_LEVELS:
            continue
        overrides[name] = level
    return overrides


def _collect_effective_levels(default_level: str) -> dict[str, str]:
    levels: dict[str, str] = {}
    for mapping in (DEFAULT_NAMESPACES, NOISY_DEFAULTS, SUPPRESS_LOGGERS):
        for logger_name, override in mapping.items():
            levels[logger_name] = override or default_level

    # Allow environment overrides (e.g. LOG_OVERRIDES="module=DEBUG,foo=INFO")
    env_overrides = _parse_override_env(os.getenv("LOG_OVERRIDES"))
    levels.update(env_overrides)

    # LOG_DEBUG_MODULES can force specific namespaces to DEBUG
    debug_modules = os.getenv("LOG_DEBUG_MODULES")
    if debug_modules:
        for module_name in debug_modules.split(","):
            module_name = module_name.strip()
            if module_name:
                levels[module_name] = "DEBUG"

    return levels


def _normalize_engine_problem_trace_level(raw_level: str | None) -> tuple[str, int]:
    candidate = (raw_level or DEFAULT_ENGINE_PROBLEM_TRACE_LEVEL).strip().upper()
    candidate = _ENGINE_PROBLEM_TRACE_LEVEL_ALIASES.get(candidate, candidate)
    if candidate not in VALID_LEVELS:
        candidate = DEFAULT_ENGINE_PROBLEM_TRACE_LEVEL
    return candidate, getattr(logging, candidate, logging.WARNING)


def _normalize_engine_problem_trace_file_path(raw_path: str | None) -> str | None:
    if not raw_path:
        return None
    file_path = raw_path.strip().strip('"')
    if not file_path or file_path.lower() in {"0", "false", "off", "none", "disabled"}:
        return None
    return file_path


def _resolve_engine_problem_trace_file() -> str | None:
    return _normalize_engine_problem_trace_file_path(os.getenv(ENGINE_PROBLEM_TRACE_FILE_ENV))


def _resolve_engine_problem_trace_files() -> tuple[str, ...]:
    ordered: list[str] = []
    seen: set[str] = set()
    for env_name in (ENGINE_PROBLEM_TRACE_FILE_ENV, ENGINE_PROBLEM_TRACE_RUN_FILE_ENV):
        file_path = _normalize_engine_problem_trace_file_path(os.getenv(env_name))
        if not file_path:
            continue
        key = os.path.normcase(os.path.abspath(file_path))
        if key in seen:
            continue
        seen.add(key)
        ordered.append(file_path)
    return tuple(ordered)


def _is_engine_problem_trace_handler(handler: logging.Handler) -> bool:
    return bool(getattr(handler, _ENGINE_PROBLEM_TRACE_HANDLER_ATTR, False))


def _remove_engine_problem_trace_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if not _is_engine_problem_trace_handler(handler):
            continue
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def _attach_engine_problem_trace_handlers(
    root_logger: logging.Logger,
    logger_names: Iterable[str],
) -> list[str]:
    targets: list[tuple[str, logging.Logger]] = [("root", root_logger)]
    targets.extend(
        (logger_name, logging.getLogger(logger_name))
        for logger_name in sorted({str(name).strip() for name in logger_names if str(name).strip()})
    )

    for _name, logger in targets:
        _remove_engine_problem_trace_handlers(logger)

    file_paths = _resolve_engine_problem_trace_files()
    if not file_paths:
        return []

    level_name, level_value = _normalize_engine_problem_trace_level(os.getenv(ENGINE_PROBLEM_TRACE_LEVEL_ENV))
    handlers: list[EngineProblemTraceFileHandler] = []
    try:
        for file_path in file_paths:
            handler = EngineProblemTraceFileHandler(file_path, level=level_value)
            handler.resolved_level_name = level_name  # type: ignore[attr-defined]
            handlers.append(handler)
    except Exception as exc:
        for handler in handlers:
            try:
                handler.close()
            except Exception:
                pass
        root_logger.warning("Engine problem trace handler could not initialize: %s", exc)
        return []

    attached: list[str] = []
    for name, logger in targets:
        for handler in handlers:
            logger.addHandler(handler)
        attached.append(name)
    return attached


def _resolve_engine_observability_trace_files() -> tuple[str, ...]:
    run_file = _normalize_engine_problem_trace_file_path(os.getenv(ENGINE_OBSERVABILITY_TRACE_RUN_FILE_ENV))
    if run_file:
        return (run_file,)
    fallback_file = _normalize_engine_problem_trace_file_path(os.getenv(ENGINE_OBSERVABILITY_TRACE_FILE_ENV))
    return (fallback_file,) if fallback_file else ()


def _build_engine_observability_trace_diagnostics() -> dict[str, object]:
    from kait_os_main.core.common.observability.execution_trace import get_execution_trace_writer_health

    raw_enabled = os.getenv(ENGINE_OBSERVABILITY_TRACE_ENABLED_ENV)
    explicit_disabled = raw_enabled is not None and raw_enabled.strip().lower() in {
        "",
        "0",
        "false",
        "off",
        "none",
        "disabled",
        "no",
    }
    configured_files = _resolve_engine_observability_trace_files()
    from kait_os_main.core.common.observability.trace_reader import resolve_trace_segments

    files = []
    retained_bytes = 0
    unavailable_files = 0
    for path in resolve_trace_segments(configured_files):
        try:
            size = path.stat().st_size
        except OSError:
            unavailable_files += 1
            continue
        files.append(str(path))
        retained_bytes += size
    return {
        "enabled": bool(configured_files) and not explicit_disabled,
        "explicit_disabled": explicit_disabled,
        "writer_health": get_execution_trace_writer_health(),
        "health_scope": "current_process_only_not_durability",
        "file": configured_files[0] if configured_files else None,
        "files": list(files or configured_files),
        "segmented": len(files) > 1 or bool(files and files[0] != configured_files[0]),
        "retained_bytes": retained_bytes,
        "unavailable_files": unavailable_files,
    }


def _build_engine_problem_trace_diagnostics(root_logger: logging.Logger) -> dict[str, object]:
    attached_names: list[str] = []
    if any(_is_engine_problem_trace_handler(handler) for handler in root_logger.handlers):
        attached_names.append("root")
    for logger_name, logger_obj in logging.Logger.manager.loggerDict.items():
        if not isinstance(logger_obj, logging.Logger):
            continue
        if any(_is_engine_problem_trace_handler(handler) for handler in logger_obj.handlers):
            attached_names.append(str(logger_name))

    configured_level_name, _configured_level_value = _normalize_engine_problem_trace_level(
        os.getenv(ENGINE_PROBLEM_TRACE_LEVEL_ENV)
    )
    return {
        "enabled": bool(_resolve_engine_problem_trace_files()),
        "file": _resolve_engine_problem_trace_file(),
        "files": list(_resolve_engine_problem_trace_files()),
        "level": configured_level_name,
        "attached_logger_count": len(set(attached_names)),
        "attached_logger_names": sorted(set(attached_names)),
        "writer_failures_current_process": sum(
            getattr(handler, "write_failures", 0)
            for handler in root_logger.handlers if _is_engine_problem_trace_handler(handler)
        ),
    }



def _ensure_python_warnings_routed_to_logging() -> None:
    """Keep ``warnings.warn`` routed through ``py.warnings`` across pytest/plugin resets."""

    logging.captureWarnings(True)
    logging_warning_handler = getattr(logging, "_showwarning", None)
    if logging_warning_handler is not None and warnings.showwarning is not logging_warning_handler:
        warnings.showwarning = logging_warning_handler


def _install_uncaught_exception_logging() -> None:
    """Route uncaught process/thread exceptions into the persistent problem trace."""

    if not bool(getattr(sys.excepthook, _ENGINE_PROBLEM_TRACE_EXCEPTHOOK_ATTR, False)):
        original_sys_excepthook = sys.excepthook

        def _kait_sys_excepthook(exc_type, exc_value, exc_traceback):  # type: ignore[no-untyped-def]
            try:
                if not issubclass(exc_type, KeyboardInterrupt):
                    logging.getLogger("kait_os_main.uncaught").critical(
                        "Uncaught exception",
                        exc_info=(exc_type, exc_value, exc_traceback),
                    )
            finally:
                original_sys_excepthook(exc_type, exc_value, exc_traceback)

        setattr(_kait_sys_excepthook, _ENGINE_PROBLEM_TRACE_EXCEPTHOOK_ATTR, True)
        sys.excepthook = _kait_sys_excepthook

    current_threading_hook = getattr(threading, "excepthook", None)
    if current_threading_hook and not bool(
        getattr(current_threading_hook, _ENGINE_PROBLEM_TRACE_EXCEPTHOOK_ATTR, False)
    ):
        original_threading_excepthook = current_threading_hook

        def _kait_threading_excepthook(args):  # type: ignore[no-untyped-def]
            try:
                exc_type = getattr(args, "exc_type", None)
                if exc_type is not None and not issubclass(exc_type, KeyboardInterrupt):
                    thread = getattr(args, "thread", None)
                    thread_name = getattr(thread, "name", None) or "unknown"
                    logging.getLogger("kait_os_main.uncaught").critical(
                        "Uncaught thread exception in %s",
                        thread_name,
                        exc_info=(getattr(args, "exc_type", None), getattr(args, "exc_value", None), getattr(args, "exc_traceback", None)),
                    )
            finally:
                original_threading_excepthook(args)

        setattr(_kait_threading_excepthook, _ENGINE_PROBLEM_TRACE_EXCEPTHOOK_ATTR, True)
        threading.excepthook = _kait_threading_excepthook



def _attach_dashboard_capture_to_non_propagating_loggers(logger_names: Iterable[str]) -> list[str]:
    try:
        from kait_os_main.services.system.dashboard_logs_service import get_dashboard_log_stream_service

        service = get_dashboard_log_stream_service()
    except Exception:
        return []
    return service.attach_to_named_loggers(list(logger_names))


def get_logging_runtime_diagnostics() -> dict[str, object]:
    root_logger = logging.getLogger()
    diagnostics: dict[str, object] = {
        "root_logger_level": logging.getLevelName(root_logger.level),
        "root_logger_handler_count": len(root_logger.handlers),
        "root_logger_handler_types": [type(handler).__name__ for handler in root_logger.handlers],
    }
    try:
        from kait_os_main.services.system.dashboard_logs_service import get_dashboard_log_stream_service

        diagnostics["dashboard_log_service"] = get_dashboard_log_stream_service().build_runtime_diagnostics(root_logger)
        diagnostics["non_propagating_capture_loggers"] = sorted(NON_PROPAGATING_CAPTURE_LOGGERS)
    except Exception as exc:
        diagnostics["dashboard_log_service"] = {
            "storage_kind": None,
            "process_scope": None,
            "capture_handler_attached": False,
            "error": str(exc),
        }
    diagnostics["engine_problem_trace"] = _build_engine_problem_trace_diagnostics(root_logger)
    diagnostics["engine_observability_trace"] = _build_engine_observability_trace_diagnostics()
    return diagnostics


def configure_logging(force: bool = True) -> None:
    """Configure root logging and important namespaces."""

    default_name = _resolve_default_level()
    default_level = getattr(logging, default_name, logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(default_level)

    # Remove file-trace handlers from named loggers before resetting root.
    # The same handler instance is intentionally shared across logger targets
    # for duplicate suppression during propagation.
    for logger_name in ENGINE_PROBLEM_TRACE_CAPTURE_LOGGERS:
        _remove_engine_problem_trace_handlers(logging.getLogger(logger_name))

    # Reset handlers so that repeated calls honour new settings.
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        if _is_engine_problem_trace_handler(handler):
            try:
                handler.close()
            except Exception:
                pass

    try:
        from kait_os_main.utils.logger import JsonFormatter

        formatter = JsonFormatter()
    except Exception:  # pragma: no cover
        formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(default_level)
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)

    attached_dashboard_loggers: list[str] = []
    try:
        from kait_os_main.services.system.dashboard_logs_service import get_dashboard_log_stream_service

        dashboard_log_service = get_dashboard_log_stream_service()
        dashboard_log_service.attach_to_root_logger(root_logger)
        attached_dashboard_loggers = _attach_dashboard_capture_to_non_propagating_loggers(NON_PROPAGATING_CAPTURE_LOGGERS)
    except Exception:
        # Dashboard log projection must never break core logging.
        attached_dashboard_loggers = []

    attached_engine_problem_trace_loggers = _attach_engine_problem_trace_handlers(
        root_logger,
        ENGINE_PROBLEM_TRACE_CAPTURE_LOGGERS,
    )

    for logger_name, level_name in _collect_effective_levels(default_name).items():
        logger = logging.getLogger(logger_name)
        logger.setLevel(getattr(logging, level_name, default_level))

        if logger_name.startswith("sqlalchemy") or logger_name.startswith("asyncpg"):
            logger.propagate = False

    if attached_dashboard_loggers:
        root_logger.debug(
            "Attached dashboard log capture handlers to non-propagating loggers: %s",
            ", ".join(attached_dashboard_loggers),
        )

    if attached_engine_problem_trace_loggers:
        root_logger.debug(
            "Attached engine problem trace handlers to loggers: %s",
            ", ".join(attached_engine_problem_trace_loggers),
        )

    _ensure_python_warnings_routed_to_logging()
    _install_uncaught_exception_logging()


# Configure immediately for modules imported outside uvicorn entrypoint.
configure_logging()
