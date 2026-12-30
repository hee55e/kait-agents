"""Fail-closed provider admission rules for messenger ingress."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)


def _inject_messenger_signature_credentials(
    connector: Any,
    credentials: dict[str, str],
) -> dict[str, str]:
    """Project persisted channel signature state needed by adapter verification."""
    merged = dict(credentials or {})
    config = getattr(connector, "config", None) or {}
    webhook_secret_token = config.get("webhook_secret_token")
    if isinstance(webhook_secret_token, str) and webhook_secret_token:
        merged["webhook_secret_token"] = webhook_secret_token
    return merged


async def require_channel_ai_ownership(db: Any, connector: Any) -> UUID:
    """Fail closed when a persisted channel points at a missing or foreign-owned AI."""
    from kait_os_main.crud.ai import crud_cognitive_architecture

    raw_ai_instance_id = (getattr(connector, "config", None) or {}).get("ai_instance_id")
    try:
        ai_instance_id = UUID(str(raw_ai_instance_id))
    except (TypeError, ValueError) as exc:
        raise ValueError("AI Instance not configured correctly for this channel") from exc

    owner_user_id = getattr(connector, "user_id", None)
    if owner_user_id is None:
        raise ValueError("Channel owner is not configured")

    ai_instance = await crud_cognitive_architecture.get_ai_instance(
        db,
        ai_instance_id,
        user_id=owner_user_id,
    )
    if not ai_instance:
        raise ValueError("Channel AI instance is missing or not owned by the channel owner")
    return ai_instance_id


async def verify_channel_webhook_signature(
    *,
    adapter: Any,
    connector: Any,
    request_body: bytes,
    headers: dict[str, str],
    credentials: dict[str, str],
) -> dict[str, str]:
    """Verify messenger webhook signatures with fail-closed secret projection."""
    signature_credentials = _inject_messenger_signature_credentials(connector, credentials)
    if not await adapter.verify_signature(request_body, headers, signature_credentials):
        raise ValueError("Invalid messenger webhook signature")
    return signature_credentials


class MessengerInboundAdmissionMixin:
    """Keep provider identity/admission policy separate from orchestration."""

    def _should_skip_discord_admission(
        self,
        message: Any,
        credentials: dict[str, str] | None,
    ) -> bool:
        platform = str(getattr(message, "platform", "") or "").strip().lower()
        if platform != "discord":
            return False

        allowed_user_ids = self._normalize_id_allowlist((credentials or {}).get("allowed_user_ids"))
        external_user_id = str(getattr(message, "user_id", "") or "").strip()
        if not allowed_user_ids or external_user_id not in allowed_user_ids:
            logger.warning(
                "Skipping unauthorized Discord user: user_id=%s chat_id=%s message_id=%s",
                external_user_id or None,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
            )
            return True

        raw = getattr(message, "raw_data", None)
        if not isinstance(raw, dict):
            raw = {}
        event = raw.get("event")
        guild_id = event.get("guild_id") if isinstance(event, dict) else raw.get("guild_id")
        is_guild_message = isinstance(guild_id, str) and bool(guild_id.strip())
        is_interaction = raw.get("type") == 2
        if not is_guild_message or is_interaction:
            return False

        allow_broad = self._is_truthy_messenger_setting(
            (credentials or {}).get("allow_broad_message_content")
        )
        if allow_broad or bool(getattr(message, "is_mention", False)):
            return False

        logger.info(
            "Skipping unmentioned Discord guild message: user_id=%s chat_id=%s message_id=%s",
            external_user_id,
            getattr(message, "chat_id", None),
            getattr(message, "message_id", None),
        )
        return True

    @staticmethod
    def _normalize_id_allowlist(value: Any) -> set[str]:
        if isinstance(value, str):
            raw_items = value.replace("\n", ",").split(",")
        elif isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            return set()
        return {str(item).strip() for item in raw_items if str(item).strip()}

    @staticmethod
    def _is_truthy_messenger_setting(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value == 1
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return False


__all__ = [
    "MessengerInboundAdmissionMixin",
    "require_channel_ai_ownership",
    "verify_channel_webhook_signature",
]
