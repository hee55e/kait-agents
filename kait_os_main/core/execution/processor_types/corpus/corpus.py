from typing import Any
from uuid import UUID

from kait_os_main.core.corpus.base import CorpusScope
from kait_os_main.core.corpus.manager import corpus_manager
from kait_os_main.core.execution.processor_types.base import ProcessorType


class CorpusProcessorType(ProcessorType):
    """
    Corpus Processor: Static Knowledge Storage.
    Primarily acts as a container for NeuralImprints (partitioned by its processor_id).
    When executed in a graph, it can act as a retriever/filter over its own knowledge.
    """

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Execute as Retriever.

        Args:
            input_data: Expected to have 'content' or 'query' string.
            context: Must contain 'processor_id' (self ID) and 'user_id'.
            config: 'limit' (default 5).

        Returns:
            Dict with 'output' (summary) and 'metadata' (list of results).
        """
        typed_input = self.ensure_input(input_data)
        query = typed_input.get_text() or input_data.get("query", "")

        # Determine IDs
        processor_id = context.get("processor_id") or config.get("processor_id")
        user_id = context.get("user_id")

        # Config extraction
        limit = config.get("limit", 5)

        if not processor_id:
            return self.error_result("Execution context missing processor_id. Corpus cannot identify itself.")

        # Normalize UUID
        if isinstance(processor_id, str):
            processor_id = UUID(processor_id)
        if isinstance(user_id, str):
            user_id = UUID(user_id)

        # Perform Search restricted to THIS corpus
        nodes = await corpus_manager.search_knowledge(
            scope=CorpusScope.USER, query=query, user_id=user_id, processor_id=processor_id, limit=limit
        )

        results = [
            {
                "id": str(n.id),
                "name": n.name,
                "content": n.content,
                "score": getattr(n, "score", 0.0),
                "metadata": n.metadata,
            }
            for n in nodes
        ]

        # Build Output String
        if not results:
            summary = "No relevant information found in this corpus."
        else:
            summary = f"Found {len(results)} relevant entries:\n"
            for i, r in enumerate(results, 1):
                preview = r["content"][:100].replace("\n", " ") + "..." if r["content"] else "No content"
                summary += f"{i}. {r['name']}: {preview}\n"

        return self.success_result(output=summary, metadata={"results": results, "count": len(results)})
