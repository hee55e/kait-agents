"""KAIT-native external Skill intake: parse, inspect, approve, and quarantine.

Design invariants
-----------------
1. Nothing here executes external content. Pasted CLI text (``npx skills add``)
   is parsed as structured intent and never run.
2. ``inspect`` performs no filesystem write. The archive is read in memory and
   held to the archive safety policy; strict validation is re-implemented in
   memory instead of staging a temporary package tree.
3. External ``description``, ``license``, body text, archive member paths, and
   declared names are attacker-controlled. They never leave this module in a
   result payload or in an error message. Only fixed reason codes and counts
   are returned, so a handler cannot forward raw external text to a model.
4. ``approve`` is the explicit human gate. No durable write happens before it.
5. ``install`` no longer materializes a discoverable Skill. It deposits inert,
   non-executable data into a per-owner quarantine namespace that is outside
   every Skill discovery root, with each portable marker renamed so that no
   ``SKILL.md`` under quarantine can ever be auto-recognized as a package.
6. No function here writes to a Skill discovery root, creates a database row,
   binds a processor, or promotes quarantined content. Promotion is an explicit
   owner action performed outside this module.
7. A deposit is content-addressed and immutable. An existing deposit is never
   replaced; a conflicting payload at the same address fails closed.
8. The inert classification is a mechanical file/format gate, not a safety
   verdict. Every result carries ``safety_verdict="not_assessed"``.

Owner-side contract: ``list_quarantined_deposits`` and
``read_quarantined_skill_text`` exist for a trusted owner review surface. They
return bounded inert text plus digests so the owner can select content and
create a user-owned text Skill through the ordinary DB path. They must not be
exposed to a model-facing tool result.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import tempfile
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx

from kait_os_main.core.common.archive_policy import (
    ArchivePolicyError,
    archive_limits,
    iter_zip_members,
    list_zip_file_paths,
    open_zip_archive,
    read_member_streaming,
)
from kait_os_main.core.skills.contracts import SkillFrontmatter, normalize_portable_skill_name
from kait_os_main.core.skills.file_sources import get_system_skills_root
from kait_os_main.core.skills.inert import (
    ACTIVE_SUFFIXES,
    INERT_TEXT_SUFFIXES,
    classify_member,
    text_hazards,
)
from kait_os_main.core.skills.mcp_conversion import parse_skill_markdown

_SKILL_ARCHIVE_KIND = "skill_archive"
_SKILL_ARCHIVE_LIMITS = archive_limits(_SKILL_ARCHIVE_KIND)
# Archive-policy rejection -> the installer's public error codes.
_ARCHIVE_POLICY_TO_SKILL_ERROR = {
    "archive_invalid": "skill_archive_invalid",
    "archive_member_corrupt": "skill_archive_invalid",
    "archive_too_large": "skill_archive_too_large",
    "archive_bomb_suspected": "skill_archive_too_large",
}
_APPROVAL_TTL_SECONDS = 30 * 60
_REPO_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)")
_REPO_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_GITHUB_RE = re.compile(r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/#?]+)(?:/.*)?$", re.I)
_GITHUB_TREE_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/#?]+)/tree/(?P<ref>[^/#?]+)(?:/(?P<subpath>[^#?]+))?/?$",
    re.I,
)
_GITLAB_RE = re.compile(r"^https://gitlab\.com/(?P<owner>[^/]+)/(?P<repo>[^/#?]+)(?:/.*)?$", re.I)
_RESERVED_LOCAL_PACKAGE_NAMES = frozenset({"kait_skill_meta.json"})
# A SKILL.md under one of these folders is a package resource, not a catalog entry.
_EXCLUDED_CATALOG_PARTS = frozenset({"assets", "references", "scripts", "evals", ".git", "node_modules"})

# --- quarantine layout -------------------------------------------------------
# Fixed, non-discoverable location. ``~/.kait/skills`` is a discovery root;
# ``~/.kait/quarantine`` is a sibling that no loader walks.
_QUARANTINE_DIR_NAME = "quarantine"
_QUARANTINE_NAMESPACE = "external-skills"
_QUARANTINE_PAYLOAD_DIR = "payload"
_QUARANTINE_MANIFEST_NAME = "QUARANTINE_MANIFEST.json"
_QUARANTINE_MANIFEST_SCHEMA = "kait.skill_quarantine_manifest.v1"
_QUARANTINED_MARKER_SUFFIX = ".quarantined"

# Deposit bounds. These bound what may be retained as inert data at all.
_MAX_QUARANTINE_FILE_BYTES = 1 * 1024 * 1024
_MAX_QUARANTINE_TOTAL_BYTES = 16 * 1024 * 1024
_MAX_QUARANTINE_FILES = 400
_MAX_OWNER_DEPOSITS = 16  # at most 256 MiB of approved payloads, plus bounded manifests
_MAX_REVIEW_CHARS = 200_000

# Inert-text classification is shared with model admission (``inert.py``) so a
# package that may be deposited is exactly a package the model lane can admit.
_INERT_TEXT_SUFFIXES = INERT_TEXT_SUFFIXES
_ACTIVE_SUFFIXES = ACTIVE_SUFFIXES

# Fixed vocabulary. Handlers may forward these codes; they carry no external text.
BLOCKING_REASON_CODES = frozenset(
    {
        "contains_scripts",
        "non_inert_file_type",
        "unknown_file_type",
        "non_text_content",
        "contains_shell_markers",
        "embedded_script_markup",
        "declares_hooks",
        "declares_shell",
        "package_too_large",
        "too_many_files",
    }
)
RISK_REASON_CODES = frozenset(
    {
        "has_evals",
        "declares_allowed_tools",
        "declares_fork_context",
        "bulk_install",
    }
)
VALIDATION_FAILURE_CODES = frozenset(
    {
        "frontmatter_invalid",
        "name_missing",
        "name_not_portable",
        "description_missing",
        "description_too_long",
        "compatibility_too_long",
    }
)
SAFETY_VERDICT_NOT_ASSESSED = "not_assessed"


class SkillManagementError(RuntimeError):
    """Public, model-safe error.

    ``str(exc)`` is the only model-facing channel, so ``message`` must be fixed
    text or fixed text plus counts. Diagnostics that could echo external content
    (hostnames, archive paths, declared names, validator output) belong in
    ``details``, which callers must not project into a tool result.
    """

    def __init__(self, message: str, error_code: str, *, details: dict[str, Any] | None = None) -> None:
        self.error_code = error_code
        self.details = dict(details or {})
        super().__init__(message)


@dataclass(frozen=True)
class SkillInstallIntent:
    source: str
    skill_names: tuple[str, ...] = ()
    scope: str = "user"
    replace: bool = False
    input_kind: str = "natural_language"


@dataclass(frozen=True)
class InspectedSkill:
    """Model-safe inspection facts for one candidate package.

    Deliberately excludes ``description``, ``license``, and archive-relative
    paths: all three are attacker-controlled text.
    """

    name: str
    file_count: int
    total_bytes: int
    has_scripts: bool
    has_evals: bool
    contains_shell_markers: bool
    deposit_eligible: bool
    blocking_reasons: tuple[str, ...] = ()
    risk_reasons: tuple[str, ...] = ()


@dataclass
class _StagedInspection:
    approval_id: str
    owner_id: str
    intent: SkillInstallIntent
    source_url: str
    source_revision: str | None
    archive_sha256: str
    skills: list[InspectedSkill]
    # Only deposit-eligible packages retain bytes; ineligible ones are dropped
    # so an unusable payload is never held in memory.
    package_files: dict[str, dict[str, bytes]]
    validation_failure_codes: tuple[str, ...] = ()
    created_at: float = field(default_factory=time.time)
    approved: bool = False


_STAGED: dict[str, _StagedInspection] = {}
_STAGED_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# Source parsing and public HTTPS hardening
# ---------------------------------------------------------------------------


def _strip_git_suffix(value: str) -> str:
    return value[:-4] if value.lower().endswith(".git") else value


def _require_repo_segment(value: str) -> str:
    """Validate one GitHub/GitLab owner or repository segment.

    Rejects ``.``/``..`` and anything that could act as a path segment escape,
    which the previous ``[A-Za-z0-9_.-]+`` character class allowed.
    """
    text = str(value or "").strip()
    if not _REPO_SEGMENT_RE.fullmatch(text) or text in {".", ".."}:
        raise SkillManagementError(
            "Skill source owner or repository name was not a valid public identifier.",
            "skill_source_invalid",
        )
    return text


def _require_git_ref(value: str | None) -> str | None:
    if value is None:
        return None
    text = unquote(str(value)).strip()
    if (
        not text
        or text in {".", ".."}
        or len(text) > 255
        or any(character in text for character in ("/", "\\", "\x00"))
        or any(ord(character) < 0x21 for character in text)
    ):
        raise SkillManagementError("Skill source git reference was unsafe.", "skill_source_invalid")
    return text


def parse_skill_install_intent(
    text: str,
    *,
    source: str | None = None,
    skill_names: list[str] | None = None,
) -> SkillInstallIntent:
    """Normalize CLI/URL/natural-language acquisition input without executing it."""
    raw = str(text or "").strip()
    explicit_source = str(source or "").strip()
    selected = [str(item).strip() for item in (skill_names or []) if str(item).strip()]
    scope = "user"
    replace = False
    input_kind = "natural_language"

    if raw:
        try:
            tokens = shlex.split(raw, posix=os.name != "nt")
        except ValueError as exc:
            # shlex echoes the offending input; never forward it.
            raise SkillManagementError(
                "Skill install command could not be parsed.",
                "skill_install_intent_invalid",
                details={"parser": "shlex"},
            ) from exc
        lowered = [token.lower() for token in tokens]
        if "skills" in lowered and "add" in lowered:
            input_kind = "npx_skills_add"
            add_index = lowered.index("add")
            if add_index + 1 < len(tokens) and not tokens[add_index + 1].startswith("-"):
                explicit_source = explicit_source or tokens[add_index + 1]
            index = add_index + 1
            while index < len(tokens):
                token = tokens[index]
                if token in {"--skill", "-s"} and index + 1 < len(tokens):
                    selected.append(tokens[index + 1])
                    index += 2
                    continue
                if token in {"--global", "-g"}:
                    scope = "user"
                elif token in {"--replace", "--force"}:
                    replace = True
                index += 1
        elif raw.startswith(("https://", "http://")):
            explicit_source = explicit_source or raw.split()[0]
            input_kind = "url"

    if not explicit_source and raw:
        url_match = re.search(r"https?://[^\s`'\"]+", raw)
        if url_match:
            explicit_source = url_match.group(0).rstrip(".,);]")
            input_kind = "url"
        else:
            repo_match = _REPO_RE.search(raw)
            if repo_match:
                explicit_source = f"{repo_match.group('owner')}/{repo_match.group('repo')}"

    if not explicit_source:
        raise SkillManagementError(
            "설치할 저장소가 필요합니다. owner/repo, GitHub/GitLab URL, 또는 `npx skills add owner/repo`를 포함해 주세요.",
            "skill_source_missing",
        )

    canonical_selected: list[str] = []
    for name in selected:
        canonical = normalize_portable_skill_name(name.lstrip("/"))
        if canonical not in canonical_selected:
            canonical_selected.append(canonical)
    return SkillInstallIntent(
        source=explicit_source,
        skill_names=tuple(canonical_selected),
        scope=scope,
        replace=replace,
        input_kind=input_kind,
    )


def _assert_public_https_url(url: str) -> None:
    """Require a credential-free, default-port, public HTTPS destination."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SkillManagementError("Only public HTTPS Skill sources are allowed.", "skill_source_not_allowed")
    if parsed.username or parsed.password:
        raise SkillManagementError("Skill source URLs must not embed credentials.", "skill_source_not_allowed")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SkillManagementError("Skill source URL had an invalid port.", "skill_source_not_allowed") from exc
    if port not in (None, 443):
        # The address check below resolves port 443; a different port would
        # connect somewhere the check never validated.
        raise SkillManagementError(
            "Skill source URLs must use the default HTTPS port.",
            "skill_source_not_allowed",
        )
    hostname = parsed.hostname.lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith((".local", ".internal", ".home.arpa")):
        raise SkillManagementError("Local/private Skill source hosts are not allowed.", "skill_source_not_allowed")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise SkillManagementError(
            "Skill source host could not be resolved.",
            "skill_source_unreachable",
            details={"host_class": "unresolved"},
        ) from exc
    if not addresses:
        # An empty resolution must not be read as "nothing to object to".
        raise SkillManagementError("Skill source host could not be resolved.", "skill_source_unreachable")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise SkillManagementError("Skill source address was not a valid IP.", "skill_source_not_allowed") from exc
        if not ip.is_global:
            raise SkillManagementError(
                "Private, loopback, or link-local Skill source addresses are not allowed.",
                "skill_source_not_allowed",
            )


