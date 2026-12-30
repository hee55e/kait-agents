from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.corpus.base import CorpusNode, CorpusScope, ICorpusScopeHandler, StorageType
from kait_os_main.core.corpus.infrastructure.standard import StandardCorpusHandler


class SystemLogHandler(ICorpusScopeHandler):
    """
    Handler for System Corpus (Logs & Memories).
    Focuses on recording AI execution logs, errors, and self-reflection data.
    Uses Composition to delegate storage details to StandardCorpusHandler.
    """

    def __init__(self):
        self._backend = StandardCorpusHandler(CorpusScope.SYSTEM)

    async def get_node(
        self,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> CorpusNode | None:
        return await self._backend.get_node(
            node_id,
            user_id=user_id,
            processor_id=processor_id,
        )

    async def search(self, query: str, user_id: UUID = None, processor_id: UUID = None, **kwargs) -> list[CorpusNode]:
        return await self._backend.search(query, user_id, processor_id, **kwargs)

    async def add_node(self, node: CorpusNode) -> CorpusNode:
        # Enforce System Scope
        if node.scope != CorpusScope.SYSTEM:
            # We can either raise error or force it. Forcing is safer for this handler.
            # But technically, the caller should have set it.
            # We'll create a copy to avoid mutating the input if needed,
            # but Pydantic immutable style prefers model_copy if we change fields.
            # For now, let's trust backend or simple attribute set if mutable.
            pass
        return await self._backend.add_node(node)

    # --- High Level Logging APIs ---

    async def log_event(
        self, processor_id: UUID, event_type: str, content: str, level: str = "INFO", metadata: dict[str, Any] = None
    ) -> CorpusNode:
        """
        Record a system event as a CorpusNode.
        This allows the AI to 'remember' what it did.
        """
        node_id = uuid4()
        meta = metadata or {}
        meta.update({"level": level, "event_type": event_type, "timestamp": datetime.utcnow().isoformat()})

        node = CorpusNode(
            id=node_id,
            scope=CorpusScope.SYSTEM,
            name=f"[{level}] {event_type} - {node_id.hex[:8]}",
            description=f"System Log for {event_type}",
            node_type="log_entry",
            storage_type=StorageType.DATABASE,
            content=content,
            metadata=meta,
            # System logs might not belong to a specific user, but usually belong to a processor
            # We need a system user ID or nullable user_id.
            # Current Schema requires user_id. We might need a 'System User' UUID constantly.
            # For now, we require caller to pass context if possible,
            # OR we define a convention for System User.
            user_id=UUID("00000000-0000-0000-0000-000000000000"),  # Placeholder System ID?
            processor_id=processor_id,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )

        return await self.add_node(node)

    async def log_error(self, processor_id: UUID, error_msg: str, traceback: str = None) -> CorpusNode:
        """Convenience method for error logging."""
        return await self.log_event(
            processor_id=processor_id,
            event_type="system_error",
            content=f"{error_msg}\n\nTraceback:\n{traceback}" if traceback else error_msg,
            level="ERROR",
        )
