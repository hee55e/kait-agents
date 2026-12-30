"""Independent AI Portfolio aggregate; never embedded in AI profile metadata."""

from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import JSONType, UUIDType


class PortfolioCollection(Base):
    __tablename__ = "ai_portfolio_collections"
    ai_instance_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=False)
    featured_work_id = Column(UUIDType(), nullable=True)
    __table_args__ = (CheckConstraint("version >= 1", name="ck_portfolio_version"),)


class PortfolioWork(Base):
    __tablename__ = "ai_portfolio_works"
    id = Column(UUIDType(), primary_key=True, default=uuid4)
    ai_instance_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    title = Column(String(160), nullable=False)
    summary = Column(Text, nullable=False, default="")
    category = Column(String(80), nullable=False, default="general")
    content = Column(JSONType(), nullable=False, default=dict)
    visibility = Column(String(16), nullable=False, default="private")
    archived = Column(Boolean, nullable=False, default=False)
    revision = Column(Integer, nullable=False, default=1)
    order = Column(Integer, nullable=False, default=0)
    idempotency_key = Column(String(120), nullable=False)
    request_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (
        UniqueConstraint("ai_instance_id", "idempotency_key", name="uq_portfolio_create_key"),
        CheckConstraint("revision >= 1", name="ck_portfolio_revision"),
        CheckConstraint("visibility IN ('private','published')", name="ck_portfolio_visibility"),
        Index("ix_portfolio_ai_order", "ai_instance_id", "order"),
    )


class PortfolioRevision(Base):
    __tablename__ = "ai_portfolio_revisions"
    work_id = Column(UUIDType(), ForeignKey("ai_portfolio_works.id", ondelete="CASCADE"), primary_key=True)
    revision = Column(Integer, primary_key=True)
    snapshot = Column(JSONType(), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PortfolioAsset(Base):
    __tablename__ = "ai_portfolio_assets"
    id = Column(UUIDType(), primary_key=True, default=uuid4)
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    filename = Column(String(160), nullable=False)
    mime_type = Column(String(80), nullable=False)
    byte_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    body = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (CheckConstraint("byte_size > 0 AND byte_size <= 8388608", name="ck_portfolio_asset_size"),)


# No endpoint updates/deletes history. Reject direct UPDATE at ORM and DB boundaries.
from sqlalchemy import DDL, event


@event.listens_for(PortfolioRevision, "before_update")
def _reject_revision_update(mapper, connection, target):
    raise ValueError("Portfolio revisions are immutable")


event.listen(
    PortfolioRevision.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER ai_portfolio_revision_immutable BEFORE UPDATE ON ai_portfolio_revisions BEGIN SELECT RAISE(ABORT, 'Portfolio revisions are immutable'); END"
    ).execute_if(dialect="sqlite"),
)
event.listen(
    PortfolioRevision.__table__,
    "after_create",
    DDL(
        "CREATE OR REPLACE FUNCTION ai_portfolio_revision_immutable_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Portfolio revisions are immutable'; END $$"
    ).execute_if(dialect="postgresql"),
)
event.listen(
    PortfolioRevision.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER ai_portfolio_revision_immutable BEFORE UPDATE ON ai_portfolio_revisions FOR EACH ROW EXECUTE FUNCTION ai_portfolio_revision_immutable_fn()"
    ).execute_if(dialect="postgresql"),
)
