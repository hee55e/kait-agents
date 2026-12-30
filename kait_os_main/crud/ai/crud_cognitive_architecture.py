# 파일명: crud/crud_cognitive_architecture.py

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import delete, event, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import Session

from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.db_models.session_runnable_slot import SessionRunnableSlot
from kait_os_main.schemas.cognitive_architecture import (
    AIInstanceCreate,
    AIInstanceUpdate,
    ProcessorUnitCreate,
    ProcessorUnitUpdate,
)
from kait_os_main.schemas.jsonb_validation import (
    auto_parse_json,
    validate_cognitive_pipeline,
    validate_perception_config,
    validate_processor_config,
)
from kait_os_main.schemas.profile_image import resolve_profile_image_state
from kait_os_main.services.ai.processor_config_preset_support import active_preset_matches_config
from kait_os_main.tools.allowed_tools import normalize_allowed_tool_names
from kait_os_main.utils.dict_helpers import safe_deep_merge

logger = logging.getLogger(__name__)

_PENDING_AI_PROFILE_CACHE_INVALIDATIONS_KEY = "_pending_ai_profile_read_model_cache_invalidations"
_AI_PROFILE_CACHE_RELEVANT_UPDATE_FIELDS = frozenset(
    {"name", "description", "purpose", "category", "tags", "profile_image_url", "profile_image_urls", "motion_avatar"}
)


def _queue_ai_profile_read_model_cache_invalidation(*, db: AsyncSession, user_id: UUID | str | None) -> None:
    if not user_id:
        return
    sync_session = getattr(db, "sync_session", None)
    session_info = sync_session.info if sync_session is not None else db.info
    pending = session_info.setdefault(_PENDING_AI_PROFILE_CACHE_INVALIDATIONS_KEY, set())
    pending.add(str(user_id))


@event.listens_for(Session, "after_commit")
def _invalidate_pending_ai_profile_read_model_cache_after_commit(session: Session) -> None:
    pending_invalidations = session.info.pop(_PENDING_AI_PROFILE_CACHE_INVALIDATIONS_KEY, None)
    if not pending_invalidations:
        return

    from kait_os_main.core.common.ai_profile_read_model_cache import invalidate_ai_profile_read_model_cache

    for user_id in sorted(str(item) for item in pending_invalidations if item):
        invalidate_ai_profile_read_model_cache(user_id)


@event.listens_for(Session, "after_rollback")
def _clear_pending_ai_profile_read_model_cache_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_AI_PROFILE_CACHE_INVALIDATIONS_KEY, None)


# =============================================================================
# 검증 헬퍼 함수
# =============================================================================


def _resolve_jsonb_update_payload(
    *,
    existing: Any,
    incoming: Any,
    field_name: str,
    merge: bool,
) -> dict[str, Any]:
    """JSONB 업데이트 payload를 PATCH(merge) / PUT(replace) 모드로 정규화합니다."""
    if not isinstance(incoming, dict):
        return {}
    if not merge:
        return incoming
    return safe_deep_merge(existing, incoming, field_name=field_name)


def _sync_processor_tool_owners(
    *,
    allowed_tools: list[str] | None,
    config: dict[str, Any] | None,
    explicit_allowed_tools: bool,
    processor_type: str | None = None,
) -> tuple[list[str], dict[str, Any] | None]:
    """Mirror hard-bound allowed_tools into config.tools without reverse promotion.

    ProcessorUnit.allowed_tools is the persistence authority. Compatibility mirrors
    and implicit/effective capabilities must never become hard-bound permissions
    during an unrelated config update.
    """
    del explicit_allowed_tools
    resolved_config = dict(config) if isinstance(config, dict) else None
    normalized_allowed = normalize_allowed_tool_names(allowed_tools)

    if resolved_config is not None and processor_type not in CONTEXT_FREE_PROCESSOR_TYPES:
        resolved_config["tools"] = list(normalized_allowed)

    return normalized_allowed, resolved_config


