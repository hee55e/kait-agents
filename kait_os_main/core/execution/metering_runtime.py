"""Where the metering singletons and the kill switch live.

Kept out of ``metering.py`` so the protocol there stays a protocol: the lifecycle is
testable by handing it a service, and process-wide wiring is decided here.

DEFAULT: OFF UNTIL EVERY CALL SITE IS COVERED
---------------------------------------------
A rated record can only be written while the call is happening — there is no way to
reconstruct one afterwards — so the end state is on by default, and the switch exists
for an operator who needs the database work off the LLM path without a deploy.

It ships OFF because only some invocation sites are wired yet. A billing table fed by
some of a system's LLM calls is worse than an empty one: it looks complete, sums to a
number, and that number is wrong by an amount nobody can see. The condition for
flipping this default is not "it seems to work" but a green
``tests/test_llm_metering_coverage_contract.py`` — the gate that fails while any
invocation in ``core/execution`` sits outside a metered call.

``KAIT_LLM_METERING=1`` turns it on for a deployment that wants it early.
"""

from __future__ import annotations

import os
from typing import Any

from kait_os_main.core.cost_control.provisioning import ObserveAccountProvisioner

_ENABLED_VALUES = frozenset({"1", "true", "on", "yes"})
_METERING_ENV_KEY = "KAIT_LLM_METERING"
# Flip to "1" in the same change that turns the coverage gate green. Until then an
# enabled deployment would be recording a partial, confidently-wrong ledger.
_METERING_DEFAULT = "0"

_service: Any | None = None
_provisioner: ObserveAccountProvisioner | None = None


def metering_enabled() -> bool:
    return str(os.getenv(_METERING_ENV_KEY, _METERING_DEFAULT)).strip().lower() in _ENABLED_VALUES


def _default_runtime() -> tuple[Any, ObserveAccountProvisioner]:
    global _service, _provisioner
    if _service is None or _provisioner is None:
        from kait_os_main.core.cost_control.service import MonetaryCostControlService

        _service = MonetaryCostControlService()
        # Paired construction: the provisioner memoizes per (user, month), so a
        # provisioner outliving its service would answer for accounts a different
        # service opened.
        _provisioner = ObserveAccountProvisioner(_service)
    return _service, _provisioner


def resolve_metering_runtime(
    *,
    service: Any = None,
    provisioner: ObserveAccountProvisioner | None = None,
) -> tuple[Any, ObserveAccountProvisioner, bool]:
    """(service, provisioner, enabled) for one metered call.

    An explicitly supplied service bypasses the env switch: a caller that went to the
    trouble of passing one — a test, or a future per-tenant runtime — means it.
    """

    if service is not None:
        return service, provisioner or ObserveAccountProvisioner(service), True
    if not metering_enabled():
        return None, None, False
    resolved_service, resolved_provisioner = _default_runtime()
    return resolved_service, provisioner or resolved_provisioner, True


def reset_metering_runtime() -> None:
    """Drop the process singletons. For tests and for owner budget changes."""

    global _service, _provisioner
    _service = None
    _provisioner = None


__all__ = [
    "metering_enabled",
    "reset_metering_runtime",
    "resolve_metering_runtime",
]
