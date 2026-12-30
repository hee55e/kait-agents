from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.corpus.command_service import CorpusCommandService
from kait_os_main.core.corpus.projection_reconciliation import (
    complete_corpus_projection_work_by_scope,
    mark_corpus_projection_work_completed,
    mark_corpus_projection_work_failed,
)
from kait_os_main.core.corpus.revision_events import capture_imprint_revision_state
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.corpus import (
    BulkMoveImprintsRequest,
    BulkMoveImprintsResponse,
    NeuralImprint,
    NeuralImprintCreate,
    NeuralImprintUpdate,
)
from kait_os_main.services.system.authn import get_current_active_user

from .shared import (
    _extract_imprint_path,
    _infer_kind,
    _is_folder_imprint,
    _normalize_vfs_path,
    _parent_path,
    _path_depth,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/{processor_id}/imprints/move", response_model=BulkMoveImprintsResponse)
@router.put("/{processor_id}/imprints/move", response_model=BulkMoveImprintsResponse)
async def move_imprints(
    processor_id: UUID,
    request: BulkMoveImprintsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await move_imprints_impl(
        processor_id=processor_id,
        request=request,
        db=db,
        current_user=current_user,
    )


@router.post("/{processor_id}/upload", response_model=NeuralImprint, status_code=status.HTTP_201_CREATED)
async def upload_corpus_file(
    processor_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await upload_corpus_file_impl(
        processor_id=processor_id,
        file=file,
        db=db,
        current_user=current_user,
    )


__all__ = [
    "router",
    "move_imprints",
    "upload_corpus_file",
    "move_imprints_impl",
    "upload_corpus_file_impl",
]


async def move_imprints_impl(
    *,
    processor_id: UUID,
    request: BulkMoveImprintsRequest,
    db: AsyncSession,
    current_user: User,
):
    try:
        imprints = await crud_corpus.list_imprints(db=db, user_id=current_user.user_id, processor_id=processor_id)
        imprint_map = {imprint.imprint_id: imprint for imprint in imprints}

        requested_ids: list[UUID] = list(dict.fromkeys(request.imprint_ids))
        missing_ids = [str(imprint_id) for imprint_id in requested_ids if imprint_id not in imprint_map]
        if missing_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"이동 대상 노드를 찾을 수 없습니다: {', '.join(missing_ids)}",
            )

        target_folder = None
        if request.target_folder_id is not None:
            target_folder = imprint_map.get(request.target_folder_id)
            if target_folder is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="대상 폴더를 찾을 수 없습니다.")
            if not _is_folder_imprint(target_folder):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="target_folder_id는 폴더 노드여야 합니다.",
                )

        edges = await crud_corpus.get_edges_by_processor_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
        )
        part_of_edges = [edge for edge in edges if edge.relation_type == "part_of"]

        children_by_parent: dict[UUID, list[UUID]] = defaultdict(list)
        parents_by_child: dict[UUID, list[UUID]] = defaultdict(list)
        for edge in part_of_edges:
            children_by_parent[edge.target_id].append(edge.source_id)
            parents_by_child[edge.source_id].append(edge.target_id)

        requested_set = set(requested_ids)
        if request.target_folder_id is not None and request.target_folder_id in requested_set:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="이동 대상에 target_folder_id 자신을 포함할 수 없습니다.",
            )

        def has_requested_ancestor(node_id: UUID) -> bool:
            stack = list(parents_by_child.get(node_id, []))
            visited: set[UUID] = set()
            while stack:
                parent_id = stack.pop()
                if parent_id in visited:
                    continue
                visited.add(parent_id)
                if parent_id in requested_set:
                    return True
                stack.extend(parents_by_child.get(parent_id, []))
            return False

        root_move_ids = [node_id for node_id in requested_ids if not has_requested_ancestor(node_id)]
        if not root_move_ids:
            return BulkMoveImprintsResponse(moved=0, failed=0, items=[])

        path_by_id = {imprint_id: _extract_imprint_path(imprint) for imprint_id, imprint in imprint_map.items()}
        root_move_ids.sort(key=lambda node_id: _path_depth(path_by_id.get(node_id)))

        planned_path_updates: dict[UUID, str] = {}

        def collect_subtree_ids(root_id: UUID) -> set[UUID]:
            stack = [root_id]
            subtree: set[UUID] = set()
            while stack:
                current_id = stack.pop()
                if current_id in subtree:
                    continue
                subtree.add(current_id)
                stack.extend(children_by_parent.get(current_id, []))
            return subtree

        target_path = _extract_imprint_path(target_folder) if target_folder is not None else None

        for source_id in root_move_ids:
            source = imprint_map[source_id]
            source_name = str(getattr(source, "name", "") or "").strip()
            if not source_name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"이름이 비어있는 노드는 이동할 수 없습니다: {source_id}",
                )

            source_old_path = path_by_id.get(source_id)
            source_kind = _infer_kind(source, source_old_path)
            if target_folder is not None:
                if not target_path:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="대상 폴더의 path 메타데이터가 유효하지 않습니다.",
                    )
                source_new_path = _normalize_vfs_path(f"{target_path}/{source_name}")
            else:
                source_new_path = _normalize_vfs_path(f"/{source_kind}/{source_name}")

            if not source_new_path:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="이동 대상 path를 계산할 수 없습니다.")

            subtree_ids = collect_subtree_ids(source_id)
            if target_folder is not None and target_folder.imprint_id in subtree_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"폴더를 자기 자신 또는 하위 폴더로 이동할 수 없습니다: {source_name}",
                )

            local_updates: dict[UUID, str] = {source_id: source_new_path}
            stack = [source_id]
            while stack:
                parent_id = stack.pop()
                parent_new_path = local_updates[parent_id]
                for child_id in children_by_parent.get(parent_id, []):
                    if child_id not in subtree_ids:
                        continue
                    child = imprint_map.get(child_id)
                    if child is None:
                        continue
                    child_name = str(getattr(child, "name", "") or "").strip()
                    if not child_name:
                        continue
                    child_new_path = _normalize_vfs_path(f"{parent_new_path}/{child_name}")
                    if not child_new_path:
                        continue
                    if child_id in local_updates:
                        continue
                    local_updates[child_id] = child_new_path
                    stack.append(child_id)

            source_old_path_normalized = _normalize_vfs_path(source_old_path)
            if source_old_path_normalized:
                for node_id in subtree_ids:
                    if node_id in local_updates:
                        continue
                    old_node_path = _normalize_vfs_path(path_by_id.get(node_id))
                    if not old_node_path:
                        continue
                    prefix = f"{source_old_path_normalized}/"
                    if not old_node_path.startswith(prefix):
                        continue
                    suffix = old_node_path[len(source_old_path_normalized) :]
                    fallback_path = _normalize_vfs_path(f"{source_new_path}{suffix}")
                    if fallback_path:
                        local_updates[node_id] = fallback_path

            planned_path_updates.update(local_updates)

        seen_paths: dict[str, UUID] = {}
        for node_id, new_path in planned_path_updates.items():
            existing_owner = seen_paths.get(new_path)
            if existing_owner and existing_owner != node_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"이동 충돌: 동일한 경로가 중복됩니다 ({new_path}).",
                )
            seen_paths[new_path] = node_id

        for imprint_id, imprint in imprint_map.items():
            if imprint_id in planned_path_updates:
                continue
            existing_path = _normalize_vfs_path(path_by_id.get(imprint_id))
            if not existing_path:
                continue
            if existing_path in seen_paths:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"이동 충돌: 경로가 이미 존재합니다 ({existing_path}).",
                )

        update_order = sorted(planned_path_updates.keys(), key=lambda node_id: _path_depth(planned_path_updates[node_id]))
        before_states = {
            node_id: capture_imprint_revision_state(imprint_map[node_id])
            for node_id in planned_path_updates
        }
        move_updates = []
        for node_id in update_order:
            imprint = imprint_map[node_id]
            new_path = planned_path_updates[node_id]
            kind = _infer_kind(imprint, new_path)
            parent = _parent_path(new_path) or f"/{kind}"
            metadata = dict(getattr(imprint, "imprint_metadata", {}) or {})
            metadata["path"] = new_path
            metadata["folder"] = parent
            metadata["is_dir"] = _is_folder_imprint(imprint)
            metadata.setdefault("vfs", True)
            new_name = new_path.rsplit("/", 1)[-1] if "/" in new_path else new_path
            move_updates.append(
                (
                    node_id,
                    NeuralImprintUpdate(name=new_name, imprint_metadata=metadata),
                    before_states.get(node_id),
                )
            )

        command_results = await CorpusCommandService(db).apply_move_imprints(
            user_id=current_user.user_id,
            processor_id=processor_id,
            updates=move_updates,
            parent_by_imprint_id={
                source_id: target_folder.imprint_id if target_folder is not None else None
                for source_id in root_move_ids
            },
            source_surface="rest",
            actor_id=current_user.user_id,
            actor_type="user",
            changed_fields=["imprint_metadata", "name", "path"],
            change_reason="bulk_move",
            projection_imprint_ids=update_order,
            projection_reason="bulk_move",
            move_root_ids=set(root_move_ids),
        )
        for result in command_results:
            imprint_map[result.imprint.imprint_id] = result.imprint
        projection_imprints = [imprint_map[node_id] for node_id in update_order]
        projection_work = (
            getattr(command_results[0], "projection_work_items", None)
            if command_results
            else None
        ) or []
        await db.commit()

        try:
            from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection

            for imprint in projection_imprints:
                await upsert_corpus_search_projection(db, imprint=imprint)
            await mark_corpus_projection_work_completed(db, work_items=projection_work)
            await complete_corpus_projection_work_by_scope(
                db,
                user_id=current_user.user_id,
                processor_id=processor_id,
                imprint_ids=update_order,
                operation="upsert",
            )
            await db.commit()
        except Exception as projection_error:
            logger.warning("Corpus REST move search projection refresh failed: %s", projection_error)
            await db.rollback()
            try:
                await mark_corpus_projection_work_failed(db, work_items=projection_work, error=projection_error)
                await db.commit()
            except Exception as dirty_error:
                logger.error("Corpus REST move projection dirty receipt update failed: %s", dirty_error)
                await db.rollback()

        response_items = []
        for source_id in root_move_ids:
            old_path = _normalize_vfs_path(path_by_id.get(source_id))
            new_path = planned_path_updates.get(source_id)
            descendants = 0
            if old_path and new_path:
                descendants = sum(
                    1
                    for node_id, moved_path in planned_path_updates.items()
                    if node_id != source_id and moved_path.startswith(f"{new_path}/")
                )
            response_items.append(
                {
                    "imprint_id": source_id,
                    "old_path": old_path,
                    "new_path": new_path,
                    "moved_descendants": descendants,
                }
            )

        return BulkMoveImprintsResponse(moved=len(root_move_ids), failed=0, items=response_items)
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"신경 각인 이동 실패: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"신경 각인 이동에 실패했습니다: {str(e)}",
        )


