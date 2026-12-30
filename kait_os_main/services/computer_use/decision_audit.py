"""Structured audit records of Computer Use policy decisions.

One bounded record per decision, written to this module's logger at INFO:

* ``refused``: a call the neutral policy (mandatory category, unmeasured
  identity, elevation, secure field, app tier, key chord), the controller
  privilege check or a per-event guard stop refused;
* ``allowed``: an input call admitted against its target's tier, right before
  dispatch (once per call);
* ``withheld``: a listing's summary of what it did not offer, by decision
  source (no per-item detail);
* ``granted`` / ``grant_refused`` / ``grants_dropped``: a ``request_access``
  that granted apps, one that granted nothing (stale or refused entry), and
  grants a narrower policy snapshot dropped (``access_mode=grant``).

A record names the decision source, the error code and rule, the deciding
category and tiers, a digest of the call's ``COMPUTER_USE_CONFIG`` snapshot
(which settings decided, without the settings themselves) and the target's
measured identity (``MeasuredIdentity``: categories, elevation, window class
and its ``facts``). The image path is reduced to its file name and a short
digest (a full path carries the user name); window titles and captions are
never written. The public result envelope still carries only the code and
the bounded details (``authority_results._public_error``).

The same payload is attached to the log record as ``computer_use_decision``
for structured handlers and tests.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import ntpath
from typing import Any, Iterable, Mapping

from kait_os_main.contracts.computer_use.categories import MANDATORY_APP_CATEGORIES
from kait_os_main.contracts.computer_use.errors import (
    ComputerUseErrorCode,
    ComputerUseErrorContract,
    ComputerUseGuardStop,
)

from .session_state import MeasuredIdentity

logger = logging.getLogger(__name__)

_MAX_FACTS = 32
_MAX_VALUE = 128
_MAX_CATEGORIES = 16

_KEY_CHORD_CAUSES = frozenset({"system_key_combo", "protected_key_chord", "key_chord_unclassified"})
_CONTROLLER_CAUSES = frozenset({"controller_elevated", "controller_privilege_unknown"})
_GUARD_CAUSES = frozenset(stop.value for stop in ComputerUseGuardStop)

# Decision sources this audit records (others, e.g. a stale observation, are
# not classification, tier or grant decisions).
AUDITED_SOURCES = frozenset(
    {"mandatory", "unresolved", "elevation", "sensitive_field", "tier", "key_chord", "guard", "controller", "grant"}
)


def _bounded(value: object, limit: int = _MAX_VALUE) -> str:
    return str(value)[:limit]


def config_digest(config: object | None) -> str | None:
    """A short digest of one call's policy snapshot (None: no snapshot)."""
    if config is None:
        return None
    try:
        data = dataclasses.asdict(config) if dataclasses.is_dataclass(config) else dict(config)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    encoded = json.dumps(data, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def decision_source(error: ComputerUseErrorContract | Mapping[str, Any]) -> str:
    """Which kind of decision refused (``other`` when it is not audited)."""
    if isinstance(error, ComputerUseErrorContract):
        code, details = error.code.value, dict(error.details or {})
    else:
        code, details = str(error.get("code") or ""), dict(error.get("details") or {})
    rule, cause = details.get("matched_rule"), details.get("cause")
    if rule == "credential_element":
        return "sensitive_field"
    if cause in _GUARD_CAUSES:
        return "guard"
    if rule in MANDATORY_APP_CATEGORIES:
        return "mandatory"
    if rule == "target_elevated" or cause == "target_elevation_unknown":
        return "elevation"
    if code == ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED.value:
        return "unresolved"
    if cause == "app_tier":
        return "tier"
    if cause == "app_not_granted" or code == ComputerUseErrorCode.ACCESS_PROPOSAL_STALE.value:
        return "grant"
    if cause in _KEY_CHORD_CAUSES:
        return "key_chord"
    if cause in _CONTROLLER_CAUSES:
        return "controller"
    return "other"


def target_summary(identity: MeasuredIdentity | None, *, kind: str) -> dict[str, Any]:
    """The measured identity of one target, bounded and without paths or titles."""
    summary: dict[str, Any] = {"kind": _bounded(kind, 16)}
    if not isinstance(identity, MeasuredIdentity):
        summary["measured"] = False
        return summary
    summary.update(
        measured=True,
        categories=sorted(identity.categories)[:_MAX_CATEGORIES],
        elevation=identity.elevation.value,
        command_surface=identity.command_surface,
        secure_input=identity.secure_input,
    )
    if identity.surface_class:
        summary["surface_class"] = _bounded(identity.surface_class, 64)
    facts: dict[str, str] = {}
    for key, value in identity.facts:
        if len(facts) >= _MAX_FACTS:
            break
        key = _bounded(key, 48)
        if key.endswith("image"):
            prefix = key[: -len("image")]
            if value:
                normalized = ntpath.normcase(ntpath.normpath(str(value)))
                facts[f"{prefix}image_name"] = _bounded(ntpath.basename(normalized))
                facts[f"{prefix}image_digest"] = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
            continue
        facts[key] = _bounded(value)
    summary["facts"] = facts
    return summary


def _emit(payload: dict[str, Any]) -> dict[str, Any]:
    payload = {"event": "computer_use_decision", **payload}
    logger.info(
        "computer_use_decision %s",
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
        extra={"computer_use_decision": payload},
    )
    return payload


def record_refusal(
    *,
    action: str,
    error: ComputerUseErrorContract,
    config: object | None,
    identity: MeasuredIdentity | None = None,
    target_kind: str = "none",
) -> dict[str, Any] | None:
    """Audit one refusal; returns the record, or None when it is not audited."""
    source = decision_source(error)
    if source not in AUDITED_SOURCES:
        return None
    details = dict(error.details or {})
    payload: dict[str, Any] = {
        "action": _bounded(action, 64),
        "outcome": "refused",
        "source": source,
        "code": error.code.value,
        "rule": _bounded(details.get("matched_rule") or details.get("cause") or "", 64),
        "config_digest": config_digest(config),
        "target": target_summary(identity, kind=target_kind),
    }
    for key in ("category", "tier", "required_tier", "controller"):
        if isinstance(details.get(key), str):
            payload[key] = _bounded(details[key], 64)
    return _emit(payload)


def record_allowed(
    *,
    action: str,
    config: object | None,
    identity: MeasuredIdentity | None,
    target_kind: str,
    tier: str,
    required_tier: str,
    category: str | None,
) -> dict[str, Any]:
    """Audit one admitted input call (the target's tier covered the action)."""
    return _emit(
        {
            "action": _bounded(action, 64),
            "outcome": "allowed",
            "source": "tier",
            "category": _bounded(category or "uncategorized", 64),
            "tier": _bounded(tier, 16),
            "required_tier": _bounded(required_tier, 16),
            "config_digest": config_digest(config),
            "target": target_summary(identity, kind=target_kind),
        }
    )


def record_withheld(
    *,
    action: str,
    offered: int,
    withheld: Mapping[str, int],
    categories: Iterable[str],
    config: object | None,
) -> dict[str, Any] | None:
    """Audit what one listing did not offer (a summary; None if nothing)."""
    counts = {str(source): int(count) for source, count in withheld.items() if count}
    if not counts:
        return None
    return _emit(
        {
            "action": _bounded(action, 64),
            "outcome": "withheld",
            "offered": int(offered),
            "withheld": counts,
            "categories": sorted(set(categories))[:_MAX_CATEGORIES],
            "config_digest": config_digest(config),
        }
    )


def record_grants(
    *,
    outcome: str,
    config: object | None,
    identities: Iterable[MeasuredIdentity | None] = (),
    count: int = 0,
    reason: str | None = None,
) -> dict[str, object]:
    """Audit a grant change (``granted``, ``grant_refused``, ``grants_dropped``)."""
    payload: dict[str, object] = {
        "action": "request_access",
        "outcome": _bounded(outcome, 32),
        "source": "grant",
        "count": int(count),
        "config_digest": config_digest(config),
        "targets": [target_summary(identity, kind="app") for identity in list(identities)[:16]],
    }
    if reason:
        payload["rule"] = _bounded(reason, 64)
    return _emit(payload)


__all__ = [
    "AUDITED_SOURCES",
    "config_digest",
    "decision_source",
    "record_allowed",
    "record_grants",
    "record_refusal",
    "record_withheld",
    "target_summary",
]
