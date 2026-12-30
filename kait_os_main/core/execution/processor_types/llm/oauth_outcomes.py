"""Invocation health and sticky-success effects, separate from retry admission."""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.runtime.service_ports import get_provider_oauth_runtime_api


class OAuthOutcomeRecorder:
    """Record outcomes through the OAuth owner without retaining pipeline state."""

    def __init__(
        self,
        *,
        user_id: Callable[[], object],
        health_phase: Callable[[], AbstractAsyncContextManager[object | None]],
        logger: logging.Logger,
    ) -> None:
        self._user_id = user_id
        self._health_phase = health_phase
        self._logger = logger

    def _oauth_outcome_identity(
        self,
        *,
        provider: str,
        processor_config: Mapping[str, object],
        model_name: str,
    ) -> tuple[UUID, str, str, str] | None:
        auth_mode = str(processor_config.get("auth_mode") or processor_config.get("auth_method") or "").strip()
        profile_id = str(
            processor_config.get("oauth_selected_profile_id")
            or processor_config.get("oauth_profile_id")
            or ""
        ).strip()
        user_id = coerce_uuid(
            processor_config.get("runtime_user_id")
            or processor_config.get("user_id")
            or self._user_id()
        )
        if user_id is None or not auth_mode or not profile_id:
            return None
        return user_id, auth_mode, profile_id, model_name

    async def record_success(
        self,
        *,
        provider: str,
        processor_config: Mapping[str, object],
        model_name: str,
    ) -> None:
        identity = self._oauth_outcome_identity(
            provider=provider,
            processor_config=processor_config,
            model_name=model_name,
        )
        if identity is None:
            return
        user_id, auth_mode, profile_id, model = identity
        try:
            async with self._health_phase() as phase_db:
                if phase_db is not None:
                    await get_provider_oauth_runtime_api().record_success(
                        phase_db,
                        user_id,
                        provider,
                        auth_mode,
                        profile_id,
                        model=model,
                    )
                    commit = getattr(phase_db, "commit", None)
                    if callable(commit):
                        result = commit()
                        if inspect.isawaitable(result):
                            await result
        except Exception as metrics_exc:
            self._logger.warning(
                "[LLMExecutionPipelineService] OAuth success metrics update failed: provider=%s profile_id=%s error=%s",
                provider,
                profile_id,
                type(metrics_exc).__name__,
            )

        raw_policy = processor_config.get("oauth_account_policy")
        expected_active_profile_id = str(
            processor_config.get("oauth_sticky_expected_active_profile_id") or ""
        ).strip()
        if not isinstance(raw_policy, dict) or not expected_active_profile_id:
            return
        try:
            oauth_runtime_api = get_provider_oauth_runtime_api()
            context = oauth_runtime_api.build_selection_context(
                user_id=user_id,
                provider=provider,
                auth_mode=auth_mode,
                raw_policy=raw_policy,
                profile_id=profile_id,
                model=model,
                invocation_id=str(
                    processor_config.get("oauth_invocation_id")
                    or processor_config.get("invocation_id")
                    or processor_config.get("request_id")
                    or ""
                ) or None,
                session_id=str(
                    processor_config.get("oauth_session_id")
                    or processor_config.get("session_id")
                    or ""
                ) or None,
                continuation_id=str(
                    processor_config.get("oauth_continuation_id")
                    or processor_config.get("openai_previous_response_id")
                    or processor_config.get("previous_response_id")
                    or ""
                ) or None,
                websocket_id=str(
                    processor_config.get("oauth_websocket_id")
                    or processor_config.get("websocket_id")
                    or ""
                ) or None,
                sticky_attempt_profile_id=profile_id,
                sticky_expected_active_profile_id=expected_active_profile_id,
            )
            committed = await oauth_runtime_api.commit_sticky_success(
                context,
                successful_profile_id=profile_id,
                expected_active_profile_id=expected_active_profile_id,
            )
            if not committed:
                self._logger.info(
                    "[LLMExecutionPipelineService] Sticky OAuth success CAS skipped stale result: provider=%s expected=%s successful=%s",
                    provider,
                    expected_active_profile_id,
                    profile_id,
                )
        except Exception as sticky_exc:
            self._logger.warning(
                "[LLMExecutionPipelineService] Sticky OAuth success commit failed: provider=%s profile_id=%s error=%s",
                provider,
                profile_id,
                type(sticky_exc).__name__,
            )

    async def record_failure(
        self,
        *,
        provider: str,
        processor_config: Mapping[str, object],
        model_name: str,
        exc: Exception,
    ) -> None:
        identity = self._oauth_outcome_identity(
            provider=provider,
            processor_config=processor_config,
            model_name=model_name,
        )
        if identity is None:
            return
        user_id, auth_mode, profile_id, model = identity
        try:
            async with self._health_phase() as phase_db:
                if phase_db is None:
                    return
                await get_provider_oauth_runtime_api().record_failure_from_exception(
                    phase_db,
                    user_id,
                    provider,
                    auth_mode,
                    profile_id,
                    exc,
                    model=model,
                )
                commit = getattr(phase_db, "commit", None)
                if callable(commit):
                    result = commit()
                    if inspect.isawaitable(result):
                        await result
        except Exception as metrics_exc:
            self._logger.warning(
                "[LLMExecutionPipelineService] OAuth failure metrics update failed: provider=%s profile_id=%s error=%s",
                provider,
                profile_id,
                type(metrics_exc).__name__,
            )
