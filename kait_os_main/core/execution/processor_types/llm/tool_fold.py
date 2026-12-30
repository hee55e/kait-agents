"""Provider-neutral Tool Fold policy, stable proxy, and execution-local activation contracts."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator
from pydantic import ConfigDict, Field, create_model

from kait_os_main.core.common.canonical_json import CanonicalJsonError, canonical_json_bytes
from kait_os_main.core.common.content_digest import digest_hex, sha256_digest_of_bytes
from kait_os_main.core.common.secret_classifier import sanitize_url, scan_value
from kait_os_main.core.llm_direct.utils import project_tool_schema_for_callable
from kait_os_main.schemas.tool_fold import ToolExposurePolicy
from kait_os_main.tools.tool_registry_factory import StructuredTool
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

TOOL_FOLD_ENVELOPE_KEY = "__kait_tool_fold"
OBSERVABILITY_REDACTION_MARKER = "***REDACTED***"


class ToolFoldError(RuntimeError):
    """Fail-closed Tool Fold contract violation."""


@dataclass(frozen=True)
class CanonicalToolAuthority:
    name: str
    source_class: str
    source_identity: str
    callable_schema: dict[str, Any]
    schema_digest: str
    description: str
    # Optional model view derived from (never replacing) the full validation owner.
    model_callable_schema: dict[str, Any] | None = None

    @property
    def identity(self) -> str:
        return f"{self.source_class}:{self.source_identity}:{self.name}"


@dataclass(frozen=True)
class ToolFoldPlan:
    policy: ToolExposurePolicy
    policy_revision: str
    expanded_tools: tuple[Any, ...]
    folded_tools: tuple[Any, ...]
    authorities: dict[str, CanonicalToolAuthority]


@dataclass(frozen=True)
class ToolFoldPrincipal:
    user_id: str
    ai_instance_id: str
    session_id: str
    processor_id: str


def parse_tool_exposure_policy(config: dict[str, Any] | None) -> ToolExposurePolicy | None:
    if not isinstance(config, dict) or "tool_exposure_policy" not in config:
        return None
    raw = config.get("tool_exposure_policy")
    if not isinstance(raw, dict):
        raise ToolFoldError("tool_exposure_policy must be an object")
    try:
        return ToolExposurePolicy.model_validate(raw)
    except Exception as exc:
        raise ToolFoldError(f"invalid tool_exposure_policy: {exc}") from exc


def _canonical_json_bytes(value: Any) -> bytes:
    try:
        return canonical_json_bytes(value)
    except CanonicalJsonError as exc:
        raise ToolFoldError("Tool Fold contract value must be canonical JSON") from exc


def _digest_json(value: Any) -> str:
    """Bare-hex schema digest (the stored ``schema_digest`` form)."""

    return digest_hex(sha256_digest_of_bytes(_canonical_json_bytes(value)))


def policy_revision(policy: ToolExposurePolicy) -> str:
    """Return the backend-derived normalized policy fingerprint."""
    return policy.policy_revision


def _sanitize_schema_node(value: Any, *, depth: int = 0) -> Any:
    if depth > 32:
        raise ToolFoldError("callable schema nesting exceeds Tool Fold limit")
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key in sorted(value):
            if str(key).startswith("x-kait-") or str(key).startswith("_"):
                continue
            cleaned[str(key)] = _sanitize_schema_node(value[key], depth=depth + 1)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_schema_node(item, depth=depth + 1) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ToolFoldError(f"unsupported callable schema value: {type(value).__name__}")


def sanitized_callable_schema(manual: dict[str, Any], *, max_schema_bytes: int) -> dict[str, Any]:
    inputs = manual.get("inputs") or manual.get("parameters") or {
        "type": "object",
        "properties": {},
        "required": [],
    }
    if not isinstance(inputs, dict):
        raise ToolFoldError("canonical tool inputs must be an object schema")
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    projected = project_tool_schema_for_callable(
        clone_json_value(inputs),
        action_contract=metadata.get("action_contract"),
    )
    if not isinstance(projected, dict):
        raise ToolFoldError("canonical callable schema projection must be an object")
    sanitized = _sanitize_schema_node(projected)
    if sanitized.get("type") not in (None, "object"):
        raise ToolFoldError("canonical callable schema root must be an object")
    sanitized.setdefault("type", "object")
    sanitized.setdefault("properties", {})
    serialized = _canonical_json_bytes(sanitized)
    if len(serialized) > max_schema_bytes:
        raise ToolFoldError("canonical callable schema exceeds Tool Fold policy limit")
    return sanitized


def _is_package_category_manual(manual: dict[str, Any]) -> bool:
    file_path = manual.get("_file_path")
    if not file_path:
        return False
    try:
        categories_root = (Path(__file__).resolve().parents[4] / "utcp" / "categories").resolve()
        Path(str(file_path)).resolve().relative_to(categories_root)
        return True
    except (OSError, ValueError):
        return False


def _is_trusted_system_ref(manual: dict[str, Any]) -> bool:
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    return (
        metadata.get("system_tool_ref") is True
        and bool(str(manual.get("_tool_id") or "").strip())
        and _is_package_category_manual(manual)
    )


def connector_key_for_manual(manual: dict[str, Any]) -> str:
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    return str(metadata.get("connector_id") or "").strip()


def binding_default_for_manual(manual: dict[str, Any]) -> str:
    """Map authoritative manual provenance to the policy's native/external axis."""
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    connector_type = str(metadata.get("connector_type") or "").strip().lower()
    source = str(manual.get("_source") or "").strip().lower()
    if connector_type == "native":
        return "native"
    if connector_type or source == "user_tool" or _is_trusted_system_ref(manual):
        return "external"
    return "native" if _is_package_category_manual(manual) else "external"


