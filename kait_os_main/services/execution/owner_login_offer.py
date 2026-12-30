"""Durable owner login offer, exact recipient observation, and single new-turn admission.

The execution journal owns the offer and outcomes. The polling loop owns no
state or capability; the bound recipient independently revalidates every attempt.

Nothing here belongs to one site. A producer either binds a protected recipient
to a detached vault card or reports a connector callback. The former GitHub-only
managed-browser producer and its handoff bridge were removed: they were never
invoked once, so they were not a feature but an unreachable special case.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from sqlalchemy import and_, func, or_, select

from kait_os_main.core.common.events import get_event_trace_context
from kait_os_main.core.execution.browser_auth_wait import BrowserAuthPrompt
from kait_os_main.core.orchestration.graph.execution.context_keys import REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal as Journal
from kait_os_main.db_models.execution_state import ExecutionState as Execution, ExecutionStatus
from kait_os_main.services.execution import owner_input_attestation
from kait_os_main.services.execution.actor_input_transition_barrier import ACTOR_INPUT_COMMAND_EVENT_TYPE
from kait_os_main.services.execution.execution_input_metadata import extract_execution_turn_id
from kait_os_main.services.execution.execution_lease import lock_execution_state_for_owned_lease
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.process_identity import get_bound_execution_process_identity
from kait_os_main.services.execution.restart_recovery_classification import EXPLICIT_STOP_REQUESTED_EVENT_TYPE
from kait_os_main.services.execution.session_continuation_admission import (
    admit_session_continuation, lock_session_continuation_scope, mark_session_continuation_candidate,
    publish_session_continuation_exact_claim,
)
from kait_os_main.services.execution.session_runnable_slot import get_bound_session_runnable_slot_receipt

if TYPE_CHECKING:
    from kait_os_main.services.browser.login_challenge import LoginScope

# Durable names. New writes use the owner-neutral names; every read accepts the
# legacy github_login_* aliases too, so rows written before the rename keep their
# exact meaning. The old names never described this module: it always handled any
# protected origin, and the GitHub-only producer never issued a single offer.
OFFER = "owner_login_offer_committed"
EVIDENCE = "owner_login_offer_evidence_committed"
VERIFIED = "owner_login_offer_verified"
CLOSED = "owner_login_offer_closed"
STARTED = "owner_login_followup_started"
SAVE_NOTICE_SETTLED = "owner_login_save_notice_settled"
SOURCE = "owner_login_followup"
OWNER_EPOCH = "owner_login_input_epoch"
_LEGACY_OWNER_EPOCH = "github_login_owner_input_epoch"

_LEGACY_NAMES = {
    OFFER: "github_login_offer_committed",
    EVIDENCE: "github_login_offer_evidence_committed",
    VERIFIED: "github_login_offer_verified",
    CLOSED: "github_login_offer_closed",
    STARTED: "github_login_followup_started",
}
_CANONICAL_NAMES = {legacy: current for current, legacy in _LEGACY_NAMES.items()}
LEGACY_SOURCE = "github_login_followup"
# Read-side source filter: the current journal source plus its legacy alias.
SOURCE_NAMES = (SOURCE, LEGACY_SOURCE)
# Every journal source that means "this login follow-up turn". Generic restart
# recovery must never mint a second model turn for one of them.
LOGIN_FOLLOWUP_SOURCES = frozenset(SOURCE_NAMES)


def _both(name: str) -> tuple[str, str]:
    """Read-side dual naming: the current event name plus its legacy alias."""
    return (name, _LEGACY_NAMES[name])
TTL = timedelta(minutes=15)
# Preserve the legacy journal field and live-offer polling horizon. A vault-only
# card's input lifetime is derived from durable facts, not this timestamp.
PROTECTED_TTL = timedelta(days=30)
POLL_SECONDS = 5
PROTECTED_RECIPIENT = "protected_recipient"
CONNECTOR_CALLBACK = "connector_callback"
# "managed_browser" is read-only compatibility. It named one site's official
# OAuth handoff, its issue path was never invoked, and nothing may write it now.
# A durable row that still carries it stays readable but is never projected.
_READ_ONLY_PRODUCERS = frozenset({"managed_browser"})
_RECOGNIZED_PRODUCERS = {PROTECTED_RECIPIENT, CONNECTOR_CALLBACK} | _READ_ONLY_PRODUCERS
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VerificationBinding:
    """Server-assigned producer and non-secret attempt correlation (never OAuth state)."""

    producer: str
    issuer_id: str
    attempt_id: UUID

    @classmethod
    def read(cls, data: dict):
        result = cls(data["producer"], data["issuer_id"], UUID(data["attempt_id"]))
        if result.producer not in _RECOGNIZED_PRODUCERS or not result.issuer_id or not result.attempt_id.int:
            raise ValueError("Invalid durable login verifier binding")
        return result

    def journal(self) -> dict:
        return {"producer": self.producer, "issuer_id": self.issuer_id, "attempt_id": str(self.attempt_id)}


@dataclass(frozen=True, slots=True)
class VerifiedLoginEvidence:
    """Private producer handoff after server-side proof; deliberately contains no secret or browser locator."""

    execution_id: UUID
    request_id: UUID
    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    offer_seq: int
    binding: VerificationBinding


@dataclass(frozen=True, slots=True)
class Offer:
    execution_id: UUID
    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    turn_id: str
    seq: int
    owner_epoch: int
    request_id: UUID
    challenge_id: UUID
    binding: VerificationBinding
    expires_at: datetime
    protected_origin: str | None = None
    protected_recipient_kind: str = "desktop"
    protected_recipient_audience: str | None = None
    vault_only: bool = False

    @property
    def recipient_id(self) -> str:
        return self.binding.issuer_id

    def expected_evidence(self) -> VerifiedLoginEvidence:
        return VerifiedLoginEvidence(self.execution_id, self.request_id, self.user_id, self.session_id,
                                     self.ai_instance_id, self.seq, self.binding)

    @property
    def successor_id(self) -> UUID:
        return uuid5(self.request_id, "owner-login-followup")

    def card(self, status: str) -> dict:
        if self.binding.producer != PROTECTED_RECIPIENT or not self.protected_origin:
            raise ValueError("No reviewed card projection for this login offer producer")
        prompt = BrowserAuthPrompt(self.challenge_id, self.protected_origin, kind="login")
        data = prompt.live_login_data(request_id=self.request_id, execution_id=self.execution_id, session_id=self.session_id)
        # A protected card is an input window into the durable vault, not a transaction:
        # _status never expires it, so publishing an expiry timestamp would only let a
        # consumer enforce a deadline the backend does not have. The journal keeps the
        # timestamp (connector TTL and recovery windows still need it); the card does not.
        data.update(status=status, turn_id=self.turn_id, lifecycle="protected_offer_v1")
        data.pop("expires_at", None)
        if self.vault_only:
            data["presentation"] = "assistant_response"
            data["input_mode"] = "renewable_save_v1"
            if status == "verified":
                data["status"] = "saved"
        if status == "verified":
            data["successor_execution_id"] = str(self.successor_id)
        return data


def _scope(row) -> dict:
    return {name: getattr(row, name) for name in ("user_id", "session_id", "ai_instance_id")}


def _read(row) -> Offer:
    data = row.payload["data"]
    binding = VerificationBinding.read(data["verification"])
    # The journal writer normalizes trace IDs to strings on an inserted row;
    # a database read materializes UUID columns. The contract is the same.
    return Offer(UUID(str(row.execution_id)), UUID(str(row.user_id)), UUID(str(row.session_id)),
                 UUID(str(row.ai_instance_id)), str(row.turn_id), row.seq, data["owner_epoch"],
                 UUID(data["request_id"]), UUID(data["challenge_id"]), binding,
                 datetime.fromisoformat(data["expires_at"]),
                 data.get("protected_origin"), data.get("protected_recipient_kind", "desktop"),
                 data.get("protected_recipient_audience"), data.get("vault_only") is True)


async def _load(db, execution_id, *, request_id=None) -> Offer | None:
    """One committed offer for this execution, narrowed to `request_id` when the caller knows it.

    A turn may present several protected sign-in cards, so merely taking the first offer would
    answer for the wrong card. Every caller that acts on a specific card passes its request id;
    a caller that genuinely means "any offer here" must use `_load_all` and say so.
    """
    query = select(Journal).where(Journal.execution_id == execution_id,
                                 Journal.event_type.in_(_both(OFFER)),
                                 Journal.source.in_(SOURCE_NAMES))
    if request_id is not None:
        query = query.where(Journal.payload["data"]["request_id"].as_string() == str(request_id))
    row = await db.scalar(query.order_by(Journal.seq).limit(1))
    return _read(row) if row is not None else None


async def _load_all(db, execution_id) -> list[Offer]:
    """Every committed offer for this execution, oldest first."""
    rows = (await db.scalars(select(Journal).where(
        Journal.execution_id == execution_id,
        Journal.event_type.in_(_both(OFFER)), Journal.source.in_(SOURCE_NAMES),
    ).order_by(Journal.seq))).all()
    return [_read(row) for row in rows]


async def _record(db, offer: Offer, event: str, **fact) -> None:
    await append_execution_event(db, execution_id=offer.execution_id, turn_id=offer.turn_id,
                                 event_type=event, source=SOURCE, idempotency_key=f"{event}:{offer.request_id}",
                                 data={"request_id": str(offer.request_id), "offer_seq": offer.seq, **fact})


async def _facts(db, offer: Offer) -> set[str]:
    rows = (await db.execute(select(Journal.event_type, Journal.turn_id, Journal.payload).where(
        Journal.execution_id == offer.execution_id, Journal.seq > offer.seq,
        Journal.user_id == offer.user_id, Journal.session_id == offer.session_id,
        Journal.ai_instance_id == offer.ai_instance_id,
        ((Journal.source.in_(SOURCE_NAMES)) & Journal.event_type.in_(
            (*_both(EVIDENCE), *_both(VERIFIED), *_both(CLOSED), *_both(STARTED))))
        | Journal.event_type.in_((EXPLICIT_STOP_REQUESTED_EVENT_TYPE, ACTOR_INPUT_COMMAND_EVENT_TYPE)),
    ))).all()
    facts = set()
    for event, turn, payload in rows:
        if event in (EXPLICIT_STOP_REQUESTED_EVENT_TYPE, ACTOR_INPUT_COMMAND_EVENT_TYPE):
            if event != ACTOR_INPUT_COMMAND_EVENT_TYPE or not offer.vault_only:
                facts.add(event)
            continue
        # Legacy rows keep their exact meaning: normalize the alias to the current name.
        event = _CANONICAL_NAMES.get(event, event)
        data = payload.get("data") or {}
        if (turn != offer.turn_id or data.get("request_id") != str(offer.request_id)
                or data.get("offer_seq") != offer.seq):
            continue
        if event == EVIDENCE and data.get("verification") != offer.binding.journal():
            continue
        if event in (VERIFIED, STARTED) and data.get("successor_execution_id") != str(offer.successor_id):
            continue
        facts.add(event)
    return facts


def _revoked(facts: set[str]) -> bool:
    return bool(facts & {CLOSED, EXPLICIT_STOP_REQUESTED_EVENT_TYPE, ACTOR_INPUT_COMMAND_EVENT_TYPE})


async def _owns_session(db, offer) -> bool:
    return await db.scalar(select(ChatSession.session_id).filter_by(**_scope(offer)).limit(1)) is not None


async def _current_owner_epoch(db, **scope) -> int:
    # Dual-read: rows minted before the rename carry the legacy key. Reading only the
    # current key would report epoch 0 and silently cancel every live card.
    current = Execution.input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY][OWNER_EPOCH].as_integer()
    legacy = Execution.input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY][_LEGACY_OWNER_EPOCH].as_integer()
    return await db.scalar(select(func.max(func.coalesce(current, legacy))).filter_by(**scope)) or 0


async def _status(db, source, offer: Offer, facts: set[str]) -> str:
    if source is None or _scope(source) != _scope(offer) or not await _owns_session(db, offer):
        return "unavailable"
    if STARTED in facts:
        return "verified"
    # A save-only card is a detached Owner input, not authority to operate a browser.
    # Later chat turns replace live intent, not the already issued vault input window.
    if _revoked(facts) or (not offer.vault_only and await _current_owner_epoch(db, **_scope(offer)) != offer.owner_epoch):
        return "cancelled"
    if offer.binding.producer == CONNECTOR_CALLBACK:
        # A connector callback offer is a live transaction: it needs its source turn and its TTL.
        if source.status not in (ExecutionStatus.RUNNING, ExecutionStatus.COMPLETED):
            return "cancelled"
        if datetime.now(UTC) >= offer.expires_at:
            return "expired"
    # A protected card is an input window into the durable vault, not a transaction. The
    # Owner may type at any time, so the source turn's status and a TTL are both irrelevant:
    # a finished turn used to cancel the card before the Owner could finish typing.
    if VERIFIED in facts:
        child = await db.get(Execution, offer.successor_id)
        if child is None or child.status != ExecutionStatus.PENDING:
            return "cancelled"
        return "verified"
    return "pending"


def _uow(factory=None):
    return (SQLAlchemyOrchestrationUnitOfWork() if factory is None else
            SQLAlchemyOrchestrationUnitOfWork(session_factory=lambda **_: factory()))


async def commit_bound_offer(*, request_id: UUID, challenge_id: UUID, binding: VerificationBinding,
                             protected_origin: str | None = None,
                             protected_recipient_kind: str = "desktop", protected_recipient_audience: str | None = None,
                             vault_only: bool = False, session_factory=None) -> Offer | None:
    """Backend adapter entrypoint, never a tool/public API.

    The caller must have admitted the reviewed recipient before calling. Merely
    naming a producer never enrolls one or publishes a public card.
    """
    if vault_only and (not protected_origin or protected_recipient_kind != "first_party"):
        return None
    if binding.producer in _READ_ONLY_PRODUCERS:
        return None
    if protected_recipient_kind not in ("desktop", "first_party") or (
            protected_recipient_kind == "first_party" and (not protected_origin or not protected_recipient_audience)
            or protected_recipient_kind == "desktop" and protected_recipient_audience is not None
    ):
        return None
    if protected_origin is not None:
        if binding.producer != PROTECTED_RECIPIENT:
            return None
        BrowserAuthPrompt(challenge_id, protected_origin, kind="login").metadata()
    if (VerificationBinding.read(binding.journal()) != binding or not request_id.int or not challenge_id.int
            or (binding.producer == PROTECTED_RECIPIENT and binding.attempt_id != challenge_id)):
        return None
    slot = get_bound_session_runnable_slot_receipt()
    identity = get_bound_execution_process_identity()
    if slot is None or identity is None:
        return None
    async with _uow(session_factory).open("owner_login_offer.issue") as db:
        await lock_session_continuation_scope(db, **_scope(slot))
        source = await lock_execution_state_for_owned_lease(
            db, execution_id=slot.execution_id, lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
        )
        if source is None or _scope(source) != _scope(slot) or not await _owns_session(db, slot):
            return None
        # The epoch is issued by authenticated ingress in the same scope
        # transaction as the durable attestation; it is not a timestamp or
        # a model-provided locator and cannot survive as authority on replay.
        pipeline = (source.input_data or {}).get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY) or {}
        attestation = pipeline.get(owner_input_attestation.OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
        epoch = pipeline.get(OWNER_EPOCH)
        if epoch is None:
            epoch = pipeline.get(_LEGACY_OWNER_EPOCH)
        if (type(epoch) is not int or epoch < 1 or not isinstance(attestation, dict)
                or attestation.get("execution_id") != str(slot.execution_id)
                or epoch != await _current_owner_epoch(db, **_scope(slot))):
            return None
        blocking_events = (EXPLICIT_STOP_REQUESTED_EVENT_TYPE,) if vault_only else (
            EXPLICIT_STOP_REQUESTED_EVENT_TYPE, ACTOR_INPUT_COMMAND_EVENT_TYPE)
        if await db.scalar(select(Journal.seq).where(Journal.execution_id == source.execution_id,
                                                    Journal.event_type.in_(blocking_events)).limit(1)):
            return None
        turn_id = get_event_trace_context().get("turn_id") or extract_execution_turn_id(source.input_data)
        # A retry of the same request is a replay, not a second card. A different request is a
        # different destination and is allowed to commit its own offer.
        if not turn_id or await _load(db, slot.execution_id, request_id=request_id) is not None:
            return None
        expires = datetime.now(UTC) + (PROTECTED_TTL if protected_origin else TTL)
        record = {"request_id": str(request_id), "challenge_id": str(challenge_id),
                  "verification": binding.journal(), "expires_at": expires.isoformat(), "owner_epoch": epoch}
        if vault_only:
            record.update(vault_only=True, renewable_save=True)
        if protected_origin:
            record["protected_origin"] = protected_origin
            record["protected_recipient_kind"] = protected_recipient_kind
            if protected_recipient_audience is not None:
                record["protected_recipient_audience"] = protected_recipient_audience
        row = await append_execution_event(
            db, execution_id=slot.execution_id, turn_id=turn_id, event_type=OFFER, source=SOURCE,
            # The journal's unique key is (execution_id, idempotency_key), so a constant key would
            # make the database itself refuse every offer after the first one for the same turn.
            idempotency_key=f"{OFFER}:{request_id}", data=record,
        )
        offer = _read(row)
        await db.commit()
    return offer


def _matches_protected_scope(offer: Offer | None, scope: LoginScope) -> bool:
    if (offer is None or offer.execution_id != scope.slot.execution_id or _scope(offer) != _scope(scope.slot)
            or offer.request_id != scope.request_id or offer.vault_only != scope.vault_only
            or offer.binding.producer != PROTECTED_RECIPIENT or offer.recipient_id != scope.recipient_id
            or offer.protected_recipient_kind != scope.recipient_kind
            or (offer.protected_origin != scope.origin if scope.detached else offer.protected_origin is not None)):
        return False
    if scope.card_id is not None:
        # The enrolled authority is durable; the transport audience is freshly pinned
        # to the authenticated control-plane instance for THIS short attempt.
        return (offer.vault_only and scope.detached and offer.protected_recipient_kind == "first_party"
                and scope.card_id == offer.challenge_id and scope.challenge_id != scope.card_id)
    return (offer.challenge_id == scope.challenge_id == offer.binding.attempt_id
            and offer.protected_recipient_audience == scope.recipient_audience)


async def commit_protected_offer(scope: LoginScope) -> Offer | None:
    from kait_os_main.services.browser.login_challenge import get_login_challenges

    if (not scope.detached or scope.slot != get_bound_session_runnable_slot_receipt()
            or scope.card_id is not None
            or (not scope.vault_only and await get_login_challenges().read(scope.challenge_id) != (scope, "pending"))):
        return None
    return await commit_bound_offer(request_id=scope.request_id, challenge_id=scope.challenge_id,
                                   binding=VerificationBinding(PROTECTED_RECIPIENT, scope.recipient_id, scope.challenge_id),
                                   protected_origin=scope.origin, protected_recipient_kind=scope.recipient_kind.value,
                                   protected_recipient_audience=scope.recipient_audience, vault_only=scope.vault_only)


async def protected_offer_input_is_current(scope: LoginScope) -> bool:
    """New authority for the committed offer only; live-lease challenges cannot use it."""
    if not scope.detached:
        return False
    async with _uow().open("browser_login.detached_input") as db:
        offer = await _load(db, scope.slot.execution_id, request_id=scope.request_id)
        if not _matches_protected_scope(offer, scope):
            return False
        source = await db.get(Execution, offer.execution_id)
        facts = await _facts(db, offer)
        return EVIDENCE not in facts and await _status(db, source, offer, facts) == "pending"


async def atomic_save_card_input(scope: LoginScope, identifier: str, password: str) -> bool:
    """Recipient-only proof: save the encrypted row and exact offer evidence or neither."""
    from kait_os_main.services.browser.login_challenge import get_login_challenges
    from kait_os_main.services.identity.login_credential_vault import stage_save

    if not scope.vault_only or not scope.detached:
        return False
    async with _uow().open("owner_login_offer.atomic_vault_save") as db:
        # Acquire the writer fence before any SQL read (no stale SQLite read-to-write upgrade).
        source = await _locked_source(db, scope.slot)
        offer = await _load(db, scope.slot.execution_id, request_id=scope.request_id)
        if not _matches_protected_scope(offer, scope):
            return False
        facts = await _facts(db, offer)
        if EVIDENCE in facts or await _status(db, source, offer, facts) != "pending":
            return False
        store = get_login_challenges()
        if await store.read(scope.challenge_id) != (scope, "dispatching"):
            return False
        if await stage_save(db, user_id=offer.user_id, origin=offer.protected_origin,
                            identifier=identifier, password=password) is None:
            return False
        await _record(db, offer, EVIDENCE, verification=offer.binding.journal(),
                      save_attempt_id=str(scope.challenge_id))
        if await store.read(scope.challenge_id) != (scope, "dispatching"):
            await db.rollback()
            return False
        await db.commit()
    return True


async def committed_save_card_attempt(scope: LoginScope) -> Offer | None:
    """Reject a naked recipient verdict or proof belonging to a different attempt."""
    async with _uow().open("browser_login.save_proof") as db:
        offer = await _load(db, scope.slot.execution_id, request_id=scope.request_id)
        if not scope.vault_only or not _matches_protected_scope(offer, scope):
            return None
        if EVIDENCE not in await _facts(db, offer):
            return None
        proof = await db.scalar(select(Journal.seq).filter_by(
            execution_id=offer.execution_id, user_id=offer.user_id, session_id=offer.session_id,
            ai_instance_id=offer.ai_instance_id, turn_id=offer.turn_id, event_type=EVIDENCE,
            source=SOURCE, idempotency_key=f"{EVIDENCE}:{offer.request_id}",
        ).where(Journal.seq > offer.seq,
                Journal.payload["data"]["offer_seq"].as_integer() == offer.seq,
                Journal.payload["data"]["save_attempt_id"].as_string() == str(scope.challenge_id)))
        return offer if proof is not None else None


async def _locked_source(db, offer):
    await lock_session_continuation_scope(db, **_scope(offer))
    return await db.scalar(select(Execution).where(Execution.execution_id == offer.execution_id)
                           .with_for_update().execution_options(populate_existing=True))


async def rotate_owner_intent(db, *, user_id, session_id, ai_instance_id) -> int:
    """Called in authenticated ingress, under the same lock as verifier/start."""
    await lock_session_continuation_scope(db, user_id=user_id, session_id=session_id, ai_instance_id=ai_instance_id)
    offers = (await db.scalars(select(Journal).filter_by(user_id=user_id, session_id=session_id,
        ai_instance_id=ai_instance_id).where(
            Journal.event_type.in_(_both(OFFER)), Journal.source.in_(SOURCE_NAMES),
            Journal.created_at >= datetime.now(UTC) - TTL,
        ))).all()
    for row in offers:
        offer = _read(row)
        if offer.binding.producer == PROTECTED_RECIPIENT and offer.protected_origin:
            # Live protected offers are fenced by the new epoch at read time.
            # Already issued save-only cards outlive unrelated Owner chat inputs.
            continue
        facts = await _facts(db, offer)
        if not _revoked(facts) and STARTED not in facts:
            await _record(db, offer, CLOSED, reason="new_owner_input")
    return await _current_owner_epoch(db, user_id=user_id, session_id=session_id, ai_instance_id=ai_instance_id) + 1


def _saved_notice(offer: Offer) -> str:
    return (
        f"The Owner saved sign-in details for {offer.protected_origin} in the protected vault. "
        "This confirms storage only, not a successful sign-in. If the current task still needs it, "
        "open the exact site in the authorized browser and call browser_login_input with only "
        "site_origin (omit fields), then verify the protected page. This notice does not change the Owner's task."
    )


def _saved_notice_metadata(offer: Offer) -> dict:
    return {
        "input_injection_id": str(uuid5(offer.request_id, "owner-vault-save-steering")),
        "is_meta": True, "visibility": "model_context", "user_visible_projection": False,
        "exclude_from_compaction_original_user_prompt": True,
        "actor": {"kind": "owner_user", "id": str(offer.user_id), "account_id": str(offer.user_id),
                  "origin": "protected_card_action", "synthetic": True},
    }


async def authorize_save_notice_command(db, source, payload) -> bool:
    """Check the exact saved occurrence under the command writer's state/journal locks."""
    from kait_os_main.services.execution.pending_input_runtime_state import normalize_pending_input_injection_snapshot

    for offer in await _load_all(db, source.execution_id):
        if (not offer.vault_only or _scope(source) != _scope(offer)
                or not await _owns_session(db, offer)):
            continue
        facts = await _facts(db, offer)
        if EVIDENCE not in facts or _revoked(facts) or VERIFIED in facts:
            continue
        if payload == normalize_pending_input_injection_snapshot({
            "user_message": _saved_notice(offer), "attachments": [], "metadata": _saved_notice_metadata(offer),
        }):
            return True
    return False