_SUPPORTED_TEXT_UPLOAD_EXTENSIONS = {
    ".cfg",
    ".css",
    ".csv",
    ".htm",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".jsonl",
    ".jsx",
    ".log",
    ".markdown",
    ".md",
    ".ps1",
    ".py",
    ".rst",
    ".sh",
    ".sql",
    ".toml",
    ".ts",
    ".tsv",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
_SUPPORTED_TEXT_UPLOAD_MIME_TYPES = {
    "application/javascript",
    "application/json",
    "application/ld+json",
    "application/sql",
    "application/toml",
    "application/x-httpd-php",
    "application/x-javascript",
    "application/x-ndjson",
    "application/x-sh",
    "application/x-yaml",
    "application/xml",
    "application/yaml",
}


def _upload_capability_error(*, file: UploadFile, reason: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail={
            "code": "corpus_import_unsupported",
            "status": "unsupported",
            "capability": "utf8_text_import",
            "filename": file.filename,
            "content_type": file.content_type,
            "reason": reason,
            "supported": {
                "encoding": "utf-8",
                "mime_family": "text/*",
                "extensions": sorted(_SUPPORTED_TEXT_UPLOAD_EXTENSIONS),
            },
        },
    )


def _is_supported_text_upload(file: UploadFile) -> bool:
    content_type = str(file.content_type or "").split(";", 1)[0].strip().lower()
    suffix = Path(str(file.filename or "")).suffix.lower()
    return (
        content_type.startswith("text/")
        or content_type in _SUPPORTED_TEXT_UPLOAD_MIME_TYPES
        or suffix in _SUPPORTED_TEXT_UPLOAD_EXTENSIONS
    )


async def upload_corpus_file_impl(*, processor_id: UUID, file: UploadFile, db: AsyncSession, current_user: User):
    try:
        if not _is_supported_text_upload(file):
            raise _upload_capability_error(
                file=file,
                reason="This endpoint currently imports UTF-8 text files only; no binary parser is configured.",
            )

        raw_content = await file.read()
        if b"\x00" in raw_content:
            raise _upload_capability_error(
                file=file,
                reason="The payload contains binary NUL bytes and cannot be represented as a UTF-8 text corpus document.",
            )
        try:
            content = raw_content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise _upload_capability_error(
                file=file,
                reason="The payload is not valid UTF-8 text and no extraction capability is configured for it.",
            ) from exc

        uploaded_at = datetime.now(UTC).isoformat()
        imprint_data = NeuralImprintCreate(
            name=file.filename or "uploaded.txt",
            content=content,
            node_type="document",
            imprint_type="file",
            imprint_metadata={
                "filename": file.filename,
                "original_filename": file.filename,
                "content_type": file.content_type,
                "mime_type": file.content_type,
                "size": len(raw_content),
                "size_bytes": len(raw_content),
                "upload_source": "corpus_ingest",
                "formation_source": "rest_upload",
                "uploaded_at": uploaded_at,
            },
        )

        command_result = await CorpusCommandService(db).create_imprint(
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_data=imprint_data,
            source_surface="rest",
            actor_id=current_user.user_id,
            actor_type="user",
            changed_fields=["content", "imprint_metadata", "name", "node_type"],
            change_reason="file_import",
            projection_reason="file_import",
        )
        imprint = command_result.imprint
        projection_work = getattr(command_result, "projection_work_items", None) or []
        await db.commit()

        try:
            from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection

            await upsert_corpus_search_projection(db, imprint=imprint)
            await mark_corpus_projection_work_completed(db, work_items=projection_work)
            await complete_corpus_projection_work_by_scope(
                db,
                user_id=current_user.user_id,
                processor_id=processor_id,
                imprint_ids=[imprint.imprint_id],
                operation="upsert",
            )
            await db.commit()
        except Exception as projection_error:
            logger.warning("Corpus REST import search projection refresh failed: %s", projection_error)
            await db.rollback()
            try:
                await mark_corpus_projection_work_failed(db, work_items=projection_work, error=projection_error)
                await db.commit()
            except Exception as dirty_error:
                logger.error("Corpus REST import projection dirty receipt update failed: %s", dirty_error)
                await db.rollback()

        return imprint

    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        logger.error("File upload failed: %s", e, exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"파일 업로드 실패: {str(e)}")
