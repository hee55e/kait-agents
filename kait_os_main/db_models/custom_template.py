import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class CustomTemplate(Base):
    """User-owned custom template persistence for Template Catalog Phase 2."""

    __tablename__ = "custom_templates"

    template_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    family = Column(String(64), nullable=False)
    slug = Column(String(160), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String(160), nullable=False, default="general")
    tags = Column(JSONType(), nullable=False, default=list)
    status = Column(String(32), nullable=False, default="active")
    payload_schema_version = Column(Integer, nullable=False, default=1)
    payload = Column(JSONType(), nullable=False, default=dict)
    source_kind = Column(String(64), nullable=True)
    source_ref = Column(String(255), nullable=True)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="custom_templates")

    __table_args__ = (
        UniqueConstraint("user_id", "family", "slug", name="uq_custom_templates_user_family_slug"),
        Index("idx_custom_templates_user_id", "user_id"),
        Index("idx_custom_templates_family", "family"),
        Index("idx_custom_templates_status", "status"),
        Index("idx_custom_templates_category", "category"),
    )

    def __repr__(self) -> str:
        return f"<CustomTemplate(family='{self.family}', slug='{self.slug}', user_id={self.user_id})>"