async def offer_saved_wake(offer: Offer, *, session_factory=None) -> None:
    """Send only a committed, secret-free Owner save receipt to its original live run."""
    from kait_os_main.services.execution.actor_input_transition_barrier import OWNER_VAULT_SAVE_STEERING_SOURCE
    from kait_os_main.services.execution.runtime_wake_dispatch import dispatch_existing_execution_input_wake

    if not offer.vault_only:
        return
    try:
        async with _uow(session_factory).open("owner_login_offer.live_notice") as db:
            source = await db.get(Execution, offer.execution_id)
            if (await _load(db, offer.execution_id, request_id=offer.request_id) != offer or source is None
                    or _scope(source) != _scope(offer) or source.status != ExecutionStatus.RUNNING
                    or not await _owns_session(db, offer)):
                return
            facts = await _facts(db, offer)
            if EVIDENCE not in facts or _revoked(facts) or VERIFIED in facts:
                return
            if await _saved_notice_applied(db, offer):
                return
        async with asyncio.timeout(1.5):
            await dispatch_existing_execution_input_wake(
                execution_id=offer.execution_id, user_message=_saved_notice(offer),
                metadata=_saved_notice_metadata(offer), source=OWNER_VAULT_SAVE_STEERING_SOURCE,
            )
        # Non-acceptance is not a failed save. The observer retries from committed evidence,
        # and the command journal can recover delivery even when a wake was not published.
    except Exception as exc:
        # The committed save remains successful even if live delivery must be retried.
        logger.warning("Vault save notice delivery will be reconciled (%s)", type(exc).__name__)


