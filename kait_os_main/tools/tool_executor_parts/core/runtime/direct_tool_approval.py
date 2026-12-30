"""Internal prepared-envelope bridge; durable decisions live in services/tools.

The HTTP body can never supply this object. Cloned executors share its one-shot
claim lock, not a serializable skip/approval flag.
"""
from __future__ import annotations

import hashlib
import json
from threading import Lock
from typing import Any

from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

_SEAL = object()


def canonical(value: Any) -> Any:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(text.encode('utf-8')) > 262144:
        raise ValueError('Direct approval envelope exceeds 256 KiB')
    return json.loads(text)


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(canonical(value), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def schema_digest(manual: dict) -> str:
    return digest({key: manual.get(key) for key in ('name', 'version', 'inputs', 'metadata', 'tool_provider')})


class DirectApprovalContext:
    def __init__(self, seal: object, grant: dict | None = None):
        self._seal = seal
        self._grant = canonical(grant) if grant is not None else None
        self._lock = Lock()
        self._consumed = False
        self.observation: dict | None = None
        self.dispatch_started = False

    def observe(self, tool_name: str, args: dict, manual: dict, snapshot: dict) -> str | None:
        if self._seal is not _SEAL:
            raise ValueError('Invalid direct approval context')
        fingerprint = ApprovalPolicyService().fingerprint_action(tool_name, args)
        observed = {
            'tool_name': tool_name, 'prepared_args': canonical(args),
            'prepared_fingerprint': fingerprint, 'schema_digest': schema_digest(manual),
            'policy_snapshot': canonical(snapshot),
        }
        self.observation = observed
        if self._grant is None:
            return None
        grant = self._grant
        if (tool_name != 'ai_manager' or grant['tool_name'] != tool_name
                or str(snapshot.get('user_id')) != grant['user_id']):
            raise ValueError('Approved request belongs to another target or owner')
        if (grant['prepared_fingerprint'] != fingerprint
                or grant['prepared_args'] != observed['prepared_args']
                or grant['schema_digest'] != observed['schema_digest']):
            from kait_os_main.core.permissions.approval_policy import HITLInterrupt

            raise HITLInterrupt(tool_name=tool_name, skeleton_args=canonical(args),
                                reason='prepared_request_changed', risk_level='high')
        if grant['policy_snapshot'] != observed['policy_snapshot']:
            from kait_os_main.core.permissions.approval_policy import HITLInterrupt

            raise HITLInterrupt(tool_name=tool_name, skeleton_args=canonical(args),
                                reason='approval_policy_changed', risk_level='high')
        with self._lock:
            if self._consumed:
                raise ValueError('Direct approval grant already consumed')
            self._consumed = True
        return fingerprint

    def note_pending(self, reason: str, risk_level: str) -> None:
        if self.observation is not None:
            self.observation['reason'] = reason[:1000]
            self.observation['risk_level'] = risk_level[:40]


def new_direct_approval_context(grant: dict | None = None) -> DirectApprovalContext:
    return DirectApprovalContext(_SEAL, grant)


def get_direct_approval_context(context: dict | None) -> DirectApprovalContext | None:
    value = context.get('_direct_approval_context') if isinstance(context, dict) else None
    return value if isinstance(value, DirectApprovalContext) and value._seal is _SEAL else None
