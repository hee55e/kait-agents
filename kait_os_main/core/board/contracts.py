from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from kait_os_main.utils.json_utils import safe_json_dumps

BOARD_SCOPES = frozenset({"session", "ai", "user", "project"})
BOARD_STATUSES = frozenset({"active", "archived"})
BOARD_VIEWS = frozenset({"overview", "storyboard", "flow", "execution"})
BOARD_FRAME_TYPES = frozenset(
    {
        "context",
        "rule",
        "source",
        "character",
        "scene",
        "decision",
        "task",
        "execution",
        "expected_result",
        "observed_result",
        "question",
        "note",
        "group",
        "custom",
    }
)
BOARD_RELATION_TYPES = frozenset(
    {
        "contains",
        "precedes",
        "depends_on",
        "informs",
        "constrains",
        "references",
        "contradicts",
        "supports",
        "produces",
        "verifies",
        "variant_of",
        "custom",
    }
)
BOARD_ATTACHMENT_KINDS = frozenset(
    {"asset", "generate_task", "execution", "plan", "session_message", "url", "file", "artifact"}
)
BOARD_ATTACHMENT_ROLES = frozenset(
    {"reference", "input", "output", "expected", "observed", "evidence", "snapshot", "export", "thumbnail"}
)
BOARD_REVISION_KINDS = frozenset({"mutation", "checkpoint", "restore", "snapshot_link", "system"})
BOARD_ACTOR_TYPES = frozenset({"user", "ai", "system"})
BOARD_PATCH_OPS = frozenset({"add", "update", "remove", "set_cursor", "link", "unlink"})
BOARD_PATCH_ENTITIES = frozenset({"board", "frame", "relation", "attachment"})

MAX_BOARD_FRAMES = 2_000
MAX_BOARD_RELATIONS = 10_000
MAX_BOARD_ATTACHMENTS = 5_000
MAX_BOARD_PATCH_OPERATIONS = 200
MAX_FRAME_CONTENT_BYTES = 256 * 1024
MAX_FRAME_LAYOUT_BYTES = 32 * 1024
MAX_CHECKPOINT_BYTES = 10 * 1024 * 1024
MAX_EXPLICIT_CHECKPOINTS = 50
MAX_EXPLICIT_CHECKPOINT_BYTES = MAX_CHECKPOINT_BYTES * MAX_EXPLICIT_CHECKPOINTS
MAX_BOARD_CONTEXT_CHARS = 50_000

_SECRET_TOKENS = (
    "authorization",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "password",
    "secret",
    "cookie",
    "credential",
)

_BOARD_RETRYABLE_ERROR_CODES = frozenset(
    {
        "BOARD_REVISION_CONFLICT",
        "BOARD_ENTITY_REVISION_CONFLICT",
        "BOARD_LOCK_TIMEOUT",
        "BOARD_PERSISTENCE_FAILED",
    }
)
_BOARD_ERROR_NEXT_ACTIONS = {
    "BOARD_REVISION_CONFLICT": "get_and_rebase",
    "BOARD_ENTITY_REVISION_CONFLICT": "refresh_conflicting_entity",
    "BOARD_LOCK_TIMEOUT": "retry_with_same_idempotency_key",
    "BOARD_PERSISTENCE_FAILED": "retry_with_same_idempotency_key",
    "BOARD_IDEMPOTENCY_CONFLICT": "use_new_key_for_different_payload",
    "BOARD_CHECKPOINT_NOT_FOUND": "select_existing_checkpoint",
    "BOARD_NOT_FOUND": "verify_visible_board_id",
}


class BoardDomainError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = dict(details or {})

    def to_error(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.code in _BOARD_RETRYABLE_ERROR_CODES or self.status_code >= 500,
        }
        next_action = self.details.get("next_action") or _BOARD_ERROR_NEXT_ACTIONS.get(self.code)
        if next_action:
            payload["next_action"] = next_action
        if self.details:
            payload["details"] = self.details
        return payload


