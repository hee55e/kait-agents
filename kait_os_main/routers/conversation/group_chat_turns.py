"""Owner-authenticated HTTP surface; mount under the existing world-session router."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.db_models.user import User
from kait_os_main.services.conversation.group_chat_turns import MAX_MESSAGE_CHARS, GroupTurnError, turns
from kait_os_main.services.system.authn import get_current_user

router = APIRouter()
CurrentUser = Annotated[User, Depends(get_current_user)]


class GroupTurnStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    client_message_id: UUID
    target_id: UUID | None = None


class GroupTurnStop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: UUID


class GroupTurnStarted(BaseModel):
    turn_id: UUID
    status: Literal["queued", "running", "completed", "stopped", "failed"]


class GroupTurnCurrent(BaseModel):
    turn_id: UUID | None
    status: Literal["idle", "queued", "running", "completed", "stopped", "failed"]
    error: str | None = None


async def _http(operation):
    try:
        return await operation
    except GroupTurnError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/{session_id}/group-turns", response_model=GroupTurnStarted)
async def start_turn(session_id: UUID, body: GroupTurnStart, user: CurrentUser):
    name = next(
        (
            name
            for name in (getattr(user, "full_name", None), getattr(user, "username", None), (getattr(user, "email", None) or "").partition("@")[0])
            if isinstance(name, str) and name.strip()
        ),
        "Participant",
    )
    return await _http(
        turns.start(session_id, user.user_id, name, body.client_message_id, body.message_content, body.target_id)
    )


@router.get("/{session_id}/group-turns/current", response_model=GroupTurnCurrent)
async def current_turn(session_id: UUID, user: CurrentUser):
    return await _http(turns.current(session_id, user.user_id))


@router.post("/{session_id}/group-turns/stop", response_model=GroupTurnCurrent)
async def stop_turn(session_id: UUID, body: GroupTurnStop, user: CurrentUser):
    return await _http(turns.stop(session_id, user.user_id, body.turn_id))
