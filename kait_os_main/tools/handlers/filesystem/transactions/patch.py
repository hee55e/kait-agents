"""Filesystem transaction handler (patch_tx)."""

from __future__ import annotations

import uuid
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..contracts import attach_contract_meta, attach_file_diff, build_file_diff, collect_direct_file_diff_files, filesystem_public_handler
from ..core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED
from ..core.limits import build_limit_guard
from ..core.params import coerce_bool, coerce_int
from .runtime import (
    SUPPORTED_OPS,
    RollbackAction,
    apply_single_operation,
    build_rollback_actions,
    dry_run_validation_error,
    normalize_operations,
    operation_failure_payload,
    run_rollback_actions,
    unsupported_operation_result,
)


_OP_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "edit_file": ("path", "edits"),
    "write_file": ("path", "content"),
    "move_file": ("source", "destination"),
    "create_directory": ("path",),
}


def _build_guard(params: dict[str, Any], max_ops: int):
    return build_limit_guard(
        params,
        tool_name="patch_tx",
        defaults={
            "max_nodes": max_ops,
            "max_total_bytes": 5 * 1024 * 1024,
            "time_budget_ms": 7000,
            "max_results": max_ops,
        },
    )


def _is_missing_required_field(*, operation: dict[str, Any], field: str) -> bool:
    if field == "content":
        return "content" not in operation

    value = operation.get(field)
    if field == "edits":
        return not isinstance(value, list) or len(value) == 0
    if isinstance(value, str):
        return not value.strip()
    return value in (None, "", [], {})


def _invalid_operation_payload(
    *,
    op_index: int,
    op_name: str | None,
    message: str,
    missing_required: list[str] | None = None,
) -> dict[str, Any]:
    missing = list(missing_required or [])
    detail: dict[str, Any] = {
        "op_index": op_index,
        "op": op_name,
        "reason": "invalid_operation",
    }
    if missing:
        detail["missing_required"] = missing
    return {
        "error": message,
        "error_code": FS_VALIDATION_FAILED,
        "error_type": "invalid_operation",
        "op_index": op_index,
        "op": op_name,
        "missing_required": missing,
        "detail": detail,
    }


def _validate_input(
    *,
    raw_operations: Any,
    operations: list[dict[str, Any]],
    normalization_errors: list[dict[str, Any]],
    max_ops: int,
) -> dict[str, Any] | None:
    if not isinstance(raw_operations, list) or not raw_operations:
        return {
            "error": "operations is required and must be a non-empty list",
            "error_code": FS_VALIDATION_FAILED,
        }
    if len(raw_operations) > max_ops:
        return {
            "error": f"operations exceeds max_ops ({max_ops})",
            "error_code": FS_VALIDATION_FAILED,
        }

    if normalization_errors:
        first_error = normalization_errors[0]
        return _invalid_operation_payload(
            op_index=int(first_error.get("op_index", 1) or 1),
            op_name=str(first_error.get("op")) if first_error.get("op") else None,
            message=str(first_error.get("message") or "invalid_operation: operation normalization failed"),
        )

    for op_index, operation in enumerate(operations, start=1):
        if not isinstance(operation, dict):
            return _invalid_operation_payload(
                op_index=op_index,
                op_name=None,
                message=f"invalid_operation: operations[{op_index}] must be an object or JSON object string",
            )

        op_name = str(operation.get("op", "")).strip() or None
        if not op_name:
            return _invalid_operation_payload(
                op_index=op_index,
                op_name=None,
                message=f"invalid_operation: operations[{op_index}] requires 'op'",
                missing_required=["op"],
            )
        if op_name not in SUPPORTED_OPS:
            return _invalid_operation_payload(
                op_index=op_index,
                op_name=op_name,
                message=f"invalid_operation: operations[{op_index}] has unsupported op '{op_name}'",
            )

        required_fields = _OP_REQUIRED_FIELDS.get(op_name, ())
        missing_required = [
            field
            for field in required_fields
            if _is_missing_required_field(operation=operation, field=field)
        ]
        if missing_required:
            required_text = ", ".join(missing_required)
            return _invalid_operation_payload(
                op_index=op_index,
                op_name=op_name,
                message=(
                    f"invalid_operation: operations[{op_index}] '{op_name}' "
                    f"missing required field(s): {required_text}"
                ),
                missing_required=missing_required,
            )

    return None


