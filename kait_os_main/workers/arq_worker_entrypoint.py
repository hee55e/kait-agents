"""KAIT-owned arq worker launch entrypoint.

Python 3.13 emits ``DeprecationWarning: There is no current event loop``
when arq 0.27 constructs ``Worker`` through its default CLI because
``Worker.__init__`` calls ``asyncio.get_event_loop()`` before any current loop
has been installed.  This module is the KAIT launch boundary for arq workers:
it preserves arq's settings/health/watch behavior while explicitly installing
and closing the worker event loop for the normal long-running worker path.
"""

from __future__ import annotations

import argparse
import asyncio
import logging.config
import os
import sys
from typing import Any, Sequence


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
    """Return whether any managed-restart v2 envelope field is present."""

    return any(str(os.getenv(key) or "").strip() for key in _MANAGED_RESTART_ENVELOPE_FIELDS)


def _managed_launcher_env(primary: str, legacy: str) -> str:
    primary_value = str(os.getenv(primary) or "").strip()
    legacy_value = str(os.getenv(legacy) or "").strip()
    if primary_value and legacy_value and primary_value != legacy_value:
        raise RuntimeError(f"managed restart {primary}/{legacy} conflict")
    return primary_value or legacy_value


def _validate_worker_launch_identity(binding: Any) -> None:
    """Validate this worker's launcher identity against the dispatch binding.

    The role is read from the environment, so this covers every worker role that
    owns a readiness receipt (graph and memory workers).  The shared readiness
    owner rejects any role outside its supported set and any index/count/process
    name that does not match the role it claims.
    """

    from kait_os_main.services.execution.managed_restart_worker_readiness import (
        worker_launch_identity,
    )

    role = _managed_launcher_env("KAIT_LAUNCHER_ROLE", "KAIT_LAUNCH_ROLE")
    worker_launch_identity(role)
    launcher_run_id = str(os.getenv("KAIT_LAUNCHER_RUN_ID") or "").strip()
    launcher_generation = str(os.getenv("KAIT_LAUNCHER_GENERATION") or "").strip()
    if launcher_run_id != str(getattr(binding, "launcher_run_id")):
        raise RuntimeError("managed restart launcher run ID mismatch")
    if launcher_generation != str(getattr(binding, "successor_launcher_cohort_generation")):
        raise RuntimeError("managed restart successor launcher cohort generation mismatch")