def _normalize_repository_subpath(value: str | None) -> str | None:
    if value is None:
        return None
    decoded = unquote(value).strip("/")
    if not decoded:
        return None
    path = PurePosixPath(decoded)
    if path.is_absolute() or ".." in path.parts or any(part in {"", "."} for part in path.parts):
        raise SkillManagementError("GitHub repository subpath was unsafe.", "skill_source_invalid")
    return path.as_posix()


def _resolve_archive_source(source: str) -> tuple[str, str | None, str, str | None]:
    value = source.strip()
    shorthand = _REPO_RE.fullmatch(value)
    if shorthand and not value.startswith(("http://", "https://")):
        owner = _require_repo_segment(shorthand.group("owner"))
        repo = _require_repo_segment(_strip_git_suffix(shorthand.group("repo")))
        return f"https://api.github.com/repos/{owner}/{repo}", None, "github", None
    github_tree = _GITHUB_TREE_RE.match(value)
    if github_tree:
        owner = _require_repo_segment(github_tree.group("owner"))
        repo = _require_repo_segment(_strip_git_suffix(github_tree.group("repo")))
        return (
            f"https://api.github.com/repos/{owner}/{repo}",
            _require_git_ref(github_tree.group("ref")),
            "github",
            _normalize_repository_subpath(github_tree.group("subpath")),
        )
    github = _GITHUB_RE.match(value)
    if github:
        owner = _require_repo_segment(github.group("owner"))
        repo = _require_repo_segment(_strip_git_suffix(github.group("repo")))
        return f"https://api.github.com/repos/{owner}/{repo}", None, "github", None
    gitlab = _GITLAB_RE.match(value)
    if gitlab:
        owner = _require_repo_segment(gitlab.group("owner"))
        repo = _require_repo_segment(_strip_git_suffix(gitlab.group("repo")))
        return f"https://gitlab.com/{owner}/{repo}/-/archive/HEAD/{repo}-HEAD.zip", None, "archive", None
    if value.startswith("https://") and value.lower().split("?", 1)[0].endswith(".zip"):
        return value, None, "archive", None
    raise SkillManagementError(
        "공개 GitHub 또는 GitLab 저장소만 이용할 수 있습니다.",
        "skill_source_unsupported",
    )


