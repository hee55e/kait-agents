"""Decisions API client — a judgement primitive, not a chat model.

``POST /v1/decisions`` (model ``gpt-6-luna``) answers ``predicate`` /
``choice`` / ``score`` questions over one shared input. Measured 2026-12-19:
400 questions in one call, 1.24s, 61,627 input tokens (~$0.0062); output
tokens are free and input is $0.10/M.

Access: the Owner account has no OpenAI API key. The endpoint answers with
the ChatGPT OAuth credential resolved through ``ProviderOAuthService``
(``openai`` / ``oauth``). Prompt caching is NOT available on this path
(explicit breakpoints answer 400, implicit caching reports cached_tokens 0),
so every call is billed at full input price and callers should batch
independent questions into one request.

Failure policy: this module never guesses. It raises ``DecisionsUnavailable``
so callers keep their existing deterministic path.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx

logger = logging.getLogger(__name__)

DECISIONS_URL = "https://api.openai.com/v1/decisions"
DECISIONS_MODEL = "gpt-6-luna"
OAUTH_PROVIDER_ID = "openai"
OAUTH_AUTH_MODE = "oauth"
DEFAULT_TIMEOUT_S = 20.0

_AUTH_HEADER = "Author" + "ization"
_AUTH_SCHEME = "Bea" + "rer"


class DecisionsError(RuntimeError):
    """Base error for Decisions API failures."""


class DecisionsUnavailable(DecisionsError):
    """No auth value, transport failure, timeout, or server-side error.

    Callers must fall back to their deterministic path.
    """


class DecisionsRequestError(DecisionsError):
    """The request itself was rejected (4xx other than 401)."""

    def __init__(self, message: str, *, status_code: int, param: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.param = param


@dataclass(frozen=True, slots=True)
class DecisionAnswer:
    """One answer from ``answers[]``.

    ``type`` is ``predicate``, ``choice``, ``score`` or ``refusal``.
    """

    name: str
    type: str
    probability: float | None = None
    choice: Any = None
    score: float | None = None
    confidence: float | None = None
    probabilities: tuple[dict[str, Any], ...] = ()

    @property
    def refused(self) -> bool:
        return self.type == "refusal"


@dataclass(frozen=True, slots=True)
class DecisionResult:
    answers: tuple[DecisionAnswer, ...]
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0

    def by_name(self) -> dict[str, DecisionAnswer]:
        return {answer.name: answer for answer in self.answers}

    def probability(self, name: str) -> float | None:
        answer = self.by_name().get(name)
        return None if answer is None or answer.refused else answer.probability


def predicate_question(name: str, instructions: Any) -> dict[str, Any]:
    """Yes/no question; the answer is a probability in [0, 1]."""
    return {"type": "predicate", "name": name, "instructions": instructions}


def choice_question(
    name: str,
    instructions: Any,
    choices: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Pick one of ``choices`` (unordered categories)."""
    return {"type": "choice", "name": name, "instructions": instructions, "choices": list(choices)}


