from __future__ import annotations

from typing import Any, Awaitable, Callable

from kait_os_main.tools.handlers.common.handler_io import tool_error, tool_success

from .client import XAPIError
from .service import build_x_service


def _params(value: dict[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("tool input must be an object")
    return dict(value)


def _max_results(values: dict[str, Any], *, default: int) -> Any:
    """Resolve the canonical nested page-size guardrail.

    Direct handler callers may still carry the pre-canonical flat field during
    migration, but the public UTCP manuals expose only
    ``options.guardrails.max_results``. Conflicting spellings fail closed.
    """

    legacy_present = "max_results" in values
    legacy_value = values.get("max_results")
    options = values.get("options")
    if options is None:
        return legacy_value if legacy_present else default
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    unexpected_options = sorted(set(options) - {"guardrails"})
    if unexpected_options:
        raise ValueError("unsupported options fields: " + ", ".join(unexpected_options))

    guardrails = options.get("guardrails")
    if guardrails is None:
        return legacy_value if legacy_present else default
    if not isinstance(guardrails, dict):
        raise ValueError("options.guardrails must be an object")
    unexpected_guardrails = sorted(set(guardrails) - {"max_results"})
    if unexpected_guardrails:
        raise ValueError(
            "unsupported options.guardrails fields: " + ", ".join(unexpected_guardrails)
        )

    nested_present = "max_results" in guardrails
    nested_value = guardrails.get("max_results")
    if legacy_present and nested_present and legacy_value != nested_value:
        raise ValueError(
            "conflicting max_results and options.guardrails.max_results values"
        )
    if nested_present:
        return nested_value
    return legacy_value if legacy_present else default


def _error(action: str, exc: Exception, *, fallback_code: str) -> dict[str, Any]:
    if isinstance(exc, XAPIError):
        return tool_error(
            action,
            exc.provider_code or fallback_code,
            str(exc),
            detail=exc.public_detail(),
            status_code=exc.status_code,
        )
    if isinstance(exc, ValueError):
        return tool_error(action, fallback_code, str(exc), status_code=400)
    return tool_error(
        action,
        fallback_code,
        f"X operation failed: {type(exc).__name__}",
        status_code=502,
    )


async def _run(
    action: str,
    params: dict[str, Any] | None,
    context: dict[str, Any] | None,
    operation: Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]],
    *,
    fallback_code: str,
    summary: str,
) -> dict[str, Any]:
    try:
        values = _params(params)
        timeout_seconds = float(values.pop("request_timeout_seconds", 30.0))
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("request_timeout_seconds must be between 1 and 120")
        service = await build_x_service(context, timeout_seconds=timeout_seconds)
        data = await operation(service, values)
        return tool_success(action, data, summary=summary)
    except Exception as exc:
        return _error(action, exc, fallback_code=fallback_code)


async def x_get_authenticated_user(params=None, context=None):
    async def operation(service, _values):
        return await service.get_authenticated_user()

    return await _run(
        "x_get_authenticated_user",
        params,
        context,
        operation,
        fallback_code="X_GET_AUTHENTICATED_USER_FAILED",
        summary="read authenticated X account",
    )


async def x_get_user(params=None, context=None):
    async def operation(service, values):
        return await service.get_user(
            user_id=values.get("user_id"),
            username=values.get("username"),
        )

    return await _run(
        "x_get_user",
        params,
        context,
        operation,
        fallback_code="X_GET_USER_FAILED",
        summary="read X user",
    )


async def x_get_post(params=None, context=None):
    async def operation(service, values):
        return await service.get_post(values.get("post_id"))

    return await _run(
        "x_get_post",
        params,
        context,
        operation,
        fallback_code="X_GET_POST_FAILED",
        summary="read X Post",
    )


async def x_search_recent_posts(params=None, context=None):
    async def operation(service, values):
        return await service.search_recent_posts(
            query=values.get("query"),
            max_results=_max_results(values, default=10),
            next_token=values.get("next_token"),
            sort_order=values.get("sort_order", "recency"),
        )

    return await _run(
        "x_search_recent_posts",
        params,
        context,
        operation,
        fallback_code="X_SEARCH_RECENT_POSTS_FAILED",
        summary="searched one bounded page of recent X Posts",
    )


async def x_get_own_posts(params=None, context=None):
    async def operation(service, values):
        return await service.get_own_posts(
            max_results=_max_results(values, default=10),
            pagination_token=values.get("pagination_token"),
            exclude_replies=bool(values.get("exclude_replies", False)),
            exclude_reposts=bool(values.get("exclude_reposts", False)),
        )

    return await _run(
        "x_get_own_posts",
        params,
        context,
        operation,
        fallback_code="X_GET_OWN_POSTS_FAILED",
        summary="read one bounded page of the authenticated X account's Posts",
    )


async def x_get_own_mentions(params=None, context=None):
    async def operation(service, values):
        return await service.get_own_mentions(
            max_results=_max_results(values, default=10),
            pagination_token=values.get("pagination_token"),
        )

    return await _run(
        "x_get_own_mentions",
        params,
        context,
        operation,
        fallback_code="X_GET_OWN_MENTIONS_FAILED",
        summary="read one bounded page of the authenticated X account's mentions",
    )


async def x_create_post(params=None, context=None):
    async def operation(service, values):
        return await service.create_post(text=values.get("text"))

    return await _run(
        "x_create_post",
        params,
        context,
        operation,
        fallback_code="X_CREATE_POST_FAILED",
        summary="processed X text Post creation",
    )


async def x_delete_own_post(params=None, context=None):
    async def operation(service, values):
        return await service.delete_own_post(values.get("post_id"))

    return await _run(
        "x_delete_own_post",
        params,
        context,
        operation,
        fallback_code="X_DELETE_OWN_POST_FAILED",
        summary="processed deletion of an owned X Post",
    )


__all__ = [name for name in globals() if name.startswith("x_")]
