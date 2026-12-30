"""Public facade for segment contracts, runtime helpers, and factories."""

from __future__ import annotations

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_parts.contracts.types import OutputSegment, OutputSegmentStyle
from kait_os_main.core.common.segment_parts.flows.factory import (
    create_segment,
    from_cognitive_segment,
    model_to_segment,
    segment_to_model,
    to_cognitive_segments,
    validate_segment,
)
from kait_os_main.core.common.segment_parts.runtime.helpers import (
    get_segment_text,
    should_persist,
    should_stream,
)
from kait_os_main.core.common.segment_parts.validators.models import (
    OutputSegmentModel,
    OutputSegmentStyleModel,
)

__all__ = [
    "SegmentType",
    "OutputSegmentStyle",
    "OutputSegment",
    "OutputSegmentStyleModel",
    "OutputSegmentModel",
    "create_segment",
    "should_persist",
    "should_stream",
    "get_segment_text",
    "to_cognitive_segments",
    "from_cognitive_segment",
    "validate_segment",
    "segment_to_model",
    "model_to_segment",
]
