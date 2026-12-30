from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from email.utils import parseaddr
from typing import Any
from uuid import UUID

PUBSUB_MESSAGE_RING_LIMIT = 256
CHANGE_KEY_RING_LIMIT = 1024
MAX_HISTORY_PAGES = 20
MAX_HISTORY_CHANGES = 1000
MAX_RECOVERY_MESSAGES = 500
MAX_RECOVERY_PAGES = 10
MAX_LABEL_IDS = 20
MAX_STATUS_MESSAGE_CHARS = 500
LOCK_TIMEOUT_MS = 30_000

_ALLOWED_STATUS_STATES = {"disabled", "enabled", "paused", "error", "recovery_required"}


class GmailStateValidationError(ValueError):
    pass


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def gmail_lock_key(connector_instance_id: UUID | str) -> str:
    return f"gmail:{UUID(str(connector_instance_id))}"


def _bounded_text(
    value: Any,
    *,
    field: str,
    maximum: int,
    required: bool = False,
    reject_whitespace: bool = False,
) -> str:
    if not isinstance(value, str):
        if value in (None, "") and not required:
            return ""
        raise GmailStateValidationError(f"{field} must be a string")
    normalized = value.strip()
    if required and not normalized:
        raise GmailStateValidationError(f"{field} is required")
    if len(normalized) > maximum:
        raise GmailStateValidationError(f"{field} exceeds the {maximum}-character limit")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise GmailStateValidationError(f"{field} contains control characters")
    if reject_whitespace and any(character.isspace() for character in normalized):
        raise GmailStateValidationError(f"{field} must not contain whitespace")
    return normalized


def normalize_uuid(value: Any, *, field: str) -> str:
    try:
        return str(UUID(str(value)))
    except Exception as exc:
        raise GmailStateValidationError(f"{field} must be a UUID") from exc


def normalize_history_id(value: Any, *, required: bool = False) -> str:
    if value in (None, ""):
        if required:
            raise GmailStateValidationError("history_id is required")
        return ""
    if isinstance(value, bool):
        raise GmailStateValidationError("history_id must be a positive decimal string")
    normalized = str(value).strip()
    if not normalized.isdigit() or int(normalized) <= 0 or len(normalized) > 32:
        raise GmailStateValidationError("history_id must be a positive decimal string")
    return normalized


def normalize_email(value: Any, *, field: str, required: bool = True) -> str:
    candidate = _bounded_text(value, field=field, maximum=320, required=required)
    if not candidate:
        return ""
    display_name, address = parseaddr(candidate)
    if display_name or address != candidate or "@" not in address:
        raise GmailStateValidationError(f"{field} must be one plain email address")
    local, domain = address.rsplit("@", 1)
    if not local or not domain or "." not in domain:
        raise GmailStateValidationError(f"{field} must be a valid email address")
    return f"{local}@{domain.lower()}"


def normalize_topic_name(value: Any) -> str:
    topic = _bounded_text(value, field="topic_name", maximum=1024, required=True, reject_whitespace=True)
    parts = topic.split("/")
    if len(parts) != 4 or parts[0] != "projects" or parts[2] != "topics" or not parts[1] or not parts[3]:
        raise GmailStateValidationError("topic_name must match projects/{project}/topics/{topic}")
    return topic


def normalize_subscription_name(value: Any) -> str:
    subscription = _bounded_text(
        value,
        field="subscription_name",
        maximum=1024,
        required=True,
        reject_whitespace=True,
    )
    parts = subscription.split("/")
    if (
        len(parts) != 4
        or parts[0] != "projects"
        or parts[2] != "subscriptions"
        or not parts[1]
        or not parts[3]
    ):
        raise GmailStateValidationError(
            "subscription_name must match projects/{project}/subscriptions/{subscription}"
        )
    return subscription


def normalize_audience(value: Any) -> str:
    return _bounded_text(value, field="audience", maximum=2048, required=True, reject_whitespace=True)


def normalize_query(value: Any) -> str:
    candidate = _bounded_text(value, field="recovery.query", maximum=2048, required=False)
    if "\x00" in candidate:
        raise GmailStateValidationError("recovery.query contains a null byte")
    return candidate


def normalize_label_ids(value: Any, *, field: str = "label_ids") -> list[str]:
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise GmailStateValidationError(f"{field} must be an array")
    if len(value) > MAX_LABEL_IDS:
        raise GmailStateValidationError(f"{field} supports at most {MAX_LABEL_IDS} values")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        normalized = _bounded_text(
            item,
            field=f"{field}[{index}]",
            maximum=255,
            required=True,
            reject_whitespace=True,
        )
        if normalized in seen:
            raise GmailStateValidationError(f"{field} must not contain duplicates")
        seen.add(normalized)
        result.append(normalized)
    return result


