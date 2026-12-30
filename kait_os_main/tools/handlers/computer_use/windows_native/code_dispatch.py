"""Trusted bridge from a JS SDK host call to the ordinary shared Tool Gate.

No native operation is dispatched by this module itself. A fresh executor
reauthorizes the exact typed payload, including ASK, hooks and native locks.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.run_cache_keys import APPROVED_TOOL_NAMES, RUN_CACHE_KEY
from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_CODE_ACTION_NAMES
from kait_os_main.contracts.computer_use.validation import validate_request
from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context


def _nested_context(source: Mapping[str, Any]) -> dict[str, Any]:
    context = dict(source)
    # Code permission and broad tool-name replay flags cannot approve host ops.
    # Exact action fingerprints are retained: the ordinary gate consumes them
    # only when they match the nested payload, never merely the outer script.
    context['skip_hitl'] = False
    context['approved_tool_names'] = []
    context.pop('_active_authorization_decision', None)
    context.pop('_active_exact_action_approval', None)
    cache = context.get(RUN_CACHE_KEY)
    if isinstance(cache, dict):
        context[RUN_CACHE_KEY] = {**cache, APPROVED_TOOL_NAMES: []}
    return context


def build_dispatch_action(context: Mapping[str, Any]):
    """Build an owner-bound callback; identity/policy never come from JavaScript."""
    trusted_context = dict(context)

    async def dispatch_action(payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError('desktop.call requires an action object')
        action = payload.get('action')
        if action in COMPUTER_USE_CODE_ACTION_NAMES or action == 'workspace':
            raise ValueError('desktop.call accepts native actions only; nested run/reset/workspace is not supported')
        request = validate_request(action, {key: value for key, value in payload.items() if key != 'action'})
        from kait_os_main.tools.tool_executor import ToolExecutorService
        from kait_os_main.tools.tool_registry import get_utcp_manual

        manual = get_utcp_manual('computer_use', enforce_policy=False)
        if not manual:
            raise RuntimeError('The canonical computer_use tool is unavailable')
        # New authorization operation: no inherited outer decision or native lock.
        executor = ToolExecutorService(
            db=trusted_context.get('db'), unit_of_work=trusted_context.get('unit_of_work'),
            user=trusted_context.get('user') or {'user_id': trusted_context.get('user_id')},
            session_id=trusted_context.get('session_id'), ai_instance_id=trusted_context.get('ai_instance_id'),
        )
        ambient = get_tool_execution_context()
        nested = _nested_context({**ambient, **trusted_context})
        # Approval context also reads the task-local ToolContext; sanitize that
        # source as well, restoring it even on denial/HITL/cancellation.
        set_tool_execution_context(nested)
        try:
            return await executor.execute(manual, request.to_dict(), context=nested)
        finally:
            set_tool_execution_context(ambient)

    return dispatch_action
