"""Executes triggers by invoking the cognitive orchestrator."""

from __future__ import annotations

import asyncio
import copy
import logging
from datetime import UTC, datetime
from types import EllipsisType
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy.exc import DBAPIError

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.events import EventType, normalize_event_envelope
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.input import can_handle as can_handle_input_type
from kait_os_main.core.input import detect_type as detect_input_type
from kait_os_main.core.input import normalize_attachments as normalize_request_attachments
from kait_os_main.core.sessions.personal.session_binding import require_personal_session_binding
from kait_os_main.core.sessions.world.session_binding import (
    WorldSessionBindingError,
    require_world_session_binding,
)
from kait_os_main.schemas.cognitive_architecture import (
    TRIGGER_SESSION_BINDING_CONFIG_KEY,
    TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
    TRIGGER_SESSION_BINDING_MODE_NAMED,
    TRIGGER_SESSION_BINDING_MODE_NEW,
    TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
    TriggerDefinition,
    instance_triggers_enabled,
    is_trigger_exhausted,
    normalize_trigger_invocation_limits,
    normalize_trigger_session_binding,
    normalize_trigger_type,
    parse_trigger_definitions,
)
from kait_os_main.schemas.profile_image import sanitize_profile_image_url_output
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
)
from kait_os_main.core.orchestration.graph.execution.execution_config_overrides import (
    EXECUTION_CONFIG_OVERRIDES_KEY,
)
from kait_os_main.services.ai.processor_config_preset_runtime import (
    TriggerPresetResolutionError,
    resolve_trigger_preset_overrides,
)
from kait_os_main.services.events.trigger_dispatch_tracker import track_current_trigger_dispatch
from kait_os_main.services.execution.runtime_wake_dispatch import (
    LIVE_INPUT_ATTACHMENTS_POLICY_RECORD_ONLY,
    dispatch_existing_execution_input_wake,
    resolve_existing_execution_wake_request,
    validate_existing_execution_wake_target,
)
from kait_os_main.services.execution.scheduler_runtime_policy import normalize_datetime_utc

logger = logging.getLogger(__name__)

TRIGGER_INPUT_TYPE_ALIASES: dict[str, str] = {
    "test": "text",
    "multi_modal": "multimodal",
    "multi-modal": "multimodal",
    "multi": "multimodal",
}
TRIGGER_EVENT_PUBLISH_TIMEOUT_SECONDS = 1.5
TRIGGER_ADMISSION_TRANSIENT_RETRY_DELAY_SECONDS: tuple[float, ...] = (1.0, 3.0)
# A managed-restart fence clears only when the restart operation finishes
# (observed 70-90s from creation to completion), which the DB-timeout schedule
# above cannot outlast. A fire that lands inside the fence polls on this
# bounded schedule instead of failing on the first refusal.
TRIGGER_ADMISSION_FENCE_RETRY_DELAY_SECONDS: tuple[float, ...] = (5.0, 10.0, 15.0, 20.0, 30.0, 30.0)
_TRANSIENT_TRIGGER_ADMISSION_SQLSTATES = frozenset(
    {"08000", "08001", "08003", "08006", "08007", "40001", "40P01", "55P03", "57014"}
)
TRIGGER_NAMED_SESSION_UUID_NAMESPACE = UUID("b7a68a29-83a0-5c5a-a8f8-4cf0f3e772b5")
TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY = "_trigger_execution_id"


def build_trigger_execution_events_url(execution_id: UUID | str) -> str:
    return f"/api/execution/events/{execution_id}"


def build_trigger_execution_status_url(execution_id: UUID | str) -> str:
    return f"/api/execution/status/{execution_id}"


def _supports_select_for_update(db: Any) -> bool:
    try:
        bind = db.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    except Exception:
        dialect_name = ""
    return str(dialect_name).lower() not in {"sqlite"}


def _transient_trigger_admission_fence_reason(error: BaseException) -> str | None:
    """Return the self-clearing restart-fence reason carried by ``error``.

    ``restart_admission`` owns the set of fence reasons that clear on their own
    (the managed-restart operation completes, the dispatch lock is released).
    A trigger fire that lands inside that window is simply early, the same
    situation the startup-recovery pass already defers on. Reasons that never
    clear on their own stay None so they keep failing visibly.
    """

    from kait_os_main.services.execution import restart_admission

    if not isinstance(error, restart_admission.RestartAdmissionBlockedError):
        return None
    return restart_admission.transient_admission_fence_reason(getattr(error, "detail", None))


def _trigger_admission_retry_delays(error: BaseException) -> tuple[float, ...]:
    """Return the retry schedule for a pre-commit admission failure."""

    if _transient_trigger_admission_fence_reason(error) is not None:
        return TRIGGER_ADMISSION_FENCE_RETRY_DELAY_SECONDS
    return TRIGGER_ADMISSION_TRANSIENT_RETRY_DELAY_SECONDS


def _is_transient_trigger_admission_error(error: BaseException) -> bool:
    """Return True when a pre-commit admission failure can be replayed cleanly.

    The observed production failure was an asyncpg command timeout while waiting
    for the ``ai_instances`` row lock: SQLAlchemy re-raises the driver's
    ``TimeoutError`` unwrapped, the transaction rolls back with nothing
    committed, and the scheduler has already advanced past that fire. Replaying
    the whole admission transaction is safe because no row was written. A
    self-clearing managed-restart fence has the same shape: nothing was written
    and the fence lifts when the restart operation completes.
    """

    if _transient_trigger_admission_fence_reason(error) is not None:
        return True
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    driver_error = error.orig if isinstance(error, DBAPIError) else error
    sqlstate = getattr(driver_error, "sqlstate", None) or getattr(driver_error, "pgcode", None)
    if sqlstate in _TRANSIENT_TRIGGER_ADMISSION_SQLSTATES:
        return True
    return isinstance(error, DBAPIError) and bool(getattr(error, "connection_invalidated", False))


