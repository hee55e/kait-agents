"""Shared validation helpers for graph node executors."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from pydantic import ValidationError

from ..events import event as evt
from ..internal_events import build_output_update

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext


def format_validation_errors(error: ValidationError) -> str:
    """Normalize Pydantic validation errors into a single message string."""
    errors: list[str] = []
    for err in error.errors():
        field = " → ".join(str(x) for x in err.get("loc", []))
        msg = err.get("msg", "")
        errors.append(f"{field}: {msg}")
    return "; ".join(errors)


def build_config_error_events(
    *,
    logger: logging.Logger,
    logger_tag: str,
    node_id: str,
    node_name: str,
    step: int,
    error_message: str,
    ctx: ExecutionContext,
) -> Iterable[object]:
    """Return events to emit when node config validation fails."""
    logger.error("%s Config validation failed for node %s: %s", logger_tag, node_id, error_message)
    return (
        evt.processor_error(
            step=step,
            error=error_message,
            processor_name=node_name,
            node_id=node_id,
        ),
        build_output_update(ctx.current_input),
    )
