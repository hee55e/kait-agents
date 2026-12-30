from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.corpus.command_service import CorpusCommandService
from kait_os_main.core.corpus.infrastructure.relation_manager import RelationManager
from kait_os_main.core.corpus.vfs_identity import CorpusVfsIdentityError
from kait_os_main.core.corpus.projection_reconciliation import (
    complete_corpus_projection_work_by_scope,
    enqueue_corpus_projection_work,  # compatibility export; command service owns authoritative enqueue
    mark_corpus_projection_work_completed,
    mark_corpus_projection_work_failed,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    infer_kind_from_imprint_type,
    infer_kind_from_path,
    is_folder_imprint,
    normalize_optional_vfs_path,
    normalize_vfs_path,
    parent_vfs_path,
    repair_imprint_vfs_metadata_from_structure,
)
from kait_os_main.core.corpus.revision_events import capture_imprint_revision_state
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.corpus import NeuralImprint, NeuralImprintCreate, NeuralImprintUpdate
from kait_os_main.services.system.authn import get_current_active_user

from .shared import _ensure_imprint_vfs_metadata, _is_visible_corpus_imprint

logger = logging.getLogger(__name__)


def _capture_route_revision_state(imprint) -> dict | None:
    return capture_imprint_revision_state(_ensure_imprint_vfs_metadata(imprint))


def _find_visible_vfs_path_owner(
    imprints: list,
    *,
    path: str,
    exclude_imprint_id: UUID | None = None,
):
    normalized_path = normalize_vfs_path(path)
    for imprint in imprints:
        if getattr(imprint, "imprint_id", None) == exclude_imprint_id:
            continue
        if not _is_visible_corpus_imprint(imprint):
            continue
        metadata = getattr(imprint, "imprint_metadata", None) or {}
        raw_path = (metadata.get("path") or metadata.get("vfs_path")) if isinstance(metadata, dict) else None
        candidate_path = normalize_optional_vfs_path(raw_path)
        if candidate_path and candidate_path == normalized_path:
            return imprint
    return None


async def _plan_vfs_tree_updates_after_rename(
    *,
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    root_imprint,
    root_update: NeuralImprintUpdate,
    before_state: dict | None,
) -> tuple[list[tuple[UUID, NeuralImprintUpdate, dict | None]], list[UUID]]:
    """Plan a folder rename without mutating any ORM row before all locks are held."""
    root_id = getattr(root_imprint, "imprint_id", None)
    root_metadata = getattr(root_update, "imprint_metadata", None) or {}
    root_path = normalize_optional_vfs_path(root_metadata.get("path"))
    if root_id is None or not root_path or not is_folder_imprint(root_imprint):
        return [(root_id, root_update, before_state)], [root_id]

    imprints = await crud_corpus.list_imprints(db=db, user_id=user_id, processor_id=processor_id)
    edges = await crud_corpus.get_edges_by_processor_scoped(
        db=db,
        user_id=user_id,
        processor_id=processor_id,
    )
    by_id = {getattr(imprint, "imprint_id", None): imprint for imprint in imprints}
    children_by_parent: dict[UUID, list[UUID]] = {}
    for edge in edges:
        if str(getattr(edge, "relation_type", "") or "").strip().lower() != "part_of":
            continue
        children_by_parent.setdefault(edge.target_id, []).append(edge.source_id)

    updates: list[tuple[UUID, NeuralImprintUpdate, dict | None]] = [
        (root_id, root_update, before_state or _capture_route_revision_state(root_imprint))
    ]
    affected_ids = [root_id]
    stack: list[tuple[UUID, str]] = [(root_id, root_path)]
    seen = {root_id}
    while stack:
        parent_id, parent_path = stack.pop()
        for child_id in sorted(children_by_parent.get(parent_id, []), key=str):
            if child_id in seen:
                continue
            seen.add(child_id)
            child = by_id.get(child_id)
            if child is None:
                continue
            child_name = str(getattr(child, "name", "") or "").strip()
            if not child_name:
                continue
            child_path = normalize_vfs_path(f"{parent_path.rstrip('/')}/{child_name}")
            metadata = dict(getattr(child, "imprint_metadata", {}) or {})
            metadata["path"] = child_path
            metadata["folder"] = parent_vfs_path(child_path) or f"/{infer_kind_from_path(child_path)}"
            metadata["is_dir"] = is_folder_imprint(child)
            metadata.setdefault("vfs", True)
            updates.append(
                (
                    child_id,
                    NeuralImprintUpdate(imprint_metadata=metadata),
                    _capture_route_revision_state(child),
                )
            )
            affected_ids.append(child_id)
            stack.append((child_id, child_path))
    return updates, affected_ids


