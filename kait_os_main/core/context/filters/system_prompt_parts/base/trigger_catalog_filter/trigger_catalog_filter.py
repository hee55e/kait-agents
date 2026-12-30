from __future__ import annotations

import logging
from html import escape
from typing import Any

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.cognitive_architecture import TriggerDefinition, is_trigger_exhausted, parse_trigger_definitions
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


class TriggerCatalogFilter(BaseContextFilter):
    """Read-only configured trigger catalog disclosure filter.

    SSOT boundary:
    - Reads persisted trigger definitions from AIInstance.cognitive_pipeline.
    - Normalizes through schemas.cognitive_architecture.parse_trigger_definitions().
    - Does not inspect or mutate scheduler/event-bus/webhook runtime projections.
    - Does not register, dispatch, enable, disable, or edit triggers.
    """

    filter_type = "trigger_catalog"

    def __init__(self, db_connection: Any | None = None) -> None:
        super().__init__(db_connection)

    async def apply(
        self,
        db_session: Any | None = None,
        ai_instance_id: Any | None = None,
        user_id: Any | None = None,
        pipeline_state: dict[str, Any] | None = None,
        **_: Any,
    ) -> list[ContextPart]:
        pipeline, source = await self._resolve_cognitive_pipeline(
            db_session=db_session,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            pipeline_state=pipeline_state or {},
        )
        if pipeline is None:
            return []

        triggers = parse_trigger_definitions(pipeline)
        content = format_trigger_catalog(triggers)
        counts = summarize_triggers(triggers)

        return [
            ContextPart(
                type="system_prompt",
                content=content,
                metadata={
                    "source_filter": "trigger_catalog_filter",
                    "trigger_count": counts["total"],
                    "active_count": counts["active"],
                    "disabled_count": counts["disabled"],
                    "exhausted_count": counts["exhausted"],
                    "trigger_catalog_source": source,
                    "runtime_projection_checked": False,
                    "side_effects": False,
                },
            )
        ]

    async def _resolve_cognitive_pipeline(
        self,
        *,
        db_session: Any | None,
        ai_instance_id: Any | None,
        user_id: Any | None,
        pipeline_state: dict[str, Any],
    ) -> tuple[Any | None, str]:
        # Request/runtime code may already provide a persisted AIInstance-like object.
        ai_instance = pipeline_state.get("ai_instance") if isinstance(pipeline_state, dict) else None
        pipeline = _pipeline_from_ai_instance(ai_instance)
        if pipeline is not None:
            return pipeline, "pipeline_state.ai_instance.cognitive_pipeline"

        # Runtime graph loading already carries the current AI pipeline in pipeline_state.
        # Hot-path context projection must consume that prepared state instead of
        # reloading AIInstance from DB.
        if isinstance(pipeline_state, dict) and isinstance(pipeline_state.get("pipeline_graph"), (dict, list)):
            return pipeline_state.get("pipeline_graph"), "pipeline_state.pipeline_graph"

        # Test/preflight callers can provide a normalized cognitive_pipeline snapshot directly.
        if isinstance(pipeline_state, dict) and isinstance(pipeline_state.get("cognitive_pipeline"), (dict, list)):
            return pipeline_state.get("cognitive_pipeline"), "pipeline_state.cognitive_pipeline"

        if db_session is None or ai_instance_id is None:
            return None, "unavailable"

        try:
            from kait_os_main.crud.ai.crud_cognitive_architecture import get_ai_instance

            resolved_ai = await get_ai_instance(db_session, ai_instance_id, user_id=user_id)
        except Exception as exc:  # pragma: no cover - defensive runtime guard
            logger.warning(
                "[TriggerCatalogFilter] Failed to load AIInstance %s for trigger catalog: %s",
                ai_instance_id,
                exc,
                exc_info=True,
            )
            return None, "db_lookup_failed"

        pipeline = _pipeline_from_ai_instance(resolved_ai)
        if pipeline is not None:
            return pipeline, "ai_instance.cognitive_pipeline"
        return None, "ai_instance_missing"


def _pipeline_from_ai_instance(ai_instance: Any | None) -> Any | None:
    if ai_instance is None:
        return None
    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    if isinstance(pipeline, (dict, list)):
        return pipeline
    return None


def summarize_triggers(triggers: list[TriggerDefinition]) -> dict[str, int]:
    disabled = 0
    exhausted = 0
    active = 0
    for trigger in triggers:
        trigger_disabled = not bool(getattr(trigger, "enabled", True))
        trigger_exhausted = is_trigger_exhausted(trigger)
        if trigger_disabled:
            disabled += 1
        if trigger_exhausted:
            exhausted += 1
        if not trigger_disabled and not trigger_exhausted:
            active += 1
    return {
        "total": len(triggers),
        "active": active,
        "disabled": disabled,
        "exhausted": exhausted,
    }


