"""Request preflight helpers for conversation orchestration."""

from .attachments import (
    extract_images_from_ucf,
    merge_inline_images_into_request_attachments,
    persist_images_with_urls,
    persist_request_attachments_with_urls,
    promote_temporary_runtime_image_refs,
)
from .injected_attachments import convert_injected_attachments
from .input_injection import resolve_non_terminal_route
from .request_tracking import (
    build_request_message_preview,
    complete_request_tracking,
    register_request_tracking,
    should_skip_request_tracking,
    terminate_request_tracking,
)
from .tool_loading import (
    capture_request_skill_filter_params,
    capture_request_utcp_manual_filter_params,
    clear_request_manuals_snapshot,
    inject_custom_tools_or_raise,
    merge_user_skills_or_raise,
    merge_user_tools_or_raise,
    set_client_secrets_or_raise,
)

__all__ = [
    "extract_images_from_ucf",
    "persist_images_with_urls",
    "persist_request_attachments_with_urls",
    "promote_temporary_runtime_image_refs",
    "merge_inline_images_into_request_attachments",
    "convert_injected_attachments",
    "resolve_non_terminal_route",
    "should_skip_request_tracking",
    "build_request_message_preview",
    "register_request_tracking",
    "complete_request_tracking",
    "terminate_request_tracking",
    "set_client_secrets_or_raise",
    "capture_request_skill_filter_params",
    "capture_request_utcp_manual_filter_params",
    "clear_request_manuals_snapshot",
    "merge_user_skills_or_raise",
    "merge_user_tools_or_raise",
    "inject_custom_tools_or_raise",
]
