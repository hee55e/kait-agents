"""Personal session response flow helpers."""

from __future__ import annotations

import copy
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import (
    is_non_tool_render_signal_segment_type,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.content import (
    UniversalContent,
    extract_provider_preserved_assistant_content_from_metadata,
    to_content_parts,
)
from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.context.message_timestamps import USER_PROMPT_RUNTIME_SUFFIX, stored_runtime_suffix
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import has_visible_content
from kait_os_main.services.execution.owner_input_attestation import (
    EXPECTED_ACTOR_KIND,
    EXPECTED_ACTOR_ORIGIN,
    EXPECTED_SOURCE,
    OWNER_INPUT_ATTESTATION_METADATA_KEY,
    canonical_persisted_content_digest,
    validate_finalized_owner_input_attestation,
)
from kait_os_main.tools.tool_aliases import canonicalize_tool_name

from ..core import resolve_personal_session_name

logger = logging.getLogger(__name__)

_ATTACHMENT_PARSE_STATUSES = {"completed", "skipped", "error", "failed"}
_MEDIA_ATTACHMENT_MIME_PREFIXES = ("image/", "audio/", "video/")
_MEDIA_ATTACHMENT_FILENAME_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".svg",
    ".mp3",
    ".wav",
    ".ogg",
    ".m4a",
    ".mp4",
    ".mov",
    ".webm",
    ".avi",
)
_RENDERABLE_TOOL_OUTPUT_TYPES = {
    "artifact",
    "image",
    "video",
    "audio",
    "terminal",
    "command",
    "filesystem",
    "corpus",
    "fetch",
}
_RENDERABLE_TOOL_NAMES = {
    "edit_file",
    "write_file",
    "delete_file",
    "move_file",
    "copy_file",
    "terminal",
    "bash",
    "shell",
    "shell_execute",
    "command_run",
    "create_artifact",
    "update_artifact",
    "corpus",
    "ai_profile",
    "google_search",
    "code_execution",
}


def _attachment_value(attachment: Any, *keys: str) -> Any:
    if isinstance(attachment, dict):
        for key in keys:
            value = attachment.get(key)
            if value is not None:
                return value
        return None
    for key in keys:
        value = getattr(attachment, key, None)
        if value is not None:
            return value
    return None


def _is_media_like_attachment(attachment: Any) -> bool:
    mime = str(_attachment_value(attachment, "mime", "mime_type", "content_type") or "").strip().lower()
    if mime.startswith(_MEDIA_ATTACHMENT_MIME_PREFIXES):
        return True

    filename = str(_attachment_value(attachment, "filename", "name", "url") or "").strip().lower()
    return filename.endswith(_MEDIA_ATTACHMENT_FILENAME_SUFFIXES)


def _count_parse_relevant_request_attachments(request_attachments: Any) -> int:
    if not isinstance(request_attachments, list):
        return 0
    return sum(1 for attachment in request_attachments if not _is_media_like_attachment(attachment))


def _normalize_text_token(value: Any) -> str:
    return str(value or "").strip().lower()


def _has_visible_or_structured_payload(value: Any) -> bool:
    if has_visible_content(value):
        return True
    if isinstance(value, dict) and bool(value):
        return True
    return False


def _is_renderable_tool_hint(*, tool_name: str, output_type: str) -> bool:
    normalized_tool_name = canonicalize_tool_name(tool_name)
    if output_type in _RENDERABLE_TOOL_OUTPUT_TYPES:
        return True
    if normalized_tool_name in _RENDERABLE_TOOL_NAMES:
        return True
    return "search" in normalized_tool_name or "fetch" in normalized_tool_name


def _segment_payload_candidates(segment: dict[str, Any]) -> list[Any]:
    return [
        segment.get("content"),
        segment.get("text"),
        segment.get("output"),
        segment.get("result"),
        segment.get("message"),
        segment.get("data"),
    ]