def _bounded_ring(value: Any, *, maximum: int, item_chars: int) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value[-maximum:]:
        if not isinstance(item, str):
            continue
        normalized = item.strip()
        if not normalized or len(normalized) > item_chars or normalized in seen:
            continue
        if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            continue
        seen.add(normalized)
        result.append(normalized)
    return result[-maximum:]


def append_bounded_unique(values: list[str], item: str, *, maximum: int) -> list[str]:
    normalized = str(item or "").strip()
    if not normalized:
        return list(values[-maximum:])
    result = [value for value in values if value != normalized]
    result.append(normalized)
    return result[-maximum:]


def default_gmail_state() -> dict[str, Any]:
    return {
        "mailbox_email": "",
        "profile_id": "",
        "watch": {
            "enabled": False,
            "topic_name": "",
            "subscription_name": "",
            "audience": "",
            "service_account_email": "",
            "label_ids": [],
            "label_filter_behavior": "include",
            "expiration_ms": 0,
            "last_renewed_at": "",
        },
        "cursor": {"history_id": "", "last_synced_at": ""},
        "trigger_binding": {
            "ai_instance_id": "",
            "trigger_id": "",
            "topic": "gmail.mailbox_change",
        },
        "recovery": {"query": "", "label_ids": [], "required": False},
        "dedup": {"pubsub_message_ids": [], "change_keys": []},
        "status": {"state": "disabled", "code": "", "message": ""},
    }


