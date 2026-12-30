"""
HITL Decision Registry (Redis or In-Memory by mode)

재귀 루프 내에서 HITL 승인을 기다리기 위한 레지스트리.

실행 모드에 따라 백엔드 선택:
- Server mode (arq 사용): Redis 기반 (프로세스 간 통신)
- Local mode (단일 프로세스): 인메모리 asyncio.Event 기반

사용 흐름:
1. 재귀 루프에서 HITL 필요 시: token = registry.register_pending(info)
2. UI로 hitl_required 이벤트 전송 (resume_token 포함)
3. 재귀 루프에서 대기: decision = await registry.wait_for_decision(token, timeout)
4. 사용자가 승인/거절 시 API 호출: registry.resolve(token, decision)
5. wait_for_decision이 반환되고 재귀 루프 계속
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from kait_os_main.utils.logger import fingerprint_secret

logger = logging.getLogger(__name__)

# Redis key prefixes
HITL_PENDING_PREFIX = "hitl:pending:"
HITL_DECISION_PREFIX = "hitl:decision:"
HITL_DECISION_CLAIM_PREFIX = "hitl:decision_claim:"
HITL_WAITER_PREFIX = "hitl:waiter:"
HITL_ACTIVATION_PREFIX = "hitl:activation:"
# Pending 토큰 인덱스. HITL_PENDING_PREFIX 네임스페이스 바깥이어야 한다 —
# 프리픽스 안에 두면 백필 SCAN이 인덱스 자신을 토큰으로 오인한다.
HITL_PENDING_INDEX_KEY = "hitl:pending_index"
HITL_TTL = 600  # 10분 — decision 키 수명. pending 키에는 적용되지 않는다.

# 대기 능력(capability)은 lease다. 능력을 살려 두는 것은 오너의 인내심이 아니라
# **대기자의 생존**이다 — 결정을 받아 재개할 프로세스가 없으면 그 능력은 이미 죽었다.
# 그래서 대기자가 주기적으로 갱신하고, 갱신이 끊기면 만료된다.
#
# TTL 없이 SET하면 프로세스가 죽는 순간 영구 유령이 된다: 2026-08-02 라이브 실측에서
# pending 8건이 전부 TTL=-1이었고 최고 211시간(8.8일) 묵어 있었다. 그 능력들은
# runtime actionability로 계속 "live"로 투영돼 Studio에 죽은 리뷰 카드를 띄운다.
#
# 갱신 주기보다 lease가 넉넉해야 이벤트루프 정체가 살아있는 대기자를 죽이지 않는다.
HITL_PENDING_LEASE_TTL = 300
HITL_PENDING_LEASE_RENEW_INTERVAL = 60
HITL_QUESTION_DELIVERY_CLAIM_TTL = 30
HITL_QUESTION_DELIVERY_CLAIM_RENEW_INTERVAL = 10


def resolve_pending_lease_ttl(timeout_seconds: float | None) -> int:
    """Lease length for one pending capability, in seconds.

    An explicit tool timeout shortens the lease but can never extend it past the
    renewal window — otherwise a long tool timeout would resurrect exactly the
    unbounded-key failure the lease exists to prevent.
    """
    if isinstance(timeout_seconds, (int, float)) and timeout_seconds > 0:
        return max(min(int(timeout_seconds) + 60, HITL_PENDING_LEASE_TTL), 60)
    return HITL_PENDING_LEASE_TTL


def _resume_token_log_id(token: str) -> str:
    """Return a correlation-safe identity for the HITL capability token."""
    return fingerprint_secret(token, namespace="hitl_resume_token")


@dataclass
class HITLDecision:
    """사용자의 HITL 결정

    ``modified_args``는 승인 경로의 것이다 — "오너가 이 도구가 할 일을 고쳤다".
    질문(interrupt_type='question') 경로의 답변은 ``answer``에 담긴다. 두 개를
    한 필드로 합치면 승인 UI가 답변 페이로드를 도구 인자로 실행하게 된다.
    """

    approved: bool
    modified_args: dict[str, Any] | None = None
    answer: dict[str, Any] | None = None
    timestamp: float = field(default_factory=time.time)
    # Internal delivery receipt for recoverable question decisions. Never sent by
    # the resolver and never serialized back into the Redis decision payload.
    delivery_claim_id: str | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "modified_args": self.modified_args,
            "answer": self.answer,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HITLDecision:
        return cls(
            approved=data["approved"],
            modified_args=data.get("modified_args"),
            answer=data.get("answer"),
            timestamp=data.get("timestamp", time.time()),
        )


@dataclass
class PendingHITL:
    """대기 중인 HITL 요청 (인메모리 모드용)"""

    token: str
    tool_name: str
    tool_args: dict[str, Any]
    tool_call_id: str | None
    reason: str
    risk_level: str
    user_id: str | None = None
    session_id: str | None = None
    execution_id: str | None = None
    timeout_seconds: float | None = None
    interrupt_type: str = "approval"
    questions: list[dict[str, Any]] | None = None
    durable_transition_receipt: dict[str, Any] | None = None
    activation_id: str | None = None
    intent_digest: str | None = None
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: HITLDecision | None = None
    waiter_claimed: bool = False
    resolved: bool = False
    created_at: float = field(default_factory=time.time)


def _is_arq_mode() -> bool:
    """arq 워커 모드인지 확인 (단일 진실 소스 사용)"""
    from kait_os_main.core.execution.backend_resolver import is_arq_backend

    return bool(is_arq_backend())


from kait_os_main.core.common.redis_lifecycle import close_redis_async_resource
from kait_os_main.core.common.registry_base import RegistryBase


class HITLRegistry(RegistryBase[Any]):
    """
    HITL 결정 레지스트리 (모드 분기 싱글톤)

    - arq 모드: Redis 기반 (프로세스 간 통신)
    - local 모드: 인메모리 asyncio.Event 기반
    """
    _base_class = object

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def __init__(self):
        # RegistryBase는 __new__ 싱글톤이므로 __init__이 재호출될 수 있습니다.
        # 재호출 시 runtime state(_pending)가 초기화되면 대기 중 HITL 토큰이 유실됩니다.
        if getattr(self, "_runtime_initialized", False):
            return

        super().__init__()
        self._pending: dict[str, PendingHITL] = {}
        self._activations: dict[str, tuple[str, str]] = {}
        self._use_redis: bool | None = None
        self._redis = None
        self._sync_redis = None
        self._pending_index_backfilled = False
        self._runtime_initialized = True
        self._complete_init()

    def _initialize(self) -> None:
        """RegistryBase 초기화 (필요시 추가 로직)"""
        super()._initialize()

    def _should_use_redis(self) -> bool:
        """Redis 사용 여부 결정 (캐싱)"""
        if self._use_redis is not None:
            return self._use_redis

        self._use_redis = _is_arq_mode()
        mode = "Redis (arq)" if self._use_redis else "In-Memory (local)"
        logger.info(f"[HITLRegistry] Using {mode} backend")
        return self._use_redis

    def _get_redis_url(self) -> str:
        """Redis URL 가져오기"""
        try:
            from kait_os_main.core.config import Config

            return str(Config.REDIS_URL)
        except Exception:
            return os.environ.get("REDIS_URL", "redis://localhost:6379/0")

    async def _get_redis(self):
        """Redis 연결 획득 (지연 초기화) - 비동기 클라이언트"""
        if self._redis is None:
            redis_client = None
            try:
                import redis.asyncio as aioredis

                redis_url = self._get_redis_url()
                redis_client = aioredis.from_url(redis_url, decode_responses=True)
                # 연결 테스트
                await redis_client.ping()
                self._redis = redis_client
                logger.info("[HITLRegistry] Connected to Redis (async)")
            except Exception as e:
                logger.warning(f"[HITLRegistry] Redis unavailable: {e}")
                if redis_client is not None:
                    await close_redis_async_resource(redis_client)
                self._redis = None
                raise RuntimeError("[HITLRegistry] Redis backend is unavailable") from e
        return self._redis

    def _get_sync_redis(self):
        """동기 Redis 클라이언트 (FastAPI 엔드포인트용) — 프로세스당 1회 생성해 재사용.

        호출마다 새 연결+ping을 만들면 그 비용 전부가 이벤트루프 위에서 지불된다
        (2026-07-19 py-spy 실측). 재연결은 redis-py 커넥션풀이 소유하고, 유휴 후
        죽은 소켓은 health_check_interval이 걸러낸다.
        """
        if self._sync_redis is not None:
            return self._sync_redis
        redis_client = None
        try:
            redis_client = self._create_sync_redis()
            redis_client.ping()
            self._sync_redis = redis_client
            return redis_client
        except Exception as e:
            logger.warning(f"[HITLRegistry] Sync Redis unavailable: {e}")
            if redis_client is not None:
                self._close_sync_redis(redis_client)
            raise RuntimeError("[HITLRegistry] Redis backend is unavailable") from e

    def _create_sync_redis(self):
        import redis as redis_lib

        return redis_lib.from_url(
            self._get_redis_url(),
            decode_responses=True,
            health_check_interval=30,
        )

    @staticmethod
    def _close_sync_redis(redis_client: Any) -> None:
        close = getattr(redis_client, "close", None)
        if close is None:
            return
        try:
            close()
        except Exception:
            pass

    # =========================================================================
    # register_pending - 대기 요청 등록
    # =========================================================================

    def register_pending(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        tool_call_id: str | None = None,
        reason: str = "",
        risk_level: str = "moderate",
        user_id: str | None = None,
        session_id: str | None = None,
        execution_id: str | None = None,
        timeout_seconds: float | None = None,
        interrupt_type: str = "approval",
        questions: list[dict[str, Any]] | None = None,
        durable_transition_receipt: dict[str, Any] | None = None,
    ) -> str:
        """
        대기 중인 HITL 요청 등록

        Returns:
            resume_token: 결정 시 사용할 토큰
        """
        token = f"hitl_{uuid4().hex}"

        if self._should_use_redis():
            # Redis 모드: 동기 Redis 사용
            r = self._get_sync_redis()
            pending_data = {
                "token": token,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "tool_call_id": tool_call_id,
                "reason": reason,
                "risk_level": risk_level,
                "user_id": user_id,
                "session_id": session_id,
                "execution_id": execution_id,
                "timeout_seconds": timeout_seconds,
                "interrupt_type": interrupt_type,
                "questions": questions,
                "durable_transition_receipt": durable_transition_receipt,
                "created_at": time.time(),
            }
            key = f"{HITL_PENDING_PREFIX}{token}"
            # lease는 항상 붙는다. ex=None으로 두면 이 능력은 프로세스보다 오래 산다.
            pending_ttl = resolve_pending_lease_ttl(timeout_seconds)
            # 인덱스 먼저: SET이 실패해도 인덱스의 고아 토큰은 다음 목록 조회가
            # 키 부재를 보고 lazy하게 걷어낸다 (역순이면 키가 인덱스 없이 남는다).
            r.sadd(HITL_PENDING_INDEX_KEY, token)
            r.set(key, json.dumps(pending_data), ex=pending_ttl)
            logger.info(
                "[HITLRegistry] Registered in Redis: token_id=%s, tool=%s, timeout=%s",
                _resume_token_log_id(token),
                tool_name,
                timeout_seconds if timeout_seconds is not None else "none",
            )
            return token

        # 인메모리 모드
        pending = PendingHITL(
            token=token,
            tool_name=tool_name,
            tool_args=tool_args,
            tool_call_id=tool_call_id,
            reason=reason,
            risk_level=risk_level,
            user_id=user_id,
            session_id=session_id,
            execution_id=execution_id,
            timeout_seconds=timeout_seconds,
            interrupt_type=interrupt_type,
            questions=questions,
            durable_transition_receipt=durable_transition_receipt,
        )
        self._pending[token] = pending
        logger.info(
            "[HITLRegistry] Registered in-memory: token_id=%s, tool=%s, timeout=%s",
            _resume_token_log_id(token),
            tool_name,
            timeout_seconds if timeout_seconds is not None else "none",
        )
        return token

    _ACTIVATE_REDIS_LUA = """
