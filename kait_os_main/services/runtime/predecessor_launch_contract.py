"""Predecessor-owned launch authority for managed restart dispatch.

Start-KAIT builds this contract from its effective launch parameters and exports
it to the backend process. The admin restart surface may consume this trusted
process environment projection, but public tool parameters and request context
never author expected schema or fleet topology.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import UUID

PREDECESSOR_LAUNCH_CONTRACT_ENV = "KAIT_PREDECESSOR_LAUNCH_CONTRACT_JSON"
PREDECESSOR_LAUNCH_CONTRACT_SCHEMA = "kait.predecessor_launch_contract.v1"
MANAGED_RESTART_MINIMUM_PREDECESSOR_REVISION = "20260815_add_managed_restart_operations"


class PredecessorLaunchContractError(ValueError):
    """Fail-closed launch authority parsing error with a stable code."""

    def __init__(self, code: str, detail: Mapping[str, Any] | None = None):
        self.code = str(code)
        self.detail = dict(detail or {})
        super().__init__(self.code)


def _versions_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _literal_assignment(module: ast.Module, name: str) -> Any:
    for node in module.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            continue
        try:
            return ast.literal_eval(node.value)
        except (TypeError, ValueError, SyntaxError) as exc:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_revision_invalid", {"field": name}
            ) from exc
    return None


def _load_alembic_revision_graph(
    *, versions_dir: Path | None = None
) -> tuple[dict[str, tuple[str, ...]], str]:
    """Return the validated source revision graph and its single head."""

    root = Path(versions_dir) if versions_dir is not None else _versions_dir()
    revisions: dict[str, tuple[str, ...]] = {}
    referenced: set[str] = set()
    if not root.is_dir():
        raise PredecessorLaunchContractError("predecessor_launch_contract_revision_source_missing")
    for path in sorted(root.glob("*.py")):
        try:
            module = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except (OSError, SyntaxError) as exc:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_revision_source_invalid", {"file": path.name}
            ) from exc
        revision = _literal_assignment(module, "revision")
        if revision is None:
            continue
        if not isinstance(revision, str) or not revision.strip() or revision in revisions:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_revision_invalid", {"file": path.name}
            )
        down_revision = _literal_assignment(module, "down_revision")
        if isinstance(down_revision, str):
            parents = (down_revision,)
        elif isinstance(down_revision, (tuple, list)):
            if not all(isinstance(item, str) and item for item in down_revision):
                raise PredecessorLaunchContractError(
                    "predecessor_launch_contract_revision_invalid",
                    {"file": path.name, "field": "down_revision"},
                )
            parents = tuple(down_revision)
        elif down_revision is None:
            parents = ()
        else:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_revision_invalid",
                {"file": path.name, "field": "down_revision"},
            )
        revisions[revision] = parents
        referenced.update(parents)

    missing = sorted(referenced - set(revisions))
    if missing:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_revision_source_invalid",
            {"missing_revisions": missing},
        )
    heads = sorted(set(revisions) - referenced)
    if len(heads) != 1:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_revision_head_not_single",
            {"head_count": len(heads), "heads": heads},
        )
    return revisions, heads[0]


def resolve_single_alembic_head_revision(*, versions_dir: Path | None = None) -> str:
    """Return the one source-graph Alembic head, rejecting ambiguity or damage."""

    _revisions, head = _load_alembic_revision_graph(versions_dir=versions_dir)
    return head


def _revision_lineage(
    revisions: Mapping[str, tuple[str, ...]], revision: str
) -> set[str]:
    pending = [revision] if revision in revisions else []
    lineage: set[str] = set()
    while pending:
        current = pending.pop()
        if current in lineage:
            continue
        lineage.add(current)
        pending.extend(revisions[current])
    return lineage


def _revision_can_promote_to_source_head(
    revision: str, *, versions_dir: Path | None = None
) -> tuple[bool, str]:
    """Accept only restart-capable predecessors on the current source lineage."""

    revisions, head = _load_alembic_revision_graph(versions_dir=versions_dir)
    minimum = MANAGED_RESTART_MINIMUM_PREDECESSOR_REVISION
    if minimum not in revisions:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_revision_source_invalid",
            {"missing_managed_restart_minimum": minimum},
        )
    source_lineage = _revision_lineage(revisions, head)
    predecessor_lineage = _revision_lineage(revisions, revision)
    return revision in source_lineage and minimum in predecessor_lineage, head


def prove_managed_restart_schema_handoff(
    *,
    predecessor_revision: str,
    database_revisions: Sequence[str],
    source_head: str | None = None,
    versions_dir: Path | None = None,
) -> dict[str, str]:
    """Prove a bounded predecessor <= database <= successor schema handoff."""

    revisions, current_source_head = _load_alembic_revision_graph(
        versions_dir=versions_dir
    )
    predecessor = str(predecessor_revision or "").strip()
    expected_source_head = str(source_head or current_source_head).strip()
    if expected_source_head != current_source_head:
        raise PredecessorLaunchContractError(
            "managed_restart_schema_handoff_source_head_conflict",
            {
                "captured_source_head": expected_source_head or None,
                "current_source_head": current_source_head,
            },
        )

    normalized_database_revisions = tuple(
        sorted(
            str(revision or "").strip()
            for revision in database_revisions
            if str(revision or "").strip()
        )
    )
    if len(normalized_database_revisions) != 1:
        raise PredecessorLaunchContractError(
            "managed_restart_schema_handoff_database_revision_not_single",
            {"database_revisions": list(normalized_database_revisions)},
        )
    database_revision = normalized_database_revisions[0]

    minimum = MANAGED_RESTART_MINIMUM_PREDECESSOR_REVISION
    source_lineage = _revision_lineage(revisions, current_source_head)
    predecessor_lineage = _revision_lineage(revisions, predecessor)
    database_lineage = _revision_lineage(revisions, database_revision)
    predecessor_supported = (
        predecessor in source_lineage and minimum in predecessor_lineage
    )
    database_on_forward_path = (
        database_revision in source_lineage
        and predecessor in database_lineage
    )
    if not predecessor_supported or not database_on_forward_path:
        raise PredecessorLaunchContractError(
            "managed_restart_schema_handoff_revision_conflict",
            {
                "predecessor_revision": predecessor or None,
                "database_revision": database_revision,
                "source_head": current_source_head,
                "minimum_supported_revision": minimum,
            },
        )
    return {
        "predecessor_revision": predecessor,
        "database_revision": database_revision,
        "successor_revision": current_source_head,
    }


def _canonical_uuid(value: Any, *, field: str) -> str:
    try:
        parsed = UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_invalid", {"field": field}
        ) from exc
    if parsed.int == 0 or str(value) != str(parsed):
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_invalid", {"field": field}
        )
    return str(parsed)


def _integer(value: Any, *, field: str, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_invalid", {"field": field}
        )
    if value < 0 or (value == 0 and not allow_zero):
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_invalid", {"field": field}
        )
    return value


def _required_components(*, graph_worker_count: int, memory_worker_count: int) -> list[str]:
    return sorted(
        ["backend", "launcher"]
        + [f"graph_worker:{index}" for index in range(1, graph_worker_count + 1)]
        + [f"memory_worker:{index}" for index in range(1, memory_worker_count + 1)]
    )


def build_predecessor_launch_contract(
    *,
    launcher_generation: str,
    launch_profile: str,
    graph_worker_count: int,
    graph_worker_max_jobs: int,
    memory_worker_count: int,
    memory_worker_max_jobs: int,
) -> dict[str, Any]:
    """Build the exact contract from Start-KAIT's effective parameters."""

    launcher = _canonical_uuid(launcher_generation, field="launcher_generation")
    profile = str(launch_profile or "").strip()
    if profile not in {"Development", "Production"}:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_invalid", {"field": "launch_profile"}
        )
    graph_count = _integer(graph_worker_count, field="graph_worker.count")
    graph_jobs = _integer(graph_worker_max_jobs, field="graph_worker.max_jobs")
    memory_count = _integer(memory_worker_count, field="memory_worker.count", allow_zero=True)
    memory_jobs = _integer(memory_worker_max_jobs, field="memory_worker.max_jobs")
    return {
        "schema_version": PREDECESSOR_LAUNCH_CONTRACT_SCHEMA,
        "launcher_generation": launcher,
        "expected_schema_revision": resolve_single_alembic_head_revision(),
        "topology": {
            "launch_profile": profile,
            "graph_worker": {"count": graph_count, "max_jobs": graph_jobs},
            "memory_worker": {"count": memory_count, "max_jobs": memory_jobs},
            "required_components": _required_components(
                graph_worker_count=graph_count, memory_worker_count=memory_count
            ),
        },
    }


