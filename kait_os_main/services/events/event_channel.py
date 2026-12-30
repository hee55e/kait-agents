"""
Event Channel Service - Redis Pub/Sub 기반 실시간 이벤트 스트리밍

이 서비스는 arq 워커와 클라이언트 사이의 실시간 이벤트 전달을 담당합니다.
워커가 그래프를 실행하면서 이벤트를 발행하고, 클라이언트는 SSE로 구독합니다.

Architecture:
    ┌─────────────┐     publish      ┌─────────────┐     subscribe     ┌─────────────┐
    │  arq Worker │ ─────────────────▶│ Redis Pub/Sub│◀───────────────── │ SSE Client  │
    │ (executor)  │                   │   Channel   │                   │  (browser)  │
    └─────────────┘                   └─────────────┘                   └─────────────┘

Channel Naming:
    execution:{execution_id} - 특정 실행의 이벤트 채널

Event Format:
    {
        "event": "llm_token" | "tool_call" | "node_start" | "node_complete" | "error" | "complete",
        "data": { ... },
        "timestamp": "2025-12-02T12:00:00Z"
    }
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

try:
    import redis.asyncio as redis
except Exception:  # noqa: BLE001 - optional dependency guard (client builds)
    redis = None  # type: ignore[assignment]

from kait_os_main.core.config import Config
from kait_os_main.services.events.publish_encoding_guard import (
    build_publish_payload_sample,
    dumps_utf8_safe_json,
)
from kait_os_main.services.events.event_types import EventEnvelope, is_terminal_event
from kait_os_main.services.events.redis_lifecycle import close_redis_async_resource

logger = logging.getLogger(__name__)

# Redis 연결은 같은 순간 다발로 열릴 수 있다(이벤트 폭주 구간). 로컬 소켓 버퍼가
# 일시적으로 고갈되면 한 번의 실패로 포기하지 않고 짧게 재시도한다.
_CONNECT_ATTEMPTS = 3
_CONNECT_BACKOFF_SECONDS = 0.25


def _build_recoverable_subscribe_exceptions() -> tuple[type[Exception], ...]:
    recoverable: list[type[Exception]] = [ConnectionError]
    if redis is None:
        return tuple(recoverable)

    for attr_name in ("ConnectionError", "TimeoutError"):
        exc_type = getattr(redis, attr_name, None)
        if (
            isinstance(exc_type, type)
            and issubclass(exc_type, Exception)
            and exc_type not in recoverable
        ):
            recoverable.append(exc_type)
    return tuple(recoverable)


RECOVERABLE_SUBSCRIBE_EXCEPTIONS = _build_recoverable_subscribe_exceptions()


class EventChannelSubscription:
    def __init__(
        self,
        *,
        owner: "EventChannel",
        channel: str,
        pubsub: Any,
        timeout: float | None,
    ) -> None:
        self._owner = owner
        self._channel = channel
        self._pubsub = pubsub
        self._timeout = timeout
        self._started_at = asyncio.get_event_loop().time()
        self._closed = False

    def __aiter__(self) -> "EventChannelSubscription":
        return self

    async def __anext__(self) -> EventEnvelope:
        while not self._closed:
            elapsed = asyncio.get_event_loop().time() - self._started_at
            if self._timeout is not None and elapsed > self._timeout:
                await self.aclose()
                raise StopAsyncIteration
            try:
                message = await asyncio.wait_for(
                    self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0),
                    timeout=5.0,
                )
            except TimeoutError:
                continue
            except RECOVERABLE_SUBSCRIBE_EXCEPTIONS:
                await self.aclose()
                raise
            if message is None or message.get("type") != "message":
                continue
            try:
                event = json.loads(message["data"])
            except json.JSONDecodeError:
                logger.warning("[EventChannel] Invalid JSON on %s", self._channel)
                continue
            if is_terminal_event(event.get("event")):
                self._closed = True
            return event
        raise StopAsyncIteration

    async def get_nowait(self) -> EventEnvelope | None:
        """Return one Redis message already buffered after acknowledged subscribe."""
        if self._closed or self._pubsub is None:
            return None
        message = await self._pubsub.get_message(
            ignore_subscribe_messages=True,
            timeout=0.0,
        )
        if message is None or message.get("type") != "message":
            return None
        try:
            event = json.loads(message["data"])
        except json.JSONDecodeError:
            logger.warning("[EventChannel] Invalid JSON on %s", self._channel)
            return None
        if is_terminal_event(event.get("event")):
            self._closed = True
        return event

    async def __aenter__(self) -> "EventChannelSubscription":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._pubsub is None:
            return
        pubsub = self._pubsub
        self._pubsub = None
        self._closed = True
        try:
            await pubsub.unsubscribe(self._channel)
        except Exception as exc:
            logger.debug("[EventChannel] Error during unsubscribe: %s", exc)
        try:
            await close_redis_async_resource(pubsub)
        except Exception as exc:
            logger.debug("[EventChannel] Error closing pubsub: %s", exc)
        if self._owner._pubsub is pubsub:
            self._owner._pubsub = None
        logger.info("[EventChannel] Unsubscribed from %s", self._channel)


class EventChannel:
    """
    Redis Pub/Sub 기반 이벤트 채널

    Usage (Publisher - Worker):
        channel = EventChannel()
        await channel.connect()
        await channel.publish(execution_id, {"event": "llm_token", "data": {...}})

    Usage (Subscriber - API):
        channel = EventChannel()
        await channel.connect()
        async for event in channel.subscribe(execution_id):
            yield sse.create_event(event["event"], event["data"])
    """

    def __init__(self, redis_url: str | None = None):
        """
        Args:
            redis_url: Redis 연결 URL (기본값: Config.REDIS_URL)
        """
        self.redis_url = redis_url or Config.REDIS_URL
        self._redis: redis.Redis | None = None
        self._pubsub: redis.client.PubSub | None = None

    async def connect(self) -> None:
        """Redis 연결 설정"""
        if redis is None:
            raise RuntimeError(
                "redis is not available. EventChannel requires redis for Pub/Sub. "
                "Use KAIT_RUNTIME_PROFILE=client_local for in-process event bus."
            )
        if self._redis is None:
            self._redis = redis.from_url(
                self.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_keepalive=True,
                # health_check_interval disabled - causes issues on Windows
            )
            # 연결 테스트 — 로컬 소켓 압박(WinError 10055)은 일시적이므로
            # 짧은 백오프로 재시도하고, 최종 실패에서만 예외를 올린다.
            last_error: BaseException | None = None
            for attempt in range(1, _CONNECT_ATTEMPTS + 1):
                try:
                    await self._redis.ping()
                    logger.info(f"[EventChannel] Connected to Redis: {self.redis_url}")
                    return
                except Exception as e:
                    last_error = e
                    if attempt < _CONNECT_ATTEMPTS:
                        logger.warning(
                            "[EventChannel] Redis connect attempt %s/%s failed, retrying: %s",
                            attempt,
                            _CONNECT_ATTEMPTS,
                            e,
                        )
                        await asyncio.sleep(_CONNECT_BACKOFF_SECONDS * attempt)
            logger.error(f"[EventChannel] Failed to connect to Redis: {last_error}")
            await close_redis_async_resource(self._redis)
            self._redis = None
            if last_error is not None:
                raise last_error
            raise RuntimeError("[EventChannel] Redis connection unavailable")

    async def disconnect(self) -> None:
        """Redis 연결 해제"""
        if self._pubsub:
            await close_redis_async_resource(self._pubsub)
            self._pubsub = None
        if self._redis:
            await close_redis_async_resource(self._redis)
            self._redis = None
            logger.info("[EventChannel] Disconnected from Redis")

    async def publish(self, execution_id: str, event: EventEnvelope) -> None:
        """
        이벤트 발행

        Args:
            execution_id: 실행 ID
            event: 이벤트 데이터 {"event": str, "data": Any}
        """
        if self._redis is None:
            await self.connect()

        channel = self._get_channel_name(execution_id)

        # 타임스탬프 추가
        event_with_ts = {**event, "timestamp": datetime.now(UTC).isoformat()}

        message, sanitized = dumps_utf8_safe_json(event_with_ts, ensure_ascii=False)
        if sanitized:
            logger.warning(
                "[EventChannel] Sanitized payload before publish (execution_id=%s, event=%s, sample=%s)",
                execution_id,
                event.get("event"),
                build_publish_payload_sample(event_with_ts),
            )

        try:
            await self._redis.publish(channel, message)
            logger.debug(f"[EventChannel] Published to {channel}: {event.get('event')}")
        except Exception as e:
            logger.error(f"[EventChannel] Failed to publish: {e}")
            raise

    async def open_subscription(
        self,
        execution_id: str,
        timeout: float | None = None,
    ) -> EventChannelSubscription:
        """Return only after Redis confirms channel subscription registration."""
        if self._redis is None:
            await self.connect()
        if self._redis is None:
            raise RuntimeError("Redis connection unavailable")
        channel = self._get_channel_name(execution_id)
        pubsub = self._redis.pubsub()
        try:
            await pubsub.subscribe(channel)
        except BaseException:
            try:
                await pubsub.unsubscribe(channel)
            except Exception as exc:
                logger.debug("[EventChannel] Error rolling back failed subscription: %s", exc)
            try:
                await close_redis_async_resource(pubsub)
            except Exception as exc:
                logger.debug("[EventChannel] Error closing failed subscription pubsub: %s", exc)
            raise
        self._pubsub = pubsub
        logger.info("[EventChannel] Subscribed to %s", channel)
        return EventChannelSubscription(
            owner=self,
            channel=channel,
            pubsub=pubsub,
            timeout=timeout,
        )

    async def subscribe(
        self,
        execution_id: str,
        timeout: float | None = None,
    ) -> AsyncGenerator[EventEnvelope, None]:
        """
        이벤트 구독 (SSE 스트리밍용)

        Args:
            execution_id: 실행 ID
            timeout: 최대 대기 시간 (초)

        Yields:
            이벤트 딕셔너리 {"event": str, "data": Any, "timestamp": str}
        """
        while True:
            subscription: EventChannelSubscription | None = None
            try:
                subscription = await self.open_subscription(execution_id, timeout=timeout)
                async with subscription:
                    async for event in subscription:
                        yield event
                return
            except asyncio.CancelledError:
                logger.info("[EventChannel] Subscription cancelled for execution:%s", execution_id)
                raise
            except RECOVERABLE_SUBSCRIBE_EXCEPTIONS as exc:
                logger.warning("[EventChannel] Connection lost during subscribe, reconnecting: %s", exc)
                if subscription is not None:
                    await subscription.aclose()
                await self.disconnect()
                continue
            except Exception as exc:
                logger.error("[EventChannel] Subscription error: %s", exc)
                raise

    async def publish_batch(self, execution_id: str, events: list[dict[str, Any]]) -> None:
        """
        여러 이벤트를 한 번에 발행 (파이프라인 사용)

        Args:
            execution_id: 실행 ID
            events: 이벤트 리스트
        """
        if self._redis is None:
            await self.connect()

        channel = self._get_channel_name(execution_id)
        timestamp = datetime.now(UTC).isoformat()
        sanitized_count = 0
        first_sanitized_sample: str | None = None

        async with self._redis.pipeline(transaction=False) as pipe:
            for event in events:
                event_with_ts = {**event, "timestamp": timestamp}
                message, sanitized = dumps_utf8_safe_json(event_with_ts, ensure_ascii=False)
                if sanitized:
                    sanitized_count += 1
                    if first_sanitized_sample is None:
                        first_sanitized_sample = build_publish_payload_sample(event_with_ts)
                pipe.publish(channel, message)

            await pipe.execute()

        if sanitized_count:
            logger.warning(
                "[EventChannel] Sanitized payloads before batch publish (execution_id=%s, count=%s, sample=%s)",
                execution_id,
                sanitized_count,
                first_sanitized_sample,
            )
        logger.debug(f"[EventChannel] Published batch of {len(events)} events to {channel}")

    @staticmethod
    def _get_channel_name(execution_id: str) -> str:
        """채널 이름 생성"""
        return f"execution:{execution_id}"

    async def __aenter__(self) -> "EventChannel":
        """Context manager 진입"""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Context manager 종료"""
        await self.disconnect()


# === Singleton Instance ===

_event_channel: EventChannel | None = None


async def get_event_channel() -> EventChannel:
    """
    전역 EventChannel 인스턴스 반환

    Usage:
        channel = await get_event_channel()
        await channel.publish(execution_id, event)
    """
    global _event_channel

    if _event_channel is None:
        _event_channel = EventChannel()
        await _event_channel.connect()

    return _event_channel


async def close_event_channel() -> None:
    """전역 EventChannel 연결 해제 (앱 종료 시)"""
    global _event_channel

    if _event_channel is not None:
        await _event_channel.disconnect()
        _event_channel = None


# Re-export for compatibility with existing imports.
__all__ = ["EventEnvelope", "is_terminal_event"]