def format_trigger_catalog(triggers: list[TriggerDefinition]) -> str:
    counts = summarize_triggers(triggers)
    lines: list[str] = [
        "<trigger_catalog ssot=\"AIInstance.cognitive_pipeline.triggers\" runtime_projection_checked=\"false\">",
        (
            f"  <summary total=\"{counts['total']}\" active=\"{counts['active']}\" "
            f"disabled=\"{counts['disabled']}\" exhausted=\"{counts['exhausted']}\" />"
        ),
    ]

    for index, trigger in enumerate(triggers, start=1):
        lines.extend(_format_trigger(trigger, index=index))

    lines.extend(
        [
            "  <policy>",
            "    <rule>This catalog is read-only context derived from persisted trigger definitions.</rule>",
            "    <rule>Do not assume scheduler, event-bus, or webhook runtime registrations are current from this catalog alone.</rule>",
            "    <rule>Trigger execution or mutation must go through trigger runtime services or approved self-trigger tools.</rule>",
            "    <rule>Secret-like trigger configuration is intentionally redacted.</rule>",
            "  </policy>",
            "</trigger_catalog>",
        ]
    )
    return "\n".join(lines)


def _format_trigger(trigger: TriggerDefinition, *, index: int) -> list[str]:
    payload = trigger.model_dump()
    trigger_id = str(payload.get("trigger_id") or "").strip()
    trigger_type = str(payload.get("type") or "").strip()
    requested_type = str(payload.get("requested_type") or trigger_type).strip() or trigger_type
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    status = _trigger_status(trigger)
    role = _trigger_role(trigger_type, config)

    attrs = {
        "order": str(index),
        "id": trigger_id,
        "type": trigger_type,
        "requested_type": requested_type,
        "status": status,
    }
    lines = [f"  <trigger {_xml_attrs(attrs)}>", f"    <role>{escape(role)}</role>"]
    lines.extend(_format_type_specific_config(trigger_type, config))
    lines.append(_format_invocation_limit(trigger))
    lines.append("  </trigger>")
    return lines


def _trigger_status(trigger: TriggerDefinition) -> str:
    if not bool(getattr(trigger, "enabled", True)):
        return "disabled"
    if is_trigger_exhausted(trigger):
        return "exhausted"
    return "active"


def _trigger_role(trigger_type: str, config: dict[str, Any]) -> str:
    normalized_type = str(trigger_type or "").lower()
    if normalized_type == "schedule":
        schedule_kind = str(config.get("schedule_kind") or "cron").lower()
        return "periodic_interval_dispatch" if schedule_kind == "interval" else "cron_based_dispatch"
    if normalized_type == "event_bus":
        return "event_topic_subscriber"
    if normalized_type == "webhook":
        return "external_http_webhook_entrypoint"
    return "manual_or_api_dispatch"


def _format_type_specific_config(trigger_type: str, config: dict[str, Any]) -> list[str]:
    normalized_type = str(trigger_type or "").lower()
    if normalized_type == "schedule":
        schedule_kind = str(config.get("schedule_kind") or "cron").lower()
        attrs: dict[str, str] = {"kind": schedule_kind}
        if schedule_kind == "interval":
            attrs["interval_seconds"] = _safe_scalar(config.get("interval_seconds"), "")
        else:
            attrs["cron"] = _safe_scalar(config.get("cron"), "")
        if config.get("timezone"):
            attrs["timezone"] = _safe_scalar(config.get("timezone"), "")
        return [f"    <schedule {_xml_attrs(attrs)} />"]

    if normalized_type == "event_bus":
        return [f"    <event_bus topic=\"{escape(_safe_scalar(config.get('topic'), ''))}\" />"]

    if normalized_type == "webhook":
        attrs = {
            "secret_configured": "true" if bool(config.get("secret")) else "false",
            "signature_header": _safe_scalar(config.get("signature_header"), "X-Webhook-Signature"),
            "signature_algorithm": _safe_scalar(config.get("signature_algorithm"), "sha256"),
        }
        return [f"    <webhook {_xml_attrs(attrs)} />"]

    attrs = {}
    if config.get("start_node_id"):
        attrs["start_node_id"] = _safe_scalar(config.get("start_node_id"), "")
    if config.get("session_binding") and isinstance(config.get("session_binding"), dict):
        binding = config.get("session_binding") or {}
        attrs["session_binding_mode"] = _safe_scalar(binding.get("mode"), "")
        if binding.get("reuse_policy"):
            attrs["reuse_policy"] = _safe_scalar(binding.get("reuse_policy"), "")
    if not attrs:
        return []
    return [f"    <api {_xml_attrs(attrs)} />"]


def _format_invocation_limit(trigger: TriggerDefinition) -> str:
    max_invocations = getattr(trigger, "max_invocations", None)
    remaining_invocations = getattr(trigger, "remaining_invocations", None)
    max_value = "none" if max_invocations is None else str(max_invocations)
    remaining_value = "none" if remaining_invocations is None else str(remaining_invocations)
    return f"    <invocation_limit max=\"{escape(max_value)}\" remaining=\"{escape(remaining_value)}\" />"


def _xml_attrs(attrs: dict[str, str]) -> str:
    return " ".join(f'{key}=\"{escape(str(value), quote=True)}\"' for key, value in attrs.items())


def _safe_scalar(value: Any, default: str) -> str:
    if value is None:
        return default
    if isinstance(value, (str, int, float, bool)):
        return str(value).strip()
    return default


__all__ = ["TriggerCatalogFilter", "format_trigger_catalog", "summarize_triggers"]
