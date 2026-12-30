"""Generic immutable policy snapshot passed from admission to tool handlers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ToolPolicySnapshot:
    """One operation-scoped policy payload identified by its public domain."""

    domain: str
    payload: object


def get_policy_snapshot_payload(
    context: Mapping[str, object] | None,
    *,
    domain: str,
) -> object | None:
    """Return a domain payload only when the generic envelope matches."""

    if not isinstance(context, Mapping):
        return None
    snapshot = context.get("policy_snapshot")
    expected_domain = str(domain or "").strip().lower()
    snapshot_domain: object
    payload: object
    if isinstance(snapshot, ToolPolicySnapshot):
        snapshot_domain = snapshot.domain
        payload = snapshot.payload
    elif isinstance(snapshot, Mapping):
        snapshot_domain = snapshot.get("domain")
        payload = snapshot.get("payload")
    else:
        # Hot-reload can replace the dataclass object while an operation-scoped
        # instance from the previous module generation is still in flight.
        snapshot_domain = getattr(snapshot, "domain", None)
        payload = getattr(snapshot, "payload", None)
    if str(snapshot_domain or "").strip().lower() != expected_domain:
        return None
    return payload


__all__ = ["ToolPolicySnapshot", "get_policy_snapshot_payload"]
