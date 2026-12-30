from __future__ import annotations

from typing import Any

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm"}
VIDEO_EDIT_ACTIONS = (
    "create_project", "inventory", "transcribe", "transcribe_batch", "pack",
    "timeline_view", "draft_edl", "plan_overlays", "generate_overlays", "execute_overlay_workers", "submit_overlay_workers", "overlay_worker_status", "render", "self_eval", "full_pipeline",
)
SCRIBE_URL = "https://api.elevenlabs.io/v1/speech-to-text"


class VideoEditingError(Exception):
    def __init__(self, message: str, *, error_code: str = "video_editing_error", detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.detail = dict(detail or {})
