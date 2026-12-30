"""Internal typed locator for recursion browser-auth settlement (not authority)."""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import NoReturn
from urllib.parse import urlsplit
from uuid import UUID

BROWSER_AUTH_TOOL_ACTION = "request_otp"
BROWSER_AUTH_PARK_REASON = "browser_auth_wait"
BROWSER_AUTH_RESUME_SOURCE = "browser_auth_continuation"
BROWSER_AUTH_RESUME_KEY = "browser_auth_resume_locator"
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}")


class BrowserAuthVerificationRequired(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BrowserAuthWait:
    source_execution_id: UUID
    wait_id: UUID
    challenge_id: UUID
    tool_call_id: str
    browser_runtime_id: str
    browser_session_id: str
    browser_target_id: str
    browser_generation: str
    recursion_id: str
    iteration: int

    def journal_binding(self) -> dict:
        if (
            not all(isinstance(value, UUID) and value.int for value in (
                self.source_execution_id, self.wait_id, self.challenge_id,
            ))
            or type(self.iteration) is not int or self.iteration < 0
            or not all(isinstance(value, str) and _OPAQUE_ID.fullmatch(value) for value in (
                self.tool_call_id, self.browser_runtime_id, self.browser_session_id, self.browser_target_id,
                self.browser_generation, self.recursion_id,
            ))
        ):
            raise BrowserAuthVerificationRequired("invalid browser auth wait binding")
        return {
            "wait_id": str(self.wait_id),
            "challenge_id": str(self.challenge_id),
            "tool_name": "browser",
            "tool_call_id": self.tool_call_id,
            "browser_runtime_id": self.browser_runtime_id,
            "browser_session_id": self.browser_session_id,
            "browser_target_id": self.browser_target_id,
            "browser_generation": self.browser_generation,
            "recursion_id": self.recursion_id,
            "iteration": self.iteration,
        }


@dataclass(frozen=True, slots=True)
class BrowserAuthWaitResume:
    wait: BrowserAuthWait
    evidence_id: UUID


_HTTPS_ORIGIN = re.compile(r"https://[a-z0-9.\-]+(?::[1-9][0-9]{0,4})?")


@dataclass(frozen=True, slots=True)
class BrowserAuthPrompt:
    """Public display metadata; only browser authority can create an actionable wait."""

    challenge_id: UUID
    origin: str
    kind: str = "otp"

    def metadata(self) -> dict[str, str]:
        if not isinstance(self.challenge_id, UUID) or not self.challenge_id.int:
            raise BrowserAuthVerificationRequired("invalid browser auth challenge")
        if (
            not isinstance(self.origin, str) or len(self.origin) > 270
            or _HTTPS_ORIGIN.fullmatch(self.origin) is None
        ):
            raise BrowserAuthVerificationRequired("invalid browser auth origin")
        try:
            origin = urlsplit(self.origin)
            if origin.port == 443 or not origin.hostname or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in origin.hostname.split(".")
            ):
                raise ValueError
        except ValueError:
            raise BrowserAuthVerificationRequired("invalid browser auth origin") from None
        if self.kind not in ("otp", "login", "official_login", "managed_login"):
            raise BrowserAuthVerificationRequired("invalid browser auth prompt kind")
        return {"challenge_id": str(self.challenge_id), "kind": self.kind, "origin": self.origin}

    def live_login_data(self, *, request_id: UUID, execution_id: UUID, session_id: UUID) -> dict:
        """Display locator only; authenticated key/submit independently recheck authority."""
        if self.kind not in ("login", "official_login", "managed_login") or not all(
            isinstance(value, UUID) and value.int for value in (request_id, execution_id, session_id)
        ):
            raise BrowserAuthVerificationRequired("invalid login card scope")
        return {
            "request_id": str(request_id),
            "execution_id": str(execution_id),
            "session_id": str(session_id),
            "status": "available" if self.kind == "official_login" else "pending",
            "interrupt_type": "browser_auth",
            "browser_auth": self.metadata(),
        }

    def request_data(self, *, wait: BrowserAuthWait, session_id: UUID, pending: bool) -> dict:
        wait.journal_binding()
        if (self.kind != "otp" or self.challenge_id != wait.challenge_id
                or not isinstance(session_id, UUID) or not session_id.int):
            raise BrowserAuthVerificationRequired("browser auth prompt scope does not match wait")
        return {
            "request_id": str(wait.wait_id),
            "execution_id": str(wait.source_execution_id),
            "session_id": str(session_id),
            "status": "pending" if pending else "unavailable",
            "interrupt_type": "browser_auth",
            "browser_auth": self.metadata(),
        }


