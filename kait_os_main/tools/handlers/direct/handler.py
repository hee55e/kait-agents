"""
Direct provider handler (UTCP).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Callable

from kait_os_main.core.directs import get_direct_registry

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class DirectHandler(BaseHandler):
    """
    Execute Direct providers through UTCP.

    Expected provider fields:
      - direct_type: target direct provider (required)
      - operation_field: name of operation param (default: "operation")
      - config: optional provider config
    """

    PROVIDER_TYPES = {"direct"}
    CATEGORY = "simple"

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> dict[str, Any]:
        direct_type = provider.get("direct_type") or manual.get("direct_type")
        if not direct_type:
            return {"success": False, "error": "direct_type is required for direct provider execution"}

        operation_field = provider.get("operation_field") or manual.get("operation_field") or "operation"
        operation = provider.get(operation_field) or args.get(operation_field)

        registry = get_direct_registry()
        direct_class = registry.get_direct_class(direct_type)
        if not direct_class:
            return {"success": False, "error": f"Unknown direct_type: {direct_type}"}

        instance = _instantiate_direct(direct_class, provider.get("config") or {})

        # Batch execution
        items = args.get("items")
        if items:
            batch_result = await _execute_batch(instance, items, operation_field)
            return _normalize_result(batch_result, is_batch=True)

        # Single execution
        input_data = _extract_input(args)
        options = args.get("options") or {}

        if not operation:
            return {
                "success": False,
                "error": f"Missing '{operation_field}' in args or provider for direct '{direct_type}'",
            }

        result = await _execute_single(instance, operation_field, operation, input_data, options)
        return _normalize_result(result)


def _instantiate_direct(direct_class: type, config: dict[str, Any]) -> Any:
    """Instantiate direct provider with best-effort config passing."""
    try:
        init_sig = inspect.signature(direct_class.__init__)
        if "config" in init_sig.parameters:
            return direct_class(config)
        return direct_class()
    except TypeError:
        return direct_class()


async def _execute_single(
    instance: Any, operation_field: str, operation: str, input_data: Any, options: dict[str, Any]
) -> Any:
    """Execute a single direct operation."""
    if operation_field == "transform_type" and hasattr(instance, "transform"):
        return await _maybe_await(instance.transform, input_data, operation, **options)
    if hasattr(instance, "execute"):
        return await _maybe_await(instance.execute, input_data, operation, **options)
    if hasattr(instance, "run"):
        return await _maybe_await(instance.run, input_data, operation, **options)
    raise ValueError("Direct provider has no supported execution method")


async def _execute_batch(instance: Any, items: list[dict[str, Any]], operation_field: str) -> Any:
    """Execute batch operations if supported, else fallback to per-item execution."""
    if hasattr(instance, "batch_execute"):
        return await _maybe_await(instance.batch_execute, items)
    if hasattr(instance, "batch_transform"):
        return await _maybe_await(instance.batch_transform, items)

    results = []
    for item in items:
        op = item.get(operation_field) or item.get("operation")
        input_data = item.get("input")
        options = item.get("options") or {}
        result = await _execute_single(instance, operation_field, op, input_data, options)
        results.append(result)
    return results


def _extract_input(args: dict[str, Any]) -> Any:
    if "input" in args:
        return args.get("input")
    if "input_data" in args:
        return args.get("input_data")
    if "data" in args:
        return args.get("data")
    return None


async def _maybe_await(func: Callable, *args: Any, **kwargs: Any) -> Any:
    if inspect.iscoroutinefunction(func):
        return await func(*args, **kwargs)
    result = func(*args, **kwargs)
    if asyncio.iscoroutine(result):
        return await result
    return result


def _normalize_result(result: Any, *, is_batch: bool = False) -> dict[str, Any]:
    """Normalize direct provider results to UTCP standard."""
    if is_batch:
        normalized_items = [_normalize_result(item) for item in result]
        return {"success": True, "result": normalized_items}

    if isinstance(result, dict):
        if "success" in result or "result" in result or "error" in result:
            return {
                "success": result.get("success", True),
                "result": result.get("result") or result.get("output"),
                "error": result.get("error"),
            }
        return {"success": True, "result": result}

    if hasattr(result, "success"):
        return {
            "success": bool(getattr(result, "success", True)),
            "result": getattr(result, "output", None) or getattr(result, "result", None),
            "error": getattr(result, "error", None),
        }

    return {"success": True, "result": result}
