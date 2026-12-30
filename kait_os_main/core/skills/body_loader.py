"""Lazy Skill body loading for invocation.

Preflight/catalog paths should carry metadata-only Skill manifests. This module
loads the selected original SKILL body at invocation time without truncating or
rewriting the artifact before ``SkillExecutionService`` expands it.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any
from uuid import UUID

from kait_os_main.core.skills.contracts import SkillManifest, SkillSourceKind, normalize_skill_name
from kait_os_main.core.skills.file_sources import load_skill_file
from kait_os_main.core.skills.mcp_conversion import load_mcp_skill_manifests_from_metadata
from kait_os_main.crud.user.crud_user_skills import get_user_skill


class SkillBodyLoadError(LookupError):
    """Selected Skill body could not be loaded from its original owner."""

    error_code = "skill_body_unavailable"


async def ensure_skill_body_loaded(
    manifest: SkillManifest,
    *,
    db: Any | None = None,
    user_id: UUID | str | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> SkillManifest:
    """Return a manifest with body loaded, or fail closed.

    The function never synthesizes or summarizes Skill content. It either finds
    the selected original body by source owner or raises ``SkillBodyLoadError``.
    """
    source_kind = str(manifest.source_kind or "").strip()
    if manifest.body is not None:
        if source_kind == SkillSourceKind.USER.value and _has_user_db_identity_signal(manifest):
            _validate_user_db_manifest_identity(manifest, user_id=user_id)
        return manifest
    if source_kind in {
        SkillSourceKind.MANAGED.value,
        SkillSourceKind.SYSTEM.value,
        SkillSourceKind.PROJECT.value,
    }:
        return _load_file_backed_skill_body(manifest)

    if source_kind == SkillSourceKind.USER.value:
        # ``user`` covers both account-owned DB rows and user-global file
        # packages. Any DB identity signal is classified by key presence, not
        # truthiness, so malformed/partial identity cannot fall through to a
        # filesystem path. Modern DB manifests require the canonical locator
        # plus matching skill/owner metadata; physical refs remain file-backed
        # only when no DB identity metadata is present.
        metadata = dict(manifest.metadata or {})
        source_ref = str(manifest.source_ref or "")
        if _has_user_db_identity_signal(manifest):
            return await _load_user_skill_body(manifest, db=db, user_id=user_id)
        if source_ref:
            return _load_file_backed_skill_body(manifest)
        raise SkillBodyLoadError(f"User Skill owner identity is missing: {manifest.name}")

    if source_kind == SkillSourceKind.MCP.value:
        return _load_mcp_skill_body(manifest, request_metadata=request_metadata)

    raise SkillBodyLoadError(
        f"Skill body is not loaded and source kind is unsupported for lazy loading: {manifest.name}"
    )


def _load_file_backed_skill_body(manifest: SkillManifest) -> SkillManifest:
    source_ref = str(manifest.source_ref or "").strip()
    if not source_ref:
        raise SkillBodyLoadError(f"Skill body is not loaded and source_ref is missing: {manifest.name}")

    skill_dir = Path(source_ref)
    skills_root = str((manifest.metadata or {}).get("skills_root") or "").strip() or None
    standard_strict = str((manifest.metadata or {}).get("validation_mode") or "standard_strict") != "claude_compat"
    expected_artifact_identity = (manifest.metadata or {}).get("artifact_identity")
    skill_file = skill_dir / "SKILL.md" if skill_dir.is_dir() or skill_dir.suffix != ".md" else skill_dir
    try:
        loaded = load_skill_file(
            skill_file,
            skill_name=manifest.name,
            source_kind=SkillSourceKind(str(manifest.source_kind)),
            include_body=True,
            priority=int(manifest.priority or 0),
            skills_root=skills_root,
            standard_strict=standard_strict,
            expected_artifact_identity=(
                dict(expected_artifact_identity) if isinstance(expected_artifact_identity, dict) else None
            ),
        )
    except Exception as exc:
        raise SkillBodyLoadError(f"Failed to lazy-load Skill body for {manifest.name}: {exc}") from exc

    expected_hash = manifest.metadata.get('skill_file_sha256')
    if expected_hash and loaded.metadata.get('skill_file_sha256') != expected_hash:
        raise SkillBodyLoadError('Skill document changed since discovery; refresh before use')
    if loaded.name != manifest.name:
        raise SkillBodyLoadError(
            f"Lazy-loaded Skill name mismatch: expected {manifest.name}, got {loaded.name}"
        )
    return _merge_loaded_manifest_metadata(original=manifest, loaded=loaded)


async def _load_user_skill_body(
    manifest: SkillManifest,
    *,
    db: Any | None,
    user_id: UUID | str | None,
) -> SkillManifest:
    if db is None or user_id is None:
        raise SkillBodyLoadError(
            f"Skill body is not loaded and user Skill DB context is unavailable: {manifest.name}"
        )

    normalized_user_id = _coerce_uuid(user_id)
    if normalized_user_id is None:
        raise SkillBodyLoadError(f"Invalid user owner for lazy-loaded Skill: {manifest.name}")

    locator_skill_id, manifest_owner_id = _validate_user_db_manifest_identity(
        manifest,
        user_id=normalized_user_id,
    )

    row = await get_user_skill(db, normalized_user_id, locator_skill_id)
    if row is None:
        raise SkillBodyLoadError(
            f"Failed to lazy-load exact user Skill owner artifact: {manifest.name}"
        )

    row_skill_id = getattr(row, "skill_id", None)
    if not isinstance(row_skill_id, UUID) or row_skill_id != locator_skill_id:
        raise SkillBodyLoadError(f"Lazy-loaded user Skill identity mismatch: {manifest.name}")
    row_owner_id = getattr(row, "user_id", None)
    if not isinstance(row_owner_id, UUID) or row_owner_id != manifest_owner_id:
        raise SkillBodyLoadError(f"Lazy-loaded user Skill owner mismatch: {manifest.name}")
    raw_row_name = getattr(row, "name", None)
    if not isinstance(raw_row_name, str):
        raise SkillBodyLoadError(f"Lazy-loaded user Skill name is invalid: {manifest.name}")
    try:
        row_name = normalize_skill_name(raw_row_name)
    except ValueError as exc:
        raise SkillBodyLoadError(f"Lazy-loaded user Skill name is invalid: {manifest.name}") from exc
    if raw_row_name != row_name:
        raise SkillBodyLoadError(f"Lazy-loaded user Skill name is not canonical: {manifest.name}")
    if row_name != manifest.name:
        raise SkillBodyLoadError(
            f"Lazy-loaded user Skill name mismatch: expected {manifest.name}, got {row_name}"
        )
    if getattr(row, "is_active", None) is not True:
        raise SkillBodyLoadError(f"User Skill is inactive and cannot be invoked: {manifest.name}")

    loaded = row.to_skill_manifest(include_body=True)
    if manifest.metadata.get('body_sha256'):
        from kait_os_main.core.skills.admission import revision_of

        if revision_of(loaded) != revision_of(manifest):
            raise SkillBodyLoadError('Skill document changed since discovery; refresh before use')
    if loaded.name != manifest.name:
        raise SkillBodyLoadError(
            f"Lazy-loaded user Skill name mismatch: expected {manifest.name}, got {loaded.name}"
        )
    return _merge_loaded_manifest_metadata(original=manifest, loaded=loaded)


def _load_mcp_skill_body(
    manifest: SkillManifest,
    *,
    request_metadata: dict[str, Any] | None,
) -> SkillManifest:
    candidates = load_mcp_skill_manifests_from_metadata(request_metadata, include_body=True)
    for candidate in candidates:
        if candidate.name == manifest.name:
            if candidate.source_ref != manifest.source_ref:
                continue
            return _merge_loaded_manifest_metadata(original=manifest, loaded=candidate)
    raise SkillBodyLoadError(f"Failed to lazy-load MCP Skill body from request metadata: {manifest.name}")


def _merge_loaded_manifest_metadata(*, original: SkillManifest, loaded: SkillManifest) -> SkillManifest:
    loaded.metadata = {**dict(original.metadata or {}), **dict(loaded.metadata or {})}
    loaded.source_kind = original.source_kind
    loaded.source_ref = loaded.source_ref or original.source_ref
    loaded.priority = original.priority
    return loaded


def _has_user_db_identity_signal(manifest: SkillManifest) -> bool:
    metadata = dict(manifest.metadata or {})
    raw_source_ref = str(manifest.source_ref or "")
    # Reserved locator namespace variants must be validated, never treated as
    # physical paths merely because whitespace/case around the namespace or
    # delimiter makes them noncanonical.
    has_reserved_locator_shape = re.match(
        r"^\s*user_skill\s*:",
        raw_source_ref,
        flags=re.IGNORECASE,
    ) is not None
    has_reserved_metadata_key = any(
        isinstance(key, str) and key.strip().casefold() in {"skill_id", "user_id"}
        for key in metadata
    )
    return has_reserved_locator_shape or has_reserved_metadata_key


def _validate_user_db_manifest_identity(
    manifest: SkillManifest,
    *,
    user_id: UUID | str | None,
) -> tuple[UUID, UUID]:
    normalized_user_id = _coerce_uuid(user_id)
    if normalized_user_id is None:
        raise SkillBodyLoadError(f"Invalid user owner for lazy-loaded Skill: {manifest.name}")

    metadata = dict(manifest.metadata or {})
    raw_source_ref = str(manifest.source_ref or "")
    if not raw_source_ref.startswith("user_skill:"):
        raise SkillBodyLoadError(f"Missing canonical user Skill owner locator: {manifest.name}")
    locator_skill_id = _coerce_uuid(raw_source_ref.removeprefix("user_skill:"))
    if locator_skill_id is None or raw_source_ref != f"user_skill:{locator_skill_id}":
        raise SkillBodyLoadError(f"Malformed user Skill owner locator: {manifest.name}")

    if "skill_id" not in metadata:
        raise SkillBodyLoadError(f"Missing user Skill identity metadata: {manifest.name}")
    raw_metadata_skill_id = metadata.get("skill_id")
    metadata_skill_id = _coerce_uuid(raw_metadata_skill_id)
    if (
        not isinstance(raw_metadata_skill_id, str)
        or metadata_skill_id is None
        or raw_metadata_skill_id != str(metadata_skill_id)
    ):
        raise SkillBodyLoadError(f"Invalid user Skill identity metadata: {manifest.name}")
    if locator_skill_id != metadata_skill_id:
        raise SkillBodyLoadError(f"Conflicting user Skill identity metadata: {manifest.name}")

    if "user_id" not in metadata:
        raise SkillBodyLoadError(f"Missing user Skill owner metadata: {manifest.name}")
    raw_manifest_owner_id = metadata.get("user_id")
    manifest_owner_id = _coerce_uuid(raw_manifest_owner_id)
    if (
        not isinstance(raw_manifest_owner_id, str)
        or manifest_owner_id is None
        or raw_manifest_owner_id != str(manifest_owner_id)
    ):
        raise SkillBodyLoadError(f"Invalid user Skill owner metadata: {manifest.name}")
    if manifest_owner_id != normalized_user_id:
        raise SkillBodyLoadError(
            f"User Skill owner mismatch for request-scoped manifest: {manifest.name}"
        )

    return locator_skill_id, manifest_owner_id


def _coerce_uuid(value: UUID | str | None) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value or ""))
    except (TypeError, ValueError):
        return None


__all__ = ["SkillBodyLoadError", "ensure_skill_body_loaded"]
