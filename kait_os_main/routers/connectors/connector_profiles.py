"""Connector Profile management and effective-preview API.

Connector Profiles are user-owned, secret-free revisioned configuration assets.
Every mutation uses one router-owned transaction; the application service only
flushes and never commits or decrypts ConnectorInstance credentials.
"""

from __future__ import annotations

from typing import NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.connector_profile import (
    AIConnectorProfileAssignment,
    ConnectorProfile,
    ConnectorProfileRevision,
    ConnectorUseSiteOverride,
)
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.connectors import (
    ConnectorConnectionBindingListResponse,
    ConnectorConnectionBindingRequest,
    ConnectorConnectionBindingResponse,
    ConnectorProfileAssignmentRequest,
    ConnectorProfileAssignmentResponse,
    ConnectorProfileCreateRequest,
    ConnectorProfileCreateResponse,
    ConnectorProfileDetailResponse,
    ConnectorProfileEffectivePreviewRequest,
    ConnectorProfileEffectivePreviewResponse,
    ConnectorProfileListResponse,
    ConnectorProfileMetadataUpdateRequest,
    ConnectorProfilePortablePayload,
    ConnectorProfileRevisionCreateRequest,
    ConnectorProfileRevisionResponse,
    ConnectorProfileSummaryResponse,
    ConnectorUseSiteOverrideListResponse,
    ConnectorUseSiteOverrideResponse,
    ConnectorUseSiteOverrideUpsertRequest,
)
from kait_os_main.services.connector_profiles.contracts import ConnectorProfileValidationError
from kait_os_main.services.connector_profiles.resolver import resolve_effective_preview
from kait_os_main.services.connector_profiles.service import (
    ConnectorProfileServiceError,
    connector_profile_service,
)
from kait_os_main.services.system.authn import get_current_user

router = APIRouter(prefix="/connectors/profiles")


def _detail(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _raise_service_error(exc: ConnectorProfileServiceError) -> NoReturn:
    raise HTTPException(
        status_code=exc.status_code,
        detail=_detail(exc.code, str(exc)),
    ) from exc


def _raise_validation_error(exc: ConnectorProfileValidationError) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=_detail(exc.code, str(exc)),
    ) from exc


def _raise_integrity_error(exc: IntegrityError) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=_detail(
            "connector_profile_conflict",
            "Connector Profile state changed concurrently; refresh and retry",
        ),
    ) from exc


def _revision_response(revision: ConnectorProfileRevision) -> ConnectorProfileRevisionResponse:
    return ConnectorProfileRevisionResponse.model_validate(revision)


def _summary_response(
    profile: ConnectorProfile,
    latest: ConnectorProfileRevision | None,
) -> ConnectorProfileSummaryResponse:
    return ConnectorProfileSummaryResponse(
        profile_id=profile.profile_id,
        name=profile.name,
        description=profile.description,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
        latest_revision_id=latest.revision_id if latest is not None else None,
        latest_revision_number=latest.revision_number if latest is not None else None,
        latest_content_hash=latest.content_hash if latest is not None else None,
    )


async def _latest_revision(
    db: AsyncSession,
    *,
    user_id: UUID,
    profile_id: UUID,
) -> ConnectorProfileRevision | None:
    revisions = await connector_profile_service.list_revisions(
        db,
        user_id=user_id,
        profile_id=profile_id,
    )
    return revisions[0] if revisions else None


def _assignment_response(
    assignment: AIConnectorProfileAssignment,
    resolved: ConnectorProfileRevision | None,
) -> ConnectorProfileAssignmentResponse:
    return ConnectorProfileAssignmentResponse(
        assignment_id=assignment.assignment_id,
        user_id=assignment.user_id,
        ai_instance_id=assignment.ai_instance_id,
        profile_id=assignment.profile_id,
        tracking_mode=assignment.tracking_mode,
        pinned_revision_id=assignment.pinned_revision_id,
        resolved_revision_id=resolved.revision_id if resolved is not None else None,
        resolved_revision_number=resolved.revision_number if resolved is not None else None,
        created_at=assignment.created_at,
        updated_at=assignment.updated_at,
    )


