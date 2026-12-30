from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class GenerateBindingSet(Base):
    """User-owned GENERATE binding-set artifact.

    Storage owner is always ``user_id``. Runtime activation may reference this
    from ProcessorUnit.config['generate'], but processor/session/AI/connector are
    never storage owners.

    Durable storage truth is slot-engine selection JSON stored in the historical
    ``bindings`` column for schema compatibility.
    """

    __tablename__ = "generate_binding_sets"

    binding_set_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    name = Column(String(120), nullable=False)
    display_name = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    slot_selections = Column("bindings", JSONType(), nullable=False, default=dict)
    is_default = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="generate_binding_sets")

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_generate_binding_sets_user_name"),
        Index("idx_generate_binding_sets_user_id", "user_id"),
        Index("idx_generate_binding_sets_is_default", "is_default"),
    )
