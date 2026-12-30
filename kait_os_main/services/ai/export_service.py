# 파일명: services/ai/export_service.py
"""
AI Export/Import 서비스

AI Instance와 관련된 모든 데이터를 JSON으로 내보내고 가져오는 서비스.
Self-Modifying AI의 기반으로, AI가 자신의 "코드"를 인식하고 개선할 수 있음.
"""

import copy
import hashlib
import json
import logging
from collections import deque
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.intelligence_taxonomy import UNCATEGORIZED_CATEGORY
from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection
from kait_os_main.core.corpus.command_service import CorpusCommandService
from kait_os_main.core.corpus.context_projection import normalize_context_projection
from kait_os_main.core.corpus.projection_reconciliation import (
    complete_corpus_projection_work_by_scope,
    mark_corpus_projection_work_failed_by_ids,
)
from kait_os_main.core.memory import enqueue_corpus_indexing, enqueue_processor_indexing
from kait_os_main.crud.ai import create_filter, crud_cognitive_architecture, get_filter_by_name, get_filters_bulk
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.crud.user import create_user_tool, get_user_tool_by_name, get_user_tools
from kait_os_main.schemas.ai_export import (
    CURRENT_EXPORT_VERSION,
    AIExportData,
    AIExportValidationResult,
    AIImportRequest,
    AIImportResult,
    ExportedAIInstance,
    ExportedContextFilter,
    ExportedCorpusEdge,
    ExportedCorpusImprint,
    ExportedProcessorUnit,
    ExportedTool,
    ExportMetadata,
)
from kait_os_main.core.context.prompt_variables import quarantine_imported_prompt_references
from kait_os_main.schemas.cognitive_architecture import (
    AIInstanceCreate,
    ProcessorUnitCreate,
)
from kait_os_main.schemas.context_filter import ContextFilterCreate
from kait_os_main.schemas.corpus import NeuralImprintCreate
from kait_os_main.schemas.user_tools import UserToolCreate

logger = logging.getLogger(__name__)


