from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Callable
from uuid import UUID, uuid5

from sqlalchemy import select

from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.schemas.cognitive_architecture import (
    TriggerDefinition,
    is_trigger_exhausted,
    normalize_trigger_type,
    parse_trigger_definitions,
)
from kait_os_main.services.events.trigger_execution_service import (
    TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY,
    TriggerExecutionService,
)
from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock
from kait_os_main.tools.handlers.gmail.client import GmailAPIError
from kait_os_main.tools.handlers.gmail.service import GmailService, build_gmail_service

from .state import (
    CHANGE_KEY_RING_LIMIT,
    LOCK_TIMEOUT_MS,
    MAX_HISTORY_CHANGES,
    MAX_HISTORY_PAGES,
    MAX_RECOVERY_MESSAGES,
    MAX_RECOVERY_PAGES,
    PUBSUB_MESSAGE_RING_LIMIT,
    GmailStateValidationError,
    append_bounded_unique,
    default_gmail_state,
    extract_gmail_state,
    gmail_lock_key,
    merge_gmail_state,
    normalize_audience,
    normalize_email,
    normalize_history_id,
    normalize_label_ids,
    normalize_query,
    normalize_subscription_name,
    normalize_topic_name,
    normalize_uuid,
    sanitized_gmail_status,
    utc_now_iso,
)

GMAIL_CONNECTOR_ID = "gmail"
GMAIL_TRIGGER_TOPIC = "gmail.mailbox_change"
GMAIL_CHANGE_EXECUTION_UUID_NAMESPACE = UUID("4f4cdd50-7758-50a9-9ac8-b241e288dcbf")
GMAIL_CHANGE_SESSION_UUID_NAMESPACE = UUID("9ed13702-023f-5f07-ab8c-1e687e1ce500")
MAX_PUSH_DECODED_BYTES = 16 * 1024
MAX_PUSH_TOKEN_CHARS = 16 * 1024
WATCH_COMPENSATION_TIMEOUT_SECONDS = 10.0
_ALLOWED_PUSH_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
_ALLOWED_ENVELOPE_KEYS = {"message", "subscription", "deliveryAttempt"}
_ALLOWED_MESSAGE_KEYS = {"attributes", "data", "messageId", "orderingKey", "publishTime"}
_HISTORY_EVENT_FIELDS = (
    ("messagesAdded", "gmail.message_added"),
    ("messagesDeleted", "gmail.message_deleted"),
    ("labelsAdded", "gmail.labels_added"),
    ("labelsRemoved", "gmail.labels_removed"),
)


class GmailWatchServiceError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int = 400,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.detail = detail or {}

    def public_detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.detail}


def _coerce_uuid(value: Any, *, field: str) -> UUID:
    try:
        return UUID(str(value))
    except Exception as exc:
        raise GmailWatchServiceError(
            f"{field} must be a UUID",
            code="INVALID_UUID",
            status_code=422,
        ) from exc


