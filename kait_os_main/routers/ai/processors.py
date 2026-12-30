# 파일명: routers/processors.py

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

# --- Organic Sync ---
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.common.session_compaction_config import promote_token_settings_to_root
from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES
from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry

# --- Memory System Hooks (선택적) ---
from kait_os_main.core.memory import enqueue_processor_indexing
from kait_os_main.crud.ai import crud_cognitive_architecture, crud_context_filter
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_ownership

# --- 프로젝트의 핵심 모듈들을 import ---
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit, ProcessorUnitCreate, ProcessorUnitUpdate
from kait_os_main.schemas.processor_duplication import ProcessorUnitDuplicateRequest
from kait_os_main.schemas.processor_config_presets import (
    ProcessorConfigPresetActivationResult,
    ProcessorConfigPresetCollection,
    ProcessorConfigPresetCreate,
    ProcessorConfigPresetRename,
    ProcessorConfigPresetSaveCurrent,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_all_available_tool_names as _get_all_available_tool_names,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_available_tool_names_and_alias_map,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_all_native_tool_names as _get_all_native_tool_names,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_all_system_utcp_tool_names as _get_all_system_utcp_tool_names,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    reconcile_processor_allowed_tools,
    split_valid_invalid_allowed_tools,
)
from kait_os_main.services.ai.perception_pipeline_support import resolve_perception_pipeline_refs
from kait_os_main.services.ai.processor_duplication import build_duplicate_create_payload
from kait_os_main.services.ai.processor_update_support import normalize_llm_config

from kait_os_main.services.ai import processor_config_presets as processor_config_preset_service
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)

router = APIRouter()
_REMOVED_PERSISTED_PROCESSOR_TYPES = {"script"}


def _is_removed_persisted_processor_type(value: Any) -> bool:
    normalized = str(getattr(value, "value", value) or "").strip().lower()
    return normalized in _REMOVED_PERSISTED_PROCESSOR_TYPES


def get_all_native_tool_names() -> set:
    """
    모든 LLM 프로바이더의 네이티브 도구 이름을 가져옵니다.

    네이티브 도구: grounding, code_execution, web_search, file_search 등
    프로바이더 manifest.json의 native_tools에서 로드합니다.

    Returns:
        set: 모든 네이티브 도구의 type 값 집합
    """
    return _get_all_native_tool_names()


def get_all_system_utcp_tool_names() -> set[str]:
    """
    시스템 UTCP 도구 이름을 실행 레지스트리 기준으로 조회합니다.

    기존 `load_all_tools()`(파일 스캔) 대신 런타임 레지스트리를 사용하여
    실제 바인딩/실행 경로와 동일한 단일 진실(SSoT)을 따릅니다.
    """
    return _get_all_system_utcp_tool_names()


async def get_all_available_tool_names(db: AsyncSession, user_id: UUID) -> set:
    """
    모든 사용 가능한 도구 이름을 가져옵니다.

    포함 대상:
    1. UTCP 도구 (시스템 도구)
    2. 사용자 커스텀 도구 (MCP 도구 포함)
    3. 프로바이더 네이티브 도구 (grounding, code_execution 등)
    """
    return await _get_all_available_tool_names(db=db, user_id=user_id)


async def validate_allowed_tools(allowed_tools: list[str], db: AsyncSession, user_id: UUID) -> list[str]:
    """
    allowed_tools에서 존재하지 않는 도구를 필터링합니다.
    존재하지 않는 도구는 바인딩되지 않습니다.

    검증 대상:
    1. UTCP 도구 (시스템 도구)
    2. 사용자 커스텀 도구 (MCP 도구 포함)
    3. 프로바이더 네이티브 도구 (grounding, code_execution, web_search 등)
    """
    if not allowed_tools:
        return []

    valid_tools, invalid_tools = await split_valid_invalid_allowed_tools(
        allowed_tools,
        db=db,
        user_id=user_id,
    )

    if invalid_tools:
        logger.warning(f"[ToolValidation] 존재하지 않는 도구 무시됨: {invalid_tools}")

    return valid_tools


