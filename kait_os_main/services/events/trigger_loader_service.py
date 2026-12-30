"""Loads trigger definitions for AI instances and registers handlers."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.schemas.cognitive_architecture import (
    TriggerDefinition,
    instance_triggers_enabled,
    is_trigger_exhausted,
    parse_trigger_definitions,
)
from kait_os_main.services.execution.scheduler_runtime_policy import normalize_datetime_utc
from kait_os_main.triggers.base import TriggerContext, TriggerServiceContext
from kait_os_main.triggers.factory import TriggerFactory

logger = logging.getLogger(__name__)

_TRIGGER_RUNTIME_OWNER_PROCESS_NAME = "backend"
_TRIGGER_RUNTIME_NON_OWNER_PREFIXES = ("graph_worker", "memory_worker")
_TRIGGER_RUNTIME_OWNERLESS_ARQ_REASON = "arq_backend_without_server_process_identity"
TRIGGER_RUNTIME_RELOAD_CHANNEL = "system:trigger-runtime-reload"
TRIGGER_RUNTIME_RELOAD_REQUEST_EVENT = "trigger_runtime_reload_requested"
TRIGGER_RUNTIME_RELOAD_COMPLETED_EVENT = "trigger_runtime_reload_completed"
TRIGGER_RUNTIME_RELOAD_FAILED_EVENT = "trigger_runtime_reload_failed"
TRIGGER_RUNTIME_RELOAD_ACK_TIMEOUT_SECONDS = 8.0

_TRIGGER_RUNTIME_RELOAD_RESULT_CONTEXT_FIELDS = (
    "request_id",
    "ai_instance_id",
    "user_id",
    "trigger_id",
    "source",
    "source_process_name",
    "runtime_owner_process",
    "local_process_reason",
)


def _project_runtime_reload_result_context(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        field: payload[field]
        for field in _TRIGGER_RUNTIME_RELOAD_RESULT_CONTEXT_FIELDS
        if payload.get(field) is not None
    }


async def _wait_for_trigger_runtime_reload_result(
    channel: Any,
    *,
    request_id: str,
    timeout_seconds: float = TRIGGER_RUNTIME_RELOAD_ACK_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Wait for the backend owner's terminal reload acknowledgement."""

    subscribe = getattr(channel, "subscribe", None)
    if not callable(subscribe):
        return {
            "success": False,
            "acknowledged": False,
            "reason": "runtime_reload_ack_subscription_unavailable",
        }

    try:
        async for event in subscribe(TRIGGER_RUNTIME_RELOAD_CHANNEL, timeout=timeout_seconds):
            if not isinstance(event, dict):
                continue
            event_name = event.get("event")
            if event_name not in {TRIGGER_RUNTIME_RELOAD_COMPLETED_EVENT, TRIGGER_RUNTIME_RELOAD_FAILED_EVENT}:
                continue
            data = event.get("data")
            if not isinstance(data, dict) or str(data.get("request_id") or "") != request_id:
                continue
            success = event_name == TRIGGER_RUNTIME_RELOAD_COMPLETED_EVENT and bool(data.get("success", True))
            result: dict[str, Any] = {
                "success": success,
                "acknowledged": True,
                "ack_event": event_name,
            }
            registered_count = data.get("registered_count")
            if isinstance(registered_count, int) and not isinstance(registered_count, bool) and registered_count >= 0:
                result["registered_count"] = registered_count
            ids = data.get("registered_trigger_ids")
            if isinstance(ids, list) and all(isinstance(value, str) for value in ids):
                result["registered_trigger_ids"] = ids
            if isinstance(data.get("triggers_enabled"), bool):
                result["triggers_enabled"] = data["triggers_enabled"]
            if not success:
                safe_reasons = {
                    "invalid_ai_instance_id",
                    "ai_instance_not_found",
                    "ai_instance_owner_mismatch",
                    "runtime_reload_failed",
                }
                reason = str(data.get("reason") or "")
                result["reason"] = reason if reason in safe_reasons else "runtime_reload_failed"
            return result
    except Exception as exc:
        logger.warning(
            "Trigger runtime reload acknowledgement failed: exception_type=%s",
            exc.__class__.__name__,
        )
        return {
            "success": False,
            "acknowledged": False,
            "reason": "runtime_reload_ack_failed",
        }

    return {
        "success": False,
        "acknowledged": False,
        "reason": "runtime_reload_ack_timeout",
    }


