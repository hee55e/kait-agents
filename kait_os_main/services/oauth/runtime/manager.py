from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.provider_oauth_runtime_state import ProviderOAuthRuntimeState
from kait_os_main.schemas.provider_oauth_profile import (
    normalize_oauth_auth_mode,
    normalize_oauth_profile_id,
    normalize_oauth_provider,
)

from .contracts import OAuthAccountRuntimeSnapshot, OAuthProviderError

_TERMINAL_CODES = {
    "invalid_grant",
    "missing_refresh_token",
    "oauth_refresh_terminal",
    "refresh_token_reused",
    "token_revoked",
}


def _as_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _as_utc(value).isoformat().replace("+00:00", "Z")


class OAuthAccountRuntimeManager:
    """Owns durable non-secret OAuth account execution health and recent metrics."""

    DEFAULT_COOLDOWN_SECONDS = 60.0
    MAX_COOLDOWN_SECONDS = 3600.0
    BUCKET_SECONDS = 300
    BUCKET_RETENTION = 24

    @classmethod
    async def _get_state(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> ProviderOAuthRuntimeState | None:
        result = await db.execute(
            select(ProviderOAuthRuntimeState).where(
                and_(
                    ProviderOAuthRuntimeState.user_id == user_id,
                    ProviderOAuthRuntimeState.provider == normalize_oauth_provider(provider),
                    ProviderOAuthRuntimeState.auth_mode == normalize_oauth_auth_mode(auth_mode),
                    ProviderOAuthRuntimeState.profile_id == normalize_oauth_profile_id(profile_id),
                )
            )
        )
        return result.scalar_one_or_none()

    @classmethod
    async def _get_or_create_state(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> ProviderOAuthRuntimeState:
        state = await cls._get_state(db, user_id, provider, auth_mode, profile_id)
        if state is None:
            state = ProviderOAuthRuntimeState(
                user_id=user_id,
                provider=normalize_oauth_provider(provider),
                auth_mode=normalize_oauth_auth_mode(auth_mode),
                profile_id=normalize_oauth_profile_id(profile_id),
            )
            db.add(state)
            await db.flush()
        return state

    @classmethod
    def _get_state_sync(
        cls,
        db: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> ProviderOAuthRuntimeState | None:
        return db.execute(
            select(ProviderOAuthRuntimeState).where(
                and_(
                    ProviderOAuthRuntimeState.user_id == user_id,
                    ProviderOAuthRuntimeState.provider == normalize_oauth_provider(provider),
                    ProviderOAuthRuntimeState.auth_mode == normalize_oauth_auth_mode(auth_mode),
                    ProviderOAuthRuntimeState.profile_id == normalize_oauth_profile_id(profile_id),
                )
            )
        ).scalar_one_or_none()

    @classmethod
    def _get_or_create_state_sync(
        cls,
        db: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> ProviderOAuthRuntimeState:
        state = cls._get_state_sync(db, user_id, provider, auth_mode, profile_id)
        if state is None:
            state = ProviderOAuthRuntimeState(
                user_id=user_id,
                provider=normalize_oauth_provider(provider),
                auth_mode=normalize_oauth_auth_mode(auth_mode),
                profile_id=normalize_oauth_profile_id(profile_id),
            )
            db.add(state)
        return state

    @classmethod
    def project_reauth_required_sync(
        cls,
        db: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        error_code: str,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Project token-lifecycle terminal state inside the caller's transaction."""
        current = _as_utc(now) or datetime.now(UTC)
        state = cls._get_or_create_state_sync(db, user_id, provider, auth_mode, profile_id)
        state.terminal_status = "reauth_required"
        state.cooldown_until = None
        state.backoff_level = 0
        state.last_failure_at = current
        state.last_error_code = str(error_code or "oauth_refresh_terminal")[:160]
        state.last_error_message = str(error_message or "")[:2000] or None
        db.flush()

    @classmethod
    async def project_reauth_required(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        error_code: str,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Async token-lifecycle terminal projection without owning commit."""
        current = _as_utc(now) or datetime.now(UTC)
        state = await cls._get_or_create_state(db, user_id, provider, auth_mode, profile_id)
        state.terminal_status = "reauth_required"
        state.cooldown_until = None
        state.backoff_level = 0
        state.last_failure_at = current
        state.last_error_code = str(error_code or "oauth_refresh_terminal")[:160]
        state.last_error_message = str(error_message or "")[:2000] or None
        await db.flush()

    @classmethod
    def clear_reauth_required_sync(
        cls,
        db: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> None:
        """Clear token-lifecycle terminal state inside the caller's transaction."""
        state = cls._get_state_sync(db, user_id, provider, auth_mode, profile_id)
        if state is None:
            return
        state.terminal_status = None
        state.cooldown_until = None
        state.backoff_level = 0
        state.last_error_code = None
        state.last_error_message = None
        db.flush()

    @classmethod
    async def clear_reauth_required(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> None:
        """Async token-lifecycle terminal clear without owning commit."""
        state = await cls._get_state(db, user_id, provider, auth_mode, profile_id)
        if state is None:
            return
        state.terminal_status = None
        state.cooldown_until = None
        state.backoff_level = 0
        state.last_error_code = None
        state.last_error_message = None
        await db.flush()

    @classmethod
    def _bucket_key(cls, now: datetime) -> str:
        current = _as_utc(now) or datetime.now(UTC)
        epoch = int(current.timestamp())
        bucket_epoch = epoch - (epoch % cls.BUCKET_SECONDS)
        return _iso(datetime.fromtimestamp(bucket_epoch, tz=UTC))

    @classmethod
    def _roll_buckets(
        cls,
        buckets: dict[str, Any] | None,
        *,
        now: datetime,
        outcome: str,
    ) -> dict[str, dict[str, int]]:
        normalized: dict[str, dict[str, int]] = {}
        for key, raw in dict(buckets or {}).items():
            if not isinstance(raw, dict):
                continue
            normalized[str(key)] = {
                "total": int(raw.get("total") or 0),
                "success": int(raw.get("success") or 0),
                "failure": int(raw.get("failure") or 0),
            }
        key = cls._bucket_key(now)
        bucket = normalized.setdefault(key, {"total": 0, "success": 0, "failure": 0})
        bucket["total"] += 1
        bucket[outcome] += 1
        return dict(sorted(normalized.items())[-cls.BUCKET_RETENTION :])

    @classmethod
    def _cooldown_seconds(cls, state: ProviderOAuthRuntimeState, error: OAuthProviderError) -> float:
        if error.retry_after_seconds is not None and error.retry_after_seconds > 0:
            return min(float(error.retry_after_seconds), cls.MAX_COOLDOWN_SECONDS)
        level = max(int(state.backoff_level or 0), 0)
        return min(cls.DEFAULT_COOLDOWN_SECONDS * (2**level), cls.MAX_COOLDOWN_SECONDS)

    @classmethod
    def _normalize_model_states(cls, raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
        return {
            str(key): dict(value)
            for key, value in dict(raw or {}).items()
            if isinstance(value, dict)
        }

    @classmethod
    def _derive_status(
        cls,
        state: ProviderOAuthRuntimeState | None,
        *,
        now: datetime,
        enabled: bool,
        durable_reauth_required: bool,
        model: str | None,
    ) -> tuple[str, bool, datetime | None, dict[str, dict[str, Any]]]:
        if not enabled:
            return "disabled", True, None, cls._normalize_model_states(getattr(state, "model_states", None))
        terminal_status = str(getattr(state, "terminal_status", "") or "")
        if durable_reauth_required or terminal_status == "reauth_required":
            return "reauth_required", True, None, cls._normalize_model_states(getattr(state, "model_states", None))
        if state is None:
            return "unknown", False, None, {}

        model_states = cls._normalize_model_states(state.model_states)
        account_until = _as_utc(state.cooldown_until)
        active_until = account_until if account_until and account_until > now else None
        if model:
            model_until = _as_utc(model_states.get(model, {}).get("cooldown_until"))
            if model_until and model_until > now and (active_until is None or model_until > active_until):
                active_until = model_until
        if active_until is not None:
            return "cooldown", True, active_until, model_states
        return "healthy", False, None, model_states

    @classmethod
    def snapshot_sync(
        cls,
        engine: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        enabled: bool = True,
        durable_reauth_required: bool = False,
        model: str | None = None,
        now: datetime | None = None,
    ) -> OAuthAccountRuntimeSnapshot:
        """Synchronous availability projection for sync invocation assembly seams."""
        from sqlalchemy.orm import Session

        current = _as_utc(now) or datetime.now(UTC)
        with Session(engine) as session:
            state = session.execute(
                select(ProviderOAuthRuntimeState).where(
                    and_(
                        ProviderOAuthRuntimeState.user_id == user_id,
                        ProviderOAuthRuntimeState.provider == normalize_oauth_provider(provider),
                        ProviderOAuthRuntimeState.auth_mode == normalize_oauth_auth_mode(auth_mode),
                        ProviderOAuthRuntimeState.profile_id == normalize_oauth_profile_id(profile_id),
                    )
                )
            ).scalar_one_or_none()
        status, unavailable, cooldown_until, model_states = cls._derive_status(
            state,
            now=current,
            enabled=enabled,
            durable_reauth_required=durable_reauth_required,
            model=model,
        )
        return OAuthAccountRuntimeSnapshot(
            status=status,
            unavailable=unavailable,
            cooldown_until=cooldown_until,
            last_error_code=getattr(state, "last_error_code", None),
            last_error_message=getattr(state, "last_error_message", None),
            last_used_at=_as_utc(getattr(state, "last_used_at", None)),
            last_success_at=_as_utc(getattr(state, "last_success_at", None)),
            last_failure_at=_as_utc(getattr(state, "last_failure_at", None)),
            success_count=int(getattr(state, "success_count", 0) or 0),
            failure_count=int(getattr(state, "failure_count", 0) or 0),
            backoff_level=int(getattr(state, "backoff_level", 0) or 0),
            recent_requests=dict(getattr(state, "recent_request_buckets", None) or {}),
            model_states=model_states,
        )

    @classmethod
    async def snapshot(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        enabled: bool = True,
        durable_reauth_required: bool = False,
        model: str | None = None,
        now: datetime | None = None,
    ) -> OAuthAccountRuntimeSnapshot:
        current = _as_utc(now) or datetime.now(UTC)
        state = await cls._get_state(db, user_id, provider, auth_mode, profile_id)
        status, unavailable, cooldown_until, model_states = cls._derive_status(
            state,
            now=current,
            enabled=enabled,
            durable_reauth_required=durable_reauth_required,
            model=model,
        )
        return OAuthAccountRuntimeSnapshot(
            status=status,
            unavailable=unavailable,
            cooldown_until=cooldown_until,
            last_error_code=getattr(state, "last_error_code", None),
            last_error_message=getattr(state, "last_error_message", None),
            last_used_at=_as_utc(getattr(state, "last_used_at", None)),
            last_success_at=_as_utc(getattr(state, "last_success_at", None)),
            last_failure_at=_as_utc(getattr(state, "last_failure_at", None)),
            success_count=int(getattr(state, "success_count", 0) or 0),
            failure_count=int(getattr(state, "failure_count", 0) or 0),
            backoff_level=int(getattr(state, "backoff_level", 0) or 0),
            recent_requests=dict(getattr(state, "recent_request_buckets", None) or {}),
            model_states=model_states,
        )

    @classmethod
    async def record_success(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        model: str | None = None,
        now: datetime | None = None,
    ) -> OAuthAccountRuntimeSnapshot:
        current = _as_utc(now) or datetime.now(UTC)
        state = await cls._get_or_create_state(db, user_id, provider, auth_mode, profile_id)
        state.last_used_at = current
        state.last_success_at = current
        state.success_count = int(state.success_count or 0) + 1
        state.recent_request_buckets = cls._roll_buckets(state.recent_request_buckets, now=current, outcome="success")
        state.last_error_code = None
        state.last_error_message = None
        state.cooldown_until = None
        state.backoff_level = 0
        if state.terminal_status != "reauth_required":
            state.terminal_status = None
        if model:
            model_states = cls._normalize_model_states(state.model_states)
            model_state = dict(model_states.get(model) or {})
            model_state.update({"last_used_at": _iso(current), "last_success_at": _iso(current)})
            model_state.pop("cooldown_until", None)
            model_state.pop("last_error_code", None)
            model_states[model] = model_state
            state.model_states = model_states
        await db.flush()
        return await cls.snapshot(db, user_id, provider, auth_mode, profile_id, model=model, now=current)


    @classmethod
    def error_from_exception(
        cls,
        exc: Exception,
        *,
        model: str | None = None,
        terminal_on_provider_auth_status: bool = True,
    ) -> OAuthProviderError:
        status_code = None
        for candidate in (
            getattr(exc, "status_code", None),
            getattr(getattr(exc, "response", None), "status_code", None),
            getattr(exc, "status", None),
        ):
            if isinstance(candidate, int) and candidate > 0:
                status_code = candidate
                break
        retry_after = getattr(exc, "retry_after", None)
        if not isinstance(retry_after, (int, float)):
            headers = getattr(getattr(exc, "response", None), "headers", None)
            raw_retry_after = (headers.get("retry-after") or headers.get("Retry-After")) if headers else None
            try:
                retry_after = float(raw_retry_after) if raw_retry_after is not None else None
            except (TypeError, ValueError):
                retry_after = None
        raw_code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
        if not raw_code:
            if status_code == 429:
                raw_code = "rate_limited"
            elif status_code in {401, 403}:
                raw_code = (
                    "auth_failed"
                    if terminal_on_provider_auth_status
                    else "provider_auth_rejected"
                )
            elif status_code is not None and status_code >= 500:
                raw_code = "provider_unavailable"
            elif "timeout" in type(exc).__name__.lower():
                raw_code = "provider_timeout"
            else:
                raw_code = type(exc).__name__.lower() or "provider_error"
        code = str(raw_code).strip().lower().replace(" ", "_")[:160]
        return OAuthProviderError(
            code=code,
            message=None,
            status_code=status_code,
            retry_after_seconds=float(retry_after) if isinstance(retry_after, (int, float)) and retry_after > 0 else None,
            terminal=(
                code in _TERMINAL_CODES
                or (
                    terminal_on_provider_auth_status
                    and status_code in {401, 403}
                )
            ),
            quota_exceeded=status_code == 429 or code in {"rate_limited", "quota_exceeded", "usage_limit"},
            model=model,
        )

    @classmethod
    async def record_failure(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        error: OAuthProviderError,
        *,
        now: datetime | None = None,
    ) -> OAuthAccountRuntimeSnapshot:
        current = _as_utc(now) or datetime.now(UTC)
        state = await cls._get_or_create_state(db, user_id, provider, auth_mode, profile_id)
        state.last_used_at = current
        state.last_failure_at = current
        state.failure_count = int(state.failure_count or 0) + 1
        state.last_error_code = str(error.code or "provider_error")[:160]
        state.last_error_message = str(error.message or "")[:2000] or None
        state.recent_request_buckets = cls._roll_buckets(state.recent_request_buckets, now=current, outcome="failure")

        # Classification owns the meaning of a provider status. This recorder
        # must not re-infer reauth_required from a bare invocation 401/403.
        terminal = error.terminal or error.code in _TERMINAL_CODES
        cooldown = error.quota_exceeded or error.status_code == 429 or error.code in {
            "rate_limited",
            "quota_exceeded",
            "usage_limit",
        }
        if terminal:
            state.terminal_status = "reauth_required"
            state.cooldown_until = None
        elif cooldown:
            seconds = cls._cooldown_seconds(state, error)
            recover_at = current + timedelta(seconds=seconds)
            state.backoff_level = int(state.backoff_level or 0) + 1
            if error.model:
                model_states = cls._normalize_model_states(state.model_states)
                model_state = dict(model_states.get(error.model) or {})
                model_state.update(
                    {
                        "cooldown_until": _iso(recover_at),
                        "last_error_code": state.last_error_code,
                        "last_failure_at": _iso(current),
                    }
                )
                model_states[error.model] = model_state
                state.model_states = model_states
            else:
                state.cooldown_until = recover_at
        await db.flush()
        return await cls.snapshot(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
            model=error.model,
            now=current,
        )

    @classmethod
    async def is_candidate_available(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        enabled: bool = True,
        durable_reauth_required: bool = False,
        model: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        snapshot = await cls.snapshot(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
            enabled=enabled,
            durable_reauth_required=durable_reauth_required,
            model=model,
            now=now,
        )
        return not snapshot.unavailable


_oauth_account_runtime_manager: OAuthAccountRuntimeManager | None = None


def get_oauth_account_runtime_manager() -> OAuthAccountRuntimeManager:
    global _oauth_account_runtime_manager
    if _oauth_account_runtime_manager is None:
        _oauth_account_runtime_manager = OAuthAccountRuntimeManager()
    return _oauth_account_runtime_manager
