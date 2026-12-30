"""Base interface for graph node executors."""

from __future__ import annotations

import copy
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from ..execution.context_keys import RUN_CACHE_ENV_KEY

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext


class NodeExecutor(ABC):
    """Common interface for executing a graph node."""

    @abstractmethod
    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """Return True if this executor should handle the node."""

    @abstractmethod
    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """Run the node and yield SSE-compatible events."""
        yield  # pragma: no cover

    @staticmethod
    def safe_truncate(value: Any, max_len: int) -> str:
        """
        값을 안전하게 문자열로 변환하고 최대 길이로 자릅니다.
        모든 노드 실행기에서 공통으로 사용됩니다.

        Args:
            value: 변환할 값 (dict, list, bytes, str, 또는 기타)
            max_len: 최대 문자열 길이

        Returns:
            잘린 문자열
        """
        if isinstance(value, (dict, list)):
            value_str = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bytes):
            value_str = f"<binary data: {len(value)} bytes>"
        elif not isinstance(value, str):
            value_str = str(value)
        else:
            value_str = value
        return value_str[:max_len] if len(value_str) > max_len else value_str

    @staticmethod
    def resolve_node_name(node_data: dict[str, Any], fallback: str) -> str:
        """Resolve a human-friendly node name with consistent fallbacks."""
        return node_data.get("name") or node_data.get("label") or fallback

    @staticmethod
    def get_proc_attr(processor: Any, attr: str, default: Any = None) -> Any:
        """Safely get attribute from processor (supports both object and dict)."""
        if processor is None:
            return default
        if isinstance(processor, dict):
            return processor.get(attr, default)
        raw_dict = getattr(processor, "__dict__", None)
        if isinstance(raw_dict, dict) and attr in raw_dict:
            return raw_dict.get(attr, default)
        try:
            return getattr(processor, attr)
        except Exception:
            return default

    @staticmethod
    def build_resolver_context(ctx: ExecutionContext, step: int, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Build a standard expression resolver context."""
        context = {
            "current_input": ctx.current_input,
            "user_input": ctx.initial_input,
            "step": step,
            "nodes": ctx.get_node_outputs(),
        }
        if extra:
            context.update(extra)
        return context

    @staticmethod
    def resolve_is_terminal(node_data: dict[str, Any] | None, *, fallback: bool = False) -> bool:
        """Resolve node terminal flag from both snake/camel payloads with fallback."""
        if not isinstance(node_data, dict):
            return fallback

        explicit = node_data.get("is_terminal")
        if explicit is None:
            explicit = node_data.get("isTerminal")

        nested_data = node_data.get("data")
        if explicit is None and isinstance(nested_data, dict):
            explicit = nested_data.get("is_terminal")
            if explicit is None:
                explicit = nested_data.get("isTerminal")

        if explicit is None:
            return fallback
        return bool(explicit)

    @staticmethod
    def build_config_for_finalizer(
        node_data: dict[str, Any],
        processor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Finalizer 판정에 필요한 최소 config만 빌드한다.
        민감 설정(api_key 등)은 실행 스냅샷에 남기지 않는다.

        - Inline 노드: node_data를 그대로 config로 사용
        - Processor Reference 노드: processor.config + node_data.response_segments 병합

        Args:
            node_data: 그래프 노드 데이터
            processor: ProcessorUnit (있으면 Processor Reference 노드)

        Returns:
            Finalizer용 config dict
        """
        def _extract_visibility_config(source: Any) -> dict[str, Any]:
            if not isinstance(source, dict):
                return {}

            compact: dict[str, Any] = {}

            response_segments = source.get("response_segments")
            if isinstance(response_segments, dict):
                compact["response_segments"] = copy.deepcopy(response_segments)

            capture_content = source.get("capture_content_segments")
            if capture_content is not None:
                compact["capture_content_segments"] = bool(capture_content)

            visibility = source.get("context_visibility")
            if isinstance(visibility, dict):
                compact_visibility: dict[str, Any] = {}
                visibility_segments = visibility.get("response_segments")
                if isinstance(visibility_segments, dict):
                    compact_visibility["response_segments"] = copy.deepcopy(visibility_segments)
                visibility_capture = visibility.get("capture_content_segments")
                if visibility_capture is not None:
                    compact_visibility["capture_content_segments"] = bool(visibility_capture)
                if compact_visibility:
                    compact["context_visibility"] = compact_visibility

            return compact

        if processor:
            # Processor Reference: processor.config에서 Finalizer용 최소 설정만 추출
            base_config = _extract_visibility_config(NodeExecutor.get_proc_attr(processor, "config", {}) or {})
        else:
            # Inline 노드: node_data에서 Finalizer용 최소 설정만 추출
            base_config = _extract_visibility_config(node_data)

        # 그래프 노드의 response_segments가 항상 우선 (노드 수준 오버라이드)
        node_response_segments = node_data.get("response_segments")
        if node_response_segments:
            base_config["response_segments"] = copy.deepcopy(node_response_segments)

        node_capture_content = node_data.get("capture_content_segments")
        if node_capture_content is not None:
            base_config["capture_content_segments"] = bool(node_capture_content)

        return base_config

    @staticmethod
    def _get_env_variables(ctx: ExecutionContext) -> dict[str, str]:
        """
        환경 변수 가져오기 (User의 env 설정에서)
        """
        env = {}

        # ctx.user가 있으면 user_env 가져오기
        user = getattr(ctx, "user", None)
        if user:
            user_env = getattr(user, "user_env", None)
            if user_env and isinstance(user_env, dict):
                env.update(user_env)

        # run_cache에서 env 가져오기 (fallback)
        cache_env = ctx.get_cache(RUN_CACHE_ENV_KEY, {})
        if cache_env:
            env.update(cache_env)

        return env