local activation_key = KEYS[1]
local pending_key = KEYS[2]
local index_key = KEYS[3]
local activation_id = ARGV[1]
local intent_digest = ARGV[2]
local token = ARGV[3]
local pending_json = ARGV[4]
local pending_ttl = ARGV[5]
local activation_ttl = ARGV[6]

local existing_json = redis.call('GET', activation_key)
if existing_json then
    local existing = cjson.decode(existing_json)
    if existing['intent_digest'] ~= intent_digest then
        return {'conflict', ''}
    end
    local existing_token = existing['token']
    local existing_pending_key = 'hitl:pending:' .. existing_token
    local existing_decision_key = 'hitl:decision:' .. existing_token
    if redis.call('EXISTS', existing_pending_key) == 1 or redis.call('EXISTS', existing_decision_key) == 1 then
        return {'existing', existing_token}
    end
    redis.call('DEL', activation_key)
end

redis.call('SET', pending_key, pending_json, 'EX', pending_ttl)
redis.call('SADD', index_key, token)
redis.call('SET', activation_key, cjson.encode({
    activation_id = activation_id,
    intent_digest = intent_digest,
    token = token
}), 'EX', activation_ttl)
return {'activated', token}
"""

    def activate_pending(
        self,
        *,
        activation_id: str,
        intent_digest: str,
        tool_name: str,
        tool_args: dict[str, Any],
        tool_call_id: str | None = None,
        reason: str = "",
        risk_level: str = "moderate",
        user_id: str | None = None,
        session_id: str | None = None,
        execution_id: str | None = None,
        timeout_seconds: float | None = None,
        interrupt_type: str = "approval",
        questions: list[dict[str, Any]] | None = None,
        durable_transition_receipt: dict[str, Any] | None = None,
    ) -> str:
        """Idempotently activate one committed semantic wait transition."""
        normalized_activation_id = str(activation_id or "").strip()
        normalized_intent_digest = str(intent_digest or "").strip()
        if not normalized_activation_id or not normalized_intent_digest:
            raise RuntimeError("HITL pending activation requires transition identity and intent digest")

        if self._should_use_redis():
            token = f"hitl_{uuid4().hex}"
            pending_data = {
                "token": token,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "tool_call_id": tool_call_id,
                "reason": reason,
                "risk_level": risk_level,
                "user_id": user_id,
                "session_id": session_id,
                "execution_id": execution_id,
                "timeout_seconds": timeout_seconds,
                "interrupt_type": interrupt_type,
                "questions": questions,
                "durable_transition_receipt": durable_transition_receipt,
                "activation_id": normalized_activation_id,
                "intent_digest": normalized_intent_digest,
                "created_at": time.time(),
            }
            r = self._get_sync_redis()
            result = r.eval(
                self._ACTIVATE_REDIS_LUA,
                3,
                f"{HITL_ACTIVATION_PREFIX}{normalized_activation_id}",
                f"{HITL_PENDING_PREFIX}{token}",
                HITL_PENDING_INDEX_KEY,
                normalized_activation_id,
                normalized_intent_digest,
                token,
                json.dumps(pending_data),
                str(resolve_pending_lease_ttl(timeout_seconds)),
                str(HITL_TTL),
            )
            status = str(result[0] if isinstance(result, (list, tuple)) and result else "")
            resolved_token = str(result[1] if isinstance(result, (list, tuple)) and len(result) > 1 else "")
            if status == "conflict" or not resolved_token:
                raise RuntimeError("HITL pending activation conflicts with committed transition")
            return resolved_token

        existing = self._activations.get(normalized_activation_id)
        if existing is not None:
            existing_digest, existing_token = existing
            if existing_digest != normalized_intent_digest:
                raise RuntimeError("HITL pending activation conflicts with committed transition")
            if existing_token in self._pending:
                return existing_token
            # The activation record is only a replay index, not a capability. If
            # its pending state has disappeared, a live replaying continuation
            # must receive a fresh capability rather than a dead token.
            self._activations.pop(normalized_activation_id, None)

        token = self.register_pending(
            tool_name=tool_name,
            tool_args=tool_args,
            tool_call_id=tool_call_id,
            reason=reason,
            risk_level=risk_level,
            user_id=user_id,
            session_id=session_id,
            execution_id=execution_id,
            timeout_seconds=timeout_seconds,
            interrupt_type=interrupt_type,
            questions=questions,
            durable_transition_receipt=durable_transition_receipt,
        )
        pending = self._pending[token]
        pending.activation_id = normalized_activation_id
        pending.intent_digest = normalized_intent_digest
        self._activations[normalized_activation_id] = (normalized_intent_digest, token)
        return token

    def _retire_memory_activation(self, pending: PendingHITL) -> None:
        """Retire an activation replay index when its capability leaves memory."""
        activation_id = str(pending.activation_id or "").strip()
        if not activation_id:
            return
        existing = self._activations.get(activation_id)
        if existing is not None and existing[1] == pending.token:
            self._activations.pop(activation_id, None)

    # =========================================================================
    # wait_for_decision - 결정 대기
    # =========================================================================

    async def wait_for_decision(
        self,
        token: str,
        timeout: float | None = None,
    ) -> HITLDecision | None:
        """
        HITL 결정을 기다립니다.

        Args:
            token: register_pending에서 반환된 토큰
            timeout: 최대 대기 시간 (초), None이면 무제한 대기

        Returns:
            HITLDecision 또는 None (타임아웃)
        """
        if self._should_use_redis():
            return await self._wait_for_decision_redis(token, timeout)
        else:
            return await self._wait_for_decision_memory(token, timeout)

    _READ_REDIS_DECISION_STATE_LUA = """
