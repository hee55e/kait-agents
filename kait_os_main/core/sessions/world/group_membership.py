"""Private group rooms reuse WorldSession, participants and their single message history.

The existing general world builder commits each membership independently. The group
creation command must instead publish the room and its selected roster atomically.
"""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user import User
from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant, SessionType, WorldSession

GROUP_VERSION_KEY = "group_chat_version"
MAX_ROOM_AIS = 8


def is_group(metadata: dict | None) -> bool:
    version = (metadata or {}).get(GROUP_VERSION_KEY)
    return type(version) is int and version == 1


def public_room_metadata(metadata: dict | None) -> dict:
    # Recovery, leases and idempotency are internal, not a second public chat transcript.
    return {k: v for k, v in (metadata or {}).items() if k == GROUP_VERSION_KEY or not k.startswith("group_chat_")}


def _member(identity: UUID, kind: ParticipantType, name: str, avatar: str | None) -> SessionParticipant:
    is_owner = kind == ParticipantType.USER
    return SessionParticipant(
        participant_id=identity, participant_type=kind, display_name=name[:255],
        role="owner" if is_owner else "member", permissions={"can_message": True, "can_invite": is_owner},
        avatar_url=avatar if isinstance(avatar, str) and len(avatar) <= 500 else None,
    )


async def _owned_active_ais(db: AsyncSession, owner_id: UUID, ids: list[UUID]) -> list[SessionParticipant]:
    result = await db.execute(select(AIInstance.ai_instance_id, AIInstance.name, AIInstance.profile_image_url).where(
        AIInstance.ai_instance_id.in_(ids), AIInstance.user_id == owner_id, AIInstance.is_active.is_(True),
    ))
    roster = {identity: (name, avatar) for identity, name, avatar in result.all()}
    if len(roster) != len(ids):
        raise HTTPException(404, "One or more selected AIs are unavailable")
    return [_member(identity, ParticipantType.AI, *roster[identity]) for identity in ids]


async def create_group_room(db: AsyncSession, owner: User, name: str, description: str | None,
                            ids: list[UUID]) -> WorldSession:
    if not (2 <= len(ids) <= MAX_ROOM_AIS and len(set(ids)) == len(ids)):
        raise HTTPException(422, "Select 2 to 8 different AIs")
    owner_name = owner.full_name or owner.username or "Owner"
    members = await _owned_active_ais(db, owner.user_id, ids)
    room = WorldSession(name=name, description=description, owner_id=owner.user_id,
                        session_type=SessionType.PRIVATE, session_metadata={GROUP_VERSION_KEY: 1},
                        max_participants=MAX_ROOM_AIS + 1,
                        participants=[_member(owner.user_id, ParticipantType.USER, owner_name,
                                              getattr(owner, "profile_image_url", None)), *members])
    db.add(room)
    await db.commit()
    return room


async def lock_owned_room(db: AsyncSession, room_id: UUID, owner_id: UUID) -> WorldSession:
    room = (await db.scalars(select(WorldSession).where(WorldSession.session_id == room_id,
                              WorldSession.owner_id == owner_id).with_for_update()
                              .execution_options(populate_existing=True))).one_or_none()
    if room is None or not room.is_active:
        raise HTTPException(404, "Room not available")
    return room


async def invite_group_ai(db: AsyncSession, room: WorldSession, ai_id: UUID) -> None:
    """Caller holds the room lock; a duplicate invitation is a no-op, even at capacity."""
    members = set(await db.scalars(select(SessionParticipant.participant_id).where(
        SessionParticipant.session_id == room.session_id, SessionParticipant.participant_type == ParticipantType.AI)))
    if ai_id in members:
        return
    if len(members) >= MAX_ROOM_AIS:
        raise HTTPException(409, "The room already has 8 AIs")
    ai, = await _owned_active_ais(db, room.owner_id, [ai_id])
    ai.session_id = room.session_id
    db.add(ai)
    await db.commit()


async def grant_group_manager(db: AsyncSession, room_id: UUID, owner: User, actor_id: UUID) -> None:
    room = await lock_owned_room(db, room_id, owner.user_id)
    if not is_group(room.session_metadata):
        raise HTTPException(404, "Group room not available")
    if actor_id == room.owner_id:
        raise HTTPException(409, "The room owner already has access")
    actor = await db.get(User, actor_id)
    if actor is None or not actor.is_active or actor.is_admin:
        raise HTTPException(404, "Collaborator not available")
    entry = await db.scalar(select(SessionParticipant).where(
        SessionParticipant.session_id == room_id, SessionParticipant.participant_id == actor_id,
    ))
    if entry is not None and entry.participant_type != ParticipantType.USER:
        raise HTTPException(409, "Participant identity conflict")
    if entry is None:
        entry = _member(actor_id, ParticipantType.USER,
                        actor.full_name or actor.username or actor.email.partition("@")[0], actor.profile_image_url)
        entry.session_id = room_id
        db.add(entry)
    entry.role = "manager"
    entry.permissions = {"can_message": True, "can_invite": False}
    await db.commit()