async def _refresh_corpus_search_projection_best_effort(
    *,
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprints: list,
    work_items: list | None = None,
) -> None:
    if not imprints:
        return
    try:
        from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection

        seen: set[UUID] = set()
        for imprint in imprints:
            imprint_id = getattr(imprint, "imprint_id", None)
            if imprint_id in seen:
                continue
            seen.add(imprint_id)
            if getattr(imprint, "user_id", None) != user_id or getattr(imprint, "processor_id", None) != processor_id:
                continue
            await upsert_corpus_search_projection(db, imprint=imprint)
        if work_items:
            await mark_corpus_projection_work_completed(db, work_items=work_items)
        await complete_corpus_projection_work_by_scope(
            db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=[
                imprint.imprint_id
                for imprint in imprints
                if getattr(imprint, "imprint_id", None) is not None
            ],
            operation="upsert",
        )
        await db.commit()
    except Exception as exc:
        # Search projection is derived. Keep the authoritative NeuralImprint update.
        logger.warning("Corpus REST search projection refresh failed: %s", exc)
        await db.rollback()
        if not work_items:
            raise
        try:
            await mark_corpus_projection_work_failed(db, work_items=work_items, error=exc)
            await db.commit()
        except Exception as dirty_error:
            logger.error("Corpus REST projection dirty receipt update failed: %s", dirty_error)
            await db.rollback()
            raise


router = APIRouter()