def _default_fetch(url: str) -> bytes:
    current_url = url
    headers = {"User-Agent": "KAIT-Skill-Manager/1"}
    try:
        with httpx.Client(timeout=15.0, follow_redirects=False, trust_env=False, headers=headers) as client:
            for _redirect_count in range(6):
                parsed = urlparse(current_url)
                if parsed.hostname not in {"api.github.com", "codeload.github.com", "gitlab.com"}:
                    raise SkillManagementError("Unsupported archive host.", "skill_source_unsupported")
                _assert_public_https_url(current_url)
                with client.stream("GET", current_url) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise SkillManagementError(
                                "Skill source returned a redirect without a destination.",
                                "skill_source_invalid",
                            )
                        current_url = urljoin(current_url, location)
                        continue
                    response.raise_for_status()
                    content_length = response.headers.get("content-length")
                    if content_length:
                        try:
                            if int(content_length) > _SKILL_ARCHIVE_LIMITS.max_compressed_bytes:
                                raise SkillManagementError(
                                    "Skill source archive is too large.",
                                    "skill_archive_too_large",
                                )
                        except ValueError:
                            pass
                    payload = bytearray()
                    for chunk in response.iter_bytes():
                        payload.extend(chunk)
                        if len(payload) > _SKILL_ARCHIVE_LIMITS.max_compressed_bytes:
                            raise SkillManagementError(
                                "Skill source archive is too large.",
                                "skill_archive_too_large",
                            )
                    return bytes(payload)
    except SkillManagementError:
        raise
    except httpx.HTTPError as exc:
        # httpx messages embed the URL and transport detail; keep them out of
        # the model-facing message.
        raise SkillManagementError(
            "Skill source request failed.",
            "skill_source_unreachable",
            details={"transport": type(exc).__name__},
        ) from exc
    raise SkillManagementError("Skill source redirected too many times.", "skill_source_invalid")


def _fetch_archive(
    source: str,
    fetch_bytes: Callable[[str], bytes],
) -> tuple[bytes, str, str | None, str | None]:
    resolved, requested_ref, kind, repository_subpath = _resolve_archive_source(source)
    revision = requested_ref
    if kind == "github":
        metadata_bytes = fetch_bytes(resolved)
        try:
            metadata = json.loads(metadata_bytes.decode("utf-8"))
            ref = str(requested_ref or metadata["default_branch"])
            encoded_ref = quote(ref, safe="")
            commit_metadata = json.loads(fetch_bytes(f"{resolved}/commits/{encoded_ref}").decode("utf-8"))
            revision = str(commit_metadata["sha"])
            archive_template = str(metadata.get("archive_url") or "")
            if "{archive_format}{/ref}" in archive_template:
                archive_url = archive_template.replace("{archive_format}{/ref}", f"zipball/{revision}")
            else:
                archive_url = f"{resolved}/zipball/{revision}"
        except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
            raise SkillManagementError(
                "GitHub repository metadata was invalid.",
                "skill_source_invalid",
                details={"metadata_error": type(exc).__name__},
            ) from exc
        return fetch_bytes(archive_url), archive_url, revision, repository_subpath
    return fetch_bytes(resolved), resolved, revision, repository_subpath


# ---------------------------------------------------------------------------
# Archive reading (no filesystem writes)
# ---------------------------------------------------------------------------


def _is_reserved_local_package_file(path: PurePosixPath) -> bool:
    canonical_name = unicodedata.normalize("NFKC", path.name).casefold()
    return canonical_name in _RESERVED_LOCAL_PACKAGE_NAMES


def _archive_policy_failure(error: ArchivePolicyError) -> SkillManagementError:
    # ``code``, ``reason`` and ``limit`` are KAIT's own fixed policy vocabulary
    # (e.g. ``dot_segment``, ``max_entries``) and are safe to show. ``member``
    # is the attacker-controlled entry path, so it stays in ``details`` only.
    context = ": ".join(part for part in (error.code, error.reason) if part)
    if error.limit:
        context = f"{context}; limit {error.limit}" if context else f"limit {error.limit}"
    return SkillManagementError(
        f"Skill archive was rejected by the archive safety policy ({context}).",
        _ARCHIVE_POLICY_TO_SKILL_ERROR.get(error.code, "skill_archive_unsafe"),
        details={"policy_code": error.code, "policy_details": error.details},
    )


def _repository_relative_path(path: PurePosixPath, *, archive_has_single_root: bool) -> PurePosixPath:
    if archive_has_single_root and len(path.parts) > 1:
        return PurePosixPath(*path.parts[1:])
    return path


def _is_within_repository_subpath(path: PurePosixPath, repository_subpath: str | None) -> bool:
    if not repository_subpath:
        return True
    selected = PurePosixPath(repository_subpath)
    return path == selected or selected in path.parents


@dataclass(frozen=True)
class _SkillCandidate:
    marker: PurePosixPath
    canonical: str
    candidate_path: str


def _select_skill_markers(
    file_paths: list[PurePosixPath],
    repository_subpath: str | None,
) -> tuple[list[PurePosixPath], bool]:
    """Candidate ``SKILL.md`` files (outside resource folders, inside the subpath) and the single-root flag."""

    archive_roots = {path.parts[0] for path in file_paths if path.parts}
    archive_has_single_root = len(archive_roots) == 1
    skill_markers = sorted(
        path
        for path in file_paths
        if path.name == "SKILL.md"
        and _EXCLUDED_CATALOG_PARTS.isdisjoint(path.parent.parts)
        and _is_within_repository_subpath(
            _repository_relative_path(path.parent, archive_has_single_root=archive_has_single_root),
            repository_subpath,
        )
    )
    return skill_markers, archive_has_single_root


def _strict_validation_codes(frontmatter: SkillFrontmatter, declared_name: str) -> list[str]:
    """In-memory equivalent of the strict portable package rules.

    The parent-directory agreement rule is satisfied by construction: a package
    is always materialized under its declared canonical name. This is what lets
    a repository whose directory name differs from the declared name validate
    without staging a temporary package tree on disk.
    """
    codes: list[str] = []
    if not declared_name:
        codes.append("name_missing")
    else:
        try:
            normalize_portable_skill_name(declared_name)
        except ValueError:
            codes.append("name_not_portable")
    if not frontmatter.description:
        codes.append("description_missing")
    elif len(frontmatter.description) > 1024:
        codes.append("description_too_long")
    if frontmatter.compatibility and len(frontmatter.compatibility) > 500:
        codes.append("compatibility_too_long")
    return codes