class TriggerExecutionService:
    """Bridges trigger events to orchestrator executions."""

    @staticmethod
    def _extract_requested_trigger_execution_id(payload: dict[str, object] | None) -> UUID | None:
        if not isinstance(payload, dict):
            return None
        return coerce_uuid(payload.get(TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY))

    @staticmethod
    def _normalize_named_session_key(name: Any) -> str:
        return " ".join(str(name or "").strip().split()).lower()

    @classmethod
    def _build_named_trigger_session_id(
        cls,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        name: str,
    ) -> UUID:
        normalized_name = cls._normalize_named_session_key(name)
        seed = f"kait:trigger-session:v1:user={user_id}:ai={ai_instance_id}:name={normalized_name}"
        return uuid5(TRIGGER_NAMED_SESSION_UUID_NAMESPACE, seed)

    @classmethod
    def preview_trigger_session_binding(
        cls,
        *,
        trigger_config: dict[str, Any] | None,
        user_id: UUID,
        ai_instance_id: UUID,
        requested_session_id: UUID | None = None,
    ) -> dict[str, Any]:
        config = trigger_config if isinstance(trigger_config, dict) else {}
        requested_session_id_text = str(requested_session_id) if requested_session_id else None
        binding = normalize_trigger_session_binding(
            config.get(TRIGGER_SESSION_BINDING_CONFIG_KEY),
            session_id=str(config.get("session_id") or requested_session_id_text or ""),
        )
        if requested_session_id is not None and (not binding or binding.get("mode") != TRIGGER_SESSION_BINDING_MODE_NAMED):
            return {
                "session_id": requested_session_id,
                "session_name": None,
                "session_binding": binding,
                "enforce_single_flight": True,
            }
        if binding and binding.get("mode") == TRIGGER_SESSION_BINDING_MODE_EXPLICIT:
            return {
                "session_id": UUID(str(binding["session_id"])),
                "session_name": None,
                "session_binding": binding,
                "enforce_single_flight": binding.get("reuse_policy") != TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
            }
        if binding and binding.get("mode") == TRIGGER_SESSION_BINDING_MODE_NAMED:
            display_name = str(binding.get("display_name") or binding.get("name") or "").strip()
            return {
                "session_id": cls._build_named_trigger_session_id(
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    name=str(binding["name"]),
                ),
                "session_name": display_name or str(binding["name"]),
                "session_binding": binding,
                "enforce_single_flight": binding.get("reuse_policy") != TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
            }
        return {
            "session_id": requested_session_id or uuid4(),
            "session_name": None,
            "session_binding": binding,
            "enforce_single_flight": False,
        }

    async def _resolve_trigger_session_binding(
        self,
        *,
        db: Any,
        trigger_config: dict[str, Any] | None,
        configured_session_id: UUID | None,
        user_id: UUID,
        ai_instance_id: UUID,
        preview: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        preview = preview or self.preview_trigger_session_binding(
            trigger_config=trigger_config,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            requested_session_id=configured_session_id,
        )
        binding = preview.get("session_binding")
        if isinstance(binding, dict) and binding.get("mode") == TRIGGER_SESSION_BINDING_MODE_NAMED:
            from kait_os_main.crud.chat import crud_chat_session

            session_id = preview["session_id"]
            session_meta = await crud_chat_session.get_session(db, session_id)
            if session_meta is not None:
                if getattr(session_meta, "user_id", None) != user_id:
                    raise ValueError("Named trigger session does not belong to the trigger owner")
                if getattr(session_meta, "ai_instance_id", None) != ai_instance_id:
                    raise ValueError("Named trigger session does not belong to the trigger AI instance")
            elif not bool(binding.get("create_if_missing", True)):
                logger.info(
                    "Skipping named trigger session dispatch because create_if_missing=false and the session is absent: session=%s name=%s",
                    session_id,
                    binding.get("name"),
                )
                return None
        return preview

    async def _get_ai_instance_for_update(self, db, ai_instance_id: UUID):
        from sqlalchemy import select

        from kait_os_main.db_models.cognitive_architecture import AIInstance

        stmt = (
            select(AIInstance)
            .where(AIInstance.ai_instance_id == ai_instance_id)
            .execution_options(populate_existing=True)
        )
        if _supports_select_for_update(db):
            stmt = stmt.with_for_update()
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def _consume_trigger_invocation_if_needed(
        self,
        *,
        db,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
        ai_instance: Any | None = None,
    ) -> TriggerDefinition | None:
        if trigger.max_invocations is None:
            return trigger

        if ai_instance is None:
            ai_instance = await self._get_ai_instance_for_update(db, ai_instance_id)
        if ai_instance is None:
            return None

        pipeline = copy.deepcopy(getattr(ai_instance, "cognitive_pipeline", {}) or {})
        definitions = parse_trigger_definitions(pipeline)
        target_index = -1
        runtime_trigger: TriggerDefinition | None = None
        trigger_type_key = normalize_trigger_type(trigger.type)

        for definition in definitions:
            if definition.trigger_id != trigger.trigger_id:
                continue
            if normalize_trigger_type(definition.type) != trigger_type_key:
                continue
            runtime_trigger = definition
            break

        triggers = pipeline.get("triggers")
        if isinstance(triggers, list):
            for index, item in enumerate(triggers):
                if not isinstance(item, dict):
                    continue
                if str(item.get("trigger_id") or "").strip() != trigger.trigger_id:
                    continue
                if normalize_trigger_type(item.get("type")) != trigger_type_key:
                    continue
                target_index = index
                break

        if runtime_trigger is None:
            return None
        if not bool(getattr(runtime_trigger, "enabled", True)):
            return None
        if is_trigger_exhausted(runtime_trigger):
            return None

        remaining = runtime_trigger.remaining_invocations
        if remaining is None:
            remaining = runtime_trigger.max_invocations
        if remaining is None or remaining <= 0:
            return None

        next_remaining = remaining - 1
        next_enabled = next_remaining > 0
        if not isinstance(triggers, list) or target_index < 0 or target_index >= len(triggers):
            return None

        target_entry = triggers[target_index]
        if not isinstance(target_entry, dict):
            return None

        normalized_entry = normalize_trigger_invocation_limits(dict(target_entry))
        normalized_entry["remaining_invocations"] = next_remaining
        normalized_entry["enabled"] = next_enabled
        next_triggers = list(triggers)
        next_triggers[target_index] = normalized_entry
        pipeline["triggers"] = next_triggers
        ai_instance.cognitive_pipeline = pipeline
        await db.flush()

        updated_definitions = parse_trigger_definitions(pipeline)
        for definition in updated_definitions:
            if (
                definition.trigger_id == runtime_trigger.trigger_id
                and normalize_trigger_type(definition.type) == trigger_type_key
            ):
                return definition
        return runtime_trigger.model_copy(update={"remaining_invocations": next_remaining})

    @staticmethod
    async def _settle_post_commit_delivery(delivery: Any) -> tuple[Any, bool, BaseException | None]:
        """Finish an irreversible post-commit delivery even if the caller is cancelled."""

        delivery_task = asyncio.create_task(delivery)
        try:
            return await asyncio.shield(delivery_task), False, None
        except asyncio.CancelledError as exc:
            current_task = asyncio.current_task()
            if current_task is None or current_task.cancelling() == 0:
                return None, False, exc
            try:
                return await asyncio.shield(delivery_task), True, None
            except asyncio.CancelledError as delivery_exc:
                return None, True, delivery_exc
            except Exception as delivery_exc:
                return None, True, delivery_exc
        except Exception as exc:
            return None, False, exc

    async def dispatch_trigger(
        self,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
        payload: dict[str, object],
        *,
        expected_gate: datetime | None | EllipsisType = ...,
    ) -> dict[str, Any]:
        """Admit against the registered gate, or the preview for direct callers.

        None identifies the original, never-toggled generation. Only an internal
        caller can bind a generation; event payloads cannot supply or override it.
        """
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.crud.auth import crud_user
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        def _outcome(
            status: str,
            *,
            reason: str,
            session_id: UUID | None = None,
            execution_id: UUID | None = None,
            error: str | None = None,
        ) -> dict[str, Any]:
            result: dict[str, Any] = {"status": status, "reason": reason}
            if session_id is not None:
                result["session_id"] = session_id
            if execution_id is not None:
                result.update(
                    {
                        "execution_id": execution_id,
                        "events_url": build_trigger_execution_events_url(execution_id),
                        "status_url": build_trigger_execution_status_url(execution_id),
                    }
                )
            if error:
                result["error"] = error
            return result

        def _find_runtime_trigger(ai_instance: Any) -> TriggerDefinition | None:
            expected_type = normalize_trigger_type(trigger.type)
            for definition in parse_trigger_definitions(
                getattr(ai_instance, "cognitive_pipeline", {}) or {}
            ):
                if definition.trigger_id != trigger.trigger_id:
                    continue
                if normalize_trigger_type(definition.type) != expected_type:
                    continue
                return definition
            return None

        async def _rollback_if_supported(db: Any) -> None:
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                await rollback()

        async def _publish_best_effort(label: str, publication: Any) -> None:
            try:
                await publication
            except asyncio.CancelledError as exc:
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling() > 0:
                    raise
                logger.warning(
                    "[Trigger] Post-commit observation was cancelled without changing delivery outcome: "
                    "label=%s AI=%s trigger=%s error=%s",
                    label,
                    ai_instance_id,
                    trigger.trigger_id,
                    exc,
                )
            except Exception as exc:
                logger.warning(
                    "[Trigger] Post-commit observation failed without changing delivery outcome: "
                    "label=%s AI=%s trigger=%s error=%s",
                    label,
                    ai_instance_id,
                    trigger.trigger_id,
                    exc,
                )

        async def _publish_post_commit_invocation_state(
            *,
            db: Any,
            ai_instance: Any,
            user_id: UUID,
            session_id: UUID,
            execution_id: UUID | None,
            admitted_trigger: TriggerDefinition,
            snapshot_source: str | None,
        ) -> None:
            if snapshot_source is not None and execution_id is not None:
                try:
                    from kait_os_main.services.execution.session_runtime_state_events import (
                        publish_session_runtime_state_event_snapshot,
                    )

                    await publish_session_runtime_state_event_snapshot(
                        db=db,
                        user_id=user_id,
                        session_id=session_id,
                        source=snapshot_source,
                        execution_id=execution_id,
                        owner_profile_id=ai_instance_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "[Trigger] Failed to publish committed admission snapshot: execution=%s source=%s error=%s",
                        execution_id,
                        snapshot_source,
                        exc,
                    )
            if admitted_trigger.max_invocations is not None:
                await self._publish_trigger_invocation_state_event(
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    trigger=admitted_trigger,
                )
            if not (
                admitted_trigger.max_invocations is not None
                and admitted_trigger.remaining_invocations == 0
            ):
                return
            await self._publish_trigger_exhausted_state_event(
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                trigger=admitted_trigger,
            )
            try:
                from kait_os_main.services.events.trigger_loader_service import (
                    get_trigger_loader_service,
                )

                await get_trigger_loader_service().load_triggers_for_instance(ai_instance)
            except Exception as exc:
                logger.warning(
                    "[Trigger] Failed to reload exhausted trigger runtime after commit: AI=%s trigger=%s error=%s",
                    ai_instance_id,
                    admitted_trigger.trigger_id,
                    exc,
                )

        track_current_trigger_dispatch(
            ai_instance_id=ai_instance_id,
            trigger_id=trigger.trigger_id,
        )
        requested_trigger_execution_id = self._extract_requested_trigger_execution_id(payload)
        user_input, attachments, input_type, world_session_id, configured_session_id = (
            self._extract_payload_components(payload)
        )

        # Resolve only the initial lock identity in a short-lived read session. The
        # admission session starts clean so SQLite never has to upgrade a stale
        # read snapshot while competing for its write mutex.
        async with AsyncSessionLocal(purpose="trigger.preview") as preview_db:
            preview_ai_instance = await crud_cognitive_architecture.get_ai_instance(
                preview_db,
                ai_instance_id,
            )
            if preview_ai_instance is None:
                logger.error("Trigger dispatch failed: AI instance %s not found", ai_instance_id)
                return _outcome("skipped_stale", reason="ai_instance_not_found")
            if not instance_triggers_enabled(preview_ai_instance):
                return _outcome("skipped_stale", reason="ai_triggers_paused")
            preview_gate = normalize_datetime_utc(getattr(preview_ai_instance, "trigger_gate_changed_at", None))
            if expected_gate is not ... and normalize_datetime_utc(expected_gate) != preview_gate:
                return _outcome("skipped_stale", reason="ai_trigger_gate_changed")
            preview_user = await crud_user.get_user(preview_db, preview_ai_instance.user_id)
            if preview_user is None:
                logger.error(
                    "Trigger dispatch failed: owner %s for AI %s not found",
                    preview_ai_instance.user_id,
                    ai_instance_id,
                )
                return _outcome("skipped_stale", reason="trigger_owner_not_found")
            preview_trigger = _find_runtime_trigger(preview_ai_instance)
            if preview_trigger is None:
                return _outcome("skipped_stale", reason="trigger_missing_or_disabled")
            if is_trigger_exhausted(preview_trigger):
                return _outcome("skipped_exhausted", reason="invocation_limit_exhausted")
            if not coerce_bool_value(
                getattr(preview_trigger, "enabled", True),
                default=True,
            ):
                return _outcome("skipped_stale", reason="trigger_missing_or_disabled")
            preview_session = self.preview_trigger_session_binding(
                trigger_config=preview_trigger.config,
                user_id=preview_user.user_id,
                ai_instance_id=ai_instance_id,
                requested_session_id=configured_session_id,
            )
            preview_user_id = preview_user.user_id
            preview_session_id = preview_session["session_id"]

        original_trigger = trigger
        admission_max_attempts = (
            max(
                len(TRIGGER_ADMISSION_TRANSIENT_RETRY_DELAY_SECONDS),
                len(TRIGGER_ADMISSION_FENCE_RETRY_DELAY_SECONDS),
            )
            + 1
        )
        for admission_attempt in range(admission_max_attempts):
            # A pre-commit admission failure rolls back with nothing written, so a
            # transient DB timeout can be replayed without double-charging the
            # invocation budget. The scheduler has already advanced past this fire.
            trigger = original_trigger
            async with AsyncSessionLocal(purpose="trigger.admission") as db:
                admission_committed = False
                try:
                    await lock_session_continuation_scope(
                        db,
                        user_id=preview_user_id,
                        session_id=preview_session_id,
                        ai_instance_id=ai_instance_id,
                        allow_missing_session=True,
                    )

                    ai_instance = await self._get_ai_instance_for_update(db, ai_instance_id)
                    if ai_instance is None or getattr(ai_instance, "user_id", None) != preview_user_id:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_owner_scope_changed",
                            session_id=preview_session_id,
                        )
                    # The switch can change while waiting for the admission lock, even
                    # OFF and back ON. Neither case may charge or enqueue an old fire.
                    if (
                        not instance_triggers_enabled(ai_instance)
                        or normalize_datetime_utc(getattr(ai_instance, "trigger_gate_changed_at", None)) != preview_gate
                    ):
                        await _rollback_if_supported(db)
                        return _outcome("skipped_stale", reason="ai_trigger_gate_changed", session_id=preview_session_id)
                    user = await crud_user.get_user(db, preview_user_id)
                    if user is None:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_owner_not_found",
                            session_id=preview_session_id,
                        )

                    runtime_trigger = _find_runtime_trigger(ai_instance)
                    if runtime_trigger is None:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_missing_or_disabled_after_lock",
                            session_id=preview_session_id,
                        )
                    if is_trigger_exhausted(runtime_trigger):
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_exhausted",
                            reason="invocation_limit_exhausted_after_lock",
                            session_id=preview_session_id,
                        )
                    if not coerce_bool_value(
                        getattr(runtime_trigger, "enabled", True),
                        default=True,
                    ):
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_missing_or_disabled_after_lock",
                            session_id=preview_session_id,
                        )

                    fresh_session = self.preview_trigger_session_binding(
                        trigger_config=runtime_trigger.config,
                        user_id=user.user_id,
                        ai_instance_id=ai_instance_id,
                        requested_session_id=configured_session_id,
                    )
                    preview_binding = preview_session.get("session_binding")
                    fresh_binding = fresh_session.get("session_binding")
                    preview_mode = (
                        preview_binding.get("mode")
                        if isinstance(preview_binding, dict)
                        else TRIGGER_SESSION_BINDING_MODE_NEW
                    )
                    fresh_mode = (
                        fresh_binding.get("mode")
                        if isinstance(fresh_binding, dict)
                        else TRIGGER_SESSION_BINDING_MODE_NEW
                    )
                    compare_session_id = bool(configured_session_id) or preview_mode in {
                        TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
                        TRIGGER_SESSION_BINDING_MODE_NAMED,
                    } or fresh_mode in {
                        TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
                        TRIGGER_SESSION_BINDING_MODE_NAMED,
                    }
                    scope_changed = (
                        preview_binding != fresh_binding
                        or bool(preview_session.get("enforce_single_flight"))
                        != bool(fresh_session.get("enforce_single_flight"))
                        or (
                            compare_session_id
                            and fresh_session.get("session_id") != preview_session_id
                        )
                    )
                    if scope_changed:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_session_scope_changed_after_lock",
                            session_id=preview_session_id,
                        )

                    if world_session_id is not None:
                        await require_world_session_binding(
                            db,
                            world_session_id=world_session_id,
                            user_id=user.user_id,
                            ai_instance_id=ai_instance_id,
                        )

                    trigger = runtime_trigger
                    session_binding_resolution = await self._resolve_trigger_session_binding(
                        db=db,
                        trigger_config=trigger.config,
                        configured_session_id=configured_session_id,
                        user_id=user.user_id,
                        ai_instance_id=ai_instance_id,
                        preview=preview_session,
                    )
                    if session_binding_resolution is None:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_stale",
                            reason="trigger_session_binding_unavailable",
                            session_id=preview_session_id,
                        )
                    session_id = session_binding_resolution["session_id"]
                    session_name = session_binding_resolution.get("session_name")
                    session_binding = session_binding_resolution.get("session_binding")
                    enforce_session_single_flight = bool(
                        session_binding_resolution.get("enforce_single_flight")
                    )

                    await require_personal_session_binding(
                        db,
                        session_id=session_id,
                        user_id=user.user_id,
                        ai_instance_id=ai_instance_id,
                        allow_create=True,
                    )

                    expected_input_data = self._build_trigger_execution_input_data(
                        user_input=user_input,
                        attachments=attachments,
                        input_type=input_type,
                        trigger_id=trigger.trigger_id,
                        trigger_type=trigger.type,
                        start_node_id=trigger.config.get("start_node_id"),
                        world_session_id=world_session_id,
                        ai_instance_id=ai_instance_id,
                        ai_name=getattr(ai_instance, "name", None),
                        owner_user_id=user.user_id,
                        session_binding=session_binding if isinstance(session_binding, dict) else None,
                    )

                    from kait_os_main.crud.execution import crud_execution_state

                    if requested_trigger_execution_id is not None:
                        precreated_execution_state = await crud_execution_state.get_execution_state(
                            db,
                            requested_trigger_execution_id,
                        )
                        if precreated_execution_state is not None:
                            validation_error = self._validate_existing_trigger_execution_state(
                                precreated_execution_state,
                                expected_user_id=user.user_id,
                                expected_ai_instance_id=ai_instance_id,
                                expected_session_id=session_id,
                                expected_input_data=expected_input_data,
                            )
                            await _rollback_if_supported(db)
                            if validation_error is not None:
                                logger.error(
                                    "[Trigger] Existing execution contract mismatch rejected without mutation: "
                                    "execution=%s reason=%s",
                                    requested_trigger_execution_id,
                                    validation_error,
                                )
                                return _outcome(
                                    "skipped_stale",
                                    reason=validation_error,
                                    session_id=session_id,
                                )
                            logger.info(
                                "[Trigger] Existing pending trigger admission will be re-enqueued idempotently: execution=%s",
                                requested_trigger_execution_id,
                            )
                            from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

                            _, caller_cancelled, enqueue_error = await self._settle_post_commit_delivery(
                                enqueue_graph_execution(str(requested_trigger_execution_id))
                            )
                            if enqueue_error is not None:
                                logger.error(
                                    "[Trigger] Existing pending execution re-enqueue failed without mutating admission: "
                                    "execution=%s error_type=%s",
                                    requested_trigger_execution_id,
                                    type(enqueue_error).__name__,
                                )
                                if caller_cancelled:
                                    raise asyncio.CancelledError()
                                return _outcome(
                                    "failed",
                                    reason="idempotent_existing_admission_reenqueue_failed",
                                    session_id=session_id,
                                    execution_id=requested_trigger_execution_id,
                                    error=str(enqueue_error) or None,
                                )
                            if caller_cancelled:
                                raise asyncio.CancelledError()
                            return _outcome(
                                "queued",
                                reason="idempotent_existing_admission_reenqueued",
                                session_id=session_id,
                                execution_id=requested_trigger_execution_id,
                            )

                    wake_request = resolve_existing_execution_wake_request(
                        trigger_config=trigger.config,
                        payload=payload,
                    )
                    if wake_request.enabled:
                        wake_target = await validate_existing_execution_wake_target(
                            db,
                            request=wake_request,
                            expected_user_id=user.user_id,
                            expected_ai_instance_id=ai_instance_id,
                            expected_session_id=session_id,
                        )
                        if not wake_target.accepted and wake_target.should_fail_closed:
                            await _rollback_if_supported(db)
                            return _outcome(
                                "skipped_stale",
                                reason=wake_target.reason or "wake_target_rejected",
                                session_id=session_id,
                            )
                        if wake_target.accepted:
                            consumed_trigger = await self._consume_trigger_invocation_if_needed(
                                db=db,
                                ai_instance_id=ai_instance_id,
                                trigger=trigger,
                                ai_instance=ai_instance,
                            )
                            if consumed_trigger is None:
                                await _rollback_if_supported(db)
                                return _outcome(
                                    "skipped_exhausted",
                                    reason="invocation_limit_unavailable_after_lock",
                                    session_id=session_id,
                                )
                            trigger = consumed_trigger
                            await db.commit()
                            admission_committed = True

                            wake_metadata = {
                                "source": "trigger_runtime_wake",
                                "trigger_id": trigger.trigger_id,
                                "trigger_type": trigger.type,
                                "synthetic": True,
                                "actor": self._build_trigger_actor_metadata(
                                    ai_instance_id=ai_instance_id,
                                    ai_name=getattr(ai_instance, "name", None),
                                    owner_user_id=user.user_id,
                                ),
                                "target_execution_id": str(wake_target.execution_id),
                                "runtime_wake": wake_request.metadata or {},
                            }
                            wake_metadata["processor_termination"] = build_processor_termination_payload(
                                ProcessorTerminationClass.TRIGGER_WAKE,
                                details={
                                    "producer": "trigger_admission",
                                    "event_type": EventType.INPUT_INJECTION.value,
                                    "source": "trigger_runtime_wake",
                                    "trigger_id": trigger.trigger_id,
                                    "trigger_type": trigger.type,
                                    "target_execution_id": str(wake_target.execution_id),
                                    "fallback": wake_request.fallback,
                                },
                            )
                            wake_result, caller_cancelled, wake_error = await self._settle_post_commit_delivery(
                                dispatch_existing_execution_input_wake(
                                    execution_id=wake_target.execution_id,
                                    user_message=user_input,
                                    attachments=attachments,
                                    metadata=wake_metadata,
                                    source="trigger_runtime_wake",
                                    # Legacy trigger contract kept explicitly: trigger
                                    # attachments are journaled with the wake but are not
                                    # model-visible in the running turn (see
                                    # runtime_wake_dispatch LIVE_INPUT_ATTACHMENTS_*).
                                    attachments_policy=LIVE_INPUT_ATTACHMENTS_POLICY_RECORD_ONLY,
                                )
                            )
                            await _publish_best_effort(
                                "trigger_invocation_state_after_wake",
                                _publish_post_commit_invocation_state(
                                    db=db,
                                    ai_instance=ai_instance,
                                    user_id=user.user_id,
                                    session_id=session_id,
                                    execution_id=None,
                                    admitted_trigger=trigger,
                                    snapshot_source=None,
                                ),
                            )
                            if wake_error is not None:
                                logger.error(
                                    "[Trigger] Existing execution wake delivery did not complete: "
                                    "AI=%s trigger=%s execution=%s error=%s",
                                    ai_instance_id,
                                    trigger.trigger_id,
                                    wake_target.execution_id,
                                    wake_error,
                                )
                                if caller_cancelled:
                                    raise asyncio.CancelledError()
                                return _outcome(
                                    "failed",
                                    reason=(
                                        "wake_delivery_cancelled"
                                        if isinstance(wake_error, asyncio.CancelledError)
                                        else "wake_delivery_failed"
                                    ),
                                    session_id=session_id,
                                    error=str(wake_error) or None,
                                )
                            if not bool(getattr(wake_result, "accepted", True)):
                                if caller_cancelled:
                                    raise asyncio.CancelledError()
                                return _outcome(
                                    "failed",
                                    reason=str(getattr(wake_result, "reason", "wake_delivery_rejected")),
                                    session_id=session_id,
                                )
                            await _publish_best_effort(
                                "trigger_session_after_wake",
                                self._publish_trigger_session_event(
                                    db=db,
                                    user_id=user.user_id,
                                    ai_instance_id=ai_instance_id,
                                    ai_name=getattr(ai_instance, "name", None),
                                    profile_image_url=getattr(ai_instance, "profile_image_url", None),
                                    session_id=wake_target.state.session_id,
                                    execution_id=wake_target.execution_id,
                                    trigger_id=trigger.trigger_id,
                                    trigger_type=trigger.type,
                                    trigger_status="queued",
                                    delivery_status="pending",
                                    notify=False,
                                ),
                            )
                            logger.info(
                                "[Trigger] Dispatched existing execution wake: AI=%s trigger=%s execution=%s pending=%s backend=%s",
                                ai_instance_id,
                                trigger.trigger_id,
                                wake_result.execution_id,
                                wake_result.pending_count,
                                wake_result.backend,
                            )
                            if caller_cancelled:
                                raise asyncio.CancelledError()
                            return _outcome(
                                "queued",
                                reason="wake_queued",
                                session_id=session_id,
                                execution_id=wake_target.execution_id,
                            )

                    if enforce_session_single_flight:
                        should_skip = await self._should_skip_session_bound_dispatch(
                            db=db,
                            session_id=session_id,
                            user_id=user.user_id,
                            ai_instance_id=ai_instance_id,
                            exclude_execution_id=requested_trigger_execution_id,
                        )
                        if should_skip:
                            await _rollback_if_supported(db)
                            logger.info(
                                "Skipping session-bound trigger dispatch because an active execution already exists: "
                                "AI=%s trigger=%s session=%s",
                                ai_instance_id,
                                trigger.trigger_id,
                                session_id,
                            )
                            return _outcome(
                                "skipped_active",
                                reason="session_bound_execution_already_active",
                                session_id=session_id,
                            )

                    # Trigger-selected config preset: this execution only. The runtime
                    # wake path above returns before reaching here, so a wake never
                    # applies a preset to an already running execution.
                    try:
                        execution_config_overrides = await resolve_trigger_preset_overrides(
                            db=db,
                            ai_instance=ai_instance,
                            trigger_config=trigger.config,
                            input_type=input_type,
                        )
                    except TriggerPresetResolutionError as exc:
                        await _rollback_if_supported(db)
                        logger.error(
                            "[Trigger] Config preset resolution failed: AI=%s trigger=%s reason=%s",
                            ai_instance_id,
                            trigger.trigger_id,
                            exc.reason,
                        )
                        return _outcome(
                            "failed",
                            reason=exc.reason,
                            session_id=session_id,
                            error=str(exc),
                        )

                    consumed_trigger = await self._consume_trigger_invocation_if_needed(
                        db=db,
                        ai_instance_id=ai_instance_id,
                        trigger=trigger,
                        ai_instance=ai_instance,
                    )
                    if consumed_trigger is None:
                        await _rollback_if_supported(db)
                        return _outcome(
                            "skipped_exhausted",
                            reason="invocation_limit_unavailable_after_lock",
                            session_id=session_id,
                        )
                    trigger = consumed_trigger
                    trigger_execution_id = requested_trigger_execution_id or uuid4()
                    await self._create_trigger_execution_state(
                        db=db,
                        execution_id=trigger_execution_id,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                        ai_name=getattr(ai_instance, "name", None),
                        user_id=user.user_id,
                        user_input=user_input,
                        attachments=attachments,
                        input_type=input_type,
                        trigger_id=trigger.trigger_id,
                        trigger_type=trigger.type,
                        start_node_id=trigger.config.get("start_node_id"),
                        world_session_id=world_session_id,
                        session_name=session_name,
                        session_binding=session_binding if isinstance(session_binding, dict) else None,
                        execution_config_overrides=execution_config_overrides,
                    )
                    await db.commit()
                    admission_committed = True
                except asyncio.CancelledError:
                    if not admission_committed:
                        await _rollback_if_supported(db)
                    raise
                except (ValueError, WorldSessionBindingError):
                    if not admission_committed:
                        await _rollback_if_supported(db)
                    raise
                except Exception as exc:
                    if admission_committed:
                        logger.exception(
                            "[Trigger] Post-commit trigger delivery failed: AI=%s trigger=%s",
                            ai_instance_id,
                            trigger.trigger_id,
                        )
                        return _outcome(
                            "failed",
                            reason="post_commit_trigger_delivery_failed",
                            error=str(exc),
                        )
                    await _rollback_if_supported(db)
                    retry_delays = (
                        _trigger_admission_retry_delays(exc)
                        if _is_transient_trigger_admission_error(exc)
                        else ()
                    )
                    if admission_attempt < len(retry_delays):
                        retry_delay = retry_delays[admission_attempt]
                        logger.warning(
                            "[Trigger] Atomic admission transient failure; retrying in %.1fs: "
                            "AI=%s trigger=%s attempt=%s/%s error_type=%s",
                            retry_delay,
                            ai_instance_id,
                            trigger.trigger_id,
                            admission_attempt + 1,
                            len(retry_delays) + 1,
                            type(exc).__name__,
                        )
                        # Release the session before the backoff wait. The connection is
                        # already back in the pool after rollback, but leaving the session
                        # open across a 5-30s retry sleep reports the whole wait as a
                        # db.session.close hold and keeps the object alive for it.
                        await db.close()
                        await asyncio.sleep(retry_delay)
                        continue
                    logger.exception(
                        "[Trigger] Atomic admission failed before commit: AI=%s trigger=%s",
                        ai_instance_id,
                        trigger.trigger_id,
                    )
                    return _outcome(
                        "failed",
                        reason="trigger_admission_failed",
                        error=str(exc),
                    )

                from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

                logger.info(
                    "[Trigger] Admission enqueue: AI=%s trigger=%s type=%s session=%s execution=%s start_node=%s",
                    ai_instance_id,
                    trigger.trigger_id,
                    trigger.type,
                    session_id,
                    trigger_execution_id,
                    trigger.config.get("start_node_id"),
                )
                _, caller_cancelled, enqueue_error = await self._settle_post_commit_delivery(
                    enqueue_graph_execution(str(trigger_execution_id))
                )
                if enqueue_error is not None:
                    logger.error(
                        "[Trigger] Execution enqueue did not complete: AI=%s trigger=%s execution=%s error=%s",
                        ai_instance_id,
                        trigger.trigger_id,
                        trigger_execution_id,
                        enqueue_error,
                    )
                    compensation_error = await self._compensate_trigger_enqueue_failure(
                        db=db,
                        ai_instance=ai_instance,
                        user_id=user.user_id,
                        session_id=session_id,
                        execution_id=trigger_execution_id,
                        trigger=trigger,
                        interrupted_reason=(
                            "trigger_enqueue_cancelled"
                            if isinstance(enqueue_error, asyncio.CancelledError)
                            else f"trigger_enqueue_failed:{type(enqueue_error).__name__}"
                        ),
                    )
                    if caller_cancelled:
                        raise asyncio.CancelledError()
                    return _outcome(
                        "failed",
                        reason=(
                            "trigger_enqueue_compensation_failed"
                            if compensation_error is not None
                            else (
                                "trigger_enqueue_cancelled"
                                if isinstance(enqueue_error, asyncio.CancelledError)
                                else "trigger_enqueue_failed"
                            )
                        ),
                        session_id=session_id,
                        execution_id=trigger_execution_id,
                        error=compensation_error or str(enqueue_error) or None,
                    )

                await _publish_best_effort(
                    "trigger_admission_state_after_enqueue",
                    _publish_post_commit_invocation_state(
                        db=db,
                        ai_instance=ai_instance,
                        user_id=user.user_id,
                        session_id=session_id,
                        execution_id=trigger_execution_id,
                        admitted_trigger=trigger,
                        snapshot_source="trigger_execution_created",
                    ),
                )
                await _publish_best_effort(
                    "trigger_session_after_enqueue",
                    self._publish_trigger_session_event(
                        db=db,
                        user_id=user.user_id,
                        ai_instance_id=ai_instance_id,
                        ai_name=getattr(ai_instance, "name", None),
                        profile_image_url=getattr(ai_instance, "profile_image_url", None),
                        session_id=session_id,
                        execution_id=trigger_execution_id,
                        trigger_id=trigger.trigger_id,
                        trigger_type=trigger.type,
                        trigger_status="queued",
                        delivery_status="pending",
                        notify=False,
                    ),
                )
                if caller_cancelled:
                    raise asyncio.CancelledError()
                return _outcome(
                    "queued",
                    reason="execution_queued",
                    session_id=session_id,
                    execution_id=trigger_execution_id,
                )

    async def _should_skip_session_bound_dispatch(
        self,
        *,
        db,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID,
        exclude_execution_id: UUID | None = None,
    ) -> bool:
        from kait_os_main.crud.execution import crud_execution_state

        active_executions = await crud_execution_state.get_active_executions_for_session(
            db,
            session_id=session_id,
            user_id=user_id,
        )
        exclude_execution_id_text = str(exclude_execution_id) if exclude_execution_id is not None else ""
        return any(
            getattr(execution, "ai_instance_id", None) == ai_instance_id
            and (
                not exclude_execution_id_text
                or str(getattr(execution, "execution_id", "") or "") != exclude_execution_id_text
            )
            for execution in active_executions
        )

    async def _ensure_trigger_chat_session(
        self,
        *,
        db,
        session_id: UUID,
        ai_instance_id: UUID,
        user_id: UUID,
        trigger_id: str,
        user_input: Any,
        session_name: str | None = None,
    ) -> None:
        """Ensure trigger-created executions have a durable chat session owner."""

        from kait_os_main.crud.chat import crud_chat_session

        session_meta = await crud_chat_session.get_session(db, session_id)
        if session_meta is not None:
            if getattr(session_meta, "user_id", None) != user_id:
                raise ValueError("Trigger session does not belong to the trigger owner")
            if getattr(session_meta, "ai_instance_id", None) != ai_instance_id:
                raise ValueError("Trigger session does not belong to the trigger AI instance")
            return

        default_name: str | None = None
        try:
            from kait_os_main.core.sessions import PersonalSession

            default_name = PersonalSession.make_default_session_name(user_input)
        except Exception:
            default_name = None

        await crud_chat_session.upsert_session(
            db=db,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            name=session_name or default_name or f"Trigger: {trigger_id}",
        )

    @staticmethod
    def _build_trigger_actor_metadata(
        *,
        ai_instance_id: UUID,
        ai_name: str | None,
        owner_user_id: UUID,
    ) -> dict[str, str]:
        actor = {
            "kind": "resident_ai",
            "id": str(ai_instance_id),
            "account_id": str(owner_user_id),
            "origin": "trigger_input",
        }
        normalized_ai_name = str(ai_name or "").strip()
        if normalized_ai_name:
            actor["name"] = normalized_ai_name
        return actor

    @classmethod
    def _build_trigger_execution_input_data(
        cls,
        *,
        user_input: Any,
        attachments: list | None,
        input_type: str,
        trigger_id: str,
        trigger_type: str | None,
        start_node_id: str | None,
        world_session_id: UUID | None,
        ai_instance_id: UUID,
        ai_name: str | None,
        owner_user_id: UUID,
        session_binding: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "source": "trigger",
            "trigger_id": trigger_id,
            "trigger_type": str(trigger_type or "api"),
            "user_message": user_input if user_input else f"[Trigger: {trigger_id}]",
            "attachments": attachments,
            "input_type": input_type,
            "start_node_id": start_node_id,
            "world_session_id": str(world_session_id) if world_session_id else None,
            "metadata": {
                "source": "trigger",
                "trigger_id": trigger_id,
                "trigger_type": str(trigger_type or "api"),
                "synthetic": True,
                "actor": cls._build_trigger_actor_metadata(
                    ai_instance_id=ai_instance_id,
                    ai_name=ai_name,
                    owner_user_id=owner_user_id,
                ),
                **({"session_binding": session_binding} if isinstance(session_binding, dict) else {}),
            },
            "interrupt_mode": "cancel",
        }

    @staticmethod
    def _validate_existing_trigger_execution_state(
        state: Any,
        *,
        expected_user_id: UUID,
        expected_ai_instance_id: UUID,
        expected_session_id: UUID,
        expected_input_data: dict[str, Any],
    ) -> str | None:
        if str(getattr(state, "user_id", "") or "") != str(expected_user_id):
            return "precreated_trigger_execution_owner_mismatch"
        if str(getattr(state, "ai_instance_id", "") or "") != str(expected_ai_instance_id):
            return "precreated_trigger_execution_ai_mismatch"
        if str(getattr(state, "session_id", "") or "") != str(expected_session_id):
            return "precreated_trigger_execution_session_mismatch"
        if str(getattr(state, "status", "") or "").strip().lower() != "pending":
            return "precreated_trigger_execution_not_pending"

        actual_input_data = getattr(state, "input_data", None)
        if not isinstance(actual_input_data, dict):
            return "precreated_trigger_execution_input_missing"
        for key in (
            "source",
            "trigger_id",
            "trigger_type",
            "user_message",
            "attachments",
            "input_type",
            "start_node_id",
            "world_session_id",
            "interrupt_mode",
        ):
            if actual_input_data.get(key) != expected_input_data.get(key):
                return f"precreated_trigger_execution_input_mismatch:{key}"
        expected_metadata = expected_input_data.get("metadata")
        actual_metadata = actual_input_data.get("metadata")
        if isinstance(expected_metadata, dict):
            if not isinstance(actual_metadata, dict):
                return "precreated_trigger_execution_input_mismatch:metadata"
            for key, value in expected_metadata.items():
                if actual_metadata.get(key) != value:
                    return f"precreated_trigger_execution_metadata_mismatch:{key}"
        return None

    async def _compensate_trigger_enqueue_failure(
        self,
        *,
        db: Any,
        ai_instance: Any,
        user_id: UUID,
        session_id: UUID,
        execution_id: UUID,
        trigger: TriggerDefinition,
        interrupted_reason: str,
    ) -> str | None:
        try:
            await self._finalize_trigger_execution_state(
                db=db,
                execution_id=execution_id,
                trigger_status="error",
                interrupted_reason=interrupted_reason,
                persistence_saved=False,
                persistence_data=None,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "[Trigger] Failed to durably compensate enqueue failure: execution=%s reason=%s",
                execution_id,
                interrupted_reason,
            )
            return f"{type(exc).__name__}: {exc}"

        try:
            await self._publish_trigger_execution_terminal_event(
                execution_id=execution_id,
                trigger_status="error",
                interrupted_reason=interrupted_reason,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[Trigger] Failed to publish compensated terminal event: execution=%s error=%s",
                execution_id,
                exc,
            )
        try:
            await self._publish_trigger_session_event(
                db=db,
                user_id=user_id,
                ai_instance_id=ai_instance.ai_instance_id,
                ai_name=getattr(ai_instance, "name", None),
                profile_image_url=getattr(ai_instance, "profile_image_url", None),
                session_id=session_id,
                execution_id=execution_id,
                trigger_id=trigger.trigger_id,
                trigger_type=trigger.type,
                trigger_status="error",
                delivery_status="failed",
                notify=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[Trigger] Failed to publish compensated session event: execution=%s error=%s",
                execution_id,
                exc,
            )
        return None

    async def _create_trigger_execution_state(
        self,
        *,
        db,
        execution_id: UUID,
        session_id: UUID,
        ai_instance_id: UUID,
        ai_name: str | None,
        user_id: UUID,
        user_input: Any,
        attachments: list | None,
        input_type: str,
        trigger_id: str,
        trigger_type: str | None,
        start_node_id: str | None,
        world_session_id: UUID | None,
        session_name: str | None = None,
        session_binding: dict[str, Any] | None = None,
        execution_config_overrides: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        from kait_os_main.crud.execution import crud_execution_state

        input_data = self._build_trigger_execution_input_data(
            user_input=user_input,
            attachments=attachments,
            input_type=input_type,
            trigger_id=trigger_id,
            trigger_type=trigger_type,
            start_node_id=start_node_id,
            world_session_id=world_session_id,
            ai_instance_id=ai_instance_id,
            ai_name=ai_name,
            owner_user_id=user_id,
            session_binding=session_binding,
        )
        if execution_config_overrides:
            server_owned_state = dict(
                input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {}
            )
            server_owned_state[EXECUTION_CONFIG_OVERRIDES_KEY] = copy.deepcopy(
                execution_config_overrides
            )
            input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned_state

        await self._ensure_trigger_chat_session(
            db=db,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            trigger_id=trigger_id,
            user_input=user_input,
            session_name=session_name,
        )

        await crud_execution_state.create_execution_state(
            db=db,
            execution_id=execution_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            input_data=input_data,
        )

    async def _finalize_trigger_execution_state(
        self,
        *,
        db,
        execution_id: UUID,
        trigger_status: str,
        interrupted_reason: str | None,
        persistence_saved: bool,
        persistence_data: dict[str, Any] | None,
    ) -> None:
        from kait_os_main.crud.execution import crud_execution_state
        from kait_os_main.db_models.execution_state import ExecutionStatus
        from kait_os_main.services.execution.session_runtime_state_events import (
            publish_session_runtime_state_event_snapshot,
        )

        execution_status = self._map_trigger_status_to_execution_status(trigger_status)
        final_output: dict[str, Any] | None = None
        error_info: dict[str, Any] | None = None

        if execution_status == ExecutionStatus.COMPLETED:
            final_output = {
                "source": "trigger",
                "trigger_status": trigger_status,
                "delivery_status": self._derive_delivery_status(
                    trigger_status=trigger_status,
                    persistence_saved=persistence_saved,
                ),
                "persistence_saved": bool(persistence_saved),
            }
            if isinstance(persistence_data, dict):
                final_output["final_response"] = persistence_data.get("final_response")
        elif execution_status in {ExecutionStatus.INTERRUPTED, ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT}:
            error_info = {
                "source": "trigger",
                "reason": interrupted_reason
                or ("hitl" if execution_status == ExecutionStatus.INTERRUPTED else "error"),
                "trigger_status": trigger_status,
            }

        await crud_execution_state.update_execution_status(
            db=db,
            execution_id=execution_id,
            status=execution_status,
            final_output=final_output,
            error_info=error_info,
        )
        await db.commit()
        state = await crud_execution_state.get_execution_state(db, execution_id)
        if state and state.session_id:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=state.user_id,
                session_id=state.session_id,
                source="trigger_execution_finalized",
                execution_id=execution_id,
                owner_profile_id=state.ai_instance_id,
            )

    async def _finalize_precreated_trigger_execution_if_present(
        self,
        *,
        db,
        execution_id: UUID | None,
        expected_user_id: UUID,
        expected_ai_instance_id: UUID,
        expected_session_id: UUID,
        expected_input_data: dict[str, Any],
        interrupted_reason: str,
    ) -> None:
        if execution_id is None:
            return

        from kait_os_main.crud.execution import crud_execution_state

        state = await crud_execution_state.get_execution_state(db, execution_id)
        if state is None:
            return

        validation_error = self._validate_existing_trigger_execution_state(
            state,
            expected_user_id=expected_user_id,
            expected_ai_instance_id=expected_ai_instance_id,
            expected_session_id=expected_session_id,
            expected_input_data=expected_input_data,
        )
        if validation_error is not None:
            logger.error(
                "[Trigger] Refusing to finalize unowned precreated execution: execution=%s reason=%s",
                execution_id,
                validation_error,
            )
            return

        await self._finalize_trigger_execution_state(
            db=db,
            execution_id=execution_id,
            trigger_status="error",
            interrupted_reason=interrupted_reason,
            persistence_saved=False,
            persistence_data=None,
        )
        await self._publish_trigger_execution_terminal_event(
            execution_id=execution_id,
            trigger_status="error",
            interrupted_reason=interrupted_reason,
        )

    @staticmethod
    def _map_trigger_status_to_execution_status(trigger_status: str) -> str:
        from kait_os_main.db_models.execution_state import ExecutionStatus

        normalized = str(trigger_status or "").strip().lower()
        if normalized in {"queued", "pending"}:
            return ExecutionStatus.PENDING
        if normalized == "streaming":
            return ExecutionStatus.RUNNING
        if normalized in {"hitl", "cancelled"}:
            return ExecutionStatus.INTERRUPTED
        if normalized == "completed":
            return ExecutionStatus.COMPLETED
        return ExecutionStatus.FAILED

    async def _publish_trigger_execution_event(
        self,
        *,
        execution_id: UUID,
        event: dict[str, Any],
    ) -> None:
        if not isinstance(event, dict):
            return

        try:
            from kait_os_main.core.runtime.ports.eventing import publish_event_bus_once

            normalized = normalize_event_envelope(event, default_execution_id=str(execution_id)) or event
            await asyncio.wait_for(
                publish_event_bus_once(str(execution_id), normalized),
                timeout=TRIGGER_EVENT_PUBLISH_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[Trigger] Publish timeout (execution=%s, event=%s)",
                execution_id,
                (event or {}).get("event") if isinstance(event, dict) else None,
            )
        except Exception as exc:
            logger.warning(
                "[Trigger] Failed to publish execution event (execution=%s, event=%s): %s",
                execution_id,
                (event or {}).get("event") if isinstance(event, dict) else None,
                exc,
            )

    async def _publish_trigger_execution_terminal_event(
        self,
        *,
        execution_id: UUID,
        trigger_status: str,
        interrupted_reason: str | None,
    ) -> None:
        normalized_status = str(trigger_status or "").strip().lower()
        if normalized_status == "completed":
            await self._publish_trigger_execution_event(
                execution_id=execution_id,
                event={
                    "event": EventType.EXECUTION_COMPLETE.value,
                    "data": {
                        "execution_id": str(execution_id),
                        "status": "completed",
                    },
                },
            )
            return

        if normalized_status in {"hitl", "cancelled"}:
            await self._publish_trigger_execution_event(
                execution_id=execution_id,
                event={
                    "event": EventType.PIPELINE_INTERRUPTED.value,
                    "data": {
                        "execution_id": str(execution_id),
                        "reason": interrupted_reason or ("cancelled" if normalized_status == "cancelled" else "hitl"),
                        "interrupted": True,
                        "resumable": normalized_status == "hitl",
                    },
                },
            )
            return

        await self._publish_trigger_execution_event(
            execution_id=execution_id,
            event={
                "event": EventType.EXECUTION_ERROR.value,
                "data": {
                    "execution_id": str(execution_id),
                    "status": "error",
                    "reason": interrupted_reason or "error",
                },
            },
        )

    @staticmethod
    def _derive_delivery_status(*, trigger_status: str, persistence_saved: bool) -> str:
        normalized = str(trigger_status or "").strip().lower()
        if normalized in {"queued", "streaming", "hitl"}:
            return "pending"
        if normalized == "cancelled":
            return "cancelled"
        return "persisted" if persistence_saved else "failed"

    async def _publish_trigger_exhausted_state_event(
        self,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
    ) -> None:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        payload = self._build_trigger_invocation_state_payload(ai_instance_id=ai_instance_id, trigger=trigger)
        payload["is_exhausted"] = True
        event = {"event": EventType.TRIGGER_EXHAUSTED.value, "data": payload}

        try:
            channel = get_state_event_channel()
            await channel.publish_scoped(
                user_id=str(user_id),
                owner_profile_id=str(ai_instance_id),
                event=event,
            )
            await channel.publish(str(user_id), event)
        except Exception as exc:
            logger.debug("[Trigger] Failed to publish trigger exhaustion state event: %s", exc)

    @staticmethod
    def _build_trigger_invocation_state_payload(
        *,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
    ) -> dict[str, Any]:
        remaining_invocations = trigger.remaining_invocations
        is_exhausted = remaining_invocations is not None and remaining_invocations <= 0
        return {
            "target": "triggers",
            "ai_instance_id": str(ai_instance_id),
            "owner_profile_id": str(ai_instance_id),
            "owner_id": str(ai_instance_id),
            "trigger_id": trigger.trigger_id,
            "trigger_type": trigger.type,
            "enabled": trigger.enabled,
            "max_invocations": trigger.max_invocations,
            "remaining_invocations": remaining_invocations,
            "is_exhausted": is_exhausted,
            "runtime_source": "trigger_invocation_limit",
            "timestamp": datetime.now(UTC).isoformat(),
        }

    async def _publish_trigger_invocation_state_event(
        self,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        trigger: TriggerDefinition,
    ) -> None:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        payload = self._build_trigger_invocation_state_payload(ai_instance_id=ai_instance_id, trigger=trigger)
        event = {"event": EventType.STATE_UPDATE.value, "data": payload}

        try:
            channel = get_state_event_channel()
            await channel.publish_scoped(
                user_id=str(user_id),
                owner_profile_id=str(ai_instance_id),
                event=event,
            )
            await channel.publish(str(user_id), event)
        except Exception as exc:
            logger.debug("[Trigger] Failed to publish trigger invocation state event: %s", exc)

    async def _publish_trigger_session_event(
        self,
        *,
        db,
        user_id: UUID,
        ai_instance_id: UUID,
        ai_name: str | None,
        profile_image_url: str | None,
        session_id: UUID,
        execution_id: UUID | None,
        trigger_id: str,
        trigger_type: str | None,
        trigger_status: str,
        delivery_status: str,
        notify: bool,
    ) -> None:
        try:
            from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session
            from kait_os_main.services.events.state_event_channel import get_state_event_channel

            session_meta = await crud_chat_session.get_session(db, session_id)
            session_stats = await crud_chat_memory.get_session_summary(db, session_id)
            owner_profile_text = str(ai_instance_id).strip()

            payload: dict[str, Any] = {
                "session_id": str(session_id),
                "ai_instance_id": str(ai_instance_id),
                "owner_profile_id": owner_profile_text,
                "owner_id": owner_profile_text,
                "ai_name": ai_name,
                "profile_image_url": sanitize_profile_image_url_output(profile_image_url),
                "trigger_id": trigger_id,
                "trigger_type": str(trigger_type or "api"),
                "trigger_status": trigger_status,
                # trigger_status(=execution status)와 delivery_status를 분리해 전달한다.
                "execution_status": trigger_status,
                "delivery_status": delivery_status,
                "source": "trigger",
                "notify": notify,
            }
            if execution_id:
                payload["execution_id"] = str(execution_id)
                payload["ticket_id"] = str(execution_id)
                payload["events_url"] = build_trigger_execution_events_url(execution_id)
                payload["status_url"] = build_trigger_execution_status_url(execution_id)
            if session_meta:
                payload["name"] = getattr(session_meta, "name", None)
            if session_stats:
                payload["message_count"] = getattr(session_stats, "message_count", 0)

            event = {"event": EventType.SESSION_UPDATED.value, "data": payload}
            channel = get_state_event_channel()
            await channel.publish_scoped(
                user_id=str(user_id),
                owner_profile_id=owner_profile_text,
                event=event,
            )
            await channel.publish(str(user_id), event)
            from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

            await get_messenger_handler().relay_session_update_to_connected_channels(
                db=db,
                owner_user_id=user_id,
                payload=payload,
            )
        except Exception as exc:
            logger.debug("[Trigger] Failed to publish session_updated state event: %s", exc)

    def _extract_payload_components(
        self, payload: dict[str, object] | None
    ) -> tuple[object, list | None, str, UUID | None, UUID | None]:
        if not payload:
            return "", None, "text", None, None

        cloned = dict(payload)
        attachments = cloned.pop("attachments", None)
        raw_input_type = cloned.pop("input_type", None)
        cloned.pop(TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY, None)

        session_raw = cloned.pop("session_id", None)
        if session_raw is None:
            session_raw = cloned.pop("chat_session_id", None)
        session_id = coerce_uuid(session_raw)
        if session_raw is not None and session_id is None:
            logger.warning("Invalid session_id value: %s", session_raw)

        world_session_raw = cloned.pop("world_session_id", None)
        world_session_id = coerce_uuid(world_session_raw)
        if world_session_raw is not None and world_session_id is None:
            logger.warning("Invalid world_session_id value: %s", world_session_raw)
            raise WorldSessionBindingError("invalid_identity")

        user_input = cloned.pop("user_input", None)
        if user_input is None:
            user_input = cloned.pop("input", None)
        if user_input is None:
            user_input = cloned

        if not user_input:
            user_input = ""

        normalized_attachments: list | None = None
        if attachments is not None:
            raw_attachments = attachments if isinstance(attachments, list) else [attachments]
            normalized_attachments = normalize_request_attachments(raw_attachments)

        input_type = self._resolve_input_type(raw_input_type, user_input, normalized_attachments)

        return user_input, normalized_attachments, input_type, world_session_id, session_id

    @staticmethod
    def _coerce_input_type(raw_input_type: object | None) -> tuple[str | None, bool]:
        if raw_input_type is None:
            return None, False

        raw_value = str(raw_input_type).strip()
        if not raw_value:
            return None, False

        lowered = raw_value.lower()
        alias = TRIGGER_INPUT_TYPE_ALIASES.get(lowered)
        if alias:
            return alias, True

        if can_handle_input_type(raw_value):
            return raw_value, True
        if lowered != raw_value and can_handle_input_type(lowered):
            return lowered, True

        return raw_value, False

    def _resolve_input_type(self, raw_input_type: object | None, user_input: object, attachments: list | None) -> str:
        explicit_input_type, is_registered = self._coerce_input_type(raw_input_type)
        if explicit_input_type is not None:
            if not is_registered:
                logger.warning(
                    "Unknown trigger input_type '%s'; using as custom routing key",
                    explicit_input_type,
                )
            return explicit_input_type

        try:
            detected = detect_input_type(user_input, attachments)
        except Exception:
            logger.exception("Failed to auto-detect trigger input_type. Falling back to 'text'.")
            detected = "text"

        if detected and can_handle_input_type(detected):
            return detected

        # Detect fallback may return unknown when registry is partially loaded.
        if attachments:
            return "multimodal" if can_handle_input_type("multimodal") else "text"
        return "text"
