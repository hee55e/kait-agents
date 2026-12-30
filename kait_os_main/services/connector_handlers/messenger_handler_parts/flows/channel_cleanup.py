"""Fail-closed remote cleanup for durable messenger channels."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class MessengerChannelCleanupError(RuntimeError):
    """Remote/runtime cleanup failed; the durable channel row was retained."""

    def __init__(self, *, platform: str, stage: str, manual_cleanup_required: bool = False) -> None:
        self.platform = platform
        self.stage = stage
        self.manual_cleanup_required = manual_cleanup_required
        super().__init__(f"Messenger channel cleanup failed for {platform} during {stage}")


async def require_remote_messenger_channel_cleanup(
    *,
    platform: str,
    channel_id: Any,
    encrypted_credentials: Any,
    adapter_factory: Callable[[str], Any],
    credential_decryptor: Callable[..., dict[str, Any]],
    manual_cleanup_confirmed: bool,
) -> None:
    """Require runtime and remote cleanup before the durable row may be deleted."""

    if not platform:
        raise MessengerChannelCleanupError(platform="unknown", stage="channel_metadata")

    try:
        adapter = adapter_factory(platform)
        credentials = credential_decryptor(encrypted_credentials, strict=True)
    except Exception as exc:
        logger.warning(
            "Messenger channel credential preparation failed; retaining channel: platform=%s channel=%s error=%s",
            platform,
            channel_id,
            exc,
        )
        raise MessengerChannelCleanupError(platform=platform, stage="credentials") from exc

    try:
        await adapter.stop_polling(str(channel_id))
    except Exception as exc:
        logger.warning(
            "Messenger runtime listener stop failed; retaining channel: platform=%s channel=%s error=%s",
            platform,
            channel_id,
            exc,
        )
        raise MessengerChannelCleanupError(platform=platform, stage="runtime_stop") from exc

    try:
        unregister_result = await adapter.unregister_webhook(credentials)
    except Exception as exc:
        logger.warning(
            "Messenger webhook unregister raised; retaining channel: platform=%s channel=%s error=%s",
            platform,
            channel_id,
            exc,
        )
        raise MessengerChannelCleanupError(platform=platform, stage="webhook_unregister") from exc

    manual_cleanup_required = (
        isinstance(unregister_result, dict)
        and unregister_result.get("manual_cleanup_required") is True
    )
    if manual_cleanup_required and manual_cleanup_confirmed:
        logger.info(
            "Messenger manual remote cleanup confirmed by caller: platform=%s channel=%s",
            platform,
            channel_id,
        )
        return
    if manual_cleanup_required:
        raise MessengerChannelCleanupError(
            platform=platform,
            stage="manual_cleanup_confirmation",
            manual_cleanup_required=True,
        )
    if not isinstance(unregister_result, dict) or unregister_result.get("success") is not True:
        error = (
            unregister_result.get("error")
            if isinstance(unregister_result, dict)
            else "invalid adapter cleanup result"
        )
        logger.warning(
            "Messenger webhook unregister rejected; retaining channel: platform=%s channel=%s error=%s",
            platform,
            channel_id,
            error,
        )
        raise MessengerChannelCleanupError(platform=platform, stage="webhook_unregister")


__all__ = ["MessengerChannelCleanupError", "require_remote_messenger_channel_cleanup"]
