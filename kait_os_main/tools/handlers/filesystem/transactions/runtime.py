"""Filesystem transactions runtime helpers."""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.utils.text_truncation import truncate_text_middle

from ..core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED
from ..management.move import move_file
from ..writing.directory import create_directory
from ..writing.edit import edit_file
from ..writing.write import write_file

SUPPORTED_OPS = {"edit_file", "write_file", "move_file", "create_directory"}


@dataclass(slots=True)
class RollbackAction:
    kind: str
    payload: dict[str, Any]


async def read_text_if_possible(file_service: FileService, path: Path) -> str | None:
    try:
        return await file_service.read_text(path, encoding="utf-8")
    except Exception:
        return None


def safe_preview_diff(before: str | None, after: str | None, label: str, max_chars: int = 1500) -> str:
    before_text = before or ""
    after_text = after or ""
    diff_iter = difflib.unified_diff(
        before_text.splitlines(keepends=True),
        after_text.splitlines(keepends=True),
        fromfile=f"a/{label}",
        tofile=f"b/{label}",
        n=2,
    )
    diff_text = "".join(diff_iter)
    if len(diff_text) <= max_chars:
        return diff_text
    return truncate_text_middle(diff_text, max_chars=max_chars)


async def build_rollback_actions(
    *,
    file_service: FileService,
    op_name: str,
    op_params: dict[str, Any],
) -> list[RollbackAction]:
    actions: list[RollbackAction] = []

    if op_name in {"write_file", "edit_file"}:
        path_value = op_params.get("path")
        if not path_value:
            return actions

        target = await file_service.resolve_path(str(path_value), capability="write")
        existed = await file_service.exists(target)
        if existed and await file_service.is_file(target):
            actions.append(
                RollbackAction(
                    "restore_file_bytes",
                    {
                        "path": str(target),
                        "content": await file_service.read_bytes(target),
                    },
                )
            )
        else:
            actions.append(RollbackAction("delete_created_path", {"path": str(target)}))
        return actions

    if op_name == "create_directory":
        path_value = op_params.get("path")
        if not path_value:
            return actions

        target = await file_service.resolve_path(str(path_value), capability="write")
        existed = await file_service.exists(target)
        if not existed:
            actions.append(RollbackAction("delete_created_path", {"path": str(target)}))
        return actions

    if op_name != "move_file":
        return actions

    source_value = op_params.get("source")
    destination_value = op_params.get("destination")
    if not source_value or not destination_value:
        return actions

    source_path = await file_service.resolve_path(str(source_value), capability="read")
    destination_path = await file_service.resolve_path(str(destination_value), capability="write")
    if not await file_service.exists(source_path):
        return actions

    source_is_dir = await file_service.is_dir(source_path)
    target_path = destination_path
    if await file_service.exists(destination_path) and await file_service.is_dir(destination_path):
        target_path = destination_path / source_path.name

    destination_backup = None
    if await file_service.exists(target_path):
        is_file = await file_service.is_file(target_path)
        destination_backup = {
            "path": str(target_path),
            "is_dir": await file_service.is_dir(target_path),
            "is_file": is_file,
            "bytes": await file_service.read_bytes(target_path) if is_file else None,
        }

    actions.append(
        RollbackAction(
            "move_back",
            {
                "from": str(target_path),
                "to": str(source_path),
                "source_is_dir": source_is_dir,
            },
        )
    )
    if destination_backup:
        actions.append(RollbackAction("restore_destination_backup", destination_backup))

    return actions