async def _saved_notice_applied(db, offer: Offer, *, completed_source=None) -> bool:
    from kait_os_main.services.execution.actor_input_transition_barrier import (
        consumed_input_injection_idempotency_key, has_actor_input_consumption,
        has_personal_steering_terminal_disposition,
    )

    execution_id = str(offer.execution_id)
    key = consumed_input_injection_idempotency_key({"metadata": _saved_notice_metadata(offer)})
    if not await has_actor_input_consumption(db, execution_id, key):
        return False
    if await has_personal_steering_terminal_disposition(db, execution_id, key):
        return False
    if completed_source is None:
        return True  # Consumed while running; do not queue the same input again.

    from kait_os_main.services.execution.terminalization.completion import require_verified_personal_completion_receipt

    receipt = await require_verified_personal_completion_receipt(
        db, state=completed_source, execution_id=execution_id, turn_id=offer.turn_id,
    )
    cut = receipt.final_synthesis_input_cursor
    consumed = await db.scalar(select(Journal.seq).filter_by(execution_id=offer.execution_id,
        idempotency_key=key, **_scope(offer)).where(Journal.seq > offer.seq))
    return bool(cut is not None and consumed is not None and consumed <= cut["journal_seq"])

async def record_verified_login_evidence(evidence: VerifiedLoginEvidence, *, session_factory=None) -> bool:
    """Trusted backend ingress. No client route, credential envelope or OAuth token crosses here.

    The exact attempt can finish while its original chat turn is still running.
    The durable proof waits for completion; the originating turn never waits for proof.
    """
    if type(evidence) is not VerifiedLoginEvidence:
        return False
    async with _uow(session_factory).open("owner_login_offer.record_evidence") as db:
        offer = await _load(db, evidence.execution_id, request_id=evidence.request_id)
        if offer is None or offer.expected_evidence() != evidence:
            return False
        source = await _locked_source(db, offer)
        facts = await _facts(db, offer)
        if await _status(db, source, offer, facts) != "pending":
            return False
        if EVIDENCE not in facts:
            await _record(db, offer, EVIDENCE, verification=evidence.binding.journal())
        await db.commit()
    if offer.vault_only:
        await offer_saved_wake(offer, session_factory=session_factory)
    return True