def normalize_text(value: Any, *, field: str, max_length: int, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{field} is required", status_code=422)
        return None
    text = str(value).strip()
    if not text:
        if required:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{field} is required", status_code=422)
        return None
    if len(text) > max_length:
        raise BoardDomainError(
            "BOARD_PAYLOAD_TOO_LARGE",
            f"{field} exceeds {max_length} characters",
            status_code=413,
            details={"field": field, "max_length": max_length},
        )
    return text


def normalize_uuid(value: Any, *, field: str, required: bool = False) -> UUID | None:
    if value in (None, ""):
        if required:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{field} is required", status_code=422)
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            f"{field} must be a UUID",
            status_code=422,
            details={"field": field},
        ) from exc


def json_size(value: Any) -> int:
    try:
        return len(safe_json_dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise BoardDomainError("BOARD_VALIDATION_ERROR", "Board JSON payload is not serializable", status_code=422) from exc


def require_json_mapping(value: Any, *, field: str, max_bytes: int | None = None) -> dict[str, Any]:
    if value is None:
        result: dict[str, Any] = {}
    elif isinstance(value, Mapping):
        result = dict(value)
    else:
        raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{field} must be an object", status_code=422)
    if max_bytes is not None:
        size = json_size(result)
        if size > max_bytes:
            raise BoardDomainError(
                "BOARD_PAYLOAD_TOO_LARGE",
                f"{field} exceeds the serialized size limit",
                status_code=413,
                details={"field": field, "max_bytes": max_bytes, "observed_bytes": size},
            )
    return result


def require_json_sequence(value: Any, *, field: str, max_items: int | None = None) -> list[Any]:
    if value is None:
        result: list[Any] = []
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        result = list(value)
    else:
        raise BoardDomainError("BOARD_VALIDATION_ERROR", f"{field} must be an array", status_code=422)
    if max_items is not None and len(result) > max_items:
        raise BoardDomainError(
            "BOARD_PAYLOAD_TOO_LARGE",
            f"{field} exceeds {max_items} items",
            status_code=413,
            details={"field": field, "max_items": max_items, "observed_items": len(result)},
        )
    return result


def normalize_choice(value: Any, *, field: str, allowed: frozenset[str], default: str | None = None) -> str:
    text = str(value or default or "").strip().lower()
    if text not in allowed:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR",
            f"Unsupported {field}: {text or '<empty>'}",
            status_code=422,
            details={"field": field, "allowed": sorted(allowed)},
        )
    return text


def build_board_scope_key(
    scope: str,
    *,
    user_id: UUID | str,
    ai_instance_id: UUID | str | None = None,
    session_id: UUID | str | None = None,
    project_id: str | None = None,
) -> str:
    normalized_scope = normalize_choice(scope, field="scope", allowed=BOARD_SCOPES)
    if normalized_scope == "session":
        if session_id is None:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", "session scope requires session_id", status_code=422)
        return f"session:{session_id}"
    if normalized_scope == "ai":
        if ai_instance_id is None:
            raise BoardDomainError("BOARD_VALIDATION_ERROR", "ai scope requires ai_instance_id", status_code=422)
        return f"ai:{ai_instance_id}"
    if normalized_scope == "project":
        project = normalize_text(project_id, field="project_id", max_length=255, required=True)
        return f"project:{project}"
    return f"user:{user_id}"


def redact_board_payload(value: Any) -> Any:
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            lowered = key.lower()
            if any(token in lowered for token in _SECRET_TOKENS):
                redacted[key] = "***REDACTED***"
            else:
                redacted[key] = redact_board_payload(raw_value)
        return redacted
    if isinstance(value, list):
        return [redact_board_payload(item) for item in value]
    if isinstance(value, tuple):
        return [redact_board_payload(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return redact_board_payload(value.value)
    return value
