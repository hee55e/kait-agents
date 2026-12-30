"""Durable byte/registry boundary for externalized conversation long input."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select

from kait_os_main.core.execution.long_input_policy import (
    LONG_INPUT_MANIFEST_KEY,
    LONG_INPUT_MANIFEST_SCHEMA,
    LONG_INPUT_PROJECTION_HEAD_CHARS,
    LONG_INPUT_PROJECTION_TAIL_CHARS,
    LongInputCandidate,
    LongInputExternalizationPolicy,
    build_long_input_projection,
    require_within_long_input_hard_cap,
)
from kait_os_main.core.storage.router import StorageRouter
from kait_os_main.db_models.conversation_long_input_asset import ConversationLongInputAsset
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.system.storage_factory import get_storage_router

LONG_INPUT_STORAGE_DOMAIN = "files"
LONG_INPUT_STORAGE_PREFIX = "conversation/long-input"
LONG_INPUT_ASSET_REVISION = 1
LONG_INPUT_READ_SCHEMA = "kait.long_input_read.v1"

LONG_INPUT_HISTORY_READ_SCHEMA = "kait.long_input_history_read.v1"
LONG_INPUT_READ_BUDGET_RUN_CACHE_KEY = "_conversation_long_input_read_budget_v1"
LONG_INPUT_READ_DEFAULT_CHARS = 12_000
LONG_INPUT_READ_HARD_MAX_CHARS = 60_000
LONG_INPUT_READ_MAX_CALLS_PER_TURN = 8
LONG_INPUT_READ_MAX_CHARS_PER_TURN = 120_000
LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN = 480_000

logger = logging.getLogger(__name__)


class ConversationLongInputAssetError(RuntimeError):
    code = "long_input_asset_error"


class ConversationLongInputStorageVerificationError(ConversationLongInputAssetError):
    code = "long_input_storage_verification_failed"


class ConversationLongInputAdmissionPersistenceError(ConversationLongInputAssetError):
    code = "long_input_admission_persistence_failed"


class ConversationLongInputReadError(ConversationLongInputAssetError):
    code = "long_input_read_error"


class ConversationLongInputReadContextError(ConversationLongInputReadError):
    code = "long_input_read_context_required"


class ConversationLongInputReadValidationError(ConversationLongInputReadError):
    code = "long_input_read_invalid_request"


class ConversationLongInputUnavailableError(ConversationLongInputReadError):
    code = "long_input_unavailable"


class ConversationLongInputIntegrityError(ConversationLongInputReadError):
    code = "long_input_integrity_failed"


class ConversationLongInputRevisionConflict(ConversationLongInputAssetError):
    code = "long_input_revision_conflict"


class ConversationLongInputReadBudgetExceeded(ConversationLongInputReadError):
    code = "long_input_read_budget_exhausted"


@dataclass(frozen=True, slots=True)
class StagedLongInputAsset:
    registry: ConversationLongInputAsset
    canonical_request: ConversationTurnRequest
    manifest: dict[str, Any]
    object_reused: bool


def _normalize_optional_identity(value: object) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _storage_key(*, user_id: UUID, ai_instance_id: UUID, session_id: UUID, digest: str) -> str:
    owner_scope = hashlib.sha256(
        f"{user_id}:{ai_instance_id}:{session_id}".encode("utf-8")
    ).hexdigest()[:32]
    return f"{LONG_INPUT_STORAGE_PREFIX}/v1/{owner_scope}/{digest}.utf8.txt"


def _opaque_handle() -> str:
    return f"lai_{uuid4().hex}"


async def _write_and_verify_content_addressed_object(
    *,
    storage_router: StorageRouter,
    key: str,
    payload: bytes,
    expected_digest: str,
) -> bool:
    """Write once and verify exact bytes. Existing matching objects are reused.

    A DB rollback may leave an unregistered object. The content-addressed key and
    exact verification make that orphan safe and idempotently reusable; deleting
    here would race another transaction reusing the same immutable object.
    """

    storage = storage_router.get_storage(LONG_INPUT_STORAGE_DOMAIN)
    try:
        object_reused = await storage.exists(key)
        if not object_reused:
            await storage.write_bytes(key, payload)

        persisted = await storage.read_bytes(key)
        if len(persisted) != len(payload) or hashlib.sha256(persisted).hexdigest() != expected_digest:
            raise ConversationLongInputStorageVerificationError(
                "Durable long-input bytes did not match the canonical UTF-8 payload"
            )
        return object_reused
    except ConversationLongInputStorageVerificationError:
        raise
    except Exception as exc:
        logger.exception(
            "Failed to write and verify durable long-input bytes (domain=%s, key=%s)",
            LONG_INPUT_STORAGE_DOMAIN,
            key,
        )
        raise ConversationLongInputStorageVerificationError(
            "Failed to write and verify durable long-input bytes"
        ) from exc


def _normalize_read_uuid(value: object) -> UUID | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        return UUID(normalized)
    except (TypeError, ValueError, AttributeError):
        return None


def _resolve_nonnegative_offset(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConversationLongInputReadValidationError(
            "offset must be a non-negative Unicode code-point index"
        )
    return value


def _resolve_read_max_chars(value: object | None) -> int:
    if value is None:
        return LONG_INPUT_READ_DEFAULT_CHARS
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConversationLongInputReadValidationError("max_chars must be a positive integer")
    return min(value, LONG_INPUT_READ_HARD_MAX_CHARS)


def _read_budget_state(run_cache: object) -> dict[str, int]:
    if not isinstance(run_cache, dict):
        raise ConversationLongInputReadContextError(
            "A mutable per-turn run_cache is required for long-input reads"
        )

    raw_state = run_cache.get(LONG_INPUT_READ_BUDGET_RUN_CACHE_KEY)
    if raw_state is None:
        raw_state = {
            "version": 1,
            "calls": 0,
            "chars": 0,
            "utf8_bytes": 0,
            "reserved_chars": 0,
        }
        run_cache[LONG_INPUT_READ_BUDGET_RUN_CACHE_KEY] = raw_state
    if not isinstance(raw_state, dict):
        raise ConversationLongInputReadContextError("Long-input read budget state is invalid")

    normalized: dict[str, int] = {}
    for key in ("version", "calls", "chars", "utf8_bytes", "reserved_chars"):
        value = raw_state.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConversationLongInputReadContextError("Long-input read budget state is invalid")
        normalized[key] = value
    if normalized["version"] != 1:
        raise ConversationLongInputReadContextError("Long-input read budget version is unsupported")
    if normalized["chars"] + normalized["reserved_chars"] > LONG_INPUT_READ_MAX_CHARS_PER_TURN:
        raise ConversationLongInputReadContextError("Long-input read budget state exceeds its character limit")
    if normalized["utf8_bytes"] > LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN:
        raise ConversationLongInputReadContextError("Long-input read budget state exceeds its byte limit")
    return raw_state


def _reserve_read_budget(*, run_cache: object, requested_max_chars: int) -> tuple[dict[str, int], int]:
    state = _read_budget_state(run_cache)
    calls = int(state["calls"])
    chars = int(state["chars"])
    reserved_chars = int(state["reserved_chars"])
    utf8_bytes = int(state["utf8_bytes"])
    remaining_chars = LONG_INPUT_READ_MAX_CHARS_PER_TURN - chars - reserved_chars

    if (
        calls >= LONG_INPUT_READ_MAX_CALLS_PER_TURN
        or remaining_chars <= 0
        or utf8_bytes >= LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN
    ):
        raise ConversationLongInputReadBudgetExceeded(
            "Long-input read budget is exhausted for this turn"
        )

    effective_max_chars = min(requested_max_chars, remaining_chars)
    if effective_max_chars <= 0:
        raise ConversationLongInputReadBudgetExceeded(
            "Long-input read budget is exhausted for this turn"
        )

    # Reserve characters before the first await. Concurrent reads sharing this
    # exact run_cache therefore cannot jointly exceed the turn character ceiling.
    # UTF-8 is at most four bytes per code point, so the paired 120k/480k limits
    # remain safe while actual returned bytes are accounted after verification.
    state["calls"] = calls + 1
    state["reserved_chars"] = reserved_chars + effective_max_chars
    return state, effective_max_chars


def _release_read_budget_reservation(state: dict[str, int], reserved_chars: int) -> None:
    current = int(state.get("reserved_chars", 0))
    state["reserved_chars"] = max(0, current - reserved_chars)


def _commit_read_budget(
    *,
    state: dict[str, int],
    reserved_chars: int,
    returned_chars: int,
    returned_utf8_bytes: int,
) -> dict[str, int]:
    _release_read_budget_reservation(state, reserved_chars)
    next_chars = int(state["chars"]) + returned_chars
    next_utf8_bytes = int(state["utf8_bytes"]) + returned_utf8_bytes
    if (
        next_chars > LONG_INPUT_READ_MAX_CHARS_PER_TURN
        or next_utf8_bytes > LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN
    ):
        raise ConversationLongInputReadBudgetExceeded(
            "Long-input read budget is exhausted for this turn"
        )
    state["chars"] = next_chars
    state["utf8_bytes"] = next_utf8_bytes
    return {
        "calls_used": int(state["calls"]),
        "calls_remaining": max(0, LONG_INPUT_READ_MAX_CALLS_PER_TURN - int(state["calls"])),
        "chars_used": next_chars,
        "chars_remaining": max(0, LONG_INPUT_READ_MAX_CHARS_PER_TURN - next_chars),
        "utf8_bytes_used": next_utf8_bytes,
        "utf8_bytes_remaining": max(
            0,
            LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN - next_utf8_bytes,
        ),
    }


async def _read_and_verify_long_input_object(
    *,
    registry: ConversationLongInputAsset,
    storage_router: StorageRouter,
) -> tuple[str, bytes]:
    if (
        registry.storage_domain != LONG_INPUT_STORAGE_DOMAIN
        or registry.media_type != "text/plain"
        or str(registry.encoding or "").lower() != "utf-8"
    ):
        raise ConversationLongInputIntegrityError(
            "Long input could not be verified against its durable registry"
        )

    try:
        storage = storage_router.get_storage(registry.storage_domain)
        if not await storage.exists(registry.storage_key):
            raise ConversationLongInputIntegrityError("Long input durable bytes are unavailable")
        payload = await storage.read_bytes(registry.storage_key)
    except ConversationLongInputIntegrityError:
        raise
    except Exception as exc:
        raise ConversationLongInputIntegrityError(
            "Long input durable bytes are unavailable"
        ) from exc

    if (
        len(payload) != registry.utf8_byte_count
        or hashlib.sha256(payload).hexdigest() != registry.content_sha256
    ):
        raise ConversationLongInputIntegrityError(
            "Long input durable bytes failed integrity verification"
        )
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ConversationLongInputIntegrityError(
            "Long input durable bytes are not valid UTF-8"
        ) from exc
    if len(text) != registry.character_count:
        raise ConversationLongInputIntegrityError(
            "Long input character count failed integrity verification"
        )
    return text, payload


async def read_long_input_asset(
    *,
    handle: object,
    offset: object = 0,
    max_chars: object | None = None,
    db: Any,
    user_id: object,
    ai_instance_id: object,
    session_id: object,
    execution_id: object | None,
    run_cache: object,
    storage_router: StorageRouter | None = None,
) -> dict[str, Any]:
    """Read one owner-scoped Unicode range from a verified durable long input.

    Public callers supply only the opaque handle and code-point range. Owner and
    execution scope always come from authenticated native runtime context.
    """

    if db is None:
        raise ConversationLongInputReadContextError(
            "Database context is required for long-input reads"
        )
    user_uuid = _normalize_read_uuid(user_id)
    if user_uuid is None:
        raise ConversationLongInputReadContextError(
            "Authenticated user context is required for long-input reads"
        )

    normalized_handle = str(handle or "").strip()
    ai_uuid = _normalize_read_uuid(ai_instance_id)
    session_uuid = _normalize_read_uuid(session_id)
    if not normalized_handle or len(normalized_handle) > 64 or ai_uuid is None or session_uuid is None:
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    normalized_offset = _resolve_nonnegative_offset(offset)
    requested_max_chars = _resolve_read_max_chars(max_chars)
    state, reserved_chars = _reserve_read_budget(
        run_cache=run_cache,
        requested_max_chars=requested_max_chars,
    )
    reservation_committed = False
    try:
        normalized_execution_id = _normalize_optional_identity(execution_id)
        execution_scope = ConversationLongInputAsset.execution_id.is_(None)
        if normalized_execution_id is not None:
            execution_scope = or_(
                ConversationLongInputAsset.execution_id.is_(None),
                ConversationLongInputAsset.execution_id == normalized_execution_id,
            )
        # Historical source messages outlive the execution that admitted them.
        # Non-message-bound assets retain the existing execution-only boundary.
        execution_scope = or_(
            execution_scope,
            ConversationLongInputAsset.source_message_id.is_not(None),
        )

        statement = select(ConversationLongInputAsset).where(
            ConversationLongInputAsset.handle == normalized_handle,
            ConversationLongInputAsset.user_id == user_uuid,
            ConversationLongInputAsset.ai_instance_id == ai_uuid,
            ConversationLongInputAsset.session_id == session_uuid,
            execution_scope,
            ConversationLongInputAsset.state == "active",
            ConversationLongInputAsset.revision >= LONG_INPUT_ASSET_REVISION,
        )
        registry = (await db.execute(statement)).scalar_one_or_none()
        if registry is None:
            raise ConversationLongInputUnavailableError("Long input is unavailable")

        router = storage_router or get_storage_router(
            context={
                "user_id": str(user_uuid),
                "ai_instance_id": str(ai_uuid),
                "session_id": str(session_uuid),
                "execution_id": normalized_execution_id,
            }
        )
        if registry.source_message_id is not None:
            from kait_os_main.db_models.chat_memory import ChatMessage

            message = (await db.execute(select(ChatMessage).where(
                ChatMessage.message_id == registry.source_message_id,
                ChatMessage.user_id == user_uuid,
                ChatMessage.ai_instance_id == ai_uuid,
                ChatMessage.session_id == session_uuid,
                ChatMessage.sender_type == "user",
            ))).scalar_one_or_none()
            metadata = getattr(message, "message_metadata", None)
            manifest = metadata.get(LONG_INPUT_MANIFEST_KEY) if isinstance(metadata, dict) else None
            if (
                not isinstance(manifest, dict)
                or manifest.get("handle") != registry.handle
                or manifest.get("revision") != registry.revision
            ):
                raise ConversationLongInputUnavailableError("Long input is unavailable")
            page = await read_message_bound_long_input_asset(
                message=message, offset=normalized_offset, max_chars=reserved_chars,
                db=db, user_id=user_uuid, storage_router=router,
            )
            budget = _commit_read_budget(
                state=state, reserved_chars=reserved_chars,
                returned_chars=page["returned_chars"],
                returned_utf8_bytes=page["returned_utf8_bytes"],
            )
            reservation_committed = True
            return {
                **{key: value for key, value in page.items() if key != "message_id"},
                "success": True, "ok": True, "status": "success",
                "schema": LONG_INPUT_READ_SCHEMA, "budget": budget,
            }
        text, _payload = await _read_and_verify_long_input_object(
            registry=registry,
            storage_router=router,
        )
        total_chars = len(text)
        if normalized_offset > total_chars:
            raise ConversationLongInputReadValidationError(
                "offset is beyond the end of the long input"
            )

        end_offset = min(total_chars, normalized_offset + reserved_chars)
        chunk = text[normalized_offset:end_offset]
        returned_utf8_bytes = len(chunk.encode("utf-8"))
        eof = end_offset >= total_chars
        budget = _commit_read_budget(
            state=state,
            reserved_chars=reserved_chars,
            returned_chars=len(chunk),
            returned_utf8_bytes=returned_utf8_bytes,
        )
        reservation_committed = True
        return {
            "success": True,
            "ok": True,
            "status": "success",
            "schema": LONG_INPUT_READ_SCHEMA,
            "handle": registry.handle,
            "revision": registry.revision,
            "range": {
                "unit": "unicode_code_point",
                "start": normalized_offset,
                "end": end_offset,
            },
            "text": chunk,
            "total_chars": registry.character_count,
            "total_utf8_bytes": registry.utf8_byte_count,
            "returned_chars": len(chunk),
            "returned_utf8_bytes": returned_utf8_bytes,
            "next_offset": None if eof else end_offset,
            "eof": eof,
            "max_chars_applied": reserved_chars,
            "budget": budget,
        }
    finally:
        if not reservation_committed:
            _release_read_budget_reservation(state, reserved_chars)


async def read_message_bound_long_input_asset(
    *,
    message: object,
    offset: object = 0,
    max_chars: object | None = None,
    db: Any,
    user_id: object,
    storage_router: StorageRouter | None = None,
) -> dict[str, Any]:
    """Read a verified range anchored to an authenticated history message.

    The source message, its persisted manifest, and the active registry occurrence
    must all agree. Opaque handle possession alone never authorizes this surface.
    """

    if db is None:
        raise ConversationLongInputReadContextError(
            "Database context is required for history long-input reads"
        )
    user_uuid = _normalize_read_uuid(user_id)
    if user_uuid is None:
        raise ConversationLongInputReadContextError(
            "Authenticated user context is required for history long-input reads"
        )

    message_id = _normalize_read_uuid(getattr(message, "message_id", None))
    message_user_id = _normalize_read_uuid(getattr(message, "user_id", None))
    ai_instance_id = _normalize_read_uuid(getattr(message, "ai_instance_id", None))
    session_id = _normalize_read_uuid(getattr(message, "session_id", None))
    sender_type = str(getattr(message, "sender_type", "") or "").strip().lower()
    metadata = getattr(message, "message_metadata", None)
    manifest = metadata.get(LONG_INPUT_MANIFEST_KEY) if isinstance(metadata, dict) else None
    if (
        message_id is None
        or message_user_id != user_uuid
        or ai_instance_id is None
        or session_id is None
        or sender_type != "user"
        or not isinstance(manifest, dict)
        or manifest.get("schema") != LONG_INPUT_MANIFEST_SCHEMA
    ):
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    handle = str(manifest.get("handle") or "").strip()
    revision = manifest.get("revision")
    state = str(manifest.get("state") or "").strip().lower()
    if (
        not handle
        or len(handle) > 64
        or isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < LONG_INPUT_ASSET_REVISION
        or state != "active"
    ):
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    normalized_offset = _resolve_nonnegative_offset(offset)
    applied_max_chars = _resolve_read_max_chars(max_chars)
    statement = select(ConversationLongInputAsset).where(
        ConversationLongInputAsset.source_message_id == message_id,
        ConversationLongInputAsset.handle == handle,
        ConversationLongInputAsset.user_id == user_uuid,
        ConversationLongInputAsset.ai_instance_id == ai_instance_id,
        ConversationLongInputAsset.session_id == session_id,
        ConversationLongInputAsset.state == "active",
        ConversationLongInputAsset.revision == revision,
    )
    registry = (await db.execute(statement)).scalar_one_or_none()
    if registry is None:
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    router = storage_router or get_storage_router(
        context={
            "user_id": str(user_uuid),
            "ai_instance_id": str(ai_instance_id),
            "session_id": str(session_id),
            "message_id": str(message_id),
        }
    )
    text, _payload = await _read_and_verify_long_input_object(
        registry=registry,
        storage_router=router,
    )
    if (
        manifest.get("total_chars") != registry.character_count
        or manifest.get("total_utf8_bytes") != registry.utf8_byte_count
    ):
        raise ConversationLongInputIntegrityError(
            "Long input manifest does not match its durable registry"
        )

    total_chars = len(text)
    if normalized_offset > total_chars:
        raise ConversationLongInputReadValidationError(
            "offset is beyond the end of the long input"
        )
    end_offset = min(total_chars, normalized_offset + applied_max_chars)
    chunk = text[normalized_offset:end_offset]
    returned_utf8_bytes = len(chunk.encode("utf-8"))
    eof = end_offset >= total_chars
    return {
        "schema": LONG_INPUT_HISTORY_READ_SCHEMA,
        "message_id": message_id,
        "handle": registry.handle,
        "revision": registry.revision,
        "range": {
            "unit": "unicode_code_point",
            "start": normalized_offset,
            "end": end_offset,
        },
        "text": chunk,
        "total_chars": registry.character_count,
        "total_utf8_bytes": registry.utf8_byte_count,
        "returned_chars": len(chunk),
        "returned_utf8_bytes": returned_utf8_bytes,
        "next_offset": None if eof else end_offset,
        "eof": eof,
        "max_chars_applied": applied_max_chars,
    }


def _revision_projection_policy(manifest: dict[str, Any]) -> LongInputExternalizationPolicy:
    """Preserve the admitted projection shape when a durable source is revised."""

    projection = manifest.get("projection") if isinstance(manifest.get("projection"), dict) else {}
    projected_ranges = projection.get("projected_ranges") if isinstance(projection, dict) else None
    head_chars = LONG_INPUT_PROJECTION_HEAD_CHARS
    tail_chars = LONG_INPUT_PROJECTION_TAIL_CHARS
    if isinstance(projected_ranges, list) and projected_ranges:
        head = projected_ranges[0] if isinstance(projected_ranges[0], dict) else None
        if isinstance(head, dict):
            head_end = head.get("end")
            if isinstance(head_end, int) and not isinstance(head_end, bool) and head_end > 0:
                head_chars = head_end
        if len(projected_ranges) > 1 and isinstance(projected_ranges[-1], dict):
            tail_start = projected_ranges[-1].get("start")
            total_chars = manifest.get("total_chars")
            if (
                isinstance(tail_start, int)
                and not isinstance(tail_start, bool)
                and isinstance(total_chars, int)
                and not isinstance(total_chars, bool)
                and 0 <= tail_start <= total_chars
            ):
                tail_chars = max(1, total_chars - tail_start)

    return LongInputExternalizationPolicy(
        enabled=True,
        threshold_bytes=1,
        projection_head_chars=head_chars,
        projection_tail_chars=tail_chars,
    )


async def revise_message_bound_long_input_asset(
    *,
    message: object,
    new_text: object,
    db: Any,
    user_id: object,
    storage_router: StorageRouter | None = None,
) -> dict[str, Any]:
    """Atomically replace one message-bound source with a new immutable revision."""

    if db is None:
        raise ConversationLongInputReadContextError(
            "Database context is required for long-input revision"
        )
    user_uuid = _normalize_read_uuid(user_id)
    message_id = _normalize_read_uuid(getattr(message, "message_id", None))
    message_user_id = _normalize_read_uuid(getattr(message, "user_id", None))
    ai_instance_id = _normalize_read_uuid(getattr(message, "ai_instance_id", None))
    session_id = _normalize_read_uuid(getattr(message, "session_id", None))
    sender_type = str(getattr(message, "sender_type", "") or "").strip().lower()
    metadata = getattr(message, "message_metadata", None)
    manifest = metadata.get(LONG_INPUT_MANIFEST_KEY) if isinstance(metadata, dict) else None
    if (
        user_uuid is None
        or message_id is None
        or message_user_id != user_uuid
        or ai_instance_id is None
        or session_id is None
        or sender_type != "user"
        or not isinstance(manifest, dict)
        or manifest.get("schema") != LONG_INPUT_MANIFEST_SCHEMA
    ):
        raise ConversationLongInputUnavailableError("Long input is unavailable")
    if not isinstance(new_text, str):
        raise ConversationLongInputReadValidationError("new_text must be a string")

    if isinstance(metadata.get("owner_input_attestation"), dict):
        raise ConversationLongInputRevisionConflict(
            "Execution-bound Owner input is immutable and cannot be revised in place"
        )

    handle = str(manifest.get("handle") or "").strip()
    revision = manifest.get("revision")
    state = str(manifest.get("state") or "").strip().lower()
    if (
        not handle
        or len(handle) > 64
        or isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < LONG_INPUT_ASSET_REVISION
        or state != "active"
    ):
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    statement = (
        select(ConversationLongInputAsset)
        .where(
            ConversationLongInputAsset.source_message_id == message_id,
            ConversationLongInputAsset.handle == handle,
            ConversationLongInputAsset.user_id == user_uuid,
            ConversationLongInputAsset.ai_instance_id == ai_instance_id,
            ConversationLongInputAsset.session_id == session_id,
            ConversationLongInputAsset.state == "active",
            ConversationLongInputAsset.revision == revision,
        )
        .with_for_update()
    )
    registry = (await db.execute(statement)).scalar_one_or_none()
    if registry is None:
        raise ConversationLongInputUnavailableError("Long input is unavailable")

    router = storage_router or get_storage_router(
        context={
            "user_id": str(user_uuid),
            "ai_instance_id": str(ai_instance_id),
            "session_id": str(session_id),
            "message_id": str(message_id),
        }
    )
    await _read_and_verify_long_input_object(
        registry=registry,
        storage_router=router,
    )
    if (
        manifest.get("total_chars") != registry.character_count
        or manifest.get("total_utf8_bytes") != registry.utf8_byte_count
    ):
        raise ConversationLongInputIntegrityError(
            "Long input manifest does not match its durable registry"
        )

    payload = new_text.encode("utf-8")
    candidate = LongInputCandidate(
        text=new_text,
        utf8_bytes=payload,
        character_count=len(new_text),
        utf8_byte_count=len(payload),
    )
    policy = _revision_projection_policy(manifest)
    require_within_long_input_hard_cap(candidate, policy)
    digest = hashlib.sha256(payload).hexdigest()
    key = _storage_key(
        user_id=user_uuid,
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        digest=digest,
    )
    object_reused = await _write_and_verify_content_addressed_object(
        storage_router=router,
        key=key,
        payload=payload,
        expected_digest=digest,
    )

    next_registry = ConversationLongInputAsset(
        asset_id=uuid4(),
        handle=_opaque_handle(),
        user_id=user_uuid,
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        source_message_id=message_id,
        execution_id=registry.execution_id,
        turn_id=registry.turn_id,
        storage_domain=LONG_INPUT_STORAGE_DOMAIN,
        storage_key=key,
        content_sha256=digest,
        media_type="text/plain",
        encoding="utf-8",
        revision=revision + 1,
        character_count=candidate.character_count,
        utf8_byte_count=candidate.utf8_byte_count,
        state="active",
    )
    next_manifest: dict[str, Any] = {
        "schema": LONG_INPUT_MANIFEST_SCHEMA,
        "handle": next_registry.handle,
        "revision": next_registry.revision,
        "state": next_registry.state,
        "media_type": next_registry.media_type,
        "encoding": next_registry.encoding,
        "total_chars": next_registry.character_count,
        "total_utf8_bytes": next_registry.utf8_byte_count,
        "reader": {
            "tool": "read_long_input",
            "availability": "conditional_native_utcp",
        },
    }
    projected_message, projection_receipt = build_long_input_projection(
        text=candidate.text,
        manifest=next_manifest,
        policy=policy,
    )
    next_manifest["projection"] = projection_receipt

    registry.state = "retired"
    next_metadata = dict(metadata)
    next_metadata[LONG_INPUT_MANIFEST_KEY] = next_manifest
    setattr(message, "content", [{"type": "text", "text": projected_message}])
    setattr(message, "message_metadata", next_metadata)
    db.add(next_registry)
    await db.flush()
    return {
        "manifest": next_manifest,
        "object_reused": object_reused,
        "previous_handle": registry.handle,
        "previous_revision": revision,
    }


async def stage_long_input_asset(
    *,
    request: ConversationTurnRequest,
    candidate: LongInputCandidate,
    policy: LongInputExternalizationPolicy,
    user_id: UUID,
    session_id: UUID,
    source_message_id: UUID,
    execution_id: str | None,
    turn_id: str | None,
    storage_router: StorageRouter | None = None,
) -> StagedLongInputAsset:
    """Stage bytes, registry row, manifest, and canonical projected request.

    This function never commits and intentionally does not add the registry row.
    The caller must first flush ``source_message_id``, then add this registry and
    commit both in the same transaction.
    """

    digest = hashlib.sha256(candidate.utf8_bytes).hexdigest()
    key = _storage_key(
        user_id=user_id,
        ai_instance_id=request.ai_instance_id,
        session_id=session_id,
        digest=digest,
    )
    router = storage_router or get_storage_router(
        context={
            "user_id": str(user_id),
            "ai_instance_id": str(request.ai_instance_id),
            "session_id": str(session_id),
        }
    )
    object_reused = await _write_and_verify_content_addressed_object(
        storage_router=router,
        key=key,
        payload=candidate.utf8_bytes,
        expected_digest=digest,
    )

    registry = ConversationLongInputAsset(
        asset_id=uuid4(),
        handle=_opaque_handle(),
        user_id=user_id,
        ai_instance_id=request.ai_instance_id,
        session_id=session_id,
        source_message_id=source_message_id,
        execution_id=_normalize_optional_identity(execution_id),
        turn_id=_normalize_optional_identity(turn_id),
        storage_domain=LONG_INPUT_STORAGE_DOMAIN,
        storage_key=key,
        content_sha256=digest,
        media_type="text/plain",
        encoding="utf-8",
        revision=LONG_INPUT_ASSET_REVISION,
        character_count=candidate.character_count,
        utf8_byte_count=candidate.utf8_byte_count,
        state="active",
    )
    manifest: dict[str, Any] = {
        "schema": LONG_INPUT_MANIFEST_SCHEMA,
        "handle": registry.handle,
        "revision": registry.revision,
        "state": registry.state,
        "media_type": registry.media_type,
        "encoding": registry.encoding,
        "total_chars": registry.character_count,
        "total_utf8_bytes": registry.utf8_byte_count,
        "reader": {
            "tool": "read_long_input",
            "availability": "conditional_native_utcp",
        },
    }
    projected_message, projection_receipt = build_long_input_projection(
        text=candidate.text,
        manifest=manifest,
        policy=policy,
    )
    manifest["projection"] = projection_receipt

    metadata = dict(request.metadata) if isinstance(request.metadata, dict) else {}
    metadata[LONG_INPUT_MANIFEST_KEY] = manifest
    canonical_request = request.model_copy(
        update={
            "user_message": projected_message,
            "metadata": metadata,
        }
    )
    return StagedLongInputAsset(
        registry=registry,
        canonical_request=canonical_request,
        manifest=manifest,
        object_reused=object_reused,
    )


__all__ = [
    "ConversationLongInputAdmissionPersistenceError",
    "ConversationLongInputAssetError",
    "ConversationLongInputIntegrityError",
    "ConversationLongInputReadBudgetExceeded",
    "ConversationLongInputReadContextError",
    "ConversationLongInputReadError",
    "ConversationLongInputReadValidationError",
    "ConversationLongInputRevisionConflict",
    "ConversationLongInputStorageVerificationError",
    "ConversationLongInputUnavailableError",
    "LONG_INPUT_ASSET_REVISION",
    "LONG_INPUT_READ_BUDGET_RUN_CACHE_KEY",
    "LONG_INPUT_READ_DEFAULT_CHARS",
    "LONG_INPUT_READ_HARD_MAX_CHARS",

    "LONG_INPUT_HISTORY_READ_SCHEMA",
    "LONG_INPUT_READ_MAX_CALLS_PER_TURN",
    "LONG_INPUT_READ_MAX_CHARS_PER_TURN",
    "LONG_INPUT_READ_MAX_UTF8_BYTES_PER_TURN",
    "LONG_INPUT_READ_SCHEMA",
    "LONG_INPUT_STORAGE_DOMAIN",
    "LONG_INPUT_STORAGE_PREFIX",
    "StagedLongInputAsset",
    "read_message_bound_long_input_asset",
    "read_long_input_asset",
    "revise_message_bound_long_input_asset",
    "stage_long_input_asset",
]
