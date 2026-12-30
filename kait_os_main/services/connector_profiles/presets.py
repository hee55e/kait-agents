"""Portable connector snapshot owner. Caller owns commit; never writes runtime targets.

Store in the existing user metadata document, not AI profile assignments or full
Processor config presets. Portable leaves are explicitly typed and bounded; no
permission, path, account or connection field is portable. Tool exposure
(exactly how a bound tool is shown to the model) is independent of authorization.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.db_models.user import User
from kait_os_main.services.connector_profiles.contracts import assert_connector_profile_secret_free
from kait_os_main.schemas.tool_fold import ToolExposurePolicy
from kait_os_main.services.tools.allowed_tools_reconciler import get_all_available_tool_names

STORAGE_KEY = "connector_config_presets_v1"
PROCESSOR_CONFIG_KEY = "connector_preset_configs"
EXPOSURE_KEY = "tool_exposure_policy"
EXPOSURE_FIELDS = {
    "schema_version", "binding_defaults", "connector_defaults", "tool_overrides", "compatibility_expanded_tools"
}
MAX_BYTES = 65536
MAX_PRESETS = 50


class PortableLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssetsLimits(PortableLimits):
    max_bytes_per_source: int | None = Field(default=None, ge=1, le=25 * 1024 * 1024)
    max_total_bytes: int | None = Field(default=None, ge=1, le=100 * 1024 * 1024)


class PlanLimits(PortableLimits):
    max_steps: int | None = Field(default=None, ge=1, le=100)
    max_todos: int | None = Field(default=None, ge=1, le=100)


class SessionLimits(PortableLimits):
    max_search_limit: int | None = Field(default=None, ge=1, le=50)
    max_context_window: int | None = Field(default=None, ge=0, le=5)
    max_read_chars: int | None = Field(default=None, ge=1, le=60000)


class CorpusLimits(PortableLimits):
    max_content_chars: int | None = Field(default=None, ge=1, le=200000)
    max_batch_paths: int | None = Field(default=None, ge=1, le=100)


# Deliberately no filesystem/terminal/browser policy adapter: those current
# fields grant authority or refer to a machine/session rather than portability.
PORTABLE_SCHEMAS = {
    ("native-assets", "assets"): AssetsLimits,
    ("native-plan", "plan"): PlanLimits,
    ("native-session", "session"): SessionLimits,
    ("native-corpus", "corpus"): CorpusLimits,
}


def _issue(path, code):
    # Do not echo attacker-controlled keys/values into exclusion diagnostics.
    return {"path": path, "code": code}


def _key_path(parent, key):
    # JSON Pointer escaping, bounded and redacted when the key itself is secret.
    token = str(key)
    try:
        assert_connector_profile_secret_free(token)
    except ValueError:
        token = "[redacted]"
    return parent + "/" + token[:100].replace("~", "~0").replace("/", "~1")


def _portable_exposure(raw, allowed_tools, exclusions):
    if raw is None:
        return None  # Legacy snapshots carry no exposure instruction.
    path = f"/{EXPOSURE_KEY}"
    if not isinstance(raw, dict):
        exclusions.append(_issue(path, "invalid_portable_value"))
        return None
    for key in sorted(set(raw) - EXPOSURE_FIELDS - {"policy_revision"}):
        exclusions.append(_issue(_key_path(path, key), "protected_or_unrecognized"))
    selected = set(allowed_tools)
    candidate = {key: raw[key] for key in EXPOSURE_FIELDS if key in raw}
    for field in ("connector_defaults", "tool_overrides"):
        if isinstance(candidate.get(field), dict):
            safe = {}
            for key, value in candidate[field].items():
                try:
                    assert_connector_profile_secret_free({key: value})
                except ValueError:
                    exclusions.append(_issue(f"{path}/{field}", "protected_value"))
                    continue
                if field == "connector_defaults" or key.strip() in selected:
                    safe[key] = value
            candidate[field] = safe
    if isinstance(candidate.get("compatibility_expanded_tools"), list):
        candidate["compatibility_expanded_tools"] = [
            name for name in candidate["compatibility_expanded_tools"] if isinstance(name, str) and name.strip() in selected
        ]
    try:
        policy = ToolExposurePolicy.model_validate(candidate)
    except ValidationError:
        exclusions.append(_issue(path, "invalid_portable_value"))
        return None
    return policy.model_dump(mode="json", include=EXPOSURE_FIELDS)


def normalize(contents: dict, available: set[str]) -> dict:
    try:
        encoded = json.dumps(contents, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(422, "Snapshot must be bounded JSON") from exc
    if len(encoded) > MAX_BYTES:
        raise HTTPException(422, "Snapshot exceeds 65536 bytes")
    exclusions, warnings = [], []
    result = {"allowed_tools": [], "connector_configs": {}}
    for i, name in enumerate(contents.get("allowed_tools", [])):
        path = f"/allowed_tools/{i}"
        if not isinstance(name, str) or len(name) > 255:
            exclusions.append(_issue(path, "invalid_tool"))
            continue
        name = name.strip()
        try:
            assert_connector_profile_secret_free(name)
        except ValueError:
            exclusions.append(_issue(path, "protected_value"))
            continue
        if name not in available:
            warnings.append(_issue(path, "unresolved_tool"))
        elif name not in result["allowed_tools"]:
            result["allowed_tools"].append(name)
    configs = contents.get("connector_configs", {})
    if not isinstance(configs, dict):
        raise HTTPException(422, "connector_configs must be an object")
    for connector, entry in configs.items():
        path = _key_path("/connector_configs", connector)
        if not isinstance(entry, dict) or not isinstance(entry.get("configs"), dict):
            exclusions.append(_issue(path, "invalid_connector_entry"))
            continue
        for key in set(entry) - {"configs"}:
            exclusions.append(_issue(_key_path(path, key), "protected_or_unrecognized"))
        for domain, raw in entry["configs"].items():
            dp = _key_path(path + "/configs", domain)
            schema = PORTABLE_SCHEMAS.get((connector, domain))
            if schema is None:
                exclusions.append(_issue(dp, "no_portable_schema"))
                warnings.append(_issue(dp, "unresolved_or_nonportable_connector"))
                continue
            if not isinstance(raw, dict):
                exclusions.append(_issue(dp, "invalid_config"))
                continue
            safe = {}
            for key, value in raw.items():
                kp = _key_path(dp, key)
                if key not in schema.model_fields:
                    exclusions.append(_issue(kp, "protected_or_unrecognized"))
                    continue
                try:
                    validated = schema.model_validate({key: value}).model_dump(exclude_none=True, exclude_unset=True)
                except ValidationError:
                    exclusions.append(_issue(kp, "invalid_portable_value"))
                    continue
                safe.update(validated)
            if safe:
                result["connector_configs"].setdefault(connector, {"configs": {}})["configs"][domain] = safe
    exposure = _portable_exposure(contents.get(EXPOSURE_KEY), result["allowed_tools"], exclusions)
    if exposure is not None:
        result[EXPOSURE_KEY] = exposure
    for key in set(contents) - {"allowed_tools", "connector_configs", EXPOSURE_KEY}:
        exclusions.append(_issue(_key_path("", key), "protected_or_unrecognized"))
    return {"contents": result, "exclusions": exclusions, "warnings": warnings}


async def normalize_for_user(db, user_id, contents):
    available = await get_all_available_tool_names(db, user_id, include_native_tools=False)
    return normalize(contents, available)


async def _owner(db: AsyncSession, user_id: UUID, *, lock=False):
    query = select(User).where(User.user_id == user_id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    owner = await db.scalar(query)
    if owner is None:
        raise HTTPException(404, "User not found")
    return owner


def _collection(owner):
    data = copy.deepcopy((owner.profile_data or {}).get(STORAGE_KEY, {}))
    return {"presets": data.get("presets", []), "default_preset_id": data.get("default_preset_id")}


def _find(collection, preset_id):
    for record in collection["presets"]:
        if record["preset_id"] == str(preset_id):
            return record
    raise HTTPException(404, "Connector preset not found")


async def _save(db, owner, collection):
    profile = dict(owner.profile_data or {})
    profile[STORAGE_KEY] = collection
    owner.profile_data = profile
    await db.flush()


async def list_presets(db, user_id):
    collection = _collection(await _owner(db, user_id))
    for record in collection["presets"]:
        resolved = await normalize_for_user(db, user_id, record["contents"])
        # Stored warnings/exclusions describe capture; live resolution adds stale
        # resources without reintroducing removed selections.
        record["contents"] = resolved["contents"]
        record["warnings"] = record.get("warnings", []) + resolved["warnings"]
    return collection


async def mutate(db, user_id, *, action, payload=None, preset_id=None):
    owner = await _owner(db, user_id, lock=True)
    collection = _collection(owner)
    values = payload or {}
    source_id = values.get("source_processor_id")
    if source_id:
        source = await db.scalar(
            select(ProcessorUnit).where(ProcessorUnit.processor_id == source_id, ProcessorUnit.user_id == user_id)
        )
        if source is None:
            raise HTTPException(404, "Source processor not found")
    if action == "default":
        if values.get("preset_id") is not None:
            _find(collection, values["preset_id"])
        collection["default_preset_id"] = str(values["preset_id"]) if values.get("preset_id") else None
    elif action == "delete":
        record = _find(collection, preset_id)
        collection["presets"].remove(record)
        if collection["default_preset_id"] == str(preset_id):
            collection["default_preset_id"] = None
    else:
        if action == "create":
            if len(collection["presets"]) >= MAX_PRESETS:
                raise HTTPException(422, "At most 50 connector presets")
            record = {"preset_id": str(uuid4()), "created_at": datetime.now(timezone.utc).isoformat()}
        else:
            record = _find(collection, preset_id)
        if "name" in values:
            name = (values["name"] or "").strip()
            if not name or len(name) > 120:
                raise HTTPException(422, "Preset name must be 1..120 characters")
            if any(
                p["preset_id"] != record["preset_id"] and p["name"].casefold() == name.casefold()
                for p in collection["presets"]
            ):
                raise HTTPException(409, "Preset name already exists")
            record["name"] = name
        if "description" in values or action == "create":
            record["description"] = values.get("description")
        try:
            assert_connector_profile_secret_free({"name": record["name"], "description": record.get("description")})
        except ValueError as exc:
            raise HTTPException(422, "Secret material is not allowed in preset metadata") from exc
        if values.get("contents") is not None:
            record.update(await normalize_for_user(db, user_id, values["contents"]))
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        if action == "create":
            collection["presets"].append(record)
    await _save(db, owner, collection)
    return await list_presets(db, user_id)


async def preview(db, user_id, payload):
    if (payload.preset_id is None) == (payload.contents is None):
        raise HTTPException(422, "Specify exactly one preset_id or contents")
    if payload.preset_id is not None:
        record = _find(await list_presets(db, user_id), payload.preset_id)
        result = {k: copy.deepcopy(record[k]) for k in ("contents", "exclusions", "warnings")}
    else:
        result = await normalize_for_user(db, user_id, payload.contents.model_dump())
    if payload.target is not None:
        target = await normalize_for_user(db, user_id, payload.target.model_dump())
        incoming_policy = result["contents"].get(EXPOSURE_KEY)
        existing_policy = target["contents"].get(EXPOSURE_KEY)
        if incoming_policy is None and existing_policy is not None:
            # A pre-exposure preset cannot take away the target's settings.
            result["contents"][EXPOSURE_KEY] = _portable_exposure(
                existing_policy, result["contents"]["allowed_tools"] if payload.mode == "replace" else
                target["contents"]["allowed_tools"], result["exclusions"]
            )
        elif payload.mode == "merge" and existing_policy is not None and incoming_policy is not None:
            existing_tools = set(target["contents"]["allowed_tools"])
            overlap = existing_tools.intersection(result["contents"]["allowed_tools"])
            result["contents"][EXPOSURE_KEY] = {
                **existing_policy,
                "connector_defaults": {**incoming_policy["connector_defaults"], **existing_policy["connector_defaults"]},
                "tool_overrides": {
                    **{key: value for key, value in incoming_policy["tool_overrides"].items() if key not in overlap},
                    **existing_policy["tool_overrides"],
                },
                "compatibility_expanded_tools": sorted(set(existing_policy["compatibility_expanded_tools"]).union(
                    set(incoming_policy["compatibility_expanded_tools"]) - overlap
                )),
            }
    if payload.target is not None and payload.mode == "merge":
        # Merge retains existing target values on conflicts, including selections.
        incoming = result["contents"]
        existing = target["contents"]
        incoming["allowed_tools"] = list(dict.fromkeys(existing["allowed_tools"] + incoming["allowed_tools"]))
        for connector, entry in existing["connector_configs"].items():
            dest = incoming["connector_configs"].setdefault(connector, {"configs": {}})["configs"]
            for domain, config in entry["configs"].items():
                dest[domain] = {**dest.get(domain, {}), **config}
        result["exclusions"] += target["exclusions"]
        result["warnings"] += target["warnings"]
    return result


async def creation_defaults(db, user_id, processor_data):
    """Return only declared connector subset; explicit none/empty wins."""
    if "allowed_tools" in processor_data.model_fields_set:
        return None
    return await default_contents(db, user_id)


async def default_contents(db, user_id):
    # Only the canonical SQLAlchemy persistence boundary reads user defaults.
    # Injected assembly/test adapters without a DB remain explicit-input only.
    if not isinstance(db, AsyncSession):
        return None
    collection = _collection(await _owner(db, user_id))
    default_id = collection["default_preset_id"]
    if not default_id:
        return None
    record = _find(collection, default_id)
    return (await normalize_for_user(db, user_id, record["contents"]))["contents"]


async def capture(db, user_id, payload):
    """Read current hard selections and explicit use-site edits, never effective auth/policy."""
    from kait_os_main.services.connector_profiles.service import connector_profile_service

    processor = await connector_profile_service._get_processor(db, user_id=user_id, processor_id=payload.processor_id)
    config = processor.config or {}
    entries = copy.deepcopy(config.get(PROCESSOR_CONFIG_KEY, {}))
    if payload.node_id is not None and payload.ai_instance_id is None:
        raise HTTPException(422, "node_id requires ai_instance_id")
    if payload.ai_instance_id is not None:
        ai = await connector_profile_service._get_ai(db, user_id=user_id, ai_instance_id=payload.ai_instance_id)
        if not connector_profile_service._graph_references_processor(ai, payload.processor_id):
            raise HTTPException(409, "AI graph does not reference source processor")
        if payload.node_id is not None:
            node = connector_profile_service._graph_node(ai, payload.node_id)
            if node is None or str(node.get("processor_id") or "") != str(payload.processor_id):
                raise HTTPException(409, "Source node does not reference source processor")
        rows = await connector_profile_service.list_use_site_overrides(
            db,
            user_id=user_id,
            ai_instance_id=payload.ai_instance_id,
            processor_id=payload.processor_id,
        )
        # Explicit processor edits then selected node edits. No profile following,
        # effective base/env, native permission policy or connection resolution.
        for scope in ("processor", "node"):
            for row in rows:
                selected = row.scope_type == scope and (
                    (scope == "processor" and row.scope_key == "processor")
                    or (scope == "node" and payload.node_id is not None and row.scope_key == f"node:{payload.node_id}")
                )
                if not selected:
                    continue
                dest = entries.setdefault(row.connector_id, {"configs": {}})["configs"]
                for domain, config in (row.configs or {}).items():
                    dest[domain] = {**dest.get(domain, {}), **config}
    result = await normalize_for_user(
        db,
        user_id,
        {
            "allowed_tools": list(processor.allowed_tools or []),
            "connector_configs": entries,
            EXPOSURE_KEY: config.get(EXPOSURE_KEY) if config.get(EXPOSURE_KEY) is not None else {
                "compatibility_expanded_tools": list(processor.allowed_tools or []),
            },
        },
    )
    return result
