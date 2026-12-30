from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import logging
import threading
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from kait_os_main.db_models.provider_oauth_account_affinity import ProviderOAuthAccountAffinity
from kait_os_main.db_models.provider_oauth_profile import ProviderOAuthProfile
from kait_os_main.db_models.provider_oauth_selection_cursor import ProviderOAuthSelectionCursor
from kait_os_main.schemas.provider_oauth_profile import (
    OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH,
    OAUTH_SELECTION_MODEL_MAX_LENGTH,
    OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH,
    normalize_oauth_auth_mode,
    normalize_oauth_profile_id,
    normalize_oauth_provider,
    validate_sticky_oauth_profile_ring,
)

from .contracts import OAuthAccountRuntimeSnapshot
from .manager import OAuthAccountRuntimeManager

from .rollout import get_oauth_multi_account_rollout

logger = logging.getLogger(__name__)

OAuthAccountSelectionStrategy = Literal["fixed", "fill_first", "round_robin", "sticky_failover"]

_STICKY_POLICY_SCOPE_TYPE = "sticky_policy"
_STICKY_POLICY_SCOPE_ID = "active"


@dataclass(frozen=True, slots=True)
class OAuthAccountPolicyProfile:
    profile_id: str
    enabled: bool = True
    priority: int | None = None


@dataclass(frozen=True, slots=True)
class OAuthAccountSelectionPolicy:
    strategy: OAuthAccountSelectionStrategy = "fixed"
    profiles: tuple[OAuthAccountPolicyProfile, ...] = ()
    session_affinity: bool = True
    policy_key: str | None = None
    anchor_profile_id: str | None = None

    @classmethod
    def from_config(
        cls,
        value: Any,
        *,
        legacy_profile_id: str | None = None,
    ) -> "OAuthAccountSelectionPolicy":
        rollout = get_oauth_multi_account_rollout()
        if not isinstance(value, dict):
            return cls(
                strategy="fixed",
                profiles=(OAuthAccountPolicyProfile(normalize_oauth_profile_id(legacy_profile_id)),),
            )
        strategy = str(value.get("strategy") or "fixed").strip().lower()
        if strategy not in {"fixed", "fill_first", "round_robin", "sticky_failover"}:
            raise ValueError(f"Unsupported OAuth account selection strategy: {strategy}")
        if strategy != "fixed" and not rollout.automatic_selection_enabled:
            strategy = "fixed"
        profiles: list[OAuthAccountPolicyProfile] = []
        for raw in value.get("profiles") or []:
            if not isinstance(raw, dict) or not raw.get("profile_id"):
                continue
            priority = raw.get("priority")
            try:
                normalized_priority = int(priority) if priority is not None else None
            except (TypeError, ValueError):
                raise ValueError(f"Invalid OAuth account policy priority for {raw.get('profile_id')}") from None
            profiles.append(
                OAuthAccountPolicyProfile(
                    profile_id=normalize_oauth_profile_id(str(raw.get("profile_id"))),
                    enabled=raw.get("enabled") is not False,
                    priority=normalized_priority,
                )
            )
        if strategy == "fixed" and not profiles:
            profiles.append(OAuthAccountPolicyProfile(normalize_oauth_profile_id(legacy_profile_id)))
        policy_key = str(value.get("policy_key") or value.get("id") or "").strip() or None
        if policy_key and len(policy_key) > OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH:
            raise ValueError(
                "OAuth account policy_key must be at most "
                f"{OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH} characters"
            )
        anchor_profile_id = None
        if strategy == "sticky_failover":
            anchor_profile_id = validate_sticky_oauth_profile_ring(
                [item.profile_id for item in profiles],
                value.get("anchor_profile_id"),
            )
        return cls(
            strategy=strategy,  # type: ignore[arg-type]
            profiles=tuple(profiles),
            session_affinity=value.get("session_affinity") is not False,
            policy_key=policy_key,
            anchor_profile_id=anchor_profile_id,
        )

    def sticky_ring_profile_ids(self) -> tuple[str, ...]:
        if self.strategy != "sticky_failover":
            return ()
        profile_ids = tuple(normalize_oauth_profile_id(item.profile_id) for item in self.profiles)
        validate_sticky_oauth_profile_ring(profile_ids, self.anchor_profile_id)
        return profile_ids

    def stable_key(self) -> str:
        if self.policy_key and len(self.policy_key) > OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH:
            raise ValueError(
                "OAuth account policy_key must be at most "
                f"{OAUTH_SELECTION_POLICY_KEY_MAX_LENGTH} characters"
            )
        if self.policy_key and self.strategy != "sticky_failover":
            return self.policy_key
        payload = {
            "strategy": self.strategy,
            "profiles": [
                {"profile_id": item.profile_id, "enabled": item.enabled, "priority": item.priority}
                for item in self.profiles
            ],
        }
        if self.strategy == "sticky_failover":
            self.sticky_ring_profile_ids()
            payload["anchor_profile_id"] = normalize_oauth_profile_id(self.anchor_profile_id)
            payload["policy_key"] = self.policy_key
        digest = hashlib.blake2b(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            digest_size=12,
        ).hexdigest()
        return f"policy_{digest}"


@dataclass(frozen=True, slots=True)
class OAuthAccountSelectionContext:
    user_id: UUID
    provider: str
    auth_mode: str
    model: str | None = None
    requested_profile_id: str | None = None
    invocation_id: str | None = None
    session_id: str | None = None

    continuation_id: str | None = None
    websocket_id: str | None = None
    strategy: OAuthAccountSelectionStrategy = "fixed"
    policy: OAuthAccountSelectionPolicy | None = None
    sticky_attempt_profile_id: str | None = None
    sticky_expected_active_profile_id: str | None = None

    def effective_policy(self) -> OAuthAccountSelectionPolicy:
        if self.policy is not None:
            return self.policy
        return OAuthAccountSelectionPolicy(
            strategy=self.strategy,
            profiles=(OAuthAccountPolicyProfile(normalize_oauth_profile_id(self.requested_profile_id)),),
        )