async def validate_perception_pipeline(db: AsyncSession, pipeline_ids: list[UUID], user_id: UUID) -> list[UUID]:
    """perception_pipeline의 UUID들이 실제 존재하는 필터를 참조하는지 검증합니다.

    Args:
        db: AsyncSession
        pipeline_ids: 검증할 필터 ID 리스트
        user_id: 사용자 ID (사용자별 필터 + 시스템 필터 확인)

    Returns:
        List[UUID]: 검증된 (존재하는) 필터 ID 리스트

    Raises:
        ValueError: 존재하지 않는 필터 ID가 포함된 경우
    """
    if not pipeline_ids:
        return []

    # 지연 임포트 (순환 참조 방지)
    from kait_os_main.crud.ai import get_filters_bulk

    # 1. 배치 조회로 존재하는 필터 확인
    existing_filters = await get_filters_bulk(db, pipeline_ids)
    existing_ids = {f.filter_id for f in existing_filters}

    # 2. 누락된 ID 확인
    requested_ids = set(pipeline_ids)
    missing_ids = requested_ids - existing_ids

    if missing_ids:
        missing_str = ", ".join(str(uid) for uid in missing_ids)
        logger.warning(f"Invalid filter IDs in perception_pipeline: {missing_str}")
        raise ValueError(f"존재하지 않는 필터 ID가 포함되어 있습니다: {missing_str}")

    # 3. 사용자 접근 권한 확인 (필터가 사용자 것이거나 시스템 필터인지)
    for f in existing_filters:
        if f.user_id is not None and f.user_id != user_id:
            logger.warning(f"Filter {f.filter_id} belongs to another user")
            raise ValueError(f"필터 {f.filter_id}에 대한 접근 권한이 없습니다")

    return list(pipeline_ids)


# ProcessorUnit CRUD functions
async def create_processor_unit(db: AsyncSession, user_id: UUID, processor_data: ProcessorUnitCreate) -> ProcessorUnit:
    """새로운 프로세서 단위를 생성합니다.

    API 키가 포함된 경우 자동으로 암호화하여 저장합니다.

    Raises:
        ValidationError: JSONB 스키마 검증 실패 시
    """
    # user_id는 URL 파라미터로 받으므로 exclude하여 명시적으로 설정
    data = processor_data.model_dump(exclude={"user_id"})
    # Connector snapshots are creation defaults, never a live subscription.
    from kait_os_main.services.connector_profiles.presets import creation_defaults, EXPOSURE_KEY, PROCESSOR_CONFIG_KEY

    connector_defaults = await creation_defaults(db, user_id, processor_data)
    if connector_defaults is not None and processor_data.processor_type not in CONTEXT_FREE_PROCESSOR_TYPES:
        data["allowed_tools"] = connector_defaults["allowed_tools"]
        if PROCESSOR_CONFIG_KEY not in data.get("config", {}):
            data["config"] = {**data.get("config", {}), PROCESSOR_CONFIG_KEY: connector_defaults["connector_configs"]}
        if EXPOSURE_KEY in connector_defaults and EXPOSURE_KEY not in (data.get("config") or {}):
            data["config"] = {**(data.get("config") or {}), EXPOSURE_KEY: connector_defaults[EXPOSURE_KEY]}

    # JSONB 스키마 검증 (JSON 문자열 자동 파싱 지원)
    try:
        # 1. ProcessorUnit.config 검증
        # ✅ 빈 딕셔너리 {}도 검증 대상에 포함 (falsy 값 체크 대신 None 체크)
        if "config" in data and data["config"] is not None:
            # JSON 문자열 자동 파싱
            data["config"] = auto_parse_json(data["config"])
            if PROCESSOR_CONFIG_KEY in data["config"]:
                from kait_os_main.services.connector_profiles.presets import normalize

                data["config"][PROCESSOR_CONFIG_KEY] = normalize(
                    {"connector_configs": data["config"][PROCESSOR_CONFIG_KEY]}, set()
                )["contents"]["connector_configs"]

            processor_type = data.get("processor_type", "unknown")
            validated_config = validate_processor_config(data["config"], processor_type)
            # ✅ exclude_none=True: None 필드 제거하여 기존 값 보존
            validated_dict = validated_config.model_dump(exclude_none=True, exclude_unset=True)
            # 원래 config와 병합 (검증된 필드만 덮어쓰기)
            data["config"] = {**data.get("config", {}), **validated_dict}
            logger.debug(f"Validated processor config for type '{processor_type}'")

        # 2. ProcessorUnit.perception_config 검증
        # ✅ 빈 딕셔너리 {}도 검증 대상에 포함
        if "perception_config" in data and data["perception_config"] is not None:
            validated_perception = validate_perception_config(data["perception_config"])
            # ✅ exclude_none=True: None 필드 제거
            validated_dict = validated_perception.model_dump(exclude_none=True, exclude_unset=True)
            data["perception_config"] = {**data.get("perception_config", {}), **validated_dict}
            logger.debug("Validated perception config")

        # 3. ProcessorUnit.perception_pipeline 검증 (UUID 배열의 필터 존재 여부)
        if "perception_pipeline" in data and data["perception_pipeline"]:
            await validate_perception_pipeline(db, data["perception_pipeline"], user_id)
            logger.debug(f"Validated perception_pipeline with {len(data['perception_pipeline'])} filters")

    except ValidationError as e:
        logger.error(f"JSONB schema validation failed: {e}")
        raise ValueError(f"Invalid JSONB configuration: {e}")

    data["allowed_tools"], data["config"] = _sync_processor_tool_owners(
        allowed_tools=data.get("allowed_tools"),
        config=data.get("config") if isinstance(data.get("config"), dict) else None,
        explicit_allowed_tools="allowed_tools" in data,
        processor_type=data.get("processor_type"),
    )

    new_processor = ProcessorUnit(**data, user_id=user_id)
    db.add(new_processor)
    await db.flush()
    await db.refresh(new_processor)
    return new_processor


