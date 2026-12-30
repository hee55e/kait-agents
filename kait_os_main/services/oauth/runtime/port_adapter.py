from __future__ import annotations

from typing import Any

from .manager import OAuthAccountRuntimeManager
from .selector import (
    OAuthAccountSelectionContext,
    OAuthAccountSelectionError,
    OAuthAccountSelectionPolicy,
    get_oauth_account_selector,
)


class ProviderOAuthRuntimeAPI:
    """Narrow core-facing adapter for OAuth selection and outcome recording."""

    @staticmethod
    def build_selection_context(
        *,
        user_id: Any,
        provider: str,
        auth_mode: str,
        raw_policy: Any,
        profile_id: str | None,
        model: str | None,
        invocation_id: str | None,
        session_id: str | None,
        continuation_id: str | None,
        websocket_id: str | None,
        sticky_attempt_profile_id: str | None = None,
        sticky_expected_active_profile_id: str | None = None,
    ) -> OAuthAccountSelectionContext:
        policy = OAuthAccountSelectionPolicy.from_config(
            raw_policy,
            legacy_profile_id=profile_id,
        )
        return OAuthAccountSelectionContext(
            user_id=user_id,
            provider=provider,
            auth_mode=auth_mode,
            model=model,
            requested_profile_id=profile_id,
            invocation_id=invocation_id,
            session_id=session_id,
            continuation_id=continuation_id,
            websocket_id=websocket_id,
            strategy=policy.strategy,
            policy=policy,
            sticky_attempt_profile_id=sticky_attempt_profile_id,
            sticky_expected_active_profile_id=sticky_expected_active_profile_id,
        )

    @staticmethod
    def get_selector() -> Any:
        return get_oauth_account_selector()

    @staticmethod
    def get_selection_error_type() -> type[OAuthAccountSelectionError]:
        return OAuthAccountSelectionError

    @staticmethod
    def is_sticky_failover_failure(exc: Exception, *, model: str | None = None) -> bool:
        error = OAuthAccountRuntimeManager.error_from_exception(exc, model=model)
        return bool(error.terminal or error.quota_exceeded)

    @staticmethod
    async def commit_sticky_success(
        context: OAuthAccountSelectionContext,
        *,
        successful_profile_id: str,
        expected_active_profile_id: str,
    ) -> bool:
        return get_oauth_account_selector().commit_sticky_success_sync(
            context,
            successful_profile_id=successful_profile_id,
            expected_active_profile_id=expected_active_profile_id,
        )

    @staticmethod
    async def record_success(
        db: Any,
        user_id: Any,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        model: str | None = None,
    ) -> Any:
        return await OAuthAccountRuntimeManager.record_success(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
            model=model,
        )

    @staticmethod
    async def record_failure_from_exception(
        db: Any,
        user_id: Any,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        exc: Exception,
        *,
        model: str | None = None,
    ) -> Any:
        # A provider invocation 401/403 is not proof that the refresh token is
        # terminal. Only the token lifecycle owner may persist reauth_required.
        error = OAuthAccountRuntimeManager.error_from_exception(
            exc,
            model=model,
            terminal_on_provider_auth_status=False,
        )
        return await OAuthAccountRuntimeManager.record_failure(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
            error,
        )


_provider_oauth_runtime_api = ProviderOAuthRuntimeAPI()


def get_provider_oauth_runtime_api() -> ProviderOAuthRuntimeAPI:
    return _provider_oauth_runtime_api


__all__ = ["ProviderOAuthRuntimeAPI", "get_provider_oauth_runtime_api"]
