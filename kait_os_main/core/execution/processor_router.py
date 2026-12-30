"""Processor Router - Routes execution to appropriate processor type"""
import json
import logging
import time
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.utils.logger import get_context_logger
from .executor_config_access import (
    get_executor_custom_settings,
    get_executor_config_value,
    resolve_executor_hitl_timeout_override,
    to_positive_int,
    to_timeout_int,
)
from .processor_type_normalizer import (
    CONTEXT_FREE_PROCESSOR_TYPES,
    ProcessorTypeNormalizationError,
    normalize_processor_type,
)
from .processor_types.registry import ProcessorTypeNotFoundError, ProcessorTypeRegistry

_module_logger = logging.getLogger(__name__)

_DEFAULT_PROCESSOR_TYPE = ProcessorType.LLM.value
_TOOL_TIMEOUT_PROCESSOR_TYPES = {
    ProcessorType.LLM.value,
    ProcessorType.UTCP.value,
}


def build_result_event(result: Any) -> dict[str, Any]:
    """The terminal RESULT event for one non-streamed processor result.

    Only the standardized ``{output, metadata?, error?, error_type?}`` envelope
    unwraps. Domain objects with an output field and unknown siblings stay
    intact, and failure envelopes never become successful results.
    """
    metadata = None
    output = result
    if isinstance(result, dict):
        metadata = result.get("metadata")
        is_envelope = "output" in result and set(result).issubset({"output", "metadata", "error", "error_type"})
        if is_envelope and (result.get("error") is not None or result.get("error_type") is not None):
            error_type = result.get("error_type") or "ProcessorError"
            raise RuntimeError(f"{error_type}: {result.get('error') or 'Processor execution failed'}")
        output = result["output"] if is_envelope else {key: value for key, value in result.items() if key != "metadata"}
    return {"event": InternalEventType.RESULT.value, "data": {"output": output, "metadata": metadata}}


