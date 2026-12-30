"""Deferred startup step: the browser connector hub (runtime='user_chrome', approve once).

Brings the hub up so paired browsers reconnect on their own when KAIT starts. It runs only in the
API process that owns the viewport control plane (arq workers do not run the app lifespan), and
only for an installation that was paired before: a never-paired KAIT opens no port and writes no
endpoint file (``connector_hub_runtime.start_connector_hub_if_paired``). A backend that may not run
it (``cloud_strict``, ``multi_process_backend``) or a hub that could not start is recorded in
``startup_results["browser_connector_hub"]`` and reported by the availability read-model as
``unsupported`` / ``hub_unavailable``; it never fails startup. Imports stay inside the step so a
broken connector module cannot break the rest of the deferred startup.

While an active pairing exists, the same step repairs the reconnect helper's registration
(``connector_host_registration``: HKCU keys, manifest, content-addressed copy - idempotent), so an
update that moved the helper or a user who cleaned the registry still gets the browser back without
a click. The outcome is recorded as ``startup_results["browser_connector_hub"]["native_host"]``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from fastapi import FastAPI

STARTUP_NAME = "browser_connector_hub"

#: ``lifecycle._mark_startup(name, ok, error=None, started_at=None)``.
MarkStartup = Callable[..., None]


async def _repair_reconnect_helper(logger: logging.Logger) -> dict[str, object] | None:
    """Re-register the helper when this installation has an active pairing (never raises)."""
    from kait_os_main.services.browser.connector_host_registration import ensure_native_host_for_hub
    from kait_os_main.services.browser.connector_hub_runtime import get_connector_hub
    from kait_os_main.services.browser.user_chrome_relay.trust_store import TrustStoreUnavailableError

    hub = get_connector_hub()
    if hub is None:
        return None
    try:
        records = await hub.store.list_for_install(hub.config.install_id)
    except TrustStoreUnavailableError:
        return None
    if not any(record.active for record in records):
        return None
    result = await ensure_native_host_for_hub(hub.config.endpoint_directory, "startup_repair")
    if result is None:
        return None
    logger.info(
        "Browser connector helper: registered=%s changed=%s self_test=%s error=%s",
        result.registered,
        result.changed,
        result.self_test,
        result.error,
    )
    return result.to_json()


async def start_browser_connector_hub(app: FastAPI, logger: logging.Logger, mark_startup: MarkStartup) -> None:
    started_at = time.perf_counter()
    try:
        from kait_os_main.services.browser.connector_hub_runtime import (
            ConnectorHubUnavailableError,
            start_connector_hub_if_paired,
        )

        failure: Exception | None = None
        try:
            status = await start_connector_hub_if_paired()
        except ConnectorHubUnavailableError as exc:
            # Not running here by design (cloud_strict, multi_process_backend) is not a failure;
            # a hub that could not start (hub_unavailable) is.
            status, failure = exc.reason, (exc if exc.reason == "hub_unavailable" else None)
        mark_startup(STARTUP_NAME, failure is None, error=failure, started_at=started_at)
        app.state.startup_results[STARTUP_NAME]["status"] = status
        logger.info("Browser connector hub startup: %s", status)
        if status == "started":
            try:
                helper = await _repair_reconnect_helper(logger)
            except Exception as exc:  # the helper is optional: startup goes on
                logger.warning("Browser connector helper repair failed: %s", exc)
                helper = {"registered": False, "error": type(exc).__name__}
            if helper is not None:
                app.state.startup_results[STARTUP_NAME]["native_host"] = helper
    except Exception as exc:
        mark_startup(STARTUP_NAME, False, error=exc, started_at=started_at)
        logger.error("Browser connector hub startup failed: %s", exc)


__all__ = ["STARTUP_NAME", "start_browser_connector_hub"]
