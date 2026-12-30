from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.corpus.base import CorpusNode, CorpusScope, ICorpusScopeHandler, StorageType
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.corpus import NeuralImprint
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.schemas.corpus import NeuralImprintCreate


class StandardCorpusHandler(ICorpusScopeHandler):
    """
    Standard adapter for Database-backed Corpus operations.
    Wraps existing 'crud_corpus' logic to comply with ICorpusScopeHandler interface.
    """

    def __init__(self, scope: CorpusScope):
        self.scope = scope

    async def get_node(
        self,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> CorpusNode | None:
        """Read a DB-backed node inside its canonical user + processor boundary."""
        self._require_scope_ids(user_id=user_id, processor_id=processor_id)
        async with AsyncSessionLocal() as db:
            imprint = await crud_corpus.get_imprint_scoped(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=node_id,
            )
        return self._to_corpus_node(imprint) if imprint is not None else None

    async def search(
        self,
        query: str,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
        **kwargs,
    ) -> list[CorpusNode]:
        """Search only inside one canonical user + processor corpus partition."""
        self._require_scope_ids(user_id=user_id, processor_id=processor_id)
        from sqlalchemy import select

        async with AsyncSessionLocal() as db:
            stmt = select(NeuralImprint).where(
                NeuralImprint.user_id == user_id,
                NeuralImprint.processor_id == processor_id,
            )
            if query:
                stmt = stmt.where(NeuralImprint.name.ilike(f"%{query}%"))
            result = await db.execute(stmt)
            imprints = result.scalars().all()

        return [self._to_corpus_node(n) for n in imprints]

    @staticmethod
    def _require_scope_ids(*, user_id: UUID | None, processor_id: UUID | None) -> None:
        if user_id is None or processor_id is None:
            raise ValueError("StandardCorpusHandler requires user_id and processor_id for DB-backed access.")

    async def add_node(self, node: CorpusNode) -> CorpusNode:
        """
        Add a new node to the DB.
        """
        # Convert CorpusNode -> NeuralImprintSchema
        schema = NeuralImprintCreate(
            name=node.name,
            content=str(node.content) if node.content else "",
            imprint_type=node.node_type,  # Mapping node_type to imprint_type for compatibility
            node_type=node.node_type,
            imprint_metadata=node.metadata or {},
        )

        # Require user_id and processor_id for insertion
        if not node.user_id or not node.processor_id:
            raise ValueError("StandardCorpusHandler requires user_id and processor_id for new nodes.")

        async with AsyncSessionLocal() as db:
            new_imprint = await crud_corpus.create_imprint(
                db, user_id=node.user_id, processor_id=node.processor_id, imprint_data=schema
            )
            # Make sure to commit since the session will close
            await db.commit()

            # Need to refresh to get ID and fields populated by DB
            await db.refresh(new_imprint)

            # Convert inside session scope
            return self._to_corpus_node(new_imprint)

    def _to_corpus_node(self, imprint: NeuralImprint) -> CorpusNode:
        """Helper to convert DB Model to CorpusNode Pydantic Model"""
        created_at = self._resolve_imprint_timestamp(
            imprint,
            attribute_names=("created_at",),
            metadata_keys=("created_at", "createdAt", "created"),
        )
        updated_at = self._resolve_imprint_timestamp(
            imprint,
            attribute_names=("updated_at",),
            metadata_keys=("updated_at", "updatedAt", "modified_at", "modifiedAt", "mtime"),
            fallback=created_at,
        )
        if created_at is None:
            created_at = updated_at or datetime.now(UTC)
        if updated_at is None:
            updated_at = created_at

        return CorpusNode(
            id=imprint.imprint_id,
            scope=self.scope,
            name=imprint.name,
            description=None,  # DB model doesn't have description field yet
            node_type=imprint.node_type or "unknown",
            storage_type=StorageType.DATABASE,  # Currently defaulting to DB
            reference=None,
            content=imprint.content,  # Load content from DB (heavy!)
            width=getattr(imprint, "visual_width", None),
            height=getattr(imprint, "visual_height", None),
            metadata=imprint.imprint_metadata or {},
            user_id=imprint.user_id,
            processor_id=imprint.processor_id,
            created_at=created_at,
            updated_at=updated_at,
        )

    @staticmethod
    def _normalize_datetime(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=UTC)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        return None

    def _resolve_imprint_timestamp(
        self,
        imprint: NeuralImprint,
        *,
        attribute_names: tuple[str, ...],
        metadata_keys: tuple[str, ...],
        fallback: datetime | None = None,
    ) -> datetime | None:
        for attribute_name in attribute_names:
            normalized = self._normalize_datetime(getattr(imprint, attribute_name, None))
            if normalized is not None:
                return normalized

        metadata = getattr(imprint, "imprint_metadata", None)
        if isinstance(metadata, dict):
            for metadata_key in metadata_keys:
                normalized = self._normalize_datetime(metadata.get(metadata_key))
                if normalized is not None:
                    return normalized

        embedded_at = self._normalize_datetime(getattr(imprint, "embedded_at", None))
        if embedded_at is not None:
            return embedded_at

        return fallback
