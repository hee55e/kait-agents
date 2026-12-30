"""Authenticated, transport-neutral management operations. No ambient principal or URL tunnel.

Discovery imports no SDK/backend. CLI and MCP supply an authenticated SDK client;
HTTP ownership and runtime policy remain authoritative, not MCP annotations.
"""
from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

VERSION = "kait.management.v1"
ROOT = Path(__file__).resolve().parent
TEXT = {"type": "string", "minLength": 1}
UUID = {**TEXT, "format": "uuid"}
OBJ = {"type": "object"}
BOOL = {"type": "boolean"}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 1000}
SKIP = {"type": "integer", "minimum": 0}
OUTPUT_SCHEMA = {"type": "object", "required": ["schema", "success", "operation"],
    "properties": {"schema": {"const": VERSION}, "success": BOOL, "operation": {"type": "string"},
                   "data": {}, "error": {"type": "object", "required": ["code", "message"],
                   "properties": {"code": TEXT, "message": TEXT}, "additionalProperties": False}},
    "additionalProperties": False}


def object_schema(properties: dict, required: tuple | list = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


@dataclass(frozen=True)
class Operation:
    name: str
    description: str
    input_schema: dict
    resource: str = ""
    method: str = ""
    model_fields: tuple[tuple[str, str], ...] = ()
    tool: str = ""
    action: str = ""
    destructive: bool = False
    read_only: bool = True
    endpoint: str = ""
    http_method: str = ""
    body_fields: tuple[str, ...] = ()
    bulk: bool = False

    def discovery(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": copy.deepcopy(self.input_schema), "outputSchema": copy.deepcopy(OUTPUT_SCHEMA),
                "annotations": {"readOnlyHint": self.read_only, "destructiveHint": self.destructive,
                                "idempotentHint": False}, "confirmation_required": self.destructive}


_REGISTRY: dict[str, Operation] = {}
_MODEL_SCHEMAS = json.loads((ROOT / "ai_management_schemas.json").read_text(encoding="utf-8"))


def _prune_defs(schema: dict) -> None:
    definitions = schema.pop("$defs", {})
    needed = set()
    def visit(value):
        if isinstance(value, dict):
            ref = value.get("$ref", "")
            if ref.startswith("#/$defs/"):
                key = ref.split("/")[-1]
                if key not in needed:
                    needed.add(key)
                    visit(definitions.get(key, {}))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(schema)
    if needed:
        schema["$defs"] = {key: definitions[key] for key in sorted(needed)}


def _add(op: Operation) -> None:
    if op.name in _REGISTRY:
        raise ValueError("Duplicate management operation")
    _REGISTRY[op.name] = op


def _sdk(name, resource, method, props=None, required=(), *, models=(), write=False, delete=False, description=""):
    schema = object_schema(copy.deepcopy(props or {}), required)
    for field, model in models:
        nested = copy.deepcopy(_MODEL_SCHEMAS[model])
        for key, definition in nested.pop("$defs", {}).items():
            schema.setdefault("$defs", {})[key] = definition
        schema["properties"][field] = nested
    _add(Operation(name, description or f"Authenticated SDK owner: {resource}.{method}.",
                   schema, resource, method, models,
                   destructive=delete, read_only=not write and not delete))


def _tool_operations() -> None:
    sources = {
        "ai": ("ai_manager", "ai_os_runtime/ai_builder/ai_manager/ai_manager.json",
               ("catalog", "plan", "apply", "inspect", "test", "handshake", "provision", "verify")),
        "tool": ("tool_manager", "ai_os_runtime/toolsmith/core/tool_manager.json",
                 ("list", "categories", "tree", "info", "bind", "unbind", "delete", "check_env", "env_keys", "processor_tools")),
        "skill": ("skill_manage", "ai_os_runtime/skills/skill_manage.json",
                  ("search", "bind", "unbind", "create", "upsert", "inspect", "approve", "install")),
        "connector": ("connector_tools", "ai_os_runtime/toolsmith/core/connector_tools.json", ("list", "inspect", "bind", "unbind")),
    }
    reads = {"catalog", "inspect", "list", "search", "info", "tree", "categories", "handshake", "check_env", "env_keys", "processor_tools"}
    for prefix, (tool, path, actions) in sources.items():
        manifest = json.loads((ROOT / "utcp/categories" / path).read_text(encoding="utf-8"))
        contracts = manifest.get("metadata", {}).get("action_contract", {}).get("actions", {})
        for action in actions:
            schema = copy.deepcopy(manifest["inputs"])
            schema["properties"].pop("action", None)
            branch = contracts.get(action)
            if branch is not None:
                fields = set(branch.get("fields", []))
                schema["properties"] = {k: v for k, v in schema["properties"].items() if k in fields}
                schema["required"] = branch.get("required", [])
            else:
                schema["required"] = [k for k in schema.get("required", []) if k != "action"]
            schema["additionalProperties"] = False
            _prune_defs(schema)
            _add(Operation(f"{prefix}.{action}", (branch or {}).get("description", f"{tool} {action}; owner validates action-specific requirements."),
                           schema, tool=tool, action=action, read_only=action in reads, destructive=action == "delete"))


_tool_operations()
_add(Operation("ai.create-unverified", "Create without executing a model: canonical plan/apply/inspect. No provision smoke or provision idempotency claim.",
               copy.deepcopy(_REGISTRY["ai.plan"].input_schema), method="compose_create", read_only=False))
for prefix, resource, ident in [("ai", "ai_instances", "ai_instance_id"), ("processor", "processors", "processor_id"), ("filter", "filters", "filter_id")]:
    _sdk(f"{prefix}.list", resource, "list", {} if prefix == "filter" else {"skip": SKIP, "limit": LIMIT})
    _sdk(f"{prefix}.get", resource, "get", {ident: UUID}, (ident,))
    _sdk(f"{prefix}.delete", resource, "delete", {ident: UUID}, (ident,), delete=True)
_sdk("ai.export", "ai_instances", "export", {"ai_instance_id": UUID}, ("ai_instance_id",))
_sdk("ai.with-processors", "ai_instances", "get_with_processors", {"ai_instance_id": UUID}, ("ai_instance_id",))
_sdk("ai.update-profile", "ai_instances", "update", {"ai_instance_id": UUID, "updates": OBJ}, ("ai_instance_id", "updates"),
     models=(("updates", "AIInstanceUpdate"),), write=True)
for command, method in [("import", "import_instance"), ("validate-import", "validate_import")]:
    _sdk(f"ai.{command}", "ai_instances", method, {"import_data": OBJ}, ("import_data",), write=command == "import")
_sdk("processor.create", "processors", "create", {"processor": OBJ}, ("processor",), models=(("processor", "ProcessorUnitCreate"),), write=True)
_sdk("processor.update", "processors", "update", {"processor_id": UUID, "updates": OBJ}, ("processor_id", "updates"),
     models=(("updates", "ProcessorUnitUpdate"),), write=True,
     description="Processor owner update. Config uses model/provider/auth_mode/reasoning: {effort: ...}; never model_name/provider_name.")
_sdk("processor.types", "processors", "list_types")
_sdk("processor.type-schema", "processors", "get_type_manifest", {"type_name": TEXT}, ("type_name",))
for command, method, extra, required in [
    ("list", "list_config_presets", {}, ()),
    ("create", "create_config_preset", {"name": TEXT, "config": OBJ}, ("name", "config")),
    ("save", "save_current_config_preset", {"preset_id": UUID, "config": OBJ}, ("preset_id", "config")),
    ("rename", "rename_config_preset", {"preset_id": UUID, "name": TEXT}, ("preset_id", "name")),
    ("activate", "activate_config_preset", {"preset_id": UUID}, ("preset_id",)),
    ("delete", "delete_config_preset", {"preset_id": UUID}, ("preset_id",))]:
    _sdk(f"processor.preset-{command}", "processors", method, {"processor_id": UUID, **extra}, ("processor_id", *required), write=command != "list", delete=command == "delete")
for command, method, fields, required in [
    ("update", "update_pipeline", {"pipeline_graph": OBJ}, ("pipeline_graph",)),
    ("check-edge", "check_edge_compatibility", {"source": TEXT, "target": TEXT}, ("source", "target")),
    ("node-schema", "get_node_schema", {"node_id": TEXT}, ("node_id",)),
    ("validate", "validate_all_edges", {"strict": BOOL}, ())]:
    _sdk(f"graph.{command}", "ai_instances", method, {"ai_instance_id": UUID, **fields}, ("ai_instance_id", *required), write=command == "update")
_sdk("graph.edge-types", "graph", "list_edge_types")
for command, model in [("create", "ContextFilterCreate"), ("update", "ContextFilterUpdate")]:
    field = "filter_data" if command == "create" else "filter_update"
    props = {field: OBJ} if command == "create" else {"filter_id": UUID, field: OBJ}
    _sdk(f"filter.{command}", "filters", command, props, tuple(props), models=((field, model),), write=True)
_sdk("filter.grouped", "filters", "list_grouped")
for command, method, props, required, write in [
    ("available", "list_available", {"processor_id": UUID, "category": TEXT, "tag": TEXT}, (), False),
    ("get", "get", {"skill_id": UUID}, ("skill_id",), False),
    ("get-available", "get_available", {"skill_name": TEXT, "processor_id": UUID}, ("skill_name",), False),
    ("update", "update", {"skill_id": UUID, "updates": OBJ}, ("skill_id", "updates"), True),
    ("delete", "delete", {"skill_id": UUID}, ("skill_id",), True),
    ("set-bindings", "set_processor_bindings_bulk", {"processor_id": UUID, "skill_names": {"type": "array", "items": TEXT}, "mode": {"enum": ["enable", "disable", "replace"]}}, ("processor_id", "skill_names"), True)]:
    _sdk(f"skill.{command}", "user_skills", method, props, required, write=write, delete=command == "delete")
for command, method, props, required, write in [
    ("profiles", "list_connector_profiles", {}, (), False),
    ("profile-get", "get_connector_profile", {"profile_id": TEXT}, ("profile_id",), False),
    ("profile-create", "create_connector_profile", {"profile": OBJ}, ("profile",), True),
    ("profile-update", "update_connector_profile", {"profile_id": TEXT, "updates": OBJ}, ("profile_id", "updates"), True),
    ("profile-delete", "delete_connector_profile", {"profile_id": TEXT}, ("profile_id",), True),
    ("ai-assignment", "get_ai_connector_profile_assignment", {"ai_instance_id": UUID}, ("ai_instance_id",), False),
    ("ai-assign", "assign_ai_connector_profile", {"ai_instance_id": UUID, "assignment": OBJ}, ("ai_instance_id", "assignment"), True),
    ("ai-connections", "list_ai_connector_connections", {"ai_instance_id": UUID}, ("ai_instance_id",), False),
    ("ai-overrides", "list_ai_connector_overrides", {"ai_instance_id": UUID, "processor_id": UUID}, ("ai_instance_id",), False),
    ("ai-override", "upsert_ai_connector_override", {"ai_instance_id": UUID, "override": OBJ}, ("ai_instance_id", "override"), True)]:
    _sdk(f"connector.{command}", "connectors", method, props, required, write=write, delete=command == "profile-delete")
for command, method in [("list", "list"), ("graph", "get_graph"), ("edges", "list_edges"), ("content", "list_content_projection"),
                        ("embedding-runtime", "get_embedding_runtime"), ("embedding-stats", "get_embed_stats"), ("reindex", "reindex")]:
    _sdk(f"corpus.{command}", "corpus", method, {"processor_id": UUID}, ("processor_id",), write=command == "reindex")
for command, field, model in [("create", "imprint_data", "NeuralImprintCreate"), ("update", "imprint_update", "NeuralImprintUpdate")]:
    props = {"processor_id": UUID, field: OBJ}
    if command == "update":
        props["imprint_id"] = UUID
    _sdk(f"corpus.{command}", "corpus", command, props, tuple(props), models=((field, model),), write=True)
_sdk("corpus.delete", "corpus", "delete", {"processor_id": UUID, "imprint_id": UUID}, ("processor_id", "imprint_id"), delete=True)
_sdk("corpus.projection", "corpus", "set_context_projection", {"processor_id": UUID, "imprint_id": UUID,
     "context_projection": {"enum": ["content", "index", "none"]}}, ("processor_id", "imprint_id", "context_projection"), write=True)


def _rest(name, method, endpoint, props, required, body=()):
    _add(Operation(name, "Fixed authenticated REST owner operation; no caller URL/principal override.",
                   object_schema(props, required), resource="ai_instances", endpoint=endpoint,
                   http_method=method, body_fields=body, read_only=method == "GET"))


_rest("ai.set-active", "PUT", "/api/v1/ai-instances/{ai_instance_id}", {"ai_instance_id": UUID, "is_active": BOOL}, ("ai_instance_id", "is_active"), ("is_active",))
for command, method, suffix, extra, body in [
    ("list", "GET", "", {}, ()), ("replace", "PUT", "", {"triggers": {"type": "array", "items": OBJ}}, ("triggers",)),
    ("get", "GET", "/{trigger_id}", {"trigger_id": TEXT}, ()), ("reload", "POST", "/reload", {}, ())]:
    _rest(f"trigger.{command}", method, "/api/v1/triggers/ai-instances/{ai_instance_id}/triggers" + suffix,
          {"ai_instance_id": UUID, **extra}, ("ai_instance_id", *extra), body)


# Corpus storage config belongs to Processor; retrieval scope belongs to Filter.
# Named entries make those existing owners discoverable, not a new scope service.
_sdk("corpus.config-get", "processors", "get", {"processor_id": UUID}, ("processor_id",))
_sdk("corpus.config-update", "processors", "update", {"processor_id": UUID, "updates": OBJ},
     ("processor_id", "updates"), models=(("updates", "ProcessorUnitUpdate"),), write=True,
     description="PATCH corpus Processor config via existing owner; type-schema corpus discovers supported limit/threshold settings.")
_sdk("corpus.scope-get", "filters", "get", {"filter_id": UUID}, ("filter_id",))
_sdk("corpus.scope-update", "filters", "update", {"filter_id": UUID, "filter_update": OBJ},
     ("filter_id", "filter_update"), models=(("filter_update", "ContextFilterUpdate"),), write=True,
     description="Update user-corpus filter config: processor_ids, selection_mode, profile_key. Filter owner schema governs required name/type/config fields.")


# --- Bulk axis -----------------------------------------------------------------
# Single-resource owners stay single-resource. This axis enumerates through the
# same SDK owner and applies the same PATCH contract per matched target, so a
# bulk call cannot reach a resource the single-target operation could not.

_SELECTOR_SCHEMA = {
    "type": "object",
    "properties": {
        "processor_ids": {"type": "array", "items": UUID, "minItems": 1, "maxItems": 1000},
        "processor_type": TEXT,
        "name_contains": TEXT,
        "config_path_absent": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "config_path_equals": {"type": "array", "minItems": 1, "items": object_schema(
            {"path": {"type": "string", "minLength": 1}, "value": {}}, ("path", "value"))},
    },
    # An empty selector would mean "every processor"; refuse that by contract.
    "additionalProperties": False,
    "minProperties": 1,
}

_add(Operation(
    "processor.bulk-update",
    "Apply one PATCH update to every processor matching an explicit selector. dry_run defaults true; "
    "an empty selector is rejected; confirm_count must equal the matched count before any mutation.",
    object_schema({
        "selector": _SELECTOR_SCHEMA,
        "set": OBJ,
        "dry_run": BOOL,
        "max_targets": {"type": "integer", "minimum": 1, "maximum": 1000},
        "confirm_count": {"type": "integer", "minimum": 0},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 500},
    }, ("selector", "set")),
    bulk=True, read_only=False,
))