class ProcessorConfigBuilder:
    """Build processor config with explicit priority and runtime-cap overrides.

    Merge priority:
    base_config < processor.config < node_config.config < node_config.config_overrides

    Runtime policy:
    - executor_config values are treated as global caps/defaults.
    - local node/processor config can specialize values, but cannot exceed caps.
    """

    def __init__(self, *, processor_type: str, executor_config: Any = None):
        self._processor_type = processor_type
        self._executor_config = executor_config
        self._config: dict[str, Any] = {}

    def with_base_config(self, base_config: Any) -> "ProcessorConfigBuilder":
        if isinstance(base_config, dict):
            self._config.update(base_config)
        return self

    def with_processor_config(self, processor_config: Any) -> "ProcessorConfigBuilder":
        if isinstance(processor_config, dict):
            self._config.update(processor_config)
        return self

    def with_node_config(self, node_config: Any) -> "ProcessorConfigBuilder":
        if not isinstance(node_config, dict):
            return self

        node_values = node_config.get("config")
        if isinstance(node_values, dict):
            self._config.update(node_values)

        node_overrides = node_config.get("config_overrides")
        if isinstance(node_overrides, dict):
            self._config.update(node_overrides)

        node_paths = node_config.get("paths")
        if isinstance(node_paths, dict):
            # paths는 dict merge가 아닌 단일 canonical object로 유지
            self._config["paths"] = node_paths

        return self

    def apply_executor_overrides(self) -> "ProcessorConfigBuilder":
        if self._executor_config is None:
            return self

        resolved = dict(self._config)

        max_iterations_cap = to_positive_int(get_executor_config_value(self._executor_config, "max_iterations"))
        max_recursive_cap = to_positive_int(get_executor_config_value(self._executor_config, "max_recursive_iterations"))
        caps = [cap for cap in (max_iterations_cap, max_recursive_cap) if cap is not None]
        global_iteration_cap = min(caps) if caps else None

        if self._processor_type == ProcessorType.LLM.value and global_iteration_cap is not None:
            current_max_iterations = to_positive_int(resolved.get("max_iterations"))
            resolved["max_iterations"] = (
                min(current_max_iterations, global_iteration_cap)
                if current_max_iterations is not None
                else global_iteration_cap
            )

        streaming_enabled = get_executor_config_value(self._executor_config, "streaming_enabled")
        if self._processor_type == ProcessorType.LLM.value and isinstance(streaming_enabled, bool):
            if streaming_enabled is False:
                resolved["streaming_enabled"] = False
            elif "streaming_enabled" not in resolved:
                resolved["streaming_enabled"] = True

        llm_timeout_cap = to_timeout_int(get_executor_config_value(self._executor_config, "llm_request_timeout"))
        if self._processor_type == ProcessorType.LLM.value and llm_timeout_cap is not None:
            if llm_timeout_cap == 0:
                resolved["llm_request_timeout"] = 0
            else:
                current_llm_timeout = to_positive_int(resolved.get("llm_request_timeout")) or to_positive_int(
                    resolved.get("timeout")
                )
                resolved["llm_request_timeout"] = (
                    min(current_llm_timeout, llm_timeout_cap) if current_llm_timeout is not None else llm_timeout_cap
                )

        if self._processor_type == ProcessorType.LLM.value:
            custom_settings = get_executor_custom_settings(self._executor_config)
            llm_first_chunk_timeout_cap = (
                to_positive_int(get_executor_config_value(self._executor_config, "llm_stream_first_chunk_timeout"))
                or to_positive_int(custom_settings.get("llm_stream_first_chunk_timeout"))
            )
            if llm_first_chunk_timeout_cap is not None:
                current_first_chunk_timeout = to_positive_int(resolved.get("llm_stream_first_chunk_timeout"))
                resolved["llm_stream_first_chunk_timeout"] = (
                    min(current_first_chunk_timeout, llm_first_chunk_timeout_cap)
                    if current_first_chunk_timeout is not None
                    else llm_first_chunk_timeout_cap
                )

        tool_timeout_cap = to_timeout_int(get_executor_config_value(self._executor_config, "tool_execution_timeout"))
        if self._processor_type in _TOOL_TIMEOUT_PROCESSOR_TYPES and tool_timeout_cap is not None:
            if tool_timeout_cap == 0:
                effective_tool_timeout = 0
            else:
                current_tool_timeout = to_positive_int(resolved.get("tool_execution_timeout")) or to_positive_int(
                    resolved.get("timeout")
                )
                effective_tool_timeout = (
                    min(current_tool_timeout, tool_timeout_cap) if current_tool_timeout is not None else tool_timeout_cap
                )
            resolved["tool_execution_timeout"] = effective_tool_timeout
            if self._processor_type == ProcessorType.UTCP.value and (
                "timeout" not in resolved or effective_tool_timeout == 0
            ):
                resolved["timeout"] = effective_tool_timeout

        if self._processor_type == ProcessorType.LLM.value:
            timeout_specified, executor_hitl_timeout = resolve_executor_hitl_timeout_override(self._executor_config)
            if timeout_specified:
                if executor_hitl_timeout is None:
                    resolved["hitl_timeout_seconds"] = None
                else:
                    current_hitl_timeout = to_positive_int(resolved.get("hitl_timeout_seconds")) or to_positive_int(
                        resolved.get("manual_decision_timeout")
                    )
                    resolved["hitl_timeout_seconds"] = (
                        min(current_hitl_timeout, executor_hitl_timeout)
                        if current_hitl_timeout is not None
                        else executor_hitl_timeout
                    )

        if self._processor_type not in CONTEXT_FREE_PROCESSOR_TYPES:
            streaming_chunk_size = to_positive_int(get_executor_config_value(self._executor_config, "streaming_chunk_size"))
            if streaming_chunk_size is not None and "streaming_chunk_size" not in resolved:
                resolved["streaming_chunk_size"] = streaming_chunk_size

            for debug_key in ("debug_messages", "debug_tool_calls", "debug_execution_logs"):
                debug_value = get_executor_config_value(self._executor_config, debug_key)
                if isinstance(debug_value, bool) and debug_key not in resolved:
                    resolved[debug_key] = debug_value

        self._config = resolved
        return self

    def build(self) -> dict[str, Any]:
        return dict(self._config)