@router.get("/types", response_model=list[dict[str, Any]])
async def list_processor_types(
    current_user: User = Depends(get_current_active_user),
) -> list[dict[str, Any]]:
    """Return metadata for all available processor types."""
    registry = ProcessorTypeRegistry()
    return registry.list_types_with_metadata()


@router.get("/types/{type_name}/manifest", response_model=dict[str, Any])
async def get_processor_type_manifest(
    type_name: str,
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Return manifest (or deprecated description) for a specific processor type."""
    registry = ProcessorTypeRegistry()
    details = registry.get_manifest(type_name) or registry.describe_all().get(type_name)
    if details:
        return details
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Processor type not found")


@router.post("/", response_model=ProcessorUnit, status_code=status.HTTP_201_CREATED)
async def create_processor_unit(
    processor_data: ProcessorUnitCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),  # <-- [수정] 실제 인증 적용
):
    """새로운 처리 장치(Processor Unit)를 생성합니다."""
    try:
        # ✅ config 정규화: llm_provider nested → FLAT 구조
        if processor_data.processor_type == "llm" and processor_data.config:
            processor_data.config = normalize_llm_config(processor_data.config)

        # [✨ 기본 감각 세트 자동 장착 ✨]
        # 비어있으면 기본값, 하나라도 있으면 그대로 사용
        if processor_data.processor_type not in CONTEXT_FREE_PROCESSOR_TYPES and not processor_data.perception_pipeline:
            default_names = [
                "System Prompt Filter",
                "Chat History Filter",
                "User Prompt Filter",
            ]
            ids = []
            for name in default_names:
                f = await crud_context_filter.get_filter_by_name(db, name=name)
                if f:
                    ids.append(f.filter_id)
            processor_data.perception_pipeline = ids

        # 🔒 allowed_tools 검증: 존재하지 않는 도구는 바인딩하지 않음 (UTCP + 사용자 도구)
        if processor_data.allowed_tools:
            processor_data.allowed_tools = await validate_allowed_tools(
                processor_data.allowed_tools, db, current_user.user_id
            )

        # user_id를 current_user 객체에서 직접 가져옴
        processor = await crud_cognitive_architecture.create_processor_unit(
            db=db, user_id=current_user.user_id, processor_data=processor_data
        )
        await db.commit()  # Router에서 commit 처리

        # Memory System: 인덱싱 예약 (선택적, 실패해도 무시)
        await enqueue_processor_indexing(processor.processor_id, "upsert")

        # Organic Sync: 프로세서 생성 이벤트 발송
        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_processor_event(
                    action="created",
                    processor_id=str(processor.processor_id),
                    data={"name": processor.name, "processor_type": processor.processor_type},
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit processor create event: {e}")

        # ✅ [FIX] CREATE 응답에서도 sanitize하지 않음 - 프로젝트 파일 보존
        return processor
    except HTTPException:
        raise
    except (ValidationError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"처리 장치 생성에 실패했습니다: {str(e)}",
        ) from e


@router.post("/{processor_id}/duplicate", response_model=ProcessorUnit, status_code=status.HTTP_201_CREATED)
async def duplicate_processor_unit(
    processor_id: UUID,
    payload: ProcessorUnitDuplicateRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Copy one owned Processor into a new, independent Processor.

    The copy owns its model config, hard-bound tools, skills/sub-agent approvals,
    context filters and config presets, so later edits on either side stay local.
    """
    source = await get_or_404(
        crud_cognitive_architecture.get_processor_unit,
        db=db,
        processor_id=processor_id,
        detail="처리 장치를 찾을 수 없습니다.",
    )
    verify_ownership(source, current_user.user_id, "처리 장치")

    if _is_removed_persisted_processor_type(source.processor_type):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="제거된 processor_type은 복제할 수 없습니다.",
        )

    request = payload or ProcessorUnitDuplicateRequest()
    try:
        duplicate = build_duplicate_create_payload(
            source,
            name=request.name,
            description=request.description,
            description_provided="description" in request.model_fields_set,
        )
        create_data = duplicate.create

        # The stored source config is already canonical; normalizing again keeps a
        # legacy nested llm_provider config from being copied in its old shape.
        if create_data.processor_type == "llm" and create_data.config:
            create_data.config = normalize_llm_config(create_data.config)

        # Same validation the create path applies: tools that no longer exist are
        # dropped instead of being copied as dead bindings.
        if create_data.allowed_tools:
            create_data.allowed_tools = await validate_allowed_tools(
                create_data.allowed_tools, db, current_user.user_id
            )

        processor = await crud_cognitive_architecture.create_processor_unit(
            db=db, user_id=current_user.user_id, processor_data=create_data
        )

        # Presets are Processor-owned snapshot keys, so the copy carries remapped ids
        # and points its active preset at the copied snapshot rather than the source's.
        if duplicate.config_presets:
            processor.config_presets = duplicate.config_presets
            processor.active_config_preset_id = duplicate.active_config_preset_id

        await db.commit()
        await db.refresh(processor)

        await enqueue_processor_indexing(processor.processor_id, "upsert")

        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_processor_event(
                    action="created",
                    processor_id=str(processor.processor_id),
                    data={
                        "name": processor.name,
                        "processor_type": processor.processor_type,
                        "duplicated_from": str(processor_id),
                    },
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit processor duplicate event: {e}")

        return processor
    except HTTPException:
        raise
    except (ValidationError, ValueError) as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    except Exception as e:
        await db.rollback()
        logger.error(f"[Processor Duplicate Error] {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"처리 장치 복제에 실패했습니다: {str(e)}",
        ) from e


@router.get("/", response_model=list[ProcessorUnit])
async def list_my_processor_units(
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),  # <-- [수정] 실제 인증 적용
):
    """현재 사용자가 소유한 모든 처리 장치를 조회합니다."""
    try:
        # 이제 임시 로직이 아닌, 실제 사용자 ID로 조회
        all_processors = await crud_cognitive_architecture.list_processor_units(db=db, user_id=current_user.user_id)
        # Pagination 적용
        visible_processors = [
            processor
            for processor in all_processors
            if not _is_removed_persisted_processor_type(processor.processor_type)
        ]
        processors = visible_processors[skip : skip + limit]

        # 🔄 allowed_tools 일괄 정리: 존재하지 않는 도구 제거 (UTCP + MCP 도구 포함)
        available_tool_names, user_tool_alias_map = await get_available_tool_names_and_alias_map(
            db,
            current_user.user_id,
        )

        changed = False
        for processor in processors:
            reconcile = await reconcile_processor_allowed_tools(
                db=db,
                processor=processor,
                user_id=current_user.user_id,
                available_tool_names=available_tool_names,
                user_tool_alias_map=user_tool_alias_map,
            )
            if reconcile["removed_tools"]:
                changed = True
                logger.warning(
                    f"[ProcessorUnit {processor.processor_id}] 존재하지 않는 도구 제거: {reconcile['removed_tools']}"
                )

        # get_db는 auto-commit을 하지 않으므로 조회 경로 정리도 명시적으로 커밋해야 영속화됩니다.
        if changed:
            await db.commit()

        return processors
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"처리 장치 목록 조회에 실패했습니다: {str(e)}"
        )


