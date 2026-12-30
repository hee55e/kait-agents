# 파일명: tools/handlers/self_trigger_handler.py
"""
Self-Trigger Tools Handler

AI가 자신의 트리거를 직접 설정/조회/편집할 수 있는 도구 핸들러.
트리거 정의는 cognitive_pipeline.triggers를 단일 진실 소스로 사용한다.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from typing import Any, Awaitable, Callable
from uuid import UUID

from kait_os_main.schemas.cognitive_architecture import (
    instance_triggers_enabled,
    is_trigger_exhausted,
    normalize_trigger_config,
    normalize_trigger_invocation_limits,
    normalize_trigger_type,
    parse_trigger_definitions,
    recharge_trigger_invocation_limit_on_enable,
)
from kait_os_main.services.events.trigger_dispatch_tracker import cancel_trigger_dispatch_tasks
from kait_os_main.services.events.trigger_loader_service import (
    get_trigger_loader_service,
    request_trigger_runtime_reload,
    resolve_trigger_runtime_registration,
    should_register_trigger_runtime_in_process,
)
from kait_os_main.tools.handlers.common.coercion import coerce_bool, normalize_uuid_str
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

SUPPORTED_TRIGGER_TYPES = {"api", "schedule", "event_bus", "webhook"}
TRIGGER_TYPE_CHOICES = ", ".join(sorted(SUPPORTED_TRIGGER_TYPES))
STRUCTURED_TRIGGER_CONFIG_KEYS = frozenset({"api", "manual", "schedule", "event_bus", "event", "webhook"})
UNIFIED_SELF_TRIGGER_OPTION_KEYS = frozenset({"include_config"})


class SelfTriggerHandler:
    """AI Self Trigger 도구 핸들러."""

    _mutation_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    _default_retry_after_ms = 300

    _public_list_max_results = 1000

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return str(value or "").strip()

    def _resolve_requested_and_effective_type(self, raw_type: Any, *, fallback_type: str = "api") -> tuple[str, str]:
        requested_raw = self._normalize_text(raw_type).lower() or fallback_type
        effective_type = normalize_trigger_type(requested_raw)
        if requested_raw == "manual" and effective_type == "api":
            return "manual", effective_type
        return effective_type, effective_type

    def _normalize_requested_type(self, requested_type: Any, effective_type: str) -> str:
        requested = self._normalize_text(requested_type).lower()
        if requested == "manual" and effective_type == "api":
            return "manual"
        return effective_type

    @staticmethod
    def _is_session_flushing_error(exc: Exception) -> bool:
        queue: list[Exception | None] = [exc]
        visited: set[int] = set()

        while queue:
            candidate = queue.pop(0)
            if candidate is None:
                continue

            marker = id(candidate)
            if marker in visited:
                continue
            visited.add(marker)

            message = str(candidate).strip().lower()
            if "session is already flushing" in message or "already flushing" in message:
                return True

            nested = getattr(candidate, "orig", None)
            cause = getattr(candidate, "__cause__", None)
            context = getattr(candidate, "__context__", None)
            if isinstance(nested, Exception):
                queue.append(nested)
            if isinstance(cause, Exception):
                queue.append(cause)
            if isinstance(context, Exception):
                queue.append(context)

        return False

    def _mutation_lock_key(self, ai_instance_uuid: UUID) -> str:
        return f"{id(asyncio.get_running_loop())}:{ai_instance_uuid}"

    async def _run_mutation(
        self,
        *,
        ai_instance_uuid: UUID,
        serialize_mutation: bool,
        mutation: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        if not serialize_mutation:
            return await mutation()
        lock = self._mutation_locks[self._mutation_lock_key(ai_instance_uuid)]
        async with lock:
            return await mutation()

    def _format_session_flushing_error(self) -> dict[str, Any]:
        return self._format_error(
            "Another trigger mutation is in progress.",
            error_type="concurrency_error",
            code="SESSION_FLUSHING",
            retryable=True,
            retry_after_ms=self._default_retry_after_ms,
        )

    def _parse_uuid(self, value: Any) -> UUID | None:
        normalized = normalize_uuid_str(value)
        if not normalized:
            return None
        try:
            return UUID(normalized)
        except ValueError:
            return None

    def _validate_args_dict(self, args: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(args, dict):
            return None, self._format_error("args must be an object", error_type="validation_error")
        return args, None

    def _require_context(self, context: dict[str, Any] | None) -> tuple[Any, UUID | None, dict[str, Any] | None]:
        merged_context: dict[str, Any] = {}
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            tool_context = get_tool_execution_context()
            if isinstance(tool_context, dict):
                merged_context.update(tool_context)
        except Exception as exc:
            logger.debug(
                "[SelfTrigger] Tool execution context fallback unavailable: exception_type=%s",
                exc.__class__.__name__,
            )

        if isinstance(context, dict):
            for key, value in context.items():
                if value is not None:
                    merged_context[key] = value
        elif not merged_context:
            return None, None, self._format_error("실행 컨텍스트가 필요합니다.", error_type="validation_error")

        db = merged_context.get("db")
        ai_instance_id = merged_context.get("ai_instance_id") or merged_context.get("current_ai_id")
        ai_instance_uuid = self._parse_uuid(ai_instance_id)

        if not db:
            return None, None, self._format_error("DB 세션이 필요합니다.", error_type="validation_error")
        if ai_instance_uuid is None:
            return None, None, self._format_error("유효한 AI Instance ID(UUID)가 필요합니다.", error_type="validation_error")

        return db, ai_instance_uuid, None

    def _resolve_current_session_id(self, context: dict[str, Any] | None) -> str | None:
        if not isinstance(context, dict):
            return None
        return normalize_uuid_str(context.get("session_id"))

    def _resolve_current_execution_id(self, context: dict[str, Any] | None) -> str | None:
        if not isinstance(context, dict):
            return None

        for key in ("execution_id", "current_execution_id"):
            normalized = normalize_uuid_str(context.get(key))
            if normalized:
                return normalized

        for key in ("_execution_context", "execution_context"):
            execution_context = context.get(key)
            if isinstance(execution_context, dict):
                normalized = normalize_uuid_str(execution_context.get("execution_id"))
            else:
                normalized = normalize_uuid_str(getattr(execution_context, "execution_id", None))
            if normalized:
                return normalized

        return None

    @staticmethod
    def _resolve_trigger_role(trigger_type: str, config: dict[str, Any]) -> str:
        normalized_type = (trigger_type or "").lower()
        if normalized_type == "schedule":
            schedule_kind = str(config.get("schedule_kind") or "cron").lower()
            if schedule_kind == "interval":
                return "periodic_interval_dispatch"
            return "cron_based_dispatch"
        if normalized_type == "event_bus":
            return "event_topic_subscriber"
        if normalized_type == "webhook":
            return "external_http_webhook_entrypoint"
        return "manual_or_api_dispatch"

    def _normalize_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        trigger_id = self._normalize_text(entry.get("trigger_id"))
        trigger_type = normalize_trigger_type(entry.get("type"))
        requested_type = self._normalize_requested_type(entry.get("requested_type"), trigger_type)
        config = normalize_trigger_config(trigger_type, entry.get("config"))
        enabled = coerce_bool(entry.get("enabled"), True)

        normalized = dict(entry)
        normalized["trigger_id"] = trigger_id
        normalized["type"] = trigger_type
        normalized["requested_type"] = requested_type
        normalized["config"] = config
        normalized["enabled"] = enabled
        normalized = normalize_trigger_invocation_limits(normalized)
        return normalized

    @staticmethod
    def _deep_merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
        merged = clone_json_value(base)
        for key, value in patch.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = SelfTriggerHandler._deep_merge_dict(merged[key], value)
            else:
                merged[key] = clone_json_value(value)
        return merged

    def _validate_invocation_limit_field(self, value: Any, *, field_name: str) -> int | None:
        if value in (None, ""):
            return None
        if isinstance(value, bool):
            raise ValueError(f"{field_name}는 정수여야 합니다.")
        if field_name == "max_invocations":
            from kait_os_main.core.common.numeric_utils import coerce_positive_int

            parsed = coerce_positive_int(value)
            if parsed is None:
                raise ValueError("max_invocations는 1 이상의 정수여야 합니다.")
            return parsed

        raw = str(value).strip() if isinstance(value, str) else value
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            raise ValueError("remaining_invocations는 0 이상의 정수여야 합니다.") from None
        if parsed < 0:
            raise ValueError("remaining_invocations는 0 이상의 정수여야 합니다.")
        return parsed

    def _validate_trigger_config(self, trigger_type: str, config: dict[str, Any]) -> str | None:
        if trigger_type == "schedule":
            schedule_kind = str(config.get("schedule_kind") or "cron").strip().lower()
            if schedule_kind == "interval":
                interval = config.get("interval_seconds")
                if not isinstance(interval, int) or interval <= 0:
                    return "schedule 트리거(interval)는 interval_seconds(양의 정수)가 필요합니다."
            else:
                cron = self._normalize_text(config.get("cron"))
                if not cron:
                    return "schedule 트리거(cron)는 cron 표현식이 필요합니다."

        if trigger_type == "event_bus":
            topic = self._normalize_text(config.get("topic"))
            if not topic:
                return "event_bus 트리거는 topic이 필요합니다."
        return None

    def _upsert_pipeline_triggers(self, pipeline: dict[str, Any]) -> list[dict[str, Any]]:
        triggers = pipeline.get("triggers")
        if not isinstance(triggers, list):
            triggers = []
            pipeline["triggers"] = triggers
        return triggers

    @staticmethod
    def _find_trigger_index(triggers: list[Any], trigger_id: str) -> int:
        for index, item in enumerate(triggers):
            if not isinstance(item, dict):
                continue
            current_id = str(item.get("trigger_id") or "").strip()
            if current_id == trigger_id:
                return index
        return -1

    async def _get_ai_instance(self, db: Any, ai_instance_id: UUID):
        from kait_os_main.crud.ai import crud_cognitive_architecture

        ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
        if ai_instance is None:
            return None

        # Self-trigger mutations replace AIInstance.cognitive_pipeline as a whole.
        # Long-lived execution DB sessions may already have the current AI instance
        # in SQLAlchemy's identity map, so a normal SELECT can return a stale
        # cognitive_pipeline and cause later trigger writes to drop triggers that
        # were committed by another isolated tool/session. Force a fresh read of
        # the pipeline before list/set/patch/delete decisions.
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            try:
                await refresh(ai_instance, attribute_names=["cognitive_pipeline", "triggers_enabled", "trigger_gate_changed_at"])
            except TypeError:
                await refresh(ai_instance)
        return ai_instance

    async def _update_ai_pipeline(self, db: Any, ai_instance_id: UUID, pipeline: dict[str, Any]):
        from kait_os_main.crud.ai import crud_cognitive_architecture

        triggers = pipeline.get("triggers") if isinstance(pipeline, dict) else None
        return await crud_cognitive_architecture.update_ai_instance_trigger_definitions(
            db=db,
            ai_instance_id=ai_instance_id,
            triggers=clone_json_value(triggers) if isinstance(triggers, list) else [],
        )

    def _get_trigger_loader(self):
        return get_trigger_loader_service()

    async def _reload_triggers(self, ai_instance: Any):
        loader = self._get_trigger_loader()
        await loader.load_triggers_for_instance(ai_instance)
        return loader

    async def _sync_trigger_runtime(
        self,
        ai_instance: Any,
        *,
        trigger_id: str | None = None,
        source: str = "self_trigger_mutation",
    ) -> tuple[Any, dict[str, Any]]:
        loader = self._get_trigger_loader()
        owns_trigger_runtime, non_owner_reason = should_register_trigger_runtime_in_process()
        if not owns_trigger_runtime:
            runtime_sync = await request_trigger_runtime_reload(
                ai_instance_id=getattr(ai_instance, "ai_instance_id", ""),
                user_id=getattr(ai_instance, "user_id", None),
                trigger_id=trigger_id,
                source=source,
            )
            runtime_sync.setdefault("local_registration_skipped_reason", non_owner_reason or "non_trigger_owner_process")
            return loader, runtime_sync

        loader = await self._reload_triggers(ai_instance)
        return loader, {
            "mode": "owner_direct",
            "attempted": True,
            "success": True,
            "runtime_owner_process": "backend",
        }

    def _extract_bound_session_ids(self, config: Any) -> set[UUID]:
        if not isinstance(config, dict):
            return set()

        session_ids: set[UUID] = set()
        direct_session_id = self._parse_uuid(config.get("session_id"))
        if direct_session_id is not None:
            session_ids.add(direct_session_id)

        payload = config.get("input_payload")
        if isinstance(payload, dict):
            payload_session_id = self._parse_uuid(payload.get("session_id"))
            if payload_session_id is not None:
                session_ids.add(payload_session_id)

        return session_ids

    def _execution_is_trigger_owned(
        self,
        execution_state: Any,
        *,
        trigger_id: str | None = None,
    ) -> bool:
        input_data = getattr(execution_state, "input_data", None)
        if not isinstance(input_data, dict):
            return False

        metadata = input_data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}

        source = self._normalize_text(input_data.get("source") or metadata.get("source")).lower()
        if source != "trigger":
            return False

        expected_trigger_id = self._normalize_text(trigger_id)
        actual_trigger_id = self._normalize_text(input_data.get("trigger_id") or metadata.get("trigger_id"))
        if not expected_trigger_id or not actual_trigger_id:
            return False
        return actual_trigger_id == expected_trigger_id

    async def _sync_trigger_runtime_after_commit(
        self,
        ai_instance: Any,
        *,
        trigger_id: str | None,
        source: str,
    ) -> tuple[Any | None, dict[str, Any]]:
        try:
            return await self._sync_trigger_runtime(
                ai_instance,
                trigger_id=trigger_id,
                source=source,
            )
        except (Exception, asyncio.CancelledError) as exc:
            logger.error(
                "[SelfTrigger] Runtime sync failed after committed mutation: source=%s trigger_id=%s exception_type=%s",
                source,
                trigger_id,
                exc.__class__.__name__,
            )
            return None, {
                "success": False,
                "mode": "unknown",
                "reason": "runtime_sync_failed_after_commit",
            }

    async def _cancel_session_bound_executions_after_commit(
        self,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            return await self._cancel_session_bound_executions(**kwargs)
        except (Exception, asyncio.CancelledError) as exc:
            logger.error(
                "[SelfTrigger] Cancellation cleanup failed after committed mutation: trigger_id=%s exception_type=%s",
                kwargs.get("trigger_id"),
                exc.__class__.__name__,
            )
            return {
                "success": False,
                "reason": "cancellation_failed_after_commit",
                "partial": True,
            }

    async def _cancel_session_bound_executions(
        self,
        *,
        db: Any,
        ai_instance_id: UUID,
        user_id: UUID,
        session_ids: set[UUID],
        reason: str,
        trigger_id: str | None = None,
        cancel_active_trigger_executions: bool = False,
        exclude_execution_id: str | UUID | None = None,
    ) -> dict[str, Any]:
        trigger_id_text = self._normalize_text(trigger_id)
        exclude_execution_id_text = self._normalize_text(exclude_execution_id)
        current_task = asyncio.current_task()
        cancelled_dispatch_task_ids = (
            cancel_trigger_dispatch_tasks(
                ai_instance_id=ai_instance_id,
                trigger_id=trigger_id_text,
                exclude_task=current_task,
            )
            if trigger_id_text
            else []
        )

        result_payload = {
            "cancelled_execution_count": 0,
            "cancelled_session_count": 0,
            "cancelled_execution_ids": [],
            "cancelled_session_ids": [],
            "cancelled_dispatch_task_count": len(cancelled_dispatch_task_ids),
            "cancelled_dispatch_task_ids": cancelled_dispatch_task_ids,
        }
        if not isinstance(user_id, UUID):
            return result_payload

        cancelled_execution_ids: list[str] = []
        cancelled_session_ids: set[str] = set()
        cancelled_execution_id_set: set[str] = set()

        execution_cancellations_committed = False

        try:
            from kait_os_main.crud.execution import crud_execution_state
            from kait_os_main.services.conversation.router import notify_execution_cancellations
            from kait_os_main.services.events.event_bus import get_event_bus
            from kait_os_main.services.execution.execution_backend import get_inprocess_task
            from kait_os_main.services.execution.session_runtime_state_events import (
                publish_session_runtime_state_event_snapshot,
            )
        except (Exception, asyncio.CancelledError) as exc:
            logger.error(
                "[SelfTrigger] Cancellation dependencies unavailable after dispatch cleanup: trigger_id=%s exception_type=%s",
                trigger_id_text,
                exc.__class__.__name__,
            )
            return {
                **result_payload,
                "success": False,
                "reason": "cancellation_failed_after_commit",
                "partial": True,
            }

        async def _cancel_execution_state(execution_state: Any) -> None:
            execution_id = getattr(execution_state, "execution_id", None)
            execution_id_text = str(execution_id) if execution_id is not None else ""
            if exclude_execution_id_text and execution_id_text == exclude_execution_id_text:
                return
            if not execution_id_text or execution_id_text in cancelled_execution_id_set:
                return
            cancelled = await crud_execution_state.cancel_execution(
                db=db,
                execution_id=execution_id,
                user_id=user_id,
                reason=reason,
                reason_category="cancel",
                message=reason,
            )
            if not cancelled:
                return
            cancelled_execution_id_set.add(execution_id_text)
            cancelled_execution_ids.append(execution_id_text)
            session_value = getattr(execution_state, "session_id", None)
            if isinstance(session_value, UUID):
                cancelled_session_ids.add(str(session_value))

        try:
            if cancel_active_trigger_executions and trigger_id_text:
                active_trigger_executions = await crud_execution_state.get_active_trigger_executions(
                    db,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    trigger_id=trigger_id_text,
                )
                for execution_state in active_trigger_executions:
                    if getattr(execution_state, "ai_instance_id", None) != ai_instance_id:
                        continue
                    if not self._execution_is_trigger_owned(execution_state, trigger_id=trigger_id_text):
                        continue
                    await _cancel_execution_state(execution_state)

            for session_id in sorted(session_ids, key=str):
                active_executions = await crud_execution_state.get_active_executions_for_session(
                    db,
                    session_id=session_id,
                    user_id=user_id,
                )
                for execution_state in active_executions:
                    if getattr(execution_state, "ai_instance_id", None) != ai_instance_id:
                        continue
                    if not self._execution_is_trigger_owned(execution_state, trigger_id=trigger_id_text):
                        continue
                    await _cancel_execution_state(execution_state)

            if cancelled_execution_ids:
                await self._commit_db(db)

                execution_cancellations_committed = True
                notification_delivery = await notify_execution_cancellations(
                    execution_ids=cancelled_execution_ids,
                    reason=reason,
                    logger=logger,
                    event_bus_factory=get_event_bus,
                    inprocess_task_getter=get_inprocess_task,
                )
                if not isinstance(notification_delivery, dict):
                    notification_delivery = {
                        "success": False,
                        "attempted_count": len(cancelled_execution_ids),
                        "published_count": 0,
                        "failed_count": len(cancelled_execution_ids),
                        "reason": "cancellation_notification_delivery_result_unavailable",
                        "partial": False,
                    }
                result_payload["notification_delivery"] = notification_delivery
                if notification_delivery.get("success") is False:
                    result_payload.update(
                        {
                            "success": False,
                            "reason": "cancellation_notification_delivery_failed",
                            "partial": True,
                        }
                    )
                for session_id_text in sorted(cancelled_session_ids):
                    session_uuid = self._parse_uuid(session_id_text)
                    if session_uuid is None:
                        continue
                    try:
                        await publish_session_runtime_state_event_snapshot(
                            db=db,
                            user_id=user_id,
                            session_id=session_uuid,
                            source="trigger_mutation",
                            owner_profile_id=ai_instance_id,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[SelfTrigger] Session runtime snapshot publish failed after trigger cancellation: session=%s exception_type=%s",
                            session_uuid,
                            exc.__class__.__name__,
                        )
        except (Exception, asyncio.CancelledError) as exc:
            logger.error(
                "[SelfTrigger] Cancellation cleanup partially failed after committed mutation: trigger_id=%s exception_type=%s",
                trigger_id_text,
                exc.__class__.__name__,
            )
            if cancelled_execution_ids and not execution_cancellations_committed:
                await self._rollback_db_best_effort(db)
                cancelled_execution_ids.clear()
                cancelled_session_ids.clear()
            result_payload.update(
                {
                    "success": False,
                    "reason": "cancellation_failed_after_commit",
                    "partial": True,
                    "cancelled_execution_count": len(cancelled_execution_ids),
                    "cancelled_session_count": len(cancelled_session_ids),
                    "cancelled_execution_ids": cancelled_execution_ids,
                    "cancelled_session_ids": sorted(cancelled_session_ids),
                }
            )
            return result_payload

        result_payload["cancelled_execution_count"] = len(cancelled_execution_ids)
        result_payload["cancelled_session_count"] = len(cancelled_session_ids)
        result_payload["cancelled_execution_ids"] = cancelled_execution_ids
        result_payload["cancelled_session_ids"] = sorted(cancelled_session_ids)
        return result_payload

    def _log_trigger_mutation_audit(
        self,
        *,
        ai_instance_id: UUID,
        trigger_id: str,
        source: str,
        previous_enabled: bool | None,
        next_enabled: bool | None,
        context: dict[str, Any] | None,
    ) -> None:
        log = logger.warning if previous_enabled is False and next_enabled is True else logger.info
        log(
            "[TriggerAudit] source=%s ai_instance_id=%s trigger_id=%s old_enabled=%s new_enabled=%s process_name=%s execution_id=%s session_id=%s",
            source,
            ai_instance_id,
            trigger_id,
            previous_enabled,
            next_enabled,
            os.getenv("KAIT_PROCESS_NAME") or "",
            self._resolve_current_execution_id(context),
            self._resolve_current_session_id(context),
        )

    @staticmethod
    async def _commit_db(db: Any) -> None:
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()


    @staticmethod
    async def _rollback_db_best_effort(db: Any) -> bool:
        rollback = getattr(db, "rollback", None)
        if not callable(rollback):
            return False
        try:
            await asyncio.shield(rollback())
            return True
        except BaseException as exc:
            logger.error(
                "[SelfTrigger] Cancellation rollback failed: exception_type=%s",
                exc.__class__.__name__,
            )
            return False

    def _build_listing_diagnostics(
        self,
        *,
        listed_triggers: list[dict[str, Any]],
        include_registration: bool,
        sync_runtime: bool,
        sync_attempted: bool,
        sync_error: str | None,
    ) -> dict[str, Any]:
        diagnostics: dict[str, Any] = {}

        if sync_runtime:
            runtime_sync: dict[str, Any] = {
                "attempted": sync_attempted,
                "success": sync_error is None,
            }
            if sync_error:
                runtime_sync["error"] = sync_error
            diagnostics["runtime_sync"] = runtime_sync

        if include_registration:
            enabled_items = [item for item in listed_triggers if item.get("enabled") and not item.get("is_exhausted")]
            remote_authority_trigger_ids = [
                str(item.get("trigger_id") or "")
                for item in enabled_items
                if isinstance(item.get("registration"), dict)
                and item["registration"].get("authoritative") is False
                and item["registration"].get("reason") == "runtime_registration_authority_remote"
            ]
            remote_authority_trigger_ids = [
                trigger_id for trigger_id in remote_authority_trigger_ids if trigger_id
            ]
            unregistered_enabled_trigger_ids = [
                str(item.get("trigger_id") or "")
                for item in enabled_items
                if not item.get("is_registered")
                and not (
                    isinstance(item.get("registration"), dict)
                    and item["registration"].get("authoritative") is False
                )
            ]
            unregistered_enabled_trigger_ids = [
                trigger_id for trigger_id in unregistered_enabled_trigger_ids if trigger_id
            ]
            if remote_authority_trigger_ids:
                diagnostics["remote_registration_authority"] = {
                    "runtime_owner_process": "backend",
                    "trigger_ids": remote_authority_trigger_ids,
                    "message": "Registration status is owned by the backend trigger runtime process.",
                }
            if unregistered_enabled_trigger_ids:
                diagnostics["registration_divergence"] = {
                    "persisted_enabled_count": len(enabled_items),
                    "runtime_registered_count": sum(1 for item in listed_triggers if item.get("is_registered")),
                    "unregistered_enabled_trigger_ids": unregistered_enabled_trigger_ids,
                    "message": "Persisted enabled triggers are present but not currently registered in runtime.",
                }

        return diagnostics

    def _resolve_registration(
        self,
        *,
        ai_instance_id: UUID,
        trigger_id: str,
        trigger_type: str,
        config: dict[str, Any],
        enabled: bool,
        exhausted: bool,
        loader: Any | None,
    ) -> tuple[bool, dict[str, Any]]:
        if not enabled:
            return False, {"reason": "disabled"}
        if exhausted:
            return False, {"reason": "invocation_limit_exhausted"}

        if loader is None:
            return False, {"reason": "trigger_loader_unavailable"}
        return resolve_trigger_runtime_registration(
            ai_instance_id=ai_instance_id,
            trigger_id=trigger_id,
            trigger_type=trigger_type,
            config=config,
            enabled=enabled,
            exhausted=exhausted,
            loader=loader,
        )

    def _format_trigger_item(
        self,
        *,
        ai_instance_id: UUID,
        entry: dict[str, Any],
        include_config: bool,
        include_registration: bool,
        loader: Any | None,
    ) -> dict[str, Any]:
        normalized = self._normalize_entry(entry)
        trigger_id = normalized["trigger_id"]
        trigger_type = normalized["type"]
        requested_type = normalized["requested_type"]
        config = normalized["config"]
        enabled = normalized["enabled"]

        max_invocations = normalized.get("max_invocations")
        remaining_invocations = normalized.get("remaining_invocations")
        exhausted = is_trigger_exhausted(normalized)

        public_type = requested_type if requested_type == "manual" and trigger_type == "api" else trigger_type
        item: dict[str, Any] = {
            "trigger_id": trigger_id,
            "type": public_type,
            "enabled": enabled,
            "is_exhausted": exhausted,
            "role": self._resolve_trigger_role(trigger_type, config),
        }
        if max_invocations is not None:
            item["max_invocations"] = max_invocations
        if remaining_invocations is not None:
            item["remaining_invocations"] = remaining_invocations
        if include_config:
            # Return transport settings, never the signing secret. Keep registration intact.
            item["config"] = {key: value for key, value in config.items() if key != "secret"}

        if include_registration:
            is_registered, registration = self._resolve_registration(
                ai_instance_id=ai_instance_id,
                trigger_id=trigger_id,
                trigger_type=trigger_type,
                config=config,
                enabled=enabled,
                exhausted=exhausted,
                loader=loader,
            )
            item["is_registered"] = is_registered
            item["registration"] = registration

        return item

    def _set_canonical_argument(
        self,
        args: dict[str, Any],
        key: str,
        value: Any,
        *,
        source: str,
    ) -> dict[str, Any] | None:
        if key in args and args.get(key) != value:
            return self._format_error(
                f"{source} conflicts with {key}. Provide one canonical value.",
                error_type="validation_error",
                code="CONFLICTING_SELF_TRIGGER_ARGUMENTS",
            )
        args[key] = clone_json_value(value)
        return None

    def _normalize_public_session_binding(
        self,
        session_binding: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        binding = clone_json_value(session_binding)
        raw_mode = self._normalize_text(binding.get("mode")).lower().replace("-", "_")
        session_id_text = self._normalize_text(binding.get("session_id"))
        name = self._normalize_text(binding.get("name"))

        if raw_mode:
            if raw_mode not in {"new", "explicit", "named"}:
                return None, self._format_error(
                    "session_binding.mode는 new, explicit, named 중 하나여야 합니다.",
                    error_type="validation_error",
                    code="INVALID_SESSION_BINDING",
                )
            mode = raw_mode
        else:
            if session_id_text and name:
                return None, self._format_error(
                    "session_binding.mode가 없을 때 session_id와 name을 함께 제공할 수 없습니다.",
                    error_type="validation_error",
                    code="AMBIGUOUS_SESSION_BINDING",
                )
            mode = "explicit" if session_id_text else "named" if name else "new"

        reuse_policy = self._normalize_text(binding.get("reuse_policy")).lower().replace("-", "_")
        if reuse_policy and reuse_policy not in {"skip_if_active", "allow_parallel"}:
            return None, self._format_error(
                "session_binding.reuse_policy는 skip_if_active 또는 allow_parallel이어야 합니다.",
                error_type="validation_error",
                code="INVALID_SESSION_BINDING",
            )

        if mode == "explicit":
            normalized_session_id = normalize_uuid_str(session_id_text)
            if not normalized_session_id:
                return None, self._format_error(
                    "session_binding.mode=explicit에는 유효한 UUID session_id가 필요합니다.",
                    error_type="validation_error",
                    code="INVALID_SESSION_BINDING",
                )
            if name:
                return None, self._format_error(
                    "session_binding.mode=explicit에는 name을 함께 제공하지 마세요.",
                    error_type="validation_error",
                    code="SESSION_BINDING_MODE_FIELD_MISMATCH",
                )
            binding["session_id"] = normalized_session_id
        elif mode == "named":
            if not name:
                return None, self._format_error(
                    "session_binding.mode=named에는 name이 필요합니다.",
                    error_type="validation_error",
                    code="INVALID_SESSION_BINDING",
                )
            if session_id_text:
                return None, self._format_error(
                    "session_binding.mode=named에는 session_id를 함께 제공하지 마세요.",
                    error_type="validation_error",
                    code="SESSION_BINDING_MODE_FIELD_MISMATCH",
                )
            binding["name"] = name
        elif session_id_text or name:
            return None, self._format_error(
                "session_binding.mode=new에는 session_id 또는 name을 함께 제공하지 마세요.",
                error_type="validation_error",
                code="SESSION_BINDING_MODE_FIELD_MISMATCH",
            )

        binding["mode"] = mode
        if reuse_policy:
            binding["reuse_policy"] = reuse_policy
        return binding, None

    def _structured_trigger_config_to_legacy(
        self,
        config: Any,
        *,
        trigger_type: Any = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(config, dict):
            return None, self._format_error("config는 object여야 합니다.", error_type="validation_error")

        structured_keys = [key for key in STRUCTURED_TRIGGER_CONFIG_KEYS if key in config]
        if not structured_keys:
            if config:
                return None, self._format_error(
                    "config는 schedule/event_bus/webhook/manual 중 하나의 type-specific object만 포함해야 합니다.",
                    error_type="validation_error",
                    code="UNKNOWN_TRIGGER_CONFIG_FIELD",
                )
            return {}, None
        if len(structured_keys) > 1:
            return None, self._format_error(
                "config는 schedule/event_bus/webhook/manual 중 하나의 type-specific object만 포함해야 합니다.",
                error_type="validation_error",
                code="AMBIGUOUS_TRIGGER_CONFIG",
            )

        config_key = structured_keys[0]
        normalized_requested = self._normalize_text(trigger_type).lower()
        normalized_effective = normalize_trigger_type(normalized_requested) if normalized_requested else ""
        expected_config_key = "manual" if normalized_requested == "manual" else normalized_effective
        if expected_config_key == "api":
            expected_config_key = "manual"
        if expected_config_key and config_key != expected_config_key:
            return None, self._format_error(
                f"trigger.type={normalized_requested or normalized_effective}에는 config.{expected_config_key}만 사용할 수 있습니다.",
                error_type="validation_error",
                code="TRIGGER_CONFIG_TYPE_MISMATCH",
            )

        raw_section = config.get(config_key)
        if raw_section is None:
            section: dict[str, Any] = {}
        elif isinstance(raw_section, dict):
            section = clone_json_value(raw_section)
        else:
            return None, self._format_error(
                f"config.{config_key}는 object여야 합니다.",
                error_type="validation_error",
            )

        allowed_section_keys = {
            "schedule": {"kind", "interval_seconds", "cron", "timezone"},
            "event_bus": {"topic"},
            "event": {"topic"},
            "webhook": {"secret", "signature_header", "signature_algorithm"},
            "manual": {"start_node_id"},
            "api": {"start_node_id"},
        }.get(config_key, set())
        unknown_section_keys = sorted(str(key) for key in section if key not in allowed_section_keys)
        if unknown_section_keys:
            return None, self._format_error(
                f"지원하지 않는 config.{config_key} 필드입니다: {', '.join(unknown_section_keys)}",
                error_type="validation_error",
                code="UNKNOWN_TRIGGER_CONFIG_FIELD",
            )

        if config_key == "schedule":
            has_interval = section.get("interval_seconds") not in (None, "")
            has_cron = bool(self._normalize_text(section.get("cron")))
            if not self._normalize_text(section.get("kind")) and has_interval and has_cron:
                return None, self._format_error(
                    "config.schedule에 interval_seconds와 cron을 함께 제공할 때는 kind로 하나를 선택해야 합니다.",
                    error_type="validation_error",
                    code="AMBIGUOUS_SCHEDULE_CONFIG",
                )
            raw_kind = self._normalize_text(section.get("kind")).lower()
            if raw_kind:
                if raw_kind not in {"interval", "cron"}:
                    return None, self._format_error(
                        "config.schedule.kind는 interval 또는 cron이어야 합니다.",
                        error_type="validation_error",
                        code="INVALID_SCHEDULE_KIND",
                    )
                section["schedule_kind"] = section.pop("kind")
            else:
                section.pop("kind", None)

            schedule_kind = self._normalize_text(section.get("schedule_kind")).lower()
            if schedule_kind == "interval":
                if "interval_seconds" not in section or section.get("interval_seconds") in (None, ""):
                    return None, self._format_error(
                        "config.schedule(kind=interval)는 interval_seconds가 필요합니다.",
                        error_type="validation_error",
                        code="SCHEDULE_INTERVAL_SECONDS_REQUIRED",
                    )
                if "cron" in section:
                    return None, self._format_error(
                        "config.schedule(kind=interval)에는 cron을 함께 제공하지 마세요.",
                        error_type="validation_error",
                        code="SCHEDULE_CONFIG_KIND_FIELD_MISMATCH",
                    )
            elif schedule_kind == "cron":
                if not self._normalize_text(section.get("cron")):
                    return None, self._format_error(
                        "config.schedule(kind=cron)는 cron 표현식이 필요합니다.",
                        error_type="validation_error",
                        code="SCHEDULE_CRON_REQUIRED",
                    )
                if "interval_seconds" in section:
                    return None, self._format_error(
                        "config.schedule(kind=cron)에는 interval_seconds를 함께 제공하지 마세요.",
                        error_type="validation_error",
                        code="SCHEDULE_CONFIG_KIND_FIELD_MISMATCH",
                    )

        common_config = {
            key: clone_json_value(value)
            for key, value in config.items()
            if key not in STRUCTURED_TRIGGER_CONFIG_KEYS
        }
        if common_config:
            return None, self._format_error(
                f"지원하지 않는 config 필드입니다: {', '.join(sorted(str(key) for key in common_config))}",
                error_type="validation_error",
                code="UNKNOWN_TRIGGER_CONFIG_FIELD",
            )
        return section, None

    def _normalize_unified_self_trigger_args(
        self,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if set(args.keys()) == {"request"}:
            request = args.get("request")
            if not isinstance(request, dict):
                return None, self._format_error("request는 object여야 합니다.", error_type="validation_error")
            normalized = dict(request)
            args = normalized
        else:
            normalized = dict(args)

        action = self._normalize_text(args.get("action")).lower()
        allowed_action_fields = {
            "set": {"action", "trigger", "config", "payload", "session_binding", "config_preset_id"},
            "list": {
                "action",
                "trigger_type",
                "include_disabled",
                "options",
                # Direct-handler compatibility only. The public manual admits
                # page size through options.guardrails.max_results.
                "max_results",
                "cursor",
            },
            "patch": {"action", "trigger", "config", "payload", "session_binding", "config_preset_id"},
            "rename": {"action", "trigger_id", "new_trigger_id"},
            "delete": {"action", "trigger_id", "ignore_missing"},
            "delete_many": {"action", "trigger_ids", "ignore_missing"},
        }
        if not action:
            return None, self._format_error("action은 필수입니다.", error_type="validation_error")
        if action in allowed_action_fields:
            allowed = allowed_action_fields[action] | UNIFIED_SELF_TRIGGER_OPTION_KEYS
            unknown_fields = sorted(str(key) for key in args if key not in allowed)
            if unknown_fields:
                return None, self._format_error(
                    f"지원하지 않는 self_trigger.{action} 필드입니다: {', '.join(unknown_fields)}",
                    error_type="validation_error",
                    code="UNKNOWN_SELF_TRIGGER_FIELD",
                )

        if "trigger" in args:
            trigger = args.get("trigger")
            if not isinstance(trigger, dict):
                return None, self._format_error("trigger는 object여야 합니다.", error_type="validation_error")
            unknown_trigger_keys = sorted(str(key) for key in trigger if key not in {"id", "type", "enabled", "max_invocations"})
            if unknown_trigger_keys:
                return None, self._format_error(
                    f"지원하지 않는 trigger 필드입니다: {', '.join(unknown_trigger_keys)}",
                    error_type="validation_error",
                    code="UNKNOWN_SELF_TRIGGER_FIELD",
                )
            trigger_key_map = {
                "id": "trigger_id",
                "type": "trigger_type",
                "enabled": "enabled",
                "max_invocations": "max_invocations",
            }
            for source_key, target_key in trigger_key_map.items():
                if source_key not in trigger:
                    continue
                error = self._set_canonical_argument(
                    normalized,
                    target_key,
                    trigger[source_key],
                    source=f"trigger.{source_key}",
                )
                if error:
                    return None, error

        trigger_type_for_config = None
        trigger = args.get("trigger")
        if isinstance(trigger, dict):
            trigger_type_for_config = trigger.get("type")
        if trigger_type_for_config in (None, ""):
            trigger_type_for_config = args.get("trigger_type") or args.get("type")

        if "config" in args:
            raw_config = args.get("config")
            if trigger_type_for_config in (None, "") and isinstance(raw_config, dict):
                structured_keys = [key for key in STRUCTURED_TRIGGER_CONFIG_KEYS if key in raw_config]
                if len(structured_keys) == 1:
                    inferred_type = "manual" if structured_keys[0] in {"manual", "api"} else structured_keys[0]
                    error = self._set_canonical_argument(
                        normalized,
                        "trigger_type",
                        inferred_type,
                        source=f"config.{structured_keys[0]}",
                    )
                    if error:
                        return None, error
                    trigger_type_for_config = inferred_type
            trigger_config, error = self._structured_trigger_config_to_legacy(
                raw_config,
                trigger_type=trigger_type_for_config,
            )
            if error:
                return None, error
            error = self._set_canonical_argument(
                normalized,
                "trigger_config",
                trigger_config or {},
                source="config",
            )
            if error:
                return None, error

        if "payload" in args:
            payload = args.get("payload")
            if payload is None:
                payload = {}
            if not isinstance(payload, dict):
                return None, self._format_error("payload는 object여야 합니다.", error_type="validation_error")
            unknown_payload_keys = sorted(str(key) for key in payload if key not in {"user_input"})
            if unknown_payload_keys:
                return None, self._format_error(
                    f"지원하지 않는 payload 필드입니다: {', '.join(unknown_payload_keys)}",
                    error_type="validation_error",
                    code="UNKNOWN_SELF_TRIGGER_FIELD",
                )
            error = self._set_canonical_argument(
                normalized,
                "input_payload",
                payload,
                source="payload",
            )
            if error:
                return None, error

        if "session_binding" in args:
            session_binding = args.get("session_binding")
            if not isinstance(session_binding, dict):
                return None, self._format_error("session_binding은 object여야 합니다.", error_type="validation_error")
            unknown_binding_keys = sorted(
                str(key)
                for key in session_binding
                if key not in {"mode", "session_id", "name", "display_name", "create_if_missing", "reuse_policy"}
            )
            if unknown_binding_keys:
                return None, self._format_error(
                    f"지원하지 않는 session_binding 필드입니다: {', '.join(unknown_binding_keys)}",
                    error_type="validation_error",
                    code="UNKNOWN_SELF_TRIGGER_FIELD",
                )
            normalized_binding, binding_error = self._normalize_public_session_binding(session_binding)
            if binding_error:
                return None, binding_error
            normalized["session_binding"] = normalized_binding

        if action == "set" and not self._normalize_text(normalized.get("trigger_type") or normalized.get("type")):
            return None, self._format_error(
                "set action requires trigger.type or one type-specific config section.",
                error_type="validation_error",
                code="TRIGGER_TYPE_REQUIRED",
            )

        if action == "list":
            options = normalized.get("options")
            if options is None:
                options = {}
            if not isinstance(options, dict):
                return None, self._format_error(
                    "options는 object여야 합니다.",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            unknown_options = sorted(str(key) for key in options if key != "guardrails")
            if unknown_options:
                return None, self._format_error(
                    f"지원하지 않는 options 필드입니다: {', '.join(unknown_options)}",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            guardrails = options.get("guardrails")
            if guardrails is None:
                guardrails = {}
            if not isinstance(guardrails, dict):
                return None, self._format_error(
                    "options.guardrails는 object여야 합니다.",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            unknown_guardrails = sorted(
                str(key) for key in guardrails if key != "max_results"
            )
            if unknown_guardrails:
                return None, self._format_error(
                    "지원하지 않는 options.guardrails 필드입니다: "
                    + ", ".join(unknown_guardrails),
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )

            nested_max_results_present = "max_results" in guardrails
            legacy_max_results_present = "max_results" in normalized
            if (
                nested_max_results_present
                and legacy_max_results_present
                and guardrails.get("max_results") != normalized.get("max_results")
            ):
                return None, self._format_error(
                    "max_results와 options.guardrails.max_results가 충돌합니다.",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            raw_max_results = (
                guardrails.get("max_results")
                if nested_max_results_present
                else normalized.get("max_results", self._public_list_max_results)
            )
            raw_cursor = normalized.get("cursor", 0)
            if type(raw_max_results) is not int or type(raw_cursor) is not int:
                return None, self._format_error(
                    "max_results와 cursor는 정수여야 합니다.",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            max_results = raw_max_results
            cursor = raw_cursor
            if max_results < 1 or max_results > self._public_list_max_results or cursor < 0:
                return None, self._format_error(
                    f"max_results는 1..{self._public_list_max_results}, cursor는 0 이상이어야 합니다.",
                    error_type="validation_error",
                    code="INVALID_LIST_PAGE",
                )
            normalized["max_results"] = max_results
            normalized["cursor"] = cursor

        for canonical_key in ("trigger", "config", "payload", "options"):
            normalized.pop(canonical_key, None)
        return normalized, None

    def _project_public_result(
        self,
        action: str,
        result: dict[str, Any],
        *,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(result, dict):
            return self._format_error("self_trigger 결과 형식이 올바르지 않습니다.")
        if result.get("success") is False:
            return {
                key: clone_json_value(result[key])
                for key in ("success", "status", "error")
                if key in result
            }

        common_fields = {"success", "status", "message"}
        action_fields = {
            "set": {"trigger", "runtime_sync", "cancellation"},
            "patch": {"trigger", "runtime_sync", "cancellation"},
            "rename": {"trigger", "rename", "runtime_sync", "cancellation"},
            "delete": {"trigger_id", "removed_trigger", "remaining_count", "runtime_sync", "cancellation"},
            "delete_many": {
                "trigger_ids",
                "removed_triggers",
                "removed_count",
                "missing_trigger_ids",
                "remaining_count",
                "runtime_sync",
                "cancellation",
            },
        }
        if action != "list":
            allowed = common_fields | action_fields.get(action, set())
            return {
                key: clone_json_value(value)
                for key, value in result.items()
                if key in allowed
            }

        triggers = result.get("triggers")
        if not isinstance(triggers, list):
            triggers = []
        total_count = int(result.get("total_count") or len(triggers))
        next_cursor = result.get("next_cursor")
        projected: dict[str, Any] = {
            "success": True,
            "status": str(result.get("status") or "ok"),
            "count": len(triggers),
            "total_count": total_count,
            "triggers": clone_json_value(triggers),
            "truncated": bool(result.get("truncated")),
        }
        if "triggers_enabled" in result:
            projected["triggers_enabled"] = bool(result.get("triggers_enabled"))
        if projected["truncated"] and isinstance(next_cursor, int):
            projected["next_cursor"] = next_cursor
        diagnostics = result.get("diagnostics")
        if isinstance(diagnostics, dict) and isinstance(diagnostics.get("runtime_sync"), dict):
            projected["runtime_sync"] = self._format_runtime_sync_summary(diagnostics["runtime_sync"])
        return projected

    async def execute_self_trigger(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Unified action dispatcher for the `self_trigger` UTCP manual.

        The public consolidated tool is named `self_trigger` and carries an
        action field, while older manuals still route to set/list/edit/remove
        method names directly. Keep both surfaces backed by the same handler so
        runtime tool binding cannot advertise a usable unified manual that the
        native dispatcher then rejects as an unknown tool.
        """

        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None
        args, error = self._normalize_unified_self_trigger_args(args)
        if error:
            return error
        assert args is not None

        action = self._normalize_text(args.get("action")).lower()
        if action in {"", "list"}:
            delegated_args = dict(args)
            delegated_args.pop("action", None)
            result = await self._execute_self_trigger_list(delegated_args, context)
            return self._project_public_result("list", result, args=delegated_args)

        if action == "set":
            delegated_args = dict(args)
            delegated_args.pop("action", None)
            result = await self._execute_self_trigger_set(delegated_args, context)
            return self._project_public_result("set", result, args=delegated_args)

        if action == "delete":
            delegated_args = dict(args)
            delegated_args.pop("action", None)
            result = await self._execute_self_trigger_delete(delegated_args, context)
            return self._project_public_result("delete", result, args=delegated_args)


        if action == "delete_many":
            delegated_args = dict(args)
            delegated_args.pop("action", None)
            result = await self._execute_self_trigger_delete_many(delegated_args, context)
            return self._project_public_result("delete_many", result, args=delegated_args)

        if action == "rename":
            delegated_args = dict(args)
            delegated_args.pop("action", None)
            result = await self._execute_self_trigger_rename(delegated_args, context)
            return self._project_public_result("rename", result, args=delegated_args)

        if action == "patch":
            trigger_id = self._normalize_text(args.get("trigger_id"))
            if not trigger_id:
                return self._format_error("trigger_id는 필수입니다.", error_type="validation_error")

            update_keys = (
                "trigger_type",
                "type",
                "enabled",
                "max_invocations",
                "merge_config",
                "trigger_config",
                "config",
                "start_node_id",
                "input_payload",
                "user_input",
                "input_type",
                "session_id",
                "world_session_id",
                "session_binding",
                "use_current_session",
                "config_preset_id",
            )
            updates = {key: clone_json_value(args[key]) for key in update_keys if key in args}
            if not updates:
                return self._format_error(
                    "patch action requires at least one field to update.",
                    error_type="validation_error",
                )

            delegated_args: dict[str, Any] = {
                "trigger_id": trigger_id,
                "updates": updates,
                **{key: args[key] for key in UNIFIED_SELF_TRIGGER_OPTION_KEYS if key in args},
            }
            result = await self._execute_self_trigger_patch(delegated_args, context)
            return self._project_public_result("patch", result, args=delegated_args)

        return self._format_error(
            f"지원하지 않는 self_trigger action입니다: {action or '<empty>'}",
            error_type="validation_error",
        )

    async def _execute_self_trigger_rename(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 기존 트리거 identity key를 원자적으로 변경합니다."""
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        trigger_id = self._normalize_text(args.get("trigger_id"))
        new_trigger_id = self._normalize_text(args.get("new_trigger_id"))
        serialize_mutation = coerce_bool(args.get("serialize_mutation", True), True)
        include_config = coerce_bool(args.get("include_config", False), False)
        include_registration = coerce_bool(args.get("include_registration", False), False)

        if not trigger_id:
            return self._format_error("trigger_id는 필수입니다.", error_type="validation_error")
        if not new_trigger_id:
            return self._format_error("new_trigger_id는 필수입니다.", error_type="validation_error")
        if trigger_id == new_trigger_id:
            return self._format_error(
                "new_trigger_id는 기존 trigger_id와 달라야 합니다.",
                error_type="validation_error",
                code="SAME_TRIGGER_ID",
            )

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:
            async def _mutate() -> dict[str, Any]:
                ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
                if not ai_instance:
                    return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}", error_type="not_found")

                pipeline = clone_json_value(getattr(ai_instance, "cognitive_pipeline", {}) or {})
                if not isinstance(pipeline, dict):
                    return self._format_error("cognitive_pipeline 형식이 올바르지 않습니다.", error_type="validation_error")

                triggers = self._upsert_pipeline_triggers(pipeline)
                index = self._find_trigger_index(triggers, trigger_id)
                if index < 0:
                    return self._format_error(f"트리거 '{trigger_id}'를 찾을 수 없습니다.", error_type="not_found")
                conflict_index = self._find_trigger_index(triggers, new_trigger_id)
                if conflict_index >= 0:
                    return self._format_error(
                        f"트리거 '{new_trigger_id}'가 이미 존재합니다.",
                        error_type="conflict",
                        code="TRIGGER_ID_ALREADY_EXISTS",
                    )

                current_entry = triggers[index] if isinstance(triggers[index], dict) else {}
                renamed_entry = clone_json_value(current_entry)
                if not isinstance(renamed_entry, dict):
                    renamed_entry = {}
                renamed_entry["trigger_id"] = new_trigger_id
                triggers[index] = renamed_entry

                current_normalized = self._normalize_entry(current_entry) if isinstance(current_entry, dict) else {
                    "config": {}
                }
                session_ids_to_cancel = self._extract_bound_session_ids(current_normalized.get("config"))
                updated_instance = await self._update_ai_pipeline(db, ai_instance_uuid, pipeline)
                await self._commit_db(db)
                loader, runtime_sync = await self._sync_trigger_runtime_after_commit(
                    updated_instance,
                    trigger_id=new_trigger_id,
                    source="self_trigger_rename",
                )
                runtime_sync.setdefault("old_trigger_id", trigger_id)
                runtime_sync.setdefault("new_trigger_id", new_trigger_id)

                trigger_item = self._format_trigger_item(
                    ai_instance_id=ai_instance_uuid,
                    entry=renamed_entry,
                    include_config=include_config,
                    include_registration=include_registration,
                    loader=loader,
                )

                cancel_result = await self._cancel_session_bound_executions_after_commit(
                    db=db,
                    ai_instance_id=ai_instance_uuid,
                    user_id=getattr(ai_instance, "user_id", None),
                    session_ids=session_ids_to_cancel,
                    reason=(
                        f"Trigger '{trigger_id}' was renamed to '{new_trigger_id}' "
                        "and its old bound runtime was cancelled"
                    ),
                    trigger_id=trigger_id,
                    cancel_active_trigger_executions=True,
                    exclude_execution_id=self._resolve_current_execution_id(context),
                )

                result_payload = {
                    "status": "renamed",
                    "message": f"트리거 '{trigger_id}'의 이름이 '{new_trigger_id}'로 변경되었습니다.",
                    "trigger": trigger_item,
                    "rename": {"from": trigger_id, "to": new_trigger_id},
                    "runtime_sync": self._format_runtime_sync_summary(runtime_sync),
                }
                self._merge_non_empty_cancellation_result(result_payload, cancel_result)
                return self._format_result(result_payload)

            return await self._run_mutation(
                ai_instance_uuid=ai_instance_uuid,
                serialize_mutation=serialize_mutation,
                mutation=_mutate,
            )
        except Exception as exc:
            if self._is_session_flushing_error(exc) or "provisioning a new connection" in str(exc) or "concurrent operations" in str(exc).lower():
                logger.warning(
                    "[SelfTrigger] self_trigger_rename concurrent db operation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_session_flushing_error()
            logger.error("[SelfTrigger] self_trigger_rename failed: exception_type=%s", exc.__class__.__name__)
            return self._format_error("트리거 이름 변경 중 내부 오류가 발생했습니다.")

    async def _execute_self_trigger_set(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 트리거를 생성/교체합니다."""
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        trigger_id = self._normalize_text(args.get("trigger_id"))
        raw_trigger_type = args.get("trigger_type") or args.get("type")
        enabled_provided = "enabled" in args
        requested_enabled = coerce_bool(args.get("enabled"), True) if enabled_provided else None
        use_current_session = coerce_bool(args.get("use_current_session", True), True)
        use_current_session_provided = "use_current_session" in args
        serialize_mutation = coerce_bool(args.get("serialize_mutation", True), True)
        include_config = coerce_bool(args.get("include_config", False), False)
        include_registration = coerce_bool(args.get("include_registration", False), False)
        preserve_existing_payload_when_omitted = coerce_bool(
            args.get("preserve_existing_payload_when_omitted", True),
            True,
        )
        update_mode = self._normalize_text(args.get("update_mode") or "patch").lower()
        if update_mode not in {"patch", "replace"}:
            return self._format_error("update_mode는 patch 또는 replace여야 합니다.", error_type="validation_error")

        if not trigger_id:
            return self._format_error("trigger_id는 필수입니다.", error_type="validation_error")

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:
            async def _mutate() -> dict[str, Any]:
                ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
                if not ai_instance:
                    return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}", error_type="not_found")

                pipeline = clone_json_value(getattr(ai_instance, "cognitive_pipeline", {}) or {})
                if not isinstance(pipeline, dict):
                    return self._format_error("cognitive_pipeline 형식이 올바르지 않습니다.", error_type="validation_error")

                triggers = self._upsert_pipeline_triggers(pipeline)
                index = self._find_trigger_index(triggers, trigger_id)
                existing_entry = triggers[index] if index >= 0 and isinstance(triggers[index], dict) else {}
                normalized_existing = self._normalize_entry(existing_entry) if index >= 0 else None
                existing_trigger = normalized_existing is not None

                existing_requested_type = normalized_existing["requested_type"] if normalized_existing else "api"
                existing_effective_type = normalized_existing["type"] if normalized_existing else "api"
                existing_config = clone_json_value(normalized_existing["config"]) if normalized_existing else {}
                enabled = (
                    bool(requested_enabled)
                    if enabled_provided
                    else normalized_existing["enabled"] if normalized_existing else True
                )

                if raw_trigger_type in (None, ""):
                    requested_trigger_type = existing_requested_type if existing_trigger else "api"
                    trigger_type = existing_effective_type if existing_trigger else "api"
                else:
                    requested_trigger_type, trigger_type = self._resolve_requested_and_effective_type(
                        raw_trigger_type,
                        fallback_type=existing_effective_type if existing_trigger else "api",
                    )
                if trigger_type not in SUPPORTED_TRIGGER_TYPES:
                    return self._format_error(
                        f"지원하지 않는 trigger_type입니다: {trigger_type} (지원: {TRIGGER_TYPE_CHOICES})",
                        error_type="validation_error",
                    )

                incoming_trigger_config = args.get("trigger_config")
                if incoming_trigger_config is None and "config" in args:
                    incoming_trigger_config = args.get("config")
                if incoming_trigger_config is not None and not isinstance(incoming_trigger_config, dict):
                    return self._format_error("trigger_config는 object여야 합니다.", error_type="validation_error")

                if existing_trigger and update_mode == "patch":
                    next_config = clone_json_value(existing_config)
                    if isinstance(incoming_trigger_config, dict):
                        next_config = self._deep_merge_dict(next_config, incoming_trigger_config)
                elif isinstance(incoming_trigger_config, dict):
                    next_config = clone_json_value(incoming_trigger_config)
                else:
                    next_config = {}

                if "start_node_id" in args:
                    start_node_id = self._normalize_text(args.get("start_node_id"))
                    if start_node_id:
                        next_config["start_node_id"] = start_node_id
                    else:
                        next_config.pop("start_node_id", None)

                payload_shortcuts_provided = "user_input" in args or "input_type" in args
                existing_payload = next_config.get("input_payload")
                if "input_payload" in args:
                    input_payload = args.get("input_payload")
                    if input_payload is None:
                        payload = {}
                    elif isinstance(input_payload, dict):
                        # Schema defaults may inject {} even when caller omitted input_payload.
                        # In patch+preserve mode, keep existing payload unless a real payload patch exists.
                        if (
                            existing_trigger
                            and update_mode == "patch"
                            and preserve_existing_payload_when_omitted
                            and not payload_shortcuts_provided
                            and not input_payload
                            and isinstance(existing_payload, dict)
                        ):
                            payload = clone_json_value(existing_payload)
                        else:
                            payload = clone_json_value(input_payload)
                    else:
                        return self._format_error("input_payload는 object여야 합니다.", error_type="validation_error")
                elif preserve_existing_payload_when_omitted and isinstance(existing_payload, dict):
                    payload = clone_json_value(existing_payload)
                else:
                    payload = {}

                if "user_input" in args:
                    payload["user_input"] = args.get("user_input")
                if "input_type" in args:
                    input_type = self._normalize_text(args.get("input_type"))
                    if input_type:
                        payload["input_type"] = input_type
                    else:
                        payload.pop("input_type", None)
                next_config["input_payload"] = payload

                if "session_binding" in args:
                    session_binding = args.get("session_binding")
                    if session_binding in (None, ""):
                        next_config.pop("session_binding", None)
                    elif isinstance(session_binding, dict) or isinstance(session_binding, str):
                        next_config["session_binding"] = clone_json_value(session_binding)
                    else:
                        return self._format_error("session_binding은 object 또는 string이어야 합니다.", error_type="validation_error")

                if "session_id" in args:
                    explicit_session_id = args.get("session_id")
                    if explicit_session_id in (None, ""):
                        next_config.pop("session_id", None)
                        existing_binding = next_config.get("session_binding")
                        if isinstance(existing_binding, dict) and str(existing_binding.get("mode") or "").strip().lower() == "explicit":
                            next_config.pop("session_binding", None)
                        payload_for_session = next_config.get("input_payload")
                        if isinstance(payload_for_session, dict):
                            payload_for_session.pop("session_id", None)
                    else:
                        normalized_session_id = normalize_uuid_str(explicit_session_id)
                        if not normalized_session_id:
                            return self._format_error("session_id는 UUID 문자열이어야 합니다.", error_type="validation_error")
                        next_config["session_id"] = normalized_session_id
                else:
                    should_bind_current_session = False
                    if use_current_session_provided:
                        should_bind_current_session = use_current_session
                    elif not existing_trigger:
                        should_bind_current_session = True
                    if should_bind_current_session:
                        current_session_id = self._resolve_current_session_id(context)
                        if current_session_id:
                            next_config["session_id"] = current_session_id

                if "world_session_id" in args:
                    explicit_world_session_id = args.get("world_session_id")
                    if explicit_world_session_id in (None, ""):
                        next_config.pop("world_session_id", None)
                        payload_for_world_session = next_config.get("input_payload")
                        if isinstance(payload_for_world_session, dict):
                            payload_for_world_session.pop("world_session_id", None)
                    else:
                        normalized_world_session_id = normalize_uuid_str(explicit_world_session_id)
                        if not normalized_world_session_id:
                            return self._format_error("world_session_id는 UUID 문자열이어야 합니다.", error_type="validation_error")
                        next_config["world_session_id"] = normalized_world_session_id

                if "config_preset_id" in args:
                    config_preset_id = self._normalize_text(args.get("config_preset_id"))
                    if config_preset_id:
                        next_config["config_preset_id"] = config_preset_id
                    else:
                        next_config.pop("config_preset_id", None)

                normalized_config = normalize_trigger_config(trigger_type, next_config)
                validation_error = self._validate_trigger_config(trigger_type, normalized_config)
                if validation_error:
                    return self._format_error(validation_error, error_type="validation_error")

                invocation_entry = {
                    "max_invocations": normalized_existing.get("max_invocations") if normalized_existing else None,
                    "remaining_invocations": normalized_existing.get("remaining_invocations") if normalized_existing else None,
                }
                if "max_invocations" in args:
                    try:
                        parsed_max_invocations = self._validate_invocation_limit_field(
                            args.get("max_invocations"),
                            field_name="max_invocations",
                        )
                    except ValueError as exc:
                        return self._format_error(str(exc), error_type="validation_error")
                    previous_max_invocations = invocation_entry.get("max_invocations")
                    invocation_entry["max_invocations"] = parsed_max_invocations
                    if not existing_trigger or parsed_max_invocations != previous_max_invocations:
                        invocation_entry["remaining_invocations"] = parsed_max_invocations
                invocation_entry = recharge_trigger_invocation_limit_on_enable(
                    {
                        **invocation_entry,
                        "enabled": enabled,
                    },
                    previously_enabled=normalized_existing.get("enabled") if normalized_existing else None,
                )
                invocation_entry.pop("enabled", None)

                previous_session_ids = self._extract_bound_session_ids(existing_config) if existing_trigger else set()
                next_session_ids = self._extract_bound_session_ids(normalized_config)
                session_ids_to_cancel = (previous_session_ids | next_session_ids) if not enabled else (previous_session_ids - next_session_ids)

                next_entry = {
                    "trigger_id": trigger_id,
                    "type": trigger_type,
                    "requested_type": requested_trigger_type,
                    "config": normalized_config,
                    "enabled": enabled,
                    **invocation_entry,
                }
                action = "created"
                if index >= 0:
                    triggers[index] = {**existing_entry, **next_entry}
                    action = "updated"
                else:
                    triggers.append(next_entry)

                updated_instance = await self._update_ai_pipeline(db, ai_instance_uuid, pipeline)
                await self._commit_db(db)
                self._log_trigger_mutation_audit(
                    ai_instance_id=ai_instance_uuid,
                    trigger_id=trigger_id,
                    source="self_trigger_set",
                    previous_enabled=normalized_existing.get("enabled") if normalized_existing else None,
                    next_enabled=enabled,
                    context=context,
                )
                loader, runtime_sync = await self._sync_trigger_runtime_after_commit(
                    updated_instance,
                    trigger_id=trigger_id,
                    source="self_trigger_set",
                )

                trigger_item = self._format_trigger_item(
                    ai_instance_id=ai_instance_uuid,
                    entry=next_entry,
                    include_config=include_config,
                    include_registration=include_registration,
                    loader=loader,
                )
                cancel_result = await self._cancel_session_bound_executions_after_commit(
                    db=db,
                    ai_instance_id=ai_instance_uuid,
                    user_id=getattr(ai_instance, "user_id", None),
                    session_ids=session_ids_to_cancel,
                    reason=f"Trigger '{trigger_id}' {action} and session binding/runtime was updated",
                    trigger_id=trigger_id,
                    cancel_active_trigger_executions=not enabled,
                    exclude_execution_id=self._resolve_current_execution_id(context),
                )

                result_payload = {
                    "status": action,
                    "message": self._build_trigger_result_message(trigger_id=trigger_id, action=action, trigger_item=trigger_item),
                    "trigger": trigger_item,
                    "runtime_sync": self._format_runtime_sync_summary(runtime_sync),
                }
                self._merge_non_empty_cancellation_result(result_payload, cancel_result)

                return self._format_result(result_payload)

            return await self._run_mutation(
                ai_instance_uuid=ai_instance_uuid,
                serialize_mutation=serialize_mutation,
                mutation=_mutate,
            )

        except Exception as exc:
            if self._is_session_flushing_error(exc):
                logger.warning(
                    "[SelfTrigger] self_trigger_set concurrent mutation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_session_flushing_error()
            logger.error("[SelfTrigger] self_trigger_set failed: exception_type=%s", exc.__class__.__name__)
            return self._format_error("트리거 설정 중 내부 오류가 발생했습니다.")

    async def _execute_self_trigger_list(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 트리거 목록과 등록 상태를 조회합니다."""
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        trigger_type_filter_input = self._normalize_text(args.get("trigger_type") or args.get("type")).lower()
        type_basis = self._normalize_text(args.get("type_basis") or "requested").lower() or "requested"
        if type_basis not in {"requested", "effective"}:
            return self._format_error("type_basis는 requested 또는 effective여야 합니다.", error_type="validation_error")

        trigger_type_filter_requested = ""
        trigger_type_filter_effective = ""
        if trigger_type_filter_input:
            trigger_type_filter_effective = normalize_trigger_type(trigger_type_filter_input)
            if trigger_type_filter_effective not in SUPPORTED_TRIGGER_TYPES:
                return self._format_error(
                    f"지원하지 않는 trigger_type 필터입니다: {trigger_type_filter_effective}",
                    error_type="validation_error",
                )
            if trigger_type_filter_input == "manual":
                trigger_type_filter_requested = "manual"
            else:
                trigger_type_filter_requested = trigger_type_filter_effective

        include_disabled = coerce_bool(args.get("include_disabled", True), True)
        max_results = int(args.get("max_results") or self._public_list_max_results)
        cursor = int(args.get("cursor") or 0)
        include_config = coerce_bool(args.get("include_config", False), False)
        include_registration = coerce_bool(args.get("include_registration", False), False)
        sync_runtime = coerce_bool(args.get("sync_runtime", include_registration), include_registration)

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:
            ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
            if not ai_instance:
                return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}", error_type="not_found")

            loader = self._get_trigger_loader()
            sync_attempted = False
            sync_error: str | None = None
            sync_result: dict[str, Any] | None = None
            if sync_runtime:
                if loader is None:
                    sync_error = "trigger_loader_unavailable"
                else:
                    owns_trigger_runtime, non_owner_reason = should_register_trigger_runtime_in_process()
                    if not owns_trigger_runtime:
                        sync_result = await request_trigger_runtime_reload(
                            ai_instance_id=ai_instance_uuid,
                            user_id=getattr(ai_instance, "user_id", None),
                            source="self_trigger_list_sync_runtime",
                        )
                        sync_result.setdefault(
                            "local_registration_skipped_reason",
                            non_owner_reason or "non_trigger_owner_process",
                        )
                        sync_attempted = bool(sync_result.get("attempted"))
                        if not sync_result.get("success"):
                            sync_error = str(sync_result.get("reason") or sync_result.get("error") or "runtime_sync_failed")
                    else:
                        sync_attempted = True
                        try:
                            await loader.load_triggers_for_instance(ai_instance)
                            sync_result = {
                                "mode": "owner_direct",
                                "attempted": True,
                                "success": True,
                                "runtime_owner_process": "backend",
                            }
                        except Exception as exc:
                            sync_error = "runtime_sync_failed"
                            sync_result = {
                                "mode": "owner_direct",
                                "attempted": True,
                                "success": False,
                                "reason": sync_error,
                                "runtime_owner_process": "backend",
                            }
                            logger.warning("[SelfTrigger] trigger runtime sync failed: exception_type=%s", exc.__class__.__name__)

            definitions = parse_trigger_definitions(getattr(ai_instance, "cognitive_pipeline", {}) or {})
            matched_definitions: list[dict[str, Any]] = []

            for definition in definitions:
                dumped = definition.model_dump()
                normalized = self._normalize_entry(dumped)
                if trigger_type_filter_effective:
                    if type_basis == "effective":
                        if normalized["type"] != trigger_type_filter_effective:
                            continue
                    elif normalized["requested_type"] != trigger_type_filter_requested:
                        continue
                if not include_disabled and (not normalized["enabled"] or is_trigger_exhausted(normalized)):
                    continue
                matched_definitions.append(normalized)

            total_count = len(matched_definitions)
            page_definitions = matched_definitions[cursor : cursor + max_results]
            listed_triggers = [
                self._format_trigger_item(
                    ai_instance_id=ai_instance_uuid,
                    entry=normalized,
                    include_config=include_config,
                    include_registration=include_registration,
                    loader=loader,
                )
                for normalized in page_definitions
            ]
            gate_enabled = instance_triggers_enabled(ai_instance)
            if not gate_enabled and include_registration:
                for item in listed_triggers:
                    item.update(is_registered=False, registration={"reason": "ai_triggers_paused"})
            next_cursor = cursor + len(listed_triggers)

            result_payload: dict[str, Any] = {
                "ai_instance_id": str(ai_instance_uuid),
                "triggers_enabled": gate_enabled,
                "count": len(listed_triggers),
                "total_count": total_count,
                "triggers": listed_triggers,
                "truncated": next_cursor < total_count,
            }
            if next_cursor < total_count:
                result_payload["next_cursor"] = next_cursor
            if trigger_type_filter_effective:
                result_payload["filter"] = {
                    "trigger_type": trigger_type_filter_input,
                    "type_basis": type_basis,
                }
            if include_registration:
                result_payload["registered_count"] = sum(1 for item in listed_triggers if item.get("is_registered"))

            diagnostics = self._build_listing_diagnostics(
                listed_triggers=listed_triggers,
                include_registration=include_registration,
                sync_runtime=sync_runtime,
                sync_attempted=sync_attempted,
                sync_error=sync_error,
            )
            if sync_result:
                runtime_sync = diagnostics.setdefault("runtime_sync", {})
                runtime_sync.update(sync_result)
            if diagnostics:
                result_payload["diagnostics"] = diagnostics

            return self._format_result(result_payload)

        except Exception as exc:
            if self._is_session_flushing_error(exc) or "provisioning a new connection" in str(exc) or "concurrent operations" in str(exc).lower():
                logger.warning(
                    "[SelfTrigger] self_trigger_list concurrent db operation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_error(
                    "The trigger system is currently busy. Please try again shortly.",
                    error_type="concurrency_error",
                    code="RESOURCE_BUSY",
                    retryable=True,
                    retry_after_ms=self._default_retry_after_ms,
                )
            logger.error("[SelfTrigger] self_trigger_list failed: exception_type=%s", exc.__class__.__name__)
            return self._format_error("트리거 목록 조회 중 내부 오류가 발생했습니다.")

    async def _execute_self_trigger_patch(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 기존 트리거를 편집합니다."""
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        trigger_id = self._normalize_text(args.get("trigger_id"))
        updates = args.get("updates")
        serialize_mutation = coerce_bool(args.get("serialize_mutation", True), True)
        include_config = coerce_bool(args.get("include_config", False), False)
        include_registration = coerce_bool(args.get("include_registration", False), False)

        if not trigger_id:
            return self._format_error("trigger_id는 필수입니다.", error_type="validation_error")
        if not isinstance(updates, dict):
            return self._format_error("updates는 object여야 합니다.", error_type="validation_error")

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:
            async def _mutate() -> dict[str, Any]:
                ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
                if not ai_instance:
                    return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}", error_type="not_found")

                pipeline = clone_json_value(getattr(ai_instance, "cognitive_pipeline", {}) or {})
                if not isinstance(pipeline, dict):
                    return self._format_error("cognitive_pipeline 형식이 올바르지 않습니다.", error_type="validation_error")

                triggers = self._upsert_pipeline_triggers(pipeline)
                index = self._find_trigger_index(triggers, trigger_id)
                if index < 0:
                    return self._format_error(f"트리거 '{trigger_id}'를 찾을 수 없습니다.", error_type="not_found")

                current_entry = triggers[index] if isinstance(triggers[index], dict) else {}
                normalized_current = self._normalize_entry(current_entry)

                current_type = normalized_current["type"]
                current_requested_type = normalized_current["requested_type"]
                next_requested_type, next_type = self._resolve_requested_and_effective_type(
                    updates.get("trigger_type") or updates.get("type") or current_requested_type or current_type,
                    fallback_type=current_type,
                )
                if next_type not in SUPPORTED_TRIGGER_TYPES:
                    return self._format_error(
                        f"지원하지 않는 trigger_type입니다: {next_type} (지원: {TRIGGER_TYPE_CHOICES})",
                        error_type="validation_error",
                    )

                next_enabled = normalized_current["enabled"]
                if "enabled" in updates:
                    next_enabled = coerce_bool(updates.get("enabled"), True)

                merge_config = coerce_bool(updates.get("merge_config", True), True)
                config_patch = updates.get("trigger_config")
                if config_patch is None and isinstance(updates.get("config"), dict):
                    config_patch = updates.get("config")
                if config_patch is not None and not isinstance(config_patch, dict):
                    return self._format_error("updates.trigger_config는 object여야 합니다.", error_type="validation_error")

                next_config = clone_json_value(normalized_current["config"])
                if config_patch is not None:
                    if merge_config:
                        next_config = self._deep_merge_dict(next_config, config_patch)
                    else:
                        next_config = clone_json_value(config_patch)

                if "start_node_id" in updates:
                    start_node_id = self._normalize_text(updates.get("start_node_id"))
                    if start_node_id:
                        next_config["start_node_id"] = start_node_id
                    else:
                        next_config.pop("start_node_id", None)

                if "config_preset_id" in updates:
                    config_preset_id = self._normalize_text(updates.get("config_preset_id"))
                    if config_preset_id:
                        next_config["config_preset_id"] = config_preset_id
                    else:
                        next_config.pop("config_preset_id", None)

                if "input_payload" in updates:
                    input_payload = updates.get("input_payload")
                    if input_payload is None:
                        next_config["input_payload"] = {}
                    elif isinstance(input_payload, dict):
                        next_config["input_payload"] = clone_json_value(input_payload)
                    else:
                        return self._format_error("updates.input_payload는 object여야 합니다.", error_type="validation_error")

                payload = next_config.get("input_payload")
                if not isinstance(payload, dict):
                    payload = {}
                if "user_input" in updates:
                    payload["user_input"] = updates.get("user_input")
                if "input_type" in updates:
                    input_type = self._normalize_text(updates.get("input_type"))
                    if input_type:
                        payload["input_type"] = input_type
                    else:
                        payload.pop("input_type", None)
                next_config["input_payload"] = payload

                if "session_binding" in updates:
                    session_binding = updates.get("session_binding")
                    if session_binding in (None, ""):
                        next_config.pop("session_binding", None)
                    elif isinstance(session_binding, dict) or isinstance(session_binding, str):
                        next_config["session_binding"] = clone_json_value(session_binding)
                    else:
                        return self._format_error("updates.session_binding은 object 또는 string이어야 합니다.", error_type="validation_error")

                use_current_session = coerce_bool(updates.get("use_current_session", True), True)
                use_current_session_provided = "use_current_session" in updates
                if "session_id" in updates:
                    explicit_session_id = updates.get("session_id")
                    if explicit_session_id in (None, ""):
                        next_config.pop("session_id", None)
                        existing_binding = next_config.get("session_binding")
                        if isinstance(existing_binding, dict) and str(existing_binding.get("mode") or "").strip().lower() == "explicit":
                            next_config.pop("session_binding", None)
                        payload_for_session = next_config.get("input_payload")
                        if isinstance(payload_for_session, dict):
                            payload_for_session.pop("session_id", None)
                    else:
                        normalized_session_id = normalize_uuid_str(explicit_session_id)
                        if not normalized_session_id:
                            return self._format_error(
                                "updates.session_id는 UUID 문자열이어야 합니다.",
                                error_type="validation_error",
                            )
                        next_config["session_id"] = normalized_session_id
                elif use_current_session_provided and use_current_session:
                    current_session_id = self._resolve_current_session_id(context)
                    if current_session_id:
                        next_config["session_id"] = current_session_id

                if "world_session_id" in updates:
                    explicit_world_session_id = updates.get("world_session_id")
                    if explicit_world_session_id in (None, ""):
                        next_config.pop("world_session_id", None)
                        payload_for_world_session = next_config.get("input_payload")
                        if isinstance(payload_for_world_session, dict):
                            payload_for_world_session.pop("world_session_id", None)
                    else:
                        normalized_world_session_id = normalize_uuid_str(explicit_world_session_id)
                        if not normalized_world_session_id:
                            return self._format_error(
                                "updates.world_session_id는 UUID 문자열이어야 합니다.",
                                error_type="validation_error",
                            )
                        next_config["world_session_id"] = normalized_world_session_id

                normalized_config = normalize_trigger_config(next_type, next_config)
                validation_error = self._validate_trigger_config(next_type, normalized_config)
                if validation_error:
                    return self._format_error(validation_error, error_type="validation_error")

                invocation_entry = {
                    "max_invocations": normalized_current.get("max_invocations"),
                    "remaining_invocations": normalized_current.get("remaining_invocations"),
                }
                if "max_invocations" in updates:
                    try:
                        parsed_max_invocations = self._validate_invocation_limit_field(
                            updates.get("max_invocations"),
                            field_name="max_invocations",
                        )
                    except ValueError as exc:
                        return self._format_error(str(exc), error_type="validation_error")
                    previous_max_invocations = invocation_entry.get("max_invocations")
                    invocation_entry["max_invocations"] = parsed_max_invocations
                    if parsed_max_invocations != previous_max_invocations:
                        invocation_entry["remaining_invocations"] = parsed_max_invocations
                invocation_entry = recharge_trigger_invocation_limit_on_enable(
                    {
                        **invocation_entry,
                        "enabled": next_enabled,
                    },
                    previously_enabled=normalized_current["enabled"],
                )
                invocation_entry.pop("enabled", None)

                previous_session_ids = self._extract_bound_session_ids(normalized_current["config"])
                next_session_ids = self._extract_bound_session_ids(normalized_config)
                session_ids_to_cancel = (
                    (previous_session_ids | next_session_ids)
                    if not next_enabled
                    else (previous_session_ids - next_session_ids)
                )

                next_entry = {
                    **current_entry,
                    "trigger_id": trigger_id,
                    "type": next_type,
                    "requested_type": next_requested_type,
                    "config": normalized_config,
                    "enabled": next_enabled,
                    **invocation_entry,
                }
                triggers[index] = next_entry

                updated_instance = await self._update_ai_pipeline(db, ai_instance_uuid, pipeline)
                await self._commit_db(db)
                self._log_trigger_mutation_audit(
                    ai_instance_id=ai_instance_uuid,
                    trigger_id=trigger_id,
                    source="self_trigger_patch",
                    previous_enabled=normalized_current.get("enabled"),
                    next_enabled=next_enabled,
                    context=context,
                )
                loader, runtime_sync = await self._sync_trigger_runtime_after_commit(
                    updated_instance,
                    trigger_id=trigger_id,
                    source="self_trigger_patch",
                )

                trigger_item = self._format_trigger_item(
                    ai_instance_id=ai_instance_uuid,
                    entry=next_entry,
                    include_config=include_config,
                    include_registration=include_registration,
                    loader=loader,
                )
                cancel_result = await self._cancel_session_bound_executions_after_commit(
                    db=db,
                    ai_instance_id=ai_instance_uuid,
                    user_id=getattr(ai_instance, "user_id", None),
                    session_ids=session_ids_to_cancel,
                    reason=f"Trigger '{trigger_id}' was updated and its bound runtime was cancelled",
                    trigger_id=trigger_id,
                    cancel_active_trigger_executions=not next_enabled,
                    exclude_execution_id=self._resolve_current_execution_id(context),
                )

                result_payload = {
                    "status": "updated",
                    "message": self._build_trigger_result_message(trigger_id=trigger_id, action="updated", trigger_item=trigger_item),
                    "trigger": trigger_item,
                    "runtime_sync": self._format_runtime_sync_summary(runtime_sync),
                }
                self._merge_non_empty_cancellation_result(result_payload, cancel_result)

                return self._format_result(result_payload)

            return await self._run_mutation(
                ai_instance_uuid=ai_instance_uuid,
                serialize_mutation=serialize_mutation,
                mutation=_mutate,
            )

        except Exception as exc:
            if self._is_session_flushing_error(exc):
                logger.warning(
                    "[SelfTrigger] self_trigger_patch concurrent mutation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_session_flushing_error()
            logger.error("[SelfTrigger] self_trigger_patch failed: exception_type=%s", exc.__class__.__name__)
            return self._format_error("트리거 편집 중 내부 오류가 발생했습니다.")

    async def _execute_self_trigger_delete(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 트리거를 삭제합니다."""
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        trigger_id = self._normalize_text(args.get("trigger_id"))
        ignore_missing = coerce_bool(args.get("ignore_missing", False), False)
        include_removed_config = coerce_bool(
            args.get("include_config", args.get("include_removed_config", False)),
            False,
        )
        include_registration = coerce_bool(args.get("include_registration", False), False)
        serialize_mutation = coerce_bool(args.get("serialize_mutation", True), True)

        if not trigger_id:
            return self._format_error("trigger_id는 필수입니다.", error_type="validation_error")

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:
            async def _mutate() -> dict[str, Any]:
                ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
                if not ai_instance:
                    return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}", error_type="not_found")

                pipeline = clone_json_value(getattr(ai_instance, "cognitive_pipeline", {}) or {})
                if not isinstance(pipeline, dict):
                    return self._format_error("cognitive_pipeline 형식이 올바르지 않습니다.", error_type="validation_error")

                triggers = self._upsert_pipeline_triggers(pipeline)
                index = self._find_trigger_index(triggers, trigger_id)
                if index < 0:
                    if ignore_missing:
                        return self._format_result(
                            {
                                "status": "noop",
                                "message": f"트리거 '{trigger_id}'가 없어 삭제할 항목이 없습니다.",
                                "trigger_id": trigger_id,
                            }
                        )
                    return self._format_error(f"트리거 '{trigger_id}'를 찾을 수 없습니다.", error_type="not_found")

                removed_entry = triggers.pop(index) if isinstance(triggers[index], dict) else {"trigger_id": trigger_id}
                removed_normalized = self._normalize_entry(removed_entry) if isinstance(removed_entry, dict) else {
                    "config": {}
                }
                session_ids_to_cancel = self._extract_bound_session_ids(removed_normalized.get("config"))
                updated_instance = await self._update_ai_pipeline(db, ai_instance_uuid, pipeline)
                await self._commit_db(db)
                _, runtime_sync = await self._sync_trigger_runtime_after_commit(
                    updated_instance,
                    trigger_id=trigger_id,
                    source="self_trigger_delete",
                )
                cancel_result = await self._cancel_session_bound_executions_after_commit(
                    db=db,
                    ai_instance_id=ai_instance_uuid,
                    user_id=getattr(ai_instance, "user_id", None),
                    session_ids=session_ids_to_cancel,
                    reason=f"Trigger '{trigger_id}' was removed and its bound runtime was cancelled",
                    trigger_id=trigger_id,
                    cancel_active_trigger_executions=True,
                    exclude_execution_id=self._resolve_current_execution_id(context),
                )

                removed_trigger = self._format_trigger_item(
                    ai_instance_id=ai_instance_uuid,
                    entry=removed_entry,
                    include_config=include_removed_config,
                    include_registration=False,
                    loader=None,
                )
                if include_registration:
                    removed_trigger["is_registered"] = False
                    removed_trigger["registration"] = {"reason": "removed"}

                result_payload = {
                    "status": "removed",
                    "message": self._build_trigger_result_message(
                        trigger_id=trigger_id,
                        action="removed",
                        trigger_item=removed_trigger,
                    ),
                    "removed_trigger": removed_trigger,
                    "remaining_count": len(parse_trigger_definitions(pipeline)),
                    "runtime_sync": self._format_runtime_sync_summary(runtime_sync),
                }
                self._merge_non_empty_cancellation_result(result_payload, cancel_result)

                return self._format_result(result_payload)

            return await self._run_mutation(
                ai_instance_uuid=ai_instance_uuid,
                serialize_mutation=serialize_mutation,
                mutation=_mutate,
            )

        except Exception as exc:
            if self._is_session_flushing_error(exc):
                logger.warning(
                    "[SelfTrigger] self_trigger_delete concurrent mutation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_session_flushing_error()
            logger.error("[SelfTrigger] self_trigger_delete failed: exception_type=%s", exc.__class__.__name__)
            return self._format_error("트리거 삭제 중 내부 오류가 발생했습니다.")

    async def _execute_self_trigger_delete_many(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI의 트리거 여러 개를 한 번의 커밋과 한 번의 런타임 리로드로 삭제합니다.

        단건 delete는 트리거 1개당 백엔드 owner의 런타임 리로드 ack을 기다리므로
        N개 삭제 시 N번 대기한다. 이 경로는 파이프라인 갱신·커밋·리로드를 각각 1회로
        묶어 그 N+1을 제거한다.
        """
        args, error = self._validate_args_dict(args)
        if error:
            return error
        assert args is not None

        raw_trigger_ids = args.get("trigger_ids")
        if isinstance(raw_trigger_ids, str):
            raw_trigger_ids = [raw_trigger_ids]
        if not isinstance(raw_trigger_ids, list):
            return self._format_error(
                "trigger_ids는 배열이어야 합니다.",
                error_type="validation_error",
            )

        trigger_ids: list[str] = []
        seen_trigger_ids: set[str] = set()
        for raw_trigger_id in raw_trigger_ids:
            normalized_trigger_id = self._normalize_text(raw_trigger_id)
            if not normalized_trigger_id or normalized_trigger_id in seen_trigger_ids:
                continue
            seen_trigger_ids.add(normalized_trigger_id)
            trigger_ids.append(normalized_trigger_id)

        ignore_missing = coerce_bool(args.get("ignore_missing", False), False)
        serialize_mutation = coerce_bool(args.get("serialize_mutation", True), True)

        include_config = coerce_bool(args.get("include_config", False), False)
        if not trigger_ids:
            return self._format_error(
                "trigger_ids는 최소 1개가 필요합니다.",
                error_type="validation_error",
            )

        db, ai_instance_uuid, error = self._require_context(context)
        if error:
            return error
        assert ai_instance_uuid is not None

        try:

            async def _mutate() -> dict[str, Any]:
                ai_instance = await self._get_ai_instance(db, ai_instance_uuid)
                if not ai_instance:
                    return self._format_error(
                        f"AI Instance를 찾을 수 없습니다: {ai_instance_uuid}",
                        error_type="not_found",
                    )

                pipeline = clone_json_value(getattr(ai_instance, "cognitive_pipeline", {}) or {})
                if not isinstance(pipeline, dict):
                    return self._format_error(
                        "cognitive_pipeline 형식이 올바르지 않습니다.",
                        error_type="validation_error",
                    )

                triggers = self._upsert_pipeline_triggers(pipeline)

                removed_entries: list[tuple[str, dict[str, Any]]] = []
                missing_trigger_ids: list[str] = []
                for trigger_id in trigger_ids:
                    index = self._find_trigger_index(triggers, trigger_id)
                    if index < 0:
                        missing_trigger_ids.append(trigger_id)
                        continue
                    removed_entry = triggers.pop(index)
                    if not isinstance(removed_entry, dict):
                        removed_entry = {"trigger_id": trigger_id}
                    removed_entries.append((trigger_id, removed_entry))

                if not removed_entries:
                    if ignore_missing:
                        return self._format_result(
                            {
                                "status": "noop",
                                "message": "삭제할 트리거가 없습니다.",
                                "trigger_ids": trigger_ids,
                                "removed_count": 0,
                                "missing_trigger_ids": missing_trigger_ids,
                                "remaining_count": len(parse_trigger_definitions(pipeline)),
                            }
                        )
                    return self._format_error(
                        f"트리거를 찾을 수 없습니다: {', '.join(missing_trigger_ids)}",
                        error_type="not_found",
                    )

                updated_instance = await self._update_ai_pipeline(db, ai_instance_uuid, pipeline)
                await self._commit_db(db)
                # 배치 전체에 대해 런타임 리로드는 1회만 수행한다. 단건 delete의 N+1 제거 지점.
                _, runtime_sync = await self._sync_trigger_runtime_after_commit(
                    updated_instance,
                    trigger_id=None,
                    source="self_trigger_delete_many",
                )

                cancel_results: list[dict[str, Any]] = []
                for trigger_id, removed_entry in removed_entries:
                    removed_normalized = self._normalize_entry(removed_entry)
                    session_ids_to_cancel = self._extract_bound_session_ids(removed_normalized.get("config"))
                    cancel_result = await self._cancel_session_bound_executions_after_commit(
                        db=db,
                        ai_instance_id=ai_instance_uuid,
                        user_id=getattr(ai_instance, "user_id", None),
                        session_ids=session_ids_to_cancel,
                        reason=f"Trigger '{trigger_id}' was removed and its bound runtime was cancelled",
                        trigger_id=trigger_id,
                        cancel_active_trigger_executions=True,
                        exclude_execution_id=self._resolve_current_execution_id(context),
                    )
                    cancel_results.append(cancel_result)

                removed_triggers = [
                    self._format_trigger_item(
                        ai_instance_id=ai_instance_uuid,
                        entry=removed_entry,
                        include_config=include_config,
                        include_registration=False,
                        loader=None,
                    )
                    for _, removed_entry in removed_entries
                ]

                result_payload: dict[str, Any] = {
                    "status": "removed",
                    "message": f"트리거 {len(removed_entries)}개가 삭제되었습니다.",
                    "trigger_ids": [trigger_id for trigger_id, _ in removed_entries],
                    "removed_triggers": removed_triggers,
                    "removed_count": len(removed_entries),
                    "missing_trigger_ids": missing_trigger_ids,
                    "remaining_count": len(parse_trigger_definitions(pipeline)),
                    "runtime_sync": self._format_runtime_sync_summary(runtime_sync),
                }

                merged_cancel: dict[str, Any] = {
                    "cancelled_execution_count": sum(
                        int(result.get("cancelled_execution_count") or 0) for result in cancel_results
                    ),
                    "cancelled_session_count": sum(
                        int(result.get("cancelled_session_count") or 0) for result in cancel_results
                    ),
                    "cancelled_dispatch_task_count": sum(
                        int(result.get("cancelled_dispatch_task_count") or 0) for result in cancel_results
                    ),
                }
                if any(result.get("success") is False for result in cancel_results):
                    merged_cancel["success"] = False
                    merged_cancel["reason"] = "cancellation_failed_after_commit"
                    merged_cancel["partial"] = True
                self._merge_non_empty_cancellation_result(result_payload, merged_cancel)

                return self._format_result(result_payload)

            return await self._run_mutation(
                ai_instance_uuid=ai_instance_uuid,
                serialize_mutation=serialize_mutation,
                mutation=_mutate,
            )

        except Exception as exc:
            if self._is_session_flushing_error(exc):
                logger.warning(
                    "[SelfTrigger] self_trigger_delete_many concurrent mutation detected: exception_type=%s",
                    exc.__class__.__name__,
                )
                return self._format_session_flushing_error()
            logger.error(
                "[SelfTrigger] self_trigger_delete_many failed: exception_type=%s",
                exc.__class__.__name__,
            )
            return self._format_error("트리거 배치 삭제 중 내부 오류가 발생했습니다.")

    @staticmethod
    def _format_runtime_sync_summary(runtime_sync: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(runtime_sync, dict):
            return {"success": False, "mode": "unknown"}

        summary: dict[str, Any] = {
            "success": bool(runtime_sync.get("success")),
            "mode": str(runtime_sync.get("mode") or "unknown"),
        }
        for key in ("published", "acknowledged"):
            if key in runtime_sync:
                summary[key] = bool(runtime_sync.get(key))
        if runtime_sync.get("reason"):
            summary["reason"] = str(runtime_sync.get("reason"))
        elif runtime_sync.get("error"):
            summary["reason"] = "runtime_sync_failed"
        return summary

    @staticmethod
    def _merge_non_empty_cancellation_result(
        result_payload: dict[str, Any],
        cancel_result: dict[str, Any],
    ) -> None:
        cancelled_execution_count = int(cancel_result.get("cancelled_execution_count") or 0)
        cancelled_session_count = int(cancel_result.get("cancelled_session_count") or 0)
        cancelled_dispatch_task_count = int(cancel_result.get("cancelled_dispatch_task_count") or 0)
        cancellation_failed = cancel_result.get("success") is False
        if not cancelled_execution_count and not cancelled_dispatch_task_count and not cancellation_failed:
            return

        cancellation: dict[str, Any] = {}
        if "cancelled_execution_count" in cancel_result:
            cancellation["cancelled_execution_count"] = cancelled_execution_count
        if "cancelled_session_count" in cancel_result:
            cancellation["cancelled_session_count"] = cancelled_session_count
        if "cancelled_dispatch_task_count" in cancel_result:
            cancellation["cancelled_dispatch_task_count"] = cancelled_dispatch_task_count
        if cancellation_failed:
            cancellation["success"] = False
            cancellation["reason"] = str(cancel_result.get("reason") or "cancellation_failed_after_commit")

            if cancel_result.get("partial") is True:
                cancellation["partial"] = True

        notification_delivery = cancel_result.get("notification_delivery")
        if isinstance(notification_delivery, dict):
            delivery_summary: dict[str, Any] = {
                "success": bool(notification_delivery.get("success")),
                "attempted_count": max(int(notification_delivery.get("attempted_count") or 0), 0),
                "published_count": max(int(notification_delivery.get("published_count") or 0), 0),
                "failed_count": max(int(notification_delivery.get("failed_count") or 0), 0),
            }
            if notification_delivery.get("reason"):
                delivery_summary["reason"] = str(notification_delivery.get("reason"))
            if notification_delivery.get("partial") is True:
                delivery_summary["partial"] = True
            cancellation["notification_delivery"] = delivery_summary

        result_payload["cancellation"] = cancellation

    def _build_trigger_result_message(
        self,
        *,
        trigger_id: str,
        action: str,
        trigger_item: dict[str, Any] | None,
    ) -> str:
        action_label_map = {
            "created": "생성되었습니다",
            "updated": "업데이트되었습니다",
            "removed": "삭제되었습니다",
        }
        base_message = f"트리거 '{trigger_id}'가 {action_label_map.get(action, action or '처리되었습니다')}."
        if not isinstance(trigger_item, dict):
            return base_message

        max_invocations = trigger_item.get("max_invocations")
        remaining_invocations = trigger_item.get("remaining_invocations")
        is_exhausted = bool(trigger_item.get("is_exhausted"))
        if max_invocations in (None, ""):
            return f"{base_message} 호출 제한 없음."
        if is_exhausted:
            return f"{base_message} 남은 호출 0/{max_invocations}회로 소진되었습니다."
        if remaining_invocations in (None, ""):
            remaining_invocations = max_invocations
        return f"{base_message} 남은 호출 {remaining_invocations}/{max_invocations}회."

    def _format_result(self, data: dict[str, Any]) -> dict[str, Any]:
        result = dict(data)
        if "success" not in result:
            result["success"] = True
        if "status" not in result:
            result["status"] = "ok" if result.get("success") else "error"
        return result

    def _format_error(
        self,
        message: str,
        *,
        error_type: str = "internal_error",
        code: str | None = None,
        retryable: bool | None = None,
        retry_after_ms: int | None = None,
    ) -> dict[str, Any]:
        error_code = self._normalize_text(code) or self._normalize_text(error_type).upper() or "INTERNAL_ERROR"
        error_payload: dict[str, Any] = {
            "code": error_code,
            "message": message,
            "type": error_type,
        }
        if retryable is not None:
            error_payload["retryable"] = bool(retryable)
        if retry_after_ms is not None:
            error_payload["retry_after_ms"] = max(int(retry_after_ms), 0)

        return {
            "success": False,
            "status": "error",
            "error": error_payload,
        }
