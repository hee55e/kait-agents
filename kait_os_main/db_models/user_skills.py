# 파일명: db_models/user_skills.py
# 사용자별 Skill 저장 (SKILL.md frontmatter/body; 실행 owner는 user_id)

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.orm import relationship

from kait_os_main.core.skills.contracts import (
    SkillActorAttribution,
    SkillActorKind,
    SkillAuthorship,
    SkillCreationOrigin,
    SkillFrontmatter,
    SkillManifest,
    SkillProvenance,
    SkillSourceKind,
    SkillUsageExample,
    creator_label_from_source,
    looks_like_source_url,
    normalize_skill_name,
)
from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class UserSkill(Base):
    """User-owned reusable prompt workflow artifact.

    The owner is always `user_id`. ProcessorUnit may bind/activate skills via
    its skill profile, but ProcessorUnit/AIInstance/session/connector IDs are
    never storage owners.
    """

    __tablename__ = "user_skills"

    skill_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    name = Column(String(120), nullable=False)
    display_name = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    when_to_use = Column(Text, nullable=True)
    category = Column(String(160), nullable=False, default="custom")
    tags = Column(JSONType(), nullable=False, default=list)

    frontmatter = Column(JSONType(), nullable=False, default=dict)
    body = Column(Text, nullable=False, default="")
    body_sha256 = Column(String(64), nullable=True)

    source_kind = Column(String(64), nullable=False, default=SkillSourceKind.USER.value)
    source_ref = Column(String(500), nullable=True)
    version = Column(String(64), nullable=True)

    # Attribution is display/audit metadata only. `user_id` remains the sole
    # storage owner and these fields never affect binding, priority, or permissions.
    creation_origin = Column(String(64), nullable=False, default=SkillCreationOrigin.LEGACY_UNKNOWN.value)
    creator_actor_kind = Column(String(32), nullable=False, default=SkillActorKind.UNKNOWN.value)
    creator_ai_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True)
    creator_display_name = Column(String(255), nullable=True)
    last_modified_actor_kind = Column(String(32), nullable=True)
    last_modified_ai_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True)
    last_modified_display_name = Column(String(255), nullable=True)
    authorship_verified = Column(Boolean, nullable=False, default=False)
    priority = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    usage_count = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="user_skills")

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_user_skills_user_name"),
        Index("idx_user_skills_user_id", "user_id"),
        Index("idx_user_skills_source_kind", "source_kind"),
        Index("idx_user_skills_category", "category"),
        Index("idx_user_skills_is_active", "is_active"),
        Index("idx_user_skills_creator_ai_id", "user_id", "creator_ai_id", "is_active"),
        Index("idx_user_skills_creation_origin", "user_id", "creation_origin", "is_active"),
    )

    def to_skill_authorship(self) -> SkillAuthorship:
        """Project persisted attribution without turning it into authority."""
        creator_kind = str(self.creator_actor_kind or SkillActorKind.UNKNOWN.value)
        creator_id = str(self.creator_ai_id) if self.creator_ai_id else None
        creator_name = self.creator_display_name or "Unknown creator"
        provenance: SkillProvenance | None = None
        if looks_like_source_url(creator_name):
            # A locator is provenance, not a person. Older import paths stored
            # the repository URL in the creator column; the readable label is
            # derived from it and the URL moves to provenance.
            source = str(self.source_ref or creator_name).strip() or creator_name
            provenance = SkillProvenance(source=source)
            creator_name = creator_label_from_source(source) or "Unknown creator"
        last_modified = None
        if self.last_modified_actor_kind or self.last_modified_ai_id or self.last_modified_display_name:
            last_modified = SkillActorAttribution(
                kind=str(self.last_modified_actor_kind or SkillActorKind.UNKNOWN.value),
                id=str(self.last_modified_ai_id) if self.last_modified_ai_id else None,
                display_name=self.last_modified_display_name or "Unknown editor",
            )
        return SkillAuthorship(
            creation_origin=str(self.creation_origin or SkillCreationOrigin.LEGACY_UNKNOWN.value),
            creator=SkillActorAttribution(
                kind=creator_kind,
                id=creator_id,
                display_name=creator_name,
            ),
            last_modified_by=last_modified,
            provenance=provenance,
            verified=bool(self.authorship_verified),
        )

    @property
    def authorship(self) -> SkillAuthorship:
        """Read-model property used by API schemas."""
        return self.to_skill_authorship()

    @property
    def usage_examples(self) -> list[SkillUsageExample]:
        """Human-facing API projection; frontmatter remains the storage owner."""
        return SkillFrontmatter.from_raw_frontmatter(self.frontmatter).usage_examples

    def to_skill_manifest(self, *, include_body: bool = False) -> SkillManifest:
        """Convert a persisted row into the runtime-neutral Skill manifest contract."""
        if not isinstance(self.skill_id, uuid.UUID):
            raise ValueError("Persisted UserSkill.skill_id is required for runtime manifest projection")
        if not isinstance(self.user_id, uuid.UUID):
            raise ValueError("Persisted UserSkill.user_id is required for runtime manifest projection")
        # DB-backed Skills expose summary fields as first-class columns, while
        # portable SKILL.md packages keep them in frontmatter. Merge the DB
        # columns as fallbacks so sparse frontmatter does not erase catalog
        # triggers, display names, or versions at runtime.
        raw_frontmatter = dict(self.frontmatter or {})
        raw_frontmatter.setdefault("name", self.display_name or self.name)
        if self.description is not None:
            raw_frontmatter.setdefault("description", self.description)
        if self.when_to_use is not None:
            raw_frontmatter.setdefault("when_to_use", self.when_to_use)
        if self.version is not None:
            raw_frontmatter.setdefault("version", self.version)
        frontmatter = SkillFrontmatter.from_raw_frontmatter(raw_frontmatter)
        return SkillManifest.from_frontmatter(
            name=normalize_skill_name(self.name),
            frontmatter=frontmatter,
            source_kind=SkillSourceKind(self.source_kind or SkillSourceKind.USER.value),
            # DB-backed UserSkill manifests need a stable runtime locator even
            # when ``source_ref`` stores arbitrary provenance supplied by the
            # author/import path.  Lazy loading must never interpret provenance
            # text as a filesystem path.
            source_ref=f"user_skill:{self.skill_id}",
            priority=int(self.priority or 0),
            body=self.body if include_body else None,
            metadata={
                "skill_id": str(self.skill_id),
                "user_id": str(self.user_id),
                "category": self.category,
                "tags": list(self.tags or []),
                "usage_count": self.usage_count,
                "updated_at": self.updated_at.isoformat() if self.updated_at else None,
                "body_sha256": (
                    hashlib.sha256((self.body or '').encode()).hexdigest() if include_body else self.body_sha256
                ),
                **({"provenance_source_ref": self.source_ref} if self.source_ref else {}),
            },
            category=self.category,
            tags=list(self.tags or []),
            authorship=self.to_skill_authorship(),
        )

    def __repr__(self) -> str:
        return f"<UserSkill(name='{self.name}', user_id={self.user_id})>"


@event.listens_for(UserSkill, 'before_insert')
@event.listens_for(UserSkill, 'before_update')
def _track_skill_body(_mapper, _connection, target: UserSkill) -> None:
    # Never force an implicit async SELECT for a metadata-only update.
    if 'body' in target.__dict__:
        target.body_sha256 = hashlib.sha256((target.body or '').encode()).hexdigest()