async def _build_dry_run_preview(
    *,
    index: int,
    op_name: str,
    op_params: dict[str, Any],
    context: dict[str, Any] | None,
    file_service: FileService,
) -> dict[str, Any]:
    preview: dict[str, Any] = {"index": index, "op": op_name, "success": True, "dry_run": True}

    if op_name == "edit_file":
        from ..writing.edit import edit_file

        dry_params = dict(op_params)
        dry_params["dry_run"] = True
        dry_result = await edit_file(dry_params, context)
        preview["result"] = dry_result.get("data") if dry_result.get("success") else None
        if not dry_result.get("success"):
            return dry_run_validation_error(
                index,
                op_name,
                str(dry_result.get("error_code")),
                str(dry_result.get("error_message")),
            )
        return preview

    if op_name == "write_file":
        path_value = op_params.get("path")
        if not path_value:
            return dry_run_validation_error(index, op_name, FS_VALIDATION_FAILED, "write_file requires path")
        target = await file_service.resolve_path(str(path_value), capability="write")
        from ..writing.write import write_file

        dry_params = dict(op_params)
        dry_params["dry_run"] = True
        dry_result = await write_file(dry_params, context)
        preview["result"] = dry_result.get("data") if dry_result.get("success") else None
        if not dry_result.get("success"):
            return dry_run_validation_error(
                index,
                op_name,
                str(dry_result.get("error_code")),
                str(dry_result.get("error_message")),
            )
        return preview

    if op_name == "move_file":
        source_value = op_params.get("source")
        destination_value = op_params.get("destination")
        if not source_value or not destination_value:
            return dry_run_validation_error(index, op_name, FS_VALIDATION_FAILED, "move_file requires source and destination")
        source = await file_service.resolve_path(str(source_value), capability="read")
        destination = await file_service.resolve_path(str(destination_value), capability="write")
        preview["source"] = str(source)
        preview["destination"] = str(destination)
        preview["message"] = "Dry-run move planned."
        return preview

    if op_name == "create_directory":
        path_value = op_params.get("path")
        if not path_value:
            return dry_run_validation_error(index, op_name, FS_VALIDATION_FAILED, "create_directory requires path")
        target = await file_service.resolve_path(str(path_value), capability="write")
        preview["path"] = str(target)
        preview["message"] = "Dry-run directory creation planned."
        return preview

    return unsupported_operation_result(index, op_name)


def _track_applied_paths(applied_paths: set[str], op_name: str, op_params: dict[str, Any]) -> None:
    path_value = op_params.get("path")
    if op_name == "move_file":
        if op_params.get("source"):
            applied_paths.add(str(op_params.get("source")))
        if op_params.get("destination"):
            applied_paths.add(str(op_params.get("destination")))
        return
    if path_value:
        applied_paths.add(str(path_value))


async def _collect_validation_results(
    *,
    file_service: FileService,
    applied_paths: set[str],
    context: dict[str, Any] | None,
    warnings: list[str],
) -> list[dict[str, Any]]:
    from ..linting import validate_and_fix

    validation_results: list[dict[str, Any]] = []
    for raw_path in sorted(applied_paths):
        try:
            resolved = await file_service.resolve_path(raw_path)
            if not await file_service.exists(resolved):
                continue
            if not await file_service.is_file(resolved):
                continue

            validation_env = await validate_and_fix({"path": str(resolved), "auto_fix": False}, context)
            validation_results.append(
                {
                    "path": str(resolved),
                    "success": validation_env.get("success"),
                    "error_code": validation_env.get("error_code"),
                    "error_message": validation_env.get("error_message"),
                    "data": validation_env.get("data"),
                }
            )
        except Exception as validation_error:
            warnings.append(f"Validation skipped for '{raw_path}': {validation_error}")

    return validation_results


