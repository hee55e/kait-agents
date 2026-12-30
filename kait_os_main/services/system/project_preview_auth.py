"""Preview credentials are accepted only by the preview listener."""

import os
import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.security.hashing import get_password_hash, verify_password
from kait_os_main.crud.auth import crud_user
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.system.projects import get_current_active_user, router

from kait_os_main.services.system import project_access


class PreviewEnrollment(BaseModel):
    code: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=12, max_length=72)


_AUDIENCE = 'kait-project-preview'


def create_preview_api():
    secret = os.environ.get('KAIT_PROJECT_PREVIEW_SIGNING_KEY', '')
    from kait_os_main.core.config import Config

    if len(secret.encode()) < 32 or secret == Config.SECRET_KEY:
        raise RuntimeError('Configure a separate random project preview signing key')
    recipients = frozenset(UUID(value.strip()) for value in os.environ['KAIT_PROJECT_PREVIEW_ACCOUNT_IDS'].split(',') if value.strip())
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    bearer = OAuth2PasswordBearer(tokenUrl='/api/v1/auth/login')
    db_dependency = Annotated[AsyncSession, Depends(get_db)]
    token_dependency = Annotated[str, Depends(bearer)]
    form_dependency = Annotated[OAuth2PasswordRequestForm, Depends()]

    def denied():
        return HTTPException(401, 'Invalid preview credentials', headers={'Cache-Control': 'no-store', 'WWW-Authenticate': 'Bearer'})

    async def active_actor(token: token_dependency, db: db_dependency):
        try:
            claims = jwt.decode(token, secret, algorithms=['HS256'], audience=_AUDIENCE,
                                options={'require_exp': True, 'require_aud': True, 'require_sub': True})
            actor_id = UUID(claims['sub'])
        except (JWTError, ValueError, TypeError):
            raise denied() from None
        if actor_id not in recipients:
            raise denied()
        actor = await db.get(User, actor_id)
        if actor is None or not actor.is_active:
            raise denied()
        return actor

    @app.post('/api/v1/auth/login')
    async def login(form: form_dependency, db: db_dependency, response: Response):
        if not recipients:
            raise denied()
        actor = await crud_user.get_user_by_email(db, email=form.username)
        if actor is None or actor.user_id not in recipients or not actor.is_active or not verify_password(form.password, actor.hashed_password):
            raise denied()
        token = jwt.encode({'sub': str(actor.user_id), 'aud': _AUDIENCE,
                            'exp': datetime.now(UTC) + timedelta(minutes=30)}, secret, algorithm='HS256')
        response.headers['Cache-Control'] = 'no-store'
        return {'access_token': token, 'token_type': 'bearer'}

    @app.post('/api/v1/auth/enroll', status_code=201)
    async def enroll(payload: PreviewEnrollment, db: db_dependency, response: Response):
        digest = os.environ.get('KAIT_PROJECT_PREVIEW_INVITE_DIGEST', '')
        if not digest or not hmac.compare_digest(digest, hashlib.sha256(payload.code.encode()).hexdigest()):
            raise denied()
        expires = datetime.fromisoformat(os.environ['KAIT_PROJECT_PREVIEW_INVITE_EXPIRES'])
        if datetime.now(UTC) >= expires or len(payload.password.encode()) > 72:
            raise denied()
        actor_id = UUID(os.environ['KAIT_PROJECT_PREVIEW_INVITEE_ID'])
        owner_id = UUID(os.environ['KAIT_PROJECT_PREVIEW_OWNER_ID'])
        project_id = UUID(os.environ['KAIT_PROJECT_PREVIEW_INVITE_PROJECT'])
        email = os.environ['KAIT_PROJECT_PREVIEW_INVITEE_EMAIL']
        if actor_id not in recipients or actor_id == owner_id:
            raise denied()
        if await db.get(User, actor_id) is not None or await crud_user.get_user_by_email(db, email=email) is not None:
            raise denied()
        from starlette.concurrency import run_in_threadpool
        hashed = await run_in_threadpool(get_password_hash, payload.password)
        try:
            db.add(User(user_id=actor_id, email=email, hashed_password=hashed, is_active=True, is_admin=False))
            await db.flush()
            await project_access.invite_member(db, project_id=project_id, actor_id=owner_id,
                                               invitee_id=actor_id, role=project_access.ProjectRole.MANAGER)
            await db.commit()
        except (IntegrityError, project_access.ProjectAccessDenied, project_access.ProjectAccessConflict):
            await db.rollback()
            raise denied() from None
        response.headers['Cache-Control'] = 'no-store'
        return {'username': email}

    @app.get('/api/v1/auth/me')
    async def me(actor: Annotated[User, Depends(active_actor)], response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return {'user_id': actor.user_id}

    app.dependency_overrides[get_current_active_user] = active_actor
    app.include_router(router, prefix='/api/v1/projects')
    return app
