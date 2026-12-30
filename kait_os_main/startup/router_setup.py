from __future__ import annotations

import importlib

from fastapi import FastAPI

from kait_os_main.startup.router_specs import ROUTER_SPECS, RouterSpec
from kait_os_main.startup.policy import StartupPolicy, build_startup_policy


def _build_include_kwargs(*, prefix: str = "", tags: tuple[str, ...] | None = None) -> dict[str, object]:
    kwargs: dict[str, object] = {}
    if prefix:
        kwargs["prefix"] = prefix
    if tags:
        kwargs["tags"] = list(tags)
    return kwargs


def _set_router_setup_diagnostics(
    app: FastAPI,
    *,
    ok: bool,
    allow_broken_startup: bool,
    status: str | None = None,
    total_specs: int,
    registered_specs: int,
    failed_spec: str | None = None,
    error: str | None = None,
) -> None:
    app.state.router_setup_diagnostics = {
        "ok": ok,
        "allow_broken_startup": allow_broken_startup,
        "status": status if status is not None else ("healthy" if ok else "degraded"),
        "total_specs": total_specs,
        "registered_specs": registered_specs,
        "failed_spec": failed_spec,
        "error": error,
    }


def _register_optional_router(
    app: FastAPI,
    logger,
    module_path: str,
    router_attr: str = "router",
    prefix: str = "",
    tags: tuple[str, ...] | None = None,
) -> bool:
    """선택적 라우터 등록 헬퍼."""
    try:
        module = importlib.import_module(module_path)
        router = getattr(module, router_attr)
        kwargs = _build_include_kwargs(prefix=prefix, tags=tags)
        app.include_router(router, **kwargs)
        logger.debug("%s router registered successfully", module_path.split(".")[-1])
        return True

    except Exception as exc:
        name = module_path.split(".")[-1]
        logger.warning("%s router not available: %s", name, exc)
        return False


def _register_required_router(
    app: FastAPI,
    logger,
    spec: RouterSpec,
    router_attr: str = "router",
) -> None:
    module = importlib.import_module(spec.module_path)
    router = getattr(module, router_attr)
    kwargs = _build_include_kwargs(prefix=spec.prefix, tags=spec.tags)
    app.include_router(router, **kwargs)
    logger.debug("%s router registered successfully", spec.module_path.split(".")[-1])


def _fail_router_setup(
    app,
    logger,
    *,
    allow_broken_startup: bool,
    total_specs: int,
    registered_specs: int,
    failed_spec: str | None,
    error: str,
    exc: Exception,
    cause: str,
    details: list[str],
) -> None:
    _set_router_setup_diagnostics(
        app,
        ok=False,
        allow_broken_startup=allow_broken_startup,
        total_specs=total_specs,
        registered_specs=registered_specs,
        failed_spec=failed_spec,
        error=error,
    )
    logger.critical("❌ CRITICAL: %s - %s", cause, error, exc_info=True)
    for line in details:
        logger.critical(line)

    if allow_broken_startup:
        logger.warning(
            "⚠️ KAIT_ALLOW_BROKEN_STARTUP=true: server continuing in broken state "
            "(failed_spec=%s, registered=%s/%s).",
            failed_spec,
            registered_specs,
            total_specs,
        )
        return

    raise SystemExit(f"Cannot start server due to {cause}: {error}") from exc


def setup_routers(app: FastAPI, logger, startup_policy: StartupPolicy | None = None) -> None:
    """라우터 등록."""
    startup_policy = startup_policy or build_startup_policy()
    allow_broken_startup = startup_policy.allow_broken_startup
    registered_specs = 0
    total_specs = len(ROUTER_SPECS)
    current_spec: RouterSpec | None = None

    _set_router_setup_diagnostics(
        app,
        ok=False,
        allow_broken_startup=allow_broken_startup,
        total_specs=total_specs,
        registered_specs=registered_specs,
    )

    logger.info(">>> setup_routers START")
    try:
        logger.debug(">>> Loading router specs from startup.router_specs ...")

        for spec in ROUTER_SPECS:
            current_spec = spec
            logger.debug(">>> import %s", spec.module_path.removeprefix("kait_os_main."))

            if spec.required:
                _register_required_router(app, logger, spec)
                registered_specs += 1
                continue

            registered = _register_optional_router(
                app=app,
                logger=logger,
                module_path=spec.module_path,
                prefix=spec.prefix,
                tags=spec.tags,
            )
            if registered:
                registered_specs += 1

        logger.info("All API routers registered successfully")
        _set_router_setup_diagnostics(
            app,
            ok=True,
            allow_broken_startup=allow_broken_startup,
            total_specs=total_specs,
            registered_specs=registered_specs,
        )

    except ImportError as exc:
        failed_spec = current_spec.module_path if current_spec else None
        _fail_router_setup(
            app=app,
            logger=logger,
            allow_broken_startup=allow_broken_startup,
            total_specs=total_specs,
            registered_specs=registered_specs,
            failed_spec=failed_spec,
            error=str(exc),
            exc=exc,
            cause="import failure",
            details=[
                "This usually means:",
                "  1. Circular import dependency",
                "  2. Syntax error in router files",
                "  3. Missing required module",
            ],
        )

    except Exception as exc:
        failed_spec = current_spec.module_path if current_spec else None
        _fail_router_setup(
            app=app,
            logger=logger,
            allow_broken_startup=allow_broken_startup,
            total_specs=total_specs,
            registered_specs=registered_specs,
            failed_spec=failed_spec,
            error=str(exc),
            exc=exc,
            cause="router registration failure",
            details=[f"Unable to complete router registration at {failed_spec}."],
        )
