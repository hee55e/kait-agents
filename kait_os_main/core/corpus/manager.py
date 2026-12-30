from typing import TYPE_CHECKING, Optional
from uuid import UUID

from .base import CorpusScope, ICorpusScopeHandler

if TYPE_CHECKING:
    from .base import CorpusNode


class CorpusManager:
    """
    Central Access Point for KAIT Corpus Trinity.
    Singleton Pattern.
    """

    _instance = None
    _handlers: dict[CorpusScope, ICorpusScopeHandler] = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(CorpusManager, cls).__new__(cls)
            cls._instance._initialize()
        return cls._instance

    def _initialize(self):
        # Handlers will be registered during system startup
        self._handlers = {}

    def register_handler(self, scope: CorpusScope, handler: ICorpusScopeHandler):
        """Register a handler implementation for a specific scope."""
        self._handlers[scope] = handler

    def get_handler(self, scope: CorpusScope) -> ICorpusScopeHandler:
        """Get the registered handler for the scope."""
        handler = self._handlers.get(scope)
        if not handler:
            raise NotImplementedError(f"Handler for scope '{scope}' is not registered yet.")
        return handler

    # --- Convenience Methods ---

    async def get_node(
        self,
        scope: CorpusScope,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> Optional["CorpusNode"]:  # ForwardRef solved by generic return
        handler = self.get_handler(scope)
        return await handler.get_node(node_id, user_id=user_id, processor_id=processor_id)

    async def search_knowledge(
        self, scope: CorpusScope, query: str, user_id: UUID, processor_id: UUID | None = None, **kwargs
    ):
        """Unified search interface with isolation enforcement."""
        handler = self.get_handler(scope)
        return await handler.search(query, user_id, processor_id, **kwargs)


# Global Instance
corpus_manager = CorpusManager()
