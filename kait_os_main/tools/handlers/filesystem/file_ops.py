"""Action-oriented filesystem interface built on existing public handlers."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from kait_os_main.tools.handlers.common.handler_io import TRACE_ID_FIELDS, extract_trace_id
from kait_os_main.tools.processing.schema_utils import resolve_schema_refs

try:
    from kait_os_main.core.llm_direct.utils.contracts import extract_flat_action_contract
except ImportError:  # pragma: no cover - runtime tools may import this package as top-level ``tools``.
    from core.llm_direct.utils.contracts import extract_flat_action_contract

from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest

from .contracts import compact_filesystem_result_for_display, filesystem_public_handler, prune_filesystem_null_values
from .contracts.envelope import start_timer
from .core.params import normalize_common_params, resolve_handler_invocation
from .file_ops_contract import (
    FILE_OPS_DEFAULT_VIEW,
    FILE_OPS_READ_MODE_ACTION_ALIASES,
    FILE_OPS_UNSUPPORTED_CONTROL_KEYS,
    FILE_OPS_VISIBLE_ACTIONS,
    build_file_ops_hint,
    build_file_ops_summary,
    normalize_file_ops_action,
)
from .management.copy import copy_file as _copy_file
from .management.delete import delete_file as _delete_file
from .management.move import move_file as _move_file
from .reading.directory import get_file_info as _get_file_info
from .reading.file_read import read_file as _read_file
from .validation_errors import validation_error_envelope, validation_error_payload
from .writing.batch_edit import batch_edit_files as _batch_edit_files
from .writing.directory import create_directory as _create_directory
from .writing.edit import edit_file as _edit_file
from .writing.write import write_file as _write_file

_TRACE_FIELDS = frozenset(TRACE_ID_FIELDS)
_FILE_OPS_NON_MUTATING_INERT_CONTROL_FIELDS = frozenset({"timeout"})

_FilesystemHandler = Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[dict[str, Any]]]
_ACTION_HANDLER: dict[str, _FilesystemHandler] = {
    "read": getattr(_read_file, "__wrapped__", _read_file),
    "write": getattr(_write_file, "__wrapped__", _write_file),
    "edit": getattr(_edit_file, "__wrapped__", _edit_file),
    "batch_edit": getattr(_batch_edit_files, "__wrapped__", _batch_edit_files),
    "move": getattr(_move_file, "__wrapped__", _move_file),
    "copy": getattr(_copy_file, "__wrapped__", _copy_file),
    "delete": getattr(_delete_file, "__wrapped__", _delete_file),
    "mkdir": getattr(_create_directory, "__wrapped__", _create_directory),
    "stat": getattr(_get_file_info, "__wrapped__", _get_file_info),
}


def _prune_file_ops_success_data(envelope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(envelope, dict) or envelope.get("success") is not True:
        return envelope
    data = envelope.get("data")
    if not isinstance(data, dict):
        return envelope

    pruned_data = dict(data)
    pruned_data.pop("message", None)
    if envelope.get("action") == "read" and isinstance(pruned_data.get("truncation_info"), dict):
        pruned_data.pop("returned_lines", None)
        pruned_data.pop("total_lines", None)
    if envelope.get("action") == "write" and pruned_data.get("dry_run") is False:
        # `dry_run` is no longer a public write input, so the top-level echo is dead
        # weight. The typed `file_diff` artifact is NOT: `dry_run: bool` is a required
        # field of `kait.filesystem.file_diff.v1`, and both the presentation-metadata
        # extractor (core/common/tool_content_authority.py) and Studio's
        # `isCanonicalFileDiff` reject the artifact when it is missing — which silently
        # dropped write results out of Diff Review, live and after history reopen.
        pruned_data.pop("dry_run", None)

    normalized = dict(envelope)
    normalized["data"] = pruned_data
    return normalized


def _finalize_public_file_ops_result(envelope: dict[str, Any], *, response_view: str) -> dict[str, Any]:
    normalized = _prune_file_ops_success_data(envelope)
    if response_view == "full":
        return prune_filesystem_null_values(normalized)
    return compact_filesystem_result_for_display(normalized)


@lru_cache(maxsize=1)
def _load_file_ops_schema_contract() -> dict[str, Any]:
    manifest_path = find_utcp_tool_manifest("file_ops")
    if manifest_path is None:
        raise RuntimeError("file_ops manifest not found")

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    inputs = manifest.get("inputs") or {}
    resolved_inputs = resolve_schema_refs(inputs, root_schema=inputs)
    if not resolved_inputs:
        resolved_inputs = inputs
    root_props = resolved_inputs.get("properties") or {}

    action_specs: dict[str, dict[str, Any]] = {}
    decorator_allowed_params = set(root_props.keys())

    action_contract = extract_flat_action_contract(manifest) or extract_flat_action_contract(resolved_inputs)
    if action_contract is not None:
        discriminator = str(action_contract.get("discriminator") or "action")
        actions = action_contract.get("actions") or {}
        for action, spec in actions.items():
            if not isinstance(action, str) or not action or not isinstance(spec, dict):
                continue
            fields = [str(field) for field in (spec.get("fields") or []) if str(field)]
            public_fields = frozenset([discriminator, *fields])
            decorator_allowed_params.update(public_fields)
            action_specs[action] = {
                "public_fields": public_fields,
                "allowed_fields": public_fields,
                "required_fields": tuple(
                    str(field)
                    for field in (spec.get("required") or [])
                    if str(field) and str(field) != discriminator
                ),
            }
    else:
        for branch in resolved_inputs.get("oneOf") or []:
            props = branch.get("properties") or {}
            action = ((props.get("action") or {}).get("const"))
            if not isinstance(action, str) or not action:
                continue

            public_fields = frozenset(str(key) for key in props.keys() if str(key))
            decorator_allowed_params.update(public_fields)
            action_specs[action] = {
                "public_fields": public_fields,
                "allowed_fields": public_fields,
                "required_fields": tuple(
                    str(field)
                    for field in (branch.get("required") or [])
                    if str(field) and str(field) != "action"
                ),
            }

    return {
        "action_specs": action_specs,
        "decorator_allowed_params": tuple(sorted(str(key) for key in decorator_allowed_params if str(key))),
    }


_FILE_OPS_SCHEMA_CONTRACT = _load_file_ops_schema_contract()
_FILE_OPS_DECORATOR_ALLOWED_PARAMS: tuple[str, ...] = _FILE_OPS_SCHEMA_CONTRACT["decorator_allowed_params"]
_FILE_OPS_ALL_PUBLIC_FIELDS = frozenset(
    field
    for action_spec in _FILE_OPS_SCHEMA_CONTRACT["action_specs"].values()
    for field in action_spec["public_fields"]
)


def _has_meaningful_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _unexpected_action_fields_error(
    *,
    action: str,
    unexpected: list[str],
    public_fields: frozenset[str],
) -> dict[str, Any]:
    hint = "Remove fields that belong to other file_ops actions and retry with the selected action only."
    if action == "batch_edit":
        # The schema advertises path/edits at the top level, so this is the most
        # likely mistake. Naming the exact accepted shape is what lets the caller
        # correct in one retry instead of repeating the same rejected call.
        hint = (
            "action=batch_edit takes files=[{path, edits}] (one entry per file), not path/edits "
            "at the top level. Send files=[{path: <file>, edits: [...]}] and retry."
        )
    elif action == "edit" and "files" in unexpected:
        hint = (
            "action=edit patches one file with path + edits. To patch several files atomically "
            "use action=batch_edit with files=[{path, edits}] instead."
        )
    elif action == "mkdir" and "create_dirs" in unexpected:
        hint = (
            "action=mkdir already creates missing parent directories recursively. "
            "Remove create_dirs and retry with path (and optional exist_ok) only."
        )

    return validation_error_payload(
        message=(
            f"Action '{action}' only accepts its dedicated argument set. "
            f"Unexpected field(s): {', '.join(unexpected)}."
        ),
        detail={
            "field": "action",
            "action": action,
            "unexpected_fields": unexpected,
            "allowed_fields": sorted(field for field in public_fields if field not in {"action", "options"}),
        },
        hint=hint,
    )


def _annotate_file_ops_envelope(
    envelope: dict[str, Any],
    *,
    requested_action: str | None,
    normalized_action: str | None,
) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        return envelope

    annotated = dict(envelope)
    response_action = normalized_action if normalized_action in _ACTION_HANDLER else requested_action
    annotated["action"] = response_action
    annotated["summary"] = build_file_ops_summary(
        action=response_action,
        success=bool(annotated.get("success")),
        data=annotated.get("data"),
    )
    annotated["hint"] = build_file_ops_hint(
        action=response_action,
        envelope=annotated,
    )
    return annotated


def _merge_file_ops_meta_warnings(
    envelope: dict[str, Any],
    warnings: list[str] | None,
) -> dict[str, Any]:
    if not isinstance(envelope, dict) or not warnings:
        return envelope

    normalized = dict(envelope)
    meta = dict(normalized.get("meta") or {})
    merged = list(meta.get("warnings") or [])
    for warning in warnings:
        text = str(warning or "").strip()
        if text and text not in merged:
            merged.append(text)
    meta["warnings"] = merged
    normalized["meta"] = meta
    return normalized


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _prune_non_mutating_inert_control_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any]:
    """Drop harmless invocation-control hints before action-field validation.

    A timeout hint on read/stat is a caller execution preference, not part of
    filesystem semantics. Treating it as an action argument makes otherwise
    valid inspection calls fail before any file access. Keep mutation actions
    strict so extra fields never accidentally turn into writes.
    """
    if action not in {"read", "stat"}:
        return params
    if not any(field in params for field in _FILE_OPS_NON_MUTATING_INERT_CONTROL_FIELDS):
        return params
    sanitized = dict(params)
    for field in _FILE_OPS_NON_MUTATING_INERT_CONTROL_FIELDS:
        sanitized.pop(field, None)
    return sanitized


def _promote_single_file_batch_edit(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any], list[str]]:
    """Accept the natural single-file spelling of batch_edit.

    The public schema advertises every action field at the top level, so a caller
    that wants one atomic edit commonly sends ``path`` + ``edits`` (the ``edit``
    spelling) together with ``action=batch_edit``. Rejecting that combination
    taught the caller nothing about the canonical shape and cost a whole turn, so
    promote it into ``files=[{path, edits}]`` instead of failing.

    Only an unambiguous single-file request is promoted. ``files`` already present
    or a non-list ``edits`` keeps the strict validation path so a malformed batch
    can never be silently reinterpreted as a write.
    """
    if action != "batch_edit":
        return params, []

    files = params.get("files")
    if files is not None:
        # The public schema advertises every action field at the top level, so a
        # caller that already sent the canonical files=[...] shape commonly also
        # leaves the shared path field populated. When it merely repeats the sole
        # entry's path it carries no new instruction, so drop it instead of
        # rejecting an otherwise correct call. A path that contradicts files is
        # left for strict validation: silently reinterpreting a real conflict
        # would edit the wrong file.
        if "path" not in params and "expected_file_sha256" not in params:
            return params, []
        if not isinstance(files, list) or len(files) != 1:
            return params, []
        entry = files[0]
        if not isinstance(entry, dict):
            return params, []
        if "path" in params and entry.get("path") != params.get("path"):
            return params, []
        pruned = dict(params)
        pruned.pop("path", None)
        sha = pruned.pop("expected_file_sha256", None)
        if sha is not None:
            if "expected_file_sha256" in entry and entry.get("expected_file_sha256") != sha:
                return params, []
            if "expected_file_sha256" not in entry:
                merged = dict(entry)
                merged["expected_file_sha256"] = sha
                pruned["files"] = [merged]
        return pruned, ["batch_edit->redundant_path_pruned"]

    if "path" not in params:
        return params, []
    edits = params.get("edits")
    if not isinstance(edits, list) or not edits:
        return params, []

    promoted = dict(params)
    file_entry: dict[str, Any] = {
        "path": promoted.pop("path"),
        "edits": promoted.pop("edits"),
    }
    if "expected_file_sha256" in promoted:
        file_entry["expected_file_sha256"] = promoted.pop("expected_file_sha256")
    promoted["files"] = [file_entry]
    return promoted, ["batch_edit->files_promoted"]


def _validate_legacy_root_config_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    unexpected = sorted(key for key in params.keys() if key in FILE_OPS_UNSUPPORTED_CONTROL_KEYS)
    if not unexpected:
        return None

    return validation_error_payload(
        message=(
            f"Action '{action}' does not accept file_ops control fields: {', '.join(unexpected)}."
        ),
        detail={
            "field": unexpected[0],
            "action": action,
            "unexpected_fields": unexpected,
        },
        hint="Remove file_ops control fields and use the selected action branch fields only.",
    )


def _classify_unexpected_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[list[str], list[str]]:
    action_spec = _FILE_OPS_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    foreign_public_fields: list[str] = []
    unknown_fields: list[str] = []

    for key in params.keys():
        if key in public_fields or key in _TRACE_FIELDS:
            continue
        if key in _FILE_OPS_ALL_PUBLIC_FIELDS:
            foreign_public_fields.append(key)
            continue
        unknown_fields.append(key)

    return sorted(foreign_public_fields), sorted(unknown_fields)


def _prune_foreign_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
    action_spec = _FILE_OPS_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    foreign_public_fields, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    if unknown_fields:
        return None, [], _unexpected_action_fields_error(
            action=action,
            unexpected=unknown_fields,
            public_fields=public_fields,
        )

    if action == "copy" and "recursive" in params and params.get("recursive") is not True:
        # Only the historical recursive=true spelling is a safe compatibility
        # no-op. False or non-boolean values contradict directory-copy semantics.
        return None, [], _unexpected_action_fields_error(
            action=action,
            unexpected=["recursive"],
            public_fields=public_fields,
        )

    sanitized = dict(params)
    if action == "mkdir" and "create_dirs" in foreign_public_fields and params.get("create_dirs") is True:
        sanitized.pop("create_dirs", None)
        foreign_public_fields = [field for field in foreign_public_fields if field != "create_dirs"]

    if action == "copy" and "recursive" in foreign_public_fields and params.get("recursive") is True:
        # Directory copy is always recursive; keep old callers working without
        # advertising a no-op public control.
        sanitized.pop("recursive", None)
        foreign_public_fields = [field for field in foreign_public_fields if field != "recursive"]

    if not foreign_public_fields:
        return sanitized, [], None

    return None, [], _unexpected_action_fields_error(
        action=action,
        unexpected=foreign_public_fields,
        public_fields=public_fields,
    )


def _build_dispatch_params(
    *,
    params: dict[str, Any],
    action: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    action_spec = _FILE_OPS_SCHEMA_CONTRACT["action_specs"][action]
    allowed_fields = action_spec["allowed_fields"]
    public_fields = action_spec["public_fields"]
    _, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    unexpected = sorted(
        key
        for key in params.keys()
        if key not in allowed_fields and key not in _TRACE_FIELDS and _has_meaningful_value(params.get(key))
    )
    unexpected = [key for key in unexpected if key in unknown_fields]
    if unexpected:
        return None, _unexpected_action_fields_error(
            action=action,
            unexpected=unexpected,
            public_fields=public_fields,
        )

    missing = [field for field in action_spec["required_fields"] if _is_missing(params.get(field))]
    if missing:
        return None, validation_error_payload(
            message=f"Action '{action}' is missing required field(s): {', '.join(missing)}.",
            detail={
                "field": missing[0],
                "action": action,
                "missing_fields": missing,
                "required_fields": list(action_spec["required_fields"]),
            },
        )

    forwarded = {
        key: value
        for key, value in params.items()
        if key in allowed_fields and key not in {"action", "options"}
    }
    for trace_field in _TRACE_FIELDS:
        if trace_field in params:
            forwarded[trace_field] = params[trace_field]
    return forwarded, None


def _validate_public_action_fields(
    *,
    params: dict[str, Any],
    action: str,
) -> dict[str, Any] | None:
    action_spec = _FILE_OPS_SCHEMA_CONTRACT["action_specs"][action]
    public_fields = action_spec["public_fields"]
    _, unknown_fields = _classify_unexpected_action_fields(
        params=params,
        action=action,
    )
    if not unknown_fields:
        return None

    return _unexpected_action_fields_error(
        action=action,
        unexpected=unknown_fields,
        public_fields=public_fields,
    )


def _apply_internal_defaults(*, action: str, forwarded: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(forwarded)
    if action == "read":
        # file_ops.read is the repository-stewardship preparation surface: its
        # output should be literal file text unless the caller explicitly asks
        # for orientation line numbers. The granular read_file tool keeps its
        # legacy cat-n default for compatibility.
        normalized.setdefault("line_numbers", False)
    if action == "write":
        normalized["show_preview"] = False
    return normalized


@filesystem_public_handler(
    default_view=FILE_OPS_DEFAULT_VIEW,
    normalize_params=False,
    schema_aliases=("file_ops",),
    allowed_params=_FILE_OPS_DECORATOR_ALLOWED_PARAMS,
)
async def _file_ops_public(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    requested_action, normalized_action = normalize_file_ops_action(params.get("action"))
    if requested_action is None or normalized_action is None:
        return validation_error_payload(
            message="file_ops requires a non-empty action.",
            detail={
                "field": "action",
                "expected": list(FILE_OPS_VISIBLE_ACTIONS),
            },
            hint="Example: file_ops(action='read', path='/workspace/app.py')",
        )

    if normalized_action not in _ACTION_HANDLER:
        return validation_error_payload(
            message=f"Unsupported file_ops action: {requested_action}.",
            detail={
                "field": "action",
                "provided": requested_action,
                "allowed_actions": list(FILE_OPS_VISIBLE_ACTIONS),
            },
        )

    dispatched_params, error = _build_dispatch_params(
        params=params,
        action=normalized_action,
    )
    if error is not None:
        return error
    assert dispatched_params is not None

    handler = _ACTION_HANDLER[normalized_action]
    return await handler(
        _apply_internal_defaults(action=normalized_action, forwarded=dispatched_params),
        context,
    )


async def file_ops(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Validate the compact action grammar, then dispatch through the shared filesystem contract."""
    started_at = start_timer()
    raw_params, context = resolve_handler_invocation(*args, **kwargs)
    response_view = FILE_OPS_DEFAULT_VIEW
    trace_id = extract_trace_id(raw_params, context)
    file_ops_warnings: list[str] = []

    requested_action, normalized_action = normalize_file_ops_action(raw_params.get("action"))
    if requested_action in FILE_OPS_READ_MODE_ACTION_ALIASES and isinstance(raw_params, dict):
        raw_params = dict(raw_params)
        raw_params.setdefault("mode", requested_action)
        raw_params["action"] = "read"
        file_ops_warnings.append(f"action->{requested_action}_read_mode")
    if requested_action is None or normalized_action is None:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message="file_ops requires a non-empty action.",
                    detail={
                        "field": "action",
                        "expected": list(FILE_OPS_VISIBLE_ACTIONS),
                    },
                    hint="Example: file_ops(action='read', path='/workspace/app.py')",
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)

    if normalized_action not in _ACTION_HANDLER:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=f"Unsupported file_ops action: {requested_action}.",
                    detail={
                        "field": "action",
                        "provided": requested_action,
                        "allowed_actions": list(FILE_OPS_VISIBLE_ACTIONS),
                    },
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)

    raw_params = _prune_non_mutating_inert_control_fields(
        params=raw_params,
        action=normalized_action,
    )

    raw_params, promotion_warnings = _promote_single_file_batch_edit(
        params=raw_params,
        action=normalized_action,
    )
    file_ops_warnings.extend(promotion_warnings)

    raw_validation_error = _validate_legacy_root_config_fields(
        params=raw_params,
        action=normalized_action,
    )
    if raw_validation_error is not None:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(raw_validation_error.get("error") or "file_ops validation failed"),
                    detail=dict(raw_validation_error.get("detail") or {}),
                    hint=str(raw_validation_error.get("hint") or "") or None,
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)

    pruned_params, prune_warnings, prune_error = _prune_foreign_action_fields(
        params=raw_params,
        action=normalized_action,
    )
    if prune_error is not None:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(prune_error.get("error") or "file_ops validation failed"),
                    detail=dict(prune_error.get("detail") or {}),
                    hint=str(prune_error.get("hint") or "") or None,
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)
    assert pruned_params is not None
    file_ops_warnings.extend(prune_warnings)

    raw_validation_error = _validate_public_action_fields(
        params=pruned_params,
        action=normalized_action,
    )
    if raw_validation_error is not None:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(raw_validation_error.get("error") or "file_ops validation failed"),
                    detail=dict(raw_validation_error.get("detail") or {}),
                    hint=str(raw_validation_error.get("hint") or "") or None,
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)

    try:
        prepared_params = normalize_common_params(pruned_params)
    except ValueError as error:
        return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
            _annotate_file_ops_envelope(
                validation_error_envelope(
                    started_at=started_at,
                    trace_id=trace_id,
                    message=str(error),
                    detail={
                        "field": "params",
                        "action": normalized_action,
                    },
                ),
                requested_action=requested_action,
                normalized_action=normalized_action,
            ),
            file_ops_warnings,
        ), response_view=response_view)

    return _finalize_public_file_ops_result(_merge_file_ops_meta_warnings(
        _annotate_file_ops_envelope(
            await _file_ops_public(prepared_params, context),
            requested_action=requested_action,
            normalized_action=normalized_action,
        ),
        file_ops_warnings,
    ), response_view=response_view)


__all__ = ["file_ops"]