def _select_candidates(
    skill_markers: list[PurePosixPath],
    marker_bytes: dict[PurePosixPath, bytes],
    intent: SkillInstallIntent,
    *,
    archive_has_single_root: bool,
    candidate_failures: list[str],
) -> list[_SkillCandidate]:
    selected: list[_SkillCandidate] = []
    candidate_paths_by_name: dict[str, str] = {}
    for marker in skill_markers:
        candidate_path = _repository_relative_path(
            marker,
            archive_has_single_root=archive_has_single_root,
        ).as_posix()
        try:
            raw_markdown = marker_bytes[marker].decode("utf-8")
            parsed = parse_skill_markdown(raw_markdown)
            frontmatter = SkillFrontmatter.from_raw_frontmatter(parsed.frontmatter)
            declared_name = str(frontmatter.name or "").strip()
            codes = _strict_validation_codes(frontmatter, declared_name)
            if codes:
                candidate_failures.extend(codes)
                continue
            canonical = normalize_portable_skill_name(declared_name)
        except Exception:
            # Never forward validator output: it echoes frontmatter values.
            candidate_failures.append("frontmatter_invalid")
            continue
        if intent.skill_names and canonical not in intent.skill_names:
            continue

        prior_candidate_path = candidate_paths_by_name.get(canonical)
        if prior_candidate_path is not None:
            raise SkillManagementError(
                "Multiple candidate packages declare the same canonical Skill name.",
                "skill_name_conflict",
                details={
                    "declared_name": canonical,
                    "candidate_count": 2,
                    "candidate_paths": [prior_candidate_path, candidate_path],
                },
            )
        candidate_paths_by_name[canonical] = candidate_path
        selected.append(_SkillCandidate(marker=marker, canonical=canonical, candidate_path=candidate_path))
    return selected


def _read_skill_candidates(
    archive: bytes,
    intent: SkillInstallIntent,
    *,
    repository_subpath: str | None,
    candidate_failures: list[str],
) -> tuple[list[_SkillCandidate], dict[PurePosixPath, bytes]]:
    """Read only what can be deposited: candidate ``SKILL.md`` files, then selected packages.

    ``archive_policy`` holds every entry of the source archive to its container
    rules (limits, declared sizes, flags, path structure, name agreement,
    repeated names). The member rules (portable names, entry types, aliases,
    bombs, CRC) apply to the candidate ``SKILL.md`` files and to the files of the
    selected packages, which are the only entries read. Other repository files
    are never extracted, so a symlink, device name or long vendored path
    elsewhere in the repository does not block the intake.
    """

    try:
        with open_zip_archive(archive, kind=_SKILL_ARCHIVE_KIND) as zf:
            file_paths = [PurePosixPath(name) for name in list_zip_file_paths(zf, kind=_SKILL_ARCHIVE_KIND)]
            for path in file_paths:
                if _is_reserved_local_package_file(path):
                    raise SkillManagementError(
                        "Skill archive contains a reserved KAIT metadata file.",
                        "skill_archive_reserved_metadata",
                        details={"member": path.as_posix()},
                    )
            skill_markers, archive_has_single_root = _select_skill_markers(file_paths, repository_subpath)
            if not skill_markers:
                raise SkillManagementError(
                    "No portable `SKILL.md` package candidates were found.",
                    "skill_packages_not_found",
                    details={"repository_subpath": repository_subpath},
                )

            def read_selected(
                member_filter: Callable[[str], bool],
                already_read: dict[PurePosixPath, bytes],
            ) -> dict[PurePosixPath, bytes]:
                selected: dict[PurePosixPath, bytes] = {}
                for info, member_name in iter_zip_members(zf, kind=_SKILL_ARCHIVE_KIND, member_filter=member_filter):
                    path = PurePosixPath(member_name)
                    selected[path] = (
                        already_read[path]
                        if path in already_read
                        else read_member_streaming(zf, info, max_bytes=_SKILL_ARCHIVE_LIMITS.max_member_bytes)
                    )
                return selected

            marker_names = frozenset(marker.as_posix() for marker in skill_markers)
            marker_bytes = read_selected(marker_names.__contains__, {})
            candidates = _select_candidates(
                skill_markers,
                marker_bytes,
                intent,
                archive_has_single_root=archive_has_single_root,
                candidate_failures=candidate_failures,
            )
            package_dirs = frozenset(candidate.marker.parent for candidate in candidates)

            def is_selected_package_member(member_name: str) -> bool:
                return any(parent in package_dirs for parent in PurePosixPath(member_name).parents)

            members = read_selected(is_selected_package_member, marker_bytes)
    except ArchivePolicyError as exc:
        raise _archive_policy_failure(exc) from exc
    return candidates, members


# ---------------------------------------------------------------------------
# Inert classification (mechanical gate, not a safety verdict)
# ---------------------------------------------------------------------------


def _classify_member(relative: str, payload: bytes) -> tuple[bool, str | None]:
    """Return ``(is_inert_text, blocking_reason)`` for one package member."""
    return classify_member(relative, payload)


def _text_hazards(text: str) -> tuple[str, ...]:
    return text_hazards(text)


def _classify_package(
    relative_files: dict[str, bytes],
    frontmatter: SkillFrontmatter,
) -> tuple[bool, tuple[str, ...], tuple[str, ...]]:
    """Return ``(deposit_eligible, blocking_reasons, risk_reasons)``.

    Fails closed: any executable, opaque, or unknown format, any non-text
    payload, any shell/hook/shell-declaration, and any oversized package blocks
    the deposit entirely.
    """
    blocking: list[str] = []
    risk: list[str] = []

    if frontmatter.hooks:
        blocking.append("declares_hooks")
    if frontmatter.shell:
        blocking.append("declares_shell")
    if frontmatter.allowed_tools:
        risk.append("declares_allowed_tools")
    if str(getattr(frontmatter.context, "value", frontmatter.context)) == "fork":
        risk.append("declares_fork_context")

    total_bytes = 0
    contains_shell_markers = False
    for relative, payload in relative_files.items():
        if relative.startswith("scripts/"):
            blocking.append("contains_scripts")
        inert, reason = _classify_member(relative, payload)
        if reason:
            blocking.append(reason)
        total_bytes += len(payload)
        if inert:
            hazards = _text_hazards(payload.decode("utf-8"))
            if hazards:
                contains_shell_markers = contains_shell_markers or "contains_shell_markers" in hazards
                blocking.extend(hazards)
        if len(payload) > _MAX_QUARANTINE_FILE_BYTES:
            blocking.append("package_too_large")

    if len(relative_files) > _MAX_QUARANTINE_FILES:
        blocking.append("too_many_files")
    if total_bytes > _MAX_QUARANTINE_TOTAL_BYTES:
        blocking.append("package_too_large")
    if any(path.startswith("evals/") for path in relative_files):
        risk.append("has_evals")
    if contains_shell_markers and "contains_shell_markers" not in blocking:
        blocking.append("contains_shell_markers")

    ordered_blocking = tuple(code for code in sorted(set(blocking)) if code in BLOCKING_REASON_CODES)
    ordered_risk = tuple(code for code in sorted(set(risk)) if code in RISK_REASON_CODES)
    return (not ordered_blocking), ordered_blocking, ordered_risk


