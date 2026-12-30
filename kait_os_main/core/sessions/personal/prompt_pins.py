"""Personal prompt policy. Only the builder may supply snapshot bodies; never the HTTP client."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.chat_session_prompt_pin import ChatSessionPromptPin as Row

Source = Literal[
    "ai_profile_filter", "corpus_filter", "skill_context_filter", "user_profile_filter", "surface_catalog_filter"
]
SOURCES = get_args(Source)


class PromptPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pin", "repin", "unpin"]
    expected_revision: int = Field(ge=0, strict=True, lt=2**53)
    filters: list[Source] = Field(default_factory=list, max_length=len(SOURCES))
    corpus_system: bool | None = Field(default=None, strict=True)
    confirm_release: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_selection(self):
        if self.action == "unpin":
            if not self.confirm_release or {"filters", "corpus_system"} & self.model_fields_set:
                raise ValueError("Confirm release without a replacement selection.")
        elif not self.filters or len(set(self.filters)) != len(self.filters):
            raise ValueError("Choose one or more distinct eligible filters.")
        elif self.corpus_system and "corpus_filter" not in self.filters:
            raise ValueError("The session System override requires a pinned corpus.")
        return self


class PinIntegrityError(ValueError):
    pass


class PinConflictError(ValueError):
    pass


def fingerprint(value) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class PinState:
    session_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    revision: int = 0
    updated_at: str | None = None
    filters: tuple[str, ...] = SOURCES
    corpus_system: bool = False
    processors: dict | None = None
    generation: int = 0
    policy: Literal["system", "selected", "off", "cleared"] = "system"
    # Private per-processor durable summary identity. Independent of manual policy CAS.
    boundaries: dict[str, list] | None = None

    def values(self) -> dict:
        document = {
            "filters": list(self.filters),
            "corpus_system": self.corpus_system,
            "processors": self.processors or {},
            "generation": self.generation,
            "policy": self.policy,
            "boundaries": self.boundaries or {},
        }
        return dict(
            schema_version=1,
            updated_by_user_id=self.user_id,
            ai_instance_id=self.ai_instance_id,
            revision=self.revision,
            updated_at=self.updated_at,
            document=document,
            digest=self.digest(document),
        )

    def digest(self, document: dict) -> str:
        return fingerprint(
            [
                1,
                str(self.session_id),
                str(self.user_id),
                str(self.ai_instance_id),
                self.revision,
                self.updated_at,
                document,
            ]
        )

    def public(self) -> dict:
        # All projections are allowlists. No contents, binding spans, hashes or provenance IDs.
        return {
            "revision": self.revision,
            "updated_at": self.updated_at,
            "filters": list(self.filters),
            "supported": list(SOURCES),
            "policy": self.policy,
            "corpus_system": self.corpus_system,
            "processors": {
                pid: {
                    name: {key: slot[key] for key in ("state", "captured_at", "lane", "empty") if key in slot}
                    for name, slot in slots.items()
                }
                for pid, slots in (self.processors or {}).items()
            },
        }

    def change(self, request: PromptPinRequest) -> PinState:
        if request.expected_revision != self.revision:
            raise PinConflictError("revision_conflict")
        if (request.action == "pin") == bool(self.filters):
            raise PinConflictError("invalid_transition")
        if set(self.filters) - set(request.filters) and not request.confirm_release:
            raise PinConflictError("release_confirmation_required")
        system = self.corpus_system if request.corpus_system is None else request.corpus_system
        return replace(
            self,
            revision=self.revision + 1,
            generation=self.revision + 1,
            filters=tuple(source for source in SOURCES if source in request.filters),
            policy="off" if request.action == "unpin" else "selected",
            boundaries={},
            corpus_system=system and "corpus_filter" in request.filters,
            updated_at=datetime.now(UTC).isoformat(),
            processors={},
        )


async def load(
    db: AsyncSession, session_id: UUID, user_id: UUID, ai_instance_id: UUID | None = None, *, lock: bool = False
) -> PinState | None:
    query = (
        select(ChatSession.ai_instance_id, Row)
        .outerjoin(Row, Row.session_id == ChatSession.session_id)
        .where(ChatSession.session_id == session_id, ChatSession.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if ai_instance_id is not None:
        query = query.where(ChatSession.ai_instance_id == ai_instance_id)
    if lock:
        # Lock the parent even for first insert. On PostgreSQL a joined row in a
        # waiting SELECT can predate the lock holder's commit; read it afterwards.
        parent = select(ChatSession.session_id).where(
            ChatSession.session_id == session_id, ChatSession.user_id == user_id
        )
        if ai_instance_id is not None:
            parent = parent.where(ChatSession.ai_instance_id == ai_instance_id)
        if await db.scalar(parent.with_for_update()) is None:
            return None
    record = (await db.execute(query)).one_or_none()
    if record is None:
        return None
    ai, row = record
    state = PinState(session_id, user_id, ai)
    if row is None:
        return state
    state = replace(state, revision=row.revision, updated_at=row.updated_at)
    doc = row.document
    if (
        row.schema_version != 1
        or row.updated_by_user_id != user_id
        or row.ai_instance_id != ai
        or not isinstance(doc, dict)
        or not hmac.compare_digest(row.digest, state.digest(doc))
        or not isinstance(doc.get("filters"), list)
        or any(key not in SOURCES for key in doc["filters"])
        or not isinstance(doc.get("processors"), dict)
        or type(doc.get("corpus_system")) is not bool
        or type(doc.get("generation")) is not int
    ):
        raise PinIntegrityError("session_prompt_pins_stored_document_invalid")
    # Existing v1 rows are explicit choices, even when the selection is empty.
    policy = doc.get("policy", "selected" if doc["filters"] else "off")
    boundaries = doc.get("boundaries", {})
    if (
        policy not in ("system", "selected", "off", "cleared")
        or (policy in ("off", "cleared")) != (not doc["filters"])
        or (policy == "system" and (tuple(doc["filters"]) != SOURCES or doc["corpus_system"]))
        or not isinstance(boundaries, dict)
        or any(not isinstance(b, list) or len(b) != 2 or type(b[0]) is not int or b[0] < 1
               or not isinstance(b[1], str) or not b[1] for b in boundaries.values())
    ):
        raise PinIntegrityError("session_prompt_pins_stored_policy_invalid")
    return replace(
        state,
        policy=policy,
        boundaries=boundaries,
        filters=tuple(doc["filters"]),
        corpus_system=doc["corpus_system"],
        processors=doc["processors"],
        generation=doc["generation"],
    )


async def still_current(db: AsyncSession, state: PinState) -> bool:
    """Fast read fence on a replay: don't fetch or re-hash the entire document twice."""
    current = await db.scalar(
        select(Row.revision)
        .join(ChatSession, ChatSession.session_id == Row.session_id)
        .where(
            Row.session_id == state.session_id,
            Row.updated_by_user_id == state.user_id,
            Row.ai_instance_id == state.ai_instance_id,
            ChatSession.user_id == state.user_id,
            ChatSession.ai_instance_id == state.ai_instance_id,
        )
    )
    return current == state.revision