async def record_protected_recipient_verification(scope: LoginScope, *, session_factory=None) -> bool:
    """Bridge an enrolled, exact protected attempt; never accepts a client verdict.

    The issuer retains the immutable scope after protected prepare. Only the
    shared challenge record's terminal CAS is evidence: the authenticated
    recipient must have independently verified the pinned browser partition.
    Scope is not an enrollment API. The Owner input path calls this only after the shared verified CAS.
    """
    from kait_os_main.services.browser.login_challenge import LoginScope, get_login_challenges

    if type(scope) is not LoginScope:
        return False
    slot = scope.slot
    async with _uow(session_factory).open("owner_login_offer.protected_binding") as db:
        offer = await _load(db, slot.execution_id, request_id=scope.request_id)
        if not _matches_protected_scope(offer, scope):
            return False
    if await get_login_challenges().read(scope.challenge_id) != (scope, "saved" if scope.vault_only else "verified"):
        return False
    # Recheck the durable occurrence and its producer-specific lifetime under the
    # same scope lock as cancel/admission. The ephemeral store is never the offer SSOT.
    return await record_verified_login_evidence(offer.expected_evidence(), session_factory=session_factory)


def _renewable_save_proof(offer_row, proof):
    """Exact attempt correlation shared by recovery selection and terminal admission."""
    return select(proof.c.seq).where(
        proof.c.execution_id == offer_row.execution_id, proof.c.seq > offer_row.seq,
        proof.c.event_type.in_(_both(EVIDENCE)), proof.c.source.in_(SOURCE_NAMES),
        proof.c.turn_id == offer_row.turn_id, proof.c.user_id == offer_row.user_id,
        proof.c.ai_instance_id == offer_row.ai_instance_id, proof.c.session_id == offer_row.session_id,
        proof.c.payload["data"]["request_id"].as_string() == offer_row.payload["data"]["request_id"].as_string(),
        proof.c.payload["data"]["offer_seq"].as_integer() == offer_row.seq,
        proof.c.payload["data"]["save_attempt_id"].as_string().is_not(None),
    ).exists()


