"""Canonical helpers for resolving edge target references.

This module centralizes how node references are interpreted across edge
validation, indexing, and execution paths.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from kait_os_main.core.common.enums import EdgeType

from .field_spec import EdgeFieldSpec, resolve_field

_TARGET_KEYS = ("node_id", "target", "id")
_TARGET_KEYS_WITH_NEXT = ("node_id", "target", "id", "next")


def resolve_target_selector(
    value: Any,
    *,
    source: str,
    required: bool = False,
    allow_next: bool = True,
) -> str | None:
    """Strictly resolve one selector and reject malformed or conflicting aliases."""
    if value is None:
        if required:
            raise ValueError(f"{source} requires a node selector")
        return None

    if isinstance(value, str):
        normalized = value.strip()
        if normalized:
            return normalized
        raise ValueError(f"Invalid node selector for {source}: node ID must be non-empty")

    if not isinstance(value, dict):
        raise ValueError(
            f"Invalid node selector for {source}: expected a non-empty node ID string "
            "or target object"
        )

    candidate_keys = _TARGET_KEYS_WITH_NEXT if allow_next else _TARGET_KEYS
    present_keys = [key for key in candidate_keys if key in value]
    if not present_keys:
        expected = "/".join(candidate_keys)
        raise ValueError(f"Invalid node selector for {source}: expected object with {expected}")

    resolved: list[tuple[str, str]] = []
    for key in present_keys:
        candidate = value[key]
        target_id = resolve_target_selector(
            candidate,
            source=f"{source}.{key}",
            required=True,
            allow_next=allow_next,
        )
        assert target_id is not None
        resolved.append((key, target_id))

    first_key, first_target = resolved[0]
    conflicts = [(key, target_id) for key, target_id in resolved[1:] if target_id != first_target]
    if conflicts:
        rendered = ", ".join(
            f"{key}={target_id!r}" for key, target_id in [(first_key, first_target), *conflicts]
        )
        raise ValueError(f"Conflicting node selector aliases for {source}: {rendered}")
    return first_target


def resolve_condition_target(
    condition: Any,
    *,
    source: str,
    fallback_target: str | None = None,
) -> str | None:
    """Resolve a condition's selector aliases with the same semantics as runtime."""
    if not isinstance(condition, dict):
        raise ValueError(f"{source} must be a condition object")

    selector_payload = {key: condition[key] for key in _TARGET_KEYS_WITH_NEXT if key in condition}
    if not selector_payload:
        return fallback_target
    return resolve_target_selector(
        selector_payload,
        source=source,
        required=True,
        allow_next=True,
    )


def resolve_target_collection(
    value: Any,
    *,
    source: str,
    expand_dict_values: bool = True,
    allow_next: bool = True,
) -> list[str]:
    """Strictly normalize a selector collection without dropping invalid members."""
    if value is None:
        raise ValueError(f"{source} must not be null")

    if isinstance(value, dict):
        if any(key in value for key in (_TARGET_KEYS_WITH_NEXT if allow_next else _TARGET_KEYS)):
            raw_items = [value]
        elif expand_dict_values:
            raw_items = list(value.values())
        else:
            raw_items = [value]
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        raw_items = list(value)
    else:
        raw_items = [value]

    return [
        resolve_target_selector(
            item,
            source=f"{source}[{index}]",
            required=True,
            allow_next=allow_next,
        )
        for index, item in enumerate(raw_items)
    ]


def resolve_target_mapping(
    value: Any,
    *,
    source: str,
    allow_next: bool = False,
) -> dict[str, str]:
    """Strictly normalize a route-name to node-selector mapping."""
    if value is None:
        raise ValueError(f"{source} must not be null")
    if not isinstance(value, dict):
        raise ValueError(f"{source} must be an object mapping route names to node selectors")
    return {
        route_name: resolve_target_selector(
            selector,
            source=f"{source}.{route_name}",
            required=True,
            allow_next=allow_next,
        )
        for route_name, selector in value.items()
    }


def resolve_field_presence(
    edge_data: dict[str, Any],
    config_data: dict[str, Any],
    edge_type: str,
    field_name: str,
) -> tuple[bool, Any]:
    """Read a field using FieldDef alias precedence while preserving explicit null."""
    spec = EdgeFieldSpec.get(edge_type)
    if not spec or field_name not in spec.fields:
        return False, None

    field_def = spec.fields[field_name]
    for alias in field_def.aliases:
        if field_def.from_top_level and alias in edge_data:
            return True, edge_data[alias]
        if alias in config_data:
            return True, config_data[alias]
    return False, field_def.default


