"""Detect drift of a disclosed order across the trusted GenerateTask queue.

A snapshot is a consistency check, not consent. Only a live one-order dispatch
can attach it. The queue/database and provider registry are trusted services;
this is not a signature against an administrator who can rewrite the ledger.
"""
from __future__ import annotations

import hashlib
import json

from kait_os_main.core.permissions.generation_consent import claim_queued_item

from .task_contracts import GenerateTaskStorageError

_STAMP = '_generation_dispatch_v1'


def _error(reason: str) -> GenerateTaskStorageError:
    return GenerateTaskStorageError(code='generate_task_dispatch_changed', message=f'native_spend.{reason}')


def _signature(record, entry: str, dependency: str) -> str:
    route = dict(record.route_snapshot or {})
    route.pop(_STAMP, None)
    payload = [entry, dependency, str(record.task_id), str(record.user_id), str(record.session_id),
               str(record.execution_id), str(record.ai_instance_id), record.route_id, record.target_ref,
               record.selected_engine_id, record.dependency_manual_name, route, record.binding_snapshot,
               record.request_payload, record.source_snapshot, record.mapped_args_snapshot]
    data = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _creation_route(record, entry: str, *, dependency=None, check_policy=True) -> str:
    from kait_os_main.services.system.native_spend import has_spend_backend, native_spend_route_key
    from kait_os_main.tools.tool_registry import get_utcp_manual

    runtime = (record.route_snapshot or {}).get('task_runtime') or {}
    name = (runtime.get('create_dependency_manual_name') if runtime.get('durability') == 'provider_task_resumable'
            else record.dependency_manual_name or record.target_ref)
    child = dependency if dependency is not None else get_utcp_manual(name, enforce_policy=False)
    parent = get_utcp_manual(entry, enforce_policy=False)
    if (not name or not child or child.get('name') != name or not parent or parent.get('name') != entry
            or 'dispatcher' in child or (child.get('implementation') or {}).get('code')):
        raise _error('unbound_task_route')
    key = native_spend_route_key(child)
    if not key:
        raise _error('unbound_task_route')
    if check_policy and (has_spend_backend(child) or has_spend_backend(parent)):
        # A human order is not a reservation for the queue or a new backend.
        raise _error('queued_reservation_required')
    return key


def bind_queued_generation(record) -> None:
    """Called once on a new normalized row, before insertion (including retry)."""
    from uuid import uuid4

    entry = claim_queued_item(record.user_id)
    snapshot = dict(record.route_snapshot or {})
    # Retrying a row creates a new order, not a copy of the previous binding.
    snapshot.pop(_STAMP, None)
    record.route_snapshot = snapshot
    if entry is None:
        return
    record.task_id = uuid4()
    key = _creation_route(record, entry)
    snapshot[_STAMP] = {'entry': entry, 'digest': _signature(record, entry, key)}


def verify_queued_generation(record, *, dependency=None, check_policy=True) -> None:
    """Check only before new spend, never before get, wait or cancel."""
    snapshot = record.route_snapshot or {}
    if _STAMP not in snapshot:
        return  # Existing and unobserved tasks retain their normal lifecycle.
    stamp = snapshot[_STAMP]
    if not isinstance(stamp, dict) or not isinstance(stamp.get('entry'), str):
        raise _error('queued_order_invalid')
    entry = stamp['entry']
    key = _creation_route(record, entry, dependency=dependency, check_policy=check_policy)
    if stamp.get('digest') != _signature(record, entry, key):
        raise _error('queued_order_changed')