def _apply_executor_config_overrides(
    config: dict[str, Any] | None,
    *,
    processor_type: str,
    executor_config: Any = None,
) -> dict[str, Any]:
    """Backward-compatible facade for legacy contract tests."""
    return (
        ProcessorConfigBuilder(processor_type=processor_type, executor_config=executor_config)
        .with_base_config(config or {})
        .apply_executor_overrides()
        .build()
    )


def _safe_getattr_without_lazy_load(obj: Any, attr_name: str, default: Any = None) -> Any:
    if obj is None:
        return default

    raw_dict = getattr(obj, "__dict__", None)
    if isinstance(raw_dict, dict) and attr_name in raw_dict:
        return raw_dict.get(attr_name)

    try:
        return getattr(obj, attr_name)
    except Exception as exc:
        # Expected for detached ORM instances whose attribute would lazy-load;
        # keep the default-return contract but leave a trace for genuine bugs.
        _module_logger.debug(
            "safe getattr fell back to default for %s.%s: %s",
            type(obj).__name__,
            attr_name,
            exc,
        )
        return default


def _extract_processor_owner_user_id(processor: Any) -> Any | None:
    """Resolve processor owner from explicit owner fields, never ORM identity."""
    if processor is None:
        return None

    if isinstance(processor, dict):
        user_id = processor.get("user_id")
        metadata = processor.get("metadata")
        config = processor.get("config")
    else:
        user_id = _safe_getattr_without_lazy_load(processor, "user_id", None)
        metadata = _safe_getattr_without_lazy_load(processor, "metadata", None)
        config = _safe_getattr_without_lazy_load(processor, "config", None)

    if user_id:
        return user_id

    if isinstance(metadata, dict) and metadata.get("user_id"):
        return metadata.get("user_id")

    if isinstance(config, dict):
        if config.get("user_id"):
            return config.get("user_id")
        nested_config = config.get("config")
        if isinstance(nested_config, dict) and nested_config.get("user_id"):
            return nested_config.get("user_id")

    return None


def _build_processor_proxy(
    processor: Any,
    *,
    processor_type: str,
    fallback_user_id: Any = None,
    fallback_ai_instance_id: Any = None,
    fallback_session_id: Any = None,
) -> SimpleNamespace:
    processor_user_id = _extract_processor_owner_user_id(processor)
    if processor_user_id is None:
        processor_user_id = fallback_user_id
    runtime_user_id = str(fallback_user_id) if fallback_user_id is not None else None
    runtime_ai_instance_id = str(fallback_ai_instance_id) if fallback_ai_instance_id is not None else None
    runtime_session_id = str(fallback_session_id) if fallback_session_id is not None else None

    raw_metadata = _safe_getattr_without_lazy_load(processor, "metadata", None)
    metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
    if processor_user_id is not None and "user_id" not in metadata:
        metadata["user_id"] = processor_user_id
    if runtime_user_id and "runtime_user_id" not in metadata:
        metadata["runtime_user_id"] = runtime_user_id
    if runtime_ai_instance_id:
        metadata.setdefault("runtime_ai_instance_id", runtime_ai_instance_id)
        metadata.setdefault("ai_instance_id", runtime_ai_instance_id)
    if runtime_session_id:
        metadata.setdefault("runtime_session_id", runtime_session_id)
        metadata.setdefault("session_id", runtime_session_id)

    raw_config = _safe_getattr_without_lazy_load(processor, "config", {})
    proxy_config = dict(raw_config) if isinstance(raw_config, dict) else {}
    if runtime_user_id and "runtime_user_id" not in proxy_config:
        proxy_config["runtime_user_id"] = runtime_user_id
    if runtime_ai_instance_id:
        proxy_config.setdefault("runtime_ai_instance_id", runtime_ai_instance_id)
        proxy_config.setdefault("ai_instance_id", runtime_ai_instance_id)
    if runtime_session_id:
        proxy_config.setdefault("runtime_session_id", runtime_session_id)
        proxy_config.setdefault("session_id", runtime_session_id)
    raw_perception_pipeline = _safe_getattr_without_lazy_load(processor, "perception_pipeline", [])
    raw_perception_config = _safe_getattr_without_lazy_load(processor, "perception_config", {})
    raw_allowed_tools = _safe_getattr_without_lazy_load(processor, "allowed_tools", [])

    return SimpleNamespace(
        processor_id=str(_safe_getattr_without_lazy_load(processor, "processor_id", "")),
        name=str(_safe_getattr_without_lazy_load(processor, "name", "unknown")),
        processor_type=processor_type,
        config=proxy_config,
        perception_pipeline=list(raw_perception_pipeline) if isinstance(raw_perception_pipeline, (list, tuple)) else [],
        perception_config=dict(raw_perception_config) if isinstance(raw_perception_config, dict) else {},
        allowed_tools=list(raw_allowed_tools) if isinstance(raw_allowed_tools, (list, tuple, set)) else [],
        exclude_from_final_context=bool(_safe_getattr_without_lazy_load(processor, "exclude_from_final_context", False)),
        category=str(_safe_getattr_without_lazy_load(processor, "category", "")),
        user_id=processor_user_id,
        runtime_user_id=runtime_user_id,
        metadata=metadata,
    )


