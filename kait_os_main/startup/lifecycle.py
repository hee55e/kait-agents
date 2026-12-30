from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import FastAPI

from kait_os_main.startup.boot_profile import mark_boot_checkpoint
from kait_os_main.startup.context_bootstrap import bootstrap_context_builder
from kait_os_main.startup.db_bootstrap import bootstrap_database_schema
from kait_os_main.startup.policy import (
    StartupPolicy,
    _build_startup_policy_payload as _build_startup_policy_payload,
    _enforce_startup_policy,
    build_startup_policy,
)
from kait_os_main.startup.prefetch import consume_domain_discovery, consume_runtime_plugin_discovery
from kait_os_main.startup.browser_connector_startup import start_browser_connector_hub
from kait_os_main.startup.shutdown_sequence import run_shutdown_sequence


async def _register_triggers_for_instances(*, ai_instances: list[Any], trigger_loader: Any, logger) -> tuple[int, list[dict[str, str]]]:
    total_triggers = 0
    failed_ai_instances: list[dict[str, str]] = []

    for ai_instance in ai_instances:
        ai_instance_id = getattr(ai_instance, "ai_instance_id", None)
        try:
            registered = await trigger_loader.load_triggers_for_instance(ai_instance)
            total_triggers += len(registered)
        except Exception as exc:  # pragma: no cover - exercised via contract tests
            failed_ai_instances.append(
                {
                    "ai_instance_id": str(ai_instance_id) if ai_instance_id is not None else "unknown",
                    "error_type": exc.__class__.__name__,
                    "error": str(exc),
                }
            )
            logger.exception("❌ Trigger registration failed for AI %s", ai_instance_id)

    return total_triggers, failed_ai_instances


def _mark_deferred_startup_pending(app: FastAPI, *names: str) -> None:
    for name in names:
        app.state.startup_results[name] = {
            "status": "deferred_pending",
            "deferred": True,
        }


async def _start_db_pool_manager(app: FastAPI, logger, mark_startup) -> None:
    try:
        from kait_os_main.services.db.connection_pool import get_db_manager

        db_manager = get_db_manager()
        db_pool_start = time.perf_counter()
        await db_manager.start_cleanup_task()
        mark_startup("db_pool_manager", True, started_at=db_pool_start)
        logger.info("✅ DB connection pool manager initialized")
    except Exception as exc:
        mark_startup("db_pool_manager", False, error=exc)
        logger.error("❌ DB pool manager initialization failed: %s", exc)


async def _start_rate_limiter(app: FastAPI, logger, mark_startup) -> None:
    try:
        from kait_os_main.services.system.rate_limiter import get_rate_limiter

        rate_limiter = get_rate_limiter()
        rate_limiter_start = time.perf_counter()
        await rate_limiter.start_cleanup_task()
        mark_startup("rate_limiter", True, started_at=rate_limiter_start)
        logger.info("✅ Rate limiter initialized")
    except Exception as exc:
        mark_startup("rate_limiter", False, error=exc)
        logger.error("❌ Rate limiter initialization failed: %s", exc)


async def _start_viewport_browser_cleanup(app: FastAPI, logger, mark_startup) -> None:
    try:
        from kait_os_main.core.viewport.manager import get_viewport_manager

        cleanup_start = time.perf_counter()
        manager = get_viewport_manager()
        manager.start_browser_ttl_sweeper()
        app.state.viewport_manager = manager
        mark_startup("viewport_browser_cleanup", True, started_at=cleanup_start)
        logger.info("✅ Viewport detached-browser cleanup initialized")
    except Exception as exc:
        mark_startup("viewport_browser_cleanup", False, error=exc)
        logger.error("❌ Viewport browser cleanup initialization failed: %s", exc)


async def _warm_rag_scope_settings(logger, mark_startup) -> None:
    """Load stored per-scope RAG settings into the process cache.

    The switches read a synchronous cache on hot paths, so without this the first
    turn save after a restart would resolve to the global default until something
    happened to refresh. Warming once at startup makes a restarted process agree
    with what the Owner configured instead of briefly disagreeing with it.

    A failure here is not fatal: the cache falls back to the global default, which
    is the pre-existing behaviour, so a missing table or an unreachable database
    must not stop the backend from starting.
    """
    try:
        from kait_os_main.core.embedding_direct import scope_settings

        warm_start = time.perf_counter()
        cached = await scope_settings.refresh_from_db()
        mark_startup("rag_scope_settings", True, started_at=warm_start)
        logger.info("✅ RAG scope settings warmed (%d rows)", cached)
    except Exception as exc:
        mark_startup("rag_scope_settings", False, error=exc)
        logger.warning("⚠️ RAG scope settings warm skipped: %s", exc)


async def _start_state_event_channel(app: FastAPI, logger, mark_startup) -> None:
    try:
        from kait_os_main.core.common.state_emitter import set_global_channel
        from kait_os_main.services.events.state_event_channel import init_state_event_channel

        state_channel_start = time.perf_counter()
        state_channel = await init_state_event_channel()
        set_global_channel(state_channel)
        app.state.state_event_channel = state_channel
        mark_startup("state_event_channel", True, started_at=state_channel_start)
        logger.info("✅ State Event Channel initialized (Organic Sync)")
    except Exception as exc:
        mark_startup("state_event_channel", False, error=exc)
        logger.error("❌ State Event Channel initialization failed: %s", exc)


