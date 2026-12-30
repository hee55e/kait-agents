"""API contract for duplicating one owned Processor Unit into an independent copy."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class ProcessorUnitDuplicateRequest(BaseModel):
    """Optional overrides for the copy.

    An omitted ``name`` yields "<source name> (copy)". An omitted ``description``
    keeps the source description instead of clearing it, so a copy that only wants
    a new label does not silently lose its purpose text.
    """

    name: str | None = Field(default=None, max_length=255)
    description: str | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None