local decision_key = KEYS[1]
local pending_key = KEYS[2]
local index_key = KEYS[3]
local claim_key = KEYS[4]
local token = ARGV[1]
local waiter_id = ARGV[2]
local claim_ttl = tonumber(ARGV[3])
local decision_ttl = tonumber(ARGV[4])

local decision = redis.call('GET', decision_key)
if decision then
    local record = cjson.decode(decision)
    if record['interrupt_type'] == 'question' then
        if record['claim_protocol'] ~= 'sidecar_v1' then
            return {'claimed', ''}
        end
        local claim_owner = redis.call('GET', claim_key)
        if claim_owner and claim_owner ~= waiter_id then
            return {'claimed', ''}
        end
        redis.call('SET', claim_key, waiter_id, 'EX', claim_ttl)
        redis.call('EXPIRE', decision_key, decision_ttl)
        return {'decision', decision}
    end
    redis.call('DEL', decision_key)
    redis.call('DEL', claim_key)
    return {'decision', decision}
end
redis.call('DEL', claim_key)
if redis.call('EXISTS', pending_key) == 0 then
    return {'missing', ''}
end
return {'pending', ''}
"""

    _CLAIM_REDIS_TIMEOUT_LUA = """
local decision_key = KEYS[1]
local pending_key = KEYS[2]
local index_key = KEYS[3]
local claim_key = KEYS[4]
local token = ARGV[1]
local waiter_id = ARGV[2]
local claim_ttl = tonumber(ARGV[3])
local decision_ttl = tonumber(ARGV[4])

