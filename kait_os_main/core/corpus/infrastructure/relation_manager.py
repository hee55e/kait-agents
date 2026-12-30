import logging
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import aliased

from kait_os_main.core.corpus.utils.token_extractor import TokenExtractor
from kait_os_main.crud.corpus import crud_corpus_edge

# DB Models (Deprecated Dependency - 추후 Pydantic Model로 전환 권장)
from kait_os_main.db_models.corpus import CorpusEdge, NeuralImprint

logger = logging.getLogger(__name__)


class RelationManager:
    """
    [Infrastructure Service]
    추출된 토큰(링크, 태그)을 기반으로 실제 그래프(DB)의 Edge를 생성/관리합니다.
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def process_relations(self, imprint: NeuralImprint, user_id: UUID, processor_id: UUID) -> dict:
        """
        문서 콘텐츠를 분석하여 관계(Edge)를 동기화합니다.

        Args:
            imprint: 대상 임프린트 노드
            user_id: 소유자 ID
            processor_id: 격리된 프로세서 ID

        Returns:
            처리 결과 통계
        """
        content = imprint.content or ""
        result = {
            "wikilinks": {"found": [], "created_edges": 0, "not_found": []},
            "tags": {"found": [], "created_tags": 0, "created_edges": 0},
        }

        # 1. Pure Logic으로 토큰 추출
        wikilinks = TokenExtractor.extract_wikilinks(content)
        tags = TokenExtractor.extract_tags(content)

        # 2. DB 작업 위임
        if wikilinks:
            result["wikilinks"] = await self._sync_wikilinks(imprint, wikilinks, user_id, processor_id)

        # Tags are no longer materialized as corpus nodes/files.
        # Keep them as metadata only, and actively clean up legacy tagged_with edges
        # / orphan auto-created tag nodes so old bad state gradually disappears.
        result["tags"] = await self._sync_tags(imprint, tags, user_id, processor_id)

        return result

    # === Deprecated Compatibility / Aliases ===

    async def extract_and_create_relations(self, imprint: NeuralImprint, user_id: UUID, processor_id: UUID) -> dict:
        """Alias for process_relations to support deprecated calls."""
        return await self.process_relations(imprint, user_id, processor_id)

    async def sync_tags(self, imprint: NeuralImprint, user_id: UUID, processor_id: UUID) -> dict:
        """
        Deprecated support for sync_tags.
        Maps to process_relations and adapts the output format to match deprecated expectations.
        """
        result = await self.process_relations(imprint, user_id, processor_id)
        tags_result = result.get("tags", {})

        return {
            "added": tags_result.get("created_tags", 0),
            "removed": 0,  # Not supported in current logic
            "orphans_cleaned": 0,  # Not supported in current logic
            "found": tags_result.get("found", []),
        }

    # --- Internal DB Logic (Private) ---

    async def _sync_wikilinks(
        self, source_imprint: NeuralImprint, links: list[str], user_id: UUID, processor_id: UUID
    ) -> dict:
        result = {"found": [], "created_edges": 0, "not_found": []}

        for link_name in links:
            # 타겟 노드 찾기
            target = await self._find_node_by_name(
                link_name, user_id, processor_id, exclude_id=source_imprint.imprint_id
            )

            if target:
                result["found"].append(link_name)
                # 엣지 생성 (중복 체크 포함)
                edge = await self._ensure_edge(
                    user_id,
                    processor_id,
                    source_imprint.imprint_id,
                    target.imprint_id,
                    "references",
                    provenance="wikilink",
                )
                if edge:
                    result["created_edges"] += 1
            else:
                result["not_found"].append(link_name)

        return result

    async def _sync_tags(
        self, source_imprint: NeuralImprint, tag_names: list[str], user_id: UUID, processor_id: UUID
    ) -> dict:
        result = {"found": [], "created_tags": 0, "created_edges": 0, "removed_edges": 0, "cleaned_orphans": 0}

        normalized_tags: list[str] = []
        seen: set[str] = set()
        for raw_tag in tag_names:
            tag = str(raw_tag or "").strip().lower()
            if not tag or tag in seen:
                continue
            seen.add(tag)
            normalized_tags.append(tag)

        # 메타데이터 업데이트 (Quick Access/RAG filter용)
        if source_imprint.imprint_metadata is None:
            source_imprint.imprint_metadata = {}
        if normalized_tags:
            source_imprint.imprint_metadata["tags"] = normalized_tags
        else:
            source_imprint.imprint_metadata.pop("tags", None)

        result["found"] = normalized_tags

        # Legacy cleanup: previous design materialized hashtags as tag nodes/files and
        # tagged_with edges. Remove those references whenever the source document is reprocessed.
        removed_edges, candidate_tag_ids = await self._remove_tag_edges_for_source(
            source_imprint.imprint_id,
            user_id=user_id,
            processor_id=processor_id,
        )
        result["removed_edges"] = removed_edges
        if candidate_tag_ids:
            result["cleaned_orphans"] = await self.cleanup_orphan_tags(
                user_id=user_id,
                processor_id=processor_id,
                candidate_tag_ids=candidate_tag_ids,
            )

        return result

    # --- Low Level DB Helpers ---

    async def _find_node_by_name(self, name: str, user_id: UUID, processor_id: UUID, exclude_id: UUID = None):
        """이름으로 노드 검색 (Case Insensitive)"""
        from sqlalchemy import func

        query = select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            func.lower(NeuralImprint.name) == name.lower(),
        )
        if exclude_id:
            query = query.where(NeuralImprint.imprint_id != exclude_id)

        res = await self.db.execute(query)
        return res.scalar_one_or_none()

    async def _remove_tag_edges_for_source(
        self,
        source_id: UUID,
        *,
        user_id: UUID,
        processor_id: UUID,
    ) -> tuple[int, list[UUID]]:
        """Remove legacy tag edges only when both endpoints remain in one corpus partition."""
        source = aliased(NeuralImprint)
        target = aliased(NeuralImprint)
        result = await self.db.execute(
            select(CorpusEdge)
            .join(source, source.imprint_id == CorpusEdge.source_id)
            .join(target, target.imprint_id == CorpusEdge.target_id)
            .where(
                CorpusEdge.source_id == source_id,
                CorpusEdge.processor_id == processor_id,
                CorpusEdge.relation_type == "tagged_with",
                source.user_id == user_id,
                source.processor_id == processor_id,
                target.user_id == user_id,
                target.processor_id == processor_id,
            )
        )
        edges = result.scalars().all()
        candidate_tag_ids = list({edge.target_id for edge in edges if edge.target_id})
        for edge in edges:
            await self.db.delete(edge)
        if edges:
            await self.db.flush()
        return len(edges), candidate_tag_ids

    async def cleanup_orphan_tags(
        self,
        user_id: UUID,
        processor_id: UUID,
        candidate_tag_ids: list[UUID] | None = None,
    ) -> int:
        query = select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.node_type == "tag",
        )
        if candidate_tag_ids:
            query = query.where(NeuralImprint.imprint_id.in_(candidate_tag_ids))

        result = await self.db.execute(query)
        tag_nodes = result.scalars().all()

        cleaned = 0
        for tag_node in tag_nodes:
            metadata = tag_node.imprint_metadata or {}
            if not metadata.get("auto_created"):
                continue

            edge_result = await self.db.execute(
                select(CorpusEdge.edge_id)
                .where(
                    or_(
                        CorpusEdge.source_id == tag_node.imprint_id,
                        CorpusEdge.target_id == tag_node.imprint_id,
                    )
                )
                .limit(1)
            )
            if edge_result.first() is not None:
                continue

            await self.db.delete(tag_node)
            cleaned += 1

        if cleaned:
            await self.db.flush()
        return cleaned

    async def _ensure_edge(
        self,
        user_id: UUID,
        processor_id: UUID,
        source_id: UUID,
        target_id: UUID,
        relation_type: str,
        *,
        provenance: str,
    ):
        """Create one deduplicated edge inside the requested corpus partition."""
        return await crud_corpus_edge.create_edge_scoped(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            source_id=source_id,
            target_id=target_id,
            relation_type=relation_type,
            provenance=provenance,
            weight=1.0,
            is_directed=True,
            deduplicate=True,
        )

    async def create_folder_hierarchy_edges(
        self,
        parent_id: UUID,
        child_id: UUID,
        processor_id: UUID,
        user_id: UUID,
    ) -> CorpusEdge | None:
        """
        폴더 계층 구조를 위한 part_of 엣지를 생성합니다.
        (Deprecated function migrated to RelationManager method)
        """
        return await self._ensure_edge(
            user_id=user_id,
            processor_id=processor_id,
            source_id=child_id,  # 자식 -> 부모 (part_of)
            target_id=parent_id,
            relation_type="part_of",
            provenance="hierarchy",
        )
