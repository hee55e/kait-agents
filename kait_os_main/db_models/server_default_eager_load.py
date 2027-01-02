"""Fetch server-generated column values eagerly so a flush never expires them.

A column declared with ``server_default`` or a SQL-expression ``onupdate``
(``func.now()``) is computed by the database. SQLAlchemy therefore has to expire
that attribute after flush, and the next synchronous read of it on an async
session raises ``MissingGreenlet``. ``expire_on_commit=False`` does not prevent
this: the expiry happens at flush time, not at commit time.

``eager_defaults`` makes the flush fetch the generated value (RETURNING where the
dialect supports it) instead of expiring it, so a tool handler that commits the
shared session no longer destroys ORM state the caller already holds.
"""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Mapper
from sqlalchemy.sql.elements import ClauseElement

_INSTALLED_FOR: set[int] = set()


def _is_sql_expression(value: object) -> bool:
    """True when ``value`` is a SQL expression the database evaluates.

    SQLAlchemy wraps a column default in a ``ColumnDefault`` whose ``arg`` holds
    the payload, so the wrapper must be unwrapped before the type test. Measured
    on SQLAlchemy 2.0.52: ``Column.onupdate`` for ``onupdate=func.now()`` is a
    ``ColumnElementColumnDefault``, not a bare ``ClauseElement``.
    """
    if value is None:
        return False
    if isinstance(value, ClauseElement):
        return True
    return isinstance(getattr(value, "arg", None), ClauseElement)


def _column_is_server_generated(column: object) -> bool:
    """True when the database, not Python, produces this column's value."""
    if getattr(column, "server_default", None) is not None:
        return True
    if getattr(column, "server_onupdate", None) is not None:
        return True
    return _is_sql_expression(getattr(column, "onupdate", None))


def _column_expires_on_update(column: object) -> bool:
    """True when the database recomputes this column on UPDATE.

    Measured: an INSERT flush already fetches server defaults (RETURNING), so the
    attribute is not expired afterwards. An UPDATE value produced by the
    database is not fetched unless ``eager_defaults`` is on, and SQLAlchemy
    expires that attribute — the next synchronous read on an async session then
    raises ``MissingGreenlet``. That is the hazard this policy closes, so only
    mappers owning such a column are changed.
    """
    if getattr(column, "server_onupdate", None) is not None:
        return True
    return _is_sql_expression(getattr(column, "onupdate", None))


def mapper_needs_eager_defaults(mapper: object) -> bool:
    return any(_column_expires_on_update(c) for c in getattr(mapper, "columns", ()))


def install_eager_server_defaults(base: object) -> None:
    """Enable ``eager_defaults`` for mappers whose columns the database computes.

    Idempotent per declarative base. Only mappers that actually own a
    server-generated column are changed, so the emitted SQL of every other
    mapper stays exactly as it was.

    The listener must be attached to the global ``Mapper`` class, not to the
    declarative base: SQLAlchemy does not propagate a ``mapper_configured``
    listener registered on a declarative base to its subclasses' mappers (probe
    measured: zero events fired for subclasses). Each event is then filtered by
    ``mapper.registry is base.registry`` so other bases are untouched.
    """
    key = id(base)
    if key in _INSTALLED_FOR:
        return
    # The registry object outlives a module reload, so this marker also stops a
    # hot-reloaded copy of this module from adding a second listener.
    if getattr(base.registry, "_kait_eager_defaults_installed", False):
        return

    target_registry = base.registry

    def _apply(mapper) -> None:  # noqa: ANN001 - SQLAlchemy Mapper
        # SQLAlchemy 2.0 defaults this to the string "auto", which does not
        # fetch server-generated values on every dialect. Only an explicit True
        # is already in force.
        if getattr(mapper, "eager_defaults", None) is True:
            return
        if mapper_needs_eager_defaults(mapper):
            mapper.eager_defaults = True

    @event.listens_for(Mapper, "before_mapper_configured")
    def _apply_eager_defaults(mapper, class_):  # noqa: ANN001 - SQLAlchemy hook signature
        if mapper.registry is not target_registry:
            return
        _apply(mapper)

    # Mappers that were already configured before this call would never see the
    # event again, so patch them now.
    for existing in list(target_registry.mappers):
        if getattr(existing, "configured", False):
            _apply(existing)

    _INSTALLED_FOR.add(key)
    try:
        target_registry._kait_eager_defaults_installed = True
    except AttributeError:  # pragma: no cover - defensive for exotic registries
        pass


__all__ = [
    "install_eager_server_defaults",
    "mapper_needs_eager_defaults",
]
