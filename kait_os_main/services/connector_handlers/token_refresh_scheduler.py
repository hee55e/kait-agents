"""
Token Refresh Scheduler

백그라운드에서 만료 임박한 커넥터 토큰을 자동 갱신하는 스케줄러.

주요 기능:
- connector manifest의 token_refresh_config.buffer_seconds를 반영해 갱신 시도
- 이미 만료된 토큰의 갱신 실패만 'expired'로 변경
- 앱 시작 시 자동으로 시작됨

Usage:
    from kait_os_main.services.connector_handlers.token_refresh_scheduler import start_token_refresh_scheduler

    # 앱 시작 시
    await start_token_refresh_scheduler()
"""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_connector
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.utils.datetime_utils import get_utc_now

logger = logging.getLogger(__name__)

# 스케줄러 설정
REFRESH_CHECK_INTERVAL = 60 * 5  # 5분마다 체크
DEFAULT_REFRESH_BUFFER_SECONDS = 60 * 10  # manifest에 명시되지 않은 기존 커넥터 fallback

# 전역 스케줄러 태스크
_scheduler_task: asyncio.Task | None = None
_scheduler_running = False
_scheduler_stop_event: asyncio.Event | None = None


def _resolve_refresh_buffer_seconds(connector_config: dict[str, Any] | None) -> int:
    """Manifest의 connector별 pre-expiry refresh buffer를 안전하게 해석한다."""
    refresh_config = connector_config.get("token_refresh_config") if isinstance(connector_config, dict) else None
    if not isinstance(refresh_config, dict) or not bool(refresh_config.get("enabled")):
        return 0
    raw_buffer = refresh_config.get("buffer_seconds", DEFAULT_REFRESH_BUFFER_SECONDS)
    if isinstance(raw_buffer, bool):
        return DEFAULT_REFRESH_BUFFER_SECONDS
    try:
        return max(0, int(raw_buffer))
    except (TypeError, ValueError):
        return DEFAULT_REFRESH_BUFFER_SECONDS


def _resolve_scheduled_refresh_buffers(manifest: dict[str, Any] | None) -> dict[str, int]:
    """Return buffers only for connectors that explicitly enable scheduled refresh."""
    if not isinstance(manifest, dict):
        return {}
    return {
        connector_id: _resolve_refresh_buffer_seconds(config)
        for connector_id, config in manifest.items()
        if isinstance(config, dict)
        and isinstance(config.get("token_refresh_config"), dict)
        and bool(config["token_refresh_config"].get("enabled"))
    }


def _select_due_refresh_candidates(candidates, refresh_buffers: dict[str, int], *, now=None) -> list:
    """Select only manifest-enabled connectors that reached their own refresh boundary."""
    return [
        connector
        for connector in candidates
        if connector.connector_id in refresh_buffers
        and _is_refresh_due(
            connector,
            buffer_seconds=refresh_buffers[connector.connector_id],
            now=now,
        )
    ]


def _is_refresh_due(connector, *, buffer_seconds: int, now=None) -> bool:
    expires_at = getattr(connector, "expires_at", None)
    if expires_at is None or buffer_seconds < 0:
        return False
    current = now or get_utc_now()
    if getattr(expires_at, "tzinfo", None) is None and getattr(current, "tzinfo", None) is not None:
        current = current.replace(tzinfo=None)
    elif getattr(expires_at, "tzinfo", None) is not None and getattr(current, "tzinfo", None) is None:
        current = current.replace(tzinfo=expires_at.tzinfo)
    return expires_at <= current + timedelta(seconds=buffer_seconds)