@router.get("/{processor_id}/imprints", response_model=list[NeuralImprint])
async def list_processor_imprints(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await list_processor_imprints_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.get("/{processor_id}/imprints/projection/content", response_model=list[NeuralImprint])
async def list_content_projection_imprints(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await list_content_projection_imprints_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.post("/{processor_id}/imprints", response_model=NeuralImprint, status_code=status.HTTP_201_CREATED)
async def create_imprint(
    processor_id: UUID,
    imprint_data: NeuralImprintCreate,
    parent_id: UUID | None = Query(None, description="부모 폴더 ID (폴더 계층용)"),
    auto_extract: bool = Query(True, description="[[링크]]와 #태그 자동 추출 여부"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await create_imprint_impl(
        processor_id=processor_id,
        imprint_data=imprint_data,
        parent_id=parent_id,
        auto_extract=auto_extract,
        db=db,
        current_user=current_user,
    )


@router.get("/{processor_id}/imprints/{imprint_id}", response_model=NeuralImprint)
async def get_imprint_by_processor(
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await get_imprint_by_processor_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        db=db,
        current_user=current_user,
    )


@router.put("/{processor_id}/imprints/{imprint_id}", response_model=NeuralImprint)
async def update_imprint_by_processor(
    processor_id: UUID,
    imprint_id: UUID,
    imprint_data: NeuralImprintUpdate,
    auto_extract: bool = Query(True, description="[[링크]]와 #태그 자동 추출 여부"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await update_imprint_by_processor_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        imprint_data=imprint_data,
        auto_extract=auto_extract,
        db=db,
        current_user=current_user,
    )


@router.delete("/{processor_id}/imprints/{imprint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_imprint_by_processor(
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await delete_imprint_by_processor_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        db=db,
        current_user=current_user,
    )


__all__ = [
    "router",
    "list_processor_imprints",
    "list_content_projection_imprints",
    "create_imprint",
    "get_imprint_by_processor",
    "update_imprint_by_processor",
    "delete_imprint_by_processor",
    "list_processor_imprints_impl",
    "list_content_projection_imprints_impl",
    "create_imprint_impl",
    "get_imprint_by_processor_impl",
    "update_imprint_by_processor_impl",
    "delete_imprint_by_processor_impl",
]


async def list_processor_imprints_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    try:
        imprints = await crud_corpus.list_imprints(db=db, user_id=current_user.user_id, processor_id=processor_id)
        try:
            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=db,
                user_id=current_user.user_id,
                processor_id=processor_id,
            )
            repair_imprint_vfs_metadata_from_structure(imprints, edges)
        except Exception as repair_error:
            logger.warning("Corpus REST list VFS repair failed: %s", repair_error)
        return [
            _ensure_imprint_vfs_metadata(imprint)
            for imprint in imprints
            if _is_visible_corpus_imprint(imprint)
        ]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"신경 각인 목록 조회에 실패했습니다: {str(e)}"
        )


async def list_content_projection_imprints_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    try:
        imprints = await crud_corpus.list_active_imprints(db=db, user_id=current_user.user_id, processor_id=processor_id)
        try:
            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=db,
                user_id=current_user.user_id,
                processor_id=processor_id,
            )
            repair_imprint_vfs_metadata_from_structure(imprints, edges)
        except Exception as repair_error:
            logger.warning("Corpus REST content projection VFS repair failed: %s", repair_error)
        return [
            _ensure_imprint_vfs_metadata(imprint)
            for imprint in imprints
            if _is_visible_corpus_imprint(imprint)
        ]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"content projection 코퍼스 목록 조회에 실패했습니다: {str(e)}",
        )


async def create_imprint_impl(
    *,
    processor_id: UUID,
    imprint_data: NeuralImprintCreate,
    parent_id: UUID | None,
    auto_extract: bool,
    db: AsyncSession,
    current_user: User,
):
    try:
        command_result = await CorpusCommandService(db).create_imprint(
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_data=imprint_data,
            source_surface="rest",
            actor_id=current_user.user_id,
            actor_type="user",
            parent_id=parent_id,
            auto_extract=auto_extract,
        )
        new_imprint = command_result.imprint
        if command_result.relation_result is not None:
            logger.info("자동 관계 추출 결과: %s", command_result.relation_result)

        projection_work = getattr(command_result, "projection_work_items", None) or []
        await db.commit()
        await _refresh_corpus_search_projection_best_effort(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprints=[new_imprint],
            work_items=projection_work,
        )
        return new_imprint
    except Exception as e:
        logger.error(f"신경 각인 생성 실패: {str(e)}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"신경 각인 생성에 실패했습니다: {str(e)}")


async def get_imprint_by_processor_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession,
    current_user: User,
):
    try:
        imprint = await crud_corpus.get_imprint_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if not imprint or not _is_visible_corpus_imprint(imprint):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        return _ensure_imprint_vfs_metadata(imprint)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"신경 각인 조회에 실패했습니다: {str(e)}"
        )