def should_register_trigger_runtime_in_process() -> tuple[bool, str | None]:
    """Return whether this process may mutate persisted trigger runtime registrations."""

    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()
    if process_name == _TRIGGER_RUNTIME_OWNER_PROCESS_NAME:
        return True, None
    if any(process_name.startswith(prefix) for prefix in _TRIGGER_RUNTIME_NON_OWNER_PREFIXES):
        return False, f"process_name={process_name}"
    if process_name:
        return False, f"unknown_process_name={process_name}"

    try:
        from kait_os_main.core.execution.backend_resolver import ExecutionBackend, resolve_execution_backend

        if resolve_execution_backend() == ExecutionBackend.ARQ:
            return False, _TRIGGER_RUNTIME_OWNERLESS_ARQ_REASON
    except Exception as exc:  # pragma: no cover - defensive diagnostics
        return False, f"backend_resolution_failed:{exc.__class__.__name__}"

    return True, None


def _runtime_reload_transport_available(channel: Any) -> bool:
    if bool(getattr(channel, "_redis", None)):
        return True
    return bool(
        getattr(channel, "cross_process_available", False)
        or getattr(channel, "remote_publish_available", False)
    )


async def request_trigger_runtime_reload(
    *,
    ai_instance_id: UUID | str,
    user_id: UUID | str | None = None,
    trigger_id: str | None = None,
    source: str = "trigger_runtime_mutation",
) -> dict[str, Any]:
    """Request the backend trigger-runtime owner to reload one AI instance."""

    owns_runtime, non_owner_reason = should_register_trigger_runtime_in_process()
    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()

    ack_task: asyncio.Task[dict[str, Any]] | None = None

    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        channel = get_state_event_channel()
        if not owns_runtime and not _runtime_reload_transport_available(channel):
            return {
                "mode": "remote_owner_reload_request",
                "attempted": True,
                "success": False,
                "published": False,
                "reason": "remote_owner_transport_unavailable",
                "runtime_owner_process": _TRIGGER_RUNTIME_OWNER_PROCESS_NAME,
                "local_process_reason": non_owner_reason or "non_trigger_owner_process",
            }

        request_id = str(uuid4())
        data: dict[str, Any] = {
            "request_id": request_id,
            "ai_instance_id": str(ai_instance_id),
            "source": source,
            "source_process_name": process_name or None,
            "runtime_owner_process": _TRIGGER_RUNTIME_OWNER_PROCESS_NAME,
        }
        if user_id is not None:
            data["user_id"] = str(user_id)
        if trigger_id:
            data["trigger_id"] = str(trigger_id)
        if non_owner_reason:
            data["local_process_reason"] = non_owner_reason

        ack_supported = callable(getattr(channel, "subscribe", None))
        if not owns_runtime and ack_supported:
            ack_task = asyncio.create_task(
                _wait_for_trigger_runtime_reload_result(channel, request_id=request_id),
                name=f"trigger-runtime-reload-ack:{request_id}",
            )
            await asyncio.sleep(0)

        await channel.publish(
            TRIGGER_RUNTIME_RELOAD_CHANNEL,
            {"event": TRIGGER_RUNTIME_RELOAD_REQUEST_EVENT, "data": data},
        )
        result = {
            "mode": "remote_owner_reload_request" if not owns_runtime else "owner_reload_request",
            "attempted": True,
            "success": True,
            "published": True,
            "request_id": request_id,
            "runtime_owner_process": _TRIGGER_RUNTIME_OWNER_PROCESS_NAME,
            "channel": TRIGGER_RUNTIME_RELOAD_CHANNEL,
            "local_process_reason": non_owner_reason,
        }
        if ack_task is not None:
            acknowledgement = await ack_task
            result.update(acknowledgement)
        elif not owns_runtime:
            result.update(
                {
                    "acknowledged": False,
                    "reason": "runtime_reload_ack_subscription_unavailable",
                }
            )
        return result
    except asyncio.CancelledError:
        if ack_task is not None and not ack_task.done():
            ack_task.cancel()
            try:
                await ack_task
            except asyncio.CancelledError:
                pass
        raise
    except Exception as exc:
        if ack_task is not None and not ack_task.done():
            ack_task.cancel()
            try:
                await ack_task
            except asyncio.CancelledError:
                pass
        logger.warning(
            "Failed to request trigger runtime reload for AI %s: exception_type=%s",
            ai_instance_id,
            exc.__class__.__name__,
        )
        return {
            "mode": "remote_owner_reload_request" if not owns_runtime else "owner_reload_request",
            "attempted": True,
            "success": False,
            "published": False,
            "reason": "runtime_reload_request_failed",
            "runtime_owner_process": _TRIGGER_RUNTIME_OWNER_PROCESS_NAME,
            "local_process_reason": non_owner_reason,
        }