def _path_value(source: Any, path: str) -> tuple[bool, Any]:
    """Resolve a dotted path; report presence separately from value."""
    node = source
    for part in str(path).split("."):
        if isinstance(node, Mapping):
            if part not in node:
                return False, None
            node = node[part]
        elif isinstance(node, list):
            try:
                node = node[int(part)]
            except (ValueError, IndexError):
                return False, None
        else:
            return False, None
    return True, node


def _selector_matches(processor: Any, selector: Mapping[str, Any]) -> bool:
    """Every supplied clause must hold; no clause means no match."""
    data = _jsonable(processor)
    if not isinstance(data, Mapping):
        return False
    ids = selector.get("processor_ids")
    if ids and str(data.get("processor_id")) not in {str(item) for item in ids}:
        return False
    if "processor_type" in selector and str(data.get("processor_type")) != str(selector["processor_type"]):
        return False
    if "name_contains" in selector:
        needle = str(selector["name_contains"]).casefold()
        if needle not in str(data.get("name") or "").casefold():
            return False
    config = data.get("config") if isinstance(data.get("config"), Mapping) else {}
    for path in selector.get("config_path_absent") or ():
        present, value = _path_value(config, path)
        if present and value not in (None, "", [], {}):
            return False
    for rule in selector.get("config_path_equals") or ():
        present, value = _path_value(config, rule.get("path"))
        if not present or value != rule.get("value"):
            return False
    return True


