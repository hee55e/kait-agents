"""Shared filesystem broad-discovery exclude policy.

This module owns the default *broad scan* exclusions for discovery/search/index
surfaces. It intentionally does not block explicit file reads or explicit path
inspection: callers that need to inspect dependency/generated internals can opt
in with include_all=True (where exposed) or by passing an explicit custom
exclude list to the lower-level primitive.
"""

from __future__ import annotations

from collections.abc import Iterable

# Directory names that are overwhelmingly dependency, VCS, cache, or generated
# artifacts in mainstream Python/Node/frontend/mobile repositories. Keep source
# directories such as "app" out of this name-only list; path-specific generated
# wrappers belong in DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS below.
DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS: tuple[str, ...] = (
    # VCS / metadata
    ".git",
    ".svn",
    ".hg",
    ".bzr",
    ".jj",
    ".sl",
    # Python environments/caches
    ".venv",
    ".venv_wsl",
    ".venv_win",
    "venv",
    "env",
    "__pycache__",
    "__pypackages__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".eggs",
    "site-packages",
    # Node/package-manager dependencies/caches
    "node_modules",
    "bower_components",
    ".pnpm-store",
    ".npm",
    ".yarn",
    # Build/generated outputs
    "dist",
    "build",
    "out",
    "target",
    "coverage",
    ".nyc_output",
    ".cache",
    ".turbo",

    ".kait-runtime",
    ".lighthouseci",
    ".next",
    ".nuxt",
    ".output",
    ".vite",
    ".gradle",
    ".android",
    # Vendored/bulk runtime data
    "vendor",
    "chroma_data",
    "logs",
    "tmp",
    "temp",
)

DEFAULT_BROAD_DISCOVERY_EXCLUDED_FILE_PATTERNS: tuple[str, ...] = (
    "*.pyc",
    "*.pyo",
    "*.so",
    "*.dll",
    "*.exe",
    "*.min.js",
    "*.min.css",
    "*.tmp",
    "*.temp",
    "*.apk",

    "*.log",
    "*.tsbuildinfo",
    "eslint_report*.txt",
    "full-test-output.txt",
    "lint_*.txt",
    "*.aab",
    "*.idsig",
    "hs_err_pid*.log",
)

# pytest and local benchmark fixtures sometimes leave hidden temporary
# directories in the repository root. Broad discovery/search should skip them by
# default because rg can hit permission-denied handles while tests are active;
# explicit inspection remains available through include_all=True.
DEFAULT_BROAD_DISCOVERY_TRANSIENT_DIR_GLOBS: tuple[str, ...] = (
    ".pytest_*/**",
    "**/.pytest_*/**",
    "pytest_temp_*/**",
    "**/pytest_temp_*/**",
)

# Repository-specific visual/reference material that is useful only with explicit
# workstream, historical, QA, or ideation intent. These paths remain available
# through explicit reads and include_all=True; they are excluded only from broad
# default discovery so drafts cannot become accidental design authority.
DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINED_DIR_PATHS: tuple[str, ...] = (
    "generated",
    "artifacts",
    "output",
    ".tmp",
)


DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINE_GLOBS: tuple[str, ...] = tuple(
    f"{path}/**" for path in DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINED_DIR_PATHS
)

DEFAULT_BROAD_DISCOVERY_QUARANTINED_DIR_PATHS: tuple[str, ...] = (
    "assets/browser-captures",
    # Superseded/scoped Studio design and review material
    "kait-site-test",
    "kait_studio/audit-material-time",
    "kait_studio/audit_inputs",
    "kait_studio/review_cycle01",
    "kait_studio/world_review",
    "kait_studio/_forensics",
    "kait_studio/audit_native_board",
    "kait_studio/concepts",
    "kait_studio/design",
    "kait_studio/design-showcase",
    "kait_studio/neon-breaker",
    "kait_studio/prototypes",
    "kait_studio/silica-odyssey",
    "kait_studio/kait_studio/assets/kait-client-vnext/prototype",
    "kait_studio/caliber_full_tool_qa_20260715",
    "kait_studio/workspace",
    # Local QA deliverables outside Workbench's canonical taxonomy
    "workbench/browser_full_action_qa_20260721",
    "workbench/browser_qa_20260722",
    "workbench/kait-public-repo-draft",
    "workbench/venvs",
)

