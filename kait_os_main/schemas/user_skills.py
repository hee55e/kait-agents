# 파일명: schemas/user_skills.py
# User-owned Skill API/service schemas.

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_serializer, field_validator, model_validator

from kait_os_main.core.skills.contracts import (
    ProcessorSkillProfile,
    SkillAuthorship,
    SkillFrontmatter,
    SkillSourceKind,
    SkillUsageExample,
    normalize_skill_category,
    normalize_skill_name,
    normalize_skill_tags,
)


class SkillFavorites(BaseModel):
    """Account-wide UI preference, independent of all runtime binding."""

    skill_names: list[str] = Field(default_factory=list)


class SkillFavoriteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    favorite: StrictBool


class UserSkillBase(BaseModel):
    """Base schema for user-owned Skill rows."""

    name: str = Field(..., description="Canonical skill name without leading slash")
    display_name: str | None = Field(default=None, description="UI display name")
    description: str | None = Field(default=None, description="Short listing description")
    when_to_use: str | None = Field(default=None, description="Model-facing use hint")
    category: str = Field(default="custom")
    tags: list[str] = Field(default_factory=list)
    usage_examples: list[SkillUsageExample] = Field(default_factory=list, max_length=10)
    frontmatter: dict[str, object] = Field(default_factory=dict)
    body: str = Field(default="")
    source_kind: SkillSourceKind = Field(default=SkillSourceKind.USER)
    source_ref: str | None = Field(default=None)
    version: str | None = Field(default=None)
    priority: int = Field(default=0, ge=0)

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_skill_name(value)

    @field_validator("display_name", "description", "when_to_use", "source_ref", "version")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category(cls, value: object) -> str:
        return normalize_skill_category(value, default="custom") or "custom"

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> list[str]:
        return normalize_skill_tags(value)

    @model_validator(mode="after")
    def align_frontmatter_summary_fields(self) -> "UserSkillBase":
        fm = SkillFrontmatter.from_raw_frontmatter(self.frontmatter)
        # The optional API field is a projection of the existing frontmatter
        # JSON owner, not a second persisted copy or a schema migration.
        if "usage_examples" in self.model_fields_set:
            self.frontmatter = {**self.frontmatter, "usage_examples": [item.model_dump() for item in self.usage_examples]}
        else:
            self.usage_examples = list(fm.usage_examples)
            if "usage_examples" in self.frontmatter:
                self.frontmatter = {**self.frontmatter, "usage_examples": [item.model_dump() for item in self.usage_examples]}
        if self.display_name is None:
            self.display_name = fm.name or self.name
        if self.description is None:
            self.description = fm.description
        if self.when_to_use is None:
            self.when_to_use = fm.when_to_use
        if self.version is None:
            self.version = fm.version
        return self


class UserSkillCreate(UserSkillBase):
    """Create a user-owned Skill.

    Public user Skill creation always produces user-owned rows. Higher-priority
    sources such as managed/system/project/MCP have separate admission paths and
    must not be spoofed through the user CRUD API.
    """

    @field_validator("source_kind", mode="before")
    @classmethod
    def enforce_user_source_kind(cls, value: object) -> SkillSourceKind:
        if value in (None, ""):
            return SkillSourceKind.USER
        raw = value.value if isinstance(value, SkillSourceKind) else str(value).strip()
        if raw != SkillSourceKind.USER.value:
            raise ValueError("User-created Skills must use source_kind='user'")
        return SkillSourceKind.USER


class UserSkillUpdate(BaseModel):
    """Patch a user-owned Skill."""

    display_name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    usage_examples: list[SkillUsageExample] | None = Field(default=None, max_length=10)
    frontmatter: dict[str, object] | None = None
    body: str | None = None
    source_ref: str | None = None
    version: str | None = None
    priority: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


    @field_validator("usage_examples", mode="before")
    @classmethod
    def reject_null_usage_examples(cls, value: object) -> object:
        if value is None:
            raise ValueError("usage_examples must be a list; use [] to clear")
        return value

    @field_validator("frontmatter")
    @classmethod
    def validate_frontmatter_examples(cls, value: dict[str, object] | None) -> dict[str, object] | None:
        if value is not None and "usage_examples" in value:
            fm = SkillFrontmatter.from_raw_frontmatter(value)
            return {**value, "usage_examples": [item.model_dump() for item in fm.usage_examples]}
        return value

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category(cls, value: object) -> str | None:
        return normalize_skill_category(value, default=None)

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> list[str] | None:
        if value is None:
            return None
        return normalize_skill_tags(value)