class ProcessorRouter:
    """
    프로세서 타입별로 실행을 라우팅하는 순수 라우터

    ProcessorUnit의 processor_type에 따라 적절한 실행기로 전달
    """

    def __init__(
        self, db=None, user=None, session_id=None, ai_instance_id=None, execution_log_service=None, registry=None
    ):
        self.db = db
        self.user = user
        self.session_id = session_id
        self.ai_instance_id = ai_instance_id
        self.execution_log_service = execution_log_service
        self.registry = registry or ProcessorTypeRegistry()

    async def stream_with_context(
        self,
        processor,
        input_text: Any,  # str 또는 List (멀티모달)
        context: str | Any,
        execution_logs: list,
        step: int = 1,
        total_steps: int = 1,
        **kwargs,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        프로세서 실행 (타입별 라우팅)

        Args:
            processor: ProcessorUnit 인스턴스
            input_text: 입력 텍스트 또는 멀티모달 리스트
            context: 컨텍스트 (텍스트 또는 BuildContextResponse)
            execution_logs: 실행 로그
            step: 현재 단계
            total_steps: 전체 단계
            **kwargs: 추가 매개변수
        """
        user_id_raw = extract_user_id_candidate(self.user)
        user_id = str(user_id_raw) if user_id_raw is not None else None
        logger = get_context_logger(
            __name__, session_id=self.session_id, ai_instance_id=self.ai_instance_id, user_id=user_id
        )

        # 성능 측정 (DEBUG 레벨)
        t_start = time.perf_counter()

        # 프로세서 타입 확인
        raw_processor_type = processor.processor_type
        try:
            processor_type = normalize_processor_type(raw_processor_type, fallback=_DEFAULT_PROCESSOR_TYPE)
        except ProcessorTypeNormalizationError as exc:
            logger.error("Invalid processor type alias: %s", raw_processor_type)
            yield {"event": "error", "data": {"message": str(exc)}}
            return
        logger.info(f"Routing to type: {processor_type}")

        # 타입별 실행기 가져오기
        t_registry_start = time.perf_counter()
        create_executor = getattr(self.registry, "create", None)
        if not callable(create_executor):
            raise TypeError("ProcessorRouter registry must implement create(type_name)")
        try:
            type_executor = create_executor(processor_type)
        except ProcessorTypeNotFoundError:
            logger.error("Unknown processor type: %s", processor_type)
            yield {"event": "error", "data": {"message": f"Unknown processor type: {processor_type}"}}
            return
        t_registry = (time.perf_counter() - t_registry_start) * 1000
        logger.debug(f"⏱️ [PERF] Registry lookup: {t_registry:.2f}ms")

        logger.info(f"Using {processor_type} type executor")

        # 입력 데이터 준비
        t_input_start = time.perf_counter()
        # multimodal_content가 kwargs에 있으면 우선 사용 (ProcessorRunner에서 전달)
        multimodal_from_kwargs = kwargs.get("multimodal_content")

        logger.debug(f"multimodal_from_kwargs: {multimodal_from_kwargs is not None}")
        if multimodal_from_kwargs:
            logger.debug(f"Setting multimodal_content with {len(multimodal_from_kwargs)} parts")

        if processor_type == ProcessorType.SYSTEM_ONE.value:
            # Evaluation state is not a chat message or multimodal prompt.
            input_data = {"state": input_text}
        elif multimodal_from_kwargs:
            # ProcessorRunner에서 multimodal_content를 이미 빌드해서 전달한 경우
            input_data = {
                "text": input_text if isinstance(input_text, str) else "",
                "multimodal_content": multimodal_from_kwargs,
            }
        elif isinstance(input_text, list):
            # 텍스트 부분 추출 (필요한 경우를 위해)
            text_parts = []
            for part in input_text:
                if isinstance(part, dict) and part.get("type") == "text":
                    text_parts.append(part.get("text", ""))
            text_only = " ".join(text_parts).strip()

            input_data = {
                "text": text_only,  # 텍스트 부분도 전달
                "multimodal_content": input_text,  # 멀티모달 리스트 전체
            }
        else:
            # 일반 텍스트
            input_data = {"text": input_text, "multimodal_content": None}

        t_input = (time.perf_counter() - t_input_start) * 1000
        logger.info(f"⏱️ [PERF] Input data preparation: {t_input:.2f}ms")

        # [✨ FIX] Detach processor from SQLAlchemy session to prevent 'MissingGreenlet' errors
        # during lazy-loading in streaming threads.
        processor_proxy = _build_processor_proxy(
            processor,
            processor_type=processor_type,
            fallback_user_id=user_id,
            fallback_ai_instance_id=self.ai_instance_id,
            fallback_session_id=self.session_id,
        )

        # 컨텍스트 준비 (multimodal_content를 context에도 포함)
        t_context_start = time.perf_counter()
        # Downstream handlers append tentative assistant turns here. Current call
        # sites only need container isolation, not deep cloning of existing log
        # entries.
        runtime_execution_logs = list(execution_logs) if isinstance(execution_logs, list) else []
        type_context = {
            "processor": processor_proxy,
            "db": self.db,
            "unit_of_work": kwargs.get("unit_of_work"),
            "user": self.user,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "context": context,
            # Keep tentative writes local to this processor execution and never
            # leak them back into the caller's graph context before node completion.
            "execution_logs": runtime_execution_logs,
            "execution_log_service": self.execution_log_service,  # 추가
            "step": step,
            "total_steps": total_steps,
            "multimodal_content": input_data.get("multimodal_content"),  # context에도 포함
            **kwargs,
        }
        t_context = (time.perf_counter() - t_context_start) * 1000
        logger.debug(f"⏱️ [PERF] Context preparation: {t_context:.2f}ms")

        # 프로세서 설정 (명시적 체이닝 기반 병합)
        t_config_start = time.perf_counter()

        base_config = getattr(type_executor, "default_config", None) or {}
        specific_config = getattr(processor, "config", None) or {}

        node_config = type_context.get("node_config") if isinstance(type_context, dict) else {}
        executor_config = kwargs.get("executor_config")

        config = (
            ProcessorConfigBuilder(processor_type=processor_type, executor_config=executor_config)
            .with_base_config(base_config)
            .with_processor_config(specific_config)
            .with_node_config(node_config)
            .apply_executor_overrides()
            .build()
        )

        # 하위 실행기에서 context 기준으로도 참조할 수 있도록 보관
        type_context["resolved_config"] = config

        t_config = (time.perf_counter() - t_config_start) * 1000
        logger.debug(f"⏱️ [PERF] Config merge: {t_config:.2f}ms")

        t_total_prep = (time.perf_counter() - t_start) * 1000
        logger.debug(f"⏱️ [PERF] TOTAL ROUTER PREP TIME: {t_total_prep:.2f}ms")

        # 타입 실행
        logger.debug(f"Executing type_executor: {type_executor.__class__.__name__}")
        if type_executor.supports_streaming():
            logger.debug("Using streaming mode")
            stream_generator = type_executor.stream(input_data=input_data, context=type_context, config=config)
            if stream_generator is None:
                logger.error(f"Processor type {processor_type} stream method returned None.")
                yield json.dumps(
                    {
                        "event": "error",
                        "data": {"message": f"Processor type {processor_type} failed to return a stream."},
                    }
                )
                return

            async for event in stream_generator:
                yield event
        else:
            result = await type_executor.execute(input_data=input_data, context=type_context, config=config)
            yield json.dumps(build_result_event(result), ensure_ascii=False)
