"""Messenger channel runtime/context-policy helpers."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from kait_os_main.db_models.user_connector import UserConnector
from .channel_runtime_channel_ops import (
    maybe_enable_polling as _maybe_enable_polling_impl,
    maybe_enable_runtime_listener as _maybe_enable_runtime_listener_impl,
    resume_polling_channels as _resume_polling_channels_impl,
    resume_runtime_channels as _resume_runtime_channels_impl,
    set_account_ingress_paused as _set_account_ingress_paused_impl,
    stop_polling_channels as _stop_polling_channels_impl,
    stop_runtime_listeners as _stop_runtime_listeners_impl,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class MessengerChannelRuntimeMixin:
    """메신저 채널 런타임 리스너 책임."""

    _RUNTIME_CONNECTION_MODES = {"polling", "socket_mode", "gateway"}
    _ACCOUNT_INGRESS_PAUSE_CONFIG_KEY = "account_ingress_pause"
    _DEFAULT_INGRESS_RUNTIME_STATE = {
        "paused": False,
        "reason": None,
        "paused_at": None,
        "source": None,
    }
    _DEFAULT_USER_INGRESS_RUNTIME_STATE = {
        "paused": False,
        "reason": None,
        "paused_at": None,
        "source": None,
    }

    def _ensure_ingress_runtime_state(self) -> dict[str, object]:
        state = getattr(self, "_ingress_runtime_state", None)
        if not isinstance(state, dict):
            state = dict(self._DEFAULT_INGRESS_RUNTIME_STATE)
            setattr(self, "_ingress_runtime_state", state)

        lock = getattr(self, "_ingress_runtime_lock", None)
        if lock is None:
            setattr(self, "_ingress_runtime_lock", asyncio.Lock())
        return state

    def get_ingress_runtime_state(self) -> dict[str, object]:
        state = self._ensure_ingress_runtime_state()
        return {
            "paused": bool(state.get("paused", False)),
            "reason": state.get("reason"),
            "paused_at": state.get("paused_at"),
            "source": state.get("source"),
        }

    def is_ingress_paused(self) -> bool:
        state = self._ensure_ingress_runtime_state()
        return bool(state.get("paused", False))

    @staticmethod
    def _normalize_runtime_user_uuid(user_id: object) -> uuid.UUID:
        if isinstance(user_id, uuid.UUID):
            return user_id
        try:
            return uuid.UUID(str(user_id))
        except Exception as exc:
            raise ValueError("user_id is required for account-scoped ingress control") from exc

    @staticmethod
    def _default_persisted_account_ingress_state() -> dict[str, object]:
        return {
            "paused": False,
            "reason": None,
            "paused_at": None,
            "source": None,
            "scope": "persisted",
            "channel_count": 0,
            "paused_channel_count": 0,
            "paused_channel_ids": [],
        }

    def _normalize_persisted_account_ingress_state(self, raw_state: object) -> dict[str, object]:
        state = self._default_persisted_account_ingress_state()
        if not isinstance(raw_state, dict):
            return state

        paused = bool(raw_state.get("paused"))
        state["paused"] = paused
        if not paused:
            return state

        reason = raw_state.get("reason")
        if reason is not None:
            normalized_reason = str(reason).strip()
            state["reason"] = normalized_reason or None

        paused_at = raw_state.get("paused_at")
        if paused_at is not None:
            normalized_paused_at = str(paused_at).strip()
            state["paused_at"] = normalized_paused_at or None

        source = raw_state.get("source")
        if source is not None:
            normalized_source = str(source).strip()
            state["source"] = normalized_source or None
        return state

    def get_connector_persisted_account_ingress_state(self, connector: object) -> dict[str, object]:
        config = getattr(connector, "config", None)
        if not isinstance(config, dict):
            return self._default_persisted_account_ingress_state()

        state = self._normalize_persisted_account_ingress_state(
            config.get(self._ACCOUNT_INGRESS_PAUSE_CONFIG_KEY)
        )
        state["channel_count"] = 1
        if state.get("paused"):
            state["paused_channel_count"] = 1
            connector_id = getattr(connector, "connector_instance_id", None)
            if connector_id is not None:
                state["paused_channel_ids"] = [str(connector_id)]
        return state

    @staticmethod
    def _merge_effective_ingress_state(
        runtime_state: dict[str, object],
        persisted_state: dict[str, object],
    ) -> dict[str, object]:
        merged = dict(runtime_state)
        merged["persisted"] = persisted_state

        runtime_paused = bool(runtime_state.get("paused"))
        persisted_paused = bool(persisted_state.get("paused"))
        if not persisted_paused:
            return merged

        reason_parts: list[str] = []
        runtime_reason = runtime_state.get("reason")
        persisted_reason = persisted_state.get("reason")
        if runtime_reason:
            reason_parts.append(f"runtime:{runtime_reason}")
        if persisted_reason:
            reason_parts.append(f"persisted:{persisted_reason}")

        runtime_scope = str(runtime_state.get("scope") or "").strip() or "runtime"
        merged["paused"] = True
        merged["scope"] = "persisted" if not runtime_paused else f"persisted_and_{runtime_scope}"
        merged["reason"] = " | ".join(reason_parts) if reason_parts else "persisted_account_pause"
        return merged

    @staticmethod
    def _latest_paused_at(values: list[str]) -> str | None:
        if not values:
            return None
        return sorted(values)[-1]

    def _aggregate_persisted_account_ingress_state(self, connectors: list[UserConnector]) -> dict[str, object]:
        snapshot = self._default_persisted_account_ingress_state()
        snapshot["channel_count"] = len(connectors)
        if not connectors:
            return snapshot

        paused_states: list[tuple[str, dict[str, object]]] = []
        for connector in connectors:
            state = self.get_connector_persisted_account_ingress_state(connector)
            if state.get("paused"):
                paused_states.append((str(connector.connector_instance_id), state))

        if not paused_states:
            return snapshot

        snapshot["paused"] = True
        snapshot["paused_channel_count"] = len(paused_states)
        snapshot["paused_channel_ids"] = [item[0] for item in paused_states]

        paused_at_candidates = [
            str(state.get("paused_at"))
            for _, state in paused_states
            if state.get("paused_at")
        ]
        snapshot["paused_at"] = self._latest_paused_at(paused_at_candidates)

        first_state = paused_states[0][1]
        snapshot["reason"] = first_state.get("reason")
        snapshot["source"] = first_state.get("source")
        return snapshot

    async def _load_account_channels_for_ingress(self, db: AsyncSession, *, user_id: object) -> list[UserConnector]:
        normalized_user_id = self._normalize_runtime_user_uuid(user_id)
        stmt = select(UserConnector).where(
            UserConnector.user_id == normalized_user_id,
            UserConnector.connector_id.like(f"{self.CONNECTOR_ID_PREFIX}:%"),
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def get_account_persisted_ingress_state(
        self,
        db: AsyncSession,
        *,
        user_id: object,
    ) -> dict[str, object]:
        connectors = await self._load_account_channels_for_ingress(db, user_id=user_id)
        return self._aggregate_persisted_account_ingress_state(connectors)

    @staticmethod
    def _normalize_runtime_user_key(user_id: object) -> str | None:
        if user_id is None:
            return None
        normalized = str(user_id).strip()
        return normalized or None

    def _ensure_user_ingress_runtime_states(self) -> dict[str, dict[str, object]]:
        self._ensure_ingress_runtime_state()
        states = getattr(self, "_user_ingress_runtime_states", None)
        if not isinstance(states, dict):
            states = {}
            setattr(self, "_user_ingress_runtime_states", states)
        return states

    def get_user_ingress_runtime_state(self, user_id: object) -> dict[str, object]:
        user_key = self._normalize_runtime_user_key(user_id)
        if user_key is None:
            return {
                "paused": False,
                "reason": None,
                "paused_at": None,
                "source": None,
                "user_id": None,
            }

        states = self._ensure_user_ingress_runtime_states()
        state = states.get(user_key)
        if not isinstance(state, dict):
            state = dict(self._DEFAULT_USER_INGRESS_RUNTIME_STATE)
        return {
            "paused": bool(state.get("paused", False)),
            "reason": state.get("reason"),
            "paused_at": state.get("paused_at"),
            "source": state.get("source"),
            "user_id": user_key,
        }

    def get_effective_ingress_runtime_state(self, user_id: object) -> dict[str, object]:
        global_state = self.get_ingress_runtime_state()
        user_state = self.get_user_ingress_runtime_state(user_id)
        global_paused = bool(global_state.get("paused"))
        user_paused = bool(user_state.get("paused"))
        paused = global_paused or user_paused

        scope = "none"
        if global_paused and user_paused:
            scope = "global_and_user"
        elif global_paused:
            scope = "global"
        elif user_paused:
            scope = "user"

        reason_parts: list[str] = []
        if global_paused and global_state.get("reason"):
            reason_parts.append(f"global:{global_state.get('reason')}")
        if user_paused and user_state.get("reason"):
            reason_parts.append(f"user:{user_state.get('reason')}")

        return {
            "paused": paused,
            "scope": scope,
            "reason": " | ".join(reason_parts) if reason_parts else None,
            "global": global_state,
            "user": user_state,
        }

    def get_effective_ingress_runtime_state_for_connector(self, connector: object) -> dict[str, object]:
        runtime_state = self.get_effective_ingress_runtime_state(getattr(connector, "user_id", None))
        persisted_state = self.get_connector_persisted_account_ingress_state(connector)
        return self._merge_effective_ingress_state(runtime_state, persisted_state)

    async def get_account_effective_ingress_runtime_state(
        self,
        db: AsyncSession,
        *,
        user_id: object,
    ) -> dict[str, object]:
        runtime_state = self.get_effective_ingress_runtime_state(user_id)
        persisted_state = await self.get_account_persisted_ingress_state(db, user_id=user_id)
        return self._merge_effective_ingress_state(runtime_state, persisted_state)

    def is_ingress_paused_for_user(self, user_id: object) -> bool:
        state = self.get_effective_ingress_runtime_state(user_id)
        return bool(state.get("paused", False))

    async def set_ingress_paused(
        self,
        *,
        paused: bool,
        reason: str | None = None,
        source: str | None = None,
    ) -> dict[str, object]:
        self._ensure_ingress_runtime_state()
        lock = getattr(self, "_ingress_runtime_lock")
        async with lock:
            state = self._ensure_ingress_runtime_state()
            state["paused"] = bool(paused)
            if paused:
                state["reason"] = (reason or "").strip() or None
                state["paused_at"] = datetime.now(UTC).isoformat()
                state["source"] = (source or "").strip() or "unknown"
            else:
                state["reason"] = None
                state["paused_at"] = None
                state["source"] = (source or "").strip() or None

            snapshot = {
                "paused": bool(state["paused"]),
                "reason": state.get("reason"),
                "paused_at": state.get("paused_at"),
                "source": state.get("source"),
            }

        if snapshot["paused"]:
            logger.warning(
                "Messenger ingress paused: reason=%s source=%s",
                snapshot.get("reason"),
                snapshot.get("source"),
            )
        else:
            logger.info("Messenger ingress resumed: source=%s", snapshot.get("source"))
        return snapshot

    async def set_user_ingress_paused(
        self,
        *,
        user_id: object,
        paused: bool,
        reason: str | None = None,
        source: str | None = None,
    ) -> dict[str, object]:
        user_key = self._normalize_runtime_user_key(user_id)
        if user_key is None:
            raise ValueError("user_id is required for user-scoped ingress control")

        self._ensure_ingress_runtime_state()
        states = self._ensure_user_ingress_runtime_states()
        lock = getattr(self, "_ingress_runtime_lock")
        async with lock:
            if paused:
                state = states.get(user_key)
                if not isinstance(state, dict):
                    state = dict(self._DEFAULT_USER_INGRESS_RUNTIME_STATE)
                state["paused"] = True
                state["reason"] = (reason or "").strip() or None
                state["paused_at"] = datetime.now(UTC).isoformat()
                state["source"] = (source or "").strip() or "unknown"
                states[user_key] = state
            else:
                states.pop(user_key, None)
                state = dict(self._DEFAULT_USER_INGRESS_RUNTIME_STATE)
                state["source"] = (source or "").strip() or None

            snapshot = {
                "paused": bool(state.get("paused", False)),
                "reason": state.get("reason"),
                "paused_at": state.get("paused_at"),
                "source": state.get("source"),
                "user_id": user_key,
            }

        if snapshot["paused"]:
            logger.warning(
                "Messenger ingress paused for user: user_id=%s reason=%s source=%s",
                user_key,
                snapshot.get("reason"),
                snapshot.get("source"),
            )
        else:
            logger.info("Messenger ingress resumed for user: user_id=%s source=%s", user_key, snapshot.get("source"))
        return snapshot

    async def set_account_ingress_paused(
        self,
        db: AsyncSession,
        *,
        user_id: object,
        paused: bool,
        reason: str | None = None,
        source: str | None = None,
    ) -> dict[str, object]:
        return await _set_account_ingress_paused_impl(
            self,
            db,
            user_id=user_id,
            paused=paused,
            reason=reason,
            source=source,
        )

    async def _maybe_enable_runtime_listener(
        self,
        *,
        adapter: object,
        normalized_credentials: dict[str, str],
        channel_uuid: uuid.UUID,
        connector: UserConnector,
        webhook_result: dict[str, object],
    ) -> None:
        await _maybe_enable_runtime_listener_impl(
            self,
            adapter=adapter,
            normalized_credentials=normalized_credentials,
            channel_uuid=channel_uuid,
            connector=connector,
            webhook_result=webhook_result,
        )

    async def _maybe_enable_polling(
        self,
        *,
        adapter: object,
        normalized_credentials: dict[str, str],
        channel_uuid: uuid.UUID,
        connector: UserConnector,
        webhook_result: dict[str, object],
    ) -> None:
        await _maybe_enable_polling_impl(
            self,
            adapter=adapter,
            normalized_credentials=normalized_credentials,
            channel_uuid=channel_uuid,
            connector=connector,
            webhook_result=webhook_result,
        )

    async def resume_runtime_channels(self, db: AsyncSession) -> int:
        return await _resume_runtime_channels_impl(self, db)

    async def stop_runtime_listeners(self) -> int:
        return await _stop_runtime_listeners_impl(self)

    async def stop_polling_channels(self) -> int:
        return await _stop_polling_channels_impl(self)

    async def resume_polling_channels(self, db: AsyncSession) -> int:
        return await _resume_polling_channels_impl(self, db)
