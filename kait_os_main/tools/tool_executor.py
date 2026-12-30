# 파일명: tools/tool_executor.py
"""
UTCP 도구 실행 서비스 (Facade)

실행/정책/레지스트리/샌드박스 로직은 tool_executor_parts의 mixin으로 분리한다.
외부 공개 계약(ToolExecutorService + tool_context API export)은 유지한다.
"""

import logging
from typing import Any

from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig

from .processing.argument_processor import ArgumentProcessor
from .processing.result_processor import ResultProcessor
from .tool_context import (
    get_client_secrets,
    get_execution_logs,
    get_tool_execution_context,
    set_client_secrets,
    set_execution_logs,
)
from .tool_executor_parts import (
    ToolExecutorApprovalsMixin,
    ToolExecutorContractsMixin,
    ToolExecutorExecutionMixin,
    ToolExecutorPreparationMixin,
    ToolExecutorRegistryMixin,
    ToolExecutorRuntimeMixin,
    ToolExecutorSandboxMixin,
    execute_internal_dependency,
)
from .tool_executor_parts.core.runtime.codex_inner_approval import (
    CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY,
    issue_codex_inner_approval_grant,
)

from .tool_executor_parts.core.runtime.timeout_policy import ToolTimeoutPolicyMixin
from .tool_executor_parts.core.runtime.utcp_direct_admission import (
    validate_utcp_direct_admission,
)

logger = logging.getLogger(__name__)
_CONTEXT_UNSET = object()

_UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS = frozenset(
    {
        "authorization_document",
        "authorization_snapshot",
        "tool_authorization",
        "trusted_authorization_document",
        "_active_authorization_decision",
    }
)

# Backward compatibility exports
__all__ = [
    "CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY",
    "ToolExecutorService",
    "issue_codex_inner_approval_grant",
    "get_client_secrets",
    "set_client_secrets",
    "get_execution_logs",
    "set_execution_logs",
    "execute_internal_dependency",
    "validate_utcp_direct_admission",
]


