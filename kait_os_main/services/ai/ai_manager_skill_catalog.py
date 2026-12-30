"""Resolved metadata-only Skill catalog shared by AI Manager reads and writes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from kait_os_main.core.skills.catalog_index import (
    SkillCatalogSnapshot,
    skill_catalog_index_service,
)
from kait_os_main.crud.user import crud_user_skills


async def resolved_ai_manager_skill_catalog(
    *,
    db: Any,
    user_id: UUID,
    request_metadata: Mapping[str, Any] | None = None,
    allowed_skill_names: Iterable[str] | None = None,
) -> SkillCatalogSnapshot:
    """Return the same system/project/user-file/DB winners used by runtime preflight."""

    user_manifests = await crud_user_skills.get_active_user_skill_manifests(
        db,
        user_id,
        include_body=False,
        allowed_skill_names=allowed_skill_names,
    )
    snapshot = skill_catalog_index_service.get_snapshot(
        metadata=dict(request_metadata) if isinstance(request_metadata, Mapping) else None,
        user_file_home=None,
        user_manifests=user_manifests.values(),
        allowed_skill_names=allowed_skill_names,
    )

    from kait_os_main.core.skills.admission import filter_library
    from kait_os_main.core.skills.request_snapshot import body_excluded_skill_manifest_snapshot_fingerprint

    # Only an explicit per-Skill binding is the owner's own grant. An empty
    # allowlist ("all Skills") is not, so those Skills still need a bundle pin
    # or an exact revision grant.
    bound = {str(name) for name in allowed_skill_names} if allowed_skill_names is not None else None
    visible = await filter_library(db, user_id, snapshot.skills, for_model=True, bound_names=bound)
    return replace(snapshot, skills=visible, conflicts=(),
                   fingerprint=body_excluded_skill_manifest_snapshot_fingerprint(visible))


__all__ = ["resolved_ai_manager_skill_catalog"]