def resolve_effective_exposure(
    policy: ToolExposurePolicy,
    *,
    tool_name: str,
    manual: dict[str, Any],
) -> str:
    override = policy.tool_overrides.get(tool_name, "inherit")
    if override in {"expanded", "folded"}:
        return override

    connector_key = connector_key_for_manual(manual)
    connector_default = policy.connector_defaults.get(connector_key) if connector_key else None
    if connector_default in {"expanded", "folded"}:
        return connector_default

    if tool_name in policy.compatibility_expanded_tools:
        return "expanded"

    return getattr(policy.binding_defaults, binding_default_for_manual(manual))


def canonical_manual_authority(
    name: str,
    manual: dict[str, Any],
    *,
    policy: ToolExposurePolicy,
) -> CanonicalToolAuthority:
    canonical_name = str(manual.get("name") or name or "").strip()
    if not canonical_name:
        raise ToolFoldError("canonical manual requires a tool name")
    schema = sanitized_callable_schema(manual, max_schema_bytes=policy.max_schema_bytes)
    source = str(manual.get("_source") or "request_custom").strip()
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    if _is_trusted_system_ref(manual):
        source_class = "trusted_system_ref"
        source_identity = ":".join(
            filter(
                None,
                [
                    str(manual.get("_tool_id") or "").strip(),
                    str(metadata.get("connector_id") or "").strip(),
                    str(Path(str(manual.get("_file_path"))).resolve()),
                    canonical_name,
                ],
            )
        )
    elif _is_package_category_manual(manual):
        source_class = "package_category"
        source_identity = str(Path(str(manual.get("_file_path"))).resolve())
    elif source == "user_tool":
        source_class = "user_tool"
        source_identity = str(manual.get("_tool_id") or "").strip()
        if not source_identity:
            raise ToolFoldError(f"user tool '{canonical_name}' lacks durable row identity")
    else:
        source_class = source or "request_custom"
        source_identity = str(
            manual.get("_tool_id")
            or manual.get("_file_path")
            or metadata.get("connector_id")
            or ""
        ).strip()
        if not source_identity:
            raise ToolFoldError(
                f"tool '{canonical_name}' has no fresh authoritative source identity for Tool Fold redemption"
            )
    raw_description = str(manual.get("description") or f"UTCP tool: {canonical_name}")
    # Clip at a word boundary and mark the cut. A bare slice silently removed the
    # tail of the Computer Use manual mid-word, so the folded model never saw its
    # screen()/clickScreen()/moveRelative guidance or the "never a host fallback"
    # scoping. A visible ellipsis makes any future overflow diagnosable.
    limit = policy.max_description_chars
    if len(raw_description) > limit:
        clipped = raw_description[: limit - 1].rsplit(" ", 1)[0].rstrip()
        description = (clipped or raw_description[: limit - 1].rstrip()) + "…"
    else:
        description = raw_description
    return CanonicalToolAuthority(
        name=canonical_name,
        source_class=source_class,
        source_identity=source_identity,
        callable_schema=schema,
        schema_digest=_digest_json(schema),
        description=description,
        model_callable_schema=_model_activation_schema(manual, schema),
    )


