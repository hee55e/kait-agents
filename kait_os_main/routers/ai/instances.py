# 파일명: routers/instances.py

import asyncio
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

# --- 실제 인증 함수 import ---
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel

# --- Memory System Hooks (선택적) ---
from kait_os_main.core.memory import enqueue_ai_instance_indexing
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.auth import crud_ai_instance_tokens, crud_user
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_ownership

# --- 프로젝트의 핵심 모듈들을 import ---
from kait_os_main.schemas.ai_instance_tokens import (
    AIInstanceTokenCreate,
    AIInstanceTokenCreateResponse,
    AIInstanceTokenListResponse,
    AIInstanceTokenResponse,
)
from kait_os_main.schemas.cognitive_architecture import AIInstance, AIInstanceCreate, AIInstanceUpdate

# --- 그래프 검증 ---
from kait_os_main.services.ai.favorite_instances import (
    add_favorite_ai_instance_id,
    apply_ai_instance_favorite_flag,
    apply_ai_instance_favorite_flags,
    get_favorite_ai_instance_ids,
    normalize_favorite_ai_instance_ids,
    remove_favorite_ai_instance_id,
    set_favorite_ai_instance_ids,
)
from kait_os_main.services.ai.graph_validator import validate_graph_edges
from kait_os_main.services.board.service import board_service
from kait_os_main.services.events.trigger_loader_service import get_trigger_loader_service
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


class FavoriteAIInstancesReplaceRequest(BaseModel):
    favorite_ai_instance_ids: list[str] = Field(default_factory=list)


async def _get_current_user_favorite_ai_instance_ids(
    db: AsyncSession,
    *,
    user_id: UUID,
    owned_ai_instance_ids: set[str] | None = None,
) -> tuple[list[str], bool]:
    db_user = await crud_user.get_user(db, user_id)
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")

    if owned_ai_instance_ids is None:
        owned_instances = await crud_cognitive_architecture.list_ai_instances(db=db, user_id=user_id)
        owned_ai_instance_ids = {str(instance.ai_instance_id) for instance in owned_instances}

    favorite_ids = get_favorite_ai_instance_ids(db_user)
    filtered_favorite_ids = [favorite_id for favorite_id in favorite_ids if favorite_id in owned_ai_instance_ids]
    changed = filtered_favorite_ids != favorite_ids
    if changed:
        set_favorite_ai_instance_ids(db_user, filtered_favorite_ids)

    return filtered_favorite_ids, changed


async def _apply_current_user_favorite_flags(
    db: AsyncSession,
    *,
    user_id: UUID,
    instances: list[Any],
) -> tuple[list[Any], bool]:
    favorite_ids, changed = await _get_current_user_favorite_ai_instance_ids(
        db,
        user_id=user_id,
    )
    apply_ai_instance_favorite_flags(instances, favorite_ids)
    return instances, changed


async def _apply_current_user_favorite_flag(
    db: AsyncSession,
    *,
    user_id: UUID,
    instance: Any,
) -> tuple[Any, bool]:
    favorite_ids, changed = await _get_current_user_favorite_ai_instance_ids(
        db,
        user_id=user_id,
    )
    apply_ai_instance_favorite_flag(instance, favorite_ids)
    return instance, changed


