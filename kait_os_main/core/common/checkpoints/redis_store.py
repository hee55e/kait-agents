"""Redis-backed checkpoint store."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any, cast

from kait_os_main.core.common.redis_lifecycle import close_redis_async_resource
from kait_os_main.utils.json_utils import safe_json_dumps

from .protocols import CheckpointStore

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    try:
        return json.loads(safe_json_dumps(value))
    except Exception:
        return json.loads(safe_json_dumps(str(value)))


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


class RedisCheckpointStore(CheckpointStore):
    def __init__(self, redis_url: str, *, ttl_seconds: int = 86400):
        resolved_redis_url = str(redis_url or "").strip()
        if not resolved_redis_url:
            raise ValueError("[CheckpointStore] Redis store requires REDIS_URL")
        self._redis_url = resolved_redis_url
        self._ttl_seconds = ttl_seconds
        self._redis = None

    async def _get_redis(self):
        if self._redis is not None:
            return self._redis
        redis_client = None
        try:
            import redis.asyncio as redis

            redis_client = redis.from_url(self._redis_url, decode_responses=True)
            await redis_client.ping()
            self._redis = redis_client
            return self._redis
        except Exception as exc:
            logger.warning("[CheckpointStore] Redis unavailable: %s", exc)
            if redis_client is not None:
                await close_redis_async_resource(redis_client)
            self._redis = None
            return None

    async def _require_redis(self):
        redis = await self._get_redis()
        if redis is None:
            raise RuntimeError("[CheckpointStore] Redis backend is unavailable")
        return redis

    async def aclose(self) -> None:
        if self._redis is not None:
            await close_redis_async_resource(self._redis)
            self._redis = None

    async def __aenter__(self) -> "RedisCheckpointStore":
        await self._require_redis()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    def _record_key(self, namespace: str, checkpoint_id: str) -> str:
        return f"kait:checkpoint:{namespace}:{checkpoint_id}"

    def _session_key(self, namespace: str, session_id: str) -> str:
        return f"kait:checkpoint:session:{namespace}:{session_id}"

    async def save(
        self,
        checkpoint_id: str,
        session_id: str | None,
        ai_instance_id: str | None,
        state: dict[str, Any],
        *,
        namespace: str,
        user_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        redis = await self._require_redis()

        created_at = datetime.now(UTC)
        record = {
            "checkpoint_id": checkpoint_id,
            "namespace": namespace,
            "session_id": session_id,
            "ai_instance_id": ai_instance_id,
            "user_id": user_id,
            "state": _json_safe(state),
            "metadata": _json_safe(metadata) if metadata is not None else None,
            "created_at": created_at.isoformat(),
            "created_at_ts": created_at.timestamp(),
        }

        key = self._record_key(namespace, checkpoint_id)
        payload = safe_json_dumps(record, ensure_ascii=False)
        await redis.set(key, payload, ex=self._ttl_seconds)

        if session_id:
            session_key = self._session_key(namespace, session_id)
            await redis.zadd(session_key, {checkpoint_id: record["created_at_ts"]})
            await redis.expire(session_key, self._ttl_seconds)

    async def load(self, checkpoint_id: str, *, namespace: str) -> dict[str, Any] | None:
        redis = await self._require_redis()

        key = self._record_key(namespace, checkpoint_id)
        payload = await redis.get(key)
        if not payload:
            return None
        raw_record = json.loads(payload)
        if not isinstance(raw_record, dict):
            return None
        record = cast(dict[str, Any], raw_record)
        created_at_value = record.get("created_at")
        created_at = _parse_datetime(created_at_value if isinstance(created_at_value, str) else None)
        record["created_at"] = created_at or datetime.now(UTC)
        return record

    async def delete(self, checkpoint_id: str, *, namespace: str) -> bool:
        redis = await self._require_redis()

        key = self._record_key(namespace, checkpoint_id)
        existing = await redis.get(key)
        deleted = await redis.delete(key)
        if existing:
            try:
                record = json.loads(existing)
                session_id = record.get("session_id")
                if session_id:
                    await redis.zrem(self._session_key(namespace, session_id), checkpoint_id)
            except Exception:
                pass
        return bool(deleted)

    async def list_by_session(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        redis = await self._require_redis()

        session_key = self._session_key(namespace, session_id)
        end_index = limit - 1 if limit is not None else -1
        ids = await redis.zrevrange(session_key, 0, end_index)
        records: list[dict[str, Any]] = []
        for checkpoint_id in ids:
            record = await self.load(checkpoint_id, namespace=namespace)
            if not record:
                continue
            if user_id and record.get("user_id") and record.get("user_id") != user_id:
                continue
            records.append(record)
            if limit is not None and len(records) >= limit:
                break
        return records

    async def get_latest(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        records = await self.list_by_session(session_id, namespace=namespace, user_id=user_id, limit=1)
        return records[0] if records else None

    async def cleanup_expired(self, *, namespace: str, max_age_seconds: int = 86400) -> int:
        redis = await self._require_redis()

        cutoff_ts = datetime.now(UTC).timestamp() - max_age_seconds
        deleted = 0
        for key in await redis.scan_iter(match=f"kait:checkpoint:session:{namespace}:*"):
            deleted += await redis.zremrangebyscore(key, 0, cutoff_ts)
        return deleted
