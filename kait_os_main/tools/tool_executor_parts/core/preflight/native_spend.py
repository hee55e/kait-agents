"""Final gate for a paid dispatch after external observation, not a price estimator."""
from __future__ import annotations

from copy import deepcopy
from typing import NoReturn

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService
from kait_os_main.core.runtime import service_ports
from kait_os_main.tools.tool_context import get_tool_execution_context

from .external_input import has_external_input, restrict_observed_effects
from .native_effects import NativeRoute, direct_metered_route, metered_native_effect
from .outbound_data import enforce_outbound_data

_FIELDS = ('user_id', 'session_id', 'execution_id', 'tool_call_id')


def _deny(manual: dict, code: str) -> NoReturn:
    raise service_ports.get_tool_permission_error_type()(
        tool_name=str(manual.get('name') or ''), permission_level=service_ports.get_permission_level_enum().DENY,
        reason=f'native_spend.{code}',
    ) from None


def _requires_reservation(manual: dict, args: dict, context: dict) -> bool:
    if not metered_native_effect(manual, args):
        return False
    from kait_os_main.services.system.native_spend import has_spend_backend

    # A configured hard budget is independent of the experimental overlay.
    return has_spend_backend(manual) or (restrict_observed_effects() and has_external_input(context))


def reject_indirect_spend(manual: dict, args: dict, context: dict, *, owner=None, raw=None, provider=None) -> None:
    if not _requires_reservation(manual, args, context):
        return
    from kait_os_main.core.permissions.generation_consent import claim_mapped_dependency
    from kait_os_main.services.system.native_spend import has_spend_backend

    if owner is not None and raw is not None and provider is not None and not has_spend_backend(manual):
        live = get_tool_execution_context()
        identity = _fields(context)
        if (live.get('tool_name') == 'generate' and _fields(live) == identity
                and provider.get('provider_type') == 'native' and 'dispatcher' not in manual
                and not any((p.get('implementation') or {}).get('code') for p in (manual, provider))
                and not has_spend_backend(owner)
                and claim_mapped_dependency(owner, manual, raw, args, identity)):
            return
    _deny(manual, 'indirect')


def _fields(context: dict) -> tuple:
    return tuple(str(context.get(k) or (context.get('current_execution_id') if k == 'execution_id' else '') or '')
                 for k in _FIELDS)


def _identity(executor, manual: dict, context: dict) -> tuple:
    # Unlike the merged context, the ambient tool scope is installed by the
    # batch executor, not supplied in an individual call's public arguments.
    live = get_tool_execution_context()
    identity = _fields(context)
    owner, session, _, _ = identity
    if (not owner or owner != executor._authenticated_owner_user_id()
            or not session or str(session) != str(getattr(executor, 'session_id', None))
            or not live or live.get('tool_name') != manual.get('name')
            or _fields(live) != identity
            or (context.get('user') is not None and str(extract_user_id_candidate(context['user'])) != owner)):
        _deny(manual, 'unbound_dispatch')
    return identity


async def prepare_spend_dispatch(executor, route: NativeRoute, manual: dict, args: dict,
                                 provider: dict, context: dict) -> tuple[dict, tuple | None]:
    if not _requires_reservation(manual, args, context):
        return args, None
    from kait_os_main.core.permissions.generation_consent import order_count
    from kait_os_main.services.system.native_spend import admit_generation_dispatch, has_spend_backend

    frozen = deepcopy(args)
    policy = ApprovalPolicyService()

    def verify() -> tuple:
        route.check(manual, provider)
        if (not direct_metered_route(manual, provider)
                and (not order_count(route.name, frozen) or has_spend_backend(manual))):
            _deny(manual, 'unbounded_route')
        if (provider.get('provider_type') != 'native' or 'dispatcher' in manual
                or any((p.get('implementation') or {}).get('code') for p in (provider, manual))):
            _deny(manual, 'unsupported_route')
        if not _requires_reservation(manual, args, context) or not policy.is_active_exact_action_approved(route.name, args, context):
            _deny(manual, 'approval_changed')
        if not policy.is_active_exact_action_approved(route.name, frozen, context):
            _deny(manual, 'approval_changed')
        return _identity(executor, manual, context)

    original = verify()
    count = await admit_generation_dispatch(manual=manual, args=frozen,
                                           context=dict(zip(_FIELDS, original, strict=True)), owner_order=True)
    # A reservation may wait. No credential, route or action substitution and
    # no replay on revocation, ambiguous failure or later dispatch cancellation.
    if verify() != original:
        _deny(manual, 'identity_changed')
    enforce_outbound_data(manual, frozen)
    return frozen, (original, count, route.name) if count else None
