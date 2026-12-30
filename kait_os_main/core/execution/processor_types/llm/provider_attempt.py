"""Consume and settle one prepared provider response, without recovery policy.

Response modes still parse/persist provider output. The caller chooses the mode,
constructs its timeout-wrapped source, and owns tool cancellation and retry. This
owner accounts for emitted output before forwarding it and closes that source
before recording the outcome or handing successful tool calls back to the caller.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager
from typing import Protocol

from kait_os_main.core.execution.processor_types.llm.oauth_outcomes import OAuthOutcomeRecorder
from kait_os_main.core.execution.response_modes.exceptions import (
    MaterializedProviderStreamError,
    ProviderStreamErrorBeforePayloadError,
)
from kait_os_main.core.llm_direct.base import stream_lifetime
from kait_os_main.utils.json_utils import to_bounded_json_compatible
from kait_os_main.utils.sse_helper import sse


class StreamFailureMetadata(Protocol):
    @property
    def response_metadata(self) -> object: ...


def _is_live_only_provider_retry_event(event: object) -> bool:
    parsed = sse.parse_event_data(event)
    return bool(
        isinstance(parsed, dict)
        and str(parsed.get("event") or "").strip().lower() == "provider_retry"
    )


def _materialized_stream_failure(
    event: object,
    *,
    streaming_handler: StreamFailureMetadata,
) -> MaterializedProviderStreamError | None:
    parsed = sse.parse_event_data(event)
    if not isinstance(parsed, dict) or str(parsed.get("event") or "").strip().lower() != "stream_error":
        return None

    parsed_data = parsed.get("data")
    bounded_parsed_data = to_bounded_json_compatible(parsed_data)
    receipt = bounded_parsed_data if isinstance(bounded_parsed_data, dict) else {}
    response_metadata = getattr(streaming_handler, "response_metadata", None)
    if isinstance(response_metadata, dict):
        full_receipt = response_metadata.get("stream_error")
        if isinstance(full_receipt, dict):
            bounded_full_receipt = to_bounded_json_compatible(full_receipt)
            if isinstance(bounded_full_receipt, dict):
                receipt = bounded_full_receipt
    receipt.setdefault("type", "stream_error")
    if ProviderStreamErrorBeforePayloadError.matches_receipt(receipt):
        return ProviderStreamErrorBeforePayloadError(receipt)
    return MaterializedProviderStreamError(receipt)


class ProviderAttempt:
    """One attempt's emission state; each retry must create a fresh instance."""

    __slots__ = ("emitted_any_event",)

    def __init__(self) -> None:
        self.emitted_any_event = False

    @asynccontextmanager
    async def open(
        self,
        source: AsyncGenerator[object, None],
        *,
        oauth_outcomes: OAuthOutcomeRecorder,
        provider: str,
        processor_config: Mapping[str, object],
        model_name: str,
        streaming_handler: StreamFailureMetadata | None = None,
        finalize: Callable[[list[dict[str, object]] | None], Awaitable[None]] | None = None,
    ) -> AsyncGenerator[AsyncGenerator[object, None], None]:
        materialized_stream_failure: MaterializedProviderStreamError | None = None
        final_tool_calls: list[dict[str, object]] | None = None

        async def account_events() -> AsyncGenerator[object, None]:
            nonlocal materialized_stream_failure, final_tool_calls
            async for event in source:
                if streaming_handler is not None:
                    stream_failure = _materialized_stream_failure(event, streaming_handler=streaming_handler)
                    if isinstance(stream_failure, ProviderStreamErrorBeforePayloadError):
                        raise stream_failure
                    if stream_failure is not None:
                        materialized_stream_failure = stream_failure
                    if isinstance(event, tuple) and len(event) == 3 and isinstance(event[2], list):
                        final_tool_calls = event[2]
                        self.emitted_any_event = True
                    elif not _is_live_only_provider_retry_event(event):
                        self.emitted_any_event = True
                else:
                    self.emitted_any_event = True
                yield event

        # The raw-source lifetime spans the caller's yield directly. Closing an
        # intermediate generator would swallow a raw close's GeneratorExit and
        # change its precedence over an exception injected by the consumer.
        async with stream_lifetime(aclosing(source)):
            async with aclosing(account_events()) as events:
                yield events

        if materialized_stream_failure is not None:
            await oauth_outcomes.record_failure(
                provider=provider,
                processor_config=processor_config,
                model_name=model_name,
                exc=materialized_stream_failure,
            )
        else:
            await oauth_outcomes.record_success(
                provider=provider,
                processor_config=processor_config,
                model_name=model_name,
            )
        if finalize is not None:
            await finalize(final_tool_calls)