async def get_processor_unit(db: AsyncSession, processor_id: UUID) -> ProcessorUnit:
    """특정 프로세서 단위를 조회합니다.

    Note: 조회 시에는 암호화된 상태로 반환됩니다.
    실행 시점에 decrypt_config를 사용하여 복호화하세요.
    """
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id))
    return result.scalar_one_or_none()


async def get_processor_units_batch(
    db: AsyncSession,
    processor_ids: list[UUID],
    user_id: UUID | None = None,
) -> list[ProcessorUnit]:
    """여러 프로세서 단위를 한 번에 조회합니다. (N+1 쿼리 방지)"""
    if not processor_ids:
        return []
    query = select(ProcessorUnit).where(ProcessorUnit.processor_id.in_(processor_ids))
    if user_id is not None:
        query = query.where(ProcessorUnit.user_id == user_id)
    result = await db.execute(query)
    return result.scalars().all()


async def list_processor_units(db: AsyncSession, user_id: UUID) -> list[ProcessorUnit]:
    """사용자의 모든 프로세서 단위를 조회합니다."""
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.user_id == user_id))
    return result.scalars().all()


async def list_all_processor_units(db: AsyncSession) -> list[ProcessorUnit]:
    """
    ⚠️ INTERNAL USE ONLY - 시스템 초기화 전용

    모든 프로세서 단위를 조회합니다.
    보안상 이유로 사용자별 필터링이 없으므로, 공개 API 엔드포인트에서 절대 사용 금지.

    허용된 사용처:
    - 시스템 부팅 시 트리거 로딩 (app.py)
    - 내부 관리 도구 (admin-only)
    """
    result = await db.execute(select(ProcessorUnit))
    return result.scalars().all()


