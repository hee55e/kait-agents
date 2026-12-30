"""L2 owner of direct-tool consent, distinct from tool/product transactions."""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import parse_qsl, unquote, urlsplit
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError

from kait_os_main.db_models.direct_tool_approval import DirectToolApproval
from kait_os_main.tools.tool_executor_parts.core.runtime.direct_tool_approval import canonical, digest

EXPIRES_SECONDS = 24 * 3600
RETENTION_SECONDS = 30 * 86400
_TERMINAL = ('completed', 'failed', 'rejected', 'cancelled', 'expired')
_SECRET_KEY = re.compile(r'(^|_)(password|passwd|secret|api_?key|access_?token|refresh_?token|id_?token|auth_?token|authorization|credential|private_?key|cookie|token)(s|$|_)', re.I)
_ENV_REFERENCE_KEY = 'api_key_env'
_ENV_REFERENCE_VALUE = re.compile(r'[A-Z][A-Z0-9_]{0,127}')
_SECRET_TEXT = re.compile(r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|\b(?:set-cookie|cookie)\s*:', re.I)
_URL = re.compile(r'https?://[^\s<>"\']+', re.I)
_CREDENTIAL_QUERY = {'key', 'sig', 'signature', 'token', 'password', 'secret', 'apikey', 'accesstoken', 'refreshtoken', 'idtoken', 'credential', 'xamzcredential', 'xamzsignature', 'xamzsecuritytoken', 'xgoogcredential', 'xgoogsignature'}


def ensure_no_credential_values(value: Any) -> None:
    """Reject recognizable credentials; never rewrite executable approved inputs.

    Free text cannot be proven secret-free. This complements schema restrictions
    and the dedicated secret-store boundary, and applies to results/snapshots too.
    """
    from kait_os_main.utils.logger import redact_sensitive_text

    def reject():
        raise ValueError('Credential values must use the existing secret store, not approval records')

    if isinstance(value, dict):
        for key, child in value.items():
            normalized = re.sub(r'(?<=[a-z])(?=[A-Z])', '_', str(key)).replace('-', '_')
            if normalized == _ENV_REFERENCE_KEY:
                # A secret-store *name*, never a credential value. Accept only a
                # canonical env name so a key cannot be smuggled through this field.
                if child in (None, ''):
                    continue
                if not isinstance(child, str) or not _ENV_REFERENCE_VALUE.fullmatch(child):
                    reject()
                continue
            if _SECRET_KEY.search(normalized) and child not in (None, ''):
                reject()
            ensure_no_credential_values(child)
    elif isinstance(value, list):
        for child in value:
            ensure_no_credential_values(child)
    elif isinstance(value, str):
        text = unquote(unquote(value))
        if _SECRET_TEXT.search(text) or redact_sensitive_text(text) != text:
            reject()
        for match in _URL.finditer(text):
            try:
                parsed = urlsplit(match.group())
                if parsed.username is not None or parsed.password is not None:
                    reject()
                for key, child in parse_qsl(parsed.query) + parse_qsl(parsed.fragment):
                    normalized = re.sub(r'[^a-z0-9]', '', key.lower())
                    if child and (normalized in _CREDENTIAL_QUERY or normalized.endswith(('token', 'secret', 'signature', 'credential'))):
                        reject()
            except ValueError:
                reject()


class ApprovalConflict(Exception):
    pass


class ApprovalNotFound(Exception):
    pass


def validate_request(args: dict) -> dict:
    value = canonical(args)
    action = value.get('action')
    if action not in {'handshake', 'catalog', 'provision', 'plan', 'apply', 'test'}:
        raise ValueError('Unsupported direct approval action')
    plan_guards = {'plan_id', 'plan_version', 'plan_digest'}
    if action == 'plan':
        spec = value.get('spec')
        processor = spec.get('processor') if isinstance(spec, dict) else None
        siwc = isinstance(processor, dict) and (
            processor.get('provider') == 'openai-siwc' or 'siwc_account_id' in processor)
        custom = (isinstance(processor, dict) and processor.get('provider') == 'custom'
                  and isinstance(processor.get('custom_connection'), dict))
        if value.get('operation') != 'create' or not (siwc or custom):
            raise ValueError('Direct approval planning is limited to SIWC or custom creation')
    elif action == 'apply' and set(value) != {'action'} | plan_guards:
        raise ValueError('Direct approval apply requires exactly the persisted plan guards')
    elif action == 'test' and (not plan_guards <= value.keys() or value.get('target_scope') != 'self'
                               or {'target_ai_id', 'processor_id'} & value.keys()):
        raise ValueError('Direct approval test requires an applied SIWC receipt and no target identifiers')
    if action == 'provision' and (value.get('operation') != 'create' or value.get('target_scope', 'self') != 'self'):
        raise ValueError('Direct approval permits only self-scoped creation')
    ensure_no_credential_values(value)
    return value


def _uuid(value) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _project(row: DirectToolApproval) -> dict:
    result = {column.name: getattr(row, column.name) for column in DirectToolApproval.__table__.columns}
    for key in ('request_id', 'user_id', 'claim_id'):
        if result[key] is not None:
            result[key] = str(result[key])
    return canonical(result)


class DirectToolApprovalStore:
    def __init__(self, factory=None, *, clock=time.time):
        if factory is None:
            from kait_os_main.db_models.database import AsyncSessionLocal
            factory = AsyncSessionLocal
        self.factory = factory
        self.clock = clock

    async def _housekeeping(self, db, owner: UUID) -> None:
        now = int(self.clock())
        due = await db.scalar(select(DirectToolApproval.request_id).where(
            DirectToolApproval.user_id == owner,
            or_(and_(DirectToolApproval.status.in_(('pending', 'approved')), DirectToolApproval.expires_at <= now),
                and_(DirectToolApproval.status.in_(_TERMINAL), DirectToolApproval.completed_at <= now - RETENTION_SECONDS)),
        ).limit(1))
        if due is None:
            return  # Ordinary reads must not compete for SQLite's sole writer.
        await db.execute(update(DirectToolApproval).where(
            DirectToolApproval.user_id == owner,
            DirectToolApproval.status.in_(('pending', 'approved')),
            DirectToolApproval.expires_at <= now,
        ).values(status='expired', version=DirectToolApproval.version + 1, completed_at=DirectToolApproval.expires_at))
        await db.execute(delete(DirectToolApproval).where(
            DirectToolApproval.user_id == owner, DirectToolApproval.status.in_(_TERMINAL),
            DirectToolApproval.completed_at <= now - RETENTION_SECONDS,
        ))

    async def sweep(self, *, batch_size: int = 250) -> dict:
        """Bounded global retention, independent of whether an owner is active."""
        limit = max(1, min(int(batch_size), 1000))
        now = int(self.clock())
        model = DirectToolApproval
        async with self.factory() as db:
            expired_ids = select(model.request_id).where(
                model.status.in_(('pending', 'approved')), model.expires_at <= now,
            ).order_by(model.expires_at, model.request_id).limit(limit)
            expired = await db.execute(update(model).where(
                model.request_id.in_(expired_ids), model.status.in_(('pending', 'approved')),
                model.expires_at <= now,
            ).values(status='expired', version=model.version + 1, completed_at=model.expires_at))
            terminal_ids = select(model.request_id).where(
                model.status.in_(_TERMINAL), model.completed_at <= now - RETENTION_SECONDS,
            ).order_by(model.completed_at, model.request_id).limit(limit)
            deleted = await db.execute(delete(model).where(
                model.request_id.in_(terminal_ids), model.status.in_(_TERMINAL),
                model.completed_at <= now - RETENTION_SECONDS,
            ))
            await db.commit()
            return {'expired': expired.rowcount, 'deleted': deleted.rowcount, 'batch_size': limit}

    async def _read(self, db, owner, request_id) -> DirectToolApproval:
        row = (await db.execute(select(DirectToolApproval).where(
            DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.request_id == _uuid(request_id),
        ).execution_options(populate_existing=True))).scalar_one_or_none()
        if row is None:
            raise ApprovalNotFound('Approval request not found')
        return row

    async def get(self, owner, request_id) -> dict:
        async with self.factory() as db:
            await self._housekeeping(db, _uuid(owner))
            await db.commit()
            return _project(await self._read(db, owner, request_id))

    async def list(self, owner, *, retry_key: str | None = None) -> list[dict]:
        async with self.factory() as db:
            await self._housekeeping(db, _uuid(owner))
            await db.commit()
            query = select(DirectToolApproval).where(DirectToolApproval.user_id == _uuid(owner))
            if retry_key is not None:
                query = query.where(DirectToolApproval.retry_key == retry_key)
            rows = (await db.execute(query.order_by(DirectToolApproval.created_at.desc(), DirectToolApproval.request_id).limit(100))).scalars()
            return [_project(row) for row in rows]

    async def find_retry(self, owner, retry_key: str, raw_args: dict) -> dict | None:
        raw = validate_request(raw_args)
        if not isinstance(retry_key, str) or not 1 <= len(retry_key) <= 160:
            raise ValueError('approval_retry_key must contain 1 to 160 characters')
        ensure_no_credential_values(retry_key)
        async with self.factory() as db:
            await self._housekeeping(db, _uuid(owner))
            await db.commit()
            row = (await db.execute(select(DirectToolApproval).where(
                DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.retry_key == retry_key,
            ))).scalar_one_or_none()
            if row is not None and row.request_digest != digest(raw):
                raise ApprovalConflict('Retry key is bound to different arguments')
            return _project(row) if row is not None else None

    async def record_pending(self, owner, retry_key: str, raw_args: dict, observed: dict) -> dict:
        raw = validate_request(raw_args)
        observed = canonical(observed)
        ensure_no_credential_values(observed)
        prepared = validate_request(observed['prepared_args'])
        if observed.get('tool_name') != 'ai_manager' or not observed.get('reason'):
            raise ValueError('A normal policy interrupt is required')
        existing = await self.find_retry(owner, retry_key, raw)
        if existing is not None:
            return existing
        now = int(self.clock())
        request_id = uuid4()
        async with self.factory() as db:
            db.add(DirectToolApproval(
                request_id=request_id, user_id=_uuid(owner), retry_key=retry_key,
                request_digest=digest(raw), tool_name='ai_manager', profile_name='client_local',
                raw_args=raw, prepared_args=prepared, prepared_fingerprint=observed['prepared_fingerprint'],
                schema_digest=observed['schema_digest'], policy_snapshot=observed['policy_snapshot'],
                reason=observed['reason'], risk_level=observed['risk_level'],
                status='pending', version=1, created_at=now, expires_at=now + EXPIRES_SECONDS,
            ))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                winner = await self.find_retry(owner, retry_key, raw)
                if winner is not None:
                    return winner
                raise
        return await self.get(owner, request_id)

    async def decide(self, owner, request_id, version: int, decision: str) -> dict:
        if decision not in {'approve', 'reject'}:
            raise ValueError('Expected approve or reject')
        current = await self.get(owner, request_id)
        if current['decision'] == decision:
            return current  # Decision receipt replay only, never dispatch.
        if current['status'] != 'pending' or current['version'] != version:
            raise ApprovalConflict('Approval decision is stale or already resolved')
        now = int(self.clock())
        values = dict(status='approved' if decision == 'approve' else 'rejected', decision=decision,
                      version=DirectToolApproval.version + 1, decided_at=now)
        if decision == 'reject':
            values['completed_at'] = now
        async with self.factory() as db:
            changed = await db.execute(update(DirectToolApproval).where(
                DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.request_id == _uuid(request_id),
                DirectToolApproval.version == version, DirectToolApproval.status == 'pending',
                DirectToolApproval.expires_at > now,
            ).values(**values))
            await db.commit()
        result = await self.get(owner, request_id)
        if not changed.rowcount and result['decision'] != decision:
            raise ApprovalConflict('Concurrent decision conflict')
        return result

    async def cancel(self, owner, request_id, version: int) -> dict:
        current = await self.get(owner, request_id)
        if current['status'] == 'cancelled':
            return current
        now = int(self.clock())
        async with self.factory() as db:
            result = await db.execute(update(DirectToolApproval).where(
                DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.request_id == _uuid(request_id),
                DirectToolApproval.version == version, DirectToolApproval.status.in_(('pending', 'approved')),
            ).values(status='cancelled', version=DirectToolApproval.version + 1, completed_at=now))
            await db.commit()
        if not result.rowcount:
            raise ApprovalConflict('Request cannot be cancelled after dispatch or resolution')
        return await self.get(owner, request_id)

    async def claim(self, owner, request_id, version: int) -> dict:
        await self.get(owner, request_id)  # Owner lookup and expiry before atomic write.
        now = int(self.clock())
        async with self.factory() as db:
            result = await db.execute(update(DirectToolApproval).where(
                DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.request_id == _uuid(request_id),
                DirectToolApproval.version == version, DirectToolApproval.status == 'approved',
                DirectToolApproval.decision == 'approve', DirectToolApproval.expires_at > now,
            ).values(status='dispatching', version=DirectToolApproval.version + 1, claim_id=uuid4(), claimed_at=now))
            await db.commit()
        if result.rowcount != 1:
            raise ApprovalConflict('Request is not claimable; inspect its saved status, do not retry the effect')
        return await self.get(owner, request_id)

    async def finish(self, owner, request_id, claim_id, response: dict, *, held: bool = False) -> dict:
        await self.get(owner, request_id)
        response = canonical(response)
        try:
            ensure_no_credential_values(response)
        except ValueError:
            held = True
            response = {'success': False, 'output': {'status': 'inspection_required',
                        'error': 'Result withheld because it may contain credential values; automatic retry is disabled.'}}
        status = 'held' if held else ('completed' if response.get('success') else 'failed')
        async with self.factory() as db:
            result = await db.execute(update(DirectToolApproval).where(
                DirectToolApproval.user_id == _uuid(owner), DirectToolApproval.request_id == _uuid(request_id),
                DirectToolApproval.claim_id == _uuid(claim_id), DirectToolApproval.status == 'dispatching',
            ).values(status=status, version=DirectToolApproval.version + 1, response=response,
                     completed_at=None if held else int(self.clock())))
            await db.commit()
        if result.rowcount != 1:
            raise ApprovalConflict('Execution result does not own the pending claim')
        return await self.get(owner, request_id)


def public_request(record: dict, *, summary: bool = False) -> dict:
    """Owner-visible review/result projection; locators are not bearer grants."""
    keys = ('request_id', 'retry_key', 'tool_name', 'raw_args', 'prepared_args', 'reason', 'risk_level',
            'status', 'version', 'decision', 'created_at', 'expires_at', 'claimed_at', 'completed_at', 'response')
    return {key: record[key] for key in keys if not summary or key not in {'raw_args', 'prepared_args', 'response'}}


def pending_response(record: dict) -> dict:
    if record['status'] == 'completed' and record['response'] is not None:
        return record['response']
    status = record['status']
    projected = ('pending_approval' if status in {'pending', 'approved'} else
                 'inspection_required' if status in {'dispatching', 'held'} else status)
    return {'success': False, 'output': {'status': projected, 'approval': public_request(record)}}


def require_local_profile() -> None:
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
    if get_active_capability_profile().name != 'client_local':
        raise ApprovalConflict('Direct approval execution is restricted to client_local')


async def submit_direct_request(*, store, owner, request: dict, db, execute) -> dict:
    """Normal executor first; persist a real interrupt after its tool rollback."""
    from kait_os_main.tools.tool_executor_parts.core.runtime.direct_tool_approval import new_direct_approval_context
    require_local_profile()
    if request.get('tool_name') != 'ai_manager':
        raise ValueError('Direct approval is not available for this tool')
    args = request.get('inputs', request.get('parameters', {}))
    if not isinstance(args, dict):
        raise ValueError('inputs must be an object')
    args = validate_request(args)
    key = request['approval_retry_key']
    existing = await store.find_retry(owner, key, args)
    if existing is not None:
        return pending_response(existing)
    channel = new_direct_approval_context()
    result = await execute({'tool_name': 'ai_manager', 'inputs': args}, channel)
    if result.get('success'):
        await db.commit()
        return result
    await db.rollback()  # Never use tool success/transaction to commit the request.
    output = result.get('output') or {}
    if output.get('status') != 'pending_approval' or channel.observation is None:
        return result
    if channel.dispatch_started:
        raise ApprovalConflict('A post-dispatch interrupt requires reconciliation, not a new approval replay')
    record = await store.record_pending(owner, key, args, channel.observation)
    return pending_response(record)


async def dispatch_direct_request(*, store, owner, request_id, version: int, db, execute) -> dict:
    """Claim once, replay stored full inputs through current policy, save outcome.

    A crash may leave dispatching. This is intentionally not a runnable queue:
    GET never dispatches, and no restart worker resets claims or repeats effects.
    """
    from kait_os_main.tools.tool_executor_parts.core.runtime.direct_tool_approval import new_direct_approval_context
    require_local_profile()
    record = await store.claim(owner, request_id, version)
    channel = new_direct_approval_context(record)
    try:
        result = await execute({'tool_name': record['tool_name'], 'inputs': record['raw_args']}, channel)
        if result.get('success'):
            await db.commit()
        else:
            await db.rollback()
        output = result.get('output') or {}
        if output.get('status') == 'pending_approval' and channel.observation is not None and not channel.dispatch_started:
            # Prepared inputs changed after consent: a distinct request is required.
            next_request = await store.record_pending(owner, 'changed:' + str(uuid4()), record['raw_args'], channel.observation)
            result = pending_response(next_request)
        held = bool(channel.dispatch_started and not result.get('success'))
        finished = await store.finish(owner, request_id, record['claim_id'], result, held=held)
        return public_request(finished)
    except BaseException:
        await db.rollback()
        # Even if this commit fails, durable dispatching remains non-reclaimable.
        await store.finish(owner, request_id, record['claim_id'], {
            'success': False, 'output': {'status': 'indeterminate', 'error': 'Execution outcome requires inspection; automatic retry is disabled.'},
        }, held=True)
        raise


async def run_direct_approval_retention(store, logger, *, interval_seconds: float = 60) -> None:
    """Lifespan-owned bounded cleanup only; never dispatch or reclaim effects."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            for _ in range(10):
                report = await asyncio.wait_for(store.sweep(), timeout=10)
                if report['deleted'] or report['expired']:
                    logger.info('direct_approval_retention expired=%s deleted=%s', report['expired'], report['deleted'])
                if max(report['deleted'], report['expired']) < report['batch_size']:
                    break
                await asyncio.sleep(0.1)
        except Exception as error:
            logger.error('direct_approval_retention_failed type=%s', type(error).__name__)
