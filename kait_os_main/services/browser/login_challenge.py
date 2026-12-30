"""Short-lived, shared login authority. Redis never receives an envelope or key."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from kait_os_main.core.execution.browser_auth_wait import BrowserAuthPrompt
from kait_os_main.services.execution.session_runnable_slot import SessionRunnableSlotReceipt
from kait_os_main.services.system.redis_pool import get_arq_pool

LOGIN_TTL_SECONDS = 90
# Retain the existing detached non-vault compatibility lane. Save attempts use the short TTL.
PROTECTED_LOGIN_TTL_SECONDS = 30 * 24 * 60 * 60
_PREPARE = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'scope', ARGV[1], 'state', 'preparing')
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""
_TRANSITION = """
if redis.call('HGET', KEYS[1], 'scope') ~= ARGV[1] then return 0 end
local state = redis.call('HGET', KEYS[1], 'state')
for i = 3, #ARGV do
  if state == ARGV[i] then
    redis.call('HSET', KEYS[1], 'state', ARGV[2]); return 1
  end
end
return 0
"""
_STATES = frozenset({"preparing", "arming", "pending", "claimed", "dispatching", "verified", "saved", "aborted"})


class LoginRecipientKind(StrEnum):
    DESKTOP = "desktop"
    FIRST_PARTY = "first_party"


@dataclass(frozen=True, slots=True)
class SaveCardSlot:
    """Durable card principal, explicitly not an authorized execution lease."""

    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    execution_id: UUID


@dataclass(frozen=True, slots=True)
class LoginScope:
    challenge_id: UUID
    request_id: UUID
    origin: str
    recipient_id: str
    slot: SessionRunnableSlotReceipt | SaveCardSlot = field(repr=False)
    detached: bool = False
    recipient_kind: LoginRecipientKind = LoginRecipientKind.DESKTOP
    recipient_audience: str | None = None
    vault_only: bool = False
    card_id: UUID | None = None

    @property
    def transport_audience(self) -> str | None:
        return self.recipient_id if self.recipient_kind is LoginRecipientKind.DESKTOP else self.recipient_audience

    def desktop_scope(self) -> dict[str, str]:
        return {
            "challengeId": str(self.challenge_id), "requestId": str(self.request_id),
            "ownerId": str(self.slot.user_id), "conversationSessionId": str(self.slot.session_id),
            "executionId": str(self.slot.execution_id), "origin": self.origin,
        }

    def encode(self) -> str:
        if self.card_id is not None:
            if (type(self.slot) is not SaveCardSlot or not self.detached or not self.vault_only
                    or self.recipient_kind is not LoginRecipientKind.FIRST_PARTY):
                raise ValueError("Invalid save attempt")
            return json.dumps([
                "save-card-v1", str(self.challenge_id), str(self.card_id), str(self.request_id),
                self.origin, self.recipient_id, self.recipient_audience, str(self.slot.user_id),
                str(self.slot.session_id), str(self.slot.ai_instance_id), str(self.slot.execution_id),
            ], separators=(",", ":"))
        return json.dumps([
            str(self.challenge_id), str(self.request_id), self.origin, self.recipient_id,
            str(self.slot.user_id), str(self.slot.session_id), str(self.slot.ai_instance_id),
            str(self.slot.execution_id), self.slot.lease_owner, self.slot.process_generation,
            self.slot.owner_epoch,
            *([True] if self.detached else []),
            *([self.recipient_kind.value, self.recipient_audience] if self.recipient_kind is LoginRecipientKind.FIRST_PARTY else []),
            *(["vault"] if self.vault_only else []),
        ], separators=(",", ":"))

    @classmethod
    def decode(cls, raw: bytes | str) -> LoginScope:
        if type(raw) not in (bytes, str) or len(raw) > 2048:
            raise ValueError("Invalid login scope")
        values = json.loads(raw)
        if type(values) is list and len(values) == 11 and values[0] == "save-card-v1":
            _, attempt, card, request, origin, recipient, audience, owner, session, ai, execution = values
            ids = [UUID(value) for value in (attempt, card, request, owner, session, ai, execution)]
            if (not all(i.int for i in ids) or ids[0] == ids[1]
                    or any(type(value) is not str or not 0 < len(value) <= 256 for value in (recipient, audience))):
                raise ValueError("Invalid save attempt")
            BrowserAuthPrompt(ids[0], origin, kind="login").metadata()
            return cls(ids[0], ids[2], origin, recipient, SaveCardSlot(*ids[3:]), detached=True,
                       recipient_kind=LoginRecipientKind.FIRST_PARTY, recipient_audience=audience,
                       vault_only=True, card_id=ids[1])
        vault_only = type(values) is list and len(values) == 15 and values[-1] == "vault"
        if vault_only:
            values = values[:-1]
        if type(values) is not list or not (len(values) == 11 or (len(values) == 12 and values[11] is True)
                or (len(values) == 14 and values[11] is True and values[12] == LoginRecipientKind.FIRST_PARTY
                    and type(values[13]) is str and 0 < len(values[13]) <= 256)):
            raise ValueError("Invalid login scope")
        challenge, request, origin, recipient, owner, session, ai, execution, lease, generation, epoch = values[:11]
        ids = [UUID(value) for value in (challenge, request, owner, session, ai, execution, generation)]
        if (not all(i.int for i in ids) or type(lease) is not str or not 0 < len(lease) <= 256
                or type(recipient) is not str or not 0 < len(recipient) <= 256
                or type(epoch) is not int or epoch < 1):
            raise ValueError("Invalid login scope")
        BrowserAuthPrompt(ids[0], origin, kind="login").metadata()
        kind = LoginRecipientKind.FIRST_PARTY if len(values) == 14 else LoginRecipientKind.DESKTOP
        return cls(ids[0], ids[1], origin, recipient, SessionRunnableSlotReceipt(
            ids[2], ids[3], ids[4], ids[5], lease, str(ids[6]), epoch,
        ), detached=len(values) >= 12, recipient_kind=kind,
           recipient_audience=values[13] if kind is LoginRecipientKind.FIRST_PARTY else None, vault_only=vault_only)


class LocalLoginChallenges:
    """Single-loop CAS for the explicitly gated, single-process bundled Engine."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._records: dict[UUID, tuple[float, LoginScope, str]] = {}

    def _record(self, challenge_id: UUID) -> tuple[float, LoginScope, str] | None:
        value = self._records.get(challenge_id)
        if value is not None and value[0] <= self._clock():
            self._records.pop(challenge_id, None)
            return None
        return value

    async def begin(self, scope: LoginScope) -> bool:
        now = self._clock()
        for key, (expires, _, _) in tuple(self._records.items()):
            if expires <= now:
                self._records.pop(key, None)
        if scope.challenge_id in self._records or len(self._records) >= 64:
            return False
        ttl = PROTECTED_LOGIN_TTL_SECONDS if scope.detached and not scope.vault_only else LOGIN_TTL_SECONDS
        self._records[scope.challenge_id] = (now + ttl, scope, "preparing")
        return True

    async def read(self, challenge_id: UUID) -> tuple[LoginScope, str] | None:
        value = self._record(challenge_id)
        return (value[1], value[2]) if value is not None else None

    async def transition(self, scope: LoginScope, after: str, *before: str) -> bool:
        found = self._record(scope.challenge_id)
        if found is None or found[1] != scope or found[2] not in before or after not in _STATES:
            return False
        self._records[scope.challenge_id] = (found[0], scope, after)
        return True


