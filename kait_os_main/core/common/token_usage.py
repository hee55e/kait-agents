"""Token usage public facade.

구현은 token_usage_parts 도메인 패키지로 위임하고,
외부 import 경로는 본 모듈 하나로 고정한다.
"""

from __future__ import annotations

from kait_os_main.core.common.token_usage_parts.core.media_parts import guess_file_mime_type
from kait_os_main.core.common.token_usage_parts.core.normalization import (
    extract_observed_usage_from_metadata,
    extract_usage_from_metadata,
    merge_usage_snapshots,
    merge_usage_totals,
    metadata_has_total_only_usage,
    normalize_observed_usage_payload,
    normalize_usage_payload,
    usage_has_observed_io,
    usage_is_total_only,
)
from kait_os_main.core.common.token_usage_parts.execution.estimation import (
    estimate_content_tokens,
    estimate_tool_definition_tokens,
)
from kait_os_main.core.common.token_usage_parts.execution.tool_footprint import (
    build_provider_tool_context_trace,
    build_provider_tool_context_trace_from_request,
    build_request_token_footprint,
    find_first_request_tools_payload,
    stable_provider_json,
)
from kait_os_main.core.common.token_usage_parts.flows.payloads import (
    USAGE_REPORTING_KEY,
    build_token_grid_payload,
    build_token_usage_payload,
    build_usage_reporting_payload,
    merge_token_usage_payload,
    reported_token_count,
)
from kait_os_main.core.common.token_usage_parts.flows.prompt_snapshot import build_prompt_snapshot

__all__ = [
    "USAGE_REPORTING_KEY",
    "normalize_usage_payload",
    "normalize_observed_usage_payload",
    "usage_has_observed_io",
    "metadata_has_total_only_usage",
    "usage_is_total_only",
    "merge_usage_totals",
    "merge_usage_snapshots",
    "extract_usage_from_metadata",
    "extract_observed_usage_from_metadata",
    "estimate_content_tokens",
    "estimate_tool_definition_tokens",
    "build_provider_tool_context_trace",
    "build_request_token_footprint",
    "build_provider_tool_context_trace_from_request",
    "find_first_request_tools_payload",
    "stable_provider_json",
    "guess_file_mime_type",
    "build_prompt_snapshot",
    "build_token_usage_payload",
    "build_token_grid_payload",
    "build_usage_reporting_payload",
    "merge_token_usage_payload",
    "reported_token_count",
]
