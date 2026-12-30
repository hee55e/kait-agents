"""
Graph Worker - arq 기반 비동기 그래프 실행 워커

이 워커는 API 서버와 별도 프로세스로 실행되며,
Redis 작업 큐에서 그래프 실행 요청을 받아 처리합니다.

Architecture:
    ┌─────────────┐     enqueue      ┌─────────────┐     execute     ┌─────────────┐
    │  API Server │ ─────────────────▶│ Redis Queue │ ──────────────▶│   Worker    │
    │  (FastAPI)  │                   │   (arq)     │                 │ (this file) │
    └─────────────┘                   └─────────────┘                 └─────────────┘
                                                                             │
                                                                             ▼
                                                                    ┌─────────────────┐
                                                                    │ GraphExecutor   │
                                                                    │ EventChannel    │
                                                                    │ DB Session      │
                                                                    └─────────────────┘

Docker Compose Usage:
    services:
      worker:
        command: python -m workers.arq_worker_entrypoint workers.graph_worker.WorkerSettings
        depends_on:
          - redis
          - postgres

Local Development:
    python -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.graph_worker.WorkerSettings
"""

import asyncio
import logging
import os
import sys
import time
from uuid import uuid4

from kait_os_main.config.bootstrap import load_env, resolve_env_path
from kait_os_main.core.common.env_flags import is_truthy_env_var

# ⚠️ CRITICAL: Initialize environment variables BEFORE any kait_os_main imports
# This ensures that Config and other modules pick up the correct values (e.g. DB_PASSWORD)
env_path = resolve_env_path()
env_loaded = load_env()
if env_path:
    # Can't use configured logger yet, print to stderr
    status = "Loaded" if env_loaded else "Using already loaded"
    print(f"[Worker] {status} .env from {env_path}", file=sys.stderr)
else:
    print("[Worker] .env file not found!", file=sys.stderr)

from arq import cron
from arq.connections import RedisSettings

# ⚠️ CRITICAL: 로깅 설정을 가장 먼저 import해야 함
# arq 워커는 별도 프로세스이므로 app.py의 설정이 적용되지 않음
from kait_os_main.logging_config import configure_logging

configure_logging()

from kait_os_main.core.config import Config
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock
from kait_os_main.services.execution.liveness_policy import (
    PENDING_TIMEOUT_MINUTES,
    RUNNING_STALE_TIMEOUT_SECONDS,
    resolve_arq_worker_job_timeout_seconds,
)
from kait_os_main.services.execution.arq_queue_observability import (
    cleanup_orphaned_arq_queue_entries,
    emit_arq_worker_capacity_trace,
    record_arq_queue_wait,
)

# Memory System Hooks (선택적)

logger = logging.getLogger(__name__)
_RUNTIME_WATCH_CTX_KEY = "runtime_hot_reload_watch_service"
_ACTIVE_WORKER_JOBS = 0
_PERIODIC_EXECUTION_RECOVERY_PROCESS_LOCK = asyncio.Lock()
_PERIODIC_EXECUTION_RECOVERY_DISTRIBUTED_LOCK_KEY = "kait:execution_recovery_scan"
_PERIODIC_EXECUTION_RECOVERY_LOCK_TIMEOUT_MS = 50

_GRAPH_WORKER_QUEUE_ENV = "KAIT_GRAPH_WORKER_QUEUE_NAME"
_GRAPH_WORKER_STARTUP_RECOVERY_ENV = "KAIT_GRAPH_WORKER_STARTUP_RECOVERY_ENABLED"
_DEFAULT_GRAPH_WORKER_QUEUE_NAME = "kait:graph"


def resolve_graph_worker_queue_name() -> str:
    """Resolve an explicit process-local queue override without changing the default fleet queue."""
    return str(os.getenv(_GRAPH_WORKER_QUEUE_ENV) or "").strip() or _DEFAULT_GRAPH_WORKER_QUEUE_NAME


def graph_worker_startup_recovery_enabled() -> bool:
    """Return whether this worker explicitly owns startup recovery.

    The backend startup lifecycle is the normal fleet-wide recovery owner. A
    standalone worker may opt in explicitly; periodic cron recovery remains
    enabled for ordinary workers, so disabling duplicate startup work does not
    remove eventual recovery.
    """

    raw = str(os.getenv(_GRAPH_WORKER_STARTUP_RECOVERY_ENV) or "").strip().lower()
    return raw in {"1", "true", "yes", "on", "enabled"}


_GRAPH_WORKER_PERIODIC_RECOVERY_ENV = "KAIT_GRAPH_WORKER_PERIODIC_RECOVERY_ENABLED"


def graph_worker_periodic_recovery_enabled() -> bool:
    """Whether this worker takes part in the minutely expired-lease reconciliation.

    This is NOT the startup-ownership decision above. Startup recovery has one
    fleet owner (the backend) so a boot does not run the scan N times; the
    periodic pass is the *eventual* owner for every lease that expires while the
    fleet keeps running, and a claim that loses a lock race is explicitly left
    for "the next pass". Gating it on the startup opt-in left expired rows
    RUNNING until the next backend restart - and a managed restart cannot fence
    a fleet that still has such rows. The distributed guard already admits one
    scan fleet-wide, so the default is ON with an explicit opt-out.
    """

    raw = str(os.getenv(_GRAPH_WORKER_PERIODIC_RECOVERY_ENV) or "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off", "disabled"}


def graph_worker_owns_startup_queue_maintenance() -> bool:
    """Choose one startup sweeper for the shared queue.

    Private/canary queues own their own cleanup. The normal shared fleet elects
    process index 1; periodic cleanup still provides failover after startup.
    """

    if resolve_graph_worker_queue_name() != _DEFAULT_GRAPH_WORKER_QUEUE_NAME:
        return True
    try:
        return int(os.getenv("KAIT_WORKER_INSTANCE_INDEX", "1") or "1") == 1
    except (TypeError, ValueError):
        return True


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


def _managed_restart_environment_present() -> bool:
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


def _trusted_graph_worker_identity() -> dict[str, object]:
    role = _managed_launcher_env("KAIT_LAUNCHER_ROLE", "KAIT_LAUNCH_ROLE")
    role_index_name = (
        "KAIT_LAUNCHER_INDEX" if os.getenv("KAIT_LAUNCHER_INDEX") else "KAIT_LAUNCH_ROLE_INDEX"
    )
    role_count_name = (
        "KAIT_LAUNCHER_COUNT" if os.getenv("KAIT_LAUNCHER_COUNT") else "KAIT_LAUNCH_ROLE_COUNT"
    )
    role_index = _positive_managed_env_int(role_index_name)
    role_count = _positive_managed_env_int(role_count_name)
    if os.getenv("KAIT_LAUNCHER_INDEX") and os.getenv("KAIT_LAUNCH_ROLE_INDEX"):
        if str(os.getenv("KAIT_LAUNCHER_INDEX")).strip() != str(os.getenv("KAIT_LAUNCH_ROLE_INDEX")).strip():
            raise RuntimeError("managed restart launcher index aliases conflict")
    if os.getenv("KAIT_LAUNCHER_COUNT") and os.getenv("KAIT_LAUNCH_ROLE_COUNT"):
        if str(os.getenv("KAIT_LAUNCHER_COUNT")).strip() != str(os.getenv("KAIT_LAUNCH_ROLE_COUNT")).strip():
            raise RuntimeError("managed restart launcher count aliases conflict")
    worker_index = _positive_managed_env_int("KAIT_WORKER_INSTANCE_INDEX")
    worker_count = _positive_managed_env_int("KAIT_WORKER_PROCESS_COUNT")
    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip()
    if role != "graph_worker":
        raise RuntimeError("managed restart launcher role must be graph_worker")
    if role_index != worker_index or role_count != worker_count:
        raise RuntimeError("managed restart launcher/worker index or count mismatch")
    if role_index > role_count:
        raise RuntimeError("managed restart launcher index exceeds launcher count")
    if process_name != f"graph_worker_{role_index}":
        raise RuntimeError("managed restart process name does not match worker index")
    return {
        "process_name": process_name,
        "launcher_role": role,
        "launcher_index": role_index,
        "launcher_count": role_count,
        "worker_instance_index": worker_index,
        "worker_process_count": worker_count,
    }


