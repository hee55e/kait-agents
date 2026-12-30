"""Filesystem writing: bounded multi-file batch_edit handler."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.filesystem.recovery import active_recovery

from ..contracts import (
    attach_contract_meta,
    attach_file_diff,
    build_file_diff,
    build_file_diff_file,
    filesystem_public_handler,
)
from ..core.errors import FS_FILE_CHANGED, FS_INTERNAL_ERROR, FS_NOT_FILE, FS_VALIDATION_FAILED, coerce_filesystem_error
from ..core.file_version import (
    EXPECTED_FILE_VERSION_PARAM,
    FILE_VERSION_FIELD,
    file_changed_error,
    file_version,
    parse_expected_file_version,
)
from ..core.params import coerce_bool, parse_text_encoding_param
from .common import MISSING_MUTATION_REASON, normalize_mutation_reason, validate_content
from .edit import (
    _EDIT_PUBLIC_KEYS,
    _apply_edits_sequence,
    _compact_edit_request_from_normalized,
    _emit_edit_event,
    _load_stable_file_bytes,
    _normalize_edit_payload_for_apply,
    _resolve_existing_path,
)
from .text_representation import load_text_file_representation, serialize_normalized_text

logger = logging.getLogger(__name__)

MAX_BATCH_EDIT_FILES = 20
MAX_BATCH_EDIT_EDITS_PER_FILE = 50
_ALLOWED_FILE_KEYS = frozenset({"path", "edits", EXPECTED_FILE_VERSION_PARAM})
_ALLOWED_EDIT_KEYS = _EDIT_PUBLIC_KEYS


@dataclass(slots=True)
class _BatchFilePlan:
    index: int
    path: Path
    expected_version: str | None
    original_bytes: bytes
    original_content: str
    modified_content: str
    serialized_bytes: bytes
    edits_count: int
    replacements: int
    edit_line_numbers: list[int]
    auto_corrections: list[dict[str, Any]]


def _limits_payload() -> dict[str, int]:
    return {
        "max_files": MAX_BATCH_EDIT_FILES,
        "max_edits_per_file": MAX_BATCH_EDIT_EDITS_PER_FILE,
    }


def _validation_error(message: str, *, field: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized_detail = {"field": field}
    if detail:
        normalized_detail.update(detail)
    return {
        "error": message,
        "error_code": FS_VALIDATION_FAILED,
        "detail": normalized_detail,
    }


def _prefixed_file_error(error: dict[str, Any], *, file_index: int, path: str | None = None) -> dict[str, Any]:
    normalized = dict(error)
    detail = normalized.get("detail")
    detail_map = dict(detail) if isinstance(detail, dict) else {}
    raw_field = str(detail_map.get("field") or "input")
    if raw_field.startswith("edits["):
        detail_map["field"] = f"files[{file_index}].{raw_field}"
    elif raw_field.startswith("files["):
        detail_map["field"] = raw_field
    else:
        detail_map["field"] = f"files[{file_index}].{raw_field}"
    detail_map["file_index"] = file_index
    if path is not None:
        detail_map.setdefault("path", path)
    normalized["detail"] = detail_map
    return normalized


def _prefixed_file_path_exception(error: Exception, *, file_index: int, path: str | None = None) -> dict[str, Any]:
    fs_error = coerce_filesystem_error(error, default_code=FS_INTERNAL_ERROR)
    detail = dict(fs_error.data or {})
    detail.setdefault("field", "path")
    if path:
        detail.setdefault("path", str(path))
    return _prefixed_file_error(
        {
            "error": fs_error.error_message,
            "error_code": fs_error.error_code,
            "detail": detail,
        },
        file_index=file_index,
        path=str(path) if path else None,
    )


def _normalize_edit_payload(edit: Any, *, file_index: int, edit_index: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    return _normalize_edit_payload_for_apply(
        edit,
        edit_index=edit_index + 1,
        field_prefix=f"files[{file_index}].edits[{edit_index}]",
        allow_aliases=False,
        strict_keys=True,
        require_non_empty_old=True,
    )


def _normalize_file_payload(file_item: Any, *, file_index: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    field_prefix = f"files[{file_index}]"
    if not isinstance(file_item, dict):
        return None, _validation_error(
            f"{field_prefix} must be an object with path and edits.",
            field=field_prefix,
            detail={"expected": "object"},
        )

    unexpected = sorted(str(key) for key in file_item.keys() if key not in _ALLOWED_FILE_KEYS)
    if unexpected:
        return None, _validation_error(
            f"{field_prefix} has unsupported field(s): {', '.join(unexpected)}.",
            field=field_prefix,
            detail={
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(_ALLOWED_FILE_KEYS),
            },
        )

    path_value = file_item.get("path")
    if not isinstance(path_value, str) or not path_value.strip():
        return None, _validation_error(
            f"{field_prefix}.path is required.",
            field=f"{field_prefix}.path",
            detail={"expected": "non-empty string"},
        )

    raw_edits = file_item.get("edits")
    if not isinstance(raw_edits, list) or not raw_edits:
        return None, _validation_error(
            f"{field_prefix}.edits must be a non-empty array.",
            field=f"{field_prefix}.edits",
            detail={"expected": "non-empty array"},
        )
    if len(raw_edits) > MAX_BATCH_EDIT_EDITS_PER_FILE:
        return None, _validation_error(
            f"{field_prefix}.edits exceeds max_edits_per_file ({MAX_BATCH_EDIT_EDITS_PER_FILE}).",
            field=f"{field_prefix}.edits",
            detail={
                "max_edits_per_file": MAX_BATCH_EDIT_EDITS_PER_FILE,
                "edits_count": len(raw_edits),
            },
        )

    edits: list[dict[str, Any]] = []
    for edit_index, edit in enumerate(raw_edits):
        normalized_edit, error = _normalize_edit_payload(
            edit,
            file_index=file_index,
            edit_index=edit_index,
        )
        if error:
            return None, error
        assert normalized_edit is not None
        edits.append(normalized_edit)

    expected_version, expected_error = parse_expected_file_version(
        file_item.get(EXPECTED_FILE_VERSION_PARAM),
        field=f"{field_prefix}.{EXPECTED_FILE_VERSION_PARAM}",
    )
    if expected_error:
        return None, expected_error

    return {"path": path_value.strip(), "edits": edits, EXPECTED_FILE_VERSION_PARAM: expected_version}, None


def _normalize_files_payload(files: Any) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    if not isinstance(files, list) or not files:
        return None, _validation_error(
            "files is required and must be a non-empty array.",
            field="files",
            detail={"expected": "non-empty array"},
        )
    if len(files) > MAX_BATCH_EDIT_FILES:
        return None, _validation_error(
            f"files exceeds max_files ({MAX_BATCH_EDIT_FILES}).",
            field="files",
            detail={"max_files": MAX_BATCH_EDIT_FILES, "files_count": len(files)},
        )

    normalized_files: list[dict[str, Any]] = []
    for file_index, file_item in enumerate(files):
        normalized_file, error = _normalize_file_payload(file_item, file_index=file_index)
        if error:
            return None, error
        assert normalized_file is not None
        normalized_files.append(normalized_file)
    return normalized_files, None


async def _plan_one_file(
    *,
    file_service: FileService,
    file_index: int,
    file_spec: dict[str, Any],
    path_obj: Path,
    encoding: str,
    allow_fuzzy_match: bool,
    next_call_files: list[dict[str, Any]],
    dry_run: bool,
    reason: str | None,
) -> tuple[_BatchFilePlan | None, dict[str, Any] | None]:
    stable_bytes, _ = await _load_stable_file_bytes(file_service, path_obj)
    expected_version = file_spec.get(EXPECTED_FILE_VERSION_PARAM)
    if expected_version is not None and file_version(stable_bytes) != expected_version:
        return None, _prefixed_file_error(
            file_changed_error(path=path_obj, expected=expected_version, current=stable_bytes),
            file_index=file_index,
        )
    try:
        text_file = load_text_file_representation(stable_bytes, preferred_encoding=encoding)
    except ValueError as decode_error:
        return None, {
            "error": str(decode_error),
            "error_code": FS_VALIDATION_FAILED,
            "detail": {
                "field": f"files[{file_index}].encoding",
                "path": str(path_obj),
                "encoding": encoding,
            },
        }

    original_content = text_file.normalized_text
    content, replacements, edit_line_numbers, auto_corrections, edit_error = await _apply_edits_sequence(
        content=original_content,
        edits=list(file_spec["edits"]),
        allow_fuzzy_match=allow_fuzzy_match,
        next_call_base={
            "action": "batch_edit",
            "files": next_call_files,
            "_target_file_index": file_index,
            **({"dry_run": True} if dry_run else {}),
            **({"reason": reason} if reason else {}),
        },
    )
    if edit_error:
        return None, _prefixed_file_error(edit_error, file_index=file_index, path=str(path_obj))
    assert content is not None

    return _BatchFilePlan(
        index=file_index,
        path=path_obj,
        expected_version=expected_version,
        original_bytes=stable_bytes,
        original_content=original_content,
        modified_content=content,
        serialized_bytes=serialize_normalized_text(
            content,
            newline=text_file.newline,
            encoding=text_file.encoding,
        ),
        edits_count=len(file_spec["edits"]),
        replacements=replacements,
        edit_line_numbers=edit_line_numbers,
        auto_corrections=auto_corrections,
    ), None


async def _resolve_batch_file_path(
    *,
    file_service: FileService,
    file_index: int,
    file_spec: dict[str, Any],
) -> tuple[Path | None, dict[str, Any] | None]:
    requested_path = str(file_spec["path"])
    try:
        path_obj, path_error = await _resolve_existing_path(file_service, requested_path)
    except Exception as error:
        return None, _prefixed_file_path_exception(error, file_index=file_index, path=requested_path)
    if path_error:
        return None, _prefixed_file_error(path_error, file_index=file_index)
    assert path_obj is not None

    try:
        is_file = await file_service.is_file(path_obj)
    except Exception as error:
        return None, _prefixed_file_path_exception(error, file_index=file_index, path=str(path_obj))

    if not is_file:
        return None, {
            "error": f"Path is not a file: {path_obj}",
            "error_code": FS_NOT_FILE,
            "detail": {"field": f"files[{file_index}].path", "path": str(path_obj)},
        }
    return path_obj, None


def _validate_planned_files(
    plans: list[_BatchFilePlan],
    *,
    skip_validation: bool,
) -> tuple[dict[int, dict[str, Any]], dict[str, Any] | None]:
    """Validate planned content before any bytes reach disk.

    ``edit`` and ``write`` attach post-edit validation, but this batch path had none,
    so a batch could report success while leaving a syntactically broken file behind
    and the caller had no signal to act on. Validate the planned text and refuse the
    whole batch when a real parser reports errors, keeping the all-or-none promise.
    """
    if skip_validation:
        return {}, None

    validation_by_index: dict[int, dict[str, Any]] = {}
    failures: list[dict[str, Any]] = []
    for plan in plans:
        if plan.modified_content == plan.original_content:
            continue
        result = validate_content(plan.modified_content, str(plan.path), False)
        if not result:
            continue
        summary = {
            "passed": result.get("valid", True),
            "checked": result.get("checked", True),
            "language": result.get("language"),
            "errors": result.get("errors", []),
            "warnings": result.get("warnings", []),
        }
        validation_by_index[plan.index] = summary
        # Only an authoritative parser failure blocks the batch; parser-unavailable
        # advisories stay non-blocking so an unvalidatable language never blocks a write.
        if summary["checked"] and summary["errors"]:
            failures.append(
                {
                    "file_index": plan.index,
                    "path": str(plan.path),
                    "language": summary["language"],
                    "error_count": len(summary["errors"]),
                    "first_error": summary["errors"][0],
                }
            )

    if not failures:
        return validation_by_index, None

    first = failures[0]
    return validation_by_index, _validation_error(
        f"batch_edit would leave {len(failures)} file(s) with syntax errors: {first['path']}",
        field=f"files[{first['file_index']}]",
        detail={
            "reason": "planned_content_invalid",
            "files": failures,
            "remediation": (
                "Fix the edit text so the result parses. batch_edit has no override: a batch that would "
                "leave an unparseable file is always refused and nothing is written. If the broken "
                "content is intentional, apply that one file with action=edit, which writes it and "
                "reports the validation verdict instead of blocking."
            ),
        },
    )


def _build_file_result(
    plan: _BatchFilePlan,
    *,
    dry_run: bool,
    validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    file_result: dict[str, Any] = {
        "path": str(plan.path),
        "edits_applied": plan.edits_count,
        "replacements": plan.replacements,
        "changed": plan.modified_content != plan.original_content,
    }
    if validation is not None:
        file_result["validation"] = validation
    if not dry_run:
        file_result[FILE_VERSION_FIELD] = file_version(plan.serialized_bytes)
    if plan.auto_corrections:
        file_result["auto_correction_info"] = (
            f"Applied {len(plan.auto_corrections)} fuzzy match correction(s). "
            "We accommodated slight whitespace/text mismatches."
        )
    return file_result


def _build_success_payload(
    *,
    plans: list[_BatchFilePlan],
    dry_run: bool,
    validation_by_index: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    validation_map = validation_by_index or {}
    files_payload = [
        _build_file_result(plan, dry_run=dry_run, validation=validation_map.get(plan.index))
        for plan in plans
    ]
    payload = {
        "dry_run": dry_run,
        "files_requested": len(plans),
        "files_changed": sum(1 for plan in plans if plan.modified_content != plan.original_content),
        "total_edits": sum(plan.edits_count for plan in plans),
        "total_replacements": sum(plan.replacements for plan in plans),
        "files": files_payload,
    }
    return attach_file_diff(
        payload,
        build_file_diff(
            operation="batch_edit",
            dry_run=dry_run,
            files=[
                build_file_diff_file(
                    path=plan.path,
                    before=plan.original_content,
                    after=plan.modified_content,
                    replacements=plan.replacements,
                )
                for plan in plans
            ],
        ),
    )


def _fail_if_duplicate_paths(resolved_paths: list[tuple[int, Path]]) -> dict[str, Any] | None:
    seen: dict[str, int] = {}
    for file_index, path in resolved_paths:
        resolved = str(path)
        if resolved in seen:
            return _validation_error(
                f"Duplicate batch_edit target path: {resolved}",
                field=f"files[{file_index}].path",
                detail={
                    "path": resolved,
                    "duplicate_of": f"files[{seen[resolved]}].path",
                    "reason": "duplicate_target_path",
                },
            )
        seen[resolved] = file_index
    return None


async def _fail_if_sources_changed(file_service: FileService, plans: list[_BatchFilePlan]) -> dict[str, Any] | None:
    for plan in plans:
        latest_bytes, _ = await _load_stable_file_bytes(file_service, plan.path)
        if latest_bytes != plan.original_bytes:
            return {
                "error": f"File changed before batch_edit apply: {plan.path}",
                "error_code": FS_FILE_CHANGED,
                "detail": {
                    "field": f"files[{plan.index}].path",
                    "path": str(plan.path),
                    "reason": "source_changed_before_apply",
                },
            }
    return None


async def _write_planned_files(file_service: FileService, plans: list[_BatchFilePlan]) -> dict[str, Any] | None:
    committed: list[_BatchFilePlan] = []
    failed_plan: _BatchFilePlan | None = None
    try:
        for plan in plans:
            if plan.serialized_bytes == plan.original_bytes:
                continue
            failed_plan = plan
            replaced = await file_service.write_bytes_if_unchanged(
                plan.path,
                expected=plan.original_bytes,
                content=plan.serialized_bytes,
            )
            if not replaced:
                rollback_errors = await _rollback_attempted_writes(file_service, committed)
                return {
                    "error": f"File changed during batch_edit apply: {plan.path}",
                    "error_code": FS_FILE_CHANGED,
                    "detail": {
                        "field": f"files[{plan.index}].path",
                        "path": str(plan.path),
                        "reason": "source_changed_during_apply",
                        "rolled_back": bool(committed) and not rollback_errors,
                        "rollback_errors": rollback_errors,
                    },
                }
            committed.append(plan)
            failed_plan = None
    except Exception as write_error:
        attempted = [*committed, *([failed_plan] if failed_plan is not None else [])]
        rollback_errors = await _rollback_attempted_writes(file_service, attempted)
        fs_error = coerce_filesystem_error(write_error, default_code=FS_INTERNAL_ERROR)
        detail = dict(fs_error.data or {})
        if failed_plan is not None:
            prefixed = _prefixed_file_error(
                {
                    "error": fs_error.error_message,
                    "error_code": fs_error.error_code,
                    "detail": detail or {"field": "path"},
                },
                file_index=failed_plan.index,
                path=str(failed_plan.path),
            )
            detail = dict(prefixed.get("detail") or {})
        else:
            detail.setdefault("field", "files")
        detail["reason"] = "write_failed"
        detail["rolled_back"] = bool(attempted) and not rollback_errors
        detail["rollback_errors"] = rollback_errors
        return {
            "error": fs_error.error_message,
            "error_code": fs_error.error_code,
            "detail": detail,
        }
    return None


async def _rollback_attempted_writes(file_service: FileService, attempted: list[_BatchFilePlan]) -> list[str]:
    rollback_errors: list[str] = []
    for plan in reversed(attempted):
        try:
            current_bytes = await file_service.read_bytes(plan.path)
            if current_bytes == plan.original_bytes:
                continue
            if current_bytes != plan.serialized_bytes:
                rollback_errors.append(f"{plan.path}: changed during rollback; not overwritten")
                continue
            restored = await file_service.write_bytes_if_unchanged(
                plan.path,
                expected=plan.serialized_bytes,
                content=plan.original_bytes,
            )
            if not restored:
                current_bytes = await file_service.read_bytes(plan.path)
                if current_bytes != plan.original_bytes:
                    rollback_errors.append(f"{plan.path}: changed during rollback; not overwritten")
        except Exception as rollback_error:  # pragma: no cover - defensive rollback diagnostics
            rollback_errors.append(f"{plan.path}: {rollback_error}")
    return rollback_errors


async def _emit_batch_events(
    context: dict[str, Any] | None,
    plans: list[_BatchFilePlan],
    *,
    reason: str | None,
) -> None:
    for plan in plans:
        if plan.modified_content == plan.original_content:
            continue
        await _emit_edit_event(
            context=context,
            path=plan.path,
            content=plan.modified_content,
            edits_count=plan.edits_count,
            replacements=plan.replacements,
            validation_result=None,
            auto_corrections=plan.auto_corrections,
            reason=reason,
        )


@filesystem_public_handler(default_view="compact")
async def batch_edit_files(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """Apply explicit oldText/newText edits across multiple files as one bounded all-or-none batch."""
    files, input_error = _normalize_files_payload(params.get("files"))
    if input_error:
        return attach_contract_meta(input_error, limits=_limits_payload())
    assert files is not None

    reason, reason_error = normalize_mutation_reason(params.get("reason", MISSING_MUTATION_REASON))
    if reason_error:
        return attach_contract_meta(reason_error, limits=_limits_payload())

    encoding, encoding_error = parse_text_encoding_param(
        params.get("encoding", "auto"),
        default="auto",
        allow_auto=True,
    )
    if encoding_error:
        return attach_contract_meta(encoding_error, limits=_limits_payload())
    dry_run = coerce_bool(params.get("dry_run", False), False)
    allow_fuzzy_match = coerce_bool(params.get("allow_fuzzy_match", False), False)
    skip_validation = coerce_bool(params.get("skip_validation", False), False)

    file_service = FileService.from_context(context)
    resolved_paths: list[tuple[int, Path]] = []
    plans: list[_BatchFilePlan] = []
    try:
        for file_index, file_spec in enumerate(files):
            path_obj, error = await _resolve_batch_file_path(
                file_service=file_service,
                file_index=file_index,
                file_spec=file_spec,
            )
            if error:
                return attach_contract_meta(error, limits=_limits_payload())
            assert path_obj is not None
            resolved_paths.append((file_index, path_obj))

        duplicate_error = _fail_if_duplicate_paths(resolved_paths)
        if duplicate_error:
            return attach_contract_meta(duplicate_error, limits=_limits_payload())

        next_call_files = [
            {
                "path": str(resolved_paths[index][1]),
                "edits": [
                    _compact_edit_request_from_normalized(edit)
                    for edit in file_spec["edits"]
                ],
                **(
                    {EXPECTED_FILE_VERSION_PARAM: file_spec[EXPECTED_FILE_VERSION_PARAM]}
                    if file_spec.get(EXPECTED_FILE_VERSION_PARAM)
                    else {}
                ),
            }
            for index, file_spec in enumerate(files)
        ]
        for file_index, file_spec in enumerate(files):
            path_obj = resolved_paths[file_index][1]
            plan, error = await _plan_one_file(
                file_service=file_service,
                file_index=file_index,
                file_spec=file_spec,
                path_obj=path_obj,
                encoding=encoding,
                allow_fuzzy_match=allow_fuzzy_match,
                next_call_files=next_call_files,
                dry_run=dry_run,
                reason=reason,
            )
            if error:
                return attach_contract_meta(error, limits=_limits_payload())
            assert plan is not None
            plans.append(plan)

        validation_by_index, validation_error = _validate_planned_files(
            plans,
            skip_validation=skip_validation,
        )
        if validation_error:
            return attach_contract_meta(validation_error, limits=_limits_payload())

        receipt = {}
        if not dry_run:
            recovery = active_recovery()
            if recovery is not None:
                receipt = await recovery.execute({p.path: p.serialized_bytes for p in plans})
            else:
                changed_error = await _fail_if_sources_changed(file_service, plans)
                if changed_error:
                    return attach_contract_meta(changed_error, limits=_limits_payload())
                write_error = await _write_planned_files(file_service, plans)
                if write_error:
                    return attach_contract_meta(write_error, limits=_limits_payload())
            await _emit_batch_events(context, plans, reason=reason)

        payload = _build_success_payload(plans=plans, dry_run=dry_run, validation_by_index=validation_by_index)
        payload.update(receipt)
        return attach_contract_meta(payload, limits=_limits_payload())
    except Exception as error:
        logger.error("Error applying batch_edit: %s", error)
        fs_error = coerce_filesystem_error(error, default_code=FS_INTERNAL_ERROR)
        return attach_contract_meta(
            {
                "error": fs_error.error_message,
                "error_code": fs_error.error_code,
                "detail": {"field": "files"},
            },
            limits=_limits_payload(),
        )


__all__ = ["batch_edit_files"]
