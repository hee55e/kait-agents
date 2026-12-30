"""
Dialect-agnostic SQLAlchemy column types.

Client/local builds use SQLite, while cloud/server runs typically use PostgreSQL.
These TypeDecorator helpers keep the ORM model definitions portable across both.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy.dialects import postgresql
from sqlalchemy.types import CHAR, JSON, TypeDecorator


class UUIDType(TypeDecorator):
    """
    UUID stored as native UUID on PostgreSQL, and as CHAR(36) on other dialects (e.g. SQLite).

    Always returns `uuid.UUID` objects on read (best-effort).
    """

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value: Any, dialect) -> Any | None:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(uuid.UUID(str(value)))

    def process_result_value(self, value: Any, dialect) -> uuid.UUID | None:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        try:
            return uuid.UUID(str(value))
        except Exception:
            # Preserve the raw value if it cannot be parsed, to avoid masking data issues.
            return value


class JSONType(TypeDecorator):
    """
    JSONB on PostgreSQL, JSON on other dialects (e.g. SQLite).
    """

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB())
        return dialect.type_descriptor(JSON())


class StringArrayType(TypeDecorator):
    """
    ARRAY(TEXT) on PostgreSQL, JSON list on other dialects.
    """

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.ARRAY(postgresql.TEXT()))
        return dialect.type_descriptor(JSON())


class UUIDArrayType(TypeDecorator):
    """
    ARRAY(UUID) on PostgreSQL, JSON list of UUID strings on other dialects.
    """

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.ARRAY(postgresql.UUID(as_uuid=True)))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect) -> Any | None:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value
        if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
            raise TypeError("UUIDArrayType expects an iterable of UUID-like values")
        return [str(v) if isinstance(v, uuid.UUID) else str(uuid.UUID(str(v))) for v in value]

    def process_result_value(self, value: Any, dialect) -> Any | None:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value
        if not isinstance(value, list):
            return value
        out: list[Any] = []
        for item in value:
            try:
                out.append(uuid.UUID(str(item)))
            except Exception:
                out.append(item)
        return out