DEFAULT_BROAD_DISCOVERY_QUARANTINED_FILE_PATHS: tuple[str, ...] = (
    "kait_studio/browser-start-redesign.png",
    "kait_studio/designer_cat.svg",
    "kait_studio/profile/kimi3_avatar.png",
    "kait_studio/profiles/grok-logo-icon.png",
    "kait_studio/directory_structure.md",
)

DEFAULT_BROAD_DISCOVERY_QUARANTINE_GLOBS: tuple[str, ...] = (
    *DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINE_GLOBS,
    *(
        pattern
        for path in DEFAULT_BROAD_DISCOVERY_QUARANTINED_DIR_PATHS
        for pattern in (f"{path}/**", f"**/{path}/**")
    ),
    *(
        pattern
        for path in DEFAULT_BROAD_DISCOVERY_QUARANTINED_FILE_PATHS
        for pattern in (path, f"**/{path}")
    ),
)


# Path-shaped generated artifacts. These are deliberately narrower than the
# directory-name defaults so legitimate source directories like `app/` are not
# globally hidden. `twa/app` is Bubblewrap/TWA generated Android output in this
# repo family and is normally gitignored as a generated build surface.
DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS: tuple[str, ...] = (
    *(f"{name}/**" for name in DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS),
    *(f"**/{name}/**" for name in DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS),
    *DEFAULT_BROAD_DISCOVERY_TRANSIENT_DIR_GLOBS,
    "twa/app/**",

    *DEFAULT_BROAD_DISCOVERY_QUARANTINE_GLOBS,
    "**/twa/app/**",
    "**/app/build/**",
)

DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS: tuple[str, ...] = (
    *DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS,
    *DEFAULT_BROAD_DISCOVERY_EXCLUDED_FILE_PATTERNS,
    ".pytest_*",
    "pytest_temp_*",
    *DEFAULT_BROAD_DISCOVERY_TRANSIENT_DIR_GLOBS,
    "twa/app",

    *DEFAULT_BROAD_DISCOVERY_QUARANTINE_GLOBS,
    "twa/app/**",
    "**/twa/app",
    "**/twa/app/**",
    "**/app/build/**",
)


def merge_exclude_patterns(
    custom_patterns: Iterable[object] | object | None = None,
    *,
    include_all: bool = False,
    include_default: bool = True,
) -> list[str]:
    """Return de-duplicated broad-scan exclude patterns.

    `include_all=True` disables only these broad generated/dependency defaults;
    the caller may still apply a separate hidden-file policy.
    """
    if isinstance(custom_patterns, str):
        custom_iterable: Iterable[object] = [custom_patterns]
    elif isinstance(custom_patterns, Iterable):
        custom_iterable = custom_patterns
    else:
        custom_iterable = []

    merged: list[str] = []
    if include_default and not include_all:
        merged.extend(DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS)
    for item in custom_iterable:
        text = str(item or "").strip().replace("\\", "/")
        if text:
            merged.append(text)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in merged:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


__all__ = [
    "DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS",
    "DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS",
    "DEFAULT_BROAD_DISCOVERY_EXCLUDED_FILE_PATTERNS",
    "DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS",
    "DEFAULT_BROAD_DISCOVERY_TRANSIENT_DIR_GLOBS",
    "DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINED_DIR_PATHS",

    "DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINE_GLOBS",
    "DEFAULT_BROAD_DISCOVERY_QUARANTINED_DIR_PATHS",
    "DEFAULT_BROAD_DISCOVERY_QUARANTINED_FILE_PATHS",
    "DEFAULT_BROAD_DISCOVERY_QUARANTINE_GLOBS",
    "merge_exclude_patterns",
]
