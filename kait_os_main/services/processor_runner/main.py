# 파일명: services/processor_runner/main.py
# ProcessorRunner Facade - ProcessorRouter로 모든 처리를 위임

import asyncio
import logging
from typing import Any
from uuid import UUID

from kait_os_main.schemas.cognitive_architecture import ProcessorUnit

logger = logging.getLogger(__name__)

# ProcessorRouter import 시도
try:
    from kait_os_main.core.execution import ProcessorRouter

    logger.debug("ProcessorRouter import successful")
except Exception as e:
    logger.error(f"ProcessorRouter import failed: {e}")
    logger.error("Import error traceback:", exc_info=True)
    raise

from kait_os_main.core.common.content import UniversalContent, to_content_parts
from kait_os_main.core.context.provider import get_context_builder_instance
from kait_os_main.utils.sse_helper import sse


class ProcessorRunnerService:
    """
    단일 프로세서 실행을 위한 Facade 서비스

    아키텍처 흐름:
    1. ContextBuilder: 모든 필터 실행 → 텍스트 파트 수집
       - 텍스트: system_prompt, user_prompt, corpus 등 → final_text_prompt

    2. MultimodalHandler: 멀티모달 통합 처리
       - pipeline_state의 첨부 파일 (사용자 업로드)
       - 모델별 이미지 최적화

    3. ProcessorRouter: 실제 프로세서 실행
       - 텍스트 컨텍스트 → 시스템 메시지
       - 멀티모달 컨텐츠 → 유저 메시지에 포함
       - ChatHistoryFilter 체크 → MessageManager로 히스토리 처리
    """

    def __init__(self, db, user, execution_log_service=None, *, unit_of_work=None):
        """
        Args:
            db: Legacy bound database session. Phase-scoped orchestration passes ``None``.
            user: Current user context.
            execution_log_service: Request-scoped execution log service.
            unit_of_work: Factory port for bounded context-build/tool DB phases.
        """
        self.db = db
        self.user = user
        self.execution_log_service = execution_log_service
        self.unit_of_work = unit_of_work
        # ContextBuilder is now retrieved globally where it is used.

    @staticmethod
    def _extract_structured_user_prompt(context: Any) -> list[dict[str, Any]] | None:
        if context is None:
            return None
        user_prompt = getattr(context, "user_prompt", None)
        if isinstance(user_prompt, list):
            return user_prompt
        if isinstance(context, dict):
            user_prompt = context.get("user_prompt")
            if isinstance(user_prompt, list):
                return user_prompt
        return None

    @classmethod
    def _has_structured_user_prompt(cls, context: Any) -> bool:
        user_prompt = cls._extract_structured_user_prompt(context)
        return isinstance(user_prompt, list) and len(user_prompt) > 0

    @staticmethod
    def _derive_multimodal_from_input_only(input_text: UniversalContent) -> list[dict[str, Any]] | None:
        """UCF 입력 자체에서만 멀티모달 파트를 추출한다 (첨부 재파싱 금지)."""
        try:
            parts = to_content_parts(input_text)
        except Exception:
            return None
        return parts if parts else None

    async def _load_executor_config(self, db, pipeline_state: dict[str, Any]):
        executor_config = pipeline_state.get("_executor_config")
        if executor_config is not None:
            return executor_config
        try:
            if self.user and getattr(self.user, "user_id", None):
                from kait_os_main.crud.user import get_user_config

                executor_config = await get_user_config(db, self.user.user_id)
        except Exception as exc:
            logger.warning("[ProcessorRunner Facade] Failed to load executor_config: %s", exc)
        if executor_config is not None:
            pipeline_state["_executor_config"] = executor_config
        return executor_config

    async def _build_context(
        self,
        *,
        db,
        context_builder,
        processor,
        pipeline_state: dict[str, Any],
        session_id: UUID,
        ai_instance_id: UUID,
    ):
        return await context_builder.build_context(
            db,
            processor=processor,
            pipeline_state=pipeline_state,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=self.user.user_id if self.user else None,
            release_read_phase_before_filter_fanout=self.unit_of_work is not None,
        )

    async def _freeze_captured_runtime_suffix(
        self,
        *,
        pipeline_state: dict[str, Any],
        session_id: UUID,
    ) -> None:
        """Write the turn-start suffix onto the pre-saved user row, once per execution.

        The build just froze it on the execution input. A turn that never reaches
        terminal persistence (cancel, error, restart orphan) would otherwise leave
        its user row without it, and the next turn's replay would diverge at that
        row and lose every cached token after it.
        """
        if getattr(self, "_runtime_suffix_frozen", False):
            return
        from kait_os_main.services.conversation.user_prompt_runtime_suffix_persistence import (
            persist_captured_user_prompt_runtime_suffix,
        )

        outcome = await persist_captured_user_prompt_runtime_suffix(
            pipeline_state=pipeline_state,
            session_id=session_id,
            execution_id=pipeline_state.get("execution_id"),
        )
        # "written" and "already_present" are settled: another node cannot improve
        # them. "skipped" (no suffix captured yet) and "error" may change on a
        # later node, so only settled outcomes stop the retry.
        if outcome in {"written", "already_present"}:
            self._runtime_suffix_frozen = True

    async def stream_processor_and_get_logs(
        self,
        processor: ProcessorUnit,
        input_text: UniversalContent,  # str 또는 List (멀티모달)
        session_id: UUID,
        ai_instance_id: UUID,
        pipeline_state: dict[str, Any],
        step: int,
        total_steps: int,
        node_config: dict[str, Any] | None = None,
    ):
        """
        단일 프로세서를 스트리밍 방식으로 실행하고 이벤트를 yield합니다.
        모든 처리를 ProcessorRouter에 위임합니다.

        Args:
            processor: 실행할 프로세서
            input_text: 입력 텍스트 또는 멀티모달 리스트
            session_id: 세션 ID
            ai_instance_id: AI 인스턴스 ID
            pipeline_state: 파이프라인 상태 정보
            step: 현재 단계 번호
            total_steps: 전체 단계 수


        Yields:
            JSON 형식의 이벤트 스트림
        """
        # execution_logs 가져오기
        execution_logs = pipeline_state.get("execution_logs", [])

        # Support both object and dict processor
        def _get_proc_attr(attr, default=None):
            if isinstance(processor, dict):
                return processor.get(attr, default)
            if processor is None:
                return default

            # Prefer already-loaded state to avoid triggering async lazy-load paths
            # (can raise MissingGreenlet after shared-session rollback/expire).
            raw_dict = getattr(processor, "__dict__", None)
            if isinstance(raw_dict, dict) and attr in raw_dict:
                return raw_dict.get(attr, default)
            try:
                return getattr(processor, attr)
            except Exception as exc:
                logger.debug(
                    "[ProcessorRunner Facade] Failed to read processor.%s safely; using default: %s",
                    attr,
                    exc,
                )
                return default

        processor_name = _get_proc_attr("name", "unknown")
        logger.debug(f"[ProcessorRunner Facade] Starting processor: {processor_name}")
        logger.debug(f"[ProcessorRunner Facade] Pipeline state keys: {list(pipeline_state.keys())}")
        logger.debug(f"[ProcessorRunner Facade] World session ID: {pipeline_state.get('world_session_id')}")
        logger.info(f"[ProcessorRunner Facade] Delegating to ProcessorRouter for {processor_name}")

        try:
            from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES

            if _get_proc_attr("processor_type") in CONTEXT_FREE_PROCESSOR_TYPES:
                # System One and external harnesses consume the current graph value
                # only. Never assemble/export LLM history or perception filters here.
                # Their own loops still need the execution identity (pipeline_state)
                # and executor policy so bound tools run through the ordinary gate.
                if self.unit_of_work is None:
                    executor_config = await self._load_executor_config(self.db, pipeline_state)
                else:
                    executor_config = pipeline_state.get("_executor_config")
                    if executor_config is None and self.user and getattr(self.user, "user_id", None):
                        async with self.unit_of_work.open("processor.executor_config") as config_db:
                            executor_config = await self._load_executor_config(config_db, pipeline_state)
                processor_router = ProcessorRouter(
                    db=None if self.unit_of_work is not None else self.db,
                    user=self.user,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    execution_log_service=self.execution_log_service,
                )
                async for event in processor_router.stream_with_context(
                    processor=processor,
                    input_text=input_text,
                    context=None,
                    execution_logs=[],
                    step=step,
                    total_steps=total_steps,
                    pipeline_state=pipeline_state,
                    node_config=node_config,
                    executor_config=executor_config,
                    unit_of_work=self.unit_of_work,
                ):
                    yield event
                return

            # [RE-ARCHITECTED]
            # ProcessorRunner는 컨텍스트 내용을 결정하지 않고 완전한 pipeline_state를
            # ContextBuilder에 전달한다. DB 연산만 phase-scoped UoW가 소유한다.
            context_builder = get_context_builder_instance()
            if context_builder is None:
                raise RuntimeError(
                    "ContextBuilder is not initialized. "
                    "Initialize it during startup before processor execution."
                )

            if self.unit_of_work is None:
                executor_config = await self._load_executor_config(self.db, pipeline_state)
                context = await self._build_context(
                    db=self.db,
                    context_builder=context_builder,
                    processor=processor,
                    pipeline_state=pipeline_state,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                )
            else:
                executor_config = pipeline_state.get("_executor_config")
                if executor_config is None and self.user and getattr(self.user, "user_id", None):
                    async with self.unit_of_work.open("processor.executor_config") as config_db:
                        executor_config = await self._load_executor_config(config_db, pipeline_state)
                async with self.unit_of_work.open("processor.context_build") as context_db:
                    context = await self._build_context(
                        db=context_db,
                        context_builder=context_builder,
                        processor=processor,
                        pipeline_state=pipeline_state,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                    )

            # The build froze this turn's runtime suffix on the execution input.
            # Freeze it onto the pre-saved user row now: a turn that never reaches
            # terminal persistence (cancel, error, restart orphan) would otherwise
            # leave the row without it and the next turn's replay would diverge.
            await self._freeze_captured_runtime_suffix(
                pipeline_state=pipeline_state,
                session_id=session_id,
            )

            # Provider/recursion phases must not retain the context-build session.
            processor_router = ProcessorRouter(
                db=None if self.unit_of_work is not None else self.db,
                user=self.user,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                execution_log_service=self.execution_log_service,
            )

            if executor_config and self.execution_log_service and hasattr(self.execution_log_service, "set_limits"):
                self.execution_log_service.set_limits(
                    max_log_summary_length=getattr(executor_config, "max_log_summary_length", None)
                )

            # 2. 멀티모달 컨텐츠 구성
            #    중복 파싱 제거 원칙: ProcessorRunner는 첨부 파싱/변환을 수행하지 않는다.
            #    필요한 경우 현재 입력(UCF)에서만 파트를 추출해 전달한다.
            multimodal_content = None
            if not self._has_structured_user_prompt(context):
                multimodal_content = self._derive_multimodal_from_input_only(input_text)
                if multimodal_content:
                    logger.info(
                        "[ProcessorRunner Facade] Using input-derived multimodal content (%d parts) without attachment re-parse",
                        len(multimodal_content),
                    )
            else:
                logger.info(
                    "[ProcessorRunner Facade] Structured user_prompt present - skipping secondary multimodal derivation"
                )

            # [DEBUG LOGGING]
            logger.info("--- DEBUG: processor_runner --- ")
            if multimodal_content:
                logger.info(f"multimodal_content contains {len(multimodal_content)} parts.")
                for i, part in enumerate(multimodal_content):
                    part_type = part.get("type")
                    if part_type == "text":
                        logger.info(f"  Part {i}: type=text, text_length={len(part.get('text', ''))}")
                    elif part_type == "image_url":
                        url = part.get("image_url", {}).get("url", "")
                        logger.info(f"  Part {i}: type=image_url, url_length={len(url)}")
                    else:
                        logger.info(f"  Part {i}: type={part_type}")
            else:
                logger.info("multimodal_content is None or empty.")
            logger.info("--- END DEBUG: processor_runner ---")

            # input_text에서 텍스트를 안전하게 추출
            from kait_os_main.core.common.content import extract_text

            text_for_router = extract_text(input_text)

            # 3. ProcessorRouter로 실행
            async for event in processor_router.stream_with_context(
                processor=processor,
                input_text=text_for_router,
                context=context,
                execution_logs=execution_logs,
                step=step,
                total_steps=total_steps,
                multimodal_content=multimodal_content,
                pipeline_state=pipeline_state,
                node_config=node_config,
                executor_config=executor_config,

                unit_of_work=self.unit_of_work,
            ):
                yield event
        except asyncio.CancelledError:
            logger.info(f"[ProcessorRunner] Processing cancelled for {processor_name}")
            raise
        except Exception as e:
            logger.error(f"💥💥💥 [ProcessorRunner] Exception in stream_processor_and_get_logs: {e}")
            logger.error(f"💥💥💥 [ProcessorRunner] Exception type: {type(e)}")
            logger.error("💥💥💥 [ProcessorRunner] Traceback:", exc_info=True)
            # Re-raise to see the actual error
            raise

    async def run_processor_and_get_logs(
        self,
        processor: ProcessorUnit,
        input_text: UniversalContent,  # str 또는 List (멀티모달)
        session_id: UUID,
        ai_instance_id: UUID,
        pipeline_state: dict[str, Any],
        node_config: dict[str, Any] | None = None,
    ):
        """
        비스트리밍 모드로 프로세서를 실행합니다.
        (하위 호환성을 위해 유지, 실제로는 스트리밍을 내부적으로 처리)

        Returns:
            final_output only
        """
        final_output = ""

        # 스트리밍 실행하면서 결과 수집
        async for event in self.stream_processor_and_get_logs(
            processor=processor,
            input_text=input_text,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            pipeline_state=pipeline_state,
            step=1,
            total_steps=1,
            node_config=node_config,
        ):
            try:
                event_data = sse.parse_event_data(event)
                if not isinstance(event_data, dict):
                    continue
                if event_data.get("event") == "_internal_result":
                    data = event_data.get("data", {})
                    output = data.get("output", "")

                    # 구조화된 출력 처리
                    if isinstance(output, dict) and ("content" in output or "text" in output):
                        content_value = output.get("content")
                        text_value = output.get("text", "")
                        final_output = content_value if content_value not in (None, "", []) else text_value
                    else:
                        final_output = output

            except Exception as e:
                logger.debug(f"Failed to extract output from result: {e}")

        return final_output
