"""Secret-free Connector Profile preview and execution-admission resolution.

Preview resolves one requested use site. Execution admission freezes one concrete
profile revision, all graph Processor/node views, and separate Connection identity
metadata into a deterministic JSON-like snapshot. Tool execution consumes only
that detached snapshot and never rereads mutable Profile/override/Connection rows.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import UTC
from typing import Any, Awaitable, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.connector_profile import (
    AIConnectorConnectionBinding,
    ConnectorUseSiteOverride,
)
from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.services.connector_profiles.contracts import (
    PROFILE_SCHEMA_VERSION,
    canonical_content_hash,
    list_registered_adapters,
    resolve_domain_config,
    validate_profile_entries,
)
from kait_os_main.services.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_DOMAIN_BINDINGS,
    CONNECTOR_PROFILE_EFFECTIVE_PREVIEW_SCHEMA_VERSION,
    CONNECTOR_PROFILE_EXECUTION_SCHEMA_VERSION,
    CONNECTOR_PROFILE_LEGACY_EXECUTION_SCHEMA_VERSION,
    CONNECTOR_PROFILE_LEGACY_RESOLVER_ID,
    CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY,
    CONNECTOR_PROFILE_RESOLVER_ID,
)
from kait_os_main.services.connector_profiles.service import (
    ConnectorProfileServiceError,
    connector_profile_service,
)
from kait_os_main.services.system.config_provider import (
    load_admin_config,
    load_ai_manager_config,
    load_ai_network_config,
    load_assets_config,
    load_browser_config,
    load_computer_use_config,
    load_corpus_config,
    load_filesystem_config,
    load_generate_config,
    load_plan_config,
    load_session_config,
    load_shell_config,
    load_terminal_config,
    load_tool_manager_config,
    load_trigger_config,
    load_world_config,
)

ConfigLoader = Callable[[dict[str, Any] | None], Awaitable[Any]]

_LOADERS: dict[tuple[str, str], ConfigLoader] = {
    ("native-computer-use", "computer_use"): load_computer_use_config,
    ("native-browser", "browser"): load_browser_config,
    ("native-assets", "assets"): load_assets_config,
    ("native-plan", "plan"): load_plan_config,
    ("native-session", "session"): load_session_config,
    ("native-trigger", "trigger"): load_trigger_config,
    ("native-corpus", "corpus"): load_corpus_config,
    ("native-generate", "generate"): load_generate_config,
    ("native-world", "world"): load_world_config,
    ("native-admin", "admin"): load_admin_config,
    ("native-fs", "filesystem"): load_filesystem_config,
    ("native-terminal", "terminal"): load_terminal_config,
    ("native-terminal", "shell"): load_shell_config,
    ("native-ai-manager", "ai_manager"): load_ai_manager_config,
    ("native-ai-network", "ai_network"): load_ai_network_config,
    ("native-tool-manager", "tool_manager"): load_tool_manager_config,
}

_REGISTERED_KEYS = {
    (item["connector_id"], item["domain"])
    for item in list_registered_adapters()
}
if set(_LOADERS) != _REGISTERED_KEYS or set(CONNECTOR_PROFILE_DOMAIN_BINDINGS) != _REGISTERED_KEYS:
    missing = sorted(_REGISTERED_KEYS - set(_LOADERS))
    unexpected = sorted(set(_LOADERS) - _REGISTERED_KEYS)
    contract_missing = sorted(_REGISTERED_KEYS - set(CONNECTOR_PROFILE_DOMAIN_BINDINGS))
    contract_unexpected = sorted(set(CONNECTOR_PROFILE_DOMAIN_BINDINGS) - _REGISTERED_KEYS)
    raise RuntimeError(
        "Connector Profile runtime registry drift: "
        f"loader_missing={missing}, loader_unexpected={unexpected}, "
        f"contract_missing={contract_missing}, contract_unexpected={contract_unexpected}"
    )


_REQUEST_ABSENT = object()


def _clone_json(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _processor_snapshot_overrides(processor):
    # Revalidate at admission: arbitrary Processor config cannot smuggle policy
    # into the connector snapshot layer. Existing explicit use-site rows win.
    from kait_os_main.services.connector_profiles.presets import normalize, PROCESSOR_CONFIG_KEY

    config = getattr(processor, "config", None)
    raw = config.get(PROCESSOR_CONFIG_KEY, {}) if isinstance(config, dict) else {}
    entries = normalize({"connector_configs": raw}, set())["contents"]["connector_configs"]
    return {key: ("snapshot", sparse) for key, sparse in _configs_from_entries(entries).items()}


def _configs_from_entries(entries: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    configs: dict[tuple[str, str], dict[str, Any]] = {}
    for connector_id, entry in entries.items():
        for domain, sparse in entry.get("configs", {}).items():
            configs[(connector_id, domain)] = sparse
    return configs


def _serialize_base_config(value: Any) -> dict[str, Any]:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    raise ConnectorProfileServiceError(
        "invalid_base_config",
        "Connector config provider returned an unsupported base value",
        status_code=500,
    )


def _connection_status(connector: UserConnector | None) -> tuple[str, bool]:
    if connector is None:
        return "missing", False
    expired = connector.is_token_expired()
    available = connector.status == "connected" and not expired
    return ("expired" if expired else str(connector.status or "unknown")), available


def extract_execution_request_entries(
    *,
    filter_params: dict[str, Any] | None,
    request_input_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Read the one explicit request-layer key and reject conflicting copies."""

    filter_value = (
        filter_params.get(CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY, _REQUEST_ABSENT)
        if isinstance(filter_params, dict)
        else _REQUEST_ABSENT
    )
    input_value = (
        request_input_data.get(CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY, _REQUEST_ABSENT)
        if isinstance(request_input_data, dict)
        else _REQUEST_ABSENT
    )
    if filter_value is _REQUEST_ABSENT and input_value is _REQUEST_ABSENT:
        return {}

    def _normalize(candidate: Any) -> dict[str, Any]:
        try:
            return validate_profile_entries(candidate)
        except Exception as exc:
            code = getattr(exc, "code", "invalid_request_profile_entries")
            raise ConnectorProfileServiceError(
                str(code),
                f"Connector Profile request layer is invalid: {exc}",
            ) from exc

    normalized_filter = (
        _normalize(filter_value) if filter_value is not _REQUEST_ABSENT else None
    )
    normalized_input = (
        _normalize(input_value) if input_value is not _REQUEST_ABSENT else None
    )
    if normalized_filter is not None and normalized_input is not None:
        if canonical_content_hash(normalized_filter) != canonical_content_hash(normalized_input):
            raise ConnectorProfileServiceError(
                "conflicting_request_profile_entries",
                "Connector Profile request entries differ between filter and input payloads",
                status_code=409,
            )
        return normalized_filter
    return normalized_filter if normalized_filter is not None else normalized_input or {}