class AIExportService:
    """AI Export 서비스"""

    @staticmethod
    async def export_ai(
        db: AsyncSession,
        ai_instance_id: UUID,
        user_id: UUID,
        include_system_tools: bool = False,
        include_profile_image: bool = True,
    ) -> AIExportData:
        """
        AI Instance와 관련된 모든 데이터를 Export

        Args:
            db: 데이터베이스 세션
            ai_instance_id: AI Instance ID
            user_id: 사용자 ID
            include_system_tools: 시스템 도구도 포함할지 여부 (보통 False)
            include_profile_image: 프로필 이미지 포함 여부
                - True (기본값): base64 포함 (백업/이전용)
                - False: 제외 (AI 분석용, 토큰 절약)

        Returns:
            AIExportData: Export된 데이터

        Raises:
            ValueError: AI Instance를 찾을 수 없는 경우
        """
        # 1. AI Instance 조회
        ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id, user_id)
        if not ai_instance:
            raise ValueError(f"AI Instance not found: {ai_instance_id}")

        # 2. 관련 Processor 조회
        processors = await crud_cognitive_architecture.get_processors_by_ai_instance(db, ai_instance_id)

        # 3. Processor들의 perception_pipeline에서 filter ID 수집
        filter_ids: set[UUID] = set()
        for proc in processors:
            if proc.perception_pipeline:
                filter_ids.update(proc.perception_pipeline)

        # 4. Filter 조회
        filters = []
        if filter_ids:
            filters = await get_filters_bulk(db, list(filter_ids))

        # 5. Processor들의 allowed_tools에서 도구 이름 수집
        tool_names: set[str] = set()
        for proc in processors:
            if proc.allowed_tools:
                tool_names.update(proc.allowed_tools)

        # 6. 사용자 도구 조회
        user_tools = await get_user_tools(db, user_id, is_active=True)
        user_tool_map = {t.name: t for t in user_tools}

        # 7. Export 데이터 구성
        exported_processors = []
        exported_filters = []
        exported_tools = []
        exported_corpus_imprints = []
        exported_corpus_edges = []
        required_processor_types: set[str] = set()
        required_filter_types: set[str] = set()
        required_system_tools: set[str] = set()

        # Processor 변환
        for proc in processors:
            required_processor_types.add(proc.processor_type)

            # perception_pipeline을 original_id 참조로 변환
            perception_refs = [str(fid) for fid in (proc.perception_pipeline or [])]

            exported_processors.append(
                ExportedProcessorUnit(
                    original_id=str(proc.processor_id),
                    name=proc.name,
                    description=proc.description,
                    processor_type=proc.processor_type,
                    config=_sanitize_config(proc.config),
                    perception_config=proc.perception_config,
                    perception_pipeline=perception_refs,
                    allowed_tools=proc.allowed_tools or [],
                    exclude_from_final_context=proc.exclude_from_final_context,
                    category=getattr(proc, "category", UNCATEGORIZED_CATEGORY),
                )
            )

        # Corpus 변환 (ProcessorUnit 소유 상태). vector_id/embedding_status는
        # 외부 인덱스 상태라 재사용하지 않고 import 시 raw로 재색인한다.
        for proc in processors:
            imprints = await crud_corpus.list_imprints(db=db, user_id=user_id, processor_id=proc.processor_id)
            for imprint in imprints:
                exported_corpus_imprints.append(
                    ExportedCorpusImprint(
                        original_id=str(imprint.imprint_id),
                        original_processor_id=str(proc.processor_id),
                        imprint_type=imprint.imprint_type,
                        name=imprint.name,
                        content=imprint.content,
                        imprint_metadata=copy.deepcopy(imprint.imprint_metadata or {}),
                        context_projection=normalize_context_projection(
                            getattr(imprint, "context_projection", None),
                            is_on=getattr(imprint, "is_on", False),
                        ),
                        node_type=imprint.node_type,
                        visual_x=imprint.visual_x,
                        visual_y=imprint.visual_y,
                        embed_enabled=bool(imprint.embed_enabled),
                        embed_inherited=bool(imprint.embed_inherited),
                    )
                )

            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=db,
                user_id=user_id,
                processor_id=proc.processor_id,
            )
            for edge in edges:
                exported_corpus_edges.append(
                    ExportedCorpusEdge(
                        original_id=str(edge.edge_id),
                        original_processor_id=str(proc.processor_id),
                        source_original_id=str(edge.source_id),
                        target_original_id=str(edge.target_id),
                        relation_type=edge.relation_type,
                        provenance=edge.provenance,
                        weight=float(edge.weight if edge.weight is not None else 1.0),
                        is_directed=bool(edge.is_directed),
                    )
                )

        # Filter 변환
        for flt in filters:
            required_filter_types.add(flt.filter_type)

            exported_filters.append(
                ExportedContextFilter(
                    original_id=str(flt.filter_id),
                    name=flt.name,
                    description=flt.description,
                    filter_type=flt.filter_type,
                    config=flt.config or {},
                )
            )

        # Tool 변환
        for tool_name in tool_names:
            if tool_name in user_tool_map:
                # 사용자 정의 도구
                user_tool = user_tool_map[tool_name]
                exported_tools.append(
                    ExportedTool(
                        tool_name=tool_name,
                        is_user_tool=True,
                        manual=user_tool.definition,
                    )
                )
            else:
                # 시스템 도구
                required_system_tools.add(tool_name)
                if include_system_tools:
                    exported_tools.append(
                        ExportedTool(
                            tool_name=tool_name,
                            is_user_tool=False,
                            manual=None,
                        )
                    )

        # cognitive_pipeline 변환 (processor_id를 original_id로)
        cognitive_pipeline = _transform_pipeline_for_export(ai_instance.cognitive_pipeline)

        # AI Instance 변환. Legacy scalar rows are projected as a one-image gallery.
        from kait_os_main.schemas.profile_image import reconcile_profile_image_output

        profile_image, profile_images = reconcile_profile_image_output(
            getattr(ai_instance, "profile_image_url", None),
            getattr(ai_instance, "profile_image_urls", None),
        )
        if not include_profile_image:
            profile_images = [
                sanitized
                for url in profile_images
                if (sanitized := _sanitize_profile_image(url)) is not None
            ]
            profile_image = _sanitize_profile_image(profile_image)
            if profile_image not in profile_images:
                profile_image = profile_images[0] if profile_images else None

        exported_ai = ExportedAIInstance(
            original_id=str(ai_instance.ai_instance_id),
            name=ai_instance.name,
            description=ai_instance.description,
            purpose=getattr(ai_instance, "purpose", None),
            profile_image_url=profile_image,

            profile_image_urls=profile_images,
            motion_avatar=copy.deepcopy(getattr(ai_instance, "motion_avatar", None)),
            tags=ai_instance.tags or [],
            category=getattr(ai_instance, "category", UNCATEGORIZED_CATEGORY),
            cognitive_pipeline=cognitive_pipeline,
        )

        # 메타데이터 구성
        metadata = ExportMetadata(
            source_system="KAIT",
            required_processor_types=list(required_processor_types),
            required_filter_types=list(required_filter_types),
            required_tools=list(required_system_tools),
            corpus_imprint_count=len(exported_corpus_imprints),
            corpus_edge_count=len(exported_corpus_edges),
        )

        # Export 데이터 생성
        export_data = AIExportData(
            export_version=CURRENT_EXPORT_VERSION,
            exported_at=datetime.utcnow(),
            ai_instance=exported_ai,
            processors=exported_processors,
            filters=exported_filters,
            tools=exported_tools,
            corpus_imprints=exported_corpus_imprints,
            corpus_edges=exported_corpus_edges,
            metadata=metadata,
        )

        # 체크섬 계산
        export_data.metadata.checksum = _calculate_checksum(export_data)

        logger.info(
            f"Exported AI '{ai_instance.name}' with "
            f"{len(exported_processors)} processors, "
            f"{len(exported_filters)} filters, "
            f"{len(exported_tools)} tools"
        )

        return export_data

    @staticmethod
    def prepare_export_payload(export_data: AIExportData) -> dict[str, Any]:
        """Export 응답용 payload 생성 (nested None 제거)"""
        payload = export_data.model_dump(mode="json", exclude_none=True)
        return _strip_none(payload)


