"""Read-only proof that an unpublished shell wake is no longer useful.

The command's parent and the turn reading its logs are often different. Neither
chat text nor the age of a queued wake establishes consumption. Never discard an
unread terminal result, a failed exit, or a wake already owned by a publisher.

The one exception is an explicit parent declaration: a ``status``/``logs`` call
that carries ``settle_outcome`` (``integrated`` or ``superseded``) states the
parent already owns the outcome. That declaration is journaled with the tool
call and bound to the command, so it retires the pending wake without another
owner-facing turn while the terminal fact stays in the journal for audit and
dependent continuations. A failed exit is retired only this way, never by
observation alone.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.shell_result_semantics import (
    SHELL_FINAL_STATUS_SET,
    SHELL_SETTLE_OUTCOME_SET,
)
from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    validate_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.session_continuation_contract import (
    ADMISSION_STATE_CANDIDATE,
    ADMISSION_STATE_DEFERRED,
    QUEUE_STATE_NOT_ENQUEUED,
    get_session_continuation_admission,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal as Event
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.tool_occurrence_settlement import shell_background_terminal_settlements


@dataclass(frozen=True)
class _Command:
    parent: UUID
    command: str
    call: str
    user: UUID
    session: UUID
    ai: UUID

    def scope(self):
        return (Event.user_id == self.user, Event.session_id == self.session, Event.ai_instance_id == self.ai)


def _wake(row: ExecutionState) -> tuple[_Command, str] | None:
    # Lazy: the scheduler uses the session admission service.
    from kait_os_main.services.execution import shell_background_task_continuation_scheduler as shell

    marker = get_session_continuation_admission(row)
    source = shell.SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE
    if (marker.get('source') != source or row.status != ExecutionStatus.PENDING
            or marker.get('state') not in (ADMISSION_STATE_CANDIDATE, ADMISSION_STATE_DEFERRED)
            or marker.get('queue_state') != QUEUE_STATE_NOT_ENQUEUED or marker.get('enqueue_claim_token')):
        return None
    metadata = row.input_data['metadata']
    meta = metadata.get(shell.SHELL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY)
    if not isinstance(meta, dict) or metadata.get('source') != source or row.input_data.get('source') != source:
        return None
    try:
        parent = UUID(str(meta.get('parent_execution_id')))
    except ValueError:
        return None
    command, call = meta.get('command_id'), meta.get('tool_call_id')
    event = meta.get('event_type')
    if (not isinstance(command, str) or not command or not isinstance(call, str) or not call
            or meta.get('parent_session_id') != str(row.session_id)
            or meta.get('parent_ai_instance_id') != str(row.ai_instance_id)
            or meta.get('continuation_execution_id') != str(row.execution_id)
            or metadata.get('event_type') != event):
        return None
    if event == shell.SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE:
        sequence = meta.get('notification_seq')
        if type(sequence) is not int or sequence < 1:
            return None
        expected = shell.build_shell_output_match_continuation_execution_id(
            parent_execution_id=parent, command_id=command, notification_seq=sequence,
        )
        kind = 'progress'
    elif event == 'shell_background_terminal' and isinstance(meta.get('status'), str) and meta.get('status'):
        expected = shell.build_shell_background_task_continuation_execution_id(
            parent_execution_id=parent, command_id=command, status=meta.get('status'),
        )
        # A successful exit may be retired by observation alone; every other
        # terminal outcome is retired only by an explicit parent declaration.
        kind = 'success' if meta.get('status') == 'done' and meta.get('exit_code') == 0 else 'terminal'
    else:
        return None
    if row.execution_id != expected:
        return None
    return _Command(parent, command, call, row.user_id, row.session_id, row.ai_instance_id), kind


async def _terminal(db: AsyncSession, key: _Command) -> Event | None:
    # Indexed by (execution_id, idempotency_key), once per command, not per line.
    facts = (await db.scalars(select(Event).where(
        *key.scope(), Event.execution_id == key.parent, Event.source == 'shell_background_task',
        Event.event_type == 'shell_background_task',
        Event.idempotency_key.in_([f'shell_background_task:{key.command}:{s}' for s in SHELL_FINAL_STATUS_SET]),
    ).limit(2))).all()
    if len(facts) != 1:
        return None
    fact = facts[0]
    data = fact.payload.get('data') if isinstance(fact.payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get('snapshot'), dict):
        return None
    snapshot = data['snapshot']
    status = data.get('status')
    if (data.get('parent_execution_id') != str(key.parent) or data.get('command_id') != key.command
            or data.get('tool_name') != 'shell' or data.get('tool_call_id') != key.call
            or data.get('event_type') != 'shell_background_terminal'
            or fact.idempotency_key != f'shell_background_task:{key.command}:{status}'
            or snapshot.get('command_id') != key.command or snapshot.get('status') != status):
        return None
    return fact


async def _successful_reader(db: AsyncSession, key: _Command, fact: Event) -> UUID | None:
    data = fact.payload['data']
    snapshot = data['snapshot']
    ended = snapshot.get('completed_at')
    if (data.get('status') != 'done' or data.get('command_success') is not True
            or data.get('exit_code') != 0 or snapshot.get('exit_code') != 0
            or data.get('timed_out') or data.get('terminated_by_user') or snapshot.get('capture_error')
            or type(ended) not in (int, float) or not 0 < ended < float('inf')):
        return None
    # Restrict the session/time index to post-terminal logs, not a scan of chat
    # history. A status poll or the shell's own successful exit isn't a read.
    body = Event.payload['data']
    reads = (await db.scalars(select(Event).join(
        ExecutionState, ExecutionState.execution_id == Event.execution_id,
    ).where(
        *key.scope(), Event.created_at >= fact.created_at, Event.source == 'recursion_tool_barrier',
        Event.event_type == 'tool_result', body['tool_name'].as_string() == 'shell',
        body['tool_args']['action'].as_string() == 'logs',
        body['tool_args']['command_id'].as_string() == key.command,
        ExecutionState.session_id == key.session, ExecutionState.user_id == key.user,
        ExecutionState.ai_instance_id == key.ai, ExecutionState.status == ExecutionStatus.COMPLETED,
    ).order_by(Event.created_at.desc()).limit(4))).all()
    for read in reads:
        receipt = read.payload['data']
        result, call = receipt.get('result'), receipt.get('tool_call_id')
        if (not read.turn_id or not isinstance(result, dict) or not isinstance(call, str) or not call
                or result.get('status') != 'done' or result.get('command_success') is not True
                or result.get('exit_code') != 0 or result.get('completed_at') != ended
                or result.get('truncated') is not False or result.get('error') or result.get('error_code')):
            continue
        logs = result.get('logs')
        if not isinstance(logs, list) or not logs or any(
            not isinstance(line, dict) or line.get('chunk_truncated') or not isinstance(line.get('chunk'), str)
            for line in logs
        ):
            continue
        same_reader = (*key.scope(), Event.execution_id == read.execution_id)
        occurrence = list((await db.scalars(select(Event).where(
            *same_reader, Event.event_type.in_(('tool_call_start', 'tool_call', 'tool_result', 'tool_error')),
            body['tool_call_id'].as_string() == call,
        ).order_by(Event.seq).limit(4))).all())
        if shell_background_terminal_settlements(occurrence).get(read.seq) != f'call:{call}':
            continue
        # A later call may just be a sibling in the same batch. Only the input
        # watermark frozen before final synthesis proves coverage of this read.
        projection = (await db.execute(select(Event.seq, body[FINAL_SYNTHESIS_INPUT_CURSOR_KEY]).where(
            *same_reader, Event.seq > read.seq, Event.turn_id == read.turn_id,
            Event.event_type == 'terminal_projection_committed', Event.source == 'conversation_terminal_persistence',
            body['status'].as_string() == ExecutionStatus.COMPLETED,
        ).order_by(Event.seq.desc()).limit(1))).first()
        if projection is None:
            continue
        try:
            cursor = validate_final_synthesis_input_cursor(projection[1], expected_execution_id=read.execution_id)
        except (ValueError, OverflowError):
            continue
        if read.seq <= cursor['journal_seq'] < projection[0]:
            return read.execution_id
    return None


async def _declared_settlement(db: AsyncSession, key: _Command, fact: Event) -> tuple[UUID, str] | None:
    """Retire a terminal wake the parent explicitly declared it already owns.

    The declaration rides on the observation call that carried it, so it is
    durable proof rather than inference from chat text. It only counts when the
    call that carried it was accepted: an argument the handler rejected still
    journals its intent, and that intent must not retire anything.
    """
    body = Event.payload['data']
    declarations = (await db.scalars(select(Event).where(
        *key.scope(), Event.source == 'recursion_tool_barrier',
        Event.event_type.in_(('tool_call', 'tool_call_start')),
        body['tool_name'].as_string() == 'shell',
        body['tool_args']['command_id'].as_string() == key.command,
        body['tool_args']['settle_outcome'].as_string().in_(tuple(SHELL_SETTLE_OUTCOME_SET)),
    ).order_by(Event.created_at.desc()).limit(8))).all()
    for call in declarations:
        data = call.payload['data']
        call_id, args = data.get('tool_call_id'), data.get('tool_args')
        if not isinstance(call_id, str) or not call_id or not isinstance(args, dict):
            continue
        outcome = args.get('settle_outcome')
        if outcome not in SHELL_SETTLE_OUTCOME_SET:
            continue
        accepted = (await db.scalars(select(Event).where(
            *key.scope(), Event.execution_id == call.execution_id,
            Event.event_type == 'tool_result',
            body['tool_call_id'].as_string() == call_id,
        ).order_by(Event.seq.desc()).limit(1))).all()
        if not accepted:
            continue
        result = accepted[0].payload['data'].get('result')
        if not isinstance(result, dict):
            continue
        # The declaration binds to this exact command, and only when the call
        # actually returned that command rather than a validation error.
        if result.get('command_id') != key.command or result.get('error') or result.get('error_code'):
            continue
        if outcome == 'integrated' and (
            str(result.get('status') or '').lower() not in SHELL_FINAL_STATUS_SET
            or call.created_at < fact.created_at
        ):
            # Integration needs the outcome it integrated: a terminal observation
            # of this command, made after the terminal fact exists.
            continue
        return call.execution_id, f'shell_terminal_settled_{outcome}'
    return None


async def obsolete_shell_wakes(
    db: AsyncSession, rows: list[ExecutionState],
) -> AsyncIterator[tuple[UUID, str, list[ExecutionState]]]:
    """Yield (proof owner, settlement reason, rows) under the caller's scope lock."""
    groups: dict[_Command, list[tuple[str, ExecutionState]]] = defaultdict(list)
    for row in rows:
        wake = _wake(row)
        if wake is not None:
            key, kind = wake
            groups[key].append((kind, row))
    for key, items in groups.items():
        fact = await _terminal(db, key)
        if fact is None:
            continue
        progress = [row for kind, row in items if kind == 'progress']
        if progress:
            yield key.parent, 'shell_progress_superseded_by_terminal', progress
        terminal = [row for kind, row in items if kind in {'success', 'terminal'}]
        if terminal:
            observer = await _successful_reader(db, key, fact)
            if observer is not None:
                yield observer, 'shell_terminal_already_observed', terminal
                continue
            declared = await _declared_settlement(db, key, fact)
            if declared is not None:
                owner, reason = declared
                yield owner, reason, terminal
