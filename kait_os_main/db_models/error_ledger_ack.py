"""Error ledger acknowledgement model.

An ack records "the owner focused on this fingerprint and took this action".
It is **not** a fix claim: acknowledging must never remove a group from the
ledger, and a later recurrence past `seen_through_last_seen_at` is the evidence
that the recorded action was wrong.

The table is append-only. A new ack for the same fingerprint is a new row and
the previous active row receives `superseded_at`; ack content is never updated
or deleted, because the action history is the input to recurrence reporting.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, String, Text, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.utils.datetime_utils import get_utc_now

from .database import Base
from .types import UUIDType


class ErrorLedgerAck(Base):
    """One append-only acknowledgement of one error fingerprint."""

    __tablename__ = "error_ledger_acks"

    id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    fingerprint = Column(String(12), nullable=False, index=True)

    acknowledged_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    acknowledged_by = Column(String(255), nullable=False)
    ack_note = Column(Text, nullable=False, comment="Required. What was actually tried.")
    ack_action_taken = Column(String(120), nullable=True)

    seen_through_last_seen_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Group last_seen at ack time. Recurrence watermark.",
    )
    seen_through_occurrence_count = Column(Integer, nullable=False, default=0)

    superseded_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)

    __table_args__ = (
        # At most one active ack per fingerprint. Older rows keep their content
        # and are marked superseded instead of being rewritten.
        Index(
            "uq_error_ledger_acks_active_fingerprint",
            "fingerprint",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
            sqlite_where=text("superseded_at IS NULL"),
        ),
        Index("ix_error_ledger_acks_fingerprint_acknowledged_at", "fingerprint", "acknowledged_at"),
        CheckConstraint(
            "length(trim(ack_note)) > 0",
            name="ck_error_ledger_acks_ack_note_not_blank",
        ),
        CheckConstraint(
            "length(trim(acknowledged_by)) > 0",
            name="ck_error_ledger_acks_acknowledged_by_not_blank",
        ),
        CheckConstraint(
            "seen_through_occurrence_count >= 0",
            name="ck_error_ledger_acks_occurrence_count_non_negative",
        ),
    )


def _require_text(value: object, *, field: str) -> str:
    """Reject blank/missing text so evidence fields cannot be silently empty."""

    text_value = "" if value is None else str(value).strip()
    if not text_value:
        raise ValueError(f"{field} is required and must not be blank")
    return text_value


def _as_utc(value: datetime, *, field: str) -> datetime:
    """Coerce to an aware UTC datetime; naive input is read as UTC."""

    if not isinstance(value, datetime):
        raise TypeError(f"{field} must be a datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def load_active_acks(
    session: AsyncSession,
    fingerprints: Sequence[str] | None = None,
) -> list[ErrorLedgerAck]:
    """Return non-superseded acks, newest first, optionally scoped to fingerprints.

    An empty `fingerprints` sequence means "nothing was asked for" and returns
    an empty list; `None` means "every active ack".
    """

    stmt = select(ErrorLedgerAck).where(ErrorLedgerAck.superseded_at.is_(None))
    if fingerprints is not None:
        keys = [key for key in (str(item).strip() for item in fingerprints) if key]
        if not keys:
            return []
        stmt = stmt.where(ErrorLedgerAck.fingerprint.in_(keys))
    stmt = stmt.order_by(ErrorLedgerAck.acknowledged_at.desc(), ErrorLedgerAck.created_at.desc())

    result = await session.execute(stmt)
    return list(result.scalars().all())


async def record_ack(
    session: AsyncSession,
    *,
    fingerprint: str,
    acknowledged_by: str,
    ack_note: str,
    seen_through_last_seen_at: datetime,
    seen_through_occurrence_count: int,
    ack_action_taken: str | None = None,
) -> ErrorLedgerAck:
    """Append a new ack and supersede the prior active one in the same transaction.

    `ack_note` is mandatory: it is the record of what was tried, which is what a
    later recurrence contradicts. Blank notes are rejected before any write.
    The caller owns the commit.
    """

    key = _require_text(fingerprint, field="fingerprint")
    actor = _require_text(acknowledged_by, field="acknowledged_by")
    note = _require_text(ack_note, field="ack_note")
    action = None if ack_action_taken is None else (str(ack_action_taken).strip() or None)

    watermark = _as_utc(seen_through_last_seen_at, field="seen_through_last_seen_at")
    occurrence_count = int(seen_through_occurrence_count)
    if occurrence_count < 0:
        raise ValueError("seen_through_occurrence_count must not be negative")

    now = get_utc_now()

    # Supersede first: the partial unique index allows only one active row.
    await session.execute(
        update(ErrorLedgerAck)
        .where(ErrorLedgerAck.fingerprint == key, ErrorLedgerAck.superseded_at.is_(None))
        .values(superseded_at=now)
    )

    ack = ErrorLedgerAck(
        id=uuid.uuid4(),
        fingerprint=key,
        acknowledged_at=now,
        acknowledged_by=actor,
        ack_note=note,
        ack_action_taken=action,
        seen_through_last_seen_at=watermark,
        seen_through_occurrence_count=occurrence_count,
        superseded_at=None,
        created_at=now,
    )
    session.add(ack)
    await session.flush()
    return ack
