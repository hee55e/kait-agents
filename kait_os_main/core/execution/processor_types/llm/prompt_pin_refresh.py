"""One execution's prompt projection. Never a receipt or a second compaction owner."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, replace
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from kait_os_main.core.common.history_compaction import (
    extract_session_compaction_snapshot_id,
    project_prompt_messages_for_model,
)
from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_summary_prompt import is_compaction_summary_payload
from kait_os_main.core.context import session_prompt_pins as pins
from kait_os_main.core.context.message_timestamps import MESSAGE_TIMESTAMP_POLICY, TIMESTAMPED_MODEL_HISTORY
from kait_os_main.core.sessions.personal.prompt_pins import PinConflictError
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context_keys import PIPELINE_STATE_RUN_CACHE
from kait_os_main.schemas.message import Message


def active_summary(messages):
    # Same last-completed rule as history_compaction. Never trust a textual
    # delimiter, an index signature, or serialized user metadata alone.
    for item in reversed(messages):
        if item.role != "user" or not has_runtime_owned_session_compaction_summary_provenance(item):
            continue
        snapshot = extract_session_compaction_snapshot_id(item.metadata)
        if snapshot and is_compaction_summary_payload(metadata=item.metadata, content=item.content):
            return snapshot, item
    return None, None


async def _skill_updates(db, processor, state):
    from kait_os_main.core.skills.contracts import ProcessorSkillProfile
    from kait_os_main.core.skills.request_snapshot import build_request_skill_filter_params, merge_user_skill_manifests
    from kait_os_main.tools.allowed_tools import is_tool_name_allowed, resolve_processor_hard_bound_tool_names

    profile = ProcessorSkillProfile.from_processor_config(processor.config)
    from kait_os_main.core.skills.search_mode import resolve_skill_context_mode

    if (resolve_skill_context_mode(profile=profile, processor=processor) != 'catalog'
            or not is_tool_name_allowed("invoke_skill", resolve_processor_hard_bound_tool_names(processor))):
        if "skill_manifest_snapshot" not in state:
            return {}
        return {"skill_manifest_snapshot": {}, "skill_manifest_conflicts": [], "skill_manifest_snapshot_fingerprint": ""}
    await merge_user_skill_manifests(
        db=db, user_id=processor.user_id, request_metadata=state.get("request_metadata"),
        allowed_skill_names=profile.allowed_skills or None,
    )
    return build_request_skill_filter_params()


def _projection_processor(fresh, active, builder):
    # Persisted perception order/settings are live. Do not switch the already
    # constructed provider, tool exposure policy, worker, model or credential.
    from kait_os_main.tools.allowed_tools import resolve_processor_hard_bound_tool_names

    bound = resolve_processor_hard_bound_tool_names(active)
    allowed = set(resolve_processor_hard_bound_tool_names(fresh))
    if any(tool not in allowed for tool in bound):
        raise PinConflictError("tool_revoked_during_prompt_refresh")
    fresh.allowed_tools = list(bound)
    config = dict(active.config or {})
    keys = {"context_size_policy", "token_budget", "surface_catalog", "skills", "user_prompt_filter"}
    for name, spec in builder.available_filters.items():
        keys.add(spec.get("processor_config_key") or f"{name}_filter")
    for key in keys:
        if key in fresh.config:
            config[key] = fresh.config[key]
        else:
            config.pop(key, None)
    fresh.config = config
    return fresh


@dataclass
class PromptPinRefresh:
    delivery: pins.PinDelivery
    carrier: object
    pipeline_state: dict
    multimodal_enabled: bool
    trace: dict | None

    @classmethod
    def from_context(cls, context, multimodal_enabled, trace):
        payload = context.get("context")
        if isinstance(payload, dict):
            payload = payload.get("context")
        delivery = getattr(payload, "_pin_delivery", None)
        if not isinstance(delivery, pins.PinDelivery):
            return None
        return cls(delivery, payload._pin_carrier, context["pipeline_state"], multimodal_enabled, trace)

    async def apply(self, owner, processor, messages, session_id, cache=None):
        snapshot, summary = active_summary(messages)
        prior = self.delivery
        if not snapshot or snapshot == prior.snapshot:
            return False
        if (str(session_id), str(processor.processor_id), processor.user_id) != (
            str(prior.session_id), prior.pid, prior.user_id,
        ) or not messages or messages[0].role != "system":
            raise PinConflictError("pin_delivery_scope_mismatch")
        from kait_os_main.core.context.provider import require_context_builder_instance
        from kait_os_main.core.execution.processor_types.llm.execution_pipeline import LLMExecutionPipelineService

        # No DB/session captured in the wrapper. Use a new transaction even on
        # the borrowed-session path; never commit or roll back the caller.
        async with LLMExecutionPipelineService._processor_db_phase(owner, "processor.prompt_pin_refresh") as source:
            if not isinstance(source, AsyncSession) or source.bind is None:
                raise PinConflictError("pin_refresh_reader_unavailable")
            engine = source.bind.engine if isinstance(source.bind, AsyncConnection) else source.bind
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            row = await db.get(ChatMessage, uuid5(prior.session_id, f"kait.session_compaction_summary:{snapshot}"))
            boundary = pins.verified_boundary(row, prior)
            if not boundary or boundary[1] != snapshot or boundary[0] <= prior.order:
                return False
            if row.content != summary.content:
                raise PinConflictError("pin_delivery_summary_mismatch")
            session = await db.get(ChatSession, prior.session_id)
            fresh = await db.get(ProcessorUnit, UUID(prior.pid))
            if (not session or (session.user_id, session.ai_instance_id) != (prior.user_id, prior.ai_instance_id)
                    or not fresh or fresh.user_id != prior.user_id):
                raise PinConflictError("pin_delivery_owner_changed")
            db.expunge(fresh)
            builder = require_context_builder_instance()
            local = _projection_processor(fresh, processor, builder)
            target = replace(prior, order=boundary[0], snapshot=snapshot)
            state = {**self.pipeline_state, PIPELINE_STATE_RUN_CACHE: {}}
            # Isolate the metadata loader's ContextVars until successful assembly.
            skills = await asyncio.create_task(_skill_updates(db, local, state))
            state.update(skills)
            await db.rollback()
            projected = project_prompt_messages_for_model(messages)
            current = next((m for m in projected if getattr(m, "_pin_input", None) == prior), None)
            # A covered question must not be repeated. Let the builder compute
            # only the user-role suffix, without parsing attachments a second time.
            carrier = self.carrier if current is not None else self.carrier.model_copy(update={"content": []})
            response = await builder.build_context(
                db, processor=local, pipeline_state=state, session_id=prior.session_id,
                user_id=prior.user_id, ai_instance_id=prior.ai_instance_id,
                release_read_phase_before_filter_fanout=True,
                joined_boundary=pins.JoinedBoundary(target, carrier),
            )
        if not isinstance(response.user_prompt, list) or len(response.user_prompt) < 2:
            raise PinConflictError("pin_refresh_missing_carrier")
        system = response.system_prompt or response.final_text_prompt or local.config.get("system_prompt") or ""
        if (messages[0].metadata or {}).get(TIMESTAMPED_MODEL_HISTORY) is True:
            system = "\n\n".join(filter(None, (system, MESSAGE_TIMESTAMP_POLICY)))
        if current is None:
            # The two generated delimiters enclose our empty input. Keep the
            # runtime suffix off the canonical summary, even during re-compaction.
            summary._pin_suffix = response.user_prompt[2:]
        else:
            from .execution import LLMExecutionFlowMixin

            refreshed = Message.user([*(response.pre_input_context or []), *response.user_prompt])
            LLMExecutionFlowMixin._apply_multimodal_policy([refreshed], self.multimodal_enabled)
            current.content = refreshed.content
            current._pin_input = target
        messages[0].content = Message.system(system).content
        if skills:
            from kait_os_main.tools.tool_context import update_tool_execution_context

            self.pipeline_state.update(skills)
            update_tool_execution_context(copy.deepcopy(skills))
        if isinstance(cache, dict):
            cache.clear()
        if isinstance(self.trace, dict) and isinstance(response.context_token_trace, dict):
            self.trace.clear()
            self.trace.update(response.context_token_trace)
        self.delivery = target
        return True
