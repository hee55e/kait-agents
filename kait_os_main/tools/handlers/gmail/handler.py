from __future__ import annotations

from typing import Any, Awaitable, Callable

from kait_os_main.tools.handlers.common.handler_io import tool_error, tool_success

from .client import GmailAPIError
from .service import build_gmail_service


def _params(value: dict[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("tool input must be an object")
    normalized = dict(value)

    message = normalized.pop("message", None)
    if message is not None:
        if not isinstance(message, dict):
            raise ValueError("message must be an object")
        unexpected = set(message) - {"text_body", "html_body", "attachments"}
        if unexpected:
            raise ValueError(f"message contains unsupported fields: {sorted(unexpected)}")
        for key, nested_value in message.items():
            if key in normalized:
                raise ValueError(f"{key} must not be provided both at top level and under message")
            normalized[key] = nested_value

    options = normalized.pop("options", None)
    if options is not None:
        if not isinstance(options, dict):
            raise ValueError("options must be an object")
        unexpected = set(options) - {"request_timeout_seconds", "guardrails"}
        if unexpected:
            raise ValueError(f"options contains unsupported fields: {sorted(unexpected)}")
        if "request_timeout_seconds" in options:
            if "request_timeout_seconds" in normalized:
                raise ValueError(
                    "request_timeout_seconds must not be provided both at top level and under options"
                )
            normalized["request_timeout_seconds"] = options["request_timeout_seconds"]

        guardrails = options.get("guardrails")
        if guardrails is not None:
            if not isinstance(guardrails, dict):
                raise ValueError("options.guardrails must be an object")
            unexpected_guardrails = set(guardrails) - {"max_results"}
            if unexpected_guardrails:
                raise ValueError(
                    "options.guardrails contains unsupported fields: "
                    f"{sorted(unexpected_guardrails)}"
                )
            if "max_results" in guardrails:
                if "max_results" in normalized:
                    raise ValueError(
                        "max_results must not be provided both at top level and under options.guardrails"
                    )
                normalized["max_results"] = guardrails["max_results"]

    return normalized


def _error(action: str, exc: Exception, *, fallback_code: str) -> dict[str, Any]:
    if isinstance(exc, GmailAPIError):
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
        f"Gmail operation failed: {type(exc).__name__}",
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
        normalized = _params(params)
        timeout_seconds = float(normalized.pop("request_timeout_seconds", 30.0))
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("request_timeout_seconds must be between 1 and 120")
        service = await build_gmail_service(context, timeout_seconds=timeout_seconds)
        data = await operation(service, normalized)
        return tool_success(action, data, summary=summary)
    except Exception as exc:
        return _error(action, exc, fallback_code=fallback_code)


async def gmail_get_profile(params=None, context=None):
    async def operation(service, _params):
        return await service.get_profile()

    return await _run(
        "gmail_get_profile",
        params,
        context,
        operation,
        fallback_code="GMAIL_PROFILE_FAILED",
        summary="read Gmail profile",
    )


async def gmail_search_messages(params=None, context=None):
    async def operation(service, values):
        return await service.search_messages(
            query=values.get("query", ""),
            label_ids=values.get("label_ids"),
            include_spam_trash=bool(values.get("include_spam_trash", False)),
            max_results=values.get("max_results", 20),
            include_metadata=bool(values.get("include_metadata", False)),
        )

    return await _run(
        "gmail_search_messages",
        params,
        context,
        operation,
        fallback_code="GMAIL_SEARCH_FAILED",
        summary="searched Gmail messages",
    )


async def gmail_get_message(params=None, context=None):
    async def operation(service, values):
        return await service.get_message(
            values.get("message_id"),
            include_html=bool(values.get("include_html", False)),
        )

    return await _run(
        "gmail_get_message",
        params,
        context,
        operation,
        fallback_code="GMAIL_GET_MESSAGE_FAILED",
        summary="retrieved Gmail message",
    )


async def gmail_get_thread(params=None, context=None):
    async def operation(service, values):
        return await service.get_thread(
            values.get("thread_id"),
            include_html=bool(values.get("include_html", False)),
            max_messages=values.get("max_messages", 50),
        )

    return await _run(
        "gmail_get_thread",
        params,
        context,
        operation,
        fallback_code="GMAIL_GET_THREAD_FAILED",
        summary="retrieved Gmail thread",
    )


async def gmail_list_labels(params=None, context=None):
    async def operation(service, _values):
        return await service.list_labels()

    return await _run(
        "gmail_list_labels",
        params,
        context,
        operation,
        fallback_code="GMAIL_LIST_LABELS_FAILED",
        summary="listed Gmail labels",
    )


async def gmail_create_draft(params=None, context=None):
    async def operation(service, values):
        return await service.create_draft(values)

    return await _run(
        "gmail_create_draft",
        params,
        context,
        operation,
        fallback_code="GMAIL_CREATE_DRAFT_FAILED",
        summary="created Gmail draft",
    )


async def gmail_send_message(params=None, context=None):
    async def operation(service, values):
        return await service.send_message(values)

    return await _run(
        "gmail_send_message",
        params,
        context,
        operation,
        fallback_code="GMAIL_SEND_FAILED",
        summary="processed Gmail send request",
    )


async def gmail_reply_message(params=None, context=None):
    async def operation(service, values):
        return await service.reply_message(values)

    return await _run(
        "gmail_reply_message",
        params,
        context,
        operation,
        fallback_code="GMAIL_REPLY_FAILED",
        summary="processed Gmail reply request",
    )


async def gmail_modify_labels(params=None, context=None):
    async def operation(service, values):
        return await service.modify_labels(values)

    return await _run(
        "gmail_modify_labels",
        params,
        context,
        operation,
        fallback_code="GMAIL_MODIFY_LABELS_FAILED",
        summary="modified Gmail labels",
    )


__all__ = [name for name in globals() if name.startswith("gmail_")]