async def _process_operations(
    *,
    operations: list[dict[str, Any]],
    context: dict[str, Any] | None,
    file_service: FileService,
    dry_run: bool,
    rollback_on_error: bool,
    guard,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[RollbackAction], set[str], bool, list[str], int | None]:
    operation_results: list[dict[str, Any]] = []
    rollback_actions: list[RollbackAction] = []
    applied_paths: set[str] = set()
    rolled_back = False
    rollback_errors: list[str] = []
    failed_index: int | None = None

    for index, operation in enumerate(operations, start=1):
        if not guard.can_continue():
            warnings.append("Guard time budget reached before processing all operations.")
            break
        if not guard.try_consume(add_nodes=1, add_results=1):
            warnings.append("Guard limits reached before processing all operations.")
            break

        op_name = str(operation.get("op", "")).strip()
        op_params = {k: v for k, v in operation.items() if k != "op"}
        if op_name not in SUPPORTED_OPS:
            failed_index = index
            operation_results.append(unsupported_operation_result(index, op_name))
            if rollback_on_error:
                rolled_back = True
            break

        if dry_run:
            try:
                preview = await _build_dry_run_preview(
                    index=index,
                    op_name=op_name,
                    op_params=op_params,
                    context=context,
                    file_service=file_service,
                )
            except Exception as dry_error:
                preview = dry_run_validation_error(index, op_name, FS_INTERNAL_ERROR, str(dry_error))

            operation_results.append(preview)
            if preview.get("success") is False:
                failed_index = index
                break
            continue

        op_rollback_actions = await build_rollback_actions(
            file_service=file_service,
            op_name=op_name,
            op_params=op_params,
        )
        op_result_env = await apply_single_operation(op_name=op_name, op_params=op_params, context=context)
        op_success = bool(op_result_env.get("success"))
        op_data = op_result_env.get("data") if isinstance(op_result_env.get("data"), dict) else None
        operation_results.append(
            {
                "index": index,
                "op": op_name,
                "success": op_success,
                "error_code": op_result_env.get("error_code"),
                "error_message": op_result_env.get("error_message"),
                "data": op_data,
            }
        )

        if op_success:
            rollback_actions.extend(op_rollback_actions)
            _track_applied_paths(applied_paths, op_name, op_params)
            continue

        failed_index = index
        if rollback_on_error:
            rollback_errors = await run_rollback_actions(file_service=file_service, actions=rollback_actions)
            rolled_back = True
            if rollback_errors:
                warnings.append("Rollback completed with errors.")
        break

    return operation_results, rollback_actions, applied_paths, rolled_back, rollback_errors, failed_index


def _build_payload(
    *,
    transaction_id: str,
    dry_run: bool,
    rollback_on_error: bool,
    rolled_back: bool,
    rollback_errors: list[str],
    operations: list[dict[str, Any]],
    operation_results: list[dict[str, Any]],
    failed_index: int | None,
    validation_results: list[dict[str, Any]],
    guard,
) -> dict[str, Any]:
    return {
        "transaction_id": transaction_id,
        "dry_run": dry_run,
        "rollback_on_error": rollback_on_error,
        "rolled_back": rolled_back,
        "rollback_errors": rollback_errors,
        "operations_total": len(operations),
        "operations_executed": len(operation_results),
        "failed_operation_index": failed_index,
        "operation_results": operation_results,
        "validation_results": validation_results,
        "truncated": guard.truncated,
    }


def _dry_run_virtual_state_warning(
    *,
    operations: list[dict[str, Any]],
    operation_results: list[dict[str, Any]],
    failed_index: int | None,
) -> str | None:
    if failed_index is None or failed_index <= 1:
        return None
    if failed_index > len(operations) or failed_index > len(operation_results):
        return None

    failed_result = operation_results[failed_index - 1]
    if failed_result.get("success") is not False:
        return None
    error_message = str(failed_result.get("error_message") or "")
    if "File does not exist:" not in error_message:
        return None

    failed_operation = operations[failed_index - 1]
    failed_op_name = str(failed_operation.get("op", "")).strip()
    failed_path = str(failed_operation.get("path") or "").strip()
    if failed_op_name != "edit_file" or not failed_path:
        return None

    for prior_operation in operations[: failed_index - 1]:
        prior_op_name = str(prior_operation.get("op", "")).strip()
        if prior_op_name == "write_file" and str(prior_operation.get("path") or "").strip() == failed_path:
            return (
                "dry_run does not simulate prior writes within the same transaction; "
                "this failure may not occur in real execution."
            )
        if prior_op_name == "move_file" and str(prior_operation.get("destination") or "").strip() == failed_path:
            return (
                "dry_run does not simulate prior writes within the same transaction; "
                "this failure may not occur in real execution."
            )
    return None