@router.post(
    "",
    response_model=ConnectorProfileCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_connector_profile(
    payload: ConnectorProfileCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileCreateResponse:
    try:
        profile, revision = await connector_profile_service.create_profile(
            db,
            user_id=current_user.user_id,
            name=payload.name,
            description=payload.description,
            entries=payload.entries,
        )
        await db.commit()
        return ConnectorProfileCreateResponse(
            profile=_summary_response(profile, revision),
            revision=_revision_response(revision),
        )
    except ConnectorProfileValidationError as exc:
        await db.rollback()
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.get("", response_model=ConnectorProfileListResponse)
async def list_connector_profiles(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileListResponse:
    profiles = await connector_profile_service.list_profiles(db, user_id=current_user.user_id)
    summaries: list[ConnectorProfileSummaryResponse] = []
    for profile in profiles:
        summaries.append(
            _summary_response(
                profile,
                await _latest_revision(
                    db,
                    user_id=current_user.user_id,
                    profile_id=profile.profile_id,
                ),
            )
        )
    return ConnectorProfileListResponse(profiles=summaries)


@router.post(
    "/import",
    response_model=ConnectorProfileCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_connector_profile(
    payload: ConnectorProfilePortablePayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileCreateResponse:
    try:
        profile, revision = await connector_profile_service.import_profile(
            db,
            user_id=current_user.user_id,
            payload=payload.model_dump(mode="json"),
        )
        await db.commit()
        return ConnectorProfileCreateResponse(
            profile=_summary_response(profile, revision),
            revision=_revision_response(revision),
        )
    except ConnectorProfileValidationError as exc:
        await db.rollback()
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.post(
    "/effective-preview",
    response_model=ConnectorProfileEffectivePreviewResponse,
)
async def preview_effective_connector_profile(
    payload: ConnectorProfileEffectivePreviewRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileEffectivePreviewResponse:
    try:
        result = await resolve_effective_preview(
            db,
            user_id=current_user.user_id,
            ai_instance_id=payload.ai_instance_id,
            processor_id=payload.processor_id,
            node_id=payload.node_id,
            request_entries=payload.request_entries,
            connector_ids=payload.connector_ids,
        )
        return ConnectorProfileEffectivePreviewResponse.model_validate(result)
    except ConnectorProfileValidationError as exc:
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.get("/{profile_id}", response_model=ConnectorProfileDetailResponse)
async def get_connector_profile(
    profile_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileDetailResponse:
    try:
        profile = await connector_profile_service.get_profile(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
        )
        revisions = await connector_profile_service.list_revisions(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
        )
        latest = revisions[0] if revisions else None
        return ConnectorProfileDetailResponse(
            **_summary_response(profile, latest).model_dump(),
            revisions=[_revision_response(item) for item in revisions],
        )
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.patch("/{profile_id}", response_model=ConnectorProfileSummaryResponse)
async def update_connector_profile_metadata(
    profile_id: UUID,
    payload: ConnectorProfileMetadataUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileSummaryResponse:
    try:
        profile = await connector_profile_service.update_profile_metadata(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
            name=payload.name,
            description=payload.description,
            description_is_set="description" in payload.model_fields_set,
        )
        latest = await _latest_revision(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
        )
        await db.commit()
        return _summary_response(profile, latest)
    except ConnectorProfileValidationError as exc:
        await db.rollback()
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connector_profile(
    profile_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    try:
        await connector_profile_service.delete_profile(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
        )
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.get(
    "/{profile_id}/revisions",
    response_model=list[ConnectorProfileRevisionResponse],
)
async def list_connector_profile_revisions(
    profile_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConnectorProfileRevisionResponse]:
    try:
        revisions = await connector_profile_service.list_revisions(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
        )
        return [_revision_response(item) for item in revisions]
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.post(
    "/{profile_id}/revisions",
    response_model=ConnectorProfileRevisionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_connector_profile_revision(
    profile_id: UUID,
    payload: ConnectorProfileRevisionCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileRevisionResponse:
    try:
        revision = await connector_profile_service.create_revision(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
            entries=payload.entries,
        )
        await db.commit()
        return _revision_response(revision)
    except ConnectorProfileValidationError as exc:
        await db.rollback()
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.get("/{profile_id}/export", response_model=ConnectorProfilePortablePayload)
async def export_connector_profile(
    profile_id: UUID,
    revision_id: UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfilePortablePayload:
    try:
        payload = await connector_profile_service.export_profile(
            db,
            user_id=current_user.user_id,
            profile_id=profile_id,
            revision_id=revision_id,
        )
        return ConnectorProfilePortablePayload.model_validate(payload)
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.get(
    "/ai/{ai_instance_id}/assignment",
    response_model=ConnectorProfileAssignmentResponse | None,
)
async def get_ai_connector_profile_assignment(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileAssignmentResponse | None:
    try:
        assignment = await connector_profile_service.get_profile_assignment(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        if assignment is None:
            return None
        resolved = await connector_profile_service.resolve_profile_revision(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        return _assignment_response(assignment, resolved)
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.put(
    "/ai/{ai_instance_id}/assignment",
    response_model=ConnectorProfileAssignmentResponse,
)
async def assign_ai_connector_profile(
    ai_instance_id: UUID,
    payload: ConnectorProfileAssignmentRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorProfileAssignmentResponse:
    try:
        assignment = await connector_profile_service.assign_profile(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            profile_id=payload.profile_id,
            tracking_mode=payload.tracking_mode,
            pinned_revision_id=payload.pinned_revision_id,
        )
        resolved = await connector_profile_service.resolve_profile_revision(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        await db.commit()
        return _assignment_response(assignment, resolved)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.delete("/ai/{ai_instance_id}/assignment", status_code=status.HTTP_204_NO_CONTENT)
async def remove_ai_connector_profile_assignment(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    try:
        await connector_profile_service.remove_profile_assignment(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)


@router.get(
    "/ai/{ai_instance_id}/connections",
    response_model=ConnectorConnectionBindingListResponse,
)
async def list_ai_connector_connection_bindings(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorConnectionBindingListResponse:
    try:
        bindings = await connector_profile_service.list_connection_bindings(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        return ConnectorConnectionBindingListResponse(
            bindings=[ConnectorConnectionBindingResponse.model_validate(item) for item in bindings]
        )
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.put(
    "/ai/{ai_instance_id}/connections/{connector_id}",
    response_model=ConnectorConnectionBindingResponse,
)
async def bind_ai_connector_connection(
    ai_instance_id: UUID,
    connector_id: str,
    payload: ConnectorConnectionBindingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorConnectionBindingResponse:
    try:
        binding = await connector_profile_service.bind_connection(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            connector_id=connector_id,
            connector_instance_id=payload.connector_instance_id,
        )
        await db.commit()
        return ConnectorConnectionBindingResponse.model_validate(binding)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.delete(
    "/ai/{ai_instance_id}/connections/{connector_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_ai_connector_connection_binding(
    ai_instance_id: UUID,
    connector_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    await connector_profile_service.remove_connection_binding(
        db,
        user_id=current_user.user_id,
        ai_instance_id=ai_instance_id,
        connector_id=connector_id,
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/ai/{ai_instance_id}/overrides",
    response_model=ConnectorUseSiteOverrideListResponse,
)
async def list_ai_connector_use_site_overrides(
    ai_instance_id: UUID,
    processor_id: UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorUseSiteOverrideListResponse:
    try:
        overrides = await connector_profile_service.list_use_site_overrides(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            processor_id=processor_id,
        )
        return ConnectorUseSiteOverrideListResponse(
            overrides=[ConnectorUseSiteOverrideResponse.model_validate(item) for item in overrides]
        )
    except ConnectorProfileServiceError as exc:
        _raise_service_error(exc)


@router.put(
    "/ai/{ai_instance_id}/overrides",
    response_model=ConnectorUseSiteOverrideResponse,
)
async def upsert_ai_connector_use_site_override(
    ai_instance_id: UUID,
    payload: ConnectorUseSiteOverrideUpsertRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConnectorUseSiteOverrideResponse:
    try:
        override = await connector_profile_service.upsert_use_site_override(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            processor_id=payload.processor_id,
            scope_type=payload.scope_type,
            scope_key=payload.scope_key,
            connector_id=payload.connector_id,
            configs=payload.configs,
        )
        await db.commit()
        return ConnectorUseSiteOverrideResponse.model_validate(override)
    except ConnectorProfileValidationError as exc:
        await db.rollback()
        _raise_validation_error(exc)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
    except IntegrityError as exc:
        await db.rollback()
        _raise_integrity_error(exc)


@router.delete(
    "/ai/{ai_instance_id}/overrides/{override_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_ai_connector_use_site_override(
    ai_instance_id: UUID,
    override_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    try:
        # Verify the AI owner before deleting an override by row identity.
        await connector_profile_service.get_profile_assignment(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
        )
        override = await db.get(ConnectorUseSiteOverride, override_id)
        if override is None or override.user_id != current_user.user_id or override.ai_instance_id != ai_instance_id:
            raise ConnectorProfileServiceError(
                "override_not_found",
                "Connector use-site override was not found",
                status_code=404,
            )
        await connector_profile_service.remove_use_site_override(
            db,
            user_id=current_user.user_id,
            override_id=override_id,
        )
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ConnectorProfileServiceError as exc:
        await db.rollback()
        _raise_service_error(exc)