local decision = redis.call('GET', decision_key)
if decision then
    local record = cjson.decode(decision)
    if record['interrupt_type'] == 'question' then
        if record['claim_protocol'] ~= 'sidecar_v1' then
            return {'claimed', ''}
        end
        local claim_owner = redis.call('GET', claim_key)
        if claim_owner and claim_owner ~= waiter_id then
            return {'claimed', ''}
        end
        redis.call('SET', claim_key, waiter_id, 'EX', claim_ttl)
        redis.call('EXPIRE', decision_key, decision_ttl)
        return {'decision', decision}
    end
    redis.call('DEL', decision_key)
    redis.call('DEL', claim_key)
    return {'decision', decision}
end
redis.call('DEL', claim_key)
if redis.call('EXISTS', pending_key) == 0 then
    return {'missing', ''}
end
redis.call('DEL', pending_key)
redis.call('SREM', index_key, token)
return {'timeout', ''}
"""

    @staticmethod
    def _parse_redis_wait_state(raw: Any) -> tuple[str, str | None]:
        """Parse the atomic Redis waiter state without interpreting its decision record."""
        if not isinstance(raw, (list, tuple)) or len(raw) < 1:
            raise RuntimeError("[HITLRegistry] Invalid Redis wait-state response")
        state = str(raw[0] or "").strip().lower()
        payload = str(raw[1]) if len(raw) > 1 and raw[1] not in (None, "") else None
        if state not in {"decision", "claimed", "pending", "missing", "timeout"}:
            raise RuntimeError(f"[HITLRegistry] Unknown Redis wait state: {state or 'empty'}")
        return state, payload

    @staticmethod
    def _decode_redis_decision_record(
        payload: str,
        *,
        delivery_claim_id: str | None = None,
    ) -> HITLDecision:
        raw = json.loads(payload)
        if not isinstance(raw, dict):
            raise RuntimeError("[HITLRegistry] Invalid Redis decision record")
        # Question claim metadata lives in a separate Redis key so the answer JSON
        # is never rewritten. Legacy embedded claim_owner records remain readable.
        decision_data = raw.get("decision") if isinstance(raw.get("decision"), dict) else raw
        decision = HITLDecision.from_dict(decision_data)
        claim_owner = delivery_claim_id or raw.get("claim_owner")
        if raw.get("interrupt_type") == "question" and isinstance(claim_owner, str):
            decision.delivery_claim_id = claim_owner
        return decision

    async def _read_redis_decision_state(
        self,
        redis: Any,
        *,
        decision_key: str,
        pending_key: str,
        token: str,
        waiter_id: str = "direct_waiter",
        claim_timeout: bool = False,
    ) -> tuple[str, str | None]:
        script = self._CLAIM_REDIS_TIMEOUT_LUA if claim_timeout else self._READ_REDIS_DECISION_STATE_LUA
        claim_key = f"{HITL_DECISION_CLAIM_PREFIX}{token}"
        raw = await redis.eval(
            script,
            4,
            decision_key,
            pending_key,
            HITL_PENDING_INDEX_KEY,
            claim_key,
            token,
            waiter_id,
            str(HITL_QUESTION_DELIVERY_CLAIM_TTL),
            str(HITL_TTL),
        )
        return self._parse_redis_wait_state(raw)

    _ACK_QUESTION_DECISION_LUA = """
local decision_key = KEYS[1]
local claim_key = KEYS[2]
local waiter_id = ARGV[1]
local decision = redis.call('GET', decision_key)
if not decision then
    redis.call('DEL', claim_key)
    return 0
end
local record = cjson.decode(decision)
if record['interrupt_type'] ~= 'question' or redis.call('GET', claim_key) ~= waiter_id then
    return 0
end
redis.call('DEL', decision_key)
redis.call('DEL', claim_key)
return 1
"""

    async def acknowledge_question_decision(self, token: str, claim_id: str | None) -> bool:
        """Delete a question decision only after its ASK tool result was produced."""
        if not claim_id:
            return True
        if not self._should_use_redis():
            return True
        redis = await self._get_redis()
        decision_key = f"{HITL_DECISION_PREFIX}{token}"
        claim_key = f"{HITL_DECISION_CLAIM_PREFIX}{token}"
        acknowledged = await redis.eval(
            self._ACK_QUESTION_DECISION_LUA,
            2,
            decision_key,
            claim_key,
            claim_id,
        )
        return int(acknowledged or 0) == 1

    _RENEW_QUESTION_DECISION_CLAIM_LUA = """
local decision_key = KEYS[1]
local claim_key = KEYS[2]
local waiter_id = ARGV[1]
local claim_ttl = tonumber(ARGV[2])
local decision_ttl = tonumber(ARGV[3])
local decision = redis.call('GET', decision_key)
if not decision then
    redis.call('DEL', claim_key)
    return 0
