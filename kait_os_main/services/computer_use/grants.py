"""Per-session app grants for Computer Use (``access_mode=grant``).

The authority is the only writer: ``request_access`` adds grants after the
owner approved the proposal at the shared Tool Gate and every proposed app,
measured again, still equals its ``list_apps`` entry. This module owns what a
grant is and how it is judged; the neutral policy only reads the resulting
``access_granted`` fact of a target (``contract_projection``).

* A grant is keyed by the measured stable identity (the host's normalized
  image path and/or package identity, ``MeasuredIdentity.grant_keys``), never
  by a name or a window. Categories and tiers are measured again at every
  decision; the strictest one wins, whatever the grant said.
* A grant belongs to (user, KAIT session) through its session object, to the
  AI instance that asked and to the session's lease generation. ``end``,
  ``cancel``, a lost lease and a new session drop it with the session.
* A policy snapshot narrower than the one a grant was approved under
  (connector off, ``open`` -> ``grant``, a lower category tier, a sensitive
  input or system key switch turned off, a stricter allow/ask/deny row) drops
  that grant before the call is judged.
"""

from __future__ import annotations

import dataclasses
import time
from datetime import UTC, datetime
from typing import Mapping

from kait_os_main.contracts.computer_use.access import (
    ACCESS_MODE_RANK,
    ComputerUseAccessEntry,
    normalize_access_mode,
)
from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_APP_TIERS
from kait_os_main.contracts.computer_use.categories import (
    CATEGORY_TIER_FIELDS,
    UNRESOLVED_APP_CATEGORY,
    limiting_category,
    normalize_tier,
)

from .decision_audit import config_digest
from .policy import configured_category_tiers
from .session_state import AppBinding, AppGrant, ComputerUseSession, MeasuredIdentity

_TIER_RANK = {tier: index for index, tier in enumerate(COMPUTER_USE_APP_TIERS)}
_POLICY_RANK = {"allow": 0, "ask": 1, "deny": 2}
# Switches whose "off" is the narrower setting.
_NARROWING_SWITCHES = ("allow_sensitive_field_input", "allow_system_key_combos")


def access_mode_of(config: object | None) -> str:
    """The call's access mode; no snapshot (or an unknown value) is ``grant``."""
    return normalize_access_mode(getattr(config, "access_mode", None))


def policy_basis(config: object | None) -> dict[str, object]:
    """The part of a snapshot a grant was approved under (plain data)."""
    if config is None:
        return {}
    try:
        data = dataclasses.asdict(config) if dataclasses.is_dataclass(config) else dict(config)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return {}
    return {key: value for key, value in data.items() if key != "idle_timeout_seconds"}


def policy_narrowed(before: Mapping[str, object], after: Mapping[str, object]) -> bool:
    """True when ``after`` allows less than ``before`` in any field a grant depends on."""
    if not before:
        return True
    if bool(before.get("enabled", True)) and not bool(after.get("enabled", True)):
        return True
    if (
        ACCESS_MODE_RANK[normalize_access_mode(after.get("access_mode"))]
        > ACCESS_MODE_RANK[normalize_access_mode(before.get("access_mode"))]
    ):
        return True
    for field in CATEGORY_TIER_FIELDS:
        if _TIER_RANK[normalize_tier(after.get(field))] < _TIER_RANK[normalize_tier(before.get(field))]:
            return True
    for switch in _NARROWING_SWITCHES:
        if before.get(switch) is True and after.get(switch) is not True:
            return True
    before_rows = before.get("dangerous_actions") if isinstance(before.get("dangerous_actions"), Mapping) else {}
    after_rows = after.get("dangerous_actions") if isinstance(after.get("dangerous_actions"), Mapping) else {}
    for action in set(before_rows) | set(after_rows):
        was = _POLICY_RANK.get(str(before_rows.get(action, "allow")), 2)
        now = _POLICY_RANK.get(str(after_rows.get(action, "deny")), 2)
        if now > was:
            return True
    return False


def drop_narrowed_grants(session: ComputerUseSession, config: object | None) -> int:
    """Drop every grant approved under a policy wider than this call's; count them."""
    if not session.grants or config is None:
        return 0
    current = policy_basis(config)
    dropped = [key for key, grant in session.grants.items() if policy_narrowed(grant.policy_basis, current)]
    for key in dropped:
        session.grants.pop(key, None)
    return len(dropped)