async def _followup_source_mode(db, source, offer: Offer) -> str | None:
    if source is None or _scope(source) != _scope(offer) or any(
        (source.lease_owner, source.process_generation, source.lease_expires_at)
    ):
        return None
    if source.status == ExecutionStatus.COMPLETED:
        return "completed"
    if not offer.vault_only or source.status not in (ExecutionStatus.FAILED, ExecutionStatus.INTERRUPTED):
        return None
    rows = Journal.__table__
    proof = rows.alias("notice_only_save_proof")
    # _facts independently verifies the protected recipient binding, stop, and
    # cancellation. A legacy evidence row cannot open this new terminal lane.
    present = await db.scalar(select(rows.c.seq).where(
        rows.c.execution_id == offer.execution_id, rows.c.seq == offer.seq,
        rows.c.payload["data"]["renewable_save"].as_boolean().is_(True),
        _renewable_save_proof(rows.c, proof),
    ))
    return "notice_only" if present is not None else None


def _followup_message(offer: Offer, mode: str) -> str:
    if mode == "notice_only":
        return (
            f"The Owner saved sign-in details for {offer.protected_origin} in the protected vault. "
            "This confirms storage only, not a successful sign-in. Briefly acknowledge the save "
            "and say the saved details can be used in an authorized browser. This is a receipt only: "
            "do not resume or replay the failed or interrupted task and do not operate a browser."
        )
    if offer.vault_only:
        return _saved_notice(offer) + " Continue the linked task only if it still applies and agrees with the latest Owner instructions."
    outcome = (
        "The Owner's connector connection was verified. This does not sign a browser in. "
        if offer.binding.producer == CONNECTOR_CALLBACK
        else "The Owner's protected sign-in was verified by its bound browser recipient. "
    )
    return outcome + "Continue the prior task only if it still applies. This is a verification result, not a new Owner instruction."


