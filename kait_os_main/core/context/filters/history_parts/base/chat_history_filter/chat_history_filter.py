# 파일명: services/context_filters/chat_history_filter.py
"""
ChatHistoryFilter - 대화 히스토리를 컨텍스트에 포함하는 필터

✅ 리팩토링 완료 (2026-01-16):
- 단일 책임 원칙(SRP) 적용: 이미지 처리, 메시지 변환 로직 분리
- HistoryImageProcessor: 이미지 I/O, 캐싱, 리사이징, 경로 복구 담당
- HistoryMessageConverter: 메시지 포맷 변환, Tool 처리, 레거시 호환 담당
- ChatHistoryFilter: 오케스트레이션 및 정책 적용 담당

✅ 기능적 무결성 보장:
- 기능 삭제 없음
- 캐싱 로직 유지
- 하위 호환성 (Legacy) 완벽 유지
"""

import logging
import time
from inspect import Parameter, signature
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.common.session_compaction_context import (
    build_model_visible_history_payload,
    history_payload_has_completed_compaction_boundary,
)
from kait_os_main.core.common.session_history_read_model import (
    augment_history_rows_with_journal_recovery,
    load_model_context_history_window,
    load_session_history,
)
from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.filters.history_parts.base.history_policy import resolve_history_limit
from kait_os_main.core.context.message_timestamps import (
    HISTORY_REPLAY_REQUIRED,
    message_timestamps_enabled,
    project_history_timing,
)
from kait_os_main.core.runtime.service_ports import (
    augment_session_history_with_journal_recovery,
    resolve_restart_history_source_execution_id,
)
from kait_os_main.schemas.cognitive_architecture import PerceptionConfig
from kait_os_main.schemas.context import ContextPart

from .core.history_message_converter import HistoryMessageConverter
from .execution.history_attachment_recovery import restore_legacy_user_attachment_images
from .execution.history_image_processor import HistoryImageProcessor

logger = logging.getLogger(__name__)
observability_logger = logging.getLogger("kait_os_main.core.context.observability")
_MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT = 256
_OMITTED_IMAGE_PLACEHOLDER = "[이전 이미지 생략]"


def _count_history_image_parts(messages: list[Any]) -> dict[str, int]:
    """Count image parts by fate so the applied policy is observable.

    The image processor reports through the standard logger, which the durable
    engine trace does not persist, so a size policy could change every turn and
    leave no evidence behind. Counting the payload here puts that evidence in
    the apply_timing event without widening the processor contract.
    """
    total = projected = omitted = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "image_url":
                total += 1
                if isinstance(part.get("historical_observation_projection"), dict):
                    projected += 1
            elif part.get("type") == "text" and part.get("text") == _OMITTED_IMAGE_PLACEHOLDER:
                omitted += 1
    return {"total": total, "projected": projected, "omitted": omitted}


