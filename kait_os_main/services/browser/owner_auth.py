"""Process-local browser Owner challenge registry. Never stores submitted OTP values."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal
from uuid import UUID

AuthVerdict = Literal["retry", "verified", "aborted"]
LoginInputVerdict = Literal["retry", "verified", "saved", "aborted"]
_OTP = re.compile(r"[0-9]{4,12}\Z")
_MAX_PENDING = 128
_CHALLENGE_TTL = 180.0
_ATTEMPT_TIMEOUT = 12.0
_MAX_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class BrowserOwnerAuthBinding:
    challenge_id: UUID
    owner_user_id: str
    execution_id: UUID
    session_id: str  # Conversation session, not the browser session.
    browser_runtime_id: str
    browser_session_id: str
    target_id: str
    target_generation: int
    document_id: str  # Must change on navigation, even when guest generation does not.
    origin: str


@dataclass(slots=True)
class _Pending:
    binding: BrowserOwnerAuthBinding
    is_current: Callable[[BrowserOwnerAuthBinding], Awaitable[bool]]
    verify: Callable[[BrowserOwnerAuthBinding, str], Awaitable[AuthVerdict]] = field(repr=False)
    expires_at: float
    attempts: int = 0
    attempt: asyncio.Task[AuthVerdict] | None = field(default=None, repr=False)


class BrowserOwnerAuthRegistry:
    """Owner-process only. No generic command, remote fallback, or durable recovery.

    The authenticated browser owner must register only after execution admission and
    an exact attached-guest capability probe. The private verifier must independently
    pin the guest/document, validate the trusted endpoint and current execution,
    and return only a verifier-authored verdict. An exception or uncertain send is
    terminal; it must never be translated into a request to resubmit the same OTP.
    """

    def __init__(self) -> None:
        self._pending: dict[UUID, _Pending] = {}

    def register(
        self,
        binding: BrowserOwnerAuthBinding,
        *,
        is_current: Callable[[BrowserOwnerAuthBinding], Awaitable[bool]],
        verify: Callable[[BrowserOwnerAuthBinding, str], Awaitable[AuthVerdict]],
    ) -> None:
        for key in tuple(self._pending):
            self._live(key)
        if (
            not binding.challenge_id.int or not binding.execution_id.int
            or not all((binding.owner_user_id, binding.session_id, binding.browser_runtime_id,
                        binding.browser_session_id, binding.target_id, binding.document_id, binding.origin))
            or type(binding.target_generation) is not int or binding.target_generation < 1
            or binding.challenge_id in self._pending or len(self._pending) >= _MAX_PENDING
        ):
            raise ValueError("Browser Owner challenge cannot be registered")
        self._pending[binding.challenge_id] = _Pending(binding, is_current, verify, monotonic() + _CHALLENGE_TTL)

    def _live(self, challenge_id: UUID) -> _Pending | None:
        pending = self._pending.get(challenge_id)
        if pending is not None and monotonic() >= pending.expires_at:
            self.abort(challenge_id)
            return None
        return pending

    def accepts(self, challenge_id: UUID, owner_user_id: str) -> bool:
        pending = self._live(challenge_id)
        return pending is not None and pending.binding.owner_user_id == owner_user_id

    def abort(self, challenge_id: UUID) -> None:
        pending = self._pending.pop(challenge_id, None)
        if pending is not None and pending.attempt is not None and not pending.attempt.done():
            pending.attempt.cancel()

    async def submit(self, challenge_id: UUID, owner_user_id: str, code: str) -> AuthVerdict:
        pending = self._live(challenge_id)
        if pending is None or pending.binding.owner_user_id != owner_user_id:
            return "aborted"
        if not _OTP.fullmatch(code):
            return "retry"
        if pending.attempt is not None:
            # Share the first verdict, not the second code. Never queue credentials.
            del code
            try:
                return await asyncio.shield(pending.attempt)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                return "aborted"
        pending.attempts += 1
        pending.attempt = asyncio.create_task(self._verify(challenge_id, pending, code))
        del code
        try:
            return await pending.attempt
        except asyncio.CancelledError:
            if self._pending.get(challenge_id) is pending:
                self.abort(challenge_id)
            if asyncio.current_task().cancelling():
                raise
            return "aborted"
        finally:
            if self._pending.get(challenge_id) is pending:
                pending.attempt = None

    async def _verify(self, challenge_id: UUID, pending: _Pending, code: str) -> AuthVerdict:
        verdict: AuthVerdict = "aborted"
        try:
            remaining = min(_ATTEMPT_TIMEOUT, pending.expires_at - monotonic())
            if remaining <= 0:
                return "aborted"
            async with asyncio.timeout(remaining):
                if not await pending.is_current(pending.binding):
                    return "aborted"
                if self._pending.get(challenge_id) is not pending or monotonic() >= pending.expires_at:
                    return "aborted"
                result = await pending.verify(pending.binding, code)
                if self._pending.get(challenge_id) is not pending or monotonic() >= pending.expires_at:
                    return "aborted"
                if type(result) is str and result == "verified":
                    verdict = "verified"
                elif type(result) is str and result == "retry" and pending.attempts < _MAX_ATTEMPTS:
                    verdict = "retry"
                return verdict
        except Exception:
            # Never serialize an exception, traceback, request, or browser reply here.
            return "aborted"
        finally:
            if verdict != "retry" and self._pending.get(challenge_id) is pending:
                self._pending.pop(challenge_id)


browser_owner_auth = BrowserOwnerAuthRegistry()
