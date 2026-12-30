from __future__ import annotations

from .contracts import VIDEO_EDIT_ACTIONS, VIDEO_EXTENSIONS, VideoEditingError
from .edl_ops import EdlOperationsMixin
from .eval_ops import EvalOperationsMixin
from .overlay_ops import OverlayOperationsMixin
from .pipeline_ops import PipelineOperationsMixin
from .project_ops import ProjectOperationsMixin
from .render_ops import RenderOperationsMixin
from .subtitle_ops import SubtitleOperationsMixin
from .timeline_ops import TimelineOperationsMixin
from .transcript_ops import TranscriptOperationsMixin


class VideoEditingOperations(
    PipelineOperationsMixin,
    EvalOperationsMixin,
    RenderOperationsMixin,
    OverlayOperationsMixin,
    SubtitleOperationsMixin,
    EdlOperationsMixin,
    TimelineOperationsMixin,
    TranscriptOperationsMixin,
    ProjectOperationsMixin,
):
    """Composed core operation owner; implementation lives in focused mixins."""


__all__ = ["VIDEO_EDIT_ACTIONS", "VIDEO_EXTENSIONS", "VideoEditingError", "VideoEditingOperations"]