class AIImportService:
    """AI Import 서비스"""

    @staticmethod
    async def validate_import(
        db: AsyncSession,
        export_data: AIExportData,
        user_id: UUID,
    ) -> AIExportValidationResult:
        """
        Import 전 데이터 검증

        Args:
            db: 데이터베이스 세션
            export_data: Export 데이터
            user_id: 사용자 ID

        Returns:
            AIExportValidationResult: 검증 결과
        """
        warnings = []
        missing_processor_types = []
        missing_filter_types = []
        missing_tools = []

        # 버전 호환성 확인
        version_compatible = export_data.export_version == CURRENT_EXPORT_VERSION

        # ProcessorType 존재 확인
        from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry

        registry = ProcessorTypeRegistry.get_instance()
        available_types = registry.list_types()

        for pt in export_data.metadata.required_processor_types:
            if pt not in available_types:
                missing_processor_types.append(pt)

        # FilterType 존재 확인 (manifest 기반)
        from kait_os_main.core.context.filters.registry import FilterRegistry

        filter_registry = FilterRegistry.get_instance()
        available_filters = filter_registry.list_types()

        for ft in export_data.metadata.required_filter_types:
            if ft not in available_filters:
                missing_filter_types.append(ft)

        # 시스템 도구 존재 확인
        from kait_os_main.tools.tool_registry import get_utcp_manual

        for tool_name in export_data.metadata.required_tools:
            if not get_utcp_manual(tool_name):
                missing_tools.append(tool_name)

        # 검증 결과
        is_valid = version_compatible and not missing_processor_types and not missing_filter_types and not missing_tools

        if not version_compatible:
            warnings.append(f"Version mismatch: export={export_data.export_version}, current={CURRENT_EXPORT_VERSION}")

        return AIExportValidationResult(
            is_valid=is_valid,
            version_compatible=version_compatible,
            missing_processor_types=missing_processor_types,
            missing_filter_types=missing_filter_types,
            missing_tools=missing_tools,
            warnings=warnings,
        )

    @staticmethod
    async def import_ai(
        db: AsyncSession,
        request: AIImportRequest,
        user_id: UUID,
    ) -> AIImportResult:
        """
        Export된 AI 데이터를 Import

        Args:
            db: 데이터베이스 세션
            request: Import 요청
            user_id: 사용자 ID

        Returns:
            AIImportResult: Import 결과
        """
        export_data = request.export_data
        id_mapping: dict[str, str] = {}
        warnings = []
        errors = []

        processors_created = 0
        processors_skipped = 0
        filters_created = 0
        filters_skipped = 0
        tools_created = 0
        tools_skipped = 0
        corpus_imprints_created = 0
        corpus_edges_created = 0
        created_processor_ids: list[UUID] = []
        created_corpus_imprint_ids: list[UUID] = []
        corpus_projection_deliveries: list[tuple[UUID, UUID, UUID, list[UUID]]] = []
        imported_imprint_processors: dict[str, UUID] = {}

        try:
            # 1. Filter Import
            if request.import_filters:
                for flt in export_data.filters:
                    try:
                        # 동일 이름 필터 확인
                        existing = await get_filter_by_name(db, flt.name)
                        if existing and request.skip_existing:
                            id_mapping[flt.original_id] = str(existing.filter_id)
                            filters_skipped += 1
                            continue

                        # 새 필터 생성
                        filter_create = ContextFilterCreate(
                            name=flt.name if not existing else f"{flt.name}_imported",
                            description=flt.description,
                            filter_type=flt.filter_type,
                            config=flt.config,
                        )
                        new_filter = await create_filter(db, user_id, filter_create)
                        id_mapping[flt.original_id] = str(new_filter.filter_id)
                        filters_created += 1
                    except Exception as e:
                        errors.append(f"Filter '{flt.name}' import failed: {str(e)}")

            # 2. User Tool Import
            if request.import_user_tools:
                for tool in export_data.tools:
                    if not tool.is_user_tool:
                        continue  # 시스템 도구는 건너뜀

                    try:
                        existing = await get_user_tool_by_name(db, user_id, tool.tool_name)
                        if existing and request.skip_existing:
                            tools_skipped += 1
                            continue

                        tool_create = UserToolCreate(
                            name=tool.tool_name if not existing else f"{tool.tool_name}_imported",
                            definition=tool.manual or {},
                        )
                        await create_user_tool(db, user_id, tool_create)
                        tools_created += 1
                    except Exception as e:
                        errors.append(f"Tool '{tool.tool_name}' import failed: {str(e)}")

            # 3. Processor Import
            if request.import_processors:
                for proc in export_data.processors:
                    try:
                        # perception_pipeline의 ID 매핑
                        mapped_pipeline = []
                        for ref_id in proc.perception_pipeline:
                            if ref_id in id_mapping:
                                mapped_pipeline.append(UUID(id_mapping[ref_id]))
                            else:
                                warnings.append(f"Filter reference '{ref_id}' not found for processor '{proc.name}'")

                        processor_create = ProcessorUnitCreate(
                            name=proc.name,
                            description=proc.description,
                            processor_type=proc.processor_type,
                            category=proc.category,
                            config=quarantine_imported_prompt_references(proc.config),
                            perception_config=proc.perception_config,
                            perception_pipeline=mapped_pipeline,
                            allowed_tools=proc.allowed_tools,
                            exclude_from_final_context=proc.exclude_from_final_context,
                        )
                        new_proc = await crud_cognitive_architecture.create_processor_unit(
                            db, user_id, processor_create
                        )
                        id_mapping[proc.original_id] = str(new_proc.processor_id)
                        created_processor_ids.append(new_proc.processor_id)
                        processors_created += 1
                    except Exception as e:
                        errors.append(f"Processor '{proc.name}' import failed: {str(e)}")

            # 4. Corpus Import (processor-scoped full-state clone)
            for imprint in export_data.corpus_imprints:
                original_processor_id = str(imprint.original_processor_id or "")
                mapped_processor_id = id_mapping.get(original_processor_id)
                if not mapped_processor_id:
                    warnings.append(
                        f"Corpus imprint '{imprint.name}' skipped: processor reference '{original_processor_id}' not found"
                    )
                    continue

                try:
                    mapped_processor_uuid = UUID(mapped_processor_id)
                    imprint_data = NeuralImprintCreate(
                        imprint_type=imprint.imprint_type,
                        name=imprint.name,
                        content=imprint.content,
                        imprint_metadata=copy.deepcopy(imprint.imprint_metadata or {}),
                        context_projection=normalize_context_projection(
                            getattr(imprint, "context_projection", None),
                            is_on=getattr(imprint, "is_on", False),
                        ),
                        node_type=imprint.node_type or "concept",
                    )

                    async def _restore_import_fields(created, *, source=imprint) -> None:
                        created.visual_x = source.visual_x
                        created.visual_y = source.visual_y
                        created.embedding_status = "raw"
                        created.embedded_at = None
                        created.vector_id = None
                        created.embed_enabled = bool(source.embed_enabled)
                        created.embed_inherited = bool(source.embed_inherited)

                    command_result = await CorpusCommandService(db).create_imprint(
                        user_id=user_id,
                        processor_id=mapped_processor_uuid,
                        imprint_data=imprint_data,
                        source_surface="ai_import",
                        actor_id=user_id,
                        actor_type="user",
                        changed_fields=[
                            "content",
                            "context_projection",
                            "embed_enabled",
                            "embed_inherited",
                            "imprint_metadata",
                            "imprint_type",
                            "name",
                            "node_type",
                        ],
                        change_reason="ai_state_import",
                        projection_reason="ai_state_import",
                        before_revision=_restore_import_fields,
                    )
                    new_imprint = command_result.imprint
                    if imprint.original_id:
                        id_mapping[str(imprint.original_id)] = str(new_imprint.imprint_id)
                        imported_imprint_processors[str(imprint.original_id)] = mapped_processor_uuid
                    created_corpus_imprint_ids.append(new_imprint.imprint_id)
                    corpus_projection_deliveries.append(
                        (
                            new_imprint.imprint_id,
                            new_imprint.user_id,
                            new_imprint.processor_id,
                            [
                                work_item.work_id
                                for work_item in (command_result.projection_work_items or [])
                                if isinstance(work_item.work_id, UUID)
                            ],
                        )
                    )
                    corpus_imprints_created += 1
                except Exception as e:
                    errors.append(f"Corpus imprint '{imprint.name}' import failed: {str(e)}")

            for edge in export_data.corpus_edges:
                mapped_processor_id = id_mapping.get(str(edge.original_processor_id or ""))
                mapped_source_id = id_mapping.get(str(edge.source_original_id or ""))
                mapped_target_id = id_mapping.get(str(edge.target_original_id or ""))
                if not mapped_processor_id or not mapped_source_id or not mapped_target_id:
                    warnings.append(
                        "Corpus edge skipped: missing remapped processor/source/target reference"
                    )
                    continue

                mapped_processor_uuid = UUID(mapped_processor_id)
                source_processor_id = imported_imprint_processors.get(str(edge.source_original_id or ""))
                target_processor_id = imported_imprint_processors.get(str(edge.target_original_id or ""))
                if (
                    source_processor_id != mapped_processor_uuid
                    or target_processor_id != mapped_processor_uuid
                ):
                    errors.append(
                        "Corpus edge import failed: edge processor and both endpoints must belong "
                        "to the same imported processor."
                    )
                    continue

                try:
                    created_edge = await crud_corpus.create_edge_scoped(
                        db=db,
                        user_id=user_id,
                        processor_id=mapped_processor_uuid,
                        source_id=UUID(mapped_source_id),
                        target_id=UUID(mapped_target_id),
                        relation_type=edge.relation_type,
                        provenance=edge.provenance,
                        weight=edge.weight,
                        is_directed=edge.is_directed,
                        deduplicate=True,
                    )
                    if created_edge is not None:
                        corpus_edges_created += 1
                except Exception as e:
                    errors.append(f"Corpus edge import failed: {str(e)}")

            # 5. AI Instance Import
            ai_name = request.new_name or f"{export_data.ai_instance.name} (Imported)"

            # cognitive_pipeline의 processor_id 매핑
            cognitive_pipeline = _transform_pipeline_for_import(export_data.ai_instance.cognitive_pipeline, id_mapping)

            ai_create = AIInstanceCreate(
                name=ai_name,
                description=export_data.ai_instance.description,
                purpose=export_data.ai_instance.purpose,
                motion_avatar=copy.deepcopy(export_data.ai_instance.motion_avatar),
                category=export_data.ai_instance.category,
                cognitive_pipeline=cognitive_pipeline,
            )
            new_ai = await crud_cognitive_architecture.create_ai_instance(db, user_id, ai_create)

            # Profile gallery and tags update (kept separate from creation for import compatibility).
            imported_profile_images = list(export_data.ai_instance.profile_image_urls or [])
            if export_data.ai_instance.profile_image_url and not imported_profile_images:
                imported_profile_images = [export_data.ai_instance.profile_image_url]
            if imported_profile_images or export_data.ai_instance.profile_image_url or export_data.ai_instance.tags:
                from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate

                imported_primary = export_data.ai_instance.profile_image_url
                if imported_primary is None and imported_profile_images:
                    imported_primary = imported_profile_images[0]
                update_data = AIInstanceUpdate(
                    profile_image_url=imported_primary,
                    profile_image_urls=imported_profile_images,
                    tags=export_data.ai_instance.tags,
                )
                await crud_cognitive_architecture.update_ai_instance(db, new_ai.ai_instance_id, update_data)

            ai_instance_id = new_ai.ai_instance_id
            await db.commit()

            await _deliver_ai_import_search_projections(
                db,
                deliveries=corpus_projection_deliveries,
            )

            await _enqueue_ai_import_indexing_best_effort(
                processor_ids=created_processor_ids,
                imprint_ids=created_corpus_imprint_ids,
                warnings=warnings,
            )

            logger.info(
                f"Imported AI '{ai_name}' with "
                f"{processors_created} processors, "
                f"{filters_created} filters, "
                f"{tools_created} tools, "
                f"{corpus_imprints_created} corpus imprints, "
                f"{corpus_edges_created} corpus edges"
            )

            return AIImportResult(
                success=True,
                ai_instance_id=str(ai_instance_id),
                processors_created=processors_created,
                processors_skipped=processors_skipped,
                filters_created=filters_created,
                filters_skipped=filters_skipped,
                tools_created=tools_created,
                tools_skipped=tools_skipped,
                corpus_imprints_created=corpus_imprints_created,
                corpus_edges_created=corpus_edges_created,
                id_mapping=id_mapping,
                warnings=warnings,
                errors=errors,
            )

        except Exception as e:
            await db.rollback()
            logger.error(f"AI import failed: {e}", exc_info=True)
            return AIImportResult(
                success=False,
                errors=[str(e)],
                warnings=warnings,
            )


