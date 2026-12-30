from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .context import BrowserToolScope
from .response_compaction import _normalize_id

if TYPE_CHECKING:
    from kait_os_main.contracts.browser import BrowserSessionContract, SurfaceSessionContract
    from kait_os_main.services.browser.authority import BrowserAuthorityService


class BrowserExplicitTargetMismatch(LookupError):
    """Explicit browser target resolved to a different runtime session."""

    error_code = "browser_scope_mismatch"

    def __init__(self, *, requested_ids: set[str], resolved_ids: set[str]) -> None:
        self.requested_ids = sorted(requested_ids)
        self.resolved_ids = sorted(resolved_ids)
        super().__init__(
            "Explicit browser session target resolved to a different session "
            f"(requested={self.requested_ids}, resolved={self.resolved_ids})."
        )

    def to_browser_error_payload(self, *, action: str) -> dict[str, object]:
        return {
            "ok": False,
            "action": action,
            "error": str(self),
            "error_code": self.error_code,
            "requested_session_ids": list(self.requested_ids),
            "resolved_session_ids": list(self.resolved_ids),
        }


def runtime_scope_for_resolved_target(
    caller_scope: BrowserToolScope,
    target: object,
) -> BrowserToolScope:
    """Use admitted target scope for runtime routing while preserving caller attribution."""

    if isinstance(target, dict):
        payload = target
    else:
        to_dict = getattr(target, "to_dict", None)
        payload = to_dict() if callable(to_dict) else {}
        if not isinstance(payload, dict):
            payload = {}
    return BrowserToolScope(
        user_id=_normalize_id(payload.get("user_id"))
        or getattr(caller_scope, "user_id", None),
        owner_profile_id=_normalize_id(payload.get("owner_profile_id"))
        or getattr(caller_scope, "owner_profile_id", None),
        bound_ai_id=_normalize_id(payload.get("bound_ai_id"))
        or getattr(caller_scope, "bound_ai_id", None),
        semantic_owner_id=getattr(caller_scope, "semantic_owner_id", None),
        operator_ai_id=getattr(caller_scope, "operator_ai_id", None),
        handoff_policy=getattr(caller_scope, "handoff_policy", None),
        interrupt_policy=getattr(caller_scope, "interrupt_policy", None),
        browser_workspace_id=_normalize_id(payload.get("browser_workspace_id"))
        or getattr(caller_scope, "browser_workspace_id", None),
    )


