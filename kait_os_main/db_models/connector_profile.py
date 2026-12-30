"""Normalized Connector Profile persistence models.

Connector Profiles own reusable secret-free configuration only. UserConnector
continues to own ConnectorInstance credentials, status, expiry, and account
identity. ProcessorUnit config presets remain unrelated authoring snapshots.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    DDL,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType

SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_TRIGGER = "trg_connector_profile_revision_immutable"
SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_TRIGGER}
BEFORE UPDATE ON connector_profile_revisions
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'connector_profile_revisions are immutable; create a new revision');
END
"""


SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_TRIGGER = (
    "trg_ai_connector_profile_assignment_pin_owner_insert"
)
SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_TRIGGER = (
    "trg_ai_connector_profile_assignment_pin_owner_update"
)
_SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_OWNER_WHEN = """
NEW.pinned_revision_id IS NOT NULL
AND NOT EXISTS (
    SELECT 1
    FROM connector_profile_revisions AS revision
    WHERE revision.profile_id = NEW.profile_id
      AND revision.revision_id = NEW.pinned_revision_id
)
""".strip()
SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_TRIGGER}
BEFORE INSERT ON ai_connector_profile_assignments
FOR EACH ROW
WHEN {_SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_OWNER_WHEN}
BEGIN
    SELECT RAISE(ABORT, 'pinned Connector Profile revision must belong to assignment profile');
END
"""
SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_DDL = f"""
CREATE TRIGGER IF NOT EXISTS {SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_TRIGGER}
BEFORE UPDATE OF profile_id, pinned_revision_id ON ai_connector_profile_assignments
FOR EACH ROW
WHEN {_SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_OWNER_WHEN}
BEGIN
    SELECT RAISE(ABORT, 'pinned Connector Profile revision must belong to assignment profile');
