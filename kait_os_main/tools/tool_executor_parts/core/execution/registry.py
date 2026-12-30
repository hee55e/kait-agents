"""Handler registry integration mixin for tool executor."""

from __future__ import annotations

import logging
from typing import Any, Protocol, runtime_checkable

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate

from kait_os_main.services.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS,
)
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext
from kait_os_main.tools.handlers.registry import get_required_extras, resolve_handler_registry_snapshot
from kait_os_main.tools.tool_context import get_execution_logs

logger = logging.getLogger(__name__)


@runtime_checkable
class HandlerRegistryExtrasView(Protocol):
    def get_required_extras(self, provider_type: str) -> set[str]: ...


@runtime_checkable
class HandlerRegistryHandlerView(Protocol):
    def get_handler(
        self,
        provider_type: str,
        context: HandlerContext,
        validate: bool = True,
    ) -> BaseHandler: ...


@runtime_checkable
class HandlerRegistrySnapshotFactory(Protocol):
    def create_snapshot(self) -> object: ...


def _handler_registry_execution_view(registry: object) -> HandlerRegistryHandlerView:
    candidate = registry.create_snapshot() if isinstance(registry, HandlerRegistrySnapshotFactory) else registry
    if not isinstance(candidate, HandlerRegistryHandlerView):
        raise TypeError("handler registry execution view must provide get_handler")
    return candidate


