from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IllegalStateChangeError

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.common.image_media_type import (
    detect_image_media_type_from_base64,
    normalize_image_media_type,
)

from kait_os_main.core.common.attachment_parsing_policy import MIN_ATTACHMENT_TEXT_LIMIT_CHARS
from kait_os_main.core.execution.delegation_events import (
    JOURNAL_EVENT_TYPE_WORKER_FACT,
    RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT,
    RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION,
    RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY,
    apply_result_delivery_surface_transition,
    build_result_delivery_metadata,
    extract_delegation_parent_linkage,
    normalize_result_delivery_surface,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_obs_context,
    emit_delegate_obs,
)
from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.execution import crud_execution_event_journal, crud_execution_state
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.conversation.flow import (
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.services.assets.contracts import (
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_HTTP_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    MAX_ASSET_BYTES,
    AssetContractError,
    parse_runtime_asset_url,
)
from kait_os_main.services.assets.source_resolver import resolve_source
from kait_os_main.tools.handlers.common.coercion import coerce_bool
from kait_os_main.utils.text_truncation import contains_omitted_chars_preview_marker

from ..uuid_utils import parse_uuid_optional
from .constants import (
    INCOMPLETE_MARKERS,
    MAX_ITERATION_MARKERS,
    TERMINAL_STATUSES,
)
from .sanitizer import extract_output_text, is_tool_call_only_output, sanitize_delegation_payload

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class DelegationLaunchResult:
    success: bool
    error_code: str | None = None
    error_message: str | None = None
    # Structured public error fields for refusals that carry them (delegation
    # admission): retry guidance, retryability, error category, and details.
    hint: str | None = None
    retryable: bool | None = None
    error_type: str | None = None
    error_detail: dict[str, Any] | None = None
    # Whether a ticket row exists after a failure. Only an execution-backend
    # enqueue failure leaves one (committed, then marked FAILED); every other
    # refusal happens before create, so the caller must not name a ticket.
    ticket_created: bool = False


class AttachmentAdmissionError(ValueError):
    """Fail-closed aggregate admission error before a delegation ticket exists."""

    def __init__(self, message: str, *, error_code: str, detail: dict[str, Any]) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail = dict(detail)


DELEGATION_CALLER_PROVENANCE_REQUIRED_CONTEXT_KEYS: tuple[str, ...] = ("current_ai_id",)
DELEGATION_CALLER_MISSING_PROVENANCE_CODE = "missing_caller_ai_provenance"
DELEGATION_CALLER_MISMATCH_CODE = "caller_ai_mismatch"
# A control action that ends someone's work (cancel) fails closed on a legacy
# ticket that never recorded its delegating AI (decision D9).
DELEGATION_CALLER_UNRECORDED_CODE = "ticket_caller_unrecorded"


def resolve_delegation_caller_ai_id(context: Mapping[str, Any] | None) -> UUID | None:
    """Return the verified resident-AI caller of a delegation surface.

    Single owner of caller identity for delegate_task, every ai_network
    continue_ticket route, queued follow-up launches and ticket control actions.
    ``current_ai_id`` is the runtime caller; native tool paths fill
    ``ai_instance_id`` with the same value, so it is accepted as the fallback.
    The worker/target AI is never substituted for the caller.
    """

    if not isinstance(context, Mapping):
        return None
    return parse_uuid_optional(context.get("current_ai_id") or context.get("ai_instance_id"))


@dataclass(slots=True, frozen=True)
class DelegationCallerVerificationFailure:
    """Object-level authorization failure for one delegation ticket/session."""

    error_code: str
    recorded_caller_ai_id: str | None = None

    def details(self) -> dict[str, Any]:
        if self.error_code == DELEGATION_CALLER_MISSING_PROVENANCE_CODE:
            return {
                "required_context_keys": list(DELEGATION_CALLER_PROVENANCE_REQUIRED_CONTEXT_KEYS),
                "caller_actor_status": "unknown",
            }
        if self.error_code == DELEGATION_CALLER_UNRECORDED_CODE:
            return {"caller_actor_status": "unrecorded"}
        return {"caller_ai_id": self.recorded_caller_ai_id}


def verify_delegation_ticket_caller(
    delegation: Mapping[str, Any] | None,
    current_ai_id: UUID | None,
    *,
    require_recorded_caller: bool = False,
) -> DelegationCallerVerificationFailure | None:
    """Only the AI that created a delegation may continue or control it.

    ``delegation`` is the ticket's ``metadata.delegation`` (or any mapping with
    the recorded ``caller_ai_id``). A missing current caller always fails closed.
    Legacy tickets without a recorded caller fall back to the same-user scope the
    caller already enforced when it loaded the ticket (OWASP API1 BOLA: the same
    object-level rule for every route that reaches the object), unless
    ``require_recorded_caller`` (ticket cancel) demands a provable owner.
    """

    if current_ai_id is None:
        return DelegationCallerVerificationFailure(DELEGATION_CALLER_MISSING_PROVENANCE_CODE)
    recorded = parse_uuid_optional((delegation or {}).get("caller_ai_id")) if isinstance(delegation, Mapping) else None
    if recorded is None and require_recorded_caller:
        return DelegationCallerVerificationFailure(DELEGATION_CALLER_UNRECORDED_CODE)
    if recorded is not None and recorded != current_ai_id:
        return DelegationCallerVerificationFailure(
            DELEGATION_CALLER_MISMATCH_CODE,
            recorded_caller_ai_id=str(recorded),
        )
    return None


_RASTER_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


def _reference_image_fallback_reason(
    *,
    source_kind: str,
    canonical_url: str,
    filename: str,
    mime_type: str,
    payload_bytes: bytes,
) -> str | None:
    if source_kind not in {SOURCE_KIND_ATTACHMENT_URL, SOURCE_KIND_FILES_URL}:
        return "unsupported_source_kind"
    if not canonical_url.startswith("/files/"):
        return "unmanaged_reference_url"

    declared_mime = normalize_image_media_type(mime_type)
    if declared_mime is None:
        return "non_image_mime"
    if declared_mime == "image/svg+xml":
        return "svg_not_supported"

    detected_mime = detect_image_media_type_from_base64(
        base64.b64encode(payload_bytes[:4096]).decode("ascii")
    )
    if detected_mime == "image/svg+xml":
        return "svg_not_supported"
    if detected_mime is None:
        return "image_signature_unrecognized"
    if detected_mime != declared_mime:
        return "image_mime_mismatch"

    suffix = Path(filename).suffix.lower()
    expected_mime = _RASTER_IMAGE_MIME_BY_SUFFIX.get(suffix)
    if expected_mime is None or expected_mime != detected_mime:
        return "image_extension_mismatch"
    return None


def _initialize_attachment_transport_receipt(
    *,
    sink: dict[str, Any] | None,
    mode: str,
    supplied_count: int,
    max_attachment_count: int | None,
    max_attachment_bytes_per_file: int,
    max_total_attachment_bytes: int | None,
    max_inline_attachment_bytes: int | None,
    max_parsed_attachment_chars: int | None,
) -> dict[str, Any]:
    receipt = sink if isinstance(sink, dict) else {}
    receipt.clear()
    receipt.update(
        {
            "contract": "ai_network_attachment_transport.v1",
            "effective_mode": mode,
            "supplied_count": supplied_count,
            "accepted_count": 0,
            "skipped_count": 0,
            "reference_count": 0,
            "inline_count": 0,
            "inline_fallback_count": 0,
            "admitted_bytes": 0,
            "inline_bytes": 0,
            "parse_document_count": 0,
            "max_parsed_attachment_chars": max_parsed_attachment_chars,
            "fallback_reasons": {},
            "caps": {
                "max_attachment_count": max_attachment_count,
                "max_attachment_bytes_per_file": max_attachment_bytes_per_file,
                "max_total_attachment_bytes": max_total_attachment_bytes,
                "max_inline_attachment_bytes": max_inline_attachment_bytes,
            },
        }
    )
    return receipt


def _raise_attachment_admission_error(
    receipt: dict[str, Any],
    *,
    error_code: str,
    message: str,
    detail: dict[str, Any],
) -> None:
    receipt["admission"] = {"status": "rejected", "reason": error_code, **detail}
    raise AttachmentAdmissionError(message, error_code=error_code, detail={**detail, "receipt": dict(receipt)})


def normalize_attachment_paths(raw_attachments: Any) -> list[str]:
    if raw_attachments is None:
        return []
    if isinstance(raw_attachments, str):
        value = raw_attachments.strip()
        return [value] if value else []
    if not isinstance(raw_attachments, list):
        return []

    normalized: list[str] = []
    for item in raw_attachments:
        if isinstance(item, str):
            value = item.strip()
            if value:
                normalized.append(value)
    return normalized


async def resolve_caller_ai_identity(db: Any, caller_ai_id: UUID | None) -> tuple[str | None, str | None]:
    if caller_ai_id is None:
        return None, None
    caller_ai = await crud_cognitive_architecture.get_ai_instance(db, caller_ai_id)
    if caller_ai is None:
        return None, None
    caller_ai_name = getattr(caller_ai, "name", None)
    caller_ai_category = getattr(caller_ai, "category", None)
    return caller_ai_name, caller_ai_category


async def resolve_caller_ai_name(db: Any, caller_ai_id: UUID | None) -> str | None:
    caller_ai_name, _ = await resolve_caller_ai_identity(db, caller_ai_id)
    return caller_ai_name


def build_default_session_name(instruction: str) -> str | None:
    stripped = instruction.strip()
    if not stripped:
        return None
    try:
        from kait_os_main.core.sessions import PersonalSession

        return PersonalSession.make_default_session_name(stripped)
    except Exception:
        return stripped[:60]


async def safe_db_rollback(db: Any, *, context: str) -> bool:
    rollback = getattr(db, "rollback", None)
    if not callable(rollback):
        return False

    try:
        await rollback()
        return True
    except Exception as rollback_exc:
        logger.warning("[AgentDelegate] rollback skipped (%s): %s", context, rollback_exc)
        invalidate = getattr(db, "invalidate", None)
        if callable(invalidate):
            try:
                invalidate_result = invalidate()
                if asyncio.iscoroutine(invalidate_result):
                    await invalidate_result
            except Exception as invalidate_exc:
                logger.warning("[AgentDelegate] invalidate skipped (%s): %s", context, invalidate_exc)
        return False


def is_db_transaction_state_conflict(exc: Exception) -> bool:
    if isinstance(exc, IllegalStateChangeError):
        return True
    if is_failed_transaction_error(exc):
        return True

    message = str(exc).lower()
    conflict_markers = (
        "method 'rollback()' can't be called here",
        "rollback() is already in progress",
        "sessiontransactionstate.closed",
        "unexpected state change",
        "session is already flushing",
        "another operation is in progress",
        "cannot perform operation: another operation is in progress",
        "this transaction is closed",
        "transaction is closed",
        "can't reconnect until invalid transaction is rolled back",
    )
    return any(marker in message for marker in conflict_markers)


async def resolve_target_session_id(
    *,
    db: Any,
    user_id: UUID,
    target_ai_id: UUID,
    instruction: str,
    session_mode: str,
    requested_session_id: UUID | None,
) -> tuple[UUID, str]:
    if session_mode == "explicit":
        if requested_session_id is None:
            raise ValueError("session_mode=explicit 인 경우 session_id가 필요합니다.")

        existing = await crud_chat_session.get_session(db, requested_session_id)
        if existing is None:
            raise ValueError("session_mode=explicit은 기존 session_id만 사용할 수 있습니다. 새 세션은 session_mode=new를 사용하세요.")
        if existing.user_id != user_id:
            raise PermissionError("지정한 session_id에 대한 접근 권한이 없습니다.")
        if existing.ai_instance_id != target_ai_id:
            raise ValueError("지정한 session_id는 target_ai_id와 연결된 세션이 아닙니다.")
        return requested_session_id, "explicit"

    if session_mode == "latest":
        raise ValueError("session_mode=latest는 모호하므로 지원하지 않습니다. 같은 세션을 이어가려면 session_mode=explicit와 session_id를 사용하세요.")

    new_session_id = uuid4()
    await crud_chat_session.upsert_session(
        db=db,
        session_id=new_session_id,
        user_id=user_id,
        ai_instance_id=target_ai_id,
        name=build_default_session_name(instruction),
    )
    return new_session_id, "new"


def _nonlocal_attachment_source_kind(value: str) -> str | None:
    """Classify a delegation attachment source by its canonical route.

    The canonical runtime asset routes (``/api/v1/{image,audio,video}-search/
    assets/<id>``) are owned by ``parse_runtime_asset_url`` so this classifier
    cannot drift from the asset resolver. Without that branch a generated image
    locator fell through to the local-path branch and was reported not_found,
    which silently dropped the candidate from a delegated visual review.
    """
    raw = str(value or "").strip()
    lowered = raw.lower()
    if lowered.startswith("/files/attachments/"):
        return SOURCE_KIND_ATTACHMENT_URL
    if lowered.startswith("/files/"):
        return SOURCE_KIND_FILES_URL
    if lowered.startswith(("http://", "https://")):
        return SOURCE_KIND_HTTP_URL
    if lowered.startswith("data:"):
        return SOURCE_KIND_DATA_URL
    if lowered.startswith(("runtime-asset://", "assets://runtime/")):
        return SOURCE_KIND_RUNTIME_ASSET_URL
    if parse_runtime_asset_url(raw) is not None:
        return SOURCE_KIND_RUNTIME_ASSET_URL
    return None


def admit_attachment_count(
    paths: list[str],
    *,
    attachment_mode: str = "inline",
    max_attachment_count: int | None = None,
    max_attachment_bytes_per_file: int = MAX_ASSET_BYTES,
    max_total_attachment_bytes: int | None = None,
    max_inline_attachment_bytes: int | None = None,
    max_parsed_attachment_chars: int | None = None,
    receipt_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """I/O-free count admission of the delegation attachment owner.

    Initializes the transport receipt and raises ``AttachmentAdmissionError``
    (``attachment_count_limit_exceeded`` with the complete receipt) when the
    count cap is exceeded. ``convert_attachments_from_paths`` runs it first;
    ``delegate_task`` also runs it before the ``ask`` approval so a person is
    never asked to approve a launch the count cap refuses.
    """

    mode = str(attachment_mode or "inline").strip().lower().replace("-", "_")
    receipt = _initialize_attachment_transport_receipt(
        sink=receipt_sink,
        mode=mode,
        supplied_count=len(paths),
        max_attachment_count=max_attachment_count,
        max_attachment_bytes_per_file=max_attachment_bytes_per_file,
        max_total_attachment_bytes=max_total_attachment_bytes,
        max_inline_attachment_bytes=max_inline_attachment_bytes,
        max_parsed_attachment_chars=max_parsed_attachment_chars,
    )
    if max_attachment_count is not None and len(paths) > max_attachment_count:
        _raise_attachment_admission_error(
            receipt,
            error_code="attachment_count_limit_exceeded",
            message=f"Attachment count exceeds configured limit ({max_attachment_count}).",
            detail={"observed_count": len(paths), "maximum": max_attachment_count},
        )
    return receipt


async def convert_attachments_from_paths(
    paths: list[str],
    *,
    context: dict[str, Any] | None = None,
    attachment_mode: str = "inline",
    max_attachment_count: int | None = None,
    max_attachment_bytes_per_file: int = MAX_ASSET_BYTES,
    max_total_attachment_bytes: int | None = None,
    max_inline_attachment_bytes: int | None = None,
    max_parsed_attachment_chars: int | None = None,
    receipt_sink: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    mode = str(attachment_mode or "inline").strip().lower().replace("-", "_")
    if mode not in {"reference_first", "inline"}:
        raise ValueError("attachment_mode must be reference_first or inline")

    attachments: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    receipt = admit_attachment_count(
        paths,
        attachment_mode=mode,
        max_attachment_count=max_attachment_count,
        max_attachment_bytes_per_file=max_attachment_bytes_per_file,
        max_total_attachment_bytes=max_total_attachment_bytes,
        max_inline_attachment_bytes=max_inline_attachment_bytes,
        max_parsed_attachment_chars=max_parsed_attachment_chars,
        receipt_sink=receipt_sink,
    )


    parsed_document_count = 0
    max_parseable_document_count: int | None = None
    if max_parsed_attachment_chars is not None:
        max_parseable_document_count = (
            max_parsed_attachment_chars // MIN_ATTACHMENT_TEXT_LIMIT_CHARS
        )

    def _admit_payload(
        *,
        filename: str,
        payload_bytes: bytes,
        mime_type: str,
        source_kind: str,
        canonical_url: str | None,
    ) -> dict[str, Any]:

        nonlocal parsed_document_count
        byte_size = len(payload_bytes)
        aggregate_limit_is_tighter = (
            max_total_attachment_bytes is not None
            and max_total_attachment_bytes < max_attachment_bytes_per_file
        )
        if aggregate_limit_is_tighter and byte_size > max_total_attachment_bytes:
            _raise_attachment_admission_error(
                receipt,
                error_code="attachment_total_bytes_limit_exceeded",
                message=f"Attachment exceeds configured total limit ({max_total_attachment_bytes}).",
                detail={"observed_bytes": byte_size, "maximum": max_total_attachment_bytes},
            )
        if byte_size > max_attachment_bytes_per_file:
            _raise_attachment_admission_error(
                receipt,
                error_code="attachment_file_bytes_limit_exceeded",
                message=f"Attachment exceeds configured per-file limit ({max_attachment_bytes_per_file}).",
                detail={"observed_bytes": byte_size, "maximum": max_attachment_bytes_per_file},
            )

        next_total = int(receipt["admitted_bytes"]) + byte_size
        if max_total_attachment_bytes is not None and next_total > max_total_attachment_bytes:
            _raise_attachment_admission_error(
                receipt,
                error_code="attachment_total_bytes_limit_exceeded",
                message=f"Total attachment bytes exceed configured limit ({max_total_attachment_bytes}).",
                detail={"observed_bytes": next_total, "maximum": max_total_attachment_bytes},
            )

        fallback_reason: str | None = None
        use_reference = False
        normalized_url = str(canonical_url or "").strip()
        if mode == "reference_first":
            fallback_reason = _reference_image_fallback_reason(
                source_kind=source_kind,
                canonical_url=normalized_url,
                filename=filename,
                mime_type=mime_type,
                payload_bytes=payload_bytes,
            )
            use_reference = fallback_reason is None

        next_inline = int(receipt["inline_bytes"])
        if not use_reference:
            next_inline += byte_size
            if max_inline_attachment_bytes is not None and next_inline > max_inline_attachment_bytes:
                _raise_attachment_admission_error(
                    receipt,
                    error_code="attachment_inline_bytes_limit_exceeded",
                    message=f"Inline attachment bytes exceed configured limit ({max_inline_attachment_bytes}).",
                    detail={"observed_bytes": next_inline, "maximum": max_inline_attachment_bytes},
                )

        normalized_mime = str(mime_type or "").strip().lower()
        is_parseable_document = not normalized_mime.startswith(
            ("image/", "audio/", "video/")
        )
        if is_parseable_document and max_parseable_document_count is not None:
            next_document_count = parsed_document_count + 1
            if next_document_count > max_parseable_document_count:
                _raise_attachment_admission_error(
                    receipt,
                    error_code="attachment_parsed_chars_limit_incompatible",
                    message=(
                        "Parsed attachment aggregate limit cannot safely admit "
                        f"{next_document_count} document(s) at the parser minimum."
                    ),
                    detail={
                        "observed_document_count": next_document_count,
                        "maximum_document_count": max_parseable_document_count,
                        "max_parsed_attachment_chars": max_parsed_attachment_chars,
                        "minimum_chars_per_document": MIN_ATTACHMENT_TEXT_LIMIT_CHARS,
                    },
                )

        attachment = {
            "filename": filename,
            "content_base64": "" if use_reference else base64.b64encode(payload_bytes).decode("utf-8"),
            "mime": mime_type or "application/octet-stream",
        }
        if normalized_url:
            attachment["url"] = normalized_url

        receipt["admitted_bytes"] = next_total
        receipt["accepted_count"] = int(receipt["accepted_count"]) + 1

        if is_parseable_document:
            parsed_document_count += 1
            receipt["parse_document_count"] = parsed_document_count
        if use_reference:
            receipt["reference_count"] = int(receipt["reference_count"]) + 1
        else:
            receipt["inline_bytes"] = next_inline
            receipt["inline_count"] = int(receipt["inline_count"]) + 1
            if mode == "reference_first":
                receipt["inline_fallback_count"] = int(receipt["inline_fallback_count"]) + 1
                reasons = receipt["fallback_reasons"]
                reason = fallback_reason or "reference_capability_unavailable"
                reasons[reason] = int(reasons.get(reason, 0)) + 1
        return attachment

    source_read_limit = max_attachment_bytes_per_file
    if max_total_attachment_bytes is not None:
        source_read_limit = min(source_read_limit, max_total_attachment_bytes)

    for raw_path in paths:
        normalized_input = str(raw_path or "").strip()
        source_kind = _nonlocal_attachment_source_kind(normalized_input)
        if source_kind is not None:
            try:
                resolved_asset = await resolve_source(
                    source_kind=source_kind,
                    source_value=normalized_input,
                    context=context,
                    max_bytes=source_read_limit,
                )
                attachments.append(
                    _admit_payload(
                        filename=resolved_asset.filename,
                        payload_bytes=resolved_asset.payload_bytes,
                        mime_type=resolved_asset.mime_type or "application/octet-stream",
                        source_kind=source_kind,
                        canonical_url=resolved_asset.canonical_url or normalized_input,
                    )
                )
            except AttachmentAdmissionError:
                raise
            except AssetContractError as exc:
                if exc.error_code == "asset_too_large":
                    aggregate_limit_is_tighter = (
                        max_total_attachment_bytes is not None
                        and max_total_attachment_bytes < max_attachment_bytes_per_file
                    )
                    effective_error_code = (
                        "attachment_total_bytes_limit_exceeded"
                        if aggregate_limit_is_tighter
                        else "attachment_file_bytes_limit_exceeded"
                    )
                    effective_maximum = (
                        max_total_attachment_bytes
                        if aggregate_limit_is_tighter
                        else max_attachment_bytes_per_file
                    )
                    limit_label = "total" if aggregate_limit_is_tighter else "per-file"
                    _raise_attachment_admission_error(
                        receipt,
                        error_code=effective_error_code,
                        message=f"Attachment exceeds configured {limit_label} limit ({effective_maximum}).",
                        detail={
                            "path": normalized_input,
                            **(exc.detail if isinstance(exc.detail, dict) else {}),
                            "maximum": effective_maximum,
                        },
                    )
                skipped.append(
                    {
                        "path": normalized_input,
                        "reason": exc.error_code,
                        "detail": str(exc),
                    }
                )
            except Exception as exc:
                skipped.append({"path": normalized_input, "reason": "read_error", "detail": str(exc)})
            continue

        file_service = FileService.from_context(context)
        resolved = await file_service.resolve_path(
            normalized_input,
            default_to_allowed=False,
            operation="read",
        )
        resolved_str = str(resolved)

        try:
            if not await file_service.exists(resolved):
                skipped.append({"path": resolved_str, "reason": "not_found"})
                continue
            if not await file_service.is_file(resolved):
                skipped.append({"path": resolved_str, "reason": "not_file"})
                continue

            file_bytes = await file_service.read_bytes(resolved)
            file_size = len(file_bytes)
            if file_size > max_attachment_bytes_per_file:
                _raise_attachment_admission_error(
                    receipt,
                    error_code="attachment_file_bytes_limit_exceeded",
                    message=f"Attachment exceeds configured per-file limit ({max_attachment_bytes_per_file}).",
                    detail={
                        "path": resolved_str,
                        "observed_bytes": file_size,
                        "maximum": max_attachment_bytes_per_file,
                    },
                )

            mime, _ = mimetypes.guess_type(resolved.name)
            attachments.append(
                _admit_payload(
                    filename=resolved.name,
                    payload_bytes=file_bytes,
                    mime_type=mime or "application/octet-stream",
                    source_kind="local_path",
                    canonical_url=None,
                )
            )
        except AttachmentAdmissionError:
            raise
        except PermissionError as exc:
            skipped.append(
                {"path": resolved_str, "reason": "permission_denied", "detail": str(exc)}
            )
        except Exception as exc:
            skipped.append({"path": resolved_str, "reason": "read_error", "detail": str(exc)})

    receipt["skipped_count"] = len(skipped)
    receipt["admission"] = {"status": "accepted"}
    return attachments, skipped


def build_delegation_metadata(
    *,
    caller_ai_id: UUID | None,
    caller_ai_name: str | None,
    caller_ai_category: str | None,
    target_ai_id: UUID,
    target_ai_name: str | None,
    target_ai_category: str | None,
    include_process_trace: bool,
    requested_session_mode: str,
    parent_session_id: str | None,
    parent_execution_id: str | None,
    parent_tool_call_id: str | None,
    parent_processor_id: str | None,
    await_notification: bool,
    execution_mode: str,
    parent_disposition: str | None = None,
    track_in_parent_session: bool = True,
    tracking_label: str | None = None,
    worker_definition: dict[str, Any] | None = None,
    worker_lifecycle: dict[str, Any] | None = None,
    wait_timeout_auto_wake: bool | None = None,
    lineage_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    actor: dict[str, Any] = {"kind": "resident_ai", "origin": "delegate_callback"}
    if caller_ai_id:
        actor["id"] = str(caller_ai_id)
    if caller_ai_name:
        actor["name"] = caller_ai_name
    if caller_ai_category:
        actor["category"] = str(caller_ai_category)

    result_delivery = build_result_delivery_metadata(
        execution_mode=execution_mode,
        await_notification=bool(await_notification),
        track_in_parent_session=bool(track_in_parent_session),
    )
    if (
        result_delivery.get("expected_primary_surface") == RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
        and not (parent_execution_id and parent_tool_call_id)
    ):
        # Without parent execution/tool linkage there is no parent worker_fact
        # append boundary. Keep the child ticket as the durable ledger and expose
        # only an unchecked metadata projection until explicit fetch.
        result_delivery["expected_primary_surface"] = RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION
        result_delivery["parent_worker_fact_unavailable_reason"] = "missing_parent_linkage"
    if (
        wait_timeout_auto_wake is not None
        and str(execution_mode or "").strip().lower() == "sync"
    ):
        # Launch-time caller intent read by the sync wait-timeout promotion owner
        # (services/execution/session_continuation_admission.py). False is an
        # explicit opt-out; eligibility still requires parent linkage there.
        result_delivery[RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY] = bool(wait_timeout_auto_wake)

    metadata: dict[str, Any] = {
        "source": "agent_delegate_tool",
        "actor": actor,
        "result_delivery": result_delivery,
        "delegation": {
            "caller_ai_id": str(caller_ai_id) if caller_ai_id else None,
            "caller_ai_name": caller_ai_name,
            "caller_ai_category": str(caller_ai_category) if caller_ai_category else None,
            "target_ai_id": str(target_ai_id),
            "target_ai_name": target_ai_name,
            "target_ai_category": str(target_ai_category) if target_ai_category else None,
            "include_process_trace": bool(include_process_trace),
            "requested_session_mode": requested_session_mode,
            "parent_session_id": str(parent_session_id).strip() if parent_session_id else None,
            "parent_execution_id": str(parent_execution_id).strip() if parent_execution_id else None,
            "parent_tool_call_id": str(parent_tool_call_id).strip() if parent_tool_call_id else None,
            "parent_processor_id": str(parent_processor_id).strip() if parent_processor_id else None,
            "await_notification": bool(await_notification),
            "parent_disposition": (
                str(parent_disposition).strip().lower() if parent_disposition else None
            ),
            "track_in_parent_session": bool(track_in_parent_session),
            "tracking_label": str(tracking_label).strip() if tracking_label else None,
            "worker_definition": worker_definition if isinstance(worker_definition, dict) else None,
            "worker_lifecycle": worker_lifecycle if isinstance(worker_lifecycle, dict) else None,
        },
    }
    if isinstance(lineage_summary, dict) and lineage_summary:
        # Audit-only admission summary (owner: services/execution/delegation_admission.py).
        # The ancestor chain stays in delegation_session_lineages and is never public.
        metadata["delegation"]["lineage"] = {
            key: lineage_summary[key]
            for key in ("depth", "root_scope_kind", "max_delegation_depth")
            if key in lineage_summary
        }
    return metadata


def build_input_data(
    *,
    target_ai_id: UUID,
    session_id: UUID,
    instruction: str,
    attachments: list[dict[str, Any]] | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ai_instance_id": str(target_ai_id),
        "session_id": str(session_id),
        "user_message": instruction,
        "input_type": "text",
        "attachments": attachments or None,
        "metadata": metadata,
        "interrupt_mode": "cancel",
    }


async def launch_delegation_execution(
    *,
    db: Any,
    execution_id: UUID,
    session_id: UUID,
    target_ai_id: UUID,
    user_id: UUID,
    input_data: dict[str, Any],
    parent_snapshot_session_id: UUID | None = None,
    ai_name: str | None,
    profile_image_url: str | None,
    create_execution_state_fn,
    enqueue_execution_fn,
    update_execution_status_fn,
    publish_session_event_fn,
    after_create_before_commit_fn=None,
    observability_context: dict[str, Any] | None = None,
    admission: Any | None = None,
) -> DelegationLaunchResult:
    """Create execution state, enqueue graph run, and publish pending session event.

    This isolates DB/queue/event orchestration from handler I/O validation.

    ``admission`` is the delegation admission plan
    (services/execution/delegation_admission.DelegationLaunchAdmission). Lock
    order is the delegation tree root first, then the worker session (a
    Parent-session snapshot delegation already took the tree root before its
    snapshot; taking it again here is re-entrant); check order inside the
    locks is busy follow-up -> Owner stop / approval wait -> tree concurrency.
    A refusal creates nothing and returns ``ticket_created=False``; only an
    execution-backend enqueue failure leaves a (FAILED) ticket behind.
    """

    obs_context = build_delegate_obs_context(
        observability_context,
        stage="launch",
        child_execution_id=execution_id,
        ticket_id=execution_id,
        session_id=session_id,
        target_ai_id=target_ai_id,
        user_id=user_id,
    )

    metadata = input_data.get("metadata") or {}
    delegation = metadata.get("delegation") or {}
    continuation = delegation.get("continuation") or {}
    is_follow_up = bool(continuation.get("continued_from_ticket_id"))
    reuses_worker_session = (
        is_follow_up
        or str(delegation.get("requested_session_mode") or "").strip().lower() == "explicit"
    )
    if admission is not None:
        # Tree root mutex before the worker-session mutex (same order as
        # subagent admission); the count itself runs after the checks below.
        await admission.lock_tree(db)
    if reuses_worker_session:
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        # Immediate follow-ups are not a queue or an interrupt. Hold the same
        # scope mutex as continuation admission through create/commit, so two
        # follow-ups cannot both observe an idle session. A timed-out waiter
        # does not imply its execution has settled; also inspect newer siblings.
        # Every reuse of an existing worker session (raw delegate_task explicit
        # included) also takes it for the Owner-stop check below.
        await lock_session_continuation_scope(
            db, user_id=user_id, session_id=session_id, ai_instance_id=target_ai_id,
        )
        if is_follow_up:
            active = await crud_execution_state.get_active_executions_for_session(
                db, session_id=session_id, user_id=user_id,
            )
            if any(state.ai_instance_id == target_ai_id for state in active):
                return DelegationLaunchResult(
                    success=False,
                    error_code="worker_session_busy",
                    error_message=(
                        "Worker session still has a pending/running execution; no follow-up ticket was created. "
                        "Wait for durable completion, or explicitly choose route=queue (notify with parent linkage) "
                        "or route=steer (eligible live intervention). A wait timeout is not completion."
                    ),
                )
        restart_block = await find_worker_session_restart_block(
            db,
            session_id=session_id,
            user_id=user_id,
            target_ai_id=target_ai_id,
        )
        if restart_block is not None:
            emit_delegate_obs(
                logger,
                "info",
                "delegate.launch.worker_session_restart_blocked",
                obs_context,
                outcome="rejected",
                error_code=restart_block.error_code,
            )
            return DelegationLaunchResult(
                success=False,
                error_code=restart_block.error_code,
                error_message=restart_block.message,
            )
    if admission is not None:
        rejection = await admission.confirm(db)
        if rejection is not None:
            emit_delegate_obs(
                logger,
                "info",
                "delegate.launch.admission_rejected",
                obs_context,
                outcome="rejected",
                error_code=rejection.error_code,
                admission_stage="confirm",
            )
            error_fields = rejection.error_fields()
            return DelegationLaunchResult(
                success=False,
                error_code=rejection.error_code,
                error_message=rejection.message,
                hint=error_fields.get("hint"),
                retryable=error_fields.get("retryable"),
                error_type=error_fields.get("type"),
                error_detail=error_fields.get("error_detail"),
            )

    await create_execution_state_fn(
        db=db,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=target_ai_id,
        user_id=user_id,
        input_data=input_data,
        parent_snapshot_session_id=parent_snapshot_session_id,
    )
    if after_create_before_commit_fn is not None:
        await after_create_before_commit_fn(db=db, execution_id=execution_id)
    await db.commit()
    emit_delegate_obs(
        logger,
        "info",
        "delegate.launch.execution_state_committed",
        obs_context,
    )
    emit_delegate_obs(
        logger,
        "debug",
        "delegate.launch.enqueue_started",
        obs_context,
    )

    try:
        await enqueue_execution_fn(str(execution_id))
    except Exception as exc:
        logger.error("[AgentDelegate] enqueue_graph_execution failed: %s", exc, exc_info=True)
        emit_delegate_obs(
            logger,
            "error",
            "delegate.launch.enqueue_failed",
            obs_context,
            outcome="error",
            error_code="enqueue_failed",
            error_class=type(exc).__name__,
        )
        await update_execution_status_fn(
            db=db,
            execution_id=execution_id,
            status=ExecutionStatus.FAILED,
            error_info={"message": f"Failed to enqueue delegated task: {exc}"},
        )
        await db.commit()
        return DelegationLaunchResult(
            success=False,
            error_code="enqueue_failed",
            error_message=f"위임 실행 큐 등록에 실패했습니다: {exc}",
            ticket_created=True,
        )

    emit_delegate_obs(
        logger,
        "info",
        "delegate.launch.enqueue_succeeded",
        obs_context,
        outcome="success",
    )

    await publish_session_event_fn(
        user_id=user_id,
        ai_instance_id=target_ai_id,
        session_id=session_id,
        execution_id=execution_id,
        status=ExecutionStatus.PENDING,
        ai_name=ai_name,
        profile_image_url=profile_image_url,
        notify=False,
    )
    return DelegationLaunchResult(success=True)


def collect_incomplete_hints(*, state: Any, output_text: str | None) -> str:
    hints: list[str] = []
    if isinstance(output_text, str) and output_text.strip():
        hints.append(output_text.strip())
    if isinstance(state.error_info, dict):
        for key in ("reason", "reason_category", "message", "detail"):
            value = state.error_info.get(key)
            if value is not None:
                hints.append(str(value))
    return " ".join(hints).lower()


def detect_incomplete_reason(*, state: Any, output_text: str | None) -> str | None:
    status = str(state.status)
    if status == str(ExecutionStatus.TIMEOUT):
        return "execution_timeout"

    # SSOT: a completed worker's user-visible final_output is content, not status metadata.
    # It may legitimately discuss phrases such as "partial output" while the delegated
    # task itself is complete.  Only execution status/error_info may mark a completed
    # ticket as incomplete; output text remains a fallback signal for non-completed states.
    output_text_for_hints = None if status == str(ExecutionStatus.COMPLETED) else output_text
    hints = collect_incomplete_hints(state=state, output_text=output_text_for_hints)
    if any(marker in hints for marker in MAX_ITERATION_MARKERS):
        return "max_iterations_reached"
    if any(marker in hints for marker in INCOMPLETE_MARKERS):
        return "incomplete_output"

    if status == str(ExecutionStatus.INTERRUPTED):
        reason_category = ""
        if isinstance(state.error_info, dict):
            reason_category = str(state.error_info.get("reason_category") or "").strip().lower()
        if reason_category == "hitl":
            return None
        return "execution_interrupted"

    return None



async def load_execution_for_user(*, ticket_id: UUID, user_id: UUID) -> Any | None:
    async with AsyncSessionLocal() as read_db:
        return await crud_execution_state.get_execution_state_for_user(read_db, ticket_id, user_id)


def _normalize_projection_trace_value(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _has_projection_value(value: Any) -> bool:
    return value not in (None, "", [])


def _merge_execution_result_payload(
    *,
    base_payload: dict[str, Any] | None,
    overlay_payload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(base_payload, dict):
        return dict(overlay_payload) if isinstance(overlay_payload, dict) else None
    if not isinstance(overlay_payload, dict):
        return dict(base_payload)

    # Parent worker_fact is the parent-side SSOT. Child execution projections may
    # fill gaps, but they must not overwrite already-journaled full result fields
    # and create cross-surface drift.
    merged = dict(base_payload)
    for key, value in overlay_payload.items():
        if not _has_projection_value(value):
            continue
        if key == "final_output":
            if contains_omitted_chars_preview_marker(value):
                continue
            existing_final_output = merged.get(key)
            if _has_projection_value(existing_final_output) and not contains_omitted_chars_preview_marker(existing_final_output):
                continue
            merged[key] = value
            continue
        if _has_projection_value(merged.get(key)):
            continue
        merged[key] = value
    return merged


def _row_matches_execution_projection(row: Any, *, execution_id: str) -> bool:
    metadata = getattr(row, "message_metadata", None)
    if not isinstance(metadata, dict):
        return False
    return _normalize_projection_trace_value(metadata.get("execution_id")) == execution_id


def _build_projection_payload_from_candidate(
    candidate: Any, *, verified_terminal_row: bool = False,
) -> dict[str, Any] | None:
    sanitized_content = sanitize_delegation_payload(
        candidate,
        include_trace_segments=False,
    )
    if not _has_projection_value(sanitized_content):
        return None
    if contains_omitted_chars_preview_marker(sanitized_content) and not verified_terminal_row:
        return None
    if is_tool_call_only_output(sanitized_content):
        return None

    payload: dict[str, Any] = {"final_output": sanitized_content}
    output_text = extract_output_text(sanitized_content)
    if isinstance(output_text, str) and output_text.strip():
        payload["output_text"] = output_text
    return payload


_GOAL_BOOKKEEPING_ONLY_METADATA_KEYS = frozenset(
    {
        "goal_cleanup_only",
        "goal_bookkeeping_only",
        "stale_goal_cleanup_only",
    }
)
_GOAL_BOOKKEEPING_ONLY_TEXTS = frozenset(
    {
        "goal completed.",
        "goal complete.",
        "active goal completed.",
        "active goal cleared.",
        "goal cleared.",
        "completed the active goal.",
        "cleared the active goal.",
    }
)


def _is_goal_bookkeeping_only_projection(*, row: Any, payload: dict[str, Any]) -> bool:
    """Skip stale goal cleanup turns when selecting delegated worker output.

    The worker result SSOT is the substantive worker answer. A later continuation
    whose only purpose is closing a forgotten active goal must not replace that
    answer merely because it is the newest assistant row. This check is
    intentionally conservative: explicit metadata always wins, while text-only
    matching is used only when the row is also tagged as goal-continuation shaped.
    """

    metadata = getattr(row, "message_metadata", None)
    if not isinstance(metadata, dict):
        return False
    if any(bool(metadata.get(key)) for key in _GOAL_BOOKKEEPING_ONLY_METADATA_KEYS):
        return True

    has_goal_continuation_shape = (
        metadata.get("source") in {"goal_continue", "goal_continuation"}
        or isinstance(metadata.get("goal_continue"), dict)
        or bool(metadata.get("goal_continuation"))
    )
    if not has_goal_continuation_shape:
        return False

    output_text = extract_output_text(payload.get("final_output"))
    normalized_text = " ".join(str(output_text or "").split()).strip().casefold()
    return normalized_text in _GOAL_BOOKKEEPING_ONLY_TEXTS


def _extract_execution_result_projection_from_row(row: Any) -> dict[str, Any] | None:
    metadata = getattr(row, "message_metadata", None)
    canonical_turn_transcript = metadata.get("canonical_turn_transcript") if isinstance(metadata, dict) else None
    finality = metadata.get("assistant_response_finality") if isinstance(metadata, dict) else None
    verified_terminal_row = (
        isinstance(finality, dict)
        and finality.get("schema") == "kait.assistant_response_finality.v1"
        and finality.get("state") == "final"
        and finality.get("terminal") is True
        and finality.get("semantic_final") is True
        and finality.get("durable_checkpoint") is True
    )
    candidates = [
        resolve_terminal_final_response_from_canonical_turn_transcript(
            canonical_turn_transcript=canonical_turn_transcript,
            fallback_content=None,
        ),
        resolve_assistant_content_from_canonical_turn_transcript(
            canonical_turn_transcript=canonical_turn_transcript,
            fallback_content=None,
        ),
        getattr(row, "content", None),
    ]
    for candidate in candidates:
        # A lexical preview marker in a verified terminal answer can be a
        # quotation of tool evidence. It cannot demote that answer to an older
        # call-shaped row. Unverified/preview-only rows retain strict rejection.
        payload = _build_projection_payload_from_candidate(
            candidate, verified_terminal_row=verified_terminal_row,
        )
        if payload is not None and not _is_goal_bookkeeping_only_projection(row=row, payload=payload):
            return payload
    return None


def _prior_worker_result_revision_locators(
    rows: list[Any], *, execution_id: str, session_id: Any, latest_row: Any,
) -> list[dict[str, Any]]:
    """Link closed pre-steering answers, never merge old/interim verdicts into the final.

    A durable same-ticket actor/owner steering row plus the immediately preceding
    plain canonical assistant tail proves the revision boundary. Tool-bearing
    interim rows, hidden Skill inputs and other executions are not revisions.
    """
    latest_order = getattr(latest_row, "message_order", None)
    if type(latest_order) is not int:
        return []
    ordered = sorted(
        (row for row in rows if type(getattr(row, "message_order", None)) is int),
        key=lambda row: row.message_order,
    )
    locators: list[dict[str, Any]] = []
    for prior, boundary in zip(ordered, ordered[1:]):
        metadata = getattr(boundary, "message_metadata", None)
        if (
            boundary.message_order >= latest_order
            or str(getattr(boundary, "sender_type", "")) != "user"
            or not _row_matches_execution_projection(boundary, execution_id=execution_id)
            or not isinstance(metadata, dict)
            or metadata.get("canonical_turn_transcript_hint") != "steering_input"
            or metadata.get("input_injection_owner") != "runtime_actor_input"
            or not (metadata.get("durable_actor_input_boundary") is True
                    or metadata.get("durable_owner_input_boundary") is True)
            or str(getattr(prior, "sender_type", "")) not in {"assistant", "ai"}
            or not _row_matches_execution_projection(prior, execution_id=execution_id)
        ):
            continue
        prior_metadata = getattr(prior, "message_metadata", None)
        transcript = prior_metadata.get("canonical_turn_transcript") if isinstance(prior_metadata, dict) else None
        tail = transcript[-1] if isinstance(transcript, list) and transcript else None
        if (not isinstance(tail, dict) or tail.get("role") != "assistant" or tail.get("tool_calls")
                or _build_projection_payload_from_candidate(tail.get("content")) is None):
            continue
        blocks = tail.get("content")
        if any(is_tool_call_only_output(block) for block in (blocks if isinstance(blocks, list) else [blocks])):
            continue  # Mixed text/tool blocks are still a tool-bearing response.
        finality = prior_metadata.get("assistant_response_finality")
        if "assistant_response_finality" in prior_metadata:
            if (not isinstance(finality, dict)
                    or finality.get("schema") != "kait.assistant_response_finality.v1"
                    or finality.get("state") != "final" or finality.get("terminal") is not True
                    or finality.get("semantic_final") is not True or finality.get("durable_checkpoint") is not True):
                continue  # Explicit interim/invalid finality cannot become a closed answer.
        else:
            # Steering can precede terminal stamping. In that legacy case require
            # the canonical persisted prefix's closing occurrence, not merely text.
            expected = prior_metadata.get("recursion_occurrence_expected_rows")
            last = expected[-1] if isinstance(expected, list) and expected else None
            prior_id_text = str(getattr(prior, "message_id", ""))
            if (not isinstance(last, dict) or last.get("message_id") != prior_id_text
                    or last.get("message_order") != prior.message_order
                    or type(prior_metadata.get("recursion_occurrence_index")) is not int
                    or prior_metadata["recursion_occurrence_index"] != len(expected) - 1
                    or tail.get("message_id") != prior_id_text or tail.get("message_order") != prior.message_order):
                continue
        prior_id = getattr(prior, "message_id", None)
        boundary_id = getattr(boundary, "message_id", None)
        if not prior_id or not boundary_id:
            continue
        content = getattr(prior, "content", None)
        locators.append({
            "schema": "kait.worker_result_revision_locator.v1",
            "execution_id": execution_id, "session_id": str(session_id),
            "message_id": str(prior_id), "message_order": prior.message_order,
            "boundary_message_id": str(boundary_id), "boundary_message_order": boundary.message_order,
            "content_sha256": hashlib.sha256(
                json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
        })
    return locators


async def _load_execution_result_projection_with_db(
    *,
    db: Any,
    ticket_id: UUID,
    state: Any,
    limit: int = 200,
) -> dict[str, Any] | None:
    session_id = getattr(state, "session_id", None)
    if session_id is None or not callable(getattr(db, "execute", None)):
        return None

    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.message_metadata["execution_id"].as_string() == str(ticket_id),
        )
        .order_by(ChatMessage.message_order.desc())
        .limit(max(limit, 1))
    )
    result = await db.execute(stmt)
    scalars = result.scalars() if hasattr(result, "scalars") else None
    rows = list(scalars.all()) if scalars is not None and hasattr(scalars, "all") else []
    execution_id = str(ticket_id)

    for row in rows:
        if str(getattr(row, "sender_type", "") or "").strip().lower() not in {"assistant", "ai"}:
            continue
        if not _row_matches_execution_projection(row, execution_id=execution_id):
            continue
        projection = _extract_execution_result_projection_from_row(row)
        if projection is not None:
            revisions = _prior_worker_result_revision_locators(
                rows, execution_id=execution_id, session_id=session_id, latest_row=row,
            )
            if revisions:
                projection["prior_result_revisions"] = revisions
            if len(rows) >= max(limit, 1):
                projection["prior_result_revisions_window_truncated"] = True
            return projection

    return None


async def load_execution_result_projection_for_user(
    *,
    ticket_id: UUID,
    user_id: UUID,
    state: Any,
    db: Any | None = None,
) -> dict[str, Any] | None:
    state_user_id = getattr(state, "user_id", None)
    if state_user_id is not None and str(state_user_id) != str(user_id):
        return None

    if db is not None and callable(getattr(db, "execute", None)):
        return await _load_execution_result_projection_with_db(
            db=db,
            ticket_id=ticket_id,
            state=state,
        )

    async with AsyncSessionLocal() as read_db:
        return await _load_execution_result_projection_with_db(
            db=read_db,
            ticket_id=ticket_id,
            state=state,
        )


def _extract_worker_fact_result(row: Any) -> dict[str, Any] | None:
    payload = getattr(row, "payload", None)
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    result = data.get("result")
    return result if isinstance(result, dict) else None


async def load_parent_worker_fact_result_for_user(
    *,
    ticket_id: UUID,
    user_id: UUID,
    state: Any,
) -> dict[str, Any] | None:
    input_data = getattr(state, "input_data", None)
    linkage = extract_delegation_parent_linkage(input_data)
    parent_execution_id = linkage["parent_execution_id"]
    parent_tool_call_id = linkage["parent_tool_call_id"]
    if not parent_execution_id:
        return None

    try:
        parent_execution_uuid = UUID(parent_execution_id)
    except (TypeError, ValueError):
        return None

    async with AsyncSessionLocal() as read_db:
        parent_state = await crud_execution_state.get_execution_state_for_user(
            read_db,
            parent_execution_uuid,
            user_id,
        )
        if parent_state is None:
            return None

        events = await crud_execution_event_journal.list_execution_events(
            read_db,
            execution_id=parent_execution_uuid,
            limit=200,
        )
        execution_projection = await _load_execution_result_projection_with_db(
            db=read_db,
            ticket_id=ticket_id,
            state=state,
        )

    ticket_id_text = str(ticket_id)
    for row in reversed(events):
        if str(getattr(row, "event_type", "") or "").strip().lower() != JOURNAL_EVENT_TYPE_WORKER_FACT:
            continue
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        if str(data.get("worker_execution_id") or "").strip() != ticket_id_text:
            continue
        if parent_tool_call_id and str(data.get("tool_call_id") or "").strip() != parent_tool_call_id:
            continue
        return _merge_execution_result_payload(
            base_payload=_extract_worker_fact_result(row),
            overlay_payload=execution_projection,
        )

    return execution_projection


def is_terminal_status(status: Any) -> bool:
    return str(status) in TERMINAL_STATUSES


async def update_delegation_result_delivery_primary_surface_for_user(
    *,
    ticket_id: UUID,
    user_id: UUID,
    expected_primary_surface: str,
    reason: str,
    db: Any | None = None,
) -> bool:
    primary_surface = normalize_result_delivery_surface(
        expected_primary_surface,
        default=RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    )
    async def _apply(update_db: Any, *, commit: bool) -> bool:
        from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
            mutate_execution_input_data_for_user,
        )

        def _mutate(input_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            return (
                apply_result_delivery_surface_transition(
                    input_data,
                    primary_surface=primary_surface,
                    reason=reason,
                ),
                True,
            )

        changed = await mutate_execution_input_data_for_user(
            update_db,
            execution_id=ticket_id,
            user_id=user_id,
            mutate=_mutate,
        )
        if changed is None:
            return False
        if commit and hasattr(update_db, "commit"):
            await update_db.commit()
        return True

    if db is not None:
        if not hasattr(db, "execute"):
            return False
        return await _apply(db, commit=True)

    async with AsyncSessionLocal() as update_db:
        return await _apply(update_db, commit=True)


async def wait_for_execution_state(
    *,
    ticket_id: UUID,
    user_id: UUID,
    timeout_seconds: int | None,
    poll_interval_seconds: float,
    observability_context: dict[str, Any] | None = None,
) -> tuple[Any | None, bool]:
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    deadline = None if timeout_seconds is None else started_at + timeout_seconds
    poll_count = 0
    obs_context = build_delegate_obs_context(
        observability_context,
        stage="fetch" if observability_context and observability_context.get("stage") == "fetch" else "launch",
        ticket_id=ticket_id,
        child_execution_id=ticket_id,
        user_id=user_id,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )

    while True:
        poll_count += 1
        state = await load_execution_for_user(ticket_id=ticket_id, user_id=user_id)
        if state is None:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.wait.execution_missing",
                obs_context,
                poll_count=poll_count,
                outcome="missing_state",
            )
            return None, False
        if poll_count == 1 or poll_count % 30 == 0:
            emit_delegate_obs(
                logger,
                "debug",
                "delegate.wait.poll_heartbeat",
                obs_context,
                poll_count=poll_count,
                status_after=str(getattr(state, "status", "") or ""),
                elapsed_ms=int((loop.time() - started_at) * 1000),
            )
        if is_terminal_status(state.status):
            emit_delegate_obs(
                logger,
                "info",
                "delegate.wait.terminal_observed",
                obs_context,
                poll_count=poll_count,
                status_after=str(getattr(state, "status", "") or ""),
                elapsed_ms=int((loop.time() - started_at) * 1000),
                outcome="terminal",
            )
            return state, True
        if deadline is not None and loop.time() >= deadline:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.wait.timeout",
                obs_context,
                poll_count=poll_count,
                status_after=str(getattr(state, "status", "") or ""),
                elapsed_ms=int((loop.time() - started_at) * 1000),
                outcome="timeout",
            )
            return state, False

        await asyncio.sleep(poll_interval_seconds)


# Reason recorded when the delegating AI stops its own ticket. Not an Owner
# reason: the stop actor (resident_ai) is what keeps it from blocking the AI.
DELEGATION_CALLER_CANCEL_REASON = "cancelled"
DELEGATION_CALLER_CANCEL_MESSAGE = "Cancelled by the delegating AI"


@dataclass(slots=True, frozen=True)
class DelegationCancelOutcome:
    """Result of one delegating-AI stop of a delegation ticket.

    ``kind`` is the shared cancel owner's outcome
    (services/execution/execution_cancel_request.py). ``status_after`` is the
    execution status the caller should report: ``interrupted`` for a pending
    ticket stopped before it ran, ``running`` for a running ticket whose worker
    now persists its partial output and ends itself, else the re-read status.
    """

    kind: str
    accepted: bool
    status_after: str | None
    is_terminal: bool
    notification_failed: bool = False
    already_requested: bool = False
    stop_actor: dict[str, Any] | None = None


async def request_delegation_ticket_cancel(
    *,
    ticket_id: UUID,
    user_id: UUID,
    caller_ai_id: UUID,
    surface: str,
    reason_text: str | None = None,
    parent_execution_id: str | None = None,
    tool_call_id: str | None = None,
) -> DelegationCancelOutcome:
    """Stop one delegation ticket as its delegating AI, cooperatively.

    The single adapter of every AI-initiated ticket stop (ai_network
    ``action=cancel`` and the legacy ``fetch_delegation_result``
    ``request_cancel_if_processing``) over the shared cancel owner. It never
    terminalizes a running row: the durable stop intent is recorded (actor
    ``resident_ai``) and the worker saves its partial output before it commits
    INTERRUPTED. Runs in its own session so the caller's read transaction is
    not part of the stop's commit.
    """

    from kait_os_main.services.execution.execution_cancel_request import (
        CANCEL_OUTCOME_PENDING_CANCELLED,
        CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED,
        EXPLICIT_STOP_NOTIFICATION_FAILED,
        request_execution_cancel as request_owner_cancel,
    )

    actor: dict[str, Any] = {
        "kind": "resident_ai",
        "id": str(caller_ai_id),
        "surface": surface,
    }
    if parent_execution_id:
        actor["parent_execution_id"] = str(parent_execution_id)
    if tool_call_id:
        actor["tool_call_id"] = str(tool_call_id)

    async with AsyncSessionLocal() as cancel_db:
        outcome = await request_owner_cancel(
            cancel_db,
            execution_id=ticket_id,
            user_id=user_id,
            reason=DELEGATION_CALLER_CANCEL_REASON,
            message=DELEGATION_CALLER_CANCEL_MESSAGE,
            source=surface,
            actor=actor,
            reason_text=reason_text,
        )
        if outcome.kind == CANCEL_OUTCOME_PENDING_CANCELLED:
            status_after: str | None = str(ExecutionStatus.INTERRUPTED)
        elif outcome.kind == CANCEL_OUTCOME_RUNNING_CANCEL_REQUESTED:
            status_after = str(ExecutionStatus.RUNNING)
        else:
            # Not accepted (already terminal, changed state, not found): report
            # the status the row actually has now.
            await safe_db_rollback(cancel_db, context="delegation_ticket_cancel_reload")
            state = await crud_execution_state.get_execution_state_for_user(cancel_db, ticket_id, user_id)
            status_after = str(state.status) if state is not None else None

    return DelegationCancelOutcome(
        kind=outcome.kind,
        accepted=outcome.accepted,
        status_after=status_after,
        is_terminal=is_terminal_status(status_after) if status_after else False,
        notification_failed=outcome.detail == EXPLICIT_STOP_NOTIFICATION_FAILED,
        already_requested=bool(outcome.already_requested),
        stop_actor=dict(outcome.stop_actor) if isinstance(outcome.stop_actor, dict) else None,
    )


WORKER_SESSION_STOPPED_BY_OWNER_CODE = "worker_session_stopped_by_owner"
WORKER_SESSION_AWAITING_APPROVAL_CODE = "worker_session_awaiting_approval"


@dataclass(slots=True, frozen=True)
class WorkerSessionRestartBlock:
    """Why an AI may not start a new turn in an existing worker session."""

    error_code: str
    message: str
    blocking_execution_id: str | None = None
    stop_actor: dict[str, Any] | None = None

    def details(self) -> dict[str, Any]:
        details: dict[str, Any] = {"blocking_execution_id": self.blocking_execution_id}
        if self.stop_actor is not None:
            details["stop_actor"] = dict(self.stop_actor)
        return details


async def find_worker_session_restart_block(
    db: Any,
    *,
    session_id: UUID,
    user_id: UUID,
    target_ai_id: UUID,
) -> WorkerSessionRestartBlock | None:
    """The single "may an AI restart this worker session" rule of AI-network delegation.

    A worker session whose newest turn a person stopped is not restarted by an
    AI (every AI-originated route: facade immediate/queue, queued launches, raw
    delegate_task explicit, MCP bridge). A stop the delegating AI requested
    itself does not block. The Owner lifts the block by speaking to the worker
    session directly (a newer turn). Same meaning as the subagent resume gate.

    A newest turn parked for a HITL decision blocks only while a person can
    still decide it: the same live actionability rule as the ``ai_network``
    cancel action (``hitl_runtime_state.execution_awaits_hitl_decision``). A
    pause nobody can answer any more is an ended turn, not a stop.
    """

    from kait_os_main.services.execution.hitl_runtime_state import execution_awaits_hitl_decision
    from kait_os_main.services.execution.liveness_policy import (
        explicit_stop_actor,
        is_accepted_stop,
        is_owner_explicit_stop,
    )

    latest = await crud_execution_state.get_latest_execution_for_session(
        db,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=target_ai_id,
    )
    if latest is None:
        return None
    error_info = getattr(latest, "error_info", None)
    if not is_owner_explicit_stop(error_info):
        return None
    blocking_execution_id = str(getattr(latest, "execution_id", "") or "") or None
    if not is_accepted_stop(error_info):
        # Only a HITL pause (reason_category 'hitl') is an explicit stop that is
        # not an accepted stop.
        if not await execution_awaits_hitl_decision(db, state=latest):
            return None
        return WorkerSessionRestartBlock(
            error_code=WORKER_SESSION_AWAITING_APPROVAL_CODE,
            message=(
                "The newest turn of this worker session is waiting for a person's approval; "
                "an AI cannot start another turn there. Wait until the Owner approves or "
                "declines it, or delegate to a new session."
            ),
            blocking_execution_id=blocking_execution_id,
        )
    return WorkerSessionRestartBlock(
        error_code=WORKER_SESSION_STOPPED_BY_OWNER_CODE,
        message=(
            "A person stopped this worker session; an AI cannot restart it. Delegate to a "
            "new session, or the Owner resumes it by talking to the worker session directly."
        ),
        blocking_execution_id=blocking_execution_id,
        stop_actor=explicit_stop_actor(error_info),
    )


def extract_include_process_trace_flag(*, params: dict[str, Any], state: Any | None) -> bool:
    if "include_process_trace" in params:
        return coerce_bool(params.get("include_process_trace"), default=False)

    if state is None:
        return False

    input_data = state.input_data if isinstance(state.input_data, dict) else {}
    metadata = input_data.get("metadata") if isinstance(input_data.get("metadata"), dict) else {}
    delegation = metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {}
    return bool(delegation.get("include_process_trace", False))