end
local record = cjson.decode(decision)
if record['interrupt_type'] ~= 'question' or redis.call('GET', claim_key) ~= waiter_id then
    return 0
end
redis.call('SET', claim_key, waiter_id, 'EX', claim_ttl)
redis.call('EXPIRE', decision_key, decision_ttl)
return 1
"""

    async def renew_question_decision_claim(self, token: str, claim_id: str | None) -> bool:
        """Keep one live question continuation as the sole delivery owner."""
        if not claim_id:
            return True
        if not self._should_use_redis():
            return True
        redis = await self._get_redis()
        decision_key = f"{HITL_DECISION_PREFIX}{token}"
        claim_key = f"{HITL_DECISION_CLAIM_PREFIX}{token}"
        renewed = await redis.eval(
            self._RENEW_QUESTION_DECISION_CLAIM_LUA,
            2,
            decision_key,
            claim_key,
            claim_id,
            str(HITL_QUESTION_DELIVERY_CLAIM_TTL),
            str(HITL_TTL),
        )
        return int(renewed or 0) == 1

    async def _claim_redis_waiter(
        self,
        redis: Any,
        *,
        pending_key: str,
        token: str,
        waiter_id: str,
        lease_ttl: int,
    ) -> bool:
        """Claim a waiter sidecar when Redis supports SET NX; keep legacy doubles readable."""
        if not bool(await redis.exists(pending_key)):
            return bool(
                await redis.exists(f"{HITL_DECISION_PREFIX}{token}")
            )
        waiter_key = f"{HITL_WAITER_PREFIX}{token}"
        setter = getattr(redis, "set", None)
        if not callable(setter):
            return True
        claimed = await setter(waiter_key, waiter_id, ex=lease_ttl, nx=True)
        if claimed:
            return True
        owner = await redis.get(waiter_key)
        if owner == waiter_id:
            return True
        logger.warning(
            "[HITLRegistry] Decision waiter already claimed (Redis): token_id=%s",
            _resume_token_log_id(token),
        )
        return False

    async def _wait_for_decision_redis(
        self,
        token: str,
        timeout: float | None,
    ) -> HITLDecision | None:
        """Redis 폴링으로 결정 대기"""
        redis = await self._get_redis()

        decision_key = f"{HITL_DECISION_PREFIX}{token}"
        pending_key = f"{HITL_PENDING_PREFIX}{token}"

        start_time = time.time()
        activation_key: str | None = None
        try:
            pending_json = await redis.get(pending_key)
            pending_data = json.loads(pending_json) if pending_json else None
            activation_id = (
                str(pending_data.get("activation_id") or "").strip()
                if isinstance(pending_data, dict)
                else ""
            )
            if activation_id:
                activation_key = f"{HITL_ACTIVATION_PREFIX}{activation_id}"
        except Exception:
            activation_key = None

        poll_interval = 0.1  # 100ms - 사용자 응답성 향상 (Redis GET은 <1ms)
        lease_ttl = resolve_pending_lease_ttl(timeout)
        last_renewed_at = start_time
        waiter_id = f"waiter_{uuid4().hex}"
        if not await self._claim_redis_waiter(
            redis,
            pending_key=pending_key,
            token=token,
            waiter_id=waiter_id,
            lease_ttl=lease_ttl,
        ):
            return None
        waiter_key = f"{HITL_WAITER_PREFIX}{token}"

        logger.info("[HITLRegistry] Waiting for decision (Redis): token_id=%s", _resume_token_log_id(token))

        while True:
            # 이 갱신이 "대기자가 아직 살아 있다"는 유일한 증거다. 여기서 손을
            # 떼면(프로세스 사망·강제 종료·재시작) 능력은 lease와 함께 만료된다.
            now = time.time()
            if now - last_renewed_at >= HITL_PENDING_LEASE_RENEW_INTERVAL:
                try:
                    await redis.expire(pending_key, lease_ttl)
                    if callable(getattr(redis, "set", None)):
                        await redis.expire(waiter_key, lease_ttl)
                    if activation_key is not None:
                        await redis.expire(activation_key, lease_ttl)
                except Exception as exc:  # noqa: BLE001
                    # 갱신 실패는 대기를 깨지 않는다 — 다음 주기에 다시 시도하고,
                    # 끝내 실패하면 능력이 만료되는 쪽이 유령으로 남는 쪽보다 안전하다.
                    logger.warning(
                        "[HITLRegistry] Lease renewal failed: token_id=%s, error=%s",
                        _resume_token_log_id(token),
                        exc,
                    )
                last_renewed_at = now

            state, decision_data = await self._read_redis_decision_state(
                redis,
                decision_key=decision_key,
                pending_key=pending_key,
                token=token,
                waiter_id=waiter_id,
            )
            if state == "decision" and decision_data:
                decision = self._decode_redis_decision_record(
                    decision_data,
                    delivery_claim_id=waiter_id,
                )
                logger.info(
                    "[HITLRegistry] Decision received: token_id=%s, approved=%s",
                    _resume_token_log_id(token),
                    decision.approved,
                )
                return decision
            if state == "claimed":
                await asyncio.sleep(poll_interval)
                continue
            if state == "missing":
                logger.warning(
                    "[HITLRegistry] Pending token missing before decision: token_id=%s",
                    _resume_token_log_id(token),
                )
                return None

            if timeout is not None and timeout > 0 and (time.time() - start_time) >= timeout:
                # Timeout and resolve compete through one atomic Redis claim. If the
                # resolver won, its durable decision is returned; if timeout won, a
                # later resolve must fail instead of being acknowledged and then lost.
                terminal_state, terminal_data = await self._read_redis_decision_state(
                    redis,
                    decision_key=decision_key,
                    pending_key=pending_key,
                    token=token,
                    waiter_id=waiter_id,
                    claim_timeout=True,
                )
                if terminal_state == "decision" and terminal_data:
                    decision = self._decode_redis_decision_record(
                        terminal_data,
                        delivery_claim_id=waiter_id,
                    )
                    logger.info(
                        "[HITLRegistry] Decision won timeout race: token_id=%s, approved=%s",
                        _resume_token_log_id(token),
                        decision.approved,
                    )
                    return decision
                logger.warning("[HITLRegistry] Timeout: token_id=%s", _resume_token_log_id(token))
                return None

            await asyncio.sleep(poll_interval)

    async def _wait_for_decision_memory(
        self,
        token: str,
        timeout: float | None,
    ) -> HITLDecision | None:
        """인메모리 asyncio.Event로 결정 대기"""
        pending = self._pending.get(token)
        if not pending:
            logger.warning("[HITLRegistry] Unknown token: token_id=%s", _resume_token_log_id(token))
            return None
        if pending.waiter_claimed:
            logger.warning(
                "[HITLRegistry] Decision waiter already claimed (in-memory): token_id=%s",
                _resume_token_log_id(token),
            )
            return None
        pending.waiter_claimed = True

        logger.info(
            "[HITLRegistry] Waiting for decision (in-memory): token_id=%s",
            _resume_token_log_id(token),
        )

        try:
            if timeout is None:
                await pending.event.wait()
            else:
                await asyncio.wait_for(pending.event.wait(), timeout=timeout)
            decision = pending.decision
            logger.info(
                "[HITLRegistry] Decision received: token_id=%s, approved=%s",
                _resume_token_log_id(token),
                decision.approved if decision else None,
            )
            return decision
        except TimeoutError:
            logger.warning("[HITLRegistry] Timeout: token_id=%s", _resume_token_log_id(token))
            return None
        finally:
            if self._pending.get(token) is pending:
                self._pending.pop(token, None)
            self._retire_memory_activation(pending)

    # =========================================================================
    # resolve - 결정 전달
    # =========================================================================

    def resolve(
        self,
        token: str,
        approved: bool,
        modified_args: dict[str, Any] | None = None,
        answer: dict[str, Any] | None = None,
    ) -> bool:
        """
        HITL 결정 전달 (API 엔드포인트에서 호출)

        Returns:
            True if token was found and resolved
        """
        if self._should_use_redis():
            return self._resolve_redis(token, approved, modified_args, answer)
        else:
            return self._resolve_memory(token, approved, modified_args, answer)

    _RESOLVE_LIVE_WAITER_REDIS_LUA = """
