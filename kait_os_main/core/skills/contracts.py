"""KAIT Skill manifest and binding contracts.

This module intentionally owns only validation/normalization contracts for
reusable prompt-workflow skills. It does not execute skills and does not own
runtime history. Runtime execution belongs to the future SkillExecutionService
and Layer 2 journal boundary.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SKILL_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,119}$")
SKILL_ARGUMENT_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SKILL_CATEGORY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,159}$")
DEFAULT_SKILL_PRIORITY: tuple[str, ...] = ("managed", "user", "project", "mcp", "system")
DEFAULT_SKILL_CATEGORY = "uncategorized"
DEFAULT_SKILL_CATALOG_TOKEN_RATIO = 0.01
DEFAULT_MAX_SKILL_BODY_CHARS = 65_536
DEFAULT_MAX_SKILL_ARGUMENT_CHARS = 8_192
DEFAULT_MAX_SAME_SKILL_INVOCATIONS_PER_TURN = 3
DEFAULT_ALLOWED_SKILL_EFFORTS: tuple[str, ...] = ("low", "medium", "high")
SUPPORTED_SKILL_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


class SkillSourceKind(StrEnum):
    """Canonical Skill source priority axis."""

    MANAGED = "managed"
    USER = "user"
    PROJECT = "project"
    MCP = "mcp"
    SYSTEM = "system"


class SkillActorKind(StrEnum):
    """Non-authoritative actor taxonomy for Skill authorship display/audit."""

    AI = "ai"
    OWNER_USER = "owner_user"
    SYSTEM = "system"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


class SkillCreationOrigin(StrEnum):
    """How a Skill entered its current owner scope; never a permission axis."""

    AI_AUTHORED = "ai_authored"
    OWNER_USER_AUTHORED = "owner_user_authored"
    SYSTEM_BUNDLED = "system_bundled"
    EXTERNAL_IMPORTED = "external_imported"
    FILE_PACKAGE = "file_package"
    LEGACY_UNKNOWN = "legacy_unknown"


class SkillActorAttribution(BaseModel):
    """Stable actor reference plus a deletion/rename-safe display snapshot."""

    kind: SkillActorKind = SkillActorKind.UNKNOWN
    id: str | None = None
    display_name: str = "Unknown creator"

    model_config = ConfigDict(use_enum_values=True, extra="forbid")

    @field_validator("id", mode="before")
    @classmethod
    def normalize_actor_id(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: object) -> str:
        text = str(value or "").strip()
        return text[:255] or "Unknown creator"

    @model_validator(mode="after")
    def validate_ai_identity(self) -> "SkillActorAttribution":
        if self.kind == SkillActorKind.AI.value and self.id is not None:
            try:
                UUID(self.id)
            except (TypeError, ValueError) as exc:
                raise ValueError("AI Skill attribution id must be a UUID") from exc
        return self


class SkillProvenance(BaseModel):
    """Where an externally acquired package came from.

    Provenance is a locator, never a permission axis and never a creator name.
    A repository URL belongs here; the creator field carries a human-readable
    attribution instead.
    """

    source: str | None = None
    source_url: str | None = None
    source_revision: str | None = None
    archive_sha256: str | None = None

    model_config = ConfigDict(extra="ignore")

    @field_validator("source", "source_url", "source_revision", "archive_sha256", mode="before")
    @classmethod
    def normalize_provenance_text(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None


def looks_like_source_url(value: object) -> bool:
    text = str(value or "").strip().lower()
    return text.startswith(("http://", "https://"))


def creator_label_from_source(source: object) -> str | None:
    """Derive a readable creator attribution from a repository source locator.

    ``https://github.com/owner/repo[/tree/...]`` becomes ``owner/repo``. A bare
    ``owner/repo`` shorthand is already a label. Anything else is unknown: the
    locator stays in provenance rather than being shown as a creator.
    """
    text = str(source or "").strip()
    if not text:
        return None
    if not looks_like_source_url(text):
        return text[:255] if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", text) else None
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    if host in {"github.com", "gitlab.com"} and len(parts) >= 2:
        repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
        if re.fullmatch(r"[A-Za-z0-9_.-]+", parts[0]) and re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
            return f"{parts[0]}/{repo}"[:255]
    return None


class SkillAuthorship(BaseModel):
    """Creator/install/editor attribution kept separate from storage ownership."""

    creation_origin: SkillCreationOrigin = SkillCreationOrigin.LEGACY_UNKNOWN
    creator: SkillActorAttribution = Field(default_factory=SkillActorAttribution)
    last_modified_by: SkillActorAttribution | None = None
    installed_by: SkillActorAttribution | None = None
    provenance: SkillProvenance | None = None
    verified: bool = False

    model_config = ConfigDict(use_enum_values=True, extra="forbid")

    @model_validator(mode="after")
    def validate_verified_authorship(self) -> "SkillAuthorship":
        if self.verified and self.creator.kind == SkillActorKind.UNKNOWN.value:
            raise ValueError("Verified Skill authorship requires a known creator kind")
        if self.verified and self.creator.kind == SkillActorKind.AI.value and not self.creator.id:
            raise ValueError("Verified AI Skill authorship requires a stable AI id")
        if self.creation_origin == SkillCreationOrigin.AI_AUTHORED.value and self.creator.kind != SkillActorKind.AI.value:
            raise ValueError("AI-authored Skills require an AI creator")
        if self.creation_origin == SkillCreationOrigin.SYSTEM_BUNDLED.value and self.creator.kind != SkillActorKind.SYSTEM.value:
            raise ValueError("System-bundled Skills require a system creator")
        if self.creation_origin == SkillCreationOrigin.EXTERNAL_IMPORTED.value and self.creator.kind != SkillActorKind.EXTERNAL.value:
            raise ValueError("Externally imported Skills require an external creator")
        return self

    @classmethod
    def unknown(cls) -> "SkillAuthorship":
        return cls()

    @classmethod
    def system_bundled(cls) -> "SkillAuthorship":
        return cls(
            creation_origin=SkillCreationOrigin.SYSTEM_BUNDLED,
            creator=SkillActorAttribution(
                kind=SkillActorKind.SYSTEM,
                display_name="KAIT",
            ),
            verified=True,
        )


class SkillExecutionMode(StrEnum):
    """Supported Skill execution modes."""

    INLINE = "inline"
    FORK = "fork"


class SkillShellPolicy(StrEnum):
    """Shell block policy for Skill bodies."""

    THROUGH_TOOL_POLICY = "through_tool_policy"
    DISABLED = "disabled"


class SkillUsageExample(BaseModel):
    """Optional human-facing sample request, never executable instructions."""

    title: str = Field(default="", max_length=120)
    prompt: str = Field(min_length=1, max_length=4000)

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SkillFrontmatter(BaseModel):
    """Validated SKILL.md frontmatter contract.

    Field names intentionally use Python identifiers. `from_raw_frontmatter()`
    accepts Claude-style YAML keys such as `allowed-tools` and `when_to_use`.
    """

    name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    category: str | None = None
    tags: list[str] = Field(default_factory=list)
    usage_examples: list[SkillUsageExample] = Field(default_factory=list, max_length=10)
    allowed_tools: list[str] = Field(default_factory=list)
    argument_hint: str | None = None
    arguments: list[str] = Field(default_factory=list)
    context: SkillExecutionMode = SkillExecutionMode.INLINE
    model: str | None = None
    effort: str | int | None = None
    version: str | None = None
    license: str | None = None
    compatibility: str | None = None
    standard_metadata: dict[str, str] = Field(default_factory=dict)
    user_invocable: bool = True
    disable_model_invocation: bool = False
    paths: list[str] = Field(default_factory=list)
    hooks: dict[str, object] | None = None
    agent: str | None = None
    shell: Literal["bash", "powershell"] | None = None

    model_config = ConfigDict(extra="allow", use_enum_values=True)

    @field_validator("name")
    @classmethod
    def validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if len(stripped) > 255:
            raise ValueError("Skill display name must be <= 255 characters")
        return stripped

    @field_validator("description", "when_to_use", "argument_hint", "model", "version", "agent", "license", "compatibility")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: object) -> str | None:
        return normalize_skill_category(value, default=None)

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> list[str]:
        return normalize_skill_tags(value)

    @field_validator("standard_metadata", mode="before")
    @classmethod
    def normalize_standard_metadata(cls, value: object) -> dict[str, str]:
        if not isinstance(value, Mapping):
            return {}
        return {str(key): str(item) for key, item in value.items()}

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def coerce_allowed_tools(cls, value: object) -> list[str]:
        return _coerce_string_list(value)

    @field_validator("arguments", mode="before")
    @classmethod
    def coerce_arguments(cls, value: object) -> list[str]:
        values = _coerce_string_list(value)
        result: list[str] = []
        for item in values:
            if not SKILL_ARGUMENT_NAME_PATTERN.match(item):
                raise ValueError(f"Invalid skill argument name: {item}")
            if item.isdigit():
                raise ValueError("Numeric-only skill argument names are reserved")
            result.append(item)
        return result

    @field_validator("paths", mode="before")
    @classmethod
    def coerce_paths(cls, value: object) -> list[str]:
        return _coerce_string_list(value)

    @field_validator("context", mode="before")
    @classmethod
    def normalize_context(cls, value: object) -> SkillExecutionMode:
        if value in (None, "", "inline"):
            return SkillExecutionMode.INLINE
        if value == "fork":
            return SkillExecutionMode.FORK
        raise ValueError("Skill context must be 'inline' or 'fork'")

    @field_validator("model", mode="before")
    @classmethod
    def normalize_model(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text == "inherit":
            return None
        return text

    @field_validator("shell", mode="before")
    @classmethod
    def normalize_shell(cls, value: object) -> str | None:
        if value is None:
            return None
        if isinstance(value, dict):
            value = value.get("interpreter") or value.get("shell") or value.get("type")
        text = str(value).strip().lower()
        if not text:
            return None
        aliases = {
            "sh": "bash",
            "zsh": "bash",
            "pwsh": "powershell",
            "powershell.exe": "powershell",
        }
        text = aliases.get(text, text)
        if text not in {"bash", "powershell"}:
            raise ValueError("Skill shell must be 'bash' or 'powershell'")
        return text

    @classmethod
    def from_raw_frontmatter(cls, raw: Mapping[str, object] | None) -> "SkillFrontmatter":
        raw = dict(raw or {})
        aliases = {
            "allowed-tools": "allowed_tools",
            "argument-hint": "argument_hint",
            "when-to-use": "when_to_use",
            "user-invocable": "user_invocable",
            "disable-model-invocation": "disable_model_invocation",
            "metadata": "standard_metadata",
        }
        for old, new in aliases.items():
            if old in raw and new not in raw:
                raw[new] = raw.pop(old)
        return cls.model_validate(raw)


def normalize_skill_name(name: str) -> str:
    """Normalize and validate the persisted canonical Skill name."""
    normalized = str(name).strip().lstrip("/")
    if not SKILL_NAME_PATTERN.match(normalized):
        raise ValueError(
            "Skill name must start with a letter and contain only letters, numbers, underscores, and hyphens"
        )
    return normalized


def normalize_allowed_skill_names(allowed_skill_names: Iterable[str] | None) -> set[str] | None:
    """Normalize an optional allow-list of Skill names, dropping names that fail the canonical pattern."""
    if allowed_skill_names is None:
        return None
    allowed: set[str] = set()
    for raw_name in allowed_skill_names:
        try:
            allowed.add(normalize_skill_name(str(raw_name)))
        except ValueError:
            continue
    return allowed


def normalize_portable_skill_name(name: str) -> str:
    """Validate the open Agent Skills file-package name contract.

    KAIT retains a wider runtime identifier contract for legacy DB and MCP
    sources, while file-backed portable packages use the interoperable standard.
    """
    normalized = str(name).strip()
    if len(normalized) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", normalized):
        raise ValueError(
            "Portable Agent Skill name must be 1-64 lowercase letters, numbers, or single hyphen-separated segments"
        )
    return normalized


def normalize_skill_category(value: object, *, default: str | None = DEFAULT_SKILL_CATEGORY) -> str | None:
    """Normalize the primary Skill taxonomy category.

    Category is discovery/catalog metadata, not invocation identity or permission
    authority. Use dot-separated stable namespaces such as ``office.presentation``.
    """
    if value is None:
        return default
    text = str(value).strip().strip("./")
    if not text:
        return default
    text = re.sub(r"[\\/\s]+", ".", text.lower())
    text = re.sub(r"\.+", ".", text).strip(".")
    if not SKILL_CATEGORY_PATTERN.match(text):
        raise ValueError(
            "Skill category must start with a letter and contain only letters, numbers, dots, underscores, and hyphens"
        )
    return text


def normalize_skill_tags(value: object) -> list[str]:
    """Normalize free-form Skill taxonomy tags for filtering/search."""
    result: list[str] = []
    seen: set[str] = set()
    for item in _coerce_string_list(value):
        tag = re.sub(r"\s+", "-", item.strip().lower())
        tag = tag.strip("#.,;:/\\")
        if not tag or tag in seen:
            continue
        seen.add(tag)
        result.append(tag)
    return result


class SkillManifest(BaseModel):
    """Resolved Skill manifest without body execution semantics."""

    name: str
    display_name: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    category: str | None = None
    tags: list[str] = Field(default_factory=list)
    usage_examples: list[SkillUsageExample] = Field(default_factory=list, max_length=10)
    allowed_tools: list[str] = Field(default_factory=list)
    argument_hint: str | None = None
    arguments: list[str] = Field(default_factory=list)
    context: SkillExecutionMode = SkillExecutionMode.INLINE
    model: str | None = None
    effort: str | int | None = None
    version: str | None = None
    license: str | None = None
    compatibility: str | None = None
    standard_metadata: dict[str, str] = Field(default_factory=dict)
    user_invocable: bool = True
    disable_model_invocation: bool = False
    paths: list[str] = Field(default_factory=list)
    hooks: dict[str, object] | None = None
    agent: str | None = None
    shell: Literal["bash", "powershell"] | None = None
    source_kind: SkillSourceKind
    source_ref: str | None = None
    priority: int
    body: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)
    authorship: SkillAuthorship = Field(default_factory=SkillAuthorship.unknown)

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_skill_name(value)

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: object) -> str | None:
        return normalize_skill_category(value, default=None)

    @field_validator("tags", mode="before")
    @classmethod
    def validate_tags(cls, value: object) -> list[str]:
        return normalize_skill_tags(value)

    @classmethod
    def from_frontmatter(
        cls,
        *,
        name: str,
        frontmatter: SkillFrontmatter,
        source_kind: SkillSourceKind,
        priority: int,
        source_ref: str | None = None,
        body: str | None = None,
        metadata: Mapping[str, object] | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        authorship: SkillAuthorship | Mapping[str, object] | None = None,
    ) -> "SkillManifest":
        return cls(
            name=normalize_skill_name(name),
            display_name=frontmatter.name,
            description=frontmatter.description,
            when_to_use=frontmatter.when_to_use,
            category=normalize_skill_category(category if category is not None else frontmatter.category, default=None),
            tags=normalize_skill_tags(tags if tags is not None else frontmatter.tags),
            usage_examples=list(frontmatter.usage_examples),
            allowed_tools=list(frontmatter.allowed_tools),
            argument_hint=frontmatter.argument_hint,
            arguments=list(frontmatter.arguments),
            context=frontmatter.context,
            model=frontmatter.model,
            effort=frontmatter.effort,
            version=frontmatter.version,
            license=frontmatter.license,
            compatibility=frontmatter.compatibility,
            standard_metadata=dict(frontmatter.standard_metadata),
            user_invocable=frontmatter.user_invocable,
            disable_model_invocation=frontmatter.disable_model_invocation,
            paths=list(frontmatter.paths),
            hooks=frontmatter.hooks,
            agent=frontmatter.agent,
            shell=frontmatter.shell,
            source_kind=source_kind,
            source_ref=source_ref,
            priority=priority,
            body=body,
            metadata=dict(metadata or {}),
            authorship=(
                authorship
                if isinstance(authorship, SkillAuthorship)
                else SkillAuthorship.model_validate(authorship or {})
            ),
        )


class SkillExecutionModesConfig(BaseModel):
    inline: bool = True
    # Fork requires a Layer 2 runner/sub-agent boundary. Keep disabled by
    # default until that runner is attached instead of advertising scaffold-only
    # semantics as executable capability.
    fork: bool = False


class SkillShellPolicyConfig(BaseModel):
    local_shell_blocks: SkillShellPolicy = SkillShellPolicy.THROUGH_TOOL_POLICY
    mcp_shell_blocks: SkillShellPolicy = SkillShellPolicy.DISABLED

    model_config = ConfigDict(use_enum_values=True)


class SkillToolPermissionOverlayConfig(BaseModel):
    skill_allowed_tools_are_hints: bool = True
    requires_processor_allowed_tools_or_policy: bool = True


class ProcessorSkillProfile(BaseModel):
    """Processor-owned Skill activation/binding profile."""

    enabled: bool = False
    allowed_skills: list[str] = Field(default_factory=list)
    # DEPRECATED — migrated to `ProcessorAgentProfile.allowed_fork_agents`
    # (`ProcessorUnit.config["agents"]`). Retained as an accepted *input* only, so
    # that a config written before the split still validates (this model forbids
    # extra keys) and still approves what it used to: `from_processor_config` on
    # the agent profile adopts this block when it is present.
    #
    # Do not read this field. The owner of "which agent types may fork here" is the
    # agent profile, shared by both doors into the fork runner. New writers must
    # target config["agents"]; see crud/user/crud_user_agents.py.
    allowed_fork_agents: list[str] = Field(default_factory=list)
    source_priority: list[SkillSourceKind] = Field(
        default_factory=lambda: [SkillSourceKind(value) for value in DEFAULT_SKILL_PRIORITY]
    )
    auto_invoke: bool = True
    path_activation: bool = True
    execution_modes: SkillExecutionModesConfig = Field(default_factory=SkillExecutionModesConfig)
    max_catalog_tokens_ratio: float = Field(default=DEFAULT_SKILL_CATALOG_TOKEN_RATIO, gt=0, le=0.10)
    shell_policy: SkillShellPolicyConfig = Field(default_factory=SkillShellPolicyConfig)
    tool_permission_overlay: SkillToolPermissionOverlayConfig = Field(
        default_factory=SkillToolPermissionOverlayConfig
    )
    max_skill_body_chars: int = Field(default=DEFAULT_MAX_SKILL_BODY_CHARS, ge=1, le=1_000_000)
    max_skill_argument_chars: int = Field(default=DEFAULT_MAX_SKILL_ARGUMENT_CHARS, ge=0, le=200_000)
    max_same_skill_invocations_per_turn: int = Field(
        default=DEFAULT_MAX_SAME_SKILL_INVOCATIONS_PER_TURN,
        ge=1,
        le=50,
    )
    allowed_models: list[str] = Field(default_factory=list)
    allowed_efforts: list[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_SKILL_EFFORTS))
    # Skill context directive-set version (see core/skills/directives). Unknown
    # values fall back to the default in the filter; this field only carries
    # the pin so a processor can hold an older scaffold.
    directive_version: str | None = Field(default=None, max_length=16)

    model_config = ConfigDict(use_enum_values=True, extra="forbid")

    @field_validator("allowed_skills", mode="before")
    @classmethod
    def coerce_allowed_skills(cls, value: object) -> list[str]:
        return [normalize_skill_name(item) for item in _coerce_string_list(value)]

    @field_validator("allowed_fork_agents", mode="before")
    @classmethod
    def coerce_allowed_fork_agents(cls, value: object) -> list[str]:
        # Entries are a bare agent type name (`reviewer`) or source-qualified
        # (`user:reviewer`). Qualification pins an approval to one source, which
        # matters because agent type identity comes from the definition's `name`
        # frontmatter field, so a higher-precedence source can claim a name the
        # owner had a different definition in mind for.
        #
        # SkillSourceKind/normalize_skill_name are reused rather than importing
        # core.agents.contracts, which would close an import cycle. Parity between
        # the two vocabularies is enforced by contract tests.
        normalized: list[str] = []
        for item in _coerce_string_list(value):
            text = str(item).strip()
            prefix = ""
            if ":" in text:
                raw_prefix, _, remainder = text.partition(":")
                # Raise on an unknown prefix rather than treating it as part of the
                # name: silently widening an owner allow-list is worse than failing.
                prefix = f"{SkillSourceKind(raw_prefix.strip().lower()).value}:"
                text = remainder.strip()
            normalized.append(f"{prefix}{normalize_skill_name(text)}")
        return normalized

    @field_validator("source_priority", mode="before")
    @classmethod
    def coerce_source_priority(cls, value: object) -> list[str]:
        values = _coerce_string_list(value) or list(DEFAULT_SKILL_PRIORITY)
        seen: set[str] = set()
        result: list[str] = []
        for item in values:
            source = SkillSourceKind(item).value
            if source not in seen:
                seen.add(source)
                result.append(source)
        for source in DEFAULT_SKILL_PRIORITY:
            if source not in seen:
                result.append(source)
        return result

    @field_validator("allowed_models", mode="before")
    @classmethod
    def coerce_allowed_models(cls, value: object) -> list[str]:
        return _coerce_string_list(value)

    @field_validator("allowed_efforts", mode="before")
    @classmethod
    def coerce_allowed_efforts(cls, value: object) -> list[str]:
        values = _coerce_string_list(value) or list(DEFAULT_ALLOWED_SKILL_EFFORTS)
        normalized: list[str] = []
        seen: set[str] = set()
        for item in values:
            effort = str(item).strip().lower()
            if effort not in SUPPORTED_SKILL_EFFORTS:
                raise ValueError(f"Unsupported skill effort override: {item}")
            if effort not in seen:
                seen.add(effort)
                normalized.append(effort)
        return normalized

    @model_validator(mode="after")
    def validate_execution_modes(self) -> "ProcessorSkillProfile":
        if not self.execution_modes.inline and not self.execution_modes.fork:
            raise ValueError("At least one Skill execution mode must be enabled")
        return self

    @classmethod
    def from_processor_config(cls, config: Mapping[str, object] | None) -> "ProcessorSkillProfile":
        data = dict((config or {}).get("skills") or {})
        return cls.model_validate(data)

    def to_processor_config_fragment(self) -> dict[str, object]:
        return {"skills": self.model_dump(mode="json")}


def _coerce_string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = re.split(r"[\s,]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [value]
    result: list[str] = []
    for item in raw_items:
        text = str(item).strip()
        if text:
            result.append(text)
    return result
