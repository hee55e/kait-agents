"""Filesystem handler response contract facade (SSOT envelope)."""

from __future__ import annotations

from .decorator import filesystem_public_handler
from .envelope import (
    FS_CONTRACT_META_KEY,
    attach_contract_meta,
    attach_contract_meta_with_guard,
    build_meta,
    error_envelope,
    start_timer,
    success_envelope,
)
from .file_diff import (
    FILE_DIFF_SCHEMA,
    FILE_DIFF_TYPE,
    attach_file_diff,
    build_file_diff,
    build_file_diff_file,
    collect_direct_file_diff_files,
    get_direct_file_diff,
    is_file_diff,
)
from .normalizer import ensure_filesystem_envelope
from .presentation import (
    compact_filesystem_result_for_display,
    project_filesystem_mutation_result_for_model,
    prune_filesystem_null_values,
)

__all__ = [
    "FILE_DIFF_SCHEMA",
    "FILE_DIFF_TYPE",
    "attach_file_diff",
    "build_file_diff",
    "build_file_diff_file",
    "collect_direct_file_diff_files",
    "get_direct_file_diff",
    "is_file_diff",
    "FS_CONTRACT_META_KEY",
    "start_timer",
    "build_meta",
    "success_envelope",
    "error_envelope",
    "attach_contract_meta",
    "attach_contract_meta_with_guard",
    "ensure_filesystem_envelope",
    "compact_filesystem_result_for_display",
    "project_filesystem_mutation_result_for_model",
    "prune_filesystem_null_values",
    "filesystem_public_handler",
]