async def _dispatch_bulk(client: Any, name: str, arguments: Mapping[str, Any]) -> dict:
    """Enumerate through the SDK owner, then apply the same per-target PATCH."""
    selector = arguments["selector"]
    updates = arguments["set"]
    dry_run = arguments.get("dry_run", True)
    max_targets = int(arguments.get("max_targets", 100))
    page_size = int(arguments.get("page_size", 100))
    matched: list[Any] = []
    scanned = skip = 0
    while True:
        page = _jsonable(await client.processors.list(skip=skip, limit=page_size))
        if not page:
            break
        for item in page:
            scanned += 1
            if _selector_matches(item, selector):
                matched.append(item)
        if len(page) < page_size:
            break
        skip += page_size
    targets = [{"processor_id": str(item.get("processor_id")), "name": item.get("name")} for item in matched]
    if len(matched) > max_targets:
        return failure(name, "selector_too_broad",
                       f"Selector matched {len(matched)} processors; raise max_targets explicitly to proceed.")
    if dry_run:
        return {"schema": VERSION, "success": True, "operation": name,
                "data": {"dry_run": True, "scanned": scanned, "matched": len(matched),
                         "applied": 0, "targets": targets[:50],
                         "targets_truncated": max(0, len(targets) - 50)}}
    confirm_count = arguments.get("confirm_count")
    if confirm_count is not None and int(confirm_count) != len(matched):
        return failure(name, "confirm_count_mismatch",
                       f"confirm_count {confirm_count} does not equal matched {len(matched)}; re-run dry_run.")
    from kait_os_main.kait_sdk import models
    applied: list[str] = []
    failed: list[dict] = []
    for item in matched:
        processor_id = str(item.get("processor_id"))
        try:
            await client.processors.update(processor_id, models.ProcessorUnitUpdate(**updates))
            applied.append(processor_id)
        except Exception as exc:  # one target must not abort the batch
            failed.append({"processor_id": processor_id, "error": type(exc).__name__})
    return {"schema": VERSION, "success": not failed, "operation": name,
            "data": redact({"dry_run": False, "scanned": scanned, "matched": len(matched),
                            "applied": len(applied), "failed": len(failed),
                            "applied_ids": applied[:100], "failures": failed[:50]})}