def _has_renderable_response_metadata(response_metadata: dict[str, Any] | None) -> bool:
    if not isinstance(response_metadata, dict):
        return False

    preserved_content = extract_provider_preserved_assistant_content_from_metadata(response_metadata)
    if _has_visible_or_structured_payload(preserved_content):
        return True

    error_text = response_metadata.get("error")
    if isinstance(error_text, str) and error_text.strip():
        return True

    segments = materialize_cognitive_segments_from_metadata(response_metadata)
    if isinstance(segments, list) and segments:
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            if any(_has_visible_or_structured_payload(value) for value in _segment_payload_candidates(segment)):
                return True
            if is_non_tool_render_signal_segment_type(segment.get("type")):
                return True
            if is_tool_call_segment_type(segment.get("type")):
                tool_name = _normalize_text_token(segment.get("tool_name"))
                output_type = _normalize_text_token(segment.get("output_type"))
                if _has_visible_or_structured_payload(segment.get("result")):
                    return True
                if _is_renderable_tool_hint(tool_name=tool_name, output_type=output_type):
                    return True
            if is_tool_result_segment_type(segment.get("type")):
                if _has_visible_or_structured_payload(segment.get("result")):
                    return True
                if _has_visible_or_structured_payload(segment.get("output")):
                    return True

    return False


async def upsert_personal_session_metadata(
    *,
    personal_session,
    request: ConversationTurnRequest,
) -> None:
    session_name = resolve_personal_session_name(request=request)

    await personal_session.upsert_session_metadata(
        ai_instance_id=request.ai_instance_id,
        session_name=session_name,
    )