async def admit_verified_offer(offer: Offer, *, session_factory=None, enqueue_execution=None):
    """Admit a fresh durable producer proof, independent of browser/recipient transport."""
    from kait_os_main.crud.execution.crud_execution_state import create_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
    from kait_os_main.services.execution.process_identity import build_execution_process_identity

    factory = session_factory or AsyncSessionLocal
    identity = build_execution_process_identity(component=SOURCE)
    admission = None
    changed = False
    async with _uow(factory).open("owner_login_offer.settle") as db:
        source = await _locked_source(db, offer)
        if await _load(db, offer.execution_id, request_id=offer.request_id) != offer:
            return
        mode = await _followup_source_mode(db, source, offer)
        if mode is None:
            return
        facts = await _facts(db, offer)
        status = await _status(db, source, offer, facts)
        if status in ("pending", "verified") and EVIDENCE in facts and STARTED not in facts:
            if offer.vault_only:
                if await _current_owner_epoch(db, **_scope(offer)) != offer.owner_epoch:
                    # The card stays saved, even if an admitted older task may no longer start.
                    await _record(db, offer, SAVE_NOTICE_SETTLED, reason="superseded_owner_turn")
                    await db.commit()
                    return
                if (mode == "completed" and VERIFIED not in facts
                        and await _saved_notice_applied(db, offer, completed_source=source)):
                    await _record(db, offer, SAVE_NOTICE_SETTLED, reason="included_in_final_answer_cut")
                    await db.commit()
                    return
            if VERIFIED not in facts:
                child = await create_execution_state(
                    db, execution_id=offer.successor_id, recovery_source_execution_id=offer.execution_id,
                    **_scope(offer), input_data=mark_session_continuation_candidate({
                        "source": SOURCE, "ai_instance_id": str(offer.ai_instance_id), "session_id": str(offer.session_id),
                        "input_type": "text", "interrupt_mode": "save", "attachments": [],
                        "user_message": _followup_message(offer, mode),
                        "metadata": {"source": SOURCE, "turn_id": str(uuid5(offer.request_id, "owner-login-turn")),
                                     "is_meta": True, "visibility": "model_context", "user_visible_projection": False,
                                     "exclude_from_compaction_original_user_prompt": True,
                                     "actor": (_saved_notice_metadata(offer)["actor"] if offer.vault_only else
                                               {"kind": "tool_result", "origin": "tool_output", "id": str(offer.request_id),
                                               "account_id": str(offer.user_id), "name": (
                                                   "Protected sign-in verifier" if offer.binding.producer == PROTECTED_RECIPIENT
                                                   else "Connector verifier")})},
                    }, source=SOURCE),
                )
                await _record(db, offer, VERIFIED, successor_execution_id=str(offer.successor_id))
                changed = True
            else:
                child = await db.get(Execution, offer.successor_id)
            if child is None or child.recovery_source_execution_id != offer.execution_id or _scope(child) != _scope(offer):
                return
            admission = await admit_session_continuation(db, state=child, process_generation=identity.process_generation)
            await db.commit()
            status = "verified"
    if admission is not None and admission.should_enqueue:
        await publish_session_continuation_exact_claim(
            execution_id=offer.successor_id, claim_token=admission.publication_claim_token,
            process_generation=identity.process_generation, session_factory=factory,
            enqueue_execution=enqueue_execution or enqueue_graph_execution,
        )
    if changed:
        if status == "verified":
            from kait_os_main.services.execution.session_runtime_state_events import publish_session_runtime_state_event_snapshot

            async with factory() as db:
                await publish_session_runtime_state_event_snapshot(
                    db=db, user_id=offer.user_id, session_id=offer.session_id, source=SOURCE,
                    execution_id=offer.successor_id, owner_profile_id=offer.ai_instance_id,
                )


