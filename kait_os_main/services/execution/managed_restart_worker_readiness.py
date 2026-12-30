"""Worker-side managed-restart v2 readiness evidence.

Backend (``startup.lifecycle``) and graph workers already prove from their own
process that they started inside the exact durable managed-restart dispatch and
are ready to serve.  The launcher waits for one receipt per entry of
``required_components`` before it completes the operation, so any required role
without a recorder makes the whole managed restart time out and the operation
never completes.

This module owns the generic worker-side identity/verify/record contract.  It is
parameterized by launcher role, so a process can only ever claim the receipt for
its own topology slot: the role must exist in the dispatch topology and the
launcher/worker index and count must agree with that role's count.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

#: Launcher roles that carry their own readiness receipt.
MANAGED_RESTART_WORKER_ROLES = ("graph_worker", "memory_worker")

_MANAGED_RESTART_ENVELOPE_FIELDS = (
    "KAIT_MANAGED_RESTART_OPERATION_ID",
    "KAIT_MANAGED_RESTART_ADMISSION_GENERATION",
    "KAIT_MANAGED_RESTART_DISPATCH_ID",
    "KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST",
    "KAIT_MANAGED_RESTART_CHALLENGE",
    "KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION",
    "KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION",
    "KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST",
    "KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION",
    "KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID",
    "KAIT_MANAGED_RESTART_TOPOLOGY_JSON",
)


def managed_restart_environment_present() -> bool:
    """Return whether any managed-restart v2 envelope field is present."""

    return any(str(os.getenv(key) or "").strip() for key in _MANAGED_RESTART_ENVELOPE_FIELDS)


def _positive_managed_env_int(name: str) -> int:
    raw = str(os.getenv(name) or "").strip()
    if not raw.isascii() or not raw.isdecimal() or raw.startswith("0"):
        raise RuntimeError(f"managed restart {name} must be a canonical positive integer")
    value = int(raw)
    if value <= 0:
        raise RuntimeError(f"managed restart {name} must be positive")
    return value


def _managed_launcher_env(primary: str, legacy: str) -> str:
    primary_value = str(os.getenv(primary) or "").strip()
    legacy_value = str(os.getenv(legacy) or "").strip()
    if primary_value and legacy_value and primary_value != legacy_value:
        raise RuntimeError(f"managed restart {primary}/{legacy} conflict")
    return primary_value or legacy_value


def worker_launch_identity(role: str) -> dict[str, object]:
    """Return the trusted launcher identity of this worker process.

    ``role`` is the role the caller claims.  The environment must agree with it
    exactly; a process cannot borrow another role's slot.
    """

    if role not in MANAGED_RESTART_WORKER_ROLES:
        raise RuntimeError(f"managed restart worker role {role} is unsupported")
    observed_role = _managed_launcher_env("KAIT_LAUNCHER_ROLE", "KAIT_LAUNCH_ROLE")
    role_index_name = (
        "KAIT_LAUNCHER_INDEX" if os.getenv("KAIT_LAUNCHER_INDEX") else "KAIT_LAUNCH_ROLE_INDEX"
    )
    role_count_name = (
        "KAIT_LAUNCHER_COUNT" if os.getenv("KAIT_LAUNCHER_COUNT") else "KAIT_LAUNCH_ROLE_COUNT"
    )
    role_index = _positive_managed_env_int(role_index_name)
    role_count = _positive_managed_env_int(role_count_name)
    if os.getenv("KAIT_LAUNCHER_INDEX") and os.getenv("KAIT_LAUNCH_ROLE_INDEX"):
        if (
            str(os.getenv("KAIT_LAUNCHER_INDEX")).strip()
            != str(os.getenv("KAIT_LAUNCH_ROLE_INDEX")).strip()
        ):
            raise RuntimeError("managed restart launcher index aliases conflict")
    if os.getenv("KAIT_LAUNCHER_COUNT") and os.getenv("KAIT_LAUNCH_ROLE_COUNT"):
        if (
            str(os.getenv("KAIT_LAUNCHER_COUNT")).strip()
            != str(os.getenv("KAIT_LAUNCH_ROLE_COUNT")).strip()
        ):
            raise RuntimeError("managed restart launcher count aliases conflict")
    worker_index = _positive_managed_env_int("KAIT_WORKER_INSTANCE_INDEX")
    worker_count = _positive_managed_env_int("KAIT_WORKER_PROCESS_COUNT")
    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip()
    if observed_role != role:
        raise RuntimeError(f"managed restart launcher role must be {role}")
    if role_index != worker_index or role_count != worker_count:
        raise RuntimeError("managed restart launcher/worker index or count mismatch")
    if role_index > role_count:
        raise RuntimeError("managed restart launcher index exceeds launcher count")
    if process_name != f"{role}_{role_index}":
        raise RuntimeError("managed restart process name does not match worker index")
    return {
        "process_name": process_name,
        "launcher_role": role,
        "launcher_index": role_index,
        "launcher_count": role_count,
        "worker_instance_index": worker_index,
        "worker_process_count": worker_count,
    }


async def fresh_schema_revision() -> str:
    """Read the single current alembic revision from the live database."""

    from kait_os_main.db_models.database import engine
    from kait_os_main.startup.db_bootstrap import _read_current_alembic_versions

    revisions = await _read_current_alembic_versions(engine)
    if len(revisions) != 1:
        raise RuntimeError("managed restart requires exactly one current schema revision")
    return revisions[0]


async def verify_worker_startup_admission(
    role: str,
    *,
    resolve_schema_revision: Callable[[], Awaitable[str]] | None = None,
) -> dict[str, Any] | None:
    """Freshly verify this worker's exact durable managed-restart admission.

    Returns ``None`` for an ordinary (non-managed) launch.  In managed mode this
    must run before any database-affecting startup action.
    """

    if not managed_restart_environment_present():
        return None
    try:
        from kait_os_main.services.execution import managed_restart_runtime_contract
    except Exception as exc:  # pragma: no cover - exact import failure varies by environment
        raise RuntimeError("managed restart runtime contract is unavailable") from exc

    parser = getattr(
        managed_restart_runtime_contract,
        "parse_managed_restart_runtime_environment",
        None,
    )
    verifier = getattr(
        managed_restart_runtime_contract,
        "verify_managed_restart_operation",
        None,
    )
    if not callable(parser) or not callable(verifier):
        raise RuntimeError("managed restart startup verification capability is unavailable")
    try:
        binding = parser(os.environ)
        if binding is None:
            raise RuntimeError("managed restart envelope is absent")
        identity = worker_launch_identity(role)
        verification = await verifier(binding)
        required_components = tuple(verification.get("required_components") or ())
        component = f"{role}:{identity['launcher_index']}"
        if component not in required_components:
            raise RuntimeError(f"managed restart {role} component is not required")
        topology = getattr(binding, "topology", None)
        if not isinstance(topology, dict):
            raise RuntimeError("managed restart topology is unavailable")
        if str(os.getenv("KAIT_LAUNCHER_RUN_ID") or "").strip() != str(
            binding.launcher_run_id
        ):
            raise RuntimeError("managed restart launcher run ID mismatch")
        if str(os.getenv("KAIT_LAUNCHER_GENERATION") or "").strip() != str(
            binding.successor_launcher_cohort_generation
        ):
            raise RuntimeError("managed restart successor launcher cohort generation mismatch")
        if topology.get("launcher_run_id") not in (None, binding.launcher_run_id):
            raise RuntimeError("managed restart launcher run conflicts with topology")
        resolver = resolve_schema_revision or fresh_schema_revision
        current_schema_revision = await resolver()
        if current_schema_revision != binding.expected_schema_revision:
            raise RuntimeError("managed restart current schema revision mismatch")
        return {
            "binding": binding,
            "identity": identity,
            "component": component,
            "verification": verification,
            "current_schema_revision": current_schema_revision,
        }
    except Exception as exc:
        raise RuntimeError("managed restart startup admission verification failed") from exc


async def record_worker_component_evidence(verified_admission: object | None) -> None:
    """Record the final authoritative readiness receipt for this worker."""

    if verified_admission is None:
        return
    try:
        from kait_os_main.services.execution import managed_restart_runtime_contract
        from kait_os_main.services.execution.process_identity import get_process_generation
    except Exception as exc:  # pragma: no cover - exact import failure varies by environment
        raise RuntimeError("managed restart readiness recorder is unavailable") from exc

    recorder = getattr(
        managed_restart_runtime_contract,
        "record_managed_restart_component",
        None,
    )
    if not callable(recorder):
        raise RuntimeError("managed restart component evidence recorder is unavailable")
    try:
        binding = verified_admission["binding"]
        identity = dict(verified_admission["identity"])
        detail = {
            **identity,
            "pid": os.getpid(),
            "expected_schema_revision": binding.expected_schema_revision,
            "current_schema_revision": verified_admission["current_schema_revision"],
            "launcher_run_id": binding.launcher_run_id,
            "launcher_cohort_generation": str(
                binding.successor_launcher_cohort_generation
            ),
            "actual_process_generation": get_process_generation(),
        }
        await recorder(
            binding,
            component=str(verified_admission["component"]),
            actual_process_generation=detail["actual_process_generation"],
            detail=detail,
        )
    except Exception as exc:
        raise RuntimeError("managed restart component evidence recording failed") from exc


__all__ = [
    "MANAGED_RESTART_WORKER_ROLES",
    "fresh_schema_revision",
    "managed_restart_environment_present",
    "record_worker_component_evidence",
    "verify_worker_startup_admission",
    "worker_launch_identity",
]
