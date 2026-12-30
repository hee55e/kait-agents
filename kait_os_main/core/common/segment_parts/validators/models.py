from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_parts.core.defaults import (
    canonicalize_segment_type_name,
    default_persist_for_type,
    default_stream_for_type,
)
from kait_os_main.core.common.timestamps import utc_now_iso


class OutputSegmentStyleModel(BaseModel):
    """Pydantic model for segment rendering hints."""

    collapsible: bool | None = None
    collapsed_by_default: bool | None = None
    syntax: str | None = None
    language: str | None = None
    icon: str | None = None
    color: str | None = None
    max_height: int | None = Field(default=None, ge=100, le=1000)
    scrollable: bool | None = None
    preset: str | None = None

    model_config = ConfigDict(extra="allow")


class OutputSegmentModel(BaseModel):
    """Validated segment payload model."""

    type: str
    content: Any = ""

    persist: bool = False
    stream: bool = True

    timestamp: str | None = None
    step: int | None = None
    node_id: str | None = None
    processor_name: str | None = None
    group_id: str | None = None

    tool_call_id: str | None = None
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    is_success: bool | None = None
    error: str | None = None

    style: OutputSegmentStyleModel | None = None

    model_config = ConfigDict(extra="allow", use_enum_values=True)

    @field_validator("type", mode="before")
    @classmethod
    def validate_segment_type(cls, value: Any) -> str:
        """Allow enum/alias and warn for unknown canonical segment types."""
        canonical = canonicalize_segment_type_name(value)
        if not canonical:
            return canonical
        try:
            SegmentType(canonical)
        except ValueError:
            logging.getLogger(__name__).warning(
                "Unknown segment type: %s. Valid types: %s",
                canonical,
                [segment_type.value for segment_type in SegmentType],
            )
        return canonical

    @model_validator(mode="after")
    def set_defaults(self) -> OutputSegmentModel:
        """Fill timestamp and default flags when omitted."""
        if self.timestamp is None:
            self.timestamp = utc_now_iso()
        if "persist" not in self.model_fields_set:
            self.persist = default_persist_for_type(self.type)
        if "stream" not in self.model_fields_set:
            self.stream = default_stream_for_type(self.type)
        return self

    def to_dict(self) -> dict[str, Any]:
        """Convert model to TypedDict-compatible payload."""
        return self.model_dump(exclude_none=True)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OutputSegmentModel:
        """Create validated model from a segment dictionary."""
        return cls(**data)