async def _refresh_single_connector(
    db: AsyncSession,
    connector,
) -> bool:
    """
    단일 커넥터 토큰 갱신 시도

    Returns:
        성공 여부
    """
    from .registry import connector_registry

    try:
        logger.info(f"Attempting token refresh for connector '{connector.connector_id}'")

        # registry의 기존 갱신 로직 재사용
        success = await connector_registry._try_refresh_token(
            db=db,
            user_id=connector.user_id,
            connector_id=connector.connector_id,
            connector=connector,
        )

        if success:
            logger.info(f"Successfully refreshed token for connector '{connector.connector_id}'")
            return True
        else:
            if connector.is_token_expired():
                await crud_user_connector.mark_connector_expired(
                    db,
                    connector.user_id,
                    connector.connector_id,
                    "Auto-refresh failed after token expiry",
                )
            logger.warning(f"Failed to refresh token for connector '{connector.connector_id}'")
            return False

    except Exception as e:
        logger.error(f"Error refreshing token for connector '{connector.connector_id}': {e}")
        await crud_user_connector.mark_connector_error(
            db,
            connector.user_id,
            connector.connector_id,
            str(e),
        )
        return False


async def _run_refresh_cycle():
    """
    한 번의 갱신 사이클 실행
    """
    try:
        async with AsyncSessionLocal() as db:
            from .registry import connector_registry

            manifest = connector_registry._load_manifest()
            refresh_buffers = _resolve_scheduled_refresh_buffers(manifest)
            if not refresh_buffers:
                logger.debug("No manifest connectors have scheduled token refresh enabled")
                return
            max_buffer_seconds = max(refresh_buffers.values())

            candidates = await crud_user_connector.get_expiring_connectors(
                db,
                within_seconds=max_buffer_seconds,
            )
            expiring = _select_due_refresh_candidates(candidates, refresh_buffers)

            if not expiring:
                logger.debug("No connectors reached their manifest refresh boundary")
                return

            logger.info(f"Found {len(expiring)} connector(s) at their manifest refresh boundary")

            success_count = 0
            for connector in expiring:
                if await _refresh_single_connector(db, connector):
                    success_count += 1

            await db.commit()
            logger.info(f"Token refresh cycle completed: {success_count}/{len(expiring)} succeeded")

    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Error in token refresh cycle: {e}", exc_info=True)


async def _scheduler_loop():
    """
    스케줄러 메인 루프
    """
    global _scheduler_running

    logger.info("Token refresh scheduler started")
    _scheduler_running = True

    try:
        while _scheduler_running:
            try:
                await _run_refresh_cycle()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Error in scheduler loop: {e}", exc_info=True)

            # 다음 체크까지 대기 (stop event로 즉시 종료 가능)
            try:
                if _scheduler_stop_event is None:
                    await asyncio.sleep(REFRESH_CHECK_INTERVAL)
                else:
                    await asyncio.wait_for(_scheduler_stop_event.wait(), timeout=REFRESH_CHECK_INTERVAL)
            except TimeoutError:
                pass
    except asyncio.CancelledError:
        logger.info("Token refresh scheduler cancelled")
        raise
    finally:
        _scheduler_running = False

    logger.info("Token refresh scheduler stopped")


async def start_token_refresh_scheduler():
    """
    토큰 갱신 스케줄러 시작

    앱 lifespan에서 호출:
        @asynccontextmanager
        async def lifespan(app: FastAPI):
            await start_token_refresh_scheduler()
            yield
            await stop_token_refresh_scheduler()
    """
    global _scheduler_task, _scheduler_stop_event, _scheduler_running

    if _scheduler_task is not None and not _scheduler_task.done():
        logger.warning("Token refresh scheduler is already running")
        return

    _scheduler_stop_event = asyncio.Event()
    _scheduler_running = True
    _scheduler_task = asyncio.create_task(_scheduler_loop())
    logger.info("Token refresh scheduler task created")


async def stop_token_refresh_scheduler():
    """
    토큰 갱신 스케줄러 중지
    """
    global _scheduler_task, _scheduler_running, _scheduler_stop_event

    _scheduler_running = False
    if _scheduler_stop_event is not None:
        _scheduler_stop_event.set()

    if _scheduler_task is not None:
        _scheduler_task.cancel()
        try:
            await asyncio.wait_for(_scheduler_task, timeout=2.0)
        except TimeoutError:
            logger.warning("Token refresh scheduler did not stop within timeout")
        except asyncio.CancelledError:
            pass
        _scheduler_task = None
    _scheduler_stop_event = None


def is_scheduler_running() -> bool:
    """스케줄러 실행 상태 확인"""
    return _scheduler_running and _scheduler_task is not None and not _scheduler_task.done()