async def authorize_followup_start(db, state) -> tuple[Offer, str] | None:
    offers = await _load_all(db, state.recovery_source_execution_id) if state.recovery_source_execution_id else []
    # The successor id is derived from the card's request id, so it names exactly one offer.
    offer = next((candidate for candidate in offers if candidate.successor_id == state.execution_id), None)
    if offer is None or _scope(state) != _scope(offer):
        return None
    source = await _locked_source(db, offer)
    facts = await _facts(db, offer)
    mode = await _followup_source_mode(db, source, offer)
    if (mode is None or not {EVIDENCE, VERIFIED}.issubset(facts) or STARTED in facts
            or await _status(db, source, offer, facts) != "verified"
            or (offer.vault_only and await _current_owner_epoch(db, **_scope(offer)) != offer.owner_epoch)):
        return None
    return offer, mode


async def record_followup_start(db, offer):
    await _record(db, offer, STARTED, successor_execution_id=str(offer.successor_id))


async def owner_cards(db, *, user_id: UUID, session_id: UUID, execution_id: UUID | None = None,
                      request_id: UUID | None = None, turn_id: str | None = None,
                      origin: str | None = None) -> list[dict]:
    query = select(Journal).filter_by(user_id=user_id, session_id=session_id).where(
        Journal.event_type.in_(_both(OFFER)), Journal.source.in_(SOURCE_NAMES))
    if execution_id is not None:
        query = query.where(Journal.execution_id == execution_id)
    if request_id is not None:
        query = query.where(Journal.payload["data"]["request_id"].as_string() == str(request_id))
    if turn_id is not None:
        query = query.where(Journal.turn_id == turn_id)
    if origin is not None:
        query = query.where(Journal.payload["data"]["protected_origin"].as_string() == origin,
                            Journal.payload["data"]["vault_only"].as_boolean().is_(True))
    rows = (await db.scalars(query.order_by(Journal.created_at.desc()).limit(100))).all()
    cards = []
    for row in rows:
        offer = _read(row)
        if not offer.protected_origin or not await _owns_session(db, offer):
            continue
        state = await db.get(Execution, offer.execution_id)
        facts = await _facts(db, offer)
        status = await _status(db, state, offer, facts)
        if offer.vault_only and EVIDENCE in facts:
            # The linked execution's admission/start is not a site sign-in verdict.
            status = "saved"
        elif not offer.vault_only and status == "pending":
            if EVIDENCE in facts:
                status = "checking"
            else:
                from kait_os_main.services.browser.login_challenge import get_login_challenges

                try:
                    async with asyncio.timeout(2):
                        challenge = await get_login_challenges().read(offer.challenge_id)
                except Exception:
                    challenge = None
                if not challenge or not _matches_protected_scope(offer, challenge[0]) or challenge[1] == "aborted":
                    status = "unavailable"
                elif challenge[1] != "pending":
                    status = "checking"
                elif offer.protected_recipient_kind == "first_party":
                    from kait_os_main.services.browser.first_party_login import recipient_for_scope

                    recipient = recipient_for_scope(challenge[0])
                    # The card's decryption key is process-local, but the durable offer and its
                    # challenge outlive a restart. Without this check the card would look ready
                    # and then fail on submit; report the closed window instead.
                    holds = getattr(recipient, "holds", None)
                    if recipient is None or (holds is not None and not holds(challenge[0])):
                        status = "unavailable"
        cards.append(offer.card(status))
    return cards