async def _deliver_ai_import_search_projections(
    db: AsyncSession,
    *,
    deliveries: list[tuple[UUID, UUID, UUID, list[UUID]]],
) -> None:
    """Deliver AI-import search projections without weakening durable import truth."""
    for imprint_id, user_id, processor_id, work_ids in deliveries:
        try:
            # Scope reload, derived write, and completion share one savepoint. Any
            # SQL failure therefore returns the session to a usable transaction
            # before stable-ID failure evidence is recorded.
            async with db.begin_nested():
                imprint = await crud_corpus.get_imprint_scoped(
                    db,
                    user_id=user_id,
                    processor_id=processor_id,
                    imprint_id=imprint_id,
                )
                if imprint is None:
                    raise RuntimeError(f"Imported Corpus imprint '{imprint_id}' is unavailable for projection")
                await upsert_corpus_search_projection(db, imprint=imprint)
                await complete_corpus_projection_work_by_scope(
                    db,
                    user_id=user_id,
                    processor_id=processor_id,
                    imprint_ids=[imprint_id],
                    operation="upsert",
                )
            await db.commit()
        except Exception as projection_error:
            logger.warning(
                "AI import Corpus search projection refresh failed for %s: %s",
                imprint_id,
                projection_error,
            )
            # begin_nested() has rolled back every per-item DB step, including the
            # scope reload. Avoid a session-wide rollback that would expire unrelated
            # imported rows; reload pending work by stable IDs and commit retry evidence.
            if not work_ids:
                continue
            try:
                await mark_corpus_projection_work_failed_by_ids(
                    db,
                    work_ids=work_ids,
                    error=projection_error,
                )
                await db.commit()
            except Exception as dirty_error:
                logger.error(
                    "AI import Corpus projection dirty receipt update failed for %s: %s",
                    imprint_id,
                    dirty_error,
                )
                await db.rollback()