async def validate_cognitive_pipeline(db: AsyncSession, user_id: UUID, processor_ids: dict[str, Any]) -> bool:
    """
    인지 파이프라인에 포함된 모든 프로세서 검증.
    Graph JSON {nodes: {id: {processor_id, ...}}, edges: [...], entry_node_id: str}

    빈 파이프라인 허용 (Tool Node만으로 구성하거나 나중에 추가 가능)
    """
    if not processor_ids:
        # 빈 파이프라인 허용
        return True

    # 수집 대상 ID들
    collected: list[UUID] = []
    if isinstance(processor_ids, dict):
        nodes = (processor_ids or {}).get("nodes", {})
        # Handle both dict and list formats for nodes
        node_list = nodes.values() if isinstance(nodes, dict) else nodes
        for node in node_list:
            if not isinstance(node, dict):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="그래프 노드는 JSON 객체여야 합니다.",
                )
            pid = node.get("processor_id")
            if not pid:
                continue
            if isinstance(pid, str):
                try:
                    from uuid import UUID as _UUID

                    pid = _UUID(pid)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="그래프 processor_id는 유효한 UUID여야 합니다.",
                    ) from exc
            elif not isinstance(pid, UUID):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="그래프 processor_id는 유효한 UUID여야 합니다.",
                )
            collected.append(pid)

    # 노드가 있지만 processor_id가 없어도 허용 (Tool Node 전용)

    for processor_id in collected:
        processor = await crud_cognitive_architecture.get_processor_unit(db=db, processor_id=processor_id)
        if not processor:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"처리 장치 {processor_id}를 찾을 수 없습니다."
            )
        if processor.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=f"처리 장치 {processor_id}에 접근할 권한이 없습니다."
            )

        # 인식 파이프라인은 저장 시 필수로 강제하지 않습니다.
        # 실행 시 컨텍스트 필터가 없으면 빈 컨텍스트로 동작하도록 오케스트레이터가 처리합니다.

    # 엣지 구조 검증
    if processor_ids and isinstance(processor_ids, dict):
        edges = processor_ids.get("edges", [])
        if edges:
            try:
                issues = validate_graph_edges(processor_ids)
                if issues:
                    # ✅ 그래프 구조 오류는 저장 차단 (데이터 무결성 보장)
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST, detail=f"그래프 엣지 구조 오류: {'; '.join(issues)}"
                    )
            except HTTPException:
                # ✅ 검증 실패는 저장 차단 (재발생)
                raise
            except Exception as e:
                logger.error(
                    "Edge validation failed unexpectedly; rejecting graph persistence: exception_type=%s",
                    type(e).__name__,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="그래프 엣지 검증 중 내부 오류가 발생했습니다.",
                ) from e

    return True


def _ai_instance_event_data(instance: Any, *, pipeline_updated: bool = False) -> dict[str, Any]:
    """Build the canonical additive AI-instance realtime projection."""
    data: dict[str, Any] = {
        "resource_id": str(instance.ai_instance_id),
        "name": instance.name,
        "description": instance.description,
        "purpose": getattr(instance, "purpose", None),
        "is_active": bool(getattr(instance, "is_active", True)),
        "profile_image_url": getattr(instance, "profile_image_url", None),
        "profile_image_urls": getattr(instance, "profile_image_urls", None) or [],
        "motion_avatar": getattr(instance, "motion_avatar", None),
        "category": instance.category,
    }
    if pipeline_updated:
        data["pipeline_updated"] = True
    return data


def _serialize_ai_token(token) -> AIInstanceTokenResponse:
    return AIInstanceTokenResponse.model_validate(token, from_attributes=True)