class UserSkill(UserSkillBase):
    """UserSkill response schema."""

    skill_id: UUID
    user_id: UUID
    is_active: bool = True
    usage_count: int = 0
    created_at: datetime
    updated_at: datetime
    authorship: SkillAuthorship = Field(default_factory=SkillAuthorship.unknown)

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, use_enum_values=True)

    @field_serializer("skill_id", "user_id", when_used="json")
    def _serialize_uuid(self, value: UUID) -> str:
        return str(value)


class UserSkillList(BaseModel):
    skills: list[UserSkill]
    total: int


class AvailableSkill(BaseModel):
    """Unified available Skill catalog item for Studio/processor binding UI."""

    name: str
    display_name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    source_kind: str
    source_ref: str | None = None
    frontmatter: dict[str, object] = Field(default_factory=dict)
    body: str | None = Field(default=None, description="Full SKILL.md body returned only by explicit detail/view endpoints")
    mode: str | None = None
    argument_hint: str | None = None
    arguments: list[str] = Field(default_factory=list)
    version: str | None = None
    category: str | None = None
    tags: list[str] = Field(default_factory=list)
    usage_examples: list[SkillUsageExample] = Field(default_factory=list, max_length=10)
    authorship: SkillAuthorship = Field(default_factory=SkillAuthorship.unknown)
    work_domains: list[str] = Field(default_factory=list)
    # Account-scoped presentation icon (http(s) URL, uploaded asset path, or
    # data:image URL). Deliberately NOT on SkillManifest: the icon must never
    # enter the request snapshot or its fingerprint. The /available catalog ETag
    # does mix in an icon digest so an icon edit is not served stale from a 304.
    icon_url: str | None = None


class AvailableSkillWorkDomain(BaseModel):
    """Shared human/AI discovery facet; never activation authority."""

    id: str
    label: str
    label_en: str
    description: str
    description_en: str
    count: int


class AvailableSkillPackageEntry(BaseModel):
    """One metadata-only entry in the selected resolved Skill package."""

    path: str
    name: str
    kind: str
    size_bytes: int | None = None
    media_type: str | None = None
    read_status: str


class AvailableSkillPackage(BaseModel):
    """Bounded read-only package tree for one resolved winner manifest."""

    skill_name: str
    source_kind: str
    availability: str
    virtual: bool = False
    entries: list[AvailableSkillPackageEntry] = Field(default_factory=list)
    truncated: bool = False
    max_entries: int
    max_depth: int
    text_max_bytes: int
    unsupported_reason: str | None = None


class AvailableSkillPackageFile(BaseModel):
    """Bounded UTF-8 text read or metadata-only binary/unsupported result."""

    skill_name: str
    source_kind: str
    availability: str
    virtual: bool = False
    path: str
    name: str
    size_bytes: int
    media_type: str
    encoding: str | None = None
    content: str | None = None
    read_status: str
    unsupported_reason: str | None = None


class AvailableSkillCreatorGroup(BaseModel):
    """Creator facet for Studio without exposing owner identities."""

    key: str
    display_name: str
    kind: str
    skill_names: list[str] = Field(default_factory=list)
    total: int


class AvailableSkillCategoryGroup(BaseModel):
    """Category facet without duplicating full Skill objects."""

    category: str
    skill_names: list[str] = Field(default_factory=list)
    total: int


class AvailableSkillList(BaseModel):
    skills: list[AvailableSkill]
    total: int
    sources: dict[str, int] = Field(default_factory=dict)
    categories: dict[str, int] = Field(default_factory=dict)
    groups: list[AvailableSkillCategoryGroup] = Field(default_factory=list)
    creators: list[AvailableSkillCreatorGroup] = Field(default_factory=list)
    work_domains: list[AvailableSkillWorkDomain] = Field(default_factory=list)


class ProcessorSkillProfilePayload(BaseModel):
    """Schema wrapper for ProcessorUnit.config['skills']."""

    skills: ProcessorSkillProfile = Field(default_factory=ProcessorSkillProfile)

    model_config = ConfigDict(use_enum_values=True)


class ProcessorSkillBulkBindingRequest(BaseModel):
    """Apply one binding mode to a normalized Skill-name set atomically."""

    skill_names: list[str] = Field(default_factory=list, max_length=5_000)
    mode: str = Field(default="enable", pattern="^(enable|disable|replace)$")
    require_user_skill_exists: bool = False

    @field_validator("skill_names", mode="before")
    @classmethod
    def normalize_skill_names(cls, value: object) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("skill_names must be a list")
        result: list[str] = []
        seen: set[str] = set()
        for item in value:
            normalized = normalize_skill_name(str(item))
            if normalized not in seen:
                seen.add(normalized)
                result.append(normalized)
        return result
