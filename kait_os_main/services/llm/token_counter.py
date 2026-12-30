# 파일명: services/token_counter.py
"""
단순한 토큰 카운터 - "프로세서가 보는 모든 것 = 토큰"

핵심 원칙:
1. processor_id + session_id = 모든 컨텍스트가 결정됨
2. 프로세서가 실제로 보는 텍스트를 그대로 카운팅
3. 복잡한 분류나 breakdown 없이 총량만
"""

import json
import logging
import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import tiktoken

from kait_os_main.schemas.message import Message
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter

logger = logging.getLogger(__name__)


class TokenCounter:
    """
    심플한 토큰 카운터
    프로세서가 보는 모든 것을 그대로 카운팅
    """

    # 기본 컨텍스트 창 크기 (실제 제한은 API가 관리)
    DEFAULT_CONTEXT_LIMIT = 128000  # 대부분의 최신 모델 기준

    # 토큰 인코딩 (대략적인 추정용)
    # 정확한 토큰 카운팅은 각 제공자의 API를 사용해야 함
    DEFAULT_ENCODING = "cl100k_base"
    ALTERNATIVE_ENCODING = "o200k_base"  # 새로운 OpenAI 모델용

    def __init__(self):
        """토큰 카운터 초기화"""
        self.encoders = {}
        self._init_encoders()

    def _init_encoders(self):
        """인코더 초기화"""
        try:
            # 기본 인코더 로드
            self.encoders[self.DEFAULT_ENCODING] = tiktoken.get_encoding(self.DEFAULT_ENCODING)

            # 대체 인코더 시도 (있으면 사용, 없으면 기본값)
            try:
                self.encoders[self.ALTERNATIVE_ENCODING] = tiktoken.get_encoding(self.ALTERNATIVE_ENCODING)
            except Exception as e:
                self.encoders[self.ALTERNATIVE_ENCODING] = self.encoders[self.DEFAULT_ENCODING]
                logger.debug(f"{self.ALTERNATIVE_ENCODING} not available ({e}), using {self.DEFAULT_ENCODING}")
        except Exception as e:
            logger.error(f"Failed to initialize token encoders: {e}")

    def get_encoder_for_model(self, model_name: str = None):
        """토큰 인코더 반환 (대략적인 추정용)"""
        # o200k_base를 지원하는 최신 OpenAI 모델들
        if model_name and any(x in model_name.lower() for x in ["gpt-4o", "o1"]):
            return self.encoders.get(self.ALTERNATIVE_ENCODING, self.encoders.get(self.DEFAULT_ENCODING))

        # 기본 인코더 반환 (모든 모델에 대략적으로 적용)
        return self.encoders.get(self.DEFAULT_ENCODING)

    def count_tokens(self, text: str | list | dict, model_name: str = None) -> int:
        """
        텍스트의 토큰 수 계산

        Args:
            text: 토큰을 계산할 텍스트 (문자열, 리스트, 딕셔너리)
            model_name: 사용 중인 모델 이름

        Returns:
            토큰 수
        """
        try:
            encoder = self.get_encoder_for_model(model_name)
            if not encoder:
                # 인코더가 없으면 대략적인 추정 (4자 = 1토큰)
                if isinstance(text, str):
                    return len(text) // 4
                return 0

            # 텍스트 타입에 따른 처리
            if isinstance(text, str):
                return len(encoder.encode(text))
            elif isinstance(text, list):
                # 리스트의 각 요소를 문자열로 변환 후 계산
                total = 0
                for item in text:
                    if isinstance(item, str):
                        total += len(encoder.encode(item))
                    elif isinstance(item, dict):
                        total += len(encoder.encode(json.dumps(item, ensure_ascii=False)))
                return total
            elif isinstance(text, dict):
                # 딕셔너리를 JSON 문자열로 변환 후 계산
                return len(encoder.encode(json.dumps(text, ensure_ascii=False)))
            else:
                return 0

        except Exception as e:
            logger.error(f"Error counting tokens: {e}")
            # 에러 시 대략적인 추정
            if isinstance(text, str):
                return len(text) // 4
            return 0

    def get_context_limit(self, model_name: str = None) -> int:
        """
        기본 컨텍스트 창 크기 반환
        실제 제한은 API가 관리하므로 이는 추정치임

        Args:
            model_name: 모델 이름 (현재 사용하지 않음)

        Returns:
            기본 컨텍스트 창 크기 (토큰)
        """
        # 모든 모델에 대해 충분히 큰 기본값 사용
        # 실제 제한은 API 에러로 확인
        return self.DEFAULT_CONTEXT_LIMIT

    def calculate_usage_ratio(self, used_tokens: int, model_name: str) -> float:
        """
        컨텍스트 사용률 계산

        Args:
            used_tokens: 사용된 토큰 수
            model_name: 모델 이름

        Returns:
            사용률 (0.0 ~ 1.0)
        """
        limit = self.get_context_limit(model_name)
        if limit > 0:
            return min(used_tokens / limit, 1.0)
        return 0.0

    async def count_processor_tokens(self, processor_id: UUID, session_id: UUID, db=None) -> int:
        """
        프로세서가 보는 모든 것의 토큰 수

        processor_id + session_id = 전체 컨텍스트 결정

        Returns:
            총 토큰 수 (분류 없이)
        """
        logger.info("=== count_processor_tokens START ===")
        logger.info(f"processor_id: {processor_id}, session_id: {session_id}, db: {db is not None}")

        if not db:
            logger.warning("No database connection provided")
            return 0

        try:
            # 1. 프로세서 정보 가져오기 (user_id 파라미터 제거)
            from sqlalchemy import select

            from kait_os_main.db_models.cognitive_architecture import ProcessorUnit as ProcessorModel

            logger.info(f"Fetching processor {processor_id}")

            # 직접 쿼리로 프로세서 가져오기
            query = select(ProcessorModel).where(ProcessorModel.processor_id == processor_id)
            result = await db.execute(query)
            processor = result.scalar_one_or_none()

            if not processor:
                logger.warning(f"Processor {processor_id} not found")
                return 0

            logger.debug(f"Found processor: {processor.name}")

            # 2. 프로세서가 보는 메시지 컨텍스트 구성
            #    - 1순위: ContextBuilder + ContextManager (런타임과 동일 경로)
            #    - 폴백: 세션 메시지 기반 재구성
            prompt_messages = await self._build_messages_from_context_builder(
                processor=processor,
                session_id=session_id,
                db=db,
            )
            if not prompt_messages:
                prompt_messages = await self._build_processor_messages(processor, session_id, db)

            # 런타임과 동일하게 입력 토큰 버짓을 적용한 뒤 카운팅
            try:
                from kait_os_main.core.execution.processor_types.llm.budget import TokenBudgetManager

                processor_config = processor.config if isinstance(processor.config, dict) else {}
                budget_manager = TokenBudgetManager()
                budget_manager.enforce_input_token_budget(
                    messages=prompt_messages,
                    model_name=processor_config.get("model", "gpt-4"),
                    processor_name=getattr(processor, "name", "unknown"),
                    processor_config=processor_config,
                )
            except Exception as exc:
                logger.warning("[TokenCounter] Budget enforcement skipped in count_processor_tokens: %s", exc)

            logger.info("Built prompt messages: %s", len(prompt_messages))

            # 3. 토큰 카운팅 (메시지 단위)
            model_name = processor.config.get("model", "gpt-4") if processor.config else "gpt-4"
            prompt_counter = PromptTokenCounter(model=model_name)
            token_count = int(prompt_counter.count_messages_tokens(prompt_messages))

            logger.info(f"=== count_processor_tokens END: {token_count} tokens ===")
            return token_count

        except Exception as e:
            logger.error(f"Error counting processor tokens: {e}", exc_info=True)
            return 0

    async def _build_messages_from_context_builder(self, *, processor: Any, session_id: UUID, db: Any) -> list[Message]:
        """
        ContextBuilder + ContextManager를 사용해 런타임과 동일한 메시지 조립 경로를 재사용.
        초기화되지 않았거나 실패 시 빈 리스트를 반환해 폴백 경로로 넘깁니다.
        """
        try:
            from kait_os_main.core.context.provider import require_context_builder_instance
            from kait_os_main.core.execution.processor_types.llm.context import ContextManager
        except Exception as exc:
            logger.debug("Context builder components unavailable: %s", exc)
            return []

        try:
            context_builder = require_context_builder_instance()
        except Exception as exc:
            logger.debug("ContextBuilder not initialized; using fallback messages: %s", exc)
            return []

        pipeline_state = {
            "session_id": session_id,
            "ai_instance_id": getattr(processor, "ai_instance_id", None),
            "current_input": "",
            "original_user_input": "",
            "previous_output": "",
            "execution_logs": [],
            "current_step": 1,
            "total_steps": 1,
        }
        try:
            context_payload = await context_builder.build_context(
                db_session=db,
                processor=processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                ai_instance_id=getattr(processor, "ai_instance_id", None),
                user_id=getattr(processor, "user_id", None),
            )
            llm_config = SimpleNamespace(system_prompt=((getattr(processor, "config", None) or {}).get("system_prompt", "")))
            messages, _ = ContextManager().assemble_messages(
                context_payload=context_payload,
                llm_config=llm_config,
                input_text="",
                multimodal_content=None,
                llm_instance_config=None,
            )
            return messages or []
        except Exception as exc:
            logger.warning(
                "[TokenCounter] ContextBuilder path failed; using fallback session-message path: %s",
                exc,
            )
            return []

    @staticmethod
    def _resolve_history_limit(processor: Any) -> int | None:
        history_limit = None
        perception_config = getattr(processor, "perception_config", None)
        if isinstance(perception_config, dict):
            limit_candidate = perception_config.get("history_limit")
            if isinstance(limit_candidate, int) and limit_candidate > 0:
                history_limit = limit_candidate
        elif hasattr(perception_config, "history_limit"):
            limit_candidate = getattr(perception_config, "history_limit")
            if isinstance(limit_candidate, int) and limit_candidate > 0:
                history_limit = limit_candidate
        return history_limit

    @staticmethod
    def _chat_row_to_message(msg: Any) -> Message | None:
        sender = str(getattr(msg, "sender_type", "") or "").lower()
        content = getattr(msg, "content", None)
        if content is None:
            content = ""

        if sender == "user":
            return Message.user(content)
        if sender in {"tool", "function"}:
            tool_call_id = getattr(msg, "tool_call_id", None)
            if isinstance(tool_call_id, str) and tool_call_id.strip():
                return Message.tool(content, tool_call_id=tool_call_id)
            # tool_call_id 없는 tool 메시지는 런타임 구성에 기여하지 않으므로 제외
            return None

        # ai / assistant / unknown
        tool_calls = getattr(msg, "tool_calls", None)
        if not isinstance(tool_calls, list):
            tool_calls = None
        return Message.assistant(content, tool_calls=tool_calls)

    async def _build_processor_messages(self, processor, session_id: UUID, db) -> list[Message]:
        """
        프로세서가 실제로 보는 메시지 컨텍스트 구성.

        - system prompt
        - session history (history_limit 적용)
        - trailing user 중복 제거(ChatHistoryFilter 계약 정렬)
        """
        logger.info("_build_processor_messages START for processor %s, session %s", processor.name, session_id)
        messages_for_prompt: list[Message] = []

        # 1. System prompt (있으면)
        if processor.config and processor.config.get("system_prompt"):
            system_prompt = processor.config["system_prompt"]
            messages_for_prompt.append(Message.system(system_prompt))
            logger.info("Added system_prompt: %s chars", len(system_prompt))
        else:
            logger.info("No system_prompt found")

        # 2. 대화 히스토리
        from sqlalchemy import select

        from kait_os_main.db_models.chat_memory import ChatMessage

        try:
            logger.info(f"Fetching messages for session {session_id}")
            query = select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.message_order)

            result = await db.execute(query)
            rows = result.scalars().all()

            logger.info("Found %s messages", len(rows))

            history_limit = self._resolve_history_limit(processor)
            if isinstance(history_limit, int) and history_limit > 0 and len(rows) > history_limit:
                rows = rows[-history_limit:]
                logger.info("Applied history_limit=%s, kept %s messages", history_limit, len(rows))

            if rows and str(getattr(rows[-1], "sender_type", "") or "").lower() == "user":
                rows = rows[:-1]
                logger.info("Dropped trailing user message to avoid prompt duplication")

            for row in rows:
                message = self._chat_row_to_message(row)
                if message is None:
                    continue
                messages_for_prompt.append(message)
        except Exception as e:
            logger.error(f"Error fetching messages: {e}", exc_info=True)

        logger.info("_build_processor_messages END: %s messages", len(messages_for_prompt))
        return messages_for_prompt

    async def count_ai_instance_tokens(self, ai_instance_id: UUID, session_id: UUID, db=None) -> dict[str, int]:
        """
        AI Instance의 모든 프로세서 토큰 합계

        Returns:
            {processor_name: token_count} 딕셔너리
        """
        if not db:
            return {}

        try:
            # 직접 쿼리로 프로세서들 가져오기
            from sqlalchemy import select

            from kait_os_main.db_models.cognitive_architecture import ProcessorUnit as ProcessorModel

            query = select(ProcessorModel).where(ProcessorModel.ai_instance_id == ai_instance_id)
            result = await db.execute(query)
            processors = result.scalars().all()

            token_counts = {}
            for processor in processors:
                tokens = await self.count_processor_tokens(processor.processor_id, session_id, db)
                token_counts[processor.name] = tokens

            return token_counts

        except Exception as e:
            logger.error(f"Error counting AI instance tokens: {e}", exc_info=True)
            return {}

    def get_simple_metrics(self, token_count: int, model_name: str = "gpt-4") -> dict[str, Any]:
        """
        심플한 토큰 메트릭 (복잡한 breakdown 없이)

        Returns:
            {
                "tokens": 실제 사용량,
                "limit": 컨텍스트 제한,
                "usage": 사용률 (0~1),
                "warning": 경고 레벨
            }
        """
        limit = self.get_context_limit(model_name)
        usage = token_count / limit if limit > 0 else 0

        # 경고 레벨
        if usage > 0.9:
            warning = "critical"
        elif usage > 0.7:
            warning = "high"
        elif usage > 0.5:
            warning = "medium"
        else:
            warning = "low"

        return {"tokens": token_count, "limit": limit, "usage": usage, "warning": warning}

    def create_token_metrics(
        self,
        processor_name: str,
        model_name: str = None,
        messages=None,
        execution_logs=None,
        current_text: str = None,
        context_limit: int = None,
        include_execution_logs: bool = False,
    ) -> dict[str, Any]:
        """
        토큰 메트릭 생성 (context_visibility.py 호환용)

        간단한 원칙: 실제로 본 텍스트만 카운팅
        """
        total_tokens = 0

        # 1) messages가 있으면 SSOT로 사용 (current_text와 중복 합산 금지)
        if messages:
            for msg in messages:
                if isinstance(msg, dict):
                    content = msg.get("content", "")
                    if content:
                        total_tokens += self.count_tokens(content, model_name)
                elif isinstance(msg, str):
                    total_tokens += self.count_tokens(msg, model_name)
                elif hasattr(msg, "content"):
                    total_tokens += self.count_tokens(getattr(msg, "content"), model_name)
            if current_text:
                logger.debug("Skipped current_text token counting because messages were provided (dedupe).")
        elif current_text:
            # 2) messages가 없을 때만 current_text를 사용
            total_tokens += self.count_tokens(current_text, model_name)
            logger.debug(f"Counted {total_tokens} tokens from current_text")

        # 3) execution_logs는 기본적으로 프롬프트에 직접 포함되지 않으므로 opt-in으로만 집계
        if include_execution_logs and execution_logs:
            for log in execution_logs:
                if not isinstance(log, dict):
                    continue

                # output 전체(dict/metadata) 직렬화는 과대집계의 주 원인이므로 summary/text만 허용
                summary = log.get("output_summary")
                if isinstance(summary, str) and summary.strip():
                    total_tokens += self.count_tokens(summary, model_name)
                    continue

                output = log.get("output")
                if isinstance(output, str) and output.strip():
                    total_tokens += self.count_tokens(output, model_name)
                    continue

        # 컨텍스트 제한
        if not context_limit:
            context_limit = self.get_context_limit(model_name)

        # 사용률과 경고 레벨 계산
        usage_ratio = total_tokens / context_limit if context_limit > 0 else 0.0

        if usage_ratio > 0.9:
            warning = "critical"
            warning_message = "Context window almost full (>90%)"
        elif usage_ratio > 0.7:
            warning = "high"
            warning_message = "High context usage (>70%)"
        elif usage_ratio > 0.5:
            warning = "medium"
            warning_message = "Moderate context usage (>50%)"
        else:
            warning = "low"
            warning_message = "Normal context usage"

        return {
            "processor_name": processor_name,
            "model_name": model_name or "gpt-4",
            "used_tokens": total_tokens,
            "context_limit": context_limit,
            "usage_ratio": usage_ratio,
            "warning": warning,
            "warning_message": warning_message,
        }


# 싱글톤 인스턴스 (스레드 안전)
_token_counter = None
_token_counter_lock = threading.Lock()


def get_token_counter() -> TokenCounter:
    """싱글톤 TokenCounter 인스턴스 반환 (스레드 안전)

    Note: TokenCounter는 상태를 가지지 않으므로 싱글톤이 적합하며,
         인코더 초기화 비용을 한 번만 지불하기 위해 싱글톤 유지
    """
    global _token_counter
    if _token_counter is None:
        with _token_counter_lock:
            # 더블 체크 락킹
            if _token_counter is None:
                _token_counter = TokenCounter()
    return _token_counter
