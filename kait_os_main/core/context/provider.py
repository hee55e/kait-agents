from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, Request

from kait_os_main.core.context.builder import ContextBuilder

_context_builder_instance: ContextBuilder | None = None
logger = logging.getLogger(__name__)


def create_context_builder_instance() -> ContextBuilder:
    """Create and register a fresh ContextBuilder singleton instance."""
    context_builder = ContextBuilder()
    set_context_builder_instance(context_builder)
    return context_builder


def set_context_builder_instance(builder: ContextBuilder) -> None:
    """Set the singleton ContextBuilder instance used by orchestration/runtime flows."""
    global _context_builder_instance
    _context_builder_instance = builder


def get_context_builder_instance() -> ContextBuilder | None:
    """Get the singleton ContextBuilder instance if initialized."""
    return _context_builder_instance


def require_context_builder_instance() -> ContextBuilder:
    """Get initialized ContextBuilder singleton or raise a clear runtime error."""
    context_builder = get_context_builder_instance()
    if context_builder is None:
        raise RuntimeError(
            "ContextBuilder is not initialized. "
            "Initialize it in startup lifecycle before orchestration/runtime execution."
        )
    return context_builder


async def ensure_context_builder_initialized(
    db_session_factory: Callable[[], Any],
    *,
    log: logging.Logger | None = None,
) -> ContextBuilder:
    """Ensure singleton ContextBuilder exists and has loaded filter classes."""
    active_logger = log or logger
    context_builder = get_context_builder_instance()

    if context_builder is None:
        context_builder = create_context_builder_instance()
        active_logger.info("[ContextProvider] Created ContextBuilder singleton instance")

    if getattr(context_builder, "filter_classes", None):
        return context_builder

    async with db_session_factory() as db:
        await context_builder.initialize(db)

    filter_count = len(getattr(context_builder, "filter_classes", {}) or {})
    active_logger.info("[ContextProvider] ContextBuilder initialized with %s filters", filter_count)
    return context_builder


def get_context_builder(request: Request) -> ContextBuilder:
    """FastAPI dependency provider for ContextBuilder."""
    app_builder = getattr(request.app.state, "context_builder", None)
    if app_builder is not None:
        return app_builder

    context_builder = get_context_builder_instance()
    if context_builder is not None:
        return context_builder

    raise HTTPException(status_code=500, detail="ContextBuilder not initialized. Please check app startup.")