async def update_processor_unit(
    db: AsyncSession,
    processor_id: UUID,
    processor_data: ProcessorUnitUpdate,
    merge_jsonb: bool = True,
) -> ProcessorUnit:
    """프로세서 단위를 업데이트합니다. 요청에 포함된 필드만 부분 업데이트합니다.

    Raises:
        ValidationError: JSONB 스키마 검증 실패 시
    """
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id))
    processor = result.scalar_one_or_none()
    if processor:
        update_data = processor_data.model_dump(exclude_unset=True)

        # Type-only changes and explicit null must not bypass the typed config
        # contract. PUT/PATCH validation below owns the effective persisted value.
        effective_type = update_data.get("processor_type") or processor.processor_type
        if effective_type in CONTEXT_FREE_PROCESSOR_TYPES:
            if "config" in update_data and update_data["config"] is None:
                raise ValueError(f"{effective_type} config cannot be null")
            if "config" not in update_data and effective_type != processor.processor_type:
                validate_processor_config(getattr(processor, "config", None) or {}, effective_type)

        # JSONB 스키마 검증 (JSON 문자열 자동 파싱 지원)
        try:
            # config 업데이트 시 검증
            if "config" in update_data and update_data["config"] is not None:
                existing_config = getattr(processor, "config", None)
                # JSON 문자열 자동 파싱
                new_config = auto_parse_json(update_data["config"])

                # 🔍 DEBUG: input_token_limit 추적
                logger.debug(f"[DEBUG] new_config from frontend: {new_config}")
                if "llm_provider" in new_config:
                    logger.debug(f"[DEBUG] llm_provider content: {new_config.get('llm_provider')}")

                # PATCH: deep merge / PUT: replace
                resolved_config = _resolve_jsonb_update_payload(
                    existing=existing_config,
                    incoming=new_config,
                    field_name="config",
                    merge=merge_jsonb,
                )

                logger.debug(f"[DEBUG] resolved_config before validation: {resolved_config}")

                # The portable bridge never persists arbitrary policy/auth fields,
                # even when a caller bypasses the draft preview endpoint.
                from kait_os_main.services.connector_profiles.presets import normalize, PROCESSOR_CONFIG_KEY

                if PROCESSOR_CONFIG_KEY in resolved_config:
                    resolved_config[PROCESSOR_CONFIG_KEY] = normalize(
                        {"connector_configs": resolved_config[PROCESSOR_CONFIG_KEY]}, set()
                    )["contents"]["connector_configs"]

                # 검증 후 바로 적용 (processor_type은 update_data 또는 기존 값 사용)
                processor_type = update_data.get("processor_type") or processor.processor_type
                validated_config = validate_processor_config(resolved_config, processor_type)
                # exclude_none=True: None 필드 제거하여 기존 값 보존
                final_config = validated_config.model_dump(exclude_none=True, exclude_unset=True)

                # 🔍 DEBUG: 검증 후 결과
                has_api_key = any(
                    "api_key" in str(key).lower() and final_config.get(key) not in (None, "")
                    for key in final_config
                )
                logger.debug(
                    "[DEBUG] validated_config summary: keys=%s input_token_limit=%s api_key_present=%s",
                    sorted(str(key) for key in final_config.keys()),
                    final_config.get("input_token_limit"),
                    has_api_key,
                )

                update_data["config"] = final_config
                logger.debug(f"Validated updated config for type '{processor_type}'")

            # perception_config 업데이트 시 검증
            if "perception_config" in update_data and update_data["perception_config"] is not None:
                existing_perception = getattr(processor, "perception_config", None)
                # JSON 문자열 자동 파싱
                new_perception = auto_parse_json(update_data["perception_config"])

                # PATCH: deep merge / PUT: replace
                resolved_perception = _resolve_jsonb_update_payload(
                    existing=existing_perception,
                    incoming=new_perception,
                    field_name="perception_config",
                    merge=merge_jsonb,
                )

                validated_perception = validate_perception_config(resolved_perception)
                # exclude_none=True: None 필드 제거하여 기존 값 보존
                update_data["perception_config"] = validated_perception.model_dump(exclude_none=True)
                logger.debug("Validated updated perception config")

            # [✨ FIX] perception_pipeline 중복 제거 + 존재 여부 검증
            if "perception_pipeline" in update_data and update_data["perception_pipeline"]:
                original_pipeline = update_data["perception_pipeline"]
                seen = set()
                deduplicated = []
                for item in original_pipeline:
                    item_str = str(item)  # UUID 비교를 위해 문자열화
                    if item_str not in seen:
                        seen.add(item_str)
                        deduplicated.append(item)
                    else:
                        logger.warning(f"[CRUD] Removed duplicate filter from perception_pipeline: {item}")
                if len(deduplicated) != len(original_pipeline):
                    logger.info(
                        f"[CRUD] Deduplicated perception_pipeline: {len(original_pipeline)} → {len(deduplicated)}"
                    )
                update_data["perception_pipeline"] = deduplicated

                # ✅ 필터 존재 여부 검증 (processor.user_id 사용)
                await validate_perception_pipeline(db, deduplicated, processor.user_id)
                logger.debug(f"Validated perception_pipeline with {len(deduplicated)} filters")

        except ValidationError as e:
            logger.error(f"JSONB schema validation failed during update: {e}")
            raise ValueError(f"Invalid JSONB configuration: {e}")

        resolved_allowed_tools, resolved_config = _sync_processor_tool_owners(
            allowed_tools=update_data.get("allowed_tools", getattr(processor, "allowed_tools", None)),
            config=update_data.get("config") if isinstance(update_data.get("config"), dict) else getattr(processor, "config", None),
            explicit_allowed_tools="allowed_tools" in update_data,
            processor_type=update_data.get("processor_type") or processor.processor_type,
        )
        update_data["allowed_tools"] = resolved_allowed_tools
        if resolved_config is not None:
            update_data["config"] = resolved_config

        if "config" in update_data and not active_preset_matches_config(
            getattr(processor, "config_presets", None),
            getattr(processor, "active_config_preset_id", None),
            update_data.get("config"),
            processor_type=update_data.get("processor_type") or processor.processor_type,
        ):
            processor.active_config_preset_id = None
        if "processor_type" in update_data and update_data["processor_type"] != processor.processor_type:
            processor.active_config_preset_id = None

        for key, value in update_data.items():
            # config와 perception_config는 이미 검증 완료되어 있음
            setattr(processor, key, value)

        await db.flush()
        await db.refresh(processor)
    return processor


async def delete_processor_unit(db: AsyncSession, processor_id: UUID) -> bool:
    """프로세서 단위를 삭제합니다."""
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id))
    processor = result.scalar_one_or_none()
    if processor:
        await db.delete(processor)
        await db.flush()
        return True
    return False