def _should_prewarm_llm_provider_registry() -> bool:
    return os.getenv("KAIT_PREWARM_LLM_PROVIDER_REGISTRY", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


async def _prewarm_llm_provider_registry(logger, mark_startup) -> None:
    """Pay provider discovery/import cost before the first production request."""

    started_at = time.perf_counter()
    try:
        from kait_os_main.core.llm_direct.providers.registry import get_provider_registry

        # Provider modules may create process-global registries/context objects
        # while importing. Initialize them on the runtime owner thread before
        # the server is ready; the explicit production gate makes the blocking
        # startup cost intentional rather than a first-request surprise.
        registry = get_provider_registry()
        provider_count = len(registry.list_types())
        mark_startup("llm_provider_registry", True, started_at=started_at)
        logger.info("✅ LLM provider registry prewarmed (%s providers)", provider_count)
    except Exception as exc:
        mark_startup("llm_provider_registry", False, error=exc, started_at=started_at)
        logger.error("❌ LLM provider registry prewarm failed: %s", exc)


async def _start_database_schema(
    app: FastAPI,
    logger,
    mark_startup,
    *,
    managed_restart_binding: Any | None = None,
) -> None:
    db_schema_bootstrap_start = time.perf_counter()
    try:
        if managed_restart_binding is None:
            evidence = await bootstrap_database_schema(logger)
        else:
            evidence = await bootstrap_database_schema(
                logger,
                managed_restart_binding=managed_restart_binding,
            )
        app.state.database_bootstrap_evidence = evidence
        mark_startup("database_schema_bootstrap", True, started_at=db_schema_bootstrap_start)
        app.state.startup_results["database_schema_bootstrap"]["evidence"] = evidence
    except Exception as exc:
        app.state.database_bootstrap_evidence = None
        mark_startup("database_schema_bootstrap", False, error=exc, started_at=db_schema_bootstrap_start)
        logger.error("❌ Local database schema bootstrap failed: %s", exc)
        if managed_restart_binding is not None:
            raise


async def _record_managed_restart_backend_readiness(
    app: FastAPI,
    logger,
    mark_startup,
    *,
    managed_restart_binding: Any | None,
) -> None:
    if managed_restart_binding is None:
        return
    started_at = time.perf_counter()
    try:
        from kait_os_main.services.execution.managed_restart_runtime_contract import (
            record_managed_restart_component,
        )
        from kait_os_main.services.execution.process_identity import get_process_generation

        bootstrap_evidence = getattr(app.state, "database_bootstrap_evidence", None)
        if not isinstance(bootstrap_evidence, dict) or bootstrap_evidence.get("ready") is not True:
            raise RuntimeError("managed restart database bootstrap evidence is missing")
        receipt = await record_managed_restart_component(
            managed_restart_binding,
            component="backend",
            actual_process_generation=get_process_generation(),
            detail={
                "database_bootstrap": bootstrap_evidence,
                "startup_policy": getattr(app.state, "startup_policy", {}),
            },
        )
        mark_startup("managed_restart_backend_readiness", True, started_at=started_at)
        app.state.startup_results["managed_restart_backend_readiness"]["receipt"] = receipt
        logger.info("Managed restart backend readiness evidence recorded")
    except Exception as exc:
        mark_startup(
            "managed_restart_backend_readiness",
            False,
            error=exc,
            started_at=started_at,
        )
        logger.error("Managed restart backend readiness evidence failed: %s", exc)
        raise


async def _settle_pre_dispatch_aborted_restart(app: FastAPI, logger, mark_startup) -> None:
    """Release a fence left by a restart that provably never dispatched.

    Runs before anything needs execution admission, because a leftover
    ``verification_required`` fence blocks every new execution -- including the turn
    that would otherwise ask for the manual recovery (2026-12-02).
    """

    started_at = time.perf_counter()
    try:
        from kait_os_main.tools.handlers.admin.ops import (
            _recover_pre_dispatch_aborted_restarts_on_startup,
        )

        settlement = await _recover_pre_dispatch_aborted_restarts_on_startup()
        mark_startup("managed_restart_pre_dispatch_settlement", True, started_at=started_at)
        app.state.startup_results["managed_restart_pre_dispatch_settlement"].update(
            settlement
        )
        if settlement.get("recovered"):
            logger.warning(
                "Settled %s pre-dispatch aborted managed restart(s); restart fence released",
                settlement.get("recovered"),
            )
        elif settlement.get("failed"):
            logger.error(
                "Pre-dispatch aborted managed restart could not be proven; fence remains"
            )
    except Exception as exc:
        mark_startup("managed_restart_pre_dispatch_settlement", False, error=exc, started_at=started_at)
        logger.error("Managed restart pre-dispatch settlement failed: %s", exc)


async def _observe_managed_restart_handoff(app: FastAPI, logger, mark_startup) -> None:
    started_at = time.perf_counter()
    try:
        from kait_os_main.tools.handlers.admin.ops import _observe_deferred_restart_operations_on_startup

        observed_count = _observe_deferred_restart_operations_on_startup(current_pid=os.getpid())
        mark_startup("managed_restart_handoff", True, started_at=started_at)
        app.state.startup_results["managed_restart_handoff"]["observed_count"] = int(observed_count)
        app.state.startup_results["managed_restart_handoff"]["completion_gate"] = "restart_reconcile_incomplete"
        if observed_count:
            logger.info("Managed restart successor observed for %s operation(s); reconciliation remains required", observed_count)
    except Exception as exc:
        mark_startup("managed_restart_handoff", False, error=exc, started_at=started_at)
        logger.error("Managed restart handoff observation failed: %s", exc)


async def _recover_expired_executions(app: FastAPI, logger, mark_startup) -> None:
    started_at = time.perf_counter()
    try:
        from kait_os_main.services.execution.startup_recovery import recover_startup_executions

        report = await recover_startup_executions(actor_component="api")
        recovery_errors = list(report.get("errors") or [])
        worker_fact_reconciliation: dict[str, Any]
        try:
            from kait_os_main.services.execution.restart_worker_fact_reconciliation import (
                reconcile_restart_interrupted_delegated_worker_facts,
            )

            worker_fact_reconciliation = (
                await reconcile_restart_interrupted_delegated_worker_facts()
            )
        except Exception as reconciliation_exc:
            worker_fact_reconciliation = {
                "errors": [
                    {
                        "error": str(reconciliation_exc),
                        "error_type": type(reconciliation_exc).__name__,
                    }
                ]
            }
            logger.exception(
                "Restart-interrupted worker_fact reconciliation failed after execution recovery: %s",
                reconciliation_exc,
            )
        report["restart_interrupted_worker_fact_reconciliation"] = worker_fact_reconciliation
        delegation_queue_launch_reconciliation: dict[str, Any]
        try:
            from kait_os_main.services.execution.delegation_queue import (
                reconcile_delegation_queue_launches,
            )

            delegation_queue_launch_reconciliation = await reconcile_delegation_queue_launches()
        except Exception as queue_reconciliation_exc:
            delegation_queue_launch_reconciliation = {
                "errors": [
                    {
                        "error": str(queue_reconciliation_exc),
                        "error_type": type(queue_reconciliation_exc).__name__,
                    }
                ]
            }
            logger.exception(
                "Delegation queue launch reconciliation failed after execution recovery: %s",
                queue_reconciliation_exc,
            )
        report["delegation_queue_launch_reconciliation"] = delegation_queue_launch_reconciliation
        mark_startup(
            "execution_startup_recovery",
            not recovery_errors,
            error=RuntimeError(f"{len(recovery_errors)} execution recovery failures") if recovery_errors else None,
            started_at=started_at,
        )
        app.state.startup_results["execution_startup_recovery"].update(report)
        app.state.startup_results[
            "restart_interrupted_worker_fact_reconciliation"
        ] = worker_fact_reconciliation
        log_method = logger.error if recovery_errors else logger.info
        hold_inventory = report.get("hold_inventory") or {}
        log_method(
            "Execution startup recovery complete: candidates=%s claimed=%s continuations=%s "
            "new_holds=%s active_holds=%s hold_reasons=%s hold_categories=%s enqueued=%s",
            report.get("candidate_count", 0),
            report.get("claimed_count", 0),
            report.get("continuation_count", 0),
            report.get("hold_count", 0),
            hold_inventory.get("active_count", 0),
            hold_inventory.get("reason_counts", {}),
            hold_inventory.get("category_counts", {}),
            report.get("enqueued_count", 0),
        )
    except Exception as exc:
        mark_startup("execution_startup_recovery", False, error=exc, started_at=started_at)
        logger.exception("Execution startup recovery failed: %s", exc)


async def _recover_after_managed_restart_completion(
    app: FastAPI,
    logger,
    mark_startup,
    *,
    managed_restart_binding,
    timeout_seconds: float = 240.0,
) -> None:
    """Defer ordinary recovery until the successor operation opens admission."""

    try:
        from kait_os_main.services.execution.managed_restart_runtime_contract import (
            verify_managed_restart_operation,
        )

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            verification = await verify_managed_restart_operation(managed_restart_binding)
            if str(verification.get("status") or "") == "completed":
                caller_execution_id = str(
                    verification.get("caller_execution_id") or ""
                ).strip()
                if caller_execution_id:
                    from kait_os_main.services.execution.startup_recovery import (
                        recover_managed_restart_caller_execution,
                    )

                    caller_report = await recover_managed_restart_caller_execution(
                        actor_component="managed-restart-successor",
                        source_execution_id=UUID(caller_execution_id),
                        managed_restart_operation_id=UUID(
                            str(verification.get("operation_id") or "")
                        ),
                    )
                    app.state.startup_results[
                        "managed_restart_caller_recovery"
                    ] = caller_report
                    if caller_report.get("errors"):
                        raise RuntimeError(
                            "managed restart caller recovery failed after operation completion"
                        )
                await _recover_expired_executions(app, logger, mark_startup)
                return
            await asyncio.sleep(0.25)
        raise TimeoutError("managed restart completion was not observed before recovery timeout")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        mark_startup("execution_startup_recovery", False, error=exc)
        logger.exception("Managed-restart deferred execution recovery failed: %s", exc)


async def _resume_messenger_polling(app: FastAPI, logger, mark_startup) -> None:
    try:
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

        polling_start = time.perf_counter()
        async with AsyncSessionLocal() as db:
            handler = get_messenger_handler()
            resumed = await handler.resume_runtime_channels(db)
        mark_startup("messenger_polling", True, started_at=polling_start)
        logger.info("✅ Messenger runtime listeners resumed (%s channels)", resumed)
    except Exception as exc:
        mark_startup("messenger_polling", False, error=exc)
        logger.error("❌ Messenger runtime listener resume failed: %s", exc)


def _should_start_trigger_system_in_process() -> tuple[bool, str | None]:
    """Return whether this process owns persisted trigger runtime rehydration."""

    from kait_os_main.services.events.trigger_loader_service import should_register_trigger_runtime_in_process

    return should_register_trigger_runtime_in_process()


async def _start_trigger_system(app: FastAPI, logger, mark_startup) -> None:
    trigger_start = time.perf_counter()
    owns_trigger_runtime, skip_reason = _should_start_trigger_system_in_process()
    if not owns_trigger_runtime:
        mark_startup("trigger_system", True, started_at=trigger_start)
        app.state.startup_results["trigger_system"]["status"] = "skipped_non_trigger_owner"
        app.state.startup_results["trigger_system"]["registered_triggers"] = 0
        app.state.startup_results["trigger_system"]["reason"] = skip_reason or "non_trigger_owner_process"
        logger.info("Trigger system startup skipped in non-owner process (%s)", skip_reason or "non_trigger_owner_process")
        return

    try:
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.services.events.trigger_loader_service import (
            TriggerLoaderService,
            set_trigger_loader_service,
        )

        trigger_loader = TriggerLoaderService()
        set_trigger_loader_service(trigger_loader)

        async with AsyncSessionLocal() as db:
            ai_instances = await crud_cognitive_architecture.list_all_ai_instances(db)
            total_triggers, failed_ai_instances = await _register_triggers_for_instances(
                ai_instances=ai_instances,
                trigger_loader=trigger_loader,
                logger=logger,
            )
        if failed_ai_instances:
            mark_startup(
                "trigger_system",
                False,
                error=RuntimeError(f"{len(failed_ai_instances)} AI trigger registrations failed"),
                started_at=trigger_start,
            )
            app.state.startup_results["trigger_system"]["registered_triggers"] = total_triggers
            app.state.startup_results["trigger_system"]["failed_ai_instances"] = failed_ai_instances
            logger.error(
                "❌ Trigger system initialized with partial failures (%s triggers registered, %s AI instances failed)",
                total_triggers,
                len(failed_ai_instances),
            )
            return

        runtime_reload_listener_started = trigger_loader.start_runtime_reload_listener()
        mark_startup("trigger_system", True, started_at=trigger_start)
        app.state.startup_results["trigger_system"]["registered_triggers"] = total_triggers
        app.state.startup_results["trigger_system"]["runtime_reload_listener"] = runtime_reload_listener_started
        logger.info("✅ Trigger system initialized (%s triggers registered)", total_triggers)
    except Exception as exc:
        mark_startup("trigger_system", False, error=exc, started_at=trigger_start)
        logger.error("❌ Trigger system initialization failed: %s", exc)


async def _start_token_refresh_scheduler(app: FastAPI, logger, mark_startup) -> None:
    started_at = time.perf_counter()
    try:
        from kait_os_main.services.connector_handlers.token_refresh_scheduler import start_token_refresh_scheduler

        await start_token_refresh_scheduler()
        logger.info("✅ Token refresh scheduler started")
        mark_startup("token_refresh_scheduler", True, started_at=started_at)
    except Exception as exc:
        mark_startup("token_refresh_scheduler", False, error=exc, started_at=started_at)
        logger.error("❌ Token refresh scheduler initialization failed: %s", exc)



async def _start_gmail_scheduler(app: FastAPI, logger, mark_startup) -> None:
    started_at = time.perf_counter()
    try:
        from kait_os_main.services.gmail.scheduler import start_gmail_scheduler

        result = await start_gmail_scheduler()
        mark_startup("gmail_scheduler", True, started_at=started_at)
        entry = app.state.startup_results["gmail_scheduler"]
        entry["status"] = str(result.get("status") or "started")
        if result.get("reason"):
            entry["reason"] = str(result["reason"])
        if result.get("started"):
            logger.info("✅ Gmail watch scheduler started")
        else:
            logger.info("Gmail watch scheduler not started (%s)", entry["status"])
    except Exception as exc:
        mark_startup("gmail_scheduler", False, error=exc, started_at=started_at)
        logger.error("❌ Gmail watch scheduler initialization failed: %s", exc)


async def _start_runtime_plugin_watch_service(app: FastAPI, logger, startup_policy: StartupPolicy, mark_startup) -> None:
    started_at = time.perf_counter()
    if not startup_policy.runtime_plugin_watch_enabled:
        app.state.runtime_plugin_watch_service = None
        mark_startup("runtime_plugin_watch_service", True, started_at=started_at)
        app.state.startup_results["runtime_plugin_watch_service"]["status"] = "disabled"
        logger.info("Runtime plugin watch service disabled by policy")
        return

    try:
        from kait_os_main.core.plugins.runtime_watch_service import PluginRuntimeWatchService

        watch_service = PluginRuntimeWatchService(app=app, logger=logger)
        watched_roots = watch_service.start()
        app.state.runtime_plugin_watch_service = watch_service
        mark_startup("runtime_plugin_watch_service", True, started_at=started_at)
        app.state.startup_results["runtime_plugin_watch_service"]["watched_roots"] = [
            str(root) for root in watched_roots
        ]
        if watched_roots:
            logger.info("✅ Runtime plugin watch service started (%d roots)", len(watched_roots))
        else:
            logger.info("ℹ️ Runtime plugin watch service idle (no existing runtime roots)")
    except Exception as exc:
        mark_startup("runtime_plugin_watch_service", False, error=exc, started_at=started_at)
        logger.error("❌ Runtime plugin watch service initialization failed: %s", exc)


async def _prewarm_shared_ssl_context(logger, mark_startup) -> None:
    """공유 SSL 컨텍스트(CA 번들 로드 ~1s)를 첫 LLM 호출 전에 워커 스레드에서 데운다.

    미리 데우지 않으면 프로세스 첫 LLM 클라이언트 생성이 이벤트루프 위에서
    CA 로드를 지불해 첫 턴 스트림이 그만큼 멈춘다 (2026-07-18 py-spy 실측).
    """
    started_at = time.perf_counter()
    try:
        from kait_os_main.core.llm_direct.utils.runtime.shared_ssl import shared_verify_context

        await asyncio.to_thread(shared_verify_context)
        mark_startup("shared_ssl_context_prewarm", True, started_at=started_at)
        logger.info("✅ Shared SSL verify context prewarmed")
    except Exception as exc:
        mark_startup("shared_ssl_context_prewarm", False, error=exc, started_at=started_at)
        logger.error("❌ Shared SSL context prewarm failed: %s", exc)


async def _run_runtime_artifact_cleanup(logger, mark_startup) -> None:
    """Enforce `.kait-runtime` retention budgets on every engine start.

    The launcher runs this when it boots KAIT, but an engine started any other
    way (`python -m kait_os_main.run`, IDE run config) never reached it, so the
    configured retention days and size budgets went unenforced and artifacts grew
    without bound. Runs deferred and off the event loop; never fails startup.
    """
    started_at = time.perf_counter()
    try:
        from kait_os_main.core.config import Config

        if not getattr(Config, "RUNTIME_ARTIFACT_CLEANUP_ENABLED", False):
            mark_startup("runtime_artifact_cleanup", True, started_at=started_at)
            logger.info("ℹ️ Runtime artifact cleanup disabled by configuration")
            return

        from kait_os_main.services.runtime.artifact_cleanup import (
            build_runtime_artifact_cleanup_policy,
            cleanup_runtime_artifacts,
        )

        # Resolve from the package location: the engine's working directory is
        # not guaranteed to be the repository root.
        repo_root = os.getenv("KAIT_ROOT") or Path(__file__).resolve().parents[2]
        policy = build_runtime_artifact_cleanup_policy(root=repo_root, dry_run=False)
        report = await asyncio.to_thread(cleanup_runtime_artifacts, policy)
        mark_startup("runtime_artifact_cleanup", True, started_at=started_at)
        logger.info(
            "✅ Runtime artifact cleanup: deleted=%s freed_mb=%.1f",
            report.get("total_deleted_count", 0),
            int(report.get("total_freed_bytes") or 0) / 1024 / 1024,
        )
    except Exception as exc:
        mark_startup("runtime_artifact_cleanup", False, error=exc)
        logger.error("❌ Runtime artifact cleanup failed: %s", exc)


async def _run_projection_self_heal_startup(app: FastAPI, logger, mark_startup) -> None:
    """Heal the dashboard's materialized projections once after first-ready.

    A deploy that changed a projection vocabulary — or previously ran a process
    without the write hooks — leaves stale-stamped rows that silently degrade
    the dashboard (metadata fallback / base-rate pricing) until repaired. This
    is the deploy-time repair; the graph worker's hourly cron covers staleness
    produced while processes keep running. Deferred per the startup pruning
    contract: not first-ready work, and it must never fail startup — the
    service captures every per-projection failure inside the report, so a
    failed check here means the pass itself could not run at all.
    """
    started_at = time.perf_counter()
    try:
        from kait_os_main.core.config import Config

        if not getattr(Config, "PROJECTION_SELF_HEAL_ENABLED", False):
            mark_startup("projection_self_heal", True, started_at=started_at)
            app.state.startup_results["projection_self_heal"]["status"] = "disabled"
            logger.info("ℹ️ Projection self-heal disabled by configuration")
            return

        from kait_os_main.services.system.projection_self_heal import run_projection_self_heal

        report = await run_projection_self_heal(trigger="startup-deferred")
        mark_startup("projection_self_heal", True, started_at=started_at)
        entry = app.state.startup_results["projection_self_heal"]
        entry["lock"] = report.get("lock")
        entry["pass_error"] = report.get("error")
        entry["projections"] = {
            name: {
                key: projection.get(key)
                for key in (
                    "status",
                    "stale_rows",
                    "healed_rows",
                    "remaining_stale_rows",
                    "writer_version_conflict",
                    "active_stale_writer",
                    "vacuum",
                    "error",
                )
            }
            for name, projection in (report.get("projections") or {}).items()
        }
    except Exception as exc:
        mark_startup("projection_self_heal", False, error=exc)
        logger.error("❌ Projection self-heal startup pass failed: %s", exc)


async def _run_deferred_startup(app: FastAPI, logger, startup_policy: StartupPolicy, mark_startup) -> None:
    tasks = [
        _prewarm_shared_ssl_context(logger, mark_startup),
        _start_trigger_system(app, logger, mark_startup),
        _start_token_refresh_scheduler(app, logger, mark_startup),

        _start_gmail_scheduler(app, logger, mark_startup),
        _run_runtime_artifact_cleanup(logger, mark_startup),
        _run_projection_self_heal_startup(app, logger, mark_startup),
        start_browser_connector_hub(app, logger, mark_startup),
    ]
    if getattr(startup_policy, "runtime_plugin_watch_enabled", True):
        tasks.append(_start_runtime_plugin_watch_service(app, logger, startup_policy, mark_startup))
    await asyncio.gather(*tasks)


async def _sleep_before_deferred_startup(delay_seconds: float) -> None:
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)


