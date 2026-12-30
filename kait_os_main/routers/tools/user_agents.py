"""Owner approval surface for subagent types.

The registry could already discover agent types and the runtime could already
refuse unapproved ones, but nothing could *approve* one: ``allowed_fork_agents``
had readers and no writer, so the surface was permanently closed. This router is
that writer.

Route split mirrors ``user_skills``: a read-only roster to choose from, plus
binding writes scoped to one ProcessorUnit.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.agents.contracts import ProcessorAgentProfile
from kait_os_main.core.agents.file_sources import load_agent_definitions
from kait_os_main.core.agents.resolver import allow_list_admits, resolve_agent_types
from kait_os_main.crud.user import crud_user_agents
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_agents import (
    AvailableAgentType,
    AvailableAgentTypeList,
    ProcessorAgentBulkBindingRequest,
    ProcessorAgentProfileRequest,
    ProcessorAgentProfileResponse,
    ProcessorAgentSurfaceRequest,
)
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.user_agents")
router = APIRouter(prefix="/user/agents", redirect_slashes=False)


"""Approval annotation is delegated to `allow_list_admits`, never re-derived here.

An earlier version expanded a qualified `project:reviewer` into a bare `reviewer`
so the roster could match by name. That inverted what qualification means: the
roster reported Approved for a `user`-sourced winner the runtime then refused with
`fork_agent_not_allowed`. The owner-facing flag and the admission decision must
come from one predicate.
"""


@router.get("/available", response_model=AvailableAgentTypeList)
async def list_available_agent_types(
    project_root: str | None = None,
    processor_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List discoverable agent types, optionally annotated for one processor.

    Discovery is a bounded filesystem walk, so it runs off the event loop.
    """
    metadata = {"project_root": project_root} if project_root else None
    registry = await asyncio.to_thread(
        lambda: resolve_agent_types(load_agent_definitions(metadata=metadata))
    )

    approved_list: list[str] = []
    if processor_id is not None:
        stored = await crud_user_agents.get_processor_agent_profile(
            db, user_id=current_user.user_id, processor_id=processor_id
        )
        if stored is None:
            raise HTTPException(status_code=404, detail="Processor not found")
        approved_list = list(
            ProcessorAgentProfile.model_validate(stored["agents"]).allowed_fork_agents
        )

    rows: list[AvailableAgentType] = []
    sources: dict[str, int] = {}
    for name, definition in registry.agents.items():
        source_kind = str(definition.source_kind)
        sources[source_kind] = sources.get(source_kind, 0) + 1
        rows.append(
            AvailableAgentType(
                name=name,
                description=definition.description,
                source_kind=source_kind,
                source_ref=definition.source_ref,
                # `tools` omitted in the definition means "inherit the parent's
                # tools" (None), which is different from an explicit empty list.
                tools=definition.declared_tools,
                inherits_parent_tools=definition.inherits_parent_tools,
                model=definition.model,
                effort=definition.effort,
                approved=allow_list_admits(definition, approved_list),
            )
        )
    rows.sort(key=lambda item: (item.source_kind, item.name))

    return AvailableAgentTypeList(
        agent_types=rows,
        total=len(rows),
        approved=sum(1 for item in rows if item.approved),
        sources=sources,
        conflicts=[conflict.name for conflict in registry.conflicts],
        rejected_sources=[rejection.source_kind for rejection in registry.rejected],
    )


@router.get("/processors/{processor_id}/profile", response_model=ProcessorAgentProfileResponse)
async def get_processor_agent_profile(
    processor_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    result = await crud_user_agents.get_processor_agent_profile(
        db, user_id=current_user.user_id, processor_id=processor_id
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Processor not found")
    return result


@router.put("/processors/{processor_id}/profile", response_model=ProcessorAgentProfileResponse)
async def replace_processor_agent_profile(
    processor_id: UUID,
    payload: ProcessorAgentProfileRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    result = await crud_user_agents.replace_processor_agent_profile(
        db,
        user_id=current_user.user_id,
        processor_id=processor_id,
        profile=payload.agents,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Processor not found")
    await db.commit()
    return result


@router.post("/processors/{processor_id}/surface", response_model=ProcessorAgentProfileResponse)
async def set_processor_agent_surface(
    processor_id: UUID,
    payload: ProcessorAgentSurfaceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Turn the surface on or off. The approval roster is left untouched."""
    result = await crud_user_agents.set_processor_agent_surface(
        db,
        user_id=current_user.user_id,
        processor_id=processor_id,
        enabled=payload.enabled,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Processor not found")
    await db.commit()
    return result


@router.post("/processors/{processor_id}/bindings/bulk")
async def set_processor_agent_bindings_bulk(
    processor_id: UUID,
    payload: ProcessorAgentBulkBindingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        result = await crud_user_agents.set_processor_agent_bindings_bulk(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            agent_types=payload.agent_types,
            mode=payload.mode,
            enable_surface=payload.enable_surface,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Processor not found")
    await db.commit()
    return {"success": True, **result}


@router.post("/{agent_type}/processors/{processor_id}/binding")
async def set_processor_agent_binding(
    agent_type: str,
    processor_id: UUID,
    enabled: bool = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Approve or revoke one type. ``agent_type`` may be ``name`` or ``source:name``."""
    try:
        result = await crud_user_agents.set_processor_agent_binding(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            agent_type=agent_type,
            enabled=enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Processor not found")
    await db.commit()
    return {"success": True, **result}
