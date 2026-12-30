"""Managed-restart v2 successor runtime admission and readiness contract.

This module is deliberately the only startup/CLI adapter over the durable
operation service.  It validates the launcher-provided environment as one
all-or-none authority binding and fails closed when the operation service has
not yet landed the required v2 binding/read capabilities.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

RUNTIME_BINDING_SCHEMA_VERSION = "kait.managed_restart.runtime.v2"

_ENV_FIELDS: tuple[tuple[str, str], ...] = (
    ("operation_id", "KAIT_MANAGED_RESTART_OPERATION_ID"),
    ("admission_generation", "KAIT_MANAGED_RESTART_ADMISSION_GENERATION"),
    ("dispatch_id", "KAIT_MANAGED_RESTART_DISPATCH_ID"),
    ("dispatch_binding_digest", "KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST"),
    ("challenge", "KAIT_MANAGED_RESTART_CHALLENGE"),
    (
        "predecessor_launcher_cohort_generation",
        "KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION",
    ),
    (
        "successor_launcher_cohort_generation",
        "KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION",
    ),
    ("requirement_digest", "KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST"),
    ("expected_schema_revision", "KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION"),
    ("launcher_run_id", "KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID"),
    ("topology", "KAIT_MANAGED_RESTART_TOPOLOGY_JSON"),
)
MANAGED_RESTART_RUNTIME_ENV_NAMES = tuple(name for _, name in _ENV_FIELDS)


class ManagedRestartRuntimeError(RuntimeError):
    """Stable fail-closed runtime contract error."""

    def __init__(self, code: str, detail: Mapping[str, Any] | None = None):
        self.code = str(code)
        self.detail = _bounded_mapping(detail or {})
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class ManagedRestartRuntimeBinding:
    operation_id: UUID
    admission_generation: int
    dispatch_id: UUID
    dispatch_binding_digest: str
    challenge: str
    predecessor_launcher_cohort_generation: UUID
    successor_launcher_cohort_generation: UUID
    requirement_digest: str
    expected_schema_revision: str
    launcher_run_id: str
    topology: dict[str, Any]

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        for field in (
            "operation_id",
            "dispatch_id",
            "predecessor_launcher_cohort_generation",
            "successor_launcher_cohort_generation",
        ):
            payload[field] = str(payload[field])
        payload["schema_version"] = RUNTIME_BINDING_SCHEMA_VERSION
        return payload


def _bounded_mapping(value: Mapping[str, Any], *, max_items: int = 32) -> dict[str, Any]:
    bounded: dict[str, Any] = {}
    for index, (key, item) in enumerate(value.items()):
        if index >= max_items:
            bounded["truncated"] = True
            break
        name = str(key)[:120]
        if isinstance(item, Mapping):
            bounded[name] = _bounded_mapping(item, max_items=16)
        elif isinstance(item, (list, tuple)):
            bounded[name] = [str(entry)[:300] for entry in item[:32]]
        elif item is None or isinstance(item, (bool, int, float)):
            bounded[name] = item
        else:
            bounded[name] = str(item)[:1000]
    return bounded


def _uuid(value: Any, *, field: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "uuid_required"}
        ) from exc


def _positive_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "positive_integer_required"}
        )
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "positive_integer_required"}
        ) from exc
    if parsed <= 0:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "positive_integer_required"}
        )
    return parsed


def _digest(value: Any, *, field: str) -> str:
    normalized = str(value or "").strip().lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "sha256_required"}
        )
    return normalized


def _text(value: Any, *, field: str, max_length: int = 200) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > max_length:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": field, "reason": "bounded_text_required"}
        )
    return normalized


def _topology(value: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        if not isinstance(parsed, Mapping) or not parsed:
            raise ValueError("topology must be a non-empty object")
        normalized = json.loads(
            json.dumps(dict(parsed), sort_keys=True, separators=(",", ":"), allow_nan=False)
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": "topology", "reason": "json_object_required"}
        ) from exc
    if len(json.dumps(normalized, separators=(",", ":"))) > 16_384:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_binding_invalid", {"field": "topology", "reason": "topology_too_large"}
        )
    return normalized


def _truthy_env(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def parse_managed_restart_runtime_environment(
    environ: Mapping[str, str] | None = None,
) -> ManagedRestartRuntimeBinding | None:
    """Parse the v2 launcher binding atomically; partial bindings are invalid."""

    source = os.environ if environ is None else environ
    present = {name: bool(str(source.get(name) or "").strip()) for name in MANAGED_RESTART_RUNTIME_ENV_NAMES}
    if not any(present.values()):
        return None
    if not all(present.values()):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_environment_partial",
            {
                "present": sorted(name for name, is_present in present.items() if is_present),
                "missing": sorted(name for name, is_present in present.items() if not is_present),
            },
        )
    if _truthy_env(source.get("KAIT_ALLOW_DEGRADED_STARTUP")):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_degraded_startup_forbidden"
        )

    values = {field: source[name] for field, name in _ENV_FIELDS}
    binding = ManagedRestartRuntimeBinding(
        operation_id=_uuid(values["operation_id"], field="operation_id"),
        admission_generation=_positive_int(
            values["admission_generation"], field="admission_generation"
        ),
        dispatch_id=_uuid(values["dispatch_id"], field="dispatch_id"),
        dispatch_binding_digest=_digest(
            values["dispatch_binding_digest"], field="dispatch_binding_digest"
        ),
        challenge=_text(values["challenge"], field="challenge", max_length=512),
        predecessor_launcher_cohort_generation=_uuid(
            values["predecessor_launcher_cohort_generation"],
            field="predecessor_launcher_cohort_generation",
        ),
        successor_launcher_cohort_generation=_uuid(
            values["successor_launcher_cohort_generation"],
            field="successor_launcher_cohort_generation",
        ),
        requirement_digest=_digest(values["requirement_digest"], field="requirement_digest"),
        expected_schema_revision=_text(
            values["expected_schema_revision"], field="expected_schema_revision", max_length=160
        ),
        launcher_run_id=_text(values["launcher_run_id"], field="launcher_run_id", max_length=160),
        topology=_topology(values["topology"]),
    )
    override_run_id = str(source.get("KAIT_START_RUN_ID_OVERRIDE") or "").strip()
    if override_run_id and override_run_id != binding.launcher_run_id:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_environment_conflict",
            {"field": "launcher_run_id", "conflict": "KAIT_START_RUN_ID_OVERRIDE"},
        )
    topology_run_id = str(binding.topology.get("launcher_run_id") or "").strip()
    if topology_run_id and topology_run_id != binding.launcher_run_id:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_environment_conflict",
            {"field": "topology.launcher_run_id"},
        )
    return binding


def managed_restart_runtime_enabled(environ: Mapping[str, str] | None = None) -> bool:
    return parse_managed_restart_runtime_environment(environ) is not None


async def _invoke_compatible(callable_obj: Callable[..., Any], **kwargs: Any) -> Any:
    signature = inspect.signature(callable_obj)
    accepts_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    compatible = kwargs if accepts_kwargs else {
        key: value for key, value in kwargs.items() if key in signature.parameters
    }
    value = callable_obj(**compatible)
    return await value if inspect.isawaitable(value) else value


def _service(service: Any | None) -> Any:
    if service is not None:
        return service
    from kait_os_main.services.execution.managed_restart_operation_service import (
        ManagedRestartOperationService,
    )

    return ManagedRestartOperationService()


def _capability(owner: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        candidate = getattr(owner, name, None)
        if callable(candidate):
            return candidate
    raise ManagedRestartRuntimeError(
        "managed_restart_runtime_service_capability_missing", {"candidates": list(names)}
    )


def _snapshot(value: Any) -> Any:
    return getattr(value, "operation", value)


def _binding_mapping(operation: Any) -> Mapping[str, Any]:
    binding = getattr(operation, "dispatch_binding", None)
    if not isinstance(binding, Mapping):
        raise ManagedRestartRuntimeError("managed_restart_runtime_dispatch_binding_missing")
    return binding


async def verify_ordinary_start_admission(
    *,
    service: Any | None = None,
) -> dict[str, Any]:
    """Admit an ordinary launcher only when durable restart authority is idle.

    This command intentionally has no managed-restart envelope.  Any active
    operation or uncertainty while reading the durable owner fails closed.
    """

    owner = _service(service)
    getter = _capability(owner, "get_active_operation")
    try:
        operation = _snapshot(await _invoke_compatible(getter))
    except ManagedRestartRuntimeError:
        raise
    except Exception as exc:
        code = str(getattr(exc, "code", "") or "").strip()
        detail = getattr(exc, "detail", None)
        raise ManagedRestartRuntimeError(
            code or "managed_restart_ordinary_start_admission_unverified",
            detail if isinstance(detail, Mapping) else {"error_type": type(exc).__name__},
        ) from exc
    if operation is not None:
        if str(getattr(operation, "status", "") or "") == "verification_required":
            # Startup settlement normally runs inside the backend, but ordinary
            # admission runs before that backend can start. Reuse the same
            # proof-constrained recovery for this exact durable operation.
            from kait_os_main.tools.handlers.admin.ops import (
                _recover_pre_dispatch_aborted_restarts_on_startup,
            )

            operation_id = str(getattr(operation, "operation_id", "") or "")
            if operation_id:
                settlement = await _recover_pre_dispatch_aborted_restarts_on_startup(
                    expected_operation_id=operation_id
                )
                if settlement.get("recovered"):
                    operation = _snapshot(await _invoke_compatible(getter))
                    if operation is None:
                        return {
                            "ok": True,
                            "action": "ordinary-start-admission",
                            "admitted": True,
                            "active_operation": None,
                            "recovered_operation": {"operation_id": operation_id},
                        }
        recovered = await _reconcile_stopped_post_launcher_cohort(owner, operation)
        if recovered is None:
            recovered = await _reconcile_post_launcher_unverified(owner, operation)
        if recovered is not None:
            return {
                "ok": True,
                "action": "ordinary-start-admission",
                "admitted": True,
                "active_operation": None,
                "recovered_operation": recovered,
            }
        raise ManagedRestartRuntimeError(
            "managed_restart_ordinary_start_active_operation",
            {
                "operation_id": str(getattr(operation, "operation_id", "") or ""),
                "admission_generation": getattr(
                    operation,
                    "admission_generation",
                    None,
                ),
                "status": str(getattr(operation, "status", "") or ""),
            },
        )
    return {
        "ok": True,
        "action": "ordinary-start-admission",
        "admitted": True,
        "active_operation": None,
    }


_POST_LAUNCHER_COMPLETION_UNVERIFIED_REASON = "managed_restart_post_launcher_completion_unverified"
_RESUME_ENVELOPE_ACTION = "resume-envelope"


def _is_post_launcher_unverified(operation: Any) -> bool:
    detail = getattr(operation, "status_detail", None)
    return (
        str(getattr(operation, "status", "") or "") == "verification_required"
        and isinstance(detail, Mapping)
        and detail.get("reason") == _POST_LAUNCHER_COMPLETION_UNVERIFIED_REASON
        and detail.get("launcher_invoked") is True
    )


async def _reconcile_stopped_post_launcher_cohort(
    owner: Any,
    operation: Any,
) -> dict[str, Any] | None:
    """Clear only a failed local Windows cohort whose recorded processes are gone."""
    if not _is_post_launcher_unverified(operation):
        return None
    if os.name != "nt":
        return None
    try:
        from psutil import AccessDenied, NoSuchProcess, Process

        from kait_os_main.db_models.database import engine

        if str(engine.url.host or "").strip("[]").lower() not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            return None
    except Exception as exc:
        raise ManagedRestartRuntimeError(
            "managed_restart_stopped_cohort_host_identity_unverified",
            {"error_type": type(exc).__name__},
        ) from exc

    detail = getattr(operation, "status_detail", None)
    diagnostics = detail.get("diagnostics") if isinstance(detail, Mapping) else None
    completion_projection = (
        diagnostics.get("completion_projection")
        if isinstance(diagnostics, Mapping)
        else None
    )
    if (
        not isinstance(diagnostics, Mapping)
        or diagnostics.get("launcher_exit_code") != 0
        or not isinstance(completion_projection, Mapping)
        or completion_projection.get("status") != "awaiting_successor"
    ):
        return None
    binding = _binding_mapping(operation)
    launch_requirements = binding.get("launch_requirements")
    required = (
        launch_requirements.get("required_components")
        if isinstance(launch_requirements, Mapping)
        else None
    )
    if not isinstance(required, list) or "launcher" not in required:
        return None
    list_evidence = _capability(owner, "list_successor_component_evidence")
    components = tuple(
        str(value)
        for value in await _invoke_compatible(
            list_evidence, operation_id=getattr(operation, "operation_id", None)
        )
    )
    expected = set(required) - {"launcher"}
    if set(components) != expected:
        return None

    getter = _capability(owner, "get_successor_component_evidence")
    component_pids: dict[str, int] = {}
    for component in components:
        receipt = await _invoke_compatible(
            getter,
            operation_id=getattr(operation, "operation_id", None),
            admission_generation=getattr(operation, "admission_generation", None),
            component=component,
            dispatch_id=getattr(operation, "dispatch_id", None),
        )
        payload = getattr(receipt, "evidence_payload", None)
        component_detail = payload.get("detail") if isinstance(payload, Mapping) else None
        pid = component_detail.get("pid") if isinstance(component_detail, Mapping) else None
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise ManagedRestartRuntimeError(
                "managed_restart_stopped_cohort_process_identity_invalid",
                {"component": component},
            )
        try:
            if Process(pid).is_running():
                raise ManagedRestartRuntimeError(
                    "managed_restart_stopped_cohort_process_still_alive",
                    {"component": component, "pid": pid},
                )
        except NoSuchProcess:
            component_pids[component] = pid
            continue
        except AccessDenied:
            raise ManagedRestartRuntimeError(
                "managed_restart_stopped_cohort_process_state_unverified",
                {"component": component, "pid": pid},
            )
        component_pids[component] = pid

    operation_id = getattr(operation, "operation_id", None)
    proof = {
        "schema_version": 1,
        "kind": "managed_restart_post_launcher_stopped_cohort_proof",
        "operation_id": str(operation_id),
        "request_id": str(getattr(operation, "request_id", "") or ""),
        "admission_generation": getattr(operation, "admission_generation", None),
        "request_fingerprint": str(getattr(operation, "request_fingerprint", "") or ""),
        "dispatch_id": str(getattr(operation, "dispatch_id", "") or ""),
        "dispatch_binding_digest": str(
            getattr(operation, "dispatch_binding_digest", "") or ""
        ),
        "launcher_run_id": str(binding.get("launcher_run_id") or ""),
        "successor_process_generation": str(
            binding.get("successor_process_generation") or ""
        ),
        "launcher_invoked": True,
        "observed_component_pids": component_pids,
    }
    terminalizer = _capability(owner, "fail_post_launcher_stopped_successor_cohort")
    failed = _snapshot(
        await _invoke_compatible(
            terminalizer,
            operation_id=operation_id,
            admission_generation=getattr(operation, "admission_generation", None),
            request_fingerprint=getattr(operation, "request_fingerprint", None),
            proof=proof,
        )
    )
    if str(getattr(failed, "status", "") or "") != "failed":
        raise ManagedRestartRuntimeError(
            "managed_restart_stopped_cohort_terminalization_unverified"
        )
    return {"operation_id": str(operation_id), "status": "failed"}


_PRE_SUCCESSOR_FAILURE_PROOF_KIND = "managed_restart_post_launcher_pre_successor_failure_proof"


async def _reconcile_post_launcher_unverified(
    owner: Any,
    operation: Any,
) -> dict[str, Any] | None:
    """Settle a post-launcher ``verification_required`` fence from durable evidence.

    A launcher that dies after the native boundary leaves ``verification_required``
    with some or all of the required component evidence.  That state had no
    automatic exit: the stopped-cohort proof needs one durable receipt per
    required component, ``-ResumeManagedRestart`` refuses once any evidence
    exists, and the fence blocks ordinary start, so one failed restart locked
    the host until a human intervened (2026-12-18, operation e5710e45,
    generation 175).  Two outcomes are settled here from the durable receipts
    alone: a complete cohort completes, anything less fails with the exact
    observed component PIDs bound into the proof.
    """

    if not _is_post_launcher_unverified(operation):
        return None
    operation_id = getattr(operation, "operation_id", None)
    binding = _binding_mapping(operation)
    launch_requirements = binding.get("launch_requirements")
    required = (
        launch_requirements.get("required_components")
        if isinstance(launch_requirements, Mapping)
        else None
    )
    if not isinstance(required, list) or not required:
        return None
    list_evidence = _capability(owner, "list_successor_component_evidence")
    components = tuple(
        str(value)
        for value in await _invoke_compatible(list_evidence, operation_id=operation_id)
    )
    if set(components) == set(required):
        completer = _capability(owner, "complete_from_successor_components")
        completed = _snapshot(
            await _invoke_compatible(
                completer,
                operation_id=operation_id,
                admission_generation=getattr(operation, "admission_generation", None),
                request_fingerprint=getattr(operation, "request_fingerprint", None),
            )
        )
        if str(getattr(completed, "status", "") or "") != "completed":
            raise ManagedRestartRuntimeError(
                "managed_restart_post_launcher_completion_unverified"
            )
        return {"operation_id": str(operation_id), "status": "completed"}
    getter = _capability(owner, "get_successor_component_evidence")
    component_pids: dict[str, int] = {}
    for component in components:
        receipt = await _invoke_compatible(
            getter,
            operation_id=operation_id,
            admission_generation=getattr(operation, "admission_generation", None),
            component=component,
            dispatch_id=getattr(operation, "dispatch_id", None),
        )
        payload = getattr(receipt, "evidence_payload", None)
        component_detail = payload.get("detail") if isinstance(payload, Mapping) else None
        pid = component_detail.get("pid") if isinstance(component_detail, Mapping) else None
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise ManagedRestartRuntimeError(
                "managed_restart_pre_successor_failure_process_identity_invalid",
                {"component": component},
            )
        component_pids[component] = pid
    proof = {
        "schema_version": 1,
        "kind": _PRE_SUCCESSOR_FAILURE_PROOF_KIND,
        "operation_id": str(operation_id),
        "request_id": str(getattr(operation, "request_id", "") or ""),
        "admission_generation": getattr(operation, "admission_generation", None),
        "request_fingerprint": str(getattr(operation, "request_fingerprint", "") or ""),
        "dispatch_id": str(getattr(operation, "dispatch_id", "") or ""),
        "dispatch_binding_digest": str(
            getattr(operation, "dispatch_binding_digest", "") or ""
        ),
        "launcher_run_id": str(binding.get("launcher_run_id") or ""),
        "successor_process_generation": str(
            binding.get("successor_process_generation") or ""
        ),
        "launcher_invoked": True,
        "observed_component_pids": component_pids,
    }
    terminalizer = _capability(owner, "fail_post_launcher_pre_successor_failure")
    failed = _snapshot(
        await _invoke_compatible(
            terminalizer,
            operation_id=operation_id,
            admission_generation=getattr(operation, "admission_generation", None),
            request_fingerprint=getattr(operation, "request_fingerprint", None),
            proof=proof,
        )
    )
    if str(getattr(failed, "status", "") or "") != "failed":
        raise ManagedRestartRuntimeError(
            "managed_restart_pre_successor_failure_terminalization_unverified"
        )
    return {"operation_id": str(operation_id), "status": "failed"}


async def settle_managed_restart_post_launcher_unverified(
    *,
    operation_id: str | None = None,
    service: Any | None = None,
) -> dict[str, Any]:
    """Settle a post-launcher fence immediately after a failed restart.

    Ordinary start already settles this state before admitting a launcher, but
    the old backend stays alive after a failed handoff and every new execution
    is refused while the operation still holds the active slot.  The supervisor
    calls this bounded command right after recording the uncertainty so the
    fence is released from durable evidence without waiting for the next start.
    """

    owner = _service(service)
    getter = _capability(owner, "get_active_operation")
    operation = _snapshot(await _invoke_compatible(getter))
    if operation is None:
        return {
            "ok": True,
            "action": "settle-post-launcher-unverified",
            "settled": False,
            "reason": "no_active_operation",
        }
    active_operation_id = str(getattr(operation, "operation_id", "") or "")
    if operation_id is not None and str(operation_id) != active_operation_id:
        return {
            "ok": True,
            "action": "settle-post-launcher-unverified",
            "settled": False,
            "reason": "operation_mismatch",
            "operation_id": active_operation_id,
        }
    status = str(getattr(operation, "status", "") or "")
    settled = await _reconcile_stopped_post_launcher_cohort(owner, operation)
    if settled is None:
        settled = await _reconcile_post_launcher_unverified(owner, operation)
    if settled is None:
        return {
            "ok": True,
            "action": "settle-post-launcher-unverified",
            "settled": False,
            "reason": "not_settleable",
            "operation_id": active_operation_id,
            "status": status,
        }
    return {
        "ok": True,
        "action": "settle-post-launcher-unverified",
        "settled": True,
        "operation_id": active_operation_id,
        "status": settled["status"],
    }


async def describe_managed_restart_resume_envelope(
    *,
    service: Any | None = None,
) -> dict[str, Any]:
    """Project the exact successor envelope of the one resumable active operation.

    Ordinary launch is refused while any operation is active.  The only
    contract-preserving way out of a successor cohort that was dispatched but
    never completed is to launch the *same* successor envelope again so the
    required components can record evidence and terminalize the operation as
    ``completed``.  This command reads that envelope from the durable owner so
    an operator never has to reconstruct it from filesystem projections.

    It fails closed unless the active operation is ``awaiting_successor`` or
    the identity-bound post-launcher ``verification_required`` diagnostic, and
    no component has recorded successor evidence yet.  A partially recorded
    successor cohort would conflict with fresh process evidence and needs a new
    dispatch instead of a resume.
    """

    owner = _service(service)
    getter = _capability(owner, "get_active_operation")
    try:
        operation = _snapshot(await _invoke_compatible(getter))
    except ManagedRestartRuntimeError:
        raise
    except Exception as exc:
        code = str(getattr(exc, "code", "") or "").strip()
        detail = getattr(exc, "detail", None)
        raise ManagedRestartRuntimeError(
            code or "managed_restart_resume_admission_unverified",
            detail if isinstance(detail, Mapping) else {"error_type": type(exc).__name__},
        ) from exc
    if operation is None:
        raise ManagedRestartRuntimeError("managed_restart_resume_no_active_operation")
    status = str(getattr(operation, "status", "") or "")
    operation_detail = {
        "operation_id": str(getattr(operation, "operation_id", "") or ""),
        "admission_generation": getattr(operation, "admission_generation", None),
        "status": status,
    }
    if status != "awaiting_successor" and not _is_post_launcher_unverified(operation):
        raise ManagedRestartRuntimeError(
            "managed_restart_resume_status_not_resumable", operation_detail
        )
    binding = _binding_mapping(operation)
    lister = _capability(owner, "list_successor_component_evidence")
    recorded = await _invoke_compatible(
        lister, operation_id=getattr(operation, "operation_id", None)
    )
    recorded_components = [str(component) for component in (recorded or ())]
    if recorded_components:
        raise ManagedRestartRuntimeError(
            "managed_restart_resume_successor_evidence_present",
            {**operation_detail, "components": recorded_components[:32]},
        )
    launch_requirements = binding.get("launch_requirements")
    if not isinstance(launch_requirements, Mapping) or not launch_requirements:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_required_components_invalid"
        )
    environment = {
        "KAIT_MANAGED_RESTART_OPERATION_ID": operation_detail["operation_id"],
        "KAIT_MANAGED_RESTART_ADMISSION_GENERATION": str(
            operation_detail["admission_generation"] or ""
        ),
        "KAIT_MANAGED_RESTART_DISPATCH_ID": str(getattr(operation, "dispatch_id", "") or ""),
        "KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST": str(
            getattr(operation, "dispatch_binding_digest", "") or ""
        ),
        "KAIT_MANAGED_RESTART_CHALLENGE": str(binding.get("challenge") or ""),
        "KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION": str(
            binding.get("predecessor_process_generation") or ""
        ),
        "KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION": str(
            binding.get("successor_process_generation") or ""
        ),
        "KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST": str(binding.get("requirement_digest") or ""),
        "KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION": str(
            binding.get("expected_schema_revision") or ""
        ),
        "KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID": str(binding.get("launcher_run_id") or ""),
        "KAIT_MANAGED_RESTART_TOPOLOGY_JSON": json.dumps(
            dict(launch_requirements), sort_keys=True, separators=(",", ":")
        ),
    }
    resumed = parse_managed_restart_runtime_environment(environment)
    if resumed is None:
        raise ManagedRestartRuntimeError("managed_restart_resume_envelope_incomplete")
    # The projected envelope must bind to the durable row exactly like a
    # supervisor-issued one; otherwise the launcher would fail later anyway.
    _assert_exact_operation_binding(operation, resumed)
    return {
        "ok": True,
        "action": _RESUME_ENVELOPE_ACTION,
        "resumable": True,
        "status": status,
        "status_detail": _bounded_mapping(
            getattr(operation, "status_detail", None)
            if isinstance(getattr(operation, "status_detail", None), Mapping)
            else {}
        ),
        "envelope": resumed.to_payload(),
    }


async def fail_managed_restart_before_launcher_invocation(
    binding: ManagedRestartRuntimeBinding,
    *,
    service: Any | None = None,
) -> dict[str, Any]:
    """Terminalize the exact operation when the native launcher was never invoked."""

    owner = _service(service)
    operation = _snapshot(
        await _invoke_compatible(
            _capability(owner, "get_operation", "load_operation"),
            operation_id=binding.operation_id,
        )
    )
    _assert_exact_operation_binding(operation, binding)
    fingerprint = str(getattr(operation, "request_fingerprint", "") or "")
    if len(fingerprint) != 64:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_request_fingerprint_missing"
        )
    proof = {
        "schema_version": 1,
        "kind": "managed_restart_awaiting_successor_launch_abort_proof",
        "operation_id": str(binding.operation_id),
        "request_id": str(getattr(operation, "request_id", "") or ""),
        "admission_generation": binding.admission_generation,
        "request_fingerprint": fingerprint,
        "dispatch_id": str(binding.dispatch_id),
        "dispatch_binding_digest": binding.dispatch_binding_digest,
        "launcher_run_id": binding.launcher_run_id,
        "successor_process_generation": str(
            binding.successor_launcher_cohort_generation
        ),
        "launcher_invoked": False,
        "successor_component_evidence_count": 0,
    }
    terminalizer = _capability(
        owner,
        "fail_awaiting_successor_without_launcher_invocation",
    )
    failed = _snapshot(
        await _invoke_compatible(
            terminalizer,
            operation_id=binding.operation_id,
            admission_generation=binding.admission_generation,
            request_fingerprint=fingerprint,
            proof=proof,
        )
    )
    if str(getattr(failed, "status", "") or "") != "failed":
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_launch_abort_unverified"
        )
    return {
        "ok": True,
        "action": "fail-before-launcher-invocation",
        "operation_id": str(binding.operation_id),
        "admission_generation": binding.admission_generation,
        "dispatch_id": str(binding.dispatch_id),
        "status": "failed",
        "launcher_invoked": False,
        "proof": proof,
    }


async def mark_managed_restart_verification_required_after_launcher_invocation(
    binding: ManagedRestartRuntimeBinding,
    *,
    diagnostics: Mapping[str, Any],
    service: Any | None = None,
) -> dict[str, Any]:
    """Preserve the fence while durably exposing post-launch uncertainty."""

    owner = _service(service)
    operation = _snapshot(
        await _invoke_compatible(
            _capability(owner, "get_operation", "load_operation"),
            operation_id=binding.operation_id,
        )
    )
    _assert_exact_operation_binding(operation, binding)
    fingerprint = str(getattr(operation, "request_fingerprint", "") or "")
    if len(fingerprint) != 64:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_request_fingerprint_missing"
        )
    bounded_diagnostics = _bounded_mapping(diagnostics)
    marker = _capability(
        owner,
        "mark_awaiting_successor_verification_required_after_launcher_invocation",
    )
    marked = _snapshot(
        await _invoke_compatible(
            marker,
            operation_id=binding.operation_id,
            admission_generation=binding.admission_generation,
            request_fingerprint=fingerprint,
            dispatch_id=binding.dispatch_id,
            dispatch_binding_digest=binding.dispatch_binding_digest,
            launcher_run_id=binding.launcher_run_id,
            successor_process_generation=binding.successor_launcher_cohort_generation,
            diagnostics=bounded_diagnostics,
        )
    )
    status = str(getattr(marked, "status", "") or "")
    if status not in {"verification_required", "completed"}:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_post_launcher_verification_unobserved",
            {"status": status},
        )
    durable_complete = status == "completed"
    return {
        "ok": True,
        "action": "mark-post-launcher-unverified",
        "operation_id": str(binding.operation_id),
        "admission_generation": binding.admission_generation,
        "dispatch_id": str(binding.dispatch_id),
        "status": status,
        "launcher_invoked": True,
        "durable_complete": durable_complete,
        "recovery_required": not durable_complete,
        "status_detail": _bounded_mapping(
            getattr(marked, "status_detail", None)
            if isinstance(getattr(marked, "status_detail", None), Mapping)
            else {}
        ),
    }


def _assert_exact_operation_binding(
    operation: Any, binding: ManagedRestartRuntimeBinding
) -> Mapping[str, Any]:
    expected_operation = {
        "operation_id": str(binding.operation_id),
        "admission_generation": binding.admission_generation,
        "dispatch_id": str(binding.dispatch_id),
        "dispatch_binding_digest": binding.dispatch_binding_digest,
    }
    observed_operation = {
        "operation_id": str(getattr(operation, "operation_id", "") or ""),
        "admission_generation": getattr(operation, "admission_generation", None),
        "dispatch_id": str(getattr(operation, "dispatch_id", "") or ""),
        "dispatch_binding_digest": str(
            getattr(operation, "dispatch_binding_digest", "") or ""
        ),
    }
    for field, expected in expected_operation.items():
        if observed_operation[field] != expected:
            raise ManagedRestartRuntimeError(
                "managed_restart_runtime_operation_mismatch", {"field": field}
            )
    if str(getattr(operation, "status", "") or "") not in {
        "awaiting_successor",
        "verification_required",
        "completed",
    }:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_operation_status_rejected",
            {"status": str(getattr(operation, "status", "") or "")},
        )

    dispatch_binding = _binding_mapping(operation)
    # The durable operation service owns the canonical dispatch vocabulary.
    # Runtime/launcher naming deliberately describes these UUIDs as cohort
    # generations, but the persisted v2 binding keeps the original
    # ``*_process_generation`` field names.  Translate at this one adapter
    # boundary instead of requiring a second competing JSON owner.
    expected_binding = {
        "operation_id": str(binding.operation_id),
        "admission_generation": binding.admission_generation,
        "dispatch_id": str(binding.dispatch_id),
        "challenge": binding.challenge,
        "predecessor_process_generation": str(
            binding.predecessor_launcher_cohort_generation
        ),
        "successor_process_generation": str(
            binding.successor_launcher_cohort_generation
        ),
        "requirement_digest": binding.requirement_digest,
        "expected_schema_revision": binding.expected_schema_revision,
        "launcher_run_id": binding.launcher_run_id,
        "launch_requirements": binding.topology,
    }
    for field, expected in expected_binding.items():
        if dispatch_binding.get(field) != expected:
            raise ManagedRestartRuntimeError(
                "managed_restart_runtime_dispatch_binding_mismatch", {"field": field}
            )
    return dispatch_binding


async def verify_managed_restart_operation(
    binding: ManagedRestartRuntimeBinding,
    *,
    service: Any | None = None,
) -> dict[str, Any]:
    owner = _service(service)
    getter = _capability(owner, "get_operation", "load_operation")
    operation = _snapshot(
        await _invoke_compatible(getter, operation_id=binding.operation_id)
    )
    dispatch_binding = _assert_exact_operation_binding(operation, binding)
    launch_requirements = dispatch_binding.get("launch_requirements")
    required = (
        launch_requirements.get("required_components")
        if isinstance(launch_requirements, Mapping)
        else None
    )
    if not isinstance(required, list) or not required or any(
        not isinstance(component, str) or not component.strip() for component in required
    ):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_required_components_invalid"
        )
    status = str(getattr(operation, "status", "") or "")
    successor_evidence = getattr(operation, "successor_evidence", None)
    successor_evidence_digest = str(
        getattr(operation, "successor_evidence_digest", "") or ""
    )
    aggregate_ready = (
        status == "completed"
        and isinstance(successor_evidence, Mapping)
        and successor_evidence.get("ready") is True
        and len(successor_evidence_digest) == 64
    )
    return {
        "ok": True,
        "action": "verify-operation",
        "operation_id": str(binding.operation_id),
        "caller_execution_id": (
            str(getattr(operation, "caller_execution_id", "") or "") or None
        ),
        "admission_generation": binding.admission_generation,
        "dispatch_id": str(binding.dispatch_id),
        "dispatch_binding_digest": binding.dispatch_binding_digest,
        "challenge": binding.challenge,
        "predecessor_launcher_cohort_generation": str(
            binding.predecessor_launcher_cohort_generation
        ),
        "successor_launcher_cohort_generation": str(
            binding.successor_launcher_cohort_generation
        ),
        "requirement_digest": binding.requirement_digest,
        "expected_schema_revision": binding.expected_schema_revision,
        "launcher_run_id": binding.launcher_run_id,
        "topology": binding.topology,
        "status": status,
        "required_components": list(required),
        "aggregate_ready": aggregate_ready,
        "durable_complete": aggregate_ready,
        "successor_evidence_digest": successor_evidence_digest or None,
        "recovery_required": status == "verification_required",
        "status_detail": _bounded_mapping(
            getattr(operation, "status_detail", None)
            if isinstance(getattr(operation, "status_detail", None), Mapping)
            else {}
        ),
    }


async def verify_managed_restart_component(
    binding: ManagedRestartRuntimeBinding,
    *,
    component: str,
    service: Any | None = None,
) -> dict[str, Any]:
    normalized_component = _text(component, field="component", max_length=120)
    owner = _service(service)
    await verify_managed_restart_operation(binding, service=owner)
    getter = _capability(
        owner,
        "get_successor_component_evidence",
        "load_successor_component_evidence",
        "verify_successor_component_evidence",
    )
    receipt = await _invoke_compatible(
        getter,
        operation_id=binding.operation_id,
        admission_generation=binding.admission_generation,
        component=normalized_component,
        dispatch_id=binding.dispatch_id,
    )
    if receipt is None:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_component_evidence_missing",
            {"component": normalized_component},
        )
    generation = str(getattr(receipt, "successor_process_generation", "") or "")
    if generation != str(binding.successor_launcher_cohort_generation):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_component_generation_mismatch",
            {"component": normalized_component},
        )
    if getattr(receipt, "ready", None) is not True:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_component_not_ready", {"component": normalized_component}
        )
    return {
        "ok": True,
        "action": "verify-component",
        "operation_id": str(binding.operation_id),
        "component": normalized_component,
        "evidence_id": str(getattr(receipt, "evidence_id", "") or ""),
        "evidence_digest": str(getattr(receipt, "evidence_digest", "") or ""),
    }


def _component_role(
    component: str,
    *,
    launch_requirements: Mapping[str, Any],
) -> tuple[str, int, int]:
    if component in {"backend", "launcher"}:
        return component, 1, 1
    for role in ("graph_worker", "memory_worker"):
        prefix = f"{role}:"
        if not component.startswith(prefix):
            continue
        suffix = component[len(prefix) :]
        owner = launch_requirements.get(role)
        if not suffix.isdigit() or not isinstance(owner, Mapping):
            break
        index = int(suffix)
        count = owner.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or index <= 0 or index > count:
            break
        return role, index, count
    raise ManagedRestartRuntimeError(
        "managed_restart_runtime_component_topology_mismatch",
        {"component": component},
    )


async def _resolve_current_schema_revision(detail: Mapping[str, Any]) -> str:
    direct = str(detail.get("current_schema_revision") or "").strip()
    if direct:
        return direct
    bootstrap = detail.get("database_bootstrap")
    if isinstance(bootstrap, Mapping):
        revisions = bootstrap.get("current_revisions")
        if isinstance(revisions, list) and len(revisions) == 1:
            revision = str(revisions[0] or "").strip()
            if revision:
                return revision
        expected = str(bootstrap.get("expected_revision") or "").strip()
        if expected:
            return expected
    try:
        from kait_os_main.db_models.database import engine
        from kait_os_main.startup.db_bootstrap import _read_current_alembic_versions

        revisions = await _read_current_alembic_versions(engine)
    except Exception as exc:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_schema_evidence_unavailable"
        ) from exc
    if len(revisions) != 1:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_schema_evidence_ambiguous",
            {"revisions": list(revisions)},
        )
    return str(revisions[0])


async def record_managed_restart_component(
    binding: ManagedRestartRuntimeBinding,
    *,
    component: str,
    detail: Mapping[str, Any] | None = None,
    actual_process_generation: str | UUID | None = None,
    pid: int | None = None,
    service: Any | None = None,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    normalized_component = _text(component, field="component", max_length=120)
    if normalized_component == "launcher":
        missing_identity = []
        if actual_process_generation is None:
            missing_identity.append("actual_process_generation")
        if pid is None:
            missing_identity.append("pid")
        if missing_identity:
            raise ManagedRestartRuntimeError(
                "managed_restart_runtime_launcher_identity_required",
                {"missing": missing_identity},
            )
    owner = _service(service)
    await verify_managed_restart_operation(binding, service=owner)
    operation = _snapshot(
        await _invoke_compatible(
            _capability(owner, "get_operation", "load_operation"),
            operation_id=binding.operation_id,
        )
    )
    fingerprint = str(getattr(operation, "request_fingerprint", "") or "")
    if len(fingerprint) != 64:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_request_fingerprint_missing"
        )
    if actual_process_generation is None:
        from kait_os_main.services.execution.process_identity import get_process_generation

        actual_process_generation = get_process_generation()
    actual_generation = _uuid(
        actual_process_generation, field="actual_process_generation"
    )
    supplied_detail = dict(detail or {})
    role, role_index, role_count = _component_role(
        normalized_component,
        launch_requirements=binding.topology,
    )
    current_schema_revision = await _resolve_current_schema_revision(supplied_detail)
    if current_schema_revision != binding.expected_schema_revision:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_schema_revision_mismatch",
            {
                "expected": binding.expected_schema_revision,
                "observed": current_schema_revision,
            },
        )
    if pid is None:
        pid = supplied_detail.get("pid", os.getpid())
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_component_pid_invalid"
        )
    evidence_detail = {
        "protocol_version": "kait.managed_restart.successor_component.v2",
        "launcher_run_id": binding.launcher_run_id,
        "launcher_generation": str(binding.successor_launcher_cohort_generation),
        "challenge": binding.challenge,
        "requirement_digest": binding.requirement_digest,
        "expected_schema_revision": binding.expected_schema_revision,
        "current_schema_revision": current_schema_revision,
        "role": role,
        "role_index": role_index,
        "role_count": role_count,
        "pid": pid,
        "actual_process_generation": str(actual_generation),
    }
    recorder = _capability(owner, "record_successor_component_evidence")
    receipt = await _invoke_compatible(
        recorder,
        operation_id=binding.operation_id,
        admission_generation=binding.admission_generation,
        request_fingerprint=fingerprint,
        component=normalized_component,
        dispatch_id=binding.dispatch_id,
        successor_process_generation=binding.successor_launcher_cohort_generation,
        observed_at=observed_at or datetime.now(UTC),
        detail=evidence_detail,
    )
    if str(getattr(receipt, "successor_process_generation", "") or "") != str(
        binding.successor_launcher_cohort_generation
    ):
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_component_write_unverified",
            {"component": normalized_component},
        )
    return {
        "ok": True,
        "action": "record-component",
        "operation_id": str(binding.operation_id),
        "component": normalized_component,
        "evidence_id": str(getattr(receipt, "evidence_id", "") or ""),
        "evidence_digest": str(getattr(receipt, "evidence_digest", "") or ""),
        "launcher_cohort_generation": str(binding.successor_launcher_cohort_generation),
        "actual_process_generation": str(actual_generation),
    }


async def complete_managed_restart_operation(
    binding: ManagedRestartRuntimeBinding,
    *,
    service: Any | None = None,
) -> dict[str, Any]:
    owner = _service(service)
    await verify_managed_restart_operation(binding, service=owner)
    operation = _snapshot(
        await _invoke_compatible(
            _capability(owner, "get_operation", "load_operation"),
            operation_id=binding.operation_id,
        )
    )
    fingerprint = str(getattr(operation, "request_fingerprint", "") or "")
    completed = _snapshot(
        await _invoke_compatible(
            _capability(owner, "complete_from_successor_components"),
            operation_id=binding.operation_id,
            admission_generation=binding.admission_generation,
            request_fingerprint=fingerprint,
        )
    )
    if str(getattr(completed, "status", "") or "") != "completed":
        raise ManagedRestartRuntimeError(
            "managed_restart_runtime_completion_unverified"
        )
    return {
        "ok": True,
        "action": "complete",
        "operation_id": str(binding.operation_id),
        "admission_generation": binding.admission_generation,
        "status": "completed",
        "successor_evidence_digest": str(
            getattr(completed, "successor_evidence_digest", "") or ""
        ),
    }


__all__ = [
    "MANAGED_RESTART_RUNTIME_ENV_NAMES",
    "RUNTIME_BINDING_SCHEMA_VERSION",
    "ManagedRestartRuntimeBinding",
    "ManagedRestartRuntimeError",
    "complete_managed_restart_operation",
    "describe_managed_restart_resume_envelope",
    "fail_managed_restart_before_launcher_invocation",
    "managed_restart_runtime_enabled",
    "parse_managed_restart_runtime_environment",
    "record_managed_restart_component",
    "verify_ordinary_start_admission",
    "verify_managed_restart_component",
    "verify_managed_restart_operation",
]