def _model_activation_schema(manual: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any] | None:
    """Native CU's code-first view derives branches from its authoritative schema.

    The tool name, binding, execution authority and legacy validator do not change.
    No second manually maintained request grammar is introduced.
    """
    provider = manual.get("tool_provider") or {}
    if not (
        manual.get("name") == "computer_use"
        and provider.get("provider_type") == "native"
        and provider.get("module") == "tools.handlers.computer_use.windows_native.manager"
        and provider.get("function") == "computer_use"
    ):
        return None
    actions = {"run", "reset", "end", "status"}
    branches = [clone_json_value(branch) for branch in schema.get("oneOf", [])
                if set(branch.get("properties", {}).get("action", {}).get("enum", [])) <= actions
                and branch.get("properties", {}).get("action", {}).get("enum")]
    found = {action for branch in branches for action in branch["properties"]["action"]["enum"]}
    if found != actions:
        raise ToolFoldError("Computer Use code-first branches are incomplete")
    names = {name for branch in branches for name in branch["properties"]}
    properties = {name: clone_json_value(spec) for name, spec in schema.get("properties", {}).items() if name in names}
    properties["action"]["enum"] = [a for a in properties["action"]["enum"] if a in actions]
    return {"type": "object", "properties": properties, "required": ["action"], "oneOf": branches}


def build_fold_projection(authority: CanonicalToolAuthority) -> StructuredTool:
    """Build an ephemeral same-name provider projection; never register it."""
    raw_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            TOOL_FOLD_ENVELOPE_KEY: {
                "type": "object",
                "additionalProperties": False,
                "required": ["operation"],
                "properties": {
                    "operation": {"type": "string", "enum": ["activate", "execute"]},
                    "arguments": {"type": "object"},
                },
            }
        },
        "required": [TOOL_FOLD_ENVELOPE_KEY],
    }
    args_model = create_model(
        f"{authority.name}_ToolFoldArgs",
        tool_fold=(
            dict[str, Any],
            Field(..., alias=TOOL_FOLD_ENVELOPE_KEY),
        ),
        __config__=ConfigDict(extra="forbid", populate_by_name=True),
    )
    return StructuredTool(
        name=authority.name,
        description=(
            "Use operation='activate' to receive this tool's sanitized callable schema, then use "
            "operation='execute' with canonical arguments in this execution, subject to authority revocation. No receipt "
            "is required. Activation may share a finalized parallel tool-call batch with other calls, "
            "including an execute call for this same tool."
        ),
        args_schema=args_model,
        raw_schema=raw_schema,
    )


def build_tool_fold_plan(
    *,
    tools: list[Any],
    manuals: dict[str, dict[str, Any]],
    policy: ToolExposurePolicy,
) -> ToolFoldPlan:
    expanded: list[Any] = []
    folded: list[Any] = []
    authorities: dict[str, CanonicalToolAuthority] = {}
    for tool in tools:
        name = str(getattr(tool, "name", "") or "").strip()
        manual = manuals.get(name)
        if not name or not isinstance(manual, dict):
            raise ToolFoldError(f"canonical manual unavailable for resolved tool '{name or 'unknown'}'")
        authority = canonical_manual_authority(name, manual, policy=policy)
        if resolve_effective_exposure(policy, tool_name=name, manual=manual) == "expanded":
            expanded.append(tool)
        else:
            if len(folded) >= policy.max_folded_tools:
                raise ToolFoldError("folded tool count exceeds Tool Fold policy limit")
            folded.append(build_fold_projection(authority))
            authorities[name] = authority
    return ToolFoldPlan(
        policy=policy,
        policy_revision=policy_revision(policy),
        expanded_tools=tuple(expanded),
        folded_tools=tuple(folded),
        authorities=authorities,
    )


