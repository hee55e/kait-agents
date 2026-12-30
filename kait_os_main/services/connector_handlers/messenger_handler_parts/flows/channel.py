"""Messenger channel CRUD/lifecycle mixin."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.connectors.base import MESSENGER_PLATFORMS
from kait_os_main.db_models.user_connector import UserConnector

from .channel_cleanup import require_remote_messenger_channel_cleanup
from .channel_manual_setup import MessengerChannelManualSetupMixin
from .channel_smart_credentials import MessengerChannelSmartCredentialMixin
from .channel_validation import MessengerChannelValidationMixin

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class MessengerChannelMixin(
    MessengerChannelManualSetupMixin,
    MessengerChannelSmartCredentialMixin,
    MessengerChannelValidationMixin,
):
    """메신저 채널 생성/조회/삭제 및 폴링 복구 책임."""

    _CREDENTIAL_MODE_MANUAL = "manual"
    _CREDENTIAL_MODE_SMART = "smart"
    _MESSENGER_CONNECTOR_ID = "native-messenger"

    async def create_channel(
        self,
        db: AsyncSession,
        user_id: UUID,
        *,
        platform: str,
        ai_instance_id: UUID,
        credentials: dict[str, str],
        channel_name: str | None = None,
        session_type: str = "personal",
        session_binding_mode: str = "auto",
        bound_session_id: str | None = None,
    ) -> dict[str, Any]:
        """새 메신저 채널 생성."""
        self._validate_supported_platform(platform)
        await self._validate_channel_ai_owner(
            db=db,
            owner_user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
        adapter = self._get_adapter(platform)
        normalized_credentials = await self._resolve_channel_credentials(
            db=db,
            user_id=user_id,
            platform=platform,
            adapter=adapter,
            credentials=credentials,
        )
        channel_uuid, connector_id, webhook_url = self._build_channel_identity(platform)

        validate_prerequisites = getattr(adapter, "validate_registration_prerequisites", None)
        if callable(validate_prerequisites):
            validate_prerequisites(normalized_credentials, webhook_url)
        normalized_mode = self.normalize_session_binding_mode(session_binding_mode)
        normalized_bound_session_id = self._normalize_bound_session_id_for_mode(
            mode=normalized_mode,
            bound_session_id=bound_session_id,
        )
        await self._validate_bound_session_for_channel(
            db=db,
            owner_user_id=user_id,
            ai_instance_id=ai_instance_id,
            mode=normalized_mode,
            bound_session_id=normalized_bound_session_id,
        )

        connector = await self._build_channel_connector(
            user_id=user_id,
            platform=platform,
            ai_instance_id=ai_instance_id,
            normalized_credentials=normalized_credentials,
            connector_id=connector_id,
            channel_uuid=channel_uuid,
            webhook_url=webhook_url,
            session_type=session_type,
            session_binding_mode=normalized_mode,
            bound_session_id=normalized_bound_session_id,
            channel_name=channel_name,
            adapter=adapter,
        )
        db.add(connector)
        await db.flush()

        await self._register_channel_webhook(
            connector=connector,
            adapter=adapter,
            normalized_credentials=normalized_credentials,
            webhook_url=webhook_url,
            channel_uuid=channel_uuid,
        )

        await db.commit()
        await db.refresh(connector)
        return self._connector_to_channel_dict(connector)

    @staticmethod
    def _validate_supported_platform(platform: str) -> None:
        if platform not in MESSENGER_PLATFORMS:
            raise ValueError(f"Unsupported platform: {platform}. Supported: {MESSENGER_PLATFORMS}")

    async def _resolve_channel_credentials(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        platform: str,
        adapter: Any,
        credentials: dict[str, str] | None,
    ) -> dict[str, str]:
        normalized_credentials = dict(credentials or {})
        credential_mode = self._normalize_credential_mode(normalized_credentials.get("credential_mode"))
        normalized_credentials["credential_mode"] = credential_mode

        if credential_mode == self._CREDENTIAL_MODE_SMART:
            if not self._get_platform_auth_fields(platform):
                raise ValueError(
                    "Smart credential mode is unavailable because messenger platform auth contract "
                    f"was not found in connector manifest: {platform}"
                )
            smart_overrides = await self._load_smart_credential_overrides(
                db=db,
                user_id=user_id,
                platform=platform,
            )
            for key, value in smart_overrides.items():
                if key == "connection_mode":
                    continue
                existing = normalized_credentials.get(key)
                if isinstance(existing, str) and existing.strip():
                    continue
                normalized_credentials[key] = value

        resolved_mode = adapter.resolve_connection_mode(normalized_credentials)
        normalized_credentials["connection_mode"] = resolved_mode
        if credential_mode == self._CREDENTIAL_MODE_SMART:
            missing_fields = self._collect_missing_smart_required_fields(
                platform=platform,
                connection_mode=resolved_mode,
                credentials=normalized_credentials,
            )
        else:
            missing_fields = self._collect_missing_required_fields(
                platform=platform,
                connection_mode=resolved_mode,
                credentials=normalized_credentials,
            )

        if missing_fields:
            missing_labels = [
                self._format_smart_missing_field_label(platform=platform, field=field) for field in missing_fields
            ]
            if credential_mode == self._CREDENTIAL_MODE_SMART:
                raise ValueError(
                    "Smart credential mode is missing required values: "
                    f"{', '.join(missing_labels)}. "
                    "Set the corresponding user env keys or switch credential_mode to manual."
                )
            raise ValueError(f"Messenger credential mode is missing required values: {', '.join(missing_labels)}.")

        return normalized_credentials

    def _build_channel_identity(self, platform: str) -> tuple[uuid.UUID, str, str]:
        channel_uuid = uuid.uuid4()
        connector_id = f"{self.CONNECTOR_ID_PREFIX}:{platform}:{channel_uuid}"
        webhook_url = f"/api/v1/messenger/{channel_uuid}"
        return channel_uuid, connector_id, webhook_url

    async def _build_channel_connector(
        self,
        *,
        user_id: UUID,
        platform: str,
        ai_instance_id: UUID,
        normalized_credentials: dict[str, str],
        connector_id: str,
        channel_uuid: uuid.UUID,
        webhook_url: str,
        session_type: str,
        session_binding_mode: str,
        bound_session_id: str | None,
        channel_name: str | None,
        adapter: Any,
    ) -> UserConnector:
        connection_mode = normalized_credentials.get("connection_mode")
        credential_mode = self._normalize_credential_mode(normalized_credentials.get("credential_mode"))

        config = {
            "platform": platform,
            "ai_instance_id": str(ai_instance_id),
            "session_type": session_type,
            "connection_mode": connection_mode,
            "credential_mode": credential_mode,
            "webhook_url": webhook_url,
            "webhook_registered": False,
            "channel_uuid": str(channel_uuid),
            "session_binding_mode": session_binding_mode,
            "bound_session_id": bound_session_id,
            "session_delivery_contexts": {},
            "last_chat_id": None,
            "last_thread_id": None,
            "last_outbound_message_id_by_session": {},
        }

        resolved_channel_name = channel_name
        try:
            bot_info = await adapter.get_bot_info(normalized_credentials)
            if bot_info:
                config["bot_info"] = bot_info
                if not resolved_channel_name and bot_info.get("username"):
                    resolved_channel_name = f"@{bot_info['username']}"
        except Exception as exc:
            logger.warning("Failed to get bot info: %s", exc)

        if platform == "discord":
            bot_info = config.get("bot_info")
            bot_user_id = str(bot_info.get("id") or "").strip() if isinstance(bot_info, dict) else ""
            if connection_mode == "gateway" and not bot_user_id:
                raise ValueError("Discord Gateway credentials did not authenticate a bot identity.")
            if bot_user_id:
                # Exact mention admission needs the authenticated application's
                # bot identity at runtime; keep it with the encrypted credentials.
                normalized_credentials["bot_user_id"] = bot_user_id

        encrypted_creds = self._encryption.encrypt_dict(normalized_credentials)
        return UserConnector(
            connector_instance_id=channel_uuid,
            user_id=user_id,
            connector_id=connector_id,
            connector_type="native",
            display_name=resolved_channel_name or f"{platform.title()} Channel",
            description=f"Messenger Bridge - {platform.title()}",
            status="pending",
            encrypted_credentials=encrypted_creds,
            config=config,
        )

    async def _register_channel_webhook(
        self,
        *,
        connector: UserConnector,
        adapter: Any,
        normalized_credentials: dict[str, str],
        webhook_url: str,
        channel_uuid: uuid.UUID,
    ) -> None:
        try:
            webhook_result = await adapter.register_webhook(
                credentials=normalized_credentials,
                webhook_url=webhook_url,
                channel_id=str(channel_uuid),
            )
        except Exception as exc:
            logger.error("Webhook registration failed: %s", exc)
            connector.status = "error"
            connector.status_message = str(exc)
            return

        if webhook_result.get("success"):
            self._apply_webhook_success_state(connector, webhook_result)
            await self._maybe_enable_polling(
                adapter=adapter,
                normalized_credentials=normalized_credentials,
                channel_uuid=channel_uuid,
                connector=connector,
                webhook_result=webhook_result,
            )
            return

        connector.status = "error"
        connector.status_message = webhook_result.get("error", "Webhook registration failed")

    async def list_channels(
        self,
        db: AsyncSession,
        user_id: UUID,
    ) -> list[dict[str, Any]]:
        """사용자의 모든 메신저 채널 조회."""
        stmt = select(UserConnector).where(
            UserConnector.user_id == user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connectors = result.scalars().all()
        return [self._connector_to_channel_dict(connector) for connector in connectors]

    def _is_messenger_connector(self, connector: UserConnector) -> bool:
        connector_id = str(connector.connector_id or "")
        return connector_id.startswith(f"{self.CONNECTOR_ID_PREFIX}:")

    async def get_channel(
        self,
        db: AsyncSession,
        user_id: UUID,
        channel_id: UUID,
    ) -> dict[str, Any] | None:
        """채널 ID로 조회."""
        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.user_id == user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connector = result.scalar_one_or_none()
        if not connector or not self._is_messenger_connector(connector):
            return None
        return self._connector_to_channel_dict(connector)

    async def get_channel_by_uuid(
        self,
        db: AsyncSession,
        channel_uuid: str,
    ) -> UserConnector | None:
        """UUID 문자열로 채널 조회 (웹훅 라우팅용)."""
        try:
            channel_id = UUID(channel_uuid)
        except ValueError:
            return None

        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connector = result.scalar_one_or_none()
        if not connector or not self._is_messenger_connector(connector):
            return None
        return connector

    async def delete_channel(
        self,
        db: AsyncSession,
        user_id: UUID,
        channel_id: UUID,
        *,
        manual_cleanup_confirmed: bool = False,
    ) -> bool:
        """채널 삭제 (웹훅 해제 포함)."""
        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.user_id == user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connector = result.scalar_one_or_none()
        if not connector or not self._is_messenger_connector(connector):
            return False

        platform = str((connector.config or {}).get("platform") or "").strip().lower()
        await require_remote_messenger_channel_cleanup(
            platform=platform,
            channel_id=channel_id,
            encrypted_credentials=connector.encrypted_credentials,
            adapter_factory=self._get_adapter,
            credential_decryptor=self._encryption.decrypt_dict,
            manual_cleanup_confirmed=manual_cleanup_confirmed,
        )

        await db.delete(connector)
        await db.commit()
        return True

    async def update_channel_routing(
        self,
        db: AsyncSession,
        user_id: UUID,
        channel_id: UUID,
        *,
        session_binding_mode: str,
        bound_session_id: str | None,
    ) -> dict[str, Any] | None:
        """채널 세션 바인딩 라우팅 설정을 갱신한다."""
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
        normalized_mode = self.normalize_session_binding_mode(session_binding_mode)
        normalized_bound_session_id = self._normalize_bound_session_id_for_mode(
            mode=normalized_mode,
            bound_session_id=bound_session_id,
        )
        try:
            ai_instance_id = UUID(str(config.get("ai_instance_id")))
        except ValueError as exc:
            raise ValueError("채널에 ai_instance_id 설정이 올바르지 않습니다.") from exc
        await self._validate_bound_session_for_channel(
            db=db,
            owner_user_id=user_id,
            ai_instance_id=ai_instance_id,
            mode=normalized_mode,
            bound_session_id=normalized_bound_session_id,
        )

        config["session_binding_mode"] = normalized_mode
        config["bound_session_id"] = normalized_bound_session_id
        connector.config = config
        flag_modified(connector, "config")
        await db.commit()
        await db.refresh(connector)
        return self._connector_to_channel_dict(connector)

    async def update_channel_status(
        self,
        db: AsyncSession,
        channel_id: UUID,
        status: str,
        message: str | None = None,
    ) -> None:
        """채널 상태 업데이트."""
        stmt = select(UserConnector).where(
            UserConnector.connector_instance_id == channel_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        connector = result.scalar_one_or_none()
        if not connector or not self._is_messenger_connector(connector):
            return

        connector.status = status
        if message:
            connector.status_message = message
        await db.commit()

    def _connector_to_channel_dict(self, connector: UserConnector) -> dict[str, Any]:
        """UserConnector -> 채널 딕셔너리 변환."""
        config = connector.config or {}
        return {
            "channel_id": str(connector.connector_instance_id),
            "platform": config.get("platform"),
            "ai_instance_id": config.get("ai_instance_id"),
            "session_type": config.get("session_type", "personal"),
            "connection_mode": config.get("connection_mode"),
            "credential_mode": config.get("credential_mode", self._CREDENTIAL_MODE_MANUAL),
            "session_binding_mode": self.resolve_channel_session_binding_mode(config),
            "bound_session_id": self.normalize_bound_session_id(config.get("bound_session_id")),
            "webhook_url": config.get("webhook_url"),
            "webhook_registered": config.get("webhook_registered", False),
            "manual_setup_required": config.get("manual_setup_required", False),
            "manual_setup_confirmed": config.get("manual_setup_confirmed", False),
            "required_header_name": config.get("required_header_name"),
            "bot_info": config.get("bot_info"),
            "display_name": connector.display_name,
            "status": connector.status,
            "status_message": connector.status_message,
            "created_at": connector.created_at.isoformat() if connector.created_at else None,
            "updated_at": connector.updated_at.isoformat() if connector.updated_at else None,
        }

    def get_decrypted_credentials(self, connector: UserConnector) -> dict[str, str]:
        """암호화된 자격증명 복호화."""
        if not connector.encrypted_credentials:
            return {}
        return self._encryption.decrypt_dict(connector.encrypted_credentials)
