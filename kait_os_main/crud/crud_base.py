"""
Base CRUD operations with proper transaction management.

IMPORTANT PRINCIPLES:
====================
1. CRUD functions should NOT commit/rollback directly
2. Use flush() to persist changes without committing
3. Transaction management is the responsibility of the caller (router/service)
4. Let exceptions propagate - don't catch and suppress them
5. Only catch specific exceptions that can be handled meaningfully

TRANSACTION MANAGEMENT GUIDELINES:
=================================
- CRUD Layer: Use flush() only, let exceptions propagate
- Service Layer: Handle business logic, wrap exceptions if needed
- Router Layer: Manage transactions with commit/rollback, handle HTTPExceptions

ERROR HANDLING PATTERNS:
=======================
✅ GOOD (CRUD):
    async def create_item(db, data):
        item = Model(**data)
        db.add(item)
        await db.flush()  # Not commit!
        return item

✅ GOOD (Service):
    async def create_item_service(db, data):
        try:
            return await crud.create_item(db, data)
        except ValueError as e:
            raise BusinessLogicError(str(e))

✅ GOOD (Router):
    async def create_item_endpoint(data, db):
        try:
            item = await service.create_item(db, data)
            await db.commit()
            return item
        except BusinessLogicError as e:
            await db.rollback()
            raise HTTPException(400, str(e))
        except Exception as e:
            await db.rollback()
            raise HTTPException(500, "Internal error")

❌ BAD (CRUD with commit):
    async def create_item(db, data):
        item = Model(**data)
        db.add(item)
        await db.commit()  # ❌ NO!
        return item

❌ BAD (CRUD with rollback):
    async def create_item(db, data):
        try:
            item = Model(**data)
            db.add(item)
            await db.flush()
            return item
        except Exception:
            await db.rollback()  # ❌ NO!
            raise
"""

from typing import Any, Generic, TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

ModelType = TypeVar("ModelType")
CreateSchemaType = TypeVar("CreateSchemaType", bound=BaseModel)
UpdateSchemaType = TypeVar("UpdateSchemaType", bound=BaseModel)


class CRUDBase(Generic[ModelType, CreateSchemaType, UpdateSchemaType]):
    """
    Base CRUD operations class.

    Important: CRUD methods do NOT commit transactions.
    Commit/rollback should be handled by the caller.
    """

    def __init__(self, model: type[ModelType]):
        """
        CRUD object with default methods to Create, Read, Update, Delete (CRUD).

        Args:
            model: A SQLAlchemy model class
        """
        self.model = model

    async def get(self, db: AsyncSession, id: Any, load_relationships: list[str] | None = None) -> ModelType | None:
        """
        Get a single record by ID.

        Args:
            db: Database session
            id: Record ID
            load_relationships: List of relationship names to eager load

        Returns:
            Model instance or None
        """
        query = select(self.model).where(self.model.id == id)

        if load_relationships:
            for rel in load_relationships:
                query = query.options(selectinload(getattr(self.model, rel)))

        result = await db.execute(query)
        return result.scalar_one_or_none()

    async def get_multi(
        self, db: AsyncSession, *, skip: int = 0, limit: int = 100, filters: dict[str, Any] | None = None
    ) -> list[ModelType]:
        """
        Get multiple records with optional filtering.

        Args:
            db: Database session
            skip: Number of records to skip
            limit: Maximum number of records to return
            filters: Dictionary of field:value filters

        Returns:
            List of model instances
        """
        query = select(self.model)

        if filters:
            for field, value in filters.items():
                if hasattr(self.model, field):
                    query = query.where(getattr(self.model, field) == value)

        query = query.offset(skip).limit(limit)
        result = await db.execute(query)
        return result.scalars().all()

    async def create(self, db: AsyncSession, *, obj_in: CreateSchemaType, **extra_fields) -> ModelType:
        """
        Create a new record.

        Note: Does NOT commit the transaction.
        Call db.commit() in the router/service layer.

        Args:
            db: Database session
            obj_in: Pydantic schema with creation data
            extra_fields: Additional fields not in the schema

        Returns:
            Created model instance
        """
        obj_in_data = obj_in.model_dump() if hasattr(obj_in, "model_dump") else dict(obj_in)
        db_obj = self.model(**obj_in_data, **extra_fields)
        db.add(db_obj)
        await db.flush()  # Flush to get ID without committing
        return db_obj

    async def update(self, db: AsyncSession, *, db_obj: ModelType, obj_in: UpdateSchemaType) -> ModelType:
        """
        Update an existing record.

        Note: Does NOT commit the transaction.

        Args:
            db: Database session
            db_obj: Existing database object
            obj_in: Pydantic schema with update data

        Returns:
            Updated model instance
        """
        obj_data = obj_in.model_dump(exclude_unset=True) if hasattr(obj_in, "model_dump") else dict(obj_in)

        for field in obj_data:
            if hasattr(db_obj, field):
                setattr(db_obj, field, obj_data[field])

        db.add(db_obj)
        await db.flush()
        return db_obj

    async def remove(self, db: AsyncSession, *, id: Any) -> ModelType | None:
        """
        Delete a record by ID.

        Note: Does NOT commit the transaction.

        Args:
            db: Database session
            id: Record ID to delete

        Returns:
            Deleted model instance or None
        """
        obj = await self.get(db, id)
        if obj:
            await db.delete(obj)
            await db.flush()
        return obj

    async def count(self, db: AsyncSession, filters: dict[str, Any] | None = None) -> int:
        """
        Count records with optional filtering.

        Args:
            db: Database session
            filters: Dictionary of field:value filters

        Returns:
            Number of matching records
        """
        from sqlalchemy import func

        query = select(func.count()).select_from(self.model)

        if filters:
            for field, value in filters.items():
                if hasattr(self.model, field):
                    query = query.where(getattr(self.model, field) == value)

        result = await db.execute(query)
        return result.scalar()

    async def exists(self, db: AsyncSession, id: Any) -> bool:
        """
        Check if a record exists by ID.

        Args:
            db: Database session
            id: Record ID

        Returns:
            True if exists, False otherwise
        """
        query = select(self.model.id).where(self.model.id == id)
        result = await db.execute(query)
        return result.scalar() is not None
