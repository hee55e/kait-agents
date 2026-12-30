"""Messenger dedupe/session/attachment selection mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.services.connector_handlers.messenger_handler_parts.core.persistence import (
    mark_json_modified_if_mapped,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from kait_os_main.db_models.user_connector import UserConnector


class MessengerDedupeMixin:
    """메시지 중복 방지/세션 키/전송 첨부 선별 책임."""

    _SESSION_BINDING_MODES = {"auto", "latest", "session"}
    _DEFAULT_SESSION_BINDING_MODE = "auto"
    _SESSION_DELIVERY_CONTEXTS_KEY = "session_delivery_contexts"
    _SESSION_DELIVERY_CONTEXTS_LIMIT = 200

    def select_delivery_attachments(self, attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """
        메신저로 직접 파일 전송할 첨부만 선별한다.
        정책: 단순 URL 첨부는 제외하고, 갤러리 기반 AI 생성 에셋만 전송.
        """
        if not attachments:
            return []

        selected: list[dict[str, Any]] = []
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            if self._is_generated_asset_attachment(attachment):
                selected.append(attachment)
        return selected

    def _is_generated_asset_attachment(self, attachment: dict[str, Any]) -> bool:
        if bool(attachment.get("is_generated_asset")):
            return True

        raw_url = attachment.get("url") or attachment.get("file_url") or attachment.get("reference")
        if not isinstance(raw_url, str) or not raw_url.strip():
            return False

        lowered = raw_url.strip().lower()
        return any(hint in lowered for hint in self._GENERATED_ASSET_URL_HINTS)

    def build_session_key(self, connector: UserConnector, message: Any) -> str:
        """채팅방 기준 세션 키 구성 (platform:channel:chat[:thread])."""
        platform = getattr(message, "platform", None) or (connector.config or {}).get("platform") or "unknown"
        chat_id = getattr(message, "chat_id", None)
        thread_id = getattr(message, "thread_id", None)
        base_id = chat_id or getattr(message, "user_id", None) or str(connector.connector_instance_id)
        session_key = f"{platform}:{connector.connector_instance_id}:{base_id}"
        if thread_id:
            session_key = f"{session_key}:{thread_id}"
        return session_key

    async def resolve_inbound_session_context(
        self,
        *,
        db: AsyncSession,
        connector: UserConnector,
        message: Any,
        ai_instance_id: str,
    ) -> tuple[str, UUID | None]:
        """인바운드 메시지의 세션 키/고정 세션 라우팅을 해석한다."""
        session_key = self.build_session_key(connector, message)
        config = connector.config or {}
        mode = self.resolve_channel_session_binding_mode(config)

        if mode == "session":
            bound_session_id = self.normalize_bound_session_id(config.get("bound_session_id"))
            if bound_session_id:
                try:
                    return session_key, UUID(bound_session_id)
                except ValueError:
                    pass
            return session_key, None

        if mode == "latest":
            latest_session_id = await self._resolve_latest_session_id(
                db=db,
                owner_user_id=getattr(connector, "user_id", None),
                ai_instance_id=ai_instance_id,
            )
            if latest_session_id:
                return session_key, latest_session_id
        return session_key, None

    async def _resolve_latest_session_id(
        self,
        *,
        db: AsyncSession,
        owner_user_id: Any,
        ai_instance_id: str,
    ) -> UUID | None:
        try:
            user_uuid = owner_user_id if isinstance(owner_user_id, UUID) else UUID(str(owner_user_id))
            ai_uuid = UUID(str(ai_instance_id))
        except (TypeError, ValueError):
            return None

        from kait_os_main.crud.chat import crud_chat_memory

        sessions = await crud_chat_memory.get_sessions_for_ai_instance(
            db=db,
            ai_instance_id=ai_uuid,
            user_id=user_uuid,
            limit=1,
        )
        if not sessions:
            return None
        first = sessions[0]
        if isinstance(first, UUID):
            return first
        try:
            return UUID(str(first))
        except (TypeError, ValueError):
            return None

    def normalize_session_binding_mode(self, raw_mode: Any) -> str:
        """채널 세션 바인딩 모드를 정규화한다."""
        if isinstance(raw_mode, str):
            normalized = raw_mode.strip().lower()
            if normalized in self._SESSION_BINDING_MODES:
                return normalized
        return self._DEFAULT_SESSION_BINDING_MODE

    def resolve_channel_session_binding_mode(self, config: dict[str, Any] | None) -> str:
        """채널 config에서 세션 바인딩 모드를 해석한다."""
        if not isinstance(config, dict):
            return self._DEFAULT_SESSION_BINDING_MODE
        return self.normalize_session_binding_mode(config.get("session_binding_mode"))

    @staticmethod
    def normalize_bound_session_id(raw_session_id: Any) -> str | None:
        """bound_session_id 문자열을 정규화한다."""
        if raw_session_id is None:
            return None
        text = str(raw_session_id).strip()
        return text or None

    def _extract_update_id(self, message: Any) -> int | None:
        raw = getattr(message, "raw_data", None)
        if isinstance(raw, dict):
            update_id = raw.get("update_id")
            if isinstance(update_id, int):
                return update_id
        return None

    def _is_duplicate_message(self, connector: UserConnector, message: Any) -> bool:
        config = connector.config or {}

        update_id = self._extract_update_id(message)
        last_update_id = config.get("last_update_id")
        if update_id is not None and isinstance(last_update_id, int):
            if update_id <= last_update_id:
                return True

        dedupe_key = self._extract_message_dedupe_key(message)
        recent_keys = config.get("recent_dedupe_keys")
        if dedupe_key and isinstance(recent_keys, list) and dedupe_key in recent_keys:
            return True

        chat_id = getattr(message, "chat_id", None)
        message_id = getattr(message, "message_id", None)
        last_message_ids = config.get("last_message_ids")
        if chat_id and message_id and isinstance(last_message_ids, dict):
            last_id = last_message_ids.get(str(chat_id))
            if last_id is not None and self._is_message_id_not_newer(last_id, message_id):
                return True

        return False

    def _record_message_processed(
        self,
        connector: UserConnector,
        message: Any,
        *,
        session_id: UUID | str | None = None,
    ) -> None:
        config = connector.config or {}

        update_id = self._extract_update_id(message)
        if isinstance(update_id, int):
            config["last_update_id"] = update_id

        chat_id = getattr(message, "chat_id", None)
        message_id = getattr(message, "message_id", None)
        if chat_id and message_id:
            last_message_ids = config.get("last_message_ids")
            if not isinstance(last_message_ids, dict):
                last_message_ids = {}
            last_message_ids[str(chat_id)] = str(message_id)
            config["last_message_ids"] = last_message_ids

        chat_id_text = str(chat_id).strip() if chat_id is not None else ""
        if chat_id_text:
            config["last_chat_id"] = chat_id_text

        thread_id = getattr(message, "thread_id", None)
        thread_id_text = str(thread_id).strip() if thread_id is not None else ""
        config["last_thread_id"] = thread_id_text or None
        self._record_session_delivery_context(
            config=config,
            session_id=session_id,
            chat_id=chat_id_text or None,
            thread_id=thread_id_text or None,
        )

        dedupe_key = self._extract_message_dedupe_key(message)
        if dedupe_key:
            recent_keys = config.get("recent_dedupe_keys")
            if not isinstance(recent_keys, list):
                recent_keys = []
            filtered = [key for key in recent_keys if isinstance(key, str) and key]
            filtered.append(dedupe_key)
            if len(filtered) > self._RECENT_DEDUPE_KEYS_LIMIT:
                filtered = filtered[-self._RECENT_DEDUPE_KEYS_LIMIT :]
            config["recent_dedupe_keys"] = filtered

        connector.config = config
        mark_json_modified_if_mapped(connector, "config")

    def _record_session_delivery_context(
        self,
        *,
        config: dict[str, Any],
        session_id: UUID | str | None,
        chat_id: str | None,
        thread_id: str | None,
    ) -> None:
        session_id_text = self._normalize_delivery_session_id(session_id)
        if not session_id_text or not chat_id:
            return

        contexts = self._coerce_session_delivery_contexts(config.get(self._SESSION_DELIVERY_CONTEXTS_KEY))
        contexts.pop(session_id_text, None)
        contexts[session_id_text] = {
            "chat_id": chat_id,
            "thread_id": thread_id or None,
        }
        while len(contexts) > self._SESSION_DELIVERY_CONTEXTS_LIMIT:
            oldest_key = next(iter(contexts.keys()))
            contexts.pop(oldest_key, None)
        config[self._SESSION_DELIVERY_CONTEXTS_KEY] = contexts

    def resolve_session_delivery_target(
        self,
        config: dict[str, Any] | None,
        *,
        session_id: UUID | str | None,
    ) -> tuple[str, str | None] | None:
        session_id_text = self._normalize_delivery_session_id(session_id)
        if not session_id_text or not isinstance(config, dict):
            return None

        contexts = self._coerce_session_delivery_contexts(config.get(self._SESSION_DELIVERY_CONTEXTS_KEY))
        entry = contexts.get(session_id_text)
        if not isinstance(entry, dict):
            return None

        chat_id = str(entry.get("chat_id") or "").strip()
        if not chat_id:
            return None
        thread_raw = entry.get("thread_id")
        thread_id = str(thread_raw).strip() if thread_raw is not None else ""
        return chat_id, (thread_id or None)

    @staticmethod
    def _normalize_delivery_session_id(session_id: UUID | str | None) -> str | None:
        if session_id is None:
            return None
        text = str(session_id).strip()
        return text or None

    @staticmethod
    def _coerce_session_delivery_contexts(raw_contexts: Any) -> dict[str, dict[str, str | None]]:
        if not isinstance(raw_contexts, dict):
            return {}

        normalized: dict[str, dict[str, str | None]] = {}
        for raw_session_id, raw_entry in raw_contexts.items():
            session_id = str(raw_session_id).strip()
            if not session_id or not isinstance(raw_entry, dict):
                continue

            chat_id = str(raw_entry.get("chat_id") or "").strip()
            if not chat_id:
                continue

            thread_raw = raw_entry.get("thread_id")
            thread_id = str(thread_raw).strip() if thread_raw is not None else ""
            normalized[session_id] = {
                "chat_id": chat_id,
                "thread_id": thread_id or None,
            }
        return normalized

    def _extract_message_dedupe_key(self, message: Any) -> str | None:
        response_context = getattr(message, "response_context", None)
        if isinstance(response_context, dict):
            response_dedupe_key = response_context.get("provider_dedupe_key")
            if isinstance(response_dedupe_key, str) and response_dedupe_key:
                return response_dedupe_key

        raw = getattr(message, "raw_data", None)
        if isinstance(raw, dict):
            event_id = raw.get("event_id")
            if isinstance(event_id, str) and event_id:
                return f"event:{event_id}"

            interaction_id = raw.get("id")
            if isinstance(interaction_id, str) and interaction_id:
                return f"interaction:{interaction_id}"

            update_id = raw.get("update_id")
            if isinstance(update_id, int):
                return f"update:{update_id}"

        chat_id = getattr(message, "chat_id", None)
        message_id = getattr(message, "message_id", None)
        if chat_id and message_id:
            return f"message:{chat_id}:{message_id}"

        return None

    async def _acquire_inflight_dedupe_key(self, dedupe_key: str) -> bool:
        async with self._inflight_dedupe_lock:
            if dedupe_key in self._inflight_dedupe_keys:
                return False
            self._inflight_dedupe_keys.add(dedupe_key)
            return True

    async def _release_inflight_dedupe_key(self, dedupe_key: str) -> None:
        async with self._inflight_dedupe_lock:
            self._inflight_dedupe_keys.discard(dedupe_key)

    def _is_message_id_not_newer(self, previous_id: Any, current_id: Any) -> bool:
        prev = str(previous_id).strip()
        curr = str(current_id).strip()
        if not prev or not curr:
            return False

        try:
            return int(curr) <= int(prev)
        except (TypeError, ValueError):
            pass

        try:
            return float(curr) <= float(prev)
        except (TypeError, ValueError):
            pass

        return curr == prev
