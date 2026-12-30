"""Bounded review-budget projection of the existing execution journal.

No second ledger and no capsule authority. Only server-written DTT markers carry
budget state. Restart links require the durable FK AND the predecessor's atomic
startup-recovery fact/capsule. Missing native observations never count as progress.
Tool barriers may be inspected to recognize crash-gap maintenance, never executed.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.execution.browser_auth_wait import BROWSER_AUTH_RESUME_SOURCE
from kait_os_main.core.execution.processor_types.mixins.recursion.semantic_work_containment import (
    MaintenanceFamily, SemanticWorkContainment, WorkReview,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.services.execution.durable_transition_barrier import (
    DURABLE_TRANSITION_DATA_FIELD, DurableTransitionSpec, ReceiptRequirement,
    commit_transition, transition_receipt_from_committed_journal_row,
    validate_transition_receipt,
)
from kait_os_main.services.execution.restart_history_routing import _matches_restart_input_contract
from kait_os_main.utils.json_utils import safe_json_dumps

EVENT = 'semantic_work_review_budget'
SOURCE = 'recursion_semantic_work_budget'
SCHEMA = 'kait.semantic_work_budget.v1'
_PHASES = {'clear', 'seen', 'review_pending', 'review_delivered', 'exhausted'}
_KINDS = {'plan_bookkeeping', 'python_reference_maintenance'}
_MAX_ROWS = 5000
_MAX_CHAIN = 32


def _digest(value):
    return sha256(safe_json_dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _data(row):
    payload = row.payload
    return payload.get('data', {}) if isinstance(payload, dict) else {}


def _ref(row):
    return {'execution_id': str(row.execution_id), 'seq': row.seq} if row else None


def _owner_turn_sources() -> frozenset[str]:
    """Sources that begin a new Owner turn instead of resuming the predecessor.

    Imported lazily: the owner-login producer pulls in most of the execution service
    layer, and this projection must not join that import graph.
    """
    from kait_os_main.services.execution.owner_login_offer import LOGIN_FOLLOWUP_SOURCES

    return LOGIN_FOLLOWUP_SOURCES


def _card_steering_sources() -> frozenset[str]:
    """Sources for a card continuation that begins a new Owner turn.

    Deliberately separate from ``_owner_turn_sources``: that set is the login spine's own
    authorization input, and it would reject a source it never issued an offer for. This
    module only needs to know that the turn is Owner-initiated rather than a restart.
    """
    from kait_os_main.services.system.secret_delivery_steering import (
        SECRET_DELIVERY_STEERING_SOURCE,
    )

    return frozenset({SECRET_DELIVERY_STEERING_SOURCE})


def _park_continuation_sources() -> frozenset[str]:
    """Sources that resume a park continuation rather than a restart.

    Lazy for the same reason as ``_owner_turn_sources``: the park spine pulls in
    the execution service layer, which must not join this projection's imports.
    """
    from kait_os_main.services.execution.park_evidence import park_continuation_sources

    return park_continuation_sources()


class _RecoveryCoverageReview(WorkReview):
    @property
    def message(self):
        return (
            'Evidence review required: historical semantic-work coverage is incomplete. '
            'Missing call/result or native observations are unknown, not progress and not '
            'proof of repeated maintenance. The prior budget and recorded results are preserved. '
            'Do not replay recorded actions to reconstruct missing evidence. Verify uncertain '
            'boundaries with independent read-only observations; continue only from settled '
            'facts, change the approach, or finish with an honest incomplete/blocked diagnosis. '
            'Any newly identified maintenance family still receives a bounded review, not '
            'a fresh allowance to repeat work.'
        )


class DurableSemanticWorkBudget:
    """One execution-chain projection; all public mutations await fresh commit proof."""
    def __init__(self, *, unit_of_work, execution_id, user_id, session_id, ai_instance_id):
        self.uow = unit_of_work
        self.execution_id = str(UUID(str(execution_id)))
        self.scope = {k: str(UUID(str(v))) for k, v in {
            'user_id': user_id, 'session_id': session_id, 'ai_instance_id': ai_instance_id}.items()}
        self.family = None
        self.phase = 'clear'
        self.previous = None
        self.work_link = None
        self.loaded = False
        self.recovery_uncertain = False
        self.tail = 0
        self.owner_input_ref = None
        self.process_generation = None

    def _owner(self, value):
        if value is None or any(str(getattr(value, k, None)) != v for k, v in self.scope.items()):
            raise ValueError('semantic budget owner mismatch or missing owner')

    async def _validated_marker(self, row):
        self._owner(row)
        if row.source != SOURCE:
            raise ValueError('semantic budget marker has foreign producer')
        receipt = transition_receipt_from_committed_journal_row(row)
        result = await validate_transition_receipt(receipt, unit_of_work=self.uow,
            requirement=ReceiptRequirement(expected_transition_kind=EVENT,
                expected_execution_id=str(row.execution_id),
                expected_user_id=self.scope['user_id'], expected_session_id=self.scope['session_id'],
                expected_ai_instance_id=self.scope['ai_instance_id'],
                allow_execution_state_status_drift=True))
        if not result.accepted:
            raise ValueError('semantic budget marker receipt verification required')
        value = dict(_data(row)); value.pop(DURABLE_TRANSITION_DATA_FIELD, None)
        if value.pop('execution_id', None) != str(row.execution_id):
            raise ValueError('semantic budget envelope execution mismatch')
        if (set(value) != {'schema_version', 'work_link', 'previous', 'kind', 'digest',
                          'phase', 'occurrence_digest', 'settled_cut', 'recovery_uncertain'}
                or value['schema_version'] != SCHEMA or value['phase'] not in _PHASES
                or value['work_link'] != self.work_link or value['previous'] != self.previous
                or type(value['settled_cut']) is not int or not 0 <= value['settled_cut'] < row.seq
                or type(value['recovery_uncertain']) is not bool):
            raise ValueError('semantic budget schema, work link or ordering mismatch')
        kind, digest = value['kind'], value['digest']
        if kind is not None and (kind not in _KINDS or not isinstance(digest, str)
                or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)):
            raise ValueError('semantic budget family invalid')
        if (kind is None) != (digest is None) or (kind is None and value['phase'] != 'clear'
                and not (value['recovery_uncertain'] and value['phase'] in {'review_pending', 'review_delivered'})):
            raise ValueError('semantic budget phase/family mismatch')
        self.family = MaintenanceFamily(kind, digest) if kind else None
        self.phase, self.previous = value['phase'], _ref(row)
        self.recovery_uncertain = value['recovery_uncertain']

    async def load(self):
        if self.loaded:
            return
        self.family, self.phase, self.previous = None, 'clear', None
        self.recovery_uncertain, self.owner_input_ref = False, None
        from kait_os_main.services.execution.recursion_hitl_resume_admission import (
            RECURSION_HITL_RESUME_INPUT_SOURCE,
            load_recursion_hitl_recovery_cut,
        )
        chain, visited, eid = [], set(), self.execution_id
        # Materialize bounded source evidence; no DB scope survives provider/tool I/O.
        async with self.uow.open('execution.semantic_budget.read') as db:
            for _ in range(_MAX_CHAIN):
                if eid in visited:
                    raise ValueError('semantic budget restart chain cycle')
                visited.add(eid)
                state = await db.get(ExecutionState, UUID(eid))
                self._owner(state)
                rows = list((await db.execute(select(ExecutionEventJournal).where(
                    ExecutionEventJournal.execution_id == UUID(eid)).order_by(
                    ExecutionEventJournal.seq).limit(_MAX_ROWS + 1))).scalars().all())
                if len(rows) > _MAX_ROWS:
                    raise ValueError('semantic budget journal window incomplete')
                for expected, row in enumerate(rows, 1):
                    self._owner(row)
                    if row.seq != expected:
                        raise ValueError('semantic budget journal ordering gap')
                chain.append((state, rows))
                source = state.recovery_source_execution_id
                if source is None:
                    if (state.input_data or {}).get('source') in ('restart_continuation', RECURSION_HITL_RESUME_INPUT_SOURCE):
                        raise ValueError('semantic budget capsule without durable predecessor')
                    break
                source_name = (state.input_data or {}).get('source')
                if source_name in (BROWSER_AUTH_RESUME_SOURCE, RECURSION_HITL_RESUME_INPUT_SOURCE):
                    eid = str(source)
                    continue  # validated against the predecessor journal below
                if source_name in _owner_turn_sources():
                    # A login follow-up begins a new Owner turn, it does not resume the
                    # predecessor: the card submission arrives like any other Owner
                    # steering input and the predecessor execution already completed.
                    # Its recovery FK records provenance only, so there is no restart
                    # contract to verify and no inherited allowance to protect. Stopping
                    # the chain here keeps the Owner boundary authoritative instead of
                    # demanding restart proof that a steering turn can never carry.
                    break
                if source_name in _card_steering_sources():
                    # A secret-card continuation has the same shape as a login follow-up: the
                    # Owner pressed a card and the successor begins a new Owner turn. Its
                    # recovery FK records provenance only, so there is no restart capsule to
                    # verify and no inherited allowance to protect. Without this branch every
                    # secret-card continuation died on its first provider iteration with
                    # 'forged restart input', which made the card's steering unusable.
                    break
                if source_name in _park_continuation_sources():
                    # A park continuation resumes its own predecessor, exactly like a
                    # browser-auth continuation: the successor FK and the committed
                    # evidence/link pair are the proof, not a restart capsule. Without
                    # this branch every park successor died here on its first provider
                    # iteration, which made the whole park feature unusable.
                    eid = str(source)
                    continue  # validated against the predecessor journal below
                if not _matches_restart_input_contract(state=state, current_execution_id=eid,
                        source_execution_id=str(source), session_id=self.scope['session_id'],
                        ai_instance_id=self.scope['ai_instance_id']):
                    raise ValueError(f'semantic budget forged restart input: {source_name}')
                eid = str(source)
            else:
                raise ValueError('semantic budget restart chain exceeds bound')
        chain.reverse()
        self.work_link = _digest({'root_execution_id': str(chain[0][0].execution_id), **self.scope})
        for index, (state, rows) in enumerate(chain):
            if index + 1 < len(chain):
                successor = chain[index + 1][0]
                if successor.input_data.get('source') == BROWSER_AUTH_RESUME_SOURCE:
                    from kait_os_main.services.execution.browser_auth_wait import load_browser_auth_link

                    async with self.uow.open('execution.semantic_budget.browser_auth_link') as db:
                        _, wait_row = await load_browser_auth_link(
                            db, source=state, successor=successor,
                            turn_id=successor.input_data['metadata']['turn_id'],
                        )
                        cut = wait_row.seq - 1
                elif successor.input_data.get('source') == RECURSION_HITL_RESUME_INPUT_SOURCE:
                    cut = await load_recursion_hitl_recovery_cut(
                        unit_of_work=self.uow, source=state, successor=successor,
                    )
                    if not 0 <= cut < len(rows):
                        raise ValueError('semantic budget invalid recursion HITL recovery cut')
                elif successor.input_data.get('source') in _park_continuation_sources():
                    from kait_os_main.services.execution.park_evidence import load_park_recovery_cut

                    async with self.uow.open('execution.semantic_budget.park_link') as db:
                        cut = await load_park_recovery_cut(
                            db, source=state, successor=successor,
                            turn_id=successor.input_data['metadata']['turn_id'],
                        )
                else:
                    capsule = successor.input_data['metadata']['runtime_resume_capsule']
                    matches = [r for r in rows if r.source == 'startup_execution_recovery'
                        and r.event_type in {'pipeline_interrupted', 'restart_recovery_decision'}
                        and _data(r).get('continuation_execution_id') == str(successor.execution_id)
                        and _data(r).get('recovery_disposition') == 'continuation_created'
                        and _data(r).get('runtime_resume_capsule') == capsule]
                    if len(matches) != 1 or state.recovery_disposition != 'continuation_created':
                        raise ValueError('semantic budget restart link has no atomic recovery fact')
                    cut = capsule.get('durable_boundary', {}).get('latest_event_seq')
                    if type(cut) is not int or not 0 <= cut < matches[0].seq:
                        raise ValueError('semantic budget invalid recovery cut')
                if any(r.event_type == EVENT and r.seq > cut for r in rows):
                    raise ValueError('semantic budget late source marker beyond recovery cut')
                rows = [r for r in rows if r.seq <= cut]
            marker_seq = 0
            for row in rows:
                if row.event_type == 'input_injection' and await self._apply_owner_input(row, rows):
                    marker_seq = row.seq  # old work before a proved Owner boundary is not inherited
                if row.event_type == EVENT:
                    await self._validated_marker(row)
                    marker_seq = row.seq
            # Anything after the last marker is not verified progress. Recognize
            # only exact settled call/result pairs; never dispatch/replay effects.
            gap = [r for r in rows if r.seq > marker_seq and r.source == 'recursion_tool_barrier']
            self._recover_settled_gap(gap)
            if not marker_seq and index + 1 < len(chain):
                self.recovery_uncertain = True  # legacy/native coverage is unknown
        if self.recovery_uncertain and self.phase in {'clear', 'seen'}:
            self.phase = 'review_pending'  # old/missing coverage is not a fresh three-pass allowance
        self.tail = chain[-1][1][-1].seq if chain[-1][1] else 0
        self.process_generation = chain[-1][0].process_generation
        self.loaded = True

    async def _apply_owner_input(self, row, rows):
        # Only the authenticated HTTP ingress source, not an actor claim supplied
        # by an AI/client, may open a new Owner-work scope within an execution.
        if row.source != 'execution_runner_input_injection_consumed':
            return False
        from kait_os_main.services.execution.actor_input_transition_barrier import (
            _command_from_committed_row, consumed_input_injection_idempotency_key,
        )
        candidates = [r for r in rows if r.event_type == 'actor_input_command_committed'
            and r.source == 'actor_input_command' and r.seq < row.seq
            and _data(r).get('projection_source') == 'execution_router_input_injection'
            and consumed_input_injection_idempotency_key(_data(r).get('payload')) == row.idempotency_key]
        if not candidates:
            return False
        if len(candidates) != 1:
            raise ValueError('semantic budget ambiguous Owner input')
        receipt, command = _command_from_committed_row(candidates[0])
        self._owner(candidates[0])
        result = await validate_transition_receipt(receipt, unit_of_work=self.uow,
            requirement=ReceiptRequirement(expected_transition_kind='actor_input_command',
                expected_execution_id=str(row.execution_id),
                allow_execution_state_status_drift=True))
        payload = command.payload
        actor = payload.get('metadata', {}).get('actor', {})
        if (not result.accepted or actor.get('kind') != 'owner_user'
                or actor.get('origin') != 'human_input'
                or actor.get('id') != self.scope['user_id']
                or actor.get('account_id') != self.scope['user_id']
                or payload.get('user_message') != _data(row).get('user_message')):
            raise ValueError('semantic budget unverified Owner input')
        ref = _ref(row)
        if ref == self.owner_input_ref:
            return False
        self.owner_input_ref = ref
        self.work_link = _digest({'owner_input': ref, **self.scope})
        self.family, self.phase, self.recovery_uncertain = None, 'clear', False
        return True

    async def refresh_owner_input(self):
        await self.load()
        async with self.uow.open('execution.semantic_budget.owner_boundary') as db:
            rows = list((await db.execute(select(ExecutionEventJournal).where(
                ExecutionEventJournal.execution_id == UUID(self.execution_id),
                ExecutionEventJournal.event_type.in_(['actor_input_command_committed', 'input_injection'])).order_by(
                ExecutionEventJournal.seq).limit(_MAX_ROWS + 1))).scalars().all())
        if len(rows) > _MAX_ROWS:
            raise ValueError('semantic budget Owner boundary window incomplete')
        changed = False
        for row in rows:
            self._owner(row)
            if row.event_type == 'input_injection' and row.seq > self.tail:
                changed = await self._apply_owner_input(row, rows) or changed
        if changed:
            await self._write(occurrence={'kind': 'owner_input', 'ref': self.owner_input_ref})
        return changed

    @staticmethod
    def build_settled_observation(*, calls, events, group_id, native_activity=False):
        guard = SemanticWorkContainment()
        guard.observe_settled_batch(calls=calls, events=events, native_activity=native_activity)
        family = guard.family
        value = {'schema_version': SCHEMA, 'phase': 'settled_observation',
            'kind': family.kind if family else None, 'digest': family.digest if family else None,
            'native_activity': bool(native_activity), 'call_count': len(calls),
            'group_digest': _digest(group_id)}
        return value  # passed out-of-band; never read a tool/client metadata hint

    def _recover_settled_gap(self, rows):
        if not rows:
            return
        self.recovery_uncertain = True
        groups = {}
        for row in rows:
            data = _data(row)
            key = data.get('group_id')
            if not isinstance(key, str) or not key:
                return  # no occurrence proof: retain unknown coverage, not progress
            groups.setdefault(key, []).append(row)
        batches = []
        for batch in groups.values():
            starts = [r for r in batch if r.event_type == 'tool_call']
            ends = [r for r in batch if r.event_type in {'tool_result', 'tool_error'}]
            if not ends or len(starts) != len(ends):
                # Historical barriers include result-only fold activations, and
                # a crash can leave a partial occurrence. This projection is not
                # tool-settlement/replay admission authority. Keep the previous
                # budget (especially exhausted), and let load request a bounded
                # evidence review for clear/seen state instead of crashing the
                # entire processor. Never synthesize a call/result or reset work.
                return
            batches.append((starts, ends))
        # Preflight the WHOLE gap before applying any observation. Otherwise a
        # later valid pair/native proof could erase an incomplete group's unknown
        # coverage, or an earlier pair could spend budget before we discover it.
        for starts, ends in batches:
            if len(starts) != 1:
                ids = [_data(r).get('tool_call_id') for r in starts]
                end_ids = [_data(r).get('tool_call_id') for r in ends]
                if None in ids or len(set(ids)) != len(ids) or set(ids) != set(end_ids):
                    raise ValueError('semantic budget mixed crash-gap identity mismatch')
                proofs = [_data(r).get('semantic_work_budget_observation') for r in ends]
                proof = proofs[0]
                if isinstance(proof, dict) and all(p == proof for p in proofs):
                    expected = {'schema_version': SCHEMA, 'phase': 'settled_observation',
                        'kind': None, 'digest': None, 'native_activity': proof.get('native_activity'),
                        'call_count': len(starts), 'group_digest': _digest(_data(starts[0])['group_id'])}
                    if proof != expected or type(proof.get('native_activity')) is not bool:
                        raise ValueError('semantic budget mixed observation proof mismatch')
                    self.family, self.phase, self.recovery_uncertain = None, 'clear', False
                continue  # without a manifest this remains unknown, not progress
            call, result = _data(starts[0]), _data(ends[0])
            if (starts[0].seq >= ends[0].seq or call.get('tool_call_id') != result.get('tool_call_id')
                    or not call.get('tool_call_id') or call.get('tool_name') != result.get('tool_name')):
                raise ValueError('semantic budget crash-gap settlement identity/order mismatch')
            if result.get('status') != 'completed':
                continue  # an observed failure is not successful maintenance or progress
            calls = [{'id': call['tool_call_id'], 'name': call.get('tool_name'),
                'args': call.get('tool_args', call.get('arguments'))}]
            events = [{'event': ends[0].event_type, 'data': {
                'tool_call_id': result['tool_call_id'], 'result': result.get('result'),
                'is_error': ends[0].event_type == 'tool_error'}}]
            proof = result.get('semantic_work_budget_observation')
            native = proof.get('native_activity') if isinstance(proof, dict) else None
            guard = SemanticWorkContainment()
            guard.family = self.family
            guard.reviewed = self.phase in {'review_delivered', 'exhausted'} and native is False
            review = guard.observe_settled_batch(calls=calls, events=events, native_activity=native is True)
            exact = SemanticWorkContainment()
            exact.observe_settled_batch(calls=calls, events=events, native_activity=native is True)
            expected = {'schema_version': SCHEMA, 'phase': 'settled_observation',
                'kind': exact.family.kind if exact.family else None,
                'digest': exact.family.digest if exact.family else None,
                'native_activity': native, 'call_count': 1,
                'group_digest': _digest(call['group_id'])}
            if proof is not None and (type(native) is not bool or proof != expected):
                raise ValueError('semantic budget invalid native/settlement observation')
            if proof is not None:
                if self.recovery_uncertain and self.family is None and guard.family is not None:
                    review = WorkReview(guard.family, stop=False)
                self.recovery_uncertain = False
                self.family = guard.family
                self.phase = ('clear' if guard.family is None else
                    'exhausted' if review and review.stop else
                    'review_pending' if review else 'seen')
            elif guard.family is not None:
                # Old writers did not prove native coverage. Never infer that a
                # missing native observation was independent progress OR absence.
                self.family, self.phase = guard.family, 'review_pending'

    async def _write(self, *, occurrence):
        data = {'schema_version': SCHEMA, 'work_link': self.work_link,
            'previous': self.previous, 'kind': self.family.kind if self.family else None,
            'digest': self.family.digest if self.family else None, 'phase': self.phase,
            'occurrence_digest': _digest(occurrence),
            'recovery_uncertain': self.recovery_uncertain}
        identity = _digest({'execution_id': self.execution_id, **data})

        async def check_predecessor(db, _spec):
            # Same lock order as terminal/sensor writers: state row, then the
            # journal owner's transaction-scoped sequence lock. Hold both until
            # DTT commit/rollback, never across provider/tool I/O. Refresh the
            # identity-mapped state DTT already loaded BEFORE waiting for locks.
            current = (await db.execute(select(ExecutionState).where(
                ExecutionState.execution_id == UUID(self.execution_id)).with_for_update()
                .execution_options(populate_existing=True))).scalar_one_or_none()
            self._owner(current)
            from kait_os_main.services.execution.journal_writer import (
                _acquire_execution_journal_sequence_lock,
            )
            await _acquire_execution_journal_sequence_lock(db, execution_id=self.execution_id)
            if (current.recovery_disposition is not None or current.status not in {'running', 'pending'}
                    or current.process_generation != self.process_generation):
                raise ValueError('semantic budget source retired or process generation changed')
            latest = (await db.execute(select(ExecutionEventJournal).where(
                ExecutionEventJournal.execution_id == UUID(self.execution_id),
                ExecutionEventJournal.event_type == EVENT).order_by(
                ExecutionEventJournal.seq.desc()).limit(1))).scalar_one_or_none()
            expected_here = (self.previous if self.previous is not None
                and self.previous['execution_id'] == self.execution_id else None)
            if _ref(latest) != expected_here:
                raise ValueError('semantic budget concurrent/stale projection')

        async def finalize_cut(db, spec):
            # A heartbeat/perception/progress append is not a competing budget
            # decision. Bind the actual cut and deterministic identity INSIDE the
            # locked producer transaction, not an out-of-transaction journal OCC.
            last = (await db.execute(select(ExecutionEventJournal.seq).where(
                ExecutionEventJournal.execution_id == UUID(self.execution_id)).order_by(
                ExecutionEventJournal.seq.desc()).limit(1))).scalar_one_or_none()
            committed_data = {**data, 'settled_cut': last or 0}
            committed_identity = _digest({'execution_id': self.execution_id, **committed_data})
            return replace(spec, data=committed_data, transition_id=committed_identity,
                idempotency_key=f'{SOURCE}:{committed_identity}', expected_predecessor_seq=last or 0)

        receipt = await commit_transition(DurableTransitionSpec(
            transition_kind=EVENT, transition_id=identity, execution_id=self.execution_id,
            event_type=EVENT, idempotency_key=f'{SOURCE}:{identity}', data=data,
            source=SOURCE, process_generation=self.process_generation,
            require_process_generation=self.process_generation is not None, **self.scope), unit_of_work=self.uow,
            pre_journal_participants=(check_predecessor,),
            post_pre_journal_spec_finalizer=finalize_cut)
        # commit_transition returns only after fresh read-back, including commit-unknown resolution.
        self.previous = {'execution_id': self.execution_id, 'seq': receipt.committed_seq}
        self.tail = receipt.committed_seq

    async def observe(self, *, calls, events, occurrence, native_activity=False):
        await self.load()
        if not calls and not events and not native_activity:
            return None
        guard = SemanticWorkContainment()
        guard.family = self.family
        guard.reviewed = self.phase in {'review_delivered', 'exhausted'}
        review = guard.observe_settled_batch(calls=calls, events=events, native_activity=native_activity)
        old = (self.family, self.phase)
        if self.recovery_uncertain and self.family is None and guard.family is not None:
            # Unknown legacy coverage must not buy another first-three allowance.
            # Review the newly identified family, never stop it before that review.
            review = WorkReview(guard.family, stop=False)
        self.recovery_uncertain = False  # this observation exists; a lost one cannot enter here
        self.family = guard.family
        if self.family is None:
            self.phase = 'clear'
        elif review:
            self.phase = 'exhausted' if review.stop else 'review_pending'
        else:
            self.phase = 'seen'
        # No marker for token-only/empty cycles. A real settled unknown or native
        # observation can leave this narrow episode; a lost observation cannot.
        if calls or events or native_activity or old != (self.family, self.phase):
            try:
                await self._write(occurrence=occurrence)
            except BaseException:
                self.loaded = False
                raise
        return review

    async def review_delivered(self):
        await self.load()
        if self.phase != 'review_pending':
            return
        self.phase = 'review_delivered'
        try:
            await self._write(occurrence={'kind': 'provider_review_response', 'previous': self.previous})
        except BaseException:
            self.loaded = False
            raise

    @property
    def pending_review(self):
        if self.phase != 'review_pending':
            return None
        review_type = _RecoveryCoverageReview if self.recovery_uncertain else WorkReview
        return review_type(self.family or MaintenanceFamily('recovery_unverified', self.work_link), stop=False)