async def _run_deferred_startup_after_grace(
    app: FastAPI,
    logger,
    startup_policy: StartupPolicy,
    mark_startup,
) -> None:
    delay_seconds = float(getattr(startup_policy, "deferred_startup_grace_seconds", 0.0) or 0.0)
    if delay_seconds > 0:
        logger.info(
            "Deferred startup delayed %.2fs after first-ready to protect first-request latency",
            delay_seconds,
        )
    await _sleep_before_deferred_startup(delay_seconds)
    await _run_deferred_startup(app, logger, startup_policy, mark_startup)


async def _cancel_deferred_startup_task(app: FastAPI, logger) -> None:
    task = getattr(app.state, "deferred_startup_task", None)
    if task is None:
        return
    if task.done():
        try:
            await task
        except Exception as exc:
            logger.error("Deferred startup task finished with error: %s", exc)
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        logger.info("Deferred startup task cancelled")
    except Exception as exc:
        logger.error("Deferred startup task failed during shutdown: %s", exc)


async def _cancel_execution_startup_recovery_task(app: FastAPI, logger) -> None:
    task = getattr(app.state, "execution_startup_recovery_task", None)
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        logger.info("Post-ready execution startup recovery task cancelled")
    except Exception as exc:
        logger.error("Post-ready execution startup recovery task failed during shutdown: %s", exc)


