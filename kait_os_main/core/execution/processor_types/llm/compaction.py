"""Compaction persistence helpers for LLM processor."""

from __future__ import annotations

import hashlib
import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
from kait_os_main.core.common.message_actor import with_actor_metadata
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    build_compaction_summary_content_parts,
    build_compaction_summary_payload_metadata,
    is_compaction_summary_payload,
)
from kait_os_main.db_models.models import ChatMessage
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

logger = logging.getLogger(__name__)
COMPACTION_FACT_EVENT_TYPE = "compaction_fact"
COMPACTION_ADOPTION_TRANSITION_KIND = "session_compaction_adoption"
COMPACTION_SUMMARY_PARTICIPANT_KIND = "compaction_summary_message"
CompactionPreAppendCallback = Callable[[Any], Awaitable[Any] | Any]
CompactionFinalizedCutoffResolver = Callable[[], Awaitable[int] | int]


def _bounded_compaction_cause_diagnostic(cause: Exception) -> dict[str, dict[str, Any]]:
    """Decode only the two producer-owned count/identity note grammars.

    Never forward arbitrary notes, exception strings, source rows or tool data.
    Bound cause depth, note count/size and integer width before public projection.
    """
    count = r"[0-9]{1,10}"
    patterns = {
        "compaction_cutoff_identity": (
            rf"compaction_cutoff_identity: expected_row_count=(?P<expected_row_count>{count}) "
            rf"matched_row_count=(?P<matched_row_count>{count}) receipt_count=(?P<receipt_count>{count}) "
            r"first_unmatched_role=(?P<first_unmatched_role>assistant|tool|user|system|other) "
            rf"first_unmatched_occurrence_index=(?P<first_unmatched_occurrence_index>{count}|missing) "
            r"first_unmatched_group_sha256=(?P<first_unmatched_group_sha256>[0-9a-f]{16}|missing) "
            r"synthetic_source_repair=(?P<synthetic_source_repair>True|False)"
        ),
        "compaction_source_carriers": (
            rf"compaction_source_carriers: assistant_source_count=(?P<assistant_source_count>{count}) "
            rf"content_only_tool_source_count=(?P<content_only_tool_source_count>{count})"
        ),
    }
    result: dict[str, dict[str, Any]] = {}
    seen: set[int] = set()
    current: BaseException | None = cause
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        notes = getattr(current, "__notes__", ())
        for note in notes[:8] if isinstance(notes, (list, tuple)) else ():
            if type(note) is not str or len(note) > 512:
                continue
            for name, pattern in patterns.items():
                match = re.fullmatch(pattern, note)
                if match is None or name in result:
                    continue
                fields: dict[str, Any] = match.groupdict()
                for key, value in fields.items():
                    if key.endswith("count") or (key.endswith("index") and value != "missing"):
                        fields[key] = int(value)
                    elif key == "synthetic_source_repair":
                        fields[key] = value == "True"
                if any(type(value) is int and value > 2**31 - 1 for value in fields.values()):
                    continue
                result[name] = fields
        current = current.__cause__
    return result


class CompactionAdoptionError(RuntimeError):
    """Terminal failure after a generated summary cannot be durably adopted."""

    def __init__(
        self,
        reason: str,
        *,
        cause: Exception,
        adoption_retries: int = 0,
        diagnostic: Mapping[str, Any] | None = None,
    ) -> None:
        self.reason = (
            str(reason or "durable_adoption_failed").strip()
            or "durable_adoption_failed"
        )
        self.cause_type = type(cause).__name__
        self.adoption_retries = max(int(adoption_retries or 0), 0)
        self._diagnostic = (
            {
                str(key): clone_json_value(value)
                for key, value in diagnostic.items()
            }
            if isinstance(diagnostic, Mapping)
            else {}
        )
        bounded_cause_diagnostic = _bounded_compaction_cause_diagnostic(cause)
        self._diagnostic.update(bounded_cause_diagnostic)
        message = (
            "Compaction durable adoption failed: "
            f"{self.reason} ({self.cause_type})"
        )
        if bounded_cause_diagnostic:
            # Existing public SSE and warning logs consume only str(error).
            # Render the validated scalar projection, never raw cause/notes.
            message += "; " + "; ".join(
                name + ": " + " ".join(f"{key}={value}" for key, value in fields.items())
                for name, fields in bounded_cause_diagnostic.items()
            )
        super().__init__(message)

    def as_diagnostic(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "cause_type": self.cause_type,
            "adoption_retries": self.adoption_retries,
            **{
                key: clone_json_value(value)
                for key, value in self._diagnostic.items()
            },
        }


