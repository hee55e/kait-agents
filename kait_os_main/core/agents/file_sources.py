"""Agent type definition discovery and loading.

Layout differs from Skills on purpose. A Skill is a *package*
(``<skills-root>/<skill-name>/SKILL.md``) whose directory name carries identity.
An agent type is a *flat markdown file* scanned recursively, and its identity
comes only from the ``name`` frontmatter field — the filename and subdirectory
path do not matter. That mirrors Claude Code, whose docs state that the
subdirectory path does not affect how a subagent is identified or invoked.

Discovery is not exposure and not execution. Three separate gates apply, and all
three owner-facing ones live on ``ProcessorAgentProfile``
(``ProcessorUnit.config["agents"]``, see contracts.py):

    discovery (this module)  ->  exposure (context filter)  ->  execution (fork)
                                 agents.enabled               agents.allowed_fork_agents
                                                                (source-qualified)

Because of that separation this module is deliberately permissive about *where*
it looks (including Claude-compatible roots) and strict about *what* it admits
(no symlinks, no escaping the root, bounded size/depth/count).

Section map:
    1. Roots        - where definitions may live, and their within-source priority
    2. Discovery    - bounded, safety-checked file enumeration
    3. Loading      - one file -> one AgentTypeDefinition
    4. Aggregation  - per-source-kind collection and the public entry point
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.core.agents.contracts import (
    AgentTypeDefinition,
    AgentTypeFrontmatter,
    AgentTypeSourceKind,
    normalize_agent_type_name,
)
from kait_os_main.utils.logger import get_logger

logger = get_logger("core.agents.file_sources")

# ---------------------------------------------------------------------------
# Bounds. Discovery must terminate on a hostile or merely huge tree, so every
# axis that an attacker or an accident can grow is capped.
# ---------------------------------------------------------------------------
DEFAULT_AGENT_FILE_MAX_BYTES = 256 * 1024
DEFAULT_AGENT_MAX_DEPTH = 4
DEFAULT_AGENT_MAX_FILES_PER_ROOT = 200

# The directory name is `agents` under each convention root, matching Claude
# Code's `.claude/agents/`.
AGENT_DIR_NAME = "agents"


# ===========================================================================
# 1. Roots
# ===========================================================================
#
# `priority` is a within-source-kind tiebreak (lower wins), NOT the source rank.
# Source rank is owned by DEFAULT_AGENT_TYPE_PRIORITY in contracts.py. The two
# are separate so that, for example, two user-level roots can be ordered against
# each other without disturbing user-vs-project ranking.
#
# Values mirror the Skill loader's 25/50/100 so both registries read the same.


@dataclass(frozen=True)
class AgentRoot:
    """One directory that may contain agent type definitions."""

    path: Path
    source_kind: AgentTypeSourceKind
    priority: int


def get_system_agents_root() -> Path:
    """Bundled definitions shipped with KAIT."""
    return Path(__file__).resolve().parents[2] / "agents"


def discover_managed_agent_roots() -> list[AgentRoot]:
    """Organization-deployed roots, supplied by environment.

    Mirrors the Skill loader's managed-root environment contract so operators
    configure both registries the same way.
    """
    roots: list[AgentRoot] = []
    seen: set[str] = set()
    for env_key in ("KAIT_MANAGED_AGENT_ROOTS", "KAIT_MANAGED_AGENT_DIRS"):
        raw = os.environ.get(env_key)
        if not raw:
            continue
        for part in raw.split(os.pathsep):
            candidate = part.strip()
            if not candidate:
                continue
            resolved = _safe_resolve(Path(candidate).expanduser())
            if str(resolved) in seen:
                continue
            seen.add(str(resolved))
            roots.append(
                AgentRoot(path=resolved, source_kind=AgentTypeSourceKind.MANAGED, priority=10)
            )
    return roots


def discover_user_agent_roots(user_home: Path | str | None = None) -> list[AgentRoot]:
    """Personal definitions, available across every workspace.

    Ordered KAIT-native first, then the cross-client convention, then the Claude
    compatibility root last. Reading `~/.claude/agents` lets an existing Claude
    Code definition work here unchanged; it ranks lowest so a KAIT-native file of
    the same name always wins.
    """
    home = Path(user_home).expanduser() if user_home else Path.home()
    return [
        AgentRoot(home / ".kait" / AGENT_DIR_NAME, AgentTypeSourceKind.USER, 25),
        AgentRoot(home / ".agents" / AGENT_DIR_NAME, AgentTypeSourceKind.USER, 50),
        AgentRoot(home / ".claude" / AGENT_DIR_NAME, AgentTypeSourceKind.USER, 100),
    ]


def discover_workspace_agent_roots(metadata: dict[str, Any] | None) -> list[AgentRoot]:
    """Definitions carried by the active workspace.

    These rank BELOW user roots (see DEFAULT_AGENT_TYPE_PRIORITY), which inverts
    Claude Code on purpose: a workspace can be a cloned repository the owner did
    not author, so it must not outrank the owner's own definitions.
    """
    roots: list[AgentRoot] = []
    seen: set[str] = set()
    for workspace_root in _workspace_roots_from_metadata(metadata):
        for relative, priority in ((".kait", 25), (".agents", 50), (".claude", 100)):
            path = _safe_resolve(workspace_root / relative / AGENT_DIR_NAME)
            if str(path) in seen:
                continue
            seen.add(str(path))
            roots.append(AgentRoot(path, AgentTypeSourceKind.PROJECT, priority))
    return roots


def _workspace_roots_from_metadata(metadata: dict[str, Any] | None) -> list[Path]:
    """Extract workspace roots from request metadata.

    Key spellings intentionally match the Skill loader so one client payload
    feeds both registries. Kept local rather than imported: importing
    ``core.skills.file_sources`` would close an import cycle
    (``core.skills.__init__`` -> ``execution`` -> ``core.agents.resolver``).
    """
    if not isinstance(metadata, dict):
        return []
    candidates: list[Any] = [
        metadata.get(key)
        for key in (
            "workspace_root",
            "workspace_path",
            "project_root",
            "root_path",
            "cwd",
            "working_directory",
        )
    ]
    workspace = metadata.get("workspace")
    if isinstance(workspace, dict):
        candidates.extend(
            workspace.get(key) for key in ("root", "root_path", "path", "cwd", "working_directory")
        )

    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        resolved = _safe_resolve(Path(candidate.strip()).expanduser())
        if str(resolved) not in seen:
            seen.add(str(resolved))
            roots.append(resolved)
    return roots


# ===========================================================================
# 2. Discovery
# ===========================================================================


@dataclass(frozen=True)
class AgentFileCandidate:
    """A ``*.md`` file admitted by bounded discovery."""

    path: Path
    root: Path
    size: int


def discover_agent_files(
    root: Path | str,
    *,
    max_depth: int = DEFAULT_AGENT_MAX_DEPTH,
    max_files: int = DEFAULT_AGENT_MAX_FILES_PER_ROOT,
    max_bytes: int = DEFAULT_AGENT_FILE_MAX_BYTES,
) -> list[AgentFileCandidate]:
    """Enumerate candidate definition files under one root.

    Recursive because Claude Code allows organizing definitions into subfolders
    such as ``agents/review/``. Every rejection below is silent: a malformed or
    suspicious file must not be able to abort discovery of its siblings, or one
    bad file in a workspace would disable the whole registry.
    """
    root_path = _safe_resolve(Path(root))
    if not root_path.is_dir():
        return []

    found: list[AgentFileCandidate] = []
    for current, dir_names, file_names in os.walk(root_path):
        current_path = Path(current)
        depth = len(current_path.relative_to(root_path).parts)
        if depth >= max_depth:
            # Stop descending, but still take files at this level.
            dir_names[:] = []
        # Never follow a link out of the root.
        dir_names[:] = [name for name in dir_names if not _is_link(current_path / name)]

        for file_name in sorted(file_names):
            if not file_name.lower().endswith(".md"):
                continue
            candidate = current_path / file_name
            admitted = _admit_file(candidate, root=root_path, max_bytes=max_bytes)
            if admitted is not None:
                found.append(admitted)
            if len(found) >= max_files:
                return found
    return found


def _admit_file(path: Path, *, root: Path, max_bytes: int) -> AgentFileCandidate | None:
    """Return a candidate, or None if the file fails any safety bound."""
    try:
        if _is_link(path):
            return None
        resolved = path.resolve()
        if not _is_inside(resolved, root):
            return None
        stat = resolved.stat()
        if not resolved.is_file() or stat.st_size > max_bytes:
            return None
    except OSError:
        return None
    return AgentFileCandidate(path=resolved, root=root, size=stat.st_size)


def _is_link(path: Path) -> bool:
    """True for symlinks and Windows reparse points.

    A link is refused rather than resolved: following one is how a definition
    outside the root gets admitted under a trusted source kind.
    """
    try:
        if path.is_symlink():
            return True
        return bool(getattr(path.lstat(), "st_reparse_tag", 0))
    except OSError:
        return True


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


# ===========================================================================
# 3. Loading
# ===========================================================================


def load_agent_file(
    path: Path | str,
    *,
    source_kind: AgentTypeSourceKind,
    priority: int = 0,
    include_body: bool = False,
    root: Path | str | None = None,
) -> AgentTypeDefinition:
    """Parse one definition file.

    ``include_body`` is False by default: the catalog needs only name and
    description, and the system prompt is materialized at fork time. Loading
    every body up front would put every worker prompt in memory for a listing.

    Raises ValueError when the file cannot produce a valid definition, so callers
    that scan a directory can skip it and keep going.
    """
    file_path = _safe_resolve(Path(path))
    raw = file_path.read_text(encoding="utf-8")

    # Lazy import: at module scope this would close the cycle described above.
    # By call time both packages are fully initialized.
    from kait_os_main.core.skills.mcp_conversion import parse_skill_markdown

    parsed = parse_skill_markdown(raw)
    frontmatter = AgentTypeFrontmatter.from_raw(dict(parsed.frontmatter or {}))

    # Identity comes from frontmatter `name`. The filename is only the fallback
    # for a definition that omits it, and is recorded as `source_name` either way
    # so a file claiming a different name stays traceable.
    fallback_name = file_path.stem
    declared = str(frontmatter.name or "").strip() or fallback_name
    name = normalize_agent_type_name(declared)

    if not frontmatter.description:
        raise ValueError(f"Agent type '{name}' is missing a required description: {file_path}")

    body = parsed.body if include_body else None
    definition = AgentTypeDefinition.from_frontmatter(
        name=fallback_name,
        frontmatter=frontmatter,
        source_kind=source_kind,
        source_ref=str(file_path),
        priority=priority,
        body=body,
    )
    # from_frontmatter already prefers frontmatter.name; assert the normalized
    # form so the registry key and this definition can never disagree.
    return definition.model_copy(update={"name": name})


def load_agent_directory(
    root: Path | str,
    *,
    source_kind: AgentTypeSourceKind,
    priority: int = 0,
    include_body: bool = False,
) -> list[AgentTypeDefinition]:
    """Load every valid definition under one root, skipping invalid files."""
    definitions: list[AgentTypeDefinition] = []
    for candidate in discover_agent_files(root):
        try:
            definitions.append(
                load_agent_file(
                    candidate.path,
                    source_kind=source_kind,
                    priority=priority,
                    include_body=include_body,
                    root=candidate.root,
                )
            )
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            # One malformed definition must not hide the rest. Conflicts and
            # rejections that matter are reported by the resolver, not here;
            # the skip itself is logged so an excluded file is not silent.
            logger.warning("Skipping invalid agent definition %s: %s", candidate.path, exc)
            continue
    return definitions


# ===========================================================================
# 4. Aggregation
# ===========================================================================


def load_agent_definitions(
    *,
    metadata: dict[str, Any] | None = None,
    user_home: Path | str | None = None,
    include_body: bool = False,
    include_system: bool = True,
    extra_roots: Iterable[AgentRoot] | None = None,
) -> list[AgentTypeDefinition]:
    """Collect definitions from every configured root.

    Returns an unresolved list on purpose. Ranking, conflict detection, and the
    untrusted-source refusal all belong to ``resolve_agent_types`` so there is
    one place that decides which definition wins.
    """
    roots: list[AgentRoot] = []
    roots.extend(discover_managed_agent_roots())
    roots.extend(discover_user_agent_roots(user_home))
    roots.extend(discover_workspace_agent_roots(metadata))
    if include_system:
        roots.append(AgentRoot(get_system_agents_root(), AgentTypeSourceKind.SYSTEM, 200))
    if extra_roots:
        roots.extend(extra_roots)

    definitions: list[AgentTypeDefinition] = []
    for root in roots:
        definitions.extend(
            load_agent_directory(
                root.path,
                source_kind=root.source_kind,
                priority=root.priority,
                include_body=include_body,
            )
        )
    return definitions


def load_agent_body(definition: AgentTypeDefinition) -> str:
    """Materialize a definition's system prompt from its original source.

    Kept separate from discovery so the body is read once, at fork time, from the
    source owner recorded on the definition — never carried through the catalog
    or a handoff payload.
    """
    if definition.body is not None:
        return definition.body
    if not definition.source_ref:
        raise ValueError(f"Agent type '{definition.name}' has no source_ref to load a body from")

    from kait_os_main.core.skills.mcp_conversion import parse_skill_markdown

    return parse_skill_markdown(Path(definition.source_ref).read_text(encoding="utf-8")).body