class ToolExecutorService(
    ToolTimeoutPolicyMixin,
    ToolExecutorRuntimeMixin,
    ToolExecutorPreparationMixin,
    ToolExecutorExecutionMixin,
    ToolExecutorRegistryMixin,
    ToolExecutorSandboxMixin,
    ToolExecutorApprovalsMixin,
    ToolExecutorContractsMixin,
):
    """
    UTCP 도구 실행 서비스

    퍼블릭 파사드 책임:
    1. 요청 스코프 컨텍스트 보관
    2. 공용 processor 인스턴스 보관
    3. 분리된 mixin 조립
    """

    def __init__(
        self,
        *,
        timeout_seconds: int | float | None = RuntimeExecutorConfig.TOOL_TIMEOUT,
        db: Any = None,
        user: Any = None,
        session_id: Any = None,
        ai_instance_id: Any = None,
        unit_of_work: Any = None,
        user_env: Any = None,
        request_prompt: Any = None,
        start_datetime: Any = None,
        trusted_authorization_document: Any = None,
        trusted_session_authorization_document: Any = None,
    ):
        self.timeout_seconds = timeout_seconds
        self.db = db
        self.unit_of_work = unit_of_work
        self.user = user
        self.user_env = user_env
        self.request_prompt = request_prompt
        self.start_datetime = start_datetime
        self.session_id = session_id
        self.ai_instance_id = ai_instance_id
        self._trusted_authorization_document = self._normalize_trusted_authorization_document(
            trusted_authorization_document
        )
        self._trusted_session_authorization_document = (
            self._normalize_trusted_session_authorization_document(
                trusted_session_authorization_document
            )
        )
        if (
            self._trusted_authorization_document is not None
            and self._trusted_session_authorization_document is None
        ):
            from kait_os_main.core.permissions.session_authorization_policy_document import (
                build_empty_session_authorization_document,
            )

            self._trusted_session_authorization_document = (
                build_empty_session_authorization_document()
            )
        self._trusted_authorization_user_id = self._canonical_authenticated_user_id(user)

        # A server-injected document without a live DB/UoW can authorize only
        # one isolated execution operation. Reusable executors must be refreshed
        # or validated against authoritative server state for every later target.
        self._trusted_authorization_single_operation_available = (
            self._trusted_authorization_document is not None
        )
        self._trusted_session_authorization_single_operation_available = (
            self._trusted_session_authorization_document is not None
        )
        self._trusted_authorization_operation_id = None
        self._trusted_authorization_operation_document = None
        self._trusted_session_authorization_operation_document = None
        self.api_key_manager = None

        self.arg_processor = ArgumentProcessor()
        self.result_processor = ResultProcessor()

    @staticmethod
    def _normalize_trusted_authorization_document(value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        from kait_os_main.core.permissions.authorization_policy_document import (
            normalize_authorization_document,
        )

        return normalize_authorization_document(value, require_digest=True)

    @staticmethod
    def _normalize_trusted_session_authorization_document(
        value: Any,
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        from kait_os_main.core.permissions.session_authorization_policy_document import (
            normalize_session_authorization_document,
        )

        return normalize_session_authorization_document(value, require_digest=True)

    @staticmethod
    def _canonical_authenticated_user_id(user: Any) -> str | None:
        from uuid import UUID

        from kait_os_main.core.common.uuid_utils import extract_user_id_candidate

        candidate = extract_user_id_candidate(user)
        if candidate is None:
            return None
        try:
            return str(UUID(str(candidate)))
        except (TypeError, ValueError, AttributeError):
            return None

    def update_context(
        self,
        *,
        db=_CONTEXT_UNSET,
        user=_CONTEXT_UNSET,
        session_id=_CONTEXT_UNSET,
        ai_instance_id=_CONTEXT_UNSET,
        unit_of_work=_CONTEXT_UNSET,
        user_env=_CONTEXT_UNSET,
        request_prompt=_CONTEXT_UNSET,
        start_datetime=_CONTEXT_UNSET,
        trusted_authorization_document=_CONTEXT_UNSET,
        trusted_session_authorization_document=_CONTEXT_UNSET,
        **runtime_context,
    ) -> None:
        """요청 스코프 컨텍스트 갱신 (singleton processor 대응)."""
        if db is not _CONTEXT_UNSET:
            self.db = db
        if unit_of_work is not _CONTEXT_UNSET:
            self.unit_of_work = unit_of_work
        if user is not _CONTEXT_UNSET:
            self.user = user
        if user_env is not _CONTEXT_UNSET:
            self.user_env = user_env
        if request_prompt is not _CONTEXT_UNSET:
            self.request_prompt = request_prompt
        if start_datetime is not _CONTEXT_UNSET:
            self.start_datetime = start_datetime
        if session_id is not _CONTEXT_UNSET:
            self.session_id = session_id
        if ai_instance_id is not _CONTEXT_UNSET:
            self.ai_instance_id = ai_instance_id
        if trusted_authorization_document is not _CONTEXT_UNSET:
            self._trusted_authorization_document = self._normalize_trusted_authorization_document(
                trusted_authorization_document
            )
            self._trusted_session_authorization_document = (
                self._normalize_trusted_session_authorization_document(
                    trusted_session_authorization_document
                    if trusted_session_authorization_document is not _CONTEXT_UNSET
                    else None
                )
            )
            if self._trusted_session_authorization_document is None:
                from kait_os_main.core.permissions.session_authorization_policy_document import (
                    build_empty_session_authorization_document,
                )

                self._trusted_session_authorization_document = (
                    build_empty_session_authorization_document()
                )
            self._trusted_authorization_user_id = self._canonical_authenticated_user_id(self.user)

            self._trusted_authorization_single_operation_available = (
                self._trusted_authorization_document is not None
            )
            self._trusted_session_authorization_single_operation_available = (
                self._trusted_session_authorization_document is not None
            )
            self._trusted_authorization_operation_id = None
            self._trusted_authorization_operation_document = None
            self._trusted_session_authorization_operation_document = None
        elif user is not _CONTEXT_UNSET:
            # A singleton executor is reused across requests. Never retain a
            # previous request's Owner document unless the new request refreshes
            # it explicitly; direct paths may rehydrate from their server-owned
            # DB/UoW capability on first execution.
            self._trusted_authorization_document = None
            self._trusted_session_authorization_document = None
            self._trusted_authorization_user_id = None

            self._trusted_authorization_single_operation_available = False
            self._trusted_session_authorization_single_operation_available = False
            self._trusted_authorization_operation_id = None
            self._trusted_authorization_operation_document = None
            self._trusted_session_authorization_operation_document = None
        current_context = dict(getattr(self, "context", {}) or {})
        if user is not _CONTEXT_UNSET:
            current_context.pop("user_id", None)
        current_context.update(
            {
                key: value
                for key, value in runtime_context.items()
                if key not in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS
            }
        )
        for key in _UNTRUSTED_AUTHORIZATION_CONTEXT_KEYS:
            current_context.pop(key, None)
        for key, value in (
            ("db", db),
            ("unit_of_work", unit_of_work),
            ("user", user),
            ("session_id", session_id),
            ("ai_instance_id", ai_instance_id),
            ("user_env", user_env),
            ("request_prompt", request_prompt),
            ("start_datetime", start_datetime),
        ):
            if value is _CONTEXT_UNSET:
                continue
            if value is not None or key in {
                "db",
                "unit_of_work",
                "user",
                "session_id",
                "ai_instance_id",
                "user_env",
                "request_prompt",
                "start_datetime",
            }:
                current_context[key] = value
        # ``uow`` is a compatibility alias consumed by a few execution-context
        # bridges.  Clear it together with the canonical capability so a reused
        # executor cannot resurrect a session factory from an older request.
        if unit_of_work is not _CONTEXT_UNSET:
            current_context["uow"] = unit_of_work
        self.context = current_context

    async def prefetch_user_env(self) -> dict[str, str]:
        """Load the execution-scoped environment snapshot before tool fan-out.

        Detached orchestration deliberately gives the executor no long-lived DB
        session.  Open one bounded read scope here instead of making every
        filesystem-policy tool reopen the same UserEnv rows.
        """
        tool_context = get_tool_execution_context() or {}
        if bool(tool_context.get("_user_env_cache_loaded")):
            return await self._load_user_env_variables(None)

        if self.db is not None or tool_context.get("db") is not None:
            return await self._load_user_env_variables(None)

        unit_of_work = self.unit_of_work or tool_context.get("unit_of_work") or tool_context.get("uow")
        if unit_of_work is None:
            return await self._load_user_env_variables(None)

        async with unit_of_work.open("tool.user_env_prefetch") as prefetch_db:
            return await self._load_user_env_variables(None, db_override=prefetch_db)

    async def execute_internal_dependency(
        self,
        *,
        permission_owner_manual: dict[str, Any],
        dependency_manual: dict[str, Any],
        args: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> Any:
        return await execute_internal_dependency(
            executor=self,
            permission_owner_manual=permission_owner_manual,
            dependency_manual=dependency_manual,
            args=args,
            context=context,
        )
