"""KAIT Skills contract facade."""

from kait_os_main.core.skills.contracts import (
    DEFAULT_SKILL_CATALOG_TOKEN_RATIO,
    DEFAULT_SKILL_CATEGORY,
    DEFAULT_SKILL_PRIORITY,
    ProcessorSkillProfile,
    SkillExecutionMode,
    SkillExecutionModesConfig,
    SkillFrontmatter,
    SkillManifest,
    SkillShellPolicy,
    SkillShellPolicyConfig,
    SkillSourceKind,
    SkillToolPermissionOverlayConfig,
    normalize_portable_skill_name,
    normalize_skill_category,
    normalize_skill_name,
    normalize_skill_tags,
)
from kait_os_main.core.skills.execution import (
    SkillExecutionResult,
    SkillExecutionService,
    SkillInvocationRequest,
    expand_skill_body,
    parse_skill_arguments,
    substitute_skill_arguments,
)
from kait_os_main.core.skills.file_sources import (
    discover_managed_skill_roots,
    load_managed_skill_manifests,
    load_user_file_skill_manifests,
)
from kait_os_main.core.skills.management import (
    SkillInstallIntent,
    SkillManagementError,
    approve_skill_install,
    inspect_skill_source,
    install_approved_skills,
    parse_skill_install_intent,
)
from kait_os_main.core.skills.mcp_conversion import (
    ParsedSkillMarkdown,
    build_mcp_skill_name,
    convert_mcp_skill_to_manifest,
    parse_skill_markdown,
)
from kait_os_main.core.skills.resolver import (
    SkillResolutionConflict,
    SkillResolutionResult,
    apply_processor_skill_profile,
    resolve_processor_visible_skills,
    resolve_skill_manifests,
    source_priority_index,
)

__all__ = [
    "DEFAULT_SKILL_CATALOG_TOKEN_RATIO",
    "DEFAULT_SKILL_CATEGORY",
    "DEFAULT_SKILL_PRIORITY",
    "ParsedSkillMarkdown",
    "ProcessorSkillProfile",
    "SkillBodyLoadError",
    "SkillExecutionMode",
    "SkillExecutionModesConfig",
    "SkillFrontmatter",
    "SkillManifest",
    "SkillExecutionResult",
    "SkillExecutionService",
    "SkillInvocationRequest",

    "SkillInstallIntent",
    "SkillManagementError",
    "SkillResolutionConflict",
    "SkillResolutionResult",
    "SkillShellPolicy",
    "SkillShellPolicyConfig",
    "SkillSourceKind",
    "SkillToolPermissionOverlayConfig",
    "apply_processor_skill_profile",

    "approve_skill_install",
    "build_mcp_skill_name",
    "convert_mcp_skill_to_manifest",
    "discover_managed_skill_roots",
    "ensure_skill_body_loaded",
    "expand_skill_body",

    "inspect_skill_source",
    "install_approved_skills",
    "load_managed_skill_manifests",
    "load_user_file_skill_manifests",
    "normalize_skill_category",
    "normalize_skill_name",
    "normalize_portable_skill_name",
    "normalize_skill_tags",
    "parse_skill_arguments",

    "parse_skill_install_intent",
    "parse_skill_markdown",
    "resolve_processor_visible_skills",
    "resolve_skill_manifests",
    "source_priority_index",
    "substitute_skill_arguments",
]


def __getattr__(name: str):
    if name in {"SkillBodyLoadError", "ensure_skill_body_loaded"}:
        from kait_os_main.core.skills.body_loader import SkillBodyLoadError, ensure_skill_body_loaded

        exports = {
            "SkillBodyLoadError": SkillBodyLoadError,
            "ensure_skill_body_loaded": ensure_skill_body_loaded,
        }
        return exports[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
