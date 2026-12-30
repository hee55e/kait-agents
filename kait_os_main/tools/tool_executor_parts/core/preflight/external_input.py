"""Narrow authority after external observation. Never grant a tool here.

The exposure bit is monotonic, shared by parallel tasks, and JSON-safe for
checkpoints. Source identity comes from the dispatched manual, not page text,
model arguments or a tag that a presentation layer might have dropped.
"""
from __future__ import annotations

import hmac
import os
from collections.abc import Iterator, Mapping
from typing import Any

from kait_os_main.contracts.browser.public_action_policy import (
    normalize_browser_action_name,
    resolve_browser_sequence_step_kind,
)
from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
from kait_os_main.core.execution.external_input_boundary import (
    external_input_seen,
    mark_external_input_seen,
)
from kait_os_main.core.permissions.approval_policy import (
    ACTIVE_AUTHORIZATION_DECISION_KEY,
    ApprovalPolicyService,
    HITLInterrupt,
    native_connector_stop_reason,
)
from kait_os_main.core.runtime import service_ports
from kait_os_main.tools.tool_aliases import canonicalize_tool_name
from kait_os_main.tools.tool_context import get_tool_execution_context

# Accessing unknown web/client state is not the same as receiving Owner input.
_WEB_READ = frozenset({"open", "find", "search", "image_search"})
_WEB_OBSERVATION = frozenset({
    "discover", "status", "snapshot", "tabs", "get_state", "find", "screenshot", "overview", "extract",
    "console", "wait", "mousemove", "hover", "scroll", "scrollintoview", "mousewheel", "resize",
    "close", "stop", "tab_close", "tab_select", "dialog_dismiss", "keyup", "mouseup",
})
_CU_OBSERVATION = frozenset({
    "status", "list_apps", "list_windows", "observe", "screen", "wait", "cursor_position", "zoom",
    "end", "cancel", "release_inputs", "key_up", "mouse_up",
})
_STATE_CHANGES = {
    "ai_manager": {"apply", "provision", "handshake"},
    "connector_tools": {"bind", "unbind"},
    "self_trigger": {"set", "patch", "rename", "delete", "delete_many"},
    "skill_manage": {"approve", "install", "create", "upsert", "bind", "unbind", "trash", "restore", "review"},
    "world": {"upsert_binding_set", "activate_binding_set", "delete_binding_set"},
    "admin": {"process_restart", "runtime_refresh", "resume_messenger_ingress", "resume_interrupted_execution"},
}
_EXTERNAL_PROVIDERS = {"http", "https", "rest", "mcp", "websocket", "grpc"}


def _name(value: object) -> str:
    return str(value or "").strip().lower()


