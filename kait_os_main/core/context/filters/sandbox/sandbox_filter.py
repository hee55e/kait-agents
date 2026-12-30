"""
SandboxContextFilter - JSON으로 정의된 Python 코드를 샌드박스에서 실행하는 필터

사용자가 JSON으로 필터를 정의하면, 이 클래스가 런타임 Sandbox Provider 계약을 통해
코드를 안전하게 실행하여 ContextPart를 생성합니다.
"""

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.base import ContextFilter
from kait_os_main.core.runtime.service_ports import get_python_sandbox
from kait_os_main.core.sandbox.base import SandboxStatus
from kait_os_main.core.sandbox.presets import (
    PRESET_SANDBOX_FILTER,
    build_sandbox_config_from_preset,
)
from kait_os_main.schemas.context import ContextPart

from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


class SandboxContextFilter(ContextFilter):
    """
    JSON으로 정의된 Python 코드를 샌드박스에서 실행하는 필터

    특징:
    - Sandbox Provider 기반 실행
    - 타임아웃, 메모리 제한
    - 허용 모듈 화이트리스트
    - Fail gracefully (필터 실패해도 전체 실행 계속)
    """

    filter_type = "sandbox"
    requires_database = False

    def __init__(self, db_connection, filter_definition: dict[str, Any]):
        """
        초기화

        Args:
            db_connection: 데이터베이스 연결
            filter_definition: 필터 정의 (Database ContextFilter.config 내용)
                {
                    "implementation": {
                        "type": "python",
                        "code": "def apply(**kwargs): ...\\nresult = apply(**kwargs)"
                    },
                    "timeout_seconds": 5,
                    "allowed_modules": ["json", "datetime"],
                    "max_memory_mb": 128
                }
        """
        super().__init__(db_connection)

        self.definition = filter_definition
        self.filter_type = filter_definition.get("filter_type", self.filter_type)

        # Implementation 추출
        implementation = filter_definition.get("implementation", {})
        if implementation.get("type") != "python":
            raise ValueError(f"Only 'python' implementation type is supported, got: {implementation.get('type')}")

        self.code = implementation.get("code", "")
        if not self.code:
            raise ValueError("Implementation code is required")

        # PythonSandbox 설정 (preset SSOT + override)
        config_dict = filter_definition
        self.sandbox_config = build_sandbox_config_from_preset(
            PRESET_SANDBOX_FILTER,
            timeout_seconds=config_dict.get("timeout_seconds"),
            allowed_modules=config_dict.get("allowed_modules"),
            max_memory_mb=config_dict.get("max_memory_mb"),
        )

        # Sandbox 인스턴스 생성 (profile 기반 구현체 선택)
        self.sandbox = get_python_sandbox(config=self.sandbox_config)
        logger.info(
            f"[{self.filter_type}] Sandbox initialized: timeout={self.sandbox_config.timeout_seconds}s, "
            f"modules={len(self.sandbox_config.allowed_modules)}"
        )

    async def apply(
        self,
        session_id: UUID | None = None,
        user_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        perception_config: dict[str, Any] | None = None,
        pipeline_state: dict[str, Any] | None = None,
        attachments_current: list[dict[str, Any]] | None = None,
        **kwargs,
    ) -> list[ContextPart]:
        """
        샌드박스에서 필터 코드 실행

        Args:
            session_id: 세션 ID
            user_id: 사용자 ID
            ai_instance_id: AI 인스턴스 ID
            perception_config: 인식 설정
            pipeline_state: 파이프라인 상태 (read-only)
            attachments_current: 현재 첨부파일 (메타데이터만)
            **kwargs: 추가 파라미터

        Returns:
            List[ContextPart]: 생성된 컨텍스트 파트 리스트
        """
        logger.info(
            f"[{self.filter_type}] ===== SANDBOX FILTER APPLY CALLED ===== session_id={session_id}, user_id={user_id}"
        )
        try:
            # 안전한 컨텍스트 준비
            context = self._prepare_safe_context(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                perception_config=perception_config,
                pipeline_state=pipeline_state,
                attachments_current=attachments_current,
                **kwargs,
            )

            logger.debug(f"[{self.filter_type}] Executing sandbox filter with context keys: {list(context.keys())}")

            # 샌드박스 실행
            result = await self.sandbox.execute(self.code, context)

            # 실행 결과 확인
            if result.status == SandboxStatus.SUCCESS:
                logger.info(f"[{self.filter_type}] Sandbox execution successful in {result.execution_time_ms:.1f}ms")
                logger.info(f"[{self.filter_type}] Output type: {type(result.output)}, Output: {result.output}")

                # stdout가 있으면 로깅 (디버깅용)
                if result.stdout:
                    logger.debug(f"[{self.filter_type}] stdout: {result.stdout}")

                # 결과 파싱
                parsed = self._parse_result(result.output)
                logger.info(f"[{self.filter_type}] Parsed {len(parsed)} ContextParts: {[p.type for p in parsed]}")
                return parsed

            elif result.status == SandboxStatus.TIMEOUT:
                logger.warning(f"[{self.filter_type}] Sandbox timeout after {self.sandbox_config.timeout_seconds}s")
                return []

            elif result.status == SandboxStatus.PERMISSION_DENIED:
                logger.error(f"[{self.filter_type}] Permission denied: {result.error_message}")
                return []

            else:
                # EXECUTION_ERROR
                logger.error(f"[{self.filter_type}] Sandbox execution error: {result.error_message}")
                if result.stderr:
                    logger.error(f"[{self.filter_type}] stderr: {result.stderr}")
                return []

        except Exception as e:
            # 예상치 못한 에러 - Fail gracefully
            logger.error(f"[{self.filter_type}] Unexpected error during sandbox execution: {e}", exc_info=True)
            return []

    def _prepare_safe_context(
        self,
        session_id: UUID | None,
        user_id: UUID | None,
        ai_instance_id: UUID | None,
        perception_config: dict[str, Any] | None,
        pipeline_state: dict[str, Any] | None,
        attachments_current: list[dict[str, Any]] | None,
        **kwargs,
    ) -> dict[str, Any]:
        """
        안전한 컨텍스트 준비

        보안 원칙:
        - UUID는 문자열로 변환 (직접 객체 전달 방지)
        - Dict는 복사본 전달 (read-only)
        - db는 전달하지 않음 (SQL injection 방지)
        - 첨부파일은 메타데이터만 (content_base64 제외)

        Returns:
            안전한 컨텍스트 dict
        """
        context = {}

        # UUID → 문자열 변환
        if session_id:
            context["session_id"] = str(session_id)
        if user_id:
            context["user_id"] = str(user_id)
        if ai_instance_id:
            context["ai_instance_id"] = str(ai_instance_id)

        # Dict 복사 (read-only)
        if perception_config:
            context["perception_config"] = clone_json_value(perception_config)

        if pipeline_state:
            # pipeline_state는 크기가 클 수 있으므로 필요한 부분만 복사
            safe_state = {}
            for key in ["original_user_input", "input_type", "conversation_timestamps"]:
                if key in pipeline_state:
                    safe_state[key] = clone_json_value(pipeline_state[key])
            context["pipeline_state"] = safe_state

        # 첨부파일 메타데이터만 (content_base64 제외)
        if attachments_current:
            safe_attachments = []
            for att in attachments_current:
                safe_att = {"filename": att.get("filename"), "mime_type": att.get("mime_type"), "size": att.get("size")}
                safe_attachments.append(safe_att)
            context["attachments_current"] = safe_attachments

        # 추가 kwargs (안전한 것만)
        for key, value in kwargs.items():
            if key not in ["db", "db_session"]:  # db 관련은 제외
                if isinstance(value, (str, int, float, bool, list, dict)):
                    context[key] = clone_json_value(value)

        return context

    def _parse_result(self, output: Any) -> list[ContextPart]:
        """
        샌드박스 출력 → ContextPart 리스트 변환

        예상 출력 형식:
        [
            {"type": "system_prompt", "content": "...", "metadata": {...}},
            {"type": "user_prompt", "content": [...]}
        ]

        Args:
            output: 샌드박스 실행 결과

        Returns:
            List[ContextPart]
        """
        if not output:
            return []

        # 리스트가 아니면 리스트로 감싸기
        if not isinstance(output, list):
            output = [output]

        context_parts = []

        for item in output:
            try:
                if isinstance(item, dict):
                    # Dict → ContextPart 변환
                    context_parts.append(ContextPart(**item))
                elif isinstance(item, ContextPart):
                    # 이미 ContextPart인 경우
                    context_parts.append(item)
                else:
                    # 다른 타입은 텍스트로 변환
                    logger.warning(f"[{self.filter_type}] Unexpected output type: {type(item)}, converting to text")
                    context_parts.append(ContextPart(type="system_prompt", content=str(item)))
            except Exception as e:
                logger.error(f"[{self.filter_type}] Failed to parse output item: {e}")
                continue

        logger.debug(f"[{self.filter_type}] Parsed {len(context_parts)} context parts from output")
        return context_parts
