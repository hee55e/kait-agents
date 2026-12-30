from uuid import UUID

from kait_os_main.core.corpus.base import CorpusNode, CorpusScope, ICorpusScopeHandler, StorageType
from kait_os_main.core.corpus.infrastructure.filesystem import FilesystemManager
from kait_os_main.core.corpus.infrastructure.standard import StandardCorpusHandler

from kait_os_main.core.system.path_provider import get_user_storage_root


class UserNotebookHandler(ICorpusScopeHandler):
    """
    Handler for User Personal Corpus (Notebook).
    Implements the 'Hybrid Storage' model:
    - Large content -> Filesystem (orchestrated by FilesystemManager)
    - Metadata & Index -> Database (orchestrated by StandardCorpusHandler)
    """

    def __init__(self, root_dir: str = None):
        self._db_handler = StandardCorpusHandler(CorpusScope.USER)

        # PathProvider is the single owner of the default user-storage root.
        storage_root = root_dir if root_dir is not None else get_user_storage_root()
        self._fs_handler = FilesystemManager(storage_root)

    async def get_node(
        self,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> CorpusNode | None:
        """
        Retrieves a node.
        If content is stored in FILE, it lazily loads from disk if requested (or returns reference).
        For performance, we might return the node with 'reference' and let the caller load content if needed.
        Currently, StandardCorpusHandler loads content from DB.
        We need to override this behavior if storage_type is FILE.
        """
        node = await self._db_handler.get_node(
            node_id,
            user_id=user_id,
            processor_id=processor_id,
        )
        if not node:
            return None

        # If content is external referenced file, we might load it here OR just return the path.
        # For a 'Notebook' experience, we often need the content.
        # Let's check storage_type.
        if node.storage_type == StorageType.FILE and node.reference:
            # Check if content is empty in DB, if so try load from file
            if not node.content:
                try:
                    # reference is relative path in storage
                    text_content = await self._fs_handler.read_text(node.reference)
                    if text_content:
                        node.content = text_content
                except Exception:
                    # File missing or error? Log warning but return node
                    pass

        return node

    async def search(self, query: str, user_id: UUID = None, processor_id: UUID = None, **kwargs) -> list[CorpusNode]:
        """Delegates search to DB handler."""
        return await self._db_handler.search(query, user_id, processor_id, **kwargs)

    async def add_node(self, node: CorpusNode) -> CorpusNode:
        """
        Saves a new note/document.
        Strategy:
        1. If content is large, save to FS -> get path.
        2. Create DB entry with reference = path, content = truncated or full (depending on policy).
        """
        # Enforce User Scope
        if node.scope != CorpusScope.USER:
            # Assuming we can mutate or just proceed as User scope
            pass

        # Hybrid Storage Decision Logic
        # For now, let's say ALL new user notes act as 'Files' for consistency with NotebookLM model.
        # Unless explicitly DATABASE type.

        if node.storage_type == StorageType.FILE or (node.content and len(node.content) > 1000):
            # Save to Filesystem
            # Generate safe filename: {uuid}_{name}.md
            safe_name = "".join([c for c in node.name if c.isalnum() or c in (" ", "-", "_")]).strip()
            filename = f"{node.id}_{safe_name}.md"

            # Save
            file_path, stats = await self._fs_handler.write_text(filename, node.content or "")

            # Update Node Metadata
            node.storage_type = StorageType.FILE
            node.reference = filename  # Store relative path
            # Optionally clear content from DB object to save DB space,
            # BUT for full-text search (Postgres), we might want to keep it in DB too?
            # KAIT Architecture: "DB is Metadata + Vectors". Content relies on Files.
            # So we set content=None or keep it?
            # Let's keep it in DB for simplified RAG for now, but mark it as FILE backed.
            pass

        return await self._db_handler.add_node(node)

    async def import_file(self, source_path: str, user_id: UUID, processor_id: UUID) -> CorpusNode:
        """
        Ingest an external file into the User Corpus.
        (Future feature)
        """
        pass
