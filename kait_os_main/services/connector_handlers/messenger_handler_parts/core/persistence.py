"""SQLAlchemy JSON mutation helpers for Messenger handler parts."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm.attributes import flag_modified


def mark_json_modified_if_mapped(instance: Any, attribute: str) -> None:
    """Mark a JSON attribute dirty only for a mapped SQLAlchemy instance."""
    if getattr(instance, "_sa_instance_state", None) is None:
        return
    flag_modified(instance, attribute)
