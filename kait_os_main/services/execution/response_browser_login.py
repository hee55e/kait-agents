"""Publish a protected offer from the public assistant stream or verified terminal response."""
from __future__ import annotations

import json
import logging
import re

from kait_os_main.services.identity.login_credential_vault import canonical_origin

logger = logging.getLogger(__name__)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)$")
_DIRECTIVE_OPEN = re.compile(r'^```kait-login[ \t]*$')
_DIRECTIVE_CLOSE = re.compile(r'^`{3,}[ \t]*$')


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate response login field')
    return result


def response_login_origins(value: object) -> tuple[str, ...]:
    """Every independently valid `kait-login` declaration, in declaration order.

    A reply may present several protected sign-in cards, one per site it needs. The count is not
    an authority claim: each declaration is matched to its own committed offer, so a second card
    is another destination rather than a second claim on the same one. Any malformed declaration
    still fails the whole value closed, and a repeated origin collapses to one card because it is
    the same offer.
    """
    if isinstance(value, list):
        # Conflicting declarations in different canonical parts must fail closed.
        value = '\n\n'.join(p['text'] for p in value if isinstance(p, dict)
                            and p.get('type') == 'text' and isinstance(p.get('text'), str))
    if not isinstance(value, str):
        return ()
    origins = []
    fence = None
    body = None
    for line in value.split('\n'):
        line = line.removesuffix('\r')
        match = _FENCE.fullmatch(line)
        if fence is None:
            if match and (match[1][0] != '`' or '`' not in match[2]):
                fence = match[1]
                body = [] if _DIRECTIVE_OPEN.fullmatch(line) else None
        elif match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
            if body is not None:
                if not _DIRECTIVE_CLOSE.fullmatch(line):
                    return ()
                try:
                    payload = json.loads('\n'.join(body), object_pairs_hook=_unique_pairs)
                    if type(payload) is not dict or payload.keys() != {'origin'}:
                        return ()
                    raw = payload['origin']
                    if (type(raw) is not str or not re.fullmatch(r'https://[a-z0-9.\-]+(?::[1-9][0-9]{0,4})?', raw)
                            or canonical_origin(raw) != raw or (':' in raw[8:] and not 1 <= int(raw.rsplit(':', 1)[1]) < 65536)
                            or raw.endswith(':443')):
                        return ()
                    origins.append(raw)
                except (ValueError, RecursionError):
                    return ()
            fence = body = None
        elif body is not None:
            if body or len(line) > 512:
                return ()
            body.append(line)
    if body is not None:
        # An unterminated declaration is not a card.
        return ()
    # A repeated origin is the same offer, not a second card.
    return tuple(dict.fromkeys(origins))


def response_login_origin(value: object) -> str | None:
    """The one unambiguous declaration, or None when the value declares zero or several."""
    origins = response_login_origins(value)
    return origins[0] if len(origins) == 1 else None


class ResponseLoginStream:
    """Recognize a complete directive in ordered public assistant text, not raw provider events.

    Ordinary text stays ephemeral. Store only the current candidate line and its fence;
    each committed offer is the durable fact. Never join independent answer fragments.
    """

    def __init__(self) -> None:
        self._key = None
        self._line = ''
        self._too_long = False
        self._fence = None
        self._card = None

    def _read_line(self) -> str | None:
        line, too_long = self._line.removesuffix('\r'), self._too_long
        self._line, self._too_long = '', False
        match = None if too_long else _FENCE.fullmatch(line)
        if self._fence is None:
            if match and (match[1][0] != '`' or '`' not in match[2]):
                self._fence = match[1]
                self._card = [line] if _DIRECTIVE_OPEN.fullmatch(line) else None
        elif match and match[1][0] == self._fence[0] and len(match[1]) >= len(self._fence) and not match[2].strip():
            card = self._card
            self._fence = self._card = None
            if card is not None:
                return response_login_origin('\n'.join([*card, line]))
        elif self._card is not None:
            if too_long or len(self._card) != 1 or len(line) > 512:
                self._card = None
            else:
                self._card.append(line)
        return None

    def accept(self, event: str, data: dict, *, execution_id: str, turn_id: str) -> str | None:
        if (data.get('execution_id') != execution_id or data.get('turn_id') != turn_id
                or data.get('group_id') or data.get('parallel_group_id')):
            return None
        if self._key is not None and self._key[0] != data.get('assistant_boundary_id'):
            # Steering/compaction changes the assistant generation, not just its paragraph.
            self.__init__()
        if event in ('new_paragraph', 'tool_call', 'tool_call_start', 'final_chunk'):
            # A protocol boundary can seal a closing line without a trailing newline.
            origin = self._read_line() if self._fence is not None else None
            if event != 'final_chunk':
                self.__init__()
                return origin
            return origin or (response_login_origin(self._text(data)) if self._key is None else None)
        if event != 'llm_token':
            # Compatibility snapshots and fallback text have no exact delta identity.
            # The canonical terminal receipt, not a merged prefix, handles those.
            return None
        text = self._text(data)
        if not text:
            return None
        key = (data.get('assistant_boundary_id'), data.get('node_id'), data.get('step'), data.get('recursion_iteration'))
        if self._key != key:
            previous = self._read_line() if self._fence is not None else None
            self.__init__()
            self._key = key
            if previous:
                return previous
        for i, part in enumerate(text.split('\n')):
            if i:
                origin = self._read_line()
                if origin:
                    return origin
            if not self._too_long:
                if len(self._line) + len(part) <= 514:
                    self._line += part
                else:
                    # Remember an outer code fence even if its info string is huge.
                    opening = re.match(r'^ {0,3}(`{3,}|~{3,})', self._line + part[:515])
                    if self._fence is None and opening:
                        self._fence = opening[1]
                    self._too_long = True
        return None

    @staticmethod
    def _text(data: dict) -> str:
        delta = data.get('delta')
        if isinstance(delta, dict):
            if delta.get('type') not in (None, 'text'):
                return ''
            delta = delta.get('text')
        if isinstance(delta, str):
            return delta
        for key in ('content', 'text', 'token'):
            if isinstance(data.get(key), str):
                return data[key]
        return ''


