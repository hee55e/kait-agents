"""Unified planning tool entrypoint."""

from __future__ import annotations

import inspect
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema.validators import validator_for

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload
from kait_os_main.core.llm_direct.utils.contracts.tool_schema import extract_flat_action_contract
from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest

from .common import _to_text, _structured_planning_error, _with_action_metadata
from .decision_ops import decision as decision
from .dispatcher import dispatch_plan_action
from .goal_ops import (
    GOAL_CONTROL_ACTIONS,
    GOAL_STATUS_VALUES,
    _public_goal_body,
    apply_goal_action,
    normalize_goal_control_action,
    normalize_goal_status,
)
from .plan_contract import (
    PLAN_INTERNAL_PASSTHROUGH_FIELDS,
    PLAN_VISIBLE_ACTIONS,
    build_plan_action_hint,
    normalize_plan_action,
)
from .plan_ops import batch_update_plan, get_plan, set_plan, update_plan_step
from .todo_ops import add_todo_item, clear_plan, toggle_todo_item

__all__ = [
    "plan",
]

_PLAN_CHAIN_INTERNAL_FIELDS = frozenset({"_chained_goal"})


def _dispatch_supports_selector(dispatch_fn: Any) -> bool:
    parameters = inspect.signature(dispatch_fn).parameters
    return "selector" in parameters or any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )


def _resolve_dispatch_fn(resolved_selector: str | None):
    if not resolved_selector:
        return dispatch_plan_action

    from . import dispatcher as planning_dispatcher

    dispatch_fn = planning_dispatcher.dispatch_plan_action
    if not _dispatch_supports_selector(dispatch_fn):
        # The checked-in dispatcher supports selector. If a live process lacks it,
        # that is a deploy/reload boundary, not a reason to reload planning modules
        # and risk splitting the module-level PlanningScope SSOT mid-call.
        return dispatch_plan_action
    return dispatch_fn


def _branch_action_value(action_schema: Any) -> str | None:
    if not isinstance(action_schema, dict):
        return None
    const = action_schema.get("const")
    if isinstance(const, str) and const:
        return const
    enum = action_schema.get("enum")
    if isinstance(enum, list) and len(enum) == 1 and isinstance(enum[0], str) and enum[0]:
        return enum[0]
    return None


@lru_cache(maxsize=1)
def _load_plan_schema_contract() -> dict[str, Any]:
    manifest_path = find_utcp_tool_manifest("plan")
    if manifest_path is None:
        raise RuntimeError("plan manifest not found")

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    inputs = manifest.get("inputs") or {}
    action_specs: dict[str, dict[str, Any]] = {}
    all_public_fields: set[str] = set(str(key) for key in (inputs.get("properties") or {}).keys() if str(key))

    action_contract = extract_flat_action_contract(manifest) or extract_flat_action_contract(inputs)
    if isinstance(action_contract, dict):
        discriminator = str(action_contract.get("discriminator") or "action")
        actions = action_contract.get("actions") or {}
        if isinstance(actions, dict):
            for action, raw_spec in actions.items():
                if not isinstance(action, str) or not action:
                    continue
                action_spec = raw_spec if isinstance(raw_spec, dict) else {}
                fields = action_spec.get("fields") or []
                if not isinstance(fields, list):
                    fields = []
                public_fields = {discriminator}
                public_fields.update(str(field) for field in fields if isinstance(field, str) and field)
                all_public_fields.update(public_fields)
                required_fields = tuple(
                    str(field)
                    for field in (action_spec.get("required") or [])
                    if str(field) and str(field) != discriminator
                )
                properties = inputs.get("properties") or {}
                branch_properties = {
                    field: properties[field]
                    for field in public_fields
                    if field in properties and isinstance(properties[field], dict)
                }
                branch_properties[discriminator] = {"const": action}
                action_specs[action] = {
                    "public_fields": frozenset(public_fields),
                    "required_fields": required_fields,
                    "schema": {
                        "type": "object",
                        "properties": branch_properties,
                        "required": [discriminator, *required_fields],
                        "additionalProperties": False,
                    },
                }

    if not action_specs:
        for branch in inputs.get("oneOf") or []:
            props = branch.get("properties") or {}
            action = _branch_action_value(props.get("action"))
            if not isinstance(action, str) or not action:
                continue
            all_public_fields.update(str(key) for key in props.keys() if str(key))
            required_fields = tuple(
                str(field)
                for field in (branch.get("required") or [])
                if str(field) and str(field) != "action"
            )
            action_specs[action] = {
                "public_fields": frozenset(str(key) for key in props.keys() if str(key)),
                "required_fields": required_fields,
                "schema": {
                    "type": "object",
                    "properties": {
                        **{key: value for key, value in props.items() if key != "action" and isinstance(value, dict)},
                        "action": {"const": action},
                    },
                    "required": ["action", *required_fields],
                    "additionalProperties": False,
                },
            }

    for action_spec in action_specs.values():
        schema = action_spec.get("schema")
        if not isinstance(schema, dict):
            continue
        validator_class = validator_for(schema)
        validator_class.check_schema(schema)
        action_spec["validator"] = validator_class(schema)

    return {"action_specs": action_specs, "all_public_fields": frozenset(all_public_fields)}


@lru_cache(maxsize=1)
def _load_goal_schema_contract() -> dict[str, Any]:
    manifest_path = find_utcp_tool_manifest("goal")
    if manifest_path is None:
        raise RuntimeError("goal manifest not found")

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    inputs = manifest.get("inputs") or {}
    properties = inputs.get("properties") or {}
    action_contract = extract_flat_action_contract(manifest) or extract_flat_action_contract(inputs)
    action_specs: dict[str, dict[str, Any]] = {}
    if isinstance(action_contract, dict):
        discriminator = str(action_contract.get("discriminator") or "action")
        actions = action_contract.get("actions") or {}
        if isinstance(actions, dict):
            for action, raw_spec in actions.items():
                if not isinstance(action, str) or not action:
                    continue
                action_spec = raw_spec if isinstance(raw_spec, dict) else {}
                fields = [field for field in (action_spec.get("fields") or []) if isinstance(field, str) and field]
                public_fields = frozenset({discriminator, *fields})
                required_fields = tuple(
                    str(field)
                    for field in (action_spec.get("required") or [])
                    if str(field) and str(field) != discriminator
                )
                branch_properties = {
                    field: properties[field]
                    for field in public_fields
                    if field in properties and isinstance(properties[field], dict)
                }
                branch_properties[discriminator] = {"const": action}
                action_specs[action] = {
                    "public_fields": public_fields,
                    "required_fields": required_fields,
                    "schema": {
                        "type": "object",
                        "properties": branch_properties,
                        "required": [discriminator, *required_fields],
                        "additionalProperties": False,
                    },
                }

    for action_spec in action_specs.values():
        schema = action_spec.get("schema")
        if not isinstance(schema, dict):
            continue
        validator_class = validator_for(schema)
        validator_class.check_schema(schema)
        action_spec["validator"] = validator_class(schema)

    return {"action_specs": action_specs, "properties": properties}


@lru_cache(maxsize=1)
def _plan_param_defaults() -> dict[str, Any]:
    return {
        name: parameter.default
        for name, parameter in inspect.signature(plan).parameters.items()
    }


def _has_public_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


_PLAN_PROJECTION_DEFAULT_NOISE = {
    # Flat callable projections can inject these defaults even when the selected
    # action branch does not own the field. They are absence/noise, not intent.
    "auto_next": True,
    "done": False,
    "priority": "medium",
    "status": "pending",
    "step_index": 0,
    "todo_index": 0,
}

_GOAL_PAYLOAD_FIELD_MAP = {
    "action": "goal_action",
    "goal_action": "goal_action",
    "objective": "objective",
    "id": "goal_id",
    "status": "goal_status",
    "token_budget": "token_budget",
    "notes": "notes",
}
_GOAL_PAYLOAD_EXTRA_FIELDS = frozenset({"refs", "acceptance", "closure", "blocker", "limit", "abandonment"})
_GOAL_INTERNAL_FIELDS = frozenset({"tokens_used", "time_used_seconds", "goal_metadata"})

