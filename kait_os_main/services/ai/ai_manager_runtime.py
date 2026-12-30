"""Runtime admission and bounded public projections for the native AI Manager.

This module is an adapter, not a new authority. It enforces the authored flat
``action_contract`` and converts owner-safe catalog/inspect/plan/apply results to
the bounded UTCP response schema. Resource resolution and mutation remain in the
existing domain owners and the manager-specific transaction services.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID

from kait_os_main.services.ai.ai_manager_plan_store import canonical_digest, canonical_json
from kait_os_main.services.ai.ai_manager_tokens import TOKEN_FIELDS
from kait_os_main.utils.json_utils import to_json_compatible

AI_MANAGER_ACTIONS = (
    "catalog",
    "plan",
    "apply",
    "inspect",
    "test",
    "handshake",
    "provision",
    "verify",
)
_ACTIONS = set(AI_MANAGER_ACTIONS)
MAX_CATALOG_RESPONSE_CHARS = 64_000
MAX_INSPECTION_RESPONSE_CHARS = 32_000
MAX_PLAN_RESPONSE_CHARS = 16_000
MAX_VERIFICATION_RESPONSE_CHARS = 28_000
MAX_WORKFLOW_RESPONSE_CHARS = 48_000
_CATALOG_KINDS = {
    "provider",
    "model",
    "auth_readiness",
    "context_filter",
    "tool",
    "skill",
    "ai",
}
_KIND_ORDER = {
    "ai": 0,
    "provider": 1,
    "model": 2,
    "auth_readiness": 3,
    "context_filter": 4,
    "tool": 5,
    "skill": 6,
}
_PROCESSOR_VIEWS = {"processor", "tools", "skills", "readiness"}
_CURSOR_SCHEMA = "kait.ai-manager-catalog-cursor.v1"


class AIManagerRuntimeError(ValueError):
    """A public request or owner-safe projection cannot be admitted."""

    def __init__(self, message: str, *, code: str = "ai_manager_invalid_request", retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True)
class CatalogPage:
    items: tuple[dict[str, Any], ...]
    next_cursor: str | None
    default_template: dict[str, Any] | None = None

    def as_public_data(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"items": [dict(item) for item in self.items]}
        if self.next_cursor is not None:
            payload["next_cursor"] = self.next_cursor
        if self.default_template is not None:
            payload["default_template"] = to_json_compatible(self.default_template)
        return payload


def _text(value: Any, *, limit: int | None = None) -> str:
    normalized = str(value or "").strip()
    if limit is not None:
        return normalized[:limit]
    return normalized


def _uuid_text(value: Any) -> str | None:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def _readiness_status(value: Any) -> str:
    if isinstance(value, Mapping):
        raw = _text(value.get("status") or value.get("readiness") or value.get("state")).lower()
    else:
        raw = _text(value).lower()
    if raw in {"ready", "available", "configured", "ok", "usable"}:
        return "ready"
    if raw in {
        "not_ready",
        "unavailable",
        "setup_required",
        "missing",
        "disabled",
        "error",
        "invalid",
    }:
        return "not_ready"
    return "unknown"


def _summary(*values: Any, limit: int = 1000) -> str:
    parts = [_text(value) for value in values if _text(value)]
    return " · ".join(parts)[:limit]


def _serialized_chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _bounded_strings(values: Any, *, item_limit: int, budget: int) -> tuple[list[str], int]:
    rendered: list[str] = []
    omitted = 0
    for raw in values or []:
        candidate = str(raw)[:item_limit]
        if _serialized_chars(rendered + [candidate]) > budget:
            omitted += 1
            continue
        rendered.append(candidate)
    return rendered, omitted


def unwrap_adaptive_kwargs(args: Mapping[str, Any]) -> dict[str, Any]:
    """Fold the lenient adapter's internal bridge back into the caller's arguments.

    The generic argument adapter preserves schema-undeclared top-level fields in
    ``_adaptive_kwargs`` so a handler can still observe them. AI Manager validates
    against its own authored per-action contract instead, so the bridge must be
    unwrapped before that validation: otherwise a real caller mistake is reported
    under the internal field name (unactionable), and a field the action does
    declare is rejected as if it were unknown.
    """

    normalized = dict(args)
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, Mapping):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    return normalized


def _resolve_local_ref(manual: Mapping[str, Any], ref: Any) -> Mapping[str, Any] | None:
    """Resolve a manifest-local JSON Schema ``$ref`` to its definition node.

    The authored manifests scope ``$defs`` under ``inputs``, so a bare
    ``#/$defs/<name>`` reference resolves there rather than at the document root.
    """

    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    parts = [part for part in ref[2:].split("/") if part]
    for prefix in ((), ("inputs",)):
        node: Any = manual
        for part in (*prefix, *parts):
            if not isinstance(node, Mapping):
                node = None
                break
            node = node.get(part)
        if isinstance(node, Mapping):
            return node
    return None


def _spec_nested_field_names(manual: Mapping[str, Any]) -> set[str]:
    """Collect every field declared inside the ``spec`` schema, following ``$ref``."""

    inputs = manual.get("inputs") if isinstance(manual, Mapping) else None
    properties = inputs.get("properties") if isinstance(inputs, Mapping) else None
    spec_decl = properties.get("spec") if isinstance(properties, Mapping) else None
    if not isinstance(spec_decl, Mapping):
        return set()
    root = _resolve_local_ref(manual, spec_decl.get("$ref")) if spec_decl.get("$ref") else spec_decl
    if not isinstance(root, Mapping):
        return set()

    owned: set[str] = set()
    seen: set[int] = set()
    stack: list[Mapping[str, Any]] = [root]
    while stack:
        node = stack.pop()
        if not isinstance(node, Mapping) or id(node) in seen:
            continue
        seen.add(id(node))
        if node.get("$ref"):
            resolved = _resolve_local_ref(manual, node["$ref"])
            if resolved is not None:
                stack.append(resolved)
        nested = node.get("properties")
        if not isinstance(nested, Mapping):
            continue
        for name, declaration in nested.items():
            owned.add(str(name))
            if isinstance(declaration, Mapping) and declaration.get("$ref"):
                resolved = _resolve_local_ref(manual, declaration["$ref"])
                if resolved is not None:
                    stack.append(resolved)
    return owned


def enforce_flat_action_contract(args: Mapping[str, Any], manual: Mapping[str, Any]) -> str:
    """Enforce the exact authored per-action field/required contract at runtime."""

    if not isinstance(args, Mapping):
        raise AIManagerRuntimeError("AI Manager arguments must be an object.")
    args = unwrap_adaptive_kwargs(args)
    action = _text(args.get("action")).lower()
    if action not in _ACTIONS:
        raise AIManagerRuntimeError("Unsupported AI Manager action.", code="ai_manager_action_unsupported")

    metadata = manual.get("metadata") if isinstance(manual, Mapping) else None
    action_contract = metadata.get("action_contract") if isinstance(metadata, Mapping) else None
    actions = action_contract.get("actions") if isinstance(action_contract, Mapping) else None
    contract = actions.get(action) if isinstance(actions, Mapping) else None
    if not isinstance(contract, Mapping):
        raise AIManagerRuntimeError(
            "The AI Manager action contract is unavailable.",
            code="ai_manager_contract_unavailable",
        )

    allowed = {"action", *[str(item) for item in (contract.get("fields") or [])]}
    required = {str(item) for item in (contract.get("required") or [])}
    unexpected = sorted(str(key) for key in set(args) - allowed)
    missing = sorted(key for key in required if key not in args)
    if unexpected:
        # Name the actions that do accept the field: a flat schema declares every field
        # once, so "unexpected" alone leaves the caller guessing which action owns it.
        owners: dict[str, list[str]] = {}
        for other_action, other_contract in actions.items():
            if not isinstance(other_contract, Mapping):
                continue
            other_fields = {str(item) for item in (other_contract.get("fields") or [])}
            for field_name in unexpected:
                if field_name in other_fields:
                    owners.setdefault(field_name, []).append(str(other_action))
        hint = ""
        if owners:
            hint = " Accepted by: " + "; ".join(
                f"{field_name} -> {', '.join(sorted(names))}" for field_name, names in sorted(owners.items())
            ) + "."
        # A flat contract declares only top-level fields, so a field owned by the
        # nested `spec` schema is reported as unexpected with no hint at all and the
        # caller is left guessing. Name the nesting so the fix is mechanical.
        if "spec" in allowed:
            spec_fields = _spec_nested_field_names(manual)
            nested = [name for name in unexpected if name in spec_fields]
            if nested:
                hint += " Declared inside spec: " + ", ".join(
                    f"{name} -> spec.{name}" for name in nested
                ) + "."
        raise AIManagerRuntimeError(
            "Unexpected fields for this action: " + ", ".join(unexpected) + "." + hint,
            code="ai_manager_unexpected_action_fields",
        )
    if missing:
        raise AIManagerRuntimeError(
            "Missing required fields for this action: " + ", ".join(missing),
            code="ai_manager_missing_action_fields",
        )
    if contract.get("additionalProperties") is not False:
        raise AIManagerRuntimeError(
            "The AI Manager action contract is not fail-closed.",
            code="ai_manager_contract_unavailable",
        )

    # `self` is the only scope that needs no extra identifier, so an omitted
    # value is unambiguous. Requiring it made every read call restate a default.
    target_scope = _text(args.get("target_scope")).lower() or "self"
    if target_scope == "self" and "target_ai_id" in args:
        raise AIManagerRuntimeError(
            "self uses the trusted runtime AI identity and rejects target_ai_id.",
            code="ai_manager_target_unavailable",
        )
    if action in {"inspect", "test", "verify"} and target_scope == "user_owned" and not args.get("target_ai_id"):
        raise AIManagerRuntimeError(
            "user_owned requires target_ai_id for this action.",
            code="ai_manager_target_unavailable",
        )
    return action


def _provider_catalog_items(provider: Mapping[str, Any]) -> list[dict[str, Any]]:
    provider_name = _text(provider.get("provider") or provider.get("name"), limit=200)
    display_name = _text(provider.get("display_name") or provider_name, limit=240)
    provider_readiness_value = provider.get("readiness")
    auth_readiness_value = provider.get("auth_readiness") or provider_readiness_value
    items = [
        {
            "kind": "provider",
            "id": provider_name[:200],
            "name": display_name,
            "summary": _summary(provider.get("description")),
            "readiness": _readiness_status(provider_readiness_value),
        },
        {
            "kind": "auth_readiness",
            "id": provider_name[:200],
            "name": f"{display_name} auth readiness"[:240],
            "summary": _summary(
                auth_readiness_value.get("auth_mode") if isinstance(auth_readiness_value, Mapping) else "",
                auth_readiness_value.get("status") if isinstance(auth_readiness_value, Mapping) else auth_readiness_value,
                ", ".join(str(item) for item in (auth_readiness_value.get("setup") or []))
                if isinstance(auth_readiness_value, Mapping)
                else "",
            ),
            "readiness": _readiness_status(auth_readiness_value),
        },
    ]
    for model in provider.get("models") or []:
        if not isinstance(model, Mapping):
            continue
        model_id = _text(model.get("id"), limit=200)
        if not model_id:
            continue
        supports = [str(item)[:80] for item in (model.get("supports") or []) if _text(item)]
        items.append(
            {
                "kind": "model",
                "id": model_id[:200],
                "name": _text(model.get("display_name") or model_id, limit=240),
                "summary": _summary(
                    f"provider={provider_name}",
                    f"context_window={model.get('context_window')}" if model.get("context_window") else "",
                    f"max_output_tokens={model.get('max_output_tokens')}"
                    if model.get("max_output_tokens")
                    else "",
                ),
                "readiness": _readiness_status(model.get("readiness") or auth_readiness_value),
                "tags": supports[:20],
            }
        )
    return items


def flatten_catalog_projection(projection: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the rich safe projection without exposing omitted owner data."""

    items: list[dict[str, Any]] = []
    for ai in projection.get("ais") or []:
        if not isinstance(ai, Mapping):
            continue
        ai_id = _uuid_text(ai.get("ai_instance_id"))
        tags = [str(item)[:80] for item in (ai.get("tags") or []) if _text(item)]
        if ai.get("is_self"):
            tags.insert(0, "self")
        category = _text(ai.get("category"))
        if category:
            tags.append(category[:80])
        items.append(
            {
                "kind": "ai",
                "id": ai_id or _text(ai.get("ai_instance_id"), limit=200),
                "name": _text(ai.get("name"), limit=240),
                "summary": _summary(ai.get("purpose"), ai.get("description")),
                "tags": tags[:20],
            }
        )

    for provider in projection.get("providers") or []:
        if isinstance(provider, Mapping):
            items.extend(_provider_catalog_items(provider))

    for context_filter in projection.get("filters") or []:
        if not isinstance(context_filter, Mapping):
            continue
        tags = [
            _text(context_filter.get("filter_type"), limit=80),
            _text(context_filter.get("scope"), limit=80),
        ]
        items.append(
            {
                "kind": "context_filter",
                "id": _text(context_filter.get("filter_id"), limit=200),
                "name": _text(context_filter.get("name"), limit=240),
                "summary": _summary(context_filter.get("description")),
                "tags": [item for item in tags if item][:20],
            }
        )

    for tool_name in projection.get("tools") or []:
        name = _text(tool_name, limit=240)
        if name:
            items.append({"kind": "tool", "id": name[:200], "name": name})

    for skill in projection.get("skills") or []:
        if not isinstance(skill, Mapping):
            continue
        name = _text(skill.get("name"), limit=240)
        tags = [str(item)[:80] for item in (skill.get("tags") or []) if _text(item)]
        category = _text(skill.get("category"), limit=80)
        source = _text(skill.get("source"), limit=80)
        if category:
            tags.append(category)
        if source:
            tags.append(source)
        items.append(
            {
                "kind": "skill",
                "id": name[:200],
                "name": _text(skill.get("display_name") or name, limit=240),
                "summary": _summary(skill.get("description"), skill.get("version")),
                "tags": tags[:20],
            }
        )

    cleaned: list[dict[str, Any]] = []
    for item in items:
        cleaned.append({key: value for key, value in item.items() if value not in (None, "", [])})
    return sorted(
        cleaned,
        key=lambda item: (
            _KIND_ORDER.get(str(item.get("kind")), 99),
            _text(item.get("name")).casefold(),
            _text(item.get("id")).casefold(),
        ),
    )