# AIInstance CRUD functions
async def create_ai_instance(db: AsyncSession, user_id: UUID, ai_data: AIInstanceCreate) -> AIInstance:
    """새로운 AI 인스턴스를 생성합니다.

    Raises:
        ValidationError: JSONB 스키마 검증 실패 시
    """
    # user_id는 URL 파라미터로 받으므로 exclude하여 명시적으로 설정
    data = ai_data.model_dump(exclude={"user_id"})

    primary, gallery = resolve_profile_image_state(
        profile_image_url_supplied="profile_image_url" in ai_data.model_fields_set,
        profile_image_url=data.get("profile_image_url"),
        profile_image_urls_supplied="profile_image_urls" in ai_data.model_fields_set,
        profile_image_urls=data.get("profile_image_urls"),
    )
    data["profile_image_url"] = primary
    data["profile_image_urls"] = gallery

    # JSONB 스키마 검증 (JSON 문자열 자동 파싱 지원)
    try:
        # cognitive_pipeline 검증
        # ✅ 빈 딕셔너리 {}도 검증 대상에 포함
        if "cognitive_pipeline" in data and data["cognitive_pipeline"] is not None:
            # JSON 문자열 자동 파싱
            data["cognitive_pipeline"] = auto_parse_json(data["cognitive_pipeline"])
            validated_pipeline = validate_cognitive_pipeline(data["cognitive_pipeline"])
            # mode='json'을 사용하여 UUID를 문자열로 직렬화
            data["cognitive_pipeline"] = validated_pipeline.model_dump(mode="json", exclude_none=True)
            logger.debug(f"Validated cognitive pipeline with {len(validated_pipeline.nodes)} nodes")

    except ValidationError as e:
        logger.error(f"Cognitive pipeline validation failed: {e}")
        raise ValueError(f"Invalid cognitive pipeline configuration: {e}")

    new_ai_instance = AIInstance(**data, user_id=user_id)
    db.add(new_ai_instance)
    await db.flush()
    await db.refresh(new_ai_instance)
    _queue_ai_profile_read_model_cache_invalidation(db=db, user_id=user_id)
    return new_ai_instance


async def get_ai_instance(db: AsyncSession, ai_instance_id: UUID, user_id: UUID = None) -> AIInstance:
    """특정 AI 인스턴스를 조회합니다."""
    query = select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id)
    if user_id:
        query = query.where(AIInstance.user_id == user_id)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def list_ai_instances(db: AsyncSession, user_id: UUID) -> list[AIInstance]:
    """사용자의 모든 AI 인스턴스를 조회합니다."""
    result = await db.execute(select(AIInstance).where(AIInstance.user_id == user_id))
    return result.scalars().all()


async def list_all_ai_instances(db: AsyncSession) -> list[AIInstance]:
    """
    ⚠️ INTERNAL USE ONLY - 시스템 초기화 전용

    모든 AI 인스턴스를 조회합니다.
    보안상 이유로 사용자별 필터링이 없으므로, 공개 API 엔드포인트에서 절대 사용 금지.

    허용된 사용처:
    - 시스템 부팅 시 트리거/이벤트 리스너 로딩 (app.py)
    - MCP 도구 목록 조회 (mcp_tools.py - 내부 전용)
    - 내부 관리 도구 (admin-only)
    """
    result = await db.execute(select(AIInstance))
    return result.scalars().all()


async def update_ai_instance_pipeline_fields(
    db: AsyncSession,
    ai_instance_id: UUID,
    *,
    pipeline_fields: dict[str, Any],
) -> AIInstance | None:
    """Atomically replace graph-owned pipeline fields while preserving trigger truth.

    The AI instance row is locked for the current transaction so concurrent trigger
    mutations cannot be overwritten by a stale full-pipeline graph snapshot.
    """

    result = await db.execute(
        select(AIInstance)
        .where(AIInstance.ai_instance_id == ai_instance_id)
        .with_for_update()
    )
    ai_instance = result.scalar_one_or_none()
    if ai_instance is None:
        return None

    current_pipeline = ai_instance.cognitive_pipeline
    merged_pipeline = dict(current_pipeline) if isinstance(current_pipeline, dict) else {}
    for field_name in ("nodes", "edges", "entry_node_id"):
        if field_name in pipeline_fields:
            merged_pipeline[field_name] = pipeline_fields[field_name]

    validated_pipeline = validate_cognitive_pipeline(merged_pipeline)
    ai_instance.cognitive_pipeline = validated_pipeline.model_dump(mode="json", exclude_none=True)
    await db.flush()
    await db.refresh(ai_instance)
    return ai_instance


