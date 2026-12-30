# processor_types/utcp/utcp.py
"""
UTCP Processor Type - 통합 도구 실행 프로세서

기존 ToolProcessorType과 APIProcessorType을 통합하여
모든 실행이 UTCP 파이프라인을 거치도록 함.

사용법:
1. UTCP 도구 실행: config에 tool_name 지정
2. HTTP API 호출: config에 url, method 지정 (내부적으로 ad-hoc UTCP 생성)
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from kait_os_main.core.common.response_segments import ResponseSegmentsResolver
from kait_os_main.core.common.tool_result_summary import summarize_tool_result
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from kait_os_main.core.execution.config import DEFAULT_CONFIG
from kait_os_main.core.execution.executor_config_access import (
    get_executor_config_value,
    to_timeout_int,
)
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.schemas.node_configs import UtcpProcessorConfig
from kait_os_main.tools.tool_executor_parts.core.contracts.result_contracts import ToolExecutorContractsMixin

from ..base import ProcessorType
from ..mixins.error_handling import ErrorHandlingMixin
from .streaming import stream_utcp_execution

logger = logging.getLogger(__name__)
_RESULT_CONTRACT_INSPECTOR = ToolExecutorContractsMixin()


class UTCPProcessorType(ProcessorType, ErrorHandlingMixin):
    """
    통합 UTCP 프로세서 타입

    두 가지 모드 지원:
    1. UTCP 도구 모드: tool_name으로 등록된 UTCP 도구 실행
    2. Ad-hoc HTTP 모드: url/method로 즉석 HTTP UTCP 매뉴얼 생성 후 실행

    모든 실행이 ToolExecutorService를 거쳐 일관된 보안/권한 체계 적용.
    """

    def __init__(self):
        super().__init__()
        self._response_segments_resolver = ResponseSegmentsResolver()

    def _resolve_tool_timeout_seconds(self, config: dict[str, Any], context: dict[str, Any]) -> int | None:
        """
        Resolve effective tool timeout.
        Priority: executor_config cap/default over processor timeout; 0 means unlimited.
        """
        candidates: list[int] = []
        config_declared_unlimited = False

        for key in ("tool_execution_timeout", "timeout"):
            value = to_timeout_int(config.get(key))
            if value is None:
                continue
            if value == 0:
                config_declared_unlimited = True
                continue
            candidates.append(value)

        executor_config = context.get("executor_config") if isinstance(context, dict) else None
        if executor_config is not None:
            value = to_timeout_int(get_executor_config_value(executor_config, "tool_execution_timeout"))
            if value == 0:
                return None
            if value is not None:
                candidates.append(value)

        if candidates:
            return min(candidates)
        if config_declared_unlimited:
            return None
        default_timeout = to_timeout_int(DEFAULT_CONFIG.TOOL_EXECUTION_TIMEOUT)
        if default_timeout == 0:
            return None
        return default_timeout

    def get_required_config_keys(self) -> list[str]:
        """tool_name 또는 url 중 하나 필수 (런타임 검증)"""
        return []  # 런타임에 둘 중 하나 필수 검증

    def get_optional_config_keys(self) -> list[str]:
        """선택적 설정들"""
        return [
            # UTCP 도구 모드
            "tool_name",
            "tool_args",
            # Ad-hoc HTTP 모드
            "url",
            "method",
            "headers",
            "body",
            "body_template",
            "params",
            "api_key_env",
            "auth_type",
            # 공통
            "error_handling",  # continue, stop, retry
            "max_retries",
            "timeout",
        ]

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        UTCP 기반 도구 실행

        Args:
            input_data: 입력 데이터
            context: 실행 컨텍스트
            config: 프로세서 설정
        """
        try:
            # 1. Validate Config with Pydantic
            # Using partial validation concept by allowing extra fields in Config
            utcp_config = UtcpProcessorConfig(**config)
        except ValidationError as e:
            from ..mixins.error_handling import create_validation_error

            error = create_validation_error(
                operation_name="utcp_processor",
                error_message=f"Invalid configuration: {str(e)}",
                field_name="config",
            )
            return error.to_dict()

        tool_name = utcp_config.tool_name
        url = utcp_config.url

        if tool_name:
            # UTCP 도구 모드
            return await self._execute_utcp_tool(input_data, context, config)
        elif url:
            # Ad-hoc HTTP 모드 (URL로 즉석 UTCP 생성)
            return await self._execute_adhoc_http(input_data, context, config)

        # Should be unreachable due to Pydantic validation
        return {"error": "Invalid state"}

    async def _execute_utcp_tool(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """UTCP 등록 도구 실행"""
        tool_name = config.get("tool_name")

        # 도구 인자 준비 (ExpressionResolver 사용)
        resolve_context = context.copy()
        resolve_context["current_input"] = input_data

        # Explicit arguments (including {}) are the complete tool-call boundary.
        # Conversation envelopes remain available to expressions, not injected fields.
        if "tool_args" in config:
            tool_args = self._resolve_args(config["tool_args"], resolve_context)
        else:
            tool_args = input_data.copy() if isinstance(input_data, dict) else {}

        from kait_os_main.core.permissions.approval_policy import HITLInterrupt

        try:
            from kait_os_main.tools.tool_registry import get_utcp_manual

            manual = get_utcp_manual(tool_name)

            if not manual:
                from ..mixins.error_handling import ProcessorErrorCode, create_tool_error

                error = create_tool_error(
                    tool_name=tool_name,
                    error_message=f"Unknown tool: {tool_name}",
                    error_code=ProcessorErrorCode.EXECUTION_TOOL_NOT_FOUND,
                    recoverable=False,
                )
                return error.to_dict()

            # Canonical factory preserves the request-scoped UoW capability.
            from kait_os_main.core.execution.executor_config_access import (
                resolve_executor_authorization_document,
            )
            from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory

            executor = get_tool_executor_factory().create(
                timeout_seconds=self._resolve_tool_timeout_seconds(config, context),
                db=context.get("db"),
                user=context.get("user"),
                session_id=context.get("session_id"),
                ai_instance_id=context.get("ai_instance_id"),
                unit_of_work=context.get("unit_of_work"),
                trusted_authorization_document=resolve_executor_authorization_document(
                    context.get("executor_config")
                ),
            )

            result = await executor.execute(manual, tool_args)
            inspect_result = getattr(executor, "inspect_result_contract", None)
            inspection = (
                inspect_result(result)
                if callable(inspect_result)
                else _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(result)
            )
            if inspection.get("failed"):
                return {
                    "tool": tool_name,
                    "args": tool_args,
                    "result": inspection.get("result_dict") or result,
                    "type": SegmentType.ERROR,
                    "error": inspection.get("error_message"),
                    "error_code": inspection.get("error_code"),
                }

            return {"tool": tool_name, "args": tool_args, "result": result, "type": SegmentType.TOOL_OUTPUT}

        except HITLInterrupt:
            raise
        except Exception as e:
            logger.error(f"UTCP tool execution failed: {e}")
            return self._handle_error(tool_name, str(e), config, context)

    async def _execute_adhoc_http(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Ad-hoc HTTP 실행 (URL 기반)

        config에서 HTTP 설정을 추출하여 임시 UTCP 매뉴얼 생성 후 실행.
        기존 APIProcessorType의 기능을 UTCP 파이프라인으로 통합.
        """
        resolve_context = context.copy()
        resolve_context["current_input"] = input_data

        url = str(ExpressionResolver.resolve(config.get("url", ""), resolve_context))
        method = config.get("method", "GET").upper()

        if not url:
            from ..mixins.error_handling import create_validation_error

            error = create_validation_error(
                operation_name="adhoc_http",
                error_message="url is required",
                field_name="url",
            )
            return error.to_dict()

        # Ad-hoc UTCP 매뉴얼 생성
        adhoc_manual = self._build_adhoc_http_manual(
            url=url,
            method=method,
            config=config,
            input_data=input_data,
            resolve_context=resolve_context,
        )

        tool_name = f"adhoc_http_{uuid4().hex[:8]}"

        from kait_os_main.core.permissions.approval_policy import HITLInterrupt

        try:
            # 도구 인자 준비
            tool_args = {}

            # body/body_template 처리
            body_value = config.get("body") or config.get("body_template", {})
            if body_value:
                tool_args = self._resolve_args(body_value, resolve_context)

            # params 처리
            params = config.get("params", {})
            if params:
                resolved_params = self._resolve_args(params, resolve_context)
                tool_args.update(resolved_params)

            # Canonical factory preserves the request-scoped UoW capability.
            from kait_os_main.core.execution.executor_config_access import (
                resolve_executor_authorization_document,
            )
            from kait_os_main.core.execution.runtime_dependencies import get_tool_executor_factory

            executor = get_tool_executor_factory().create(
                timeout_seconds=self._resolve_tool_timeout_seconds(config, context),
                db=context.get("db"),
                user=context.get("user"),
                session_id=context.get("session_id"),
                ai_instance_id=context.get("ai_instance_id"),
                unit_of_work=context.get("unit_of_work"),
                trusted_authorization_document=resolve_executor_authorization_document(
                    context.get("executor_config")
                ),
            )

            result = await executor.execute(adhoc_manual, tool_args)
            inspect_result = getattr(executor, "inspect_result_contract", None)
            inspection = (
                inspect_result(result)
                if callable(inspect_result)
                else _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(result)
            )
            if inspection.get("failed"):
                return {
                    "url": url,
                    "method": method,
                    "result": inspection.get("result_dict") or result,
                    "type": SegmentType.ERROR,
                    "error": inspection.get("error_message"),
                    "error_code": inspection.get("error_code"),
                }

            return {"url": url, "method": method, "result": result, "type": SegmentType.API_RESPONSE}

        except HITLInterrupt:
            raise
        except Exception as e:
            logger.error(f"Ad-hoc HTTP execution failed: {e}")
            return self._handle_error(tool_name, str(e), config, context)

    def _build_adhoc_http_manual(
        self,
        url: str,
        method: str,
        config: dict[str, Any],
        input_data: dict[str, Any],
        resolve_context: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Ad-hoc HTTP UTCP 매뉴얼 생성

        config의 HTTP 설정을 UTCP 표준 형식으로 변환
        """
        # 헤더 준비 (호출부에서 구성한 컨텍스트를 재사용)

        headers = {}
        for key, value in config.get("headers", {}).items():
            headers[key] = str(ExpressionResolver.resolve(str(value), resolve_context))

        # API 키 처리
        import os

        if config.get("api_key_env"):
            api_key = os.getenv(config["api_key_env"])
            if api_key:
                auth_type = config.get("auth_type", "Bearer")
                headers["Authorization"] = f"{auth_type} {api_key}"

        # 기본 헤더
        if "Content-Type" not in headers:
            headers["Content-Type"] = "application/json"

        return {
            "name": f"adhoc_http_{uuid4().hex[:8]}",
            "description": f"Ad-hoc HTTP request to {url}",
            "tool_provider": {
                "provider_type": "http",
                "http_method": method,
                "url_template": url,
                "headers": headers,
                "body_template": config.get("body_template", config.get("body", {})),
                # Query mapping is explicit; the HTTP fallback filters against the
                # intentionally empty ad-hoc input schema and would discard params.
                "query_params": self._resolve_args(config.get("params", {}), resolve_context),
            },
            "inputs": {"type": "object", "properties": {}, "required": []},
        }

    def _resolve_args(self, args: Any, context: dict[str, Any]) -> Any:
        """
        인자 해석 (ExpressionResolver 위임)

        Args:
             args: 해석할 인자 (dict, list, str 등)
             context: ExpressionResolver 컨텍스트 (current_input 포함 필수)
        """
        return ExpressionResolver.resolve(args, context)

    def _handle_error(
        self, tool_name: str, error_msg: str, config: dict[str, Any], context: dict[str, Any]
    ) -> dict[str, Any]:
        """에러 처리 정책 적용 (ErrorHandlingMixin 위임)"""
        # ErrorHandlingMixin.handle_error() 사용
        return self.handle_error(
            error=Exception(error_msg),
            operation_name=tool_name,
            config=config,
            context=context,
            error_type="tool_error",
        )

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        """UTCP 도구 실행 스트리밍"""
        async for event in stream_utcp_execution(
            execute_fn=self.execute,
            resolver=self._response_segments_resolver,
            input_data=input_data,
            context=context,
            config=config,
        ):
            yield event

    @staticmethod
    def _stringify_result(value: Any) -> str:
        return summarize_tool_result(value, max_len=1000)

    def supports_streaming(self) -> bool:
        """스트리밍 지원"""
        return True

    def describe(self) -> dict[str, Any]:
        """타입 설명"""
        return {
            **super().describe(),
            "description": "통합 UTCP 프로세서 - 도구 및 HTTP API 실행",
            "features": [
                "UTCP 도구 레지스트리 통합",
                "Ad-hoc HTTP 호출 지원",
                "파라미터 템플릿 치환",
                "일관된 보안/권한 체계",
                "에러 처리 정책 (continue, stop, retry)",
            ],
            "modes": {
                "utcp_tool": "tool_name 설정으로 등록된 UTCP 도구 실행",
                "adhoc_http": "url, method 설정으로 즉석 HTTP 호출",
            },
        }