def _bounded_provider_id(value: Any, *, field: str, maximum: int = 1024) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > maximum:
        raise GmailWatchServiceError(
            f"{field} is missing or exceeds its safety limit",
            code="INVALID_PROVIDER_PAYLOAD",
            status_code=502,
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise GmailWatchServiceError(
            f"{field} contains control characters",
            code="INVALID_PROVIDER_PAYLOAD",
            status_code=502,
        )
    return normalized


def _datetime_from_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _collect_raw_trigger_entries(pipeline: Any) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    visited: set[int] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            marker = id(node)
            if marker in visited:
                return
            visited.add(marker)
            if {"trigger_id", "type"}.issubset(node.keys()):
                entries.append(node)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    _walk(value)
        elif isinstance(node, list):
            marker = id(node)
            if marker in visited:
                return
            visited.add(marker)
            for item in node:
                _walk(item)

    _walk(pipeline)
    return entries


def _stable_change_key(change: dict[str, Any]) -> str:
    canonical = json.dumps(change, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    event_type = str(change.get("event_type") or "gmail.change")[:80]
    history_id = str(change.get("history_id") or "0")[:32]
    return f"{event_type}:{history_id}:{digest}"


def _gmail_change_execution_id(connector_instance_id: UUID, change_key: str) -> UUID:
    seed = (
        "kait:gmail-change-execution:v1:"
        f"connector_instance_id={connector_instance_id}:change_key={change_key}"
    )
    return uuid5(GMAIL_CHANGE_EXECUTION_UUID_NAMESPACE, seed)


def _gmail_change_session_id(connector_instance_id: UUID, change_key: str) -> UUID:
    seed = (
        "kait:gmail-change-session:v1:"
        f"connector_instance_id={connector_instance_id}:change_key={change_key}"
    )
    return uuid5(GMAIL_CHANGE_SESSION_UUID_NAMESPACE, seed)


def _normalize_history_changes(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise GmailWatchServiceError(
            "Gmail history response was not an object",
            code="INVALID_HISTORY_RESPONSE",
            status_code=502,
        )
    raw_history = payload.get("history")
    if raw_history in (None, []):
        return []
    if not isinstance(raw_history, list):
        raise GmailWatchServiceError(
            "Gmail history response contained an invalid history array",
            code="INVALID_HISTORY_RESPONSE",
            status_code=502,
        )

    changes: list[dict[str, Any]] = []
    for history_entry in raw_history:
        if not isinstance(history_entry, dict):
            continue
        try:
            history_id = normalize_history_id(history_entry.get("id"), required=True)
        except GmailStateValidationError as exc:
            raise GmailWatchServiceError(
                "Gmail history entry contained an invalid history id",
                code="INVALID_HISTORY_RESPONSE",
                status_code=502,
            ) from exc
        for provider_field, event_type in _HISTORY_EVENT_FIELDS:
            raw_items = history_entry.get(provider_field)
            if raw_items in (None, []):
                continue
            if not isinstance(raw_items, list):
                raise GmailWatchServiceError(
                    f"Gmail history field {provider_field} was not an array",
                    code="INVALID_HISTORY_RESPONSE",
                    status_code=502,
                )
            for raw_item in raw_items:
                if not isinstance(raw_item, dict):
                    continue
                message = raw_item.get("message")
                if not isinstance(message, dict):
                    continue
                message_id = _bounded_provider_id(message.get("id"), field="message.id")
                thread_id = str(message.get("threadId") or "").strip()[:1024]
                raw_labels = raw_item.get("labelIds")
                if raw_labels is None:
                    raw_labels = message.get("labelIds")
                try:
                    label_ids = normalize_label_ids(
                        list(raw_labels)[:20] if isinstance(raw_labels, list) else raw_labels,
                        field="history.label_ids",
                    )
                except GmailStateValidationError as exc:
                    raise GmailWatchServiceError(
                        "Gmail history entry contained invalid label ids",
                        code="INVALID_HISTORY_RESPONSE",
                        status_code=502,
                    ) from exc
                change = {
                    "event_type": event_type,
                    "history_id": history_id,
                    "message_id": message_id,
                    "thread_id": thread_id,
                    "label_ids": label_ids,
                }
                change["change_key"] = _stable_change_key(change)
                changes.append(change)
    return changes


def _validate_pubsub_envelope(
    envelope: Any,
    *,
    mailbox_email: str,
    expected_subscription_name: str,
) -> dict[str, str]:
    if not isinstance(envelope, dict) or set(envelope) - _ALLOWED_ENVELOPE_KEYS:
        raise GmailWatchServiceError(
            "Pub/Sub push body must be a documented wrapped-push object",
            code="INVALID_PUSH_ENVELOPE",
            status_code=400,
        )
    if envelope.get("subscription") != expected_subscription_name:
        raise GmailWatchServiceError(
            "Pub/Sub subscription does not match the configured Gmail watch subscription",
            code="SUBSCRIPTION_MISMATCH",
            status_code=403,
        )
    message = envelope.get("message")
    if not isinstance(message, dict) or set(message) - _ALLOWED_MESSAGE_KEYS:
        raise GmailWatchServiceError(
            "Pub/Sub push message is malformed",
            code="INVALID_PUSH_ENVELOPE",
            status_code=400,
        )
    message_id = str(message.get("messageId") or "").strip()
    if not message_id or len(message_id) > 512:
        raise GmailWatchServiceError(
            "Pub/Sub messageId is required",
            code="INVALID_PUSH_ENVELOPE",
            status_code=400,
        )
    encoded = message.get("data")
    if not isinstance(encoded, str) or not encoded or len(encoded) > (MAX_PUSH_DECODED_BYTES * 2):
        raise GmailWatchServiceError(
            "Pub/Sub message data is missing or too large",
            code="INVALID_PUSH_ENVELOPE",
            status_code=400,
        )
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise GmailWatchServiceError(
            "Pub/Sub message data is not valid base64",
            code="INVALID_PUSH_ENVELOPE",
            status_code=400,
        ) from exc
    if len(decoded) > MAX_PUSH_DECODED_BYTES:
        raise GmailWatchServiceError(
            "Decoded Pub/Sub message data exceeds 16 KiB",
            code="PUSH_DATA_TOO_LARGE",
            status_code=413,
        )
    try:
        payload = json.loads(decoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GmailWatchServiceError(
            "Decoded Pub/Sub message data is not a JSON object",
            code="INVALID_PUSH_DATA",
            status_code=400,
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {"emailAddress", "historyId"}:
        raise GmailWatchServiceError(
            "Decoded Gmail notification must contain only emailAddress and historyId",
            code="INVALID_PUSH_DATA",
            status_code=400,
        )
    try:
        notification_email = normalize_email(payload.get("emailAddress"), field="emailAddress")
        notification_history_id = normalize_history_id(payload.get("historyId"), required=True)
    except GmailStateValidationError as exc:
        raise GmailWatchServiceError(
            "Decoded Gmail notification fields are invalid",
            code="INVALID_PUSH_DATA",
            status_code=400,
        ) from exc
    if notification_email != mailbox_email:
        raise GmailWatchServiceError(
            "Gmail notification mailbox does not match the configured connector mailbox",
            code="MAILBOX_MISMATCH",
            status_code=403,
        )
    return {
        "message_id": message_id,
        "history_id": notification_history_id,
    }


async def _default_oidc_verifier(token: str, audience: str) -> dict[str, Any]:
    def _verify() -> dict[str, Any]:
        from google.auth.transport.requests import Request as GoogleAuthRequest
        from google.oauth2 import id_token

        claims = id_token.verify_oauth2_token(token, GoogleAuthRequest(), audience=audience)
        return dict(claims) if isinstance(claims, dict) else {}

    return await asyncio.to_thread(_verify)


class GmailWatchService:
    def __init__(
        self,
        *,
        session_factory: Callable[..., Any] | None = None,
        lock_factory: Callable[..., Any] = acquire_distributed_lock,
        gmail_service_builder: Callable[..., Any] = build_gmail_service,
        trigger_execution_factory: Callable[[], TriggerExecutionService] = TriggerExecutionService,
        oidc_verifier: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._lock_factory = lock_factory
        self._gmail_service_builder = gmail_service_builder
        self._trigger_execution_factory = trigger_execution_factory
        self._oidc_verifier = oidc_verifier or _default_oidc_verifier

    def _resolve_session_factory(self) -> Callable[..., Any]:
        if self._session_factory is not None:
            return self._session_factory
        from kait_os_main.db_models.database import AsyncSessionLocal

        return AsyncSessionLocal

    @asynccontextmanager
    async def _session(self, *, purpose: str = "background") -> AsyncIterator[Any]:
        factory = self._resolve_session_factory()
        try:
            session = factory(purpose=purpose)
        except TypeError:
            session = factory()
        async with session as db:
            yield db

    @asynccontextmanager
    async def _connector_lock(self, connector_instance_id: UUID) -> AsyncIterator[None]:
        from kait_os_main.db_models.database import engine

        async with self._lock_factory(
            key=gmail_lock_key(connector_instance_id),
            engine=engine,
            timeout_ms=LOCK_TIMEOUT_MS,
        ):
            yield

    async def _load_connector(
        self,
        db: Any,
        *,
        connector_instance_id: UUID,
        user_id: UUID | None = None,
        require_connected: bool = True,
    ) -> UserConnector:
        query = select(UserConnector).where(
            UserConnector.connector_instance_id == connector_instance_id,
            UserConnector.connector_id == GMAIL_CONNECTOR_ID,
        )
        if user_id is not None:
            query = query.where(UserConnector.user_id == user_id)
        result = await db.execute(query)
        connector = result.scalar_one_or_none()
        if connector is None:
            raise GmailWatchServiceError(
                "Gmail connector instance was not found",
                code="CONNECTOR_NOT_FOUND",
                status_code=404,
            )
        if require_connected and str(connector.status or "").strip().lower() != "connected":
            raise GmailWatchServiceError(
                "Gmail connector is not connected",
                code="CONNECTOR_NOT_CONNECTED",
                status_code=409,
            )
        return connector

    async def _build_provider_service(self, connector_instance_id: UUID) -> tuple[GmailService, UUID]:
        async with self._session(purpose="background") as db:
            connector = await self._load_connector(db, connector_instance_id=connector_instance_id)
            service = await self._gmail_service_builder(
                {"db": db, "user_id": connector.user_id, "owner_user_id": connector.user_id}
            )
            return service, UUID(str(connector.user_id))

    async def _resolve_exact_trigger(
        self,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        trigger_id: str,
    ) -> TriggerDefinition:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        async with self._session(purpose="trigger_admission") as db:
            ai_instance = await crud_cognitive_architecture.get_ai_instance(
                db,
                ai_instance_id,
                user_id=user_id,
            )
            if ai_instance is None:
                raise GmailWatchServiceError(
                    "Configured Gmail trigger AI was not found for the connector owner",
                    code="TRIGGER_AI_NOT_FOUND",
                    status_code=409,
                )
            pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
            raw_matches = [
                entry
                for entry in _collect_raw_trigger_entries(pipeline)
                if str(entry.get("trigger_id") or "").strip() == trigger_id
                and normalize_trigger_type(entry.get("type")) == "event_bus"
            ]
            if len(raw_matches) != 1:
                code = "TRIGGER_BINDING_DUPLICATE" if len(raw_matches) > 1 else "TRIGGER_BINDING_NOT_FOUND"
                raise GmailWatchServiceError(
                    "Gmail requires exactly one raw event_bus trigger binding",
                    code=code,
                    status_code=409,
                    detail={"matching_trigger_count": len(raw_matches)},
                )
            parsed_matches = [
                trigger
                for trigger in parse_trigger_definitions(pipeline)
                if trigger.trigger_id == trigger_id and normalize_trigger_type(trigger.type) == "event_bus"
            ]
            if len(parsed_matches) != 1:
                raise GmailWatchServiceError(
                    "Configured Gmail trigger is malformed",
                    code="TRIGGER_BINDING_INVALID",
                    status_code=409,
                )
            trigger = parsed_matches[0]
            if not bool(trigger.enabled):
                raise GmailWatchServiceError(
                    "Configured Gmail trigger is disabled",
                    code="TRIGGER_DISABLED",
                    status_code=409,
                )
            if is_trigger_exhausted(trigger):
                raise GmailWatchServiceError(
                    "Configured Gmail trigger is exhausted",
                    code="TRIGGER_EXHAUSTED",
                    status_code=409,
                )
            if str(trigger.config.get("topic") or "").strip() != GMAIL_TRIGGER_TOPIC:
                raise GmailWatchServiceError(
                    "Configured Gmail trigger topic is not gmail.mailbox_change",
                    code="TRIGGER_TOPIC_MISMATCH",
                    status_code=409,
                )
            return trigger

    async def _persist_state(
        self,
        *,
        connector_instance_id: UUID,
        mutate: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        async with self._session(purpose="background") as db:
            connector = await self._load_connector(db, connector_instance_id=connector_instance_id)
            gmail_state = extract_gmail_state(connector.config)
            mutate(gmail_state)
            connector.config = merge_gmail_state(connector.config, gmail_state)
            await db.commit()
            await db.refresh(connector)
            return extract_gmail_state(connector.config)

    async def _verify_oidc(
        self,
        *,
        token: str,
        audience: str,
        service_account_email: str,
    ) -> dict[str, Any]:
        normalized_token = str(token or "").strip()
        if not normalized_token or len(normalized_token) > MAX_PUSH_TOKEN_CHARS or any(
            character.isspace() for character in normalized_token
        ):
            raise GmailWatchServiceError(
                "Pub/Sub OIDC bearer token is missing or malformed",
                code="INVALID_OIDC_TOKEN",
                status_code=401,
            )
        try:
            claims = self._oidc_verifier(normalized_token, audience)
            if inspect.isawaitable(claims):
                claims = await claims
        except Exception as exc:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC token verification failed",
                code="OIDC_VERIFICATION_FAILED",
                status_code=401,
            ) from exc
        if not isinstance(claims, dict):
            raise GmailWatchServiceError(
                "Pub/Sub OIDC token claims are invalid",
                code="OIDC_VERIFICATION_FAILED",
                status_code=401,
            )
        if claims.get("iss") not in _ALLOWED_PUSH_ISSUERS:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC issuer is not allowed",
                code="OIDC_ISSUER_MISMATCH",
                status_code=401,
            )
        if claims.get("aud") != audience:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC audience does not match the configured audience",
                code="OIDC_AUDIENCE_MISMATCH",
                status_code=401,
            )
        if claims.get("email_verified") is not True:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC service-account email is not verified",
                code="OIDC_EMAIL_UNVERIFIED",
                status_code=401,
            )
        try:
            claim_email = normalize_email(claims.get("email"), field="oidc.email")
        except GmailStateValidationError as exc:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC service-account email claim is invalid",
                code="OIDC_EMAIL_MISMATCH",
                status_code=401,
            ) from exc
        if claim_email != service_account_email:
            raise GmailWatchServiceError(
                "Pub/Sub OIDC service-account email does not match",
                code="OIDC_EMAIL_MISMATCH",
                status_code=401,
            )
        return claims

    async def _admit_change(
        self,
        *,
        connector_instance_id: UUID,
        owner_user_id: UUID,
        gmail_state: dict[str, Any],
        change: dict[str, Any],
        pubsub_message_id: str | None,
    ) -> None:
        binding = gmail_state["trigger_binding"]
        ai_instance_id = _coerce_uuid(binding.get("ai_instance_id"), field="trigger_binding.ai_instance_id")
        trigger_id = str(binding.get("trigger_id") or "").strip()
        if not trigger_id:
            raise GmailWatchServiceError(
                "Gmail trigger binding is incomplete",
                code="TRIGGER_BINDING_INCOMPLETE",
                status_code=409,
            )
        trigger = await self._resolve_exact_trigger(
            user_id=owner_user_id,
            ai_instance_id=ai_instance_id,
            trigger_id=trigger_id,
        )
        change_key = str(change.get("change_key") or "").strip()
        if not change_key:
            raise GmailWatchServiceError(
                "Gmail change identity is missing",
                code="CHANGE_IDENTITY_MISSING",
                status_code=502,
            )
        execution_id = _gmail_change_execution_id(connector_instance_id, change_key)
        session_id = _gmail_change_session_id(connector_instance_id, change_key)
        payload: dict[str, object] = {
            "user_input": f"Gmail mailbox change: {change['event_type']}",
            TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY: str(execution_id),
            "session_id": str(session_id),
            "event_type": change["event_type"],
            "connector_id": GMAIL_CONNECTOR_ID,
            "definition_id": GMAIL_CONNECTOR_ID,
            "connector_instance_id": str(connector_instance_id),
            "mailbox_email": gmail_state["mailbox_email"],
            "history_id": change.get("history_id"),
            "change_key": change.get("change_key"),
            "message_id": change.get("message_id"),
            "thread_id": change.get("thread_id"),
            "label_ids": list(change.get("label_ids") or [])[:20],
        }
        if pubsub_message_id:
            payload["pubsub_message_id"] = pubsub_message_id
        for key in ("recovery_message_count", "recovery_truncated", "recovery_page_cap_reached"):
            if key in change:
                payload[key] = change[key]

        outcome = await self._trigger_execution_factory().dispatch_trigger(
            ai_instance_id,
            trigger,
            payload,
        )
        if not isinstance(outcome, dict) or str(outcome.get("status") or "").strip().lower() != "queued":
            detail = {
                "trigger_status": str(outcome.get("status") or "invalid") if isinstance(outcome, dict) else "invalid",
                "trigger_reason": str(outcome.get("reason") or "") if isinstance(outcome, dict) else "",
            }
            raise GmailWatchServiceError(
                "Gmail mailbox change was not queued by trigger admission",
                code="TRIGGER_ADMISSION_NOT_QUEUED",
                status_code=503,
                detail=detail,
            )

    async def _record_change_key(self, *, connector_instance_id: UUID, change_key: str) -> dict[str, Any]:
        return await self._persist_state(
            connector_instance_id=connector_instance_id,
            mutate=lambda state: state["dedup"].update(
                {
                    "change_keys": append_bounded_unique(
                        state["dedup"]["change_keys"],
                        change_key,
                        maximum=CHANGE_KEY_RING_LIMIT,
                    )
                }
            ),
        )

    async def _list_recovery_messages(
        self,
        service: GmailService,
        *,
        query: str,
        label_ids: list[str],
    ) -> dict[str, Any]:
        page_token: str | None = None
        pages = 0
        count = 0
        while pages < MAX_RECOVERY_PAGES and count < MAX_RECOVERY_MESSAGES:
            params: dict[str, Any] = {
                "maxResults": min(100, MAX_RECOVERY_MESSAGES - count),
                "includeSpamTrash": False,
            }
            if query:
                params["q"] = query
            if label_ids:
                params["labelIds"] = label_ids
            if page_token:
                params["pageToken"] = page_token
            payload = await service.client.request(
                "GET",
                "/users/me/messages",
                params=params,
                retry_safe=True,
                max_attempts=3,
            )
            if not isinstance(payload, dict):
                raise GmailWatchServiceError(
                    "Gmail recovery messages.list response was not an object",
                    code="INVALID_RECOVERY_RESPONSE",
                    status_code=502,
                )
            raw_messages = payload.get("messages")
            if isinstance(raw_messages, list):
                count += min(len([item for item in raw_messages if isinstance(item, dict)]), MAX_RECOVERY_MESSAGES - count)
            pages += 1
            page_token = str(payload.get("nextPageToken") or "").strip() or None
            if not page_token:
                break
        return {
            "message_count": count,
            "pages": pages,
            "truncated": bool(page_token) or count >= MAX_RECOVERY_MESSAGES,
            "page_cap_reached": bool(page_token) and pages >= MAX_RECOVERY_PAGES,
        }

    async def _recover_history(
        self,
        *,
        connector_instance_id: UUID,
        owner_user_id: UUID,
        gmail_state: dict[str, Any],
        service: GmailService,
        pubsub_message_id: str | None,
    ) -> dict[str, Any]:
        recovery = await self._list_recovery_messages(
            service,
            query=gmail_state["recovery"]["query"],
            label_ids=gmail_state["recovery"]["label_ids"],
        )
        old_cursor = gmail_state["cursor"]["history_id"] or "missing"
        reset_change = {
            "event_type": "gmail.history_reset_required",
            "history_id": old_cursor,
            "message_id": "",
            "thread_id": "",
            "label_ids": [],
            "recovery_message_count": recovery["message_count"],
            "recovery_truncated": recovery["truncated"],
            "recovery_page_cap_reached": recovery["page_cap_reached"],
        }
        reset_change["change_key"] = _stable_change_key(reset_change)
        if reset_change["change_key"] not in gmail_state["dedup"]["change_keys"]:
            await self._admit_change(
                connector_instance_id=connector_instance_id,
                owner_user_id=owner_user_id,
                gmail_state=gmail_state,
                change=reset_change,
                pubsub_message_id=pubsub_message_id,
            )
            gmail_state = await self._record_change_key(
                connector_instance_id=connector_instance_id,
                change_key=reset_change["change_key"],
            )

        watch = gmail_state["watch"]
        renewed = await service.watch(
            topic_name=watch["topic_name"],
            label_ids=watch["label_ids"],
            label_filter_behavior=watch["label_filter_behavior"],
        )
        new_history_id = normalize_history_id(renewed.get("history_id"), required=True)
        expiration_ms = max(0, int(renewed.get("expiration_ms") or 0))
        synced_at = utc_now_iso()

        def _commit_recovery(state: dict[str, Any]) -> None:
            state["watch"]["expiration_ms"] = expiration_ms
            state["watch"]["last_renewed_at"] = synced_at
            state["cursor"] = {"history_id": new_history_id, "last_synced_at": synced_at}
            state["recovery"]["required"] = False
            state["status"] = {"state": "enabled", "code": "", "message": ""}
            if pubsub_message_id:
                state["dedup"]["pubsub_message_ids"] = append_bounded_unique(
                    state["dedup"]["pubsub_message_ids"],
                    pubsub_message_id,
                    maximum=PUBSUB_MESSAGE_RING_LIMIT,
                )

        committed = await self._persist_state(
            connector_instance_id=connector_instance_id,
            mutate=_commit_recovery,
        )
        return {
            "status": "recovered",
            "history_id": new_history_id,
            "recovery": recovery,
            "watch": sanitized_gmail_status(committed, connector_instance_id=connector_instance_id)["watch"],
        }

    async def _drain_history_locked(
        self,
        *,
        connector_instance_id: UUID,
        owner_user_id: UUID,
        gmail_state: dict[str, Any],
        service: GmailService,
        pubsub_message_id: str | None = None,
        notification_history_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            start_history_id = normalize_history_id(gmail_state["cursor"].get("history_id"), required=True)
        except GmailStateValidationError as exc:
            raise GmailWatchServiceError(
                "Gmail watch has no valid persisted history cursor",
                code="WATCH_NOT_READY",
                status_code=409,
            ) from exc
        if notification_history_id and int(notification_history_id) <= int(start_history_id):
            def _record_old_notification(state: dict[str, Any]) -> None:
                if pubsub_message_id:
                    state["dedup"]["pubsub_message_ids"] = append_bounded_unique(
                        state["dedup"]["pubsub_message_ids"],
                        pubsub_message_id,
                        maximum=PUBSUB_MESSAGE_RING_LIMIT,
                    )

            if pubsub_message_id:
                await self._persist_state(
                    connector_instance_id=connector_instance_id,
                    mutate=_record_old_notification,
                )
            return {
                "status": "duplicate_or_stale_notification",
                "history_id": start_history_id,
                "changes_queued": 0,
                "changes_deduplicated": 0,
            }

        page_token: str | None = None
        pages = 0
        changes_seen = 0
        queued = 0
        deduplicated = 0
        final_history_id = start_history_id
        local_seen: set[str] = set()

        while pages < MAX_HISTORY_PAGES:
            try:
                payload = await service.list_history(
                    start_history_id=start_history_id,
                    page_token=page_token,
                    max_results=500,
                )
            except GmailAPIError as exc:
                if exc.status_code == 404:
                    def _mark_recovery(state: dict[str, Any]) -> None:
                        state["recovery"]["required"] = True
                        state["status"] = {
                            "state": "recovery_required",
                            "code": "HISTORY_CURSOR_NOT_FOUND",
                            "message": "Gmail history cursor expired; bounded recovery is required.",
                        }

                    gmail_state = await self._persist_state(
                        connector_instance_id=connector_instance_id,
                        mutate=_mark_recovery,
                    )
                    return await self._recover_history(
                        connector_instance_id=connector_instance_id,
                        owner_user_id=owner_user_id,
                        gmail_state=gmail_state,
                        service=service,
                        pubsub_message_id=pubsub_message_id,
                    )
                raise

            pages += 1
            changes = _normalize_history_changes(payload)
            changes_seen += len(changes)
            if changes_seen > MAX_HISTORY_CHANGES:
                raise GmailWatchServiceError(
                    "Gmail history drain exceeded the 1,000-change safety cap",
                    code="HISTORY_CHANGE_CAP_EXCEEDED",
                    status_code=409,
                )
            for change in changes:
                change_key = change["change_key"]
                if change_key in local_seen or change_key in gmail_state["dedup"]["change_keys"]:
                    deduplicated += 1
                    continue
                local_seen.add(change_key)
                await self._admit_change(
                    connector_instance_id=connector_instance_id,
                    owner_user_id=owner_user_id,
                    gmail_state=gmail_state,
                    change=change,
                    pubsub_message_id=pubsub_message_id,
                )
                gmail_state = await self._record_change_key(
                    connector_instance_id=connector_instance_id,
                    change_key=change_key,
                )
                queued += 1

            response_history_id = payload.get("historyId") if isinstance(payload, dict) else None
            if response_history_id not in (None, ""):
                try:
                    response_cursor = normalize_history_id(response_history_id, required=True)
                except GmailStateValidationError as exc:
                    raise GmailWatchServiceError(
                        "Gmail history response contained an invalid final history id",
                        code="INVALID_HISTORY_RESPONSE",
                        status_code=502,
                    ) from exc
                if int(response_cursor) < int(final_history_id):
                    raise GmailWatchServiceError(
                        "Gmail history response attempted to move the durable cursor backwards",
                        code="HISTORY_CURSOR_REGRESSION",
                        status_code=502,
                    )
                final_history_id = response_cursor
            page_token = str(payload.get("nextPageToken") or "").strip() or None
            if not page_token:
                break

        if page_token:
            raise GmailWatchServiceError(
                "Gmail history drain exceeded the 20-page safety cap",
                code="HISTORY_PAGE_CAP_EXCEEDED",
                status_code=409,
            )

        synced_at = utc_now_iso()

        def _commit_cursor(state: dict[str, Any]) -> None:
            state["cursor"] = {"history_id": final_history_id, "last_synced_at": synced_at}
            state["recovery"]["required"] = False
            state["status"] = {"state": "enabled", "code": "", "message": ""}
            if pubsub_message_id:
                state["dedup"]["pubsub_message_ids"] = append_bounded_unique(
                    state["dedup"]["pubsub_message_ids"],
                    pubsub_message_id,
                    maximum=PUBSUB_MESSAGE_RING_LIMIT,
                )

        await self._persist_state(
            connector_instance_id=connector_instance_id,
            mutate=_commit_cursor,
        )
        return {
            "status": "synced",
            "start_history_id": start_history_id,
            "history_id": final_history_id,
            "pages": pages,
            "changes_seen": changes_seen,
            "changes_queued": queued,
            "changes_deduplicated": deduplicated,
        }

    async def enable_watch(
        self,
        *,
        user_id: UUID | str,
        connector_instance_id: UUID | str,
        topic_name: Any,
        subscription_name: Any,
        audience: Any,
        service_account_email: Any,
        ai_instance_id: Any,
        trigger_id: Any,
        recovery_query: Any = "",
        recovery_label_ids: Any = None,
        watch_label_ids: Any = None,
        label_filter_behavior: Any = "include",
    ) -> dict[str, Any]:
        owner_id = _coerce_uuid(user_id, field="user_id")
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        try:
            normalized_topic = normalize_topic_name(topic_name)
            normalized_subscription = normalize_subscription_name(subscription_name)
            if normalized_topic.split("/", 3)[1] != normalized_subscription.split("/", 3)[1]:
                raise GmailStateValidationError(
                    "topic_name and subscription_name must belong to the same Pub/Sub project"
                )
            normalized_audience = normalize_audience(audience)
            normalized_service_email = normalize_email(
                service_account_email,
                field="service_account_email",
            )
            normalized_ai_id = normalize_uuid(ai_instance_id, field="ai_instance_id")
            normalized_trigger_id = str(trigger_id or "").strip()
            if not normalized_trigger_id or len(normalized_trigger_id) > 255:
                raise GmailStateValidationError("trigger_id is required and must be at most 255 characters")
            normalized_recovery_query = normalize_query(recovery_query)
            normalized_recovery_labels = normalize_label_ids(
                recovery_label_ids,
                field="recovery_label_ids",
            )
            normalized_watch_labels = normalize_label_ids(watch_label_ids, field="watch_label_ids")
            behavior = str(label_filter_behavior or "include").strip().lower()
            if behavior not in {"include", "exclude"}:
                raise GmailStateValidationError("label_filter_behavior must be include or exclude")
        except GmailStateValidationError as exc:
            raise GmailWatchServiceError(str(exc), code="INVALID_WATCH_CONFIG", status_code=422) from exc

        async with self._connector_lock(instance_id):
            async with self._session(purpose="background") as db:
                connector = await self._load_connector(
                    db,
                    connector_instance_id=instance_id,
                    user_id=owner_id,
                )
                connector_owner = UUID(str(connector.user_id))
            if connector_owner != owner_id:
                raise GmailWatchServiceError(
                    "Gmail connector ownership mismatch",
                    code="CONNECTOR_OWNERSHIP_MISMATCH",
                    status_code=403,
                )
            await self._resolve_exact_trigger(
                user_id=owner_id,
                ai_instance_id=UUID(normalized_ai_id),
                trigger_id=normalized_trigger_id,
            )
            service, _ = await self._build_provider_service(instance_id)
            profile = await service.get_profile()
            mailbox_email = normalize_email(profile.get("email_address"), field="profile.email_address")
            watch_result = await service.watch(
                topic_name=normalized_topic,
                label_ids=normalized_watch_labels,
                label_filter_behavior=behavior,
            )
            history_id = normalize_history_id(watch_result.get("history_id"), required=True)
            expiration_ms = max(0, int(watch_result.get("expiration_ms") or 0))
            renewed_at = utc_now_iso()

            def _enable(state: dict[str, Any]) -> None:
                state.clear()
                state.update(default_gmail_state())
                state["mailbox_email"] = mailbox_email
                state["profile_id"] = mailbox_email
                state["watch"].update(
                    {
                        "enabled": True,
                        "topic_name": normalized_topic,
                        "subscription_name": normalized_subscription,
                        "audience": normalized_audience,
                        "service_account_email": normalized_service_email,
                        "label_ids": normalized_watch_labels,
                        "label_filter_behavior": behavior,
                        "expiration_ms": expiration_ms,
                        "last_renewed_at": renewed_at,
                    }
                )
                state["cursor"] = {"history_id": history_id, "last_synced_at": renewed_at}
                state["trigger_binding"] = {
                    "ai_instance_id": normalized_ai_id,
                    "trigger_id": normalized_trigger_id,
                    "topic": GMAIL_TRIGGER_TOPIC,
                }
                state["recovery"] = {
                    "query": normalized_recovery_query,
                    "label_ids": normalized_recovery_labels,
                    "required": False,
                }
                state["status"] = {"state": "enabled", "code": "", "message": ""}

            try:
                committed = await self._persist_state(
                    connector_instance_id=instance_id,
                    mutate=_enable,
                )
            except Exception as exc:
                provider_stop = "failed"
                try:
                    await asyncio.wait_for(
                        service.stop(),
                        timeout=WATCH_COMPENSATION_TIMEOUT_SECONDS,
                    )
                    provider_stop = "succeeded"
                except asyncio.CancelledError:
                    raise
                except Exception:
                    provider_stop = "failed"
                raise GmailWatchServiceError(
                    "Gmail watch state could not be persisted after provider watch creation",
                    code="WATCH_STATE_PERSIST_FAILED",
                    status_code=500,
                    detail={"provider_stop": provider_stop},
                ) from exc
            return sanitized_gmail_status(committed, connector_instance_id=instance_id)

    async def get_watch_status(
        self,
        *,
        user_id: UUID | str,
        connector_instance_id: UUID | str,
    ) -> dict[str, Any]:
        owner_id = _coerce_uuid(user_id, field="user_id")
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        async with self._session(purpose="request") as db:
            connector = await self._load_connector(
                db,
                connector_instance_id=instance_id,
                user_id=owner_id,
                require_connected=False,
            )
            return sanitized_gmail_status(
                extract_gmail_state(connector.config),
                connector_instance_id=instance_id,
            )

    async def disable_watch(
        self,
        *,
        user_id: UUID | str,
        connector_instance_id: UUID | str,
        local_cleanup_confirmed: bool = False,
    ) -> dict[str, Any]:
        owner_id = _coerce_uuid(user_id, field="user_id")
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        async with self._connector_lock(instance_id):
            async with self._session(purpose="background") as db:
                connector = await self._load_connector(
                    db,
                    connector_instance_id=instance_id,
                    user_id=owner_id,
                    require_connected=False,
                )
                gmail_state = extract_gmail_state(connector.config)
            provider_stopped = False
            provider_error: Exception | None = None
            if gmail_state["watch"]["enabled"]:
                try:
                    service, _ = await self._build_provider_service(instance_id)
                    await service.stop()
                    provider_stopped = True
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    provider_error = exc
            else:
                provider_stopped = True

            if not provider_stopped and not local_cleanup_confirmed:
                raise GmailWatchServiceError(
                    "Gmail watch stop did not succeed; local authority was preserved for retry",
                    code="REMOTE_STOP_FAILED",
                    status_code=409,
                    detail={"local_cleanup_required": True},
                ) from provider_error

            def _disable(state: dict[str, Any]) -> None:
                mailbox_email = state.get("mailbox_email", "")
                profile_id = state.get("profile_id", "")
                recovery = dict(state.get("recovery") or {})
                state.clear()
                state.update(default_gmail_state())
                state["mailbox_email"] = mailbox_email
                state["profile_id"] = profile_id
                state["recovery"].update(
                    {
                        "query": recovery.get("query", ""),
                        "label_ids": list(recovery.get("label_ids") or [])[:20],
                        "required": False,
                    }
                )
                state["status"] = {"state": "disabled", "code": "", "message": ""}

            committed = await self._persist_state(
                connector_instance_id=instance_id,
                mutate=_disable,
            )
            result = sanitized_gmail_status(committed, connector_instance_id=instance_id)
            result["provider_stop"] = "succeeded" if provider_stopped else "local_cleanup_confirmed"
            return result

    async def sync_history(
        self,
        *,
        user_id: UUID | str,
        connector_instance_id: UUID | str,
    ) -> dict[str, Any]:
        owner_id = _coerce_uuid(user_id, field="user_id")
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        async with self._connector_lock(instance_id):
            async with self._session(purpose="background") as db:
                connector = await self._load_connector(
                    db,
                    connector_instance_id=instance_id,
                    user_id=owner_id,
                )
                gmail_state = extract_gmail_state(connector.config)
                connector_owner = UUID(str(connector.user_id))
            if not gmail_state["watch"]["enabled"]:
                raise GmailWatchServiceError(
                    "Gmail watch is not enabled",
                    code="WATCH_NOT_ENABLED",
                    status_code=409,
                )
            service, _ = await self._build_provider_service(instance_id)
            return await self._drain_history_locked(
                connector_instance_id=instance_id,
                owner_user_id=connector_owner,
                gmail_state=gmail_state,
                service=service,
            )

    async def process_push(
        self,
        *,
        connector_instance_id: UUID | str,
        bearer_token: str,
        envelope: Any,
    ) -> dict[str, Any]:
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        async with self._connector_lock(instance_id):
            async with self._session(purpose="background") as db:
                connector = await self._load_connector(db, connector_instance_id=instance_id)
                gmail_state = extract_gmail_state(connector.config)
                owner_id = UUID(str(connector.user_id))
            watch = gmail_state["watch"]
            binding = gmail_state["trigger_binding"]
            required_values = (
                gmail_state["mailbox_email"],
                watch["topic_name"],
                watch["subscription_name"],
                watch["audience"],
                watch["service_account_email"],
                gmail_state["cursor"]["history_id"],
                binding["ai_instance_id"],
                binding["trigger_id"],
            )
            if not watch["enabled"] or not all(required_values):
                raise GmailWatchServiceError(
                    "Gmail watch is not fully configured",
                    code="WATCH_NOT_READY",
                    status_code=409,
                )
            await self._verify_oidc(
                token=bearer_token,
                audience=watch["audience"],
                service_account_email=watch["service_account_email"],
            )
            notification = _validate_pubsub_envelope(
                envelope,
                mailbox_email=gmail_state["mailbox_email"],
                expected_subscription_name=watch["subscription_name"],
            )
            if notification["message_id"] in gmail_state["dedup"]["pubsub_message_ids"]:
                return {
                    "status": "duplicate",
                    "connector_instance_id": str(instance_id),
                    "pubsub_message_id": notification["message_id"],
                }
            service, _ = await self._build_provider_service(instance_id)
            result = await self._drain_history_locked(
                connector_instance_id=instance_id,
                owner_user_id=owner_id,
                gmail_state=gmail_state,
                service=service,
                pubsub_message_id=notification["message_id"],
                notification_history_id=notification["history_id"],
            )
            return {
                "connector_instance_id": str(instance_id),
                "pubsub_message_id": notification["message_id"],
                **result,
            }

    async def renew_watch(self, *, connector_instance_id: UUID | str) -> dict[str, Any]:
        instance_id = _coerce_uuid(connector_instance_id, field="connector_instance_id")
        async with self._connector_lock(instance_id):
            async with self._session(purpose="background") as db:
                connector = await self._load_connector(db, connector_instance_id=instance_id)
                gmail_state = extract_gmail_state(connector.config)
                owner_id = UUID(str(connector.user_id))
            if not gmail_state["watch"]["enabled"]:
                return {"status": "skipped_disabled", "connector_instance_id": str(instance_id)}
            service, _ = await self._build_provider_service(instance_id)
            drain_result = await self._drain_history_locked(
                connector_instance_id=instance_id,
                owner_user_id=owner_id,
                gmail_state=gmail_state,
                service=service,
            )
            if str(drain_result.get("status") or "").strip().lower() == "recovered":
                return {
                    "connector_instance_id": str(instance_id),
                    **drain_result,
                }
            async with self._session(purpose="background") as db:
                reloaded = await self._load_connector(db, connector_instance_id=instance_id)
                current_state = extract_gmail_state(reloaded.config)
            watch = current_state["watch"]
            renewed = await service.watch(
                topic_name=watch["topic_name"],
                label_ids=watch["label_ids"],
                label_filter_behavior=watch["label_filter_behavior"],
            )
            history_id = normalize_history_id(renewed.get("history_id"), required=True)
            expiration_ms = max(0, int(renewed.get("expiration_ms") or 0))
            renewed_at = utc_now_iso()

            def _commit_renewal(state: dict[str, Any]) -> None:
                state["watch"]["expiration_ms"] = expiration_ms
                state["watch"]["last_renewed_at"] = renewed_at
                state["recovery"]["required"] = False
                state["status"] = {"state": "enabled", "code": "", "message": ""}

            committed = await self._persist_state(
                connector_instance_id=instance_id,
                mutate=_commit_renewal,
            )
            return {
                "status": "renewed",
                "connector_instance_id": str(instance_id),
                "history_id": committed["cursor"]["history_id"],
                "watch_history_id": history_id,
                "expiration_ms": expiration_ms,
            }

    async def list_scheduled_connector_states(self) -> list[dict[str, Any]]:
        async with self._session(purpose="background") as db:
            result = await db.execute(
                select(UserConnector).where(
                    UserConnector.connector_id == GMAIL_CONNECTOR_ID,
                    UserConnector.status == "connected",
                )
            )
            rows = list(result.scalars().all())
        scheduled: list[dict[str, Any]] = []
        for connector in rows:
            state = extract_gmail_state(connector.config)
            if not state["watch"]["enabled"]:
                continue
            scheduled.append(
                {
                    "connector_instance_id": str(connector.connector_instance_id),
                    "user_id": str(connector.user_id),
                    "expiration_ms": state["watch"]["expiration_ms"],
                    "last_synced_at": state["cursor"]["last_synced_at"],
                }
            )
        return scheduled

    @staticmethod
    def is_sync_due(last_synced_at: Any, *, now: datetime, interval_seconds: int) -> bool:
        last_sync = _datetime_from_iso(last_synced_at)
        if last_sync is None:
            return True
        return (now - last_sync).total_seconds() >= interval_seconds


_service: GmailWatchService | None = None


def get_gmail_watch_service() -> GmailWatchService:
    global _service
    if _service is None:
        _service = GmailWatchService()
    return _service


def set_gmail_watch_service(service: GmailWatchService | None) -> None:
    global _service
    _service = service


__all__ = [
    "GMAIL_TRIGGER_TOPIC",
    "GmailWatchService",
    "GmailWatchServiceError",
    "get_gmail_watch_service",
    "set_gmail_watch_service",
]
