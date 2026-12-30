"""Fail-closed server-side spend admission for one native metered dispatch.

Why this exists
---------------
``native_effect(manual, args, seen=True)`` already classifies a native route as
``metered_generation``, and the Tool Gate already demands an exact prepared
approval for it. Neither of those is a money limit: an approved action of any
size is admitted, and nothing in the request states what the provider will
charge. This module is the one place where a *server-trusted* budget and a
*verified* worst-case cost can stop the dispatch before it leaves the process.

What it is not
--------------
* Not a price list. No catalog entry, model name, tool argument, prompt, Owner
  allow, approval fingerprint or service-side cost estimate is a basis for a
  budget, a price or a billing ceiling here.
* Not a second ledger. Cumulative accounting, cross-process concurrency and
  refunds belong to the trusted backend that enforces its own cap.
* Not a replacement for ``services/system/project_spend.py`` (a project-scoped
  paid-text pipeline that owns its own DB run/budget rows and provider
  resolver) or ``services/llm/managed_custom_spend_guard.py`` (a per-base-URL
  daily *estimate* for hosted custom model connections). Neither can supply a
  verified worst-case cost for a native media adapter, so neither is reused:
  wrapping either one would produce a number that looks like a ceiling and is
  not one.

Contract
--------
``admit_native_spend(manual=..., args=..., context=...)`` is called once by the
parent immediately before the real dispatch, after external observation, the
billing effect and the canonical approval are already established. It returns
``None`` only when a trusted backend has reserved a verified ceiling for this
exact dispatch. Unsupported, over-limit, refused, duplicate and failed
admissions raise the standard ``ToolPermissionError`` with ``DENY`` and no
value. Stop, lookup and local checks are not spend and must not be routed here;
if one is, it is denied rather than admitted.

No backend means no automatic budget. A separate, cost-disclosed human
order may authorize the exact operation once. It is not a price ceiling and
must never override a configured budget, refusal or an ambiguous attempt.

Single-writer assumption: one backend process owns the admission set. The
in-process guard prevents duplicate authority *within* this process; a backend
that spans processes must enforce idempotency on the key it is handed.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NoReturn, Protocol, runtime_checkable
from uuid import UUID

_METERED_EFFECT = "metered_generation"
_MAX_CEILING_MICROUSD = 10**12
_ADMISSION_LEDGER_LIMIT = 4096

_LOCK = threading.Lock()
# A fresh registration has its own identity even if the object was reused.
_BACKENDS: dict[str, tuple[NativeSpendBackend]] = {}
_ADMISSIONS: dict[str, object] = {}


class NativeSpendRefusedError(Exception):
    """A trusted backend's decided denial. Never carries request content."""


@dataclass(frozen=True, slots=True)
class NativeSpendRequest:
    """Server-side identity of one metered dispatch. Deliberately no args.

    Tool arguments are excluded on purpose: a backend that priced from them
    would reintroduce pricing-from-public-dict, which this contract forbids.
    A backend must enforce a cap it can verify from its own state.
    """

    route_key: str
    tool_name: str
    idempotency_key: str
    user_id: str
    session_id: str
    execution_id: str
    tool_call_id: str


@dataclass(frozen=True, slots=True)
class NativeSpendReceipt:
    """What a trusted backend must return to admit one dispatch.

    ``ceiling_microusd`` is the backend's verified worst-case cost for this
    dispatch, already reserved against its own cap. ``cap_enforced`` states
    that the backend, not this module, holds the limit. ``idempotent_replay``
    means the key was already reserved, which is duplicate authority.
    """

    ceiling_microusd: int
    cap_enforced: bool
    authority: str
    idempotent_replay: bool = False


@runtime_checkable
class NativeSpendBackend(Protocol):
    async def reserve(self, *, request: NativeSpendRequest) -> NativeSpendReceipt: ...