class ToolExecutorRegistryMixin:
    db: Any
    unit_of_work: Any
    user: Any
    session_id: Any
    ai_instance_id: Any
    timeout_seconds: int
    api_key_manager: Any

    def _resolve_tool_required_extras(
        self,
        provider_type: str,
        *,
        handler_registry: object | None = None,
    ) -> set[str]:
        """Read capabilities from the execution snapshot, with legacy direct-call fallback."""
        if isinstance(handler_registry, HandlerRegistryExtrasView):
            return handler_registry.get_required_extras(provider_type)
        return get_required_extras(provider_type)

    @staticmethod
    def _merge_handler_user(
        execution_context: dict[str, Any] | None,
        base_user: Any,
    ) -> Any:
        if not isinstance(execution_context, dict):
            return base_user

        context_user = execution_context.get("user")
        if context_user is not None:
            return context_user

        context_user_id = execution_context.get("user_id")
        if not context_user_id:
            return base_user

        if extract_user_id_candidate(base_user) == context_user_id:
            return base_user

        return {"user_id": context_user_id}

    def _build_handler_context(
        self,
        provider_type: str,
        execution_context: dict[str, Any] | None = None,
        *,
        handler_registry: object | None = None,
    ) -> HandlerContext:
        """provider_type에 필요한 extras를 채운 HandlerContext 생성."""
        extras: dict[str, Any] = {}
        required_extras = self._resolve_tool_required_extras(
            provider_type,
            handler_registry=handler_registry,
        )

        if "tool_executor" in required_extras:
            extras["tool_executor"] = self
        if "api_key_manager" in required_extras:
            extras["api_key_manager"] = self.api_key_manager
        if "execution_log_service" in required_extras:
            try:
                extras["execution_log_service"] = get_execution_logs()
            except Exception as error:
                logger.debug("Execution log service not available: %s", error)

        if isinstance(execution_context, dict):
            if provider_type == "ai_manager":
                from ..runtime.direct_tool_approval import get_direct_approval_context

                direct_approval = get_direct_approval_context(execution_context)
                if direct_approval is not None:
                    extras["_direct_approval_context"] = direct_approval
            passthrough_keys = tuple(
                dict.fromkeys(
                    (
                        "skill_manifest_snapshot",
                        "skill_manifest_conflicts",
                        "processor",
                        "processor_config",
                        "request_metadata",
                        "filter_params",
                        "processor_id",
                        "current_processor_id",
                        "runtime_mounts",
                        "mounts",
                        "project_root",
                        "workspace_root",
                        "workspace_path",
                        "root_path",
                        "cwd",
                        "working_directory",
                        "workspace",
                        "policy_snapshot",
                        "filesystem_config",
                        "_category_filesystem_scope_snapshot",
                        "project_working_directory",
                        "filesystem_config_json",
                        "shell_config",
                        "shell_config_json",
                        "terminal_config",
                        "terminal_config_json",
                        "_user_env_cache",
                        "_user_env_cache_loaded",
                        # Approval resume state must reach handler-local policy checks.
                        # These values originate from the Tool Gate/checkpoint runtime;
                        # callers cannot self-grant them through ordinary tool args.
                        "skip_hitl",
                        "approved_actions",
                        "approved_tool_names",
                        "run_cache",
                        "owner_input_attestation",
                        "_active_exact_action_approval",

                        "_active_authorization_decision",
                        # Subagent worker contract + server-owned tool narrowing:
                        # runtime-owned, needed by nested `subagent` calls for
                        # depth accounting and by handlers that narrow further.
                        "subagent_worker",
                        "_server_owned_tool_narrowing",
                        "node_id",
                        "subagent_current_turn",
                        *CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS,
                    )
                )
            )
            for key in passthrough_keys:
                if key in execution_context:
                    value = execution_context[key]
                    extras[key] = dict(value) if key == "_user_env_cache" and isinstance(value, dict) else value
            for key in ("execution_id", "trace_id", "request_id"):
                value = execution_context.get(key)
                if value:
                    extras[key] = str(value)

        # DB and its session-factory capability are attenuated at the handler
        # boundary.  Merely inheriting them from a request context must never
        # make a filesystem/shell/http handler DB-capable; only the Tool Gate's
        # bounded operation scope may activate them.
        db_scope_active = bool(
            isinstance(execution_context, dict)
            and execution_context.get("db_operation_scope_active")
        )
        resolved_db = self.db if db_scope_active else None
        resolved_session_id = str(self.session_id) if self.session_id else None
        resolved_ai_instance_id = str(self.ai_instance_id) if self.ai_instance_id else None
        if isinstance(execution_context, dict):
            context_db = execution_context.get("db") if db_scope_active else None
            if db_scope_active and context_db is not None:
                resolved_db = context_db
            context_session_id = execution_context.get("session_id")
            if context_session_id:
                resolved_session_id = str(context_session_id)
            context_ai_instance_id = execution_context.get("ai_instance_id") or execution_context.get("current_ai_id")
            if context_ai_instance_id:
                resolved_ai_instance_id = str(context_ai_instance_id)

        resolved_unit_of_work = self.unit_of_work if db_scope_active else None
        if (
            db_scope_active
            and isinstance(execution_context, dict)
            and execution_context.get("unit_of_work") is not None
        ):
            resolved_unit_of_work = execution_context.get("unit_of_work")

        return HandlerContext(
            db=resolved_db,
            unit_of_work=resolved_unit_of_work,
            user=self._merge_handler_user(execution_context, self.user),
            session_id=resolved_session_id,
            ai_instance_id=resolved_ai_instance_id,
            timeout_seconds=self.timeout_seconds,
            extras=extras,
        )

    async def _execute_via_registry(
        self,
        provider_type: str,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        execution_context: dict[str, Any] | None = None,
    ) -> Any:
        """HandlerRegistry를 통한 provider 실행."""
        from kait_os_main.core.exceptions import ToolExecutionError
        from kait_os_main.tools.handlers.base import HandlerNotFoundError

        handler_registry = _handler_registry_execution_view(
            resolve_handler_registry_snapshot()
        )
        context = self._build_handler_context(
            provider_type,
            execution_context=execution_context,
            handler_registry=handler_registry,
        )
        try:
            handler = handler_registry.get_handler(provider_type, context, validate=True)
            return await handler.execute(provider, args, manual, context)
        except HandlerNotFoundError:
            logger.debug("Handler not found in registry for '%s'", provider_type)
            raise
        except ToolExecutionError:
            raise
        except Exception as error:
            from kait_os_main.core.permissions.approval_policy import HITLInterrupt

            if isinstance(error, HITLInterrupt):
                raise
            logger.error("Handler execution failed for '%s': %s", provider_type, error, exc_info=True)
            raise ToolExecutionError(
                f"Handler execution failed for '{provider_type}': {error}",
                tool_name=manual.get("name", "unknown_tool"),
                tool_args=args,
                provider_type=provider_type,
            ) from error
