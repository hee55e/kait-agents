"""Source-owned enrollment for credential recipients independent of Desktop.

No runtime discovery, environment enrollment, caller URL, generic HTTP operation,
or private key belongs here. Enrollment is a process-level authority: the process
that owns a recipient installs it explicitly at startup. ``_ENROLLMENTS`` stays a
static, test-injectable table and is consulted first, so a process that installs
nothing keeps reporting no recipient.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Protocol, TypedDict
from urllib.parse import urlsplit

from .login_challenge import LoginScope, LoginRecipientKind


class LoginEnvelope(TypedDict):
    wrapped_key: str
    iv: str
    ciphertext: str


# A protected sign-in is driven inside one transport request. The recipient may
# wait for a second-step password screen and then for the post-submit
# transition, so both hops must outlast that worst case: a transport timeout
# shorter than the drive budget turns a slow site into an apparent rejection.
RECIPIENT_DRIVE_BUDGET_SECONDS = 30
PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS = 45


class FirstPartyLoginResult(Enum):
    # Only a protected-resource transition (unauthenticated -> authenticated)
    # in the SAME isolated recipient session permits this result. A login POST
    # response alone, or an already authenticated session, never qualifies.
    VERIFIED_TRANSITION = "verified_transition"
    VAULT_SAVED = "vault_saved"
    BROWSER_SUBMITTED = "browser_submitted"
    # Credentials were typed but the form's submit control could not be identified,
    # so nothing was activated. Distinct from ABORTED: the page is filled, not untouched.
    SUBMIT_UNAVAILABLE = "submit_unavailable"
    RETRY = "retry"
    ABORTED = "aborted"


class FirstPartyLoginRecipient(Protocol):
    """Exact-scope, expiring, one-shot native recipient; only it holds the key.

    Prepare pins a fresh isolated session and key to the full immutable scope.
    The recipient must fence before decryption and credential use, consume the
    attempt once even on failure, and discard private state on abort/expiry.
    A remote implementation must enforce those fences in the recipient process,
    not rely solely on the coordinator checking before/after transport.
    """

    async def prepare(self, scope: LoginScope, *, current: Callable[[], Awaitable[bool]]) -> bool: ...

    async def public_key(self, scope: LoginScope, *, current: Callable[[], Awaitable[bool]]) -> str | None: ...

    async def submit(self, scope: LoginScope, envelope: LoginEnvelope, *,
                     current: Callable[[], Awaitable[bool]]) -> FirstPartyLoginResult: ...

    async def abort(self, scope: LoginScope) -> None: ...


@dataclass(frozen=True, slots=True)
class FirstPartyLoginEnrollment:
    # Version/pin the recipient authority; never reuse this ID for a replacement
    # authority. A temporary outage must not select a different recipient.
    recipient_id: str
    adapter: FirstPartyLoginRecipient | None


_ENROLLMENTS: Mapping[str, FirstPartyLoginEnrollment] = MappingProxyType({})

# Installed once per process by the owner of the recipient, never discovered.
_DEFAULT_ENROLLMENT: FirstPartyLoginEnrollment | None = None


def install_first_party_login_recipient(enrollment: FirstPartyLoginEnrollment) -> None:
    """Bind the process-local conversation recipient for every eligible origin.

    Idempotent: repeated startup must not replace the pinned recipient authority.
    """
    global _DEFAULT_ENROLLMENT
    if _DEFAULT_ENROLLMENT is None:
        _DEFAULT_ENROLLMENT = enrollment


def enrollment_for_origin(origin: str) -> FirstPartyLoginEnrollment | None:
    enrollment = _ENROLLMENTS.get(origin)
    if enrollment is not None:
        return enrollment
    if _DEFAULT_ENROLLMENT is None or type(origin) is not str:
        return None
    parts = urlsplit(origin)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    return _DEFAULT_ENROLLMENT


def recipient_for_scope(scope: LoginScope) -> FirstPartyLoginRecipient | None:
    if scope.recipient_kind is not LoginRecipientKind.FIRST_PARTY or not scope.detached:
        return None
    enrollment = enrollment_for_origin(scope.origin)
    if enrollment is not None and enrollment.recipient_id == scope.recipient_id:
        return enrollment.adapter
    return None
