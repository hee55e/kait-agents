"""
Intelligence Taxonomy API Resource

Provides categorization and organization for processors and AI instances:
- Category management
- Entity categorization (processors/instances)
- Search by category
- Bulk operations
"""

from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.resources.base import BaseResource


class IntelligenceTaxonomyResource(BaseResource):
    """
    Intelligence Taxonomy API wrapper for categorizing processors and AI instances.
    """

    # === Processor Categories ===

    async def get_processor_categories(self) -> dict[str, Any]:
        """
        Get processor category tree.

        Returns:
            Dictionary with category tree structure

        Example:
            >>> tree = await client.intelligence_taxonomy.get_processor_categories()
            >>> print(tree['tree'])
        """
        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/processors/categories",
        )
        return response

    async def update_processor_category(
        self,
        entity_id: UUID,
        new_category: str,
    ) -> dict[str, Any]:
        """
        Update a processor's category.

        Args:
            entity_id: Processor ID
            new_category: New category path (e.g., 'analysis.strategy')

        Returns:
            Dictionary with update result

        Example:
            >>> await client.intelligence_taxonomy.update_processor_category(
            ...     entity_id=processor_id,
            ...     new_category="analysis.data"
            ... )
        """
        payload = {
            "entity_id": str(entity_id),
            "new_category": new_category,
        }

        response = await self._request(
            "PUT",
            "/api/intelligence-taxonomy/processors/category",
            json=payload,
        )
        return response

    async def bulk_update_processor_categories(
        self,
        updates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Bulk update processor categories.

        Args:
            updates: List of update dicts with 'entity_id' and 'new_category'

        Returns:
            Dictionary with bulk update results

        Example:
            >>> updates = [
            ...     {"entity_id": str(id1), "new_category": "analysis.text"},
            ...     {"entity_id": str(id2), "new_category": "generation.code"}
            ... ]
            >>> result = await client.intelligence_taxonomy.bulk_update_processor_categories(updates)
        """
        payload = {"updates": updates}

        response = await self._request(
            "PUT",
            "/api/intelligence-taxonomy/processors/categories/bulk",
            json=payload,
        )
        return response

    async def list_processors_by_category(
        self,
        category: str,
    ) -> dict[str, Any]:
        """
        List processors filtered by category.

        Args:
            category: Category path to filter (required)

        Returns:
            Dictionary with processor list and category info

        Example:
            >>> result = await client.intelligence_taxonomy.list_processors_by_category("analysis")
            >>> print(f"Found {len(result['results'])} processors")
        """
        params = {"category": category}

        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/processors/list",
            params=params,
        )
        return response

    async def search_processors(
        self,
        category: str,
        include_subcategories: bool = True,
    ) -> dict[str, Any]:
        """
        Search processors by category prefix.

        Args:
            category: Category prefix to search
            include_subcategories: Include subcategories (default True)

        Returns:
            Dictionary with search results

        Example:
            >>> results = await client.intelligence_taxonomy.search_processors(
            ...     category="generation"
            ... )
        """
        params = {
            "category": category,
            "include_subcategories": include_subcategories,
        }

        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/processors/search",
            params=params,
        )
        return response

    # === AI Instance Categories ===

    async def get_instance_categories(self) -> dict[str, Any]:
        """
        Get AI instance category tree.

        Returns:
            Dictionary with category tree structure

        Example:
            >>> tree = await client.intelligence_taxonomy.get_instance_categories()
            >>> print(tree['tree'])
        """
        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/instances/categories",
        )
        return response

    async def update_instance_category(
        self,
        entity_id: UUID,
        new_category: str,
    ) -> dict[str, Any]:
        """
        Update an AI instance's category.

        Args:
            entity_id: AI instance ID
            new_category: New category path (e.g., 'assistant.coding')

        Returns:
            Dictionary with update result

        Example:
            >>> await client.intelligence_taxonomy.update_instance_category(
            ...     entity_id=instance_id,
            ...     new_category="assistant.research"
            ... )
        """
        payload = {
            "entity_id": str(entity_id),
            "new_category": new_category,
        }

        response = await self._request(
            "PUT",
            "/api/intelligence-taxonomy/instances/category",
            json=payload,
        )
        return response

    async def list_instances_by_category(
        self,
        category: str,
    ) -> dict[str, Any]:
        """
        List AI instances filtered by category.

        Args:
            category: Category path to filter (required)

        Returns:
            Dictionary with instance list and category info

        Example:
            >>> result = await client.intelligence_taxonomy.list_instances_by_category("assistant")
            >>> print(f"Found {len(result['instances'])} instances")
        """
        params = {"category": category}

        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/instances/list",
            params=params,
        )
        return response

    async def search_instances(
        self,
        category: str,
        include_subcategories: bool = True,
    ) -> dict[str, Any]:
        """
        Search AI instances by category prefix.

        Args:
            category: Category path prefix
            include_subcategories: Include subcategories in search

        Returns:
            Dictionary with search results

        Example:
            >>> results = await client.intelligence_taxonomy.search_instances(\"assistant\", True)
        """
        params = {
            "category": category,
            "include_subcategories": include_subcategories,
        }

        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/instances/search",
            params=params,
        )
        return response

    # === Category Management ===

    async def rename_category(
        self,
        entity_type: str,
        old_category: str,
        new_category: str,
    ) -> dict[str, Any]:
        """
        Rename a category (affects all entities in that category).

        Args:
            entity_type: 'processor' or 'instance'
            old_category: Current category path
            new_category: New category path

        Returns:
            Dictionary with rename result

        Example:
            >>> await client.intelligence_taxonomy.rename_category(
            ...     old_category="analysis.old",
            ...     new_category="analysis.new"
            ... )
        """
        payload = {
            "old_category": old_category,
            "new_category": new_category,
        }

        response = await self._request(
            "POST",
            "/api/intelligence-taxonomy/categories/rename",
            params={"entity_type": entity_type},
            json=payload,
        )
        return response

    async def delete_category(
        self,
        entity_type: str,
        category: str,
        move_to_uncategorized: bool = True,
    ) -> dict[str, Any]:
        """
        Delete a category.

        Args:
            entity_type: 'processor' or 'instance'
            category: Category path to delete
            move_to_uncategorized: If True, move entities to uncategorized

        Returns:
            Dictionary with deletion result

        Example:
            >>> await client.intelligence_taxonomy.delete_category(
            ...     entity_type="instance",
            ...     category="deprecated",
            ...     move_to_uncategorized=True
            ... )
        """
        payload = {
            "category": category,
            "move_to_uncategorized": move_to_uncategorized,
        }

        response = await self._request(
            "DELETE",
            "/api/intelligence-taxonomy/categories",
            params={"entity_type": entity_type},
            json=payload,
        )
        return response

    async def get_category_metadata(
        self,
        category: str,
        entity_type: str = "processor",
    ) -> dict[str, Any]:
        """
        Get metadata for a specific category (icon, color, description).

        Args:
            category: Category path
            entity_type: 'processor' or 'instance' (default 'processor')

        Returns:
            Dictionary with category metadata

        Example:
            >>> metadata = await client.intelligence_taxonomy.get_category_metadata("analysis")
            >>> print(metadata)
        """
        params = {
            "category": category,
            "entity_type": entity_type,
        }

        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/categories/metadata",
            params=params,
        )
        return response

    async def get_default_categories(self) -> dict[str, Any]:
        """
        Get default/suggested category structure.

        Returns:
            Dictionary with default categories

        Example:
            >>> defaults = await client.intelligence_taxonomy.get_default_categories()
            >>> print(defaults['processor_categories'])
        """
        response = await self._request(
            "GET",
            "/api/intelligence-taxonomy/categories/defaults",
        )
        return response