async def _cancel_execution_lease_tail_task(app: FastAPI, logger) -> None:
    task = getattr(app.state, "execution_lease_tail_task", None)
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        logger.info("Post-ready expired-lease tail re-scan task cancelled")
    except Exception as exc:
        logger.error("Post-ready expired-lease tail re-scan task failed during shutdown: %s", exc)


EXPIRED_LEASE_TAIL_DEFAULT_MAX_WAIT_SECONDS = 180.0
EXPIRED_LEASE_TAIL_DEFAULT_POLL_SECONDS = 1.0
EXPIRED_LEASE_TAIL_DEFAULT_MAX_ROUNDS = 4


def _expired_lease_tail_enabled() -> bool:
    from kait_os_main.core.common.env_flags import is_truthy_env_var

    return is_truthy_env_var("KAIT_EXPIRED_LEASE_TAIL_RESCAN_ENABLED", default="true")


def _expired_lease_tail_local_backend_owned() -> bool:
    """Only the in-process (client_local) backend lacks the ARQ minutely cron."""

    from kait_os_main.core.common.enums import ExecutionBackend
    from kait_os_main.core.execution.backend_resolver import resolve_execution_backend

    return resolve_execution_backend() == ExecutionBackend.LOCAL


def _as_aware_utc(value):
    from datetime import UTC

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def _pending_foreign_lease_deadline(session_factory=None) -> tuple[int, Any]:
    """Return (candidate_count, earliest lease expiry) for foreign RUNNING rows."""

    from kait_os_main.services.execution import execution_recovery
    from kait_os_main.services.execution.process_identity import build_execution_process_identity

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    identity = build_execution_process_identity(component="startup-recovery:api")
    async with session_factory() as db:
        rows = await execution_recovery.list_foreign_running_lease_candidates(
            db,
            process_generation=identity.process_generation,
            limit=100,
        )
    expiries = [_as_aware_utc(getattr(row, "lease_expires_at", None)) for row in rows]
    expiries = [expiry for expiry in expiries if expiry is not None]
    # A long or renewed lease must not hide a shorter one inside the window.
    return len(rows), (min(expiries) if expiries else None)


