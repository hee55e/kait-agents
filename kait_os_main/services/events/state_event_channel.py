"""
State Event Channel - 글로벌 상태 동기화를 위한 이벤트 채널

Organic Sync 시스템에서 REST API 호출 시에도 실시간 동기화를 가능하게 합니다.
실행 세션(execution_id)과 무관하게, 사용자 단위로 이벤트를 브로드캐스트합니다.

Architecture:
    ┌─────────────────────────────────────────────────────────────┐
    │  REST API Router                                            │
    │  (gallery.delete, tools.create, ...)                        │
    └──────────────────────────┬──────────────────────────────────┘
                               │ publish(user_id, event)
                               ▼
    ┌─────────────────────────────────────────────────────────────┐
    │  StateEventChannel                                          │
    │  - User-based pub/sub                                       │
    │  - In-memory queues per user                                │
    │  - TTL-based cleanup                                        │
    └──────────────────────────┬──────────────────────────────────┘
                               │ subscribe(user_id)
                               ▼
    ┌─────────────────────────────────────────────────────────────┐
    │  SSE Endpoint: GET /api/state-events                        │
    │  - Long-lived connection per user                           │
    │  - No synthetic heartbeat events                            │
    └─────────────────────────────────────────────────────────────┘

vs InMemoryEventBus:
    - InMemoryEventBus: execution_id 기반 (단일 실행 세션)
    - StateEventChannel: user_id 기반 (사용자 전체)

Usage:
    # 앱 시작 시
    channel = StateEventChannel()
    set_global_channel(channel)

    # 라우터에서 이벤트 발송
    await channel.publish(user_id, ExecutionEvent(
        event_type=EventType.FILE_CREATED,
        data={"path": "/some/file.txt"}
    ))

    # SSE 엔드포인트에서 구독
    async for event in channel.subscribe(user_id):
        yield event.to_sse()
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from kait_os_main.core.common.events import ExecutionEvent

logger = logging.getLogger(__name__)

# Constants
DEFAULT_QUEUE_SIZE = 100
DEFAULT_TIMEOUT = 3600.0  # 1 hour
CLEANUP_INTERVAL = 60.0  # 1 minute


try:
    import redis.asyncio as redis
except ImportError:
    redis = None

from kait_os_main.core.config import Config
from kait_os_main.core.viewport.base import normalize_identity_text
from kait_os_main.services.events.publish_encoding_guard import (
    build_publish_payload_sample,
    dumps_utf8_safe_json,
)
from kait_os_main.services.events.redis_lifecycle import close_redis_async_resource


def build_state_event_scope_key(
    user_id: str | UUID | None,
    owner_profile_id: str | UUID | None = None,
) -> str | None:
    """
    Build scoped state-event key.

    - default: user-wide channel key (legacy behavior)
    - owner set: (user_id, owner_profile_id) scoped key
    """
    normalized_user_id = normalize_identity_text(user_id)
    if not normalized_user_id:
        return None
    normalized_owner_profile_id = normalize_identity_text(owner_profile_id)
    if not normalized_owner_profile_id:
        return normalized_user_id
    return f"{normalized_user_id}|{normalized_owner_profile_id}"


class StateEventSubscription:
    """Registration-acknowledged local queue subscription.

    The queue is installed before this object is returned, so callers may build
    snapshots without losing state events published during the bootstrap window.
    """

    def __init__(
        self,
        *,
        owner: "StateEventChannel",
        scope_key: str,
        queue: asyncio.Queue,
        timeout: float | None,
    ) -> None:
        self._owner = owner
        self._scope_key = scope_key
        self._queue = queue
        self._timeout = timeout
        self._started_at = time.time()
        self._closed = False

    def __aiter__(self) -> "StateEventSubscription":
        return self

    async def __anext__(self) -> dict[str, Any]:
        while not self._closed:
            if self._timeout is not None and time.time() - self._started_at > self._timeout:
                await self.aclose()
                raise StopAsyncIteration
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            return event
        raise StopAsyncIteration

    async def aclose(self) -> None:
        if self._closed and self._queue is None:
            return
        queue = self._queue
        self._queue = None
        self._closed = True
        await self._owner._close_subscription_queue(self._scope_key, queue)


class StateEventChannel:
    """
    사용자 단위 상태 이벤트 채널.

    Redis Pub/Sub을 지원하여 멀티 프로세스(API 서버 <-> Worker) 간
    이벤트 동기화를 처리합니다.

    각 사용자는 여러 개의 클라이언트(브라우저 탭)를 가질 수 있으며,
    모든 클라이언트가 동일한 이벤트를 수신합니다.
    """

    def __init__(
        self,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        timeout: float = DEFAULT_TIMEOUT,
        redis_url: str | None = None,
    ):
        self._queue_size = queue_size
        self._timeout = timeout
        self.redis_url = redis_url or Config.REDIS_URL

        # user_id -> list of subscriber queues
        self._subscribers: dict[str, list[asyncio.Queue]] = defaultdict(list)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

        # Cleanup tracking
        self._last_activity: dict[str, float] = {}
        self._cleanup_task: asyncio.Task | None = None

        # Redis logic
        self._redis: redis.Redis | None = None
        self._redis_tasks: dict[str, asyncio.Task] = {}  # user_id -> listener task
        self._redis_ready: dict[str, asyncio.Future[None]] = {}
        self._persistent_queues: set[asyncio.Queue] = set()

    async def start(self) -> None:
        """서비스 시작 (Redis 연결 및 정리 태스크)"""
        # 1. Connect to Redis
        if self._redis is None and redis is not None and self.redis_url:
            redis_client = None
            try:
                redis_client = redis.from_url(
                    self.redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                )
                await redis_client.ping()
                self._redis = redis_client
                logger.info(f"[StateEventChannel] Connected to Redis: {self.redis_url}")
            except Exception as e:
                logger.warning(f"[StateEventChannel] Redis connection failed (running in local mode): {e}")
                if redis_client is not None:
                    await close_redis_async_resource(redis_client)
                self._redis = None

        # 2. Start cleanup task
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def stop(self) -> None:
        """채널 종료 - 모든 구독자에게 종료 신호 전송"""
        logger.info("StateEventChannel stopping - notifying all subscribers...")

        # 1. Cleanup task 취소
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        # 2. 모든 구독자에게 shutdown 이벤트 전송 및 큐 비우기
        all_user_ids = list(self._subscribers.keys())
        for user_id in all_user_ids:
            async with self._locks[user_id]:
                queues = self._subscribers.pop(user_id, [])
                for q in queues:
                    self._persistent_queues.discard(q)
                    try:
                        # 큐 비우기
                        while not q.empty():
                            try:
                                q.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                        # 종료 신호 전송
                        q.put_nowait({"event": "shutdown", "data": {"reason": "server_shutdown"}})
                    except Exception as e:
                        logger.debug(f"Error sending shutdown to queue: {e}")

                self._last_activity.pop(user_id, None)

        # 3. Redis 리스너 정리
        redis_listener_tasks = list(self._redis_tasks.values())
        for task in redis_listener_tasks:
            task.cancel()
        if redis_listener_tasks:
            await asyncio.gather(*redis_listener_tasks, return_exceptions=True)
        self._redis_tasks.clear()
        for ready in self._redis_ready.values():
            if not ready.done():
                ready.cancel()
        self._redis_ready.clear()
        self._persistent_queues.clear()

        # 4. Redis 연결 해제
        if self._redis:
            await close_redis_async_resource(self._redis)
            self._redis = None

        # 5. locks 정리
        self._locks.clear()
        logger.info(f"StateEventChannel stopped - {len(all_user_ids)} users disconnected")

    async def __aenter__(self) -> StateEventChannel:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.stop()

    async def publish(
        self,
        user_id: str,
        event: ExecutionEvent,
    ) -> None:
        """
        특정 사용자의 모든 구독자에게 이벤트 발송.

        Args:
            user_id: 대상 사용자 ID
            event: 발송할 ExecutionEvent
        """
        if not user_id:
            return

        if isinstance(event, dict):
            event_dict = event
        else:
            event_dict = (
                event.to_dict()
                if hasattr(event, "to_dict")
                else {
                    "event": str(event.event_type.value if hasattr(event.event_type, "value") else event.event_type),
                    "data": getattr(event, "data", None),
                }
            )

        # Redis가 연결되어 있으면 Redis로 발행 (Listener가 받아서 로컬 큐에 넣음)
        if self._redis:
            try:
                channel_name = f"state:user:{user_id}"
                message, sanitized = dumps_utf8_safe_json(event_dict, ensure_ascii=False)
                if sanitized:
                    logger.warning(
                        "[StateEventChannel] Sanitized payload before Redis publish (user=%s, event=%s, sample=%s)",
                        user_id[:8],
                        event_dict.get("event"),
                        build_publish_payload_sample(event_dict),
                    )
                await self._redis.publish(channel_name, message)
                # logger.debug(f"Published to Redis {channel_name}: {event_dict.get('event')}")
                return
            except Exception as e:
                logger.error(f"Redis publish failed: {e}")
                # Fallback to local publish

        # Redis가 없거나 실패하면 로컬 큐에 직접 넣음 (Fall-back)
        await self._publish_local(user_id, event_dict)

    async def _publish_local(self, user_id: str, event_dict: dict[str, Any]) -> None:
        """로컬 구독자 큐에 이벤트 분배"""
        async with self._locks[user_id]:
            queues = list(self._subscribers.get(user_id, []))
            self._last_activity[user_id] = time.time()

        published_count = 0
        for q in queues:
            try:
                q.put_nowait(event_dict)
                published_count += 1
            except asyncio.QueueFull:
                # 큐가 가득 찬 경우 오래된 이벤트 제거 후 재시도
                try:
                    q.get_nowait()
                    q.put_nowait(event_dict)
                    published_count += 1
                except asyncio.QueueEmpty:
                    pass
            except Exception as e:
                logger.debug(f"Failed to publish to queue: {e}")

        if published_count > 0:
            logger.debug(
                f"Published event {event_dict.get('event')} to {published_count} subscribers for user {user_id[:8]}..."
            )

    async def publish_to_all(
        self,
        event: ExecutionEvent,
    ) -> None:
        """
        모든 사용자에게 이벤트 발송 (시스템 공지 등).

        Args:
            event: 발송할 ExecutionEvent
        """
        user_ids = list(self._subscribers.keys())
        for user_id in user_ids:
            await self.publish(user_id, event)

    async def publish_scoped(
        self,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
        event: ExecutionEvent,
    ) -> None:
        """(user_id, owner_profile_id) 스코프로 이벤트 발송."""
        scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return
        await self.publish(scope_key, event)

    async def open_subscription(
        self,
        user_id: str,
        timeout: float | None = None,
        *,
        persistent: bool = False,
    ) -> StateEventSubscription:
        """Register a subscriber queue before returning to close snapshot races."""
        if not user_id:
            raise ValueError("user_id is required")

        resolved_timeout = None if persistent else (self._timeout if timeout is None else timeout)
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        async with self._locks[user_id]:
            self._subscribers[user_id].append(queue)
            if persistent:
                self._persistent_queues.add(queue)
            self._last_activity[user_id] = time.time()
            redis_ready = None
            if self._redis:
                redis_ready = self._redis_ready.get(user_id)
                if redis_ready is None or redis_ready.cancelled():
                    redis_ready = asyncio.get_running_loop().create_future()
                    self._redis_ready[user_id] = redis_ready
                if user_id not in self._redis_tasks:
                    self._redis_tasks[user_id] = asyncio.create_task(
                        self._redis_listener(user_id, ready=redis_ready)
                    )
                    logger.debug(f"Started Redis listener for user {user_id[:8]}")

        if redis_ready is not None:
            try:
                await asyncio.wait_for(asyncio.shield(redis_ready), timeout=5.0)
            except BaseException:
                await self._close_subscription_queue(user_id, queue)
                raise

        return StateEventSubscription(
            owner=self,
            scope_key=user_id,
            queue=queue,
            timeout=resolved_timeout,
        )

    async def open_scoped_subscription(
        self,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None = None,
        timeout: float | None = None,
        *,
        persistent: bool = False,
    ) -> StateEventSubscription:
        """Register a scoped subscriber and return only after local admission."""
        scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            raise ValueError("user_id is required")
        return await self.open_subscription(scope_key, timeout=timeout, persistent=persistent)

    async def _close_subscription_queue(
        self,
        user_id: str,
        queue: asyncio.Queue | None,
    ) -> None:
        if queue is None:
            return
        task_to_cancel: asyncio.Task | None = None
        async with self._locks[user_id]:
            subs = self._subscribers.get(user_id, [])
            self._persistent_queues.discard(queue)
            with suppress(ValueError):
                subs.remove(queue)
            if not subs:
                self._subscribers.pop(user_id, None)
                self._last_activity.pop(user_id, None)
                ready = self._redis_ready.pop(user_id, None)
                if ready is not None and not ready.done():
                    ready.cancel()
                task_to_cancel = self._redis_tasks.pop(user_id, None)
                if task_to_cancel is not None and not task_to_cancel.done():
                    task_to_cancel.cancel()
                    logger.debug(f"Stopped Redis listener for user {user_id[:8]}")
        if task_to_cancel is not None:
            await asyncio.gather(task_to_cancel, return_exceptions=True)

    async def subscribe(
        self,
        user_id: str,
        timeout: float | None = None,
        *,
        persistent: bool = False,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        사용자의 이벤트 구독.

        Args:
            user_id: 구독할 사용자 ID
            timeout: 타임아웃 (기본값: 1시간)

        Yields:
            이벤트 딕셔너리
        """
        if not user_id:
            return

        subscription = await self.open_subscription(user_id, timeout=timeout, persistent=persistent)
        try:
            async for event in subscription:
                yield event
        finally:
            await subscription.aclose()

    async def subscribe_scoped(
        self,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None = None,
        timeout: float | None = None,
        *,
        persistent: bool = False,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """(user_id, owner_profile_id) 스코프 구독."""
        scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return
        async for event in self.subscribe(scope_key, timeout=timeout, persistent=persistent):
            yield event

    async def _redis_listener(
        self,
        user_id: str,
        *,
        ready: asyncio.Future[None] | None = None,
    ) -> None:
        """Redis 채널을 구독하고 로컬 큐로 포워딩."""
        channel_name = f"state:user:{user_id}"
        registered_once = False
        retry_delay = 0.5

        while True:
            pubsub = None
            should_retry = False
            try:
                if self._redis is None:
                    if ready is not None and not ready.done():
                        ready.set_exception(RuntimeError("Redis client is unavailable"))
                    return

                pubsub = self._redis.pubsub()
                await pubsub.subscribe(channel_name)
                registered_once = True
                if ready is not None and not ready.done():
                    ready.set_result(None)

                async for message in pubsub.listen():
                    if message["type"] != "message":
                        continue
                    try:
                        data = json.loads(message["data"])
                        await self._publish_local(user_id, data)
                        retry_delay = 0.5
                    except json.JSONDecodeError:
                        logger.warning(f"Invalid JSON in Redis message: {message['data']}")
                    except Exception as e:
                        logger.error(f"Error processing Redis message: {e}")

                if self._subscribers.get(user_id):
                    logger.warning("Redis listener ended for %s; reconnecting", user_id)
                    should_retry = True
            except asyncio.CancelledError:
                if ready is not None and not ready.done():
                    ready.cancel()
                raise
            except Exception as exc:
                if ready is not None and not ready.done():
                    ready.set_exception(exc)
                if not registered_once:
                    logger.error("Redis listener registration failed for %s: %s", user_id, exc)
                    return
                if self._subscribers.get(user_id) and self._redis is not None:
                    logger.warning("Redis listener error for %s; reconnecting: %s", user_id, exc)
                    should_retry = True
                else:
                    logger.error("Redis listener error for %s: %s", user_id, exc)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(channel_name)
                    except Exception as e:
                        logger.debug(f"Error unsubscribing Redis listener for {user_id}: {e}")
                    try:
                        await close_redis_async_resource(pubsub)
                    except Exception as e:
                        logger.debug(f"Error closing Redis listener pubsub for {user_id}: {e}")

            if not should_retry:
                return
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 5.0)

    def get_subscriber_count(self, user_id: str) -> int:
        """특정 사용자의 구독자 수 조회"""
        return len(self._subscribers.get(user_id, []))

    def get_scoped_subscriber_count(
        self,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None = None,
    ) -> int:
        scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return 0
        return self.get_subscriber_count(scope_key)

    def get_total_subscriber_count(self) -> int:
        """전체 구독자 수 조회"""
        return sum(len(subs) for subs in self._subscribers.values())

    def get_active_user_count(self) -> int:
        """활성 사용자 수 조회"""
        return len(self._subscribers)

    async def _cleanup_loop(self) -> None:
        """비활성 사용자 정리 루프"""
        while True:
            try:
                await asyncio.sleep(CLEANUP_INTERVAL)
                await self._cleanup_inactive()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cleanup loop error: {e}")

    async def _cleanup_inactive(self) -> None:
        """비활성 일반 구독을 정리하되 내부 persistent 구독은 유지."""
        now = time.time()
        inactive_threshold = self._timeout

        inactive_users = []
        for user_id, last_active in list(self._last_activity.items()):
            if now - last_active > inactive_threshold:
                inactive_users.append(user_id)

        for user_id in inactive_users:
            task_to_cancel: asyncio.Task | None = None
            cleaned_count = 0
            async with self._locks[user_id]:
                queues = list(self._subscribers.get(user_id, []))
                persistent_queues = [q for q in queues if q in self._persistent_queues]
                expiring_queues = [q for q in queues if q not in self._persistent_queues]
                cleaned_count = len(expiring_queues)

                for q in expiring_queues:
                    try:
                        q.put_nowait({"event": "timeout", "data": {}})
                    except (asyncio.QueueFull, asyncio.QueueShutDown):
                        pass

                if persistent_queues:
                    self._subscribers[user_id] = persistent_queues
                    self._last_activity[user_id] = now
                else:
                    self._subscribers.pop(user_id, None)
                    self._last_activity.pop(user_id, None)
                    ready = self._redis_ready.pop(user_id, None)
                    if ready is not None and not ready.done():
                        ready.cancel()
                    task_to_cancel = self._redis_tasks.pop(user_id, None)
                    if task_to_cancel is not None and not task_to_cancel.done():
                        task_to_cancel.cancel()

            if task_to_cancel is not None:
                await asyncio.gather(task_to_cancel, return_exceptions=True)
            if cleaned_count:
                logger.debug("Cleaned up %s inactive subscriptions for user %s...", cleaned_count, user_id[:8])


# =========================================
# Singleton Instance
# =========================================

_instance: StateEventChannel | None = None


def get_state_event_channel() -> StateEventChannel:
    """글로벌 StateEventChannel 인스턴스 가져오기"""
    global _instance
    if _instance is None:
        _instance = StateEventChannel()
    return _instance


def set_state_event_channel(channel: StateEventChannel) -> None:
    """글로벌 StateEventChannel 인스턴스 설정"""
    global _instance
    _instance = channel


async def init_state_event_channel() -> StateEventChannel:
    """StateEventChannel 초기화 및 시작"""
    channel = get_state_event_channel()
    await channel.start()
    return channel


async def shutdown_state_event_channel() -> None:
    """StateEventChannel 종료"""
    global _instance
    if _instance:
        await _instance.stop()
        _instance = None