def _normalize_attachment_parse_results(parsed_attachments: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(parsed_attachments):
        if not isinstance(item, dict):
            continue

        filename_raw = item.get("filename")
        filename = str(filename_raw).strip() if filename_raw else "unknown"
        status_raw = str(item.get("status") or "completed").strip().lower()
        status = status_raw if status_raw in _ATTACHMENT_PARSE_STATUSES else "completed"

        parsed_text_raw = item.get("parsed_text")
        parsed_text = parsed_text_raw if isinstance(parsed_text_raw, str) else ""

        char_count_raw = item.get("char_count")
        if isinstance(char_count_raw, int) and char_count_raw >= 0:
            char_count = char_count_raw
        else:
            char_count = len(parsed_text)

        if status == "completed" and not parsed_text.strip() and char_count <= 0:
            # Non-text media attachments (for example image_url-only prompt parts) can
            # legitimately complete without any parsed text payload. Persisting those
            # as attachment_parse_results later injects meaningless "[No parsed text]"
            # blocks into durable history/context reconstruction. Keep the media owner
            # in attachments/user_input_segments and drop the empty parse-result layer.
            continue
        if status == "skipped" and not parsed_text.strip() and char_count <= 0:
            # "skipped" is a control/diagnostic state, not parsed content. When no text
            # was actually produced, do not mint a durable parse-result owner in saved
            # user metadata/history.
            continue

        entry: dict[str, Any] = {
            "attachment_index": int(item.get("attachment_index")) if isinstance(item.get("attachment_index"), int) else idx,
            "filename": filename,
            "status": status,
            "parsed_text": parsed_text,
            "char_count": char_count,
            "truncated": bool(item.get("truncated", False)),
        }

        url = item.get("url")
        if isinstance(url, str) and url:
            entry["url"] = url

        mime = item.get("mime")
        if isinstance(mime, str) and mime:
            entry["mime"] = mime

        parser_name = item.get("parser") or item.get("parser_used")
        if isinstance(parser_name, str) and parser_name:
            entry["parser"] = parser_name

        error = item.get("error")
        if isinstance(error, str) and error:
            entry["error"] = error

        page_count = item.get("page_count")
        if isinstance(page_count, int) and page_count >= 0:
            entry["page_count"] = page_count

        document_manifest = item.get("document") or item.get("document_manifest")
        if isinstance(document_manifest, dict):
            entry["document"] = copy.deepcopy(document_manifest)
            entry["document_manifest"] = copy.deepcopy(document_manifest)

        warnings = item.get("warnings")
        if isinstance(warnings, list) and warnings:
            entry["warnings"] = copy.deepcopy(warnings)

        materialization_error = item.get("materialization_error")
        if isinstance(materialization_error, dict):
            entry["materialization_error"] = copy.deepcopy(materialization_error)

        normalized.append(entry)
    return normalized


def _build_attachment_parse_result_segment(
    *,
    normalized_results: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "type": "attachment_parse_result",
        "content": copy.deepcopy(normalized_results),
    }


def _merge_attachment_parse_results_into_user_segments(
    *,
    metadata: dict[str, Any],
    normalized_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    parsed attachment 결과를 단일 소스 + 호환 계층에 반영한다.

    - attachment_parse_results: 저장 SSOT
    - user_input_segments/attachment_parse_result: 이력 변환 호환성 유지
    """
    merged = copy.deepcopy(metadata) if isinstance(metadata, dict) else {}
    merged["attachment_parse_results"] = copy.deepcopy(normalized_results)
    parse_result_segment = _build_attachment_parse_result_segment(normalized_results=normalized_results)

    existing_segments = merged.get("user_input_segments")
    next_segments: list[dict[str, Any]] = []
    if isinstance(existing_segments, list):
        for segment in existing_segments:
            if not isinstance(segment, dict):
                continue
            if normalize_segment_type(segment.get("type")) == "attachment_parse_result":
                continue
            # `merged` is already a fresh deepcopy of the caller's metadata, so
            # these segments are exclusively owned here; re-copying them per
            # segment only doubled the isolation cost.
            next_segments.append(segment)

    if normalized_results:
        next_segments.append(parse_result_segment)
    if next_segments:
        merged["user_input_segments"] = next_segments
    else:
        merged.pop("user_input_segments", None)

    return merged


def _user_prompt_runtime_suffix_snapshot(pipeline_state: dict[str, Any] | None) -> dict[str, Any] | None:
    """The turn-start runtime suffix the live wire carried after ``</user_input>``.

    Stored beside the user's own words so the next turn's replay can rebuild the
    same prefix; without it the replayed history diverges at this row and every
    later cached token is lost.
    """
    if not isinstance(pipeline_state, dict):
        return None
    data = pipeline_state.get("execution_input_data")
    if not isinstance(data, dict):
        return None
    message_id = data.get("current_turn_user_message_id")
    parts = stored_runtime_suffix(data, message_id)
    if parts is None or not isinstance(message_id, str) or not message_id.strip():
        return None
    return {"message_id": message_id, "parts": list(parts)}


def build_final_user_message_for_personal_session(
    *,
    request: ConversationTurnRequest,
    pipeline_state: dict[str, Any] | None,
    save_parsed_enabled: bool,
    log: Any,
) -> tuple[UniversalContent, dict[str, Any] | None]:
    """설정(save_parsed_to_history)에 따라 user_message 메타데이터에 parsed attachment 결과를 병합."""
    log.info(f"[ConversationService] save_parsed_to_history setting: {save_parsed_enabled}")
    log.info(
        "[ConversationService] pipeline_state has parsed_attachments: %s",
        bool(pipeline_state and pipeline_state.get("parsed_attachments")),
    )

    final_user_message: UniversalContent = request.user_message
    base_metadata = copy.deepcopy(request.metadata) if isinstance(request.metadata, dict) else {}
    base_metadata.pop(USER_PROMPT_RUNTIME_SUFFIX, None)
    runtime_suffix = _user_prompt_runtime_suffix_snapshot(pipeline_state)
    if runtime_suffix:
        base_metadata[USER_PROMPT_RUNTIME_SUFFIX] = runtime_suffix

    if not save_parsed_enabled:
        log.info("[ConversationService] save_parsed_to_history is disabled, skipping metadata enrichment")
        return final_user_message, (base_metadata or None)

    parsed_attachments = pipeline_state.get("parsed_attachments", []) if pipeline_state else []
    log.info(
        f"[ConversationService] Found {len(parsed_attachments)} parsed attachments in pipeline_state"
    )
    if not parsed_attachments:
        request_attachments = getattr(request, "attachments", None)
        attachment_count = _count_parse_relevant_request_attachments(request_attachments)
        if attachment_count > 0:
            log.warning(
                "[ConversationService] save_parsed_to_history=true with %d parse-relevant request attachments but no parsed_attachments in pipeline_state",
                attachment_count,
            )
        else:
            log.debug(
                "[ConversationService] save_parsed_to_history=true but no parse-relevant request attachments; parsed_attachments skip is expected"
            )
        return final_user_message, (base_metadata or None)

    normalized_results = _normalize_attachment_parse_results(parsed_attachments)
    if not normalized_results:
        return final_user_message, (base_metadata or None)

    enriched_metadata = _merge_attachment_parse_results_into_user_segments(
        metadata=base_metadata,
        normalized_results=normalized_results,
    )
    log.info(
        "[ConversationService] ✅ Saved %d parsed attachment results into user metadata segments",
        len(normalized_results),
    )
    return final_user_message, enriched_metadata


def _check_attested_sender(metadata: dict[str, Any], proof: dict[str, Any]) -> None:
    """Check explicit identity only. A client surface (request_source) is not an ingress source."""
    actor = metadata.get("actor")
    if not (
        isinstance(actor, dict) and actor.get("kind") == EXPECTED_ACTOR_KIND
        and actor.get("origin") == EXPECTED_ACTOR_ORIGIN
        and actor.get("id") == actor.get("account_id") == proof["user_id"]
        and metadata.get("execution_id") == proof["execution_id"]
        and metadata.get("source", EXPECTED_SOURCE) == EXPECTED_SOURCE
    ):
        raise ValueError("Owner-input terminal sender or execution mismatch")


async def persist_or_update_personal_user_message(
    *,
    repo: MessageRepository,
    request: ConversationTurnRequest,
    session_id: UUID,
    final_user_message: UniversalContent,
    final_user_metadata: dict[str, Any] | None,
    has_terminal_processors: bool,
    pending_user_message: dict[str, Any] | None,
    user_uuid,
    strip_parsed_attachment_metadata,
    log: Any,
) -> UUID | None:
    """선저장 사용자 메시지를 갱신하거나, 필요 시 사용자 메시지를 신규 저장."""
    metadata_for_persist = copy.deepcopy(final_user_metadata) if isinstance(final_user_metadata, dict) else {}
    # A response can enrich a committed user row, never issue a new admission.
    key = OWNER_INPUT_ATTESTATION_METADATA_KEY
    metadata_for_persist.pop(key, None)
    content_parts = to_content_parts(final_user_message)
    attachments_metadata = repo._merge_attachment_metadata(
        repo._sanitize_attachments_for_metadata(metadata_for_persist.get("attachments")),
        repo._sanitize_attachments_for_metadata(request.attachments),
        repo._extract_attachments_from_content_parts(content_parts),
    )
    if attachments_metadata:
        metadata_for_persist["attachments"] = attachments_metadata
    user_input_segments = repo._merge_user_input_segments(
        canonical_segments=repo._build_user_input_segments(content_parts, attachments_metadata),
        existing_segments=metadata_for_persist.get("user_input_segments"),
    )
    if user_input_segments:
        metadata_for_persist["user_input_segments"] = user_input_segments

    pending = pending_user_message if isinstance(pending_user_message, dict) else None
    pending_id = pending.get("message_id") if pending and pending.get("session_id") == session_id else None

    proof = None
    if pending and key in pending:
        proof = validate_finalized_owner_input_attestation(pending[key])
        if not (
            pending_id and str(pending_id) == proof["message_id"]
            and request.session_id == session_id and str(session_id) == proof["session_id"]
            and not request.world_session_id and str(user_uuid) == proof["user_id"]
            and str(request.ai_instance_id) == proof["ai_instance_id"]
            and canonical_persisted_content_digest(final_user_message) == proof["content_sha256"]
        ):
            raise ValueError("Owner-input terminal scope or content mismatch")
        _check_attested_sender(request.metadata or {}, proof)
        _check_attested_sender(metadata_for_persist, proof)
        metadata_for_persist[key] = proof

    if pending_id:
        def unchanged(row) -> bool:
            stored = row.message_metadata or {}
            if (row.sender_type != "user" or row.session_id != session_id or row.user_id != user_uuid
                    or row.ai_instance_id != request.ai_instance_id or row.message_id != pending_id):
                raise ValueError("Owner-input terminal row scope mismatch")
            if (key in stored) != (proof is not None) or stored.get(key) != proof:
                raise ValueError("Owner-input terminal receipt does not match message storage")
            if proof is None:
                return True
            _check_attested_sender(stored, proof)
            # A user edit wins. Do not apply stale segments or the original layout
            # to the edited row. Delegation still verifies both durable authorities.
            if canonical_persisted_content_digest(row.content) != proof["content_sha256"]:
                log.info("Skipping terminal enrichment of an edited user message")
                return False
            return True

        await repo.update_message(
            message_id=pending_id,
            content=None if proof is not None else final_user_message,
            metadata=strip_parsed_attachment_metadata(metadata_for_persist),
            if_current=unchanged,
        )
        log.info("✅ Updated pre-saved user message")
        return pending_id

    if has_terminal_processors:
        await repo.save_message(
            session_id=session_id,
            sender_id=user_uuid,
            content=final_user_message,
            sender_type="user",
            ai_instance_id=request.ai_instance_id,
            attachments=request.attachments,
            metadata=strip_parsed_attachment_metadata(metadata_for_persist),
        )
        log.info("✅ User message saved")

    return None

async def upsert_personal_terminal_assistant_message(
    *,
    repo: MessageRepository,
    terminal_index: int,
    session_id: UUID,
    user_uuid,
    ai_instance_id: UUID,
    assistant_output: UniversalContent | str | None,
    processor_snapshot: dict[str, Any],
    tool_calls_for_db: list[dict[str, Any]] | None,
    response_metadata: dict[str, Any] | None,
    canonical_turn_transcript: list[dict[str, Any]] | None = None,
    processing_time_ms: int = 0,
    current_assistant_message_id: UUID | None = None,
    message_id_override: UUID | None = None,
    projection_coverage_receipts: list[dict[str, Any]] | None = None,
) -> tuple[UUID | None, UUID | None]:
    """개인 세션 터미널 assistant 메시지를 upsert하고 첫 메시지 ID를 트래킹한다."""
    has_output = has_visible_content(assistant_output)
    has_renderable_meta = _has_renderable_response_metadata(response_metadata)
    has_renderable_transcript = isinstance(canonical_turn_transcript, list) and len(canonical_turn_transcript) > 0

    # 핵심: 프론트에서 실질적으로 렌더 불가능한 메타만 있는 assistant 메시지는 저장하지 않는다.
    if not has_output and not has_renderable_meta and not has_renderable_transcript:
        seg_count = 0
        if isinstance(response_metadata, dict):
            seg_count = len(materialize_cognitive_segments_from_metadata(response_metadata))
        logger.warning(
            "[PersonalResponseFlow] Skip assistant upsert: no renderable output/metadata "
            "(terminal_index=%s, content_type=%s, seg_count=%s, transcript_count=%s, metadata_keys=%s)",
            terminal_index,
            type(assistant_output).__name__,
            seg_count,
            len(canonical_turn_transcript) if isinstance(canonical_turn_transcript, list) else 0,
            sorted(list(response_metadata.keys())) if isinstance(response_metadata, dict) else [],
        )
        return None, current_assistant_message_id

    current_msg_id = current_assistant_message_id if terminal_index == 0 else message_id_override
    saved_id = await repo.upsert_assistant_message(
        session_id=session_id,
        user_id=user_uuid,
        ai_instance_id=ai_instance_id,
        message_id=current_msg_id,
        content=assistant_output,
        tool_calls=tool_calls_for_db if tool_calls_for_db else None,
        ai_metadata=response_metadata,
        canonical_turn_transcript=canonical_turn_transcript,
        processing_time_ms=processing_time_ms,
        ledger_owner_path="personal_flow.terminal_response",
        projection_coverage_receipts=projection_coverage_receipts,
        refresh_session_turn_search_projection=True,
    )
    next_current_id = current_assistant_message_id
    if terminal_index == 0:
        next_current_id = saved_id
    return saved_id, next_current_id