def _cursor_request_digest(*, kinds: list[str], query: str) -> str:
    return canonical_digest({"kinds": kinds, "query": query})


def _encode_cursor(*, offset: int, kinds: list[str], query: str) -> str:
    payload = {
        "schema": _CURSOR_SCHEMA,
        "offset": offset,
        "request_digest": _cursor_request_digest(kinds=kinds, query=query),
    }
    encoded = base64.urlsafe_b64encode(canonical_json(payload).encode("utf-8")).decode("ascii")
    return encoded.rstrip("=")


def _decode_cursor(cursor: str, *, kinds: list[str], query: str) -> int:
    try:
        padding = "=" * (-len(cursor) % 4)
        decoded = base64.urlsafe_b64decode((cursor + padding).encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except Exception as exc:
        raise AIManagerRuntimeError("Invalid catalog cursor.", code="ai_manager_cursor_invalid") from exc
    if not isinstance(payload, Mapping) or payload.get("schema") != _CURSOR_SCHEMA:
        raise AIManagerRuntimeError("Invalid catalog cursor.", code="ai_manager_cursor_invalid")
    if payload.get("request_digest") != _cursor_request_digest(kinds=kinds, query=query):
        raise AIManagerRuntimeError(
            "Catalog cursor does not match this query.",
            code="ai_manager_cursor_mismatch",
        )
    try:
        offset = int(payload.get("offset"))
    except (TypeError, ValueError) as exc:
        raise AIManagerRuntimeError("Invalid catalog cursor.", code="ai_manager_cursor_invalid") from exc
    if offset < 0:
        raise AIManagerRuntimeError("Invalid catalog cursor.", code="ai_manager_cursor_invalid")
    return offset


def paginate_catalog_projection(
    projection: Mapping[str, Any],
    *,
    kinds: list[str] | None,
    query: str | None,
    limit: int | None,
    cursor: str | None,
) -> CatalogPage:
    normalized_kinds = sorted({str(item).strip().lower() for item in (kinds or _CATALOG_KINDS)})
    if not normalized_kinds or any(kind not in _CATALOG_KINDS for kind in normalized_kinds):
        raise AIManagerRuntimeError("Unsupported catalog kind.", code="ai_manager_catalog_kind_invalid")
    normalized_query = _text(query).casefold()
    normalized_limit = max(1, min(int(limit or 50), 100))
    offset = _decode_cursor(cursor, kinds=normalized_kinds, query=normalized_query) if cursor else 0

    template_value = projection.get("default_template")
    default_template = (
        to_json_compatible(dict(template_value))
        if isinstance(template_value, Mapping)
        else None
    )

    filtered = []
    for item in flatten_catalog_projection(projection):
        if item.get("kind") not in normalized_kinds:
            continue
        if normalized_query:
            searchable = canonical_json(
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "summary": item.get("summary"),
                    "tags": item.get("tags"),
                }
            ).casefold()
            if normalized_query not in searchable:
                continue
        filtered.append(item)

    candidates = filtered[offset : offset + normalized_limit]
    page: list[dict[str, Any]] = []
    for item in candidates:
        candidate = [*page, item]
        if page and _serialized_chars({"items": candidate}) > MAX_CATALOG_RESPONSE_CHARS:
            break
        page.append(item)
    next_offset = offset + len(page)
    next_cursor = None
    if next_offset < len(filtered):
        next_cursor = _encode_cursor(offset=next_offset, kinds=normalized_kinds, query=normalized_query)
    return CatalogPage(
        items=tuple(page),
        next_cursor=next_cursor,
        default_template=default_template,
    )