async def cancel_offer(db, *, user_id: UUID, execution_id: UUID, request_id: UUID | None = None) -> dict | None:
    offer = await _load(db, execution_id, request_id=request_id)
    if (offer is None or not offer.protected_origin
            or offer.user_id != user_id or (request_id is not None and offer.request_id != request_id)
            or not await _owns_session(db, offer)):
        return None
    source = await _locked_source(db, offer)
    facts = await _facts(db, offer)
    status = await _status(db, source, offer, facts)
    if offer.vault_only and EVIDENCE in facts:
        return offer.card("saved")
    if STARTED not in facts and status in ("preparing", "pending", "verified"):
        await _record(db, offer, CLOSED, reason="owner_cancelled")
        await db.commit()
        status = "cancelled"
        from kait_os_main.services.browser.owner_login import revoke_detached_browser_login

        await revoke_detached_browser_login(offer)
    return offer.card(status)


async def reconcile(*, session_factory=None, enqueue_execution=None,
                    after: tuple[datetime, UUID] | None = None) -> tuple[datetime, UUID] | None:
    async with _uow(session_factory).open("owner_login_offer.scan") as db:
        end = Journal.__table__.alias("owner_login_offer_end")
        proof = Journal.__table__.alias("owner_login_save_proof")
        # A fresh one-shot save may belong to any card, even an old offer. Do not
        # retroactively expand recovery of historical pre-attempt evidence.
        has_saved_proof = _renewable_save_proof(Journal.__table__.c, proof)
        renewable = Journal.payload["data"]["renewable_save"].as_boolean().is_(True)
        candidates = select(Journal).join(Execution, Execution.execution_id == Journal.execution_id).where(
            Journal.event_type.in_(_both(OFFER)), Journal.source.in_(SOURCE_NAMES),
            or_(and_(~renewable, Journal.created_at >= datetime.now(UTC) - PROTECTED_TTL),
                and_(Journal.payload["data"]["vault_only"].as_boolean().is_(True), has_saved_proof,
                     or_(Execution.status.in_((ExecutionStatus.RUNNING, ExecutionStatus.COMPLETED)),
                         and_(renewable, Execution.status.in_((ExecutionStatus.FAILED, ExecutionStatus.INTERRUPTED)))))),
            ~select(end.c.seq).where(end.c.execution_id == Journal.execution_id, end.c.seq > Journal.seq,
                or_(and_(end.c.event_type.in_((*_both(CLOSED), *_both(STARTED))),
                         end.c.payload["data"]["request_id"].as_string()
                         == Journal.payload["data"]["request_id"].as_string()),
                    end.c.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
                    and_(end.c.event_type == SAVE_NOTICE_SETTLED, end.c.source == SOURCE,
                         end.c.turn_id == Journal.turn_id,
                         end.c.payload["data"]["request_id"].as_string() == Journal.payload["data"]["request_id"].as_string(),
                         end.c.payload["data"]["offer_seq"].as_integer() == Journal.seq),
                    and_(end.c.event_type == ACTOR_INPUT_COMMAND_EVENT_TYPE,
                         Journal.payload["data"]["vault_only"].as_boolean().is_not(True))),
            ).exists(),
        )
        if after is not None:
            created_at, journal_id = after
            candidates = candidates.where(or_(Journal.created_at > created_at,
                and_(Journal.created_at == created_at, Journal.journal_id > journal_id)))
        limit = 64
        rows = (await db.scalars(candidates.order_by(Journal.created_at, Journal.journal_id).limit(limit))).all()
        cursor = (rows[-1].created_at, rows[-1].journal_id) if len(rows) == limit else None
        offers = [(_read(row), row.payload["data"].get("renewable_save") is True) for row in rows]
    async def advance(offer, renewable_save):
        try:
            # Recover a verified CAS even if the input API disconnected before writing evidence.
            from kait_os_main.services.browser.login_challenge import get_login_challenges

            if not renewable_save:
                try:
                    async with asyncio.timeout(2):
                        challenge = await get_login_challenges().read(offer.challenge_id)
                except Exception:
                    challenge = None
                if challenge and challenge[1] == ("saved" if offer.vault_only else "verified") and _matches_protected_scope(offer, challenge[0]):
                    await record_protected_recipient_verification(challenge[0], session_factory=session_factory)
            if offer.vault_only:
                await offer_saved_wake(offer, session_factory=session_factory)
            await admit_verified_offer(offer, session_factory=session_factory,
                                       enqueue_execution=enqueue_execution)
        except Exception as exc:
            logger.warning("Login offer reconciliation will retry (%s)", type(exc).__name__)
    for offset in range(0, len(offers), 8):
        await asyncio.gather(*(advance(*item) for item in offers[offset:offset + 8]))
    # The cursor is only for fairness under backlog; completed offers and facts
    # remain the recovery authority and a restarted observer starts from zero.
    return cursor


async def run_observer():
    cursor = None
    while True:
        try:
            cursor = await reconcile(after=cursor)
        except Exception as exc:
            logger.warning("Login offer scan unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)