def resolve_manifest_target(
    edge_data: dict[str, Any],
    config_data: dict[str, Any],
    edge_type: str,
    field_name: str,
    *,
    source: str | None = None,
    required: bool = False,
    allow_next: bool = False,
) -> str | None:
    """Resolve one manifest selector while distinguishing absence from explicit null."""
    field_source = source or f"{edge_type}.{field_name}"
    present, raw_value = resolve_field_presence(
        edge_data,
        config_data,
        edge_type,
        field_name,
    )
    if not present:
        if required:
            raise ValueError(f"{field_source} requires a node selector")
        return None
    return resolve_target_selector(
        raw_value,
        source=field_source,
        required=True,
        allow_next=allow_next,
    )


def resolve_condition_collection(
    value: Any,
    *,
    source: str,
    allow_single_mapping: bool = False,
) -> list[dict[str, Any]]:
    """Validate condition containers without silently dropping malformed members."""
    if value is None:
        raise ValueError(f"{source} must not be null")
    if allow_single_mapping and isinstance(value, dict):
        raw_conditions = [value]
    elif isinstance(value, list):
        raw_conditions = value
    else:
        raise ValueError(f"{source} must be a list of condition objects")

    conditions: list[dict[str, Any]] = []
    for index, condition in enumerate(raw_conditions):
        if not isinstance(condition, dict):
            raise ValueError(f"{source}[{index}] must be a condition object")
        conditions.append(condition)
    return conditions


def resolve_parallel_merge_target(edge_data: dict[str, Any]) -> str | None:
    """Resolve the optional parallel merge selector without treating explicit null as absence."""
    from ..execution.parallel_policy import ParallelExecutionPolicy

    raw_data = edge_data.get("data")
    config_data = raw_data if isinstance(raw_data, dict) else {}
    aliases = ("merge_node_id", "merge_node", "merge_target")
    present_values = [
        value
        for container in (edge_data, config_data)
        for alias in aliases
        if alias in container
        for value in (container[alias],)
    ]
    if not present_values:
        return None
    if any(value is None for value in present_values):
        raise ValueError("parallel.merge_node must not be null")

    raw_merge_target = ParallelExecutionPolicy.resolve_merge_node(edge_data)
    return resolve_target_selector(
        raw_merge_target,
        source="parallel.merge_node",
        required=True,
        allow_next=False,
    )


def extract_target_id(value: Any, *, allow_next: bool = True) -> str | None:
    """Extract a node id from string/dict target payloads."""
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None

    if not isinstance(value, dict):
        return None

    candidate_keys = _TARGET_KEYS_WITH_NEXT if allow_next else _TARGET_KEYS
    for key in candidate_keys:
        candidate = value.get(key)
        if isinstance(candidate, str):
            normalized = candidate.strip()
            if normalized:
                return normalized
    return None


def coerce_target_values(
    value: Any,
    *,
    expand_dict_values: bool = True,
) -> list[Any]:
    """Normalize arbitrary target payload into a list of candidate values."""
    if value is None:
        return []

    if isinstance(value, dict):
        if expand_dict_values:
            return [item for item in value.values() if item is not None]
        return [value]

    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        return [item for item in value if item is not None]

    return [value]



def _normalize_parallel_target_element(value: Any, *, source: str) -> str:
    try:
        target_id = resolve_target_selector(
            value,
            source=source,
            required=True,
            allow_next=True,
        )
    except ValueError as exc:
        raise ValueError(f"Invalid parallel target in {source}: {exc}") from exc
    assert target_id is not None
    return target_id


def _normalize_parallel_target_candidate(value: Any, *, source: str) -> list[str]:
    if isinstance(value, dict):
        if any(key in value for key in _TARGET_KEYS_WITH_NEXT):
            raw_items = [value]
        else:
            raw_items = list(value.values())
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        raw_items = list(value)
    else:
        raw_items = [value]

    targets: list[str] = []
    for item in raw_items:
        targets.append(_normalize_parallel_target_element(item, source=source))

    if not targets:
        raise ValueError(f"Parallel target field {source} must define at least one valid target")
    return targets