async def set_ai_trigger_gate(
    db: AsyncSession, *, ai_instance_id: UUID, user_id: UUID, enabled: bool
) -> AIInstance | None:
    """Serialize with trigger admission without rewriting the pipeline JSON."""
    owner = (AIInstance.ai_instance_id == ai_instance_id, AIInstance.user_id == user_id)
    # Acquire the SQLite write mutex / PostgreSQL row lock *before* taking
    # the timestamp. Waiting on an admission must not open a catch-up window.
    changed = await db.execute(
        update(AIInstance)
        .where(*owner, AIInstance.triggers_enabled != enabled)
        .values(triggers_enabled=enabled)
        .execution_options(synchronize_session=False)
    )
    result = await db.execute(select(AIInstance).where(*owner).execution_options(populate_existing=True))
    instance = result.scalar_one_or_none()
    if instance is not None and changed.rowcount == 1:
        previous = instance.trigger_gate_changed_at
        if previous is not None and previous.tzinfo is None:
            previous = previous.replace(tzinfo=UTC)  # SQLite stores UTC without the offset.
        now = datetime.now(UTC)
        instance.trigger_gate_changed_at = max(now, previous + timedelta(microseconds=1)) if previous else now
        await db.flush()
    return instance


async def update_ai_instance_trigger_definitions(
    db: AsyncSession,
    ai_instance_id: UUID,
    *,
    triggers: list[dict[str, Any]],
) -> AIInstance | None:
    """Atomically replace trigger definitions while preserving graph-owned fields."""

    result = await db.execute(
        select(AIInstance)
        .where(AIInstance.ai_instance_id == ai_instance_id)
        .with_for_update()
    )
    ai_instance = result.scalar_one_or_none()
    if ai_instance is None:
        return None

    current_pipeline = ai_instance.cognitive_pipeline
    merged_pipeline = dict(current_pipeline) if isinstance(current_pipeline, dict) else {}
    merged_pipeline["triggers"] = triggers
    validated_pipeline = validate_cognitive_pipeline(merged_pipeline)
    ai_instance.cognitive_pipeline = validated_pipeline.model_dump(mode="json", exclude_none=True)
    await db.flush()
    await db.refresh(ai_instance)
    return ai_instance


async def update_ai_instance(db: AsyncSession, ai_instance_id: UUID, ai_data: "AIInstanceUpdate") -> AIInstance:
    """AI 인스턴스를 부분 업데이트합니다. 요청에 포함된 필드만 업데이트됩니다.

    Raises:
        ValidationError: JSONB 스키마 검증 실패 시
    """
    result = await db.execute(
        select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id).with_for_update()
    )
    ai_instance = result.scalar_one_or_none()
    if ai_instance:
        # exclude_unset=True로 실제 설정된 필드만 가져오기
        update_data = ai_data.model_dump(exclude_unset=True)
        image_fields = {"profile_image_url", "profile_image_urls"}
        if image_fields & ai_data.model_fields_set:
            primary, gallery = resolve_profile_image_state(
                existing_profile_image_url=getattr(ai_instance, "profile_image_url", None),
                existing_profile_image_urls=getattr(ai_instance, "profile_image_urls", None),
                profile_image_url_supplied="profile_image_url" in ai_data.model_fields_set,
                profile_image_url=update_data.get("profile_image_url"),
                profile_image_urls_supplied="profile_image_urls" in ai_data.model_fields_set,
                profile_image_urls=update_data.get("profile_image_urls"),
            )
            update_data["profile_image_url"] = primary
            update_data["profile_image_urls"] = gallery

        # JSONB 스키마 검증 (JSON 문자열 자동 파싱 지원)
        try:
            # cognitive_pipeline 업데이트 시 검증
            if "cognitive_pipeline" in update_data and update_data["cognitive_pipeline"] is not None:
                # JSON 문자열 자동 파싱
                update_data["cognitive_pipeline"] = auto_parse_json(update_data["cognitive_pipeline"])
                validated_pipeline = validate_cognitive_pipeline(update_data["cognitive_pipeline"])
                # mode='json'을 사용하여 UUID를 문자열로 직렬화
                update_data["cognitive_pipeline"] = validated_pipeline.model_dump(mode="json", exclude_none=True)
                logger.debug(f"Validated updated cognitive pipeline with {len(validated_pipeline.nodes)} nodes")

        except ValidationError as e:
            logger.error(f"Cognitive pipeline validation failed during update: {e}")
            raise ValueError(f"Invalid cognitive pipeline configuration: {e}")

        profile_cache_relevant_changed = any(
            key in _AI_PROFILE_CACHE_RELEVANT_UPDATE_FIELDS and getattr(ai_instance, key, None) != value
            for key, value in update_data.items()
        )

        for key, value in update_data.items():
            # cognitive_pipeline은 완전 교체 (노드 삭제 지원을 위해)
            # 이전에는 deep_merge를 사용했으나, 삭제된 노드가 다시 살아나는 문제 발생
            # 프론트엔드는 전체 그래프를 보내므로 완전 교체가 안전함
            setattr(ai_instance, key, value)

        await db.flush()
        await db.refresh(ai_instance)
        if profile_cache_relevant_changed:
            _queue_ai_profile_read_model_cache_invalidation(db=db, user_id=getattr(ai_instance, "user_id", None))
    return ai_instance