_GOAL_RUNTIME_KWARG_FIELDS = frozenset(
    {
        *_GOAL_INTERNAL_FIELDS,
        "if_version",
        "scope",
        "session_id",
        "ai_instance_id",
        "execution_id",
        "selector",
        "scope_variant",
    }
)
_GOAL_LEGACY_COMPAT_FIELDS = frozenset(_GOAL_PAYLOAD_FIELD_MAP.values()) | _GOAL_INTERNAL_FIELDS
_COMPLETION_LEGACY_COMPAT_FIELDS = frozenset({"status", "auto_next"})
_GOAL_CROSS_ACTION_FIELDS = frozenset(
    {
        "goal",
        "goal_action",
        "objective",
        "goal_id",
        "goal_status",
        "token_budget",
        "tokens_used",
        "time_used_seconds",
        "goal_metadata",
    }
)
_ACTION_PAYLOAD_FIELD_MAPS = {
    "set": {
        "plan": {
            "title": "title",
            "steps": "steps",
            "todos": "todos",
        },
    },
    "append": {
        "plan": {
            "title": "title",
            "steps": "steps",
            "todos": "todos",
        },
    },
    "update": {
        "step": {
            "id": "step_id",
            "step_id": "step_id",
            "index": "step_index",
            "step_index": "step_index",
            "text": "text",
            "status": "status",
            "notes": "notes",
            "refs": "refs",
        },
        "todo": {
            "id": "todo_id",
            "todo_id": "todo_id",
            "index": "todo_index",
            "todo_index": "todo_index",
            "text": "text",
            "done": "done",
            "priority": "priority",
            "due_date": "due_date",
            "notes": "notes",
        },
        "batch": {
            "step_updates": "step_updates",
            "todo_updates": "todo_updates",
        },
    },
    "progress": {
        "completion": {
            "mode": "mode",
            "id": "step_id",
            "step_id": "step_id",
            "index": "step_index",
            "step_index": "step_index",
            "notes": "notes",
        },
    },
}
_MODEL_PAYLOAD_FIELDS = frozenset({"plan", "step", "completion", "batch", "todo"})
_OUTPUT_PAYLOAD_FIELD_MAP = {
    "view": "view",
}
_MUTATION_ALIAS_ACTIONS = frozenset({"patch", "edit", "modify", "update"})
_STEP_UPDATE_TARGET_KEYS = frozenset({"step_id", "step_index"})
_TODO_UPDATE_TARGET_KEYS = frozenset({"todo_id", "todo_index"})


def _is_projection_default_noise(key: str, value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, tuple, dict, set)) and not value:
        return True
    if key not in _PLAN_PROJECTION_DEFAULT_NOISE:
        return False

    # ``auto_next`` has been removed from the public complete_step contract.
    # Keep the default True as absence/noise from flat projections, but preserve
    # explicit False so complete_step can reject it with the replacement action.
    if key == "auto_next" and isinstance(value, bool) and value is True:
        return True

    default_value = _PLAN_PROJECTION_DEFAULT_NOISE[key]
    if isinstance(default_value, str):
        return isinstance(value, str) and value.strip().lower() == default_value
    return value == default_value


def _has_meaningful_unexpected_value(key: str, value: Any) -> bool:
    if _is_projection_default_noise(key, value):
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _infer_actionless_plan_action(
    *,
    steps: Any,
    todos: Any,
    step_id: Any = None,
    step_index: Any = None,
    text: Any = None,
    status: Any = None,
    notes: Any = None,
    refs: Any = None,
    step_updates: Any = None,
    todo_updates: Any = None,
    todo_id: Any = None,
    todo_index: Any = None,
    done: Any = None,
    priority: Any = None,
    due_date: Any = None,
    goal: Any = None,
    kwargs: dict[str, Any],
) -> str:
    """Infer the canonical first-call action for requests that omit action.

    Actionless steps/todos is the natural "define a plan" shape emitted by
    model-facing schema projections when the set/append branch discriminator is
    unavailable. Treat that clear payload as set; keep append explicit because
    append preserves existing plan state and is therefore not safe to guess.
    """
    plan_payload = kwargs.get("plan")
    has_plan_content = False
    if isinstance(plan_payload, dict):
        has_plan_content = any(
            _has_public_value(plan_payload.get(field)) for field in ("steps", "todos")
        )

    if any(_has_public_value(value) for value in (steps, todos)) or has_plan_content:
        return "set"

    step_id = step_id if _has_public_value(step_id) else kwargs.get("step_id")
    step_index = step_index if _has_public_value(step_index) else kwargs.get("step_index")
    text = text if _has_public_value(text) else kwargs.get("text")
    status = status if _has_public_value(status) else kwargs.get("status")
    notes = notes if _has_public_value(notes) else kwargs.get("notes")
    refs = refs if _has_public_value(refs) else kwargs.get("refs")
    step_updates = step_updates if _has_public_value(step_updates) else kwargs.get("step_updates")
    todo_updates = todo_updates if _has_public_value(todo_updates) else kwargs.get("todo_updates")
    todo_id = todo_id if _has_public_value(todo_id) else kwargs.get("todo_id")
    todo_index = todo_index if _has_public_value(todo_index) else kwargs.get("todo_index")
    done = done if _has_public_value(done) else kwargs.get("done")
    priority = priority if _has_public_value(priority) else kwargs.get("priority")
    due_date = due_date if _has_public_value(due_date) else kwargs.get("due_date")
    goal = goal if isinstance(goal, dict) else kwargs.get("goal")

    has_step_target = any(_has_public_value(value) for value in (step_id, step_index))
    # Use meaningful-value semantics for mutation fields so flat schema defaults
    # such as step_index=0/status="pending" do not accidentally become a write.
    has_step_mutation = any(
        _has_meaningful_unexpected_value(field, value)
        for field, value in (("text", text), ("status", status), ("notes", notes), ("refs", refs))
    )
    if has_step_target and has_step_mutation:
        return "update"

    if _has_public_value(step_updates) or _has_public_value(todo_updates):
        return "update"

    has_todo_target = any(_has_public_value(value) for value in (todo_id, todo_index))
    if has_todo_target:
        # Target-only todo updates are no longer a public toggle shortcut. Infer
        # the canonical update owner so validation can require an explicit patch.
        return "update"

    return "get"


def _collect_plan_call_params(
    *,
    action: str,
    scope: str,
    session_id: str | None,
    ai_instance_id: str | None,
    execution_id: str | None,
    selector: str | None,
    title: str | None,
    steps: list[Any] | str | None,
    current_step_index: int | None,
    target: dict[str, Any] | None,
    step_id: str | None,
    step_index: int | None,
    status: str | None,
    text: str | None,
    notes: str | None,
    refs: list[str] | str | None,
    mode: str | None,
    step_metadata: dict[str, Any] | None,
    step_updates: list[Any] | None,
    todo_updates: list[Any] | None,
    todos: list[Any] | None,
    todo_id: str | None,
    todo_index: int | None,
    done: bool | None,
    priority: str | None,
    due_date: str | None,
    metadata: dict[str, Any] | None,
    metadata_mode: str | None,
    output: dict[str, Any] | None,
    goal: dict[str, Any] | None,
    goal_action: str | None,
    objective: str | None,
    goal_id: str | None,
    goal_status: str | None,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | int | str | None,
    goal_metadata: dict[str, Any] | None,
    auto_next: bool,
    return_plan: bool | None,
    view: str | None,
    allow_index: bool,
    if_version: int | None,
    _context: dict[str, Any] | None,
    kwargs: dict[str, Any],
) -> dict[str, Any]:
    defaults = _plan_param_defaults()
    named_values = {
        "action": action,
        "scope": scope,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "execution_id": execution_id,
        "selector": selector,
        "title": title,
        "steps": steps,
        "current_step_index": current_step_index,
        "target": target,
        "step_id": step_id,
        "step_index": step_index,
        "status": status,
        "text": text,
        "notes": notes,
        "refs": refs,
        "mode": mode,
        "step_metadata": step_metadata,
        "step_updates": step_updates,
        "todo_updates": todo_updates,
        "todos": todos,
        "todo_id": todo_id,
        "todo_index": todo_index,
        "done": done,
        "priority": priority,
        "due_date": due_date,
        "metadata": metadata,
        "metadata_mode": metadata_mode,
        "output": output,
        "goal": goal,
        "goal_action": goal_action,
        "objective": objective,
        "goal_id": goal_id,
        "goal_status": goal_status,
        "token_budget": token_budget,
        "tokens_used": tokens_used,
        "time_used_seconds": time_used_seconds,
        "goal_metadata": goal_metadata,
        "auto_next": auto_next,
        "return_plan": return_plan,
        "view": view,
        "allow_index": allow_index,
        "if_version": if_version,
        "_context": _context,
    }

    provided: dict[str, Any] = {"action": action}
    for name, value in named_values.items():
        if name == "action":
            continue
        default = defaults.get(name, inspect._empty)
        if name in PLAN_INTERNAL_PASSTHROUGH_FIELDS:
            if default is inspect._empty or value != default:
                provided[name] = value
            continue
        if default is inspect._empty:
            if value is not None:
                provided[name] = value
            continue
        if value != default:
            provided[name] = value

    for key, value in kwargs.items():
        provided[key] = value
    return provided


