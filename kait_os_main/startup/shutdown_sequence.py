from __future__ import annotations

import asyncio
from collections.abc import Awaitable


_VIEWPORT_BROWSER_SHUTDOWN_TIMEOUT_SECONDS = 22.0


async def _shutdown_step(
    name: str,
    awaitable: Awaitable[object],
    *,
    logger,
    default_timeout: float | None,
    timeout: float | None = None,
) -> None:
    effective_timeout = default_timeout if timeout is None else timeout
    try:
        await asyncio.wait_for(awaitable, timeout=effective_timeout)
        logger.info("%s stopped", name)
    except TimeoutError:
        logger.warning("%s shutdown timed out after %ss", name, effective_timeout)
    except Exception as exc:
        logger.error("Error stopping %s: %s", name, exc)


async def _shutdown_runtime_plugin_watch_service(
    app,
    logger,
    shutdown_step_timeout,
) -> None:
    try:
        watch_service = getattr(app.state, "runtime_plugin_watch_service", None)
        if watch_service is not None:
            await _shutdown_step(
                "Runtime plugin watch service",
                watch_service.stop(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
    except Exception as exc:
        logger.error("Error stopping runtime plugin watch service: %s", exc)


async def run_shutdown_sequence(
    app,
    logger,
    shutdown_step_timeout,
    shutdown_interrupt_drain_timeout,
    inprocess_cancel_timeout,
) -> None:
    """Run bounded shutdown steps in deterministic order."""
    try:
        try:
            from kait_os_main.services.execution.shutdown_interrupt import (
                interrupt_active_executions_for_backend_shutdown,
            )

            interrupt_result = await interrupt_active_executions_for_backend_shutdown(
                timeout=shutdown_interrupt_drain_timeout,
                log=logger,
            )
            if int(interrupt_result.get("scanned_count", 0) or 0) > 0:
                logger.info("Backend shutdown interrupt result: %s", interrupt_result)
        except Exception as exc:
            logger.error("Error interrupting active executions before shutdown: %s", exc)

        try:
            from kait_os_main.services.execution.execution_backend import cancel_all_inprocess_tasks

            cancelled = await cancel_all_inprocess_tasks(timeout=inprocess_cancel_timeout)
            if cancelled > 0:
                logger.info("Force-cancelled %s remaining in-process execution tasks", cancelled)
        except Exception as exc:
            logger.error("Error cancelling in-process tasks: %s", exc)

        try:
            from kait_os_main.services.execution.journal_writer import (
                wait_for_pending_execution_journal_signal_flushes,
            )

            await _shutdown_step(
                "Execution journal signal flushes",
                wait_for_pending_execution_journal_signal_flushes(timeout=shutdown_step_timeout),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error waiting for execution journal signal flushes: %s", exc)

        gmail_scheduler_terminal = True
        try:
            from kait_os_main.services.gmail.scheduler import stop_gmail_scheduler

            await stop_gmail_scheduler(timeout_seconds=shutdown_step_timeout)
            logger.info("Gmail watch scheduler stopped")
        except Exception as exc:
            gmail_scheduler_terminal = False
            logger.error(
                "Gmail watch scheduler is non-terminal; preserving trigger, event, execution, Redis, and DB dependencies: %s",
                exc,
            )

        try:
            from kait_os_main.services.connector_handlers.token_refresh_scheduler import (
                stop_token_refresh_scheduler,
            )

            await _shutdown_step(
                "Token refresh scheduler",
                stop_token_refresh_scheduler(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping token refresh scheduler: %s", exc)

        try:
            from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

            await _shutdown_step(
                "Messenger runtime listeners",
                get_messenger_handler().stop_runtime_listeners(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping messenger runtime listeners: %s", exc)

        if not gmail_scheduler_terminal:
            await _shutdown_runtime_plugin_watch_service(
                app,
                logger,
                shutdown_step_timeout,
            )
            return

        try:
            from kait_os_main.services.events.trigger_loader_service import close_trigger_loader_service

            await _shutdown_step(
                "Trigger loader service",
                close_trigger_loader_service(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing Trigger loader service: %s", exc)

        try:
            from kait_os_main.services.events.event_channel import close_event_channel

            await _shutdown_step(
                "EventChannel",
                close_event_channel(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing EventChannel: %s", exc)

        try:
            from kait_os_main.services.events.event_bus import close_shared_event_publisher

            await _shutdown_step(
                "Shared event publisher",
                close_shared_event_publisher(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing shared event publisher: %s", exc)

        try:
            from kait_os_main.services.events.state_event_channel import shutdown_state_event_channel

            await _shutdown_step(
                "State Event Channel",
                shutdown_state_event_channel(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing State Event Channel: %s", exc)

        try:
            from kait_os_main.core.execution.hitl_registry import shutdown_hitl_registry

            await _shutdown_step(
                "HITL registry",
                shutdown_hitl_registry(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing HITL registry: %s", exc)

        try:
            from kait_os_main.services.runtime.computer_use_owner_runtime import (
                shutdown_computer_use_owner_runtime,
            )

            await _shutdown_step(
                "Computer Use owner runtime",
                shutdown_computer_use_owner_runtime(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing Computer Use owner runtime: %s", exc)

        try:
            from kait_os_main.tools.handlers.mcp.user_mcp_handler import shutdown_user_mcp_manager

            await _shutdown_step(
                "User MCP manager",
                shutdown_user_mcp_manager(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing User MCP manager: %s", exc)

        try:
            from kait_os_main.modules.link_preview.service import close_link_preview_service

            await _shutdown_step(
                "Link preview service",
                close_link_preview_service(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing link preview service: %s", exc)

        try:
            from kait_os_main.services.system.rate_limiter import get_rate_limiter

            rate_limiter = get_rate_limiter()
            await _shutdown_step(
                "Rate limiter",
                rate_limiter.stop_cleanup_task(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping rate limiter: %s", exc)

        try:
            from kait_os_main.services.terminal.runtime_service import TerminalRuntimeService

            terminal_service = TerminalRuntimeService()
            await _shutdown_step(
                "Terminal runtime service",
                terminal_service.stop(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping terminal service: %s", exc)

        try:
            from kait_os_main.core.viewport.manager import get_viewport_manager

            await _shutdown_step(
                "Viewport detached browser sessions",
                get_viewport_manager().shutdown(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
                timeout=max(
                    float(shutdown_step_timeout or 0),
                    _VIEWPORT_BROWSER_SHUTDOWN_TIMEOUT_SECONDS,
                ),
            )
        except Exception as exc:
            logger.error("Error stopping viewport browser sessions: %s", exc)

        try:
            from kait_os_main.services.browser.connector_hub_runtime import shutdown_connector_hub

            # After the viewport sessions: paired browsers hear 1001 (KAIT is going away), keep
            # their KAIT windows resting, and reconnect when KAIT comes back.
            await _shutdown_step(
                "Browser connector hub",
                shutdown_connector_hub(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping the browser connector hub: %s", exc)

        try:
            from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager

            await _shutdown_step(
                "Orchestrator manager",
                OrchestratorManager.clear_all(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error stopping orchestrator manager: %s", exc)

        await _shutdown_runtime_plugin_watch_service(
            app,
            logger,
            shutdown_step_timeout,
        )

        try:
            from kait_os_main.services.system.redis_pool import close_arq_pool

            await _shutdown_step(
                "Redis arq pool",
                close_arq_pool(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing Redis arq pool: %s", exc)

        try:
            from kait_os_main.services.db.connection_pool import get_db_manager

            db_manager = get_db_manager()
            await _shutdown_step(
                "DB connection pools",
                db_manager.close_all(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error closing DB pools: %s", exc)

        try:
            from kait_os_main.db_models.database import dispose_database_engine

            await _shutdown_step(
                "Database engine",
                dispose_database_engine(),
                logger=logger,
                default_timeout=shutdown_step_timeout,
            )
        except Exception as exc:
            logger.error("Error disposing database engine: %s", exc)
    except Exception as exc:
        logger.error("Error during shutdown: %s", exc)
