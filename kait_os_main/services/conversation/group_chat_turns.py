"""Single-flight group chat turns. The room row is the durable serialization owner.

A group room is an ordinary world session. Every speaker turn runs through the
canonical conversation runtime (ConversationService -> pipeline orchestrator ->
context filters -> LLM processor), so a room turn gets the same profile, corpus,
skill, surface, tool, recursion and compaction behaviour as any other AI turn.
The world_session_filter supplies participants, @mention routing rules and the
shared history, and the runtime owns mention chaining through
`parse_mentions_and_route` -> `trigger_ai_response`.

This module therefore owns only room-level concerns: serialization, idempotency
receipts, stop fencing and crash-recovery deadlines.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from contextvars import Context
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import BackgroundTasks
from sqlalchemy import select, update

from kait_os_main.db_models import database
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user import User
from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant, WorldSession, WorldSessionHistory

logger = logging.getLogger(__name__)
MAX_MESSAGE_CHARS = 4000
MAX_RECEIPTS = 4096
QUEUED_SECONDS = 45
# Crash recovery only: a claimed turn whose owner process died must not hold the
# room forever. This is not a per-speaker budget; real turns may run long.
RUNNING_SECONDS = 3600
_STATE = "group_chat_turn"
_RECEIPTS = "group_chat_turn_receipts"
_ACTIVE = {"queued", "running"}


class GroupTurnError(Exception):
    def __init__(self, status_code: int, code: str, *, turn_id: str | None = None):
        self.status_code = status_code
        self.detail = {"code": code}
        if turn_id is not None:
            self.detail["turn_id"] = turn_id


def _view(turn: dict | None) -> dict:
    if turn is None:
        return {"turn_id": None, "status": "idle", "error": None}
    return {"turn_id": turn["turn_id"], "status": turn["status"], "error": turn.get("error")}


async def _room(db, session_id: UUID, actor_id: UUID, *, allow_manager: bool = False) -> WorldSession:
    access = WorldSession.owner_id == actor_id
    if allow_manager:
        access |= WorldSession.participants.any(
            (SessionParticipant.participant_id == actor_id)
            & (SessionParticipant.participant_type == ParticipantType.USER)
            & (SessionParticipant.role == "manager")
        )
    if allow_manager:
        access &= select(User.user_id).where(User.user_id == actor_id, User.is_active.is_(True)).exists()
    predicate = (WorldSession.session_id == session_id, access)
    if db.get_bind().dialect.name == "sqlite":
        # SQLite does not implement FOR UPDATE. Acquire the write lock before
        # any read in this transaction (including concurrent process writers).
        await db.execute(update(WorldSession).where(*predicate).values(updated_at=WorldSession.updated_at))
    room = await db.scalar(select(WorldSession).where(*predicate).with_for_update())
    if room is None or not room.is_active:
        raise GroupTurnError(404, "group_chat_room_not_found")
    version = (room.session_metadata or {}).get("group_chat_version")
    if type(version) is not int or version != 1:
        raise GroupTurnError(404, "group_chat_room_not_found")
    return room


def _save(room: WorldSession, turn: dict) -> None:
    metadata = dict(room.session_metadata or {})
    receipts = dict(metadata.get(_RECEIPTS, {}))
    receipts[turn["client_id"]] = {**_view(turn), "digest": turn["digest"]}
    metadata.update({_STATE: turn, _RECEIPTS: receipts})
    room.session_metadata = metadata


def _finish(room: WorldSession, turn: dict, status: str, error: str | None = None) -> dict:
    # Drop the claim and dispatch state from terminal records.
    turn = {key: turn[key] for key in ("turn_id", "client_id", "digest")}
    turn.update(status=status, error=error)
    _save(room, turn)
    return turn


def _current(room: WorldSession) -> dict | None:
    turn = (room.session_metadata or {}).get(_STATE)
    if turn is not None and turn["status"] in _ACTIVE and time.time() >= turn["deadline"]:
        code = "group_chat_queue_expired" if turn["status"] == "queued" else "group_chat_execution_expired"
        return _finish(room, turn, "failed", code)
    return turn


async def _members(db, room: WorldSession, target_id: UUID | None = None):
    statement = (
        select(SessionParticipant, AIInstance)
        .join(AIInstance, AIInstance.ai_instance_id == SessionParticipant.participant_id)
        .where(
            SessionParticipant.session_id == room.session_id,
            SessionParticipant.participant_type == ParticipantType.AI,
            AIInstance.user_id == room.owner_id,
            AIInstance.is_active.is_(True),
        )
        .order_by(SessionParticipant.id)
    )
    if target_id is not None:
        statement = statement.where(SessionParticipant.participant_id == target_id).with_for_update(
            of=(SessionParticipant, AIInstance)
        )
    return (await db.execute(statement)).all()


def _message_digest(text, target_id):
    return hashlib.sha256(json.dumps([text, str(target_id) if target_id else None]).encode()).hexdigest()


async def _append(db, room, *, turn_id, sender_id, sender_type, sender_name, text, directed, target_id=None):
    now = datetime.now(timezone.utc)
    row = WorldSessionHistory(
        session_id=room.session_id,
        sender_id=sender_id,
        sender_type=sender_type,
        sender_name=sender_name[:255],
        message_type="chat",
        content={"text": text},
        target_id=target_id,
        timestamp=now,
        session_metadata={"group_chat_turn_id": turn_id, "group_chat_directed": directed},
    )
    db.add(row)
    room.last_activity_at = now
    await db.flush()
    return row


class GroupChatTurns:
    def __init__(self, sessions=None):
        self.sessions = sessions
        self.tasks: dict[tuple[UUID, UUID], asyncio.Task] = {}
        self.capacity = asyncio.Semaphore(8)

    def _db(self):
        return (self.sessions or database.AsyncSessionLocal)()

    async def start(self, session_id, actor_id, sender_name, client_id, text, target_id):
        text = text.strip()
        if not text or len(text) > MAX_MESSAGE_CHARS:
            raise GroupTurnError(422, "group_chat_invalid_message")
        digest = _message_digest(text, target_id)
        client = str(client_id)
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, actor_id, allow_manager=True)
            owner_id = room.owner_id
            is_owner = actor_id == owner_id
            # Keep old owner keys readable; separate collaborator receipts by login identity.
            if not is_owner:
                client = f"{actor_id}:{client}"
                if target_id is not None:
                    raise GroupTurnError(403, "group_chat_shared_ai_execution_not_enabled")
            current = _current(room)
            receipts = (room.session_metadata or {}).get(_RECEIPTS, {})
            if client in receipts:
                receipt = receipts[client]
                if receipt["digest"] != digest:
                    raise GroupTurnError(409, "group_chat_idempotency_conflict", turn_id=receipt["turn_id"])
                response = _view(receipt)
            else:
                if current and current["status"] in _ACTIVE:
                    raise GroupTurnError(409, "group_chat_busy", turn_id=current["turn_id"])
                if len(receipts) >= MAX_RECEIPTS:
                    # Never evict an accepted idempotency key and silently replay it.
                    raise GroupTurnError(409, "group_chat_room_turn_limit")
                # A room role does not grant the use of the owner's provider credentials.
                joined = await _members(db, room, target_id) if is_owner else []
                if target_id and not joined:
                    raise GroupTurnError(422, "group_chat_target_not_eligible")
                candidates = [
                    str(a.ai_instance_id)
                    for p, a in joined
                    if target_id or (p.ai_config or {}).get("auto_respond") is not False
                ]
                turn_id = str(uuid4())
                row = await _append(
                    db,
                    room,
                    turn_id=turn_id,
                    sender_id=actor_id,
                    sender_type=ParticipantType.USER,
                    sender_name=sender_name,
                    text=text,
                    target_id=target_id,
                    directed=target_id is not None,
                )
                turn = {
                    "turn_id": turn_id,
                    "client_id": client,
                    "digest": digest,
                    "status": "queued" if candidates else "completed",
                    "error": None,
                }
                if candidates:
                    turn.update(
                        candidates=candidates,
                        directed=target_id is not None,
                        input_id=row.id,
                        input_text=text,
                        deadline=time.time() + QUEUED_SECONDS,
                    )
                _save(room, turn)
                response = _view(turn)
        self._schedule_if_queued(session_id, owner_id, response)
        return response

    async def current(self, session_id, actor_id):
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, actor_id, allow_manager=True)
            owner_id = room.owner_id
            response = _view(_current(room))
        if actor_id != owner_id:
            return response
        self._schedule_if_queued(session_id, owner_id, response)
        return response

    async def stop(self, session_id, owner_id, turn_id):
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, owner_id)
            turn = _current(room)
            if not turn or turn["turn_id"] != str(turn_id):
                previous = next(
                    (
                        record
                        for record in (room.session_metadata or {}).get(_RECEIPTS, {}).values()
                        if record["turn_id"] == str(turn_id)
                    ),
                    None,
                )
                if previous:
                    return _view(previous)
                raise GroupTurnError(404, "group_chat_turn_not_found")
            stopped = turn["status"] in _ACTIVE
            if stopped:
                turn = _finish(room, turn, "stopped")
            response = _view(turn)
        task = self.tasks.get((session_id, turn_id))
        if stopped and task:
            task.cancel()
        return response

    def _schedule_if_queued(self, session_id, owner_id, response):
        if response["status"] != "queued":
            return
        turn_id = UUID(response["turn_id"])
        key = (session_id, turn_id)
        if key in self.tasks:
            return
        # Strong reference and clean context. The runtime opens its own phase
        # transactions, so no request transaction or cancellation scope leaks in.
        task = asyncio.create_task(self._run(session_id, owner_id, turn_id), context=Context())
        self.tasks[key] = task

        def done(finished):
            self.tasks.pop(key, None)
            if not finished.cancelled() and finished.exception() is not None:
                logger.error(
                    "Group chat task did not settle room=%s turn=%s kind=%s",
                    session_id,
                    turn_id,
                    type(finished.exception()).__name__,
                )

        task.add_done_callback(done, context=Context())

    async def _claim(self, session_id, owner_id, turn_id):
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, owner_id)
            turn = _current(room)
            if not turn or turn["turn_id"] != str(turn_id) or turn["status"] != "queued":
                return None
            turn = {**turn, "status": "running", "claim": str(uuid4()), "deadline": time.time() + RUNNING_SECONDS}
            _save(room, turn)
        return turn

    @staticmethod
    def _owned(room, claim):
        turn = _current(room)
        if turn and turn["status"] == "running" and turn["claim"] == claim:
            return turn
        return None

    async def _spoke_since(self, session_id, since_id, ai_id):
        """Did this AI already publish into the room after the user's message?

        The runtime chains speakers through @mentions, so a later candidate may
        already have spoken during an earlier candidate's turn. Durable history
        is the evidence; a local guess is not.
        """
        async with self._db() as db:
            found = await db.scalar(
                select(WorldSessionHistory.id)
                .where(
                    WorldSessionHistory.session_id == session_id,
                    WorldSessionHistory.id > since_id,
                    WorldSessionHistory.sender_id == ai_id,
                    WorldSessionHistory.sender_type == ParticipantType.AI,
                    WorldSessionHistory.message_type == "chat",
                )
                .limit(1)
            )
        return found is not None

    async def _prepare(self, session_id, owner_id, claim, ai_id):
        """Confirm the claim is still ours and that this member may speak now.

        Returns the user's current input text, `False` when the member opted out
        of automatic replies, or `None` when the claim is no longer ours.
        """
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, owner_id)
            turn = self._owned(room, claim)
            if turn is None:
                return None
            rows = await _members(db, room, ai_id)
            if not rows:
                raise GroupTurnError(409, "group_chat_speaker_no_longer_eligible")
            participant, _ai = rows[0]
            if not turn["directed"] and (participant.ai_config or {}).get("auto_respond") is False:
                return False
            return turn["input_text"]

    async def _invoke(self, session_id, owner_id, ai_id, text, turn_id):
        """Run one real conversation turn for this speaker inside the room."""
        from kait_os_main.crud.auth import get_user
        from kait_os_main.schemas.conversation import ConversationTurnRequest
        from kait_os_main.services.conversation.conversation_service import ConversationService

        async with self._db() as db:
            user = await get_user(db, owner_id)
        if user is None:
            raise GroupTurnError(404, "group_chat_room_not_found")
        request = ConversationTurnRequest(
            ai_instance_id=ai_id,
            session_id=None,
            user_message=text,
            world_session_id=session_id,
            metadata={"source": "group_chat", "group_chat_turn_id": str(turn_id)},
        )
        service = ConversationService(db=None, user=user)
        async for _event in service.stream_turn(request, BackgroundTasks()):
            pass

    async def _settle(self, session_id, owner_id, claim, error):
        async with self._db() as db, db.begin():
            room = await _room(db, session_id, owner_id)
            turn = self._owned(room, claim)
            if turn is not None:
                _finish(room, turn, "failed" if error else "completed", error)

    async def _run(self, session_id, owner_id, turn_id):
        async with self.capacity:
            turn = await self._claim(session_id, owner_id, turn_id)
            if turn is None:
                return
            claim = turn["claim"]
            error = None
            try:
                for candidate in turn["candidates"]:
                    ai_id = UUID(candidate)
                    if await self._spoke_since(session_id, turn["input_id"], ai_id):
                        continue
                    text = await self._prepare(session_id, owner_id, claim, ai_id)
                    if text is None:
                        return
                    if text is False:
                        continue
                    await self._invoke(session_id, owner_id, ai_id, text, turn_id)
            except GroupTurnError:
                return  # Room deleted, deactivated, or no longer owned.
            except asyncio.CancelledError:
                # In-process stop commits the fence before issuing cancellation;
                # the running receipt then expires on its own.
                raise
            except Exception as exc:
                logger.error("Group chat runtime failure turn=%s kind=%s", turn_id, type(exc).__name__)
                error = "group_chat_runtime_failed"
            try:
                await self._settle(session_id, owner_id, claim, error)
            except GroupTurnError:
                return


turns = GroupChatTurns()