def _validate_managed_restart_launch_envelope() -> Any | None:
    """Fail closed on any managed launch that cannot be parsed exactly.

    This boundary intentionally runs before ``import_string``.  The shared
    runtime-contract owner validates the complete all-or-none envelope,
    process/launcher identities, worker index/count coupling, launcher run,
    and successor cohort generation.  Ordinary non-managed launches do not
    import or depend on that helper.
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
    if not callable(parser):
        raise RuntimeError("managed restart envelope parser is unavailable")
    try:
        binding = parser(os.environ)
        if binding is None:
            raise RuntimeError("managed restart envelope is absent")
        _validate_worker_launch_identity(binding)
        return binding
    except Exception as exc:
        raise RuntimeError("managed restart launch envelope validation failed") from exc

from arq.cli import watch_reload
from arq.logs import default_log_config
from arq.utils import import_string
from arq.version import VERSION
from arq.worker import Worker, check_health, get_kwargs


class LocalOwnershipAwareWorker(Worker):
    """Skip only jobs this live Worker already owns, before Redis round trips.

    Unknown/finished jobs still use ARQ WATCH/MULTI admission unchanged. Do not
    filter using a historical cache, queue prefix or another worker's state.
    """

    async def _poll_iteration(self) -> None:
        control = getattr(self, "native_control", None)
        if control is not None:
            # First poll follows successful canonical on_startup, including Redis
            # and registry initialization. This is not a shared queue heartbeat.
            import json
            from kait_os_main.platforms.client.control import _read_engine_state, _engine_state_path
            ready = _engine_state_path().parent / "worker-ready.json"
            if not ready.exists():
                ready.write_text(json.dumps(_read_engine_state()), encoding="utf-8")
            await control.on_tick(0)
            if control.should_exit:
                self.allow_pick_jobs = False
                # Drain owned tasks without ARQ's signal cancellation or a force
                # deadline. Manager timeout retains the process if work is live.
                await asyncio.gather(*self.tasks.values())
                self.main_task.cancel()
                return
        await super()._poll_iteration()

    async def start_jobs(self, job_ids: list[bytes]) -> None:
        candidates = []
        for job_id in job_ids:
            owned = self.tasks.get(job_id.decode())
            if owned is None or owned.done():
                candidates.append(job_id)
        # Independent claims need not pay four Redis round trips in series.
        # Reserve no extra capacity: ARQ's own semaphore/job_counter and atomic
        # WATCH/MULTI remain authoritative for every candidate. Limit this poll
        # to currently free slots so it never waits for running work to finish.
        candidates = list(dict.fromkeys(candidates))
        offset = 0
        while offset < len(candidates):
            available = max(0, self.max_jobs - self.job_counter)
            if not available:
                break
            batch = candidates[offset:offset + available]
            offset += len(batch)
            results = await asyncio.gather(
                *(super(LocalOwnershipAwareWorker, self).start_jobs([job_id]) for job_id in batch),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            # Peer-owned jobs release their reservation. Continue this bounded
            # poll past them, otherwise they can starve later eligible jobs.


def run_worker(worker_settings: Any, **kwargs: Any) -> Worker:
    worker = LocalOwnershipAwareWorker(**{**get_kwargs(worker_settings), **kwargs})
    if os.getenv("KAIT_NATIVE_LAUNCH_CONTROL") == "file-v1":
        from kait_os_main.platforms.client.control import (
            _write_engine_state, _engine_state_path, client_shutdown_control,
        )
        class Control:
            should_exit = False
            async def on_tick(self, counter):
                return False
        control = Control()
        _write_engine_state("127.0.0.1", int(os.environ["KAIT_NATIVE_BACKEND_PORT"]))
        ready = _engine_state_path().parent / "worker-ready.json"
        ready.unlink(missing_ok=True)
        try:
            with client_shutdown_control(control):
                worker.native_control = control
                worker.run()
        finally:
            ready.unlink(missing_ok=True)
    else:
        worker.run()
    return worker


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kait-arq-worker",
        description="Run an arq worker through KAIT's Python 3.13-safe launch boundary.",
    )
    parser.add_argument("worker_settings", nargs="?", help="Import path to the arq WorkerSettings object.")
    burst_group = parser.add_mutually_exclusive_group()
    burst_group.add_argument("--burst", dest="burst", action="store_true", help="Exit once no queued jobs remain.")
    burst_group.add_argument("--no-burst", dest="burst", action="store_false", help="Run continuously.")
    parser.set_defaults(burst=None)
    parser.add_argument("--check", action="store_true", help="Run arq worker health check and exit.")
    parser.add_argument("--watch", help="Watch a directory and reload the worker when files change.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose arq logging.")
    parser.add_argument("--custom-log-dict", help="Import path to an arq-compatible logging dict.")
    parser.add_argument("-V", "--version", action="store_true", help="Print arq version and exit.")
    return parser


def _configure_arq_logging(*, verbose: bool, custom_log_dict: str | None) -> None:
    """Mirror arq CLI logging setup while keeping this as the launch owner."""

    log_config = import_string(custom_log_dict) if custom_log_dict else default_log_config(verbose)
    logging.config.dictConfig(log_config)


async def _dispose_worker_runtime_resources() -> None:
    from kait_os_main.db_models.database import dispose_database_engine

    await dispose_database_engine()


def _run_worker_with_current_event_loop(worker_settings: Any, *, burst: bool | None) -> Any:
    """Run arq's synchronous worker after installing a current event loop.

    arq 0.27's ``run_worker`` constructs ``Worker`` synchronously.  On Python
    3.13, ``asyncio.get_event_loop()`` at that point creates a deprecated
    implicit loop and emits a warning.  Creating the loop here makes the
    ownership explicit and lets us close the loop when arq returns.
    """

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    kwargs = {} if burst is None else {"burst": burst}
    try:
        return run_worker(worker_settings, **kwargs)
    finally:
        try:
            if not loop.is_closed():
                loop.run_until_complete(_dispose_worker_runtime_resources())
        finally:
            asyncio.set_event_loop(None)
            if not loop.is_closed():
                loop.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"arq {VERSION}")
        return 0
    if not args.worker_settings:
        parser.error("the following arguments are required: worker_settings")

    _validate_managed_restart_launch_envelope()

    # Preserve arq CLI import semantics: local working directory import paths
    # remain valid, and WorkerSettings is imported before arq's own logging
    # dictConfig is applied.
    sys.path.append(os.getcwd())
    worker_settings = import_string(args.worker_settings)
    _configure_arq_logging(verbose=args.verbose, custom_log_dict=args.custom_log_dict)

    if args.check:
        return int(check_health(worker_settings))

    if args.watch:
        # arq's watch path constructs the worker inside an asyncio.run-managed
        # coroutine, where a running loop is already available.
        asyncio.run(watch_reload(args.watch, worker_settings))
        return 0

    _run_worker_with_current_event_loop(worker_settings, burst=args.burst)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
