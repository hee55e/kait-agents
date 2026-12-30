"""Messenger public action authority, target, and receipt state helpers."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import desc, select

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.services.connector_handlers.messenger_handler_parts.core.persistence import (
    mark_json_modified_if_mapped,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


_PUBLIC_ACTION_RECEIPTS_KEY = "public_action_receipts"
_ACTIVE_CHANNEL_STATUSES = {"connected", "active"}
logger = logging.getLogger(__name__)


class MessengerPublicActionStateMixin:
    """Context authority, verified target lookup, and durable receipt projection."""

    async def _resolve_public_action_target(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        user_id: UUID,
        current_ai_id: UUID,
        current_session_id: UUID | None,
        selector: str,
        platform: str,
    ) -> tuple[str, str | None] | None:
        normalized = str(selector or "current_session").strip().lower()
        if normalized == "current_session":
            return await self._resolve_current_session_target(
                db=db,
                connector=connector,
                user_id=user_id,
                current_ai_id=current_ai_id,
                current_session_id=current_session_id,
                platform=platform,
            )
        if normalized == "last_active":
            return await self._resolve_last_active_target(
                db=db,
                connector=connector,
                user_id=user_id,
                current_ai_id=current_ai_id,
                platform=platform,
            )
        return None

    async def _resolve_current_session_target(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        user_id: UUID,
        current_ai_id: UUID,
        current_session_id: UUID | None,
        platform: str,
    ) -> tuple[str, str | None] | None:
        if current_session_id is None:
            return None
        stmt = select(ChatSession).where(
            ChatSession.session_id == current_session_id,
            ChatSession.user_id == user_id,
            ChatSession.ai_instance_id == current_ai_id,
        )
        result = await db.execute(stmt)
        session = result.scalar_one_or_none()
        if session is None:
            return None
        target = self.resolve_session_delivery_target(
            connector.config or {},
            session_id=current_session_id,
        )
        if target is not None:
            return target
        return self._target_from_verified_session_name(
            session_name=getattr(session, "name", None),
            connector=connector,
            platform=platform,
        )

    async def _resolve_last_active_target(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        user_id: UUID,
        current_ai_id: UUID,
        platform: str,
    ) -> tuple[str, str | None] | None:
        prefix = f"messenger:{platform}:{connector.connector_instance_id}:"
        stmt = (
            select(ChatSession)
            .where(
                ChatSession.user_id == user_id,
                ChatSession.ai_instance_id == current_ai_id,
                ChatSession.name.like(f"{prefix}%"),
            )
            .order_by(desc(ChatSession.updated_at), desc(ChatSession.created_at))
            .limit(20)
        )
        result = await db.execute(stmt)
        for session in result.scalars().all():
            target = self.resolve_session_delivery_target(
                connector.config or {},
                session_id=getattr(session, "session_id", None),
            )
            if target is None:
                target = self._target_from_verified_session_name(
                    session_name=getattr(session, "name", None),
                    connector=connector,
                    platform=platform,
                )
            if target is not None:
                return target
        return None

    def _target_from_verified_session_name(
        self,
        *,
        session_name: Any,
        connector: UserConnector,
        platform: str,
    ) -> tuple[str, str | None] | None:
        parsed = self._parse_auto_binding_from_session_name(session_name)
        if parsed is None:
            return None
        parsed_platform, parsed_channel_id, chat_id, thread_id = parsed
        if parsed_platform != platform:
            return None
        if parsed_channel_id != str(connector.connector_instance_id):
            return None
        return chat_id, thread_id

    def _validate_public_channel_connector(
        self,
        *,
        connector: UserConnector | None,
        user_id: UUID,
        current_ai_id: UUID,
    ) -> tuple[str, str] | None:
        if connector is None or getattr(connector, "user_id", None) != user_id:
            return "MESSENGER_CHANNEL_NOT_FOUND", "Messenger channel not found"
        connector_id = str(getattr(connector, "connector_id", None) or "")
        if not connector_id.startswith(f"{self.CONNECTOR_ID_PREFIX}:"):
            return "MESSENGER_CHANNEL_NOT_FOUND", "Messenger channel not found"
        status = str(getattr(connector, "status", None) or "").strip().lower()
        if status not in _ACTIVE_CHANNEL_STATUSES:
            return "MESSENGER_CHANNEL_INACTIVE", "Messenger channel is not active"
        config = connector.config if isinstance(connector.config, dict) else {}
        try:
            configured_ai = UUID(str(config.get("ai_instance_id")))
        except (TypeError, ValueError):
            return (
                "MESSENGER_CHANNEL_AI_SCOPE_MISMATCH",
                "Messenger channel AI ownership is invalid",
            )
        if configured_ai != current_ai_id:
            return (
                "MESSENGER_CHANNEL_AI_SCOPE_MISMATCH",
                "Messenger channel belongs to another AI",
            )
        if not str(config.get("platform") or "").strip().lower():
            return (
                "MESSENGER_CHANNEL_PLATFORM_INVALID",
                "Messenger channel platform is not configured",
            )
        return None

    @staticmethod
    def _public_action_fingerprint(request: dict[str, Any]) -> str:
        payload = json.dumps(
            request,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _coerce_public_action_receipts(raw: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(raw, dict):
            return {}
        normalized: dict[str, dict[str, Any]] = {}
        for raw_key, raw_receipt in raw.items():
            receipt = MessengerPublicActionStateMixin._coerce_public_action_receipt(raw_receipt)
            key = str(raw_key).strip()
            if key and receipt is not None:
                normalized[key] = receipt
        # Idempotency receipts are durable mutation fences. Count-based eviction
        # would turn an old key back into an unseen key and permit a second
        # provider mutation, so accepted identities remain authoritative until
        # an explicit lifecycle contract replaces this retention rule.
        return normalized

    @staticmethod
    def _coerce_public_action_receipt(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        state = str(raw.get("state") or "").strip().lower()
        fingerprint = str(raw.get("fingerprint") or "").strip()
        action = str(raw.get("action") or "").strip().lower()
        if state not in {"pending", "completed", "uncertain"} or not fingerprint or not action:
            return None
        receipt: dict[str, Any] = {
            "state": state,
            "fingerprint": fingerprint,
            "action": action,
        }
        if state == "completed":
            receipt["success"] = bool(raw.get("success"))
            if isinstance(raw.get("result"), dict):
                receipt["result"] = MessengerPublicActionStateMixin._sanitize_public_result_data(
                    raw.get("result"),
                    action=action,
                )
            if isinstance(raw.get("error"), dict):
                receipt["error"] = MessengerPublicActionStateMixin._sanitize_public_error(raw["error"])
        return receipt

    @staticmethod
    def _sanitize_public_error(raw: Any) -> dict[str, Any]:
        source = raw if isinstance(raw, dict) else {}
        return {
            "code": str(source.get("code") or "MESSENGER_PROVIDER_REJECTED"),
            "message": str(
                source.get("message") or "The provider rejected the Messenger mutation"
            ),
            "retryable": False,
        }

    @staticmethod
    def _sanitize_public_result_data(
        raw: Any,
        *,
        action: str,
    ) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {}
        expected_types: dict[str, dict[str, type[Any]]] = {
            "send": {
                "channel_id": str,
                "message_id": str,
                "idempotency_replayed": bool,
            },
            "set_pin": {
                "channel_id": str,
                "message_id": str,
                "pinned": bool,
                "idempotency_replayed": bool,
            },
            "add_reaction": {
                "channel_id": str,
                "message_id": str,
                "emoji": str,
                "idempotency_replayed": bool,
            },
        }
        allowed = expected_types.get(str(action or "").strip().lower(), {})
        return {
            key: value
            for key, expected_type in allowed.items()
            if (value := raw.get(key)) is not None and isinstance(value, expected_type)
        }

    @staticmethod
    def _store_public_action_receipts(
        connector: UserConnector,
        receipts: dict[str, dict[str, Any]],
    ) -> None:
        config = dict(connector.config or {})
        # Never evict an accepted idempotency identity because newer operations
        # occurred. Pending/uncertain fences and completed replay/conflict
        # tombstones share this canonical durable owner.
        config[_PUBLIC_ACTION_RECEIPTS_KEY] = dict(receipts)
        connector.config = config
        mark_json_modified_if_mapped(connector, "config")

    @staticmethod
    async def _safe_rollback(db: AsyncSession) -> None:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.warning(
                    "Failed to roll back messenger public-action transaction",
                    exc_info=True,
                )

    @staticmethod
    def _public_error(
        action: str,
        code: str,
        message: str,
        *,
        status: str = "error",
    ) -> dict[str, Any]:
        return {
            "success": False,
            "status": status,
            "action": action or "unknown",
            "error": {
                "code": code,
                "message": message,
                "retryable": False,
            },
        }