def _build_persisted_compaction_summary_metadata(
    *,
    ai_instance_id: Any,
    user_id: Any,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None = None,
) -> dict[str, Any]:
    _ = trigger_reason
    _ = created_at
    return with_actor_metadata(
        {
            **build_compaction_summary_payload_metadata(
                mode=mode,
                cutoff_order=cutoff_message_order,
                snapshot_id=snapshot_id,
                active_prompt_compaction_count=active_prompt_compaction_count,
            ),
            "actor": {
                "kind": "resident_ai",
                "origin": "ai_output",
            },
        },
        sender_type="user",
        sender_id=user_id,
        ai_instance_id=ai_instance_id,
    )


def build_compaction_summary_event_payload(
    *,
    ai_instance_id: Any,
    user_id: Any,
    summary_text: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None = None,
) -> dict[str, Any]:
    content = build_compaction_summary_content_parts(
        summary_text,
        original_user_prompt=original_user_prompt,
        origin_request=origin_request,
        preserved_state=preserved_state,
    )
    metadata = _build_persisted_compaction_summary_metadata(
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        snapshot_id=snapshot_id,
        cutoff_message_order=cutoff_message_order,
        mode=mode,
        trigger_reason=trigger_reason,
        created_at=created_at,
        active_prompt_compaction_count=active_prompt_compaction_count,
    )
    payload = {
        "event_id": snapshot_id,
        "id": snapshot_id,
        "user_message": content,
        "metadata": metadata,
        "snapshot_id": snapshot_id,
        "mode": mode,
        "cutoff_message_order": cutoff_message_order,
    }
    if isinstance(active_prompt_compaction_count, int) and not isinstance(active_prompt_compaction_count, bool) and active_prompt_compaction_count > 0:
        payload["active_prompt_compaction_count"] = int(active_prompt_compaction_count)
    return payload


async def persist_compaction_summary_message(
    *,
    db_session: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    summary_text: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None = None,
) -> bool:
    from kait_os_main.core.common.uuid_utils import coerce_uuid

    session_uuid = coerce_uuid(session_id)
    ai_uuid = coerce_uuid(ai_instance_id)
    user_uuid = coerce_uuid(user_id)
    if db_session is None or session_uuid is None or ai_uuid is None or user_uuid is None:
        return False

    normalized_snapshot_id = str(snapshot_id or "").strip()
    if not normalized_snapshot_id:
        return False

    normalized_summary = str(summary_text or "").strip()
    if not normalized_summary:
        return False

    projected_message_id = await project_compaction_summary_message(
        db_session=db_session,
        session_id=session_uuid,
        ai_instance_id=ai_uuid,
        user_id=user_uuid,
        user_message=build_compaction_summary_content_parts(
            normalized_summary,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            preserved_state=preserved_state,
        ),
        metadata=_build_persisted_compaction_summary_metadata(
            ai_instance_id=ai_uuid,
            user_id=user_uuid,
            snapshot_id=normalized_snapshot_id,
            cutoff_message_order=cutoff_message_order,
            mode=mode,
            trigger_reason=trigger_reason,
            created_at=created_at,
            active_prompt_compaction_count=active_prompt_compaction_count,
        ),
        snapshot_id=normalized_snapshot_id,
    )
    return projected_message_id is not None


