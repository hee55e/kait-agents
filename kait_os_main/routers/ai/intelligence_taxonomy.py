"""Intelligence Taxonomy API Routes

This router provides endpoints for managing the categorization system
for ProcessorUnits and AIInstances, enabling hierarchical organization
of the AI component library.
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.intelligence_taxonomy import normalize_category_path
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.intelligence_taxonomy import CategoryTreeResponse
from kait_os_main.services.processors.intelligence_taxonomy_service import IntelligenceTaxonomyService
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/intelligence-taxonomy")


def _normalize_query_category_or_400(value: str, *, field_name: str = "category") -> str:
    try:
        return normalize_category_path(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}: {value}") from exc


# ==================== Request Models ====================


class CategoryUpdateRequest(BaseModel):
    """Request model for updating a single entity's category"""

    entity_id: UUID = Field(..., description="ID of the processor or instance")
    new_category: str = Field(..., description="New category path (e.g., 'analysis.strategy')")

    @field_validator("new_category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class BulkCategoryUpdateRequest(BaseModel):
    """Request model for bulk category updates"""

    updates: list[CategoryUpdateRequest] = Field(
        ...,
        description="List of {entity_id: UUID, new_category: str} objects",
    )


class CategoryRenameRequest(BaseModel):
    """Request model for renaming a category"""

    old_category: str = Field(..., description="Current category path")
    new_category: str = Field(..., description="New category path")

    @field_validator("old_category", "new_category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class CategoryDeleteRequest(BaseModel):
    """Request model for deleting a category"""

    category: str = Field(..., description="Category path to delete")
    move_to_uncategorized: bool = Field(
        True, description="If True, move entities to uncategorized; if False, delete entities"
    )

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class EntitySearchResponse(BaseModel):
    """Response model for entity search results"""

    results: list[dict[str, Any]] = Field(..., description="List of matching entities")
    count: int = Field(..., description="Number of results")


# ==================== ProcessorUnit Endpoints ====================


@router.get("/processors/categories", response_model=CategoryTreeResponse)
async def get_processor_categories(user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)):
    """Get all processor categories with tree structure and counts"""
    try:
        service = IntelligenceTaxonomyService(db)
        result = await service.get_processor_categories(user.user_id)
        return CategoryTreeResponse(**result)
    except Exception as e:
        logger.error(f"Error getting processor categories: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/processors/category")
async def update_processor_category(
    request: CategoryUpdateRequest, user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """Update the category of a single processor unit"""
    try:
        service = IntelligenceTaxonomyService(db)
        success = await service.update_processor_category(
            processor_id=request.entity_id, new_category=request.new_category, user_id=user.user_id
        )
        return {"success": success, "message": "Category updated successfully"}
    except Exception as e:
        logger.error(f"Error updating processor category: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/processors/categories/bulk")
async def bulk_update_processor_categories(
    request: BulkCategoryUpdateRequest,
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Bulk update categories for multiple processor units"""
    try:
        service = IntelligenceTaxonomyService(db)

        updates = [(update.entity_id, update.new_category) for update in request.updates]

        count = await service.bulk_update_processor_categories(updates=updates, user_id=user.user_id)

        return {"success": True, "updated_count": count, "message": f"Updated {count} processor categories"}
    except Exception as e:
        logger.error(f"Error in bulk processor category update: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/processors/list", response_model=EntitySearchResponse)
async def list_processors_in_category(
    category: str = Query(..., description="Category path"),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """List processors in a specific category (exact match)"""
    try:
        service = IntelligenceTaxonomyService(db)
        normalized_category = _normalize_query_category_or_400(category)
        results = await service.list_entities_in_category(
            category=normalized_category, entity_type="processor", user_id=user.user_id
        )
        return EntitySearchResponse(results=results, count=len(results))
    except Exception as e:
        logger.error(f"Error listing processors: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/processors/search", response_model=EntitySearchResponse)
async def search_processors_by_category(
    category: str = Query(..., description="Category prefix to search"),
    include_subcategories: bool = Query(True, description="Include subcategories"),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Search processors by category (supports prefix matching)"""
    try:
        service = IntelligenceTaxonomyService(db)
        normalized_category = _normalize_query_category_or_400(category)
        results = await service.search_by_category(
            category_prefix=normalized_category,
            entity_type="processor",
            user_id=user.user_id,
            include_subcategories=include_subcategories,
        )
        return EntitySearchResponse(results=results, count=len(results))
    except Exception as e:
        logger.error(f"Error searching processors: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==================== AIInstance Endpoints ====================


@router.get("/instances/categories", response_model=CategoryTreeResponse)
async def get_instance_categories(user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)):
    """Get all AI instance categories with tree structure and counts"""
    try:
        service = IntelligenceTaxonomyService(db)
        result = await service.get_instance_categories(user.user_id)
        return CategoryTreeResponse(**result)
    except Exception as e:
        logger.error(f"Error getting instance categories: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/instances/category")
async def update_instance_category(
    request: CategoryUpdateRequest, user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """Update the category of a single AI instance"""
    try:
        service = IntelligenceTaxonomyService(db)
        success = await service.update_instance_category(
            ai_instance_id=request.entity_id, new_category=request.new_category, user_id=user.user_id
        )
        return {"success": success, "message": "Category updated successfully"}
    except Exception as e:
        logger.error(f"Error updating instance category: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/instances/list", response_model=EntitySearchResponse)
async def list_instances_in_category(
    category: str = Query(..., description="Category path"),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """List AI instances in a specific category (exact match)"""
    try:
        service = IntelligenceTaxonomyService(db)
        normalized_category = _normalize_query_category_or_400(category)
        results = await service.list_entities_in_category(
            category=normalized_category, entity_type="instance", user_id=user.user_id
        )
        return EntitySearchResponse(results=results, count=len(results))
    except Exception as e:
        logger.error(f"Error listing instances: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/instances/search", response_model=EntitySearchResponse)
async def search_instances_by_category(
    category: str = Query(..., description="Category prefix to search"),
    include_subcategories: bool = Query(True, description="Include subcategories"),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Search AI instances by category (supports prefix matching)"""
    try:
        service = IntelligenceTaxonomyService(db)
        normalized_category = _normalize_query_category_or_400(category)
        results = await service.search_by_category(
            category_prefix=normalized_category,
            entity_type="instance",
            user_id=user.user_id,
            include_subcategories=include_subcategories,
        )
        return EntitySearchResponse(results=results, count=len(results))
    except Exception as e:
        logger.error(f"Error searching instances: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==================== Category Management Endpoints ====================


@router.post("/categories/rename")
async def rename_category(
    entity_type: str = Query(..., description="'processor' or 'instance'"),
    request: CategoryRenameRequest = Body(...),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Rename a category for all matching entities"""
    try:
        if entity_type not in ["processor", "instance"]:
            raise HTTPException(status_code=400, detail="entity_type must be 'processor' or 'instance'")

        service = IntelligenceTaxonomyService(db)
        count = await service.rename_category(
            old_category=request.old_category,
            new_category=request.new_category,
            entity_type=entity_type,
            user_id=user.user_id,
        )

        return {"success": True, "affected_count": count, "message": f"Renamed category for {count} {entity_type}s"}
    except Exception as e:
        logger.error(f"Error renaming category: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/categories")
async def delete_category(
    entity_type: str = Query(..., description="'processor' or 'instance'"),
    request: CategoryDeleteRequest = Body(...),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a category and handle its entities"""
    try:
        if entity_type not in ["processor", "instance"]:
            raise HTTPException(status_code=400, detail="entity_type must be 'processor' or 'instance'")

        service = IntelligenceTaxonomyService(db)
        count = await service.delete_category(
            category=request.category,
            entity_type=entity_type,
            user_id=user.user_id,
            move_to_uncategorized=request.move_to_uncategorized,
        )

        action = "moved to uncategorized" if request.move_to_uncategorized else "deleted"
        return {
            "success": True,
            "affected_count": count,
            "message": f"Category deleted, {count} {entity_type}s {action}",
        }
    except Exception as e:
        logger.error(f"Error deleting category: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==================== Utility Endpoints ====================


@router.get("/categories/metadata")
async def get_category_metadata(
    category: str = Query(..., description="Category path"),
    entity_type: str = Query("processor", description="'processor' or 'instance'"),
    db: AsyncSession = Depends(get_db),
):
    """Get metadata for a specific category (icon, color, description)"""
    try:
        service = IntelligenceTaxonomyService(db)
        normalized_category = _normalize_query_category_or_400(category)
        metadata = service.get_category_metadata(normalized_category, entity_type)
        return metadata
    except Exception as e:
        logger.error(f"Error getting category metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/categories/defaults")
async def get_default_categories():
    """Get the default category definitions"""
    return {
        "processor_categories": IntelligenceTaxonomyService.DEFAULT_PROCESSOR_CATEGORIES,
        "instance_categories": IntelligenceTaxonomyService.DEFAULT_INSTANCE_CATEGORIES,
    }


class CategoryFilesystemScopeUpdate(BaseModel):
    """Full independent snapshot; false deletes the override."""

    model_config = {"extra": "forbid"}
    independent: bool
    config: dict[str, Any] | None = None


@router.get("/categories/filesystem-scope")
async def get_category_filesystem_scope(
    category: str = Query(...),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    from kait_os_main.services.system.category_filesystem_scope import get_category_scope
    try:
        return await get_category_scope(db, user.user_id, category)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/categories/filesystem-scope")
async def update_category_filesystem_scope(
    request: CategoryFilesystemScopeUpdate,
    category: str = Query(...),
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    from kait_os_main.services.system.category_filesystem_scope import set_category_scope
    try:
        return await set_category_scope(db, user.user_id, category, independent=request.independent, config=request.config)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/categories/move")
async def move_category_with_scope(
    request: CategoryRenameRequest,
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    from kait_os_main.services.system.category_filesystem_scope import move_category_subtree
    try:
        count = await move_category_subtree(db, user.user_id, request.old_category, request.new_category)
        return {"success": True, "affected_count": count}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