class ChatHistoryFilter(BaseContextFilter):
    """
    대화 히스토리를 컨텍스트에 포함하는 필터.

    이제 내부 로직을 직접 수행하지 않고,
    Processor와 Converter에게 위임하여 조정(Coordinate) 역할만 수행합니다.
    """
    filter_type = "chat_history"

    @staticmethod
    def validate_runtime_dependencies() -> None:
        """Reject a fork-capable candidate against an incompatible host.

        Admission only: no history query, worker execution, or host reload.
        Ordinary apply() keeps its worker-only lazy dependency boundary.
        """
        from kait_os_main.core.agents.worker_contract import SUBAGENT_FORK_SNAPSHOT_INPUT_KEY
        from kait_os_main.core.agents.worker_adapter import build_fork_snapshot_history_rows

        if not SUBAGENT_FORK_SNAPSHOT_INPUT_KEY or not callable(build_fork_snapshot_history_rows):
            raise ImportError("chat_history requires a compatible subagent fork runtime; restart required")

    def __init__(self, db_connection):
        """
        Args:
            db_connection: 데이터베이스 연결
        """
        super().__init__(db_connection)

        # 헬퍼 컴포넌트 초기화
        self.image_processor = HistoryImageProcessor()
        self.message_converter = HistoryMessageConverter(self.image_processor)

    async def apply(
        self,
        session_id: UUID,
        perception_config: PerceptionConfig,
        user_id: UUID = None,
        ai_instance_id: UUID | None = None,
        attachments_current: list[dict[str, Any]] | None = None,
        pipeline_state: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        """Chat history를 검색하여 LLM 메시지 형식으로 변환 후 반환합니다."""

        # attachments_current is accepted for API parity.
        _ = attachments_current

        apply_started = time.perf_counter()
        timings: dict[str, float] = {}
        status = "ok"
        error_type: str | None = None
        limit: int | None = None
        durable_history: list[dict[str, Any]] = []
        history: list[dict[str, Any]] = []
        history_source: str | None = None
        message_payload: list[Any] = []
        removed_last_user = False
        actor_prefix_settings: dict[str, Any] = {}
        image_config: dict[str, Any] = {}
        image_stats: dict[str, int] = {
            "total": 0,
            "resized": 0,
            "omitted": 0,
            "kept_original": 0,
        }
        context_parts: list[ContextPart] = []

        def _mark_timing(name: str, started_at: float) -> None:
            timings[name] = round((time.perf_counter() - started_at) * 1000, 3)

        try:
            if isinstance(pipeline_state, dict) and pipeline_state.get("world_session_id"):
                logger.debug(
                    "[ChatHistoryFilter] World-session runtime detected; personal history is not a valid source"
                )
                return []
            if not session_id:
                logger.debug("[ChatHistoryFilter] No session_id provided; skipping history fetch")
                return []

            phase_started = time.perf_counter()
            limit = self._resolve_history_limit(perception_config, pipeline_state=pipeline_state)
            _mark_timing("resolve_history_limit_ms", phase_started)

            phase_started = time.perf_counter()
            repo = MessageRepository(self.db)
            _mark_timing("repo_init_ms", phase_started)

            current_turn_user_message_id: str | None = None
            if isinstance(pipeline_state, dict):
                raw_boundary = pipeline_state.get("current_turn_user_message_id")
                if raw_boundary not in (None, ""):
                    current_turn_user_message_id = str(raw_boundary)

            phase_started = time.perf_counter()
            durable_history, history_source = await self._load_durable_history(
                repo,
                session_id=session_id,
                exclude_message_id=current_turn_user_message_id,
            )
            _mark_timing("load_durable_history_ms", phase_started)
            # Recovery authority comes only from the persisted rows, not from
            # fork snapshots or journal-derived input appended below.
            persisted_attachment_rows = durable_history

            phase_started = time.perf_counter()
            durable_history, restart_recovery_applied = await self._augment_restart_recovery_history(
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                pipeline_state=pipeline_state,
                history_rows=durable_history,
            )
            if restart_recovery_applied:
                history_source = f"{history_source}+restart_journal_recovery"
            _mark_timing("restart_journal_recovery_ms", phase_started)

            phase_started = time.perf_counter()
            occurrence_recovered_history = await augment_history_rows_with_journal_recovery(
                repo,
                session_id=session_id,
                history_rows=durable_history,
            )
            if occurrence_recovered_history != durable_history:
                durable_history = occurrence_recovered_history
                history_source = f"{history_source}+occurrence_journal_recovery"
            _mark_timing("occurrence_journal_recovery_ms", phase_started)

            # Forked subagent worker: the parent transcript snapshot captured at
            # spawn (server-written execution input) precedes the worker's own
            # durable history. A fresh worker gets nothing here.
            fork_snapshot_rows: list[dict[str, Any]] = []
            if isinstance(pipeline_state, dict) and pipeline_state.get("subagent_worker"):
                # Worker-only dependency, imported only once a worker turn is
                # confirmed so ordinary turns never touch the worker modules.
                from kait_os_main.core.agents.worker_adapter import build_fork_snapshot_history_rows

                fork_snapshot_rows = build_fork_snapshot_history_rows(pipeline_state)
            if fork_snapshot_rows:
                durable_history = [*fork_snapshot_rows, *durable_history]
                history_source = f"{history_source or 'none'}+subagent_parent_snapshot"

            if not durable_history:
                return []

            phase_started = time.perf_counter()
            history = build_model_visible_history_payload(durable_history, limit=limit)
            _mark_timing("project_model_visible_payload_ms", phase_started)

            logger.info(
                "[ChatHistoryFilter] Loaded durable=%s projected=%s history items for session %s (limit=%s source=%s)",
                len(durable_history),
                len(history),
                session_id,
                limit,
                history_source,
            )

            if not history:
                return []

            observability_logger.info(
                "[ChatHistoryProjection] session=%s limit=%s durable_rows=%s projected_rows=%s compaction_boundary=%s history_source=%s",
                session_id,
                limit,
                len(durable_history),
                len(history),
                history_payload_has_completed_compaction_boundary(history),
                history_source,
            )

            phase_started = time.perf_counter()
            actor_prefix_settings = self._resolve_actor_prefix_settings(perception_config, pipeline_state)
            _mark_timing("resolve_actor_prefix_ms", phase_started)

            # Compaction does not create a second projection owner. Model-visible chat
            # history must always be shaped by the canonical converter so post-boundary
            # tool chatter and transcript reuse stay consistent with normal turns.
            phase_started = time.perf_counter()
            if actor_prefix_settings["include_owner_actor_prefix"]:
                message_payload = await self.message_converter.convert(
                    history,
                    include_owner_actor_prefix=True,
                )
            else:
                message_payload = await self.message_converter.convert(history)
            _mark_timing("message_converter_ms", phase_started)
            if not message_payload:
                message_payload = []
            observability_logger.info(
                "[ChatHistoryMessagePayload] session=%s conversion=converter message_payload=%s actor_prefix=%s",
                session_id,
                len(message_payload),
                actor_prefix_settings.get("include_owner_actor_prefix"),
            )

            # ✅ 이미지 제한/리사이즈 적용 (Processor 위임)
            phase_started = time.perf_counter()
            await restore_legacy_user_attachment_images(message_payload, persisted_attachment_rows, user_id)
            _mark_timing("legacy_attachment_recovery_ms", phase_started)

            phase_started = time.perf_counter()
            image_config = self.image_processor.resolve_config(perception_config)
            _mark_timing("image_config_resolve_ms", phase_started)

            phase_started = time.perf_counter()
            images_before = _count_history_image_parts(message_payload)
            message_payload = self.image_processor.apply_limits(message_payload, image_config)
            images_after = _count_history_image_parts(message_payload)
            # A part carrying historical_observation_projection was rewritten by
            # this call; the marker never survives into durable history. Parts
            # that stayed image_url without it were kept at original quality,
            # which is the normal outcome for a stored attachment reference the
            # resizer cannot decode.
            resized = max(images_after["projected"] - images_before["projected"], 0)
            omitted = max(images_after["omitted"] - images_before["omitted"], 0)
            image_stats = {
                "total": images_before["total"],
                "resized": resized,
                "omitted": omitted,
                "kept_original": max(images_before["total"] - resized - omitted, 0),
            }
            _mark_timing("image_limits_ms", phase_started)

            project_history_timing(
                message_payload, history, durable_history=persisted_attachment_rows,
                enabled=message_timestamps_enabled(perception_config),
            )

            if not message_payload:
                return []

            phase_started = time.perf_counter()
            metadata = {
                "source_filter": "chat_history_filter",
                "message_count": len(message_payload),
                "limit": limit,
                "session_id": str(session_id),
                "image_config": image_config,
                "history_source": history_source,
            }

            # ✅ OpenAI previous_response_id 추출 (Processor 위임 가능하나 간단하므로 Converter에 배치)
            openai_response_id = self.message_converter.extract_last_openai_response_id(history)
            if self.message_converter.latest_assistant_used_timestamped_history(history):
                # OFF must not inherit the timestamped copy stored by a previous ON call.
                metadata[HISTORY_REPLAY_REQUIRED] = True
            elif openai_response_id:
                metadata["openai_previous_response_id"] = openai_response_id
            metadata["actor_prefix"] = actor_prefix_settings
            _mark_timing("metadata_build_ms", phase_started)

            logger.info(
                "[ChatHistoryFilter] Returning %s messages (limit=%s, image_limit=%s)",
                len(message_payload),
                limit,
                image_config.get("image_limit"),
            )

            phase_started = time.perf_counter()
            context_parts.append(
                ContextPart(
                    type="chat_history_messages",
                    content=message_payload,
                    metadata=metadata,
                )
            )
            _mark_timing("context_part_build_ms", phase_started)
            return context_parts
        except Exception as exc:
            status = "error"
            error_type = type(exc).__name__
            raise
        finally:
            emit_execution_trace(
                "chat_history_filter.apply_timing",
                status=status,
                session_id=str(session_id) if session_id else None,
                limit=limit,
                durable_history_count=len(durable_history),
                projected_history_count=len(history),
                message_payload_count=len(message_payload),
                removed_last_user=removed_last_user,
                history_source=history_source,
                actor_prefix=actor_prefix_settings,
                image_limit=image_config.get("image_limit") if isinstance(image_config, dict) else None,
                image_resize_old_images=(
                    image_config.get("resize_old_images") if isinstance(image_config, dict) else None
                ),
                image_old_image_max_dimension=(
                    image_config.get("old_image_max_dimension") if isinstance(image_config, dict) else None
                ),
                image_total=image_stats["total"],
                image_resized=image_stats["resized"],
                image_omitted=image_stats["omitted"],
                image_kept_original=image_stats["kept_original"],
                context_part_count=len(context_parts),
                total_ms=round((time.perf_counter() - apply_started) * 1000, 3),
                error_type=error_type,
                **timings,
            )

    async def _augment_restart_recovery_history(
        self,
        *,
        session_id: UUID,
        user_id: UUID | None,
        ai_instance_id: UUID | None,
        pipeline_state: dict[str, Any] | None,
        history_rows: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], bool]:
        if not isinstance(pipeline_state, dict):
            return history_rows, False

        current_execution_id = pipeline_state.get("execution_id")
        if current_execution_id in (None, "") or user_id is None or ai_instance_id is None:
            return history_rows, False

        try:
            source_execution_id = await resolve_restart_history_source_execution_id(
                self.db,
                current_execution_id=current_execution_id,
                session_id=session_id,
                user_id=user_id,
                ai_instance_id=ai_instance_id,
            )
        except Exception as exc:
            logger.warning(
                "[ChatHistoryFilter] Restart history source resolution failed closed "
                "(session=%s execution=%s): %s",
                session_id,
                current_execution_id,
                exc,
            )
            return history_rows, False

        if source_execution_id is None:
            return history_rows, False

        try:
            augmented_history = await augment_session_history_with_journal_recovery(
                self.db,
                session_id=session_id,
                history_rows=history_rows,
                execution_ids=[source_execution_id],
                require_personal_binding=True,
            )
        except Exception as exc:
            logger.warning(
                "[ChatHistoryFilter] Exact restart journal recovery failed soft "
                "(session=%s execution=%s source=%s): %s",
                session_id,
                current_execution_id,
                source_execution_id,
                exc,
            )
            return history_rows, False

        return augmented_history, augmented_history != history_rows

    @staticmethod
    def _facade_supports_bounded_model_context_contract(facade: Any) -> bool:
        try:
            parameters = signature(facade).parameters
        except (TypeError, ValueError):
            return False
        if any(parameter.kind == Parameter.VAR_KEYWORD for parameter in parameters.values()):
            return True
        return "allow_full_history_fallback" in parameters and "fallback_message_limit" in parameters

    @staticmethod
    def _facade_supports_exact_exclusion_contract(facade: Any) -> bool:
        try:
            parameters = signature(facade).parameters
        except (TypeError, ValueError):
            return False
        if any(parameter.kind == Parameter.VAR_KEYWORD for parameter in parameters.values()):
            return True
        return "exclude_message_id" in parameters

    async def _load_durable_history(
        self,
        repo: Any,
        *,
        session_id: UUID,
        exclude_message_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Load model-visible durable history without silently dropping context.

        The preferred facade lives on MessageRepository, but live hot-reload can
        temporarily pair a freshly reloaded ChatHistoryFilter with a stale
        MessageRepository class.  In that case we call the read-model function
        directly.  If projection paths fail, do not escalate this hot context path
        to an unbounded legacy full-history read; use a bounded durable fallback
        and finally soft-fail to empty history if bounded recovery also fails.
        """
        load_started = time.perf_counter()
        timings: dict[str, float] = {}
        attempted_sources: list[str] = []
        history_source: str | None = None
        durable_count = 0
        status = "ok"
        error_type: str | None = None
        fallback_reason: str | None = None

        def _mark_timing(name: str, started_at: float) -> None:
            timings[name] = round((time.perf_counter() - started_at) * 1000, 3)

        try:
            facade = getattr(repo, "get_session_model_context_history_window", None)
            facade_supports_exclusion = callable(facade) and self._facade_supports_exact_exclusion_contract(facade)
            if callable(facade) and (exclude_message_id is None or facade_supports_exclusion):
                attempted_sources.append("model_context_facade")
                phase_started = time.perf_counter()
                try:
                    facade_kwargs: dict[str, Any] = {
                        "session_id": session_id,
                        "include_multimodal": True,
                        "min_message_order": None,
                    }
                    if facade_supports_exclusion:
                        facade_kwargs["exclude_message_id"] = exclude_message_id
                    if self._facade_supports_bounded_model_context_contract(facade):
                        facade_kwargs.update(
                            allow_full_history_fallback=False,
                            fallback_message_limit=_MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT,
                        )
                    rows = await facade(**facade_kwargs)
                    _mark_timing("model_context_facade_ms", phase_started)
                    history_source = "model_context_facade"
                    durable_count = len(rows)
                    return rows, history_source
                except Exception as exc:
                    _mark_timing("model_context_facade_ms", phase_started)
                    fallback_reason = type(exc).__name__
                    logger.warning(
                        "[ChatHistoryFilter] Model-context history facade failed; preserving continuity via bounded fallback (session=%s): %s",
                        session_id,
                        exc,
                    )
            elif callable(facade):
                fallback_reason = "facade_missing_exact_exclusion"
                logger.warning(
                    "[ChatHistoryFilter] Model-context facade lacks exact message exclusion; using read-model owner (session=%s)",
                    session_id,
                )
            else:
                fallback_reason = "facade_missing"
                logger.warning(
                    "[ChatHistoryFilter] MessageRepository lacks model-context history facade; preserving continuity via read-model fallback (session=%s repo=%s)",
                    session_id,
                    type(repo).__name__,
                )

            attempted_sources.append("model_context_read_model_fallback")
            phase_started = time.perf_counter()
            try:
                read_model_kwargs: dict[str, Any] = {
                    "session_id": session_id,
                    "include_multimodal": True,
                    "min_message_order": None,
                    "allow_full_history_fallback": False,
                    "fallback_message_limit": _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT,
                }
                if exclude_message_id is not None:
                    read_model_kwargs["exclude_message_id"] = exclude_message_id
                rows = await load_model_context_history_window(repo, **read_model_kwargs)
                _mark_timing("model_context_read_model_fallback_ms", phase_started)
                history_source = "model_context_read_model_fallback"
                durable_count = len(rows)
                return rows, history_source
            except Exception as exc:
                _mark_timing("model_context_read_model_fallback_ms", phase_started)
                fallback_reason = type(exc).__name__
                logger.warning(
                    "[ChatHistoryFilter] Model-context read-model fallback failed; preserving continuity via legacy full-history read (session=%s): %s",
                    session_id,
                    exc,
                )

            legacy_facade = getattr(repo, "get_session_history", None)
            if callable(legacy_facade) and exclude_message_id is None:
                attempted_sources.append("bounded_history_facade_fallback")
                record_path_usage(
                    "session_history_model_context_fallback",
                    "chat_history_filter._load_durable_history",
                    detail="bounded_history_facade_fallback",
                )
                phase_started = time.perf_counter()
                try:
                    rows = await legacy_facade(
                        session_id=session_id,
                        limit=_MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT,
                        include_multimodal=True,
                        min_message_order=None,
                    )
                    _mark_timing("bounded_history_facade_fallback_ms", phase_started)
                    history_source = "bounded_history_facade_fallback"
                    durable_count = len(rows)
                    return rows, history_source
                except Exception as exc:
                    _mark_timing("bounded_history_facade_fallback_ms", phase_started)
                    fallback_reason = type(exc).__name__
                    logger.warning(
                        "[ChatHistoryFilter] Bounded history facade fallback failed; trying bounded read-model fallback (session=%s): %s",
                        session_id,
                        exc,
                    )

            attempted_sources.append("bounded_history_read_model_fallback")
            record_path_usage(
                "session_history_model_context_fallback",
                "chat_history_filter._load_durable_history",
                detail="bounded_history_read_model_fallback",
            )
            phase_started = time.perf_counter()
            try:
                bounded_read_kwargs: dict[str, Any] = {
                    "session_id": session_id,
                    "limit": _MODEL_CONTEXT_HISTORY_SAFE_FALLBACK_LIMIT,
                    "include_multimodal": True,
                    "min_message_order": None,
                    "display_projection": False,
                }
                if exclude_message_id is not None:
                    bounded_read_kwargs["exclude_message_id"] = exclude_message_id
                rows = await load_session_history(repo, **bounded_read_kwargs)
                _mark_timing("bounded_history_read_model_fallback_ms", phase_started)
                history_source = "bounded_history_read_model_fallback"
                durable_count = len(rows)
                return rows, history_source
            except Exception as exc:
                _mark_timing("bounded_history_read_model_fallback_ms", phase_started)
                status = "soft_fail"
                error_type = type(exc).__name__
                fallback_reason = error_type
                history_source = "model_context_soft_fail"
                logger.error(
                    "[ChatHistoryFilter] Bounded history fallback failed; soft-failing history load (session=%s): %s",
                    session_id,
                    exc,
                )
                return [], history_source
        except Exception as exc:
            status = "error"
            error_type = type(exc).__name__
            raise
        finally:
            emit_execution_trace(
                "chat_history_filter.load_durable_history_timing",
                status=status,
                session_id=str(session_id),
                history_source=history_source,
                exclude_message_id=exclude_message_id,
                durable_count=durable_count,
                attempted_sources=attempted_sources,
                fallback_reason=fallback_reason,
                total_ms=round((time.perf_counter() - load_started) * 1000, 3),
                error_type=error_type,
                **timings,
            )

    def _resolve_history_limit(
        self,
        perception_config: PerceptionConfig,
        *,
        pipeline_state: dict[str, Any] | None = None,
    ) -> int:
        """히스토리 제한 값을 결정합니다."""
        _ = pipeline_state
        return resolve_history_limit(
            perception_config,
            filter_key="chat_history_filter",
            max_limit=1000,
            respect_pipeline_enabled=True,
            bounded_default_limit=0,
        )

    def _resolve_actor_prefix_settings(
        self,
        perception_config: PerceptionConfig | dict[str, Any] | None,
        pipeline_state: dict[str, Any] | None,
    ) -> dict[str, Any]:
        include_owner_actor_prefix = False

        cfg = perception_config
        if isinstance(cfg, dict):
            filter_cfg = cfg.get("chat_history_filter", {})
            if isinstance(filter_cfg, dict):
                if isinstance(filter_cfg.get("include_owner_actor_prefix"), bool):
                    include_owner_actor_prefix = filter_cfg["include_owner_actor_prefix"]
        else:
            filter_cfg = getattr(cfg, "chat_history_filter", {})
            if isinstance(filter_cfg, dict):
                if isinstance(filter_cfg.get("include_owner_actor_prefix"), bool):
                    include_owner_actor_prefix = filter_cfg["include_owner_actor_prefix"]

        if isinstance(pipeline_state, dict):
            runtime_flag = pipeline_state.get("include_owner_actor_prefix")
            if isinstance(runtime_flag, bool):
                include_owner_actor_prefix = runtime_flag

        return {"include_owner_actor_prefix": include_owner_actor_prefix}