def _project_plan_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        return result
    if result.get("success") is False or result.get("ok") is False:
        projected = project_tool_result_public_payload(result)
        return projected if isinstance(projected, dict) else result
    projected = dict(result)
    projected.pop("plan_status_projection", None)
    return projected


def _dispatch_accepts_argument(target_dispatch_fn: Any, field_name: str) -> bool:
    parameters = inspect.signature(target_dispatch_fn).parameters
    return field_name in parameters or any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )


def _append_unique_event(events: list[str], event: Any) -> None:
    event_text = str(event)
    if event_text and event_text not in events:
        events.append(event_text)


async def _chain_goal_after_dispatch_if_needed(
    result: dict[str, Any],
    *,
    requested_action: str | None,
    canonical_action: str | None,
    chained_goal: dict[str, Any] | None,
    scope: str,
    session_id: str | None,
    ai_instance_id: str | None,
    execution_id: str | None,
    selector: str | None,
    _context: dict[str, Any] | None,
) -> dict[str, Any]:
    if canonical_action not in {"set", "append"} or not isinstance(chained_goal, dict) or not result.get("ok"):
        return result

    goal_result = await apply_goal_action(
        goal_action=chained_goal.get("goal_action"),
        objective=chained_goal.get("objective"),
        goal_id=chained_goal.get("goal_id"),
        goal_status=chained_goal.get("goal_status"),
        token_budget=chained_goal.get("token_budget"),
        tokens_used=chained_goal.get("tokens_used"),
        time_used_seconds=chained_goal.get("time_used_seconds"),
        notes=chained_goal.get("notes"),
        goal_metadata=chained_goal.get("goal_metadata"),
        view="summary",
        if_version=None,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
        _context=_context,
    )

    event_name = "plan_replaced" if canonical_action == "set" else "plan_appended"
    change_mode = "all" if canonical_action == "set" else "append"
    result_events = result.get("events") if isinstance(result.get("events"), list) else []
    events = [str(event) for event in result_events]
    if not events:
        events.append(event_name)
    changed = dict(result.get("changed")) if isinstance(result.get("changed"), dict) else {
        "steps_updated": change_mode,
        "todos_updated": change_mode,
    }

    if not goal_result.get("ok"):
        failed = dict(goal_result)
        error = failed.get("error") if isinstance(failed.get("error"), dict) else None
        if error is not None:
            details = error.get("details") if isinstance(error.get("details"), dict) else {}
            details = dict(details)
            details["plan_mutation_applied"] = True
            details["failed_chained_action"] = "goal"
            error["details"] = details
            error.setdefault(
                "hint",
                "The plan content mutation was applied, but the embedded goal mutation failed. Inspect plan(action='get') and retry plan(action='goal', goal={...}) if needed.",
            )
        failed["plan_mutation_applied"] = True
        failed["action"] = requested_action or canonical_action or "plan"
        if canonical_action and canonical_action != failed["action"]:
            failed["canonical_action"] = canonical_action
        failed["events"] = events
        failed["changed"] = changed
        return failed

    merged = dict(result)
    for key in (
        "goal_action",
        "goal_status",
        "goal_id",
        "goal_included",
        "previous_goal_summary",
        "removed",
        "noop",
    ):
        if key in goal_result:
            merged[key] = goal_result[key]
    if isinstance(goal_result.get("events"), list):
        for event in goal_result["events"]:
            _append_unique_event(events, event)
    if isinstance(goal_result.get("changed"), dict):
        changed["goal"] = dict(goal_result["changed"])
    merged["events"] = events
    merged["changed"] = changed
    merged["message"] = "Applied plan content and active goal."
    return merged


def _build_validation_error(
    *,
    requested_action: str | None,
    canonical_action: str | None,
    return_plan: bool,
    code: str,
    message: str,
    detail: Any = None,
    hint: str | None = None,
) -> dict[str, Any]:
    payload = _structured_planning_error(
        "plan",
        code=code,
        message=message,
        detail=detail,
        retryable=False,
        error_type="validation_error",
        hint=hint,
    )
    return _with_action_metadata(
        payload,
        action=requested_action or canonical_action or "plan",
        canonical_action=canonical_action,
        return_plan=return_plan,
    )


def _action_compat_fields(action: str) -> frozenset[str]:
    if action == "goal":
        return _GOAL_LEGACY_COMPAT_FIELDS
    if action == "progress":
        return _COMPLETION_LEGACY_COMPAT_FIELDS
    return frozenset()


def _normalize_goal_payload_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if "goal" not in params:
        return None
    if action not in {"goal", "set", "append"}:
        return None

    goal_payload = params.get("goal")
    if not isinstance(goal_payload, dict):
        return _build_validation_error(
            requested_action=requested_action,
            canonical_action=action,
            return_plan=return_plan,
            code="plan_invalid_goal_payload",
            message=f"action={action} expects goal to be an object.",
            detail={"action": action, "field": "goal", "received_type": type(goal_payload).__name__},
            hint=build_plan_action_hint(action),
        )

    unexpected = sorted(str(key) for key in goal_payload.keys() if key not in _GOAL_PAYLOAD_FIELD_MAP and key not in _GOAL_PAYLOAD_EXTRA_FIELDS)
    if unexpected:
        return _build_validation_error(
            requested_action=requested_action,
            canonical_action=action,
            return_plan=return_plan,
            code="plan_invalid_goal_payload",
            message=f"action={action} received unsupported goal field(s): {', '.join(unexpected)}.",
            detail={
                "action": action,
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(set(_GOAL_PAYLOAD_FIELD_MAP.keys()) | set(_GOAL_PAYLOAD_EXTRA_FIELDS)),
            },
            hint=build_plan_action_hint(action),
        )

    chained_goal: dict[str, Any] = {}
    request_metadata: dict[str, Any] = {}
    if "refs" in goal_payload and _has_public_value(goal_payload.get("refs")):
        request_metadata["refs"] = goal_payload.get("refs")
    for source_key, metadata_key in {
        "acceptance": "_acceptance_request",
        "closure": "_closure_request",
        "blocker": "_blocker_request",
        "limit": "_limit_request",
        "abandonment": "_abandonment_request",
    }.items():
        if source_key in goal_payload and _has_public_value(goal_payload.get(source_key)):
            request_metadata[metadata_key] = goal_payload.get(source_key)
    if request_metadata:
        goal_metadata = params.get("goal_metadata") if isinstance(params.get("goal_metadata"), dict) else {}
        goal_metadata = {**goal_metadata, **request_metadata}
        if action == "goal":
            params["goal_metadata"] = goal_metadata
        else:
            chained_goal["goal_metadata"] = goal_metadata

    for source_key, target_key in _GOAL_PAYLOAD_FIELD_MAP.items():
        if source_key not in goal_payload:
            continue
        source_value = goal_payload.get(source_key)
        if not _has_public_value(source_value):
            continue
        existing_value = params.get(target_key)
        if _has_public_value(existing_value) and existing_value != source_value:
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_conflicting_goal_fields",
                message=f"action={action} received conflicting values for goal.{source_key} and {target_key}.",
                detail={
                    "action": action,
                    "goal_field": source_key,
                    "legacy_field": target_key,
                },
                hint=build_plan_action_hint(action),
            )
        if action == "goal":
            params[target_key] = source_value
        else:
            chained_goal[target_key] = source_value
            params.pop(target_key, None)

    if action == "goal":
        return None

    if "goal_action" not in chained_goal and _has_public_value(chained_goal.get("objective")):
        chained_goal["goal_action"] = "set"

    if chained_goal:
        resolved_goal_action = normalize_goal_control_action(chained_goal.get("goal_action"))
        if resolved_goal_action not in GOAL_CONTROL_ACTIONS:
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_invalid_goal_action",
                message="goal.goal_action must be one of get, set, pause, resume, block, complete, budget_limited, or clear.",
                detail={
                    "action": action,
                    "goal_action": chained_goal.get("goal_action"),
                    "allowed_values": list(GOAL_CONTROL_ACTIONS),
                },
                hint=build_plan_action_hint(action),
            )
        chained_goal["goal_action"] = resolved_goal_action
        if resolved_goal_action == "set" and not _has_public_value(chained_goal.get("objective")):
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_missing_goal_objective",
                message="goal.goal_action=set requires objective.",
                detail={"action": action, "goal_action": resolved_goal_action, "required_fields": ["objective", "acceptance"]},
                hint=build_plan_action_hint(action),
            )
        chained_metadata = chained_goal.get("goal_metadata") if isinstance(chained_goal.get("goal_metadata"), dict) else {}
        if resolved_goal_action == "set" and not _has_public_value(chained_metadata.get("_acceptance_request")):
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_missing_goal_acceptance",
                message="goal.goal_action=set requires explicit objective-level acceptance criteria.",
                detail={"action": action, "goal_action": resolved_goal_action, "required_fields": ["objective", "acceptance"]},
                hint="Declare terminal outcomes in goal.acceptance; keep implementation steps in plan.steps.",
            )
        if _has_public_value(chained_goal.get("goal_status")):
            normalized_status = normalize_goal_status(chained_goal.get("goal_status"), default="__invalid__")
            if normalized_status not in GOAL_STATUS_VALUES:
                return _build_validation_error(
                    requested_action=requested_action,
                    canonical_action=action,
                    return_plan=return_plan,
                    code="plan_invalid_goal_status",
                    message="goal.status must be one of active, paused, blocked, budget_limited, or complete.",
                    detail={"action": action, "goal_status": chained_goal.get("goal_status"), "allowed_values": list(GOAL_STATUS_VALUES)},
                    hint=build_plan_action_hint(action),
                )
        params["_chained_goal"] = chained_goal

    params.pop("goal", None)
    return None


