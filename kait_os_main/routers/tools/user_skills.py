from __future__ import annotations

import hashlib
import json
from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.body_loader import SkillBodyLoadError, ensure_skill_body_loaded
from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot
from kait_os_main.core.skills import icons as skill_icons
from kait_os_main.core.skills.taxonomy import (
    TAXONOMY_VERSION, filter_skill_manifests, skill_work_domains, work_domain_facets,
)
from kait_os_main.core.skills.contracts import (
    DEFAULT_SKILL_CATEGORY,
    SkillActorKind,
    SkillCreationOrigin,
    normalize_skill_category,
    normalize_skill_name,
    normalize_skill_tags,
)
from kait_os_main.core.skills.package_reader import (
    SKILL_PACKAGE_MAX_DEPTH,
    SKILL_PACKAGE_MAX_ENTRIES,
    SKILL_PACKAGE_TEXT_MAX_BYTES,
    SkillPackagePathError,
    SkillPackageReadError,
    SkillPackageSecurityError,
    is_file_backed_skill,
    list_physical_skill_package,
    normalize_package_relative_path,
    read_physical_skill_package_file,
    resolve_physical_skill_package,
    virtual_skill_file_entry,
    virtual_skill_file_read,
    virtual_skill_markdown,
)
from kait_os_main.crud.user import crud_skill_favorites, crud_user_skills
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_skills import (
    AvailableSkill,
    AvailableSkillCategoryGroup,
    AvailableSkillCreatorGroup,
    AvailableSkillList,
    AvailableSkillPackage,
    AvailableSkillPackageFile,
    ProcessorSkillBulkBindingRequest,
    SkillFavorites,
    SkillFavoriteUpdate,
    UserSkill,
    UserSkillCreate,
    UserSkillList,
    UserSkillUpdate,
)
from kait_os_main.routers.tools.skill_admission import router as admission_router
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.user_skills")
router = APIRouter(prefix="/user/skills", redirect_slashes=False)
router.include_router(admission_router)