def is_fold_envelope(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get(TOOL_FOLD_ENVELOPE_KEY), dict)


def parse_fold_envelope(value: Any) -> dict[str, Any]:
    if not is_fold_envelope(value):
        raise ToolFoldError("folded tool call requires the Tool Fold envelope")
    envelope = value[TOOL_FOLD_ENVELOPE_KEY]
    operation = str(envelope.get("operation") or "").strip().lower()
    if operation not in {"activate", "execute"}:
        raise ToolFoldError("Tool Fold operation must be activate or execute")
    if operation == "activate":
        if set(envelope) != {"operation"}:
            raise ToolFoldError("activation accepts no canonical arguments")
        return {"operation": operation}
    if set(envelope) != {"operation", "arguments"}:
        raise ToolFoldError("execution accepts exactly operation and arguments")
    arguments = envelope.get("arguments")
    if not isinstance(arguments, dict):
        raise ToolFoldError("Tool Fold execution arguments must be an object")
    return {"operation": operation, "arguments": clone_json_value(arguments)}


def parse_fold_tool_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return clone_json_value(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ToolFoldError("folded tool arguments must be valid JSON") from exc
        if isinstance(parsed, dict):
            return parsed
    raise ToolFoldError("folded tool arguments must be an object")


_MAX_SCHEMA_HINT_DEPTH = 4


def _resolve_local_ref(root: Any, ref: str) -> Any:
    """Resolve a local ``#/...`` JSON pointer against ``root``."""
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    node = root
    for raw in ref[2:].split("/"):
        if not isinstance(node, dict):
            return None
        key = raw.replace("~1", "/").replace("~0", "~")
        if key not in node:
            return None
        node = node[key]
    return node


def _declared_property_paths(
    root: Any,
    node: Any,
    field: str,
    *,
    prefix: str = "",
    depth: int = 0,
    seen: frozenset[str] = frozenset(),
) -> list[str]:
    """Return dotted paths where ``field`` is declared *below* the root object.

    Top-level declarations are excluded: only nested owners are interesting here,
    because a top-level field would already have validated.
    """
    if depth > _MAX_SCHEMA_HINT_DEPTH or not isinstance(node, dict):
        return []
    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref in seen:
            return []
        return _declared_property_paths(
            root,
            _resolve_local_ref(root, ref),
            field,
            prefix=prefix,
            depth=depth + 1,
            seen=seen | {ref},
        )
    found: list[str] = []
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, child in properties.items():
            path = f"{prefix}.{name}" if prefix else name
            if prefix and name == field:
                found.append(path)
            found.extend(
                _declared_property_paths(root, child, field, prefix=path, depth=depth + 1, seen=seen)
            )
    items = node.get("items")
    if isinstance(items, dict):
        found.extend(
            _declared_property_paths(root, items, field, prefix=prefix, depth=depth + 1, seen=seen)
        )
    return found


def _additional_property_guidance(
    authority: CanonicalToolAuthority,
    arguments: dict[str, Any],
    error: Any,
) -> str:
    """Explain where a rejected top-level argument is actually declared.

    The bare jsonschema message ("Additional properties are not allowed") tells the
    caller the argument is wrong but not where it belongs. When the field is a
    nested property of a declared object, naming that path turns a dead end into a
    one-step correction.
    """
    if getattr(error, "validator", None) != "additionalProperties":
        return ""
    schema = authority.callable_schema if isinstance(authority.callable_schema, dict) else {}
    declared = schema.get("properties")
    declared_names = set(declared) if isinstance(declared, dict) else set()
    hints: list[str] = []
    for key in arguments:
        if key in declared_names:
            continue
        paths = [p for p in _declared_property_paths(schema, schema, key) if p]
        if paths:
            hints.append(f"'{key}' is declared inside '{paths[0]}'; pass it as {paths[0]}")
        if len(hints) >= 3:
            break
    return "; ".join(hints)


def validate_canonical_arguments(authority: CanonicalToolAuthority, arguments: dict[str, Any]) -> None:
    try:
        validator = Draft202012Validator(authority.callable_schema)
        errors = sorted(validator.iter_errors(arguments), key=lambda error: list(error.absolute_path))
    except Exception as exc:
        raise ToolFoldError("canonical callable schema validation could not be initialized") from exc
    if not errors:
        return
    first = errors[0]
    path = ".".join(str(part) for part in first.absolute_path)
    location = f" at '{path}'" if path else ""
    guidance = _additional_property_guidance(authority, arguments, first)
    suffix = f" ({guidance})" if guidance else ""
    raise ToolFoldError(f"canonical tool arguments failed validation{location}: {first.message}{suffix}")


async def _load_fresh_canonical_manual(
    db: Any,
    *,
    user_id: UUID,
    authority: CanonicalToolAuthority,
) -> dict[str, Any]:
    if authority.source_class in {"user_tool", "trusted_system_ref"}:
        from kait_os_main.tools.tool_registry_request import load_fresh_db_user_tool_manuals_for_names

        manuals = await load_fresh_db_user_tool_manuals_for_names(
            db,
            user_id,
            [authority.name],
        )
        manual = manuals.get(authority.name)
        if not isinstance(manual, dict):
            raise ToolFoldError("canonical user/connector tool is no longer active")
        return manual

    if authority.source_identity and not authority.source_identity.startswith("ephemeral:"):
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        lazy_registry._ensure_initialized()
        resolved_name = lazy_registry.resolve_tool_name(authority.name) or authority.name
        metadata = (lazy_registry.metadata_registry or {}).get(resolved_name)
        current_path = str(Path(str(getattr(metadata, "file_path", "") or "")).resolve()) if metadata else ""
        if not current_path or current_path != authority.source_identity:
            raise ToolFoldError("canonical package/manual identity changed")
        manual = lazy_registry.load_implementation(resolved_name)
        if isinstance(manual, dict):
            return clone_json_value(manual)

    raise ToolFoldError("fresh authoritative canonical manual lookup is unavailable")


async def revalidate_fresh_tool_authority(
    db: Any,
    *,
    principal: ToolFoldPrincipal,
    bound_plan: ToolFoldPlan,
    tool_name: str,
    narrowing: Any = None,
) -> CanonicalToolAuthority:
    if db is None:
        raise ToolFoldError("fresh authoritative processor lookup is unavailable")
    try:
        processor_id = UUID(principal.processor_id)
        user_id = UUID(principal.user_id)
    except (TypeError, ValueError) as exc:
        raise ToolFoldError("Tool Fold principal identity is invalid") from exc

    from kait_os_main.crud.ai.crud_cognitive_architecture import get_processor_unit
    from kait_os_main.tools.allowed_tools import is_tool_name_allowed, resolve_processor_hard_bound_tool_names

    current_processor = await get_processor_unit(db, processor_id)
    if current_processor is None:
        raise ToolFoldError("current processor is unavailable")
    if str(getattr(current_processor, "user_id", "") or "") != principal.user_id:
        raise ToolFoldError("current processor principal mismatch")

    current_policy = parse_tool_exposure_policy(getattr(current_processor, "config", None))
    if current_policy is None:
        raise ToolFoldError("Tool Fold policy is no longer active")
    current_policy_revision = policy_revision(current_policy)
    if current_policy_revision != bound_plan.policy_revision:
        raise ToolFoldError("Tool Fold policy revision changed")

    current_allowed = resolve_processor_hard_bound_tool_names(current_processor)
    if not is_tool_name_allowed(tool_name, current_allowed):
        raise ToolFoldError("canonical tool is no longer bound to the processor")
    if narrowing is not None and not narrowing.admits(tool_name):
        # The fresh row is the *parent's* authority. A subagent worker redeems
        # only inside its server-owned narrowing, never the parent's full set.
        raise ToolFoldError("canonical tool is outside the server-owned tool narrowing")

    bound_authority = bound_plan.authorities.get(tool_name)
    if bound_authority is None:
        raise ToolFoldError("tool is not part of the bound Tool Fold plan")
    current_manual = await _load_fresh_canonical_manual(
        db,
        user_id=user_id,
        authority=bound_authority,
    )
    if resolve_effective_exposure(current_policy, tool_name=tool_name, manual=current_manual) != "folded":
        raise ToolFoldError("canonical tool exposure class changed")
    current_authority = canonical_manual_authority(tool_name, current_manual, policy=current_policy)
    if current_authority.identity != bound_authority.identity:
        raise ToolFoldError("canonical manual identity changed")
    if current_authority.schema_digest != bound_authority.schema_digest:
        raise ToolFoldError("canonical callable schema changed")
    return current_authority


def folded_tool_names(processor: Any) -> set[str]:
    """Return the request-bound folded names without consulting a mutable registry."""
    plan = getattr(processor, "tool_fold_plan", None)
    authorities = getattr(plan, "authorities", None)
    if not isinstance(authorities, dict):
        return set()
    return {str(name).strip() for name in authorities if str(name).strip()}


def tool_call_name(tool_call: Any) -> str:
    if not isinstance(tool_call, dict):
        return ""
    name = tool_call.get("original_name") or tool_call.get("name") or tool_call.get("tool_name")
    if not name and isinstance(tool_call.get("function"), dict):
        name = tool_call["function"].get("name")
    return str(name or "").strip()


def tool_call_id(tool_call: Any) -> str:
    if not isinstance(tool_call, dict):
        return ""
    value = (
        tool_call.get("id")
        or tool_call.get("call_id")
        or tool_call.get("tool_call_id")
        or tool_call.get("tool_use_id")
    )
    return str(value or "").strip()


def tool_call_arguments(tool_call: Any) -> Any:
    if not isinstance(tool_call, dict):
        return None
    if "args" in tool_call:
        return tool_call.get("args")
    function_payload = tool_call.get("function")
    if isinstance(function_payload, dict):
        return function_payload.get("arguments")
    return tool_call.get("arguments")


def replace_tool_call_arguments(tool_call: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """Replace provider-shaped arguments while preserving the finalized call identity."""
    replaced = clone_json_value(tool_call)
    if not isinstance(replaced, dict):
        raise ToolFoldError("finalized tool call must be an object")
    if isinstance(replaced.get("function"), dict):
        function_payload = dict(replaced["function"])
        current = function_payload.get("arguments")
        function_payload["arguments"] = (
            json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if isinstance(current, str)
            else clone_json_value(arguments)
        )
        replaced["function"] = function_payload
    if "args" in replaced or not isinstance(replaced.get("function"), dict):
        replaced["args"] = clone_json_value(arguments)
    if "arguments" in replaced:
        replaced["arguments"] = clone_json_value(arguments)
    return replaced


def _scrub_observable_text(text: str) -> str:
    """Remove credential values from one string while keeping its readable shape."""
    try:
        scrubbed, _ = sanitize_url(text)
        hits = scan_value(scrubbed)
    except Exception:  # noqa: BLE001 - observability must never leak on classifier failure
        logger.warning("tool fold observability redaction failed; value withheld", exc_info=True)
        return OBSERVABILITY_REDACTION_MARKER
    if not hits:
        return scrubbed
    parts: list[str] = []
    cursor = 0
    for hit in sorted(hits, key=lambda item: (item.start, item.end)):
        if hit.start < cursor:
            continue
        parts.append(scrubbed[cursor : hit.start])
        parts.append(OBSERVABILITY_REDACTION_MARKER)
        cursor = hit.end
    parts.append(scrubbed[cursor:])
    return "".join(parts)


def _scrub_observable_value(value: Any) -> Any:
    """Scrub credential values in place-preserving fashion; keys and structure survive."""
    if isinstance(value, str):
        return _scrub_observable_text(value)
    if isinstance(value, list):
        return [_scrub_observable_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_observable_value(item) for key, item in value.items()}
    return value


def _redacted_fold_envelope(envelope: Any) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        return {"redacted": True}
    return _scrub_observable_value(envelope)


def sanitize_tool_fold_value_for_observability(value: Any) -> Any:
    """Normalize Tool Fold envelopes for logs, events, and durable history."""
    if isinstance(value, list):
        return [sanitize_tool_fold_value_for_observability(item) for item in value]
    if not isinstance(value, dict):
        return _scrub_observable_value(value)
    projected: dict[str, Any] = {}
    for key, item in value.items():
        if key == TOOL_FOLD_ENVELOPE_KEY:
            projected[key] = _redacted_fold_envelope(item)
        else:
            projected[key] = sanitize_tool_fold_value_for_observability(item)
    return projected


def sanitize_fold_tool_call_for_observability(
    tool_call: Any,
    *,
    folded_names: set[str] | None = None,
) -> Any:
    if not isinstance(tool_call, dict):
        return sanitize_tool_fold_value_for_observability(tool_call)
    name = tool_call_name(tool_call)
    projected = clone_json_value(tool_call)
    if folded_names is not None and name not in folded_names:
        return sanitize_tool_fold_value_for_observability(projected)
    arguments = tool_call_arguments(projected)
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError:
            parsed = {TOOL_FOLD_ENVELOPE_KEY: {"redacted": True}}
        sanitized = sanitize_tool_fold_value_for_observability(parsed)
    else:
        sanitized = sanitize_tool_fold_value_for_observability(arguments)
    if not isinstance(sanitized, dict):
        sanitized = {TOOL_FOLD_ENVELOPE_KEY: {"redacted": True}}
    return replace_tool_call_arguments(projected, sanitized)


def sanitize_fold_content_for_observability(
    content: Any,
    *,
    folded_names: set[str] | None = None,
) -> Any:
    """Sanitize provider-native tool-use blocks and any nested fold envelope."""
    if isinstance(content, list):
        return [sanitize_fold_content_for_observability(item, folded_names=folded_names) for item in content]
    if not isinstance(content, dict):
        return content
    projected = clone_json_value(content)
    part_type = str(projected.get("type") or "").strip().lower()
    name = str(projected.get("name") or projected.get("tool_name") or "").strip()
    if part_type in {"tool_use", "tool_call", "function_call"} and (
        folded_names is None or name in folded_names
    ):
        for key in ("input", "args", "arguments"):
            if key not in projected:
                continue
            raw = projected.get(key)
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError:
                    raw = {TOOL_FOLD_ENVELOPE_KEY: {"redacted": True}}
            projected[key] = sanitize_tool_fold_value_for_observability(raw)
    return sanitize_tool_fold_value_for_observability(projected)


def _large_schema_argument_index(schema: dict[str, Any]) -> dict[str, Any]:
    """Index canonical names before a large schema can be middle-truncated.

    This is discovery, not a second schema or permission grant. No descriptions,
    defaults or secret values are copied; complete validation remains canonical.
    """
    if len(json.dumps(schema, ensure_ascii=False)) < 8000:
        return {}
    def resolve(spec: Any) -> dict[str, Any]:
        # Only JSON Pointer refs into this schema; never fetch external schemas.
        seen: set[str] = set()
        for _ in range(16):
            if not isinstance(spec, dict):
                return {}
            ref = spec.get('$ref')
            if ref is None:
                return spec
            if not isinstance(ref, str) or not ref.startswith('#/') or ref in seen:
                return {}
            seen.add(ref)
            target: Any = schema
            for part in ref[2:].split('/'):
                key = part.replace('~1', '/').replace('~0', '~')
                target = target.get(key) if isinstance(target, dict) else None
            if not isinstance(target, dict):
                return {}
            spec = {**target, **{key: value for key, value in spec.items() if key != '$ref'}}
        return {}

    def summarize(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
        parameters: dict[str, str] = {}
        for name, raw in list(properties.items())[:100]:
            spec = resolve(raw)
            kind = spec.get('type', 'schema')
            if kind == 'array':
                kind = f"array[{resolve(spec.get('items')).get('type', 'schema')}]"
            parameters[str(name)] = str(kind)
        action = resolve(properties.get('action'))
        actions = [action['const']] if 'const' in action else action.get('enum', [])
        return {
            'required': required,
            'actions': [value for value in actions if isinstance(value, str)][:100]
            if isinstance(actions, list) else [],
            'parameters': parameters,
            'omitted_parameter_count': max(0, len(properties) - 100),
        }

    root = resolve(schema)
    properties = root.get('properties')
    properties = properties if isinstance(properties, dict) else {}
    required = root.get('required')
    required = [name for name in required if isinstance(name, str)] if isinstance(required, list) else []
    index = summarize(properties, required)
    branches: list[dict[str, Any]] = []
    remaining = 256
    truncated = False

    def visit(node: Any, inherited: dict[str, Any], required: list[str], depth: int) -> None:
        nonlocal remaining, truncated
        if remaining <= 0 or depth > 16 or len(branches) >= 100:
            truncated = True
            return
        remaining -= 1
        node = resolve(node)
        if not node:
            return
        local = node.get('properties')
        # A closed branch cannot inherit unrelated root parameters. Root
        # properties describe the union, not fields admitted by every action.
        merged = {} if node.get('additionalProperties') is False else dict(inherited)
        if isinstance(local, dict):
            merged.update(local)
            # A branch's const/enum often refines a typed root discriminator.
            if isinstance(inherited.get('action'), dict) and isinstance(local.get('action'), dict):
                merged['action'] = {**resolve(inherited['action']), **resolve(local['action'])}
        local_required = node.get('required')
        required = list(dict.fromkeys(required + (
            [name for name in local_required if isinstance(name, str)]
            if isinstance(local_required, list) else []
        )))
        alternatives = [branch for key in ('oneOf', 'anyOf')
                        if isinstance(node.get(key), list) for branch in node[key]]
        if alternatives:
            for branch in alternatives:
                if remaining <= 0 or len(branches) >= 100:
                    truncated = True
                    break
                visit(branch, merged, required, depth + 1)
        else:
            summary = summarize(merged, required)
            if summary['actions']:
                branches.append(summary)

    if any(isinstance(root.get(key), list) for key in ('oneOf', 'anyOf')):
        visit(root, {}, [], 0)
        index['action_branches'] = branches
        if truncated:
            index['action_branches_truncated'] = True
    if not properties and not branches:
        return {}
    index['note'] = 'Canonical names/types only; consult callable_schema for action constraints. This index does not grant authority.'
    return {'argument_index': index}


def build_activation_public_result(authority: CanonicalToolAuthority) -> dict[str, Any]:
    """Return the canonical schema for receipt-free in-execution proxy execution."""
    model_schema = authority.model_callable_schema or authority.callable_schema
    return {
        "success": True,
        "status": "activated",
        "tool_name": authority.name,
        "description": authority.description,
        **_large_schema_argument_index(model_schema),
        "callable_schema": clone_json_value(model_schema),
        **({"compatibility": "Typed actions remain executable and fully validated. Use tool_manager action=info with tool_name set to this tool only when the full legacy grammar is needed."}
           if authority.model_callable_schema is not None else {}),
        "schema_revision": authority.schema_digest,
        "execution_scope": "current_execution",
        "authority_lifecycle": (
            "Activation is not a permission grant: every execute revalidates binding, policy, source and schema. "
            "Changes can revoke activation before this execution ends. Do not retry after a non-retryable "
            "authority rejection; resume only in a fresh execution after the authoritative configuration is stable."
        ),
        "next_call": {
            "operation": "execute",
            "arguments": "Use the callable_schema above.",
        },
    }
