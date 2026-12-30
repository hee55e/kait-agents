from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.db_models.user_connector import UserConnector

logger = logging.getLogger(__name__)


_RUNTIME_LISTENER_ERROR_MESSAGE = "Messenger runtime listener failed to start; retry on next recovery"


class MessengerRuntimeResumeError(RuntimeError):
    """One or more durable messenger listeners failed to rehydrate."""

    def __init__(self, *, resumed: int, failed: int) -> None:
        self.resumed = resumed
        self.failed = failed
        super().__init__(f"Messenger runtime listener recovery failed for {failed} channel(s); resumed={resumed}")



def _bind_runtime_message_callback(owner, channel_id: str):
    """Bind the durable channel identity expected by the shared inbound callback."""

    async def _handle_message(message: object) -> None:
        await owner.handle_polled_message(message, channel_id)

    return _handle_message


def _set_runtime_listener_state(
    connector: UserConnector,
    *,
    status: str,
    connection_mode: str,
) -> bool:
    config = dict(connector.config or {})
    state: dict[str, object] = {
        "status": status,
        "connection_mode": connection_mode,
    }
    if status == "error":
        state["recoverable"] = True

    changed = config.get("runtime_listener_state") != state
    if changed:
        config["runtime_listener_state"] = state
        connector.config = config
        flag_modified(connector, "config")

    if status == "error":
        if connector.status_message != _RUNTIME_LISTENER_ERROR_MESSAGE:
            connector.status_message = _RUNTIME_LISTENER_ERROR_MESSAGE
            changed = True
    elif connector.status_message == _RUNTIME_LISTENER_ERROR_MESSAGE:
        connector.status_message = None
        changed = True
    return changed