async def _enqueue_ai_import_indexing_best_effort(
    *,
    processor_ids: list[UUID],
    imprint_ids: list[UUID],
    warnings: list[str],
) -> None:
    """Keep post-commit vector enqueue failures from falsifying import finality."""
    for processor_id in processor_ids:
        try:
            await enqueue_processor_indexing(processor_id, "upsert")
        except Exception as indexing_error:
            message = f"Processor indexing enqueue failed for '{processor_id}': {indexing_error}"
            logger.warning(message)
            warnings.append(message)

    for imprint_id in imprint_ids:
        try:
            await enqueue_corpus_indexing(imprint_id, "upsert")
        except Exception as indexing_error:
            message = f"Corpus indexing enqueue failed for '{imprint_id}': {indexing_error}"
            logger.warning(message)
            warnings.append(message)


# =============================================================================
# Helper Functions
# =============================================================================


def _sanitize_profile_image(url: str | None) -> str | None:
    """
    프로필 이미지 URL 정리

    - base64 이미지는 None 반환 (토큰 낭비 방지)
    - 일반 URL은 그대로 유지
    """
    if not url:
        return None

    # base64 데이터 URI 패턴 감지
    if url.startswith("data:"):
        # base64 이미지는 제외
        logger.debug("Excluding base64 profile image from export (token optimization)")
        return None

    # 일반 URL은 유지
    return url


