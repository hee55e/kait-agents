# 파일명: core/orchestration/pipeline_orchestrator.py
"""
Pipeline Orchestrator
파이프라인 실행과 프로세서 체인 관리를 담당하는 핵심 오케스트레이터
"""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.config.bootstrap import load_env
from kait_os_main.core.common.uuid_utils import resolve_user_uuid

load_env()

from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit

from .graph.events import EventType, ExecutionEvent  # noqa: F401 - re-exported for compatibility
from .pipeline_orchestrator_parts.core.events import PipelineOrchestratorEventMixin
from .pipeline_orchestrator_parts.flows.one_shot import PipelineOrchestratorOneShotMixin
from .pipeline_orchestrator_parts.flows.resume import PipelineOrchestratorResumeMixin
from .pipeline_orchestrator_parts.execution.streaming import PipelineOrchestratorStreamingMixin
from .response_builder import PipelineResponseBuilder

logger = logging.getLogger("kait_os_main.core.orchestration.pipeline_orchestrator")


class CognitiveOrchestratorService(
    PipelineOrchestratorEventMixin,
    PipelineOrchestratorStreamingMixin,
    PipelineOrchestratorResumeMixin,
    PipelineOrchestratorOneShotMixin,
):
    """
    개선된 Cognitive Orchestrator

    주요 개선사항:
    1. DB 세션을 캐시하지 않음 (메서드 파라미터로 받음)
    2. 통합 컨텍스트 빌더 사용
    3. 단순하고 명확한 구조
    4. Request-scoped execution log 사용
    """

    def __init__(self, user):
        """
        초기화 - DB 세션 없이 생성

        Args:
            user: 사용자 객체
        """
        self.user = user
        self._user_id_str = self._resolve_user_id_str(user)
        dependencies = get_orchestration_dependencies()
        self.execution_log_factory = dependencies.execution_log_factory

        self.unit_of_work = dependencies.unit_of_work
        self._processor_runner_factory = dependencies.processor_runner_factory
        logger.info("[Orchestrator] Using Request-Scoped Execution Logs (isolated per request)")

    @staticmethod
    def _resolve_user_id_str(user: Any) -> str | None:
        """Detach-safe user_id resolver."""
        resolved = resolve_user_uuid(user)
        return str(resolved) if resolved is not None else None

    def bind_user(self, user: Any) -> None:
        """요청마다 최신 user 컨텍스트를 바인딩한다."""
        self.user = user
        self._user_id_str = self._resolve_user_id_str(user)

    def _capture_authenticated_user_profile_snapshot(self) -> dict[str, Any] | None:
        """Copy the already-authenticated profile without retaining its ORM row."""

        raw_state = getattr(self.user, "__dict__", None)
        required_fields = ("full_name", "username", "description")
        if not self._user_id_str or not isinstance(raw_state, dict):
            return None
        # Do not trigger an async ORM lazy load. If auth did not materialize the
        # complete compact profile, the filter keeps its bounded DB fallback.
        if not all(field in raw_state for field in required_fields):
            return None
        return {
            "user_id": self._user_id_str,
            "full_name": raw_state.get("full_name"),
            "username": raw_state.get("username"),
            "description": raw_state.get("description"),
        }

    def _get_processor_runner(self, db, execution_log_service=None, unit_of_work=None):
        """Create a request-scoped processor runner with either a DB session or UoW."""
        if unit_of_work is None:
            return self._processor_runner_factory.create(db, self.user, execution_log_service)
        return self._processor_runner_factory.create(
            db,
            self.user,
            execution_log_service,
            unit_of_work=unit_of_work,
        )

    def _prepare_pipeline_state_with_attachments(
        self,
        pipeline_state: dict[str, Any],
        processor: ProcessorUnit,
        attachments: list | None,
        processor_names: list[str] | None = None,
    ) -> dict[str, Any]:
        """파이프라인 상태에 첨부파일 추가"""
        _ = processor
        if processor_names:
            pipeline_state["processor_list"] = processor_names
        if attachments:
            pipeline_state["attachments"] = attachments
        return pipeline_state

    def _build_final_response(self, execution_logs: list[dict[str, Any]], default_response: str) -> str:
        """
        최종 응답 생성 (PipelineResponseBuilder에 위임)
        """
        return PipelineResponseBuilder.build_final_response(execution_logs, default_response)
