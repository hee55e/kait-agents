"""Intelligence Taxonomy Service.

This service manages category paths for ProcessorUnits and AIInstances.
All category normalization/validation rules are delegated to the shared
Intelligence Taxonomy contract module.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.intelligence_taxonomy import (
    DEFAULT_INSTANCE_CATEGORIES as INSTANCE_CATEGORY_DEFAULTS,
    DEFAULT_PROCESSOR_CATEGORIES as PROCESSOR_CATEGORY_DEFAULTS,
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
    parse_category_path,
    validate_category_path,
)
from kait_os_main.core.exceptions import KAITError
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit

logger = logging.getLogger(__name__)


class IntelligenceTaxonomyService:
    """Service for managing the Intelligence Taxonomy System."""

    DEFAULT_PROCESSOR_CATEGORIES = PROCESSOR_CATEGORY_DEFAULTS
    DEFAULT_INSTANCE_CATEGORIES = INSTANCE_CATEGORY_DEFAULTS

    def __init__(self, db: AsyncSession):
        self.db = db

    # ==================== Category Contract Wrappers ====================

    def validate_category_path(self, category: str) -> bool:
        """Validate category path format with the shared contract."""
        return validate_category_path(category)

    def parse_category_path(self, category: str) -> list[str]:
        """Parse a category path into hierarchical segments."""
        try:
            return parse_category_path(category)
        except ValueError:
            return []

    def build_category_tree(self, categories_with_counts: dict[str, int]) -> dict[str, Any]:
        """Build a hierarchical tree structure from flat category paths with counts."""
        tree: dict[str, Any] = {}

        for category, count in categories_with_counts.items():
            if category == UNCATEGORIZED_CATEGORY:
                continue

            parts = self.parse_category_path(category)
            current = tree

            for i, part in enumerate(parts):
                if part not in current:
                    current[part] = {
                        "path": ".".join(parts[: i + 1]),
                        "name": part,
                        "children": {},
                        "count": 0,
                    }

                if i == len(parts) - 1:
                    current[part]["count"] = count

                current = current[part]["children"]

        return tree

    def get_category_metadata(self, category_path: str, entity_type: str = "processor") -> dict[str, Any]:
        """Get metadata for a category (icon, color, description)."""
        normalized = self._normalize_or_raise(category_path)

        defaults = (
            self.DEFAULT_PROCESSOR_CATEGORIES
            if entity_type == "processor"
            else self.DEFAULT_INSTANCE_CATEGORIES
        )

        if normalized in defaults:
            return defaults[normalized]

        parts = self.parse_category_path(normalized)
        if not parts:
            return {
                "name": "Uncategorized",
                "description": "Category: uncategorized",
                "icon": "📁",
                "color": "#888888",
            }

        return {
            "name": " / ".join(part.replace("_", " ").replace("-", " ").title() for part in parts),
            "description": f"Category: {normalized}",
            "icon": "📁",
            "color": "#888888",
        }

    # ==================== Internal Helpers ====================

    def _resolve_entity(self, entity_type: str):
        if entity_type == "processor":
            return ProcessorUnit, "processor_id"
        if entity_type == "instance":
            return AIInstance, "ai_instance_id"
        raise KAITError(f"Invalid entity_type: {entity_type}")

    def _normalize_or_raise(self, category: str | None, *, field_name: str = "category") -> str:
        try:
            return normalize_category_path(category)
        except ValueError as exc:
            raise KAITError(f"Invalid {field_name}: {category}") from exc

    @staticmethod
    def _category_scope_clause(model_cls, normalized_category: str):
        """Exact category + descendants only (avoid accidental prefix collisions)."""
        return or_(
            model_cls.category == normalized_category,
            model_cls.category.like(f"{normalized_category}.%"),
        )

    async def _get_categories(self, user_id: UUID, entity_type: str) -> dict[str, Any]:
        model_cls, id_field = self._resolve_entity(entity_type)
        id_column = getattr(model_cls, id_field)

        try:
            result = await self.db.execute(
                select(model_cls.category, func.count(id_column).label("count"))
                .where(model_cls.user_id == user_id)
                .group_by(model_cls.category)
            )

            category_counts: dict[str, int] = {}
            for row in result.all():
                raw_category = getattr(row, "category", None)
                count = int(getattr(row, "count", 0) or 0)

                try:
                    normalized = normalize_category_path(raw_category)
                except ValueError:
                    logger.warning("Invalid category value detected in DB: %s", raw_category)
                    normalized = UNCATEGORIZED_CATEGORY

                category_counts[normalized] = category_counts.get(normalized, 0) + count

            categories_without_uncategorized = {
                cat: count for cat, count in category_counts.items() if cat != UNCATEGORIZED_CATEGORY
            }
            tree = self.build_category_tree(categories_without_uncategorized)

            for category in categories_without_uncategorized.keys():
                metadata = self.get_category_metadata(category, entity_type)
                parts = self.parse_category_path(category)
                node = tree
                for part in parts[:-1]:
                    node = node[part]["children"]
                if parts:
                    leaf = node[parts[-1]]
                    count = leaf["count"]
                    leaf.update(metadata)
                    leaf["count"] = count

            uncategorized_count = category_counts.get(UNCATEGORIZED_CATEGORY, 0)
            total_count = sum(category_counts.values())

            return {
                "tree": tree,
                "categories": sorted(categories_without_uncategorized.keys()),
                "uncategorized_count": uncategorized_count,
                "total_count": total_count,
            }

        except Exception as exc:
            logger.error("Error fetching %s categories: %s", entity_type, exc)
            raise KAITError(f"Failed to fetch {entity_type} categories: {str(exc)}") from exc

    async def _update_entity_category(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        new_category: str,
        user_id: UUID,
    ) -> bool:
        model_cls, id_field = self._resolve_entity(entity_type)
        normalized = self._normalize_or_raise(new_category, field_name="new_category")

        try:
            result = await self.db.execute(
                select(model_cls).where(
                    getattr(model_cls, id_field) == entity_id,
                    model_cls.user_id == user_id,
                )
            )
            entity = result.scalar_one_or_none()
            if not entity:
                raise KAITError(f"{entity_type} not found or access denied")

            entity.category = normalized
            await self.db.commit()

            logger.info("Updated %s %s category to %s", entity_type, entity_id, normalized)
            return True

        except Exception as exc:
            await self.db.rollback()
            logger.error("Error updating %s category: %s", entity_type, exc)
            raise KAITError(f"Failed to update {entity_type} category: {str(exc)}") from exc

    # ==================== ProcessorUnit Category Operations ====================

    async def get_processor_categories(self, user_id: UUID) -> dict[str, Any]:
        return await self._get_categories(user_id=user_id, entity_type="processor")

    async def update_processor_category(self, processor_id: UUID, new_category: str, user_id: UUID) -> bool:
        return await self._update_entity_category(
            entity_type="processor",
            entity_id=processor_id,
            new_category=new_category,
            user_id=user_id,
        )

    async def bulk_update_processor_categories(self, updates: list[tuple[UUID, str]], user_id: UUID) -> int:
        """Bulk update categories for multiple processor units."""
        try:
            updated_count = 0
            for processor_id, new_category in updates:
                normalized = self._normalize_or_raise(new_category, field_name="new_category")
                result = await self.db.execute(
                    update(ProcessorUnit)
                    .where(
                        ProcessorUnit.processor_id == processor_id,
                        ProcessorUnit.user_id == user_id,
                    )
                    .values(category=normalized)
                )
                updated_count += int(result.rowcount or 0)

            await self.db.commit()
            logger.info("Bulk updated %s processor categories", updated_count)
            return updated_count

        except Exception as exc:
            await self.db.rollback()
            logger.error("Error in bulk processor category update: %s", exc)
            raise KAITError(f"Failed to bulk update categories: {str(exc)}") from exc

    # ==================== AIInstance Category Operations ====================

    async def get_instance_categories(self, user_id: UUID) -> dict[str, Any]:
        return await self._get_categories(user_id=user_id, entity_type="instance")

    async def update_instance_category(self, ai_instance_id: UUID, new_category: str, user_id: UUID) -> bool:
        return await self._update_entity_category(
            entity_type="instance",
            entity_id=ai_instance_id,
            new_category=new_category,
            user_id=user_id,
        )

    # ==================== Category Management ====================

    async def rename_category(self, old_category: str, new_category: str, entity_type: str, user_id: UUID) -> int:
        """Rename a category for all matching entities."""
        model_cls, _ = self._resolve_entity(entity_type)
        normalized_old = self._normalize_or_raise(old_category, field_name="old_category")
        normalized_new = self._normalize_or_raise(new_category, field_name="new_category")

        if normalized_old == normalized_new:
            return 0

        if entity_type == "instance":
            from kait_os_main.services.system.category_filesystem_scope import move_category_subtree
            return await move_category_subtree(self.db, user_id, normalized_old, normalized_new)

        try:
            result = await self.db.execute(
                update(model_cls)
                .where(
                    model_cls.category == normalized_old,
                    model_cls.user_id == user_id,
                )
                .values(category=normalized_new)
            )

            await self.db.commit()

            count = int(result.rowcount or 0)
            logger.info(
                "Renamed category %s to %s for %s %s(s)",
                normalized_old,
                normalized_new,
                count,
                entity_type,
            )
            return count

        except Exception as exc:
            await self.db.rollback()
            logger.error("Error renaming category: %s", exc)
            raise KAITError(f"Failed to rename category: {str(exc)}") from exc

    async def delete_category(
        self,
        category: str,
        entity_type: str,
        user_id: UUID,
        move_to_uncategorized: bool = True,
    ) -> int:
        """Delete a category and optionally move entities to uncategorized."""
        model_cls, _ = self._resolve_entity(entity_type)
        normalized_category = self._normalize_or_raise(category)
        category_clause = self._category_scope_clause(model_cls, normalized_category)

        try:
            if move_to_uncategorized:
                result = await self.db.execute(
                    update(model_cls)
                    .where(category_clause, model_cls.user_id == user_id)
                    .values(category=UNCATEGORIZED_CATEGORY)
                )
                count = int(result.rowcount or 0)
            else:
                result = await self.db.execute(
                    select(model_cls).where(category_clause, model_cls.user_id == user_id)
                )
                entities = result.scalars().all()
                count = len(entities)
                for entity in entities:
                    await self.db.delete(entity)

            await self.db.commit()

            logger.info("Deleted category %s, affected %s %s(s)", normalized_category, count, entity_type)
            return count

        except Exception as exc:
            await self.db.rollback()
            logger.error("Error deleting category: %s", exc)
            raise KAITError(f"Failed to delete category: {str(exc)}") from exc

    # ==================== Search and Filter ====================

    async def list_entities_in_category(self, category: str, entity_type: str, user_id: UUID) -> list[dict[str, Any]]:
        """List entities in an exact category (no descendants)."""
        model_cls, id_field = self._resolve_entity(entity_type)
        normalized_category = self._normalize_or_raise(category)

        try:
            result = await self.db.execute(
                select(model_cls).where(
                    model_cls.category == normalized_category,
                    model_cls.user_id == user_id,
                )
            )
            entities = result.scalars().all()

            return [
                {
                    "id": str(getattr(entity, id_field)),
                    "name": entity.name,
                    "description": entity.description,
                    "category": entity.category,
                    "type": entity_type,
                }
                for entity in entities
            ]

        except Exception as exc:
            logger.error("Error listing entities in category: %s", exc)
            raise KAITError(f"Failed to list entities in category: {str(exc)}") from exc

    async def search_by_category(
        self,
        category_prefix: str,
        entity_type: str,
        user_id: UUID,
        include_subcategories: bool = True,
    ) -> list[dict[str, Any]]:
        """Search entities by category path (exact or exact+descendants)."""
        model_cls, id_field = self._resolve_entity(entity_type)
        normalized_prefix = self._normalize_or_raise(category_prefix, field_name="category_prefix")

        try:
            query = select(model_cls).where(model_cls.user_id == user_id)
            if include_subcategories:
                query = query.where(self._category_scope_clause(model_cls, normalized_prefix))
            else:
                query = query.where(model_cls.category == normalized_prefix)

            result = await self.db.execute(query)
            entities = result.scalars().all()

            return [
                {
                    "id": str(getattr(entity, id_field)),
                    "name": entity.name,
                    "description": entity.description,
                    "category": entity.category,
                    "type": entity_type,
                }
                for entity in entities
            ]

        except Exception as exc:
            logger.error("Error searching by category: %s", exc)
            raise KAITError(f"Failed to search by category: {str(exc)}") from exc
