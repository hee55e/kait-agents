"""Explicit human/admin local-code consent; never inferred from Connect."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession
from kait_os_main.db_models.database import get_db
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service

router = APIRouter(prefix='/local-approvals')


class ApproveLocalMCP(BaseModel):
    model_config = ConfigDict(extra='forbid')
    review_id: str
    accept_code_execution: StrictBool


async def _config(owner, connector_id, db):
    from kait_os_main.services.connector_handlers.registry import connector_registry
    from kait_os_main.services.connector_handlers.mcp_handler import MCPConnectorHandler
    from kait_os_main.crud.user.crud_user_connector import get_connector
    row = await get_connector(db, owner, connector_id)
    if connector_registry.is_user_defined(connector_id):
        if row is None:
            raise HTTPException(404, 'Owned connector not found')
        config = await MCPConnectorHandler()._extract_user_defined_connector_config(db, owner, connector_id)
    else:
        config = connector_registry.get_config(connector_id)
    if not config or config.get('connector_type', 'mcp') != 'mcp':
        raise HTTPException(404, 'MCP connector not found')
    return await MCPConnectorHandler()._build_mcp_server_config(
        connector_id, config, user_id=owner, db=db, resolve_secrets=False,
    )


class LocalMCPDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    display_name: str
    server_config: dict


@router.post('/drafts')
async def create_draft(body: LocalMCPDraft, user=Depends(require_admin), db: AsyncSession=Depends(get_db)):
    from kait_os_main.services.connector_handlers.registry import connector_registry
    from kait_os_main.services.tools.local_mcp_approval import launch_contract
    from kait_os_main.crud.user.crud_user_connector import create_connector
    connector_id = connector_registry.generate_connector_id(body.display_name)
    try:
        service = get_local_mcp_approval_service()
        enabled = (await service.runtime_policy(user.user_id))['enabled']
        if enabled:
            from kait_os_main.core.mcp import normalize_mcp_server_config
            server_config = normalize_mcp_server_config(body.server_config)
            if server_config.get('transport') != 'stdio':
                raise ValueError('Local draft requires stdio')
        else:
            contract, _ = launch_contract(user.user_id, connector_id, body.server_config, create_key=True)
            server_config = contract['config']
        row = await create_connector(db, user.user_id, connector_id, 'mcp', body.display_name,
            config={'auth_type': 'none', 'server_config': server_config})
        row.status = 'pending'
        row.status_message = 'Execution enabled; register tools' if enabled else 'Local code execution approval required'
        await db.commit()
        return {'connector_id': connector_id, 'connector_instance_id': str(row.connector_instance_id),
                'status': 'pending', 'tool_count': 0,
                'local_execution': {'transport': 'stdio', 'approval_required': not enabled,
                                    'scope': 'installation_owner' if enabled else 'connector'}}
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


class RuntimePolicyConsent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    accept_code_execution: StrictBool


@router.get('/runtime-policy')
async def runtime_policy(user=Depends(require_admin)):
    return await get_local_mcp_approval_service().runtime_policy(user.user_id)


@router.put('/runtime-policy')
async def enable_runtime_policy(body: RuntimePolicyConsent, user=Depends(require_admin)):
    try:
        return await get_local_mcp_approval_service().set_runtime_policy(
            user.user_id, accept_code_execution=body.accept_code_execution)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete('/runtime-policy')
async def disable_runtime_policy(user=Depends(require_admin)):
    try:
        return await get_local_mcp_approval_service().revoke_runtime_policy(user.user_id)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get('/{connector_id}')
async def status(connector_id: str, user=Depends(require_admin)):
    return await get_local_mcp_approval_service().status(user.user_id, connector_id)


@router.post('/{connector_id}/preview')
async def preview(connector_id: str, user=Depends(require_admin), db: AsyncSession=Depends(get_db)):
    try:
        config = await _config(user.user_id, connector_id, db)
        # Persist a pending standard instance without executing discovery. Consent
        # must precede registration; generic config remains non-authoritative.
        from kait_os_main.crud.user.crud_user_connector import get_connector, create_connector
        row = await get_connector(db, user.user_id, connector_id)
        if row is None:
            row = await create_connector(db, user.user_id, connector_id, 'mcp', connector_id)
            row.status = 'pending'
            row.status_message = 'Local code execution approval required'
            await db.commit()
        return await get_local_mcp_approval_service().preview(user.user_id, connector_id, config)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/{connector_id}/approve')
async def approve(connector_id: str, body: ApproveLocalMCP, user=Depends(require_admin), db: AsyncSession=Depends(get_db)):
    try:
        config = await _config(user.user_id, connector_id, db)
        return await get_local_mcp_approval_service().approve(
            user.user_id, connector_id, body.review_id, config,
            accept_code_execution=body.accept_code_execution,
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete('/{connector_id}')
async def revoke(connector_id: str, user=Depends(require_admin)):
    result = await get_local_mcp_approval_service().revoke(user.user_id, connector_id)
    from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager
    await get_user_mcp_manager().close_server_process(str(user.user_id), connector_id)
    return result