def resolve_trigger_runtime_registration(
    *,
    ai_instance_id: UUID,
    trigger_id: str,
    trigger_type: str,
    config: dict[str, Any] | None,
    enabled: bool,
    exhausted: bool,
    loader: Any | None,
) -> tuple[bool, dict[str, Any]]:
    """Resolve trigger runtime projection status without probing non-owner local state."""

    if not enabled:
        return False, {"reason": "disabled"}
    if exhausted:
        return False, {"reason": "invocation_limit_exhausted"}

    if loader is None:
        return False, {"reason": "trigger_loader_unavailable"}

    trigger_type = (trigger_type or "").lower()
    config = config or {}
    ai_key = str(ai_instance_id)

    owns_runtime, owner_reason = should_register_trigger_runtime_in_process()
    if trigger_type in {"schedule", "event_bus", "webhook"} and not owns_runtime:
        registration = {
            "reason": "runtime_registration_authority_remote",
            "authoritative": False,
            "runtime_owner_process": _TRIGGER_RUNTIME_OWNER_PROCESS_NAME,
            "local_probe_skipped_reason": owner_reason or "non_trigger_owner_process",
        }
        if trigger_type == "schedule":
            registration["job_id"] = f"{ai_key}:{trigger_id}"
        elif trigger_type == "event_bus":
            topic = str(config.get("topic") or "").strip()
            registration["topic"] = topic
            registration["subscriber_id"] = f"{ai_key}:{trigger_id}"
        elif trigger_type == "webhook":
            signature_header = str(config.get("signature_header") or "X-Webhook-Signature")
            registration["webhook_id"] = f"{ai_key}:{trigger_id}"
            registration["endpoint"] = f"/api/v1/webhooks/{ai_key}/{trigger_id}"
            registration["has_secret"] = bool(config.get("secret"))
            registration["signature_header"] = signature_header
        return False, registration

    if trigger_type == "schedule":
        job_id = f"{ai_key}:{trigger_id}"
        scheduler = loader.get_scheduler_service()
        if not scheduler:
            return False, {"job_id": job_id, "reason": "scheduler_unavailable"}

        jobs = scheduler.list_jobs(active_only=False)
        has_job = job_id in jobs
        registration = dict(jobs.get(job_id) or {})
        registration.setdefault("job_id", job_id)
        registration.setdefault("authoritative", True)
        is_registered = bool(registration.get("active") or registration.get("running") or has_job)
        if not registration.get("reason"):
            if not has_job:
                registration["reason"] = "job_not_registered"
            elif not registration.get("active") and not registration.get("running"):
                registration["reason"] = "job_inactive"
        if not scheduler.scheduler_available:
            is_registered = False
            reason = scheduler.scheduler_error or "scheduler_unavailable"
            registration["reason"] = reason
        logger.info(
            "[TriggerRuntimeRegistration] trigger=%s has_job=%s active=%s running=%s is_registered=%s reason=%s",
            trigger_id,
            has_job,
            bool(registration.get("active")),
            bool(registration.get("running")),
            is_registered,
            registration.get("reason"),
        )
        return is_registered, registration

    if trigger_type == "event_bus":
        event_bus = loader.get_event_bus_listener()
        topic = str(config.get("topic") or "").strip()
        subscriber_id = f"{ai_key}:{trigger_id}"
        callbacks = {}
        if event_bus and topic:
            callbacks = event_bus._subscriptions.get(topic, {})
            if not isinstance(callbacks, dict):
                callbacks = {}
        is_registered = subscriber_id in callbacks
        reason = None
        if not topic:
            reason = "topic_missing"
        elif not event_bus:
            reason = "event_bus_unavailable"
        elif not is_registered:
            reason = "subscriber_not_registered"
        registration = {
            "topic": topic,
            "subscriber_id": subscriber_id,
            "subscribers_for_topic": len(callbacks),
            "authoritative": True,
        }
        if reason:
            registration["reason"] = reason
        return is_registered, registration

    if trigger_type == "webhook":
        webhook_service = loader.get_webhook_service()
        webhook_id = f"{ai_key}:{trigger_id}"
        webhook = webhook_service.get_webhook(webhook_id) if webhook_service else None
        is_registered = webhook is not None
        signature_header = str(config.get("signature_header") or "X-Webhook-Signature")
        registration = {
            "webhook_id": webhook_id,
            "endpoint": f"/api/v1/webhooks/{ai_key}/{trigger_id}",
            "has_secret": bool(getattr(webhook, "secret", None)) if webhook else bool(config.get("secret")),
            "signature_header": signature_header,
            "authoritative": True,
        }
        if not is_registered:
            registration["reason"] = "webhook_not_registered" if webhook_service else "webhook_service_unavailable"
        return is_registered, registration

    return True, {"mode": "manual_or_api_dispatch", "authoritative": True}


