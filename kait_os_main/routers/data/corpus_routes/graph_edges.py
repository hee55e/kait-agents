from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.core.corpus.revision_state import bump_corpus_content_revision
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.corpus import CorpusEdge, CorpusEdgeCreate, GraphData, NeuralImprint, NodePositionUpdate
from kait_os_main.services.system.authn import get_current_active_user

from .shared import _is_visible_corpus_edge

router = APIRouter()


@router.get("/{processor_id}/graph", response_model=GraphData)
async def get_corpus_graph(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await get_corpus_graph_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.get("/{processor_id}/edges", response_model=list[CorpusEdge])
async def list_corpus_edges(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await list_corpus_edges_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.post("/{processor_id}/edges", response_model=CorpusEdge, status_code=status.HTTP_201_CREATED)
async def create_corpus_edge(
    processor_id: UUID,
    edge_data: CorpusEdgeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await create_corpus_edge_impl(
        processor_id=processor_id,
        edge_data=edge_data,
        db=db,
        current_user=current_user,
    )


@router.delete("/{processor_id}/edges/{edge_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_corpus_edge(
    processor_id: UUID,
    edge_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await delete_corpus_edge_impl(
        processor_id=processor_id,
        edge_id=edge_id,
        db=db,
        current_user=current_user,
    )


@router.put("/{processor_id}/imprints/{imprint_id}/position", response_model=NeuralImprint)
async def update_node_position(
    processor_id: UUID,
    imprint_id: UUID,
    position: NodePositionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await update_node_position_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        position=position,
        db=db,
        current_user=current_user,
    )


__all__ = [
    "router",
    "get_corpus_graph",
    "list_corpus_edges",
    "create_corpus_edge",
    "delete_corpus_edge",
    "update_node_position",
    "get_corpus_graph_impl",
    "list_corpus_edges_impl",
    "create_corpus_edge_impl",
    "delete_corpus_edge_impl",
    "update_node_position_impl",
]


async def get_corpus_graph_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    try:
        graph_data = await crud_corpus.get_graph_data(db=db, user_id=current_user.user_id, processor_id=processor_id)
        visible_nodes = [
            node for node in graph_data.get("nodes", []) if str(node.get("type", "") or "").strip().lower() != "tag"
        ]
        visible_node_ids = {str(node.get("id")) for node in visible_nodes}
        visible_edges = [
            edge
            for edge in graph_data.get("edges", [])
            if str(edge.get("type", "") or "").strip().lower() != "tagged_with"
            and str(edge.get("source")) in visible_node_ids
            and str(edge.get("target")) in visible_node_ids
        ]
        return {"nodes": visible_nodes, "edges": visible_edges}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"그래프 데이터 조회 실패: {str(e)}"
        )


async def list_corpus_edges_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    try:
        edges = await crud_corpus.get_edges_by_processor_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
        )
        return [edge for edge in edges if _is_visible_corpus_edge(edge)]
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"엣지 목록 조회 실패: {str(e)}")


async def create_corpus_edge_impl(
    *,
    processor_id: UUID,
    edge_data: CorpusEdgeCreate,
    db: AsyncSession,
    current_user: User,
):
    try:
        source = await crud_corpus.get_imprint_scoped(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=edge_data.source_id,
        )
        target = await crud_corpus.get_imprint_scoped(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=edge_data.target_id,
        )
        if source is None or target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="source와 target은 동일한 사용자 + 프로세서 Corpus partition에 속해야 합니다.",
            )
        edge = await crud_corpus.create_edge_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            source_id=edge_data.source_id,
            target_id=edge_data.target_id,
            relation_type=edge_data.relation_type,
            provenance=edge_data.provenance,
            weight=edge_data.weight,
            is_directed=edge_data.is_directed,
        )
        await bump_corpus_content_revision(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
        )
        await db.commit()
        return edge
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"엣지 생성 실패: {str(e)}")


async def delete_corpus_edge_impl(*, processor_id: UUID, edge_id: UUID, db: AsyncSession, current_user: User):
    try:
        success = await crud_corpus.delete_edge_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            edge_id=edge_id,
        )
        if not success:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="엣지를 찾을 수 없습니다.")
        await bump_corpus_content_revision(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
        )
        await db.commit()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"엣지 삭제 실패: {str(e)}")


async def update_node_position_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    position: NodePositionUpdate,
    db: AsyncSession,
    current_user: User,
):
    try:
        imprint = await crud_corpus.update_node_position_scoped(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            x=position.x,
            y=position.y,
        )
        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="노드를 찾을 수 없습니다.")
        await db.commit()
        return imprint
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"노드 위치 업데이트 실패: {str(e)}"
        )