async def issue_response_login(execution_id: str, turn_id: str, origin: str) -> bool:
    """Issue one declaration through the existing lease/Owner/recipient gates, without waiting.

    The turn this card belongs to is checked with the same `TurnAnchor` rule the one-shot secret
    card uses. Both surfaces make a claim on behalf of one turn, so both must refuse a declaration
    that cannot name it — that shared refusal is the point, not an incidental validation.
    """
    from kait_os_main.core.common.events import reset_event_trace_context, set_event_trace_context
    from kait_os_main.core.execution.turn_anchor import TurnAnchor
    from kait_os_main.services.browser.owner_login import register_browser_login
    from kait_os_main.services.execution.browser_login_input import issue_browser_login_input

    anchor = TurnAnchor.parse(execution_id, turn_id)
    if anchor is None:
        logger.warning('Response login card issuer refused an unanchored declaration')
        return False

    async def register(**scope):
        return await register_browser_login(**scope, detached=True, vault_only=True)

    token = set_event_trace_context(execution_id=str(anchor.execution_id), turn_id=anchor.turn_id)
    try:
        result = await issue_browser_login_input(site_origin=origin, fields=['identifier', 'password'], register=register)
    finally:
        reset_event_trace_context(token)
    offered = isinstance(result, dict) and result.get('status') == 'offered'
    if not offered:
        logger.warning('Response login card issuer did not commit offer: %s', result if isinstance(result, str) else 'unexpected_result')
    return offered


async def prepare_response_login(execution_id: str) -> None:
    """Use the same persisted assistant projection as completion, before releasing the lease."""
    from uuid import UUID

    from sqlalchemy import select

    from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.execution_input_metadata import extract_execution_turn_id
    from kait_os_main.services.execution.session_runnable_slot import get_bound_session_runnable_slot_receipt
    from kait_os_main.services.execution.terminalization.completion import require_verified_personal_completion_receipt

    slot = get_bound_session_runnable_slot_receipt()
    if slot is None or str(slot.execution_id) != execution_id:
        return
    try:
        async with AsyncSessionLocal() as db:
            journal = ExecutionEventJournal
            # Cheap declaration probe. Never authorize from just this marker: the
            # completion verifier below validates its exact transcript and persisted rows.
            markers = (await db.scalars(select(journal.payload['data']['content']).where(
                journal.execution_id == slot.execution_id,
                journal.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
            ).limit(2))).all()
            # The marker count is a terminalization invariant, independent of how many cards the
            # reply declares. Only the declaration check below is about this turn's cards.
            if len(markers) != 1 or not response_login_origins(markers[0]):
                return
            state = await db.get(ExecutionState, UUID(execution_id))
            receipt = await require_verified_personal_completion_receipt(
                db, state=state, execution_id=execution_id, turn_id=extract_execution_turn_id(getattr(state, 'input_data', None)),
            )
        origins = response_login_origins(receipt.verified_terminal_output)
        if not origins or receipt.canonical_message_id is None or not receipt.turn_id:
            return
        # The persisted terminal receipt supplies identity when the live lane emitted no declaration.
        for origin in origins:
            await issue_response_login(execution_id, receipt.turn_id, origin)
    except Exception as exc:
        logger.warning('Response login card could not be armed (%s)', type(exc).__name__)