class ManagementError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def operations() -> tuple[Operation, ...]:
    return tuple(_REGISTRY[k] for k in sorted(_REGISTRY))


def get_operation(name: str) -> Operation:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise ManagementError("unknown_operation", "Unknown operation; use discover.") from None


def validate_arguments(name: str, arguments: Mapping[str, Any], *, confirm: bool = False) -> Operation:
    from jsonschema import Draft202012Validator, FormatChecker
    op = get_operation(name)
    if not isinstance(arguments, Mapping):
        raise ManagementError("invalid_arguments", "Arguments must be a JSON object.")
    # SDK resources interpolate their IDs; reject path control before dispatch.
    def check_ids(value):
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key.endswith("_id") and isinstance(item, str) and any(c in item for c in ("/", "\\", "%", "?", "#")):
                    raise ManagementError("invalid_arguments", "Resource identifiers cannot contain path delimiters.")
                check_ids(item)
        elif isinstance(value, list):
            for item in value:
                check_ids(item)
    check_ids(arguments)
    if name in {"processor.update", "corpus.config-update"}:
        config = arguments.get("updates", {}).get("config", {}) if isinstance(arguments.get("updates"), Mapping) else {}
        if isinstance(config, Mapping) and {"model_name", "provider_name"} & set(config):
            raise ManagementError("invalid_arguments", "Use canonical config keys model/provider/auth_mode/reasoning.effort.")
    if name == "processor.bulk-update":
        # A bulk write must obey the same config-key contract as the single-target owner.
        bulk_set = arguments.get("set")
        config = bulk_set.get("config", {}) if isinstance(bulk_set, Mapping) else {}
        if isinstance(config, Mapping) and {"model_name", "provider_name"} & set(config):
            raise ManagementError("invalid_arguments", "Use canonical config keys model/provider/auth_mode/reasoning.effort.")
    error = next(Draft202012Validator(op.input_schema, format_checker=FormatChecker()).iter_errors(arguments), None)
    if error:
        where = ".".join(str(x) for x in error.absolute_path) or "request"
        raise ManagementError("invalid_arguments", f"Invalid {where}: schema rule {error.validator} failed; use schema {name}.")
    if op.destructive and confirm is not True:
        raise ManagementError("confirmation_required", "Destructive operation requires explicit --yes / confirm=true.")
    return op


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    from kait_os_main.core.common.secret_classifier import walk_and_classify
    source = _jsonable(value)
    cleaned, hits = walk_and_classify(source, mode="remove")
    # Common classifier deliberately reports (rather than rewrites) prose hits.
    # A public CLI must not echo those original strings.
    for hit in hits:
        if hit.action != "reported":
            continue
        if not hit.path:
            cleaned = "[REDACTED]"
            continue
        node = cleaned
        try:
            for key in hit.path[:-1]:
                node = node[key]
            node[hit.path[-1]] = "[REDACTED]"
        except (KeyError, IndexError, TypeError):
            pass
    def scrub(x):
        if isinstance(x, dict):
            return {k: scrub(v) for k, v in x.items()}
        if isinstance(x, list):
            return [scrub(v) for v in x]
        if isinstance(x, str):
            for secret in secrets:
                if secret:
                    x = x.replace(secret, "[REDACTED]")
        return x
    return scrub(cleaned)