def _normalize_output_payload_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if "output" not in params:
        return None

    if action != "get":
        # Legacy output/view envelopes controlled read projection only. Mutation
        # actions now always return compact commit receipts, so drop the envelope
        # rather than reintroducing a second read-after-write option owner.
        params.pop("output", None)
        return None

    output_payload = params.get("output")
    if not isinstance(output_payload, dict):
        return _build_validation_error(
            requested_action=requested_action,
            canonical_action=action,
            return_plan=return_plan,
            code="plan_invalid_output_payload",
            message="plan output must be an object.",
            detail={"action": action, "field": "output", "received_type": type(output_payload).__name__},
            hint=build_plan_action_hint(action),
        )

    unexpected = sorted(str(key) for key in output_payload.keys() if key not in _OUTPUT_PAYLOAD_FIELD_MAP)
    if unexpected:
        return _build_validation_error(
            requested_action=requested_action,
            canonical_action=action,
            return_plan=return_plan,
            code="plan_invalid_output_payload",
            message=f"plan output received unsupported field(s): {', '.join(unexpected)}.",
            detail={
                "action": action,
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(_OUTPUT_PAYLOAD_FIELD_MAP.keys()),
            },
            hint=build_plan_action_hint(action),
        )

    for source_key, target_key in _OUTPUT_PAYLOAD_FIELD_MAP.items():
        if source_key not in output_payload:
            continue
        source_value = output_payload.get(source_key)
        if not _has_public_value(source_value):
            continue
        existing_value = params.get(target_key)
        if _has_public_value(existing_value) and existing_value != source_value:
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_conflicting_output_fields",
                message=f"plan output received conflicting values for output.{source_key} and {target_key}.",
                detail={
                    "action": action,
                    "output_field": source_key,
                    "legacy_field": target_key,
                },
                hint=build_plan_action_hint(action),
            )
        params[target_key] = source_value

    if "view" in output_payload and "return_plan" not in params:
        params["return_plan"] = True
    params.pop("output", None)
    return None


def _batch_bridge_error(
    *,
    requested_action: str,
    action: str,
    return_plan: bool,
    message: str,
    detail: Any = None,
) -> dict[str, Any]:
    return _build_validation_error(
        requested_action=requested_action,
        canonical_action=action,
        return_plan=return_plan,
        code="plan_invalid_batch_bridge_payload",
        message=message,
        detail=detail,
        hint=(
            "Use action='update' with step_updates=[...] or todo_updates=[...]. "
            "Natural patch/update aliases only accept unambiguous step/todo update lists."
        ),
    )


def _require_update_object_list(
    *,
    value: Any,
    field_name: str,
    requested_action: str,
    action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if not isinstance(value, list):
        return _batch_bridge_error(
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
            message=f"{field_name} must be a list of update objects.",
            detail={"field": field_name, "received_type": type(value).__name__},
        )
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            return _batch_bridge_error(
                requested_action=requested_action,
                action=action,
                return_plan=return_plan,
                message=f"{field_name}[{index}] must be an object.",
                detail={
                    "field": field_name,
                    "update_index": index,
                    "received_type": type(item).__name__,
                },
            )
    return None


def _update_item_patch_keys(update_item: dict[str, Any]) -> set[str]:
    keys = {str(key) for key in update_item.keys()}
    patch_value = update_item.get("patch")
    if isinstance(patch_value, dict):
        keys.update(str(key) for key in patch_value.keys())
    return keys


def _classify_updates_item(update_item: dict[str, Any]) -> str | None:
    has_step_target = any(
        key in update_item and _has_public_value(update_item.get(key))
        for key in _STEP_UPDATE_TARGET_KEYS
    )
    has_todo_target = any(
        key in update_item and _has_public_value(update_item.get(key))
        for key in _TODO_UPDATE_TARGET_KEYS
    )
    if has_step_target and not has_todo_target:
        return "step"
    if has_todo_target and not has_step_target:
        return "todo"
    if has_step_target and has_todo_target:
        return None

    keys = _update_item_patch_keys(update_item)
    step_only_keys = {"status", "metadata"}
    todo_only_keys = {"done", "priority", "due_date"}
    has_step_only = bool(keys.intersection(step_only_keys))
    has_todo_only = bool(keys.intersection(todo_only_keys))
    if has_step_only and not has_todo_only:
        return "step"
    if has_todo_only and not has_step_only:
        return "todo"
    return None


def _merge_batch_bridge_list(
    *,
    params: dict[str, Any],
    source_field: str,
    target_field: str,
    value: list[Any],
    requested_action: str,
    action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    existing_value = params.get(target_field)
    if _has_public_value(existing_value) and existing_value != value:
        return _batch_bridge_error(
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
            message=f"Conflicting values for {source_field} and {target_field}.",
            detail={"source_field": source_field, "target_field": target_field},
        )
    if value:
        params[target_field] = value
    return None


def _normalize_updates_bridge_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if action != "update" or "updates" not in params:
        return None

    updates = params.get("updates")
    if not _has_public_value(updates):
        params.pop("updates", None)
        return None
    validation_error = _require_update_object_list(
        value=updates,
        field_name="updates",
        requested_action=requested_action,
        action=action,
        return_plan=return_plan,
    )
    if validation_error:
        return validation_error
    if not isinstance(updates, list):
        return None

    step_updates: list[Any] = []
    todo_updates: list[Any] = []
    for index, update_item in enumerate(updates):
        if not isinstance(update_item, dict):
            continue
        item_kind = _classify_updates_item(update_item)
        if item_kind == "step":
            step_updates.append(update_item)
            continue
        if item_kind == "todo":
            todo_updates.append(update_item)
            continue
        return _batch_bridge_error(
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
            message=f"updates[{index}] must unambiguously target a step or todo.",
            detail={
                "field": "updates",
                "update_index": index,
                "required_patterns": [
                    "step_id or step_index for step updates",
                    "todo_id or todo_index for todo updates",
                    "a step-only patch field such as status/metadata",
                    "a todo-only patch field such as done/priority/due_date",
                ],
            },
        )

    if step_updates:
        validation_error = _merge_batch_bridge_list(
            params=params,
            source_field="updates",
            target_field="step_updates",
            value=step_updates,
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
        )
        if validation_error:
            return validation_error
    if todo_updates:
        validation_error = _merge_batch_bridge_list(
            params=params,
            source_field="updates",
            target_field="todo_updates",
            value=todo_updates,
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
        )
        if validation_error:
            return validation_error
    params.pop("updates", None)
    return None



def _normalize_add_todo_alias_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if action != "append" or requested_action not in {"add_todo", "todo_add"}:
        return None

    todo_payload: dict[str, Any] = {}
    for field in ("text", "done", "priority", "due_date", "notes"):
        if field not in params:
            continue
        value = params.pop(field, None)
        if _has_public_value(value):
            todo_payload[field] = value

    if not todo_payload:
        return None

    existing_todos = params.get("todos")
    if _has_public_value(existing_todos):
        if not isinstance(existing_todos, list):
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_invalid_todos_payload",
                message="action=append expects todos to be a list when using the add_todo compatibility alias.",
                detail={"action": action, "field": "todos", "received_type": type(existing_todos).__name__},
                hint=build_plan_action_hint(action),
            )
        existing_todos.append(todo_payload)
    else:
        params["todos"] = [todo_payload]
    return None


def _normalize_mutation_alias_batch_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    if action != "update":
        return None

    validation_error = _normalize_updates_bridge_params(
        params=params,
        action=action,
        requested_action=requested_action,
        return_plan=return_plan,
    )
    if validation_error:
        return validation_error

    if requested_action not in _MUTATION_ALIAS_ACTIONS:
        return None

    # The flat schema also exposes additive set/append fields. Do not relabel
    # untargeted new items as patches and report an unrelated nested schema error.
    for source_field, target_keys in (("steps", _STEP_UPDATE_TARGET_KEYS), ("todos", _TODO_UPDATE_TARGET_KEYS)):
        source_value = params.get(source_field)
        if isinstance(source_value, list) and any(
            isinstance(item, dict) and not any(key in item for key in target_keys)
            for item in source_value
        ):
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_additive_items_require_append",
                message=f"action=update cannot add new {source_field}; use action=append.",
                detail={"action": action, "field": source_field},
                hint="Apply existing-item patches with action=update, then add new items with action=append.",
            )

    for source_field, target_field in (("steps", "step_updates"), ("todos", "todo_updates")):
        if source_field not in params:
            continue
        source_value = params.get(source_field)
        params.pop(source_field, None)
        if not _has_public_value(source_value):
            continue
        validation_error = _require_update_object_list(
            value=source_value,
            field_name=source_field,
            requested_action=requested_action,
            action=action,
            return_plan=return_plan,
        )
        if validation_error:
            return validation_error
        if isinstance(source_value, list):
            validation_error = _merge_batch_bridge_list(
                params=params,
                source_field=source_field,
                target_field=target_field,
                value=source_value,
                requested_action=requested_action,
                action=action,
                return_plan=return_plan,
            )
            if validation_error:
                return validation_error

    return None