@filesystem_public_handler()
async def patch_tx(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """Atomic multi-file patch transaction with rollback support."""
    raw_operations = params.get("operations")
    dry_run = coerce_bool(params.get("dry_run", False), False)
    rollback_on_error = coerce_bool(params.get("rollback_on_error", True), True)
    validate_after_apply = coerce_bool(params.get("validate_after_apply", False), False)
    skip_validation = coerce_bool(params.get("skip_validation", False), False)
    max_ops = coerce_int(params.get("max_ops", 200), 200, minimum=1, maximum=2000)
    guard = _build_guard(params, max_ops)

    operations, normalization_errors = normalize_operations(raw_operations)
    input_error = _validate_input(
        raw_operations=raw_operations,
        operations=operations,
        normalization_errors=normalization_errors,
        max_ops=max_ops,
    )
    if input_error:
        return input_error

    file_service = FileService.from_context(context)
    transaction_id = str(uuid.uuid4())
    warnings: list[str] = []
    operation_results, _, applied_paths, rolled_back, rollback_errors, failed_index = await _process_operations(
        operations=operations,
        context=context,
        file_service=file_service,
        dry_run=dry_run,
        rollback_on_error=rollback_on_error,
        guard=guard,
        warnings=warnings,
    )
    if dry_run:
        dry_run_warning = _dry_run_virtual_state_warning(
            operations=operations,
            operation_results=operation_results,
            failed_index=failed_index,
        )
        if dry_run_warning:
            warnings.append(dry_run_warning)

    validation_results: list[dict[str, Any]] = []
    should_validate = (
        not dry_run
        and validate_after_apply
        and not skip_validation
        and failed_index is None
        and bool(applied_paths)
    )
    if should_validate:
        validation_results = await _collect_validation_results(
            file_service=file_service,
            applied_paths=applied_paths,
            context=context,
            warnings=warnings,
        )

    tx_success = failed_index is None
    if not tx_success and rolled_back and not rollback_errors:
        warnings.append("Transaction failed and rollback completed successfully.")

    payload = _build_payload(
        transaction_id=transaction_id,
        dry_run=dry_run,
        rollback_on_error=rollback_on_error,
        rolled_back=rolled_back,
        rollback_errors=rollback_errors,
        operations=operations,
        operation_results=operation_results,
        failed_index=failed_index,
        validation_results=validation_results,
        guard=guard,
    )

    file_diff_sources = [
        row.get("data") if isinstance(row, dict) else None
        for row in operation_results
    ]
    file_diff_sources.extend(
        row.get("result") if isinstance(row, dict) else None
        for row in operation_results
    )
    collected_diff_files = collect_direct_file_diff_files(file_diff_sources)
    if collected_diff_files and not rolled_back:
        attach_file_diff(
            payload,
            build_file_diff(
                operation="patch_tx",
                dry_run=dry_run,
                files=collected_diff_files,
            ),
        )

    if tx_success:
        return attach_contract_meta(
            payload,
            truncated=guard.truncated,
            limits=guard.limits_payload(),
            warnings=warnings + guard.warnings,
        )

    error_message, error_code = operation_failure_payload(operation_results)
    return attach_contract_meta(
        {
            "error": error_message,
            "error_code": error_code,
            **payload,
        },
        truncated=guard.truncated,
        limits=guard.limits_payload(),
        warnings=warnings + guard.warnings,
    )


__all__ = ["patch_tx"]