@router.get("/{processor_id}", response_model=ProcessorUnit)
async def get_processor_unit(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 처리 장치를 조회합니다."""
    import logging

    logger = logging.getLogger(__name__)

    processor = await get_or_404(
        crud_cognitive_architecture.get_processor_unit,
        db=db,
        processor_id=processor_id,
        detail="처리 장치를 찾을 수 없습니다.",
    )
    verify_ownership(processor, current_user.user_id, "처리 장치")

    if _is_removed_persisted_processor_type(processor.processor_type):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="processor_type 'script'는 제거되었습니다. 그래프의 'script_node'를 사용하세요.",
        )

    # 🔄 allowed_tools 자동 정리: 존재하지 않는 도구 제거 (UTCP + MCP 도구 포함)
    if processor.allowed_tools:
        available_tool_names = await get_all_available_tool_names(db, current_user.user_id)
        reconcile = await reconcile_processor_allowed_tools(
            db=db,
            processor=processor,
            user_id=current_user.user_id,
            available_tool_names=available_tool_names,
        )
        if reconcile["removed_tools"]:
            logger.warning(f"[ProcessorUnit {processor_id}] 존재하지 않는 도구 제거: {reconcile['removed_tools']}")
            await db.commit()

    return processor


@router.put("/{processor_id}", response_model=ProcessorUnit)
@router.patch("/{processor_id}", response_model=ProcessorUnit)  # PATCH도 지원
async def update_processor_unit(
    processor_id: UUID,
    processor_data: dict[str, Any],  # Raw dict to preprocess perception_pipeline
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """처리 장치를 업데이트합니다."""
    import logging

    logger = logging.getLogger(__name__)

    # 기존 처리 장치 확인 및 소유권 검증
    existing_processor = await get_or_404(
        crud_cognitive_architecture.get_processor_unit,
        db=db,
        processor_id=processor_id,
        detail="처리 장치를 찾을 수 없습니다.",
    )
    verify_ownership(existing_processor, current_user.user_id, "처리 장치")

    if _is_removed_persisted_processor_type(existing_processor.processor_type):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="processor_type 'script'는 제거되었습니다. 그래프의 'script_node'를 사용하세요.",
        )

    try:
        # ✅ config 정규화: llm_provider nested → FLAT 구조
        effective_type = processor_data.get("processor_type") or existing_processor.processor_type
        if effective_type == "llm" and processor_data.get("config"):
            processor_data["config"] = normalize_llm_config(processor_data["config"])

        # [✨ NEW] perception_pipeline 전처리: 필터명/UUID ref -> UUID 리스트
        if "perception_pipeline" in processor_data and processor_data["perception_pipeline"]:
            processor_data["perception_pipeline"] = await resolve_perception_pipeline_refs(
                db,
                user_id=current_user.user_id,
                pipeline_input=processor_data["perception_pipeline"],
                raise_http=True,
            )

        # 🔒 allowed_tools 검증: 존재하지 않는 도구는 바인딩하지 않음 (UTCP + 사용자 도구)
        if "allowed_tools" in processor_data and processor_data["allowed_tools"]:
            processor_data["allowed_tools"] = await validate_allowed_tools(
                processor_data["allowed_tools"], db, current_user.user_id
            )

        # Pydantic 모델로 변환
        validated_data = ProcessorUnitUpdate(**processor_data)
        merge_jsonb = request.method.upper() == "PATCH"

        updated = await crud_cognitive_architecture.update_processor_unit(
            db=db,
            processor_id=processor_id,
            processor_data=validated_data,
            merge_jsonb=merge_jsonb,
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="처리 장치를 업데이트하는 데 실패했거나 찾을 수 없습니다."
            )
        await db.commit()  # ✅ UPDATE도 commit 필요!
        await db.refresh(updated)  # 최신 데이터로 새로고침

        # Memory System: 인덱싱 예약 (선택적, 실패해도 무시)
        await enqueue_processor_indexing(processor_id, "upsert")

        # Organic Sync: 프로세서 수정 이벤트 발송
        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_processor_event(
                    action="updated",
                    processor_id=str(processor_id),
                    data={"name": updated.name, "processor_type": updated.processor_type},
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit processor update event: {e}")

        # ✅ [FIX] UPDATE 응답에서는 sanitize하지 않음 - 프로젝트 파일 보존
        return updated
    except HTTPException:
        raise
    except (ValidationError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    except Exception as e:
        import traceback

        logger.error(f"[Processor Update Error] {traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"처리 장치 업데이트에 실패했습니다: {str(e)}"
        )


@router.get("/{processor_id}/config-presets", response_model=ProcessorConfigPresetCollection)
async def list_processor_config_presets(
    processor_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List named config-only presets owned by one Processor."""
    try:
        return await processor_config_preset_service.list_presets(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
        )
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post(
    "/{processor_id}/config-presets",
    response_model=ProcessorConfigPresetCollection,
    status_code=status.HTTP_201_CREATED,
)
async def create_processor_config_preset(
    processor_id: UUID,
    payload: ProcessorConfigPresetCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Capture a named config snapshot without changing the active runtime config."""
    try:
        result = await processor_config_preset_service.create_preset(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
            name=payload.name,
            config=payload.config,
        )
        await db.commit()
        return result
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (ValidationError, ValueError) as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.put(
    "/{processor_id}/config-presets/{preset_id}/save-current",
    response_model=ProcessorConfigPresetCollection,
)
async def save_current_processor_config_preset(
    processor_id: UUID,
    preset_id: UUID,
    payload: ProcessorConfigPresetSaveCurrent,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Replace one preset snapshot with the supplied draft or persisted config."""
    try:
        result = await processor_config_preset_service.save_current_preset(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
            preset_id=preset_id,
            config=payload.config,
        )
        await db.commit()
        return result
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (ValidationError, ValueError) as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.patch(
    "/{processor_id}/config-presets/{preset_id}",
    response_model=ProcessorConfigPresetCollection,
)
async def rename_processor_config_preset(
    processor_id: UUID,
    preset_id: UUID,
    payload: ProcessorConfigPresetRename,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Rename one Processor-owned preset without changing its snapshot."""
    try:
        result = await processor_config_preset_service.rename_preset(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
            preset_id=preset_id,
            name=payload.name,
        )
        await db.commit()
        return result
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post(
    "/{processor_id}/config-presets/{preset_id}/activate",
    response_model=ProcessorConfigPresetActivationResult,
)
async def activate_processor_config_preset(
    processor_id: UUID,
    preset_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Replace canonical Processor.config; in-flight executions keep their resolved config."""
    try:
        processor, collection = await processor_config_preset_service.activate_preset(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
            preset_id=preset_id,
        )
        await db.commit()
        await db.refresh(processor)
        await enqueue_processor_indexing(processor_id, "upsert")

        channel = get_global_channel()
        if channel:
            try:
                emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
                await emitter.emit_processor_event(
                    action="updated",
                    processor_id=str(processor_id),
                    data={"name": processor.name, "processor_type": processor.processor_type},
                )
            except Exception as exc:
                logger.warning("[OrganicSync] Failed to emit preset activation event: %s", exc)

        return ProcessorConfigPresetActivationResult(processor=processor, presets=collection)
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (ValidationError, ValueError) as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.delete(
    "/{processor_id}/config-presets/{preset_id}",
    response_model=ProcessorConfigPresetCollection,
)
async def delete_processor_config_preset(
    processor_id: UUID,
    preset_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Delete one preset; deleting the active preset clears only the pointer."""
    try:
        result = await processor_config_preset_service.delete_preset(
            db=db,
            processor_id=processor_id,
            user_id=current_user.user_id,
            preset_id=preset_id,
        )
        await db.commit()
        return result
    except processor_config_preset_service.ProcessorConfigPresetError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.delete("/{processor_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_processor_unit(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """처리 장치를 삭제합니다."""
    # 기존 처리 장치 확인 및 소유권 검증
    existing_processor = await get_or_404(
        crud_cognitive_architecture.get_processor_unit,
        db=db,
        processor_id=processor_id,
        detail="처리 장치를 찾을 수 없습니다.",
    )
    verify_ownership(existing_processor, current_user.user_id, "처리 장치")

    # 삭제 전 이름 저장 (이벤트용)
    processor_name = existing_processor.name

    await crud_cognitive_architecture.delete_processor_unit(db=db, processor_id=processor_id)
    await db.commit()

    # Memory System: 인덱스에서 삭제 (선택적, 실패해도 무시)
    await enqueue_processor_indexing(processor_id, "delete")

    # Organic Sync: 프로세서 삭제 이벤트 발송
    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(current_user.user_id), global_channel=channel)
            await emitter.emit_processor_event(
                action="deleted", processor_id=str(processor_id), data={"name": processor_name}
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit processor delete event: {e}")
