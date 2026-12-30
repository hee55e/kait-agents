"""Pydantic schemas for Intelligence Taxonomy system"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)


class ProcessorUnitCategoryUpdate(BaseModel):
    """Schema for ProcessorUnit with category information"""

    processor_id: UUID
    name: str
    description: str | None = None
    processor_type: str
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Category path (e.g., 'analysis.strategy')")

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class AIInstanceCategoryUpdate(BaseModel):
    """Schema for AIInstance with category information"""

    ai_instance_id: UUID
    name: str
    description: str | None = None
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Category path (e.g., 'business.analysis')")

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class CategoryNode(BaseModel):
    """Schema for a node in the category tree"""

    path: str = Field(..., description="Full category path")
    name: str = Field(..., description="Node name")
    children: dict[str, Any] = Field(default_factory=dict, description="Child nodes")
    count: int = Field(default=0, description="Number of entities in this category")
    icon: str | None = Field(None, description="Category icon")
    color: str | None = Field(None, description="Category color (hex)")
    description: str | None = Field(None, description="Category description")


class CategoryTreeResponse(BaseModel):
    """Response schema for category tree structure"""

    tree: dict[str, Any] = Field(..., description="Hierarchical category tree")
    categories: list[str] = Field(..., description="Flat list of all categories")
    uncategorized_count: int = Field(..., description="Count of uncategorized entities")
    total_count: int = Field(..., description="Total entity count")


class EntitySearchResult(BaseModel):
    """Schema for entity search results"""

    id: UUID = Field(..., description="Entity ID")
    name: str = Field(..., description="Entity name")
    description: str | None = Field(None, description="Entity description")
    category: str = Field(..., description="Category path")
    type: str = Field(..., description="Entity type (processor/instance)")

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class CategoryMetadata(BaseModel):
    """Schema for category metadata"""

    name: str = Field(..., description="Display name")
    description: str = Field(..., description="Category description")
    icon: str = Field(..., description="Category icon")
    color: str = Field(..., description="Category color (hex)")


class BulkCategoryUpdate(BaseModel):
    """Schema for bulk category updates"""

    updates: list[tuple[UUID, str]] = Field(..., description="List of (entity_id, new_category) tuples")