def _category_and_tier(identity: MeasuredIdentity | None, config: object | None) -> tuple[str, str]:
    categories = identity.categories if identity is not None else frozenset({UNRESOLVED_APP_CATEGORY})
    category, tier = limiting_category(categories, configured_category_tiers(config))
    return (category or "uncategorized"), tier


def public_app_entry(app: AppBinding, session: ComputerUseSession) -> dict[str, object]:
    """One ``list_apps`` entry: what the app is and what a grant would grant.

    ``display_name``, ``image_path`` (absent for a package-only identity),
    ``category`` (the one that sets the tier), ``tier`` and
    ``has_launch_args`` are the fields a ``request_access`` entry copies;
    ``grantable`` and ``granted`` are informative.
    """
    identity = app.identity
    category, tier = _category_and_tier(identity, session.call_policy)
    entry: dict[str, object] = {
        "app_ref": app.app_ref,
        "name": app.name,
        "display_name": app.name,
        "running": app.running,
        "active": app.active,
        "launchable": app.launch_identity is not None,
        "category": category,
        "tier": tier,
        "has_launch_args": bool(identity is not None and identity.launch_arguments),
        "grantable": bool(identity is not None and identity.grant_keys) and tier != "deny",
        "granted": session.holds_grant(identity),
    }
    if identity is not None and identity.image_path:
        entry["image_path"] = identity.image_path
    return entry


def entry_mismatch(entry: ComputerUseAccessEntry, public: Mapping[str, object]) -> str | None:
    """The first proposal field that differs from the app as measured now."""
    proposed = entry.to_dict()
    for field in ("app_ref", "display_name", "image_path", "category", "tier", "has_launch_args"):
        if proposed.get(field) != public.get(field):
            return field
    return None


def grant_for(
    app: AppBinding,
    public: Mapping[str, object],
    session: ComputerUseSession,
    *,
    ai_instance_id: str | None,
) -> tuple[str, AppGrant]:
    identity = app.identity
    assert identity is not None and identity.grant_keys
    grant = AppGrant(
        keys=frozenset(identity.grant_keys),
        display_name=str(public["display_name"]),
        image_path=public.get("image_path"),
        category=str(public["category"]),
        tier=str(public["tier"]),
        has_launch_args=bool(public["has_launch_args"]),
        ai_instance_id=ai_instance_id,
        owner_generation=session.owner_generation,
        granted_at=time.time(),
        policy_basis=policy_basis(session.call_policy),
        config_digest=config_digest(session.call_policy),
    )
    return min(identity.grant_keys), grant


def _iso(value: float | None) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat()


def public_grants(session: ComputerUseSession) -> list[dict[str, object]]:
    grants = []
    for grant in sorted(session.grants.values(), key=lambda item: (item.granted_at, item.display_name)):
        if grant.owner_generation != session.owner_generation:
            continue
        item: dict[str, object] = {
            "display_name": grant.display_name,
            "category": grant.category,
            "tier": grant.tier,
            "has_launch_args": grant.has_launch_args,
            "granted_at": _iso(grant.granted_at),
        }
        if grant.image_path:
            item["image_path"] = grant.image_path
        grants.append(item)
    return grants


def holder_summary(holder: object, *, user_id: str) -> dict[str, object]:
    """Who holds the host, as much as the caller may know.

    The same user learns which AI and since when; another user only that the
    computer is in use.
    """
    if str(getattr(holder, "user_id", "")) != str(user_id):
        return {"same_user": False}
    summary: dict[str, object] = {"same_user": True}
    ai = getattr(holder, "ai_instance_id", None)
    if isinstance(ai, str) and ai:
        summary["ai_instance_id"] = ai[:128]
    started = _iso(getattr(holder, "started_at", None))
    if started:
        summary["started_at"] = started
    return summary


def access_summary(
    session: ComputerUseSession | None,
    *,
    lease: Mapping[str, object],
    capabilities: Mapping[str, object],
) -> dict[str, object]:
    """``status`` (list_granted_applications) and ``request_access`` report this."""
    return {
        "mode": (session.access_mode if session is not None and session.access_mode else "unknown"),
        "grants": public_grants(session) if session is not None else [],
        "lease": dict(lease),
        "capabilities": dict(capabilities),
    }


__all__ = [
    "access_mode_of",
    "access_summary",
    "drop_narrowed_grants",
    "entry_mismatch",
    "grant_for",
    "holder_summary",
    "policy_basis",
    "policy_narrowed",
    "public_app_entry",
    "public_grants",
]
