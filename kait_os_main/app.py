from __future__ import annotations

import asyncio
import os
import sys
from functools import lru_cache

from kait_os_main.config.bootstrap import load_env
from kait_os_main.core.system.path_provider import is_packaged_runtime
from kait_os_main.startup.boot_profile import mark_boot_checkpoint

mark_boot_checkpoint("app.module_eval.start", once=True)
load_env()
mark_boot_checkpoint("app.env.loaded", once=True)

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from kait_os_main.startup.prefetch import start_startup_prefetches

mark_boot_checkpoint("app.startup_prefetches.requested", once=True)
start_startup_prefetches()


def _configure_runtime_process() -> None:
    mark_boot_checkpoint("app.runtime_process_config.start", once=True)
    from kait_os_main.logging_config import configure_logging

    configure_logging()

    if is_packaged_runtime():
        try:
            import kait_os_main.platforms.client.bundled_imports  # noqa: F401
        except ImportError:
            pass
    mark_boot_checkpoint("app.runtime_process_config.done", once=True)


def create_app():
    """FastAPI 앱 생성 및 설정."""
    mark_boot_checkpoint("app.create_app.start", once=True)
    _configure_runtime_process()

    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
    from fastapi.middleware.cors import CORSMiddleware
    from starlette.formparsers import MultiPartParser

    import kait_os_main.db_models.models  # noqa: F401 - Required for SQLAlchemy relationship resolution
    from kait_os_main.core.config import config
    from kait_os_main.middleware.security import RequestValidationMiddleware, create_security_middleware
    from kait_os_main.startup.basic_endpoints import setup_basic_endpoints
    from kait_os_main.startup.downloads_page import setup_downloads_page
    from kait_os_main.startup.launcher_mobile import setup_launcher_mobile
    from kait_os_main.startup.lifecycle import build_lifespan
    from kait_os_main.startup.mcp_setup import setup_mcp
    from kait_os_main.startup.policy import build_startup_policy
    from kait_os_main.startup.router_setup import setup_routers
    from kait_os_main.startup.runtime_contracts import APP_VERSION
    from kait_os_main.startup.runtime_ports import register_runtime_ports
    from kait_os_main.startup.static_files import setup_static_files
    from kait_os_main.startup.validation import build_validation_exception_handler
    from kait_os_main.utils.logger import get_logger

    logger = get_logger("app")

    if "DEV_MODE" not in os.environ:
        os.environ["DEV_MODE"] = "false"

    register_runtime_ports()
    startup_policy = build_startup_policy()

    app = FastAPI(
        title="KAIT AI Operating System",
        description="The Headless Operating System for Assembling Intelligent Entities.",
        version=APP_VERSION,
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=build_lifespan(logger, startup_policy),
    )

    cors_origins = config.get_allowed_origins()
    if config.ENVIRONMENT == "development" and not cors_origins:
        cors_origins = ["*"]
        logger.info("CORS: All origins allowed (development mode)")
    else:
        logger.debug("CORS: %s origins allowed", len(cors_origins))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=config.CORS_ALLOW_CREDENTIALS,
        allow_methods=config.CORS_ALLOW_METHODS,
        allow_headers=config.CORS_ALLOW_HEADERS,
        expose_headers=["Content-Length", "Content-Type", "Authorization"],
    )

    if startup_policy.enable_security_middleware:
        security_middleware = create_security_middleware(
            app, rate_limit_requests_per_minute=startup_policy.security_rate_limit_per_minute
        )
        app.add_middleware(security_middleware.__class__, rate_limiter=security_middleware.rate_limiter)
        logger.info("Security middleware enabled")
    else:
        logger.info("Security middleware disabled (development mode)")

    if startup_policy.enable_validation_middleware:
        app.add_middleware(RequestValidationMiddleware)
        logger.info("Request validation middleware enabled")
    else:
        logger.info("Request validation middleware disabled (development mode)")

    MultiPartParser.max_file_size = 100 * 1024 * 1024
    logger.info("Multipart form size limit set to 100MB")

    app.add_exception_handler(RequestValidationError, build_validation_exception_handler(logger))

    setup_routers(app, logger, startup_policy)
    setup_basic_endpoints(app, logger)
    # Must run before setup_static_files: in production the frontend mounts at "/"
    # as a catch-all, so a page registered after it would never be reached.
    setup_downloads_page(app, logger)
    setup_launcher_mobile(app, logger)
    setup_static_files(app, logger)
    setup_mcp(app, logger)

    # This process serves the protected login ingress and projects the login card,
    # so it must own the conversation credential recipient before any request.
    from kait_os_main.services.browser.session_login_recipient import install_conversation_login_recipient

    install_conversation_login_recipient()

    logger.info("FastAPI application created successfully")
    mark_boot_checkpoint("app.create_app.done", once=True)
    return app


@lru_cache(maxsize=1)
def get_app():
    mark_boot_checkpoint("app.get_app.called", once=True)
    return create_app()