async def save(db: AsyncSession, state: PinState) -> None:
    """CAS both first writer and updates (including SQLite, where FOR UPDATE is a no-op). No implicit commit."""
    values = state.values()
    if state.revision == 1:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        stmt = (
            insert(Row)
            .values(session_id=state.session_id, **values)
            .on_conflict_do_nothing(index_elements=[Row.session_id])
        )
    else:
        stmt = (
            update(Row)
            .where(
                Row.session_id == state.session_id,
                Row.revision == state.revision - 1,
                Row.updated_by_user_id == state.user_id,
                Row.ai_instance_id == state.ai_instance_id,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
    if (await db.execute(stmt)).rowcount != 1:
        raise PinConflictError("revision_conflict")


async def clear(db: AsyncSession, *, session_id: UUID, user_id: UUID, ai_instance_id: UUID) -> bool:
    # Delete content even if it failed integrity validation. Keep the counter as an ABA fence.
    # Fence even a concurrent *first* default capture that read no row before deletion.
    parent = select(ChatSession.session_id).where(
        ChatSession.session_id == session_id, ChatSession.user_id == user_id, ChatSession.ai_instance_id == ai_instance_id
    )
    if await db.scalar(parent.with_for_update()) is None:
        return False
    revision = await db.scalar(select(Row.revision).where(Row.session_id == session_id).with_for_update()) or 0
    empty = PinState(
        session_id,
        user_id,
        ai_instance_id,
        revision=revision + 1,
        generation=revision + 1,
        filters=(),
        policy="cleared",
        updated_at=datetime.now(UTC).isoformat(),
    )
    await save(db, empty)
    return revision > 0