# 글로벌 싱글톤 인스턴스
_global_trigger_loader: TriggerLoaderService | None = None


def get_trigger_loader_service() -> TriggerLoaderService:
    """트리거 로더 서비스 싱글톤 인스턴스 반환"""
    global _global_trigger_loader
    if _global_trigger_loader is None:
        _global_trigger_loader = TriggerLoaderService()
    return _global_trigger_loader


def set_trigger_loader_service(loader: TriggerLoaderService) -> None:
    """트리거 로더 서비스 인스턴스 설정 (startup 시 사용)"""
    global _global_trigger_loader
    _global_trigger_loader = loader


async def close_trigger_loader_service() -> None:
    """Shutdown and clear the global trigger loader singleton."""
    global _global_trigger_loader
    loader = _global_trigger_loader
    _global_trigger_loader = None
    if loader is not None:
        await loader.shutdown()


TriggerDispatchCallable = Callable[[UUID, TriggerDefinition, dict[str, object]], Awaitable[None]]
ScheduleHistoryProvider = Callable[[UUID, set[str]], Awaitable[dict[str, datetime]]]


async def _default_schedule_history_provider(
    ai_instance_id: UUID,
    trigger_ids: set[str],
) -> dict[str, datetime]:
    if not trigger_ids:
        return {}

    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return await crud_execution_state.get_latest_trigger_execution_times(
            db,
            ai_instance_id=ai_instance_id,
            trigger_ids=trigger_ids,
        )