_local_store: LocalLoginChallenges | None = None


def install_bundled_local_login_challenges() -> None:
    global _local_store
    if _local_store is not None:
        raise RuntimeError("Bundled login challenge store already installed")
    _local_store = LocalLoginChallenges()


def get_login_challenges() -> LocalLoginChallenges | RedisLoginChallenges:
    # No Redis outage fallback: split-process peers must always share the same authority.
    return _local_store if _local_store is not None else RedisLoginChallenges()


class RedisLoginChallenges:
    def __init__(self, pool=get_arq_pool):
        self._pool = pool

    @staticmethod
    def _key(challenge_id: UUID) -> str:
        return f"kait:browser-login:v1:{challenge_id}"

    async def begin(self, scope: LoginScope) -> bool:
        redis = await self._pool()
        ttl = PROTECTED_LOGIN_TTL_SECONDS if scope.detached and not scope.vault_only else LOGIN_TTL_SECONDS
        return bool(await redis.eval(_PREPARE, 1, self._key(scope.challenge_id), scope.encode(), ttl))

    async def read(self, challenge_id: UUID) -> tuple[LoginScope, str] | None:
        redis = await self._pool()
        raw, state = await redis.hmget(self._key(challenge_id), "scope", "state")
        if not raw or not state:
            return None
        scope = LoginScope.decode(raw)
        state = state.decode("ascii") if isinstance(state, bytes) else state
        return (scope, state) if scope.challenge_id == challenge_id and state in _STATES else None

    async def transition(self, scope: LoginScope, after: str, *before: str) -> bool:
        redis = await self._pool()
        return bool(await redis.eval(_TRANSITION, 1, self._key(scope.challenge_id), scope.encode(), after, *before))