async def update_imprint_by_processor_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    imprint_data: NeuralImprintUpdate,
    auto_extract: bool,
    db: AsyncSession,
    current_user: User,
):
    try:
        existing_imprint = await crud_corpus.get_imprint_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if not existing_imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        before_state = _capture_route_revision_state(existing_imprint)
        request_fields = getattr(imprint_data, "model_fields_set", set()) or set()
        projection_only = request_fields == {"context_projection"}
        rename_requested = (
            "name" in request_fields
            and imprint_data.name is not None
            and str(imprint_data.name) != str(getattr(existing_imprint, "name", ""))
        )
        before_path = normalize_optional_vfs_path((before_state or {}).get("path"))
        before_folder = parent_vfs_path(before_path) if before_path else None
        requested_metadata = (
            imprint_data.imprint_metadata
            if "imprint_metadata" in request_fields and isinstance(imprint_data.imprint_metadata, dict)
            else None
        )
        requested_path = normalize_optional_vfs_path(
            requested_metadata.get("path") or requested_metadata.get("vfs_path")
        ) if requested_metadata is not None else None
        requested_folder = (
            normalize_optional_vfs_path(requested_metadata.get("folder"))
            if requested_metadata is not None
            else None
        )
        candidate_name = imprint_data.name or getattr(existing_imprint, "name", "")
        stored_path_name_mismatch = bool(
            before_path
            and before_path.rsplit("/", 1)[-1] != str(getattr(existing_imprint, "name", "") or "")
        )

        # Explicit VFS metadata chooses the requested durable root path; it must not
        # disable subtree planning. A changed explicit path wins. A changed folder
        # derives the root path from that folder plus the requested/current name.
        # Unchanged metadata sent by Studio remains compatible with name-driven repair.
        target_root_path: str | None = None
        if requested_path is not None and requested_path != before_path:
            target_root_path = requested_path
        elif requested_folder is not None and requested_folder != before_folder:
            target_root_path = normalize_vfs_path(
                f"{requested_folder.rstrip('/')}/{candidate_name}"
            )
        elif not projection_only and (rename_requested or stored_path_name_mismatch) and before_path:
            parent_path = before_folder
            if not parent_path:
                kind = infer_kind_from_path(
                    before_path,
                    infer_kind_from_imprint_type(getattr(existing_imprint, "imprint_type", None)),
                )
                parent_path = f"/{kind}"
            target_root_path = normalize_vfs_path(
                f"{parent_path.rstrip('/')}/{candidate_name}"
            )
        path_sync_requested = bool(
            target_root_path and target_root_path != before_path
        )

        if path_sync_requested and target_root_path:
            preloaded_processor_imprints = await crud_corpus.list_imprints(
                db=db, user_id=current_user.user_id, processor_id=processor_id
            )
            conflict = _find_visible_vfs_path_owner(
                preloaded_processor_imprints,
                path=target_root_path,
                exclude_imprint_id=existing_imprint.imprint_id,
            )
            if conflict is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"동일한 코퍼스 경로가 이미 존재합니다: {target_root_path}",
                )

        asset_contract_explicit = bool(
            "imprint_metadata" in request_fields
            and isinstance(imprint_data.imprint_metadata, dict)
            and "asset_contract" in imprint_data.imprint_metadata
        )
        command_service = CorpusCommandService(db)
        if path_sync_requested and target_root_path:
            root_metadata = dict(
                requested_metadata
                if requested_metadata is not None
                else (getattr(existing_imprint, "imprint_metadata", {}) or {})
            )
            root_metadata["path"] = target_root_path
            root_metadata["folder"] = (
                parent_vfs_path(target_root_path)
                or f"/{infer_kind_from_path(target_root_path)}"
            )
            root_metadata["is_dir"] = is_folder_imprint(existing_imprint)
            root_metadata.setdefault("vfs", True)
            root_update = imprint_data.model_copy(update={"imprint_metadata": root_metadata})
            planned_updates, affected_ids = await _plan_vfs_tree_updates_after_rename(
                db=db,
                user_id=current_user.user_id,
                processor_id=processor_id,
                root_imprint=existing_imprint,
                root_update=root_update,
                before_state=before_state,
            )
            root_changed_fields = sorted(
                {*(str(field) for field in request_fields), "imprint_metadata", "path"}
            )
            changed_fields_by_imprint_id = {
                target_id: (
                    root_changed_fields
                    if target_id == imprint_id
                    else ["imprint_metadata", "path"]
                )
                for target_id in affected_ids
            }
            command_results = await command_service.apply_move_imprints(
                user_id=current_user.user_id,
                processor_id=processor_id,
                updates=planned_updates,
                parent_by_imprint_id={},
                source_surface="rest",
                actor_id=current_user.user_id,
                actor_type="user",
                changed_fields_by_imprint_id=changed_fields_by_imprint_id,
                change_reason="rest_update",
                parent_event_root_id=imprint_id,
                projection_imprint_ids=affected_ids,
                projection_reason="rest_update",
                operation_by_imprint_id={
                    target_id: "update" if target_id == imprint_id else "move"
                    for target_id in affected_ids
                },
                asset_contract_explicit_by_imprint_id={
                    target_id: asset_contract_explicit if target_id == imprint_id else False
                    for target_id in affected_ids
                },
                relation_extract_imprint_ids={imprint_id} if auto_extract else set(),
                move_root_ids={imprint_id},
            )
            command_result = next(
                (result for result in command_results if result.imprint.imprint_id == imprint_id),
                None,
            )
            if command_result is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
            updated_imprint = command_result.imprint
            projection_imprints = [result.imprint for result in command_results]
            projection_work = getattr(command_result, "projection_work_items", None) or []
        else:
            command_result = await command_service.update_imprint(
                user_id=current_user.user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
                imprint_data=imprint_data,
                source_surface="rest",
                actor_id=current_user.user_id,
                actor_type="user",
                operation="update",
                before_state=before_state,
                auto_extract=auto_extract and not projection_only,
                changed_fields=sorted(str(field) for field in request_fields),
                change_reason="rest_update",
                asset_contract_explicit=asset_contract_explicit,
            )
            if command_result is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
            updated_imprint = command_result.imprint
            projection_imprints = [updated_imprint]
            projection_work = getattr(command_result, "projection_work_items", None) or []
        await db.commit()
        await _refresh_corpus_search_projection_best_effort(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprints=projection_imprints,
            work_items=projection_work,
        )
        return updated_imprint
    except CorpusVfsIdentityError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"신경 각인 업데이트 실패: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"신경 각인 업데이트에 실패했습니다: {str(e)}"
        )