def _sanitize_config(config: dict[str, Any]) -> dict[str, Any]:
    """
    Config에서 민감한 데이터 제거

    - API 키, 토큰 등을 ${VAR} 형식으로 치환
    - 개인 정보 제거
    """
    if not config:
        return {}

    sanitized = config.copy()

    # 민감한 키 패턴
    sensitive_keys = ["api_key", "secret", "token", "password", "credential"]

    def _sanitize_recursive(obj: Any, path: str = "") -> Any:
        if isinstance(obj, dict):
            result = {}
            for k, v in obj.items():
                key_lower = k.lower()
                is_sensitive = any(sk in key_lower for sk in sensitive_keys)

                if is_sensitive and isinstance(v, str) and not v.startswith("${"):
                    # 민감한 값을 변수로 치환
                    var_name = k.upper().replace("-", "_")
                    result[k] = f"${{{var_name}}}"
                else:
                    result[k] = _sanitize_recursive(v, f"{path}.{k}")
            return result
        elif isinstance(obj, list):
            return [_sanitize_recursive(item, f"{path}[]") for item in obj]
        else:
            return obj

    return _sanitize_recursive(sanitized)


def _transform_pipeline_for_export(pipeline: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    cognitive_pipeline의 processor_id를 문자열 참조로 변환 (Export용)
    """
    if not pipeline:
        return None

    result = copy.deepcopy(pipeline)

    # nodes 내의 processor_id 변환
    if "nodes" in result and isinstance(result["nodes"], dict):
        for node_id, node_data in result["nodes"].items():
            if "processor_id" in node_data:
                # UUID를 문자열로 변환
                pid = node_data["processor_id"]
                result["nodes"][node_id]["processor_id"] = str(pid) if pid else None

    return _reindex_pipeline_nodes(result)


def _transform_pipeline_for_import(
    pipeline: dict[str, Any] | None, id_mapping: dict[str, str]
) -> dict[str, Any] | None:
    """
    cognitive_pipeline의 processor_id를 새 ID로 매핑 (Import용)
    """
    if not pipeline:
        return None

    result = pipeline.copy()

    # nodes 내의 processor_id 매핑
    if "nodes" in result and isinstance(result["nodes"], dict):
        for node_id, node_data in result["nodes"].items():
            if "processor_id" in node_data:
                old_id = node_data["processor_id"]
                if old_id and old_id in id_mapping:
                    result["nodes"][node_id]["processor_id"] = id_mapping[old_id]

    return result


def _calculate_checksum(export_data: AIExportData) -> str:
    """Export 데이터의 체크섬 계산"""
    # checksum 필드를 제외한 데이터로 해시 계산
    data_copy = export_data.model_copy()
    data_copy.metadata.checksum = None

    payload = data_copy.model_dump(mode="json", exclude_none=True)
    payload = _strip_none(payload)
    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(json_str.encode()).hexdigest()[:16]


def _strip_none(value: Any) -> Any:
    """Recursively drop None values from dicts/lists."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            cleaned_item = _strip_none(item)
            if cleaned_item is None:
                continue
            cleaned[key] = cleaned_item
        return cleaned
    if isinstance(value, list):
        cleaned_list = []
        for item in value:
            cleaned_item = _strip_none(item)
            if cleaned_item is None:
                continue
            cleaned_list.append(cleaned_item)
        return cleaned_list
    return value


def _reindex_pipeline_nodes(pipeline: dict[str, Any]) -> dict[str, Any]:
    """Reindex pipeline node ids for export readability."""
    nodes = pipeline.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        return pipeline

    edges = pipeline.get("edges")
    if not isinstance(edges, list):
        edges = []

    def _node_sort_key(item: Any) -> Any:
        node_id, node_data = item
        if isinstance(node_data, dict):
            raw_x = node_data.get("x", 0)
            raw_y = node_data.get("y", 0)
        else:
            raw_x, raw_y = 0, 0
        try:
            x = float(raw_x)
        except (TypeError, ValueError):
            x = 0.0
        try:
            y = float(raw_y)
        except (TypeError, ValueError):
            y = 0.0
        return (y, x, str(node_id))

    layout_order = [node_id for node_id, _ in sorted(nodes.items(), key=_node_sort_key)]
    layout_index = {node_id: idx for idx, node_id in enumerate(layout_order)}

    adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes.keys()}
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source = edge.get("source")
        if not isinstance(source, str):
            continue
        for target in _collect_edge_targets(edge):
            if isinstance(target, str) and target in nodes:
                adjacency.setdefault(source, []).append(target)

    def _neighbor_sort_key(node_id: str) -> Any:
        return (layout_index.get(node_id, len(layout_index)), node_id)

    for source, targets in adjacency.items():
        seen = set()
        ordered_targets = []
        for target in sorted(targets, key=_neighbor_sort_key):
            if target in seen:
                continue
            seen.add(target)
            ordered_targets.append(target)
        adjacency[source] = ordered_targets

    entry_node_id = pipeline.get("entry_node_id")
    ordered: list[str] = []
    visited: set[str] = set()
    queue: deque[str] = deque()
    if isinstance(entry_node_id, str) and entry_node_id in nodes:
        queue.append(entry_node_id)

    while queue:
        node_id = queue.popleft()
        if node_id in visited:
            continue
        visited.add(node_id)
        ordered.append(node_id)
        for target in adjacency.get(node_id, []):
            if target not in visited:
                queue.append(target)

    for node_id in layout_order:
        if node_id not in visited:
            ordered.append(node_id)

    id_map = {old_id: str(idx + 1) for idx, old_id in enumerate(ordered)}

    new_nodes: dict[str, Any] = {}
    for old_id in ordered:
        new_nodes[id_map[old_id]] = nodes[old_id]
    pipeline["nodes"] = new_nodes

    new_edges = []
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        new_edge = edge.copy()
        new_edge["source"] = _remap_node_id(edge.get("source"), id_map)
        new_edge["target"] = _remap_node_id(edge.get("target"), id_map)

        targets = new_edge.get("targets")
        if isinstance(targets, list):
            new_edge["targets"] = [
                _remap_node_id(item, id_map) if isinstance(item, str) else item for item in targets if item is not None
            ]
        elif isinstance(targets, dict):
            new_targets: dict[str, Any] = {}
            for key, target in targets.items():
                if isinstance(target, dict):
                    target_copy = target.copy()
                    node_id = target_copy.get("node_id")
                    if isinstance(node_id, str):
                        target_copy["node_id"] = id_map.get(node_id, node_id)
                    new_targets[key] = target_copy
                elif isinstance(target, str):
                    new_targets[key] = id_map.get(target, target)
                else:
                    new_targets[key] = target
            new_edge["targets"] = new_targets
        elif isinstance(targets, str):
            new_edge["targets"] = id_map.get(targets, targets)

        conditions = new_edge.get("conditions")
        if isinstance(conditions, list):
            new_conditions = []
            for condition in conditions:
                if not isinstance(condition, dict):
                    continue
                cond_copy = condition.copy()
                target = cond_copy.get("target")
                if isinstance(target, str):
                    cond_copy["target"] = id_map.get(target, target)
                new_conditions.append(cond_copy)
            new_edge["conditions"] = new_conditions

        routes = new_edge.get("routes")
        if isinstance(routes, dict):
            new_routes: dict[str, Any] = {}
            for key, route in routes.items():
                if isinstance(route, dict):
                    route_copy = route.copy()
                    node_id = route_copy.get("node_id")
                    if isinstance(node_id, str):
                        route_copy["node_id"] = id_map.get(node_id, node_id)
                    new_routes[key] = route_copy
                elif isinstance(route, str):
                    new_routes[key] = {"node_id": id_map.get(route, route)}
                else:
                    new_routes[key] = route
            new_edge["routes"] = new_routes

        for key in ("default_node_id", "fallback_node_id", "merge_node_id"):
            value = new_edge.get(key)
            if isinstance(value, str):
                new_edge[key] = id_map.get(value, value)

        new_edges.append(new_edge)

    pipeline["edges"] = new_edges

    if isinstance(entry_node_id, str):
        pipeline["entry_node_id"] = id_map.get(entry_node_id, entry_node_id)

    triggers = pipeline.get("triggers")
    if isinstance(triggers, list):
        pipeline["triggers"] = [_remap_node_ids_in_payload(t, id_map) for t in triggers]

    return pipeline