async def _fresh_managed_restart_schema_revision() -> str:
    from kait_os_main.db_models.database import engine
    from kait_os_main.startup.db_bootstrap import _read_current_alembic_versions

    revisions = await _read_current_alembic_versions(engine)
    if len(revisions) != 1:
        raise RuntimeError("managed restart requires exactly one current schema revision")
    return revisions[0]


async def _verify_managed_restart_startup_admission() -> object | None:
    """Freshly verify the exact durable managed-restart startup binding.

    In managed mode this is deliberately the first database-affecting startup
    action.  The shared contract owns strict envelope parsing and fresh durable
    verification of operation/admission/dispatch/binding/challenge,
    requirements/schema/run/generation, and trusted launcher role/index/count.
    """

    if not _managed_restart_environment_present():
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
        identity = _trusted_graph_worker_identity()
        verification = await verifier(binding)
        required_components = tuple(verification.get("required_components") or ())
        component = f"graph_worker:{identity['launcher_index']}"
        if component not in required_components:
            raise RuntimeError("managed restart graph worker component is not required")
        topology = getattr(binding, "topology", None)
        if not isinstance(topology, dict):
            raise RuntimeError("managed restart topology is unavailable")
        if str(os.getenv("KAIT_LAUNCHER_RUN_ID") or "").strip() != str(
            getattr(binding, "launcher_run_id")
        ):
            raise RuntimeError("managed restart launcher run ID mismatch")
        if str(os.getenv("KAIT_LAUNCHER_GENERATION") or "").strip() != str(
            getattr(binding, "successor_launcher_cohort_generation")
        ):
            raise RuntimeError("managed restart successor launcher cohort generation mismatch")
        if topology.get("launcher_run_id") not in (None, getattr(binding, "launcher_run_id")):
            raise RuntimeError("managed restart launcher run conflicts with topology")
        current_schema_revision = await _fresh_managed_restart_schema_revision()
        if current_schema_revision != getattr(binding, "expected_schema_revision"):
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


