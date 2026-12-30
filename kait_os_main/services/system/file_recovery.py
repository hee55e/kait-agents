"""Server-owned wiring for the optional local file undo capability."""
from __future__ import annotations

import asyncio
import sys

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.filesystem.recovery import RECOVERY_ACTIONS, FileRecovery, RecoveryDeniedError, RecoveryRequest
from kait_os_main.core.interfaces.filesystem import FileSystemConfig, filesystem_policy_allows_path
from kait_os_main.core.permissions.capability_profile import PROFILE_CLOUD_STRICT, get_active_capability_profile


async def _read_policy(*, owner: str, ai: str) -> FileSystemConfig:
    """Re-resolve from authenticated identity, not the tool's ambient config or cached env.

    Project scopes replace the global ACL. A failed lookup never selects a wider fallback.
    The read transaction ends before we read, stage, encrypt or replace any file.
    """
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.system.category_filesystem_scope import resolve_execution_scope
    from kait_os_main.services.system.config_provider.runtime.filesystem import (
        _parse_verified_filesystem_config,
        load_filesystem_config,
    )

    async with AsyncSessionLocal(purpose='tool.policy_snapshot') as db:
        project = await resolve_execution_scope(db, owner, ai) if ai else None
        if project is not None:
            if project['user_id'] != owner or project['ai_instance_id'] != ai:
                raise RecoveryDeniedError('policy_owner')
            return _parse_verified_filesystem_config(project['filesystem_config'])
        return await load_filesystem_config({
            'db': db, 'user_id': owner, '_skip_category_filesystem_scope': True,
            '_strict_filesystem_policy_resolution': True,
        })


async def prepare_local_recovery(
    request: RecoveryRequest, *, context: dict, owner: str, ai: str,
) -> FileRecovery:
    if sys.platform != 'win32' or get_active_capability_profile().name == PROFILE_CLOUD_STRICT:
        raise RecoveryDeniedError('unsupported_backend')
    from kait_os_main.platforms.client.implementations import file_recovery as local
    from kait_os_main.platforms.client.implementations.local_filesystem import LocalFileSystem

    service = FileService.from_context(context)
    provider = service.fs
    if type(provider) is not LocalFileSystem:
        raise RecoveryDeniedError('unsupported_backend')
    # An explicit provider configuration is injected by server wiring (including
    # disposable test providers), never from handler context. The normal factory
    # supplies no such config; verify the live Owner policy independently then.
    config = provider.injected_policy
    if config is None:
        config = await _read_policy(owner=owner, ai=ai)
    action = RECOVERY_ACTIONS.get(request.action, 'overwrite')
    rule = config.dangerous_actions.get(action, 'allow')
    if (rule not in {'allow', 'ask'} or (action == 'read' and rule != 'allow')
            or (action != 'read' and config.read_only) or config.dangerous_actions.get('read') == 'deny'):
        raise RecoveryDeniedError('policy')
    await asyncio.to_thread(local.check_locations, request.paths)
    for path in request.paths:
        if not filesystem_policy_allows_path(path, config):
            raise RecoveryDeniedError('policy')
        # Even a fixed backend ACL does not bypass worktree/mount restrictions.
        for capability in (('read',) if action == 'read' else ('read', 'write')):
            if await service.admit_path(str(path), operation=capability) != path:
                raise RecoveryDeniedError('redirect')
        if action == 'delete':
            if await provider.admit_path(path, operation='delete') != path:
                raise RecoveryDeniedError('redirect')
            await provider.admit_recovery_discard(path)
    originals = await asyncio.to_thread(local.read_originals, request) if request.versions else {}

    async def perform(changes):
        # The worker owns a complete bounded operation even if its waiter is
        # cancelled. It never awaits inside the locked write-ahead section.
        try:
            return await asyncio.to_thread(local.perform, request, changes)
        except RecoveryDeniedError:
            raise
        except Exception:
            raise RecoveryDeniedError() from None

    return FileRecovery(request, originals, perform)