@dataclass(frozen=True, slots=True)
class OAuthSelectedAccount:
    user_id: UUID
    provider: str
    auth_mode: str
    profile_id: str
    oauth_profile_id: UUID
    provider_account_id: str | None
    display_name: str
    strategy: OAuthAccountSelectionStrategy
    invocation_id: str | None
    session_id: str | None

    continuation_id: str | None
    selected_at: datetime
    runtime: OAuthAccountRuntimeSnapshot
    sticky_expected_active_profile_id: str | None = None

    def as_audit_dict(self) -> dict[str, Any]:
        return {
            "event": "oauth_account_selected",
            "user_id": str(self.user_id),
            "provider": self.provider,
            "auth_mode": self.auth_mode,
            "profile_id": self.profile_id,
            "oauth_profile_id": str(self.oauth_profile_id),
            "provider_account_id": self.provider_account_id,
            "strategy": self.strategy,
            "invocation_id": self.invocation_id,
            "session_id": self.session_id,

            "continuation_id": self.continuation_id,
            "selected_at": self.selected_at.isoformat().replace("+00:00", "Z"),
            "runtime_status": self.runtime.status,
            "sticky_expected_active_profile_id": self.sticky_expected_active_profile_id,
        }


class OAuthAccountSelectionError(RuntimeError):
    def __init__(
        self,
        *,
        internal_code: str,
        provider: str,
        profile_id: str,
        user_message: str,
        retryable: bool = False,
        relogin_required: bool = False,
        retry_after_seconds: float | None = None,
        safe_to_failover: bool = False,
    ) -> None:
        super().__init__(user_message)
        self.internal_code = internal_code
        self.code = internal_code
        self.provider = provider
        self.profile_id = profile_id
        self.retryable = retryable
        self.relogin_required = relogin_required
        self.retry_after_seconds = retry_after_seconds
        self.safe_to_failover = safe_to_failover
        self.user_message = user_message

    def as_dict(self) -> dict[str, Any]:
        return {
            "internal_code": self.internal_code,
            "provider": self.provider,
            "profile_id": self.profile_id,
            "retryable": self.retryable,
            "relogin_required": self.relogin_required,
            "retry_after_seconds": self.retry_after_seconds,
            "safe_to_failover": self.safe_to_failover,
            "user_message": self.user_message,
        }


@dataclass(frozen=True, slots=True)
class _AvailableCandidate:
    record: ProviderOAuthProfile
    priority: int
    runtime: OAuthAccountRuntimeSnapshot