def resolve_existing_browser_session_identifier(
    *,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> str | None:
    return browser_session_id or surface_session_id


def requested_discovery_ids(
    *,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> set[str]:
    return {
        identifier
        for identifier in (
            _normalize_id(viewport_id),
            _normalize_id(browser_session_id),
            _normalize_id(surface_session_id),
        )
        if identifier is not None
    }


def session_ids_from_payload(session: dict[str, object]) -> set[str]:
    ids = {
        _normalize_id(session.get("session_id")),
        _normalize_id(session.get("viewport_id")),
        _normalize_id(session.get("browser_session_id")),
        _normalize_id(session.get("surface_session_id")),
    }
    return {identifier for identifier in ids if identifier is not None}


def session_matches_requested_discovery_ids(
    session: dict[str, object],
    requested_ids: set[str],
) -> bool:
    return bool(requested_ids and session_ids_from_payload(session).intersection(requested_ids))


def assert_explicit_target_resolved_exactly(
    *,
    requested_ids: set[str],
    browser_session: BrowserSessionContract,
    surface_session: SurfaceSessionContract,
) -> None:
    normalized_requested_ids = {
        identifier
        for identifier in {_normalize_id(value) for value in requested_ids}
        if identifier
    }
    if not normalized_requested_ids:
        return
    resolved_ids: set[str] = set()
    browser_payload = (
        browser_session.to_dict()
        if callable(getattr(browser_session, "to_dict", None))
        else None
    )
    surface_payload = (
        surface_session.to_dict()
        if callable(getattr(surface_session, "to_dict", None))
        else None
    )
    if isinstance(browser_payload, dict):
        resolved_ids.update(session_ids_from_payload(browser_payload))
        resolved_ids.add(_normalize_id(getattr(browser_session, "browser_session_id", None)) or "")
    if isinstance(surface_payload, dict):
        resolved_ids.update(session_ids_from_payload(surface_payload))
        resolved_ids.add(_normalize_id(getattr(surface_session, "surface_session_id", None)) or "")
    resolved_ids = {identifier for identifier in resolved_ids if identifier}
    if not normalized_requested_ids.issubset(resolved_ids):
        raise BrowserExplicitTargetMismatch(
            requested_ids=normalized_requested_ids,
            resolved_ids=resolved_ids,
        )


def select_discovered_browser_session(
    *,
    service: BrowserAuthorityService,
    sessions: list[dict[str, object]],
    scope: BrowserToolScope,
) -> dict[str, object] | None:
    return service.select_session_candidate(
        sessions,
        preferred_user_id=scope.user_id,
    )


async def resolve_explicit_browser_session_access(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    target_session_id: str,
    allow_same_user_session_sharing: bool,
) -> tuple[BrowserSessionContract, SurfaceSessionContract, BrowserToolScope]:
    """Resolve one explicit target through the canonical access contract when available."""

    resolve_access = getattr(service, "resolve_existing_session_access", None)
    if callable(resolve_access):
        access = await resolve_access(
            target_session_id,
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        )
        browser_session = access.browser_session
        surface_session = access.surface_session
        runtime_scope = BrowserToolScope(
            user_id=_normalize_id(access.user_id) or scope.user_id,
            owner_profile_id=_normalize_id(access.owner_profile_id) or scope.owner_profile_id,
            bound_ai_id=_normalize_id(access.bound_ai_id) or scope.bound_ai_id,
            semantic_owner_id=scope.semantic_owner_id,
            operator_ai_id=scope.operator_ai_id,
            handoff_policy=scope.handoff_policy,
            interrupt_policy=scope.interrupt_policy,
            browser_workspace_id=_normalize_id(getattr(access, "browser_workspace_id", None))
            or _normalize_id(surface_session.to_dict().get("browser_workspace_id"))
            or _normalize_id(browser_session.to_dict().get("browser_workspace_id"))
            or scope.browser_workspace_id,
        )
        return browser_session, surface_session, runtime_scope

    browser_session, surface_session = await service.resolve_existing_session(
        target_session_id,
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
    )
    return (
        browser_session,
        surface_session,
        runtime_scope_for_resolved_target(scope, surface_session),
    )


async def resolve_browser_target(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
    allow_same_user_session_sharing: bool = True,
    allow_implicit_session: bool = False,
    select_candidate: Callable[..., dict[str, object] | None] = select_discovered_browser_session,
) -> tuple[BrowserSessionContract, SurfaceSessionContract, BrowserToolScope]:
    target_session_id = resolve_existing_browser_session_identifier(
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )
    requested_ids = requested_discovery_ids(
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )
    if target_session_id is not None:
        browser_session, surface_session, runtime_scope = await resolve_explicit_browser_session_access(
            service=service,
            scope=scope,
            target_session_id=target_session_id,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        )
        assert_explicit_target_resolved_exactly(
            requested_ids=requested_ids,
            browser_session=browser_session,
            surface_session=surface_session,
        )
        return browser_session, surface_session, runtime_scope

    if viewport_id:
        browser_session, surface_session, runtime_scope = await resolve_explicit_browser_session_access(
            service=service,
            scope=scope,
            target_session_id=viewport_id,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        )
        assert_explicit_target_resolved_exactly(
            requested_ids=requested_ids,
            browser_session=browser_session,
            surface_session=surface_session,
        )
        return browser_session, surface_session, runtime_scope

    if not allow_implicit_session:
        raise ValueError("session_id is required for this browser action")

    discovered_sessions = await service.discover_sessions(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        allow_same_user_session_sharing=False,
    )
    candidate = select_candidate(
        service=service,
        sessions=discovered_sessions,
        scope=scope,
    )
    if candidate is None:
        raise ValueError("session_id is required for this browser action")
    candidate_runtime_scope = runtime_scope_for_resolved_target(scope, candidate)
    browser_session, surface_session = await service.resolve_existing_session(
        candidate["browser_session_id"],
        user_id=candidate_runtime_scope.user_id,
        owner_profile_id=candidate_runtime_scope.owner_profile_id,
        bound_ai_id=candidate_runtime_scope.bound_ai_id,
    )
    return browser_session, surface_session, candidate_runtime_scope


__all__ = [
    "BrowserExplicitTargetMismatch",
    "assert_explicit_target_resolved_exactly",
    "requested_discovery_ids",
    "resolve_browser_target",
    "resolve_existing_browser_session_identifier",
    "resolve_explicit_browser_session_access",
    "runtime_scope_for_resolved_target",
    "select_discovered_browser_session",
    "session_ids_from_payload",
    "session_matches_requested_discovery_ids",
]