class TriggerLoaderService:
    """Iterates over AI instance trigger definitions and registers them."""

    def __init__(
        self,
        *,
        scheduler_service=None,
        event_bus_listener=None,
        webhook_service=None,
        schedule_history_provider: ScheduleHistoryProvider | None = None,
    ):
        from kait_os_main.services.events.event_bus_listener_service import EventBusListenerService
        from kait_os_main.services.events.webhook_service import get_webhook_service
        from kait_os_main.services.execution.scheduler_service import SchedulerService

        self.scheduler_service = scheduler_service or SchedulerService()
        self.event_bus_listener = event_bus_listener or EventBusListenerService()
        self.webhook_service = webhook_service or get_webhook_service()
        self.schedule_history_provider = schedule_history_provider or _default_schedule_history_provider
        self._runtime_reload_task: asyncio.Task | None = None
        self._runtime_reload_stop_event: asyncio.Event | None = None
        # Serialize projections and ignore late reloads carrying a pre-toggle snapshot.
        self._reload_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()
        self._gate_epochs: dict[UUID, datetime] = {}

    async def load_triggers_for_instance(
        self,
        ai_instance: AIInstance,
        dispatch: TriggerDispatchCallable | None = None,
    ) -> list[TriggerDefinition]:
        owns_runtime, owner_reason = should_register_trigger_runtime_in_process()
        if not owns_runtime:
            logger.info(
                "Trigger runtime registration skipped in non-owner process: AI=%s reason=%s",
                getattr(ai_instance, "ai_instance_id", None),
                owner_reason or "non_trigger_owner_process",
            )
            return []

        instance_id = ai_instance.ai_instance_id
        async with self._reload_locks.setdefault(instance_id, asyncio.Lock()):
            epoch = normalize_datetime_utc(getattr(ai_instance, "trigger_gate_changed_at", None))
            previous = self._gate_epochs.get(instance_id)
            if previous is not None and (epoch is None or epoch < previous):
                return []
            enabled = instance_triggers_enabled(ai_instance)
            if not enabled or epoch != previous:
                # A missed pause must not leave an in-flight scheduler job whose
                # callback could be replaced in place on resume.
                if not self._prune_for_instance(instance_id, []):
                    raise RuntimeError("Previous trigger registrations could not all be removed")
                if epoch is not None:
                    self._gate_epochs[instance_id] = epoch
            if not enabled:
                return []
            return await self._register_active_triggers(ai_instance, dispatch, epoch)

    async def _register_active_triggers(
        self, ai_instance: AIInstance, dispatch: TriggerDispatchCallable | None, epoch: datetime | None
    ) -> list[TriggerDefinition]:
        pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
        triggers = parse_trigger_definitions(pipeline)
        active_triggers = [trigger for trigger in triggers if self._is_trigger_active(trigger)]

        if not active_triggers:
            self._prune_for_instance(ai_instance.ai_instance_id, [])
            return []

        # Remove stale registrations before re-registering current triggers.
        self._prune_for_instance(ai_instance.ai_instance_id, active_triggers)

        if dispatch is None:
            from kait_os_main.services.events.trigger_execution_service import TriggerExecutionService

            execution_service = TriggerExecutionService()

            async def _default_dispatch(
                ai_instance_id: UUID,
                trigger: TriggerDefinition,
                payload: dict[str, object],
            ) -> None:
                await execution_service.dispatch_trigger(ai_instance_id, trigger, payload, expected_gate=epoch)

            dispatch = _default_dispatch

        async def _current_dispatch(instance_id: UUID, trigger: TriggerDefinition, payload: dict[str, Any]) -> None:
            # Callbacks copied from a subscription before pause must not revive on resume.
            if self._gate_epochs.get(instance_id) == epoch:
                await dispatch(instance_id, trigger, payload)

        schedule_trigger_ids = {t.trigger_id for t in active_triggers if (t.type or "").lower() == "schedule"}
        schedule_last_triggered_at_by_trigger_id = await self._load_schedule_history(
            ai_instance.ai_instance_id,
            schedule_trigger_ids,
        )

        if epoch is not None:
            # Keep real execution history intact. Bound catch-up for previously run
            # schedules, never synthesize a first run for new definitions.
            after_resume = epoch + timedelta(microseconds=1)
            schedule_last_triggered_at_by_trigger_id = {
                key: max(after_resume, normalize_datetime_utc(value) or after_resume)
                for key, value in schedule_last_triggered_at_by_trigger_id.items()
            }
        context = TriggerContext(
            ai_instance_id=ai_instance.ai_instance_id,
            user_id=ai_instance.user_id,
            schedule_last_triggered_at_by_trigger_id=schedule_last_triggered_at_by_trigger_id,
        )
        services = TriggerServiceContext(
            scheduler_service=self.scheduler_service,
            event_bus_service=self.event_bus_listener,
            webhook_service=self.webhook_service,
        )

        registered: list[TriggerDefinition] = []

        for definition in active_triggers:
            handler = TriggerFactory.create(definition, context)
            if not handler:
                logger.warning(
                    "Unsupported trigger type '%s' for AI %s",
                    definition.type,
                    ai_instance.ai_instance_id,
                )
                continue

            if await handler.register(services, _current_dispatch):
                registered.append(definition)

        return registered

    @staticmethod
    def _is_trigger_enabled(trigger: TriggerDefinition) -> bool:
        raw = getattr(trigger, "enabled", True)
        return coerce_bool_value(raw, default=True)

    @classmethod
    def _is_trigger_active(cls, trigger: TriggerDefinition) -> bool:
        return cls._is_trigger_enabled(trigger) and not is_trigger_exhausted(trigger)

    def get_scheduler_service(self):
        return self.scheduler_service

    def get_event_bus_listener(self):
        return self.event_bus_listener

    def get_webhook_service(self):
        return self.webhook_service

    def start_runtime_reload_listener(self) -> bool:
        """Start the backend-owned listener for worker-originated reload requests."""

        owns_runtime, owner_reason = should_register_trigger_runtime_in_process()
        if not owns_runtime:
            logger.info(
                "Trigger runtime reload listener skipped in non-owner process: %s",
                owner_reason or "non_trigger_owner_process",
            )
            return False
        if self._runtime_reload_task is not None and not self._runtime_reload_task.done():
            return True

        self._runtime_reload_stop_event = asyncio.Event()
        self._runtime_reload_task = asyncio.create_task(self._run_runtime_reload_listener())
        return True

    async def shutdown(self) -> None:
        if self._runtime_reload_stop_event is not None:
            self._runtime_reload_stop_event.set()
        if self._runtime_reload_task is not None:
            self._runtime_reload_task.cancel()
            try:
                await self._runtime_reload_task
            except asyncio.CancelledError:
                pass
            self._runtime_reload_task = None
        self._runtime_reload_stop_event = None

        stop = getattr(self.scheduler_service, "stop", None)
        if callable(stop):
            await stop()

    async def _run_runtime_reload_listener(self) -> None:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        logger.info(
            "Trigger runtime reload listener started on channel %s",
            TRIGGER_RUNTIME_RELOAD_CHANNEL,
        )
        while True:
            stop_event = self._runtime_reload_stop_event
            if stop_event is not None and stop_event.is_set():
                break
            try:
                channel = get_state_event_channel()
                async for event in channel.subscribe(TRIGGER_RUNTIME_RELOAD_CHANNEL, persistent=True):
                    stop_event = self._runtime_reload_stop_event
                    if stop_event is not None and stop_event.is_set():
                        break
                    if not isinstance(event, dict):
                        continue
                    if event.get("event") != TRIGGER_RUNTIME_RELOAD_REQUEST_EVENT:
                        continue
                    await self._handle_runtime_reload_request(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Trigger runtime reload listener error: exception_type=%s",
                    exc.__class__.__name__,
                )
                await asyncio.sleep(1.0)
        logger.info("Trigger runtime reload listener stopped")

    async def _handle_runtime_reload_request(self, event: dict[str, Any]) -> None:
        payload = event.get("data")
        if not isinstance(payload, dict):
            return
        result_context = _project_runtime_reload_result_context(payload)

        request_id = str(payload.get("request_id") or "")
        ai_instance_id_raw = payload.get("ai_instance_id")
        try:
            ai_instance_id = UUID(str(ai_instance_id_raw))
        except (TypeError, ValueError):
            await self._publish_runtime_reload_result(
                TRIGGER_RUNTIME_RELOAD_FAILED_EVENT,
                {
                    **result_context,
                    "request_id": request_id,
                    "success": False,
                    "reason": "invalid_ai_instance_id",
                },
            )
            return

        try:
            from kait_os_main.crud.ai import crud_cognitive_architecture
            from kait_os_main.db_models.database import AsyncSessionLocal

            async with AsyncSessionLocal() as db:
                ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
                if ai_instance is None:
                    await self._publish_runtime_reload_result(
                        TRIGGER_RUNTIME_RELOAD_FAILED_EVENT,
                        {
                            **result_context,
                            "request_id": request_id,
                            "success": False,
                            "reason": "ai_instance_not_found",
                        },
                    )
                    return
                expected_user_id = str(payload.get("user_id") or "")
                actual_user_id = str(getattr(ai_instance, "user_id", "") or "")
                if expected_user_id and actual_user_id and expected_user_id != actual_user_id:
                    await self._publish_runtime_reload_result(
                        TRIGGER_RUNTIME_RELOAD_FAILED_EVENT,
                        {
                            **result_context,
                            "request_id": request_id,
                            "success": False,
                            "reason": "ai_instance_owner_mismatch",
                        },
                    )
                    return

                registered = await self.load_triggers_for_instance(ai_instance)
                gate_enabled = instance_triggers_enabled(ai_instance)

            await self._publish_runtime_reload_result(
                TRIGGER_RUNTIME_RELOAD_COMPLETED_EVENT,
                {
                    **result_context,
                    "request_id": request_id,
                    "success": True,
                    "registered_count": len(registered),
                    "triggers_enabled": gate_enabled,
                    "registered_trigger_ids": [trigger.trigger_id for trigger in registered],
                },
            )
        except Exception as exc:
            logger.warning(
                "Trigger runtime reload request failed (request_id=%s ai_instance_id=%s): exception_type=%s",
                request_id,
                ai_instance_id,
                exc.__class__.__name__,
            )
            await self._publish_runtime_reload_result(
                TRIGGER_RUNTIME_RELOAD_FAILED_EVENT,
                {
                    **result_context,
                    "request_id": request_id,
                    "success": False,
                    "reason": "runtime_reload_failed",
                },
            )

    async def _publish_runtime_reload_result(self, event_name: str, data: dict[str, Any]) -> None:
        try:
            from kait_os_main.services.events.state_event_channel import get_state_event_channel

            channel = get_state_event_channel()
            event = {"event": event_name, "data": data}
            await channel.publish(TRIGGER_RUNTIME_RELOAD_CHANNEL, event)
            user_id = data.get("user_id")
            ai_instance_id = data.get("ai_instance_id")
            if user_id and ai_instance_id:
                await channel.publish_scoped(user_id, ai_instance_id, event)
        except Exception as exc:
            logger.warning(
                "Failed to publish trigger runtime reload result: exception_type=%s",
                exc.__class__.__name__,
            )

    async def _load_schedule_history(
        self,
        ai_instance_id: UUID,
        trigger_ids: set[str],
    ) -> dict[str, datetime]:
        if not trigger_ids:
            return {}
        try:
            return await self.schedule_history_provider(ai_instance_id, trigger_ids)
        except Exception as exc:
            logger.warning(
                "Failed to load schedule execution history for AI %s: exception_type=%s",
                ai_instance_id,
                exc.__class__.__name__,
            )
            return {}

    def _prune_for_instance(self, ai_instance_id: UUID, triggers: list[TriggerDefinition]) -> bool:
        """Attempt all three removals even if one registry is unavailable."""
        complete = True

        schedule_ids = {t.trigger_id for t in triggers if (t.type or "").lower() == "schedule"}
        event_bus_ids = {t.trigger_id for t in triggers if (t.type or "").lower() in {"event_bus", "event"}}
        webhook_ids = {t.trigger_id for t in triggers if (t.type or "").lower() == "webhook"}

        try:
            if self.scheduler_service:
                self.scheduler_service.prune_jobs_for_instance(ai_instance_id, schedule_ids)
        except Exception:
            complete = False
            logger.warning("Failed to prune schedule jobs for AI %s", ai_instance_id)

        try:
            if self.event_bus_listener:
                self.event_bus_listener.prune_subscriptions_for_instance(str(ai_instance_id), event_bus_ids)
        except Exception:
            complete = False
            logger.warning("Failed to prune event-bus subscriptions for AI %s", ai_instance_id)

        try:
            if self.webhook_service:
                self.webhook_service.prune_webhooks_for_ai(ai_instance_id, webhook_ids)
        except Exception:
            complete = False
            logger.warning("Failed to prune webhooks for AI %s", ai_instance_id)
        return complete
