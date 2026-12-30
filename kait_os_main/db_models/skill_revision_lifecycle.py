"""Skill revision lifecycle ledger: trash/tombstone state and post-hoc use evidence.

Two append-mostly tables owned by the Skill lifecycle layer
(`kait_os_main/core/skills/lifecycle.py`):

* ``skill_revision_trash`` — one row per ``(user_id, revision)``.  The row is the
  block record: while it exists in ``trashed``/``expired`` state the revision may
  not be collected again.  Rows are never deleted, because an ``expired`` row is
  the permanent tombstone that prevents re-collection after the restore window.
* ``skill_use_ledger`` — immutable-ish use evidence used for post-hoc review.
  ``before``/``after``/``reference``/``note`` are retained as evidence; ``note``
  is untrusted caller text and must never be replayed as an instruction.

Neither table stores Skill body content, file paths, or artifacts, so lifecycle
cleanup can never delete another owner's source or file.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now

TRASH_STATE_TRASHED = "trashed"
TRASH_STATE_RESTORED = "restored"
TRASH_STATE_EXPIRED = "expired"

USE_VERDICT_KEEP = "keep"
USE_VERDICT_REJECT = "reject"


class SkillRevisionTrash(Base):
    """Block record for one exact immutable Skill revision of one account."""

    __tablename__ = "skill_revision_trash"

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    # 64-char lowercase hex content revision supplied by the parent runtime.
    revision = Column(String(64), primary_key=True)

    name = Column(String(120), nullable=False)
    state = Column(String(16), nullable=False, default=TRASH_STATE_TRASHED)
    # Untrusted caller text; sanitized on write and echoed as data only.
    reason = Column(Text, nullable=True)

    # Evidence links. ``use_id`` points at the review that caused the trash.
    use_id = Column(UUIDType(), nullable=True)
    # DB-backed user Skill identity, when the trashed revision came from a row.
    skill_id = Column(UUIDType(), nullable=True)
    # Exact ``UserSkill.updated_at.isoformat()`` asserted by the caller.  Guarded
    # cleanup deletes the row only when this still matches the live row.
    source_updated_at = Column(String(64), nullable=True)

    trashed_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    # trashed_at + retention window. Written once and never extended, so repeated
    # trashing cannot postpone the permanent-tombstone boundary.
    expires_at = Column(DateTime(timezone=True), nullable=False)
    expired_at = Column(DateTime(timezone=True), nullable=True)
    restored_at = Column(DateTime(timezone=True), nullable=True)
    # Set only after the guarded underlying-row cleanup actually ran.
    purged_at = Column(DateTime(timezone=True), nullable=True)
    # Why a guarded cleanup declined to delete (e.g. the owner edited the row).
    purge_skipped_reason = Column(String(64), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now, onupdate=get_utc_now)

    __table_args__ = (
        CheckConstraint(
            "state IN ('trashed','restored','expired')",
            name="ck_skill_revision_trash_state",
        ),
        Index("idx_skill_revision_trash_owner_state_expiry", "user_id", "state", "expires_at"),
    )


class SkillUseLedger(Base):
    """One recorded use of an exact Skill revision, evaluable after the fact."""

    __tablename__ = "skill_use_ledger"

    use_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    # Digest of the caller-visible identity tuple; makes record_use idempotent
    # without an explicit idempotency-key parameter.
    use_key = Column(String(64), nullable=False)

    name = Column(String(120), nullable=False)
    revision = Column(String(64), nullable=False)
    processor_id = Column(UUIDType(), nullable=True)
    session_id = Column(UUIDType(), nullable=True)
    skill_id = Column(UUIDType(), nullable=True)
    source_updated_at = Column(String(64), nullable=True)

    used_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    verdict = Column(String(16), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    # Retained evidence. Never interpreted as instruction.
    before_text = Column(Text, nullable=True)
    after_text = Column(Text, nullable=True)
    reference = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    evidence_truncated = Column(Boolean, nullable=False, default=False)

    __table_args__ = (
        UniqueConstraint("user_id", "use_key", name="uq_skill_use_ledger_owner_key"),
        CheckConstraint(
            "verdict IS NULL OR verdict IN ('keep','reject')",
            name="ck_skill_use_ledger_verdict",
        ),
        Index("idx_skill_use_ledger_owner_used", "user_id", "used_at"),
        Index("idx_skill_use_ledger_owner_name_used", "user_id", "name", "used_at"),
    )