def resolve_parallel_targets(edge_data: dict[str, Any]) -> list[str]:
    """Resolve parallel target aliases without silent precedence.

    Plural ``targets`` values are ordered launch sequences, so ordering and
    duplicates are significant when compatibility fields are compared. The
    legacy singular ``target`` may mirror the first item of a plural sequence;
    this preserves the graph edge's visual target while keeping the complete
    branch list canonical.
    """
    if not isinstance(edge_data, dict):
        return []

    raw_data = edge_data.get("data")
    config_data = raw_data if isinstance(raw_data, dict) else {}
    plural_candidates: list[tuple[str, list[str]]] = []
    singular_candidates: list[tuple[str, list[str]]] = []

    for source, container in (("edge", edge_data), ("edge.data", config_data)):
        if "targets" in container:
            field_source = f"{source}.targets"
            plural_candidates.append(
                (
                    field_source,
                    _normalize_parallel_target_candidate(container["targets"], source=field_source),
                )
            )
        if "target" in container:
            field_source = f"{source}.target"
            singular_targets = _normalize_parallel_target_candidate(
                container["target"],
                source=field_source,
            )
            if len(singular_targets) != 1:
                raise ValueError(f"Parallel singular target field {field_source} must resolve to exactly one target")
            singular_candidates.append((field_source, singular_targets))

    if plural_candidates:
        first_source, resolved = plural_candidates[0]
        conflicts = [
            (source, targets)
            for source, targets in plural_candidates[1:]
            if targets != resolved
        ]
        expected_singular = resolved[:1]
        conflicts.extend(
            (source, targets)
            for source, targets in singular_candidates
            if targets != expected_singular
        )
    elif singular_candidates:
        first_source, resolved = singular_candidates[0]
        conflicts = [
            (source, targets)
            for source, targets in singular_candidates[1:]
            if targets != resolved
        ]
    else:
        return []

    if conflicts:
        rendered = ", ".join(
            f"{source}={targets!r}"
            for source, targets in [(first_source, resolved), *conflicts]
        )
        raise ValueError(
            "Conflicting parallel targets values across canonical/legacy fields: " + rendered
        )
    return list(resolved)


def resolve_single_target(
    edge_data: dict[str, Any],
    config_data: dict[str, Any],
    edge_type: str,
    *,
    allow_next: bool = True,
    required: bool = False,
) -> str | None:
    """Resolve the canonical single target while preserving field presence."""
    present = False
    target_value: Any = None

    spec = EdgeFieldSpec.get(edge_type)
    if spec and "target" in spec.fields:
        present, target_value = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            "target",
        )

    if not present:
        for container, alias in (
            (edge_data, "target"),
            (edge_data, "to"),
            (config_data, "target"),
            (config_data, "to"),
        ):
            if alias in container:
                present = True
                target_value = container[alias]
                break

    if not present:
        if required:
            raise ValueError(f"{edge_type}.target requires a node selector")
        return None

    return resolve_target_selector(
        target_value,
        source=f"{edge_type}.target",
        required=True,
        allow_next=allow_next,
    )


def normalize_edge_type(value: Any) -> str:
    if isinstance(value, EdgeType):
        return value.value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized:
            return normalized
    return EdgeType.LINEAR.value


def _resolve_field_safe(
    edge_data: dict[str, Any],
    config_data: dict[str, Any],
    edge_type: str,
    field_name: str,
) -> Any:
    try:
        return resolve_field(edge_data, config_data, edge_type, field_name)
    except KeyError:
        return None


def _append_target(
    targets: list[str],
    value: Any,
    *,
    source: str,
    allow_next: bool = True,
) -> None:
    target_id = resolve_target_selector(
        value,
        source=source,
        required=value is not None,
        allow_next=allow_next,
    )
    if target_id and target_id not in targets:
        targets.append(target_id)