def failure(name: str, code: str, message: str) -> dict:
    return {"schema": VERSION, "success": False, "operation": name, "error": {"code": code, "message": message}}


def verification_failed(result: Mapping[str, Any]) -> bool:
    """A valid AI Manager receipt can describe a failed check after a committed mutation."""
    data = result.get("data")
    if not isinstance(data, Mapping):
        return False
    if result.get("action") == "verify":
        verification = data.get("verification")
        return isinstance(verification, Mapping) and verification.get("status") == "failed"
    if result.get("action") == "provision":
        workflow = data.get("workflow")
        return isinstance(workflow, Mapping) and workflow.get("verification_state") == "failed"
    return False


async def dispatch(client: Any, name: str, arguments: Mapping[str, Any], *, confirm: bool = False, timeout: float = 190) -> dict:
    """Annotations are descriptive only; HTTP owner authorization is mandatory."""
    try:
        op = validate_arguments(name, arguments, confirm=confirm)
        if not 0 < timeout <= 600:
            raise ManagementError("invalid_arguments", "timeout must be in (0, 600].")
        kwargs = copy.deepcopy(dict(arguments))
        async with asyncio.timeout(timeout):
            if op.bulk:
                return await _dispatch_bulk(client, name, kwargs)
            if op.method == "compose_create":
                return await create_without_smoke(client, kwargs, timeout=timeout)
            if op.tool:
                raw = await client.utcp_tools.execute(op.tool, {"action": op.action, **kwargs})
                if isinstance(raw, Mapping) and raw.get("success") is not False:
                    raw = raw.get("output", raw)
            elif op.endpoint:
                from urllib.parse import quote
                endpoint = op.endpoint.format(**{k: quote(str(v), safe="") for k, v in kwargs.items()})
                body = {k: kwargs[k] for k in op.body_fields if k in kwargs}
                raw = await getattr(client, op.resource)._request(op.http_method, endpoint, **({"json": body} if body else {}))
            else:
                if op.model_fields:
                    from kait_os_main.kait_sdk import models
                    for field, model in op.model_fields:
                        kwargs[field] = getattr(models, model)(**kwargs[field])
                raw = await getattr(getattr(client, op.resource), op.method)(**kwargs)
        raw = _jsonable(raw)
        if isinstance(raw, Mapping) and (raw.get("success") is False or raw.get("isError") is True):
            return {**failure(name, "owner_operation_failed", "Owner rejected the operation; see data."), "data": redact(raw)}
        if name in {"ai.verify", "ai.provision"} and isinstance(raw, Mapping) and verification_failed(raw):
            return {**failure(name, "verification_failed", "Verification failed. Inspect the receipt before retrying."),
                    "data": redact(raw)}
        return {"schema": VERSION, "success": True, "operation": name, "data": redact(raw)}
    except ManagementError as exc:
        return failure(name, exc.code, str(exc))
    except TimeoutError:
        return failure(name, "timeout", "Observation timed out; mutation may have completed. Read back before retrying.")
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status in (401, 403) or type(exc).__name__ in ("AuthenticationError", "TokenExpiredError"):
            code = "permission_denied" if status == 403 else "authentication_failed"
        elif status == 404:
            code = "not_found"
        elif status in (400, 409, 422):
            code = "owner_rejected"
        elif type(exc).__name__ == "ValidationError":
            code = "invalid_arguments"
        elif type(exc).__name__ in ("NetworkError", "KAITTimeoutError"):
            code = "transport_error"
        else:
            code = "execution_failed"
        # Exception text can contain raw credentials and request bodies. Preserve
        # actionable validator paths/types, never input values or arbitrary prose.
        result = failure(name, code, "Management operation failed" + (f" (HTTP {status})." if status else "."))
        response = getattr(exc, "response_data", None)
        detail = response.get("detail") if isinstance(response, Mapping) else None
        hints = []
        if isinstance(detail, list):
            for row in detail[:20]:
                if not isinstance(row, Mapping):
                    continue
                path = row.get("loc", [])
                kind = row.get("type", "validation_error")
                if isinstance(path, (list, tuple)):
                    hints.append({"path": [str(v) for v in path if isinstance(v, (str, int))], "rule": str(kind)})
        if hints:
            result["data"] = {"validation": redact(hints), "recovery": "Use schema for this operation and correct indicated fields."}
        elif status in (400, 409, 422):
            result["data"] = {"recovery": "Check operation schema and current resource state. Processor config uses provider/model/auth_mode/reasoning.effort; PATCH preserves unspecified fields."}
        return result