def _deny(tool_name: str, reason: str) -> NoReturn:
    """Raise the standard value-free tool denial. Never chains caller content."""

    from kait_os_main.core.runtime import service_ports

    raise service_ports.get_tool_permission_error_type()(
        tool_name=str(tool_name or ""),
        reason=reason,
        permission_level=service_ports.get_permission_level_enum().DENY,
    ) from None


def native_spend_route_key(manual: Mapping[str, Any]) -> str:
    """Canonical server-side route identity. Never derived from tool arguments."""

    provider = manual.get("tool_provider")
    provider = provider if isinstance(provider, Mapping) else {}
    parts = (
        manual.get("name"),
        provider.get("provider_type"),
        provider.get("module"),
        provider.get("handler"),
        provider.get("function"),
    )
    # Module/function names are case sensitive. Encode positions, not a join
    # that conflates a missing handler with a missing module or a delimiter.
    if not parts[0] or any(p is not None and (type(p) is not str or not p or p.strip() != p) for p in parts):
        return ''
    return json.dumps(parts, ensure_ascii=True, separators=(',', ':'))


def register_native_spend_backend(route_key: str, backend: NativeSpendBackend) -> None:
    """Bind one trusted backend to one route. Server code only, never request data."""

    key = str(route_key or "").strip()
    if not key:
        raise ValueError("native_spend.route_key_required")
    if not callable(getattr(backend, "reserve", None)):
        raise ValueError("native_spend.backend_requires_reserve")
    with _LOCK:
        existing = _BACKENDS.get(key)
        if existing is not None:
            if existing[0] is not backend:
                raise ValueError("native_spend.backend_already_registered")
            return
        _BACKENDS[key] = (backend,)


def has_spend_backend(manual: Mapping[str, Any]) -> bool:
    with _LOCK:
        return native_spend_route_key(manual) in _BACKENDS


def unregister_native_spend_backend(route_key: str) -> bool:
    with _LOCK:
        return _BACKENDS.pop(str(route_key or "").strip(), None) is not None


def reset_native_spend_state(*, clear_backends: bool = True) -> None:
    """Drop admission state. For tests and for an explicit process reset."""

    with _LOCK:
        _ADMISSIONS.clear()
        if clear_backends:
            _BACKENDS.clear()


def _resolve_effect(manual: Mapping[str, Any], args: Mapping[str, Any]) -> str | None:
    from kait_os_main.tools.tool_executor_parts.core.preflight.native_effects import native_effect

    try:
        return native_effect(dict(manual), dict(args), seen=True)
    except Exception:
        _deny(str(manual.get("name") or ""), "native_spend.effect_unresolved")


def _identity_text(context: Mapping[str, Any], key: str) -> str:
    value = context.get(key)
    if key == 'tool_call_id':
        if type(value) is not str or not 0 < len(value) <= 512 or not value.isprintable() or value != value.strip():
            return ''
        return value
    if not isinstance(value, (str, UUID)):
        return ''
    try:
        uid = UUID(str(value))
    except ValueError:
        return ''
    return str(uid) if uid.int else ''


def _admission_key(
    *,
    route_key: str,
    tool_name: str,
    user_id: str,
    session_id: str,
    execution_id: str,
    tool_call_id: str,
) -> str:
    material = json.dumps((user_id, session_id, execution_id, tool_call_id, route_key, tool_name), separators=(',', ':'))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _validate_receipt(receipt: Any, tool_name: str) -> None:
    if type(receipt) is not NativeSpendReceipt:
        _deny(tool_name, "native_spend.ceiling_unverified")
    ceiling = receipt.ceiling_microusd
    if type(ceiling) is not int or not 0 < ceiling < _MAX_CEILING_MICROUSD:
        _deny(tool_name, "native_spend.ceiling_unverified")
    if receipt.cap_enforced is not True:
        _deny(tool_name, "native_spend.cap_not_enforced")
    if not isinstance(receipt.authority, str) or not receipt.authority.strip():
        _deny(tool_name, "native_spend.authority_unidentified")
    if receipt.idempotent_replay is not False:
        _deny(tool_name, "native_spend.duplicate_authority")