def resolve_edge_targets(edge_data: dict[str, Any]) -> list[str]:
    """Resolve all potential target node ids for an edge payload."""
    if not isinstance(edge_data, dict):
        return []

    raw_data = edge_data.get("data")
    config_data = raw_data if isinstance(raw_data, dict) else {}
    edge_type = normalize_edge_type(edge_data.get("type"))
    targets: list[str] = []

    if edge_type == EdgeType.LINEAR.value:
        _append_target(
            targets,
            resolve_single_target(edge_data, config_data, edge_type, required=True),
            source="linear.target",
        )
        return targets

    if edge_type == EdgeType.CYCLIC.value:
        primary_target = resolve_single_target(edge_data, config_data, edge_type)
        if primary_target is None:
            primary_target = edge_data.get("source")
        _append_target(targets, primary_target, source="cyclic.target")
        conditions_present, raw_conditions = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            "conditions",
        )
        condition_values = (
            resolve_condition_collection(
                raw_conditions,
                source="cyclic.conditions",
                allow_single_mapping=True,
            )
            if conditions_present
            else []
        )
        for index, condition in enumerate(condition_values):
            condition_target = resolve_condition_target(
                condition,
                source=f"cyclic.conditions[{index}]",
            )
            _append_target(
                targets,
                condition_target,
                source=f"cyclic.conditions[{index}].target",
            )
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "exit_node",
                source="cyclic.exit_node",
                allow_next=False,
            ),
            source="cyclic.exit_node",
            allow_next=False,
        )
        return targets

    if edge_type == EdgeType.PARALLEL.value:
        parallel_targets = resolve_parallel_targets(edge_data)
        merge_target = resolve_parallel_merge_target(edge_data)
        if merge_target is not None and merge_target not in parallel_targets:
            parallel_targets.append(merge_target)
        return parallel_targets

    if edge_type == EdgeType.AWAIT.value:
        targets_present, raw_targets = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            "targets",
        )
        if targets_present:
            for target_id in resolve_target_collection(
                raw_targets,
                source="await.targets",
                expand_dict_values=True,
                allow_next=False,
            ):
                _append_target(targets, target_id, source="await.targets", allow_next=False)
        if not targets:
            _append_target(
                targets,
                resolve_single_target(edge_data, config_data, edge_type, allow_next=False),
                source="await.target",
                allow_next=False,
            )
        return targets

    if edge_type == EdgeType.CONDITIONAL.value:
        conditions_present, raw_conditions = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            "conditions",
        )
        shared_present = "target" in edge_data or "target" in config_data
        shared_raw = edge_data["target"] if "target" in edge_data else config_data.get("target")
        shared_target = (
            resolve_target_selector(
                shared_raw,
                source="conditional.target",
                required=True,
                allow_next=True,
            )
            if shared_present
            else None
        )
        condition_values = (
            resolve_condition_collection(raw_conditions, source="conditional.conditions")
            if conditions_present
            else []
        )
        if condition_values:
            for index, condition in enumerate(condition_values):
                condition_target = resolve_condition_target(
                    condition,
                    source=f"conditional.conditions[{index}]",
                    fallback_target=shared_target,
                )
                _append_target(
                    targets,
                    condition_target,
                    source=f"conditional.conditions[{index}].target",
                )
        elif shared_target:
            _append_target(targets, shared_target, source="conditional.target")
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "default_node_id",
                source="conditional.default_node_id",
                allow_next=False,
            ),
            source="conditional.default_node_id",
            allow_next=False,
        )
        return targets

    if edge_type in {EdgeType.SELECTIVE.value, EdgeType.ROUTING.value}:
        field_name = "targets" if edge_type == EdgeType.SELECTIVE.value else "routes"
        routes_present, raw_routes = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            field_name,
        )
        if routes_present:
            route_targets = resolve_target_mapping(
                raw_routes,
                source=f"{edge_type}.{field_name}",
                allow_next=False,
            )
            for route_name, target_id in route_targets.items():
                _append_target(
                    targets,
                    target_id,
                    source=f"{edge_type}.{field_name}.{route_name}",
                    allow_next=False,
                )
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "fallback",
                source=f"{edge_type}.fallback",
                allow_next=False,
            ),
            source=f"{edge_type}.fallback",
            allow_next=False,
        )
        return targets

    if edge_type == EdgeType.ERROR.value:
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "error_node",
                source="error.error_node_id",
                required=True,
                allow_next=False,
            ),
            source="error.error_node_id",
            allow_next=False,
        )
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "continue_node",
                source="error.continue_node",
                allow_next=False,
            ),
            source="error.continue_node",
            allow_next=False,
        )
        return targets

    if edge_type == EdgeType.INTERRUPT.value:
        continue_present, raw_continue = resolve_field_presence(
            edge_data,
            config_data,
            edge_type,
            "continue_node",
        )
        if not continue_present and "target" in edge_data:
            continue_present = True
            raw_continue = edge_data["target"]
        if not continue_present:
            raise ValueError("interrupt.continue_node_id requires a node selector")
        _append_target(
            targets,
            resolve_target_selector(
                raw_continue,
                source="interrupt.continue_node_id",
                required=True,
                allow_next=False,
            ),
            source="interrupt.continue_node_id",
            allow_next=False,
        )
        _append_target(
            targets,
            resolve_manifest_target(
                edge_data,
                config_data,
                edge_type,
                "reject_node",
                source="interrupt.reject_node",
                allow_next=False,
            ),
            source="interrupt.reject_node",
            allow_next=False,
        )
        return targets

    _append_target(
        targets,
        resolve_single_target(edge_data, config_data, edge_type),
        source=f"{edge_type}.target",
    )
    raw_targets = edge_data.get("targets") or config_data.get("targets")
    if raw_targets is not None:
        for index, target_id in enumerate(
            resolve_target_collection(
                raw_targets,
                source=f"{edge_type}.targets",
                expand_dict_values=True,
            )
        ):
            _append_target(
                targets,
                target_id,
                source=f"{edge_type}.targets[{index}]",
            )
    return targets


__all__ = [
    "normalize_edge_type",
    "extract_target_id",
    "coerce_target_values",
    "resolve_target_selector",
    "resolve_condition_target",
    "resolve_target_collection",
    "resolve_target_mapping",
    "resolve_field_presence",
    "resolve_manifest_target",
    "resolve_condition_collection",
    "resolve_single_target",
    "resolve_parallel_targets",
    "resolve_parallel_merge_target",
    "resolve_edge_targets",
]
