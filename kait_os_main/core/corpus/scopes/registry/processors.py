from uuid import NAMESPACE_DNS, UUID, uuid5

from kait_os_main.core.corpus.base import CorpusNode, CorpusScope, ICorpusScopeHandler, StorageType
from kait_os_main.core.execution.processor_types.registry import ProcessorTypeRegistry


class RegistryProcessorHandler(ICorpusScopeHandler):
    """
    Adapter that exposes the core execution processor types as CorpusNodes.
    It does NOT store data, but bridges 'Code' to 'Knowledge'.
    """

    def __init__(self):
        self._registry = ProcessorTypeRegistry()

    async def get_node(
        self,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> CorpusNode | None:
        """
        Find a processor type by generated UUID derived from its type_name.
        Complexity: O(N) scan required because we map ID -> Name on the fly,
        or we can regenerate ID from names if we know the name?
        Here we scan for safety.
        """
        # Since this is an in-memory mapped registry, we iterate to find the matching ID.
        # This is efficient enough for registry size (< 100 types).
        all_nodes = await self.search(query="")
        for node in all_nodes:
            if node.id == node_id:
                return node
        return None

    async def search(self, query: str, user_id: UUID = None, processor_id: UUID = None, **kwargs) -> list[CorpusNode]:
        """
        Convert ProcessorType metadata into CorpusNodes.
        Processor Isolation: Registry is generally 'public' to system components,
        so we don't strict-filter by processor_id unless specified.
        """
        meta_list = self._registry.list_types_with_metadata()
        nodes = []

        for meta in meta_list:
            type_name = meta.get("type_name")
            if not type_name:
                continue

            # Filter by query if provided
            description = meta.get("description", "")
            if query and (query.lower() not in type_name.lower() and query.lower() not in description.lower()):
                continue

            # Deterministic ID generation based on type_name
            # This ensures the same processor always gets the same CorpusNode ID without DB.
            node_id = uuid5(NAMESPACE_DNS, f"kait-processor-{type_name}")

            node = CorpusNode(
                id=node_id,
                scope=CorpusScope.REGISTRY,
                name=type_name,
                description=description,
                node_type="processor_unit_spec",
                storage_type=StorageType.FILE,
                reference=meta.get("manifest_path", ""),  # Link to actual manifest file
                metadata={
                    "class_name": meta.get("class_name"),
                    "category": meta.get("category", "uncategorized"),
                    "version": meta.get("version", "1.0.0"),
                    "config_schema": meta.get("config_schema", {}),  # If available
                },
                # Registry is shared, so no specific owner
                user_id=None,
                processor_id=None,
            )
            nodes.append(node)

        return nodes

    async def add_node(self, node: CorpusNode) -> CorpusNode:
        """
        Registry is Read-Only from Corpus API perspective.
        To add a processor, a developer must add a Python file/manifest.
        """
        raise PermissionError("Registry Scope is Read-Only. Please add new processor types via codebase.")