@router.post("/", response_model=AIInstance, status_code=status.HTTP_201_CREATED)
async def create_ai_instance(
    instance_data: AIInstanceCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    처리 장치들을 조립하여 새로운 AI 인스턴스를 생성합니다.
    인지 파이프라인에 포함된 모든 처리 장치의 소유권을 검증합니다.
    """
    try:
        user_id = current_user.user_id

        # 인지 파이프라인 검증 (프론트엔드에서 제공한 구조를 그대로 사용)
        await validate_cognitive_pipeline(db, user_id, instance_data.cognitive_pipeline)

        # AI 인스턴스 생성
        ai_instance = await crud_cognitive_architecture.create_ai_instance(
            db=db, user_id=user_id, ai_data=instance_data
        )

        await db.commit()  # ✅ 트랜잭션 커밋 필수!
        await db.refresh(ai_instance)  # 최신 데이터로 새로고침

        # Memory System: 인덱싱 예약 (선택적, 실패해도 무시)
        await enqueue_ai_instance_indexing(ai_instance.ai_instance_id, "upsert")

        # Organic Sync: AI 인스턴스 생성 이벤트 발송
        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_ai_instance_event(
                    action="created",
                    ai_instance_id=str(ai_instance.ai_instance_id),
                    data=_ai_instance_event_data(ai_instance),
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit AI instance create event: {e}")

        ai_instance, favorites_changed = await _apply_current_user_favorite_flag(
            db,
            user_id=current_user.user_id,
            instance=ai_instance,
        )
        if favorites_changed:
            await db.commit()

        return ai_instance
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"AI 인스턴스 생성에 실패했습니다: {str(e)}"
        )


@router.put("/favorites", response_model=list[AIInstance])
async def replace_favorite_ai_instances(
    payload: FavoriteAIInstancesReplaceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """현재 사용자의 AI 즐겨찾기 목록을 교체합니다."""
    all_instances = await crud_cognitive_architecture.list_ai_instances(db=db, user_id=current_user.user_id)
    owned_ids = {str(instance.ai_instance_id) for instance in all_instances}
    normalized_ids = normalize_favorite_ai_instance_ids(payload.favorite_ai_instance_ids)
    favorite_ids = [favorite_id for favorite_id in normalized_ids if favorite_id in owned_ids]

    db_user = await crud_user.get_user(db, current_user.user_id)
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="사용자를 찾을 수 없습니다.")

    set_favorite_ai_instance_ids(db_user, favorite_ids)
    apply_ai_instance_favorite_flags(all_instances, favorite_ids)
    await db.commit()
    return all_instances


@router.post("/{ai_instance_id}/favorite", response_model=AIInstance)
async def favorite_ai_instance(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 AI 인스턴스를 현재 사용자의 즐겨찾기에 추가합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    favorite_ids, _ = await _get_current_user_favorite_ai_instance_ids(db, user_id=current_user.user_id)
    favorite_ids = add_favorite_ai_instance_id(current_user, str(ai_instance_id)) if str(ai_instance_id) not in favorite_ids else favorite_ids
    apply_ai_instance_favorite_flag(ai_instance, favorite_ids)
    await db.commit()
    return ai_instance


@router.delete("/{ai_instance_id}/favorite", response_model=AIInstance)
async def unfavorite_ai_instance(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 AI 인스턴스를 현재 사용자의 즐겨찾기에서 제거합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    favorite_ids, _ = await _get_current_user_favorite_ai_instance_ids(db, user_id=current_user.user_id)
    favorite_ids = remove_favorite_ai_instance_id(current_user, str(ai_instance_id)) if str(ai_instance_id) in favorite_ids else favorite_ids
    apply_ai_instance_favorite_flag(ai_instance, favorite_ids)
    await db.commit()
    return ai_instance


@router.get("/", response_model=list[AIInstance])
async def list_my_ai_instances(
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """현재 사용자가 소유한 모든 AI 인스턴스를 조회합니다."""
    try:
        # 현재 사용자의 AI 인스턴스만 반환
        all_instances = await crud_cognitive_architecture.list_ai_instances(db=db, user_id=current_user.user_id)
        all_instances, favorites_changed = await _apply_current_user_favorite_flags(
            db,
            user_id=current_user.user_id,
            instances=all_instances,
        )
        if favorites_changed:
            await db.commit()
        return all_instances[skip : skip + limit]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI 인스턴스 목록 조회에 실패했습니다: {str(e)}"
        )


@router.get("/{ai_instance_id}", response_model=AIInstance)
async def get_ai_instance(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 AI 인스턴스를 조회합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")
    ai_instance, favorites_changed = await _apply_current_user_favorite_flag(
        db,
        user_id=current_user.user_id,
        instance=ai_instance,
    )
    if favorites_changed:
        await db.commit()
    return ai_instance


@router.get("/{ai_instance_id}/tokens", response_model=AIInstanceTokenListResponse)
async def list_ai_instance_tokens(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> AIInstanceTokenListResponse:
    """특정 AI 인스턴스에 발급된 토큰 목록 조회."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    tokens = await crud_ai_instance_tokens.get_ai_instance_tokens(
        db,
        user_id=current_user.user_id,
        ai_instance_id=ai_instance_id,
    )
    return AIInstanceTokenListResponse(tokens=[_serialize_ai_token(token) for token in tokens])