def _caches(context: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    # A detached policy scope or the legacy replay sanitizer can copy the
    # outer context. A caller's fresh copy must not reset the ambient marker.
    for source in (get_tool_execution_context(), context):
        if isinstance(source, Mapping):
            cache = source.get(RUN_CACHE_KEY)
            if isinstance(cache, dict):
                yield cache


def has_external_input(context: Mapping[str, Any]) -> bool:
    return any(external_input_seen(cache) for cache in _caches(context))


def restrict_observed_effects() -> bool:
    """Whether this runtime enforces the experimental whole-run overlay.

    Observation remains a fact, not a capability or a revocation of existing
    permissions. Never read this switch from the tool payload or run cache.
    """
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile

    return get_active_capability_profile().restrict_observed_effects


def restricted_observation(context: Mapping[str, Any]) -> bool:
    return restrict_observed_effects() and has_external_input(context)


def bind_execution_cache(context: dict | None, executor: object) -> dict:
    """Direct callers can reuse a context without the graph's prebuilt cache."""
    explicit = context if isinstance(context, dict) else {}
    ambient = get_tool_execution_context()
    local = getattr(executor, 'context', None)
    for source in (explicit, ambient, local):
        if isinstance(source, Mapping) and isinstance(source.get(RUN_CACHE_KEY), dict):
            cache = source[RUN_CACHE_KEY]
            break
    else:
        cache = getattr(executor, '_direct_observation_cache', None)
        if not isinstance(cache, dict):
            cache = {}
            executor._direct_observation_cache = cache
    if any(isinstance(s, Mapping) and RUN_CACHE_KEY in s and (
        not isinstance(s[RUN_CACHE_KEY], dict) or external_input_seen(s[RUN_CACHE_KEY])
    ) for s in (explicit, ambient, local)):
        mark_external_input_seen(cache)
    explicit[RUN_CACHE_KEY] = cache
    return explicit


def _provider(manual: Mapping[str, Any]) -> str:
    provider = manual.get("tool_provider")
    return _name(provider.get("provider_type")) if isinstance(provider, Mapping) else ""


def _action(manual: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    metadata = manual.get("metadata") or {}
    contract = metadata.get("action_contract") or {}
    if contract.get("style") == "fixed":
        return _name(contract.get("action"))
    discriminator = contract.get("discriminator") or "action"
    return _name(args.get(discriminator))


def _external_source(name: str, action: str, args: Mapping[str, Any], manual: Mapping[str, Any]) -> bool:
    if name == "browser":
        return action not in {"close", "stop"}
    if name == "world":
        # The run envelope can carry an operation nested under request.
        return action in _WEB_READ or action == 'run'
    if name == 'subagent' and action == 'result':
        return True
    if name == 'session' and action in {'read_history', 'resume'}:
        return True
    if name == 'skill_search':
        # Only the native, admission-filtered library lookup is internal.
        # An unknown provider, different route or ambiguous input stays external.
        provider = manual.get('tool_provider') or {}
        return not (_provider(manual) == 'native'
                    and provider.get('module') == 'kait_os_main.tools.handlers.skills.skill_search'
                    and provider.get('function') == 'skill_search'
                    and args.get('source', 'library') == 'library')
    if name in {"fetch_delegation_result", "messenger", "browser_login_input"}:
        return True
    if name == "ai_network":
        return action in {"collect_batch", "fetch_result"} or (action in {"delegate", "continue_ticket"} and args.get("result_policy") == "wait")
    if name == "skill_manage":
        return action in {'', 'inspect'}
    if name == "assets":
        return action in {"perceive", "materialize", "ingest"} and any(
            text.startswith(("http://", "https://", "assets://attachments/", "/files/attachments/"))
            for text in _source_values(args)
        )
    if name == "computer_use":
        return action in {"screen", "observe"}
    return _provider(manual) in _EXTERNAL_PROVIDERS


def _source_values(args: Mapping[str, Any]) -> Iterator[str]:
    for item in (args, *(args.get("items") or ())):
        if isinstance(item, Mapping):
            for source in (item.get("source"), *(item.get("sources") or ())):
                if isinstance(source, Mapping):
                    source = source.get("value")
                if isinstance(source, str):
                    yield source.strip().lower()


def record_external_input(manual: dict, args: dict, context: dict) -> None:
    name = canonicalize_tool_name(_name(manual.get('name')))
    if not (_provider(manual) in _EXTERNAL_PROVIDERS or _external_source(name, _action(manual, args), args, manual)):
        return
    for cache in _caches(context):
        mark_external_input_seen(cache)


_BROWSER_RECEIPT_KEY = os.urandom(32)
_EPHEMERAL_SESSIONS = '_observed_ephemeral_browser_sessions'


def _session_receipt(context: dict, sid: str) -> str:
    # The model never receives this proof. Rebuilt workers must establish a
    # new runtime identity; copies of a bare tab/session ID confer no authority.
    identity = (str(context.get('user_id')), str(context.get('session_id')), sid)
    return hmac.digest(_BROWSER_RECEIPT_KEY, repr(identity).encode(), 'sha256').hex()


def record_browser_result(manual: dict, args: dict, context: dict, result: object) -> None:
    """Bind only the native open receipt; never consult page fields or nested results."""
    if _name(manual.get('name')) != 'browser' or _provider(manual) not in {'', 'native'}:
        return
    action = _name(args.get('action'))
    if action not in {'open', 'close', 'stop'}:
        return
    sid = args.get('session_id')
    session = result.get('browser_session') if isinstance(result, dict) else None
    detached = False
    if action == 'open':
        if not isinstance(result, dict) or result.get('ok') is not True:
            return
        sid = result.get('session_id')
        detached = (
            _name(args.get('runtime')) == 'isolated' and not args.get('isolated_profile')
            and isinstance(session, dict) and session.get('runtime_mode') == 'ephemeral'
            and session.get('attachment') == 'detached' and result.get('browser_session_id') == sid
            and session.get('browser_session_id', sid) == sid
        )
    if not isinstance(sid, str) or not sid or len(sid) > 256:
        return
    for cache in _caches(context):
        records = cache.get(_EPHEMERAL_SESSIONS)
        records = dict(records) if isinstance(records, dict) else {}
        records.pop(sid, None)
        if detached:
            records[sid] = _session_receipt(context, sid)
        cache[_EPHEMERAL_SESSIONS] = dict(list(records.items())[-32:])


def _ephemeral_session(context: dict, sid: object) -> bool:
    if not isinstance(sid, str) or not sid or len(sid) > 256:
        return False
    expected = _session_receipt(context, sid)
    for cache in _caches(context):
        records = cache.get(_EPHEMERAL_SESSIONS)
        proof = records.get(sid) if isinstance(records, dict) else None
        if isinstance(proof, str) and proof.isascii() and hmac.compare_digest(expected, proof):
            return True
    return False


def _browser_effect(args: Mapping[str, Any], *, seen: bool, context: dict) -> str | None:
    # Check the whole sequence before step one. The action and kind aliases
    # are those accepted by the dispatcher, including nested legacy envelopes.
    # A combined read+act request cannot borrow the clean state of step one.
    from kait_os_main.services.browser.navigation_guard import (
        browser_navigation_url_is_explicit_local_target,
        fixup_public_navigation_url,
    )

    seen = seen or bool(args.get('steps')) or _name(args.get('action')) == 'sequence'
    stack = [args]
    while stack:
        item = stack.pop()
        if not isinstance(item, Mapping):
            return "browser_unknown"
        for key in ("request", "_adaptive_kwargs", "params", "action_params", "command_params"):
            nested = item.get(key)
            if isinstance(nested, Mapping):
                stack.append(nested)
        steps = item.get("steps")
        if isinstance(steps, (list, tuple)):
            seen = True
            stack.extend(steps)
        action = normalize_browser_action_name(resolve_browser_sequence_step_kind(item))
        if action == 'extract' and _name(item.get('kind')) in {
            'click', 'double_click', 'fill', 'type', 'press', 'key', 'check', 'uncheck', 'select', 'drag_and_drop',
        }:
            return 'browser_interaction'
        if seen and item.get('url'):
            # Match the handler's schemeless-host fixup before it selects a scope.
            url = fixup_public_navigation_url(item['url']) or str(item['url']).strip()
            try:
                if browser_navigation_url_is_explicit_local_target(url):
                    return 'local_destination'
            except ValueError:
                return 'browser_unknown'
        if seen and (item.get('isolated_profile') or item.get('browser') or item.get('runtime_mode')):
            return 'account_boundary'
        if item.get("sources") or action in {"upload", "storage", "cookies", "command", "execute", "evaluate"}:
            return "browser_transfer_or_script"
        if item.get("script") or item.get("fn") or item.get("command"):
            return "browser_transfer_or_script"
        if _name(item.get('kind')) in {'upload', 'evaluate', 'execute', 'response_body'}:
            return "browser_transfer_or_script"
        if seen and action in {'open', 'start', 'navigate', 'tab_new'}:
            sid = item.get('session_id') or args.get('session_id')
            if action == 'open':
                if _name(item.get('runtime')) != 'isolated' or sid:
                    return 'account_boundary'
            elif action == 'start' or not _ephemeral_session(context, sid):
                return 'account_boundary'
            continue
        if action == 'network' and _name(item.get('kind')) not in {'', 'list'}:
            return 'browser_transfer_or_script'
        if action in {'download', 'asset_capture'}:
            return 'download_with_click'
        if not action or action in _WEB_OBSERVATION or action == 'network':
            continue
        if seen:
            return "browser_interaction"
    return None


def _effect(manual: dict, args: dict, *, seen: bool, context: dict) -> str | None:
    raw = _name(manual.get("name"))
    name = canonicalize_tool_name(raw)
    action = _action(manual, args)
    if seen and (_provider(manual) in _EXTERNAL_PROVIDERS or (manual.get('implementation') or {}).get('code')):
        return 'external_connector'
    if name == 'browser':
        return _browser_effect(args, seen=seen, context=context)
    if name == "assets" and action == "provision":
        return "public_link"
    if name == 'file_ops' and action == 'delete':
        return "destructive_write"
    if not seen:
        return None
    if name == "computer_use":
        return None if action in _CU_OBSERVATION else "desktop_control"
    if name == "file_ops":
        return None if action in {"read", "stat"} else "host_write"
    if name == "corpus":
        return None if action in {"read", "list", "search", "audit"} or args.get("dry_run") is True else "durable_memory"
    if name == "ai_profile":
        return "persistent_authority" if any(args.get(key) is not None for key in ("name", "description", "purpose", "category", "profile_image_url", "patches")) else None
    if name == "agent_create" or action in _STATE_CHANGES.get(name, ()):
        return "persistent_authority"
    if name == "messenger" and action != "list_channels":
        return "outbound_message"
    if name == 'terminal' or _provider(manual) == 'terminal':
        return None if action in {'read', 'list', 'close'} else 'interactive_host'
    if name in {'shell', 'bash', 'bash_executor', 'run_command', 'run_and_wait', 'send_command_input'} or _provider(manual) == 'shell':
        if raw.startswith('shell.'):
            action = raw.partition('.')[2]
        elif raw not in {'shell', 'bash', 'bash_executor'}:
            action = {'run_command': 'run', 'run_and_wait': 'run_and_wait', 'send_command_input': 'input'}.get(raw, '')
        if action in {'info', 'status', 'logs', 'kill'}:
            return None
        return 'isolated_execution' if action in {'run', 'run_and_wait', ''} else 'interactive_host'
    if name == "generate" and action in {"run", "retry_task"}:
        return "metered_generation"
    if name == 'xbrush_generate_video' or (name == 'openai_video_read' and action != 'check'):
        return "metered_generation"
    if name == 'assets' and action in {'materialize', 'ingest'}:
        return "host_write"
    if name in {"browser_login_input", "delegate_task"} or (name == "ai_network" and action in {"delegate", "delegate_batch", "continue_ticket"}):
        return "authority_transfer"
    if name == 'session' and action == 'update_metadata':
        return 'durable_memory'
    if name == 'subagent' and action not in {'list', 'status', 'result', 'cancel'}:
        return "authority_transfer"
    if name == "world" and action in _WEB_READ | {"run", "time", "calculate"}:
        return None
    metadata = manual.get("metadata") or {}
    if action in (metadata.get("mutating_actions") or ()) or metadata.get("risk_level") == "high":
        return "sensitive_operation"
    return None


def _scoped_session_grant(name: str, args: dict, context: dict, *, effect: str) -> bool:
    # Only an authenticated, exact *session* action can fund routine repeated
    # work. Never treat a browser sequence or generic account/authority grant
    # as a delegation of every possible sub-action, recipient or payload.
    # A generic click, write or desktop action is not a grant for a new
    # recipient, amount, path or program. Only allow view-state operations.
    if effect != 'browser_interaction' or _name(args.get('action')) not in {'go_back', 'go_forward', 'reload', 'emulate'}:
        return False
    active = context.get(ACTIVE_AUTHORIZATION_DECISION_KEY)
    action = _name(args.get("action"))
    return bool(
        isinstance(active, dict) and active.get("policy_source") == "session_override"
        and active.get("matched_scope") in {"tool+action", "connector_instance+tool+action"}
        and active.get("owner_policy_decision") == "allow" and active.get("session_id")
        and str(active["session_id"]) == str(context.get("session_id"))
        and str(active.get("user_id")) == str(context.get("user_id"))
        and action and action == active.get("action")
        and action not in {"act", "sequence", "delete", "run", "launch", "request_access"}
        and ApprovalPolicyService().is_active_authorization_allowed(name, args, context)
    )


def enforce_effect(manual: dict, args: dict, context: dict) -> bool:
    """True selects isolated dispatch. No approval can downgrade this route."""
    name = str(manual.get("name") or "")
    if native_connector_stop_reason(tool_name=name, tool_args=args, manual=manual):
        return False
    if not restrict_observed_effects():
        # The underlying tool/owner policy, data inspection, origin and file ACLs
        # remain mandatory. Do not turn a previous search into a new approval.
        return False
    effect = _effect(manual, args, seen=has_external_input(context), context=context)
    if effect == 'isolated_execution' and 'dispatcher' not in manual:
        return True
    if effect in {'interactive_host', 'isolated_execution'}:
        raise service_ports.get_tool_permission_error_type()(
            tool_name=name, permission_level=service_ports.get_permission_level_enum().DENY,
            reason='external_input.host_execution: use a self-contained shell run in isolation; no host input or terminal.',
        )
    if not effect or ApprovalPolicyService().is_active_exact_action_approved(name, args, context):
        return False
    if _scoped_session_grant(name, args, context, effect=effect):
        return False
    raise HITLInterrupt(
        tool_name=name, skeleton_args=args, risk_level="high",
        reason=f"external_input.{effect}: this effect requires approval of the exact prepared action.",
        node_id=context.get("node_id"), continue_node_id=context.get("continue_node_id") or context.get("node_id"),
        pending_output=context.get("pending_output"),
    )