local pending_key = KEYS[1]
local decision_key = KEYS[2]
local index_key = KEYS[3]
local waiter_key = KEYS[4]
local token = ARGV[1]
local decision_json = ARGV[2]
local ttl_seconds = ARGV[3]

local pending_json = redis.call('GET', pending_key)
if not pending_json then
    return 0
end
if redis.call('EXISTS', waiter_key) == 0 then
    return 2
end
local pending = cjson.decode(pending_json)
local interrupt_type = pending['interrupt_type'] or 'approval'
local protocol_field = ''
if interrupt_type == 'question' then
    protocol_field = ',"claim_protocol":"sidecar_v1"'
end
local record = '{"interrupt_type":' .. cjson.encode(interrupt_type) .. protocol_field .. ',"decision":' .. decision_json .. '}'
redis.call('SET', decision_key, record, 'EX', ttl_seconds)
redis.call('DEL', pending_key)
redis.call('SREM', index_key, token)
return 1
"""

    async def wait_for_live_waiter_claim(
        self,
        token: str,
        *,
        timeout: float = 0.25,
    ) -> bool:
        """Allow the producer-to-waiter handoff to settle before declaring no waiter."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if self._should_use_redis():
                redis = await self._get_redis()
                claimed = bool(await redis.exists(f"{HITL_WAITER_PREFIX}{token}"))
            else:
                pending = self._pending.get(token)
                claimed = bool(pending is not None and pending.waiter_claimed)
            if claimed:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)

    def resolve_live_waiter(
        self,
        token: str,
        approved: bool,
        modified_args: dict[str, Any] | None = None,
        answer: dict[str, Any] | None = None,
    ) -> bool:
        """Publish only when one waiter has already claimed the transient capability.

        False leaves an unclaimed pending capability untouched so durable admission
        may decide whether the parked source needs a linked successor.
        """
        if self._should_use_redis():
            r = self._get_sync_redis()
            decision = HITLDecision(
                approved=approved,
                modified_args=modified_args,
                answer=answer,
            )
            published = r.eval(
                self._RESOLVE_LIVE_WAITER_REDIS_LUA,
                4,
                f"{HITL_PENDING_PREFIX}{token}",
                f"{HITL_DECISION_PREFIX}{token}",
                HITL_PENDING_INDEX_KEY,
                f"{HITL_WAITER_PREFIX}{token}",
                token,
                json.dumps(decision.to_dict()),
                str(HITL_TTL),
            )
            return int(published or 0) == 1

        pending = self._pending.get(token)
        if pending is None or pending.resolved or not pending.waiter_claimed:
            return False
        return self._resolve_memory(token, approved, modified_args, answer)

    async def wait_for_live_waiter_consumption(
        self,
        token: str,
        *,
        interrupt_type: str,
        timeout: float = 1.0,
    ) -> bool:
        """Observe that the claimed waiter actually took delivery of publication."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        normalized_type = str(interrupt_type or "approval").strip().lower()
        while True:
            if self._should_use_redis():
                redis = await self._get_redis()
                decision_exists = bool(
                    await redis.exists(f"{HITL_DECISION_PREFIX}{token}")
                )
                if normalized_type == "question":
                    consumed = bool(
                        await redis.exists(f"{HITL_DECISION_CLAIM_PREFIX}{token}")
                    )
                else:
                    consumed = not decision_exists
            else:
                consumed = token not in self._pending
            if consumed:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)

    def discard_pending(self, token: str) -> bool:
        """Revoke one unconsumed transient capability after durable successor admission."""
        if self._should_use_redis():
            r = self._get_sync_redis()
            removed = r.delete(
                f"{HITL_PENDING_PREFIX}{token}",
                f"{HITL_DECISION_PREFIX}{token}",
                f"{HITL_DECISION_CLAIM_PREFIX}{token}",
                f"{HITL_WAITER_PREFIX}{token}",
            )
            r.srem(HITL_PENDING_INDEX_KEY, token)
            return bool(removed)
        pending = self._pending.pop(token, None)
        if pending is None:
            return False
        self._retire_memory_activation(pending)
        pending.event.set()
        return True

    _RESOLVE_REDIS_LUA = """