async def set_account_ingress_paused(
    owner,
    db,
    *,
    user_id: object,
    paused: bool,
    reason: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    user_state = await owner.set_user_ingress_paused(
        user_id=user_id,
        paused=paused,
        reason=reason,
        source=source,
    )

    connectors = await owner._load_account_channels_for_ingress(db, user_id=user_id)
    updated_channel_count = 0
    for connector in connectors:
        config, config_changed = _build_account_pause_config(
            owner=owner,
            connector=connector,
            user_state=user_state,
            paused=paused,
        )
        if config_changed:
            connector.config = config
            flag_modified(connector, "config")
            updated_channel_count += 1
        await _sync_runtime_listener_for_account_pause(
            owner=owner,
            connector=connector,
            config=config,
            paused=paused,
        )

    if updated_channel_count > 0:
        await db.commit()

    persisted_state = owner._aggregate_persisted_account_ingress_state(connectors)
    effective_state = owner._merge_effective_ingress_state(
        owner.get_effective_ingress_runtime_state(user_id),
        persisted_state,
    )

    return {
        "user": user_state,
        "persisted": {
            "updated_channel_count": updated_channel_count,
            "total_channel_count": len(connectors),
            **persisted_state,
        },
        "effective": effective_state,
    }


async def maybe_enable_runtime_listener(
    owner,
    *,
    adapter: object,
    normalized_credentials: dict[str, str],
    channel_uuid: uuid.UUID,
    connector: UserConnector,
    webhook_result: dict[str, object],
) -> None:
    runtime_mode = str(webhook_result.get("mode") or "").strip().lower()
    if runtime_mode not in owner._RUNTIME_CONNECTION_MODES:
        return
    persisted_state = owner.get_connector_persisted_account_ingress_state(connector)
    if bool(persisted_state.get("paused")):
        logger.warning(
            "Skipping runtime listener auto-start while account ingress paused: channel=%s mode=%s reason=%s",
            connector.connector_instance_id,
            runtime_mode,
            persisted_state.get("reason"),
        )
        return

    connector.config["runtime_enabled"] = True
    if runtime_mode == "polling":
        connector.config["polling_enabled"] = True
    try:
        await adapter.start_polling(
            credentials=normalized_credentials,
            channel_id=str(channel_uuid),
            callback=_bind_runtime_message_callback(owner, str(channel_uuid)),
        )
        _set_runtime_listener_state(
            connector,
            status="running",
            connection_mode=runtime_mode,
        )
        logger.info("Auto-started messenger runtime listener(mode=%s) for channel %s", runtime_mode, channel_uuid)
    except Exception:
        _set_runtime_listener_state(
            connector,
            status="error",
            connection_mode=runtime_mode,
        )
        logger.exception(
            "Failed to auto-start messenger runtime listener: mode=%s channel=%s",
            runtime_mode,
            channel_uuid,
        )


def _build_account_pause_config(
    *,
    owner,
    connector: UserConnector,
    user_state: dict[str, object],
    paused: bool,
) -> tuple[dict[str, object], bool]:
    raw_config = connector.config if isinstance(connector.config, dict) else {}
    config = dict(raw_config)
    config_changed = False
    if paused:
        persisted_state = {
            "paused": True,
            "reason": user_state.get("reason"),
            "paused_at": user_state.get("paused_at"),
            "source": user_state.get("source"),
        }
        current_state = owner._normalize_persisted_account_ingress_state(
            config.get(owner._ACCOUNT_INGRESS_PAUSE_CONFIG_KEY)
        )
        if not (
            bool(current_state.get("paused"))
            and current_state.get("reason") == persisted_state.get("reason")
            and current_state.get("paused_at") == persisted_state.get("paused_at")
            and current_state.get("source") == persisted_state.get("source")
        ):
            config[owner._ACCOUNT_INGRESS_PAUSE_CONFIG_KEY] = persisted_state
            config_changed = True
        return config, config_changed
    if owner._ACCOUNT_INGRESS_PAUSE_CONFIG_KEY in config:
        config.pop(owner._ACCOUNT_INGRESS_PAUSE_CONFIG_KEY, None)
        config_changed = True
    return config, config_changed


async def _sync_runtime_listener_for_account_pause(
    *,
    owner,
    connector: UserConnector,
    config: dict[str, object],
    paused: bool,
) -> None:
    channel_id = str(connector.connector_instance_id)
    platform = str(config.get("platform") or "").strip().lower()
    if not platform:
        return
    if paused:
        await _stop_runtime_listener_for_pause(owner=owner, connector=connector, config=config, channel_id=channel_id, platform=platform)
        return
    await _resume_runtime_listener_for_account(owner=owner, connector=connector, config=config, channel_id=channel_id, platform=platform)


async def _stop_runtime_listener_for_pause(
    *,
    owner,
    connector: UserConnector,
    config: dict[str, object],
    channel_id: str,
    platform: str,
) -> None:
    try:
        adapter = owner._get_adapter(platform)
        await adapter.stop_polling(channel_id)
        if platform != "telegram":
            return
        connection_mode = str(config.get("connection_mode") or "").strip().lower()
        credentials = owner.get_decrypted_credentials(connector)
        if not connection_mode:
            connection_mode = str(credentials.get("connection_mode") or "").strip().lower()
        if connection_mode == "polling":
            await adapter.unregister_webhook(credentials)
    except Exception as exc:
        logger.warning(
            "Failed to stop runtime listener during account ingress pause: channel=%s platform=%s error=%s",
            channel_id,
            platform,
            exc,
        )


async def _resume_runtime_listener_for_account(
    *,
    owner,
    connector: UserConnector,
    config: dict[str, object],
    channel_id: str,
    platform: str,
) -> None:
    connection_mode = str(config.get("connection_mode") or "").strip().lower()
    credentials = owner.get_decrypted_credentials(connector)
    if not connection_mode:
        connection_mode = str(credentials.get("connection_mode") or "").strip().lower()
    if connection_mode not in owner._RUNTIME_CONNECTION_MODES:
        return
    runtime_enabled = bool(config.get("runtime_enabled"))
    if not runtime_enabled and connection_mode == "polling":
        runtime_enabled = bool(config.get("polling_enabled"))
    if not runtime_enabled:
        runtime_enabled = str(credentials.get("connection_mode") or "").strip().lower() == connection_mode
    if not runtime_enabled:
        return
    try:
        adapter = owner._get_adapter(platform)
        normalized_mode = str(credentials.get("connection_mode") or "").strip().lower()
        if not normalized_mode:
            credentials["connection_mode"] = connection_mode
        await adapter.start_polling(
            credentials=credentials,
            channel_id=channel_id,
            callback=_bind_runtime_message_callback(owner, channel_id),
        )
        _set_runtime_listener_state(
            connector,
            status="running",
            connection_mode=connection_mode,
        )
    except Exception:
        _set_runtime_listener_state(
            connector,
            status="error",
            connection_mode=connection_mode,
        )
        logger.exception(
            "Failed to resume messenger runtime listener during account ingress resume: channel=%s mode=%s",
            channel_id,
            connection_mode,
        )


async def maybe_enable_polling(
    owner,
    *,
    adapter: object,
    normalized_credentials: dict[str, str],
    channel_uuid: uuid.UUID,
    connector: UserConnector,
    webhook_result: dict[str, object],
) -> None:
    await maybe_enable_runtime_listener(
        owner,
        adapter=adapter,
        normalized_credentials=normalized_credentials,
        channel_uuid=channel_uuid,
        connector=connector,
        webhook_result=webhook_result,
    )


async def resume_runtime_channels(owner, db) -> int:
    stmt = select(UserConnector).where(UserConnector.connector_id.like(f"{owner.CONNECTOR_ID_PREFIX}:%"))
    result = await db.execute(stmt)
    connectors = result.scalars().all()

    resumed = 0
    failed = 0
    durable_state_changed = False
    for connector in connectors:
        if connector.status not in ("connected", "active"):
            continue
        config = dict(connector.config or {})
        persisted_state = owner.get_connector_persisted_account_ingress_state(connector)
        if bool(persisted_state.get("paused")):
            logger.warning(
                "Skipping runtime listener resume while account ingress paused: channel=%s reason=%s",
                connector.connector_instance_id,
                persisted_state.get("reason"),
            )
            continue
        platform = config.get("platform")
        if not platform:
            continue

        connection_mode = str(config.get("connection_mode") or "").strip().lower()
        if not connection_mode:
            credentials = owner.get_decrypted_credentials(connector)
            connection_mode = str(credentials.get("connection_mode") or "").strip().lower()

        if connection_mode not in owner._RUNTIME_CONNECTION_MODES:
            continue

        runtime_enabled = bool(config.get("runtime_enabled"))
        if not runtime_enabled and connection_mode == "polling":
            runtime_enabled = bool(config.get("polling_enabled"))
        if not runtime_enabled:
            credentials = owner.get_decrypted_credentials(connector)
            if str(credentials.get("connection_mode") or "").strip().lower() == connection_mode:
                runtime_enabled = True
        if not runtime_enabled:
            continue

        try:
            adapter = owner._get_adapter(platform)
            credentials = owner.get_decrypted_credentials(connector)
            normalized_mode = str(credentials.get("connection_mode") or "").strip().lower()
            if not normalized_mode:
                credentials["connection_mode"] = connection_mode
            await adapter.start_polling(
                credentials=credentials,
                channel_id=str(connector.connector_instance_id),
                callback=_bind_runtime_message_callback(
                    owner,
                    str(connector.connector_instance_id),
                ),
            )
            resumed += 1

            connector_changed = _set_runtime_listener_state(
                connector,
                status="running",
                connection_mode=connection_mode,
            )
            config = dict(connector.config or {})
            if not config.get("runtime_enabled"):
                config["runtime_enabled"] = True
                connector.config = config
                flag_modified(connector, "config")
                connector_changed = True
            if connection_mode == "polling" and not config.get("polling_enabled"):
                config["polling_enabled"] = True
                connector.config = config
                flag_modified(connector, "config")
                connector_changed = True
            durable_state_changed = durable_state_changed or connector_changed
        except Exception:
            failed += 1
            durable_state_changed = (
                _set_runtime_listener_state(
                    connector,
                    status="error",
                    connection_mode=connection_mode,
                )
                or durable_state_changed
            )
            logger.exception(
                "Failed to resume messenger runtime listener: mode=%s channel=%s",
                connection_mode,
                connector.connector_instance_id,
            )

    if resumed > 0 or durable_state_changed:
        await db.commit()

    if failed:
        raise MessengerRuntimeResumeError(resumed=resumed, failed=failed)

    logger.info("Messenger runtime listeners resumed for %s channel(s)", resumed)
    return resumed


async def stop_runtime_listeners(owner) -> int:
    """Registered messenger adapters가 소유한 runtime listener task를 모두 중지한다."""
    from kait_os_main.services.connector_handlers.messenger.registry import get_adapter_registry

    registry = get_adapter_registry()
    stopped = 0
    for platform in registry.list_types():
        try:
            adapter = owner._get_adapter(platform)
            stopped += int(await adapter.stop_all_polling())
        except Exception as exc:
            logger.warning(
                "Failed to stop messenger runtime listeners: platform=%s error=%s",
                platform,
                exc,
            )
    logger.info("Messenger runtime listeners stopped for %s channel(s)", stopped)
    return stopped


async def stop_polling_channels(owner) -> int:
    stopped = await stop_runtime_listeners(owner)
    logger.info("Messenger polling stopped for %s channel(s)", stopped)
    return stopped


async def resume_polling_channels(owner, db) -> int:
    resumed = await resume_runtime_channels(owner, db)
    logger.info("Messenger polling resumed for %s channel(s)", resumed)
    return resumed


__all__ = [
    "MessengerRuntimeResumeError",
    "maybe_enable_polling",
    "maybe_enable_runtime_listener",
    "resume_polling_channels",
    "resume_runtime_channels",
    "set_account_ingress_paused",
    "stop_polling_channels",
    "stop_runtime_listeners",
]