END
"""


class ConnectorProfile(Base):
    """Mutable logical identity for one user-owned profile bundle."""

    __tablename__ = "connector_profiles"

    profile_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User")
    revisions = relationship(
        "ConnectorProfileRevision",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="ConnectorProfileRevision.revision_number",
    )
    assignments = relationship("AIConnectorProfileAssignment", back_populates="profile")

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_connector_profiles_user_name"),
        Index("idx_connector_profiles_user_id", "user_id"),
    )


class ConnectorProfileRevision(Base):
    """Profile-lifetime UPDATE-immutable sparse revision; parent deletion cascades."""

    __tablename__ = "connector_profile_revisions"

    revision_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    profile_id = Column(
        UUIDType(),
        ForeignKey("connector_profiles.profile_id", ondelete="CASCADE"),
        nullable=False,
    )
    revision_number = Column(Integer, nullable=False)
    schema_version = Column(Integer, nullable=False, default=1)
    entries = Column(JSONType(), nullable=False, default=dict)
    content_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)

    profile = relationship("ConnectorProfile", back_populates="revisions")

    __table_args__ = (
        UniqueConstraint("profile_id", "revision_number", name="uq_connector_profile_revision_number"),
        UniqueConstraint(
            "profile_id",
            "revision_id",
            name="uq_connector_profile_revision_profile_identity",
        ),
        CheckConstraint("revision_number >= 1", name="ck_connector_profile_revision_positive"),
        CheckConstraint("schema_version = 1", name="ck_connector_profile_revision_schema_v1"),
        Index("idx_connector_profile_revisions_profile_id", "profile_id"),
        Index("idx_connector_profile_revisions_hash", "content_hash"),
    )


@event.listens_for(ConnectorProfileRevision, "before_update")
def _reject_connector_profile_revision_update(_mapper, _connection, _target) -> None:
    raise ValueError("ConnectorProfileRevision is immutable; create a new revision")


# Client/local SQLite schemas are often created through ``Base.metadata.create_all``
# instead of Alembic. Keep profile-lifetime UPDATE immutability at the database
# boundary in that path too; the compatibility backfill in database.py covers pre-existing
# SQLite tables whose original CREATE TABLE did not fire this event.
event.listen(
    ConnectorProfileRevision.__table__,
    "after_create",
    DDL(SQLITE_CONNECTOR_PROFILE_REVISION_IMMUTABILITY_DDL).execute_if(dialect="sqlite"),
)


class AIConnectorProfileAssignment(Base):
    """One optional follow-latest or pinned profile assignment per AI."""

    __tablename__ = "ai_connector_profile_assignments"

    assignment_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
    )
    profile_id = Column(
        UUIDType(),
        ForeignKey("connector_profiles.profile_id", ondelete="RESTRICT"),
        nullable=False,
    )
    tracking_mode = Column(String(32), nullable=False, default="follow_latest")
    pinned_revision_id = Column(UUIDType(), nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    profile = relationship("ConnectorProfile", back_populates="assignments")
    ai_instance = relationship("AIInstance")
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint("ai_instance_id", name="uq_ai_connector_profile_assignment_ai"),

        ForeignKeyConstraint(
            ["profile_id", "pinned_revision_id"],
            [
                "connector_profile_revisions.profile_id",
                "connector_profile_revisions.revision_id",
            ],
            name="fk_ai_connector_profile_assignment_pinned_revision_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "tracking_mode IN ('follow_latest', 'pin_revision')",
            name="ck_ai_connector_profile_assignment_tracking_mode",
        ),
        CheckConstraint(
            "(tracking_mode = 'follow_latest' AND pinned_revision_id IS NULL) OR "
            "(tracking_mode = 'pin_revision' AND pinned_revision_id IS NOT NULL)",
            name="ck_ai_connector_profile_assignment_pin_contract",
        ),
        Index("idx_ai_connector_profile_assignments_user_id", "user_id"),
        Index("idx_ai_connector_profile_assignments_profile_id", "profile_id"),
    )


# SQLite foreign keys are connection-opt-in. Keep same-profile pin ownership
# fail-closed for create_all databases even when direct SQL omits that PRAGMA.
event.listen(
    AIConnectorProfileAssignment.__table__,
    "after_create",
    DDL(SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_INSERT_DDL).execute_if(dialect="sqlite"),
)
event.listen(
    AIConnectorProfileAssignment.__table__,
    "after_create",
    DDL(SQLITE_CONNECTOR_PROFILE_ASSIGNMENT_PIN_UPDATE_DDL).execute_if(dialect="sqlite"),
)


class AIConnectorConnectionBinding(Base):
    """Explicit AI + ConnectorDefinition -> ConnectorInstance binding."""

    __tablename__ = "ai_connector_connection_bindings"

    binding_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
    )
    connector_id = Column(String(100), nullable=False)
    connector_instance_id = Column(
        UUIDType(),
        ForeignKey("user_connectors.connector_instance_id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    ai_instance = relationship("AIInstance")
    connector_instance = relationship("UserConnector")
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint(
            "ai_instance_id",
            "connector_id",
            name="uq_ai_connector_connection_binding_definition",
        ),
        Index("idx_ai_connector_connection_bindings_user_id", "user_id"),
        Index("idx_ai_connector_connection_bindings_instance_id", "connector_instance_id"),
    )


class ConnectorUseSiteOverride(Base):
    """Secret-free sparse delta for an exact AI + Processor[/node] use site."""

    __tablename__ = "connector_use_site_overrides"

    override_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
    )
    processor_id = Column(
        UUIDType(),
        ForeignKey("processor_units.processor_id", ondelete="CASCADE"),
        nullable=False,
    )
    scope_type = Column(String(20), nullable=False)
    scope_key = Column(String(255), nullable=False)
    connector_id = Column(String(100), nullable=False)
    configs = Column(JSONType(), nullable=False, default=dict)
    content_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User")
    ai_instance = relationship("AIInstance")
    processor = relationship("ProcessorUnit")

    __table_args__ = (
        UniqueConstraint(
            "ai_instance_id",
            "processor_id",
            "scope_type",
            "scope_key",
            "connector_id",
            name="uq_connector_use_site_override",
        ),
        CheckConstraint(
            "(scope_type = 'processor' AND scope_key = 'processor') OR "
            "(scope_type = 'node' AND scope_key LIKE 'node:%')",
            name="ck_connector_use_site_override_scope",
        ),
        Index("idx_connector_use_site_overrides_user_ai", "user_id", "ai_instance_id"),
        Index("idx_connector_use_site_overrides_processor", "processor_id"),
    )