async def _run_expired_lease_tail_rescan(
    app: FastAPI,
    logger,
    *,
    startup_task=None,
    session_factory=None,
    enqueue_execution=None,
) -> None:
    """Bounded post-ready re-scan for predecessor leases still live at boot.

    The post-ready startup recovery runs once. When the predecessor died shortly
    before this process booted, its lease can still be live at that instant, so
    the expired scan correctly finds nothing and the row stays RUNNING after the
    lease expires. ARQ deployments already have the minutely graph-worker cron;
    the in-process (client_local) backend has no such owner. This tail waits for
    the initial pass, then re-runs only the expired-lease scan after the
    outstanding lease expires, a bounded number of rounds, and never repeats the
    full startup side effects.
    """

    from datetime import UTC, datetime

    from kait_os_main.core.common.env_flags import env_float, env_int

    report: dict[str, Any] = {"status": "skipped", "rounds": 0, "scans": []}
    try:
        if not _expired_lease_tail_enabled():
            report["status"] = "disabled"
            return
        if not _expired_lease_tail_local_backend_owned():
            report["status"] = "external_periodic_owner"
            return
        if startup_task is not None:
            try:
                await startup_task
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        max_wait = env_float(
            "KAIT_EXPIRED_LEASE_TAIL_MAX_WAIT_SECONDS",
            EXPIRED_LEASE_TAIL_DEFAULT_MAX_WAIT_SECONDS,
            minimum=0.0,
        )
        poll = env_float(
            "KAIT_EXPIRED_LEASE_TAIL_POLL_SECONDS",
            EXPIRED_LEASE_TAIL_DEFAULT_POLL_SECONDS,
            minimum=0.05,
        )
        max_rounds = env_int(
            "KAIT_EXPIRED_LEASE_TAIL_MAX_ROUNDS",
            EXPIRED_LEASE_TAIL_DEFAULT_MAX_ROUNDS,
            minimum=1,
        )
        deadline = time.monotonic() + max_wait
        report["status"] = "running"

        for round_index in range(max_rounds):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                report["status"] = "deadline_reached"
                break
            try:
                candidate_count, earliest_expiry = await _pending_foreign_lease_deadline(
                    session_factory
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Expired lease tail candidate probe failed: %s", exc)
                report["status"] = "probe_failed"
                break
            if candidate_count == 0:
                report["status"] = "clear"
                break
            wait_seconds = 0.0
            if earliest_expiry is not None:
                wait_seconds = max(
                    0.0,
                    (earliest_expiry - datetime.now(UTC)).total_seconds(),
                ) + 0.25
            if wait_seconds > 0:
                if wait_seconds >= remaining:
                    # The lease outlives this bounded tail; leave it to the next
                    # boot or periodic owner instead of waiting unbounded.
                    report["status"] = "lease_outlives_tail_window"
                    break
                await asyncio.sleep(wait_seconds)
            from kait_os_main.services.execution.startup_recovery import (
                recover_expired_lease_tail,
            )

            scan = await recover_expired_lease_tail(
                actor_component="api",
                session_factory=session_factory,
                enqueue_execution=enqueue_execution,
            )
            report["rounds"] = round_index + 1
            report["scans"].append(scan)
            if scan.get("deferred"):
                report["status"] = "deferred"
                break
            if int(scan.get("candidate_count") or 0) == 0:
                report["status"] = "clear"
                break
            if int(scan.get("claimed_count") or 0) > 0:
                # The claimed row is terminalized; re-probe for any remaining
                # foreign lease, but never spin faster than the poll interval.
                if poll > 0:
                    await asyncio.sleep(min(poll, max(0.0, deadline - time.monotonic())))
        else:
            report["status"] = "rounds_exhausted"
    except asyncio.CancelledError:
        report["status"] = "cancelled"
        raise
    finally:
        app.state.expired_lease_tail_report = report
        if report.get("scans"):
            last = report["scans"][-1]
            logger.info(
                "Expired lease tail re-scan finished: status=%s rounds=%s candidates=%s "
                "claimed=%s continuations=%s enqueued=%s",
                report.get("status"),
                report.get("rounds"),
                last.get("candidate_count", 0),
                last.get("claimed_count", 0),
                last.get("continuation_count", 0),
                last.get("enqueued_count", 0),
            )


async def _cancel_managed_restart_recovery_task(app: FastAPI, logger) -> None:
    task = getattr(app.state, "managed_restart_recovery_task", None)
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        logger.info("Managed-restart deferred recovery task cancelled")
    except Exception as exc:
        logger.error("Managed-restart deferred recovery task failed during shutdown: %s", exc)


async def _start_direct_approval_retention(app: FastAPI, logger) -> None:
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
    if get_active_capability_profile().name != 'client_local':
        return
    from kait_os_main.services.tools.direct_tool_approval import DirectToolApprovalStore, run_direct_approval_retention
    store = DirectToolApprovalStore()
    # First bounded pass follows schema readiness, even in minimal startup mode.
    report = await asyncio.wait_for(store.sweep(), timeout=10)
    logger.info('direct_approval_retention_start expired=%s deleted=%s', report['expired'], report['deleted'])
    app.state.direct_approval_retention_task = asyncio.create_task(
        run_direct_approval_retention(store, logger), name='direct-approval-retention',
    )


async def _stop_direct_approval_retention(app: FastAPI) -> None:
    task = getattr(app.state, 'direct_approval_retention_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        app.state.direct_approval_retention_task = None


async def _start_park_watcher(app: FastAPI, logger) -> None:
    """Start the server-side observer that lets a park wake up on its own.

    No capability gate: the owner opened park to every AI and asked that abuse be
    controlled by logging and deadlines rather than by restricting the surface.
    Without this task a park whose resumer is a person has no evidence producer
    at all, so the wait would never end.
    """
    from kait_os_main.services.execution.park_watcher import ParkWatcher

    watcher = ParkWatcher(logger=logger)
    app.state.park_watcher = watcher
    app.state.park_watcher_task = asyncio.create_task(
        watcher.run(), name='park-watcher',
    )
    logger.info('park_watcher_started')


async def _stop_park_watcher(app: FastAPI) -> None:
    task = getattr(app.state, 'park_watcher_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        app.state.park_watcher_task = None


async def _shutdown_lifespan_resources(app: FastAPI, logger) -> None:
    from kait_os_main.services.runtime import (
        resolve_inprocess_task_cancel_timeout,
        resolve_lifespan_shutdown_step_timeout,
        resolve_shutdown_interrupt_drain_timeout,
    )

    shutdown_step_timeout = resolve_lifespan_shutdown_step_timeout()
    shutdown_interrupt_drain_timeout = resolve_shutdown_interrupt_drain_timeout()
    inprocess_cancel_timeout = resolve_inprocess_task_cancel_timeout()

    await _stop_park_watcher(app)
    await _stop_direct_approval_retention(app)
    await _cancel_deferred_startup_task(app, logger)
    await _cancel_execution_lease_tail_task(app, logger)
    await _cancel_execution_startup_recovery_task(app, logger)
    await _cancel_managed_restart_recovery_task(app, logger)
    await run_shutdown_sequence(
        app=app,
        logger=logger,
        shutdown_step_timeout=shutdown_step_timeout,
        shutdown_interrupt_drain_timeout=shutdown_interrupt_drain_timeout,
        inprocess_cancel_timeout=inprocess_cancel_timeout,
    )


def build_lifespan(logger, startup_policy: StartupPolicy | None = None):
    startup_policy = startup_policy or build_startup_policy()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        mark_boot_checkpoint("lifespan.start", once=True)
        logger.info("KAIT AI OS starting up...")
        app.state.startup_results = {}
        app.state.runtime_plugin_watch_service = None
        app.state.deferred_startup_task = None
        app.state.execution_startup_recovery_task = None
        app.state.execution_lease_tail_task = None
        app.state.managed_restart_recovery_task = None
        app.state.database_bootstrap_evidence = None
        app.state.direct_approval_retention_task = None
        app.state.park_watcher_task = None
        app.state.park_watcher = None
        from kait_os_main.services.execution.managed_restart_runtime_contract import (
            parse_managed_restart_runtime_environment,
        )

        managed_restart_binding = parse_managed_restart_runtime_environment()
        app.state.managed_restart_runtime_binding = (
            managed_restart_binding.to_payload() if managed_restart_binding is not None else None
        )

        def _mark_startup(name: str, ok: bool, error: Exception | None = None, started_at: float | None = None):
            duration_ms = None
            if started_at is not None:
                duration_ms = round((time.perf_counter() - started_at) * 1000, 2)

            previous_entry = app.state.startup_results.get(name)
            entry = {"ok": ok}
            if isinstance(previous_entry, dict) and previous_entry.get("deferred"):
                entry["deferred"] = True
                entry["status"] = "completed"
            if duration_ms is not None:
                entry["duration_ms"] = duration_ms
            if error:
                entry["error_type"] = error.__class__.__name__
                entry["error"] = str(error)
            app.state.startup_results[name] = entry
            mark_boot_checkpoint(
                f"lifespan.check.{name}",
                {"ok": ok, **({"duration_ms": duration_ms} if duration_ms is not None else {})},
                once=True,
            )

        from kait_os_main.core.context.provider import create_context_builder_instance

        context_builder_create_start = time.perf_counter()
        try:
            app.state.context_builder = create_context_builder_instance()
            mark_boot_checkpoint("lifespan.context_builder.instance_created", once=True)
            logger.debug("ContextBuilder instance created and attached to app.state")
        except Exception as exc:
            _mark_startup("context_builder", False, error=exc, started_at=context_builder_create_start)
            logger.error("❌ ContextBuilder initialization failed: %s", exc)
            raise

        try:
            from kait_os_main.core.plugins.runtime_loader import load_runtime_plugins

            plugin_loader_start = time.perf_counter()
            runtime_plugin_discovery = consume_runtime_plugin_discovery()
            plugin_report = load_runtime_plugins(
                roots=runtime_plugin_discovery["roots"],
                discovered_roots=runtime_plugin_discovery["discovered_roots"],
            )
            app.state.runtime_plugin_report = plugin_report.to_dict()

            plugin_ok = plugin_report.status == "passed"
            _mark_startup("runtime_plugin_loader", plugin_ok, started_at=plugin_loader_start)

            if plugin_ok:
                logger.info(
                    "✅ Runtime plugin loader initialized (plugins=%d, injected_paths=%d)",
                    plugin_report.loaded_plugin_count,
                    plugin_report.injected_path_count,
                )
            else:
                logger.warning(
                    "⚠️ Runtime plugin loader completed with issues "
                    "(errors=%d, warnings=%d, discovered=%d)",
                    plugin_report.error_count,
                    plugin_report.warning_count,
                    plugin_report.plugin_count,
                )
        except Exception as exc:
            _mark_startup("runtime_plugin_loader", False, error=exc)
            logger.error("❌ Runtime plugin loader initialization failed: %s", exc)

        try:
            from kait_os_main.startup.tool_initialization import initialize_tool_system

            tool_system_start = time.perf_counter()
            tool_count = initialize_tool_system()
            _mark_startup("tool_system", True, started_at=tool_system_start)
            logger.debug("Tool system initialized: %s tools", tool_count)
        except Exception as exc:
            _mark_startup("tool_system", False, error=exc)
            logger.error("❌ Tool system initialization failed: %s", exc)

        try:
            from kait_os_main.services.system.domain_loader import load_domains

            domain_start = time.perf_counter()
            domain_discovery = consume_domain_discovery()
            manifests = load_domains(
                base_path=domain_discovery["base_path"],
                manifests=domain_discovery["manifests"],
            )
            if manifests:
                names = ", ".join(m.name for m in manifests)
                logger.info("Found %s Domain%s: %s", len(manifests), "" if len(manifests) == 1 else "s", names)
            else:
                logger.info("Found 0 Domains")
            _mark_startup("domain_loader", True, started_at=domain_start)
        except Exception as exc:
            _mark_startup("domain_loader", False, error=exc)
            logger.error("❌ Domain loader initialization failed: %s", exc)

        if _should_prewarm_llm_provider_registry():
            # Keep the CPU/import peak serialized with the remaining startup
            # checks so it cannot become a hidden first-request spike.
            await _prewarm_llm_provider_registry(logger, _mark_startup)

        try:
            await asyncio.gather(
                _start_db_pool_manager(app, logger, _mark_startup),
                _start_rate_limiter(app, logger, _mark_startup),
                _start_viewport_browser_cleanup(app, logger, _mark_startup),
                _start_state_event_channel(app, logger, _mark_startup),
                _start_database_schema(
                    app,
                    logger,
                    _mark_startup,
                    managed_restart_binding=managed_restart_binding,
                ),
            )
            await _start_direct_approval_retention(app, logger)
            await _start_park_watcher(app, logger)
            # After the schema bootstrap above: the settings table only exists once
            # ``upgrade head`` has run, and warming before it would always miss.
            await _warm_rag_scope_settings(logger, _mark_startup)
            await _settle_pre_dispatch_aborted_restart(app, logger, _mark_startup)
            await _observe_managed_restart_handoff(app, logger, _mark_startup)
            if managed_restart_binding is None:
                _mark_deferred_startup_pending(app, "execution_startup_recovery")
                app.state.startup_results["execution_startup_recovery"].update(
                    {
                        "status": "post_ready_pending",
                        "reason": "removed_from_first_ready_critical_path",
                    }
                )
            else:
                _mark_startup("execution_startup_recovery", True)
                app.state.startup_results["execution_startup_recovery"].update(
                    {
                        "deferred": True,
                        "status": "awaiting_managed_restart_completion",
                        "reason": "managed_restart_operation_fenced",
                    }
                )

            messenger_polling_enabled = getattr(startup_policy, "messenger_polling_startup_enabled", True)
            if messenger_polling_enabled:
                await asyncio.gather(
                    _resume_messenger_polling(app, logger, _mark_startup),
                    bootstrap_context_builder(
                        app=app,
                        logger=logger,
                        startup_policy=startup_policy,
                        mark_startup=_mark_startup,
                    ),
                )
            else:
                _mark_startup("messenger_polling", True)
                app.state.startup_results["messenger_polling"]["status"] = "disabled_by_startup_mode"
                await bootstrap_context_builder(
                    app=app,
                    logger=logger,
                    startup_policy=startup_policy,
                    mark_startup=_mark_startup,
                )

            _enforce_startup_policy(app, logger, startup_policy=startup_policy)
            await _record_managed_restart_backend_readiness(
                app,
                logger,
                _mark_startup,
                managed_restart_binding=managed_restart_binding,
            )
            if managed_restart_binding is not None:
                app.state.managed_restart_recovery_task = asyncio.create_task(
                    _recover_after_managed_restart_completion(
                        app,
                        logger,
                        _mark_startup,
                        managed_restart_binding=managed_restart_binding,
                    ),
                    name="managed-restart-deferred-execution-recovery",
                )
        except BaseException:
            mark_boot_checkpoint("lifespan.startup.rollback.start", once=True)
            logger.exception("Startup failed after runtime acquisition; rolling back started resources")
            try:
                await _shutdown_lifespan_resources(app, logger)
            except BaseException as rollback_exc:
                logger.error("Startup rollback failed without replacing the startup error: %s", rollback_exc)
            mark_boot_checkpoint("lifespan.startup.rollback.complete", once=True)
            raise
        startup_policy_payload = getattr(app.state, "startup_policy", {})
        deferred_startup_names = [
            "shared_ssl_context_prewarm",
            "trigger_system",
            "token_refresh_scheduler",

            "gmail_scheduler",
            "runtime_artifact_cleanup",
            "projection_self_heal",
            "browser_connector_hub",
        ]
        if getattr(startup_policy, "runtime_plugin_watch_enabled", True):
            deferred_startup_names.append("runtime_plugin_watch_service")
        else:
            _mark_startup("runtime_plugin_watch_service", True)
            disabled_status = (
                "disabled_by_startup_mode"
                if getattr(startup_policy, "startup_mode", "full") == "minimal"
                else "disabled"
            )
            app.state.startup_results["runtime_plugin_watch_service"]["status"] = disabled_status
        _mark_deferred_startup_pending(app, *deferred_startup_names)
        app.state.deferred_startup_task = asyncio.create_task(
            _run_deferred_startup_after_grace(app, logger, startup_policy, _mark_startup)
        )

        mark_boot_checkpoint("lifespan.ready", once=True)
        if managed_restart_binding is None:
            app.state.execution_startup_recovery_task = asyncio.create_task(
                _recover_expired_executions(app, logger, _mark_startup),
                name="post-ready-execution-startup-recovery",
            )
            app.state.execution_lease_tail_task = asyncio.create_task(
                _run_expired_lease_tail_rescan(
                    app,
                    logger,
                    startup_task=app.state.execution_startup_recovery_task,
                ),
                name="post-ready-expired-lease-tail-rescan",
            )
        logger.info("KAIT AI OS ready")
        logger.info(
            "Startup diagnostics summary: ok=%s, failed_checks=%s, critical_failures=%s, details=%s",
            startup_policy_payload.get("ok", True),
            startup_policy_payload.get("failed_checks", []),
            startup_policy_payload.get("critical_failures", []),
            app.state.startup_results,
        )

        from kait_os_main.services.execution.owner_login_offer import run_observer

        login_offer_observer = asyncio.create_task(run_observer(), name="owner-login-offer-observer")

        # Hold the system awake only while a runnable execution exists, so an idle
        # sleep timer cannot fire in the middle of a running turn. Released in the
        # finally below so a clean shutdown never pins the host awake.
        from kait_os_main.services.runtime.execution_wake_lock import ExecutionWakeLock

        execution_wake_lock = ExecutionWakeLock()
        app.state.execution_wake_lock = execution_wake_lock
        execution_wake_lock_observer = asyncio.create_task(
            execution_wake_lock.run_observer(), name="execution-wake-lock-observer"
        )
        try:
            yield
        finally:
            login_offer_observer.cancel()
            execution_wake_lock_observer.cancel()
            await asyncio.gather(
                login_offer_observer,
                execution_wake_lock_observer,
                return_exceptions=True,
            )
            execution_wake_lock.release_now()

        mark_boot_checkpoint("lifespan.shutdown.start", once=True)
        logger.info("Shutting down...")
        await _shutdown_lifespan_resources(app, logger)

        logger.info("Shutdown completed.")

    return lifespan
