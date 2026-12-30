from __future__ import annotations

import os
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.governance import crud_governance
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.governance import (
    GovernanceModeAssignmentCreate,
    GovernanceModeAssignmentRecord,
    GovernanceModeAssignmentUpdate,
    GovernanceModeDecisionRecord,
    GovernanceSessionAssignmentResponse,
    GovernanceSessionAssignmentUpsertRequest,
    GovernanceSessionRuntimeStatus,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _flag_default_true(name: str) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() in {'1', 'true', 'yes', 'on'}


def _runtime_status() -> GovernanceSessionRuntimeStatus:
    return GovernanceSessionRuntimeStatus(
        governance_bundle_enabled=True,
        evaluator_enabled=_flag_default_true('KAIT_ENABLE_GOVERNANCE_EVALUATOR'),
        audit_enabled=_flag_default_true('KAIT_ENABLE_GOVERNANCE_AUDIT'),
        synthetic_turn_enabled=_flag_default_true('KAIT_ENABLE_GOVERNANCE_SYNTHETIC_TURN'),
    )


async def _get_owned_session_or_404(*, db: AsyncSession, session_id: UUID, current_user: User):
    session = await crud_chat_session.get_session(db, session_id)
    if session is None or session.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Session not found.')
    return session


async def _build_session_assignment_response(
    *,
    db: AsyncSession,
    current_user: User,
    session_id: UUID,
) -> GovernanceSessionAssignmentResponse:
    session = await _get_owned_session_or_404(db=db, session_id=session_id, current_user=current_user)
    assignment = await crud_governance.get_assignment_for_scope_mode(
        db,
        user_id=current_user.user_id,
        scope_type='session',
        scope_id=session_id,
        mode_id='supervisor',
    )
    recent_rows = await crud_governance.list_recent_decisions(
        db,
        user_id=current_user.user_id,
        session_id=session_id,
        assignment_id=assignment.assignment_id if assignment is not None else None,
        mode_id='supervisor',
        limit=20,
    )
    assignment_record = GovernanceModeAssignmentRecord.model_validate(assignment) if assignment is not None else None
    decision_records = [GovernanceModeDecisionRecord.model_validate(row) for row in recent_rows]
    return GovernanceSessionAssignmentResponse(
        session_id=session.session_id,
        target_ai_instance_id=session.ai_instance_id,
        assignment=assignment_record,
        recent_decisions=decision_records,
        runtime_status=_runtime_status(),
    )


@router.get('/sessions/{session_id}', response_model=GovernanceSessionAssignmentResponse)
async def get_session_governance_assignment(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await _build_session_assignment_response(db=db, current_user=current_user, session_id=session_id)


@router.put('/sessions/{session_id}', response_model=GovernanceSessionAssignmentResponse)
async def upsert_session_governance_assignment(
    session_id: UUID,
    payload: GovernanceSessionAssignmentUpsertRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    session = await _get_owned_session_or_404(db=db, session_id=session_id, current_user=current_user)
    existing = await crud_governance.get_assignment_for_scope_mode(
        db,
        user_id=current_user.user_id,
        scope_type='session',
        scope_id=session_id,
        mode_id='supervisor',
    )

    supervisor_ai_id = payload.supervisor_ai_instance_id
    actor_config = None
    if supervisor_ai_id is not None:
        supervisor_ai = await crud_cognitive_architecture.get_ai_instance(
            db,
            supervisor_ai_id,
            user_id=current_user.user_id,
        )
        if supervisor_ai is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Supervisor AI instance not found.')
        if supervisor_ai.ai_instance_id == session.ai_instance_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='Supervisor AI must be different from the governed session AI.',
            )
        actor_config = {
            'mode': 'selected',
            'ai_instance_ids': [str(supervisor_ai.ai_instance_id)],
            'max_count': 1,
        }

    target_config = {
        'mode': 'selected',
        'ai_instance_ids': [str(session.ai_instance_id)],
    }

    if existing is None:
        if not payload.enabled:
            return await _build_session_assignment_response(db=db, current_user=current_user, session_id=session_id)
        create_kwargs = {
            'scope_type': 'session',
            'scope_id': session_id,
            'mode_id': 'supervisor',
            'enabled': True,
            'target_config': target_config,
            'actor_config': actor_config or {},
        }
        if payload.context_config is not None:
            create_kwargs['context_config'] = payload.context_config
        if payload.decision_config is not None:
            create_kwargs['decision_config'] = payload.decision_config
        if payload.guard_config is not None:
            create_kwargs['guard_config'] = payload.guard_config
        create_data = GovernanceModeAssignmentCreate(**create_kwargs)
        await crud_governance.create_assignment(db, user_id=current_user.user_id, data=create_data)
    else:
        update_kwargs = {
            'enabled': payload.enabled,
            'target_config': target_config,
        }
        if actor_config is not None:
            update_kwargs['actor_config'] = actor_config
        if payload.context_config is not None:
            update_kwargs['context_config'] = payload.context_config
        if payload.decision_config is not None:
            update_kwargs['decision_config'] = payload.decision_config
        if payload.guard_config is not None:
            update_kwargs['guard_config'] = payload.guard_config
        update_data = GovernanceModeAssignmentUpdate(**update_kwargs)
        await crud_governance.update_assignment(db, row=existing, data=update_data)

    await db.commit()
    return await _build_session_assignment_response(db=db, current_user=current_user, session_id=session_id)


@router.delete('/sessions/{session_id}', response_model=GovernanceSessionAssignmentResponse)
async def disable_session_governance_assignment(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    await _get_owned_session_or_404(db=db, session_id=session_id, current_user=current_user)
    existing = await crud_governance.get_assignment_for_scope_mode(
        db,
        user_id=current_user.user_id,
        scope_type='session',
        scope_id=session_id,
        mode_id='supervisor',
    )
    if existing is not None and existing.enabled:
        await crud_governance.update_assignment(
            db,
            row=existing,
            data=GovernanceModeAssignmentUpdate(enabled=False),
        )
        await db.commit()
    return await _build_session_assignment_response(db=db, current_user=current_user, session_id=session_id)
