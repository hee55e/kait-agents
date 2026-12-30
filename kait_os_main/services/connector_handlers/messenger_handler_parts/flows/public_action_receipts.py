"""Messenger public action receipt terminalization."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.db_models.user_connector import UserConnector

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerPublicActionReceiptMixin:
    """Persist completed, rejected, and uncertain public mutation receipts."""

    async def _finalize_public_success(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        channel_id: UUID,
        request: dict[str, Any],
        provider_result: dict[str, Any],
        receipts: dict[str, dict[str, Any]],
        fingerprint: str,
    ) -> dict[str, Any]:
        action = str(request["action"])
        key = str(request["idempotency_key"])
        data = self._public_success_data(
            action=action,
            channel_id=channel_id,
            request=request,
            provider_result=provider_result,
        )
        receipts[key] = {
            "state": "completed",
            "fingerprint": fingerprint,
            "action": action,
            "success": True,
            "result": dict(data),
        }
        if not await self._persist_public_receipts(db, connector, receipts):
            # The first pending commit is already durable. A real SQLAlchemy
            # rollback expires the mapped connector, so touching config here
            # would attempt implicit async IO outside greenlet_spawn.
            return self._public_error(
                action,
                "MESSENGER_OUTCOME_UNCERTAIN",
                "The provider accepted the mutation but completion persistence failed; automatic resend is blocked.",
                status="uncertain",
            )
        return {
            "success": True,
            "status": "completed",
            "action": action,
            "data": data,
        }

    async def _finalize_public_uncertain(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        request: dict[str, Any],
        receipts: dict[str, dict[str, Any]],
        fingerprint: str,
    ) -> dict[str, Any]:
        action = str(request["action"])
        key = str(request["idempotency_key"])
        receipts[key] = {
            "state": "uncertain",
            "fingerprint": fingerprint,
            "action": action,
        }
        # If terminal persistence fails, rollback restores the already-durable
        # pending receipt. Do not touch the rollback-expired mapped connector.
        await self._persist_public_receipts(db, connector, receipts)
        return self._public_error(
            action,
            "MESSENGER_OUTCOME_UNCERTAIN",
            "The provider outcome is uncertain; automatic resend is blocked.",
            status="uncertain",
        )

    async def _finalize_public_failure(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        receipts: dict[str, dict[str, Any]],
        idempotency_key: str,
        fingerprint: str,
        action: str,
        error: dict[str, Any],
        status: str,
    ) -> dict[str, Any]:
        sanitized = self._sanitize_public_error(error)
        receipts[idempotency_key] = {
            "state": "completed",
            "fingerprint": fingerprint,
            "action": action,
            "success": False,
            "error": sanitized,
        }
        if not await self._persist_public_receipts(db, connector, receipts):
            return self._public_error(
                action,
                "MESSENGER_IDEMPOTENCY_PENDING",
                "The provider rejected the mutation but final receipt persistence failed; automatic resend is blocked",
                status="pending",
            )
        return {
            "success": False,
            "status": status,
            "action": action,
            "error": sanitized,
        }

    async def _persist_public_receipts(
        self,
        db: AsyncSession,
        connector: UserConnector,
        receipts: dict[str, dict[str, Any]],
    ) -> bool:
        self._store_public_action_receipts(connector, receipts)
        try:
            await db.commit()
            return True
        except Exception:
            await self._safe_rollback(db)
            return False

    @staticmethod
    def _public_success_data(
        *,
        action: str,
        channel_id: UUID,
        request: dict[str, Any],
        provider_result: dict[str, Any],
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "channel_id": str(channel_id),
            "idempotency_replayed": False,
        }
        if action == "send":
            if provider_result.get("message_id") is not None:
                data["message_id"] = str(provider_result["message_id"])
        elif action == "set_pin":
            data["message_id"] = str(request.get("message_id") or "")
            data["pinned"] = bool(request.get("pinned"))
        else:
            data["message_id"] = str(request.get("message_id") or "")
            data["emoji"] = str(request.get("emoji") or "")
        return data
