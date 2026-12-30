# 파일명: services/tool_context.py
"""
도구 실행 컨텍스트 관리
순환 참조를 피하기 위해 독립된 모듈로 분리
"""

import logging
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

# Request-scoped context variables
# Request-scoped context variables
# 중요: default 값으로 mutable 객체(list, dict)를 사용하면 안 됩니다.
# 모듈 로드 시 생성된 단일 객체가 공유되어 세션 오염의 원인이 됩니다.
_client_secrets_var: ContextVar[dict[str, str] | None] = ContextVar("kait_client_secrets", default=None)
_execution_logs_var: ContextVar[list[dict[str, Any]] | None] = ContextVar("kait_execution_logs", default=None)
_tool_execution_context_var: ContextVar[dict[str, Any] | None] = ContextVar("kait_tool_execution_context", default=None)
_current_processor_var: ContextVar[Any] = ContextVar("kait_current_processor", default=None)


_PROCESSOR_SNAPSHOT_FIELDS = (
    "processor_id",
    "user_id",
    "name",
    "description",
    "processor_type",
    "allowed_tools",
    "config",
)


def _read_attr_without_lazy_load(obj: Any, attr_name: str) -> Any:
    raw_dict = getattr(obj, "__dict__", None)
    if isinstance(raw_dict, dict) and attr_name in raw_dict:
        return raw_dict.get(attr_name)
    try:
        return getattr(obj, attr_name)
    except Exception as exc:
        logger.debug("[ToolContext] Failed to read current processor attr '%s': %s", attr_name, exc)
        return None


def _snapshot_processor(processor: Any) -> Any:
    if processor is None:
        return None
    if isinstance(processor, SimpleNamespace):
        return processor

    payload: dict[str, Any] = {}
    for field in _PROCESSOR_SNAPSHOT_FIELDS:
        value = _read_attr_without_lazy_load(processor, field)
        if field == "allowed_tools":
            payload[field] = list(value) if isinstance(value, (list, tuple, set)) else []
        elif field == "config":
            payload[field] = dict(value) if isinstance(value, dict) else {}
        else:
            payload[field] = value
    return SimpleNamespace(**payload)


def set_client_secrets(secrets: dict[str, str] | None):
    """클라이언트 시크릿 설정"""
    try:
        # 방어적 복사: 외부 참조 끊기
        safe_secrets = (secrets or {}).copy() if secrets else {}
        _client_secrets_var.set(safe_secrets)
    except Exception as e:
        logger.error(f"[ToolContext] Failed to set client secrets: {e}", exc_info=True)
        _client_secrets_var.set({})


def clear_client_secrets():
    """클라이언트 시크릿 컨텍스트 초기화"""
    _client_secrets_var.set(None)


def get_client_secrets() -> dict[str, str]:
    """클라이언트 시크릿 가져오기"""
    try:
        val = _client_secrets_var.get()
        if val is None:
            return {}
        return val
    except Exception as e:
        logger.debug(f"[ToolContext] Failed to get client secrets: {e}")
        return {}


def set_execution_logs(logs: list[dict[str, Any]] | None):
    """실행 로그 설정"""
    try:
        # 리스트는 얕은 복사라도 수행
        safe_logs = list(logs) if logs is not None else []
        _execution_logs_var.set(safe_logs)
    except Exception as e:
        logger.error(f"[ToolContext] Failed to set execution logs: {e}", exc_info=True)
        _execution_logs_var.set([])


def clear_execution_logs():
    """실행 로그 컨텍스트 초기화"""
    _execution_logs_var.set(None)


def get_execution_logs() -> list[dict[str, Any]]:
    """실행 로그 가져오기"""
    try:
        val = _execution_logs_var.get()
        if val is None:
            return []
        return val
    except Exception as e:
        logger.debug(f"[ToolContext] Failed to get execution logs: {e}")
        return []


def set_tool_execution_context(context: dict[str, Any] | None):
    """도구 실행 컨텍스트 설정 (db, user_id 등)"""
    try:
        safe_context = (context or {}).copy() if context else {}
        _tool_execution_context_var.set(safe_context)
        # logger.debug(f"[ToolContext] Set tool execution context with keys: {list(safe_context.keys())}")
    except Exception as e:
        logger.error(f"[ToolContext] Failed to set tool execution context: {e}", exc_info=True)
        _tool_execution_context_var.set({})


def clear_tool_execution_context():
    """도구 실행 컨텍스트 초기화"""
    _tool_execution_context_var.set(None)


def get_tool_execution_context() -> dict[str, Any]:
    """도구 실행 컨텍스트 가져오기 (db, user_id 등)"""
    try:
        val = _tool_execution_context_var.get()
        if val is None:
            return {}
        return val
    except Exception as e:
        logger.debug(f"[ToolContext] Failed to get tool execution context: {e}")
        return {}


def update_tool_execution_context(updates: dict[str, Any]):
    """
    도구 실행 컨텍스트 부분 업데이트.

    전체 재설정이 아닌 특정 키만 업데이트합니다.
    executor.py에서 노드별로 processor_id 등을 업데이트할 때 사용.

    Args:
        updates: 업데이트할 키-값 쌍
    """
    try:
        # 현재 컨텍스트 복사 (없으면 빈 dict)
        current = _tool_execution_context_var.get()
        if current is None:
            current = {}
        else:
            current = current.copy()  # 중요: 원본 수정 방지 (New Context)

        current.update(updates)
        _tool_execution_context_var.set(current)
        # logger.debug(f"[ToolContext] Updated tool execution context keys: {list(updates.keys())}")
    except Exception as e:
        logger.error(f"[ToolContext] Failed to update tool execution context: {e}", exc_info=True)


def set_current_processor(processor: Any):
    """현재 실행 중인 프로세서 설정 (Hot-Reload용)"""
    try:
        _current_processor_var.set(_snapshot_processor(processor))
        # if processor:
        #     logger.debug(f"[ToolContext] Set current processor: {getattr(processor, 'name', 'unknown')}")
    except Exception as e:
        logger.error(f"[ToolContext] Failed to set current processor: {e}", exc_info=True)


def clear_current_processor():
    """현재 프로세서 컨텍스트 초기화"""
    _current_processor_var.set(None)


def get_current_processor() -> Any:
    """현재 실행 중인 프로세서 가져오기 (Hot-Reload용)"""
    try:
        return _current_processor_var.get()
    except Exception as e:
        logger.debug(f"[ToolContext] Failed to get current processor: {e}")
        return None


def reset_tool_context():
    """
    요청 스코프 도구 컨텍스트 전체 초기화.

    긴 수명의 Task(예: SSE/cleanup loop)에서 이전 요청 컨텍스트가
    다음 요청으로 전파되는 것을 방지한다.
    """
    clear_client_secrets()
    clear_execution_logs()
    clear_tool_execution_context()
    clear_current_processor()