def canonical_predecessor_launch_contract_json(contract: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(contract), ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def parse_predecessor_launch_contract(
    raw: str,
    *,
    trusted_launcher_generation: str | None,
    managed_expected_schema_revision: str | None = None,
    managed_topology_json: str | None = None,
) -> dict[str, Any]:
    """Strictly parse and cross-check the backend's predecessor-owned projection."""

    try:
        value = json.loads(str(raw or ""))
    except (TypeError, ValueError) as exc:
        raise PredecessorLaunchContractError("predecessor_launch_contract_malformed") from exc
    if not isinstance(value, dict) or set(value) != {
        "schema_version", "launcher_generation", "expected_schema_revision", "topology"
    }:
        raise PredecessorLaunchContractError("predecessor_launch_contract_partial_or_extra")
    if value.get("schema_version") != PREDECESSOR_LAUNCH_CONTRACT_SCHEMA:
        raise PredecessorLaunchContractError("predecessor_launch_contract_schema_mismatch")

    launcher = _canonical_uuid(value.get("launcher_generation"), field="launcher_generation")
    trusted_launcher = _canonical_uuid(
        trusted_launcher_generation, field="KAIT_LAUNCHER_GENERATION"
    )
    if launcher != trusted_launcher:
        raise PredecessorLaunchContractError("predecessor_launch_contract_launcher_conflict")

    revision = str(value.get("expected_schema_revision") or "").strip()
    revision_can_promote, source_head = _revision_can_promote_to_source_head(revision)
    if not revision_can_promote:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_revision_conflict",
            {
                "predecessor_revision": revision or None,
                "source_head": source_head,
                "minimum_supported_revision": MANAGED_RESTART_MINIMUM_PREDECESSOR_REVISION,
            },
        )

    topology = value.get("topology")
    if not isinstance(topology, dict) or set(topology) != {
        "launch_profile", "graph_worker", "memory_worker", "required_components"
    }:
        raise PredecessorLaunchContractError("predecessor_launch_contract_topology_invalid")
    profile = str(topology.get("launch_profile") or "").strip()
    if profile not in {"Development", "Production"}:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_topology_invalid", {"field": "launch_profile"}
        )
    normalized_roles: dict[str, dict[str, int]] = {}
    for role, allow_zero in (("graph_worker", False), ("memory_worker", True)):
        role_value = topology.get(role)
        if not isinstance(role_value, dict) or set(role_value) != {"count", "max_jobs"}:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_topology_invalid", {"field": role}
            )
        normalized_roles[role] = {
            "count": _integer(role_value.get("count"), field=f"{role}.count", allow_zero=allow_zero),
            "max_jobs": _integer(role_value.get("max_jobs"), field=f"{role}.max_jobs"),
        }
    expected_components = _required_components(
        graph_worker_count=normalized_roles["graph_worker"]["count"],
        memory_worker_count=normalized_roles["memory_worker"]["count"],
    )
    if topology.get("required_components") != expected_components:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_topology_invalid", {"field": "required_components"}
        )
    normalized = {
        "schema_version": PREDECESSOR_LAUNCH_CONTRACT_SCHEMA,
        "launcher_generation": launcher,
        "expected_schema_revision": revision,
        "topology": {
            "launch_profile": profile,
            "graph_worker": normalized_roles["graph_worker"],
            "memory_worker": normalized_roles["memory_worker"],
            "required_components": expected_components,
        },
    }
    if value != normalized:
        raise PredecessorLaunchContractError("predecessor_launch_contract_not_canonical")

    managed_revision = str(managed_expected_schema_revision or "").strip()
    if managed_revision and managed_revision != revision:
        raise PredecessorLaunchContractError(
            "predecessor_launch_contract_managed_revision_conflict"
        )
    managed_topology = str(managed_topology_json or "").strip()
    if managed_topology:
        try:
            parsed_managed_topology = json.loads(managed_topology)
        except ValueError as exc:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_managed_topology_malformed"
            ) from exc
        if parsed_managed_topology != normalized["topology"]:
            raise PredecessorLaunchContractError(
                "predecessor_launch_contract_managed_topology_conflict"
            )
    return normalized


