"""Owner review only. No model call, package promotion, URL rendering or script execution."""
from __future__ import annotations

import asyncio
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.security.hashing import verify_password
from kait_os_main.core.skills.admission import (
    is_distribution_skill, review_source_id, reviewable, revision_of, validate_review_text,
)
from kait_os_main.core.skills.body_loader import SkillBodyLoadError, ensure_skill_body_loaded
from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot
from kait_os_main.core.skills.contracts import ProcessorSkillProfile, normalize_skill_name
from kait_os_main.core.skills.management import (
    SkillManagementError, list_quarantined_deposits, read_quarantined_skill_text,
)
from kait_os_main.core.skills.package_reader import SkillPackageReadError
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.skill_revision_grants import SkillRevisionGrant
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.system.rate_limiter import RateLimitConfig, RateLimiter

class _PrivateReviewRoute(APIRoute):
    """FastAPI's validation detail can include the entire rejected input."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def private_review(request: Request):
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(422, 'skill_review_input_invalid',
                                    headers={'Cache-Control': 'private, no-store'}) from None

        return private_review


router = APIRouter(redirect_slashes=False, route_class=_PrivateReviewRoute)
_reauth = RateLimiter(RateLimitConfig(requests_per_minute=6, requests_per_hour=40, burst_size=3))


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    allow: StrictBool
    owner_password: SecretStr | None = Field(None, repr=False, exclude=True)


async def _review(db, user_id, name, processor_id):
    try:
        name = normalize_skill_name(name)
        snapshot, metadata = await load_skill_discovery_snapshot(
            db=db, user_id=user_id, processor_id=processor_id, exact_name=name,
        )
    except ValueError as exc:
        raise HTTPException(404, 'skill_not_available') from exc
    skill = snapshot.skills.get(name)
    if skill is None:
        raise HTTPException(404, 'skill_not_available')
    revision = revision_of(skill)
    denied = dict(name=name, revision=revision, source_id='', state='blocked', body=None, bound=False)
    if not reviewable(skill, user_id):
        return denied, False
    try:
        current = await ensure_skill_body_loaded(skill, db=db, user_id=user_id)
        if revision_of(current) != revision:
            return denied, False
        identity = await asyncio.to_thread(review_source_id, current)
        validate_review_text(current.body or '')
        # Include the triggers that will reach the model, not just the body.
        triggers = current.model_dump(mode='json', exclude={
            'body', 'metadata', 'source_ref', 'source_kind', 'authorship', 'priority',
        }, exclude_none=True, exclude_defaults=True)
        preview = json.dumps(triggers, ensure_ascii=False, indent=2, sort_keys=True) + '\n\n' + current.body
        validate_review_text(preview)
    except (ValueError, OSError, SkillBodyLoadError, SkillPackageReadError):
        return denied, False
    bundled = is_distribution_skill(current)
    # A Skill the owner explicitly bound to this processor is admitted by that
    # binding, so it is already trusted here; the panel must not ask for a
    # second approval it would then have to keep in sync with the binding.
    bound = False
    raw_profile = (metadata or {}).get('processor_skills')
    if processor_id is not None and raw_profile:
        profile = ProcessorSkillProfile.model_validate(raw_profile)
        bound = bool(profile.enabled) and bool(profile.allowed_skills) and name in profile.allowed_skills
    granted = bundled or bound or await db.scalar(select(SkillRevisionGrant.source_id).where(
        SkillRevisionGrant.user_id == user_id, SkillRevisionGrant.source_id == identity,
        SkillRevisionGrant.revision == revision,
    )) is not None
    return dict(name=name, revision=revision, source_id=identity, body=preview,
                state='trusted' if granted else 'review', bundled=bundled, bound=bound), bundled


@router.get('/admission/{name}')
async def get_admission(name: str, response: Response, processor_id: UUID | None = None,
                        db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    detail, _ = await _review(db, current_user.user_id, name, processor_id)
    return detail


@router.post('/admission/{name}')
async def decide_admission(name: str, decision: Decision, response: Response, processor_id: UUID | None = None,
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    uid = current_user.user_id
    if decision.allow:
        if not decision.owner_password:
            raise HTTPException(422, 'skill_reauthentication_required')
        permitted, _ = await _reauth.check_rate_limit(str(uid))
        if not permitted:
            raise HTTPException(429, 'skill_reauthentication_limited')
        # This read also works for a detached/short auth projection.
        stored = await db.scalar(select(User.hashed_password).where(User.user_id == uid))
        if not stored or not await asyncio.to_thread(verify_password, decision.owner_password.get_secret_value(), stored):
            raise HTTPException(422, 'skill_reauthentication_required')
    detail, bundled = await _review(db, uid, name, processor_id)
    if bundled or detail.get('bound') or detail['state'] == 'blocked':
        raise HTTPException(409, 'skill_not_reviewable')
    if decision.revision != detail['revision'] or decision.source_id != detail['source_id']:
        raise HTTPException(409, 'skill_revision_changed')
    if decision.allow:
        if detail['state'] != 'trusted':
            db.add(SkillRevisionGrant(user_id=uid, revision=decision.revision, source_id=decision.source_id))
    else:
        await db.execute(delete(SkillRevisionGrant).where(
            SkillRevisionGrant.user_id == uid, SkillRevisionGrant.revision == decision.revision,
            SkillRevisionGrant.source_id == decision.source_id,
        ))
    await db.commit()
    return {'name': detail['name'], 'state': 'trusted' if decision.allow else 'review'}


@router.get('/quarantine/deposits')
async def quarantine_list(response: Response, current_user: User = Depends(get_current_active_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    try:
        payload = await asyncio.to_thread(list_quarantined_deposits, owner_id=str(current_user.user_id))
    except (SkillManagementError, OSError) as exc:
        raise HTTPException(409, 'skill_quarantine_unavailable') from exc
    return {'deposits': [{'deposit_id': d['deposit_id'], 'skills': [s['name'] for s in d['skills']]}
                         for d in payload['deposits']]}


@router.get('/quarantine/deposits/{deposit_id}/{name}')
async def quarantine_read(deposit_id: str, name: str, response: Response,
                          current_user: User = Depends(get_current_active_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    try:
        payload = await asyncio.to_thread(read_quarantined_skill_text, deposit_id,
                                          owner_id=str(current_user.user_id), skill_name=normalize_skill_name(name),
                                          file_path='SKILL.md', max_chars=200_000)
    except (ValueError, OSError, SkillManagementError) as exc:
        raise HTTPException(404, 'skill_deposit_unavailable') from exc
    return {key: payload[key] for key in ('sha256', 'text', 'truncated', 'execution_permitted')}
