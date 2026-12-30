"""
Sandbox Node Executor - 사용자 정의 Python 코드 노드 실행

사용자가 작성한 Python 코드를 안전한 샌드박스 환경에서 실행하여
그래프 내에서 커스텀 로직을 구현할 수 있게 합니다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.runtime.service_ports import get_python_sandbox
from kait_os_main.core.sandbox.presets import (
    PRESET_SANDBOX_NODE,
    build_sandbox_config_from_preset,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import PIPELINE_RUN_CACHE

from ...events import event as evt
from ...internal_events import build_output_update
from ...node_types import resolve_node_type
from ..base import NodeExecutor

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class SandboxNode:
    """
    샌드박스 노드의 실행 가능한 인스턴스

    Database에서 로드되거나 인라인으로 정의된 Python 코드를 실행합니다.
    """

    def __init__(self, node_type: str, config: dict[str, Any]):
        """
        Args:
            node_type: 노드 타입 (예: "sandbox_data_transformer")
            config: 노드 설정
                {
                    "implementation": {
                        "type": "python",
                        "code": "def execute(ctx, input_data, **kwargs): ..."
                    },
                    "timeout_seconds": 5,
                    "allowed_modules": [],
                    "max_memory_mb": 128
                }
        """
        self.node_type = node_type
        self.config = config

        # Implementation 추출
        implementation = config.get("implementation", {})
        if implementation.get("type") != "python":
            raise ValueError(f"Only 'python' implementation type is supported, got: {implementation.get('type')}")

        self.code = implementation.get("code", "")
        if not self.code:
            raise ValueError("Implementation code is required")

        # PythonSandbox 설정 (preset SSOT + override)
        self.sandbox_config = build_sandbox_config_from_preset(
            PRESET_SANDBOX_NODE,
            timeout_seconds=config.get("timeout_seconds"),
            allowed_modules=config.get("allowed_modules"),
            max_memory_mb=config.get("max_memory_mb"),
        )

        # Sandbox 인스턴스 생성 (profile 기반 구현체 선택)
        self.sandbox = get_python_sandbox(config=self.sandbox_config)
        logger.info(
            f"[{self.node_type}] Sandbox initialized: "
            f"timeout={self.sandbox_config.timeout_seconds}s, "
            f"modules={len(self.sandbox_config.allowed_modules)}"
        )

    async def execute(
        self,
        ctx: "ExecutionContext",
        input_data: Any,
        node_data: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        """
        샌드박스 코드 실행

        Args:
            ctx: ExecutionContext (read-only)
            input_data: 이전 노드의 출력
            node_data: 현재 노드 설정
            **kwargs: 확장용

        Returns:
            다음 노드로 전달할 데이터

        Raises:
            Exception: 실행 오류 시
        """
        logger.info(f"[{self.node_type}] Executing sandbox code")

        # ExecutionContext를 읽기 전용 dict로 변환
        # ctx가 이미 dict인 경우와 ExecutionContext 객체인 경우를 모두 처리
        if isinstance(ctx, dict):
            # 이미 dict인 경우 (unit test 등)
            ctx_dict = ctx
        else:
            # ExecutionContext 객체인 경우
            ctx_dict = {
                "session_id": str(ctx.session_id) if ctx.session_id else None,
                "user_id": str(ctx.user_id) if ctx.user_id else None,
                "ai_instance_id": str(ctx.ai_instance_id) if ctx.ai_instance_id else None,
                "step": ctx.current_step,
                "current_input": ctx.current_input,
                PIPELINE_RUN_CACHE: ctx.cache_dict(),  # _node_outputs 등 포함
                "total_steps": ctx.total_steps,
            }

        # 실행 컨텍스트 구성
        exec_context = {
            "ctx": ctx_dict,
            "input_data": input_data,
            "node_data": node_data,
        }

        # 샌드박스 실행
        try:
            sandbox_result = await self.sandbox.execute(self.code, exec_context)

            # SandboxResult 검증
            if hasattr(sandbox_result, "status"):
                # SandboxResult 객체인 경우
                if hasattr(sandbox_result, "error_message") and sandbox_result.error_message:
                    error_msg = f"Sandbox execution error: {sandbox_result.error_message}"
                    logger.error(f"[{self.node_type}] {error_msg}")
                    raise RuntimeError(error_msg)

                logger.info(f"[{self.node_type}] Execution successful (status={sandbox_result.status})")
                return sandbox_result.output
            else:
                # 예상치 못한 반환 타입
                logger.warning(f"[{self.node_type}] Unexpected result type: {type(sandbox_result)}")
                return sandbox_result

        except Exception as e:
            logger.error(f"[{self.node_type}] Execution failed: {e}")
            raise


class SandboxNodeExecutor(NodeExecutor):
    """
    Sandbox Node Executor - 샌드박스 노드 실행기

    사용자 정의 Python 코드를 안전하게 실행하는 노드 타입입니다.
    """

    HANDLED_TYPES = {NodeType.SANDBOX}

    def __init__(self):
        """초기화"""
        self.sandbox_nodes: dict[str, SandboxNode] = {}  # node_type -> SandboxNode
        logger.info("SandboxNodeExecutor initialized")

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """
        이 executor가 노드를 처리할 수 있는지 판단

        Args:
            node_data: 노드 정의

        Returns:
            True if type or node_type starts with "sandbox_"
        """
        resolved = resolve_node_type(node_data)
        if resolved == NodeType.SANDBOX:
            return True
        # 일관성: type 필드 먼저 확인 (다른 노드들과 동일), node_type은 폴백
        node_type = node_data.get("type") or node_data.get("node_type", "")
        return isinstance(node_type, str) and node_type.startswith("sandbox_")

    async def _load_sandbox_node(
        self,
        node_type: str,
        node_data: dict[str, Any],
        db: "AsyncSession" = None,
        user_id: "UUID" = None,
    ) -> None:
        """
        샌드박스 노드 동적 로딩

        우선순위:
        1. Database에서 node_type으로 조회 (사용자 노드 우선, 시스템 노드 후순위)
        2. 인라인 config (그래프 정의에 포함된 config)

        Args:
            node_type: 노드 타입
            node_data: 노드 정의 (config 포함)
            db: AsyncSession (Optional, DB 조회용)
            user_id: UUID (Optional, 사용자별 노드 조회용)
        """
        if node_type in self.sandbox_nodes:
            return  # 이미 로드됨

        logger.info(f"🔄 Dynamically loading sandbox node: {node_type}")

        try:
            config = None

            # 1. Database 조회 시도
            if db is not None:
                try:
                    from kait_os_main.crud.execution import crud_sandbox_node

                    db_node = await crud_sandbox_node.get_sandbox_node_by_type(
                        db=db, node_type=node_type, user_id=user_id
                    )
                    if db_node:
                        config = db_node.config
                        logger.info(
                            f"✅ Loaded sandbox node from DB: {node_type} (owner: {db_node.user_id or 'system'})"
                        )
                except Exception as e:
                    logger.warning(f"DB lookup failed for '{node_type}': {e}, falling back to inline config")

            # 2. 인라인 config 사용 (DB 조회 실패 또는 DB 없음)
            if config is None:
                config = node_data.get("config", {})
                if not config or not config.get("implementation"):
                    raise ValueError(
                        f"Sandbox node '{node_type}' has no implementation (DB and inline config both unavailable)"
                    )
                logger.info(f"✅ Using inline config for sandbox node: {node_type}")

            # SandboxNode 인스턴스 생성
            sandbox_node = SandboxNode(node_type=node_type, config=config)

            # 캐시에 저장
            self.sandbox_nodes[node_type] = sandbox_node

            logger.info(f"✅ Successfully loaded sandbox node: {node_type}")

        except Exception as e:
            logger.error(f"Failed to load sandbox node '{node_type}': {e}")
            raise

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: "ExecutionContext",
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        샌드박스 노드 실행

        Args:
            node_id: 노드 ID
            node_data: 노드 정의
            ctx: ExecutionContext
            step: 현재 스텝
            **kwargs: processor_map, context_builder 등

        Yields:
            SSE events 및 output_update 신호
        """
        # 일관성: type 필드 먼저 확인 (should_handle과 동일)
        node_type = node_data.get("type") or node_data.get("node_type", "unknown")
        # 일관성: node_name 추출 패턴 (다른 노드들과 동일)
        node_name = node_data.get("name") or node_data.get("label") or f"Sandbox_{node_id}"

        logger.info(f"[{node_id}] Executing sandbox node: {node_type}")

        # 시작 이벤트
        yield evt.processor_start(
            step=step,
            name=node_name,
            description=node_data.get("description", f"Sandbox: {node_type}"),
            is_terminal=self.resolve_is_terminal(node_data, fallback=(step == ctx.total_steps)),
            node_id=node_id,
            processor_type="sandbox",
            sequence=ctx.next_sequence(),
        )

        try:
            # DB와 user_id 가져오기 (있으면)
            db = kwargs.get("db")
            user_id = ctx.user_id if hasattr(ctx, "user_id") else None

            # 동적 로딩 (필요시)
            await self._load_sandbox_node(node_type, node_data, db=db, user_id=user_id)

            # SandboxNode 가져오기
            sandbox_node = self.sandbox_nodes.get(node_type)
            if not sandbox_node:
                raise ValueError(f"Sandbox node '{node_type}' not loaded")

            # 이전 노드 출력 가져오기
            node_outputs = ctx.get_node_outputs()
            input_data = node_outputs.get(ctx.current_node_id) if ctx.current_node_id else None

            # 실행 시간 측정 시작
            start_time = time.perf_counter()

            # 실행
            result = await sandbox_node.execute(
                ctx=ctx,
                input_data=input_data,
                node_data=node_data,
            )

            # 실행 시간 계산 (밀리초)
            execution_time_ms = int((time.perf_counter() - start_time) * 1000)

            # 결과 저장 (다음 노드에서 사용)
            ctx.set_node_output(node_id, result)

            logger.info(f"[{node_id}] Sandbox node execution successful (took {execution_time_ms}ms)")

            # 일관성: ctx.add_log 호출 (다른 노드들과 동일)
            # safe_truncate는 NodeExecutor 기본 클래스에서 상속
            from kait_os_main.core.config import Config

            sandbox_log = {
                "type": "sandbox_output",
                "node_name": node_name,
                "node_type": node_type,
                "input": self.safe_truncate(ctx.current_input, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                "output": self.safe_truncate(result, Config.PIPELINE_MAX_INPUT_STORAGE),
                "step": step,
                "total_steps": ctx.total_steps,
                "is_user_message": False,
            }
            await ctx.add_log(sandbox_log)

            # 일관성: ctx.add_executed_processor 호출 (다른 노드들과 동일)
            await ctx.add_executed_processor(
                {
                    "processor_name": node_name,
                    "processor_id": f"sandbox_{node_id}",
                    "step": step,
                    "output": self.safe_truncate(result, Config.PIPELINE_MAX_OUTPUT_STORAGE),
                    "metadata": {
                        "node_type": node_type,
                        "execution_time_ms": execution_time_ms,
                    },
                    "config": self.build_config_for_finalizer(node_data),
                }
            )

            # 일관성: 출력 이벤트 먼저, 완료 이벤트 나중 (다른 노드들과 동일 순서)
            yield evt.processor_output(
                step=step,
                output=self.safe_truncate(result, Config.PIPELINE_OUTPUT_PREVIEW_LENGTH),
                processor_name=node_name,
                node_id=node_id,
            )

            yield evt.processor_complete(
                step=step,
                processor_name=node_name,
                execution_time_ms=execution_time_ms,
                node_id=node_id,
            )

            # 내부 신호: 다음 노드로 전달
            yield build_output_update(
                result,
                metadata={"node_name": node_name, "node_type": node_type},
            )

        except Exception as e:
            import traceback

            error_msg = f"Sandbox node execution failed: {str(e)}"
            logger.error(f"[{node_id}] {error_msg}")
            logger.error(f"[{node_id}] Full traceback:\n{traceback.format_exc()}")

            # 에러 이벤트
            yield evt.processor_error(
                step=step,
                error=error_msg,
                processor_name=node_name,
            )

            # 일관성: 에러 시에도 output_update 발송 (다른 노드들과 동일)
            yield build_output_update(f"Sandbox 실행 오류: {e}")