def _inspect_archive(
    archive: bytes,
    intent: SkillInstallIntent,
    *,
    repository_subpath: str | None = None,
) -> tuple[list[InspectedSkill], dict[str, dict[str, bytes]], tuple[str, ...]]:
    candidate_failures: list[str] = []
    candidates, members = _read_skill_candidates(
        archive,
        intent,
        repository_subpath=repository_subpath,
        candidate_failures=candidate_failures,
    )

    staged_skills: list[InspectedSkill] = []
    package_files: dict[str, dict[str, bytes]] = {}
    for candidate in candidates:
        marker = candidate.marker
        canonical = candidate.canonical
        package_dir = marker.parent
        relative_files = {
            path.relative_to(package_dir).as_posix(): payload
            for path, payload in members.items()
            if path == marker or package_dir in path.parents
        }
        try:
            parsed = parse_skill_markdown(relative_files["SKILL.md"].decode("utf-8"))
            frontmatter = SkillFrontmatter.from_raw_frontmatter(parsed.frontmatter)
        except Exception:
            candidate_failures.append("frontmatter_invalid")
            continue
        eligible, blocking, risk = _classify_package(relative_files, frontmatter)
        staged_skills.append(
            InspectedSkill(
                name=canonical,
                file_count=len(relative_files),
                total_bytes=sum(len(payload) for payload in relative_files.values()),
                has_scripts=any(path.startswith("scripts/") for path in relative_files),
                has_evals=any(path.startswith("evals/") for path in relative_files),
                contains_shell_markers="contains_shell_markers" in blocking,
                deposit_eligible=eligible,
                blocking_reasons=blocking,
                risk_reasons=risk,
            )
        )
        if eligible:
            package_files[canonical] = relative_files
        else:
            # An undepositable payload is not retained in memory.
            package_files.pop(canonical, None)

    if intent.skill_names:
        missing = sorted(set(intent.skill_names) - {item.name for item in staged_skills})
        if missing:
            raise SkillManagementError(
                "Requested Skills were not found in the selected source.",
                "skill_selection_invalid",
                details={"missing_count": len(missing), "missing_names": missing},
            )
    if not staged_skills:
        if candidate_failures:
            raise SkillManagementError(
                "Portable Skill candidates were found, but strict validation failed.",
                "skill_packages_invalid",
                details={
                    "candidate_failure_count": len(candidate_failures),
                    "candidate_failure_codes": sorted(set(candidate_failures)),
                },
            )
        raise SkillManagementError("No selected portable Skills remained after source filtering.", "skill_packages_invalid")
    return staged_skills, package_files, tuple(sorted(set(candidate_failures)))


# ---------------------------------------------------------------------------
# Inspect / approve
# ---------------------------------------------------------------------------


def _cleanup_expired() -> None:
    cutoff = time.time() - _APPROVAL_TTL_SECONDS
    for key, staged in list(_STAGED.items()):
        if staged.created_at < cutoff:
            _STAGED.pop(key, None)