class OAuthAccountSelector:
    """Owns OAuth account selection and sticky policy-active CAS, not token transport."""

    def __init__(self, engine: Any | None = None) -> None:
        self._engine = engine
        self._pin_lock = threading.RLock()
        self._cursor_lock = threading.RLock()
        self._pins: dict[tuple[str, ...], OAuthSelectedAccount] = {}

    def _get_engine(self):
        return self._engine or APIKeyManager._get_sync_engine()

    @staticmethod
    def _affinity_scope(context: OAuthAccountSelectionContext) -> tuple[str, str] | None:
        policy = context.effective_policy()
        if policy.strategy == "sticky_failover" or not policy.session_affinity:
            return None
        for scope_type, identity in (
            ("websocket", context.websocket_id),
            ("continuation", context.continuation_id),
            ("session", context.session_id),
            ("invocation", context.invocation_id),
        ):
            normalized = str(identity or "").strip()
            if normalized:
                if len(normalized) > OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH:
                    raise ValueError(
                        f"OAuth {scope_type} affinity identity must be at most "
                        f"{OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH} characters"
                    )
                return scope_type, normalized
        return None

    @staticmethod
    def _durable_model(context: OAuthAccountSelectionContext) -> str:
        model = str(context.model or "")
        if len(model) > OAUTH_SELECTION_MODEL_MAX_LENGTH:
            raise ValueError(
                "OAuth account selection model must be at most "
                f"{OAUTH_SELECTION_MODEL_MAX_LENGTH} characters"
            )
        return model

    @classmethod
    def _pin_key(cls, context: OAuthAccountSelectionContext) -> tuple[str, ...] | None:
        policy = context.effective_policy()
        if policy.strategy == "sticky_failover":
            scope_id = str(context.invocation_id or "").strip()
            if not scope_id:
                return None
            if len(scope_id) > OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH:
                raise ValueError(
                    "OAuth invocation affinity identity must be at most "
                    f"{OAUTH_AFFINITY_SCOPE_ID_MAX_LENGTH} characters"
                )
            scope = ("invocation", scope_id)
        else:
            scope = cls._affinity_scope(context)
            if scope is None:
                return None
        scope_type, scope_id = scope
        return (
            str(context.user_id),
            normalize_oauth_provider(context.provider),
            normalize_oauth_auth_mode(context.auth_mode),
            str(context.model or ""),
            scope_type,
            scope_id,
            policy.stable_key(),
        )

    @staticmethod
    def _cooldown_retry_after(snapshot: OAuthAccountRuntimeSnapshot, now: datetime) -> float | None:
        if snapshot.cooldown_until is None:
            return None
        return max((snapshot.cooldown_until - now).total_seconds(), 0.0)

    @classmethod
    def _raise_unavailable(
        cls,
        *,
        provider: str,
        profile_id: str,
        snapshot: OAuthAccountRuntimeSnapshot,
        now: datetime,
    ) -> None:
        if snapshot.status == "disabled":
            raise OAuthAccountSelectionError(
                internal_code="oauth_account_disabled",
                provider=provider,
                profile_id=profile_id,
                user_message=f"OAuth account '{profile_id}' is disabled.",
            )
        if snapshot.status == "reauth_required":
            raise OAuthAccountSelectionError(
                internal_code="oauth_reauth_required",
                provider=provider,
                profile_id=profile_id,
                user_message=f"OAuth account '{profile_id}' must be connected again.",
                relogin_required=True,
            )
        if snapshot.status == "cooldown":
            raise OAuthAccountSelectionError(
                internal_code="oauth_account_cooldown",
                provider=provider,
                profile_id=profile_id,
                user_message=f"OAuth account '{profile_id}' is temporarily cooling down.",
                retryable=True,
                retry_after_seconds=cls._cooldown_retry_after(snapshot, now),
            )
        raise OAuthAccountSelectionError(
            internal_code="oauth_no_account_available",
            provider=provider,
            profile_id=profile_id,
            user_message=f"OAuth account '{profile_id}' is unavailable.",
        )

    @staticmethod
    def _policy_overrides(policy: OAuthAccountSelectionPolicy) -> dict[str, OAuthAccountPolicyProfile]:
        return {item.profile_id: item for item in policy.profiles}

    def _load_records(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
    ) -> list[ProviderOAuthProfile]:
        overrides = self._policy_overrides(policy)
        with Session(engine) as session:
            stmt = select(ProviderOAuthProfile).where(
                and_(
                    ProviderOAuthProfile.user_id == context.user_id,
                    ProviderOAuthProfile.provider == provider,
                    ProviderOAuthProfile.auth_mode == auth_mode,
                )
            )
            if overrides:
                stmt = stmt.where(ProviderOAuthProfile.profile_id.in_(tuple(overrides)))
            records = list(session.execute(stmt).scalars().all())
            for record in records:
                session.expunge(record)
        return records

    def _available_candidates(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        now: datetime,
        *,
        excluded_profile_ids: set[str] | None = None,
    ) -> list[_AvailableCandidate]:
        overrides = self._policy_overrides(policy)
        excluded = {normalize_oauth_profile_id(value) for value in (excluded_profile_ids or set())}
        available: list[_AvailableCandidate] = []
        for record in self._load_records(engine, context, policy, provider, auth_mode):
            if record.profile_id in excluded:
                continue
            override = overrides.get(record.profile_id)
            enabled = bool(record.enabled) and (override.enabled if override is not None else True)
            priority = override.priority if override is not None and override.priority is not None else int(record.priority)
            snapshot = OAuthAccountRuntimeManager.snapshot_sync(
                engine,
                context.user_id,
                provider,
                auth_mode,
                record.profile_id,
                enabled=enabled,
                model=context.model,
                now=now,
            )
            if snapshot.unavailable:
                continue
            available.append(_AvailableCandidate(record=record, priority=priority, runtime=snapshot))
        if not available:
            return []
        highest_priority = max(candidate.priority for candidate in available)
        group = [candidate for candidate in available if candidate.priority == highest_priority]
        return sorted(
            group,
            key=lambda candidate: (
                str(candidate.record.provider_account_id or ""),
                candidate.record.profile_id,
                str(candidate.record.oauth_profile_id),
            ),
        )

    def _policy_candidate_map(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        now: datetime,
    ) -> dict[str, _AvailableCandidate]:
        overrides = self._policy_overrides(policy)
        candidates: dict[str, _AvailableCandidate] = {}
        for record in self._load_records(engine, context, policy, provider, auth_mode):
            override = overrides.get(record.profile_id)
            enabled = bool(record.enabled) and (override.enabled if override is not None else True)
            priority = override.priority if override is not None and override.priority is not None else int(record.priority)
            runtime = OAuthAccountRuntimeManager.snapshot_sync(
                engine,
                context.user_id,
                provider,
                auth_mode,
                record.profile_id,
                enabled=enabled,
                model=context.model,
                now=now,
            )
            candidates[record.profile_id] = _AvailableCandidate(
                record=record,
                priority=priority,
                runtime=runtime,
            )
        return candidates

    def _ensure_sticky_policy_active(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        *,
        now: datetime,
    ) -> str:
        ring = policy.sticky_ring_profile_ids()
        anchor_profile_id = normalize_oauth_profile_id(policy.anchor_profile_id)
        records = self._load_records(engine, context, policy, provider, auth_mode)
        anchor = next((record for record in records if record.profile_id == anchor_profile_id), None)
        if anchor is None:
            raise OAuthAccountSelectionError(
                internal_code="oauth_no_account_available",
                provider=provider,
                profile_id=anchor_profile_id,
                user_message=f"Sticky failover anchor account '{anchor_profile_id}' does not exist.",
            )
        model = self._durable_model(context)
        policy_key = policy.stable_key()
        with Session(engine) as session:
            stmt = select(ProviderOAuthAccountAffinity).where(
                and_(
                    ProviderOAuthAccountAffinity.user_id == context.user_id,
                    ProviderOAuthAccountAffinity.provider == provider,
                    ProviderOAuthAccountAffinity.auth_mode == auth_mode,
                    ProviderOAuthAccountAffinity.model == model,
                    ProviderOAuthAccountAffinity.policy_key == policy_key,
                    ProviderOAuthAccountAffinity.scope_type == _STICKY_POLICY_SCOPE_TYPE,
                    ProviderOAuthAccountAffinity.scope_id == _STICKY_POLICY_SCOPE_ID,
                )
            )
            affinity = session.execute(stmt).scalar_one_or_none()
            if affinity is None:
                affinity = ProviderOAuthAccountAffinity(
                    user_id=context.user_id,
                    provider=provider,
                    auth_mode=auth_mode,
                    model=model,
                    policy_key=policy_key,
                    scope_type=_STICKY_POLICY_SCOPE_TYPE,
                    scope_id=_STICKY_POLICY_SCOPE_ID,
                    profile_id=anchor.profile_id,
                    oauth_profile_id=anchor.oauth_profile_id,
                    provider_account_id=anchor.provider_account_id,
                    last_selected_at=now,
                )
                session.add(affinity)
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    affinity = session.execute(stmt).scalar_one()
            active_profile_id = normalize_oauth_profile_id(affinity.profile_id)
        if active_profile_id not in ring:
            raise OAuthAccountSelectionError(
                internal_code="oauth_sticky_active_outside_policy",
                provider=provider,
                profile_id=active_profile_id,
                user_message="Sticky failover active account is outside the configured policy ring.",
            )
        return active_profile_id

    def _sticky_candidate(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        now: datetime,
    ) -> tuple[_AvailableCandidate, str]:
        ring = policy.sticky_ring_profile_ids()
        durable_active = self._ensure_sticky_policy_active(
            engine,
            context,
            policy,
            provider,
            auth_mode,
            now=now,
        )
        expected_active = normalize_oauth_profile_id(
            context.sticky_expected_active_profile_id or durable_active
        )
        if expected_active not in ring:
            raise OAuthAccountSelectionError(
                internal_code="oauth_sticky_expected_active_outside_policy",
                provider=provider,
                profile_id=expected_active,
                user_message="Sticky failover expected active account is outside the configured policy ring.",
            )
        candidate_map = self._policy_candidate_map(
            engine,
            context,
            policy,
            provider,
            auth_mode,
            now,
        )
        attempt_profile_id = str(context.sticky_attempt_profile_id or "").strip()
        if attempt_profile_id:
            attempt_profile_id = normalize_oauth_profile_id(attempt_profile_id)
            if attempt_profile_id not in ring:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_sticky_attempt_outside_policy",
                    provider=provider,
                    profile_id=attempt_profile_id,
                    user_message="Sticky failover attempt account is outside the configured policy ring.",
                )
            candidate = candidate_map.get(attempt_profile_id)
            if candidate is None:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_no_account_available",
                    provider=provider,
                    profile_id=attempt_profile_id,
                    user_message=f"OAuth account '{attempt_profile_id}' does not exist for this user/provider.",
                )
            if candidate.runtime.unavailable:
                self._raise_unavailable(
                    provider=provider,
                    profile_id=attempt_profile_id,
                    snapshot=candidate.runtime,
                    now=now,
                )
            return candidate, expected_active

        start_index = ring.index(durable_active)
        for offset in range(len(ring)):
            profile_id = ring[(start_index + offset) % len(ring)]
            candidate = candidate_map.get(profile_id)
            if candidate is not None and not candidate.runtime.unavailable:
                return candidate, durable_active
        raise OAuthAccountSelectionError(
            internal_code="oauth_no_account_available",
            provider=provider,
            profile_id=durable_active,
            user_message="No enabled and available OAuth account matches the sticky failover policy ring.",
        )

    def _round_robin_candidate(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        candidates: list[_AvailableCandidate],
        provider: str,
        auth_mode: str,
    ) -> _AvailableCandidate:
        model = self._durable_model(context)
        policy_key = policy.stable_key()
        with self._cursor_lock, Session(engine) as session:
            stmt = select(ProviderOAuthSelectionCursor).where(
                and_(
                    ProviderOAuthSelectionCursor.user_id == context.user_id,
                    ProviderOAuthSelectionCursor.provider == provider,
                    ProviderOAuthSelectionCursor.auth_mode == auth_mode,
                    ProviderOAuthSelectionCursor.model == model,
                    ProviderOAuthSelectionCursor.policy_key == policy_key,
                )
            )
            if session.bind is not None and session.bind.dialect.name not in {"sqlite"}:
                stmt = stmt.with_for_update()
            cursor = session.execute(stmt).scalar_one_or_none()
            if cursor is None:
                cursor = ProviderOAuthSelectionCursor(
                    user_id=context.user_id,
                    provider=provider,
                    auth_mode=auth_mode,
                    model=model,
                    policy_key=policy_key,
                    next_index=0,
                )
                session.add(cursor)
                try:
                    session.flush()
                except IntegrityError:
                    session.rollback()
                    cursor = session.execute(stmt).scalar_one()
            index = int(cursor.next_index or 0) % len(candidates)
            selected = candidates[index]
            cursor.next_index = (index + 1) % len(candidates)
            session.commit()
        return selected

    @staticmethod
    def _candidate_for_profile(
        candidates: list[_AvailableCandidate],
        profile_id: str,
    ) -> _AvailableCandidate | None:
        normalized = normalize_oauth_profile_id(profile_id)
        return next((candidate for candidate in candidates if candidate.record.profile_id == normalized), None)

    def _revalidate_pinned_account(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        pinned: OAuthSelectedAccount,
        provider: str,
        auth_mode: str,
        *,
        now: datetime,
    ) -> OAuthSelectedAccount:
        records = self._load_records(engine, context, policy, provider, auth_mode)
        record = next((item for item in records if item.profile_id == pinned.profile_id), None)
        if record is None:
            raise OAuthAccountSelectionError(
                internal_code="oauth_affinity_account_unavailable",
                provider=provider,
                profile_id=pinned.profile_id,
                user_message=f"OAuth affinity references missing account '{pinned.profile_id}'.",
            )
        override = self._policy_overrides(policy).get(record.profile_id)
        enabled = bool(record.enabled) and (override.enabled if override is not None else True)
        runtime = OAuthAccountRuntimeManager.snapshot_sync(
            engine,
            context.user_id,
            provider,
            auth_mode,
            record.profile_id,
            enabled=enabled,
            model=context.model,
            now=now,
        )
        if runtime.status in {"disabled", "reauth_required"}:
            self._raise_unavailable(
                provider=provider,
                profile_id=record.profile_id,
                snapshot=runtime,
                now=now,
            )
        return OAuthSelectedAccount(
            user_id=pinned.user_id,
            provider=pinned.provider,
            auth_mode=pinned.auth_mode,
            profile_id=pinned.profile_id,
            oauth_profile_id=record.oauth_profile_id,
            provider_account_id=record.provider_account_id,
            display_name=record.display_name,
            strategy=pinned.strategy,
            invocation_id=pinned.invocation_id,
            session_id=pinned.session_id,
            continuation_id=pinned.continuation_id,
            selected_at=pinned.selected_at,
            runtime=runtime,
            sticky_expected_active_profile_id=pinned.sticky_expected_active_profile_id,
        )

    def _load_durable_affinity(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        *,
        now: datetime,
    ) -> OAuthSelectedAccount | None:
        scope = self._affinity_scope(context)
        if scope is None:
            return None
        scope_type, scope_id = scope
        with Session(engine) as session:
            affinity = session.execute(
                select(ProviderOAuthAccountAffinity).where(
                    and_(
                        ProviderOAuthAccountAffinity.user_id == context.user_id,
                        ProviderOAuthAccountAffinity.provider == provider,
                        ProviderOAuthAccountAffinity.auth_mode == auth_mode,
                        ProviderOAuthAccountAffinity.model == self._durable_model(context),
                        ProviderOAuthAccountAffinity.policy_key == policy.stable_key(),
                        ProviderOAuthAccountAffinity.scope_type == scope_type,
                        ProviderOAuthAccountAffinity.scope_id == scope_id,
                    )
                )
            ).scalar_one_or_none()
        if affinity is None:
            return None
        with Session(engine) as session:
            tracked = session.get(ProviderOAuthAccountAffinity, affinity.affinity_id)
            if tracked is not None:
                tracked.last_selected_at = now
                session.commit()
        records = self._load_records(engine, context, policy, provider, auth_mode)
        record = next((item for item in records if item.profile_id == affinity.profile_id), None)
        if record is None:
            raise OAuthAccountSelectionError(
                internal_code="oauth_affinity_account_unavailable",
                provider=provider,
                profile_id=affinity.profile_id,
                user_message=(
                    f"OAuth {scope_type} affinity references missing account "
                    f"'{affinity.profile_id}'."
                ),
            )
        override = self._policy_overrides(policy).get(record.profile_id)
        enabled = bool(record.enabled) and (override.enabled if override is not None else True)
        runtime = OAuthAccountRuntimeManager.snapshot_sync(
            engine,
            context.user_id,
            provider,
            auth_mode,
            record.profile_id,
            enabled=enabled,
            model=context.model,
            now=now,
        )
        if runtime.status in {"disabled", "reauth_required"}:
            self._raise_unavailable(
                provider=provider,
                profile_id=record.profile_id,
                snapshot=runtime,
                now=now,
            )
        priority = override.priority if override is not None and override.priority is not None else int(record.priority)
        candidate = _AvailableCandidate(record=record, priority=priority, runtime=runtime)
        return self._build_selected(context, policy, provider, auth_mode, candidate, now)

    def _persist_durable_affinity(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        selected: OAuthSelectedAccount,
    ) -> OAuthSelectedAccount:
        scope = self._affinity_scope(context)
        if scope is None:
            return selected
        scope_type, scope_id = scope
        with Session(engine) as session:
            stmt = select(ProviderOAuthAccountAffinity).where(
                and_(
                    ProviderOAuthAccountAffinity.user_id == context.user_id,
                    ProviderOAuthAccountAffinity.provider == selected.provider,
                    ProviderOAuthAccountAffinity.auth_mode == selected.auth_mode,
                    ProviderOAuthAccountAffinity.model == self._durable_model(context),
                    ProviderOAuthAccountAffinity.policy_key == policy.stable_key(),
                    ProviderOAuthAccountAffinity.scope_type == scope_type,
                    ProviderOAuthAccountAffinity.scope_id == scope_id,
                )
            )
            affinity = session.execute(stmt).scalar_one_or_none()
            if affinity is None:
                affinity = ProviderOAuthAccountAffinity(
                    user_id=context.user_id,
                    provider=selected.provider,
                    auth_mode=selected.auth_mode,
                    model=self._durable_model(context),
                    policy_key=policy.stable_key(),
                    scope_type=scope_type,
                    scope_id=scope_id,
                    profile_id=selected.profile_id,
                    oauth_profile_id=selected.oauth_profile_id,
                    provider_account_id=selected.provider_account_id,
                )
                session.add(affinity)
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    affinity = session.execute(stmt).scalar_one()
            if affinity.profile_id != selected.profile_id:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_session_affinity_conflict",
                    provider=selected.provider,
                    profile_id=selected.profile_id,
                    user_message=(
                        f"OAuth {scope_type} affinity is already pinned to account "
                        f"'{affinity.profile_id}'."
                    ),
                )
        return selected

    @staticmethod
    def _build_selected(
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        candidate: _AvailableCandidate,
        now: datetime,
        *,
        sticky_expected_active_profile_id: str | None = None,
    ) -> OAuthSelectedAccount:
        record = candidate.record
        return OAuthSelectedAccount(
            user_id=context.user_id,
            provider=provider,
            auth_mode=auth_mode,
            profile_id=record.profile_id,
            oauth_profile_id=record.oauth_profile_id,
            provider_account_id=record.provider_account_id,
            display_name=record.display_name,
            strategy=policy.strategy,
            invocation_id=context.invocation_id,
            session_id=context.session_id,
            continuation_id=context.continuation_id,
            selected_at=now,
            runtime=candidate.runtime,
            sticky_expected_active_profile_id=sticky_expected_active_profile_id,
        )

    def _select_candidate(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        provider: str,
        auth_mode: str,
        now: datetime,
    ) -> _AvailableCandidate:
        if policy.strategy == "fixed":
            profile_id = normalize_oauth_profile_id(
                policy.profiles[0].profile_id if policy.profiles else context.requested_profile_id
            )
            records = self._load_records(engine, context, policy, provider, auth_mode)
            record = next((item for item in records if item.profile_id == profile_id), None)
            if record is None:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_no_account_available",
                    provider=provider,
                    profile_id=profile_id,
                    user_message=f"OAuth account '{profile_id}' does not exist for this user/provider.",
                )
            override = self._policy_overrides(policy).get(profile_id)
            enabled = bool(record.enabled) and (override.enabled if override is not None else True)
            snapshot = OAuthAccountRuntimeManager.snapshot_sync(
                engine,
                context.user_id,
                provider,
                auth_mode,
                profile_id,
                enabled=enabled,
                model=context.model,
                now=now,
            )
            if snapshot.unavailable:
                self._raise_unavailable(
                    provider=provider,
                    profile_id=profile_id,
                    snapshot=snapshot,
                    now=now,
                )
            priority = override.priority if override is not None and override.priority is not None else int(record.priority)
            return _AvailableCandidate(record=record, priority=priority, runtime=snapshot)

        if policy.strategy == "sticky_failover":
            candidate, _expected_active = self._sticky_candidate(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now,
            )
            return candidate

        candidates = self._available_candidates(engine, context, policy, provider, auth_mode, now)
        if not candidates:
            raise OAuthAccountSelectionError(
                internal_code="oauth_no_account_available",
                provider=provider,
                profile_id=normalize_oauth_profile_id(context.requested_profile_id),
                user_message="No enabled and available OAuth account matches the configured policy.",
            )
        if policy.strategy == "fill_first":
            return candidates[0]
        return self._round_robin_candidate(engine, context, policy, candidates, provider, auth_mode)

    def select_sync(self, context: OAuthAccountSelectionContext) -> OAuthSelectedAccount:
        policy = context.effective_policy()
        self._durable_model(context)
        policy.stable_key()
        pin_key = self._pin_key(context)
        sticky_attempt_profile_id = str(context.sticky_attempt_profile_id or "").strip()
        if sticky_attempt_profile_id:
            sticky_attempt_profile_id = normalize_oauth_profile_id(sticky_attempt_profile_id)
        provider = normalize_oauth_provider(context.provider)
        auth_mode = normalize_oauth_auth_mode(context.auth_mode)
        engine = self._get_engine()
        now = datetime.now(UTC)
        if pin_key is not None:
            with self._pin_lock:
                pinned = self._pins.get(pin_key)
                scope_pins = tuple(
                    selected
                    for existing_key, selected in self._pins.items()
                    if existing_key[:6] == pin_key[:6]
                )
            if policy.strategy == "fixed":
                requested = normalize_oauth_profile_id(
                    policy.profiles[0].profile_id if policy.profiles else context.requested_profile_id
                )
                conflict = next(
                    (selected for selected in scope_pins if selected.profile_id != requested),
                    None,
                )
                if conflict is not None:
                    raise OAuthAccountSelectionError(
                        internal_code="oauth_session_affinity_conflict",
                        provider=conflict.provider,
                        profile_id=requested,
                        user_message=(
                            f"Invocation/session is already pinned to OAuth account '{conflict.profile_id}', "
                            f"not '{requested}'."
                        ),
                    )
            if pinned is not None:
                if policy.strategy == "sticky_failover":
                    if not sticky_attempt_profile_id or pinned.profile_id == sticky_attempt_profile_id:
                        return self._revalidate_pinned_account(
                            engine,
                            context,
                            policy,
                            pinned,
                            provider,
                            auth_mode,
                            now=now,
                        )
                else:
                    return self._revalidate_pinned_account(
                        engine,
                        context,
                        policy,
                        pinned,
                        provider,
                        auth_mode,
                        now=now,
                    )

        if policy.strategy == "sticky_failover":
            candidate, expected_active = self._sticky_candidate(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now,
            )
            selected = self._build_selected(
                context,
                policy,
                provider,
                auth_mode,
                candidate,
                now,
                sticky_expected_active_profile_id=expected_active,
            )
        else:
            durable = self._load_durable_affinity(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now=now,
            )
            if durable is not None:
                selected = durable
            else:
                candidate = self._select_candidate(engine, context, policy, provider, auth_mode, now)
                selected = self._build_selected(context, policy, provider, auth_mode, candidate, now)
                selected = self._persist_durable_affinity(engine, context, policy, selected)
        if pin_key is not None:
            with self._pin_lock:
                if policy.strategy == "sticky_failover" and sticky_attempt_profile_id:
                    self._pins[pin_key] = selected
                    existing = selected
                else:
                    existing = self._pins.setdefault(pin_key, selected)
            if existing.profile_id != selected.profile_id:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_session_affinity_conflict",
                    provider=provider,
                    profile_id=selected.profile_id,
                    user_message=f"Invocation/session was concurrently pinned to OAuth account '{existing.profile_id}'.",
                )
            selected = existing
        logger.info("[OAuthSelector] %s", selected.as_audit_dict())
        return selected

    def _delete_durable_affinity(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        *,
        policy_key: str | None = None,
    ) -> None:
        scope = self._affinity_scope(context)
        if scope is None:
            return
        scope_type, scope_id = scope
        with Session(engine) as session:
            affinity = session.execute(
                select(ProviderOAuthAccountAffinity).where(
                    and_(
                        ProviderOAuthAccountAffinity.user_id == context.user_id,
                        ProviderOAuthAccountAffinity.provider == normalize_oauth_provider(context.provider),
                        ProviderOAuthAccountAffinity.auth_mode == normalize_oauth_auth_mode(context.auth_mode),
                        ProviderOAuthAccountAffinity.model == self._durable_model(context),
                        ProviderOAuthAccountAffinity.policy_key
                        == (policy_key or context.effective_policy().stable_key()),
                        ProviderOAuthAccountAffinity.scope_type == scope_type,
                        ProviderOAuthAccountAffinity.scope_id == scope_id,
                    )
                )
            ).scalar_one_or_none()
            if affinity is not None:
                session.delete(affinity)
                session.commit()

    def _replace_durable_affinity(
        self,
        engine: Any,
        context: OAuthAccountSelectionContext,
        policy: OAuthAccountSelectionPolicy,
        selected: OAuthSelectedAccount,
    ) -> None:
        scope = self._affinity_scope(context)
        if scope is None:
            return
        scope_type, scope_id = scope
        with Session(engine) as session:
            affinity = session.execute(
                select(ProviderOAuthAccountAffinity).where(
                    and_(
                        ProviderOAuthAccountAffinity.user_id == context.user_id,
                        ProviderOAuthAccountAffinity.provider == selected.provider,
                        ProviderOAuthAccountAffinity.auth_mode == selected.auth_mode,
                        ProviderOAuthAccountAffinity.model == self._durable_model(context),
                        ProviderOAuthAccountAffinity.policy_key == policy.stable_key(),
                        ProviderOAuthAccountAffinity.scope_type == scope_type,
                        ProviderOAuthAccountAffinity.scope_id == scope_id,
                    )
                )
            ).scalar_one_or_none()
            if affinity is None:
                session.add(
                    ProviderOAuthAccountAffinity(
                        user_id=context.user_id,
                        provider=selected.provider,
                        auth_mode=selected.auth_mode,
                        model=self._durable_model(context),
                        policy_key=policy.stable_key(),
                        scope_type=scope_type,
                        scope_id=scope_id,
                        profile_id=selected.profile_id,
                        oauth_profile_id=selected.oauth_profile_id,
                        provider_account_id=selected.provider_account_id,
                    )
                )
            else:
                affinity.last_selected_at = datetime.now(UTC)
                affinity.previous_profile_id = affinity.profile_id
                affinity.failover_count = int(affinity.failover_count or 0) + 1
                affinity.last_failover_at = datetime.now(UTC)
                affinity.profile_id = selected.profile_id
                affinity.oauth_profile_id = selected.oauth_profile_id
                affinity.provider_account_id = selected.provider_account_id
            session.commit()

    def commit_sticky_success_sync(
        self,
        context: OAuthAccountSelectionContext,
        *,
        successful_profile_id: str,
        expected_active_profile_id: str,
    ) -> bool:
        policy = context.effective_policy()
        if policy.strategy != "sticky_failover":
            return False
        provider = normalize_oauth_provider(context.provider)
        auth_mode = normalize_oauth_auth_mode(context.auth_mode)
        engine = self._get_engine()
        now = datetime.now(UTC)
        ring = policy.sticky_ring_profile_ids()
        successful = normalize_oauth_profile_id(successful_profile_id)
        expected = normalize_oauth_profile_id(expected_active_profile_id)
        if successful not in ring:
            raise OAuthAccountSelectionError(
                internal_code="oauth_sticky_success_outside_policy",
                provider=provider,
                profile_id=successful,
                user_message="Sticky failover success account is outside the configured policy ring.",
            )
        if expected not in ring:
            raise OAuthAccountSelectionError(
                internal_code="oauth_sticky_expected_active_outside_policy",
                provider=provider,
                profile_id=expected,
                user_message="Sticky failover expected active account is outside the configured policy ring.",
            )
        self._ensure_sticky_policy_active(
            engine,
            context,
            policy,
            provider,
            auth_mode,
            now=now,
        )
        candidate = self._policy_candidate_map(
            engine,
            context,
            policy,
            provider,
            auth_mode,
            now,
        ).get(successful)
        if candidate is None:
            raise OAuthAccountSelectionError(
                internal_code="oauth_no_account_available",
                provider=provider,
                profile_id=successful,
                user_message=f"OAuth account '{successful}' does not exist for this user/provider.",
            )
        if successful == expected:
            with Session(engine) as session:
                current_active = session.execute(
                    select(ProviderOAuthAccountAffinity.profile_id).where(
                        and_(
                            ProviderOAuthAccountAffinity.user_id == context.user_id,
                            ProviderOAuthAccountAffinity.provider == provider,
                            ProviderOAuthAccountAffinity.auth_mode == auth_mode,
                            ProviderOAuthAccountAffinity.model == self._durable_model(context),
                            ProviderOAuthAccountAffinity.policy_key == policy.stable_key(),
                            ProviderOAuthAccountAffinity.scope_type == _STICKY_POLICY_SCOPE_TYPE,
                            ProviderOAuthAccountAffinity.scope_id == _STICKY_POLICY_SCOPE_ID,
                        )
                    )
                ).scalar_one()
            return normalize_oauth_profile_id(current_active) == expected
        with Session(engine) as session:
            result = session.execute(
                update(ProviderOAuthAccountAffinity)
                .where(
                    and_(
                        ProviderOAuthAccountAffinity.user_id == context.user_id,
                        ProviderOAuthAccountAffinity.provider == provider,
                        ProviderOAuthAccountAffinity.auth_mode == auth_mode,
                        ProviderOAuthAccountAffinity.model == self._durable_model(context),
                        ProviderOAuthAccountAffinity.policy_key == policy.stable_key(),
                        ProviderOAuthAccountAffinity.scope_type == _STICKY_POLICY_SCOPE_TYPE,
                        ProviderOAuthAccountAffinity.scope_id == _STICKY_POLICY_SCOPE_ID,
                        ProviderOAuthAccountAffinity.profile_id == expected,
                    )
                )
                .values(
                    previous_profile_id=expected,
                    profile_id=successful,
                    oauth_profile_id=candidate.record.oauth_profile_id,
                    provider_account_id=candidate.record.provider_account_id,
                    failover_count=ProviderOAuthAccountAffinity.failover_count + 1,
                    last_failover_at=now,
                    last_selected_at=now,
                    updated_at=now,
                )
            )
            committed = int(result.rowcount or 0) == 1
            session.commit()
        if not committed:
            logger.info(
                "[OAuthSelector] sticky_success_cas_stale expected=%s successful=%s policy=%s",
                expected,
                successful,
                policy.stable_key(),
            )
        return committed

    def select_failover_sync(
        self,
        context: OAuthAccountSelectionContext,
        *,
        failed_profile_id: str,
        safe_to_failover: bool,
        output_started: bool = False,
        tool_side_effect_started: bool = False,
    ) -> OAuthSelectedAccount:

        policy = context.effective_policy()
        self._durable_model(context)
        policy.stable_key()
        if not get_oauth_multi_account_rollout().safe_failover_enabled:
            raise OAuthAccountSelectionError(
                internal_code="oauth_failover_disabled",
                provider=normalize_oauth_provider(context.provider),
                profile_id=normalize_oauth_profile_id(failed_profile_id),
                user_message="OAuth automatic failover is disabled by the current rollout policy.",
                retryable=False,
                safe_to_failover=False,
            )
        blocked_reason = None
        if not safe_to_failover:
            blocked_reason = "failure_not_replay_safe"
        elif output_started:
            blocked_reason = "output_already_started"
        elif tool_side_effect_started:
            blocked_reason = "tool_side_effect_already_started"
        elif context.continuation_id:
            blocked_reason = "continuation_affinity_active"
        elif context.websocket_id:
            blocked_reason = "websocket_affinity_active"
        elif policy.strategy == "fixed":
            blocked_reason = "fixed_policy"
        if blocked_reason:
            raise OAuthAccountSelectionError(
                internal_code="oauth_failover_unsafe",
                provider=normalize_oauth_provider(context.provider),
                profile_id=normalize_oauth_profile_id(failed_profile_id),
                user_message=f"OAuth account failover is blocked: {blocked_reason}.",
            )

        provider = normalize_oauth_provider(context.provider)
        auth_mode = normalize_oauth_auth_mode(context.auth_mode)
        engine = self._get_engine()
        now = datetime.now(UTC)
        failed = normalize_oauth_profile_id(failed_profile_id)
        if policy.strategy == "sticky_failover":
            ring = policy.sticky_ring_profile_ids()
            if failed not in ring:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_sticky_failed_account_outside_policy",
                    provider=provider,
                    profile_id=failed,
                    user_message="Sticky failover failed account is outside the configured policy ring.",
                )
            durable_active = self._ensure_sticky_policy_active(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now=now,
            )
            expected_active = normalize_oauth_profile_id(
                context.sticky_expected_active_profile_id or durable_active
            )
            candidate_map = self._policy_candidate_map(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now,
            )
            candidate = None
            failed_index = ring.index(failed)
            for offset in range(1, len(ring)):
                profile_id = ring[(failed_index + offset) % len(ring)]
                next_candidate = candidate_map.get(profile_id)
                if next_candidate is not None and not next_candidate.runtime.unavailable:
                    candidate = next_candidate
                    break
            if candidate is None:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_no_failover_account_available",
                    provider=provider,
                    profile_id=failed,
                    user_message="No alternate enabled and available OAuth account matches the sticky policy ring.",
                )
            selected = self._build_selected(
                context,
                policy,
                provider,
                auth_mode,
                candidate,
                now,
                sticky_expected_active_profile_id=expected_active,
            )
        else:
            candidates = self._available_candidates(
                engine,
                context,
                policy,
                provider,
                auth_mode,
                now,
                excluded_profile_ids={failed},
            )
            if not candidates:
                raise OAuthAccountSelectionError(
                    internal_code="oauth_no_failover_account_available",
                    provider=provider,
                    profile_id=failed,
                    user_message="No alternate enabled and available OAuth account matches the configured policy.",
                )
            candidate = candidates[0] if policy.strategy == "fill_first" else self._round_robin_candidate(
                engine, context, policy, candidates, provider, auth_mode
            )
            selected = self._build_selected(context, policy, provider, auth_mode, candidate, now)
            self._replace_durable_affinity(engine, context, policy, selected)

        pin_key = self._pin_key(context)
        if pin_key is not None:
            with self._pin_lock:
                self._pins[pin_key] = selected
        logger.warning(
            "[OAuthSelector] oauth_account_failover from=%s to=%s context=%s",
            failed,
            selected.profile_id,
            selected.as_audit_dict(),
        )
        return selected

    def clear_account_pins(
        self,
        *,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None = None,
    ) -> None:
        normalized_user_id = str(user_id)
        normalized_provider = normalize_oauth_provider(provider)
        normalized_auth_mode = normalize_oauth_auth_mode(auth_mode)
        normalized_profile_id = normalize_oauth_profile_id(profile_id) if profile_id is not None else None
        with self._pin_lock:
            stale = [
                (key, selected)
                for key, selected in self._pins.items()
                if key[0] == normalized_user_id
                and key[1] == normalized_provider
                and key[2] == normalized_auth_mode
                and (normalized_profile_id is None or selected.profile_id == normalized_profile_id)
            ]
            for key, _selected in stale:
                self._pins.pop(key, None)

        for key, selected in stale:
            scope_type, scope_id = key[4], key[5]
            policy = OAuthAccountSelectionPolicy(
                strategy=selected.strategy,
                profiles=(OAuthAccountPolicyProfile(selected.profile_id),),
            )
            context = OAuthAccountSelectionContext(
                user_id=user_id,
                provider=normalized_provider,
                auth_mode=normalized_auth_mode,
                model=key[3] or None,
                requested_profile_id=selected.profile_id,
                invocation_id=scope_id if scope_type == "invocation" else None,
                session_id=scope_id if scope_type == "session" else None,
                continuation_id=scope_id if scope_type == "continuation" else None,
                websocket_id=scope_id if scope_type == "websocket" else None,
                strategy=selected.strategy,
                policy=policy,
            )
            self._delete_durable_affinity(
                self._get_engine(),
                context,
                policy_key=key[6],
            )

    def clear_pin(self, context: OAuthAccountSelectionContext) -> None:
        pin_key = self._pin_key(context)
        if pin_key is None:
            return
        with self._pin_lock:
            self._pins.pop(pin_key, None)


_oauth_account_selector: OAuthAccountSelector | None = None


def get_oauth_account_selector() -> OAuthAccountSelector:
    global _oauth_account_selector
    if _oauth_account_selector is None:
        _oauth_account_selector = OAuthAccountSelector()
    return _oauth_account_selector