def _collect_edge_targets(edge: dict[str, Any]) -> list[str]:
    targets: list[str] = []

    direct_target = edge.get("target")
    if isinstance(direct_target, str):
        targets.append(direct_target)

    extra_targets = edge.get("targets")
    if isinstance(extra_targets, list):
        targets.extend([item for item in extra_targets if isinstance(item, str)])
    elif isinstance(extra_targets, dict):
        for value in extra_targets.values():
            if isinstance(value, dict):
                node_id = value.get("node_id")
                if isinstance(node_id, str):
                    targets.append(node_id)
            elif isinstance(value, str):
                targets.append(value)
    elif isinstance(extra_targets, str):
        targets.append(extra_targets)

    conditions = edge.get("conditions")
    if isinstance(conditions, list):
        for condition in conditions:
            if isinstance(condition, dict):
                target = condition.get("target")
                if isinstance(target, str):
                    targets.append(target)

    routes = edge.get("routes")
    if isinstance(routes, dict):
        for route in routes.values():
            if isinstance(route, dict):
                node_id = route.get("node_id")
                if isinstance(node_id, str):
                    targets.append(node_id)
            elif isinstance(route, str):
                targets.append(route)

    for key in ("default_node_id", "fallback_node_id", "merge_node_id"):
        value = edge.get(key)
        if isinstance(value, str):
            targets.append(value)

    return targets


def _remap_node_id(value: Any, id_map: dict[str, str]) -> Any:
    if isinstance(value, str):
        return id_map.get(value, value)
    return value


def _remap_node_ids_in_payload(payload: Any, id_map: dict[str, str]) -> Any:
    if isinstance(payload, dict):
        remapped: dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, str) and (key == "node_id" or key.endswith("_node_id")):
                remapped[key] = id_map.get(value, value)
            elif isinstance(value, list) and key.endswith("_node_ids"):
                remapped[key] = [id_map.get(item, item) if isinstance(item, str) else item for item in value]
            else:
                remapped[key] = _remap_node_ids_in_payload(value, id_map)
        return remapped
    if isinstance(payload, list):
        return [_remap_node_ids_in_payload(item, id_map) for item in payload]
    return payload