def inspect_skill_source(
    intent: SkillInstallIntent,
    *,
    owner_id: str,
    fetch_bytes: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Read-only inspection. Performs no filesystem write and no execution."""
    fetcher = fetch_bytes or _default_fetch
    archive, source_url, revision, repository_subpath = _fetch_archive(intent.source, fetcher)
    skills, package_files, validation_codes = _inspect_archive(
        archive,
        intent,
        repository_subpath=repository_subpath,
    )
    if sum(len(data) for files in package_files.values() for data in files.values()) > _MAX_QUARANTINE_TOTAL_BYTES:
        raise SkillManagementError('Inspection too large.', 'skill_archive_too_large')
    archive_sha256 = hashlib.sha256(archive).hexdigest()
    approval_id = f"skill_install_{secrets.token_urlsafe(24)}"
    staged = _StagedInspection(
        approval_id=approval_id,
        owner_id=str(owner_id),
        intent=intent,
        source_url=source_url,
        source_revision=revision,
        archive_sha256=archive_sha256,
        skills=skills,
        package_files=package_files,
        validation_failure_codes=validation_codes,
    )
    with _STAGED_LOCK:
        _cleanup_expired()
        # Keep approved receipts. Total held payload bytes are bounded separately from
        # the small receipt count, so one user's browsing cannot exhaust the service.
        held = list(_STAGED.values())
        owned = [item for item in held if item.owner_id == staged.owner_id]
        def size(item: _StagedInspection) -> int:
            return sum(len(data) for files in item.package_files.values() for data in files.values())
        if (len(held) >= 256 or len(owned) >= 24
                or sum(map(size, owned)) + size(staged) > 32 * 1024 * 1024
                or sum(map(size, held)) + size(staged) > 128 * 1024 * 1024):
            raise SkillManagementError("Inspection capacity exceeded.", "skill_inspection_capacity")
        _STAGED[approval_id] = staged

    risk_reasons: list[str] = []
    if any(item.risk_reasons for item in skills):
        risk_reasons.extend(code for item in skills for code in item.risk_reasons)
    if len(skills) > 20:
        risk_reasons.append("bulk_install")
    risk_reasons = sorted({code for code in risk_reasons if code in RISK_REASON_CODES})
    blocked = [item for item in skills if not item.deposit_eligible]
    deposit_eligible = not blocked
    return {
        "success": True,
        "status": "inspection_ready",
        "approval_required": True,
        "approval_id": approval_id,
        "expires_in_seconds": _APPROVAL_TTL_SECONDS,
        "intent": asdict(intent),
        "source_url": source_url,
        "source_revision": revision,
        "archive_sha256": archive_sha256,
        "skills": [asdict(item) for item in skills],
        "skill_count": len(skills),
        "deposit_eligible": deposit_eligible,
        "blocked_skill_count": len(blocked),
        "blocking_reasons": sorted({code for item in blocked for code in item.blocking_reasons}),
        "risk_level": "high" if blocked else ("medium" if risk_reasons else "low"),
        "risk_reasons": risk_reasons,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
        # ``install`` is the existing tool action; for external sources it now
        # means "deposit into inert quarantine", never "make discoverable".
        # A blocked package has no available action at all: approve fails closed.
        "next_action": "approve" if deposit_eligible else "none",
    }


def approve_skill_install(approval_id: str, *, owner_id: str) -> dict[str, Any]:
    """Record the explicit human approval for a deposit-eligible inspection.

    Fails closed on a blocked package: approval is never recorded, so a later
    ``install`` cannot deposit content that the inert gate rejected.
    """
    with _STAGED_LOCK:
        _cleanup_expired()
        staged = _STAGED.get(approval_id)
        if staged is None:
            raise SkillManagementError("Inspection receipt is missing or expired.", "skill_inspection_expired")
        if staged.owner_id != str(owner_id):
            raise SkillManagementError("Inspection receipt belongs to another owner.", "skill_install_owner_mismatch")
        blocked = [item for item in staged.skills if not item.deposit_eligible]
        if blocked:
            # Do not set approved: the receipt stays unapproved and unusable.
            raise SkillManagementError(
                "Approval was refused: the package is not inert data.",
                "skill_package_not_inert",
                details={
                    "blocked_skill_count": len(blocked),
                    "blocking_reasons": sorted({code for item in blocked for code in item.blocking_reasons}),
                },
            )
        staged.approved = True
    return {
        "success": True,
        "status": "approved",
        "approval_id": approval_id,
        "skill_names": [item.name for item in staged.skills],
        "deposit_eligible": True,
        "blocked_skill_count": 0,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
        "next_action": "install",
    }


# ---------------------------------------------------------------------------
# Quarantine deposit (the only durable write in this module)
# ---------------------------------------------------------------------------


def _owner_scope(owner_id: str) -> str:
    """Stable, non-reversible per-owner namespace segment."""
    return hashlib.sha256(str(owner_id).encode("utf-8")).hexdigest()[:32]


def _quarantine_root(user_home: Path | str | None) -> Path:
    home = Path(user_home).expanduser().resolve() if user_home is not None else Path.home().resolve()
    return home / ".kait" / _QUARANTINE_DIR_NAME / _QUARANTINE_NAMESPACE


def _require_deposit_id(value: object) -> str:
    """Deposit ids are content digests; anything else is a path-traversal attempt."""
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise SkillManagementError(
            "Quarantine deposit identifier was not valid.",
            "skill_quarantine_deposit_missing",
        )
    return text


def _discovery_roots(*, home: Path, project_root: Path | None) -> tuple[Path, ...]:
    roots = [
        home / ".kait" / "skills",
        home / ".agents" / "skills",
        home / ".claude" / "skills",
    ]
    if project_root is not None:
        roots.extend(
            [
                project_root / ".kait" / "skills",
                project_root / ".agents" / "skills",
                project_root / ".claude" / "skills",
            ]
        )
    try:
        roots.append(get_system_skills_root())
    except Exception:
        # A missing system root cannot be a discovery root in this process.
        pass
    return tuple(root.resolve() for root in roots)


def _assert_quarantine_isolation(
    root: Path,
    *,
    home: Path,
    project_root: Path | None,
) -> None:
    """Fail closed unless the quarantine root is disjoint from every Skill root.

    Disjoint means: not equal to a discovery root, not inside one, and not an
    ancestor of one. The resolved path must also equal the nominal path, so a
    symlink or junction cannot redirect the deposit into a discovery root.
    """
    # Compare the nominal absolute path with its resolved form: a difference
    # means a component (~/.kait or quarantine) is a symlink/junction, which
    # could redirect the deposit into a discovery root. Comparing two resolves
    # of the same expression would be a tautology and detect nothing.
    nominal = home / ".kait" / _QUARANTINE_DIR_NAME / _QUARANTINE_NAMESPACE
    if os.path.normcase(str(nominal)) != os.path.normcase(str(nominal.resolve())):
        raise SkillManagementError(
            "Skill quarantine root resolved through a link or reparse point.",
            "skill_quarantine_root_unsafe",
        )
    resolved_root = root.resolve()
    for discovery_root in _discovery_roots(home=home, project_root=project_root):
        if (
            resolved_root == discovery_root
            or resolved_root in discovery_root.parents
            or discovery_root in resolved_root.parents
        ):
            raise SkillManagementError(
                "Skill quarantine root overlaps a Skill discovery root.",
                "skill_quarantine_root_unsafe",
            )


def _deposit_key(archive_sha256: str, skill_names: list[str]) -> str:
    hasher = hashlib.sha256()
    hasher.update(archive_sha256.encode("ascii"))
    hasher.update(b"\n")
    hasher.update("\n".join(sorted(skill_names)).encode("utf-8"))
    return hasher.hexdigest()


def _quarantined_relative_path(relative: str) -> str:
    """Rename every portable marker so no quarantined file can be auto-recognized."""
    path = PurePosixPath(relative)
    if path.name.casefold() == "skill.md":
        return (path.parent / f"SKILL.md{_QUARANTINED_MARKER_SUFFIX}").as_posix() if path.parent.parts else (
            f"SKILL.md{_QUARANTINED_MARKER_SUFFIX}"
        )
    return path.as_posix()


def _reject_linked_path(path: Path, *, error_code: str) -> None:
    """Fail closed when ``path`` or any existing ancestor is a link/reparse point.

    Quarantine content must be a plain directory tree. A symlink or junction
    anywhere in the chain could redirect a later read outside the deposit.
    """
    current = path
    while True:
        try:
            if current.is_symlink() or (current.exists() and
                    getattr(current.lstat(), 'st_file_attributes', 0) & 0x400):
                raise SkillManagementError(
                    "Quarantine path contains a link or reparse point.",
                    error_code,
                )
        except OSError as exc:
            raise SkillManagementError(
                "Quarantine path could not be inspected.",
                error_code,
            ) from exc
        parent = current.parent
        if parent == current:
            return
        current = parent


def _restrict_permissions(path: Path, *, directory: bool) -> None:
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError as exc:
        raise SkillManagementError('Quarantine permissions unavailable.', 'skill_quarantine_permissions') from exc


def _write_deposit(
    destination: Path,
    *,
    staged: _StagedInspection,
    deposit_id: str,
    deposited_by: dict[str, object] | None,
) -> dict[str, Any]:
    """Materialize one immutable deposit inside an already-created temp directory."""
    payload_root = destination / _QUARANTINE_PAYLOAD_DIR
    payload_root.mkdir(parents=True, exist_ok=True)
    _restrict_permissions(payload_root, directory=True)
    manifest_skills: list[dict[str, Any]] = []
    for name, files in staged.package_files.items():
        skill_root = payload_root / name
        skill_root.mkdir(parents=True, exist_ok=True)
        _restrict_permissions(skill_root, directory=True)
        entries: list[dict[str, Any]] = []
        for relative, payload in sorted(files.items()):
            quarantined = _quarantined_relative_path(relative)
            target = skill_root / PurePosixPath(quarantined)
            target.parent.mkdir(parents=True, exist_ok=True)
            _restrict_permissions(target.parent, directory=True)
            with target.open('xb') as handle:
                handle.write(payload)
            _restrict_permissions(target, directory=False)
            entries.append(
                {
                    "path": quarantined,
                    "source_path": relative,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "bytes": len(payload),
                    "inert_text": _classify_member(relative, payload)[0],
                }
            )
        inspected = next(item for item in staged.skills if item.name == name)
        manifest_skills.append(
            {
                "name": name,
                "file_count": inspected.file_count,
                "total_bytes": inspected.total_bytes,
                "risk_reasons": list(inspected.risk_reasons),
                "files": entries,
            }
        )
    manifest = {
        "schema": _QUARANTINE_MANIFEST_SCHEMA,
        "deposit_id": deposit_id,
        "created_at_unix": int(time.time()),
        "archive_sha256": staged.archive_sha256,
        "source": staged.intent.source,
        "source_url": staged.source_url,
        "source_revision": staged.source_revision,
        "requested_scope": staged.intent.scope,
        "owner_scope": _owner_scope(staged.owner_id),
        "deposited_by": deposited_by,
        "skills": manifest_skills,
        "discoverable": False,
        "execution_permitted": False,
        "promotion_required": True,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
        "notes": (
            "Inert quarantine data. No file here is discoverable as a Skill, "
            "importable, executable, or bound to a processor. Portable markers "
            "are renamed so no SKILL.md is recognized. Promotion is an explicit "
            "owner action outside the Skill manager."
        ),
    }
    manifest_path = destination / _QUARANTINE_MANIFEST_NAME
    encoded = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
    if len(encoded) > 2_000_000:
        raise SkillManagementError('Oversize deposit manifest.', 'skill_quarantine_integrity_failed')
    with manifest_path.open('xb') as stream:
        stream.write(encoded)
    _restrict_permissions(manifest_path, directory=False)
    return manifest


def _existing_deposit_matches(deposit_dir: Path, staged: _StagedInspection) -> bool:
    try:
        manifest = _load_deposit_manifest(deposit_dir)
    except SkillManagementError:
        return False
    if manifest.get("archive_sha256") != staged.archive_sha256:
        return False
    items = manifest.get('skills')
    if not isinstance(items, list) or len(items) != len(staged.package_files):
        return False
    recorded = {item['name']: item for item in items if isinstance(item, dict) and isinstance(item.get('name'), str)}
    if set(recorded) != set(staged.package_files):
        return False
    for name, files in staged.package_files.items():
        rows = recorded[name].get('files')
        if not isinstance(rows, list) or len(rows) != len(files):
            return False
        entries = {row['path']: row for row in rows if isinstance(row, dict) and isinstance(row.get('path'), str)}
        if len(entries) != len(files):
            return False
        for relative, payload in files.items():
            stored = _quarantined_relative_path(relative)
            entry = entries.get(stored)
            if (entry is None or entry.get('source_path') != relative
                    or entry.get('sha256') != hashlib.sha256(payload).hexdigest()):
                return False
            target = deposit_dir / _QUARANTINE_PAYLOAD_DIR / name / PurePosixPath(stored)
            try:
                _reject_linked_path(target, error_code='skill_quarantine_deposit_conflict')
                if not target.is_file() or target.stat().st_nlink != 1:
                    return False
                with target.open('rb') as stream:
                    if stream.read(len(payload) + 1) != payload:
                        return False
            except (OSError, SkillManagementError):
                return False
    return True


def _owner_entries(owner_dir: Path) -> list[Path]:
    # Reserve a directory *before* counting, so concurrent writers and abandoned
    # transactions also consume slots. Refuse new data; never evict existing evidence.
    entries = []
    with os.scandir(owner_dir) as directory:
        for entry in directory:
            if len(entries) >= _MAX_OWNER_DEPOSITS:
                raise SkillManagementError('Quarantine capacity reached.', 'skill_quarantine_capacity')
            entries.append(Path(entry.path))
    return entries


def install_approved_skills(
    approval_id: str,
    *,
    owner_id: str,
    user_home: Path | str | None = None,
    project_root: Path | str | None = None,
    installed_by: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Deposit approved external content into the inert, non-discoverable quarantine.

    This no longer installs a Skill. It writes no discovery root, creates no DB
    row, binds no processor, and never replaces an existing deposit.
    """
    with _STAGED_LOCK:
        _cleanup_expired()
        staged = _STAGED.get(approval_id)
        if staged is None:
            raise SkillManagementError("Inspection receipt is missing or expired.", "skill_inspection_expired")
        if staged.owner_id != str(owner_id):
            raise SkillManagementError("Inspection receipt belongs to another owner.", "skill_install_owner_mismatch")
        if not staged.approved:
            raise SkillManagementError(
                "Quarantine deposit must be approved after inspection.",
                "skill_install_not_approved",
            )

    blocked = [item for item in staged.skills if not item.deposit_eligible]
    if blocked:
        raise SkillManagementError(
            "External content was not deposited: the package is not inert data.",
            "skill_package_not_inert",
            details={
                "blocked_skill_count": len(blocked),
                "blocking_reasons": sorted({code for item in blocked for code in item.blocking_reasons}),
            },
        )

    home = Path(user_home).expanduser().resolve() if user_home is not None else Path.home().resolve()
    project = Path(project_root).expanduser().resolve() if project_root is not None else None
    root = _quarantine_root(home)
    _assert_quarantine_isolation(root, home=home, project_root=project)

    deposit_id = _deposit_key(staged.archive_sha256, list(staged.package_files))
    owner_dir = root / _owner_scope(staged.owner_id)
    deposit_dir = owner_dir / deposit_id
    _reject_linked_path(owner_dir, error_code='skill_quarantine_root_unsafe')
    owner_dir.mkdir(parents=True, exist_ok=True)
    _reject_linked_path(owner_dir, error_code='skill_quarantine_root_unsafe')
    _restrict_permissions(owner_dir, directory=True)

    status = "quarantined"
    if deposit_dir.exists():
        _reject_linked_path(deposit_dir, error_code="skill_quarantine_deposit_conflict")
        if not _existing_deposit_matches(deposit_dir, staged):
            raise SkillManagementError(
                "A different quarantine deposit already occupies this address; deposits are never replaced.",
                "skill_quarantine_deposit_conflict",
                details={"deposit_id": deposit_id},
            )
        status = "already_quarantined"
    else:
        transaction = Path(tempfile.mkdtemp(prefix="kait-skill-quarantine-", dir=str(owner_dir)))
        try:
            _owner_entries(owner_dir)
            _restrict_permissions(transaction, directory=True)
            _write_deposit(transaction, staged=staged, deposit_id=deposit_id, deposited_by=installed_by)
            try:
                os.rename(transaction, deposit_dir)
            except OSError as exc:
                if deposit_dir.exists() and _existing_deposit_matches(deposit_dir, staged):
                    status = "already_quarantined"
                else:
                    raise SkillManagementError(
                        "Quarantine deposit could not be committed atomically.",
                        "skill_quarantine_commit_failed",
                        details={"deposit_id": deposit_id},
                    ) from exc
        finally:
            if transaction.exists():
                shutil.rmtree(transaction, ignore_errors=True)

    with _STAGED_LOCK:
        _STAGED.pop(approval_id, None)

    return {
        "success": True,
        "status": status,
        "quarantine_deposit_id": deposit_id,
        "quarantined_skills": sorted(staged.package_files),
        "quarantined_skill_count": len(staged.package_files),
        "scope": staged.intent.scope,
        "discoverable": False,
        "execution_permitted": False,
        "promotion_required": True,
        "snapshot_refresh_required": False,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
        "message": (
            "External content was stored as inert quarantine data outside every Skill discovery "
            "root. Nothing was installed, bound, or made executable; owner review is required "
            "before any content can be used."
        ),
    }


# ---------------------------------------------------------------------------
# Owner review surface (not model-facing)
# ---------------------------------------------------------------------------


def _load_deposit_manifest(deposit_dir: Path) -> dict[str, Any]:
    manifest_path = deposit_dir / _QUARANTINE_MANIFEST_NAME
    _reject_linked_path(manifest_path, error_code='skill_quarantine_deposit_missing')
    try:
        with manifest_path.open('rb') as handle:
            raw = handle.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError('oversize')
        manifest = json.loads(raw.decode('utf-8'))
    except (OSError, ValueError) as exc:
        raise SkillManagementError(
            "Quarantine deposit manifest is missing or unreadable.",
            "skill_quarantine_deposit_missing",
        ) from exc
    if (not isinstance(manifest, dict) or manifest.get("schema") != _QUARANTINE_MANIFEST_SCHEMA
            or manifest.get('deposit_id') != deposit_dir.name or manifest.get('owner_scope') != deposit_dir.parent.name):
        raise SkillManagementError(
            "Quarantine deposit manifest was not recognized.",
            "skill_quarantine_deposit_missing",
        )
    return manifest


def list_quarantined_deposits(
    *,
    owner_id: str,
    user_home: Path | str | None = None,
) -> dict[str, Any]:
    """List this owner's quarantine deposits as metadata only (no external text)."""
    home = Path(user_home).expanduser().resolve() if user_home is not None else Path.home().resolve()
    owner_dir = _quarantine_root(home) / _owner_scope(owner_id)
    deposits: list[dict[str, Any]] = []
    if owner_dir.is_dir():
        _reject_linked_path(owner_dir, error_code="skill_quarantine_deposit_missing")
        for entry in sorted(_owner_entries(owner_dir)):
            if not entry.is_dir() or entry.is_symlink():
                continue
            try:
                manifest = _load_deposit_manifest(entry)
            except SkillManagementError:
                continue
            deposits.append(
                {
                    "deposit_id": manifest.get("deposit_id"),
                    "created_at_unix": manifest.get("created_at_unix"),
                    "source": manifest.get("source"),
                    "source_revision": manifest.get("source_revision"),
                    "archive_sha256": manifest.get("archive_sha256"),
                    "requested_scope": manifest.get("requested_scope"),
                    "skills": [
                        {
                            "name": item.get("name"),
                            "file_count": item.get("file_count"),
                            "total_bytes": item.get("total_bytes"),
                            "risk_reasons": item.get("risk_reasons") or [],
                        }
                        for item in manifest.get("skills") or []
                        if isinstance(item, dict)
                    ],
                    "discoverable": False,
                    "execution_permitted": False,
                    "promotion_required": True,
                    "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
                }
            )
    return {
        "success": True,
        "status": "ok",
        "deposit_count": len(deposits),
        "deposits": deposits,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
    }


def read_quarantined_skill_text(
    deposit_id: str,
    *,
    owner_id: str,
    skill_name: str,
    file_path: str,
    user_home: Path | str | None = None,
    max_chars: int = 20_000,
) -> dict[str, Any]:
    """Read one inert text file from this owner's quarantine for human review.

    Bounded, digest-verified, and confined to files recorded in the deposit
    manifest. This is an owner review primitive for the DB import path; it must
    not be exposed as a model-facing tool result.
    """
    if type(max_chars) is not int or not 1 <= max_chars <= _MAX_REVIEW_CHARS:
        raise SkillManagementError(
            "Review character bound was invalid.",
            "skill_review_bound_invalid",
        )
    home = Path(user_home).expanduser().resolve() if user_home is not None else Path.home().resolve()
    deposit_dir = _quarantine_root(home) / _owner_scope(owner_id) / _require_deposit_id(deposit_id)
    if not deposit_dir.is_dir():
        raise SkillManagementError(
            "Quarantine deposit was not found for this owner.",
            "skill_quarantine_deposit_missing",
        )
    _reject_linked_path(deposit_dir, error_code="skill_quarantine_deposit_missing")
    manifest = _load_deposit_manifest(deposit_dir)
    skill_entry = next(
        (item for item in manifest.get("skills") or [] if isinstance(item, dict) and item.get("name") == skill_name),
        None,
    )
    if skill_entry is None:
        raise SkillManagementError(
            "Requested Skill is not part of this quarantine deposit.",
            "skill_quarantine_skill_missing",
        )
    file_entry = next(
        (
            item
            for item in skill_entry.get("files") or []
            if isinstance(item, dict)
            # Accept the original package path (``SKILL.md``) and the on-disk
            # quarantined name (``SKILL.md.quarantined``) so the review surface
            # speaks in package terms while disk stays renamed.
            and file_path in {item.get("path"), item.get("source_path")}
        ),
        None,
    )
    if file_entry is None:
        raise SkillManagementError(
            "Requested file is not recorded in this quarantine deposit.",
            "skill_quarantine_file_missing",
        )
    if file_entry.get("inert_text") is not True:
        raise SkillManagementError(
            "Requested file is not inert text and cannot be reviewed as text.",
            "skill_quarantine_file_not_text",
        )
    # Always read the recorded on-disk name, never the caller's spelling.
    stored_path = str(file_entry.get("path") or "")
    if not stored_path or stored_path != _quarantined_relative_path(str(file_entry.get("source_path") or "")):
        raise SkillManagementError(
            "Requested file is not recorded in this quarantine deposit.",
            "skill_quarantine_file_missing",
        )
    candidate = deposit_dir / _QUARANTINE_PAYLOAD_DIR / skill_name / PurePosixPath(stored_path)
    _reject_linked_path(candidate, error_code='skill_quarantine_file_missing')
    target = candidate.resolve()
    payload_root = (deposit_dir / _QUARANTINE_PAYLOAD_DIR / skill_name).resolve()
    try:
        payload_root.relative_to(deposit_dir.resolve())
        target.relative_to(payload_root)
    except ValueError as exc:
        raise SkillManagementError(
            "Requested file path escaped the quarantine deposit.",
            "skill_quarantine_file_missing",
        ) from exc
    try:
        with target.open('rb') as handle:
            payload = handle.read(_MAX_QUARANTINE_FILE_BYTES + 1)
        if len(payload) > _MAX_QUARANTINE_FILE_BYTES:
            raise SkillManagementError('Oversize deposit file.', 'skill_quarantine_integrity_failed')
    except OSError as exc:
        raise SkillManagementError(
            "Quarantined file could not be read.",
            "skill_quarantine_file_missing",
        ) from exc
    digest = hashlib.sha256(payload).hexdigest()
    if digest != file_entry.get("sha256"):
        raise SkillManagementError(
            "Quarantined file content no longer matches its recorded digest.",
            "skill_quarantine_integrity_failed",
        )
    text = payload.decode("utf-8")
    truncated = len(text) > max_chars
    return {
        "success": True,
        "status": "ok",
        "deposit_id": deposit_id,
        "skill_name": skill_name,
        "file_path": file_path,
        "stored_path": stored_path,
        "sha256": digest,
        "bytes": len(payload),
        "total_chars": len(text),
        "truncated": truncated,
        "text": text[:max_chars],
        "discoverable": False,
        "execution_permitted": False,
        "promotion_required": True,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
    }


__all__ = [
    "BLOCKING_REASON_CODES",
    "RISK_REASON_CODES",
    "SAFETY_VERDICT_NOT_ASSESSED",
    "InspectedSkill",
    "SkillInstallIntent",
    "SkillManagementError",
    "approve_skill_install",
    "inspect_skill_source",
    "install_approved_skills",
    "list_quarantined_deposits",
    "parse_skill_install_intent",
    "read_quarantined_skill_text",
]