@dataclass(frozen=True, slots=True)
class BrowserAuthWaitOffer:
    """Private producer contract. Activation must register the pinned live challenge.

    It receives a success-only callback; retry/abort must never call it. Activation
    runs after execution commits its park, with no execution DB transaction open.
    """

    wait: BrowserAuthWait
    prompt: BrowserAuthPrompt
    owner_user_id: UUID
    session_id: UUID
    activate: Callable[[Callable[[], Awaitable[UUID]]], Awaitable[None]] = field(repr=False)


@dataclass(slots=True)
class BrowserAuthOfferSlot:
    execution_id: UUID
    offer: BrowserAuthWaitOffer | None = None


class BrowserAuthWaitOffered(BaseException):
    """Bypass ordinary tool-result normalization; recursion validates the offer."""


browser_auth_offer_slot: ContextVar[BrowserAuthOfferSlot | None] = ContextVar(
    "browser_auth_offer_slot", default=None,
)


def offer_browser_auth_wait(offer: BrowserAuthWaitOffer) -> NoReturn:
    """Suspend the trusted producer's tool dispatch, never return a tool result."""
    slot = browser_auth_offer_slot.get()
    if slot is None or slot.execution_id != offer.wait.source_execution_id or slot.offer is not None:
        raise BrowserAuthVerificationRequired("browser auth has no exact executing offer slot")
    offer.wait.journal_binding()
    offer.prompt.metadata()
    if offer.prompt.challenge_id != offer.wait.challenge_id or not callable(offer.activate):
        raise BrowserAuthVerificationRequired("browser auth offer has invalid challenge binding")
    slot.offer = offer
    raise BrowserAuthWaitOffered()


class BrowserAuthParkRequested(BaseException):
    """Non-error control handoff from the recursion boundary to the owned runner."""

    def __init__(self, offer: BrowserAuthWaitOffer, transcript: list[dict]) -> None:
        super().__init__("browser auth park requested")
        self.offer = offer
        self.transcript = transcript


def matches_browser_auth_tool_args(wait: BrowserAuthWait, args: object) -> bool:
    if not isinstance(args, dict) or args.keys() != {"action", "session_id", "target_id", "target_generation"}:
        return False
    generation = args["target_generation"]
    return (
        args["action"] == BROWSER_AUTH_TOOL_ACTION
        and args["session_id"] == wait.browser_session_id
        and args["target_id"] == wait.browser_target_id
        and type(generation) is int and 1 <= generation <= 2**53 - 1
        and str(generation) == wait.browser_generation
    )


def require_browser_auth_transcript(wait: BrowserAuthWait, transcript: list[dict]) -> None:
    if not isinstance(transcript, list) or not transcript or not all(isinstance(m, dict) for m in transcript):
        raise BrowserAuthVerificationRequired("browser auth has no exact pre-wait transcript")
    tail = transcript[-1]
    calls = tail.get("tool_calls")
    if (
        tail.get("role") != "assistant" or not isinstance(calls, list) or len(calls) != 1
        or not isinstance(calls[0], dict) or calls[0].get("id") != wait.tool_call_id
        or calls[0].get("name") != "browser"
        or not matches_browser_auth_tool_args(wait, calls[0].get("args"))
        or any(m.get("tool_call_id") == wait.tool_call_id for m in transcript)
    ):
        raise BrowserAuthVerificationRequired("browser auth has no exact unresolved assistant tail")
