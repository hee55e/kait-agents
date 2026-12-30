"""Durable background-task leaf evaluation for terminal assistant delivery.

A provider final may be delivered externally only when every canonical detached
start ACK visible to that provider has a matching terminal fact inside the sealed
final-synthesis journal prefix.  This module deliberately reads only the
execution journal; mutable task snapshots are not terminal authority.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.execution.final_synthesis_cursor import (
    validate_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_ACK_STATUS,
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    TOOL_BACKGROUND_TASK_RECEIPT_DELIVERY,
    TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND,
    TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.utils.json_utils import clone_json_value

_BACKGROUND_TERMINAL_EVENT_TYPES = frozenset(
    {"tool_background_task", "shell_background_task", TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE}
)
_RELEVANT_EVENT_TYPES = frozenset({"tool_result", *_BACKGROUND_TERMINAL_EVENT_TYPES})


class BackgroundLeafEvaluationError(RuntimeError):
    """Raised when durable journal evidence cannot be evaluated safely."""


@dataclass(frozen=True, slots=True)
class BackgroundLeafCursorIdentity:
    execution_id: str
    journal_seq: int
    pending_input_revision: int


@dataclass(frozen=True, slots=True)
class BackgroundTaskIdentity:
    parent_execution_id: str
    tool_task_id: str
    tool_name: str
    tool_call_id: str | None = None

    @property
    def pair_key(self) -> tuple[str, str, str]:
        return (self.parent_execution_id, self.tool_task_id, self.tool_name)


@dataclass(frozen=True, slots=True)
class BackgroundTaskStartEvidence:
    identity: BackgroundTaskIdentity
    journal_seq: int
    journal_id: str | None


@dataclass(frozen=True, slots=True)
class BackgroundTaskTerminalFact:
    identity: BackgroundTaskIdentity
    journal_seq: int
    journal_id: str | None
    event_type: str
    terminal_status: str
    fact_data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class BackgroundTaskTerminalPair:
    start: BackgroundTaskStartEvidence
    terminal: BackgroundTaskTerminalFact


@dataclass(frozen=True, slots=True)
class BackgroundTaskUnresolvedEvidence:
    identity: BackgroundTaskIdentity
    start_journal_seq: int
    reason: str
    terminal_journal_seq: int | None = None
    terminal_event_type: str | None = None


@dataclass(frozen=True, slots=True)
class BackgroundTaskMalformedEvidence:
    journal_seq: int
    event_type: str
    reason: str
    journal_id: str | None = None


@dataclass(frozen=True, slots=True)
class BackgroundExecutionLeafEvaluation:
    is_leaf: bool
    cursor_identity: BackgroundLeafCursorIdentity
    parsed_starts: tuple[BackgroundTaskStartEvidence, ...]
    terminal_pairs: tuple[BackgroundTaskTerminalPair, ...]
    unresolved_identities: tuple[BackgroundTaskUnresolvedEvidence, ...]
    malformed_evidence: tuple[BackgroundTaskMalformedEvidence, ...]
    terminal_facts_after_cursor: tuple[BackgroundTaskTerminalFact, ...]


def _normalize_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _normalize_seq(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("journal sequence must be a nonnegative integer")
    normalized = int(value)
    if normalized < 0:
        raise ValueError("journal sequence must be a nonnegative integer")
    return normalized


def _journal_id(row: Any) -> str | None:
    return _normalize_text(getattr(row, "journal_id", None))


def _malformed(row: Any, *, reason: str) -> BackgroundTaskMalformedEvidence:
    return BackgroundTaskMalformedEvidence(
        journal_seq=_normalize_seq(getattr(row, "seq", None)),
        event_type=_normalize_text(getattr(row, "event_type", None)) or "unknown",
        reason=reason,
        journal_id=_journal_id(row),
    )


def _event_data(
    row: Any,
    *,
    execution_id: str,
) -> tuple[dict[str, Any] | None, BackgroundTaskMalformedEvidence | None]:
    event_type = _normalize_text(getattr(row, "event_type", None)) or "unknown"
    row_execution_id = _normalize_text(getattr(row, "execution_id", None))
    if row_execution_id != execution_id:
        return None, _malformed(row, reason="journal_row_execution_identity_mismatch")
    try:
        row_seq = _normalize_seq(getattr(row, "seq", None))
    except (TypeError, ValueError):
        return None, BackgroundTaskMalformedEvidence(
            journal_seq=-1,
            event_type=event_type,
            reason="journal_row_sequence_invalid",
            journal_id=_journal_id(row),
        )
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return None, _malformed(row, reason="journal_payload_missing")
    payload_execution_id = _normalize_text(payload.get("execution_id"))
    if payload_execution_id != execution_id:
        return None, _malformed(row, reason="journal_payload_execution_identity_mismatch")
    if _normalize_text(payload.get("event_type")) != event_type:
        return None, _malformed(row, reason="journal_payload_event_type_mismatch")
    try:
        payload_seq = _normalize_seq(payload.get("seq"))
    except (TypeError, ValueError):
        return None, _malformed(row, reason="journal_payload_sequence_invalid")
    if payload_seq != row_seq:
        return None, _malformed(row, reason="journal_payload_sequence_mismatch")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        return None, _malformed(row, reason="journal_payload_data_missing")
    return dict(data), None


def _parse_start(
    row: Any,
    *,
    execution_id: str,
    data: Mapping[str, Any],
) -> tuple[BackgroundTaskStartEvidence | None, BackgroundTaskMalformedEvidence | None]:
    result = data.get("result")
    if not isinstance(result, Mapping):
        return None, None
    contract = result.get("tool_background_task")
    if not isinstance(contract, Mapping) or contract.get("ack") is not True:
        return None, None

    if contract.get("contract_version") != TOOL_BACKGROUND_TASK_CONTRACT_VERSION:
        return None, _malformed(row, reason="background_start_contract_version_invalid")
    if _normalize_text(result.get("status")) != TOOL_BACKGROUND_TASK_ACK_STATUS:
        return None, _malformed(row, reason="background_start_status_invalid")
    if result.get("result_pending") is not True:
        return None, _malformed(row, reason="background_start_result_pending_invalid")

    tool_task_id = _normalize_text(result.get("tool_task_id"))
    tool_name = _normalize_text(result.get("tool_name"))
    if tool_task_id is None or tool_name is None:
        return None, _malformed(row, reason="background_start_identity_missing")

    return (
        BackgroundTaskStartEvidence(
            identity=BackgroundTaskIdentity(
                parent_execution_id=execution_id,
                tool_task_id=tool_task_id,
                tool_name=tool_name,
                tool_call_id=_normalize_text(data.get("tool_call_id")),
            ),
            journal_seq=_normalize_seq(getattr(row, "seq", None)),
            journal_id=_journal_id(row),
        ),
        None,
    )


def _parse_terminal_fact(
    row: Any,
    *,
    execution_id: str,
    data: Mapping[str, Any],
) -> tuple[BackgroundTaskTerminalFact | None, BackgroundTaskMalformedEvidence | None]:
    event_type = _normalize_text(getattr(row, "event_type", None)) or "unknown"
    expected_inner_event_type = (
        "shell_background_terminal"
        if event_type == "shell_background_task"
        else "tool_background_terminal"
    )
    if _normalize_text(data.get("event_type")) != expected_inner_event_type:
        return None, _malformed(row, reason="background_terminal_inner_event_type_invalid")

    result_ssot = data.get("result_ssot")
    if not isinstance(result_ssot, Mapping):
        return None, _malformed(row, reason="background_terminal_result_ssot_missing")
    if result_ssot.get("contract_version") != TOOL_BACKGROUND_TASK_CONTRACT_VERSION:
        return None, _malformed(row, reason="background_terminal_contract_version_invalid")
    if _normalize_text(result_ssot.get("owner")) != f"execution_event_journal.{event_type}":
        return None, _malformed(row, reason="background_terminal_result_owner_invalid")
    if _normalize_text(result_ssot.get("terminal_actor_kind")) != TOOL_BACKGROUND_TASK_TERMINAL_ACTOR_KIND:
        return None, _malformed(row, reason="background_terminal_actor_kind_invalid")
    receipt_only = event_type == TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE
    expected_delivery = TOOL_BACKGROUND_TASK_RECEIPT_DELIVERY if receipt_only else TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY
    if _normalize_text(result_ssot.get("terminal_result_delivery")) != expected_delivery:
        return None, _malformed(row, reason="background_terminal_delivery_contract_invalid")

    parent_execution_id = _normalize_text(result_ssot.get("parent_execution_id"))
    tool_task_id = _normalize_text(result_ssot.get("tool_task_id"))
    tool_name = _normalize_text(result_ssot.get("tool_name"))
    terminal_status = _normalize_text(data.get("status"))
    if not all((parent_execution_id, tool_task_id, tool_name, terminal_status)):
        return None, _malformed(row, reason="background_terminal_identity_or_status_missing")
    if receipt_only and (tool_name != "generate" or terminal_status != "cancelled"):
        return None, _malformed(row, reason="background_terminal_receipt_invalid")
    if parent_execution_id != execution_id:
        return None, _malformed(row, reason="background_terminal_parent_execution_mismatch")

    top_level_identity = {
        "parent_execution_id": _normalize_text(data.get("parent_execution_id")),
        "tool_task_id": _normalize_text(
            data.get("command_id") if event_type == "shell_background_task" else data.get("tool_task_id")
        ),
        "tool_name": _normalize_text(data.get("tool_name")),
        "tool_call_id": _normalize_text(data.get("tool_call_id")),
    }
    ssot_tool_call_id = _normalize_text(result_ssot.get("tool_call_id"))
    for field_name, ssot_value in (
        ("parent_execution_id", parent_execution_id),
        ("tool_task_id", tool_task_id),
        ("tool_name", tool_name),
        ("tool_call_id", ssot_tool_call_id),
    ):
        top_value = top_level_identity[field_name]
        if top_value is not None and top_value != ssot_value:
            return None, _malformed(row, reason=f"background_terminal_{field_name}_conflict")

    if event_type == "shell_background_task":
        if tool_name != "shell":
            return None, _malformed(row, reason="shell_background_terminal_tool_name_invalid")
        command_id = _normalize_text(result_ssot.get("command_id"))
        if command_id != tool_task_id:
            return None, _malformed(row, reason="shell_background_terminal_command_identity_conflict")

    return (
        BackgroundTaskTerminalFact(
            identity=BackgroundTaskIdentity(
                parent_execution_id=parent_execution_id,
                tool_task_id=tool_task_id,
                tool_name=tool_name,
                tool_call_id=ssot_tool_call_id,
            ),
            journal_seq=_normalize_seq(getattr(row, "seq", None)),
            journal_id=_journal_id(row),
            event_type=event_type,
            terminal_status=terminal_status,
            fact_data=clone_json_value(dict(data)),
        ),
        None,
    )


def _merge_identity_tool_call_id(
    current: BackgroundTaskIdentity,
    incoming: BackgroundTaskIdentity,
) -> BackgroundTaskIdentity | None:
    if current.pair_key != incoming.pair_key:
        raise ValueError("background identity pair keys differ")
    current_call = current.tool_call_id
    incoming_call = incoming.tool_call_id
    if current_call and incoming_call and current_call != incoming_call:
        return None
    return BackgroundTaskIdentity(
        parent_execution_id=current.parent_execution_id,
        tool_task_id=current.tool_task_id,
        tool_name=current.tool_name,
        tool_call_id=current_call or incoming_call,
    )


def evaluate_background_execution_leaf_from_rows(
    rows: Iterable[Any],
    *,
    execution_id: Any,
    final_synthesis_input_cursor: Mapping[str, Any],
) -> BackgroundExecutionLeafEvaluation:
    normalized_execution_id = str(UUID(str(execution_id)))
    cursor = validate_final_synthesis_input_cursor(
        dict(final_synthesis_input_cursor),
        expected_execution_id=normalized_execution_id,
    )
    cursor_identity = BackgroundLeafCursorIdentity(
        execution_id=normalized_execution_id,
        journal_seq=cursor["journal_seq"],
        pending_input_revision=cursor["pending_input_revision"],
    )

    starts_by_key: dict[tuple[str, str, str], BackgroundTaskStartEvidence] = {}
    terminal_facts_by_key: dict[tuple[str, str, str], BackgroundTaskTerminalFact] = {}
    malformed: list[BackgroundTaskMalformedEvidence] = []

    ordered_rows = sorted(
        rows,
        key=lambda row: (
            _normalize_seq(getattr(row, "seq", None)),
            _normalize_text(getattr(row, "journal_id", None)) or "",
        ),
    )
    for row in ordered_rows:
        event_type = _normalize_text(getattr(row, "event_type", None))
        if event_type not in _RELEVANT_EVENT_TYPES:
            continue
        data, envelope_error = _event_data(row, execution_id=normalized_execution_id)
        if envelope_error is not None:
            malformed.append(envelope_error)
            continue
        assert data is not None

        if event_type == "tool_result":
            start, start_error = _parse_start(
                row,
                execution_id=normalized_execution_id,
                data=data,
            )
            if start_error is not None:
                malformed.append(start_error)
                continue
            if start is None:
                continue
            key = start.identity.pair_key
            existing = starts_by_key.get(key)
            if existing is None:
                starts_by_key[key] = start
                continue
            merged_identity = _merge_identity_tool_call_id(existing.identity, start.identity)
            if merged_identity is None:
                malformed.append(_malformed(row, reason="duplicate_background_start_tool_call_conflict"))
                continue
            starts_by_key[key] = BackgroundTaskStartEvidence(
                identity=merged_identity,
                journal_seq=min(existing.journal_seq, start.journal_seq),
                journal_id=existing.journal_id if existing.journal_seq <= start.journal_seq else start.journal_id,
            )
            continue

        terminal, terminal_error = _parse_terminal_fact(
            row,
            execution_id=normalized_execution_id,
            data=data,
        )
        if terminal_error is not None:
            malformed.append(terminal_error)
            continue
        assert terminal is not None
        key = terminal.identity.pair_key
        existing_terminal = terminal_facts_by_key.get(key)
        if existing_terminal is None:
            terminal_facts_by_key[key] = terminal
            continue
        merged_identity = _merge_identity_tool_call_id(
            existing_terminal.identity,
            terminal.identity,
        )
        if merged_identity is None:
            malformed.append(_malformed(row, reason="duplicate_background_terminal_tool_call_conflict"))
            continue
        if existing_terminal.terminal_status != terminal.terminal_status:
            malformed.append(_malformed(row, reason="duplicate_background_terminal_status_conflict"))
            continue
        if terminal.journal_seq < existing_terminal.journal_seq:
            terminal_facts_by_key[key] = BackgroundTaskTerminalFact(
                identity=merged_identity,
                journal_seq=terminal.journal_seq,
                journal_id=terminal.journal_id,
                event_type=terminal.event_type,
                terminal_status=terminal.terminal_status,
                fact_data=terminal.fact_data,
            )
        elif merged_identity != existing_terminal.identity:
            terminal_facts_by_key[key] = BackgroundTaskTerminalFact(
                identity=merged_identity,
                journal_seq=existing_terminal.journal_seq,
                journal_id=existing_terminal.journal_id,
                event_type=existing_terminal.event_type,
                terminal_status=existing_terminal.terminal_status,
                fact_data=existing_terminal.fact_data,
            )

    pairs: list[BackgroundTaskTerminalPair] = []
    unresolved: list[BackgroundTaskUnresolvedEvidence] = []
    late_facts: list[BackgroundTaskTerminalFact] = []
    for key, start in sorted(starts_by_key.items(), key=lambda item: item[1].journal_seq):
        terminal = terminal_facts_by_key.get(key)
        merged_identity = start.identity
        if terminal is not None:
            merged = _merge_identity_tool_call_id(start.identity, terminal.identity)
            if merged is None:
                malformed.append(
                    BackgroundTaskMalformedEvidence(
                        journal_seq=terminal.journal_seq,
                        event_type=terminal.event_type,
                        reason="background_start_terminal_tool_call_conflict",
                        journal_id=terminal.journal_id,
                    )
                )
                continue
            merged_identity = merged
            start = BackgroundTaskStartEvidence(
                identity=merged_identity,
                journal_seq=start.journal_seq,
                journal_id=start.journal_id,
            )
            terminal = BackgroundTaskTerminalFact(
                identity=merged_identity,
                journal_seq=terminal.journal_seq,
                journal_id=terminal.journal_id,
                event_type=terminal.event_type,
                terminal_status=terminal.terminal_status,
                fact_data=terminal.fact_data,
            )

        if start.journal_seq > cursor_identity.journal_seq:
            unresolved.append(
                BackgroundTaskUnresolvedEvidence(
                    identity=merged_identity,
                    start_journal_seq=start.journal_seq,
                    reason="start_ack_after_final_synthesis_cursor",
                    terminal_journal_seq=terminal.journal_seq if terminal is not None else None,
                    terminal_event_type=terminal.event_type if terminal is not None else None,
                )
            )
            if terminal is not None and terminal.journal_seq > cursor_identity.journal_seq:
                late_facts.append(terminal)
            continue
        if terminal is None:
            unresolved.append(
                BackgroundTaskUnresolvedEvidence(
                    identity=merged_identity,
                    start_journal_seq=start.journal_seq,
                    reason="terminal_fact_missing",
                )
            )
            continue
        if terminal.journal_seq > cursor_identity.journal_seq:
            unresolved.append(
                BackgroundTaskUnresolvedEvidence(
                    identity=merged_identity,
                    start_journal_seq=start.journal_seq,
                    reason="terminal_fact_after_final_synthesis_cursor",
                    terminal_journal_seq=terminal.journal_seq,
                    terminal_event_type=terminal.event_type,
                )
            )
            late_facts.append(terminal)
            continue
        pairs.append(BackgroundTaskTerminalPair(start=start, terminal=terminal))

    for key, terminal in sorted(
        terminal_facts_by_key.items(),
        key=lambda item: item[1].journal_seq,
    ):
        if key in starts_by_key:
            continue
        malformed.append(
            BackgroundTaskMalformedEvidence(
                journal_seq=terminal.journal_seq,
                event_type=terminal.event_type,
                reason="background_terminal_without_canonical_start_ack",
                journal_id=terminal.journal_id,
            )
        )
        if terminal.journal_seq > cursor_identity.journal_seq:
            late_facts.append(terminal)

    parsed_starts = tuple(sorted(starts_by_key.values(), key=lambda item: item.journal_seq))
    terminal_pairs = tuple(sorted(pairs, key=lambda item: item.start.journal_seq))
    unresolved_identities = tuple(sorted(unresolved, key=lambda item: item.start_journal_seq))
    malformed_evidence = tuple(
        sorted(malformed, key=lambda item: (item.journal_seq, item.event_type, item.reason))
    )
    terminal_facts_after_cursor = tuple(
        sorted(
            # A receipt can pair an ACK inside a sealed prefix. Outside it the
            # ACK stays unresolved, but there is no successor to materialize.
            {fact.identity.pair_key: fact for fact in late_facts
             if fact.event_type != TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE}.values(),
            key=lambda item: item.journal_seq,
        )
    )
    return BackgroundExecutionLeafEvaluation(
        is_leaf=not unresolved_identities and not malformed_evidence,
        cursor_identity=cursor_identity,
        parsed_starts=parsed_starts,
        terminal_pairs=terminal_pairs,
        unresolved_identities=unresolved_identities,
        malformed_evidence=malformed_evidence,
        terminal_facts_after_cursor=terminal_facts_after_cursor,
    )


async def evaluate_background_execution_leaf(
    db: Any,
    *,
    execution_id: Any,
    final_synthesis_input_cursor: Mapping[str, Any],
) -> BackgroundExecutionLeafEvaluation:
    normalized_execution_id = str(UUID(str(execution_id)))
    try:
        result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == UUID(normalized_execution_id),
                ExecutionEventJournal.event_type.in_(_RELEVANT_EVENT_TYPES),
            )
            .order_by(
                ExecutionEventJournal.seq.asc(),
                ExecutionEventJournal.created_at.asc(),
                ExecutionEventJournal.journal_id.asc(),
            )
        )
        rows = list(result.scalars().all())
    except Exception as exc:
        raise BackgroundLeafEvaluationError(
            "Failed to read durable background-task journal evidence"
        ) from exc
    try:
        return evaluate_background_execution_leaf_from_rows(
            rows,
            execution_id=normalized_execution_id,
            final_synthesis_input_cursor=final_synthesis_input_cursor,
        )
    except BackgroundLeafEvaluationError:
        raise
    except Exception as exc:
        raise BackgroundLeafEvaluationError(
            "Failed to parse durable background-task journal evidence"
        ) from exc


__all__ = [
    "BackgroundExecutionLeafEvaluation",
    "BackgroundLeafCursorIdentity",
    "BackgroundLeafEvaluationError",
    "BackgroundTaskIdentity",
    "BackgroundTaskMalformedEvidence",
    "BackgroundTaskStartEvidence",
    "BackgroundTaskTerminalFact",
    "BackgroundTaskTerminalPair",
    "BackgroundTaskUnresolvedEvidence",
    "evaluate_background_execution_leaf",
    "evaluate_background_execution_leaf_from_rows",
]
