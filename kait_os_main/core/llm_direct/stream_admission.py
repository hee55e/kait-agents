"""An in-process first-flight handshake. Never accept a proof from a wire event."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from inspect import signature
from typing import Any


class UnsentRequestTooLarge(Exception):
    """The local encoder rejected this request, before opening any transport."""

    def __init__(self, receipt: dict[str, Any], actual_bytes: int, limit_bytes: int):
        self._issuer: StreamAdmission | None = None
        self.receipt = dict(receipt)
        self.actual_bytes = actual_bytes
        self.limit_bytes = limit_bytes
        super().__init__(f"Local request not sent: {actual_bytes} > {limit_bytes} bytes")


class StreamAdmission:
    """One consumer, one concrete provider call, regardless of transport retries."""

    def __init__(self, on_start: Callable[[], Awaitable[None]], *, recover: bool, llm: object, messages: list):
        self._llm = llm
        self._messages = messages
        self._issued: tuple[UnsentRequestTooLarge, Exception, int, int, dict[str, Any]] | None = None
        self._on_start = on_start
        self._recover = recover
        self._started = False
        self._refusal: tuple[Exception, int, int] | None = None

    async def start(self) -> None:
        if not self._started:
            self._started = True
            self._refusal = self._issued = None
            await self._on_start()

    def refuse(self, error: Exception, actual_bytes: int, limit_bytes: int) -> None:
        if (self._recover and not self._started and self._refusal is None and self._issued is None
                and type(actual_bytes) is int and type(limit_bytes) is int and actual_bytes > limit_bytes > 0):
            self._refusal = error, actual_bytes, limit_bytes

    def raise_if_unsent(self, error: Exception, receipt: dict[str, Any]) -> None:
        proof, self._refusal = self._refusal, None
        if (proof is not None and proof[0] is error and not self._started
                and receipt.get("type") == "stream_error" and receipt.get("transport_retryable") is False
                and receipt.get("safe_to_non_stream_recreate") is False
                and receipt.get("emitted_payload_count") == 0 and receipt.get("partial_output_preserved") is False):
            refusal = UnsentRequestTooLarge(receipt, proof[1], proof[2])
            refusal._issuer = self
            self._issued = refusal, error, proof[1], proof[2], dict(receipt)
            self._recover = False
            raise refusal from error


def claim_unsent(exc: UnsentRequestTooLarge, llm: object, messages: list) -> bool:
    """Consume only the actual exception issued for this exact streaming call."""
    issuer, exc._issuer = exc._issuer, None
    if type(issuer) is not StreamAdmission or issuer._started:
        return False
    proof, issuer._issued = issuer._issued, None
    return (proof is not None and proof[0] is exc and proof[1] is exc.__cause__
            and issuer._llm is llm and issuer._messages is messages
            and type(exc.actual_bytes) is int and type(exc.limit_bytes) is int
            and proof[2:] == (exc.actual_bytes, exc.limit_bytes, exc.receipt))


def declares_local_admission(llm: object) -> bool:
    """Distinguish no local byte contract from one that cannot currently measure."""
    from . import DirectLLM

    target = llm.provider if isinstance(llm, DirectLLM) else llm
    return any(callable(getattr(type(target), name, None))
               for name in ('supports_stream_admission', 'measure_stream_request'))


def supports_stream_admission(llm: object, messages: list) -> bool:
    # This is a provider implementation contract, not a user-config flag or a
    # dynamically forwarded attribute on a wrapper such as a tracing proxy.
    supports = getattr(type(llm), "supports_stream_admission", None)
    if not callable(supports):
        return False
    try:
        explicit = signature(llm.astream).parameters.get('_admission')
    except (AttributeError, TypeError, ValueError):
        return False
    return explicit is not None and explicit.kind == explicit.KEYWORD_ONLY and supports(llm, messages) is True


@dataclass(frozen=True, slots=True)
class RequestSize:
    """A measurement never confers authority to retry or to write a boundary."""

    actual: int
    limit: int

    def __post_init__(self) -> None:
        if type(self.actual) is not int or type(self.limit) is not int or min(self.actual, self.limit) <= 0:
            raise ValueError('Invalid local request measurement')


async def measure_stream_request(llm: object, messages: list) -> RequestSize | None:
    measure = getattr(type(llm), 'measure_stream_request', None)
    if not callable(measure) or not supports_stream_admission(llm, messages):
        return None
    result = await measure(llm, messages)
    if result is not None and not isinstance(result, RequestSize):
        raise TypeError('Invalid local request measurement')
    return result
