"""Authoritative lifecycle owner for delegated Parent-session snapshots.

A snapshot-bearing worker execution remains a separate execution/session artifact.
The nullable relational locator on ``ExecutionState`` only lets the Parent history
privacy owner find every durable copy.  This module serializes producers,
deletions, and persistent whole-JSON writers on the canonical Parent-session
transaction mutex and never commits or publishes external events itself.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from datetime import UTC, datetime
from collections.abc import Mapping
from typing import Any, Awaitable, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.common.content import ensure_ucf, to_content_parts
from kait_os_main.core.common.history_compaction import (
    is_completed_session_compaction_summary_entry,
)
from kait_os_main.core.common.message_actor import is_non_final_actor_boundary_metadata
from kait_os_main.core.common.payload_sanitizer import sanitize_text_payload
from kait_os_main.core.common.session_compaction_summary_prompt import (
    normalize_compaction_summary_body_text,
)
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.services.execution.session_continuation_admission import (
    lock_session_continuation_scope,
)


PARENT_SESSION_SNAPSHOT_CONTRACT = "kait.parent_session_snapshot"
PARENT_SESSION_SNAPSHOT_VERSION = 1
PARENT_SESSION_SNAPSHOT_INPUT_KEY = "parent_session_snapshot"
PARENT_SESSION_SNAPSHOT_PRESENT = "present"
PARENT_SESSION_SNAPSHOT_SCRUBBED = "scrubbed"
PARENT_SESSION_SNAPSHOT_SCRUB_REASON = "parent_conversation_history_deleted"
DELEGATION_SOURCE = "agent_delegate_tool"

PARENT_SESSION_SNAPSHOT_BODY_ENTRIES_KEY = "entries"
PARENT_SESSION_SNAPSHOT_PROFILE_DELEGATION = "delegation"
PARENT_SESSION_SNAPSHOT_PROFILE_WORKER = "worker"
PARENT_SESSION_SNAPSHOT_ENTRY_TOOL_EXCHANGE = "tool_exchange"
PARENT_SESSION_SNAPSHOT_ENTRY_OWNER_TEXT = "owner_visible_text"
PARENT_SESSION_SNAPSHOT_ENTRY_PARENT_AI_TEXT = "parent_ai_visible_text"
PARENT_SESSION_SNAPSHOT_ENTRY_COMPACTION_SUMMARY = "completed_compaction_summary"
PARENT_SESSION_SNAPSHOT_MAX_HISTORY_ROWS = 256
PARENT_SESSION_SNAPSHOT_MAX_ENTRIES = 256
PARENT_SESSION_SNAPSHOT_MAX_ENTRY_TEXT_CHARS = 24_000
PARENT_SESSION_SNAPSHOT_MAX_TOTAL_TEXT_CHARS = 128_000

ParentSessionSnapshotHistoryLoader = Callable[..., Awaitable[list[dict[str, Any]]]]
_EXECUTION_NOT_FOUND = object()
_SNAPSHOT_DATA_URL_RE = re.compile(
    r"data:[^\s,;]+(?:;[^\s,]+)*;base64,[A-Za-z0-9+/=\r\n]+",
    flags=re.IGNORECASE,
)


class ParentSessionSnapshotLifecycleError(RuntimeError):
    """Fail-closed lifecycle/schema violation for a locator-bearing execution."""


@dataclass(frozen=True, slots=True)
class ParentSessionSnapshotScrubReport:
    candidate_count: int
    scrubbed_count: int
    idempotent_count: int


def _coerce_uuid(value: Any, *, field: str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ParentSessionSnapshotLifecycleError(f"{field} must be a UUID") from exc


def _dialect_name(db: AsyncSession) -> str:
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()


def _for_update_on_postgresql(statement, db: AsyncSession):
    if _dialect_name(db) in {"postgresql", "postgres"}:
        return statement.with_for_update()
    return statement


def _utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ParentSessionSnapshotLifecycleError("scrubbed_at must be timezone-aware")
    return value.astimezone(UTC)


def _utc_iso(value: datetime) -> str:
    return _utc_timestamp(value).isoformat().replace("+00:00", "Z")


def _extract_text_only(value: Any) -> str:
    chunks: list[str] = []
    for part in to_content_parts(ensure_ucf(value)):
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        text = part.get("text")
        if isinstance(text, str) and text:
            chunks.append(text)
    return "\n".join(chunks).strip()


def _content_contains_prohibited_parts(value: Any) -> bool:
    for part in to_content_parts(ensure_ucf(value)):
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type and part_type != "text":
            return True
    return False


def _sanitize_snapshot_text(value: Any, *, max_chars: int | None) -> str:
    from kait_os_main.utils.logger import redact_sensitive_text

    text = _SNAPSHOT_DATA_URL_RE.sub("[data-url omitted]", str(value or ""))
    text = redact_sensitive_text(text)
    return sanitize_text_payload(
        text,
        max_len=max_chars,
    ).strip()


def _normalized_history_metadata(row: dict[str, Any]) -> dict[str, Any]:
    metadata = row.get("message_metadata")
    if not isinstance(metadata, dict):
        metadata = row.get("metadata")
    normalized = dict(metadata) if isinstance(metadata, dict) else {}
    if not str(normalized.get("source") or "").strip():
        request_source = str(normalized.get("request_source") or "").strip()
        if request_source:
            normalized["source"] = request_source
    return normalized


def _metadata_excludes_snapshot_text(metadata: dict[str, Any]) -> bool:
    if is_non_final_actor_boundary_metadata(metadata):
        return True
    return bool(
        metadata.get("kait_runtime_internal")
        or metadata.get("exclude_from_final_context")
        or metadata.get("exclude_from_canonical_turn_transcript")
        or metadata.get("user_visible_projection") is False
        or str(metadata.get("visibility") or "").strip().lower() == "model_context"
        or metadata.get("is_meta") is True
        or metadata.get("synthetic") is True
    )


def _owner_history_row_is_disclosable(metadata: dict[str, Any]) -> bool:
    if _metadata_excludes_snapshot_text(metadata):
        return False
    actor = metadata.get("actor")
    if not isinstance(actor, dict):
        actor = metadata.get("ingress_actor")
    if not isinstance(actor, dict):
        return True
    actor_kind = str(actor.get("kind") or actor.get("type") or "").strip().lower()
    actor_origin = str(actor.get("origin") or "").strip().lower()
    if actor_kind and actor_kind != "owner_user":
        return False
    if actor_kind == "owner_user" and actor_origin and actor_origin != "human_input":
        return False
    return True


def _row_signature(row: dict[str, Any]) -> tuple:
    """Identity of a history row for de-duplication across durable/live sources."""
    role = str(row.get("role") or row.get("sender_type") or "").strip().lower()
    calls = row.get("tool_calls")
    call_ids: tuple = ()
    if isinstance(calls, list):
        call_ids = tuple(
            str(call.get("id") or call.get("tool_call_id") or "")
            for call in calls
            if isinstance(call, dict)
        )
    return (role, str(row.get("tool_call_id") or ""), call_ids, _extract_text_only(row.get("content"))[:512])


def _compose_with_current_turn(
    history_rows: list[dict[str, Any]],
    current_turn_rows: list[dict[str, Any]],
    *,
    omit: Any,
) -> list[dict[str, Any]]:
    """Durable rows + the live turn's rows, without duplicates or forged completions.

    The live list normally starts with a projection of the same durable history,
    so identical rows are dropped; what survives is this turn's content that no
    durable row carries yet. A tool call whose result has not landed is still
    IN FLIGHT (the spawn call itself is the obvious case): it is removed from the
    inherited assistant row and receipted, never presented as completed.
    """
    seen = {_row_signature(row) for row in history_rows if isinstance(row, dict)}
    composed: list[dict[str, Any]] = list(history_rows)
    live: list[dict[str, Any]] = []
    for row in current_turn_rows:
        if not isinstance(row, dict):
            continue
        signature = _row_signature(row)
        if signature in seen:
            continue
        seen.add(signature)
        live.append(row)

    settled_call_ids: set[str] = set()
    for row in composed + live:
        if not isinstance(row, dict):
            continue
        call_id = str(row.get("tool_call_id") or "").strip()
        if call_id and str(row.get("role") or "").strip().lower() == "tool":
            settled_call_ids.add(call_id)

    for row in live:
        calls = row.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            composed.append(row)
            continue
        settled = [
            call
            for call in calls
            if isinstance(call, dict) and str(call.get("id") or call.get("tool_call_id") or "") in settled_call_ids
        ]
        pending = len(calls) - len(settled)
        for _ in range(pending):
            omit("pending_tool_call_omitted")
        if settled:
            composed.append({**row, "tool_calls": settled})
        elif _extract_text_only(row.get("content")).strip():
            # Keep what the parent actually said this turn, without its
            # unfinished calls.
            composed.append({key: value for key, value in row.items() if key != "tool_calls"})
    return composed


def build_parent_session_snapshot_body(
    history_rows: list[dict[str, Any]],
    *,
    max_entries: int = PARENT_SESSION_SNAPSHOT_MAX_ENTRIES,
    max_entry_text_chars: int = PARENT_SESSION_SNAPSHOT_MAX_ENTRY_TEXT_CHARS,
    max_total_text_chars: int = PARENT_SESSION_SNAPSHOT_MAX_TOTAL_TEXT_CHARS,
    profile: str = PARENT_SESSION_SNAPSHOT_PROFILE_DELEGATION,
    current_turn_rows: list[dict[str, Any]] | None = None,
    current_turn_status: str | None = None,
) -> dict[str, Any]:
    """Project durable Parent history through the snapshot disclosure allowlist.

    ``profile`` selects the disclosure profile without weakening the default:
      - ``delegation`` (default): owner text, Parent-AI text, completed
        compaction summaries only (unchanged AI Network policy).
      - ``worker`` (same-AI subagent fork): additionally keeps the Parent's tool
        exchanges (tool calls and results) as ``tool_exchange`` entries. Private
        reasoning, encrypted content, credential-shaped text, system prompts and
        non-text UCF parts still never enter the snapshot; every omission is
        counted in ``omissions`` so nothing is dropped silently.

    Only owner-visible text, Parent-AI-visible text, and runtime-verified completed
    compaction summaries survive.  System prompts, reasoning, tools/results,
    runtime metadata, attachments, multimodal parts, and credential-shaped text do
    not enter the durable snapshot body.
    """

    max_entries = max(1, int(max_entries))
    max_entry_text_chars = max(1, int(max_entry_text_chars))
    max_total_text_chars = max(1, int(max_total_text_chars))

    if profile not in {PARENT_SESSION_SNAPSHOT_PROFILE_DELEGATION, PARENT_SESSION_SNAPSHOT_PROFILE_WORKER}:
        raise ParentSessionSnapshotLifecycleError(f"unknown Parent-session snapshot profile: {profile!r}")
    omissions: dict[str, int] = {}

    def _omit(reason: str) -> None:
        omissions[reason] = omissions.get(reason, 0) + 1

    if profile == PARENT_SESSION_SNAPSHOT_PROFILE_WORKER and current_turn_status not in (None, "", "present"):
        # The caller's live turn could not be obtained for THIS occurrence
        # (no live loop published it, the payload was malformed, or it belonged
        # to another execution). The worker is forking from durable rows only:
        # that is a real loss of the parent's current context and is stated
        # here so finality can refuse to call the turn complete.
        _omit(f"current_turn_unavailable:{current_turn_status}")
        _omit("current_turn_unavailable")
    if current_turn_rows:
        if profile != PARENT_SESSION_SNAPSHOT_PROFILE_WORKER:
            # AI Network delegation keeps its default disclosure: only durable,
            # completed Parent history. The live turn is a same-AI worker affordance.
            _omit("current_turn_not_disclosed")
        else:
            history_rows = _compose_with_current_turn(history_rows, current_turn_rows, omit=_omit)

    candidates: list[tuple[int, dict[str, Any], int]] = []
    for index, row in enumerate(history_rows):
        if not isinstance(row, dict):
            _omit("malformed_row")
            continue
        role = str(row.get("role") or row.get("sender_type") or "").strip().lower()
        if role == "ai":
            role = "assistant"
        metadata = _normalized_history_metadata(row)
        attachments: list[dict[str, Any]] = []
        if _content_contains_prohibited_parts(row.get("content")):
            if profile != PARENT_SESSION_SNAPSHOT_PROFILE_WORKER:
                _omit("prohibited_parts")
                continue
            # Worker profile: keep the text and REFERENCE attachments (URL/asset
            # ids); inline bytes/data URLs and unsupported part types are
            # omitted with a receipt, never smuggled as text.
            attachments, dropped = _project_reference_attachments(row.get("content"))
            for reason, count in dropped.items():
                omissions[reason] = omissions.get(reason, 0) + count
        if row.get("tool_calls") or row.get("tool_call_id") or role == "tool":
            # A tool-role row without its call id is still a tool exchange: it
            # is receipted as identity-missing (worker) or not disclosed
            # (delegation), never mistaken for owner/assistant text.
            if profile != PARENT_SESSION_SNAPSHOT_PROFILE_WORKER:
                _omit("tool_exchange_not_disclosed")
                continue
            if _metadata_excludes_snapshot_text(metadata):
                _omit("tool_exchange_private")
                continue
            entry, safe_chars, kept_chars = _project_tool_exchange_entry(
                row, max_entry_text_chars=max_entry_text_chars, omit=_omit
            )
            if entry is None:
                continue
            candidates.append((index, entry, safe_chars, kept_chars))
            continue

        if is_completed_session_compaction_summary_entry(row):
            raw_text = _extract_text_only(row.get("content"))
            raw_candidate_text = normalize_compaction_summary_body_text(raw_text)
            entry_kind = PARENT_SESSION_SNAPSHOT_ENTRY_COMPACTION_SUMMARY
            entry_role = "user"
        elif role == "user":
            if not _owner_history_row_is_disclosable(metadata):
                continue
            raw_candidate_text = _extract_text_only(row.get("content"))
            entry_kind = PARENT_SESSION_SNAPSHOT_ENTRY_OWNER_TEXT
            entry_role = role
        elif role == "assistant":
            if _metadata_excludes_snapshot_text(metadata):
                continue
            raw_candidate_text = _extract_text_only(row.get("content"))
            entry_kind = PARENT_SESSION_SNAPSHOT_ENTRY_PARENT_AI_TEXT
            entry_role = role
        else:
            _omit("undisclosed_role")
            continue

        safe_text = _sanitize_snapshot_text(raw_candidate_text, max_chars=None)
        if not safe_text and not attachments:
            _omit("empty_text")
            continue
        text = _sanitize_snapshot_text(
            safe_text,
            max_chars=max_entry_text_chars,
        )
        if not text and not attachments:
            _omit("empty_text")
            continue
        if len(text) < len(safe_text):
            _omit("entry_text_truncated")
        entry: dict[str, Any] = {"kind": entry_kind, "role": entry_role, "text": text}
        if attachments:
            entry["attachments"] = attachments
        candidates.append((index, entry, len(safe_text), len(text)))

    latest_summary = next(
        (
            candidate
            for candidate in reversed(candidates)
            if candidate[1]["kind"] == PARENT_SESSION_SNAPSHOT_ENTRY_COMPACTION_SUMMARY
        ),
        None,
    )
    selected: list[tuple[int, dict[str, Any], int, int]] = []
    selected_indexes: set[int] = set()
    used_text_chars = 0
    if latest_summary is not None:
        summary_chars = latest_summary[3]
        if summary_chars <= max_total_text_chars:
            selected.append(latest_summary)
            selected_indexes.add(latest_summary[0])
            used_text_chars += summary_chars

    for candidate in reversed(candidates):
        index, entry, _safe_chars, kept_chars = candidate
        if index in selected_indexes:
            continue
        if len(selected) >= max_entries:
            break
        # The budget charges the SERIALIZED entry (text + tool arguments).
        if used_text_chars + kept_chars > max_total_text_chars:
            continue
        selected.append(candidate)
        selected_indexes.add(index)
        used_text_chars += kept_chars

    # Tool exchanges are atomic call/result groups: a call whose result did
    # not fit, or a result whose call did not fit, is dropped as a whole so
    # the consumer never emits an unpaired call or result on the wire.
    call_ids_by_index: dict[int, set[str]] = {}
    result_call_by_index: dict[int, str] = {}
    for index, entry, _safe, _kept in candidates:
        if entry.get("kind") != PARENT_SESSION_SNAPSHOT_ENTRY_TOOL_EXCHANGE:
            continue
        if entry.get("tool_calls"):
            call_ids_by_index[index] = {str(call["id"]) for call in entry["tool_calls"]}
        elif entry.get("tool_call_id"):
            result_call_by_index[index] = str(entry["tool_call_id"])
    results_by_call: dict[str, list[int]] = {}
    for index, call_id in result_call_by_index.items():
        results_by_call.setdefault(call_id, []).append(index)
    unpaired_indexes: set[int] = set()
    changed = True
    while changed:
        changed = False
        selected_calls = {call_id for index in selected_indexes for call_id in call_ids_by_index.get(index, set())}
        for index, call_id in list(result_call_by_index.items()):
            if index in selected_indexes and call_id not in selected_calls:
                selected_indexes.discard(index)
                unpaired_indexes.add(index)
                changed = True
        for index, call_ids in list(call_ids_by_index.items()):
            if index not in selected_indexes:
                continue
            for call_id in call_ids:
                result_indexes = results_by_call.get(call_id, [])
                if result_indexes and not any(result_index in selected_indexes for result_index in result_indexes):
                    selected_indexes.discard(index)
                    unpaired_indexes.add(index)
                    changed = True
                    break
    selected = [candidate for candidate in selected if candidate[0] in selected_indexes]
    if unpaired_indexes:
        omissions["tool_exchange_unpaired_dropped"] = len(unpaired_indexes)

    selected.sort(key=lambda item: item[0])
    # Budget accounting excludes pairing drops (receipted above as disclosure omissions).
    omitted_entries = len(candidates) - len(selected) - len(unpaired_indexes)
    omitted_text_chars = sum(
        max(0, safe_chars - kept_chars) if index in selected_indexes else safe_chars
        for index, _entry, safe_chars, kept_chars in candidates
        if index not in unpaired_indexes
    )
    if omitted_entries:
        omissions["budget_dropped_entries"] = omitted_entries
    return {
        PARENT_SESSION_SNAPSHOT_BODY_ENTRIES_KEY: [
            deepcopy(entry) for _index, entry, _safe_chars, _kept_chars in selected
        ],
        "profile": profile,
        "omissions": omissions,
        "truncation": {
            # Budget truncation only; disclosure omissions are receipted separately.
            "applied": bool(omitted_entries or omitted_text_chars),
            "omitted_entries": omitted_entries,
            "omitted_text_chars": omitted_text_chars,
            "limits": {
                "max_entries": max_entries,
                "max_entry_text_chars": max_entry_text_chars,
                "max_total_text_chars": max_total_text_chars,
            },
        },
    }


PARENT_SESSION_SNAPSHOT_MAX_ATTACHMENTS_PER_ENTRY = 8
# Canonical UCF part types a forked worker can actually be handed (ContentPartType):
# images and files travel as content parts to the provider; audio/video are asset
# references the model cannot consume, so they are REFUSED with a receipt instead
# of being passed off as delivered context.
_ATTACHMENT_IMAGE_PART_TYPES = frozenset({"image", "image_url", "input_image"})
_ATTACHMENT_FILE_PART_TYPES = frozenset({"file", "document", "input_file"})
_ATTACHMENT_UNDELIVERABLE_PART_TYPES = frozenset({"audio", "input_audio", "video"})
_ATTACHMENT_PART_TYPES = _ATTACHMENT_IMAGE_PART_TYPES | _ATTACHMENT_FILE_PART_TYPES


def _attachment_reference(part: dict[str, Any]) -> str | None:
    """A non-inline reference of a multimodal part (URL, asset/file id); None for inline data."""
    candidates: list[Any] = [part.get("url"), part.get("uri"), part.get("file_id"), part.get("asset_id"), part.get("ref")]
    nested = part.get("image_url")
    if isinstance(nested, dict):
        candidates.append(nested.get("url"))
    elif isinstance(nested, str):
        candidates.append(nested)
    source = part.get("source")
    if isinstance(source, dict):
        candidates.extend([source.get("url"), source.get("file_id")])
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text:
            continue
        if text.lower().startswith("data:") or len(text) > 2048:
            return None
        return text
    return None


def _project_reference_attachments(content: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
    attachments: list[dict[str, Any]] = []
    dropped: dict[str, int] = {}

    def _drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    for part in to_content_parts(ensure_ucf(content)):
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if not part_type or part_type == "text":
            continue
        if part_type in _ATTACHMENT_UNDELIVERABLE_PART_TYPES:
            # No canonical content part can hand this to the worker's model.
            _drop(f"unsupported_media_omitted:{part_type}")
            _drop("unsupported_media_omitted")
            continue
        if part_type not in _ATTACHMENT_PART_TYPES:
            _drop("attachment_type_omitted")
            continue
        reference = _attachment_reference(part)
        if reference is None:
            _drop("attachment_inline_omitted")
            continue
        if len(attachments) >= PARENT_SESSION_SNAPSHOT_MAX_ATTACHMENTS_PER_ENTRY:
            _drop("attachment_budget_omitted")
            continue
        is_image = part_type in _ATTACHMENT_IMAGE_PART_TYPES
        entry = {
            "type": "image" if is_image else "file",
            "ref": reference,
            # Both travel as canonical UCF content parts; the provider formatter
            # owns any provider-specific downgrade of a file media type.
            "wire": "ucf_image_url" if is_image else "ucf_file",
        }
        name = part.get("name") or part.get("filename")
        if isinstance(name, str) and name.strip():
            entry["name"] = _sanitize_snapshot_text(name, max_chars=200)
        mime = part.get("mime_type") or part.get("media_type")
        if isinstance(mime, str) and mime.strip():
            entry["mime_type"] = mime.strip()[:100]
        attachments.append(entry)
    return attachments, dropped


def _project_tool_exchange_entry(
    row: dict[str, Any],
    *,
    max_entry_text_chars: int,
    omit: Any,
) -> tuple[dict[str, Any] | None, int]:
    """Canonical tool exchange entry: call identity + arguments, or result bound to its call id.

    Identity is never guessed: a call without id/name or a result without its
    tool_call_id is omitted with a receipt, so the consumer can pair exactly.
    """
    import json as _json

    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        calls: list[dict[str, Any]] = []
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(call.get("name") or call.get("tool_name") or function.get("name") or "").strip()
            call_id = str(call.get("id") or call.get("tool_call_id") or "").strip()
            if not call_id or not name:
                omit("tool_call_identity_missing")
                continue
            if call.get("args") is not None:
                args = call.get("args")
            elif call.get("arguments") is not None:
                args = call.get("arguments")
            else:
                args = function.get("arguments")
            try:
                args_text = args if isinstance(args, str) else _json.dumps(args if args is not None else {}, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                args_text = str(args)
            safe_args = _sanitize_snapshot_text(args_text, max_chars=None)
            safe_chars_total = len(safe_args)
            if len(safe_args) > max_entry_text_chars or safe_args != args_text.strip():
                # Arguments are never cut mid-JSON: an over-budget or
                # redacted payload becomes a VALID structured redaction.
                bounded_args = _json.dumps(
                    {"_omitted": {"reason": "arguments_omitted", "chars": len(args_text)}}, sort_keys=True
                )
                omit("tool_call_arguments_omitted")
            else:
                bounded_args = safe_args
            calls.append({"id": call_id, "name": name, "arguments": bounded_args, "_safe_chars": safe_chars_total})
        if not calls:
            omit("tool_exchange_empty")
            return None, 0, 0
        safe_text = _sanitize_snapshot_text(_extract_text_only(row.get("content")), max_chars=None)
        text = _sanitize_snapshot_text(safe_text, max_chars=max_entry_text_chars)
        if len(text) < len(safe_text):
            omit("tool_exchange_text_truncated")
        safe_chars = len(safe_text) + sum(int(call.pop("_safe_chars")) for call in calls)
        kept_chars = len(text) + sum(len(call["arguments"]) for call in calls)
        return {"kind": PARENT_SESSION_SNAPSHOT_ENTRY_TOOL_EXCHANGE, "role": "assistant", "text": text, "tool_calls": calls}, safe_chars, kept_chars
    tool_call_id = str(row.get("tool_call_id") or "").strip()
    if not tool_call_id:
        omit("tool_result_identity_missing")
        return None, 0, 0
    result_text = _sanitize_snapshot_text(_extract_text_only(row.get("content")), max_chars=None)
    bounded = _sanitize_snapshot_text(result_text, max_chars=max_entry_text_chars)
    if len(bounded) < len(result_text):
        omit("tool_exchange_text_truncated")
    name = str(row.get("name") or row.get("tool_name") or "").strip()
    return {
        "kind": PARENT_SESSION_SNAPSHOT_ENTRY_TOOL_EXCHANGE,
        "role": "tool",
        "tool_call_id": tool_call_id,
        "name": name,
        "text": bounded,
    }, len(result_text), len(bounded)


def _render_tool_exchange_text(row: dict[str, Any]) -> str:
    """Text projection of one tool exchange row (call or result) for the worker profile."""
    import json as _json

    tool_calls = row.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        rendered: list[str] = []
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(call.get("name") or function.get("name") or "").strip()
            args = call.get("args") if call.get("args") is not None else function.get("arguments")
            try:
                args_text = args if isinstance(args, str) else _json.dumps(args, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                args_text = str(args)
            rendered.append(f"[tool_call {name}] {args_text}")
        prefix = _extract_text_only(row.get("content"))
        return "\n".join(([prefix] if prefix else []) + rendered)
    result_text = _extract_text_only(row.get("content"))
    label = str(row.get("name") or row.get("tool_name") or row.get("tool_call_id") or "").strip()
    return f"[tool_result {label}] {result_text}".strip()


def build_parent_session_snapshot_envelope(
    *,
    parent_session_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    parent_session_id = _coerce_uuid(parent_session_id, field="parent_session_id")
    required_body_keys = {PARENT_SESSION_SNAPSHOT_BODY_ENTRIES_KEY, "truncation"}
    optional_body_keys = {"profile", "omissions", "boundary"}
    if not required_body_keys <= set(body) or set(body) - required_body_keys - optional_body_keys:
        raise ParentSessionSnapshotLifecycleError(
            "Parent-session snapshot body is noncanonical"
        )
    if not isinstance(body.get(PARENT_SESSION_SNAPSHOT_BODY_ENTRIES_KEY), list):
        raise ParentSessionSnapshotLifecycleError(
            "Parent-session snapshot entries are noncanonical"
        )
    truncation = body.get("truncation")
    if not isinstance(truncation, dict) or set(truncation) != {
        "applied",
        "omitted_entries",
        "omitted_text_chars",
        "limits",
    }:
        raise ParentSessionSnapshotLifecycleError(
            "Parent-session snapshot truncation receipt is noncanonical"
        )
    return {
        "contract": PARENT_SESSION_SNAPSHOT_CONTRACT,
        "version": PARENT_SESSION_SNAPSHOT_VERSION,
        "state": PARENT_SESSION_SNAPSHOT_PRESENT,
        "lineage": {"parent_session_id": str(parent_session_id)},
        "body": deepcopy(body),
    }


async def _load_parent_session_history_after_lock(
    *,
    db: AsyncSession,
    parent_session_id: UUID,
    include_multimodal: bool = False,
) -> list[dict[str, Any]]:
    from kait_os_main.core.common.repositories.message_repository import MessageRepository

    repository = MessageRepository(db)
    return await repository.get_session_model_context_history_window(
        parent_session_id,
        include_multimodal=include_multimodal,
        allow_full_history_fallback=False,
        fallback_message_limit=PARENT_SESSION_SNAPSHOT_MAX_HISTORY_ROWS,
    )


async def capture_parent_session_snapshot_for_delegation(
    db: AsyncSession,
    *,
    user_id: UUID,
    parent_session_id: UUID,
    parent_ai_instance_id: UUID,
    load_history_fn: ParentSessionSnapshotHistoryLoader | None = None,
    profile: str = PARENT_SESSION_SNAPSHOT_PROFILE_DELEGATION,
    boundary: Mapping[str, Any] | None = None,
    current_turn_rows: list[dict[str, Any]] | None = None,
    current_turn_status: str | None = None,
) -> dict[str, Any]:
    """Lock the Parent scope, recapture durable history, and build one envelope.

    ``boundary`` (worker profile) records the exact Parent turn the fork was
    taken from: the calling execution/tool call plus capture time and the
    number of durable rows seen, so the child can state where its inherited
    context ends (the Parent's in-progress assistant output is never part of it).

    The caller must insert the worker root with this envelope and the relational
    locator in the same transaction before committing.  History observed before
    this helper acquires the Parent mutex is never accepted as snapshot input.
    """

    user_id = _coerce_uuid(user_id, field="user_id")
    parent_session_id = _coerce_uuid(parent_session_id, field="parent_session_id")
    parent_ai_instance_id = _coerce_uuid(
        parent_ai_instance_id,
        field="parent_ai_instance_id",
    )
    await lock_parent_session_snapshot_scope(
        db,
        user_id=user_id,
        parent_session_id=parent_session_id,
        parent_ai_instance_id=parent_ai_instance_id,
    )
    if load_history_fn is not None:
        loader = load_history_fn
    else:
        import functools

        loader = functools.partial(
            _load_parent_session_history_after_lock,
            include_multimodal=profile == PARENT_SESSION_SNAPSHOT_PROFILE_WORKER,
        )
    history_rows = await loader(
        db=db,
        parent_session_id=parent_session_id,
    )
    if not isinstance(history_rows, list):
        raise ParentSessionSnapshotLifecycleError(
            "Parent-session snapshot history loader returned a non-list payload"
        )
    body = build_parent_session_snapshot_body(
        history_rows,
        profile=profile,
        current_turn_rows=current_turn_rows,
        current_turn_status=current_turn_status,
    )
    if profile == PARENT_SESSION_SNAPSHOT_PROFILE_WORKER:
        body["boundary"] = {
            "captured_at": datetime.now(UTC).isoformat(),
            "history_rows": len(history_rows),
            # What the snapshot IS: the Parent's durable rows re-read under the
            # lock, composed with the caller's live model-visible turn at the
            # spawn occurrence. Frozen here: a resumed/restarted worker replays
            # this envelope and never sees later Parent history.
            "basis": (
                "durable_after_lock+live_current_turn"
                if current_turn_rows
                else "latest_durable_rows_after_lock"
            ),
            "current_turn_rows": len(current_turn_rows or []),
            "current_turn_status": current_turn_status or "present",
            **{str(key): value for key, value in dict(boundary or {}).items()},
        }
    return build_parent_session_snapshot_envelope(
        parent_session_id=parent_session_id,
        body=body,
    )


def build_parent_session_snapshot_tombstone(
    *,
    parent_session_id: UUID,
    scrubbed_at: datetime,
) -> dict[str, Any]:
    """Build the only durable scrubbed envelope accepted by this lifecycle."""

    return {
        "contract": PARENT_SESSION_SNAPSHOT_CONTRACT,
        "version": PARENT_SESSION_SNAPSHOT_VERSION,
        "state": PARENT_SESSION_SNAPSHOT_SCRUBBED,
        "lineage": {"parent_session_id": str(parent_session_id)},
        "scrub": {
            "reason": PARENT_SESSION_SNAPSHOT_SCRUB_REASON,
            "scrubbed_at": _utc_iso(scrubbed_at),
        },
    }


def _is_canonical_tombstone(envelope: dict[str, Any], *, parent_session_id: UUID) -> bool:
    if set(envelope) != {"contract", "version", "state", "lineage", "scrub"}:
        return False
    lineage = envelope.get("lineage")
    scrub = envelope.get("scrub")
    if not isinstance(lineage, dict) or set(lineage) != {"parent_session_id"}:
        return False
    if not isinstance(scrub, dict) or set(scrub) != {"reason", "scrubbed_at"}:
        return False
    if lineage.get("parent_session_id") != str(parent_session_id):
        return False
    if scrub.get("reason") != PARENT_SESSION_SNAPSHOT_SCRUB_REASON:
        return False
    scrubbed_at = scrub.get("scrubbed_at")
    if not isinstance(scrubbed_at, str) or not scrubbed_at.endswith("Z"):
        return False
    try:
        parsed = datetime.fromisoformat(scrubbed_at[:-1] + "+00:00")
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() == UTC.utcoffset(parsed)


def validate_parent_session_snapshot_input_data(
    state: ExecutionState,
    *,
    parent_session_id: UUID,
) -> tuple[dict[str, Any], str]:
    """Validate relational, delegation, and envelope lineage as one invariant."""

    locator = _coerce_uuid(
        getattr(state, "parent_snapshot_session_id", None),
        field="ExecutionState.parent_snapshot_session_id",
    )
    if locator != parent_session_id:
        raise ParentSessionSnapshotLifecycleError(
            "Parent snapshot relational locator does not match the lifecycle scope"
        )

    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict):
        raise ParentSessionSnapshotLifecycleError("locator-bearing execution input_data must be an object")

    metadata = input_data.get("metadata")
    # Two trusted lineage owners may bear the locator: a delegated worker root
    # (metadata.delegation) and a forked subagent worker (server-owned worker
    # contract). Both are validated against the same Parent scope; neither may
    # spoof the other.
    from kait_os_main.core.agents.worker_contract import (
        SubagentWorkerContractError,
        extract_worker_contract_from_input_data,
    )

    try:
        worker_contract = extract_worker_contract_from_input_data(input_data)
    except SubagentWorkerContractError as exc:
        raise ParentSessionSnapshotLifecycleError(f"subagent worker lineage is malformed: {exc}") from exc
    if worker_contract is not None:
        if not worker_contract.fork_context:
            raise ParentSessionSnapshotLifecycleError("locator-bearing subagent worker must declare fork_context")
        if _coerce_uuid(worker_contract.parent_session_id, field="subagent_worker.parent_session_id") != parent_session_id:
            raise ParentSessionSnapshotLifecycleError("subagent worker Parent-session lineage mismatch")
    else:
        if not isinstance(metadata, dict) or metadata.get("source") != DELEGATION_SOURCE:
            raise ParentSessionSnapshotLifecycleError(
                "locator-bearing execution requires metadata.source=agent_delegate_tool"
            )
        delegation = metadata.get("delegation")
        if not isinstance(delegation, dict):
            raise ParentSessionSnapshotLifecycleError("delegation lineage is missing")
        delegation_parent_id = _coerce_uuid(
            delegation.get("parent_session_id"),
            field="metadata.delegation.parent_session_id",
        )
        if delegation_parent_id != parent_session_id:
            raise ParentSessionSnapshotLifecycleError("delegation Parent-session lineage mismatch")

    envelope = input_data.get(PARENT_SESSION_SNAPSHOT_INPUT_KEY)
    if not isinstance(envelope, dict):
        raise ParentSessionSnapshotLifecycleError("Parent-session snapshot envelope is missing")
    if envelope.get("contract") != PARENT_SESSION_SNAPSHOT_CONTRACT:
        raise ParentSessionSnapshotLifecycleError("Parent-session snapshot contract mismatch")
    version = envelope.get("version")
    if isinstance(version, bool) or version != PARENT_SESSION_SNAPSHOT_VERSION:
        raise ParentSessionSnapshotLifecycleError("unsupported Parent-session snapshot version")

    state_name = envelope.get("state")
    if state_name not in {PARENT_SESSION_SNAPSHOT_PRESENT, PARENT_SESSION_SNAPSHOT_SCRUBBED}:
        raise ParentSessionSnapshotLifecycleError("unknown Parent-session snapshot state")

    if state_name == PARENT_SESSION_SNAPSHOT_PRESENT and set(envelope) != {
        "contract",
        "version",
        "state",
        "lineage",
        "body",
    }:
        raise ParentSessionSnapshotLifecycleError("present Parent-session snapshot envelope is noncanonical")
    lineage = envelope.get("lineage")
    if not isinstance(lineage, dict) or set(lineage) != {"parent_session_id"}:
        raise ParentSessionSnapshotLifecycleError("Parent-session snapshot lineage is noncanonical")
    envelope_parent_id = _coerce_uuid(
        lineage.get("parent_session_id"),
        field="parent_session_snapshot.lineage.parent_session_id",
    )
    if envelope_parent_id != parent_session_id:
        raise ParentSessionSnapshotLifecycleError("snapshot envelope Parent-session lineage mismatch")
    if state_name == PARENT_SESSION_SNAPSHOT_PRESENT and "body" not in envelope:
        raise ParentSessionSnapshotLifecycleError("present Parent-session snapshot body is missing")

    return input_data, state_name


async def lock_parent_session_snapshot_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    parent_session_id: UUID,
    parent_ai_instance_id: UUID,
) -> ChatSession:
    """Acquire the shared mutex, then reload and verify the canonical Parent."""

    try:
        await lock_session_continuation_scope(
            db,
            user_id=user_id,
            session_id=parent_session_id,
            ai_instance_id=parent_ai_instance_id,
            allow_missing_session=False,
        )
    except RuntimeError as exc:
        raise ParentSessionSnapshotLifecycleError(
            "authoritative Parent ChatSession identity mismatch or missing"
        ) from exc

    statement = (
        select(ChatSession)
        .where(ChatSession.session_id == parent_session_id)
        .execution_options(populate_existing=True)
    )
    statement = _for_update_on_postgresql(statement, db)
    with db.no_autoflush:
        result = await db.execute(statement)
    session = result.scalar_one_or_none()
    if session is None:
        raise ParentSessionSnapshotLifecycleError("authoritative Parent ChatSession disappeared after locking")
    if _coerce_uuid(session.user_id, field="ChatSession.user_id") != user_id:
        raise ParentSessionSnapshotLifecycleError("authoritative Parent ChatSession user mismatch")
    if _coerce_uuid(session.ai_instance_id, field="ChatSession.ai_instance_id") != parent_ai_instance_id:
        raise ParentSessionSnapshotLifecycleError("authoritative Parent ChatSession AI mismatch")
    return session


@dataclass(frozen=True, slots=True)
class ExecutionMutationScopeLock:
    """Receipt of the canonical worker-mutation lock order held by one transaction.

    ``worker_scope`` is the observed ``(user, session, AI)`` scope whose session
    continuation mutex is held (``None`` when the row has no complete scope).
    ``parent_snapshot_session_id`` is the Parent-snapshot locator whose Parent
    session mutex is held (``None`` for locatorless executions).
    """

    worker_scope: tuple[UUID, UUID, UUID] | None
    parent_snapshot_session_id: UUID | None


async def lock_execution_mutation_scopes(
    db: AsyncSession,
    *,
    execution_id: UUID,
    purpose: str = "terminal mutation",
) -> ExecutionMutationScopeLock | None:
    """Acquire the shared lock order used by every worker terminal/delivery mutation.

    Order: (1) scope discovery that neither locks nor mutates the row, (2) the
    Parent-snapshot session mutex when the execution carries a snapshot locator,
    (3) the worker's own session continuation mutex unless it is that very same
    scope. The runner terminal paths and the sync wait-timeout delivery
    promotion share this owner so their writes serialize without a second lock
    order (PostgreSQL advisory locks) and without a second SQLite writer path.
    Callers must reload the row afterwards (``populate_existing``/FOR UPDATE)
    and verify that scope and locator did not change. ``None`` means the
    execution row does not exist.
    """

    # Resolve the continuation-mutex owner at call time so a patched/instrumented
    # owner (lock-order contract tests) observes this acquisition.
    from kait_os_main.services.execution import session_continuation_admission

    with db.no_autoflush:
        scope_result = await db.execute(
            select(
                ExecutionState.user_id,
                ExecutionState.session_id,
                ExecutionState.ai_instance_id,
                ExecutionState.parent_snapshot_session_id,
            ).where(ExecutionState.execution_id == execution_id)
        )
    scope_row = scope_result.one_or_none()
    if scope_row is None:
        return None
    (
        observed_user_id,
        observed_session_id,
        observed_ai_instance_id,
        observed_parent_snapshot_session_id,
    ) = scope_row
    locked_parent_snapshot_session_id: UUID | None = None
    parent_snapshot_scope: tuple[UUID, UUID, UUID] | None = None
    if observed_parent_snapshot_session_id is not None:
        locked_parent_snapshot_session_id = UUID(str(observed_parent_snapshot_session_id))
        observed_user_uuid = UUID(str(observed_user_id))
        with db.no_autoflush:
            parent_ai_result = await db.execute(
                select(ChatSession.ai_instance_id).where(
                    ChatSession.session_id == locked_parent_snapshot_session_id,
                    ChatSession.user_id == observed_user_uuid,
                )
            )
        parent_ai_instance_id = parent_ai_result.scalar_one_or_none()
        if parent_ai_instance_id is None:
            raise RuntimeError(f"{purpose} Parent snapshot scope is missing")
        parent_snapshot_scope = (
            observed_user_uuid,
            locked_parent_snapshot_session_id,
            UUID(str(parent_ai_instance_id)),
        )
        await lock_parent_session_snapshot_scope(
            db,
            user_id=parent_snapshot_scope[0],
            parent_session_id=parent_snapshot_scope[1],
            parent_ai_instance_id=parent_snapshot_scope[2],
        )
    observed_scope: tuple[UUID, UUID, UUID] | None = None
    if all((observed_user_id, observed_session_id, observed_ai_instance_id)):
        observed_scope = (
            UUID(str(observed_user_id)),
            UUID(str(observed_session_id)),
            UUID(str(observed_ai_instance_id)),
        )
        if observed_scope != parent_snapshot_scope:
            await session_continuation_admission.lock_session_continuation_scope(
                db,
                user_id=observed_scope[0],
                session_id=observed_scope[1],
                ai_instance_id=observed_scope[2],
            )
    return ExecutionMutationScopeLock(
        worker_scope=observed_scope,
        parent_snapshot_session_id=locked_parent_snapshot_session_id,
    )


async def _load_parent_snapshot_workers_for_update(
    db: AsyncSession,
    *,
    user_id: UUID,
    parent_session_id: UUID,
) -> list[ExecutionState]:
    statement = (
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.parent_snapshot_session_id == parent_session_id,
        )
        .order_by(ExecutionState.execution_id.asc())
        .execution_options(populate_existing=True)
    )
    statement = _for_update_on_postgresql(statement, db)
    with db.no_autoflush:
        result = await db.execute(statement)
    return list(result.scalars().all())


ExecutionInputDataMutator = Callable[
    [dict[str, Any]],
    tuple[dict[str, Any], bool],
]


async def _discover_execution_parent_snapshot_locator(
    db: AsyncSession,
    *,
    execution_id: UUID,
    user_id: UUID,
) -> UUID | None | object:
    statement = select(
        ExecutionState.execution_id,
        ExecutionState.parent_snapshot_session_id,
    ).where(
        ExecutionState.execution_id == execution_id,
        ExecutionState.user_id == user_id,
    )
    with db.no_autoflush:
        result = await db.execute(statement)
    row = result.one_or_none()
    if row is None:
        return _EXECUTION_NOT_FOUND
    locator = row.parent_snapshot_session_id
    if locator is None:
        return None
    return _coerce_uuid(locator, field="ExecutionState.parent_snapshot_session_id")


async def _discover_parent_ai_instance_id(
    db: AsyncSession,
    *,
    user_id: UUID,
    parent_session_id: UUID,
) -> UUID:
    statement = select(ChatSession.ai_instance_id).where(
        ChatSession.session_id == parent_session_id,
        ChatSession.user_id == user_id,
    )
    with db.no_autoflush:
        result = await db.execute(statement)
    parent_ai_instance_id = result.scalar_one_or_none()
    if parent_ai_instance_id is None:
        raise ParentSessionSnapshotLifecycleError(
            "authoritative Parent ChatSession identity mismatch or missing"
        )
    return _coerce_uuid(
        parent_ai_instance_id,
        field="ChatSession.ai_instance_id",
    )


async def _load_execution_for_input_data_update(
    db: AsyncSession,
    *,
    execution_id: UUID,
    user_id: UUID,
) -> ExecutionState | None:
    statement = (
        select(ExecutionState)
        .where(
            ExecutionState.execution_id == execution_id,
            ExecutionState.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    statement = _for_update_on_postgresql(statement, db)
    with db.no_autoflush:
        result = await db.execute(statement)
    return result.scalar_one_or_none()


async def mutate_execution_input_data_for_user(
    db: AsyncSession,
    *,
    execution_id: UUID,
    user_id: UUID,
    mutate: ExecutionInputDataMutator,
    parent_scope_locked_session_id: UUID | None = None,
) -> bool | None:
    """Mutate one execution's whole JSON from an authoritative post-lock reload.

    ``None`` means the user-scoped execution does not exist, ``False`` is a
    validated no-op, and ``True`` means the replacement was staged and flushed.
    The caller retains commit, rollback, publication, and error-policy ownership.

    Locator discovery never mutates or locks the worker first. Snapshot-bearing
    rows acquire the Parent-session mutex before the authoritative worker reload.
    Callers that already hold that mutex must pass its exact session ID via
    ``parent_scope_locked_session_id``; this is an internal lock-order contract,
    not an inference from worker JSON.
    """

    execution_id = _coerce_uuid(execution_id, field="execution_id")
    user_id = _coerce_uuid(user_id, field="user_id")
    locked_parent_session_id = (
        _coerce_uuid(
            parent_scope_locked_session_id,
            field="parent_scope_locked_session_id",
        )
        if parent_scope_locked_session_id is not None
        else None
    )
    locator = await _discover_execution_parent_snapshot_locator(
        db,
        execution_id=execution_id,
        user_id=user_id,
    )
    if locator is _EXECUTION_NOT_FOUND:
        return None

    if locator is None:
        # Legacy/default-none executions have no Parent snapshot lifecycle scope.
        # A caller may still hold a Parent continuation mutex for its surrounding
        # workflow; the declared lock is intentionally irrelevant here and must
        # not block the authoritative locatorless reload/mutation path.
        pass
    elif locked_parent_session_id is not None:
        if locator != locked_parent_session_id:
            raise ParentSessionSnapshotLifecycleError(
                "declared Parent-scope lock does not match the execution locator"
            )
    else:
        parent_ai_instance_id = await _discover_parent_ai_instance_id(
            db,
            user_id=user_id,
            parent_session_id=locator,
        )
        await lock_parent_session_snapshot_scope(
            db,
            user_id=user_id,
            parent_session_id=locator,
            parent_ai_instance_id=parent_ai_instance_id,
        )

    state = await _load_execution_for_input_data_update(
        db,
        execution_id=execution_id,
        user_id=user_id,
    )
    if state is None:
        return None

    authoritative_locator = getattr(state, "parent_snapshot_session_id", None)
    if locator is None:
        if authoritative_locator is not None:
            raise ParentSessionSnapshotLifecycleError(
                "execution acquired a Parent snapshot locator after scope discovery"
            )
        source_input_data = (
            deepcopy(state.input_data) if isinstance(state.input_data, dict) else {}
        )
    else:
        if _coerce_uuid(
            authoritative_locator,
            field="ExecutionState.parent_snapshot_session_id",
        ) != locator:
            raise ParentSessionSnapshotLifecycleError(
                "execution Parent snapshot locator changed after scope discovery"
            )
        validated_input_data, _state_name = validate_parent_session_snapshot_input_data(
            state,
            parent_session_id=locator,
        )
        source_input_data = deepcopy(validated_input_data)

    replacement, changed = mutate(deepcopy(source_input_data))
    if not isinstance(replacement, dict) or not isinstance(changed, bool):
        raise ParentSessionSnapshotLifecycleError(
            "execution input_data mutator returned a noncanonical result"
        )
    if not changed:
        if replacement != source_input_data:
            raise ParentSessionSnapshotLifecycleError(
                "execution input_data mutator modified data while reporting no change"
            )
        return False

    if locator is not None:
        if replacement.get(PARENT_SESSION_SNAPSHOT_INPUT_KEY) != source_input_data.get(
            PARENT_SESSION_SNAPSHOT_INPUT_KEY
        ):
            raise ParentSessionSnapshotLifecycleError(
                "persistent writer cannot modify the immutable Parent-session snapshot envelope"
            )
        validation_proxy = type(
            "_ParentSnapshotMutationValidationProxy",
            (),
            {
                "parent_snapshot_session_id": locator,
                "input_data": replacement,
            },
        )()
        validate_parent_session_snapshot_input_data(
            validation_proxy,
            parent_session_id=locator,
        )

    state.input_data = deepcopy(replacement)
    flag_modified(state, "input_data")
    await db.flush()
    return True


async def scrub_parent_session_snapshots_for_history_delete(
    db: AsyncSession,
    *,
    user_id: UUID,
    parent_session_id: UUID,
    parent_ai_instance_id: UUID,
    scrubbed_at: datetime,
) -> ParentSessionSnapshotScrubReport:
    """Stage a full-envelope tombstone for every locator-bearing worker root.

    The caller owns the encompassing history deletion transaction, commit,
    rollback, and all post-commit publications.
    """

    user_id = _coerce_uuid(user_id, field="user_id")
    parent_session_id = _coerce_uuid(parent_session_id, field="parent_session_id")
    parent_ai_instance_id = _coerce_uuid(parent_ai_instance_id, field="parent_ai_instance_id")
    scrubbed_at = _utc_timestamp(scrubbed_at)

    await lock_parent_session_snapshot_scope(
        db,
        user_id=user_id,
        parent_session_id=parent_session_id,
        parent_ai_instance_id=parent_ai_instance_id,
    )
    workers = await _load_parent_snapshot_workers_for_update(
        db,
        user_id=user_id,
        parent_session_id=parent_session_id,
    )

    validated: list[tuple[ExecutionState, dict[str, Any], str]] = []
    for worker in workers:
        if _coerce_uuid(worker.user_id, field="ExecutionState.user_id") != user_id:
            raise ParentSessionSnapshotLifecycleError("locator-bearing execution user mismatch")
        input_data, state_name = validate_parent_session_snapshot_input_data(
            worker,
            parent_session_id=parent_session_id,
        )
        validated.append((worker, input_data, state_name))

    scrubbed_count = 0
    idempotent_count = 0
    tombstone = build_parent_session_snapshot_tombstone(
        parent_session_id=parent_session_id,
        scrubbed_at=scrubbed_at,
    )
    for worker, input_data, state_name in validated:
        envelope = input_data[PARENT_SESSION_SNAPSHOT_INPUT_KEY]
        if state_name == PARENT_SESSION_SNAPSHOT_SCRUBBED and _is_canonical_tombstone(
            envelope,
            parent_session_id=parent_session_id,
        ):
            idempotent_count += 1
            continue

        replacement = deepcopy(input_data)
        replacement[PARENT_SESSION_SNAPSHOT_INPUT_KEY] = deepcopy(tombstone)
        worker.input_data = replacement
        worker.updated_at = scrubbed_at
        flag_modified(worker, "input_data")
        scrubbed_count += 1

    await db.flush()
    return ParentSessionSnapshotScrubReport(
        candidate_count=len(workers),
        scrubbed_count=scrubbed_count,
        idempotent_count=idempotent_count,
    )
