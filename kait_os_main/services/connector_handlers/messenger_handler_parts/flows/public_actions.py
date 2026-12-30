"""Provider-neutral public Messenger action orchestration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.services.connector_handlers.messenger.adapters.base import (
    MessengerMessageTarget,
    MessengerPinAction,
    MessengerReactionAction,
    MessengerResponse,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


_MUTATION_ACTIONS = {"send", "set_pin", "add_reaction"}
_PUBLIC_ACTION_RECEIPTS_KEY = "public_action_receipts"


class MessengerPublicActionMixin:
    """Public read/mutation facade over the existing Messenger execution owner."""

    async def list_public_action_channels(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        current_ai_id: UUID,
    ) -> dict[str, Any]:
        stmt = select(UserConnector).where(
            UserConnector.user_id == user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        channels: list[dict[str, Any]] = []
        for connector in result.scalars().all():
            projection = self._project_public_action_channel(
                connector=connector,
                user_id=user_id,
                current_ai_id=current_ai_id,
            )
            if projection is not None:
                channels.append(projection)
        channels.sort(key=lambda item: (item["label"].lower(), item["channel_id"]))
        return {
            "success": True,
            "status": "ok",
            "action": "list_channels",
            "data": {"channels": channels, "count": len(channels)},
        }

    def _project_public_action_channel(
        self,
        *,
        connector: UserConnector,
        user_id: UUID,
        current_ai_id: UUID,
    ) -> dict[str, Any] | None:
        if self._validate_public_channel_connector(
            connector=connector,
            user_id=user_id,
            current_ai_id=current_ai_id,
        ) is not None:
            return None
        try:
            platform = self._resolve_channel_platform(connector)
            capabilities = self._get_adapter(platform).interaction_capabilities()
        except Exception:
            return None
        return {
            "channel_id": str(connector.connector_instance_id),
            "label": str(connector.display_name or "Messenger Channel"),
            "platform": platform,
            "status": str(connector.status),
            "capabilities": {
                "send": bool(capabilities.outbound_send),
                "set_pin": bool(capabilities.pin),
                "add_reaction": bool(capabilities.reaction_add),
            },
        }

    async def execute_public_channel_action(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        current_ai_id: UUID,
        current_session_id: UUID | None,
        request: dict[str, Any],
    ) -> dict[str, Any]:
        prepared = await self._prepare_public_channel_action(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            current_session_id=current_session_id,
            request=request,
        )
        if isinstance(prepared, dict):
            return prepared
        connector, adapter, platform, channel_id, target, receipts, fingerprint = prepared
        action = str(request["action"])
        idempotency_key = str(request["idempotency_key"])
        pending = {"state": "pending", "fingerprint": fingerprint, "action": action}
        receipts[idempotency_key] = pending
        if not await self._persist_public_receipts(db, connector, receipts):
            return self._public_error(
                action,
                "MESSENGER_RECEIPT_PERSIST_FAILED",
                "Messenger mutation was not sent because its pending receipt could not be persisted",
            )
        return await self._execute_prepared_public_action(
            db=db,
            connector=connector,
            adapter=adapter,
            channel_id=channel_id,
            target=target,
            request=request,
            receipts=receipts,
            fingerprint=fingerprint,
            pending_receipt=pending,
        )

    async def _prepare_public_channel_action(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        current_ai_id: UUID,
        current_session_id: UUID | None,
        request: dict[str, Any],
    ) -> tuple[Any, ...] | dict[str, Any]:
        action = str(request.get("action") or "").strip().lower()
        if action not in _MUTATION_ACTIONS:
            return self._public_error(
                action,
                "MESSENGER_VALIDATION_ERROR",
                "Unsupported Messenger mutation",
            )
        try:
            channel_id = UUID(str(request.get("channel_id")))
        except (TypeError, ValueError):
            return self._public_error(
                action,
                "MESSENGER_VALIDATION_ERROR",
                "channel_id must be a KAIT channel UUID",
            )
        connector = await self._get_owned_channel_connector(
            db=db,
            user_id=user_id,
            channel_id=channel_id,
        )
        validation = self._validate_public_channel_connector(
            connector=connector,
            user_id=user_id,
            current_ai_id=current_ai_id,
        )
        if validation is not None:
            return self._public_error(action, *validation)
        assert connector is not None
        platform = self._resolve_channel_platform(connector)
        adapter = self._resolve_public_action_adapter(action, platform)
        if isinstance(adapter, dict):
            return adapter
        replay = self._resolve_public_action_replay(connector, request)
        if replay is not None:
            return replay
        target = await self._resolve_public_action_target(
            db=db,
            connector=connector,
            user_id=user_id,
            current_ai_id=current_ai_id,
            current_session_id=current_session_id,
            selector=str(request.get("target") or "current_session"),
            platform=platform,
        )
        if target is None:
            return self._public_error(
                action,
                "MESSENGER_TARGET_UNAVAILABLE",
                "No verified Messenger delivery context is available for the selected channel",
            )
        receipts = self._coerce_public_action_receipts(
            (connector.config or {}).get(_PUBLIC_ACTION_RECEIPTS_KEY)
        )
        return (
            connector,
            adapter,
            platform,
            channel_id,
            target,
            receipts,
            self._public_action_fingerprint(request),
        )

    def _resolve_public_action_adapter(self, action: str, platform: str) -> Any:
        try:
            adapter = self._get_adapter(platform)
            capabilities = adapter.interaction_capabilities()
        except Exception:
            return self._public_error(
                action,
                "MESSENGER_CAPABILITY_UNSUPPORTED",
                "The selected messenger provider does not expose this public capability",
                status="unsupported",
            )
        supported = {
            "send": bool(capabilities.outbound_send),
            "set_pin": bool(capabilities.pin),
            "add_reaction": bool(capabilities.reaction_add),
        }[action]
        if supported:
            return adapter
        return self._public_error(
            action,
            "MESSENGER_CAPABILITY_UNSUPPORTED",
            "The selected messenger provider does not support this action",
            status="unsupported",
        )

    def _resolve_public_action_replay(
        self,
        connector: UserConnector,
        request: dict[str, Any],
    ) -> dict[str, Any] | None:
        action = str(request["action"])
        fingerprint = self._public_action_fingerprint(request)
        receipts = self._coerce_public_action_receipts(
            (connector.config or {}).get(_PUBLIC_ACTION_RECEIPTS_KEY)
        )
        existing = receipts.get(str(request["idempotency_key"]))
        if not isinstance(existing, dict):
            return None
        if str(existing.get("fingerprint") or "") != fingerprint:
            return self._public_error(
                action,
                "MESSENGER_IDEMPOTENCY_CONFLICT",
                "The idempotency key is already bound to a different Messenger mutation",
                status="conflict",
            )
        state = str(existing.get("state") or "").strip().lower()
        if state == "completed":
            return self._project_completed_public_replay(action, existing)
        if state == "pending":
            return self._public_error(
                action,
                "MESSENGER_IDEMPOTENCY_PENDING",
                "The same Messenger mutation is already pending; automatic resend is blocked",
                status="pending",
            )
        return self._public_error(
            action,
            "MESSENGER_OUTCOME_UNCERTAIN",
            "The provider outcome is uncertain; automatic resend is blocked.",
            status="uncertain",
        )

    def _project_completed_public_replay(
        self,
        action: str,
        receipt: dict[str, Any],
    ) -> dict[str, Any]:
        if bool(receipt.get("success")):
            data = self._sanitize_public_result_data(
                receipt.get("result"),
                action=action,
            )
            data["idempotency_replayed"] = True
            return {
                "success": True,
                "status": "completed",
                "action": action,
                "data": data,
            }
        error = self._sanitize_public_error(receipt.get("error"))
        return self._public_error(
            action,
            error["code"],
            error["message"],
            status="rejected",
        )

    async def _execute_prepared_public_action(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        adapter: Any,
        channel_id: UUID,
        target: tuple[str, str | None],
        request: dict[str, Any],
        receipts: dict[str, dict[str, Any]],
        fingerprint: str,
        pending_receipt: dict[str, Any],
    ) -> dict[str, Any]:
        action = str(request["action"])
        idempotency_key = str(request["idempotency_key"])
        try:
            credentials = self.get_decrypted_credentials(connector)
        except Exception:
            return await self._finalize_public_failure(
                db=db,
                connector=connector,
                receipts=receipts,
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                action=action,
                error={
                    "code": "MESSENGER_CREDENTIAL_UNAVAILABLE",
                    "message": "The selected Messenger channel credentials are unavailable",
                },
                status="rejected",
            )
        provider_result = await self._invoke_public_provider_action(
            adapter=adapter,
            credentials=credentials,
            target=target,
            request=request,
        )
        if bool(provider_result.get("success")):
            return await self._finalize_public_success(
                db=db,
                connector=connector,
                channel_id=channel_id,
                request=request,
                provider_result=provider_result,
                receipts=receipts,
                fingerprint=fingerprint,
            )
        if bool(provider_result.get("outcome_uncertain")):
            return await self._finalize_public_uncertain(
                db=db,
                connector=connector,
                request=request,
                receipts=receipts,
                fingerprint=fingerprint,
            )
        return await self._finalize_public_failure(
            db=db,
            connector=connector,
            receipts=receipts,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            action=action,
            error={
                "code": "MESSENGER_PROVIDER_REJECTED",
                "message": "The provider rejected the Messenger mutation",
            },
            status="rejected",
        )

    async def _invoke_public_provider_action(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        target: tuple[str, str | None],
        request: dict[str, Any],
    ) -> dict[str, Any]:
        chat_id, thread_id = target
        try:
            if request["action"] == "send":
                return await adapter.send_response(
                    credentials,
                    MessengerResponse(
                        text=str(request.get("text") or ""),
                        chat_id=chat_id,
                        thread_id=thread_id,
                    ),
                )
            message_target = MessengerMessageTarget(
                chat_id=chat_id,
                message_id=str(request.get("message_id") or ""),
                thread_id=thread_id,
            )
            if request["action"] == "set_pin":
                return await adapter.set_message_pin(
                    credentials,
                    MessengerPinAction(
                        target=message_target,
                        pinned=bool(request.get("pinned")),
                    ),
                )
            return await adapter.add_message_reaction(
                credentials,
                MessengerReactionAction(
                    target=message_target,
                    emoji=str(request.get("emoji") or ""),
                ),
            )
        except Exception:
            return {"success": False, "outcome_uncertain": True}

