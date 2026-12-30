"""Owner-scoped discovery shared by Studio REST and AI skill_manage.

Discovery may list unbound skills, but never changes invocation snapshots,
processor permissions or the source-resolution owner.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.admission import filter_library

from kait_os_main.core.permissions.workspace_authority import resolve_workspace_authority_metadata
from kait_os_main.core.skills.catalog_index import skill_catalog_index_service
from kait_os_main.core.skills.contracts import ProcessorSkillProfile
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.user import crud_user_skills

logger = logging.getLogger(__name__)


async def skill_discovery_metadata(*, db, user_id: UUID, processor_id: UUID | None = None,
                                   project_root: str | None = None,
                                   strict_processor: bool = True) -> dict | None:
    processor = None
    if processor_id is not None:
        try:
            processor = await crud_cognitive_architecture.get_processor(db, processor_id, user_id=user_id)
        except Exception:
            if strict_processor:
                raise
            logger.warning("Skill discovery processor lookup failed; project scope not admitted", exc_info=True)
        if processor is None and strict_processor:
            raise ValueError("The selected processor was not found for this user")
    # Workspace authority must vote on current persisted settings too, not a
    # stale instance cached before a binding or workspace was revoked.
    if processor is not None and isinstance(db, AsyncSession):
        await db.refresh(processor, attribute_names=['user_id', 'config', 'allowed_tools'])
        if processor.user_id != user_id:
            raise ValueError('skill_processor_not_owned')
    metadata, _reason = await resolve_workspace_authority_metadata(
        metadata={"project_root": project_root} if project_root else None,
        processors=[processor] if processor is not None else [], db=db, user_id=user_id,
    )
    metadata = dict(metadata or {})
    if processor is not None and strict_processor:
        # REST discovery does not report binding truth and must not fail solely
        # because an unrelated legacy Skill profile is invalid.
        # Only the owner-scoped persisted row supplies binding truth. Workspace
        # admission and caller-provided context do not certify a Skill profile.
        from kait_os_main.tools.allowed_tools import resolve_processor_hard_bound_tool_names
        from kait_os_main.core.skills.search_mode import resolve_skill_context_mode

        profile = ProcessorSkillProfile.from_processor_config(processor.config)
        metadata['skill_context_mode'] = resolve_skill_context_mode(profile=profile, processor=processor)

        metadata["processor_id"] = str(processor.processor_id)
        metadata["skill_bound_tools"] = resolve_processor_hard_bound_tool_names(processor)
        metadata["processor_skills"] = profile.model_dump(mode="json")
    return metadata or None


async def load_skill_discovery_snapshot(*, db, user_id: UUID, processor_id: UUID | None = None,
                                        project_root: str | None = None, strict_processor: bool = True,
                                        exact_name: str | None = None, for_model: bool = False,
                                        required_tool: str | None = None, exact_names: set[str] | None = None,
                                        full_catalog: bool = False,
                                        turn_grant_names: set[str] | None = None):
    """Load the discovery snapshot for one owner/processor scope.

    ``full_catalog`` (``skill_search`` only) ranks every active Skill in the
    owner's catalog instead of the processor-bound, revision-approved subset.
    It widens discovery metadata only: the lifecycle blocklist still applies,
    a Skill whose author disabled model invocation stays hidden, and invocation
    authority still comes from the processor binding plus the exact revision
    grant. It never widens ``invoke_skill``.

    ``turn_grant_names`` (``invoke_skill`` only) admits Skills this execution's
    own ``skill_search`` returned, pinned to the revision that search reported.
    The grant lives in the execution's run_cache, never in the processor
    profile or the model-facing catalog, so the provider prefix stays
    byte-identical and prompt caching is unaffected.
    """
    full_catalog = bool(full_catalog) and required_tool == 'skill_search'
    metadata = await skill_discovery_metadata(db=db, user_id=user_id,
                                              processor_id=processor_id, project_root=project_root,
                                              strict_processor=strict_processor)
    if required_tool and required_tool not in (metadata or {}).get('skill_bound_tools', ()):
        raise PermissionError('skill_tool_not_bound')
    if exact_names is not None and (not exact_names or exact_name is not None):
        raise ValueError('skill_scope_invalid')
    names = {exact_name} if exact_name else exact_names
    if required_tool in {'skill_search', 'invoke_skill'}:
        profile = ProcessorSkillProfile.model_validate(metadata['processor_skills'])
        if not profile.enabled:
            raise PermissionError('skill_profile_not_enabled')
        if profile.allowed_skills and not full_catalog:
            allowed = set(profile.allowed_skills) | set(turn_grant_names or ())
            if names and not names.issubset(allowed):
                raise PermissionError('skill_not_bound')
            names = names or allowed
    kwargs = {'allowed_skill_names': names} if names else {}
    manifests = await crud_user_skills.get_active_user_skill_manifests(db, user_id, include_body=False, **kwargs)
    snapshot = await asyncio.to_thread(
        skill_catalog_index_service.get_snapshot, metadata=metadata, user_file_home=None,
        user_manifests=manifests.values(), **kwargs,
    )
    if for_model or isinstance(db, AsyncSession):
        raw_profile = (metadata or {}).get('processor_skills')
        bound_profile = ProcessorSkillProfile.model_validate(raw_profile) if raw_profile else None
        # Only an explicit per-Skill binding is the owner's own grant. An empty
        # allowlist ("all Skills") is not, so those Skills still need a bundle
        # pin or an exact revision grant.
        bound_names = (set(bound_profile.allowed_skills)
                       if bound_profile is not None and bound_profile.enabled and bound_profile.allowed_skills
                       else None)
        if turn_grant_names and bound_profile is not None and bound_profile.enabled:
            bound_names = set(bound_names or ()) | set(turn_grant_names)
        visible = await filter_library(
            db, user_id, snapshot.skills, for_model=for_model and not full_catalog, bound_names=bound_names,
        )
        if full_catalog:
            visible = {name: item for name, item in visible.items() if not item.disable_model_invocation}
        if len(visible) != len(snapshot.skills) or (for_model and snapshot.conflicts):
            from kait_os_main.core.skills.request_snapshot import body_excluded_skill_manifest_snapshot_fingerprint

            snapshot = replace(snapshot, skills=visible,
                               conflicts=tuple({'name': conflict['name']} for conflict in snapshot.conflicts)
                               if for_model else snapshot.conflicts,
                               fingerprint=body_excluded_skill_manifest_snapshot_fingerprint(visible))
    return snapshot, metadata