def _normalize_action_payload_params(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    payload_maps = _ACTION_PAYLOAD_FIELD_MAPS.get(action, {})

    for payload_name in sorted(_MODEL_PAYLOAD_FIELDS):
        if payload_name not in params:
            continue
        payload_value = params.get(payload_name)
        field_map = payload_maps.get(payload_name)
        if field_map is None:
            if _has_meaningful_unexpected_value(payload_name, payload_value):
                return _build_validation_error(
                    requested_action=requested_action,
                    canonical_action=action,
                    return_plan=return_plan,
                    code="plan_invalid_action_payload",
                    message=f"action={action} does not accept {payload_name} payload.",
                    detail={"action": action, "payload": payload_name},
                    hint=build_plan_action_hint(action),
                )
            params.pop(payload_name, None)
            continue
        if not isinstance(payload_value, dict):
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_invalid_action_payload",
                message=f"action={action} expects {payload_name} to be an object.",
                detail={"action": action, "payload": payload_name, "received_type": type(payload_value).__name__},
                hint=build_plan_action_hint(action),
            )

        unexpected = sorted(str(key) for key in payload_value.keys() if key not in field_map)
        if unexpected:
            return _build_validation_error(
                requested_action=requested_action,
                canonical_action=action,
                return_plan=return_plan,
                code="plan_invalid_action_payload",
                message=f"action={action} received unsupported {payload_name} field(s): {', '.join(unexpected)}.",
                detail={
                    "action": action,
                    "payload": payload_name,
                    "unexpected_fields": unexpected,
                    "allowed_fields": sorted(field_map.keys()),
                },
                hint=build_plan_action_hint(action),
            )

        for source_key, target_key in field_map.items():
            if source_key not in payload_value:
                continue
            source_value = payload_value.get(source_key)
            if not _has_public_value(source_value):
                continue
            existing_value = params.get(target_key)
            if _has_public_value(existing_value) and existing_value != source_value:
                return _build_validation_error(
                    requested_action=requested_action,
                    canonical_action=action,
                    return_plan=return_plan,
                    code="plan_conflicting_action_payload_fields",
                    message=f"action={action} received conflicting values for {payload_name}.{source_key} and {target_key}.",
                    detail={
                        "action": action,
                        "payload": payload_name,
                        "payload_field": source_key,
                        "legacy_field": target_key,
                    },
                    hint=build_plan_action_hint(action),
                )
            params[target_key] = source_value

        params.pop(payload_name, None)

    return None


def _action_arg_template(
    *,
    params: dict[str, Any],
    action: str,
    public_fields: set[str] | frozenset[str],
) -> dict[str, Any]:
    template: dict[str, Any] = {"action": action}
    for field in sorted(field for field in public_fields if field != "action"):
        if _has_public_value(params.get(field)):
            template[field] = f"<original {field}>"
    return template


def _goal_arg_template(params: dict[str, Any]) -> dict[str, Any]:
    if _has_public_value(params.get("goal")):
        return {"action": "goal", "goal": "<original goal>"}

    goal_payload: dict[str, Any] = {}
    for field in sorted(_GOAL_CROSS_ACTION_FIELDS - {"goal"}):
        if _has_public_value(params.get(field)):
            goal_payload[field] = f"<original {field}>"
    return {"action": "goal", "goal": goal_payload or "<goal payload>"}


def _cross_action_payload_recovery(
    *,
    params: dict[str, Any],
    action: str,
    unexpected: list[str],
    action_specs: dict[str, dict[str, Any]],
    current_public_fields: set[str] | frozenset[str],
) -> tuple[dict[str, Any], str | None]:
    field_owner_actions: dict[str, list[str]] = {}
    for field in unexpected:
        owners = sorted(
            owner
            for owner, spec in action_specs.items()
            if owner != action and field in (spec.get("public_fields") or frozenset())
        )
        if field in _GOAL_CROSS_ACTION_FIELDS and action != "goal" and "goal" not in owners:
            owners.append("goal")
            owners.sort()
        if owners:
            field_owner_actions[field] = owners

    if not field_owner_actions:
        return {}, None

    detail: dict[str, Any] = {"field_owner_actions": field_owner_actions}
    hint: str | None = None

    goal_fields = sorted(field for field in unexpected if field in _GOAL_CROSS_ACTION_FIELDS)
    if action != "goal" and goal_fields:
        detail.update(
            {
                "recovery_strategy": "split_action_payloads",
                "split_required": True,
                "suggested_next_calls": [
                    {
                        "tool": "plan",
                        "args_template": _action_arg_template(
                            params=params,
                            action=action,
                            public_fields=current_public_fields,
                        ),
                        "remove_fields": goal_fields,
                        "reason": f"Run the {action} plan-content mutation without active-goal fields.",
                    },
                    {
                        "tool": "plan",
                        "args_template": _goal_arg_template(params),
                        "reason": "Apply active-goal state in a separate goal action if it is still intended.",
                    },
                ],
            }
        )
        hint = (
            f"action='{action}' cannot be combined with active-goal fields. Split this into two calls: "
            f"plan(action='{action}', ...) without {', '.join(goal_fields)}, then plan(action='goal', goal={{...}})."
        )
    elif field_owner_actions:
        detail["recovery_strategy"] = "use_field_owner_action_or_remove_field"
        hint = (
            f"Remove unexpected field(s) from action='{action}', or move them to their owner action(s): "
            f"{field_owner_actions}."
        )

    return detail, hint


