"""
UCF content part enums.
"""

from __future__ import annotations

from enum import Enum


class ContentPartType(str, Enum):
    """
    Universal Content Format (UCF) 콘텐츠 파트 타입.
    """

    # Text
    TEXT = "text"

    # Images
    IMAGE_URL = "image_url"
    IMAGE = "image"

    # Media
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"

    # Tool-related
    TOOL_USE = "tool_use"
    TOOL_RESULT = "tool_result"


_CONTENT_PART_TYPE_TEXT = ContentPartType.TEXT.value