async def project_compaction_summary_message(
    *,
    db_session: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    user_message: Any,
    metadata: dict[str, Any] | None,
    snapshot_id: str,
) -> Any | None:
    from kait_os_main.core.common.repositories import MessageRepository
    from kait_os_main.core.common.uuid_utils import coerce_uuid

    session_uuid = coerce_uuid(session_id)
    ai_uuid = coerce_uuid(ai_instance_id)
    user_uuid = coerce_uuid(user_id)
    if db_session is None or session_uuid is None or ai_uuid is None or user_uuid is None:
        return None

    normalized_snapshot_id = str(snapshot_id or "").strip()
    if not normalized_snapshot_id:
        return None

    snapshot_expr = ChatMessage.message_metadata["session_compaction_snapshot_id"].as_string()
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_uuid,
            snapshot_expr == normalized_snapshot_id,
        )
        .order_by(ChatMessage.message_order.desc())
    )

    async def _find_existing_summary_message_id() -> Any | None:
        result = await db_session.execute(stmt)
        for row in result.scalars().all():
            row_metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            existing_snapshot_id = str(extract_session_compaction_snapshot_id(row_metadata) or "").strip()
            if existing_snapshot_id != normalized_snapshot_id:
                continue
            if not is_compaction_summary_payload(
                metadata=row_metadata,
                content=row.content,
            ):
                continue
            logger.info(
                "[Compaction] Skip duplicated compaction summary message: session=%s snapshot=%s",
                session_uuid,
                normalized_snapshot_id,
            )
            return row.message_id
        return None

    existing_message_id = await _find_existing_summary_message_id()
    if existing_message_id is not None:
        return existing_message_id

    repo = MessageRepository(db_session)
    deterministic_message_id = uuid5(
        session_uuid,
        f"kait.session_compaction_summary:{normalized_snapshot_id}",
    )
    try:
        # The journal row and its chat-message projection share one unit of work.
        # Isolate the deterministic insert so a concurrent winner only rolls back
        # this projection attempt, never the already-flushed journal/owner writes.
        async with db_session.begin_nested():
            saved_message = await repo.save_message(
                session_id=session_uuid,
                sender_id=user_uuid,
                sender_type="user",
                ai_instance_id=ai_uuid,
                content=user_message,
                metadata=metadata,
                message_id=deterministic_message_id,
                rollback_on_error=False,
            )
    except IntegrityError:
        # A concurrent projector can win the deterministic primary-key insert.
        # The nested transaction has rolled back only this insert attempt; resolve
        # the committed owner row without disturbing the surrounding transaction.
        existing_message_id = await _find_existing_summary_message_id()
        if existing_message_id is not None:
            return existing_message_id
        raise
    logger.info(
        "[Compaction] Persisted compaction summary message: session=%s snapshot=%s",
        session_uuid,
        normalized_snapshot_id,
    )
    return saved_message.message_id