@router.get("/favorites", response_model=SkillFavorites)
async def get_skill_favorites(
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Read user-wide favorites, including stale names for easy removal."""
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return SkillFavorites(skill_names=await crud_skill_favorites.get_skill_favorites(db, current_user.user_id))
    except crud_skill_favorites.SkillFavoritesUserMissing as exc:
        raise HTTPException(status_code=404, detail="Account not found") from exc


@router.put("/favorites/{skill_name}", response_model=SkillFavorites)
async def put_skill_favorite(
    skill_name: str,
    payload: SkillFavoriteUpdate,
    response: Response,
    project_root: str | None = None,
    processor_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Set one account preference; never bind/activate a Skill or grant tools."""
    response.headers["Cache-Control"] = "private, no-store"
    try:
        name = normalize_skill_name(skill_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload.favorite:
        # Same resolved user-visible catalog/workspace policy as GET /available.
        # A processor selects discovery context only, never preference ownership.
        try:
            snapshot, _ = await load_skill_discovery_snapshot(
                db=db, user_id=current_user.user_id, processor_id=processor_id,
                project_root=project_root, strict_processor=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if name not in snapshot.skills:
            raise HTTPException(status_code=404, detail="Skill not found in the visible catalog")
    try:
        names = await crud_skill_favorites.set_skill_favorite(db, current_user.user_id, name, payload.favorite)
        await db.commit()
        return SkillFavorites(skill_names=names)
    except crud_skill_favorites.SkillFavoritesConflict as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Favorites changed concurrently; retry the request") from exc
    except crud_skill_favorites.SkillFavoritesUserMissing as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail="Account not found") from exc
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to update Skill favorites", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update Skill favorites") from exc


@router.post("", response_model=UserSkill)
@router.post("/", response_model=UserSkill, include_in_schema=False)
async def create_user_skill(
    skill_data: UserSkillCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        skill = await crud_user_skills.create_user_skill(
            db,
            current_user.user_id,
            skill_data,
            creation_origin=SkillCreationOrigin.OWNER_USER_AUTHORED,
            creator_actor_kind=SkillActorKind.OWNER_USER,
            creator_display_name=(
                getattr(current_user, "full_name", None)
                or getattr(current_user, "username", None)
                or "Account owner"
            ),
            authorship_verified=True,
        )
        await db.commit()
        return skill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to create user skill: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create user skill")


@router.get("", response_model=UserSkillList)
@router.get("/", response_model=UserSkillList, include_in_schema=False)
async def list_user_skills(
    category: str | None = None,
    is_active: bool = True,
    creator_ai_id: UUID | None = None,
    creation_origin: SkillCreationOrigin | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    skills = await crud_user_skills.get_user_skills(
        db,
        current_user.user_id,
        category=category,
        is_active=is_active,
        creator_ai_id=creator_ai_id,
        creation_origin=creation_origin,
    )
    skill_schemas = [UserSkill.model_validate(skill) for skill in skills]
    return UserSkillList(skills=skill_schemas, total=len(skill_schemas))


def _manifest_category(manifest) -> str:
    raw = manifest.category or (manifest.metadata or {}).get("category") or DEFAULT_SKILL_CATEGORY
    return normalize_skill_category(raw) or DEFAULT_SKILL_CATEGORY


def _manifest_tags(manifest) -> list[str]:
    return normalize_skill_tags(manifest.tags or (manifest.metadata or {}).get("tags") or [])


async def _safe_icon_map(db, user_id, *, names: list[str] | None = None) -> dict[str, str]:
    """Read account-scoped Skill icons without letting them break the catalog.

    Icons are presentation metadata: a missing table, an unmigrated database or
    any lookup failure must degrade to the default glyph, never fail the Skill
    catalog or a Skill detail read.
    """
    try:
        return await skill_icons.icon_map(db, user_id, names=names)
    except Exception:  # noqa: BLE001 - presentation lookup must never block the catalog
        logger.warning("Skill icon lookup failed; falling back to default glyphs", exc_info=True)
        return {}


def _available_skill_from_manifest(manifest, *, include_body: bool = False, icon_url: str | None = None) -> AvailableSkill:
    return AvailableSkill(
        name=manifest.name,
        display_name=manifest.display_name or manifest.name,
        description=manifest.description,
        when_to_use=manifest.when_to_use,
        source_kind=str(manifest.source_kind),
        source_ref=manifest.source_ref,
        icon_url=icon_url,
        frontmatter={
            "description": manifest.description,
            "when_to_use": manifest.when_to_use,
            "allowed-tools": list(manifest.allowed_tools or []),
            "argument-hint": manifest.argument_hint,
            "arguments": list(manifest.arguments or []),
            "context": manifest.context,
            "version": manifest.version,
            "license": manifest.license,
            "compatibility": manifest.compatibility,
            "metadata": dict(manifest.standard_metadata or {}),
            "category": _manifest_category(manifest),
            "tags": _manifest_tags(manifest),
            "usage_examples": [item.model_dump() for item in manifest.usage_examples],
        },
        body=manifest.body if include_body else None,
        mode=str(manifest.context) if manifest.context else None,
        argument_hint=manifest.argument_hint,
        arguments=list(manifest.arguments or []),
        version=manifest.version,
        category=_manifest_category(manifest),
        tags=_manifest_tags(manifest),
        usage_examples=manifest.usage_examples,
        authorship=manifest.authorship,
        work_domains=skill_work_domains(manifest),
    )


def _creator_filter_key(skill: AvailableSkill) -> str:
    creator = skill.authorship.creator
    if creator.kind == SkillActorKind.AI.value and creator.id:
        return f"ai:{creator.id}"
    return f"{creator.kind}:name:{creator.display_name.strip().casefold()}"


def _available_skill_creator_groups(skills: list[AvailableSkill]) -> list[AvailableSkillCreatorGroup]:
    grouped: dict[str, dict[str, object]] = {}
    for skill in skills:
        creator = skill.authorship.creator
        key = _creator_filter_key(skill)
        entry = grouped.setdefault(
            key,
            {
                "display_name": creator.display_name,
                "kind": creator.kind,
                "skill_names": [],
            },
        )
        entry["skill_names"].append(skill.name)
    return [
        AvailableSkillCreatorGroup(
            key=key,
            display_name=str(value["display_name"]),
            kind=str(value["kind"]),
            skill_names=list(value["skill_names"]),
            total=len(value["skill_names"]),
        )
        for key, value in sorted(
            grouped.items(),
            key=lambda item: (
                item[1]["kind"] == SkillActorKind.UNKNOWN.value,
                str(item[1]["display_name"]).casefold(),
                item[0],
            ),
        )
    ]


def _available_skill_category_groups(skills: list[AvailableSkill]) -> list[AvailableSkillCategoryGroup]:
    grouped: dict[str, list[str]] = {}
    for skill in skills:
        category = skill.category or DEFAULT_SKILL_CATEGORY
        grouped.setdefault(category, []).append(skill.name)
    return [
        AvailableSkillCategoryGroup(category=category, skill_names=names, total=len(names))
        for category, names in sorted(grouped.items(), key=lambda item: item[0])
    ]


@router.get("/available", response_model=AvailableSkillList, responses={304: {"description": "Not Modified"}})
async def list_available_skills(
    response: Response,
    project_root: str | None = None,
    processor_id: UUID | None = None,
    category: str | None = None,
    tag: str | None = None,
    creator_ai_id: UUID | None = None,
    creation_origin: SkillCreationOrigin | None = None,
    group_by: str | None = None,
    work_domain: str | None = None,
    query: str | None = None,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List resolved Skills from the incremental Studio catalog index."""
    started = perf_counter()
    try:
        snapshot, metadata = await load_skill_discovery_snapshot(
            db=db, user_id=current_user.user_id, processor_id=processor_id, project_root=project_root,
            strict_processor=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    duration_ms = (perf_counter() - started) * 1000
    # Validator identifies the representation, not only the underlying catalog.
    # Sharing an ETag between filters could incorrectly serve a previous result.
    try:
        filtered_manifests = filter_skill_manifests(snapshot.skills.values(), query=query,
                                                   work_domain=work_domain, category=category, tag=tag)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Icons are account presentation metadata, not manifest truth: they are
    # read separately so the request-snapshot fingerprint stays untouched.
    # Their digest joins the ETag so an icon edit invalidates a cached 304.
    icons = await _safe_icon_map(db, current_user.user_id)
    icon_digest = hashlib.sha256(
        json.dumps(sorted(icons.items()), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    representation = json.dumps([snapshot.fingerprint, TAXONOMY_VERSION, work_domain, query,
                                 category, tag, str(creator_ai_id), str(creation_origin), group_by,
                                 icon_digest])
    etag = '"' + hashlib.sha256(representation.encode()).hexdigest() + '"'
    response.headers["ETag"] = etag
    response.headers["Server-Timing"] = f"skill_catalog;dur={duration_ms:.2f}"
    response.headers["X-Skill-Catalog-Fingerprint"] = snapshot.fingerprint
    response.headers["X-Skill-Catalog-Index-Hits"] = str(snapshot.cache_hits)
    response.headers["X-Skill-Catalog-Index-Misses"] = str(snapshot.cache_misses)
    if if_none_match and etag in {item.strip() for item in if_none_match.split(",")}:
        logger.info(
            "Skill catalog not modified user=%s files=%s hits=%s misses=%s duration_ms=%.2f",
            current_user.user_id,
            snapshot.file_count,
            snapshot.cache_hits,
            snapshot.cache_misses,
            duration_ms,
        )
        return Response(
            status_code=304,
            headers={
                "ETag": etag,
                "Server-Timing": f"skill_catalog;dur={duration_ms:.2f}",
                "X-Skill-Catalog-Fingerprint": snapshot.fingerprint,
                "X-Skill-Catalog-Index-Hits": str(snapshot.cache_hits),
                "X-Skill-Catalog-Index-Misses": str(snapshot.cache_misses),
            },
        )

    skills = [_available_skill_from_manifest(item, icon_url=icons.get(item.name)) for item in filtered_manifests]
    if creator_ai_id is not None:
        skills = [
            item
            for item in skills
            if item.authorship.verified
            and item.authorship.creator.kind == SkillActorKind.AI.value
            and item.authorship.creator.id == str(creator_ai_id)
        ]
    if creation_origin is not None:
        skills = [item for item in skills if item.authorship.creation_origin == creation_origin.value]
    if not query:
        skills.sort(key=lambda item: (item.category or DEFAULT_SKILL_CATEGORY, item.source_kind, item.display_name or item.name))
    sources: dict[str, int] = {}
    categories: dict[str, int] = {}
    for item in skills:
        sources[item.source_kind] = sources.get(item.source_kind, 0) + 1
        category_key = item.category or DEFAULT_SKILL_CATEGORY
        categories[category_key] = categories.get(category_key, 0) + 1
    groups = _available_skill_category_groups(skills) if group_by in {None, "", "category"} else []
    creators = _available_skill_creator_groups(skills)
    logger.info(
        "Skill catalog listed user=%s total=%s files=%s hits=%s misses=%s duration_ms=%.2f",
        current_user.user_id,
        len(skills),
        snapshot.file_count,
        snapshot.cache_hits,
        snapshot.cache_misses,
        duration_ms,
    )
    return AvailableSkillList(
        skills=skills,
        total=len(skills),
        sources=sources,
        categories=categories,
        groups=groups,
        creators=creators,
        work_domains=work_domain_facets(snapshot.skills[item.name] for item in skills),
    )


async def _resolved_available_skill_manifest(
    skill_name: str,
    *,
    project_root: str | None,
    processor_id: UUID | None,
    db: AsyncSession,
    current_user: User,
):
    """Resolve exactly the same winner catalog used by list/detail endpoints."""
    try:
        snapshot, metadata = await load_skill_discovery_snapshot(
            db=db, user_id=current_user.user_id, processor_id=processor_id, project_root=project_root,
            strict_processor=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    canonical_name = normalize_skill_name(skill_name)
    manifest = snapshot.skills.get(canonical_name)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    return canonical_name, manifest, snapshot, metadata


@router.get("/available/{skill_name}/package", response_model=AvailableSkillPackage)
async def get_available_skill_package(
    skill_name: str,
    response: Response,
    project_root: str | None = None,
    processor_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List a bounded read-only tree for the selected resolved Skill winner."""
    started = perf_counter()
    canonical_name, manifest, snapshot, metadata = await _resolved_available_skill_manifest(
        skill_name,
        project_root=project_root,
        processor_id=processor_id,
        db=db,
        current_user=current_user,
    )
    source_kind = str(manifest.source_kind)
    if is_file_backed_skill(manifest):
        try:
            package = resolve_physical_skill_package(manifest)
            entries, truncated = list_physical_skill_package(package)
        except SkillPackageSecurityError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillPackageReadError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        result = AvailableSkillPackage(
            skill_name=canonical_name,
            source_kind=source_kind,
            availability="directory",
            virtual=False,
            entries=entries,
            truncated=truncated,
            max_entries=SKILL_PACKAGE_MAX_ENTRIES,
            max_depth=SKILL_PACKAGE_MAX_DEPTH,
            text_max_bytes=SKILL_PACKAGE_TEXT_MAX_BYTES,
        )
    else:
        try:
            loaded = await ensure_skill_body_loaded(
                manifest,
                db=db,
                user_id=current_user.user_id,
                request_metadata=metadata,
            )
        except SkillBodyLoadError as exc:
            result = AvailableSkillPackage(
                skill_name=canonical_name,
                source_kind=source_kind,
                availability="unsupported",
                virtual=True,
                entries=[],
                truncated=False,
                max_entries=SKILL_PACKAGE_MAX_ENTRIES,
                max_depth=SKILL_PACKAGE_MAX_DEPTH,
                text_max_bytes=SKILL_PACKAGE_TEXT_MAX_BYTES,
                unsupported_reason=str(exc),
            )
        else:
            content = virtual_skill_markdown(loaded)
            result = AvailableSkillPackage(
                skill_name=canonical_name,
                source_kind=source_kind,
                availability="virtual",
                virtual=True,
                entries=[virtual_skill_file_entry(content)],
                truncated=False,
                max_entries=SKILL_PACKAGE_MAX_ENTRIES,
                max_depth=SKILL_PACKAGE_MAX_DEPTH,
                text_max_bytes=SKILL_PACKAGE_TEXT_MAX_BYTES,
            )

    duration_ms = (perf_counter() - started) * 1000
    response.headers["Server-Timing"] = f"skill_package;dur={duration_ms:.2f}"
    response.headers["X-Skill-Catalog-Fingerprint"] = snapshot.fingerprint
    return result


@router.get("/available/{skill_name}/package/file", response_model=AvailableSkillPackageFile)
async def get_available_skill_package_file(
    skill_name: str,
    response: Response,
    path: str,
    project_root: str | None = None,
    processor_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Read one bounded UTF-8 package file; binary content stays metadata-only."""
    started = perf_counter()
    canonical_name, manifest, snapshot, metadata = await _resolved_available_skill_manifest(
        skill_name,
        project_root=project_root,
        processor_id=processor_id,
        db=db,
        current_user=current_user,
    )
    source_kind = str(manifest.source_kind)
    try:
        normalized_path = normalize_package_relative_path(path)
    except SkillPackagePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if is_file_backed_skill(manifest):
        try:
            package = resolve_physical_skill_package(manifest)
            file_result = read_physical_skill_package_file(package, normalized_path.as_posix())
        except SkillPackagePathError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SkillPackageSecurityError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillPackageReadError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        result = AvailableSkillPackageFile(
            skill_name=canonical_name,
            source_kind=source_kind,
            availability="directory",
            virtual=False,
            **file_result,
        )
    else:
        if normalized_path.as_posix() != "SKILL.md":
            raise HTTPException(status_code=404, detail="Virtual Skill package exposes only SKILL.md")
        try:
            loaded = await ensure_skill_body_loaded(
                manifest,
                db=db,
                user_id=current_user.user_id,
                request_metadata=metadata,
            )
        except SkillBodyLoadError as exc:
            result = AvailableSkillPackageFile(
                skill_name=canonical_name,
                source_kind=source_kind,
                availability="unsupported",
                virtual=True,
                path="SKILL.md",
                name="SKILL.md",
                size_bytes=0,
                media_type="text/markdown",
                encoding=None,
                content=None,
                read_status="unsupported",
                unsupported_reason=str(exc),
            )
        else:
            result = AvailableSkillPackageFile(
                skill_name=canonical_name,
                source_kind=source_kind,
                availability="virtual",
                virtual=True,
                **virtual_skill_file_read(virtual_skill_markdown(loaded)),
            )

    duration_ms = (perf_counter() - started) * 1000
    response.headers["Server-Timing"] = f"skill_package_file;dur={duration_ms:.2f}"
    response.headers["X-Skill-Catalog-Fingerprint"] = snapshot.fingerprint
    return result


@router.get("/available/{skill_name}", response_model=AvailableSkill)
async def get_available_skill(
    skill_name: str,
    response: Response,
    project_root: str | None = None,
    processor_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Read one body by resolving metadata first, then lazy-loading only the winner."""
    started = perf_counter()
    try:
        snapshot, metadata = await load_skill_discovery_snapshot(
            db=db, user_id=current_user.user_id, processor_id=processor_id, project_root=project_root,
            strict_processor=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    canonical_name = normalize_skill_name(skill_name)
    manifest = snapshot.skills.get(canonical_name)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    try:
        loaded = await ensure_skill_body_loaded(
            manifest,
            db=db,
            user_id=current_user.user_id,
            request_metadata=metadata,
        )
    except SkillBodyLoadError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    duration_ms = (perf_counter() - started) * 1000
    response.headers["Server-Timing"] = f"skill_detail;dur={duration_ms:.2f}"
    response.headers["X-Skill-Catalog-Fingerprint"] = snapshot.fingerprint
    icons = await _safe_icon_map(db, current_user.user_id, names=[canonical_name])
    logger.info(
        "Skill detail loaded user=%s skill=%s hits=%s misses=%s duration_ms=%.2f",
        current_user.user_id,
        canonical_name,
        snapshot.cache_hits,
        snapshot.cache_misses,
        duration_ms,
    )
    return _available_skill_from_manifest(loaded, include_body=True, icon_url=icons.get(canonical_name))


@router.get("/{skill_id}", response_model=UserSkill)
async def get_user_skill(
    skill_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    skill = await crud_user_skills.get_user_skill(db, current_user.user_id, skill_id)
    if not skill:
        raise HTTPException(status_code=404, detail="Skill not found")
    return skill


@router.put("/{skill_id}", response_model=UserSkill)
async def update_user_skill(
    skill_id: UUID,
    skill_update: UserSkillUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        skill = await crud_user_skills.update_user_skill(
            db,
            current_user.user_id,
            skill_id,
            skill_update,
            modifier_actor_kind=SkillActorKind.OWNER_USER,
            modifier_display_name=(
                getattr(current_user, "full_name", None)
                or getattr(current_user, "username", None)
                or "Account owner"
            ),
        )
        if not skill:
            raise HTTPException(status_code=404, detail="Skill not found")
        await db.commit()
        return skill
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{skill_id}")
async def delete_user_skill(
    skill_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    success = await crud_user_skills.delete_user_skill(db, current_user.user_id, skill_id)
    if not success:
        raise HTTPException(status_code=404, detail="Skill not found")
    await db.commit()
    return {"message": "Skill deleted successfully"}


@router.post("/processors/{processor_id}/bindings/bulk")
async def set_processor_skill_bindings_bulk(
    processor_id: UUID,
    payload: ProcessorSkillBulkBindingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        result = await crud_user_skills.set_processor_skill_bindings_bulk(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            skill_names=payload.skill_names,
            mode=payload.mode,
            require_user_skill_exists=payload.require_user_skill_exists,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Processor not found")
        await db.commit()
        return {"success": True, **result}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/{skill_name}/processors/{processor_id}/binding")
async def set_processor_skill_binding(
    skill_name: str,
    processor_id: UUID,
    enabled: bool = True,
    require_user_skill_exists: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        result = await crud_user_skills.set_processor_skill_binding(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            skill_name=skill_name,
            enabled=enabled,
            require_user_skill_exists=require_user_skill_exists,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Processor not found")
        await db.commit()
        return {"success": True, **result}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