def _select_processor(
    processors: list[Mapping[str, Any]],
    *,
    processor_id: str | None,
    required: bool,
) -> Mapping[str, Any] | None:
    requested_id = _uuid_text(processor_id) if processor_id is not None else None
    if processor_id is not None and requested_id is None:
        raise AIManagerRuntimeError("processor_id must be a UUID.", code="ai_manager_processor_invalid")
    if requested_id is not None:
        for processor in processors:
            if _uuid_text(processor.get("processor_id")) == requested_id:
                return processor
        raise AIManagerRuntimeError(
            "The processor is not part of the selected owned AI.",
            code="ai_manager_processor_unavailable",
        )
    if not processors:
        if required:
            raise AIManagerRuntimeError(
                "The selected AI has no inspectable processor.",
                code="ai_manager_processor_unavailable",
            )
        return None
    if len(processors) == 1:
        return processors[0]
    if required:
        raise AIManagerRuntimeError(
            "processor_id is required when the selected AI has multiple processors.",
            code="ai_manager_processor_selection_required",
        )
    return None


def check_processor_requirements(
    projection: Mapping[str, Any], *, processor_id: str | None, requires: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare exact, configured bindings before any display truncation. Never grant tools."""
    profile = projection.get("ai")
    if (projection.get("success") is not True or not isinstance(profile, Mapping)
            or not _uuid_text(profile.get("ai_instance_id"))):
        raise AIManagerRuntimeError("Owned AI inspection is unavailable.", code="ai_manager_target_unavailable")
    processors = [item for item in (projection.get("processors") or []) if isinstance(item, Mapping)]
    selected = _select_processor(processors, processor_id=processor_id, required=True)
    if not selected or not _uuid_text(selected.get("processor_id")):
        raise AIManagerRuntimeError("No processor identity.", code="ai_manager_processor_unavailable")
    skills = selected.get("skills") if isinstance(selected.get("skills"), Mapping) else {}
    active = {
        "tool_names": selected.get("allowed_tools"),
        "native_tool_names": selected.get("native_tool_names"),
        "skill_names": skills.get("allowed_skills") if skills.get("enabled", True) else [],
    }
    missing: dict[str, Any] = {}
    for key, bindings in active.items():
        names = bindings if isinstance(bindings, (list, tuple)) else ()
        absent = [name for name in requires.get(key, []) if name not in names]
        if absent:
            missing[key] = absent
    if requires.get("auth_ready") and selected.get("auth_ready") is not True:
        missing["auth_ready"] = True
    policy = selected.get("token_settings") or {}
    for field in TOKEN_FIELDS:
        if field in requires and any(
            policy.get(kind, {}).get(field) != requires[field] for kind in ("stored", "effective")
        ):
            missing[field] = requires[field]
    check: dict[str, Any] = {
        "kind": "inspect", "name": "requirements", "status": "failed" if missing else "passed",
        "inspection": {"ai_instance_id": _uuid_text(profile.get("ai_instance_id")),
                       "name": _text(profile.get("name"), limit=120),
                       "processor_id": _uuid_text(selected["processor_id"])},
    }
    if missing:
        check["missing"] = missing
        check["failure_reason"] = "Required processor configuration is missing or disabled."
    return check


def adapt_inspection_projection(
    projection: Mapping[str, Any],
    *,
    view: str | None,
    processor_id: str | None,
) -> dict[str, Any]:
    if projection.get("success") is not True:
        error = projection.get("error") if isinstance(projection.get("error"), Mapping) else {}
        raise AIManagerRuntimeError(
            _text(error.get("message")) or "AI instance was not found or is not authorized.",
            code=_text(error.get("code")) or "ai_manager_target_unavailable",
        )
    profile = projection.get("ai") if isinstance(projection.get("ai"), Mapping) else None
    if profile is None:
        raise AIManagerRuntimeError("AI inspection projection is unavailable.", code="ai_manager_projection_invalid")

    normalized_view = _text(view or "summary").lower()
    allowed_views = {"summary", "profile", "processor", "graph", "tools", "skills", "readiness"}
    if normalized_view not in allowed_views:
        raise AIManagerRuntimeError("Unsupported inspection view.", code="ai_manager_view_invalid")
    processors = [item for item in (projection.get("processors") or []) if isinstance(item, Mapping)]
    selected = _select_processor(
        processors,
        processor_id=processor_id,
        required=normalized_view in _PROCESSOR_VIEWS,
    )

    inspection: dict[str, Any] = {
        "ai_instance_id": _uuid_text(profile.get("ai_instance_id")) or _text(profile.get("ai_instance_id")),
        "name": _text(profile.get("name"), limit=120),
    }
    if normalized_view in {"summary", "profile"}:
        for field in (
            "description",
            "purpose",
            "category",
            "profile_image_url",
            "profile_image_embedded",
            "tags",
        ):
            if field in profile:
                inspection[field] = profile.get(field)

    if selected is not None:
        inspection["processor_id"] = _uuid_text(selected.get("processor_id")) or _text(selected.get("processor_id"))
        if normalized_view in {"summary", "processor", "readiness"}:
            if selected.get("provider"):
                inspection["provider_name"] = _text(selected.get("provider"), limit=200)
            if selected.get("model"):
                inspection["model_name"] = _text(selected.get("model"), limit=200)
            if selected.get("auth_mode"):
                inspection["auth_mode"] = _text(selected.get("auth_mode"), limit=80)
            reasoning = selected.get("reasoning") if isinstance(selected.get("reasoning"), Mapping) else None
            if reasoning:
                inspection["reasoning"] = dict(reasoning)
        if normalized_view in {"summary", "processor"} and isinstance(selected.get("token_settings"), Mapping):
            inspection["token_settings"] = selected["token_settings"]
        if normalized_view in {"summary", "processor", "tools"}:
            inspection["tool_names"] = [
                str(item)[:120] for item in (selected.get("allowed_tools") or []) if _text(item)
            ][:100]
            inspection["native_tool_names"] = [
                str(item)[:120] for item in (selected.get("native_tool_names") or []) if _text(item)
            ][:100]
        if normalized_view in {"summary", "processor", "skills"}:
            skills = selected.get("skills") if isinstance(selected.get("skills"), Mapping) else {}
            inspection["skill_names"] = [
                str(item)[:120] for item in (skills.get("allowed_skills") or []) if _text(item)
            ][:100]
        if normalized_view == "readiness" and "auth_ready" in selected:
            inspection["auth_ready"] = bool(selected.get("auth_ready"))

    if normalized_view in {"summary", "graph"}:
        order = [_text(item.get("name"), limit=120) for item in processors if _text(item.get("name"))]
        inspection["graph_summary"] = _summary(
            f"processors={len(processors)}",
            "order=" + ", ".join(order) if order else "order=none",
            limit=2000,
        )
    bounded = {key: value for key, value in inspection.items() if value is not None}
    if _serialized_chars(bounded) > MAX_INSPECTION_RESPONSE_CHARS:
        for field in ("description", "purpose", "graph_summary", "tags", "skill_names", "native_tool_names", "tool_names"):
            if field in bounded:
                bounded.pop(field, None)
                if _serialized_chars(bounded) <= MAX_INSPECTION_RESPONSE_CHARS:
                    break
    return bounded


def adapt_plan_summary(plan: Mapping[str, Any]) -> dict[str, Any]:
    operation = plan.get("operation") if isinstance(plan.get("operation"), Mapping) else {}
    operation_name = _text(operation.get("operation") or operation.get("action"))
    target_scope = _text(operation.get("target_scope"))
    operations = [value for value in (operation_name, target_scope) if value]
    readiness = plan.get("readiness") if isinstance(plan.get("readiness"), Mapping) else {}
    preconditions_source = [str(item)[:1000] for item in (readiness.get("issues") or []) if _text(item)]
    if readiness.get("ready") is True:
        preconditions_source.insert(0, "readiness validated")
    preconditions, omitted_preconditions = _bounded_strings(
        preconditions_source[:50], item_limit=1000, budget=MAX_PLAN_RESPONSE_CHARS // 2
    )
    bounded_operations, omitted_operations = _bounded_strings(
        operations[:100], item_limit=1000, budget=MAX_PLAN_RESPONSE_CHARS // 2
    )
    payload = {
        "plan_id": str(plan.get("plan_id")),
        "version": int(plan.get("version")),
        "plan_digest": _text(plan.get("digest"), limit=128),
        "current_state_fingerprint": _text(plan.get("state_fingerprint"), limit=256),
        "preconditions": preconditions,
        "operations": bounded_operations,
    }
    omitted_total = omitted_preconditions + omitted_operations
    if omitted_total:
        payload["truncated"] = True
        payload["omitted_count"] = omitted_total
    return payload


def adapt_apply_receipt(*, receipt: Mapping[str, Any], replayed: bool) -> dict[str, Any]:
    result = receipt.get("result") if isinstance(receipt.get("result"), Mapping) else {}
    processor_ids = result.get("processor_ids") if isinstance(result.get("processor_ids"), list) else []
    processor_id = result.get("processor_id") or (processor_ids[0] if processor_ids else None)
    payload: dict[str, Any] = {
        "plan_id": str(receipt.get("plan_id")),
        "plan_version": int(receipt.get("version")),
        "status": "already_applied" if replayed else "applied",
        "replayed": bool(replayed),
    }
    ai_instance_id = _uuid_text(result.get("ai_instance_id"))
    if ai_instance_id:
        payload["ai_instance_id"] = ai_instance_id
    normalized_processor_id = _uuid_text(processor_id)
    if normalized_processor_id:
        payload["processor_id"] = normalized_processor_id
    return payload


def bound_verification_result(
    value: Mapping[str, Any],
    *,
    budget: int = MAX_VERIFICATION_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fit a composite verification result within one structural response budget."""

    normalized = to_json_compatible(dict(value))
    payload = normalized if isinstance(normalized, dict) else {}
    if _serialized_chars(payload) <= budget:
        return payload

    checks = payload.get("checks") if isinstance(payload.get("checks"), list) else []
    for check in checks:
        if not isinstance(check, dict):
            continue
        test = check.get("test") if isinstance(check.get("test"), dict) else None
        if test is not None and isinstance(test.get("output_summary"), str):
            test["output_summary"] = test["output_summary"][:1_000]
        inspection = check.get("inspection") if isinstance(check.get("inspection"), dict) else None
        if inspection is not None:
            for field in (
                "description",
                "purpose",
                "graph_summary",
                "tags",
                "skill_names",
                "native_tool_names",
                "tool_names",
            ):
                inspection.pop(field, None)
        if isinstance(check.get("failure_reason"), str):
            check["failure_reason"] = check["failure_reason"][:1_000]

    omitted = int(payload.get("omitted_count") or 0)
    while checks and _serialized_chars(payload) > budget:
        checks.pop()
        omitted += 1
    payload["checks"] = checks
    payload["truncated"] = True
    payload["omitted_count"] = omitted
    return payload


def build_handshake_projection(
    *,
    manual: Mapping[str, Any],
    implementation_version: str,
    implementation_digest: str,
    filesystem_implementation_digest: str,
    handler_manifest_version: str,
    filesystem_handler_manifest_version: str,
    filesystem_contract_version: str,
    loaded_at: str,
    process_id: int,
    supported_actions: list[str] | tuple[str, ...] | set[str],
    supported_processor_fields: list[str] | tuple[str, ...] | set[str],
) -> dict[str, Any]:
    metadata = manual.get("metadata") if isinstance(manual, Mapping) else {}
    action_contract = metadata.get("action_contract") if isinstance(metadata, Mapping) else {}
    actions = action_contract.get("actions") if isinstance(action_contract, Mapping) else {}
    loaded_contract_actions = sorted(str(item)[:80] for item in actions if _text(item))
    loaded_contract_version = _text(manual.get("version"), limit=80)
    loaded_implementation_digest = _text(implementation_digest, limit=128)
    filesystem_digest = _text(filesystem_implementation_digest, limit=128)
    loaded_manifest_version = _text(handler_manifest_version, limit=80)
    filesystem_manifest_version = _text(filesystem_handler_manifest_version, limit=80)
    current_contract_version = _text(filesystem_contract_version, limit=80)
    restart_reasons: list[str] = []
    if loaded_implementation_digest != filesystem_digest:
        restart_reasons.append("implementation_digest_changed")
    if loaded_manifest_version != filesystem_manifest_version:
        restart_reasons.append("handler_manifest_version_changed")
    if loaded_contract_version != current_contract_version:
        restart_reasons.append("contract_version_changed")
    return {
        "contract_version": loaded_contract_version,
        "filesystem_contract_version": current_contract_version,
        "implementation_version": _text(implementation_version, limit=80),
        "implementation_digest": loaded_implementation_digest,
        "filesystem_implementation_digest": filesystem_digest,
        "implementation_digest_available": bool(loaded_implementation_digest and filesystem_digest),
        "implementation_digest_scope": "source_file",
        "handler_manifest_version": loaded_manifest_version,
        "filesystem_handler_manifest_version": filesystem_manifest_version,
        "loaded_at": _text(loaded_at, limit=80),
        "process_id": max(0, int(process_id)),
        "supported_actions": sorted(
            str(item)[:80] for item in supported_actions if _text(item)
        )[:20],
        "contract_actions": loaded_contract_actions[:20],
        "supported_processor_fields": sorted(
            str(item)[:120] for item in supported_processor_fields if _text(item)
        )[:50],
        "restart_required": bool(restart_reasons),
        "restart_reasons": restart_reasons,
    }


def adapt_workflow_receipt(workflow: Mapping[str, Any], *, replayed: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "idempotency_key": _text(workflow.get("idempotency_key"), limit=160),
        "request_digest": _text(workflow.get("request_digest"), limit=128),
        "stage": _text(workflow.get("stage"), limit=80) or "accepted",
        "mutation_state": _text(workflow.get("mutation_state"), limit=80) or "not_applied",
        "verification_state": _text(workflow.get("verification_state"), limit=80) or "not_started",
        "replayed": bool(replayed),
    }
    operation = workflow.get("operation") if isinstance(workflow.get("operation"), Mapping) else {}
    payload["operation"] = _text(operation.get("operation"), limit=40)
    plan = workflow.get("plan") if isinstance(workflow.get("plan"), Mapping) else None
    if plan is not None:
        payload["plan"] = adapt_plan_summary(plan)
    receipt = workflow.get("receipt") if isinstance(workflow.get("receipt"), Mapping) else None
    if receipt is not None:
        payload["receipt"] = adapt_apply_receipt(receipt=receipt, replayed=bool(workflow.get("apply_replayed")))
    verification = workflow.get("verification_result")
    if isinstance(verification, Mapping):
        payload["verification"] = bound_verification_result(verification)
    failure = workflow.get("failure") if isinstance(workflow.get("failure"), Mapping) else None
    if failure is not None:
        payload["failure"] = {
            "stage": _text(failure.get("stage"), limit=80),
            "code": _text(failure.get("code"), limit=120),
            "message": _text(failure.get("message"), limit=2000),
            "retryable": bool(failure.get("retryable", False)),
            "restart_required": bool(failure.get("restart_required", False)),
        }
    payload["continuation"] = {
        "action": "provision",
        "idempotency_key": payload["idempotency_key"],
        "request_digest": payload["request_digest"],
    }

    omitted = 0
    verification_payload = payload.get("verification") if isinstance(payload.get("verification"), dict) else None
    while (
        verification_payload is not None
        and isinstance(verification_payload.get("checks"), list)
        and verification_payload["checks"]
        and _serialized_chars(payload) > MAX_WORKFLOW_RESPONSE_CHARS
    ):
        verification_payload["checks"].pop()
        verification_payload["truncated"] = True
        verification_payload["omitted_count"] = int(verification_payload.get("omitted_count") or 0) + 1
        omitted += 1
    plan_payload = payload.get("plan") if isinstance(payload.get("plan"), dict) else None
    if plan_payload is not None and _serialized_chars(payload) > MAX_WORKFLOW_RESPONSE_CHARS:
        for field in ("preconditions", "operations"):
            values = plan_payload.get(field) if isinstance(plan_payload.get(field), list) else []
            omitted += len(values)
            plan_payload[field] = []
        plan_payload["truncated"] = True
        plan_payload["omitted_count"] = int(plan_payload.get("omitted_count") or 0) + omitted
    if omitted:
        payload["truncated"] = True
        payload["omitted_count"] = omitted
    return payload


def _smoke_output_summary(value: Any, *, limit: int) -> str:
    if isinstance(value, str):
        rendered = value
    else:
        try:
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            rendered = str(value)
    return rendered[:limit]


def adapt_smoke_execution_receipt(
    receipt: Any,
    *,
    max_output_chars: int | None,
) -> tuple[dict[str, Any], list[str]]:
    """Project the internal unified smoke receipt to the public UTCP allowlist."""

    if isinstance(receipt, Mapping):
        source = dict(receipt)
    else:
        as_dict = getattr(receipt, "as_dict", None)
        if not callable(as_dict):
            raise AIManagerRuntimeError(
                "The AI Manager smoke receipt is unavailable.",
                code="ai_manager_smoke_receipt_invalid",
            )
        source = as_dict()
    if not isinstance(source, Mapping):
        raise AIManagerRuntimeError(
            "The AI Manager smoke receipt is unavailable.",
            code="ai_manager_smoke_receipt_invalid",
        )

    session = source.get("session") if isinstance(source.get("session"), Mapping) else {}
    execution = source.get("execution") if isinstance(source.get("execution"), Mapping) else {}
    admission = source.get("admission") if isinstance(source.get("admission"), Mapping) else {}
    observation = source.get("observation") if isinstance(source.get("observation"), Mapping) else {}
    cancellation = source.get("cancellation") if isinstance(source.get("cancellation"), Mapping) else {}
    outcome = source.get("outcome") if isinstance(source.get("outcome"), Mapping) else {}

    outcome_kind = _text(outcome.get("kind"), limit=120).lower() or "failed"
    execution_status = _text(execution.get("status"), limit=120).lower()
    terminal = bool(execution.get("terminal", False))
    smoke_succeeded = bool(outcome.get("success", False))
    observer_timed_out = bool(observation.get("observer_timed_out", False))
    timed_out = bool(
        observer_timed_out
        or execution_status == "timeout"
        or "timeout" in outcome_kind
        or "deadline" in outcome_kind
    )
    cancelled = bool(
        execution_status == "interrupted"
        or _text(cancellation.get("terminal_status"), limit=120).lower() == "interrupted"
    )

    if cancelled:
        status = "cancelled"
    elif smoke_succeeded and execution_status == "completed":
        status = "completed"
    elif timed_out:
        status = "timed_out"
    else:
        status = "failed"

    public: dict[str, Any] = {
        "admission": "accepted" if admission.get("committed") is True else "denied",
        "status": status,
        "terminal": terminal,
        "timed_out": timed_out,
        "cancelled": cancelled,
    }
    output_limit = max(256, min(int(max_output_chars or 2_000), 20_000))
    if outcome.get("safe_final_output") is not None:
        public["output_summary"] = _smoke_output_summary(
            outcome.get("safe_final_output"),
            limit=output_limit,
        )
    if not smoke_succeeded:
        safe_error = outcome.get("safe_error") if isinstance(outcome.get("safe_error"), Mapping) else {}
        failure_reason = _text(safe_error.get("message"), limit=2_000)
        if not failure_reason:
            failure_reason = outcome_kind.replace("_", " ")[:2_000]
        public["failure_reason"] = failure_reason

    warnings: list[str] = []
    if session.get("retained") is True:
        warning = _text(session.get("retention_warning"), limit=1_000)
        if warning:
            warnings.append(warning)
    return public, warnings


def success_response(action: str, data: Mapping[str, Any], *, warnings: list[str] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"success": True, "action": action, "data": dict(data)}
    if warnings:
        payload["warnings"] = [str(item)[:1000] for item in warnings if _text(item)][:20]
    return payload


def error_response(action: str, error: Exception | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(error, AIManagerRuntimeError):
        code = error.code
        message = str(error)
        retryable = error.retryable
    elif isinstance(error, Mapping):
        code = _text(error.get("code") or error.get("error_code")) or "ai_manager_request_failed"
        message = _text(error.get("message") or error.get("error")) or "AI Manager request failed."
        retryable = bool(error.get("retryable", False))
    else:
        code = "ai_manager_internal_error"
        message = str(error) or type(error).__name__
        retryable = False
    return {
        "success": False,
        "action": action if action in _ACTIONS else "unknown",
        "error": {"code": code[:120], "message": message[:2000], "retryable": retryable},
    }


__all__ = [
    "AIManagerRuntimeError",
    "AI_MANAGER_ACTIONS",
    "CatalogPage",
    "adapt_apply_receipt",
    "adapt_inspection_projection",
    "check_processor_requirements",
    "adapt_workflow_receipt",
    "bound_verification_result",
    "build_handshake_projection",
    "adapt_plan_summary",
    "adapt_smoke_execution_receipt",
    "enforce_flat_action_contract",
    "unwrap_adaptive_kwargs",
    "error_response",
    "flatten_catalog_projection",
    "paginate_catalog_projection",
    "success_response",
]