@router.post("/{ai_instance_id}/tokens", response_model=AIInstanceTokenCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_ai_instance_token(
    ai_instance_id: UUID,
    payload: AIInstanceTokenCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> AIInstanceTokenCreateResponse:
    """특정 AI 인스턴스 전용 토큰 발급 (원본 토큰은 이 시점에만 노출)."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="토큰 이름은 필수입니다.")

    token_obj, raw_token = await crud_ai_instance_tokens.create_ai_instance_token(
        db,
        user_id=current_user.user_id,
        ai_instance_id=ai_instance_id,
        name=name,
        description=payload.description,
    )
    await db.commit()
    await db.refresh(token_obj)

    base = _serialize_ai_token(token_obj)
    return AIInstanceTokenCreateResponse(**base.model_dump(), token=raw_token)


@router.delete("/{ai_instance_id}/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_ai_instance_token(
    ai_instance_id: UUID,
    token_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> None:
    """특정 AI 인스턴스 전용 토큰 폐기."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    revoked = await crud_ai_instance_tokens.revoke_ai_instance_token(
        db,
        token_id=token_id,
        user_id=current_user.user_id,
        ai_instance_id=ai_instance_id,
    )
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 토큰을 찾을 수 없습니다.")

    await db.commit()
    return None


@router.get("/{ai_instance_id}/with-processors")
async def get_ai_instance_with_processors(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
) -> dict[str, Any]:
    """AI 인스턴스와 연관된 처리 장치들을 함께 조회합니다."""
    # 소유권 확인을 위해 먼저 AI 인스턴스 조회
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    try:
        # AI 인스턴스와 프로세서들을 함께 조회
        raw = await crud_cognitive_architecture.get_ai_instance_with_processors(db=db, ai_instance_id=ai_instance_id)
        # Serialize ORM objects to Pydantic dicts to avoid 500 errors
        from kait_os_main.crud.ai import crud_context_filter
        from kait_os_main.schemas.cognitive_architecture import AIInstance as AIInstanceSchema
        from kait_os_main.schemas.cognitive_architecture import ProcessorUnit as ProcessorSchema

        ai_instance = AIInstanceSchema.model_validate(raw["ai_instance"]).model_dump()
        processors_raw = raw.get("processors", [])

        # 프로세서의 perception_pipeline UUID를 필터 이름으로 변환
        processors = []
        for p in processors_raw:
            p_dict = ProcessorSchema.model_validate(p).model_dump()

            # perception_pipeline UUID를 필터 이름으로 변환
            filter_names = []
            has_workspace_filter = False
            has_project_filter = False

            original_pipeline = p_dict.get("perception_pipeline", [])
            logger.info(f"[Filter Debug] Processor '{p_dict.get('name')}' has perception_pipeline: {original_pipeline}")

            if original_pipeline:
                for filter_id in original_pipeline:
                    try:
                        logger.info(f"[Filter Debug] Looking up filter_id: {filter_id}")
                        context_filter = await crud_context_filter.get_filter(db, filter_id)
                        if context_filter:
                            filter_name = context_filter.name
                            filter_names.append(filter_name)
                            logger.info(f"[Filter Debug] Resolved to: {filter_name}")

                            # 필터 타입 체크 (프론트엔드 편의성)
                            # 대소문자 구분 없이, 공백/언더스코어 모두 허용
                            filter_name_lower = filter_name.lower().replace(" ", "_")
                            if "workspace" in filter_name_lower and "filter" in filter_name_lower:
                                has_workspace_filter = True
                                logger.info("[Filter Debug] ✓ workspace_filter detected!")
                            if "project" in filter_name_lower and "filter" in filter_name_lower:
                                has_project_filter = True
                                logger.info("[Filter Debug] ✓ project_filter detected!")
                        else:
                            logger.warning(f"[Filter Debug] Filter {filter_id} not found in context_filters table")
                    except Exception as e:
                        logger.error(f"[Filter Debug] Error resolving filter {filter_id}: {e}")

                # perception_pipeline을 필터 이름 배열로 교체 (프론트엔드 호환성)
                p_dict["perception_pipeline"] = filter_names

            logger.info(
                f"[Filter Debug] Final flags - workspace: {has_workspace_filter}, project: {has_project_filter}"
            )

            # 프론트엔드가 쉽게 확인할 수 있도록 명시적 플래그 추가
            p_dict["has_workspace_filter"] = has_workspace_filter
            p_dict["has_project_filter"] = has_project_filter

            processors.append(p_dict)

        return {"ai_instance": ai_instance, "processors": processors}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI 인스턴스 상세 조회에 실패했습니다: {str(e)}"
        )


