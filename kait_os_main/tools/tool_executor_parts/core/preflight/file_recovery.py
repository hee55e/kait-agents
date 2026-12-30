"""The final dispatch gate for observed native filesystem effects, independent of HITL."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source
from kait_os_main.core.filesystem.recovery import (
    MAX_FILES,
    RECOVERY_ACTIONS,
    FileRecovery,
    RecoveryDeniedError,
    RecoveryRequest,
)
from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService
from kait_os_main.core.runtime import service_ports

from .external_input import restricted_observation
from .native_effects import protected_file_route

_DIRECT = {'write_file': 'write', 'edit_file': 'edit', 'create_directory': 'mkdir'}


def _deny(manual: dict, reason: str) -> None:
    raise service_ports.get_tool_permission_error_type()(
        tool_name=str(manual.get('name') or ''), permission_level=service_ports.get_permission_level_enum().DENY,
        reason=f'file_recovery.{reason}: use a local absolute path and the SHA from a fresh read, '
               'or overwrite=false for a new file. For undo use workspace_snapshot with the full original path set.',
    ) from None


def reject_indirect_file_effect(manual: dict, args: dict, context: dict) -> None:
    # Internal dependencies and dispatchers have no independent file approval.
    if protected_file_route(manual, args, seen=restricted_observation(context)):
        _deny(manual, 'indirect')


def _path(value: object) -> Path:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 1024:
        raise RecoveryDeniedError('path')
    path = Path(value)
    if (not path.is_absolute() or not path.name or value.startswith(('\\\\', '//'))
            or any(part in {'.', '..'} or part.endswith((' ', '.')) or ':' in part
                   or any(c in part for c in '\x00*?<>"|') for part in path.parts[1:])
            or path.is_reserved() or is_sensitive_upload_source(value)):
        raise RecoveryDeniedError('path')
    return path


def _request(subject: str, action: str, args: dict) -> RecoveryRequest:
    versions: tuple[str | None, ...] = ()
    receipt = None
    if action in RECOVERY_ACTIONS:
        paths = args.get('recovery_paths')
        if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_FILES:
            raise RecoveryDeniedError('paths')
        targets = tuple(sorted(map(_path, paths)))
        receipt = args.get('snapshot_id')
        if action == 'recovery_list':
            if receipt is not None:
                raise RecoveryDeniedError('list_id')
        elif not isinstance(receipt, str) or not re.fullmatch('[a-f0-9]{32}', receipt):
            raise RecoveryDeniedError('id')
    elif action in {'write', 'edit', 'batch_edit'}:
        entries = args.get('files') if action == 'batch_edit' else [args]
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_FILES or not all(isinstance(i, dict) for i in entries):
            raise RecoveryDeniedError('entries')
        targets = tuple(_path(i.get('path')) for i in entries)
        versions = tuple(i.get('expected_file_sha256') for i in entries)
        if action == 'write' and args.get('overwrite') is False:
            if versions != (None,):
                raise RecoveryDeniedError('conflicting_create')
        elif not all(isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) for v in versions):
            raise RecoveryDeniedError('version_required')
    else:
        raise RecoveryDeniedError('unsupported')
    if len(set(targets)) != len(targets):
        raise RecoveryDeniedError('duplicate')
    return RecoveryRequest(subject, action, targets, versions, receipt)


async def prepare_file_dispatch(executor, manual: dict, args: dict, context: dict) -> tuple[dict, FileRecovery | None]:
    route = protected_file_route(manual, args, seen=restricted_observation(context))
    if not route:
        return args, None
    if route == 'unsupported':
        _deny(manual, 'unsupported_route')
    action = _DIRECT.get(route, str(args.get('action') or '').strip().lower())
    # mkdir is additive only (no replacement, deletion or inherited file grant).
    if action == 'mkdir' and route in {'create_directory', 'file_ops'}:
        return args, None
    if route not in {'file_ops', 'write_file', 'edit_file', 'workspace_snapshot'}:
        _deny(manual, 'unsupported_operation')
    if (route == 'workspace_snapshot') != (action in RECOVERY_ACTIONS):
        _deny(manual, 'unsupported_snapshot')
    owner = executor._authenticated_owner_user_id()
    if not owner or context.get('user_id') != owner:
        _deny(manual, 'owner_required')
    # Freeze the approved arguments before the first await, rather than passing a
    # mutable model dictionary to a handler after a potentially slow ACL lookup.
    args = deepcopy(args)
    if action != 'recovery_list' and not ApprovalPolicyService().is_active_exact_action_approved(route, args, context):
        _deny(manual, 'approval_required')
    try:
        from kait_os_main.services.system.file_recovery import prepare_local_recovery

        worker = executor._worker_contract_from_context(context)
        ai = str(executor.ai_instance_id or '')
        subject = json.dumps([owner, ai, str(executor.session_id or ''), str(worker.worker_id if worker else '')])
        request = _request(subject, action, args)
        recovery = await prepare_local_recovery(request, context=context, owner=owner, ai=ai)
    except RecoveryDeniedError as exc:
        _deny(manual, str(exc).removeprefix('file_recovery.'))
    except Exception:
        _deny(manual, 'unavailable')
    return args, recovery