async def _record_managed_restart_component_evidence(verified_admission: object | None) -> None:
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
            "expected_schema_revision": getattr(binding, "expected_schema_revision"),
            "current_schema_revision": verified_admission["current_schema_revision"],
            "launcher_run_id": getattr(binding, "launcher_run_id"),
            "launcher_cohort_generation": str(
                getattr(binding, "successor_launcher_cohort_generation")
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


async def _run_startup_execution_recovery(ctx: dict[str, object]) -> None:
    if not graph_worker_startup_recovery_enabled():
        ctx["execution_startup_recovery"] = {
            "enabled": False,
            "skipped": True,
            "reason": "explicit_process_override",
        }
        logger.info("[Worker] Execution startup recovery disabled by explicit process override")
        return

    try:
        from kait_os_main.services.execution.startup_recovery import recover_startup_executions

        recovery_report = await recover_startup_executions(actor_component="graph-worker")
        ctx["execution_startup_recovery"] = recovery_report
        try:
            from kait_os_main.services.execution.restart_worker_fact_reconciliation import (
                reconcile_restart_interrupted_delegated_worker_facts,
            )

            ctx["restart_interrupted_worker_fact_reconciliation"] = (
                await reconcile_restart_interrupted_delegated_worker_facts()
            )
        except Exception as reconciliation_exc:
            ctx["restart_interrupted_worker_fact_reconciliation"] = {
                "errors": [
                    {
                        "error": str(reconciliation_exc),
                        "error_type": type(reconciliation_exc).__name__,
                    }
                ]
            }
            logger.exception(
                "[Worker] Restart-interrupted worker_fact reconciliation failed after startup recovery: %s",
                reconciliation_exc,
            )
        try:
            from kait_os_main.services.execution.delegation_queue import (
                reconcile_delegation_queue_launches,
            )

            ctx["delegation_queue_launch_reconciliation"] = (
                await reconcile_delegation_queue_launches()
            )
        except Exception as queue_reconciliation_exc:
            ctx["delegation_queue_launch_reconciliation"] = {
                "errors": [
                    {
                        "error": str(queue_reconciliation_exc),
                        "error_type": type(queue_reconciliation_exc).__name__,
                    }
                ]
            }
            logger.exception(
                "[Worker] Delegation queue launch reconciliation failed after startup recovery: %s",
                queue_reconciliation_exc,
            )
        if recovery_report.get("errors"):
            logger.error("[Worker] Execution startup recovery completed with errors: %s", recovery_report)
        else:
            hold_inventory = recovery_report.get("hold_inventory") or {}
            logger.info(
                "[Worker] Execution startup recovery complete (claimed=%s continuations=%s "
                "new_holds=%s active_holds=%s hold_reasons=%s hold_categories=%s enqueued=%s)",
                recovery_report.get("claimed_count", 0),
                recovery_report.get("continuation_count", 0),
                recovery_report.get("hold_count", 0),
                hold_inventory.get("active_count", 0),
                hold_inventory.get("reason_counts", {}),
                hold_inventory.get("category_counts", {}),
                recovery_report.get("enqueued_count", 0),
            )
    except Exception as e:
        logger.exception("[Worker] Execution startup recovery failed: %s", e)


def _begin_arq_worker_job(
    *,
    job_name: str,
    execution_id: str | None = None,
    job_id: str | None = None,
    queue_ready_at: str | None = None,
) -> None:
    global _ACTIVE_WORKER_JOBS
    active_before = _ACTIVE_WORKER_JOBS
    _ACTIVE_WORKER_JOBS += 1
    emit_execution_trace(
        "arq.worker.job_started",
        status="ok",
        worker_name="graph_worker",
        queue_name=WorkerSettings.queue_name,
        job_name=job_name,
        execution_id=str(execution_id or "").strip() or None,
        job_id=str(job_id or "").strip() or None,
        queue_ready_at=queue_ready_at,
        active_jobs_before=active_before,
        active_jobs=_ACTIVE_WORKER_JOBS,
        worker_max_jobs=WorkerSettings.max_jobs,
        pid=os.getpid(),
    )


def _finish_arq_worker_job(
    *,
    job_name: str,
    status: str,
    started_at: float,
    execution_id: str | None = None,
    job_id: str | None = None,
) -> None:
    global _ACTIVE_WORKER_JOBS
    active_before = _ACTIVE_WORKER_JOBS
    _ACTIVE_WORKER_JOBS = max(0, _ACTIVE_WORKER_JOBS - 1)
    emit_execution_trace(
        "arq.worker.job_finished",
        status=str(status or "unknown"),
        worker_name="graph_worker",
        queue_name=WorkerSettings.queue_name,
        job_name=job_name,
        execution_id=str(execution_id or "").strip() or None,
        job_id=str(job_id or "").strip() or None,
        active_jobs_before=active_before,
        active_jobs=_ACTIVE_WORKER_JOBS,
        worker_max_jobs=WorkerSettings.max_jobs,
        duration_ms=round((time.perf_counter() - started_at) * 1000, 3),
        pid=os.getpid(),
    )


def _is_worker_hot_reload_enabled() -> bool:
    return is_truthy_env_var("KAIT_WORKER_HOT_RELOAD", default="true")


def prewarm_graph_worker_runtime_registries() -> dict[str, list[str]]:
    """Prewarm worker-local immutable registries before the first graph job.

    arq workers are separate processes. API app startup warming does not apply to
    worker processes, so first `execute_graph_task` used to pay manifest discovery
    for session/input/runtime/node/provider/binder registries. Keep the discovery
    owner at worker bootstrap instead of request/job critical path.
    """
    from kait_os_main.core.execution.processor_types.mixins.binders.registry import BinderRegistry
    from kait_os_main.core.input.registry import InputParserRegistry
    from kait_os_main.core.llm_direct.formatters.registry import FormatterRegistry
    from kait_os_main.core.llm_direct.providers.registry import get_provider_registry
    from kait_os_main.core.common.token_usage import estimate_content_tokens
    from kait_os_main.core.orchestration.graph.nodes.registry import NodeTypeRegistry
    from kait_os_main.core.sessions.registry import SessionRegistry
    from kait_os_main.core.skills.catalog_index import skill_catalog_index_service
    from kait_os_main.core.storage.registry import StorageProviderRegistry
    from kait_os_main.services.connector_handlers.registry import ConnectorRegistry
    from kait_os_main.services.runtime.service_ports_registry import register_core_service_ports
    from kait_os_main.tools.handlers.registry import get_handler_registry

    register_core_service_ports()
    # TokenCounter initializes its tokenizer lazily. Paying that cost during the
    # first context-size policy pass produced one warning per worker process.
    estimate_content_tokens("kait graph-worker token counter prewarm")
    warmed = {
        "session": SessionRegistry.get_instance().list_types(),
        "input_parser": InputParserRegistry.get_instance().list_types(),
        "runtime_port": __import__(
            "kait_os_main.core.runtime.registry",
            fromlist=["RuntimePortRegistry"],
        ).RuntimePortRegistry.get_instance().list_types(),
        "connector": ConnectorRegistry.get_instance().list_types(),
        "node_type": NodeTypeRegistry.get_initialized_instance().list_types(),
        "filter_param": [],
        "llm_provider": get_provider_registry().list_types(),
        "llm_formatter": FormatterRegistry.get_instance().list_types(),
        "binder": BinderRegistry.get_instance().list_types(),
        "storage_provider": StorageProviderRegistry.get_instance().list_types(),
        "handler": sorted(get_handler_registry().create_snapshot().list_provider_types()),
        # File-backed Skill discovery is process-local and otherwise blocks the
        # first live request in each ARQ worker for more than a second. Warm the
        # immutable file index here; DB user manifests remain fresh per request.
        "skill_catalog": sorted(
            skill_catalog_index_service.get_snapshot(
                metadata=None,
                user_file_home=None,
                user_manifests=(),
                allowed_skill_names=None,
            ).skills
        ),
        "token_counter": ["default"],
    }

    # FilterParamRegistry has no manifest discovery path, but its static extractor
    # registration was still paid on first context composition.
    from kait_os_main.core.context.filter_param_registry import FilterParamRegistry

    warmed["filter_param"] = FilterParamRegistry.get_instance().list_types()
    return warmed

# === arq Task Functions ===


async def execute_graph_task(ctx: dict[str, object], execution_id: str, queue_ready_at: str | None = None) -> dict[str, object]:
    """
    그래프 실행 태스크

    이 함수는 arq 워커에 의해 백그라운드에서 실행됩니다.
    API 서버의 요청과 독립적으로 동작하며, 실행 중 이벤트는
    Redis Pub/Sub을 통해 클라이언트에게 전달됩니다.

    Args:
        ctx: arq 컨텍스트 (redis 연결 등)
        execution_id: 실행 ID (execution_states 테이블의 PK)

    Returns:
        실행 결과 요약
    """
    from kait_os_main.services.events.event_channel import EventChannel
    from kait_os_main.services.execution.execution_runner import run_execution
    from kait_os_main.services.execution.process_identity import build_execution_process_identity

    record_arq_queue_wait(
        logger,
        queue_name=WorkerSettings.queue_name,
        job_name="execute_graph_task",
        queue_ready_at=queue_ready_at,
        worker_max_jobs=WorkerSettings.max_jobs,
        execution_id=execution_id,
        job_id=execution_id,
    )
    job_started_at = time.perf_counter()
    job_status = "error"
    _begin_arq_worker_job(
        job_name="execute_graph_task",
        execution_id=execution_id,
        job_id=execution_id,
        queue_ready_at=queue_ready_at,
    )
    logger.info(f"[Worker] Starting execution: {execution_id}")

    try:
        async with EventChannel() as event_channel:
            try:
                result = await run_execution(
                    execution_id,
                    publish_event=event_channel.publish,
                    process_identity=build_execution_process_identity(component="graph-worker"),
                )
                if not isinstance(result, dict): raise RuntimeError("graph execution runner returned no terminal result")
                job_status = str(result.get("status") or "").strip().lower()
                if job_status not in {"completed", "failed", "timeout", "interrupted"}:
                    # Preserve known admission failures without serializing arbitrary
                    # runner payloads (which may contain user/provider content).
                    start_error = result.get("error")
                    reason = (
                        start_error
                        if isinstance(start_error, str) and start_error in {
                            "Execution not found", "Execution lease claim denied",
                        }
                        else "unclassified"
                    )
                    raise RuntimeError(
                        "graph execution runner returned a nonterminal result: "
                        f"status={job_status or 'missing'} reason={reason}"
                    )
                return result
            except asyncio.CancelledError:
                job_status = "cancelled"
                logger.warning(f"[Worker] Execution cancelled: {execution_id}")
                raise
            except Exception:
                job_status = "error"
                raise
    finally:
        _finish_arq_worker_job(
            job_name="execute_graph_task",
            status=job_status,
            started_at=job_started_at,
            execution_id=execution_id,
            job_id=execution_id,
        )


async def execute_generate_task(ctx: dict[str, object], task_id: str, queue_ready_at: str | None = None) -> dict[str, object]:
    """Run a durable GenerateTask from the active graph worker queue.

    The worker function is intentionally a thin L2 launch adapter. Generate task
    lifecycle semantics remain owned by ``core.generate_direct.task_runner``.
    """
    del ctx
    from kait_os_main.core.generate_direct.task_runner import execute_generate_task as run_generate_task

    record_arq_queue_wait(
        logger,
        queue_name=WorkerSettings.queue_name,
        job_name="execute_generate_task",
        queue_ready_at=queue_ready_at,
        worker_max_jobs=WorkerSettings.max_jobs,
        job_id=task_id,
    )
    job_started_at = time.perf_counter()
    job_status = "error"
    _begin_arq_worker_job(
        job_name="execute_generate_task",
        job_id=task_id,
        queue_ready_at=queue_ready_at,
    )
    logger.info("[Worker] Starting generate task: %s", task_id)

    try:
        result = await run_generate_task(task_id)
        if isinstance(result, dict):
            job_status = str(result.get("status") or ("error" if "error" in result else "completed"))
        return result
    except asyncio.CancelledError:
        job_status = "cancelled"
        logger.warning("[Worker] Generate task cancelled: %s", task_id)
        raise
    except Exception:
        job_status = "error"
        raise
    finally:
        _finish_arq_worker_job(
            job_name="execute_generate_task",
            status=job_status,
            started_at=job_started_at,
            job_id=task_id,
        )


async def video_overlay_worker_task(
    ctx: dict[str, object],
    params: dict[str, object],
    parent_context: dict[str, object] | None = None,
    queue_ready_at: str | None = None,
) -> dict[str, object]:
    """Run video overlay worker execution from arq and append parent worker_fact when possible."""
    from kait_os_main.core.video_editing_direct import get_video_editing_service
    from kait_os_main.services.execution.journal_writer import append_execution_event_isolated

    parent_context = dict(parent_context or {})
    video_job_id = str((params or {}).get("job_id") or parent_context.get("parent_execution_id") or "").strip() or None
    parent_execution_id = str(parent_context.get("parent_execution_id") or parent_context.get("execution_id") or "").strip() or None
    record_arq_queue_wait(
        logger,
        queue_name=WorkerSettings.queue_name,
        job_name="video_overlay_worker_task",
        queue_ready_at=queue_ready_at,
        worker_max_jobs=WorkerSettings.max_jobs,
        execution_id=parent_execution_id,
        job_id=video_job_id,
    )
    job_started_at = time.perf_counter()
    job_status = "error"
    _begin_arq_worker_job(
        job_name="video_overlay_worker_task",
        execution_id=parent_execution_id,
        job_id=video_job_id,
        queue_ready_at=queue_ready_at,
    )
    try:
        service = get_video_editing_service()
        execution_params = {**dict(params or {}), "action": "execute_overlay_workers"}
        payload = service.dispatch(execution_params, context=parent_context)
        if payload.get("success"):
            from kait_os_main.core.video_editing_direct.completion import enrich_overlay_worker_completion

            enriched_data = await enrich_overlay_worker_completion(
                payload.get("data") if isinstance(payload.get("data"), dict) else {},
                context=parent_context,
                auto_ingest_assets=bool(execution_params.get("auto_ingest_assets", True)),
                auto_provision_assets=bool(execution_params.get("auto_provision_assets", False)),
            )
            payload = {**payload, "data": enriched_data}
        execution_id = parent_context.get("parent_execution_id") or parent_context.get("execution_id") or parent_context.get("trace_id")
        if execution_id:
            try:
                await append_execution_event_isolated(
                    execution_id=execution_id,
                    event_type="worker_fact",
                    data={"kind": "video_overlay_workers", "job_id": (params or {}).get("job_id"), "status": "completed" if payload.get("success") else "failed", "result": payload},
                    session_id=parent_context.get("session_id"),
                    ai_instance_id=parent_context.get("ai_instance_id") or parent_context.get("current_ai_id"),
                    user_id=parent_context.get("user_id"),
                    source="video_overlay_worker_fact",
                    idempotency_key=f"video_overlay_workers:{(params or {}).get('job_id') or 'arq'}:{'completed' if payload.get('success') else 'failed'}",
                )
            except Exception:
                logger.exception("[Worker] Failed to append video overlay worker_fact")
        if not payload.get("success"):
            job_status = "failed"
        return payload
    except Exception:
        job_status = "error"
        raise
    finally:
        _finish_arq_worker_job(
            job_name="video_overlay_worker_task",
            status=job_status,
            started_at=job_started_at,
            execution_id=parent_execution_id,
            job_id=video_job_id,
        )



# === Periodic Tasks ===


async def cleanup_stale_executions(ctx: dict[str, object]) -> int:
    """
    오래된 pending/running 실행 정리

    PENDING_TIMEOUT_MINUTES 이상 대기하거나 RUNNING_STALE_TIMEOUT_SECONDS 이상
    실행 중인 작업을 timeout으로 마킹합니다.
    """
    from kait_os_main.services.execution import execution_liveness_reconciliation
    from kait_os_main.db_models.database import AsyncSessionLocal

    logger.info(
        "[Worker] Running stale execution cleanup (pending>%s, running>%s)",
        f"{PENDING_TIMEOUT_MINUTES}m" if PENDING_TIMEOUT_MINUTES is not None else "disabled",
        f"{RUNNING_STALE_TIMEOUT_SECONDS}s" if RUNNING_STALE_TIMEOUT_SECONDS is not None else "disabled",
    )

    async with AsyncSessionLocal() as db:
        cleaned = await execution_liveness_reconciliation.reconcile_stale_executions(db)
        if cleaned:
            await db.commit()

    # ARQ markers survive worker-process death with an effectively unbounded
    # job timeout, so a killed worker leaves queue members / in-progress keys /
    # job payloads behind forever unless something DB-checks them. Sweeping
    # here (not only at worker startup) keeps the queue readable and releases
    # deterministic graph-execution job ids for executions that reached a
    # terminal state after the startup sweep ran.
    redis = ctx.get("redis")
    if redis is not None:
        async with AsyncSessionLocal() as arq_cleanup_db:
            await cleanup_orphaned_arq_queue_entries(
                redis,
                logger,
                queue_name=WorkerSettings.queue_name,
                db_session=arq_cleanup_db,
                cleanup_terminal_execution_jobs=True,
                remove_terminal_job_payload=True,
            )

    logger.info(f"[Worker] Cleaned up {cleaned} stale executions")
    return cleaned


async def cleanup_expired_conversation_results(_ctx: dict[str, object]) -> int:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.conversation.results import purge_expired_staged_results

    async with AsyncSessionLocal() as db:
        cleaned = await purge_expired_staged_results(db)
        if cleaned:
            await db.commit()
        return cleaned


async def recover_expired_execution_leases(ctx: dict[str, object]) -> int:
    """Run one non-overlapping periodic execution recovery scan.

    Per-execution recovery claims remain atomic, but the scan itself is a
    multi-phase control-plane job. Running the full scan concurrently on every
    graph worker amplifies database and queue load and can make every copy time
    out before any of them completes. A process guard plus a distributed guard
    therefore admits at most one fleet-wide scan; busy peers skip without
    enqueueing another recovery pass.
    """

    if not graph_worker_periodic_recovery_enabled():
        return 0

    scan_id = str(uuid4())
    scan_started_at = time.perf_counter()
    current_stage = "process_admission"
    stage_durations_ms: dict[str, float] = {}
    scan_receipt: dict[str, object] = {
        "scan_id": scan_id,
        "status": "started",
        "stage": current_stage,
        "stage_durations_ms": stage_durations_ms,
        "pid": os.getpid(),
    }
    ctx["execution_recovery_scan"] = scan_receipt
    emit_execution_trace(
        "execution_recovery.scan",
        status="started",
        scan_id=scan_id,
        stage=current_stage,
        pid=os.getpid(),
    )

    if _PERIODIC_EXECUTION_RECOVERY_PROCESS_LOCK.locked():
        duration_ms = round((time.perf_counter() - scan_started_at) * 1000, 3)
        scan_receipt.update(
            {
                "status": "skipped_busy",
                "stage": current_stage,
                "busy_scope": "process",
                "duration_ms": duration_ms,
            }
        )
        emit_execution_trace(
            "execution_recovery.scan",
            status="skipped_busy",
            scan_id=scan_id,
            stage=current_stage,
            busy_scope="process",
            duration_ms=duration_ms,
            pid=os.getpid(),
        )
        return 0

    async with _PERIODIC_EXECUTION_RECOVERY_PROCESS_LOCK:
        from kait_os_main.db_models import database as database_module
        from kait_os_main.services.execution.startup_recovery import recover_startup_executions

        try:
            current_stage = "distributed_admission"
            scan_receipt["stage"] = current_stage
            stage_started_at = time.perf_counter()
            try:
                distributed_guard = acquire_distributed_lock(
                    key=_PERIODIC_EXECUTION_RECOVERY_DISTRIBUTED_LOCK_KEY,
                    engine=database_module.engine,
                    timeout_ms=_PERIODIC_EXECUTION_RECOVERY_LOCK_TIMEOUT_MS,
                )
                await distributed_guard.__aenter__()
            except TimeoutError:
                stage_durations_ms[current_stage] = round(
                    (time.perf_counter() - stage_started_at) * 1000,
                    3,
                )
                duration_ms = round((time.perf_counter() - scan_started_at) * 1000, 3)
                scan_receipt.update(
                    {
                        "status": "skipped_busy",
                        "stage": current_stage,
                        "busy_scope": "distributed",
                        "duration_ms": duration_ms,
                    }
                )
                emit_execution_trace(
                    "execution_recovery.scan",
                    status="skipped_busy",
                    scan_id=scan_id,
                    stage=current_stage,
                    busy_scope="distributed",
                    stage_durations_ms=dict(stage_durations_ms),
                    duration_ms=duration_ms,
                    pid=os.getpid(),
                )
                return 0
            else:
                stage_durations_ms[current_stage] = round(
                    (time.perf_counter() - stage_started_at) * 1000,
                    3,
                )

            try:
                current_stage = "startup_recovery"
                scan_receipt["stage"] = current_stage
                stage_started_at = time.perf_counter()
                report = await recover_startup_executions(
                    actor_component="graph-worker-cron",
                    include_hold_inventory=False,
                )
                stage_durations_ms[current_stage] = round(
                    (time.perf_counter() - stage_started_at) * 1000,
                    3,
                )
                ctx["execution_startup_recovery"] = report
                if report.get("deferred"):
                    duration_ms = round((time.perf_counter() - scan_started_at) * 1000, 3)
                    scan_receipt.update(
                        {
                            "status": "deferred",
                            "stage": current_stage,
                            "duration_ms": duration_ms,
                        }
                    )
                    emit_execution_trace(
                        "execution_recovery.scan",
                        status="deferred",
                        scan_id=scan_id,
                        stage=current_stage,
                        stage_durations_ms=dict(stage_durations_ms),
                        duration_ms=duration_ms,
                        pid=os.getpid(),
                    )
                    logger.info(
                        "[Worker] Periodic execution lease recovery deferred until managed restart completion"
                    )
                    return 0

                current_stage = "worker_fact_reconciliation"
                scan_receipt["stage"] = current_stage
                stage_started_at = time.perf_counter()
                try:
                    from kait_os_main.services.execution.restart_worker_fact_reconciliation import (
                        reconcile_restart_interrupted_delegated_worker_facts,
                    )

                    ctx["restart_interrupted_worker_fact_reconciliation"] = (
                        await reconcile_restart_interrupted_delegated_worker_facts()
                    )
                except Exception as reconciliation_exc:
                    ctx["restart_interrupted_worker_fact_reconciliation"] = {
                        "errors": [
                            {
                                "error": str(reconciliation_exc),
                                "error_type": type(reconciliation_exc).__name__,
                            }
                        ]
                    }
                    logger.exception(
                        "[Worker] Restart-interrupted worker_fact reconciliation failed after periodic recovery: %s",
                        reconciliation_exc,
                    )
                finally:
                    stage_durations_ms[current_stage] = round(
                        (time.perf_counter() - stage_started_at) * 1000,
                        3,
                    )

                current_stage = "delegation_queue_reconciliation"
                scan_receipt["stage"] = current_stage
                stage_started_at = time.perf_counter()
                try:
                    from kait_os_main.services.execution.delegation_queue import (
                        reconcile_delegation_queue_launches,
                    )

                    ctx["delegation_queue_launch_reconciliation"] = (
                        await reconcile_delegation_queue_launches()
                    )
                except Exception as queue_reconciliation_exc:
                    ctx["delegation_queue_launch_reconciliation"] = {
                        "errors": [
                            {
                                "error": str(queue_reconciliation_exc),
                                "error_type": type(queue_reconciliation_exc).__name__,
                            }
                        ]
                    }
                    logger.exception(
                        "[Worker] Delegation queue launch reconciliation failed after periodic recovery: %s",
                        queue_reconciliation_exc,
                    )
                finally:
                    stage_durations_ms[current_stage] = round(
                        (time.perf_counter() - stage_started_at) * 1000,
                        3,
                    )

                claimed = int(report.get("claimed_count", 0) or 0)
                hold_inventory = report.get("hold_inventory") or {}
                active_holds = int(hold_inventory.get("active_count", 0) or 0)
                worker_fact_report = ctx.get("restart_interrupted_worker_fact_reconciliation")
                delegation_queue_report = ctx.get("delegation_queue_launch_reconciliation")
                startup_recovery_error_count = len(report.get("errors") or [])
                worker_fact_error_count = (
                    len(worker_fact_report.get("errors") or [])
                    if isinstance(worker_fact_report, dict)
                    else 0
                )
                delegation_queue_error_count = (
                    len(delegation_queue_report.get("errors") or [])
                    if isinstance(delegation_queue_report, dict)
                    else 0
                )
                total_error_count = (
                    startup_recovery_error_count
                    + worker_fact_error_count
                    + delegation_queue_error_count
                )
                completion_status = (
                    "completed_with_errors" if total_error_count else "completed"
                )
                duration_ms = round((time.perf_counter() - scan_started_at) * 1000, 3)
                scan_receipt.update(
                    {
                        "status": completion_status,
                        "stage": "completed",
                        "duration_ms": duration_ms,
                        "candidate_count": int(report.get("candidate_count", 0) or 0),
                        "claimed_count": claimed,
                        "continuation_count": int(report.get("continuation_count", 0) or 0),
                        "hold_count": int(report.get("hold_count", 0) or 0),
                        "active_hold_count": active_holds,
                        "startup_recovery_error_count": startup_recovery_error_count,
                        "worker_fact_error_count": worker_fact_error_count,
                        "delegation_queue_error_count": delegation_queue_error_count,
                        "error_count": total_error_count,
                    }
                )
                emit_execution_trace(
                    "execution_recovery.scan",
                    status=completion_status,
                    scan_id=scan_id,
                    stage="completed",
                    stage_durations_ms=dict(stage_durations_ms),
                    duration_ms=duration_ms,
                    candidate_count=scan_receipt["candidate_count"],
                    claimed_count=claimed,
                    continuation_count=scan_receipt["continuation_count"],
                    hold_count=scan_receipt["hold_count"],
                    active_hold_count=active_holds,
                    startup_recovery_error_count=startup_recovery_error_count,
                    worker_fact_error_count=worker_fact_error_count,
                    delegation_queue_error_count=delegation_queue_error_count,
                    error_count=total_error_count,
                    pid=os.getpid(),
                )
                if claimed or active_holds or total_error_count:
                    log_method = logger.error if total_error_count else logger.info
                    log_method(
                        "[Worker] Periodic execution lease recovery: candidates=%s claimed=%s continuations=%s "
                        "new_holds=%s active_holds=%s hold_reasons=%s hold_categories=%s "
                        "startup_errors=%s worker_fact_errors=%s delegation_queue_errors=%s total_errors=%s "
                        "stages_ms=%s",
                        report.get("candidate_count", 0),
                        claimed,
                        report.get("continuation_count", 0),
                        report.get("hold_count", 0),
                        hold_inventory.get("active_count", 0),
                        hold_inventory.get("reason_counts", {}),
                        hold_inventory.get("category_counts", {}),
                        startup_recovery_error_count,
                        worker_fact_error_count,
                        delegation_queue_error_count,
                        total_error_count,
                        stage_durations_ms,
                    )
                return claimed
            finally:
                await distributed_guard.__aexit__(None, None, None)
        except BaseException as exc:
            duration_ms = round((time.perf_counter() - scan_started_at) * 1000, 3)
            scan_receipt.update(
                {
                    "status": "failed",
                    "stage": current_stage,
                    "duration_ms": duration_ms,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
            emit_execution_trace(
                "execution_recovery.scan",
                status="failed",
                scan_id=scan_id,
                stage=current_stage,
                stage_durations_ms=dict(stage_durations_ms),
                duration_ms=duration_ms,
                error_type=type(exc).__name__,
                error=str(exc),
                pid=os.getpid(),
            )
            raise


async def recover_stale_generate_provider_waiting(ctx: dict[str, object]) -> int:
    """Periodically repair lost provider-waiting GenerateTask schedules."""

    _ = ctx
    from kait_os_main.core.generate_direct.task_runner import recover_stale_provider_waiting_tasks

    report = await recover_stale_provider_waiting_tasks()
    claimed = int(report.get("claimed_count", 0) or 0)
    if claimed or report.get("errors"):
        log_method = logger.error if report.get("errors") else logger.info
        log_method(
            "[Worker] Generate provider waiting recovery: candidates=%s claimed=%s enqueued=%s errors=%s",
            report.get("candidate_count", 0),
            claimed,
            report.get("enqueued_count", 0),
            len(report.get("errors") or []),
        )
    return claimed


async def recover_pending_generate_terminal_notifications(ctx: dict[str, object]) -> int:
    """Periodically retry terminal Generate notifications through the durable cursor."""

    _ = ctx
    from kait_os_main.core.generate_direct.task_runner import recover_pending_generate_terminal_notifications as recover

    report = await recover()
    claimed = int(report.get("claimed_count", 0) or 0)
    if claimed or report.get("errors"):
        log_method = logger.error if report.get("errors") else logger.info
        log_method(
            "[Worker] Generate terminal notification recovery: candidates=%s claimed=%s delivered=%s pending=%s exhausted=%s errors=%s",
            report.get("candidate_count", 0),
            claimed,
            report.get("delivered_count", 0),
            report.get("pending_count", 0),
            report.get("exhausted_count", 0),
            len(report.get("errors") or []),
        )
    return claimed


async def run_dashboard_projection_self_heal(ctx: dict[str, object]) -> int:
    """Hourly self-heal for the dashboard's materialized projections.

    A deploy that ships a process without the projection write hooks — or a
    vocabulary change — leaves chat_messages/token_ledger rows stamped under
    other rules, and the dashboard reader silently degrades (metadata fallback,
    base-rate pricing) until someone runs the manual backfill scripts. This cron
    bounds that window: it counts stale rows and re-stamps them with the same
    batched statements the scripts use. Cross-process overlap (the API server's
    deferred-startup pass, other workers) is arbitrated by a PG advisory lock
    inside the service; the pass never raises.
    """
    _ = ctx
    from kait_os_main.services.system.projection_self_heal import run_projection_self_heal

    report = await run_projection_self_heal(trigger="graph-worker-cron")
    projections = report.get("projections") or {}
    return sum(int((entry or {}).get("healed_rows") or 0) for entry in projections.values())


# === Startup/Shutdown Hooks ===


async def startup(ctx: dict[str, object]) -> None:
    """워커 시작 시 실행"""
    logger.info("[Worker] Graph worker starting up...")
    # The issuer resolves the recipient kind from this enrollment; the actual
    # recipient lives in the viewport-owner process that serves the ingress.
    from kait_os_main.services.browser.session_login_recipient import install_conversation_login_recipient

    install_conversation_login_recipient()
    verified_managed_restart_admission = await _verify_managed_restart_startup_admission()
    redis = ctx.get("redis")
    owns_startup_queue_maintenance = graph_worker_owns_startup_queue_maintenance()
    ctx["owns_startup_queue_maintenance"] = owns_startup_queue_maintenance
    if redis is not None and owns_startup_queue_maintenance:
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as cleanup_db:
            await cleanup_orphaned_arq_queue_entries(
                redis,
                logger,
                queue_name=WorkerSettings.queue_name,
                db_session=cleanup_db,
                cleanup_terminal_execution_jobs=True,
            )
    elif redis is not None:
        logger.info(
            "[Worker] Shared ARQ startup cleanup owned by graph_worker_1; skipping duplicate sweep"
        )
    emit_arq_worker_capacity_trace(
        logger,
        worker_name="graph_worker",
        queue_name=WorkerSettings.queue_name,
        max_jobs=WorkerSettings.max_jobs,
        job_timeout=WorkerSettings.job_timeout,
        poll_delay=WorkerSettings.poll_delay,
        process_count=int(os.getenv("KAIT_WORKER_PROCESS_COUNT", "1") or "1"),
        process_index=int(os.getenv("KAIT_WORKER_INSTANCE_INDEX", "1") or "1"),
        cron_enabled=bool(WorkerSettings.cron_jobs),
    )

    # Runtime plugins must be injected before worker-local ContextBuilder initialization.
    # The API app startup performs the same load before app ContextBuilder bootstrap;
    # arq workers are separate processes and need their own registry plugin paths.
    try:
        from kait_os_main.core.plugins.runtime_loader import load_runtime_plugins

        plugin_report = load_runtime_plugins()
        ctx["runtime_plugin_report"] = plugin_report.to_dict()
        if plugin_report.status == "passed":
            logger.info(
                "[Worker] Runtime plugin loader initialized (plugins=%d, injected_paths=%d)",
                plugin_report.loaded_plugin_count,
                plugin_report.injected_path_count,
            )
        else:
            logger.warning(
                "[Worker] Runtime plugin loader completed with issues "
                "(errors=%d, warnings=%d, discovered=%d)",
                plugin_report.error_count,
                plugin_report.warning_count,
                plugin_report.plugin_count,
            )
    except Exception as e:
        logger.error("[Worker] Runtime plugin loader initialization failed: %s", e)

    try:
        warmed_registries = prewarm_graph_worker_runtime_registries()
        ctx["prewarmed_runtime_registries"] = warmed_registries
        logger.info(
            "[Worker] Prewarmed graph runtime registries before first job: %s",
            {name: len(types) for name, types in warmed_registries.items()},
        )
    except Exception as e:
        logger.exception("[Worker] Graph runtime registry prewarm failed: %s", e)
        raise

    # ContextBuilder 초기화 (FastAPI app.state와 별개로 워커 프로세스용)
    import kait_os_main.db_models  # noqa: F401
    from kait_os_main.core.context.provider import ensure_context_builder_initialized
    from kait_os_main.db_models.database import AsyncSessionLocal

    await ensure_context_builder_initialized(
        AsyncSessionLocal,
        log=logger,
    )
    logger.info("[Worker] ContextBuilder initialized with filters for worker process")

    # Corpus Chroma 컬렉션을 첫 검색 밖에서 연다.
    #
    # 실측 (2026-12-07, 새 프로세스): 첫 Chroma 연산이 2223~2716ms
    # (69,815 벡터 컬렉션 로드), 두 번째부터는 13~38ms. 첫 연산이 count()든
    # search()든 같은 비용이라 빈 컬렉션 가드가 범인이 아니다. 사용자의 첫
    # 코퍼스 도구 검색이 이 2.2초를 물지 않도록 여기서 데운다.
    #
    # await 하지 않는 이유: 워커 기동을 2.2초 늦추면 재시작 체감이 나빠진다.
    # 백그라운드로 띄우면 워커는 즉시 job을 받고, 그 사이 컬렉션이 열린다.
    # 경합해도 안전하다 — _ensure_initialized가 RLock으로 직렬화하므로
    # 뒤늦게 온 검색은 초기화 완료를 기다릴 뿐 결과가 달라지지 않는다.
    try:
        from kait_os_main.core.config import Config as _CorpusPrewarmConfig
        from kait_os_main.core.memory.store.chroma_store import prewarm_corpus_store_async

        async def _prewarm_corpus_collection() -> None:
            total = await prewarm_corpus_store_async(_CorpusPrewarmConfig.CHROMA_PERSIST_DIR)
            if total is None:
                logger.warning("[Worker] Corpus collection prewarm did not complete")
            else:
                logger.info(
                    "[Worker] Corpus collection prewarmed before first search (vectors=%d)",
                    total,
                )

        async def _prewarm_retrieval_clients() -> None:
            """컬렉션 다음으로 남는 첫 네트워크 호출 비용을 흡수한다.

            실측 (2026-12-07, 새 프로세스, 같은 프로브 대조군/처치군):
                컬렉션만 prewarm : cold#1 total=1413.1ms embed=512.3 rerank=414.3
                + 클라이언트     : cold#1 total= 709.1ms embed= 83.1 rerank=132.3
            즉 embed 429ms + rerank 282ms = 711ms가 사용자 첫 검색 밖으로 나간다.
            웜 구간은 변하지 않았다(warm#2/#3 181/174 vs 200/354ms).

            두 클라이언트 모두 프로세스 공유다 — VectorService는 싱글톤이고
            provider._client가 그 인스턴스에 붙으며, rerank는 _client_cache가
            (base_url, timeout) 키로 캐시한다. 그래서 여기서 데우면 실제 검색
            경로가 쓰는 바로 그 클라이언트가 데워진다.
            """
            from kait_os_main.core.memory.embedding.vector_service import (
                prewarm_embedding_client_async,
            )
            from kait_os_main.core.memory.retrievers.corpus_rerank import (
                prewarm_rerank_client_async,
            )

            started = asyncio.get_running_loop().time()
            embed_ok, rerank_ok = await asyncio.gather(
                prewarm_embedding_client_async(),
                prewarm_rerank_client_async(),
                return_exceptions=True,
            )
            # Elapsed time is the datum that separates a slow cold start from a
            # stall: a prewarm that reports 60000ms failed on a deadline, while one
            # that reports 3ms failed on the request itself.
            logger.info(
                "[Worker] Retrieval clients prewarmed in %dms (embed=%s rerank=%s)",
                int((asyncio.get_running_loop().time() - started) * 1000),
                embed_ok,
                rerank_ok,
            )

        async def _prewarm_corpus_retrieval() -> None:
            # 둘은 독립이므로 동시에 띄운다. 순차로 하면 마지막 단계가 끝나는
            # 시각이 늦어져 그 사이 도착한 검색이 콜드를 물 수 있다.
            await asyncio.gather(
                _prewarm_corpus_collection(),
                _prewarm_retrieval_clients(),
                return_exceptions=True,
            )

        # 참조를 유지해야 GC되지 않는다.
        ctx["corpus_prewarm_task"] = asyncio.create_task(_prewarm_corpus_retrieval())
    except Exception as e:
        logger.warning("[Worker] Corpus collection prewarm could not start: %s", e)

    if verified_managed_restart_admission is None:
        await _run_startup_execution_recovery(ctx)
    else:
        ctx["execution_startup_recovery"] = {
            "enabled": True,
            "skipped": True,
            "deferred_to": "managed_restart_successor_backend",
            "reason": "managed_restart_operation_fenced",
        }
        logger.info(
            "[Worker] Execution startup recovery deferred to successor backend until managed restart completion"
        )

    # Post-recovery sweep: startup recovery just transitioned restart-orphaned
    # executions to terminal states, so their ARQ markers (queue member,
    # in-progress key, job payload) are now reclaimable. The pre-recovery
    # cleanup above cannot see them because they were still RUNNING then.
    # Removing the job payload releases the deterministic
    # graph-execution:<execution_id> job id; a surviving payload makes any
    # later re-enqueue of the same execution a silent no-op.
    if redis is not None and owns_startup_queue_maintenance:
        from kait_os_main.db_models.database import AsyncSessionLocal as _CleanupSessionLocal

        async with _CleanupSessionLocal() as post_recovery_db:
            await cleanup_orphaned_arq_queue_entries(
                redis,
                logger,
                queue_name=WorkerSettings.queue_name,
                db_session=post_recovery_db,
                cleanup_terminal_execution_jobs=True,
                remove_terminal_job_payload=True,
            )

    # StateEventChannel 초기화 (Organic Sync for multi-process)
    # 워커에서 발생하는 파일 이벤트를 API 서버(Frontend SSE)로 전달하기 위해 필요
    try:
        from kait_os_main.core.common.state_emitter import set_global_channel
        from kait_os_main.services.events.state_event_channel import init_state_event_channel

        state_channel = await init_state_event_channel()
        set_global_channel(state_channel)

        # ctx에 저장 (shutdown시 정리를 위함이나, 싱글톤이므로 shutdown_state_event_channel 사용 가능)
        logger.info("[Worker] State Event Channel initialized (Redis Pub/Sub)")
    except Exception as e:
        logger.error(f"[Worker] State Event Channel initialization failed: {e}")

    if _is_worker_hot_reload_enabled():
        try:
            from types import SimpleNamespace

            from kait_os_main.core.plugins.runtime_watch_service import PluginRuntimeWatchService

            watch_host = SimpleNamespace(state=SimpleNamespace())
            watch_service = PluginRuntimeWatchService(app=watch_host, logger=logger)
            watched_roots = watch_service.start()
            ctx[_RUNTIME_WATCH_CTX_KEY] = watch_service
            if watched_roots:
                logger.info("[Worker] Runtime hot reload watch started (%d roots)", len(watched_roots))
            else:
                logger.info("[Worker] Runtime hot reload watch idle (no existing roots)")
        except Exception as e:
            logger.error(f"[Worker] Runtime hot reload watch start failed: {e}")
    else:
        logger.info("[Worker] Runtime hot reload watch disabled (KAIT_WORKER_HOT_RELOAD=false)")

    # Authoritative readiness recording is the final potentially failing startup
    # action.  Do not add initialization after this boundary.
    await _record_managed_restart_component_evidence(verified_managed_restart_admission)


_RUNTIME_SHUTDOWN_TIMEOUT_SECONDS = 30.0


async def _shutdown_runtime_step(name: str, awaitable) -> None:
    try:
        await asyncio.wait_for(
            awaitable,
            timeout=_RUNTIME_SHUTDOWN_TIMEOUT_SECONDS,
        )
        logger.info("[Worker] %s stopped", name)
    except TimeoutError:
        logger.error(
            "[Worker] %s shutdown timed out after %ss",
            name,
            _RUNTIME_SHUTDOWN_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.error("[Worker] %s shutdown failed: %s", name, exc)


async def shutdown(ctx: dict[str, object]) -> None:
    """워커 종료 시 실행"""
    logger.info("[Worker] Graph worker shutting down...")

    watch_service = ctx.get(_RUNTIME_WATCH_CTX_KEY)
    if watch_service is not None:
        try:
            await watch_service.stop()
            logger.info("[Worker] Runtime hot reload watch stopped")
        except Exception as e:
            logger.error(f"[Worker] Runtime hot reload watch stop failed: {e}")

    from kait_os_main.core.execution.hitl_registry import shutdown_hitl_registry
    from kait_os_main.services.events.event_bus import close_shared_event_publisher
    from kait_os_main.services.events.event_channel import close_event_channel
    from kait_os_main.services.events.state_event_channel import shutdown_state_event_channel
    from kait_os_main.services.runtime.computer_use_owner_runtime import (
        shutdown_computer_use_owner_runtime,
    )
    from kait_os_main.tools.handlers.mcp.user_mcp_handler import (
        shutdown_user_mcp_manager,
    )

    await _shutdown_runtime_step(
        "Computer Use owner runtime",
        shutdown_computer_use_owner_runtime(),
    )
    await _shutdown_runtime_step(
        "User MCP manager",
        shutdown_user_mcp_manager(),
    )
    await close_event_channel()
    await close_shared_event_publisher()
    await shutdown_state_event_channel()
    await shutdown_hitl_registry()


async def expire_skill_revisions(ctx: dict) -> dict:
    """Expire restore rights in bounded batches; never delete owner files or evidence."""
    from kait_os_main.core.skills.lifecycle import expire_due_revisions
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db, db.begin():
        expired = await expire_due_revisions(db, limit=100)
    # Physical reclamation is a separate, owner-approved archival operation.
    return {'expired': expired['expired_count'], 'purged': 0}


# === Worker Settings ===


from kait_os_main.services.system.project_graphs import drain_project_text_queue

class WorkerSettings:
    """
    arq 워커 설정

    Usage:
        python -m workers.arq_worker_entrypoint workers.graph_worker.WorkerSettings
    """

    # Redis 연결 설정
    redis_settings = RedisSettings.from_dsn(Config.REDIS_URL)

    # 등록할 작업 함수들
    functions = [
        execute_graph_task,
        execute_generate_task,
        video_overlay_worker_task,
    ]

    # Every graph worker must know this cron function because all workers
    # consume the same ARQ queue; ARQ's unique cron job id prevents duplicate
    # enqueue across workers.
    cron_jobs = [
        cron(drain_project_text_queue, second={0, 10, 20, 30, 40, 50}, unique=True),
        cron(cleanup_stale_executions, minute=set(range(0, 60, 5)), unique=True),
        cron(cleanup_expired_conversation_results, minute=set(range(3, 60, 5)), unique=True),
        # Expired-lease recovery must rescan continuously: a boot-time-only scan
        # misses any orphan whose lease outlives the restart window (TTL race).
        cron(recover_expired_execution_leases, minute=set(range(0, 60)), unique=True),
        # Provider polling jobs are intentionally short-lived; repair any delayed
        # enqueue lost to worker/process failure without creating a new provider task.
        cron(recover_stale_generate_provider_waiting, minute=set(range(0, 60)), unique=True),

        cron(recover_pending_generate_terminal_notifications, minute=set(range(0, 60)), unique=True),
        # Hourly, off the 5-minute sweep marks. Startup-time healing lives in the
        # API server's deferred startup; this covers staleness produced while
        # everything keeps running (e.g. a still-live writer without the hooks).
        cron(run_dashboard_projection_self_heal, minute={11}, unique=True),
        cron(expire_skill_revisions, minute={37}, unique=True),
    ]

    # 워커 설정
    max_jobs = max(1, Config.GRAPH_WORKER_MAX_JOBS)
    poll_delay = max(0.01, Config.GRAPH_WORKER_POLL_DELAY_SECONDS)
    job_timeout = resolve_arq_worker_job_timeout_seconds()
    max_tries = 3  # 최대 재시도 횟수
    retry_delay = 60  # 재시도 지연 (초)

    # 라이프사이클 훅
    on_startup = startup
    on_shutdown = shutdown

    # 큐 이름. Canary/isolated workers may opt into a process-local queue;
    # the normal worker fleet remains on the canonical default.
    queue_name = resolve_graph_worker_queue_name()

    # 로깅
    @staticmethod
    def log_jobs(ctx: dict[str, object], jobs: list) -> None:
        """작업 로깅"""
        for job in jobs:
            logger.info(f"[Worker] Processing job: {job.function} ({job.job_id})")