def normalize_gmail_state(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    result = default_gmail_state()

    try:
        result["mailbox_email"] = normalize_email(source.get("mailbox_email"), field="mailbox_email", required=False)
    except GmailStateValidationError:
        pass
    try:
        result["profile_id"] = _bounded_text(
            source.get("profile_id"), field="profile_id", maximum=320, required=False
        )
    except GmailStateValidationError:
        result["profile_id"] = ""

    watch = source.get("watch") if isinstance(source.get("watch"), dict) else {}
    try:
        watch_topic = _bounded_text(
            watch.get("topic_name"), field="watch.topic_name", maximum=1024, required=False
        )
    except GmailStateValidationError:
        watch_topic = ""
    try:
        watch_subscription = (
            normalize_subscription_name(watch.get("subscription_name"))
            if watch.get("subscription_name") not in (None, "")
            else ""
        )
    except GmailStateValidationError:
        watch_subscription = ""
    try:
        watch_audience = _bounded_text(
            watch.get("audience"), field="watch.audience", maximum=2048, required=False
        )
    except GmailStateValidationError:
        watch_audience = ""
    try:
        watch_labels = normalize_label_ids(watch.get("label_ids"), field="watch.label_ids")
    except GmailStateValidationError:
        watch_labels = []
    try:
        expiration_ms = max(0, int(watch.get("expiration_ms") or 0))
    except (TypeError, ValueError):
        expiration_ms = 0
    try:
        last_renewed_at = _bounded_text(
            watch.get("last_renewed_at"), field="watch.last_renewed_at", maximum=64, required=False
        )
    except GmailStateValidationError:
        last_renewed_at = ""
    result["watch"].update(
        {
            "enabled": watch.get("enabled") is True,
            "topic_name": watch_topic,
            "subscription_name": watch_subscription,
            "audience": watch_audience,
            "label_ids": watch_labels,
            "label_filter_behavior": (
                str(watch.get("label_filter_behavior") or "include").strip().lower()
                if str(watch.get("label_filter_behavior") or "include").strip().lower() in {"include", "exclude"}
                else "include"
            ),
            "expiration_ms": expiration_ms,
            "last_renewed_at": last_renewed_at,
        }
    )
    try:
        result["watch"]["service_account_email"] = normalize_email(
            watch.get("service_account_email"),
            field="watch.service_account_email",
            required=False,
        )
    except GmailStateValidationError:
        result["watch"]["service_account_email"] = ""

    cursor = source.get("cursor") if isinstance(source.get("cursor"), dict) else {}
    try:
        result["cursor"]["history_id"] = normalize_history_id(cursor.get("history_id"))
    except GmailStateValidationError:
        pass
    try:
        result["cursor"]["last_synced_at"] = _bounded_text(
            cursor.get("last_synced_at"), field="cursor.last_synced_at", maximum=64, required=False
        )
    except GmailStateValidationError:
        result["cursor"]["last_synced_at"] = ""

    binding = source.get("trigger_binding") if isinstance(source.get("trigger_binding"), dict) else {}
    for field in ("ai_instance_id",):
        try:
            result["trigger_binding"][field] = normalize_uuid(binding.get(field), field=f"trigger_binding.{field}")
        except GmailStateValidationError:
            pass
    try:
        result["trigger_binding"]["trigger_id"] = _bounded_text(
            binding.get("trigger_id"), field="trigger_binding.trigger_id", maximum=255, required=False
        )
    except GmailStateValidationError:
        result["trigger_binding"]["trigger_id"] = ""
    result["trigger_binding"]["topic"] = "gmail.mailbox_change"

    recovery = source.get("recovery") if isinstance(source.get("recovery"), dict) else {}
    try:
        result["recovery"]["query"] = normalize_query(recovery.get("query"))
        result["recovery"]["label_ids"] = normalize_label_ids(
            recovery.get("label_ids"), field="recovery.label_ids"
        )
    except GmailStateValidationError:
        pass
    result["recovery"]["required"] = recovery.get("required") is True

    dedup = source.get("dedup") if isinstance(source.get("dedup"), dict) else {}
    result["dedup"]["pubsub_message_ids"] = _bounded_ring(
        dedup.get("pubsub_message_ids"), maximum=PUBSUB_MESSAGE_RING_LIMIT, item_chars=512
    )
    result["dedup"]["change_keys"] = _bounded_ring(
        dedup.get("change_keys"), maximum=CHANGE_KEY_RING_LIMIT, item_chars=512
    )

    status = source.get("status") if isinstance(source.get("status"), dict) else {}
    state_name = str(status.get("state") or "disabled").strip().lower()
    try:
        status_code = _bounded_text(status.get("code"), field="status.code", maximum=120, required=False)
    except GmailStateValidationError:
        status_code = "INVALID_STORED_STATE"
    try:
        status_message = _bounded_text(
            status.get("message"),
            field="status.message",
            maximum=MAX_STATUS_MESSAGE_CHARS,
            required=False,
        )
    except GmailStateValidationError:
        status_message = "Stored Gmail status message was invalid and was discarded."
    result["status"] = {
        "state": state_name if state_name in _ALLOWED_STATUS_STATES else "error",
        "code": status_code,
        "message": status_message,
    }
    return result


def merge_gmail_state(connector_config: Any, gmail_state: Any) -> dict[str, Any]:
    config = deepcopy(connector_config) if isinstance(connector_config, dict) else {}
    config["gmail"] = normalize_gmail_state(gmail_state)
    return config


def extract_gmail_state(connector_config: Any) -> dict[str, Any]:
    source = connector_config if isinstance(connector_config, dict) else {}
    return normalize_gmail_state(source.get("gmail"))


def sanitized_gmail_status(gmail_state: Any, *, connector_instance_id: UUID | str | None = None) -> dict[str, Any]:
    state = normalize_gmail_state(gmail_state)
    watch = state["watch"]
    cursor = state["cursor"]
    binding = state["trigger_binding"]
    recovery = state["recovery"]
    payload: dict[str, Any] = {
        "connector_id": "gmail",
        "mailbox_email": state["mailbox_email"] or None,
        "profile_id": state["profile_id"] or None,
        "watch": {
            "enabled": watch["enabled"],
            "topic_name": watch["topic_name"] or None,
            "subscription_name": watch["subscription_name"] or None,
            "audience": watch["audience"] or None,
            "service_account_email": watch["service_account_email"] or None,
            "label_ids": list(watch["label_ids"]),
            "label_filter_behavior": watch["label_filter_behavior"],
            "expiration_ms": watch["expiration_ms"],
            "last_renewed_at": watch["last_renewed_at"] or None,
        },
        "cursor": {
            "history_id": cursor["history_id"] or None,
            "last_synced_at": cursor["last_synced_at"] or None,
        },
        "trigger_binding": {
            "ai_instance_id": binding["ai_instance_id"] or None,
            "trigger_id": binding["trigger_id"] or None,
            "topic": binding["topic"],
        },
        "recovery": {
            "query": recovery["query"] or None,
            "label_ids": list(recovery["label_ids"]),
            "required": recovery["required"],
        },
        "dedup": {
            "pubsub_message_id_count": len(state["dedup"]["pubsub_message_ids"]),
            "change_key_count": len(state["dedup"]["change_keys"]),
        },
        "status": dict(state["status"]),
    }
    if connector_instance_id is not None:
        payload["connector_instance_id"] = str(connector_instance_id)
    return payload


__all__ = [
    "CHANGE_KEY_RING_LIMIT",
    "GmailStateValidationError",
    "LOCK_TIMEOUT_MS",
    "MAX_HISTORY_CHANGES",
    "MAX_HISTORY_PAGES",
    "MAX_LABEL_IDS",
    "MAX_RECOVERY_MESSAGES",
    "MAX_RECOVERY_PAGES",
    "PUBSUB_MESSAGE_RING_LIMIT",
    "append_bounded_unique",
    "default_gmail_state",
    "extract_gmail_state",
    "gmail_lock_key",
    "merge_gmail_state",
    "normalize_audience",
    "normalize_email",
    "normalize_gmail_state",
    "normalize_history_id",
    "normalize_label_ids",
    "normalize_query",
    "normalize_subscription_name",
    "normalize_topic_name",
    "normalize_uuid",
    "sanitized_gmail_status",
    "utc_now_iso",
]