def mcp_tools(names: tuple[str, ...] | None = None) -> list[dict]:
    """Offline tools/list seam; host authenticates client independently."""
    return [{k: v for k, v in op.discovery().items() if k != "confirmation_required"} for op in ([get_operation(name) for name in names] if names is not None else operations())]


async def mcp_call(client: Any, name: str, arguments: Mapping[str, Any], *, confirm: bool = False, timeout: float = 190) -> dict:
    result = await dispatch(client, name, arguments, confirm=confirm, timeout=timeout)
    return {"structuredContent": result, "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": not result["success"]}


async def create_without_smoke(client: Any, arguments: Mapping[str, Any], *, timeout: float = 190) -> dict:
    """No fake verification: retain mutation receipt/handles on every later failure."""
    name = "ai.create-unverified"
    if arguments.get("operation") != "create":
        return failure(name, "invalid_arguments", "create-unverified only supports operation=create.")
    planned = await dispatch(client, "ai.plan", arguments, timeout=timeout)
    if not planned["success"]:
        return {**planned, "operation": name}
    plan = planned.get("data", {}).get("data", {}).get("plan", {})
    if not all(k in plan for k in ("plan_id", "version", "plan_digest")):
        return {**failure(name, "owner_contract_error", "Plan response omitted apply handles."), "data": {"plan_response": planned}}
    apply_args = {"plan_id": plan["plan_id"], "plan_version": plan["version"], "plan_digest": plan["plan_digest"]}
    applied = await dispatch(client, "ai.apply", apply_args, timeout=timeout)
    if not applied["success"]:
        return {**applied, "operation": name, "data": {"plan": plan, "apply_response": applied, "retry": "Read back or replay ai.apply with the same handles; do not create again."}}
    receipt = applied.get("data", {}).get("data", {}).get("receipt", {})
    ai_id = receipt.get("ai_instance_id")
    if not ai_id:
        return {**failure(name, "owner_contract_error", "Applied receipt omitted AI id; inspect apply receipt before retrying."), "data": {"plan": plan, "receipt": receipt}}
    inspected = await dispatch(client, "ai.inspect", {"target_scope": "user_owned", "target_ai_id": ai_id, "view": "summary"}, timeout=timeout)
    result = {"schema": VERSION, "success": inspected["success"], "operation": name,
              "data": {"plan": plan, "receipt": receipt, "inspection": inspected,
                       "smoke": "not_requested", "provision_verified": False}}
    if not inspected["success"]:
        result["error"] = {"code": "readback_failed", "message": "Creation applied; inspection failed. Retain receipt resource IDs; do not create again."}
    return result