def _validate_plan_public_fields(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    action_specs = _load_plan_schema_contract()["action_specs"]
    action_spec = action_specs.get(action)
    if not isinstance(action_spec, dict):
        return None

    public_fields = action_spec["public_fields"]
    compat_fields = _action_compat_fields(action)
    unexpected = sorted(
        key for key in params.keys()
        if (
            key not in public_fields
            and key not in compat_fields
            and key not in PLAN_INTERNAL_PASSTHROUGH_FIELDS
            and key not in _PLAN_CHAIN_INTERNAL_FIELDS
            and not (key == "auto_next" and action != "complete_step" and isinstance(params.get(key), bool))
            and _has_meaningful_unexpected_value(key, params.get(key))
        )
    )
    if not unexpected:
        return None

    detail: dict[str, Any] = {
        "action": action,
        "unexpected_fields": unexpected,
        "allowed_fields": sorted(field for field in public_fields if field != "action"),
    }
    recovery_detail, recovery_hint = _cross_action_payload_recovery(
        params=params,
        action=action,
        unexpected=unexpected,
        action_specs=action_specs,
        current_public_fields=public_fields,
    )
    detail.update(recovery_detail)

    return _build_validation_error(
        requested_action=requested_action,
        canonical_action=action,
        return_plan=return_plan,
        code="plan_invalid_action_params",
        message=f"action={action} only accepts its dedicated argument set. Unexpected field(s): {', '.join(unexpected)}.",
        detail=detail,
        hint=recovery_hint or build_plan_action_hint(action),
    )


def _validate_plan_required_fields(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    action_spec = _load_plan_schema_contract()["action_specs"].get(action)
    if not isinstance(action_spec, dict):
        return None

    missing = [field for field in action_spec["required_fields"] if not _has_public_value(params.get(field))]
    if not missing:
        return None

    return _build_validation_error(
        requested_action=requested_action,
        canonical_action=action,
        return_plan=return_plan,
        code="plan_missing_required_fields",
        message=f"action={action} is missing required field(s): {', '.join(missing)}.",
        detail={
            "action": action,
            "missing_fields": missing,
            "required_fields": list(action_spec["required_fields"]),
        },
        hint=build_plan_action_hint(action),
    )



def _validate_plan_public_schema(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    action_spec = _load_plan_schema_contract()["action_specs"].get(action)
    if not isinstance(action_spec, dict) or not isinstance(action_spec.get("schema"), dict):
        return None

    candidate: dict[str, Any] = {"action": action}
    for field in action_spec["public_fields"]:
        if field == "action" or field not in params:
            continue
        value = params.get(field)
        if field in {"steps", "todos"} and isinstance(value, str):
            # Preserve the documented transport-compatibility path where nested
            # arrays can arrive JSON-stringified, plus the legacy newline step form.
            try:
                parsed = json.loads(value)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(parsed, list):
                value = parsed
            else:
                continue
        candidate[field] = value

    validator = action_spec.get("validator")
    if validator is None:
        return None
    validation_errors = sorted(
        validator.iter_errors(candidate),
        key=lambda error: (tuple(str(part) for part in error.absolute_path), str(error.validator), error.message),
    )
    if not validation_errors:
        return None

    error = validation_errors[0]
    field_path = ".".join(str(part) for part in error.absolute_path)
    return _build_validation_error(
        requested_action=requested_action,
        canonical_action=action,
        return_plan=return_plan,
        code="plan_invalid_field",
        message=f"action={action} received a field that does not satisfy the public plan schema.",
        detail={
            "action": action,
            "field": field_path or None,
            "validator": str(error.validator),
            "validation_message": error.message,
        },
        hint="Use the exact field types, nested keys, enums, and numeric bounds declared by the plan tool schema.",
    )


def _validate_plan_semantics(
    *,
    params: dict[str, Any],
    action: str,
    requested_action: str,
    return_plan: bool,
) -> dict[str, Any] | None:
    def _error(code: str, message: str, detail: Any = None) -> dict[str, Any]:
        return _build_validation_error(
            requested_action=requested_action,
            canonical_action=action,
            return_plan=return_plan,
            code=code,
            message=message,
            detail=detail,
            hint=build_plan_action_hint(action),
        )

    if _has_public_value(params.get("view")):
        resolved_view = (_to_text(params.get("view")) or "").lower()
        if resolved_view not in {"full", "summary"}:
            return _error(
                "plan_invalid_view",
                "view must be one of full or summary.",
                {"action": action, "view": params.get("view"), "allowed_values": ["full", "summary"]},
            )

    if action in {"set", "append"}:
        if not any(_has_public_value(params.get(field)) for field in ("steps", "todos")):
            return _error(
                "plan_missing_content",
                f"action={action} requires steps or todos.",
                {"action": action, "required_any_of": ["steps", "todos"]},
            )
        return None

    if action == "update":
        batch_fields = [
            field
            for field in ("step_updates", "todo_updates")
            if _has_public_value(params.get(field))
        ]
        scalar_fields = [
            field
            for field in (
                "step_id",
                "step_index",
                "todo_id",
                "todo_index",
                "text",
                "status",
                "notes",
                "refs",
                "done",
                "priority",
                "due_date",
                "step_metadata",
            )
            if _has_public_value(params.get(field))
        ]
        if batch_fields:
            if scalar_fields:
                # Independent scalar step + batch todos (or the inverse) has
                # one unambiguous owner per patch. Normalize before schema
                # validation and dispatch through the existing atomic writer.
                for group, targets, patches in (
                    ("step_updates", ("step_id", "step_index"), ("text", "status", "notes", "refs")),
                    ("todo_updates", ("todo_id", "todo_index"), ("text", "done", "priority", "due_date", "notes")),
                ):
                    fields = (*targets, *patches)
                    if (
                        group not in batch_fields
                        and any(_has_public_value(params.get(field)) for field in targets)
                        and set(scalar_fields).issubset(fields)
                    ):
                        params[group] = [{field: params[field] for field in fields if params.get(field) is not None}]
                        for field in fields:
                            params.pop(field, None)
                        return None
                return _error(
                    "plan_mixed_update_modes",
                    "action=update may mix only independent scalar step + batch todos or scalar todo + batch steps; use batch updates for same-group or ambiguous edits.",
                    {
                        "action": action,
                        "batch_fields": batch_fields,
                        "scalar_fields": sorted(scalar_fields),
                    },
                )
            return None
        has_step_target = any(_has_public_value(params.get(field)) for field in ("step_id", "step_index"))
        has_todo_target = any(_has_public_value(params.get(field)) for field in ("todo_id", "todo_index"))
        if has_step_target and has_todo_target:
            return _error(
                "plan_ambiguous_update_target",
                "action=update received both step and todo targets; use step_updates/todo_updates for mixed edits.",
                {"action": action, "target_groups": ["step", "todo"]},
            )
        if has_step_target:
            if _has_public_value(params.get("step_index")) and params.get("allow_index") is False:
                return None
            has_scalar_refs_patch = "refs" in params and params.get("refs") is not None
            if not has_scalar_refs_patch and not any(_has_public_value(params.get(field)) for field in ("text", "status", "notes", "step_metadata")):
                return _error(
                    "plan_missing_step_patch",
                    "action=update with a step target requires at least one of text, status, notes, step_metadata, or refs.",
                    {"action": action, "required_any_of": ["text", "status", "notes", "step_metadata", "refs"]},
                )
            return None
        if has_todo_target:
            if _has_public_value(params.get("refs")):
                return _error(
                    "plan_refs_require_step_target",
                    "action=update refs are only valid for scalar step updates; use step_id/step_index or step_updates[].refs.",
                    {"action": action, "field": "refs", "valid_targets": ["step_id", "step_index", "step_updates[].refs"]},
                )
            if requested_action in {"toggle_todo", "todo_toggle"}:
                return None
            if not any(_has_public_value(params.get(field)) for field in ("done", "text", "priority", "due_date", "notes")):
                return _error(
                    "plan_missing_todo_patch",
                    "action=update with a todo target requires at least one of done, text, priority, due_date, or notes.",
                    {"action": action, "required_any_of": ["done", "text", "priority", "due_date", "notes"]},
                )
            return None
        return _error(
            "plan_missing_update_payload",
            "action=update requires step_updates, todo_updates, a step target, or a todo target.",
            {"action": action, "required_any_of": ["step_updates", "todo_updates", "step_id|step_index", "todo_id|todo_index"]},
        )

    if action == "progress":
        resolved_mode = (_to_text(params.get("mode")) or "").lower()
        if requested_action == "advance" and not resolved_mode:
            resolved_mode = "advance"
        elif requested_action == "complete_step" and not resolved_mode:
            resolved_mode = "complete"
        elif not resolved_mode:
            resolved_mode = "complete"
        if resolved_mode not in {"complete", "advance"}:
            return _error(
                "plan_invalid_progress_mode",
                "action=progress mode must be one of complete or advance.",
                {"action": action, "mode": params.get("mode"), "allowed_values": ["complete", "advance"]},
            )
        status_text = (_to_text(params.get("status")) or "").lower()
        if status_text and status_text not in {"pending", "completed", "complete", "done"}:
            return _error(
                "plan_invalid_completion_status",
                f"action=progress always completes the target/current step; use action=update for status={status_text}.",
                {
                    "action": action,
                    "status": status_text,
                    "allowed_values": ["completed"],
                    "projection_noise_values": ["pending"],
                },
            )
        if _has_public_value(params.get("auto_next")) and params.get("auto_next") is not True:
            return _error(
                "plan_auto_next_removed",
                "auto_next is not part of the public progress contract. Use action=progress with mode='advance' to move to the next pending step.",
                {"action": action, "removed_field": "auto_next", "replacement": {"action": "progress", "mode": "advance"}},
            )
        return None

    if action == "goal":
        resolved_goal_action = normalize_goal_control_action(params.get("goal_action"))
        if resolved_goal_action not in GOAL_CONTROL_ACTIONS:
            return _error(
                "plan_invalid_goal_action",
                "goal_action must be one of get, set, pause, resume, block, complete, budget_limited, or clear.",
                {
                    "action": action,
                    "goal_action": params.get("goal_action"),
                    "allowed_values": list(GOAL_CONTROL_ACTIONS),
                },
            )
        if resolved_goal_action == "set" and not _has_public_value(params.get("objective")):
            return _error(
                "plan_missing_goal_objective",
                "action=goal with goal_action=set requires objective.",
                {"action": action, "goal_action": resolved_goal_action, "required_fields": ["objective", "acceptance"]},
            )
        goal_metadata = params.get("goal_metadata") if isinstance(params.get("goal_metadata"), dict) else {}
        if resolved_goal_action == "set" and not _has_public_value(goal_metadata.get("_acceptance_request")):
            return _error(
                "plan_missing_goal_acceptance",
                "action=goal with goal_action=set requires explicit objective-level acceptance criteria.",
                {"action": action, "goal_action": resolved_goal_action, "required_fields": ["objective", "acceptance"]},
            )
        if _has_public_value(params.get("goal_status")):
            normalized_status = normalize_goal_status(params.get("goal_status"), default="__invalid__")
            if normalized_status not in GOAL_STATUS_VALUES:
                return _error(
                    "plan_invalid_goal_status",
                    "goal_status must be one of active, paused, blocked, budget_limited, or complete.",
                    {"action": action, "goal_status": params.get("goal_status"), "allowed_values": list(GOAL_STATUS_VALUES)},
                )
        return None

    return None


def _goal_validation_error(
    *,
    action: str,
    code: str,
    message: str,
    detail: Any = None,
    hint: str | None = None,
) -> dict[str, Any]:
    payload = _structured_planning_error(
        "goal",
        code=code,
        message=message,
        detail=detail,
        retryable=False,
        error_type="validation_error",
        hint=hint,
    )
    payload["action"] = action
    payload["canonical_action"] = action
    return _project_plan_tool_result(payload)


def _validate_goal_public_request(*, action: str, params: dict[str, Any]) -> dict[str, Any] | None:
    contract = _load_goal_schema_contract()
    action_spec = contract["action_specs"].get(action)
    if not isinstance(action_spec, dict):
        return None

    public_fields = action_spec["public_fields"]
    unexpected = sorted(field for field in params if field not in public_fields)
    if unexpected:
        return _goal_validation_error(
            action=action,
            code="goal_invalid_action_params",
            message=f"action={action} only accepts its dedicated argument set. Unexpected field(s): {', '.join(unexpected)}.",
            detail={
                "action": action,
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(field for field in public_fields if field != "action"),
            },
            hint=f"Remove fields that are not owned by goal(action='{action}', ...).",
        )

    missing = [field for field in action_spec["required_fields"] if field not in params]
    if missing:
        return _goal_validation_error(
            action=action,
            code="goal_missing_required_fields",
            message=f"action={action} is missing required field(s): {', '.join(missing)}.",
            detail={
                "action": action,
                "missing_fields": missing,
                "required_fields": list(action_spec["required_fields"]),
            },
        )

    if "view" in params and params["view"] not in {"full", "summary"}:
        return _goal_validation_error(
            action=action,
            code="goal_invalid_view",
            message="view must be one of full or summary.",
            detail={"action": action, "view": params["view"], "allowed_values": ["full", "summary"]},
        )

    if "status" in params and params["status"] not in {"active", "paused", "blocked", "budget_limited"}:
        return _goal_validation_error(
            action=action,
            code="goal_invalid_status",
            message="status must be one of active, paused, blocked, or budget_limited.",
            detail={
                "action": action,
                "status": params["status"],
                "allowed_values": ["active", "paused", "blocked", "budget_limited"],
            },
        )

    validator = action_spec.get("validator")
    if validator is None:
        return None
    validation_errors = sorted(
        validator.iter_errors(params),
        key=lambda error: (tuple(str(part) for part in error.absolute_path), str(error.validator), error.message),
    )
    if not validation_errors:
        return None

    error = validation_errors[0]
    field_path = ".".join(str(part) for part in error.absolute_path)
    detail = {
        "action": action,
        "field": field_path or None,
        "validator": str(error.validator),
        "validation_message": error.message,
    }
    return _goal_validation_error(
        action=action,
        code="goal_invalid_field",
        message=f"action={action} received a field that does not satisfy the public goal schema.",
        detail=detail,
        hint="Use the exact field types, nested keys, enums, and minimum item counts declared by the goal tool schema.",
    )


def _project_goal_public_result(result: dict[str, Any], *, action: str) -> dict[str, Any]:
    projected = _project_plan_tool_result(result)
    if not isinstance(projected, dict):
        return projected
    if projected.get("success") is False or projected.get("ok") is False:
        payload: dict[str, Any] = {"ok": False, "action": action}
        if isinstance(projected.get("error"), dict):
            payload["error"] = projected["error"]
        return payload

    payload = {"ok": True, "action": action}
    goal_included = projected.get("goal_included") is True
    for field in (
        "found",
        "goal_status",
        "goal_id",
        "objective",
        "refs",
        "goal_included",
        "goal",
        "previous_goal_summary",
        "removed",
        "noop",
    ):
        if goal_included and field in {"objective", "refs"}:
            continue
        if field == "goal" and isinstance(projected.get("goal"), dict):
            payload["goal"] = _public_goal_body(projected["goal"])
            continue
        if field in projected:
            payload[field] = projected[field]
    return payload


async def goal(
    action: str | None = None,
    objective: str | None = None,
    id: str | None = None,
    status: str | None = None,
    token_budget: int | None = None,
    notes: str | None = None,
    refs: list[str] | None = None,
    disposition: str | None = None,
    plan_key: str | None = None,
    view: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Goal continuation tool entrypoint backed by the planning active_goal SSOT."""
    raw_action = action
    if not _has_public_value(raw_action):
        raw_action = "set" if _has_public_value(objective) else "get"
    goal_action = normalize_goal_control_action(raw_action)
    provided_params: dict[str, Any] = {"action": goal_action}
    named_public_values = {
        "objective": objective,
        "id": id,
        "status": status,
        "token_budget": token_budget,
        "notes": notes,
        "refs": refs,
        "disposition": disposition,
        "plan_key": plan_key,
        "view": view,
    }
    for field, value in named_public_values.items():
        if value is not None:
            provided_params[field] = value
    for field, value in kwargs.items():
        if field not in _GOAL_RUNTIME_KWARG_FIELDS:
            provided_params[field] = value
    validation_error = _validate_goal_public_request(action=goal_action, params=provided_params)
    if validation_error:
        return _project_goal_public_result(validation_error, action=goal_action)
    goal_metadata = kwargs.get("goal_metadata") if isinstance(kwargs.get("goal_metadata"), dict) else {}
    if _has_public_value(refs):
        goal_metadata = dict(goal_metadata)
        goal_metadata["refs"] = refs
    for public_key, metadata_key in (
        ("acceptance", "_acceptance_request"),
        ("closure", "_closure_request"),
        ("blocker", "_blocker_request"),
        ("limit", "_limit_request"),
        ("abandonment", "_abandonment_request"),
    ):
        value = kwargs.get(public_key)
        if _has_public_value(value):
            goal_metadata = dict(goal_metadata)
            goal_metadata[metadata_key] = value
    resolved_view = (_to_text(view) or ("full" if goal_action == "get" else "summary")).lower()
    result = await apply_goal_action(
        goal_action=goal_action,
        objective=objective,
        goal_id=id,
        goal_status=status,
        token_budget=token_budget,
        tokens_used=kwargs.get("tokens_used"),
        time_used_seconds=kwargs.get("time_used_seconds"),
        notes=notes,
        goal_metadata=goal_metadata or None,
        disposition=disposition,
        view=resolved_view,
        if_version=kwargs.get("if_version"),
        scope=kwargs.get("scope", "session"),
        session_id=kwargs.get("session_id"),
        ai_instance_id=kwargs.get("ai_instance_id"),
        execution_id=kwargs.get("execution_id"),
        selector=plan_key or kwargs.get("selector") or kwargs.get("scope_variant"),
        _context=_context,
    )
    return _project_goal_public_result(result, action=goal_action)


async def plan(
    action: str | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    title: str | None = None,
    steps: list[Any] | str | None = None,
    current_step_index: int | None = None,
    target: dict[str, Any] | None = None,
    step_id: str | None = None,
    step_index: int | None = None,
    status: str | None = None,
    text: str | None = None,
    notes: str | None = None,
    refs: list[str] | str | None = None,
    mode: str | None = None,
    step_metadata: dict[str, Any] | None = None,
    step_updates: list[Any] | None = None,
    todo_updates: list[Any] | None = None,
    todos: list[Any] | None = None,
    todo_id: str | None = None,
    todo_index: int | None = None,
    done: bool | None = None,
    priority: str | None = None,
    due_date: str | None = None,
    metadata: dict[str, Any] | None = None,
    metadata_mode: str | None = None,
    output: dict[str, Any] | None = None,
    goal: dict[str, Any] | None = None,
    goal_action: str | None = None,
    objective: str | None = None,
    goal_id: str | None = None,
    goal_status: str | None = None,
    token_budget: int | None = None,
    tokens_used: int | None = None,
    time_used_seconds: float | int | str | None = None,
    goal_metadata: dict[str, Any] | None = None,
    auto_next: bool = True,
    return_plan: bool | None = None,
    view: str | None = None,
    allow_index: bool = True,
    if_version: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Unified planning tool (shell-style action dispatcher)."""
    raw_action = action
    if not _has_public_value(raw_action):
        raw_action = _infer_actionless_plan_action(
            steps=steps,
            todos=todos,
            step_id=step_id,
            step_index=step_index,
            text=text,
            status=status,
            notes=notes,
            refs=refs,
            step_updates=step_updates,
            todo_updates=todo_updates,
            todo_id=todo_id,
            todo_index=todo_index,
            done=done,
            priority=priority,
            due_date=due_date,
            goal=goal,
            kwargs=kwargs,
        )
    requested_action, canonical_action = normalize_plan_action(raw_action)
    # Public plan-content writes are commit-style state mutations: they should
    # not read-after-write and echo the whole plan. Goal control has its own
    # explicit full/summary projection, so preserve view while keeping the
    # plan-body return flag disabled for action=goal.
    resolved_action = canonical_action or requested_action or "get"
    if resolved_action == "get":
        if isinstance(return_plan, bool):
            resolved_return_plan = return_plan
        else:
            resolved_return_plan = True
    else:
        return_plan = None
        if resolved_action != "goal":
            view = None
        resolved_return_plan = False
    collected_params = _collect_plan_call_params(
        action=raw_action,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
        title=title,
        steps=steps,
        current_step_index=current_step_index,
        target=target,
        step_id=step_id,
        step_index=step_index,
        status=status,
        text=text,
        notes=notes,
        refs=refs,
        mode=mode,
        step_metadata=step_metadata,
        step_updates=step_updates,
        todo_updates=todo_updates,
        todos=todos,
        todo_id=todo_id,
        todo_index=todo_index,
        done=done,
        priority=priority,
        due_date=due_date,
        metadata=metadata,
        metadata_mode=metadata_mode,
        output=output,
        goal=goal,
        goal_action=goal_action,
        objective=objective,
        goal_id=goal_id,
        goal_status=goal_status,
        token_budget=token_budget,
        tokens_used=tokens_used,
        time_used_seconds=time_used_seconds,
        goal_metadata=goal_metadata,
        auto_next=auto_next,
        return_plan=return_plan,
        view=view,
        allow_index=allow_index,
        if_version=if_version,
        _context=_context,
        kwargs=kwargs,
    )
    validation_error = None
    if requested_action is None or canonical_action is None:
        validation_error = _build_validation_error(
            requested_action=requested_action,
            canonical_action=canonical_action,
            return_plan=resolved_return_plan,
            code="plan_missing_action",
            message="plan requires a non-empty action.",
            detail={"allowed_actions": list(PLAN_VISIBLE_ACTIONS)},
            hint="Example: plan(action='get')",
        )
    else:
        validation_error = _normalize_output_payload_params(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _normalize_add_todo_alias_params(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _normalize_mutation_alias_batch_params(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _normalize_action_payload_params(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _normalize_goal_payload_params(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _validate_plan_public_fields(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _validate_plan_required_fields(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _validate_plan_semantics(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        ) or _validate_plan_public_schema(
            params=collected_params,
            action=canonical_action,
            requested_action=requested_action,
            return_plan=resolved_return_plan,
        )
    if validation_error is not None:
        return _project_plan_tool_result(validation_error)

    return_plan = collected_params.get("return_plan", return_plan)
    view = collected_params.get("view", view)
    if canonical_action != "get":
        return_plan = False
        if canonical_action != "goal":
            view = None
    resolved_selector = selector or kwargs.get("selector") or kwargs.get("plan_key") or kwargs.get("scope_variant")
    dispatch_fn = _resolve_dispatch_fn(resolved_selector)

    title = collected_params.get("title", title)
    steps = collected_params.get("steps", steps)
    current_step_index = collected_params.get("current_step_index", current_step_index)
    step_id = collected_params.get("step_id")
    step_index = collected_params.get("step_index")
    status = collected_params.get("status")
    text = collected_params.get("text")
    notes = collected_params.get("notes")
    refs = collected_params.get("refs")
    mode = collected_params.get("mode", mode)
    step_updates = collected_params.get("step_updates", step_updates)
    todo_updates = collected_params.get("todo_updates", todo_updates)
    todos = collected_params.get("todos", todos)
    todo_id = collected_params.get("todo_id")
    todo_index = collected_params.get("todo_index")
    done = collected_params.get("done")
    priority = collected_params.get("priority")
    due_date = collected_params.get("due_date")
    goal_action = collected_params.get("goal_action", goal_action)
    objective = collected_params.get("objective", objective)
    goal_id = collected_params.get("goal_id", goal_id)
    goal_status = collected_params.get("goal_status", goal_status)
    token_budget = collected_params.get("token_budget", token_budget)
    tokens_used = collected_params.get("tokens_used", tokens_used)
    time_used_seconds = collected_params.get("time_used_seconds", time_used_seconds)
    goal_metadata = collected_params.get("goal_metadata", goal_metadata)
    chained_goal = collected_params.get("_chained_goal") if isinstance(collected_params.get("_chained_goal"), dict) else None
    auto_next = collected_params.get("auto_next", auto_next)

    dispatch_kwargs = {
        "action": raw_action,
        "scope": scope,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "execution_id": execution_id,
        "selector": resolved_selector,
        "title": title,
        "steps": steps,
        "plan_text": None,
        "current_step_index": current_step_index,
        "target": target,
        "step_id": step_id,
        "step_index": step_index,
        "status": status,
        "text": text,
        "notes": notes,
        "refs": refs,
        "mode": mode,
        "step_metadata": step_metadata,
        "step_updates": step_updates,
        "todo_updates": todo_updates,
        "todos": todos,
        "todo_id": todo_id,
        "todo_index": todo_index,
        "done": done,
        "priority": priority,
        "due_date": due_date,
        "metadata": metadata,
        "metadata_mode": metadata_mode,
        "goal_action": goal_action,
        "objective": objective,
        "goal_id": goal_id,
        "goal_status": goal_status,
        "token_budget": token_budget,
        "tokens_used": tokens_used,
        "time_used_seconds": time_used_seconds,
        "goal_metadata": goal_metadata,
        "chained_goal": chained_goal,
        "auto_next": auto_next,
        "return_plan": return_plan,
        "view": view,
        "allow_index": allow_index,
        "if_version": if_version,
        "_context": _context,
        "get_plan_fn": get_plan,
        "set_plan_fn": set_plan,
        "update_plan_step_fn": update_plan_step,
        "batch_update_plan_fn": batch_update_plan,
        "add_todo_item_fn": add_todo_item,
        "toggle_todo_item_fn": toggle_todo_item,
        "clear_plan_fn": clear_plan,
    }

    def _dispatch_kwargs_for(target_dispatch_fn: Any) -> dict[str, Any]:
        current_kwargs = dict(dispatch_kwargs)
        signature = inspect.signature(target_dispatch_fn)
        parameters = signature.parameters
        if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
            return current_kwargs
        return {key: value for key, value in current_kwargs.items() if key in parameters}

    dispatcher_can_chain_goal = _dispatch_accepts_argument(dispatch_fn, "chained_goal")

    try:
        dispatch_result = await dispatch_fn(**_dispatch_kwargs_for(dispatch_fn))
        if not dispatcher_can_chain_goal:
            dispatch_result = await _chain_goal_after_dispatch_if_needed(
                dispatch_result,
                requested_action=requested_action or raw_action,
                canonical_action=canonical_action,
                chained_goal=chained_goal,
                scope=scope,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                execution_id=execution_id,
                selector=resolved_selector,
                _context=_context,
            )
        return _project_plan_tool_result(dispatch_result)
    except TypeError as exc:
        error_text = str(exc)
        if "selector" not in error_text and "_build_scope_key" not in error_text:
            raise
        detail = {"selector": resolved_selector} if resolved_selector else None
        return _project_plan_tool_result(_with_action_metadata(
            _structured_planning_error(
                "plan",
                code="plan_dispatch_contract_mismatch",
                message="Planning dispatch contract mismatch for selector-enabled call.",
                detail=detail,
                hint="Restart the planning runtime with the checked-in dispatcher contract.",
            ),
            action=requested_action or raw_action,
            canonical_action=canonical_action,
            return_plan=False,
        ))
