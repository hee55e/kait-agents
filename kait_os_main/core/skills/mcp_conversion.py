"""MCP Skill conversion scaffold.

MCP skills are remote/untrusted skill-like resources. Conversion produces a
runtime-neutral SkillManifest with source_kind=mcp and shell disabled by policy.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable

from kait_os_main.core.common.safe_yaml import safe_load_strict
from kait_os_main.core.skills.contracts import (
    SkillExecutionMode,
    SkillFrontmatter,
    SkillManifest,
    SkillSourceKind,
    normalize_skill_name,
)

_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n([\s\S]*?)^---[ \t]*\r?(?:\n|\Z)",
    re.MULTILINE,
)
_MCP_SHELL_INLINE_RE = re.compile(r"!`[^`]*`")
_MCP_SHELL_BLOCK_RE = re.compile(r"```!\s*[\s\S]*?```", re.MULTILINE)
_MCP_NAME_COMPONENT_RE = re.compile(r"[^A-Za-z0-9_-]+")
_DISABLED_MCP_SHELL_MARKER = "[MCP skill shell block disabled]"
_MAX_MCP_NAME_COMPONENT_LEN = 56
SKILL_FRONTMATTER_MAX_BYTES = 64 * 1024

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ParsedSkillMarkdown:
    frontmatter: dict[str, Any]
    body: str


def parse_skill_markdown(markdown: str) -> ParsedSkillMarkdown:
    """Parse YAML frontmatter from a SKILL.md-style markdown string.

    Frontmatter is loaded with ``core.common.safe_yaml.safe_load_strict``: anchors,
    aliases, merge keys, duplicate keys and frontmatter over
    ``SKILL_FRONTMATTER_MAX_BYTES`` raise ``SafeYamlError`` (a ``ValueError`` and
    ``yaml.YAMLError``).
    """
    match = _FRONTMATTER_RE.match(markdown or "")
    if not match:
        return ParsedSkillMarkdown(frontmatter={}, body=markdown or "")
    raw_frontmatter = match.group(1) or ""
    body = markdown[match.end() :]
    parsed = (
        safe_load_strict(raw_frontmatter, max_bytes=SKILL_FRONTMATTER_MAX_BYTES)
        if raw_frontmatter.strip()
        else {}
    )
    if not isinstance(parsed, dict):
        parsed = {}
    return ParsedSkillMarkdown(frontmatter=parsed, body=body)


def build_mcp_skill_name(*, server_name: str, skill_name: str) -> str:
    """Build source-qualified MCP skill name.

    Uses underscore because KAIT canonical skill names intentionally stay
    slash-command-safe and do not allow colon.
    """
    server = _normalize_mcp_name_component(server_name, fallback="mcp")
    skill = _normalize_mcp_name_component(skill_name, fallback="skill")
    return f"{server}_{skill}"


def _normalize_mcp_name_component(value: Any, *, fallback: str) -> str:
    text = _MCP_NAME_COMPONENT_RE.sub("_", str(value or "").strip())
    text = re.sub(r"_+", "_", text).strip("_-")
    if not text:
        text = fallback
    if not text[0].isalpha():
        text = f"{fallback}_{text}"
    text = text[:_MAX_MCP_NAME_COMPONENT_LEN].rstrip("_-")
    return normalize_skill_name(text or fallback)


def load_mcp_skill_manifests_from_metadata(
    metadata: dict[str, Any] | None,
    *,
    include_body: bool = True,
) -> list[SkillManifest]:
    """Load MCP skill manifests from request metadata.

    Expected metadata shape is intentionally simple and transport-neutral:
    ``mcp_skills=[{server_name, skill_name, markdown, source_ref?}, ...]``.
    Real MCP managers can materialize that shape during connection discovery.
    """
    if not isinstance(metadata, dict):
        return []
    raw_skills = metadata.get("mcp_skills") or metadata.get("skills_from_mcp")
    if not isinstance(raw_skills, Iterable) or isinstance(raw_skills, (str, bytes, dict)):
        return []

    manifests: list[SkillManifest] = []
    for index, raw_skill in enumerate(raw_skills):
        if not isinstance(raw_skill, dict):
            continue
        server_name = str(raw_skill.get("server_name") or raw_skill.get("server") or "mcp").strip() or "mcp"
        skill_name = str(raw_skill.get("skill_name") or raw_skill.get("name") or f"skill_{index}").strip()
        markdown = str(raw_skill.get("markdown") or raw_skill.get("skill_markdown") or raw_skill.get("content") or "")
        if not skill_name or not markdown:
            continue
        try:
            priority = int(raw_skill.get("priority") or 0)
        except (TypeError, ValueError):
            priority = 0
        try:
            manifest = convert_mcp_skill_to_manifest(
                server_name=server_name,
                skill_name=skill_name,
                markdown=markdown,
                source_ref=raw_skill.get("source_ref"),
                priority=priority,
            )
        except Exception as exc:
            logger.warning("Skipping invalid MCP Skill metadata item %s: %s", index, exc, exc_info=True)
            continue
        if not include_body:
            manifest.body = None
        manifests.append(manifest)
    return manifests


def _sanitize_mcp_skill_body(body: str) -> str:
    """Remove remote shell-injection syntax before model-visible injection.

    Claude Code blocks MCP shell execution at expansion time. KAIT additionally
    strips the shell markers from remote Skill bodies so an untrusted MCP server
    cannot smuggle executable-looking shell snippets into the next LLM step.
    """
    sanitized = _MCP_SHELL_BLOCK_RE.sub(_DISABLED_MCP_SHELL_MARKER, body or "")
    sanitized = _MCP_SHELL_INLINE_RE.sub(_DISABLED_MCP_SHELL_MARKER, sanitized)
    return sanitized


def convert_mcp_skill_to_manifest(
    *,
    server_name: str,
    skill_name: str,
    markdown: str,
    source_ref: str | None = None,
    priority: int = 0,
) -> SkillManifest:
    """Convert an MCP-provided Skill markdown resource into SkillManifest.

    Security invariant: shell blocks are never executed for MCP skills. The
    manifest therefore exposes `shell=None` regardless of frontmatter shell.
    """
    parsed = parse_skill_markdown(markdown)
    frontmatter = SkillFrontmatter.from_raw_frontmatter(parsed.frontmatter)
    canonical_name = build_mcp_skill_name(server_name=server_name, skill_name=skill_name)
    manifest = SkillManifest.from_frontmatter(
        name=canonical_name,
        frontmatter=frontmatter,
        source_kind=SkillSourceKind.MCP,
        source_ref=source_ref or f"mcp:{server_name}:{skill_name}",
        priority=priority,
        body=_sanitize_mcp_skill_body(parsed.body),
        metadata={
            "mcp_server": server_name,
            "mcp_skill_name": skill_name,
            "remote_shell_blocks_disabled": True,
            "category": frontmatter.category,
            "tags": list(frontmatter.tags or []),
        },
        category=frontmatter.category,
        tags=list(frontmatter.tags or []),
    )
    manifest.shell = None
    if manifest.context == SkillExecutionMode.FORK.value:
        # Keep declared fork mode; execution policy decides whether to permit.
        pass
    return manifest