async def apply_single_operation(
    *,
    op_name: str,
    op_params: dict[str, Any],
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    if op_name == "edit_file":
        return await edit_file(op_params, context)
    if op_name == "write_file":
        return await write_file(op_params, context)
    if op_name == "move_file":
        return await move_file(op_params, context)
    if op_name == "create_directory":
        return await create_directory(op_params, context)

    raise ValueError(f"Unsupported operation: {op_name}")


async def run_rollback_actions(
    *,
    file_service: FileService,
    actions: list[RollbackAction],
) -> list[str]:
    errors: list[str] = []

    for action in reversed(actions):
        try:
            if action.kind == "restore_file_bytes":
                path = Path(str(action.payload["path"]))
                await file_service.write_bytes(path, action.payload["content"])
                continue

            if action.kind == "delete_created_path":
                path = Path(str(action.payload["path"]))
                if await file_service.exists(path):
                    if await file_service.is_file(path):
                        await file_service.unlink(path)
                    elif await file_service.is_dir(path):
                        await file_service.rmtree(path)
                continue

            if action.kind == "move_back":
                from_path = Path(str(action.payload["from"]))
                to_path = Path(str(action.payload["to"]))
                if await file_service.exists(from_path):
                    await file_service.mkdir(to_path.parent, parents=True, exist_ok=True)
                    await file_service.move(from_path, to_path)
                continue

            if action.kind == "restore_destination_backup":
                path = Path(str(action.payload["path"]))
                is_file = bool(action.payload.get("is_file"))
                content = action.payload.get("bytes")
                if is_file and content is not None:
                    await file_service.mkdir(path.parent, parents=True, exist_ok=True)
                    await file_service.write_bytes(path, content)
        except Exception as rollback_error:
            errors.append(f"{action.kind}: {rollback_error}")

    return errors


def normalize_operations(raw_ops: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Normalize patch operations with backward-compatible string parsing.

    Accepted item forms:
    - object: {"op": "...", ...}
    - string: "{\"op\":\"...\", ...}" (legacy/LLM escaped payload)
    """
    if not isinstance(raw_ops, list):
        return [], []

    normalized: list[dict[str, Any]] = []
    normalization_errors: list[dict[str, Any]] = []

    for op_index, item in enumerate(raw_ops, start=1):
        if isinstance(item, dict):
            op_name = str(item.get("op", "")).strip()
            normalized.append({"op": op_name, **item})
            continue

        if isinstance(item, str):
            raw = item.strip()
            if not raw:
                normalization_errors.append(
                    {
                        "op_index": op_index,
                        "op": None,
                        "message": (
                            f"invalid_operation: operations[{op_index}] "
                            "must be an object or JSON object string"
                        ),
                    }
                )
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                normalization_errors.append(
                    {
                        "op_index": op_index,
                        "op": None,
                        "message": (
                            f"invalid_operation: operations[{op_index}] "
                            "string must contain a valid JSON object"
                        ),
                    }
                )
                continue
            if not isinstance(parsed, dict):
                normalization_errors.append(
                    {
                        "op_index": op_index,
                        "op": None,
                        "message": (
                            f"invalid_operation: operations[{op_index}] "
                            "string must decode to a JSON object"
                        ),
                    }
                )
                continue

            op_name = str(parsed.get("op", "")).strip()
            normalized.append({"op": op_name, **parsed})
            continue

        normalization_errors.append(
            {
                "op_index": op_index,
                "op": None,
                "message": (
                    f"invalid_operation: operations[{op_index}] "
                    "must be an object or JSON object string"
                ),
            }
        )

    return normalized, normalization_errors


def unsupported_operation_result(index: int, op_name: str) -> dict[str, Any]:
    return {
        "index": index,
        "op": op_name,
        "success": False,
        "error_code": FS_VALIDATION_FAILED,
        "error_message": f"Unsupported operation: {op_name}",
    }


def dry_run_validation_error(index: int, op_name: str, error_code: str, error_message: str) -> dict[str, Any]:
    return {
        "index": index,
        "op": op_name,
        "success": False,
        "dry_run": True,
        "error_code": error_code,
        "error_message": error_message,
    }


def operation_failure_payload(operation_results: list[dict[str, Any]]) -> tuple[str, str]:
    first_failure = next((row for row in operation_results if row.get("success") is False), None)
    error_message = (first_failure or {}).get("error_message") or "Transaction failed"
    error_code = (first_failure or {}).get("error_code") or FS_INTERNAL_ERROR
    return str(error_message), str(error_code)


__all__ = [
    "SUPPORTED_OPS",
    "RollbackAction",
    "apply_single_operation",
    "build_rollback_actions",
    "dry_run_validation_error",
    "normalize_operations",
    "operation_failure_payload",
    "read_text_if_possible",
    "run_rollback_actions",
    "safe_preview_diff",
    "unsupported_operation_result",
]