async def admit_native_spend(*, manual: dict, args: dict, context: dict) -> None:
    """Budget-only interface: no supplied arguments can assert human consent."""
    await admit_generation_dispatch(manual=manual, args=args, context=context, owner_order=False)


async def admit_generation_dispatch(*, manual: dict, args: dict, context: dict, owner_order: bool) -> int:
    """Consume a live disclosed order or reserve under an installed policy, never fall back on failure."""

    if not isinstance(manual, Mapping) or not isinstance(args, Mapping) or not isinstance(context, Mapping):
        _deny("", "native_spend.invalid_request")
    tool_name = str(manual.get("name") or "")

    if _resolve_effect(manual, args) != _METERED_EFFECT:
        # Not a metered generation: stop, lookup, preview and local checks are
        # not spend, so an out-of-contract call is denied rather than admitted.
        _deny(tool_name, "native_spend.not_metered_generation")

    route_key = native_spend_route_key(manual)
    if not route_key:
        _deny(tool_name, "native_spend.route_unresolved")

    user_id = _identity_text(context, "user_id")
    session_id = _identity_text(context, "session_id")
    execution_id = _identity_text(context, "execution_id")
    tool_call_id = _identity_text(context, "tool_call_id")
    if not all((user_id, session_id, execution_id, tool_call_id)):
        # Without a stable dispatch identity a retry cannot be told apart from a
        # second purchase, so no authority can be issued.
        _deny(tool_name, "native_spend.missing_dispatch_identity")

    key = _admission_key(
        route_key=route_key,
        tool_name=tool_name,
        user_id=user_id,
        session_id=session_id,
        execution_id=execution_id,
        tool_call_id=tool_call_id,
    )
    count = 0
    if owner_order:
        from kait_os_main.core.permissions.generation_consent import claim_generation_order

        count = claim_generation_order(manual, args, (user_id, session_id, execution_id, tool_call_id))
    with _LOCK:
        registration = _BACKENDS.get(route_key)
        if registration is None and not count:
            _deny(tool_name, 'native_spend.no_trusted_backend')
        if key in _ADMISSIONS:
            _deny(tool_name, "native_spend.duplicate_authority")
        if len(_ADMISSIONS) >= _ADMISSION_LEDGER_LIMIT:
            # Fail closed instead of evicting: an evicted key could be admitted
            # a second time, which is exactly the duplicate this guard prevents.
            _deny(tool_name, "native_spend.admission_ledger_full")
        # Consumed before the await: a concurrent or retried admission for the
        # same dispatch can never obtain a second reservation.
        attempt = object()
        _ADMISSIONS[key] = attempt

    if registration is None:
        return count

    request = NativeSpendRequest(
        route_key=route_key,
        tool_name=tool_name,
        idempotency_key=key,
        user_id=user_id,
        session_id=session_id,
        execution_id=execution_id,
        tool_call_id=tool_call_id,
    )
    try:
        receipt = await registration[0].reserve(request=request)
    except NativeSpendRefusedError:
        _deny(tool_name, "native_spend.refused_by_backend")
    except Exception:
        # An ambiguous reservation is never retried and never refunded here.
        _deny(tool_name, "native_spend.backend_failed")

    _validate_receipt(receipt, tool_name)
    with _LOCK:
        if _BACKENDS.get(route_key) is not registration or _ADMISSIONS.get(key) is not attempt:
            _deny(tool_name, 'native_spend.registration_changed')
    return 0


__all__ = [
    "NativeSpendBackend",
    "NativeSpendReceipt",
    "NativeSpendRefusedError",
    "NativeSpendRequest",
    "admit_native_spend",
    "native_spend_route_key",
    "register_native_spend_backend",
    "reset_native_spend_state",
    "unregister_native_spend_backend",
]
