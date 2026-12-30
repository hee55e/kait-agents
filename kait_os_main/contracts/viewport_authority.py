from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

SpatialMode = Literal["dock", "canvas"]
ViewportAuthorityProfile = Literal["collaborative_shell", "autonomous_terminal"]
AuthorityOwnerKind = Literal["human_owned", "ai_owned"]
ViewportHandoffPolicy = Literal["handoff_required", "operator_sticky"]
ViewportInterruptPolicy = Literal["user_preemptible", "explicit_interrupt_only"]


@dataclass(frozen=True, slots=True)
class ViewportAuthorityContract:
    spatial_mode: SpatialMode
    authority_profile: ViewportAuthorityProfile
    authority_owner_kind: AuthorityOwnerKind
    semantic_owner_id: str | None = None
    operator_ai_id: str | None = None
    handoff_policy: ViewportHandoffPolicy = "handoff_required"
    interrupt_policy: ViewportInterruptPolicy = "user_preemptible"
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "spatial_mode": self.spatial_mode,
            "authority_profile": self.authority_profile,
            "authority_owner_kind": self.authority_owner_kind,
        }
        if self.semantic_owner_id:
            payload["semantic_owner_id"] = self.semantic_owner_id
        if self.operator_ai_id:
            payload["operator_ai_id"] = self.operator_ai_id
        payload["handoff_policy"] = self.handoff_policy
        payload["interrupt_policy"] = self.interrupt_policy
        if self.owner_profile_id:
            payload["owner_profile_id"] = self.owner_profile_id
        if self.bound_ai_id:
            payload["bound_ai_id"] = self.bound_ai_id
        return payload


def _normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_spatial_mode(value: Any) -> SpatialMode | None:
    if value in {"dock", "canvas"}:
        return value
    return None


def normalize_authority_profile(value: Any) -> ViewportAuthorityProfile | None:
    if value in {"collaborative_shell", "autonomous_terminal"}:
        return value
    return None


def normalize_authority_owner_kind(value: Any) -> AuthorityOwnerKind | None:
    if value in {"human_owned", "ai_owned"}:
        return value
    return None


def normalize_handoff_policy(value: Any) -> ViewportHandoffPolicy | None:
    if value in {"handoff_required", "operator_sticky"}:
        return value
    return None


def normalize_interrupt_policy(value: Any) -> ViewportInterruptPolicy | None:
    if value in {"user_preemptible", "explicit_interrupt_only"}:
        return value
    return None


def derive_viewport_authority_contract(
    payload: dict[str, Any] | None = None,
    *,
    owner_profile_id: Any = None,
    bound_ai_id: Any = None,
) -> ViewportAuthorityContract:
    source = payload if isinstance(payload, dict) else {}

    spatial_mode = (
        normalize_spatial_mode(source.get("spatial_mode"))
        or ("canvas" if _normalize_text(source.get("canvas_node_id")) else "dock")
    )
    authority_profile = (
        normalize_authority_profile(source.get("authority_profile"))
        or ("autonomous_terminal" if spatial_mode == "canvas" else "collaborative_shell")
    )
    authority_owner_kind = (
        normalize_authority_owner_kind(source.get("authority_owner_kind"))
        or ("ai_owned" if authority_profile == "autonomous_terminal" else "human_owned")
    )

    semantic_owner_id = _normalize_text(source.get("semantic_owner_id"))
    operator_ai_id = (
        _normalize_text(source.get("operator_ai_id"))
        or _normalize_text(source.get("current_ai_id"))
        or _normalize_text(source.get("bound_ai_id"))
        or _normalize_text(source.get("bound_ai_instance_id"))
    )
    effective_owner_profile_id = _normalize_text(owner_profile_id) or _normalize_text(source.get("owner_profile_id"))
    effective_bound_ai_id = (
        _normalize_text(bound_ai_id)
        or _normalize_text(source.get("bound_ai_id"))
        or _normalize_text(source.get("bound_ai_instance_id"))
    )

    if semantic_owner_id is None:
        if authority_owner_kind == "ai_owned":
            semantic_owner_id = (
                _normalize_text(source.get("canvas_target_ai_id"))
                or _normalize_text(source.get("current_ai_id"))
                or effective_bound_ai_id
                or effective_owner_profile_id
            )
        else:
            semantic_owner_id = (
                _normalize_text(source.get("current_user_id"))
                or _normalize_text(source.get("fallback_owner_profile_id"))
                or effective_owner_profile_id
            )

    if authority_profile == "autonomous_terminal":
        effective_owner_profile_id = semantic_owner_id or effective_owner_profile_id
        effective_bound_ai_id = semantic_owner_id or effective_bound_ai_id
    else:
        effective_owner_profile_id = semantic_owner_id or effective_owner_profile_id
        effective_bound_ai_id = (
            _normalize_text(source.get("current_ai_id"))
            or effective_bound_ai_id
        )

    handoff_policy = (
        normalize_handoff_policy(source.get("handoff_policy"))
        or ("operator_sticky" if authority_profile == "autonomous_terminal" else "handoff_required")
    )
    interrupt_policy = (
        normalize_interrupt_policy(source.get("interrupt_policy"))
        or ("explicit_interrupt_only" if authority_profile == "autonomous_terminal" else "user_preemptible")
    )

    if authority_profile == "autonomous_terminal":
        operator_ai_id = operator_ai_id or semantic_owner_id or effective_bound_ai_id
    elif operator_ai_id is None:
        operator_ai_id = effective_bound_ai_id

    return ViewportAuthorityContract(
        spatial_mode=spatial_mode,
        authority_profile=authority_profile,
        authority_owner_kind=authority_owner_kind,
        semantic_owner_id=semantic_owner_id,
        operator_ai_id=operator_ai_id,
        handoff_policy=handoff_policy,
        interrupt_policy=interrupt_policy,
        owner_profile_id=effective_owner_profile_id,
        bound_ai_id=effective_bound_ai_id,
    )


def build_viewport_authority_state(
    payload: dict[str, Any] | None = None,
    *,
    owner_profile_id: Any = None,
    bound_ai_id: Any = None,
) -> dict[str, Any]:
    return derive_viewport_authority_contract(
        payload,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    ).to_dict()