async def delete_imprint_by_processor_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession,
    current_user: User,
):
    try:
        imprint = await crud_corpus.get_imprint_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        if imprint.processor_id != processor_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="해당 프로세서에 신경 각인이 존재하지 않습니다."
            )

        from kait_os_main.core.config import Config
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

        command_result = await CorpusCommandService(db).delete_imprint(
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            source_surface="rest",
            actor_id=current_user.user_id,
            actor_type="user",
            recursive=True,
            corpus_store=corpus_store,
        )
        if not command_result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        deleted_ids = [
            result.imprint.imprint_id
            for result in command_result
            if getattr(result.imprint, "imprint_id", None) is not None
        ]
        projection_work = getattr(command_result[0], "projection_work_items", None) or []
        await db.commit()

        try:
            from kait_os_main.core.common.corpus_search_projection import delete_corpus_search_projection

            await delete_corpus_search_projection(
                db,
                user_id=current_user.user_id,
                processor_id=processor_id,
                imprint_ids=deleted_ids,
            )
            await mark_corpus_projection_work_completed(db, work_items=projection_work)
            await complete_corpus_projection_work_by_scope(
                db,
                user_id=current_user.user_id,
                processor_id=processor_id,
                imprint_ids=deleted_ids,
                operation="delete",
            )
            await db.commit()
        except Exception as projection_error:
            logger.warning("Corpus REST delete search projection cleanup failed: %s", projection_error)
            await db.rollback()
            await mark_corpus_projection_work_failed(db, work_items=projection_work, error=projection_error)
            await db.commit()

        try:
            extractor = RelationManager(db)
            orphans_cleaned = await extractor.cleanup_orphan_tags(
                user_id=current_user.user_id, processor_id=processor_id
            )
            if orphans_cleaned > 0:
                logger.info(f"고아 태그 {orphans_cleaned}개 정리 완료")
                await db.commit()
        except Exception as cleanup_error:
            logger.warning(f"고아 태그 정리 중 오류 (무시됨): {str(cleanup_error)}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"신경 각인 삭제에 실패했습니다: {str(e)}"
        )