local pending_key = KEYS[1]
local decision_key = KEYS[2]
local index_key = KEYS[3]
local token = ARGV[1]
local decision_json = ARGV[2]
local ttl_seconds = ARGV[3]

local pending_json = redis.call('GET', pending_key)
if not pending_json then
    return 0
end

local pending = cjson.decode(pending_json)
local interrupt_type = pending['interrupt_type'] or 'approval'
local protocol_field = ''
if interrupt_type == 'question' then
    protocol_field = ',"claim_protocol":"sidecar_v1"'
end
local record = '{"interrupt_type":' .. cjson.encode(interrupt_type) .. protocol_field .. ',"decision":' .. decision_json .. '}'
redis.call('SET', decision_key, record, 'EX', ttl_seconds)
redis.call('DEL', pending_key)
redis.call('SREM', index_key, token)
return 1
"""

    def _resolve_redis(
        self,
        token: str,
        approved: bool,
        modified_args: dict[str, Any] | None,
        answer: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically consume one pending capability and publish its decision."""
        r = self._get_sync_redis()
        pending_key = f"{HITL_PENDING_PREFIX}{token}"
        decision_key = f"{HITL_DECISION_PREFIX}{token}"
        decision = HITLDecision(approved=approved, modified_args=modified_args, answer=answer)
        consumed = r.eval(
            self._RESOLVE_REDIS_LUA,
            3,
            pending_key,
            decision_key,
            HITL_PENDING_INDEX_KEY,
            token,
            json.dumps(decision.to_dict()),
            str(HITL_TTL),
        )
        if int(consumed or 0) != 1:
            logger.warning(
                "[HITLRegistry] Unknown or already resolved token (Redis): token_id=%s",
                _resume_token_log_id(token),
            )
            return False

        logger.info(
            "[HITLRegistry] Resolved and consumed (Redis): token_id=%s, approved=%s",
            _resume_token_log_id(token),
            approved,
        )
        return True

    def _resolve_memory(
        self,
        token: str,
        approved: bool,
        modified_args: dict[str, Any] | None,
        answer: dict[str, Any] | None = None,
    ) -> bool:
        """인메모리 Event 시그널"""
        pending = self._pending.get(token)
        if not pending or pending.resolved:
            logger.warning(
                "[HITLRegistry] Unknown or already resolved token (in-memory): token_id=%s",
                _resume_token_log_id(token),
            )
            return False

        pending.resolved = True
        pending.decision = HITLDecision(
            approved=approved, modified_args=modified_args, answer=answer
        )
        pending.event.set()

        logger.info(
            "[HITLRegistry] Resolved (in-memory): token_id=%s, approved=%s",
            _resume_token_log_id(token),
            approved,
        )
        return True

    # =========================================================================
    # get_pending_info - 대기 정보 조회
    # =========================================================================

    def get_pending_info(self, token: str) -> dict[str, Any] | None:
        """대기 중인 HITL 정보 조회"""
        if self._should_use_redis():
            return self._get_pending_info_redis(token)
        else:
            return self._get_pending_info_memory(token)

    def list_pending_infos(self) -> list[dict[str, Any]]:
        """대기 중인 HITL 정보 목록 조회."""
        if self._should_use_redis():
            return self._list_pending_infos_redis()
        return self._list_pending_infos_memory()

    def _get_pending_info_redis(self, token: str) -> dict[str, Any] | None:
        """Redis에서 대기 정보 조회"""
        r = self._get_sync_redis()
        key = f"{HITL_PENDING_PREFIX}{token}"
        data = r.get(key)
        if not data:
            return None
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            return None
        return cast(dict[str, Any], parsed)

    def _get_pending_info_memory(self, token: str) -> dict[str, Any] | None:
        """인메모리에서 대기 정보 조회"""
        pending = self._pending.get(token)
        if not pending:
            return None
        return {
            "token": pending.token,
            "tool_name": pending.tool_name,
            "tool_args": pending.tool_args,
            "tool_call_id": pending.tool_call_id,
            "reason": pending.reason,
            "risk_level": pending.risk_level,
            "user_id": pending.user_id,
            "session_id": pending.session_id,
            "execution_id": pending.execution_id,
            "timeout_seconds": pending.timeout_seconds,
            "interrupt_type": pending.interrupt_type,
            "questions": pending.questions,
            "durable_transition_receipt": pending.durable_transition_receipt,
            "activation_id": pending.activation_id,
            "intent_digest": pending.intent_digest,
            "created_at": pending.created_at,
        }

    def _ensure_pending_index(self, r) -> None:
        """구버전 코드가 인덱스 없이/만료 없이 남긴 pending 키를 프로세스당 1회 백필한다.

        전체 키스페이스 SCAN은 이 백필에서만 허용된다. 조회 경로가 SCAN으로
        돌아가면 키스페이스 크기에 비례해 이벤트루프가 막힌다 (2026-07-19 실측).

        lease 도입 전에 등록된 키는 TTL이 없어 영원히 산다. 여기서 lease를 씌워
        기존 시스템으로 편입시킨다 — 대기자가 아직 살아 있으면 곧바로 갱신해
        유지되고, 죽었으면 조용히 만료된다. 지우지 않고 만료에 맡기는 쪽이
        살아있는 승인을 실수로 없앨 위험이 없다.
        """
        if self._pending_index_backfilled:
            return
        tokens: list[str] = []
        adopted = 0
        for key in r.scan_iter(match=f"{HITL_PENDING_PREFIX}*"):
            tokens.append(key[len(HITL_PENDING_PREFIX):])
            try:
                if int(r.ttl(key)) == -1:
                    r.expire(key, HITL_PENDING_LEASE_TTL)
                    adopted += 1
            except Exception:
                # 백필은 최선 노력이다. 실패해도 인덱스 구성은 계속한다.
                continue
        if tokens:
            r.sadd(HITL_PENDING_INDEX_KEY, *tokens)
        if adopted:
            logger.info(
                "[HITLRegistry] Adopted %d unbounded legacy capabilities into the lease", adopted
            )
        self._pending_index_backfilled = True

    def _list_pending_infos_redis(self) -> list[dict[str, Any]]:
        r = self._get_sync_redis()
        self._ensure_pending_index(r)
        tokens = sorted(r.smembers(HITL_PENDING_INDEX_KEY))
        if not tokens:
            return []
        values = r.mget([f"{HITL_PENDING_PREFIX}{token}" for token in tokens])
        items: list[dict[str, Any]] = []
        stale: list[str] = []
        for token, data in zip(tokens, values):
            if not data:
                # TTL 만료 등으로 키만 사라진 토큰 — 인덱스에서 lazy 정리.
                stale.append(token)
                continue
            try:
                parsed = json.loads(data)
            except Exception:
                continue
            if isinstance(parsed, dict):
                items.append(parsed)
        if stale:
            r.srem(HITL_PENDING_INDEX_KEY, *stale)
        return items

    def _list_pending_infos_memory(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for token in list(self._pending.keys()):
            info = self._get_pending_info_memory(token)
            if info is not None:
                items.append(info)
        return items

    def find_pending_info(
        self,
        *,
        session_id: str | None = None,
        execution_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        """session/execution/user 바인딩으로 현재 pending HITL 요청을 찾는다."""
        session_text = str(session_id).strip() if session_id is not None else ""
        execution_text = str(execution_id).strip() if execution_id is not None else ""
        user_text = str(user_id).strip() if user_id is not None else ""

        candidates: list[dict[str, Any]] = []
        for info in self.list_pending_infos():
            if not isinstance(info, dict):
                continue
            if session_text and str(info.get("session_id") or "").strip() != session_text:
                continue
            if execution_text and str(info.get("execution_id") or "").strip() != execution_text:
                continue
            if user_text and str(info.get("user_id") or "").strip() != user_text:
                continue
            candidates.append(info)

        if not candidates:
            return None

        candidates.sort(
            key=lambda item: float(item.get("created_at") or 0.0),
            reverse=True,
        )
        return candidates[0]

    def clear_pending_for_execution(self, execution_id: str | None) -> int:
        """Remove pending HITL requests owned by one terminal/cancelled execution."""
        execution_text = str(execution_id or "").strip()
        return self.clear_pending_for_executions({execution_text} if execution_text else set())

    def clear_pending_for_executions(self, execution_ids: list[str] | tuple[str, ...] | set[str]) -> int:
        """Clear approval capabilities that can no longer be resolved by their execution.

        Execution cancellation is authoritative terminalization. Leaving its HITL
        capability in Redis/in-memory state makes runtime status advertise a dead
        Review action after the waiter has already exited.
        """
        normalized_ids = {
            str(execution_id or "").strip()
            for execution_id in execution_ids
            if str(execution_id or "").strip()
        }
        if not normalized_ids:
            return 0

        if self._should_use_redis():
            r = self._get_sync_redis()
            self._ensure_pending_index(r)
            tokens = sorted(r.smembers(HITL_PENDING_INDEX_KEY))
            if not tokens:
                return 0
            values = r.mget([f"{HITL_PENDING_PREFIX}{token}" for token in tokens])
            removed = 0
            cleared: list[str] = []
            for token, data in zip(tokens, values):
                if not data:
                    cleared.append(token)
                    continue
                try:
                    parsed = json.loads(data)
                except Exception:
                    continue
                if not isinstance(parsed, dict):
                    continue
                if str(parsed.get("execution_id") or "").strip() not in normalized_ids:
                    continue
                if r.delete(
                    f"{HITL_PENDING_PREFIX}{token}",
                    f"{HITL_DECISION_PREFIX}{token}",
                    f"{HITL_DECISION_CLAIM_PREFIX}{token}",
                    f"{HITL_WAITER_PREFIX}{token}",
                ):
                    removed += 1
                cleared.append(token)
            if cleared:
                r.srem(HITL_PENDING_INDEX_KEY, *cleared)
            return removed

        removed = 0
        for token, pending in list(self._pending.items()):
            if str(pending.execution_id or "").strip() not in normalized_ids:
                continue
            self._pending.pop(token, None)
            self._retire_memory_activation(pending)
            pending.event.set()
            removed += 1
        return removed

    # =========================================================================
    # 유틸리티
    # =========================================================================

    def cleanup_expired(self, max_age: float = 600.0) -> int:
        """만료된 대기 요청 정리 (인메모리 모드용)"""
        if self._should_use_redis():
            # Redis는 TTL로 자동 정리
            return 0

        now = time.time()
        expired = [token for token, pending in self._pending.items() if now - pending.created_at > max_age]
        for token in expired:
            pending = self._pending.pop(token, None)
            if pending:
                self._retire_memory_activation(pending)
                pending.event.set()
        if expired:
            logger.info("[HITLRegistry] Cleaned up %d expired requests", len(expired))
        return len(expired)

    async def aclose(self) -> None:
        """Close async Redis resources owned by the registry singleton."""
        if self._redis is not None:
            await close_redis_async_resource(self._redis)
            self._redis = None
        if self._sync_redis is not None:
            self._close_sync_redis(self._sync_redis)
            self._sync_redis = None


def get_hitl_registry() -> HITLRegistry:
    """HITL 레지스트리 싱글톤 반환"""
    return HITLRegistry()


async def shutdown_hitl_registry() -> None:
    """Close HITL registry resources and reset the singleton."""
    registry = HITLRegistry._instance
    if isinstance(registry, HITLRegistry):
        await registry.aclose()
    HITLRegistry.reset_instance()