@router.put("/{ai_instance_id}", response_model=AIInstance)
async def update_ai_instance(
    ai_instance_id: UUID,
    instance_data: AIInstanceUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """AI 인스턴스를 업데이트합니다."""
    user_id = current_user.user_id

    # 기존 AI 인스턴스 확인 및 소유권 검증
    existing_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(existing_instance, user_id, "AI 인스턴스")

    try:
        # 새로운 인지 파이프라인 검증 (변경된 경우만)
        pipeline_updated = instance_data.cognitive_pipeline is not None
        if pipeline_updated:
            await validate_cognitive_pipeline(db, user_id, instance_data.cognitive_pipeline)

        # 업데이트 수행
        updated_instance = await crud_cognitive_architecture.update_ai_instance(
            db=db, ai_instance_id=ai_instance_id, ai_data=instance_data
        )

        await db.commit()  # ✅ UPDATE 후 commit 필요!
        await db.refresh(updated_instance)  # 최신 데이터로 새로고침

        # Trigger reload (pipeline 변경 시)
        if pipeline_updated:
            try:
                trigger_loader = get_trigger_loader_service()
                await trigger_loader.load_triggers_for_instance(updated_instance)
            except Exception as e:
                logger.warning("트리거 리로드 실패: %s", e)

        # Memory System: 인덱싱 예약 (선택적, 실패해도 무시)
        await enqueue_ai_instance_indexing(ai_instance_id, "upsert")

        # Organic Sync: AI 인스턴스 수정 이벤트 발송
        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_ai_instance_event(
                    action="updated",
                    ai_instance_id=str(ai_instance_id),
                    data=_ai_instance_event_data(updated_instance),
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit AI instance update event: {e}")

        updated_instance, favorites_changed = await _apply_current_user_favorite_flag(
            db,
            user_id=current_user.user_id,
            instance=updated_instance,
        )
        if favorites_changed:
            await db.commit()

        return updated_instance
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"AI 인스턴스 업데이트에 실패했습니다: {str(e)}"
        )


@router.delete("/{ai_instance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ai_instance(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """AI 인스턴스와 그 바인딩을 하나의 트랜잭션으로 삭제합니다."""
    try:
        existing_instance = await get_or_404(
            crud_cognitive_architecture.get_ai_instance,
            db=db,
            ai_instance_id=ai_instance_id,
            detail="AI 인스턴스를 찾을 수 없습니다.",
        )
        verify_ownership(existing_instance, current_user.user_id, "AI 인스턴스")

        db_user = await crud_user.get_user(db, current_user.user_id)
        if db_user:
            remove_favorite_ai_instance_id(db_user, str(ai_instance_id))

        # ChatSession rows cascade with the AI owner, so Session-bound Boards
        # cannot retain that doomed binding. Re-home every affected Board to
        # user scope before deleting the AI row, in the same transaction.
        await board_service.detach_ai_binding(
            db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            actor_id=str(current_user.user_id),
            preserve_session_binding=False,
            commit=False,
        )
        # Persist the Board-owned re-home revisions before AI deletion can
        # cascade ChatSession rows or apply FK SET NULL side effects.
        await db.flush()

        success = await crud_cognitive_architecture.delete_ai_instance(
            db=db,
            ai_instance_id=ai_instance_id,
            ai_instance=existing_instance,
        )
        if not success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="AI 인스턴스 삭제에 실패했습니다.",
            )

        await db.commit()
    except crud_cognitive_architecture.AIInstanceDeleteConflictError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_instance_runtime_active",
                "message": str(exc),
                "active_execution_ids": [str(execution_id) for execution_id, _ in exc.active_executions],
                "active_execution_statuses": sorted({execution_status for _, execution_status in exc.active_executions}),
                "protected_slot_states": exc.protected_slot_states,
            },
        ) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    # Commit 이후의 비권위적 read-model/event side effects.
    asyncio.create_task(enqueue_ai_instance_indexing(ai_instance_id, "delete"))

    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
            await emitter.emit_ai_instance_event(
                action="deleted",
                ai_instance_id=str(ai_instance_id),
                data={
                    "resource_id": str(ai_instance_id),
                    "name": existing_instance.name,
                },
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit AI instance delete event: {e}")

    return None


@router.put("/{ai_instance_id}/pipeline", response_model=AIInstance)
async def update_ai_instance_pipeline(
    ai_instance_id: UUID,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """AI 인스턴스의 인지 그래프(JSONB)를 저장/업데이트합니다.
    - 소유권 검증 및 그래프 내 processor_id 유효성 검증을 수행합니다.
    """
    # 기존 AI 인스턴스 확인 및 소유권 검증
    existing_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(existing_instance, current_user.user_id, "AI 인스턴스")

    try:
        # payload는 {..그래프..} 또는 {"pipeline_graph": {...}} 형태 모두 허용
        pipeline_graph: dict[str, Any] = (
            ((payload or {}).get("pipeline_graph") if isinstance(payload, dict) else None) or payload or {}
        )

        # 그래프 검증 (노드들에 선언된 processor_id들) - 빈 그래프 허용하되 노드가 있으면 검증
        try:
            nodes = (pipeline_graph or {}).get("nodes", {})
            if not isinstance(nodes, dict):
                nodes = {}
            # 노드가 비어있으면 검증 생략
            if len(nodes) == 0:
                pass
            else:
                # processor_id가 하나도 없다면 설계 진행 중으로 보고 검증 생략
                has_any_processor_ids = False
                # Handle both dict and list formats for nodes
                node_list = nodes.values() if isinstance(nodes, dict) else nodes
                for n in node_list:
                    if isinstance(n, dict) and n.get("processor_id"):
                        has_any_processor_ids = True
                        break
                if has_any_processor_ids:
                    await validate_cognitive_pipeline(db, current_user.user_id, pipeline_graph)
        except HTTPException:
            raise

        # Graph save owns only graph fields. Preserve the latest persisted trigger
        # definitions under a row lock instead of replacing the whole pipeline from
        # a potentially stale frontend snapshot.
        updated = await crud_cognitive_architecture.update_ai_instance_pipeline_fields(
            db=db,
            ai_instance_id=ai_instance_id,
            pipeline_fields=pipeline_graph,
        )
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")

        await db.commit()  # ✅ 그래프 업데이트 후 commit 필요!
        await db.refresh(updated)  # 최신 데이터로 새로고침

        # Trigger reload (pipeline 변경 시)
        try:
            trigger_loader = get_trigger_loader_service()
            await trigger_loader.load_triggers_for_instance(updated)
        except Exception as e:
            logger.warning("트리거 리로드 실패: %s", e)

        # Organic Sync: 파이프라인 변경도 AI 인스턴스 업데이트로 브로드캐스트
        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_ai_instance_event(
                    action="updated",
                    ai_instance_id=str(ai_instance_id),
                    data=_ai_instance_event_data(updated, pipeline_updated=True),
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit AI instance pipeline update event: {e}")

        updated, favorites_changed = await _apply_current_user_favorite_flag(
            db,
            user_id=current_user.user_id,
            instance=updated,
        )
        if favorites_changed:
            await db.commit()

        return updated
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"파이프라인 저장 실패: {str(e)}")


# ========================
# 스키마 호환성 검증 API
# ========================


@router.post("/{ai_instance_id}/graph/check-compatibility")
async def check_edge_compatibility(
    ai_instance_id: UUID,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    엣지 연결 전 노드 간 스키마 호환성 체크 (프론트엔드 실시간 피드백용)

    Request Body:
        {
            "source": "node_id",
            "target": "node_id"
        }

    Response:
        {
            "compatible": bool,
            "warnings": [],
            "errors": [],
            "suggestions": [],  # 변환 노드 제안
            "source_node": {...},
            "target_node": {...}
        }
    """
    # 소유권 검증
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    source = payload.get("source")
    target = payload.get("target")

    if not source or not target:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="source와 target 노드 ID가 필요합니다.")

    try:
        from kait_os_main.tools.handlers.ai_builder.graph_editor import GraphEditorHandler

        handler = GraphEditorHandler(db, str(ai_instance_id))
        return await handler.check_edge_compatibility(source, target)

    except Exception as e:
        logger.error(f"Schema compatibility check failed: {e}", exc_info=True)
        return {"compatible": True, "warnings": [f"검증 실패: {str(e)}"]}


@router.get("/{ai_instance_id}/graph/node/{node_id}/schema")
async def get_node_schema(
    ai_instance_id: UUID,
    node_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    특정 노드의 data_schema 조회 (프론트엔드 UI용)

    Response:
        {
            "node_id": str,
            "node_type": str,
            "schema": {
                "input": {"type": "...", ...},
                "output": {"type": "...", ...}
            }
        }
    """
    # 소유권 검증
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    try:
        from kait_os_main.tools.handlers.ai_builder.graph_editor import GraphEditorHandler

        handler = GraphEditorHandler(db, str(ai_instance_id))
        return await handler.get_node_schema(node_id)

    except Exception as e:
        logger.error(f"Node schema fetch failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"노드 스키마 조회 실패: {str(e)}"
        )


@router.post("/{ai_instance_id}/graph/validate-all-edges")
async def validate_all_edges_schema(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
) -> dict[str, Any]:
    """
    그래프의 모든 엣지에 대해 스키마 호환성 검증

    Response:
        {
            "is_valid": bool,
            "errors": [],
            "warnings": [],
            "suggestions": []
        }
    """
    # 소유권 검증
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    try:
        from kait_os_main.tools.handlers.ai_builder.graph_editor import GraphValidator

        pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}

        validator = GraphValidator(db=db)
        result = validator.validate_all_edges_schema(pipeline, strict=False)

        response = {"is_valid": result.is_valid, "errors": result.errors, "warnings": result.warnings}

        if hasattr(result, "suggestions") and result.suggestions:
            response["suggestions"] = result.suggestions

        return response

    except Exception as e:
        logger.error(f"All edges schema validation failed: {e}", exc_info=True)
        return {"is_valid": True, "warnings": [f"검증 실패: {str(e)}"], "errors": []}


# ========================
# Export/Import API
# ========================


@router.get("/{ai_instance_id}/export")
async def export_ai_instance(
    ai_instance_id: UUID,
    include_system_tools: bool = False,
    include_profile_image: bool = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    AI Instance를 JSON으로 내보내기

    Self-Modifying AI의 기반: AI가 자신의 "코드"(JSON)를 볼 수 있음.

    Args:
        ai_instance_id: AI Instance ID
        include_system_tools: 시스템 도구도 포함할지 (기본값: False)
        include_profile_image: 프로필 이미지 포함할지 (기본값: True)
            - True: base64 포함 (백업/이전용)
            - False: 제외 (AI 분석용, 토큰 절약)

    Returns:
        AIExportData: Export된 JSON 데이터
    """
    # 소유권 검증
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    try:
        from kait_os_main.services.ai.export_service import AIExportService

        export_data = await AIExportService.export_ai(
            db=db,
            ai_instance_id=ai_instance_id,
            user_id=current_user.user_id,
            include_system_tools=include_system_tools,
            include_profile_image=include_profile_image,
        )

        return AIExportService.prepare_export_payload(export_data)

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.error(f"AI export failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI 내보내기에 실패했습니다: {str(e)}"
        )


@router.post("/import")
async def import_ai_instance(
    import_request: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    Export된 JSON에서 AI Instance 가져오기

    Args:
        import_request: {
            "export_data": AIExportData,
            "new_name": Optional[str],
            "import_processors": bool = True,
            "import_filters": bool = True,
            "import_user_tools": bool = True,
            "skip_existing": bool = True
        }

    Returns:
        AIImportResult: Import 결과
    """
    try:
        from kait_os_main.schemas.ai_export import AIImportRequest
        from kait_os_main.services.ai.export_service import AIImportService

        # 요청 파싱
        request = AIImportRequest.model_validate(import_request)

        result = await AIImportService.import_ai(
            db=db,
            request=request,
            user_id=current_user.user_id,
        )

        if result.success:
            # Memory System: 인덱싱 예약 (선택적)
            if result.ai_instance_id:
                await enqueue_ai_instance_indexing(UUID(result.ai_instance_id), "upsert")

        return result.model_dump()

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"AI import failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI 가져오기에 실패했습니다: {str(e)}"
        )


@router.post("/import/validate")
async def validate_ai_import(
    export_data: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    Import 전 데이터 검증

    Args:
        export_data: AIExportData

    Returns:
        AIExportValidationResult: 검증 결과
    """
    try:
        from kait_os_main.schemas.ai_export import AIExportData
        from kait_os_main.services.ai.export_service import AIImportService

        # 데이터 파싱
        data = AIExportData.model_validate(export_data)

        result = await AIImportService.validate_import(
            db=db,
            export_data=data,
            user_id=current_user.user_id,
        )

        return result.model_dump()

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"AI import validation failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"검증에 실패했습니다: {str(e)}")
