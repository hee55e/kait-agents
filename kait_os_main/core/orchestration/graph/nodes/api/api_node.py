"""
API Node Executor - ProcessorRouter를 통한 HTTP 요청 노드

Tool Node와 동일한 패턴으로 ProcessorRouter를 통해 UTCP ProcessorType으로 라우팅.
이를 통해 TOOL_EVENT_CALL, TOOL_EVENT_RESULT 등 일관된 이벤트 스트리밍 제공.

사용 사례:
- 외부 REST API 호출
- Webhook 전송
- 데이터 페칭
"""

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from kait_os_main.core.common.enums import NodeType, ProcessorType
from kait_os_main.core.config import Config

from ...events import event as evt
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver
from ...internal_events import build_output_update
from ...node_types import resolve_node_type
from ...execution.context_keys import ERROR
from ...execution.context_keys import PIPELINE_RUN_CACHE
from ..base import NodeExecutor
from ..utcp_invocation import UTCPNodeInvocation
from ..validation import build_config_error_events, format_validation_errors

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def _validate_api_node_config(config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """
    API 노드 config를 검증합니다.

    Returns:
        (validated_config, error_message)
        성공 시: (validated_config_dict, None)
        실패 시: (None, error_message)
    """
    from kait_os_main.schemas.node_configs import APINodeConfig

    try:
        validated = APINodeConfig(**config)
        return validated.model_dump(), None

    except ValidationError as e:
        return None, f"API 노드 설정 오류: {format_validation_errors(e)}"
    except Exception as e:
        return None, f"API 노드 검증 중 오류: {str(e)}"


class APINodeExecutor(NodeExecutor):
    """
    API Node Executor - ProcessorRouter를 통한 HTTP 요청

    Tool Node와 동일한 패턴:
    1. TempProcessor 생성 (processor_type="utcp")
    2. ProcessorRouter.stream_with_context() 호출
    3. UTCP ProcessorType의 ad-hoc HTTP 모드 사용
    4. 모든 이벤트 패스스루

    config 구조:
    {
        "url": "https://api.example.com/endpoint/${input.id}",
        "method": "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
        "headers": {"Authorization": "Bearer ${env.API_KEY}"},
        "body": {"query": "${input}"},
        "query_params": {"limit": "10"},
        "timeout_seconds": 30,
        "response_type": "json" | "text" | "binary",
        "error_handling": "raise" | "return_error" | "retry"
    }
    """

    DEFAULT_TIMEOUT = Config.API_NODE_DEFAULT_TIMEOUT
    DEFAULT_METHOD = Config.API_NODE_DEFAULT_METHOD
    HANDLED_TYPES = {NodeType.API}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """api_node 타입 처리"""
        return resolve_node_type(node_data) == NodeType.API

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        API Node 실행 - ProcessorRouter를 통해 UTCP ProcessorType으로 라우팅.

        Tool Node와 동일한 패턴:
        1. TempProcessor 생성 (processor_type="utcp")
        2. ProcessorRouter.stream_with_context() 호출
        3. 모든 이벤트 패스스루 (TOOL_EVENT_CALL, TOOL_EVENT_RESULT 등)
        4. _internal_result에서 결과 추출
        """
        db = kwargs.get("db")
        unit_of_work = kwargs.get("unit_of_work")
        user = kwargs.get("user") or ctx.user

        node_name = self.resolve_node_name(node_data, f"API_{node_id}")
        raw_config = node_data.get("config", {})

        # ✅ Config 검증 (Pydantic)
        validated_config, validation_error = _validate_api_node_config(raw_config)

        if validation_error:
            for event in build_config_error_events(
                logger=logger,
                logger_tag="[APINode]",
                node_id=node_id,
                node_name=node_name,
                step=step,
                error_message=validation_error,
                ctx=ctx,
            ):
                yield event
            return

        # Expression 해석 컨텍스트
        resolver_context = self.build_resolver_context(
            ctx,
            step,
            {
                "env": self._get_env_variables(ctx),
                PIPELINE_RUN_CACHE: ctx.cache_dict(),
                "db": db,
                "node_id": node_id,
                "node_config": raw_config,
            },
        )

        # 검증된 설정 전체를 대상으로 Expression 해석
        resolved_config = ExpressionResolver.resolve(validated_config, resolver_context)

        url = resolved_config["url"]
        method = resolved_config["method"].upper()
        headers = resolved_config.get("headers", {})
        body = resolved_config.get("body")
        query_params = resolved_config.get("query_params", {})
        timeout_seconds = resolved_config.get("timeout_seconds", self.DEFAULT_TIMEOUT)

        # 타임아웃 정수 변환 (표현식 해석 결과가 문자열일 경우)
        if isinstance(timeout_seconds, str) and timeout_seconds.isdigit():
            timeout_seconds = int(timeout_seconds)

        logger.info("[APINode] Step %s: API Node '%s' -> %s %s", step, node_id, method, url)

        # ✅ processor_start 이벤트 (Tool Node와 동일한 패턴)
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=f"{method} {url[:50]}..." if len(url) > 50 else f"{method} {url}",
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type=ProcessorType.UTCP.value,
            sequence=ctx.next_sequence(),
        )

        api_start_time = time.perf_counter()

        try:
            utcp_config = {
                "url": url,
                "method": method,
                "headers": headers,
                "body": body,
                "params": query_params,
                "timeout": timeout_seconds,
            }
            invocation = UTCPNodeInvocation(
                node_id=node_id,
                node_name=node_name,
                description=f"API Node: {method} {url}",
                config=utcp_config,
                ctx=ctx,
                step=step,
                db=db,
                user=user,
                unit_of_work=unit_of_work,
                logger=logger,
            )
            async for event in invocation.stream():
                yield event
            if invocation.interrupted:
                return

            final_output = invocation.final_output
            result_metadata = invocation.result_metadata

            # ✅ 로그 기록
            api_log = {
                "type": "api_output",
                "node_name": node_name,
                "method": method,
                "url": url,
                "output": self.safe_truncate(final_output, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "is_user_message": False,
            }
            await ctx.add_log(api_log)

            # ✅ executed_processors에 추가 (result_metadata 포함)
            merged_metadata = {"method": method, "url": url, "node_type": "api"}
            if result_metadata:
                merged_metadata.update(result_metadata)

            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"api_{node_id}",
                    "step": step,
                    "output": self.safe_truncate(final_output, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                    "metadata": merged_metadata,
                    "config": utcp_config,
                }
            )

            # ✅ node_output 저장
            await ctx.set_node_output(node_id, final_output)
            logger.debug(
                "[APINode] Stored output for node '%s': %s",
                node_id,
                type(final_output).__name__,
            )

            api_execution_time_ms = (time.perf_counter() - api_start_time) * 1000

            # ✅ 완료 이벤트
            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                execution_time_ms=api_execution_time_ms,
                node_id=node_id,
            )

            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(final_output, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                processor_name=node_name,
                node_id=node_id,
            )

            yield build_output_update(final_output, metadata=merged_metadata)

        except Exception as exc:
            import traceback as tb

            tb_str = tb.format_exc()
            logger.error("[APINode] API request failed: %s", exc)
            logger.error("[APINode] Full traceback:\n%s", tb_str)

            error_output = {
                ERROR: True,
                "error_type": type(exc).__name__,
                "error_code": "API_REQUEST_ERROR",
                "message": str(exc),
                "traceback": tb_str[:1000],
                "method": method,
                "url": url,
                "node_id": node_id,
            }

            await ctx.set_node_output(node_id, error_output)

            yield evt.processor_error(
                step=step,
                error=str(exc),
                processor_name=node_name,
                node_id=node_id,
                error_type=type(exc).__name__,
                traceback=tb_str,
                processor_type=ProcessorType.UTCP.value,
            )
            yield build_output_update(error_output)