class AIInstanceDeleteConflictError(RuntimeError):
    """Raised when durable runtime ownership makes AI deletion unsafe."""

    def __init__(
        self,
        *,
        active_executions: list[tuple[UUID, str]],
        protected_slot_states: list[str],
    ) -> None:
        self.active_executions = active_executions
        self.protected_slot_states = protected_slot_states
        if active_executions:
            message = "실행 중이거나 대기 중인 작업이 있어 AI 인스턴스를 삭제할 수 없습니다. 작업을 중단한 뒤 다시 시도하세요."
        else:
            message = "보호된 세션 실행 슬롯이 남아 있어 AI 인스턴스를 삭제할 수 없습니다. 런타임 상태를 정리한 뒤 다시 시도하세요."
        super().__init__(message)


async def delete_ai_instance(
    db: AsyncSession,
    ai_instance_id: UUID,
    ai_instance: AIInstance | None = None,
) -> bool:
    """AI 인스턴스를 삭제합니다.

    Note: CRUD 레이어는 트랜잭션을 관리하지 않습니다.
    예외 발생 시 호출자(router/service)가 rollback을 처리해야 합니다.

    Args:
        db: Database session
        ai_instance_id: AI 인스턴스 ID

    Returns:
        True if deleted, False if not found

    Raises:
        Exception: Database errors propagate to caller for proper handling
    """
    # Parent row와 runtime slot을 잠가 삭제 도중 새 runnable owner가 들어오지 못하게 합니다.
    # 대부분의 AI 참조는 DB CASCADE/SET NULL이 정리하지만 session_runnable_slots는
    # 실행 소유권을 보호하기 위해 RESTRICT이므로 삭제 경로가 명시적으로 수명주기를 닫아야 합니다.
    result = await db.execute(
        select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id).with_for_update()
    )
    target_instance = result.scalar_one_or_none()
    if target_instance is None:
        return False
    if ai_instance is not None and ai_instance.ai_instance_id != target_instance.ai_instance_id:
        raise ValueError("ai_instance does not match ai_instance_id")

    active_result = await db.execute(
        select(ExecutionState.execution_id, ExecutionState.status)
        .where(
            ExecutionState.ai_instance_id == ai_instance_id,
            ExecutionState.status.in_([ExecutionStatus.PENDING, ExecutionStatus.RUNNING]),
        )
        .with_for_update()
    )
    active_executions = [(row.execution_id, str(row.status)) for row in active_result.all()]

    slot_result = await db.execute(
        select(SessionRunnableSlot)
        .where(SessionRunnableSlot.ai_instance_id == ai_instance_id)
        .with_for_update()
    )
    slots = list(slot_result.scalars().all())
    protected_slot_states = sorted({str(slot.state) for slot in slots if slot.state != "vacant"})
    if active_executions or protected_slot_states:
        raise AIInstanceDeleteConflictError(
            active_executions=active_executions,
            protected_slot_states=protected_slot_states,
        )

    if slots:
        await db.execute(delete(SessionRunnableSlot).where(SessionRunnableSlot.ai_instance_id == ai_instance_id))
        await db.flush()

    owner_user_id = getattr(target_instance, "user_id", None)
    await db.execute(
        delete(AIInstance)
        .where(AIInstance.ai_instance_id == ai_instance_id)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    _queue_ai_profile_read_model_cache_invalidation(db=db, user_id=owner_user_id)
    return True


async def get_processor(db: AsyncSession, processor_id: UUID, user_id: UUID = None) -> ProcessorUnit:
    """특정 프로세서를 조회합니다."""
    query = select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id)
    if user_id:
        query = query.where(ProcessorUnit.user_id == user_id)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_processors_by_ai_instance(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_id: UUID | None = None,
) -> list[ProcessorUnit]:
    """AI 인스턴스에 속한 모든 프로세서를 조회합니다. (배치 로딩 최적화)"""
    from uuid import UUID as _UUID

    # AI 인스턴스 조회
    ai_instance = await get_ai_instance(db, ai_instance_id, user_id=user_id)
    if not ai_instance:
        return []

    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    processor_ids = []
    seen = set()

    try:
        def _candidate_processor_ids_from_node(node):
            if not isinstance(node, dict):
                return [node] if node else []
            data = node.get("data") if isinstance(node.get("data"), dict) else {}
            candidates = [
                node.get("processor_id"),
                node.get("processorId"),
                data.get("processor_id"),
                data.get("processorId"),
            ]
            for nested_key in ("processor", "processorUnit", "processor_unit"):
                nested = node.get(nested_key)
                if isinstance(nested, dict):
                    candidates.extend([nested.get("processor_id"), nested.get("processorId"), nested.get("id")])
                nested_data = data.get(nested_key)
                if isinstance(nested_data, dict):
                    candidates.extend([nested_data.get("processor_id"), nested_data.get("processorId"), nested_data.get("id")])
            return [candidate for candidate in candidates if candidate]

        def _append_processor_id(raw_processor_id) -> None:
            if isinstance(raw_processor_id, str):
                try:
                    processor_id = _UUID(raw_processor_id)
                except (ValueError, TypeError) as e:
                    logger.warning(f"Invalid UUID format for processor_id: {raw_processor_id}, error: {e}")
                    return
            elif isinstance(raw_processor_id, _UUID):
                processor_id = raw_processor_id
            else:
                return
            if processor_id in seen:
                return
            seen.add(processor_id)
            processor_ids.append(processor_id)

        # 1단계: 모든 processor_id 수집
        if isinstance(pipeline, list):
            # 배열 형식은 UUID 배열 또는 node object 배열을 모두 허용한다.
            for item in pipeline:
                for processor_id in _candidate_processor_ids_from_node(item):
                    _append_processor_id(processor_id)
        elif isinstance(pipeline, dict):
            # 그래프 형식
            nodes = (pipeline or {}).get("nodes", {})
            # Handle both dict and list formats for nodes
            node_list = nodes.values() if isinstance(nodes, dict) else nodes

            for node in node_list:
                for processor_id in _candidate_processor_ids_from_node(node):
                    _append_processor_id(processor_id)

        # 2단계: 배치 로딩 (N+1 쿼리 방지)
        if not processor_ids:
            return []

        processors_list = await get_processor_units_batch(db, processor_ids, user_id=user_id)
        return processors_list

    except Exception as e:
        logger.error(f"Failed to extract processors from cognitive_pipeline: {e}", exc_info=True)
        raise