async def _resolve_profile_layer(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
) -> tuple[Any | None, Any | None, Any | None, dict[str, Any]]:
    assignment = await connector_profile_service.get_profile_assignment(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    if assignment is None:
        return None, None, None, {}
    revision = await connector_profile_service.resolve_profile_revision(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    if revision is None:
        raise ConnectorProfileServiceError(
            "profile_has_no_revision",
            "Assigned Connector Profile has no revision",
            status_code=409,
        )
    profile = await connector_profile_service.get_profile(
        db,
        user_id=user_id,
        profile_id=assignment.profile_id,
    )
    return assignment, profile, revision, validate_profile_entries(revision.entries)


async def _load_all_base_configs(
    db: AsyncSession,
    *,
    user_id: UUID,
) -> dict[tuple[str, str], dict[str, Any]]:
    resolution_context = {"db": db, "user_id": user_id}
    base_configs: dict[tuple[str, str], dict[str, Any]] = {}
    for key in sorted(_REGISTERED_KEYS):
        base_configs[key] = _serialize_base_config(await _LOADERS[key](resolution_context))
    return base_configs


def _build_config_view(
    *,
    base_configs: dict[tuple[str, str], dict[str, Any]],
    profile_configs: dict[tuple[str, str], dict[str, Any]],
    processor_configs: dict[tuple[str, str], tuple[str, dict[str, Any]]],
    node_configs: dict[tuple[str, str], tuple[str, dict[str, Any]]],
    request_configs: dict[tuple[str, str], dict[str, Any]],
    revision: Any | None,
) -> dict[str, Any]:
    configs: dict[str, dict[str, Any]] = {}
    for connector_id, domain in sorted(_REGISTERED_KEYS):
        layers: list[tuple[str, dict[str, Any]]] = []
        key = (connector_id, domain)
        if key in profile_configs:
            layers.append((f"profile_revision:{revision.revision_id}", profile_configs[key]))
        if key in processor_configs:
            override_id, sparse = processor_configs[key]
            layers.append((f"processor_override:{override_id}", sparse))
        if key in node_configs:
            override_id, sparse = node_configs[key]
            layers.append((f"node_override:{override_id}", sparse))
        if key in request_configs:
            layers.append(("request", request_configs[key]))
        resolved = resolve_domain_config(
            connector_id=connector_id,
            domain=domain,
            base_config=base_configs[key],
            layers=layers,
        )
        configs.setdefault(connector_id, {})[domain] = {
            "config": resolved.config,
            "provenance": resolved.provenance,
            "restrictions": resolved.restrictions,
            "default_source": "user_or_deployment_default",
            "layers": [source for source, _sparse in layers],
        }
    return {"configs": configs}


def _profile_projection(assignment: Any | None, profile: Any | None, revision: Any | None) -> dict[str, Any] | None:
    if assignment is None or profile is None or revision is None:
        return None
    return {
        "profile_id": str(profile.profile_id),
        "name": profile.name,
        "assignment_id": str(assignment.assignment_id),
        "tracking_mode": assignment.tracking_mode,
        "revision_id": str(revision.revision_id),
        "revision_number": revision.revision_number,
        "content_hash": revision.content_hash,
    }


async def _load_connection_bindings(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    fail_unavailable: bool,
) -> list[dict[str, Any]]:
    binding_rows = list(
        (
            await db.scalars(
                select(AIConnectorConnectionBinding)
                .where(
                    AIConnectorConnectionBinding.user_id == user_id,
                    AIConnectorConnectionBinding.ai_instance_id == ai_instance_id,
                )
                .order_by(AIConnectorConnectionBinding.connector_id.asc())
            )
        ).all()
    )
    connector_ids = [binding.connector_instance_id for binding in binding_rows]
    connector_rows: list[UserConnector] = []
    if connector_ids:
        connector_rows = list(
            (
                await db.scalars(
                    select(UserConnector).where(
                        UserConnector.user_id == user_id,
                        UserConnector.connector_instance_id.in_(connector_ids),
                    )
                )
            ).all()
        )
    connector_by_id = {str(row.connector_instance_id): row for row in connector_rows}

    connection_bindings: list[dict[str, Any]] = []
    for binding in binding_rows:
        connector = connector_by_id.get(str(binding.connector_instance_id))
        if connector is None and fail_unavailable:
            raise ConnectorProfileServiceError(
                "connector_instance_not_found",
                "Bound ConnectorInstance was not found for the current user",
                status_code=409,
            )
        if connector is not None and connector.connector_id != binding.connector_id and fail_unavailable:
            raise ConnectorProfileServiceError(
                "connector_definition_mismatch",
                "Bound ConnectorInstance does not match its ConnectorDefinition",
                status_code=409,
            )
        status, available = _connection_status(connector)
        if fail_unavailable and not available:
            raise ConnectorProfileServiceError(
                "connector_instance_unavailable",
                f"Bound ConnectorInstance for {binding.connector_id} is {status}",
                status_code=409,
            )
        connection_bindings.append(
            {
                "connector_id": binding.connector_id,
                "connector_instance_id": str(binding.connector_instance_id),
                "status": status,
                "available": available,
                "expires_at": (
                    connector.expires_at.astimezone(UTC).isoformat()
                    if connector is not None and connector.expires_at is not None
                    else None
                ),
            }
        )
    return connection_bindings


async def resolve_effective_preview(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    processor_id: UUID | None = None,
    node_id: str | None = None,
    request_entries: dict[str, Any] | None = None,
    connector_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve a deterministic secret-free effective preview for one AI use site."""

    ai = await connector_profile_service._get_ai(  # noqa: SLF001 - same domain service boundary
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    if node_id is not None and processor_id is None:
        raise ConnectorProfileServiceError(
            "processor_required_for_node",
            "processor_id is required when node_id is supplied",
        )
    if processor_id is not None:
        snapshot_processor = await connector_profile_service._get_processor(  # noqa: SLF001
            db,
            user_id=user_id,
            processor_id=processor_id,
        )

        if not connector_profile_service._graph_references_processor(ai, processor_id):  # noqa: SLF001
            raise ConnectorProfileServiceError(
                "invalid_processor_use_site",
                "AI graph does not reference the requested Processor",
                status_code=409,
            )
    if node_id is not None:
        node = connector_profile_service._graph_node(ai, str(node_id))  # noqa: SLF001
        if node is None or str(node.get("processor_id") or "") != str(processor_id):
            raise ConnectorProfileServiceError(
                "invalid_node_use_site",
                "AI graph node does not reference the requested Processor",
                status_code=409,
            )

    assignment, profile, revision, profile_entries = await _resolve_profile_layer(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    normalized_request_entries = validate_profile_entries(request_entries or {})
    profile_configs = _configs_from_entries(profile_entries)
    request_configs = _configs_from_entries(normalized_request_entries)

    processor_configs: dict[tuple[str, str], tuple[str, dict[str, Any]]] = (
        _processor_snapshot_overrides(snapshot_processor) if processor_id is not None else {}
    )
    node_configs: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    if processor_id is not None:
        overrides = await connector_profile_service.list_use_site_overrides(
            db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            processor_id=processor_id,
        )
        for override in overrides:
            target = None
            if override.scope_type == "processor" and override.scope_key == "processor":
                target = processor_configs
            elif (
                node_id is not None
                and override.scope_type == "node"
                and override.scope_key == f"node:{node_id}"
            ):
                target = node_configs
            if target is None:
                continue
            for domain, sparse in dict(override.configs or {}).items():
                key = (override.connector_id, domain)
                snapshot = target.get(key)
                if snapshot is not None and snapshot[0] == "snapshot":
                    sparse = {**snapshot[1], **sparse}
                target[key] = (str(override.override_id), sparse)

    selected_keys = set(profile_configs) | set(request_configs) | set(processor_configs) | set(node_configs)
    requested_ids = {str(item or "").strip() for item in (connector_ids or []) if str(item or "").strip()}
    if requested_ids:
        unsupported = sorted(requested_ids - {connector_id for connector_id, _domain in _REGISTERED_KEYS})
        if unsupported:
            raise ConnectorProfileServiceError(
                "unsupported_profile_config",
                f"Connector IDs have no registered secret-free V1 adapter: {unsupported}",
            )
        selected_keys.update(key for key in _REGISTERED_KEYS if key[0] in requested_ids)
    if not selected_keys:
        selected_keys = set(_REGISTERED_KEYS)

    resolution_context = {"db": db, "user_id": user_id}
    configs: dict[str, dict[str, Any]] = {}
    for connector_id, domain in sorted(selected_keys):
        loader = _LOADERS.get((connector_id, domain))
        if loader is None:
            raise ConnectorProfileServiceError(
                "unsupported_profile_config",
                f"Connector/domain has no base loader: {connector_id}/{domain}",
            )
        base_config = _serialize_base_config(await loader(resolution_context))
        layers: list[tuple[str, dict[str, Any]]] = []
        key = (connector_id, domain)
        if key in profile_configs:
            layers.append((f"profile_revision:{revision.revision_id}", profile_configs[key]))
        if key in processor_configs:
            override_id, sparse = processor_configs[key]
            layers.append((f"processor_override:{override_id}", sparse))
        if key in node_configs:
            override_id, sparse = node_configs[key]
            layers.append((f"node_override:{override_id}", sparse))
        if key in request_configs:
            layers.append(("request", request_configs[key]))
        resolved = resolve_domain_config(
            connector_id=connector_id,
            domain=domain,
            base_config=base_config,
            layers=layers,
        )
        configs.setdefault(connector_id, {})[domain] = {
            "config": resolved.config,
            "provenance": resolved.provenance,
            "restrictions": resolved.restrictions,
            "default_source": "user_or_deployment_default",
            "layers": [source for source, _sparse in layers],
        }

    payload: dict[str, Any] = {
        "schema_version": CONNECTOR_PROFILE_EFFECTIVE_PREVIEW_SCHEMA_VERSION,
        "resolver": CONNECTOR_PROFILE_RESOLVER_ID,
        "ai_instance_id": str(ai_instance_id),
        "processor_id": str(processor_id) if processor_id is not None else None,
        "node_id": str(node_id) if node_id is not None else None,
        "profile": _profile_projection(assignment, profile, revision),
        "configs": configs,
        "connection_bindings": await _load_connection_bindings(
            db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            fail_unavailable=False,
        ),
    }
    payload["content_hash"] = canonical_content_hash(payload)
    return payload


async def build_execution_snapshot(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    pipeline_graph: dict[str, Any],
    request_entries: dict[str, Any] | None = None,
    standalone: bool = False,
) -> dict[str, Any]:
    """Freeze graph admission; standalone uses owner defaults, not AI-specific layers.

    ``standalone`` is selected only by the authenticated graph-test route, never
    inferred from a missing AI or accepted from graph/request configuration.
    Processor ownership and base restrictions remain mandatory in both modes.
    """

    if not standalone:
        await connector_profile_service._get_ai(  # noqa: SLF001 - admission ownership check
            db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
    nodes = pipeline_graph.get("nodes") if isinstance(pipeline_graph, dict) else None
    if not isinstance(nodes, dict):
        raise ConnectorProfileServiceError(
            "invalid_execution_graph",
            "Connector Profile admission requires a graph with a nodes object",
            status_code=409,
        )

    use_sites: list[tuple[str, UUID]] = []
    processor_ids: dict[str, UUID] = {}
    for raw_node_id, raw_node in sorted(nodes.items(), key=lambda item: str(item[0])):
        node_id = str(raw_node_id)
        if not isinstance(raw_node, dict):
            raise ConnectorProfileServiceError(
                "invalid_execution_graph",
                f"Graph node {node_id} is not an object",
                status_code=409,
            )
        raw_processor_id = raw_node.get("processor_id")
        if raw_processor_id in (None, ""):
            continue
        try:
            processor_uuid = UUID(str(raw_processor_id))
        except (TypeError, ValueError) as exc:
            raise ConnectorProfileServiceError(
                "invalid_processor_use_site",
                f"Graph node {node_id} has an invalid Processor identity",
                status_code=409,
            ) from exc
        processor_id = str(processor_uuid)
        processor_ids[processor_id] = processor_uuid
        use_sites.append((node_id, processor_uuid))

    snapshot_processors = {}
    for processor_uuid in processor_ids.values():
        snapshot_processors[str(processor_uuid)] = await connector_profile_service._get_processor(  # noqa: SLF001 - admission ownership check
            db,
            user_id=user_id,
            processor_id=processor_uuid,
        )

    assignment, profile, revision, profile_entries = (None, None, None, {}) if standalone else await _resolve_profile_layer(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    normalized_request_entries = validate_profile_entries(request_entries or {})
    profile_configs = _configs_from_entries(profile_entries)
    request_configs = _configs_from_entries(normalized_request_entries)
    base_configs = await _load_all_base_configs(db, user_id=user_id)

    processor_overrides: dict[str, dict[tuple[str, str], tuple[str, dict[str, Any]]]] = {
        processor_id: _processor_snapshot_overrides(snapshot_processors[processor_id]) for processor_id in processor_ids
    }
    node_overrides: dict[str, dict[tuple[str, str], tuple[str, dict[str, Any]]]] = {
        node_id: {} for node_id, _processor_uuid in use_sites
    }
    node_processor_ids = {node_id: str(processor_uuid) for node_id, processor_uuid in use_sites}
    override_rows = [] if standalone else list(
        (
            await db.scalars(
                select(ConnectorUseSiteOverride)
                .where(
                    ConnectorUseSiteOverride.user_id == user_id,
                    ConnectorUseSiteOverride.ai_instance_id == ai_instance_id,
                )
                .order_by(
                    ConnectorUseSiteOverride.processor_id.asc(),
                    ConnectorUseSiteOverride.scope_type.asc(),
                    ConnectorUseSiteOverride.scope_key.asc(),
                    ConnectorUseSiteOverride.connector_id.asc(),
                )
            )
        ).all()
    )
    ignored_stale_overrides: list[dict[str, Any]] = []
    for override in override_rows:
        processor_id = str(override.processor_id)
        target: dict[tuple[str, str], tuple[str, dict[str, Any]]] | None = None
        stale_reason: str | None = None
        if processor_id not in processor_ids:
            stale_reason = "processor_not_in_execution_graph"
        elif override.scope_type == "processor" and override.scope_key == "processor":
            target = processor_overrides[processor_id]
        elif override.scope_type == "node" and str(override.scope_key).startswith("node:"):
            node_id = str(override.scope_key)[5:]
            if node_id not in node_processor_ids:
                stale_reason = "node_not_in_execution_graph"
            elif node_processor_ids[node_id] != processor_id:
                stale_reason = "node_processor_mismatch"
            else:
                target = node_overrides[node_id]
        else:
            stale_reason = "invalid_scope"
        if target is None:
            ignored_stale_overrides.append(
                {
                    "override_id": str(override.override_id),
                    "processor_id": processor_id,
                    "scope_type": str(override.scope_type),
                    "scope_key": str(override.scope_key),
                    "connector_id": str(override.connector_id),
                    "content_hash": str(override.content_hash),
                    "reason": stale_reason or "not_applied",
                }
            )
            continue
        for domain, sparse in sorted(dict(override.configs or {}).items()):
            key = (str(override.connector_id), str(domain))
            snapshot = target.get(key)
            if snapshot is not None and snapshot[0] == "snapshot":
                sparse = {**snapshot[1], **sparse}
            target[key] = (str(override.override_id), _clone_json(sparse))

    processor_views: dict[str, Any] = {}
    for processor_id in sorted(processor_ids):
        processor_views[processor_id] = _build_config_view(
            base_configs=base_configs,
            profile_configs=profile_configs,
            processor_configs=processor_overrides[processor_id],
            node_configs={},
            request_configs=request_configs,
            revision=revision,
        )

    node_views: dict[str, Any] = {}
    for node_id, processor_uuid in use_sites:
        processor_id = str(processor_uuid)
        view = _build_config_view(
            base_configs=base_configs,
            profile_configs=profile_configs,
            processor_configs=processor_overrides[processor_id],
            node_configs=node_overrides[node_id],
            request_configs=request_configs,
            revision=revision,
        )
        view["processor_id"] = processor_id
        view["node_id"] = node_id
        node_views[node_id] = view

    connection_bindings = [] if standalone else await _load_connection_bindings(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        fail_unavailable=True,
    )
    payload: dict[str, Any] = {
        "schema_version": CONNECTOR_PROFILE_EXECUTION_SCHEMA_VERSION,
        "profile_schema_version": PROFILE_SCHEMA_VERSION,
        "resolver": CONNECTOR_PROFILE_RESOLVER_ID,
        "ai_instance_id": str(ai_instance_id),
        "profile": _profile_projection(assignment, profile, revision),
        "graph": {
            "entry_node_id": (
                str(pipeline_graph.get("entry_node_id"))
                if pipeline_graph.get("entry_node_id") is not None
                else None
            ),
            "processor_ids": sorted(processor_ids),
            "use_sites": [
                {"node_id": node_id, "processor_id": str(processor_uuid)}
                for node_id, processor_uuid in use_sites
            ],
        },
        "processor_views": processor_views,
        "node_views": node_views,
        "connection_bindings": connection_bindings,
        "ignored_stale_overrides": sorted(
            ignored_stale_overrides,
            key=lambda item: (item["processor_id"], item["scope_key"], item["connector_id"], item["override_id"]),
        ),
        "request_layer": {
            "present": bool(normalized_request_entries),
            "content_hash": (
                canonical_content_hash(normalized_request_entries)
                if normalized_request_entries
                else None
            ),
        },
    }
    payload["content_hash"] = canonical_content_hash(payload)
    return _clone_json(payload)


def validate_execution_snapshot(
    snapshot: Any,
    *,
    ai_instance_id: UUID | str,
) -> dict[str, Any]:
    """Validate a detached/resumed snapshot without consulting mutable DB state."""

    required_keys = {
        "schema_version",
        "profile_schema_version",
        "resolver",
        "ai_instance_id",
        "profile",
        "graph",
        "processor_views",
        "node_views",
        "connection_bindings",
        "ignored_stale_overrides",
        "request_layer",
        "content_hash",
    }
    if not isinstance(snapshot, dict) or set(snapshot) != required_keys:
        raise ConnectorProfileServiceError(
            "invalid_execution_snapshot",
            "Connector Profile execution snapshot shape is invalid",
            status_code=409,
        )
    supported_runtime_contracts = {
        (
            CONNECTOR_PROFILE_LEGACY_EXECUTION_SCHEMA_VERSION,
            CONNECTOR_PROFILE_LEGACY_RESOLVER_ID,
        ),
        (
            CONNECTOR_PROFILE_EXECUTION_SCHEMA_VERSION,
            CONNECTOR_PROFILE_RESOLVER_ID,
        ),
    }
    if (
        (snapshot.get("schema_version"), snapshot.get("resolver"))
        not in supported_runtime_contracts
        or snapshot.get("profile_schema_version") != PROFILE_SCHEMA_VERSION
    ):
        raise ConnectorProfileServiceError(
            "unsupported_execution_snapshot",
            "Connector Profile execution snapshot version is unsupported",
            status_code=409,
        )
    if str(snapshot.get("ai_instance_id")) != str(ai_instance_id):
        raise ConnectorProfileServiceError(
            "execution_snapshot_ai_mismatch",
            "Connector Profile execution snapshot belongs to a different AI",
            status_code=409,
        )
    if not isinstance(snapshot.get("processor_views"), dict) or not isinstance(snapshot.get("node_views"), dict):
        raise ConnectorProfileServiceError(
            "invalid_execution_snapshot",
            "Connector Profile execution views are invalid",
            status_code=409,
        )
    if not isinstance(snapshot.get("connection_bindings"), list) or not isinstance(
        snapshot.get("ignored_stale_overrides"), list
    ):
        raise ConnectorProfileServiceError(
            "invalid_execution_snapshot",
            "Connector Profile execution metadata is invalid",
            status_code=409,
        )
    unsigned = _clone_json(snapshot)
    provided_hash = str(unsigned.pop("content_hash", ""))
    if len(provided_hash) != 64 or canonical_content_hash(unsigned) != provided_hash:
        raise ConnectorProfileServiceError(
            "execution_snapshot_hash_mismatch",
            "Connector Profile execution snapshot integrity check failed",
            status_code=409,
        )
    return _clone_json(snapshot)


def project_execution_view(
    snapshot: dict[str, Any],
    *,
    processor_id: UUID | str,
    node_id: str,
) -> dict[str, Any]:
    """Select one precomputed node view and map it to existing provider keys."""

    node_views = snapshot.get("node_views")
    view = node_views.get(str(node_id)) if isinstance(node_views, dict) else None
    if not isinstance(view, dict) or str(view.get("processor_id")) != str(processor_id):
        raise ConnectorProfileServiceError(
            "execution_snapshot_use_site_missing",
            "Connector Profile execution snapshot has no matching Processor/node view",
            status_code=409,
        )
    configs = view.get("configs")
    if not isinstance(configs, dict):
        raise ConnectorProfileServiceError(
            "invalid_execution_snapshot",
            "Connector Profile node view configs are invalid",
            status_code=409,
        )

    projected: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    restrictions: dict[str, Any] = {}
    layers: dict[str, Any] = {}
    for connector_id, connector_configs in sorted(configs.items()):
        if not isinstance(connector_configs, dict):
            raise ConnectorProfileServiceError(
                "invalid_execution_snapshot",
                "Connector Profile connector view is invalid",
                status_code=409,
            )
        for domain, resolution in sorted(connector_configs.items()):
            if not isinstance(resolution, dict) or not isinstance(resolution.get("config"), dict):
                raise ConnectorProfileServiceError(
                    "invalid_execution_snapshot",
                    "Connector Profile domain view is invalid",
                    status_code=409,
                )
            projected[f"{domain}_config"] = _clone_json(resolution["config"])
            provenance[domain] = {
                "connector_id": connector_id,
                "fields": _clone_json(resolution.get("provenance") or {}),
            }
            restrictions[domain] = {
                "connector_id": connector_id,
                "fields": _clone_json(resolution.get("restrictions") or {}),
            }
            layers[domain] = {
                "connector_id": connector_id,
                "sources": _clone_json(resolution.get("layers") or []),
            }

    projected.update(
        {
            "connector_profile_snapshot_hash": snapshot["content_hash"],
            "connector_profile_resolution": _clone_json(snapshot.get("profile")),
            "connector_profile_use_site": {
                "ai_instance_id": str(snapshot["ai_instance_id"]),
                "processor_id": str(processor_id),
                "node_id": str(node_id),
            },
            "connector_profile_config_provenance": provenance,
            "connector_profile_config_restrictions": restrictions,
            "connector_profile_config_layers": layers,
            "connector_profile_connection_bindings": _clone_json(snapshot.get("connection_bindings") or []),
            "connector_profile_ignored_stale_overrides": _clone_json(
                snapshot.get("ignored_stale_overrides") or []
            ),
        }
    )
    return projected


__all__ = [
    "build_execution_snapshot",
    "extract_execution_request_entries",
    "project_execution_view",
    "resolve_effective_preview",
    "validate_execution_snapshot",
]
