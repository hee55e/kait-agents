"""Owner consent for exact local stdio launches on a server-profile installation.

This is NOT a tool permission override. Every acquisition consults durable consent;
connector metadata and tool arguments cannot manufacture approval. The local key
is never returned, stored in the shared DB, or transmitted to workers.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
from kait_os_main.db_models.local_mcp_approval import LocalMCPApproval

# Reserved policy identity, never a connector ID or a user-defined catalog leaf.
RUNTIME_POLICY_ID = ':installation-runtime-policy:'
RUNTIME_SCOPE = 'installation_owner'

RISK_WARNING = ('This runs local code with the KAIT operating-system account privileges. '
                'Review the complete executable, arguments, environment policy and working directory. '
                'Approve only code you trust. Tool permissions remain separate. Cancel to run nothing.')


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _installation_key(*, create=False):
    # Same OS account/local install shares this with local ARQ workers. A remote
    # worker sharing only the DB cannot validate the HMAC. Never auto-provision
    # during execution: only an authenticated preview may provision this key.
    path = Path.home() / '.kait' / 'runtime' / ('local-mcp-consent.dpapi' if os.name == 'nt' else 'local-mcp-consent.key')
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, 'wb') as stream:
                raw = secrets.token_bytes(32)
                if os.name == 'nt':
                    import win32crypt
                    raw = win32crypt.CryptProtectData(raw, 'KAIT local MCP consent', None, None, None, 0)
                stream.write(raw)
    key = path.read_bytes()
    if os.name == 'nt':
        import win32crypt
        key = win32crypt.CryptUnprotectData(key, None, None, None, 0)[1]
    elif path.stat().st_mode & 0o077:
        raise ValueError('Local MCP installation key must be private to its OS owner')
    if len(key) != 32:
        raise ValueError('Invalid local MCP installation key')
    return key


def _host_binding(key):
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography') as reg:
            machine = winreg.QueryValueEx(reg, 'MachineGuid')[0]
        # SID is OS-issued; no caller-supplied env identity.
        import win32api
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
        try:
            sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
        finally:
            token.Close()
    else:
        machine = Path('/etc/machine-id').read_text().strip()
        sid = str(os.getuid())
    return {
        'installation_id': hashlib.sha256(key).hexdigest(),
        'machine_account_id': hashlib.sha256((machine + '\0' + sid).encode()).hexdigest(),
        'device_label': platform.node(),
        'runtime_root': str(Path(__file__).resolve().parents[3]),
    }


def launch_contract(user_id, connector_id, config, *, create_key=False):
    if get_active_capability_profile().name != 'server':
        raise ValueError('Approved local MCP requires server profile; strict cloud is never admitted')
    value = normalize_mcp_server_config(config)
    if value.get('transport') != 'stdio':
        raise ValueError('Local approval requires stdio')
    command = Path(value['command'])
    if not command.is_absolute() or not command.is_file():
        raise ValueError('Local approval requires an installed absolute executable path')
    if command.suffix.lower() in {'.cmd', '.bat', '.ps1', '.sh'}:
        raise ValueError('Approve a direct executable, not an implicit shell wrapper')
    # Approve explicit env policy; ambient environment would allow credentials or
    # interpreter injection to change the approved launch without review.
    if value.get('inherit_env', True) or not value.get('isolate_working_directory', False):
        raise ValueError('Approved local MCP requires inherit_env=false and isolate_working_directory=true')
    if value.get('env') or value.get('connector_owned_env_keys'):
        raise ValueError('Local MCP approval currently supports baseline-only environment; credential env needs a separate reviewed secret-reference contract')
    # Remote-only headers have no execution meaning for stdio (converter adds a
    # token placeholder even to credentialless local definitions).
    value.pop('headers', None)
    args = value.get('args', [])
    executable_name = command.stem.lower()
    if executable_name.startswith(('python', 'pypy')):
        if args[:3] != ['-I', '-S', '-c'] or len(args) != 4:
            raise ValueError('Python approval requires isolated inline code (-I -S -c); mutable scripts/modules are unsupported')
    elif executable_name in {'node', 'nodejs', 'uv', 'uvx', 'npx', 'npm', 'py', 'powershell', 'pwsh', 'cmd', 'bash', 'sh', 'wscript', 'cscript'}:
        raise ValueError('Interpreter/package launcher needs a separately pinned code contract')
    key = _installation_key(create=create_key)
    from kait_os_main.tools.handlers.mcp.user_mcp_handler import _build_stdio_parent_env
    import sys
    effective_env = _build_stdio_parent_env(inherit_env=False, platform=sys.platform)
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '_', str(connector_id)).strip('._-')
    if not safe_name:
        raise ValueError('Invalid connector identity')
    cwd = str(Path.home() / '.kait' / 'runtime' / 'mcp' / safe_name)
    with command.open('rb') as executable:
        executable_hash = hashlib.file_digest(executable, 'sha256').hexdigest()
    contract = {
        'version': 1, 'owner_id': str(user_id), 'connector_id': connector_id,
        'command': str(command), 'args': value.get('args', []), 'cwd': cwd,
        'executable_sha256': executable_hash,
        'environment': {'inherit_env': False, 'policy': 'KAIT launch baseline only',
                        'keys': sorted(effective_env),
                        'baseline_digest': hmac.new(key, _canonical(effective_env).encode(), hashlib.sha256).hexdigest()}, 
        'host': _host_binding(key), 'config': value,
    }
    return contract, key


class LocalMCPApprovalService:
    def __init__(self, factory=None):
        if factory is None:
            from kait_os_main.db_models.database import AsyncSessionLocal
            factory = AsyncSessionLocal
        self.factory = factory

    async def _admin(self, db, owner):
        from uuid import UUID
        from kait_os_main.db_models.user import User
        user = await db.get(User, UUID(str(owner)))
        if user is None or not user.is_active or not user.is_admin:
            raise ValueError('An active installation administrator is required')

    async def _runtime_contract(self, db, owner, *, create_key=False):
        if get_active_capability_profile().name != 'server':
            raise ValueError('Installation policy requires server profile; strict cloud is denied')
        await self._admin(db, owner)
        key = _installation_key(create=create_key)
        return {'version': 1, 'scope': RUNTIME_SCOPE, 'owner_id': str(owner),
                'host': _host_binding(key)}, key

    async def runtime_policy(self, owner):
        result = {'enabled': False, 'supported': get_active_capability_profile().name == 'server',
                  'scope': RUNTIME_SCOPE, 'risk_warning': RISK_WARNING}
        try:
            async with self.factory() as db:
                row = await db.get(LocalMCPApproval, (str(owner), RUNTIME_POLICY_ID))
                if row is None:
                    return result
                contract, key = await self._runtime_contract(db, owner)
                result['host'] = {'device_label': contract['host']['device_label']}
                result['enabled'] = self._valid_runtime(row, contract, key)
        except (ValueError, OSError):
            pass
        return result

    @classmethod
    def _valid_runtime(cls, row, contract, key):
        return bool(row is not None and row.status == 'approved' and row.contract == contract
                    and hmac.compare_digest(row.proof, cls._proof(key, contract, row.review_id)))

    async def set_runtime_policy(self, owner, *, accept_code_execution):
        if accept_code_execution is not True:
            raise ValueError('Explicit code-execution consent is required')
        async with self.factory() as db:
            contract, key = await self._runtime_contract(db, owner, create_key=True)
            row = await db.get(LocalMCPApproval, (str(owner), RUNTIME_POLICY_ID))
            if row is None:
                row = LocalMCPApproval(user_id=str(owner), connector_id=RUNTIME_POLICY_ID)
                db.add(row)
            row.review_id, row.status = str(uuid4()), 'approved'
            row.contract = contract
            row.proof = self._proof(key, contract, row.review_id)
            # Zero is an explicit non-expiring installation policy sentinel;
            # exact per-connector reviews retain their existing expiry semantics.
            row.expires_at = 0
            await db.commit()
        return await self.runtime_policy(owner)

    async def revoke_runtime_policy(self, owner):
        async with self.factory() as db:
            await self._admin(db, owner)
            await db.execute(update(LocalMCPApproval).where(
                LocalMCPApproval.user_id == str(owner),
                LocalMCPApproval.connector_id == RUNTIME_POLICY_ID,
            ).values(status='revoked'))
            await db.commit()
        return await self.runtime_policy(owner)

    async def _authorize_runtime(self, owner, connector_id, config):
        from uuid import UUID
        from kait_os_main.db_models.user_connector import UserConnector
        async with self.factory() as db:
            row = await db.get(LocalMCPApproval, (str(owner), RUNTIME_POLICY_ID))
            if row is None:
                return None  # separately reviewed exact-launch compatibility
            contract, key = await self._runtime_contract(db, owner)
            if not self._valid_runtime(row, contract, key):
                raise ValueError('Installation runtime policy is revoked or not valid on this host')
            instance = (await db.execute(select(UserConnector).where(
                UserConnector.user_id == UUID(str(owner)), UserConnector.connector_id == connector_id,
            ))).scalar_one_or_none()
            if instance is not None and instance.status in {'disabled', 'disconnected', 'revoked'}:
                raise ValueError('Connector is disabled')
            from kait_os_main.services.connector_handlers.registry import connector_registry
            from kait_os_main.services.connector_auth_runtime import get_connector_availability
            definition = connector_registry.get_config_safe(connector_id)
            if definition and not get_connector_availability(definition).selectable:
                raise ValueError('Connector availability does not permit local registration')
            canonical = await resolve_local_connector_config(db, UUID(str(owner)), connector_id, resolve_secrets=True)
            if canonical is None:
                raise ValueError('Canonical local MCP connector is required')
            requested = normalize_mcp_server_config(config)
            template = await resolve_local_connector_config(db, UUID(str(owner)), connector_id)
            # Accept only the two actual producer forms: canonical stored template
            # or canonical resolved discovery config. Never normalize away caller env.
            for value in (canonical, template, requested):
                value.pop('headers', None)  # HTTP-only; unused by stdio execution
            if requested != canonical and requested != template:
                raise ValueError('Requested local launch differs from canonical connector configuration')
            revision = {'config': canonical, 'instance': str(instance.connector_instance_id) if instance else None}
            return row.review_id + ':' + hmac.new(key, _canonical(revision).encode(), hashlib.sha256).hexdigest()

    async def _contract(self, owner, connector_id, config, *, create_key=False):
        from uuid import UUID
        from kait_os_main.db_models.user_connector import UserConnector
        async with self.factory() as db:
            instance = (await db.execute(select(UserConnector).where(
                UserConnector.user_id == UUID(str(owner)), UserConnector.connector_id == connector_id,
            ))).scalar_one_or_none()
            instance_id = str(instance.connector_instance_id) if instance else None
            stored_config = dict(instance.config or {}) if instance else {}
        if instance_id is None:
            raise ValueError('Owned connector instance is required before local approval')
        contract, key = launch_contract(owner, connector_id, config, create_key=create_key)
        contract['connector_instance_id'] = str(instance_id)
        contract['connector_config_digest'] = hmac.new(key, _canonical(stored_config).encode(), hashlib.sha256).hexdigest()
        return contract, key

    @staticmethod
    def _proof(key, contract, review_id):
        return hmac.new(key, (_canonical(contract) + review_id).encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _view(row):
        if row is None:
            return {'status': 'not_approved', 'risk_warning': RISK_WARNING}
        status = 'expired' if row.status in {'pending', 'approved'} and row.expires_at <= time.time() else row.status
        return {'status': status, 'review_id': row.review_id, 'contract': row.contract,
                'expires_at': row.expires_at, 'risk_warning': RISK_WARNING}

    async def status(self, owner, connector_id):
        async with self.factory() as db:
            return self._view(await db.get(LocalMCPApproval, (str(owner), connector_id)))

    async def preview(self, owner, connector_id, config):
        if connector_id == RUNTIME_POLICY_ID:
            raise ValueError('Reserved installation policy identity')
        contract, key = await self._contract(owner, connector_id, config, create_key=True)
        review_id = str(uuid4())
        async with self.factory() as db:
            row = await db.get(LocalMCPApproval, (str(owner), connector_id))
            if row is None:
                row = LocalMCPApproval(user_id=str(owner), connector_id=connector_id)
                db.add(row)
            row.review_id, row.status = review_id, 'pending'
            row.contract, row.proof = contract, self._proof(key, contract, review_id)
            row.expires_at = int(time.time()) + 900
            await db.commit()
            return self._view(row)

    async def approve(self, owner, connector_id, review_id, config, *, accept_code_execution):
        if connector_id == RUNTIME_POLICY_ID:
            raise ValueError('Reserved installation policy identity')
        if accept_code_execution is not True:
            raise ValueError('Explicit code-execution consent is required')
        contract, key = await self._contract(owner, connector_id, config)
        async with self.factory() as db:
            row = await db.get(LocalMCPApproval, (str(owner), connector_id))
            if (row is None or row.review_id != review_id or row.status != 'pending'
                    or row.expires_at <= time.time() or row.contract != contract
                    or not hmac.compare_digest(row.proof, self._proof(key, contract, review_id))):
                raise ValueError('Review expired or launch changed; preview again')
            result = await db.execute(update(LocalMCPApproval).where(
                LocalMCPApproval.user_id == str(owner), LocalMCPApproval.connector_id == connector_id,
                LocalMCPApproval.review_id == review_id, LocalMCPApproval.status == 'pending',
            ).values(status='approved', expires_at=int(time.time()) + 30 * 86400))
            if result.rowcount != 1:
                raise ValueError('Review changed concurrently')
            await db.commit()
        return await self.status(owner, connector_id)

    async def revoke(self, owner, connector_id):
        async with self.factory() as db:
            await db.execute(update(LocalMCPApproval).where(
                LocalMCPApproval.user_id == str(owner), LocalMCPApproval.connector_id == connector_id,
            ).values(status='revoked'))
            await db.commit()
        return await self.status(owner, connector_id)

    async def authorize(self, owner, connector_id, config):
        try:
            if connector_id == RUNTIME_POLICY_ID:
                raise ValueError('Reserved installation policy identity is not a connector')
            revision = await self._authorize_runtime(owner, connector_id, config)
            if revision is not None:
                return revision
            contract, key = await self._contract(owner, connector_id, config)
            async with self.factory() as db:
                row = await db.get(LocalMCPApproval, (str(owner), connector_id))
                if (row is None or row.status != 'approved' or row.expires_at <= time.time()
                        or row.contract != contract
                        or not hmac.compare_digest(row.proof, self._proof(key, contract, row.review_id))):
                    raise ValueError('Exact local MCP launch has no current Owner approval')
                return row.review_id
        except (OSError, ValueError) as exc:
            raise ValueError('Local MCP approval denied: ' + str(exc)) from exc


def get_local_mcp_approval_service():
    return LocalMCPApprovalService()


async def resolve_local_connector_config(db, owner, connector_id, *, resolve_secrets=False):
    """Resolve the normal connector owner; None means this is not server-local stdio."""
    if get_active_capability_profile().name != 'server':
        return None
    from kait_os_main.services.connector_handlers.registry import connector_registry
    from kait_os_main.services.connector_handlers.mcp_handler import MCPConnectorHandler
    handler = MCPConnectorHandler()
    if connector_id == RUNTIME_POLICY_ID:
        raise ValueError('Reserved installation policy identity')
    if connector_registry.is_user_defined(connector_id):
        from kait_os_main.crud.user.crud_user_connector import get_connector
        instance = await get_connector(db, owner, connector_id)
        if instance is None or not isinstance((instance.config or {}).get('server_config'), dict):
            raise ValueError('Authoritative owned connector configuration is required')
        config = await handler._extract_user_defined_connector_config(db, owner, connector_id)
    else:
        config = connector_registry.get_config_safe(connector_id) or {}
    raw = config.get('mcp_server_config') or {}
    if config.get('connector_type') != 'mcp' or not (raw.get('transport') == 'stdio' or raw.get('command')):
        return None
    from copy import deepcopy
    config = deepcopy(config)
    defaults = await handler._prepare_connector_env_defaults(connector_id, user_id=owner, db=db)
    if defaults:
        raw = config['mcp_server_config']
        raw['env'] = {**defaults, **(raw.get('env') or {})}
    # Do not run interactive auth while resolving authority.
    return await handler._build_mcp_server_config(connector_id, config, user_id=owner, db=db, resolve_secrets=resolve_secrets)


async def project_local_connector(detail, db, owner, connector_id):
    """Project verified approval separately from successful tool registration; never launch."""
    from kait_os_main.services.connector_handlers.registry import connector_registry
    from kait_os_main.services.connector_auth_runtime import get_connector_availability
    definition = connector_registry.get_config_safe(connector_id) or {}
    if definition and get_connector_availability(definition).status == 'backend_only':
        detail.update(is_connected=False, is_ready=False, status='backend_only',
                      status_message='Internal execution backend; use its public KAIT tool instead of registering raw MCP tools',
                      local_execution={'transport': 'stdio', 'approval_required': False, 'scope': 'internal'})
        return detail
    try:
        config = await resolve_local_connector_config(db, owner, connector_id)
    except (ValueError, OSError) as exc:
        policy = await get_local_mcp_approval_service().runtime_policy(owner)
        detail.update(is_connected=False, is_ready=False, status='invalid_config', status_message=str(exc),
                      local_execution={'transport': 'stdio', 'approval_required': not policy['enabled'],
                                       'scope': RUNTIME_SCOPE, 'approval_status': 'installation_enabled' if policy['enabled'] else 'not_approved'})
        return detail
    if config is None:
        return detail
    from kait_os_main.crud.user.crud_user_connector import get_connector
    row = await get_connector(db, owner, connector_id)
    service = get_local_mcp_approval_service()
    approved = False
    approval_status = 'not_approved'
    try:
        await service.authorize(owner, connector_id, config)
        approved = True
        approval_status = 'installation_enabled' if (await service.runtime_policy(owner))['enabled'] else 'approved'
    except (ValueError, OSError):
        approval_status = 'changed'
    auth_required = definition.get('auth_type', 'none') != 'none'
    auth_ready = not auth_required or await connector_registry.is_connected(db, owner, connector_id)
    connected = approved and auth_ready and row is not None and row.status == 'connected'
    ready = approved and auth_ready and not (row is not None and row.status in {'error', 'expired'})
    detail.update(local_execution={'transport':'stdio', 'approval_required':not approved, 'approval_status':approval_status,
                                   'scope': RUNTIME_SCOPE if approval_status == 'installation_enabled' else 'connector'}, 
                  is_connected=connected, is_ready=ready, status='connected' if connected else 'pending')
    detail['status_message'] = ('MCP tools registered; task execution is verified separately' if connected
                                else 'Complete connector account authentication' if approved and not auth_ready
                                else (row.status_message if row is not None and row.status in {'error', 'expired'} and row.status_message else 'Execution approved; register tools') if approved
                                else 'Local code execution approval required')
    readiness = dict(detail.get('readiness') or {})
    checks = dict(readiness.get('checks') or {})
    checks.update(runtime='passed' if approved else 'not_checked', tools='passed' if connected else 'not_checked', provider='not_checked')
    readiness.update(ready=connected, stage='ready' if connected else 'configuration', checks=checks)
    detail['readiness'] = readiness
    return detail