async def get_ai_instance_id_for_processor(
    db: AsyncSession,
    processor_id: UUID,
    user_id: UUID | None = None,
) -> UUID | None:
    """The AI instance whose graph contains ``processor_id``, or ``None``.

    The settings surface knows a processor, not an AI instance, but the session
    RAG scope is partitioned per AI instance. Without this reverse lookup the
    surface could only address the global session row, so an Owner switching the
    session scope off from a processor's settings would change every instance
    instead of the one they were looking at.

    ``None`` is a real answer, not a failure: a processor that belongs to no graph
    is not an error, and callers must fall back to the global row rather than
    invent a partition.
    """
    statement = select(AIInstance)
    if user_id is not None:
        statement = statement.where(AIInstance.user_id == user_id)
    instances = (await db.execute(statement)).scalars().all()

    target = str(processor_id)
    for instance in instances:
        pipeline = getattr(instance, "cognitive_pipeline", None)
        if not isinstance(pipeline, dict):
            continue
        nodes = pipeline.get("nodes") or {}
        node_list = nodes.values() if isinstance(nodes, dict) else nodes
        for node in node_list:
            if not isinstance(node, dict):
                continue
            data = node.get("data") if isinstance(node.get("data"), dict) else {}
            candidates = {
                node.get("processor_id"),
                node.get("processorId"),
                data.get("processor_id"),
                data.get("processorId"),
            }
            for nested_key in ("processor", "processorUnit", "processor_unit"):
                for container in (node, data):
                    nested = container.get(nested_key) if isinstance(container, dict) else None
                    if isinstance(nested, dict):
                        candidates.update(
                            {nested.get("processor_id"), nested.get("processorId"), nested.get("id")}
                        )
            if target in {str(value) for value in candidates if value}:
                return instance.ai_instance_id
    return None


async def get_ai_instance_with_processors(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_id: UUID | None = None,
) -> dict | None:
    """AI 인스턴스와 연관된 프로세서들을 함께 조회합니다. (중복 제거 - 기존 함수 재사용)"""
    ai_instance = await get_ai_instance(db, ai_instance_id, user_id=user_id)
    if not ai_instance:
        return None

    # get_processors_by_ai_instance 함수 재사용 (중복 코드 제거)
    processors = await get_processors_by_ai_instance(db, ai_instance_id, user_id=user_id)

    return {"ai_instance": ai_instance, "processors": processors}
