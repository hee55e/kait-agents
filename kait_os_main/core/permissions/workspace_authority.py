"""Fail-closed physical workspace authority for server-owned Skill surfaces."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from uuid import UUID

from kait_os_main.core.orchestration.dependencies import OrchestrationUnitOfWorkPort

from kait_os_main.core.interfaces.filesystem import filesystem_policy_allows_path
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    PROFILE_SERVER,
    get_active_capability_profile,
)
from kait_os_main.core.runtime.ports.filesystem import load_verified_filesystem_config
from kait_os_main.core.skills.contracts import ProcessorSkillProfile

WORKSPACE_AUTHORITY_METADATA_KEY = "workspace_authority"

_TOP_LEVEL_WORKSPACE_ROOT_KEYS = frozenset(
    {
        "workspace_root",
        "workspace_path",
        "project_root",
        "root_path",
        "cwd",
        "working_directory",
    }
)
_NESTED_WORKSPACE_ROOT_KEYS = frozenset({"root", "root_path", "path", "cwd", "working_directory"})


def strip_workspace_root_metadata(metadata: Mapping[str, object] | None) -> dict[str, object]:
    """Remove every loose physical workspace spelling consumed by Skill discovery."""
    if not isinstance(metadata, Mapping):
        return {}
    sanitized = {str(key): value for key, value in metadata.items() if str(key) not in _TOP_LEVEL_WORKSPACE_ROOT_KEYS}
    workspace = sanitized.get("workspace")
    if isinstance(workspace, Mapping):
        nested = {str(key): value for key, value in workspace.items() if str(key) not in _NESTED_WORKSPACE_ROOT_KEYS}
        if nested:
            sanitized["workspace"] = nested
        else:
            sanitized.pop("workspace", None)
    return sanitized


def _disabled(metadata: dict[str, object], reason: str) -> tuple[dict[str, object], str]:
    metadata[WORKSPACE_AUTHORITY_METADATA_KEY] = {"enabled": False, "reason": reason}
    return metadata, reason


async def resolve_workspace_authority_metadata(
    *,
    metadata: Mapping[str, object] | None,
    processors: Sequence[ProcessorUnit] | None,
    db: AsyncSession | None,
    user_id: UUID | str | None,
    profile_name: str | None = None,
    unit_of_work: OrchestrationUnitOfWorkPort | None = None,
) -> tuple[dict[str, object], str | None]:
    """Admit a root from trusted persisted inputs supplied by graph/CRUD owners.

    Callers exclude synthetic inline nodes using repository provenance, not
    processor IDs or self-declared configuration. Only Skill-enabled inputs vote.
    """
    try:
        resolved_profile = profile_name or get_active_capability_profile().name
    except Exception:
        return _disabled(strip_workspace_root_metadata(metadata), "workspace_root_profile_denied")
    if resolved_profile == PROFILE_CLIENT_LOCAL:
        return dict(metadata) if isinstance(metadata, Mapping) else {}, None

    sanitized = strip_workspace_root_metadata(metadata)
    sanitized.pop(WORKSPACE_AUTHORITY_METADATA_KEY, None)
    if resolved_profile != PROFILE_SERVER:
        return _disabled(sanitized, "workspace_root_profile_denied")

    try:
        user_id = UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        return _disabled(sanitized, "workspace_root_owner_mismatch")
    reachable = list(processors or [])

    candidates: dict[Path, Path] = {}
    try:
        for processor in reachable:
            config = getattr(processor, "config", None)
            if not isinstance(config, dict):
                return _disabled(sanitized, "workspace_root_invalid")
            if not ProcessorSkillProfile.from_processor_config(config).enabled:
                continue
            if str(getattr(processor, "user_id", "")) != str(user_id):
                return _disabled(sanitized, "workspace_root_owner_mismatch")
            workspace_filter = config.get("workspace_filter")
            raw_root = workspace_filter.get("root_path") if isinstance(workspace_filter, dict) else None
            if raw_root in (None, ""):
                return _disabled(sanitized, "workspace_root_missing")
            if not isinstance(raw_root, str):
                return _disabled(sanitized, "workspace_root_invalid")
            candidate = Path(raw_root).expanduser()
            if not candidate.is_absolute():
                return _disabled(sanitized, "workspace_root_invalid")
            candidate = candidate.resolve(strict=True)
            if not candidate.is_dir():
                return _disabled(sanitized, "workspace_root_invalid")
            candidates[candidate] = candidate
    except (OSError, RuntimeError, TypeError, ValueError):
        return _disabled(sanitized, "workspace_root_invalid")

    if not candidates:
        return _disabled(sanitized, "workspace_root_missing")
    if len(candidates) != 1:
        return _disabled(sanitized, "workspace_root_ambiguous")

    candidate = next(iter(candidates.values()))
    try:
        if unit_of_work is None:
            policy = await load_verified_filesystem_config(db=db, user_id=user_id)
        else:
            async with unit_of_work.open("orchestration.workspace_authority") as authority_db:
                policy = await load_verified_filesystem_config(db=authority_db, user_id=user_id)
    except Exception:
        return _disabled(sanitized, "workspace_root_policy_resolution_failed")
    if not filesystem_policy_allows_path(candidate, policy):
        return _disabled(sanitized, "workspace_root_outside_policy")

    sanitized["project_root"] = str(candidate)
    sanitized[WORKSPACE_AUTHORITY_METADATA_KEY] = {"enabled": True}
    return sanitized, None


__all__ = [
    "WORKSPACE_AUTHORITY_METADATA_KEY",
    "resolve_workspace_authority_metadata",
    "strip_workspace_root_metadata",
]