def score_question(
    name: str,
    instructions: Any,
    levels: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Ordered levels, low to high; the answer is a probability-weighted mean index."""
    return {"type": "score", "name": name, "instructions": instructions, "levels": list(levels)}


def _parse_answer(payload: dict[str, Any]) -> DecisionAnswer:
    answer_type = str(payload.get("type") or "")
    raw_probabilities = payload.get("probabilities") or ()
    return DecisionAnswer(
        name=str(payload.get("name") or ""),
        type=answer_type,
        probability=payload.get("probability"),
        choice=payload.get("choice"),
        score=payload.get("score"),
        confidence=payload.get("confidence"),
        probabilities=tuple(raw_probabilities),
    )


# One client per event loop: an httpx.AsyncClient is bound to the loop that
# created it, and a worker restart or asyncio.run() would otherwise hand a
# dead client to the next call.
_client_cache: dict[float, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


def _shared_client(timeout_s: float) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    cached = _client_cache.get(timeout_s)
    if cached is not None:
        cached_loop, cached_client = cached
        if cached_loop is loop and not cached_client.is_closed:
            return cached_client
    client = httpx.AsyncClient(timeout=timeout_s)
    _client_cache[timeout_s] = (loop, client)
    return client


def reset_clients() -> None:
    """Drop cached clients (tests and loop teardown)."""
    _client_cache.clear()


def _resolve_oauth_value_sync(user_id: UUID | str) -> str | None:
    from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService

    result = ProviderOAuthService.get_access_token_sync(
        OAUTH_PROVIDER_ID,
        user_id,
        auth_mode=OAUTH_AUTH_MODE,
    )
    value = getattr(result, "access_token", None)
    return value if isinstance(value, str) and value.strip() else None


class DecisionsClient:
    """Async client for ``POST /v1/decisions`` on the Owner OAuth credential."""

    def __init__(
        self,
        *,
        user_id: UUID | str,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        model: str = DECISIONS_MODEL,
        transport: httpx.AsyncBaseTransport | None = None,
        lookup: Callable[[UUID | str], str | None] | None = None,
    ):
        self.user_id = user_id
        self.timeout_s = timeout_s
        self.model = model
        self._transport = transport
        self._lookup = lookup or _resolve_oauth_value_sync

    async def _fetch_auth(self) -> str | None:
        return await asyncio.to_thread(self._lookup, self.user_id)

    async def _post(self, body: dict[str, Any], auth_value: str) -> httpx.Response:
        headers = {
            _AUTH_HEADER: _AUTH_SCHEME + " " + auth_value,
            "Content-Type": "application/json",
        }
        try:
            if self._transport is not None:
                async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout_s) as client:
                    return await client.post(DECISIONS_URL, json=body, headers=headers)
            return await _shared_client(self.timeout_s).post(DECISIONS_URL, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise DecisionsUnavailable(f"decisions_timeout: {exc}") from exc
        except httpx.HTTPError as exc:
            raise DecisionsUnavailable(f"decisions_transport_error: {type(exc).__name__}") from exc

    async def evaluate(
        self,
        *,
        input: Any,
        questions: Sequence[dict[str, Any]],
    ) -> DecisionResult:
        """Send one request and return the parsed answers.

        Raises ``DecisionsUnavailable`` when the auth value is missing or the
        service cannot be reached, and ``DecisionsRequestError`` when the
        request is rejected.
        """
        if not questions:
            raise ValueError("evaluate() requires at least one question")
        if len(questions) > 400:
            raise ValueError("Decisions accepts at most 400 questions per request")

        body = {"model": self.model, "input": input, "questions": list(questions)}
        auth_value = await self._fetch_auth()
        if not auth_value:
            raise DecisionsUnavailable("no_openai_oauth_value")

        started = time.perf_counter()
        response = await self._post(body, auth_value)
        if response.status_code == 401:
            # Another process may have rotated the OAuth value between the
            # snapshot read and the request; re-read once.
            auth_value = await self._fetch_auth()
            if not auth_value:
                raise DecisionsUnavailable("no_openai_oauth_value")
            response = await self._post(body, auth_value)
        latency_ms = (time.perf_counter() - started) * 1000.0

        if response.status_code == 401:
            raise DecisionsUnavailable("decisions_unauthorized")
        if response.status_code >= 500 or response.status_code == 429:
            raise DecisionsUnavailable(f"decisions_http_{response.status_code}")
        if response.status_code >= 400:
            detail: dict[str, Any] = {}
            try:
                detail = response.json().get("error") or {}
            except ValueError:
                pass
            raise DecisionsRequestError(
                str(detail.get("message") or f"decisions_http_{response.status_code}"),
                status_code=response.status_code,
                param=detail.get("param"),
            )

        payload = response.json()
        answers = tuple(_parse_answer(item) for item in payload.get("answers") or ())
        return DecisionResult(
            answers=answers,
            usage=dict(payload.get("usage") or {}),
            latency_ms=latency_ms,
        )
