"""Informed, one-order consent, distinct from both budget and general tool approval.

Only the server's approved HITL replay enters this scope. Nothing placed in
request options, an approval cache, a checkpoint or a task is a live permit.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock

from .approval_policy import ApprovalPolicyService

_PREFIX = 'external_input.metered_generation: '
# These are the public entry points, not arbitrary paid dependency names.
_ENDPOINTS = {
    'generate': 'tools.handlers.generate',
    'openai_video_read': 'tools.handlers.openai_video',
    **{f'xbrush_{name}': 'tools.handlers.xbrush_public_api' for name in (
        'generate_image', 'generate_video', 'edit_image', 'remove_image_background',
        'upscale_image', 'upscale_video',
    )},
}


def order_count(name: str, args: dict) -> int:
    if name not in _ENDPOINTS:
        return 0
    if name == 'openai_video_read':
        return int(args.get('action') == 'read')
    if name != 'generate':
        return 1
    from kait_os_main.tools.handlers.generate.contract import (
        normalize_generate_params,
        validate_generate_action_fields,
    )

    params = normalize_generate_params(args)
    if params['action'] not in {'run', 'retry_task'} or validate_generate_action_fields(params):
        return 0
    return len(params['items']) if 'items' in params else 1


def generation_notice(name: str, args: dict) -> str | None:
    count = order_count(name, args)
    if not count:
        return None
    return (_PREFIX + f'{name} 요청 {count}건만 이번 한 번 실행합니다. '
            '설정된 서비스에서 크레딧이 차감되거나 요금이 발생할 수 있으며 금액 상한은 확인되지 않았습니다. '
            '승인해도 다음 요청이나 추가 재시도는 허용되지 않습니다.')


def _digest(name: str, args: dict) -> bytes:
    return sha256(ApprovalPolicyService().fingerprint_action(name, args).encode()).digest()


@dataclass(slots=True)
class _Approval:
    name: str
    call: str
    digest: bytes
    owner: str
    session: str
    execution: str
    count: int
    open: bool = True


_grant: ContextVar[_Approval | None] = ContextVar('generation_consent', default=None)
_lock = Lock()


@contextmanager
def approved_generation_replay(context: dict, live: dict, *, approved: bool):
    """Do not use the displayed notice as authority. Require an approved, unmodified replay."""
    grant = None
    name, args = context.get('tool_name'), context.get('tool_args')
    if approved and name in _ENDPOINTS and isinstance(args, dict):
        notice = generation_notice(name, args)
        if notice and context.get('reason') == notice:
            grant = _Approval(name, str(context.get('tool_call_id') or ''), _digest(name, args),
                              str(live.get('user_id') or ''), str(live.get('session_id') or ''),
                              str(live.get('execution_id') or live.get('current_execution_id') or ''),
                              order_count(name, args))
    token = _grant.set(grant)
    try:
        yield
    finally:
        with _lock:
            if grant:
                grant.open = False
        _grant.reset(token)


def claim_generation_order(manual: dict, args: dict, identity: tuple) -> int:
    grant = _grant.get()
    if grant is None:
        return 0
    provider = manual.get('tool_provider') or {}
    if (grant.name != manual.get('name') or provider.get('provider_type') != 'native'
            or provider.get('module') != _ENDPOINTS[grant.name] or provider.get('function') != grant.name
            or provider.get('handler') not in (None, grant.name) or 'dispatcher' in manual
            or not all(identity) or tuple(map(str, identity)) != (grant.owner, grant.session, grant.execution, grant.call)
            or grant.digest != _digest(grant.name, args)):
        return 0
    with _lock:
        if not grant.open:
            return 0
        grant.open = False
        return grant.count


@dataclass(slots=True)
class _Order:
    identity: tuple
    remaining: int
    entry: str


@dataclass(slots=True)
class _Child:
    order: _Order
    manual: dict
    digest: bytes
    open: bool = True


_order: ContextVar[_Order | None] = ContextVar('generation_order', default=None)
_child: ContextVar[_Child | None] = ContextVar('generation_child', default=None)


@contextmanager
def generation_dispatch(order: tuple | None):
    """One live top-level invocation; never copy its authority into a durable queue."""
    state = _Order(*order) if order else None
    token = _order.set(state)
    try:
        yield
    finally:
        if state:
            with _lock:
                state.remaining = 0
        _order.reset(token)


@contextmanager
def mapped_generation_dependency(manual: dict, args: dict):
    """Only the actual Generate mapper, never a public tool field, binds a synchronous child."""
    order = _order.get()
    if not order:
        yield
        return
    child = _Child(order, manual, _digest(manual['name'], args))
    token = _child.set(child)
    try:
        yield
    finally:
        with _lock:
            child.open = False
        _child.reset(token)


def matches_prepared_generation(manual: dict, raw: dict, prepared: dict) -> bool:
    """Only the normal adapter's omission of optional defaults may change a mapped order."""
    name = manual['name']
    final = _digest(name, prepared)
    if _digest(name, raw) == final:
        return True
    if not prepared.keys() < raw.keys():
        return False
    from kait_os_main.tools.processing.argument_processor import ArgumentProcessor
    from kait_os_main.tools.processing.schema_utils import get_execution_input_schema

    adapter = ArgumentProcessor()
    schema = get_execution_input_schema(manual, raw)
    pruned, _ = adapter.prune_optional_false_default_flags(raw, schema)
    pruned, _ = adapter.prune_optional_default_noise_fields(pruned, schema)
    return _digest(name, pruned) == final


def claim_mapped_dependency(owner: dict, manual: dict, raw_args: dict, prepared: dict, identity: tuple) -> bool:
    child = _child.get()
    if (not child or child.order is not _order.get() or child.order.identity != identity
            or owner.get('name') != 'generate' or child.manual is not manual
            or child.digest != _digest(manual['name'], raw_args)
            or not matches_prepared_generation(manual, raw_args, prepared)):
        return False
    with _lock:
        if not child.open or child.order.remaining < 1:
            return False
        child.open = False
        child.order.remaining -= 1
        return True


def claim_queued_item(user_id: object) -> str | None:
    """Share a single count across queued and synchronous items; return provenance, not a grant."""
    order = _order.get()
    if order is None:
        return None
    from kait_os_main.tools.tool_context import get_tool_execution_context

    live = get_tool_execution_context()
    current = (live.get('user_id'), live.get('session_id'), live.get('execution_id') or live.get('current_execution_id'),
               live.get('tool_call_id'))
    with _lock:
        if (order.remaining < 1 or str(user_id) != order.identity[0] or live.get('tool_name') != order.entry
                or tuple(map(str, current)) != order.identity):
            raise ValueError('native_spend.queued_order_changed')
        order.remaining -= 1
    return order.entry
