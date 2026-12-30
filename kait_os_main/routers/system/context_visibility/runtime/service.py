"""Context visibility runtime service."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.user import User
from kait_os_main.schemas.context_visibility import (
    AIInstanceContextState,
    ProcessorContextState,
    TokenMetrics,
)
from kait_os_main.services.execution_logs import get_memory_execution_log_service
from kait_os_main.services.llm.token_counter import get_token_counter

logger = logging.getLogger(__name__)


class ContextVisibilityService:
    """컨텍스트 가시성 서비스."""

    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.token_counter = get_token_counter()
        self.execution_log_service = get_memory_execution_log_service()

    @staticmethod
    def _parse_positive_int(value: object) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, str):
            value = value.strip().replace(",", "").replace("_", "")
            if not value:
                return None
        try:
            parsed = int(float(value))
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    @classmethod
    def _resolve_configured_input_limit(cls, processor_config: dict, default: int | None = None) -> int | None:
        if not isinstance(processor_config, dict):
            return default

        llm_provider = processor_config.get("llm_provider")
        llm_provider = llm_provider if isinstance(llm_provider, dict) else {}

        token_settings = processor_config.get("token_settings")
        token_settings = token_settings if isinstance(token_settings, dict) else {}

        token_budget = processor_config.get("token_budget")
        token_budget = token_budget if isinstance(token_budget, dict) else {}

        explicit_keys = ("input_token_limit", "max_input_tokens", "prompt_token_limit")
        context_keys = ("context_window",)

        for key in explicit_keys:
            value = cls._parse_positive_int(token_settings.get(key))
            if value:
                return value
        for key in explicit_keys:
            value = cls._parse_positive_int(processor_config.get(key))
            if value:
                return value
        for key in explicit_keys:
            value = cls._parse_positive_int(llm_provider.get(key))
            if value:
                return value
        for key in explicit_keys:
            value = cls._parse_positive_int(token_budget.get(key))
            if value:
                return value

        for key in context_keys:
            value = cls._parse_positive_int(token_settings.get(key))
            if value:
                return value
        for key in context_keys:
            value = cls._parse_positive_int(processor_config.get(key))
            if value:
                return value
        for key in context_keys:
            value = cls._parse_positive_int(llm_provider.get(key))
            if value:
                return value

        return default

    async def _load_execution_logs(self, session_id: UUID | None) -> list[object]:
        if not session_id:
            return []
        try:
            return await self.execution_log_service.get_logs(session_id=str(session_id))
        except Exception as exc:
            logger.warning("Failed to get execution logs: %s", exc)
            return []

    async def _load_session_message_text(self, session_id: UUID | None) -> str:
        if not session_id:
            return ""
        try:
            query = select(ChatMessage).where(ChatMessage.session_id == session_id)
            result = await self.db.execute(query)
            messages = result.scalars().all()
        except Exception as exc:
            logger.warning("Failed to get session messages: %s", exc)
            return ""

        if not messages:
            return ""

        text_parts: list[str] = []
        for message in messages:
            content = getattr(message, "content", None)
            if isinstance(content, str):
                text_parts.append(content)
                continue
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        text_parts.append(part.get("text", ""))
        return "\n".join(text_parts)

    @staticmethod
    def _normalize_identity_value(value: object) -> str:
        return str(value or "").strip()

    @classmethod
    def _extract_persisted_context_trace(cls, message: object) -> dict[str, Any] | None:
        metadata = getattr(message, "message_metadata", None)
        if not isinstance(metadata, dict):
            return None
        token_usage = metadata.get("token_usage")
        if not isinstance(token_usage, dict):
            return None
        trace = token_usage.get("context")
        if not isinstance(trace, dict) or not trace:
            return None
        assembly = trace.get("assembly")
        if not isinstance(assembly, dict):
            return None
        identity = assembly.get("identity")
        if not isinstance(identity, dict):
            return None
        return trace

    @classmethod
    def _trace_matches_scope(
        cls,
        *,
        trace: dict[str, Any],
        processor_id: UUID,
        session_id: UUID,
        ai_instance_id: UUID,
        user_id: UUID,
    ) -> bool:
        assembly = trace.get("assembly")
        identity = assembly.get("identity") if isinstance(assembly, dict) else None
        if not isinstance(identity, dict):
            return False
        expected = {
            "processor_id": cls._normalize_identity_value(processor_id),
            "session_id": cls._normalize_identity_value(session_id),
            "ai_instance_id": cls._normalize_identity_value(ai_instance_id),
            "user_id": cls._normalize_identity_value(user_id),
        }
        return all(
            cls._normalize_identity_value(identity.get(key)) == value
            for key, value in expected.items()
        )

    async def _load_latest_persisted_context_traces(
        self,
        *,
        session_id: UUID | None,
        ai_instance_id: UUID,
        processor_ids: set[UUID],
    ) -> dict[str, dict[str, Any]]:
        if not session_id or not processor_ids:
            return {}
        try:
            query = (
                select(ChatMessage)
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.ai_instance_id == ai_instance_id,
                    ChatMessage.user_id == self.user.user_id,
                    ChatMessage.sender_type.in_(("ai", "assistant")),
                )
                .order_by(
                    desc(ChatMessage.message_order),
                    desc(ChatMessage.timestamp),
                    desc(ChatMessage.message_id),
                )
            )
            result = await self.db.execute(query)
            messages = result.scalars().all()
        except Exception as exc:
            logger.warning("Failed to get persisted context traces: %s", exc)
            return {}

        remaining = {str(processor_id) for processor_id in processor_ids}
        traces: dict[str, dict[str, Any]] = {}
        for message in messages:
            trace = self._extract_persisted_context_trace(message)
            if trace is None:
                continue
            assembly = trace.get("assembly")
            identity = assembly.get("identity") if isinstance(assembly, dict) else None
            processor_id_text = (
                self._normalize_identity_value(identity.get("processor_id"))
                if isinstance(identity, dict)
                else ""
            )
            if processor_id_text not in remaining:
                continue
            try:
                processor_id = UUID(processor_id_text)
            except (TypeError, ValueError):
                continue
            if not self._trace_matches_scope(
                trace=trace,
                processor_id=processor_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=self.user.user_id,
            ):
                continue
            traces[processor_id_text] = trace
            remaining.remove(processor_id_text)
            if not remaining:
                break
        return traces

    @staticmethod
    def _parse_non_negative_int(value: object, *, default: int = 0) -> int:
        if value is None or isinstance(value, bool):
            return default
        try:
            return max(int(float(value)), 0)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _warning_for_ratio(ratio: float) -> tuple[str, str]:
        if ratio > 0.9:
            return "critical", "Context window almost full (>90%)"
        if ratio > 0.7:
            return "high", "High context usage (>70%)"
        if ratio > 0.5:
            return "medium", "Moderate context usage (>50%)"
        return "low", "Normal context usage"

    def _build_persisted_trace_token_metrics(
        self,
        *,
        processor: object,
        model_name: str,
        processor_config: dict[str, Any],
        trace: dict[str, Any],
        include_breakdown: bool,
    ) -> dict[str, Any] | None:
        totals = trace.get("totals")
        if not isinstance(totals, dict):
            return None
        used_tokens = self._parse_non_negative_int(totals.get("estimated_tokens"), default=-1)
        if used_tokens < 0:
            return None
        context_limit = self._resolve_configured_input_limit(
            processor_config,
            default=self.token_counter.get_context_limit(model_name),
        )
        context_limit = int(context_limit or self.token_counter.get_context_limit(model_name))
        usage_ratio = used_tokens / context_limit if context_limit > 0 else 0.0
        warning, warning_message = self._warning_for_ratio(usage_ratio)

        breakdown: dict[str, int] = {}
        raw_by_type = trace.get("by_type")
        if include_breakdown and isinstance(raw_by_type, dict):
            breakdown = {
                str(key): self._parse_non_negative_int(value)
                for key, value in raw_by_type.items()
                if str(key or "").strip()
            }
        assembly = trace.get("assembly")
        pipeline_status = (
            str(assembly.get("pipeline_status") or "").strip()
            if isinstance(assembly, dict)
            else ""
        )
        return {
            "processor_name": str(getattr(processor, "name", "") or ""),
            "model": model_name,
            "used_tokens": used_tokens,
            "context_limit": context_limit,
            "usage_ratio": usage_ratio,
            "breakdown": breakdown,
            "warning": warning,
            "warning_message": warning_message,
            "context_trace_source": "persisted_context_trace",
            "context_build_status": pipeline_status or None,
            "context_token_trace": trace,
        }

    @staticmethod
    def _resolve_pipeline_status(processor_states: list[ProcessorContextState]) -> str:
        statuses = {
            str(state.token_metrics.context_build_status or "").strip()
            for state in processor_states
            if str(state.token_metrics.context_build_status or "").strip()
        }
        if "error" in statuses:
            return "error"
        if "partial_failure" in statuses:
            return "partial_failure"
        if "completed" in statuses:
            return "completed"
        return "idle"

    @staticmethod
    def _resolve_main_processor(processors: list[object]) -> object | None:
        for processor in processors:
            processor_config = getattr(processor, "config", None) or {}
            if processor_config.get("is_terminal"):
                return processor
        return processors[-1] if processors else None

    def _build_processor_state(
        self,
        *,
        processor: object,
        main_processor: object | None,
        execution_logs: list[object],
        message_text: str,
        include_breakdown: bool,
        persisted_trace: dict[str, Any] | None = None,
    ) -> tuple[ProcessorContextState, int, int, bool]:
        processor_config = getattr(processor, "config", None) or {}
        model_name = processor_config.get("model") or processor_config.get("llm_model") or "gpt-4"

        filters_enabled: list[str] = []
        history_filter_enabled = True
        filters = processor_config.get("filters") or []
        if filters:
            for filter_config in filters:
                if not isinstance(filter_config, dict):
                    continue
                filter_type = filter_config.get("type", "")
                if filter_type:
                    filters_enabled.append(filter_type)
                if filter_type == "pipeline_history" and not filter_config.get("enabled", True):
                    history_filter_enabled = False

        tools_enabled = processor.allowed_tools or []
        token_metrics = None
        if isinstance(persisted_trace, dict):
            token_metrics = self._build_persisted_trace_token_metrics(
                processor=processor,
                model_name=model_name,
                processor_config=processor_config,
                trace=persisted_trace,
                include_breakdown=include_breakdown,
            )
        if token_metrics is None:
            configured_limit = (
                self._resolve_configured_input_limit(processor_config, default=None)
                if processor_config
                else None
            )
            token_metrics = self.token_counter.create_token_metrics(
                processor_name=processor.name,
                model_name=model_name,
                messages=None,
                execution_logs=execution_logs if history_filter_enabled else None,
                current_text=message_text if message_text else None,
            )
            token_metrics["context_trace_source"] = "recomputed"

            token_metrics["model"] = token_metrics.pop("model_name", model_name)

            if configured_limit:
                token_metrics["context_limit"] = configured_limit
                token_metrics["usage_ratio"] = (
                    token_metrics["used_tokens"] / configured_limit
                    if configured_limit > 0
                    else 0.0
                )
                warning, warning_message = self._warning_for_ratio(token_metrics["usage_ratio"])
                token_metrics["warning"] = warning
                token_metrics["warning_message"] = warning_message

            if not include_breakdown:
                token_metrics["breakdown"] = {}

        is_main = bool(main_processor and processor.processor_id == main_processor.processor_id)
        processor_state = ProcessorContextState(
            processor_id=processor.processor_id,
            processor_name=processor.name + (" (메인)" if is_main else ""),
            model=model_name,
            token_metrics=TokenMetrics(**token_metrics),
            filters_enabled=filters_enabled,
            history_filter_enabled=history_filter_enabled,
            tools_enabled=tools_enabled,
            is_terminal=processor_config.get("is_terminal", False),
        )

        used_tokens = int(token_metrics.get("used_tokens", 0) or 0)
        context_limit = int(token_metrics.get("context_limit", 0) or 0)
        return processor_state, used_tokens, context_limit, is_main

    async def get_ai_instance_context_state(
        self, ai_instance_id: UUID, session_id: UUID | None = None, include_breakdown: bool = True
    ) -> AIInstanceContextState:
        ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id, self.user.user_id)
        if not ai_instance:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"AI Instance {ai_instance_id} not found")

        processors = await crud_cognitive_architecture.get_processors_by_ai_instance(self.db, ai_instance_id)
        persisted_traces = await self._load_latest_persisted_context_traces(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            processor_ids={processor.processor_id for processor in processors},
        )
        execution_logs = await self._load_execution_logs(session_id)
        message_text = await self._load_session_message_text(session_id)

        processor_states: list[ProcessorContextState] = []
        main_used_tokens: int | None = None
        main_context_limit: int | None = None
        fallback_max_used_tokens = 0
        fallback_max_limit = 0
        main_processor = self._resolve_main_processor(processors)

        logger.debug("[TokenMetrics] Main processor: %s", main_processor.name if main_processor else "None")

        for processor in processors:
            processor_state, used_tokens, context_limit, is_main = self._build_processor_state(
                processor=processor,
                main_processor=main_processor,
                execution_logs=execution_logs,
                message_text=message_text,
                include_breakdown=include_breakdown,
                persisted_trace=persisted_traces.get(str(processor.processor_id)),
            )
            processor_states.append(processor_state)
            if context_limit > fallback_max_limit:
                fallback_max_limit = context_limit
            if used_tokens > fallback_max_used_tokens:
                fallback_max_used_tokens = used_tokens
            if is_main:
                main_used_tokens = used_tokens
                main_context_limit = context_limit

        if main_used_tokens is not None and main_context_limit is not None and main_context_limit > 0:
            total_tokens = main_used_tokens
            max_limit = main_context_limit
        else:
            total_tokens = fallback_max_used_tokens
            max_limit = fallback_max_limit

        overall_usage_ratio = min(total_tokens / max_limit, 1.0) if max_limit > 0 else 0.0
        return AIInstanceContextState(
            ai_instance_id=ai_instance_id,
            ai_instance_name=ai_instance.name,
            session_id=session_id,
            processors=processor_states,
            total_tokens_used=total_tokens,
            max_context_limit=max_limit,
            overall_usage_ratio=overall_usage_ratio,
            pipeline_status=self._resolve_pipeline_status(processor_states),
            last_updated=datetime.now(),
        )

    async def get_processor_token_metrics(self, processor_id: UUID, session_id: UUID | None = None) -> TokenMetrics:
        processor = await crud_cognitive_architecture.get_processor(self.db, processor_id, self.user.user_id)
        if not processor:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Processor {processor_id} not found")

        processor_config = getattr(processor, "config", None) or {}
        model_name = processor_config.get("model") or processor_config.get("llm_model") or "gpt-4"
        persisted_traces = await self._load_latest_persisted_context_traces(
            session_id=session_id,
            ai_instance_id=processor.ai_instance_id,
            processor_ids={processor.processor_id},
        )
        persisted_metrics = self._build_persisted_trace_token_metrics(
            processor=processor,
            model_name=model_name,
            processor_config=processor_config,
            trace=persisted_traces.get(str(processor.processor_id), {}),
            include_breakdown=True,
        )
        if persisted_metrics is not None:
            return TokenMetrics(**persisted_metrics)

        message_text = await self._load_session_message_text(session_id)
        configured_limit = (
            self._resolve_configured_input_limit(processor_config, default=None)
            if processor_config
            else None
        )
        token_metrics = self.token_counter.create_token_metrics(
            processor_name=processor.name,
            model_name=model_name,
            messages=None,
            execution_logs=None,
            current_text=message_text if message_text else None,
        )
        token_metrics["context_trace_source"] = "recomputed"

        if configured_limit:
            token_metrics["context_limit"] = configured_limit
            token_metrics["usage_ratio"] = (
                token_metrics["used_tokens"] / configured_limit
                if configured_limit > 0
                else 0.0
            )
            warning, warning_message = self._warning_for_ratio(token_metrics["usage_ratio"])
            token_metrics["warning"] = warning
            token_metrics["warning_message"] = warning_message

        return TokenMetrics(**token_metrics)

    async def get_ai_instance_token_metrics_summary(
        self,
        ai_instance_id: UUID,
        session_id: UUID | None = None,
    ) -> dict[str, object]:
        ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id, self.user.user_id)
        if not ai_instance:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"AI Instance {ai_instance_id} not found")

        processors = await crud_cognitive_architecture.get_processors_by_ai_instance(self.db, ai_instance_id)
        persisted_traces = await self._load_latest_persisted_context_traces(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            processor_ids={processor.processor_id for processor in processors},
        )
        processors_summary: list[dict[str, object]] = []
        total_tokens = 0
        max_limit = 0

        main_processor = None
        for processor in processors:
            processor_config = getattr(processor, "config", None) or {}
            if processor_config.get("is_terminal"):
                main_processor = processor
                break
        if not main_processor and processors:
            main_processor = processors[-1]

        main_used_tokens: int | None = None
        main_limit_tokens: int | None = None

        for processor in processors:
            processor_config = getattr(processor, "config", None) or {}
            model_name = processor_config.get("model", "gpt-4")
            input_token_limit = self._resolve_configured_input_limit(processor_config, default=2_000_000)

            persisted_metrics = self._build_persisted_trace_token_metrics(
                processor=processor,
                model_name=model_name,
                processor_config=processor_config,
                trace=persisted_traces.get(str(processor.processor_id), {}),
                include_breakdown=False,
            )
            if persisted_metrics is not None:
                used_tokens = int(persisted_metrics["used_tokens"] or 0)
                input_token_limit = int(persisted_metrics["context_limit"] or input_token_limit)
                trace_source = "persisted_context_trace"
                context_build_status = persisted_metrics.get("context_build_status")
            else:
                used_tokens = 0
                trace_source = "recomputed"
                context_build_status = None
                if session_id:
                    logger.info(
                        "Counting tokens for processor %s (ID: %s), session: %s",
                        processor.name,
                        processor.processor_id,
                        session_id,
                    )
                    used_tokens = await self.token_counter.count_processor_tokens(
                        processor.processor_id,
                        session_id,
                        self.db,
                    )
                    logger.info("Token count result: %s", used_tokens)
                else:
                    logger.warning("No session_id provided for token counting")

            usage_ratio = used_tokens / input_token_limit if input_token_limit > 0 else 0
            warning, _ = self._warning_for_ratio(usage_ratio)

            processors_summary.append(
                {
                    "name": processor.name,
                    "model": model_name,
                    "tokens": used_tokens,
                    "limit": input_token_limit,
                    "usage": f"{usage_ratio * 100:.1f}%",
                    "warning": warning,
                    "context_trace_source": trace_source,
                    "context_build_status": context_build_status,
                    "history_enabled": True,
                    "filters_enabled": processor.perception_pipeline or [],
                    "tools_enabled": processor.allowed_tools or [],
                }
            )

            if main_processor and processor.processor_id == main_processor.processor_id:
                main_used_tokens = used_tokens
                main_limit_tokens = input_token_limit

            if used_tokens > total_tokens:
                total_tokens = used_tokens
            if input_token_limit > max_limit:
                max_limit = input_token_limit

        if main_used_tokens is not None and main_limit_tokens is not None and main_limit_tokens > 0:
            total_tokens = main_used_tokens
            max_limit = main_limit_tokens

        overall_usage_ratio = total_tokens / max_limit if max_limit > 0 else 0
        return {
            "ai_instance_name": ai_instance.name,
            "total_processors": len(processors),
            "total_tokens_used": total_tokens,
            "max_context_limit": max_limit,
            "overall_usage_ratio": overall_usage_ratio,
            "usage_percentage": f"{overall_usage_ratio * 100:.1f}%",
            "processors_summary": processors_summary,
        }