def load_predecessor_launch_contract_from_environment(
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    raw = str(env.get(PREDECESSOR_LAUNCH_CONTRACT_ENV) or "").strip()
    if not raw:
        raise PredecessorLaunchContractError("predecessor_launch_contract_missing")
    return parse_predecessor_launch_contract(
        raw,
        trusted_launcher_generation=env.get("KAIT_LAUNCHER_GENERATION"),
        managed_expected_schema_revision=env.get("KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION"),
        managed_topology_json=env.get("KAIT_MANAGED_RESTART_TOPOLOGY_JSON"),
    )


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--launcher-generation", required=True)
    parser.add_argument("--launch-profile", required=True, choices=("Development", "Production"))
    parser.add_argument("--graph-worker-count", required=True, type=int)
    parser.add_argument("--graph-worker-max-jobs", required=True, type=int)
    parser.add_argument("--memory-worker-count", required=True, type=int)
    parser.add_argument("--memory-worker-max-jobs", required=True, type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_cli_parser().parse_args(argv)
    contract = build_predecessor_launch_contract(
        launcher_generation=args.launcher_generation,
        launch_profile=args.launch_profile,
        graph_worker_count=args.graph_worker_count,
        graph_worker_max_jobs=args.graph_worker_max_jobs,
        memory_worker_count=args.memory_worker_count,
        memory_worker_max_jobs=args.memory_worker_max_jobs,
    )
    print(canonical_predecessor_launch_contract_json(contract))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