def _canonical_compaction_evidence_digest(value: Any) -> str:
    serialized = safe_json_dumps(
        clone_json_value(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


async def _resolve_compaction_transition_predecessor(
    *,
    unit_of_work: Any,
    execution_id: Any,
    idempotency_key: str,
) -> int:
    from kait_os_main.core.execution.durable_transition_contract import (
        DURABLE_TRANSITION_DATA_FIELD,
        DurableTransitionVerificationRequired,
    )
    from kait_os_main.crud.execution.crud_execution_event_journal import (
        get_execution_event_by_idempotency_key,
        get_execution_event_max_seq,
    )

    async with unit_of_work.open("execution.compaction_adoption.predecessor") as db:
        existing = await get_execution_event_by_idempotency_key(
            db,
            execution_id=execution_id,
            idempotency_key=idempotency_key,
        )
        if existing is None:
            return await get_execution_event_max_seq(db, execution_id=execution_id)

        payload = getattr(existing, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        marker = data.get(DURABLE_TRANSITION_DATA_FIELD) if isinstance(data, Mapping) else None
        predecessor = marker.get("expected_predecessor_seq") if isinstance(marker, Mapping) else None
        if not isinstance(predecessor, int) or isinstance(predecessor, bool) or predecessor < 0:
            raise DurableTransitionVerificationRequired(
                "existing compaction transition has no valid predecessor fence"
            )
        return predecessor


def _expected_compaction_summary_row_values(
    *,
    db: Any,
    user_message: Any,
    metadata: dict[str, Any],
    user_id: Any,
    ai_instance_id: Any,
) -> tuple[Any, dict[str, Any]]:
    from kait_os_main.core.common.repositories import MessageRepository

    repo = MessageRepository(db)
    prepared_content = repo._prepare_multimodal_content(user_message)
    expected_metadata = repo._build_message_metadata_for_save(
        content_parts=to_content_parts(user_message),
        attachments=None,
        metadata=metadata,
        sender_type="user",
        sender_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    prepared_content, expected_metadata, _, _ = repo._sanitize_message_fields(
        prepared_content=prepared_content,
        metadata=expected_metadata,
        tool_calls=None,
        tool_call_id=None,
        nul_counter=[0],
    )
    return prepared_content, expected_metadata


async def _compaction_summary_row_matches(
    *,
    db: Any,
    deterministic_message_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    snapshot_id: str,
    user_message: Any,
    metadata: dict[str, Any],
) -> bool:
    result = await db.execute(
        select(ChatMessage).where(ChatMessage.message_id == deterministic_message_id).limit(1)
    )
    row = result.scalar_one_or_none()
    if row is None:
        return False

    expected_content, expected_metadata = _expected_compaction_summary_row_values(
        db=db,
        user_message=user_message,
        metadata=metadata,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )
    actual_metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
    return (
        str(getattr(row, "message_id", "") or "") == str(deterministic_message_id)
        and str(getattr(row, "session_id", "") or "") == str(session_id)
        and str(getattr(row, "ai_instance_id", "") or "") == str(ai_instance_id)
        and str(getattr(row, "user_id", "") or "") == str(user_id)
        and str(getattr(row, "sender_type", "") or "").strip().lower() == "user"
        and row.content == expected_content
        and actual_metadata == expected_metadata
        and str(extract_session_compaction_snapshot_id(actual_metadata) or "").strip()
        == snapshot_id
        and is_compaction_summary_payload(metadata=actual_metadata, content=row.content)
    )


def _build_compaction_adoption_semantics(
    *,
    session_uuid: Any,
    ai_uuid: Any,
    user_uuid: Any,
    normalized_execution_id: str,
    normalized_snapshot_id: str,
    normalized_summary: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None,
    cutoff_message_order: int,
    normalized_mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None,
) -> tuple[dict[str, Any], Any, Any]:
    from kait_os_main.core.execution.durable_transition_contract import DurableParticipantRef

    event_payload = build_compaction_summary_event_payload(
        ai_instance_id=ai_uuid,
        user_id=user_uuid,
        summary_text=normalized_summary,
        original_user_prompt=original_user_prompt,
        preserved_state=preserved_state,
        origin_request=origin_request,
        snapshot_id=normalized_snapshot_id,
        cutoff_message_order=cutoff_message_order,
        mode=normalized_mode,
        trigger_reason=trigger_reason,
        created_at=created_at,
        active_prompt_compaction_count=active_prompt_compaction_count,
    )
    deterministic_message_id = uuid5(
        session_uuid,
        f"kait.session_compaction_summary:{normalized_snapshot_id}",
    )
    participant_ref = DurableParticipantRef(
        kind=COMPACTION_SUMMARY_PARTICIPANT_KIND,
        stable_id=str(deterministic_message_id),
        owner_scope=normalized_execution_id,
        expected_version_or_status=normalized_snapshot_id,
        digest=_canonical_compaction_evidence_digest(
            {
                "message_id": str(deterministic_message_id),
                "session_id": str(session_uuid),
                "ai_instance_id": str(ai_uuid),
                "user_id": str(user_uuid),
                "sender_type": "user",
                "content": event_payload["user_message"],
                "metadata": event_payload["metadata"],
                "snapshot_id": normalized_snapshot_id,
            }
        ),
    )
    return event_payload, deterministic_message_id, participant_ref


async def commit_compaction_summary_adoption(
    *,
    unit_of_work: Any,
    execution_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    summary_text: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None = None,
    generation_diagnostics: dict[str, Any] | None = None,
    turn_id: Any | None = None,
    source: str = "session_compaction",
    process_generation: str | None = None,
    pre_append_callback: CompactionPreAppendCallback | None = None,
    finalized_cutoff_resolver: CompactionFinalizedCutoffResolver | None = None,
) -> Any:
    """Atomically commit compaction evidence and freshly validate it before adoption."""

    from kait_os_main.core.common.uuid_utils import coerce_uuid
    from kait_os_main.core.execution.durable_transition_contract import (
        DurableTransitionSpec,
        DurableTransitionVerificationRequired,
        ReceiptFreshnessPolicy,
        ReceiptRequirement,
    )
    from kait_os_main.core.runtime.service_ports import (
        commit_durable_transition,
        validate_durable_transition_receipt,
    )

    _ = generation_diagnostics
    normalized_execution_id = str(execution_id or "").strip()
    session_uuid = coerce_uuid(session_id)
    ai_uuid = coerce_uuid(ai_instance_id)
    user_uuid = coerce_uuid(user_id)
    normalized_snapshot_id = str(snapshot_id or "").strip()
    normalized_summary = str(summary_text or "").strip()
    if unit_of_work is None:
        raise DurableTransitionVerificationRequired(
            "compaction adoption requires a fresh orchestration unit of work"
        )
    if not normalized_execution_id or session_uuid is None or ai_uuid is None or user_uuid is None:
        raise DurableTransitionVerificationRequired(
            "compaction adoption requires complete execution and owner identity"
        )
    if not normalized_snapshot_id or not normalized_summary:
        raise DurableTransitionVerificationRequired(
            "compaction adoption requires a non-empty snapshot and summary"
        )

    normalized_mode = str(mode or "").strip()
    if (
        not isinstance(cutoff_message_order, int)
        or isinstance(cutoff_message_order, bool)
        or cutoff_message_order < 0
        or not normalized_mode
        or not isinstance(created_at, datetime)
    ):
        raise DurableTransitionVerificationRequired(
            "compaction adoption requires a valid cutoff, mode, and creation time"
        )

    event_payload, deterministic_message_id, participant_ref = (
        _build_compaction_adoption_semantics(
            session_uuid=session_uuid,
            ai_uuid=ai_uuid,
            user_uuid=user_uuid,
            normalized_execution_id=normalized_execution_id,
            normalized_snapshot_id=normalized_snapshot_id,
            normalized_summary=normalized_summary,
            original_user_prompt=original_user_prompt,
            preserved_state=preserved_state,
            origin_request=origin_request,
            cutoff_message_order=cutoff_message_order,
            normalized_mode=normalized_mode,
            trigger_reason=trigger_reason,
            created_at=created_at,
            active_prompt_compaction_count=active_prompt_compaction_count,
        )
    )
    finalized_semantics: dict[str, Any] = {
        "event_payload": event_payload,
        "deterministic_message_id": deterministic_message_id,
        "participant_ref": participant_ref,
    }

    async def _verify_summary_participant(db: Any, ref: Any) -> bool:
        expected_ref = finalized_semantics["participant_ref"]
        expected_message_id = finalized_semantics["deterministic_message_id"]
        expected_payload = finalized_semantics["event_payload"]
        if ref != expected_ref:
            return False
        return await _compaction_summary_row_matches(
            db=db,
            deterministic_message_id=expected_message_id,
            session_id=session_uuid,
            ai_instance_id=ai_uuid,
            user_id=user_uuid,
            snapshot_id=normalized_snapshot_id,
            user_message=expected_payload["user_message"],
            metadata=expected_payload["metadata"],
        )

    async def _prepare_summary_participant(db: Any, context: Any) -> None:
        expected_ref = context.participant_refs[0]
        expected_message_id = finalized_semantics["deterministic_message_id"]
        expected_payload = finalized_semantics["event_payload"]
        projected_message_id = await project_compaction_summary_message(
            db_session=db,
            session_id=session_uuid,
            ai_instance_id=ai_uuid,
            user_id=user_uuid,
            user_message=expected_payload["user_message"],
            metadata=expected_payload["metadata"],
            snapshot_id=normalized_snapshot_id,
        )
        if str(projected_message_id or "") != str(expected_message_id):
            raise DurableTransitionVerificationRequired(
                "compaction summary projection did not resolve to its deterministic identity"
            )
        if not await _verify_summary_participant(db, expected_ref):
            raise DurableTransitionVerificationRequired(
                "compaction summary participant could not be verified in the commit transaction"
            )

    idempotency_key = f"{COMPACTION_FACT_EVENT_TYPE}:{normalized_snapshot_id}"
    predecessor_seq = await _resolve_compaction_transition_predecessor(
        unit_of_work=unit_of_work,
        execution_id=normalized_execution_id,
        idempotency_key=idempotency_key,
    )
    spec = DurableTransitionSpec(
        transition_kind=COMPACTION_ADOPTION_TRANSITION_KIND,
        transition_id=normalized_snapshot_id,
        execution_id=normalized_execution_id,
        event_type=COMPACTION_FACT_EVENT_TYPE,
        idempotency_key=idempotency_key,
        data=event_payload,
        session_id=session_uuid,
        ai_instance_id=ai_uuid,
        user_id=user_uuid,
        turn_id=turn_id,
        source=source,
        expected_predecessor_seq=predecessor_seq,
        participant_refs=(participant_ref,),
        process_generation=process_generation,
        require_process_generation=True,
    )
    participant_verifiers = {
        COMPACTION_SUMMARY_PARTICIPANT_KIND: _verify_summary_participant,
    }
    pre_journal_participants = ()
    if pre_append_callback is not None:

        async def _prepare_current_turn_participant(db: Any, _spec: Any) -> None:
            result = pre_append_callback(db)
            if inspect.isawaitable(result):
                await result

        pre_journal_participants = (_prepare_current_turn_participant,)

    post_pre_journal_spec_finalizer = None
    if finalized_cutoff_resolver is not None:

        async def _finalize_compaction_spec(_db: Any, provisional_spec: Any) -> Any:
            resolved_cutoff = finalized_cutoff_resolver()
            if inspect.isawaitable(resolved_cutoff):
                resolved_cutoff = await resolved_cutoff
            if (
                not isinstance(resolved_cutoff, int)
                or isinstance(resolved_cutoff, bool)
                or resolved_cutoff < cutoff_message_order
            ):
                raise DurableTransitionVerificationRequired(
                    "compaction finalized cutoff resolver returned an invalid durable boundary"
                )
            finalized_payload, finalized_message_id, finalized_ref = (
                _build_compaction_adoption_semantics(
                    session_uuid=session_uuid,
                    ai_uuid=ai_uuid,
                    user_uuid=user_uuid,
                    normalized_execution_id=normalized_execution_id,
                    normalized_snapshot_id=normalized_snapshot_id,
                    normalized_summary=normalized_summary,
                    original_user_prompt=original_user_prompt,
                    preserved_state=preserved_state,
                    origin_request=origin_request,
                    cutoff_message_order=resolved_cutoff,
                    normalized_mode=normalized_mode,
                    trigger_reason=trigger_reason,
                    created_at=created_at,
                    active_prompt_compaction_count=active_prompt_compaction_count,
                )
            )
            finalized_semantics.update(
                event_payload=finalized_payload,
                deterministic_message_id=finalized_message_id,
                participant_ref=finalized_ref,
            )
            return DurableTransitionSpec(
                transition_kind=provisional_spec.transition_kind,
                transition_id=provisional_spec.transition_id,
                execution_id=provisional_spec.execution_id,
                event_type=provisional_spec.event_type,
                idempotency_key=provisional_spec.idempotency_key,
                data=finalized_payload,
                session_id=provisional_spec.session_id,
                ai_instance_id=provisional_spec.ai_instance_id,
                user_id=provisional_spec.user_id,
                turn_id=provisional_spec.turn_id,
                stream_id=provisional_spec.stream_id,
                source=provisional_spec.source,
                expected_predecessor_seq=provisional_spec.expected_predecessor_seq,
                participant_refs=(finalized_ref,),
                process_generation=provisional_spec.process_generation,
                require_process_generation=provisional_spec.require_process_generation,
            )

        post_pre_journal_spec_finalizer = _finalize_compaction_spec

    receipt = await commit_durable_transition(
        spec,
        unit_of_work=unit_of_work,
        pre_journal_participants=pre_journal_participants,
        post_pre_journal_spec_finalizer=post_pre_journal_spec_finalizer,
        refresh_predecessor_after_pre_journal=bool(pre_journal_participants),
        participants=(_prepare_summary_participant,),
        participant_verifiers=participant_verifiers,
    )
    validation = await validate_durable_transition_receipt(
        receipt,
        requirement=ReceiptRequirement(
            expected_transition_kind=COMPACTION_ADOPTION_TRANSITION_KIND,
            expected_execution_id=normalized_execution_id,
            expected_session_id=session_uuid,
            expected_user_id=user_uuid,
            expected_ai_instance_id=ai_uuid,
            expected_turn_id=turn_id,
            expected_process_generation=process_generation,
            require_current_process_generation=True,
            # Compaction adoption is an immutable, idempotent boundary. Runtime
            # sensors and other same-execution facts may legitimately advance the
            # journal immediately after its commit; identity, predecessor,
            # process-generation, payload, and participant verification still
            # prove this exact boundary safe to project.
            freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
            required_participant_kinds=frozenset(
                {COMPACTION_SUMMARY_PARTICIPANT_KIND}
            ),
        ),
        unit_of_work=unit_of_work,
        participant_verifiers=participant_verifiers,
    )
    if not validation.accepted or validation.receipt is None:
        raise DurableTransitionVerificationRequired(
            f"compaction adoption receipt failed fresh validation: {validation.reason}"
        )
    return validation.receipt


async def append_compaction_summary_fact(
    *,
    db_session: Any,
    execution_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    summary_text: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: datetime,
    active_prompt_compaction_count: int | None = None,
    generation_diagnostics: dict[str, Any] | None = None,
    turn_id: Any | None = None,
    source: str = "session_compaction",
) -> bool:
    from kait_os_main.core.runtime.ports.execution import append_execution_journal_event

    _ = generation_diagnostics
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        return False

    event_payload = build_compaction_summary_event_payload(
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        summary_text=summary_text,
        original_user_prompt=original_user_prompt,
        preserved_state=preserved_state,
        origin_request=origin_request,
        snapshot_id=snapshot_id,
        cutoff_message_order=cutoff_message_order,
        mode=mode,
        trigger_reason=trigger_reason,
        created_at=created_at,
        active_prompt_compaction_count=active_prompt_compaction_count,
    )
    row = await append_execution_journal_event(
        db_session,
        execution_id=normalized_execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        source=source,
        event_type=COMPACTION_FACT_EVENT_TYPE,
        idempotency_key=f"{COMPACTION_FACT_EVENT_TYPE}:{str(snapshot_id or '').strip()}",
        data=event_payload,
    )
    return row is not None


__all__ = [
    "COMPACTION_ADOPTION_TRANSITION_KIND",
    "COMPACTION_FACT_EVENT_TYPE",
    "COMPACTION_SUMMARY_PARTICIPANT_KIND",
    "CompactionAdoptionError",
    "append_compaction_summary_fact",
    "build_compaction_summary_event_payload",
    "commit_compaction_summary_adoption",
    "project_compaction_summary_message",
    "persist_compaction_summary_message",
]
