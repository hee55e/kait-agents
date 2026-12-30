"""Flow orchestration entry points for multimodal processing."""

from .processing import build_multimodal_content, process_attachments

__all__ = [
    "build_multimodal_content",
    "process_attachments",
]
