"""Filesystem refactor tools (bulk_edit_files)."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService

from .contracts import attach_contract_meta, attach_file_diff, build_file_diff, build_file_diff_file, filesystem_public_handler
from .core.errors import FS_BINARY_DECODE_FAILED, FS_VALIDATION_FAILED
from .core.limits import build_limit_guard
from .core.params import coerce_bool, coerce_int, coerce_str_list
from .transactions.patch import patch_tx


def _is_excluded(path: Path, exclude_patterns: list[str]) -> bool:
    path_text = path.as_posix()
    for pattern in exclude_patterns:
        normalized = pattern.strip()
        if not normalized:
            continue
        if fnmatch.fnmatch(path.name, normalized) or fnmatch.fnmatch(path_text, normalized):
            return True
    return False


def _count_occurrences(content: str, pattern: str, case_sensitive: bool) -> int:
    if case_sensitive:
        return content.count(pattern)

    return len(re.findall(re.escape(pattern), content, flags=re.IGNORECASE))


def _replace_content(content: str, find_text: str, replace_text: str, case_sensitive: bool) -> tuple[str, int]:
    if case_sensitive:
        count = content.count(find_text)
        return content.replace(find_text, replace_text), count

    replaced, count = re.subn(re.escape(find_text), replace_text, content, flags=re.IGNORECASE)
    return replaced, count


def _validate_bulk_edit_inputs(find_text: str, allow_fuzzy_match: bool) -> dict[str, Any] | None:
    if not find_text:
        return {"error": "find is required", "error_code": FS_VALIDATION_FAILED}
    if allow_fuzzy_match:
        return {
            "error": "allow_fuzzy_match is not supported in bulk_edit_files (use patch_tx/edit_file)",
            "error_code": FS_VALIDATION_FAILED,
        }
    return None


def _build_bulk_guard(params: dict[str, Any], max_files: int):
    return build_limit_guard(
        params,
        tool_name="bulk_edit_files",
        defaults={
            "max_nodes": max_files,
            "max_total_bytes": 4 * 1024 * 1024,
            "time_budget_ms": 8000,
            "max_results": max_files,
        },
    )


async def _collect_target_files(
    *,
    file_service: FileService,
    root: Path,
    include_glob: str,
    exclude_patterns: list[str],
    max_files: int,
    guard,
    warnings: list[str],
) -> list[Path]:
    candidates = await file_service.glob(root, include_glob, recursive=True)
    target_files: list[Path] = []
    for candidate in sorted(candidates, key=lambda p: str(p)):
        if not await file_service.is_file(candidate):
            continue
        if _is_excluded(candidate, exclude_patterns):
            continue
        target_files.append(candidate)
        if len(target_files) >= max_files:
            warnings.append(f"max_files reached ({max_files}); remaining files were skipped.")
            guard.mark_truncated(f"max_files reached ({max_files})")
            break
    return target_files


async def _plan_bulk_operations(
    *,
    file_service: FileService,
    target_files: list[Path],
    find_text: str,
    replace_text: str,
    case_sensitive: bool,
    max_changes_per_file: int,
    dry_run: bool,
    guard,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int, int, int]:
    operations: list[dict[str, Any]] = []
    file_previews: list[dict[str, Any]] = []
    skipped_files: list[dict[str, Any]] = []
    matched_files = 0
    changed_files = 0
    total_replacements = 0

    for file_path in target_files:
        if not guard.can_continue():
            warnings.append("Stopped scanning due to time budget.")
            break
        if not guard.try_consume(add_nodes=1, add_results=1):
            warnings.append("Stopped scanning due to guard limits.")
            break

        try:
            original_bytes = await file_service.read_bytes(file_path)
        except Exception as read_error:
            skipped_files.append({"path": str(file_path), "reason": f"read_error: {read_error}"})
            continue

        try:
            original = original_bytes.decode("utf-8", errors="strict").replace("\r\n", "\n")
        except UnicodeDecodeError:
            skipped_files.append(
                {
                    "path": str(file_path),
                    "reason": "unsupported_encoding",
                    "error_code": FS_BINARY_DECODE_FAILED,
                    "error": {
                        "code": FS_BINARY_DECODE_FAILED,
                        "message": "bulk_edit_files supports strict UTF-8 text files only; the file was not modified.",
                    },
                }
            )
            continue

        occurrences = _count_occurrences(original, find_text, case_sensitive)
        if occurrences <= 0:
            continue
        matched_files += 1

        if occurrences > max_changes_per_file:
            skipped_files.append(
                {
                    "path": str(file_path),
                    "reason": f"changes_per_file_exceeded ({occurrences} > {max_changes_per_file})",
                }
            )
            continue

        replaced, replaced_count = _replace_content(original, find_text, replace_text, case_sensitive)
        if replaced_count <= 0:
            continue

        changed_files += 1
        total_replacements += replaced_count

        operations.append(
            {
                "op": "write_file",
                "path": str(file_path),
                # write_file owns serialization back to the existing newline
                # style. Passing pre-restored CRLF here would restore twice on
                # Windows and grow blank lines on every bulk edit.
                "content": replaced,
                "create_dirs": False,
                "show_preview": False,
                "skip_validation": True,
            }
        )
        file_previews.append(
            build_file_diff_file(
                path=file_path,
                before=original,
                after=replaced,
                replacements=replaced_count,
            )
        )

    return operations, file_previews, skipped_files, matched_files, changed_files, total_replacements


def _build_tx_params(operations: list[dict[str, Any]], dry_run: bool, max_files: int) -> dict[str, Any]:
    return {
        "operations": operations,
        "dry_run": dry_run,
        "rollback_on_error": True,
        "validate_after_apply": False,
        "skip_validation": False,
        "max_ops": max_files,
    }


def _summarize_patch_tx_data(payload: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in (
        "transaction_id",
        "dry_run",
        "rollback_on_error",
        "rolled_back",
        "operations_total",
        "operations_executed",
        "failed_operation_index",
        "truncated",
    ):
        if key in payload:
            summary[key] = payload.get(key)

    rollback_errors = payload.get("rollback_errors")
    if isinstance(rollback_errors, list) and rollback_errors:
        summary["rollback_errors"] = rollback_errors

    validation_results = payload.get("validation_results")
    if isinstance(validation_results, list):
        failed_validations = sum(1 for row in validation_results if isinstance(row, dict) and row.get("success") is False)
        summary["validation_summary"] = {
            "total": len(validation_results),
            "failed": failed_validations,
        }
    return summary


def _build_patch_tx_view(tx_result: dict[str, Any], *, include_patch_tx_details: bool) -> dict[str, Any]:
    if include_patch_tx_details:
        if tx_result.get("success"):
            payload = tx_result.get("data")
            return payload if isinstance(payload, dict) else {}
        return tx_result

    tx_data = tx_result.get("data")
    summarized = _summarize_patch_tx_data(tx_data) if isinstance(tx_data, dict) else {}
    if tx_result.get("success"):
        return summarized
    return {
        "success": False,
        "error_code": tx_result.get("error_code"),
        "error_message": tx_result.get("error_message"),
        **summarized,
    }


def _build_bulk_payload(
    *,
    root: Path,
    include_glob: str,
    exclude_patterns: list[str],
    find_text: str,
    replace_text: str,
    dry_run: bool,
    matched_files: int,
    changed_files: int,
    skipped_files: list[dict[str, Any]],
    total_replacements: int,
    operations: list[dict[str, Any]],
    file_previews: list[dict[str, Any]],
    tx_result: dict[str, Any],
    include_patch_tx_details: bool,
    guard,
) -> dict[str, Any]:
    summary = {
        "matched_files": matched_files,
        "changed_files": changed_files,
        "total_replacements": total_replacements,
        "operation_count": len(operations),
    }
    payload = {
        "path": str(root),
        "include_glob": include_glob,
        "exclude_patterns": exclude_patterns,
        "find": find_text,
        "replace": replace_text,
        "dry_run": dry_run,
        "summary": summary,
        "matched_files": matched_files,
        "changed_files": changed_files,
        "skipped_files": skipped_files,
        "total_replacements": total_replacements,
        "operation_count": len(operations),
        # Keep compact file previews even on apply mode so downstream consumers
        # can reopen/select changed files without requiring full patch_tx details.
        "file_previews": file_previews,
        "include_patch_tx_details": include_patch_tx_details,
        "patch_tx": _build_patch_tx_view(
            tx_result,
            include_patch_tx_details=include_patch_tx_details,
        ),
        "truncated": guard.truncated,
    }
    return attach_file_diff(
        payload,
        build_file_diff(
            operation="bulk_edit_files",
            dry_run=dry_run,
            files=file_previews,
        ),
    )


@filesystem_public_handler()
async def bulk_edit_files(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """Pattern-based bulk multi-file edit with patch_tx-backed apply mode."""
    root_path = params.get("path", ".")
    raw_include_glob = params.get("include_glob")
    include_glob = str(raw_include_glob).strip() if raw_include_glob is not None else ""
    exclude_patterns = coerce_str_list(params.get("exclude_patterns", []))
    find_text = str(params.get("find", ""))
    replace_text = str(params.get("replace", ""))
    case_sensitive = coerce_bool(params.get("case_sensitive", True), True)
    allow_fuzzy_match = coerce_bool(params.get("allow_fuzzy_match", False), False)
    max_files = coerce_int(params.get("max_files", 200), 200, minimum=1, maximum=5000)
    max_changes_per_file = coerce_int(params.get("max_changes_per_file", 20), 20, minimum=1, maximum=1000)
    dry_run = coerce_bool(params.get("dry_run", True), True)
    include_patch_tx_details = coerce_bool(params.get("include_patch_tx_details", False), False)

    validation_error = _validate_bulk_edit_inputs(find_text, allow_fuzzy_match)
    if validation_error:
        return validation_error

    guard = _build_bulk_guard(params, max_files)

    file_service = FileService.from_context(context)
    warnings: list[str] = []
    if not include_glob:
        include_glob = "**/*.py"
        warnings.append(
            "include_glob defaulted to '**/*.py'; specify include_glob explicitly for non-Python files."
        )

    root = await file_service.resolve_path(str(root_path))
    if not await file_service.exists(root):
        return {"error": f"Path does not exist: {root}", "error_code": "FS_NOT_FOUND"}

    target_files = await _collect_target_files(
        file_service=file_service,
        root=root,
        include_glob=include_glob,
        exclude_patterns=exclude_patterns,
        max_files=max_files,
        guard=guard,
        warnings=warnings,
    )

    operations, file_previews, skipped_files, matched_files, changed_files, total_replacements = await _plan_bulk_operations(
        file_service=file_service,
        target_files=target_files,
        find_text=find_text,
        replace_text=replace_text,
        case_sensitive=case_sensitive,
        max_changes_per_file=max_changes_per_file,
        dry_run=dry_run,
        guard=guard,
        warnings=warnings,
    )

    # Short-circuit: no operations means no matching files or no replacements.
    # Calling patch_tx with an empty operations list would trigger a validation
    # error ("operations is required and must be a non-empty list"), so we
    # return a clean zero-result payload instead.
    if not operations:
        payload = _build_bulk_payload(
            root=root,
            include_glob=include_glob,
            exclude_patterns=exclude_patterns,
            find_text=find_text,
            replace_text=replace_text,
            dry_run=dry_run,
            matched_files=matched_files,
            changed_files=0,
            skipped_files=skipped_files,
            total_replacements=0,
            operations=[],
            file_previews=[],
            tx_result={"success": True, "data": {"dry_run": dry_run, "operations_total": 0, "operations_executed": 0}},
            include_patch_tx_details=include_patch_tx_details,
            guard=guard,
        )
        return attach_contract_meta(
            payload,
            truncated=guard.truncated,
            limits=guard.limits_payload(),
            warnings=warnings + guard.warnings,
        )

    tx_params = _build_tx_params(operations, dry_run, max_files)

    tx_result = await patch_tx(tx_params, context)

    payload = _build_bulk_payload(
        root=root,
        include_glob=include_glob,
        exclude_patterns=exclude_patterns,
        find_text=find_text,
        replace_text=replace_text,
        dry_run=dry_run,
        matched_files=matched_files,
        changed_files=changed_files,
        skipped_files=skipped_files,
        total_replacements=total_replacements,
        operations=operations,
        file_previews=file_previews,
        tx_result=tx_result,
        include_patch_tx_details=include_patch_tx_details,
        guard=guard,
    )

    if not tx_result.get("success"):
        return attach_contract_meta(
            {
                "error": tx_result.get("error_message") or "bulk_edit_files failed through patch_tx",
                "error_code": tx_result.get("error_code") or "FS_INTERNAL_ERROR",
                **payload,
            },
            truncated=guard.truncated,
            limits=guard.limits_payload(),
            warnings=warnings + guard.warnings,
        )

    return attach_contract_meta(
        payload,
        truncated=guard.truncated,
        limits=guard.limits_payload(),
        warnings=warnings + guard.warnings,
    )


__all__ = ["bulk_edit_files"]
