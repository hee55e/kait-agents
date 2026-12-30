"""Manual provider setup lifecycle for messenger channels."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.db_models.user_connector import UserConnector

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerChannelManualSetupMixin:
    """Keep provider-side manual setup pending until the account owner attests completion."""

    @staticmethod
    def _apply_webhook_success_state(
        connector: UserConnector,
        webhook_result: dict[str, Any],
    ) -> None:
        config = dict(connector.config or {})
        manual_setup_required = webhook_result.get("manual_setup_required") is True
        webhook_registered = webhook_result.get("webhook_registered")

        effective_mode = webhook_result.get("mode")
        if isinstance(effective_mode, str) and effective_mode.strip():
            config["connection_mode"] = effective_mode.strip().lower()

        public_webhook_url = webhook_result.get("webhook_url")
        if isinstance(public_webhook_url, str) and public_webhook_url.strip():
            config["webhook_url"] = public_webhook_url.strip()

        required_header_name = webhook_result.get("required_header_name")
        if isinstance(required_header_name, str) and required_header_name.strip():
            config["required_header_name"] = required_header_name.strip()

        secret_token = webhook_result.get("secret_token")
        if isinstance(secret_token, str) and secret_token:
            config["webhook_secret_token"] = secret_token

        if manual_setup_required:
            connector.status = "pending"
            config["webhook_registered"] = False
            config["manual_setup_required"] = True
            config["manual_setup_confirmed"] = False
            config.pop("manual_setup_confirmed_at", None)
            config.pop("webhook_secret_token", None)
            connector.status_message = webhook_result.get(
                "message",
                "Complete provider-side setup, then confirm it in KAIT.",
            )
        else:
            connector.status = "connected"
            config["webhook_registered"] = (
                bool(webhook_registered)
                if isinstance(webhook_registered, bool)
                else True
            )
            config.pop("manual_setup_required", None)
            config.pop("manual_setup_confirmed", None)
            config.pop("manual_setup_confirmed_at", None)
            connector.status_message = webhook_result.get("message", "Webhook registered")
            if not config["webhook_registered"]:
                config.pop("webhook_secret_token", None)

        connector.config = config
        flag_modified(connector, "config")

    async def confirm_channel_manual_setup(
        self,
        db: AsyncSession,
        user_id: UUID,
        channel_id: UUID,
    ) -> dict[str, Any] | None:
        """Record owner attestation; this does not claim an automated provider probe."""
        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.user_id == user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connector = result.scalar_one_or_none()
        if not connector or not self._is_messenger_connector(connector):
            return None

        config = dict(connector.config or {})
        if config.get("manual_setup_confirmed") is True and connector.status == "connected":
            return self._connector_to_channel_dict(connector)
        if config.get("manual_setup_required") is not True:
            raise ValueError("This channel is not awaiting manual provider setup confirmation.")
        if connector.status != "pending":
            raise ValueError("Only a pending channel can be manually confirmed.")
        if not config.get("webhook_url"):
            raise ValueError("Manual setup cannot be confirmed without a webhook URL.")

        config["manual_setup_required"] = False
        config["manual_setup_confirmed"] = True
        config["manual_setup_confirmed_at"] = datetime.now(UTC).isoformat()
        config["webhook_registered"] = True
        connector.config = config
        connector.status = "connected"
        connector.status_message = (
            "Provider setup confirmed by the account owner; live delivery is not automatically verified."
        )
        flag_modified(connector, "config")
        await db.commit()
        await db.refresh(connector)
        return self._connector_to_channel_dict(connector)


__all__ = ["MessengerChannelManualSetupMixin"]
