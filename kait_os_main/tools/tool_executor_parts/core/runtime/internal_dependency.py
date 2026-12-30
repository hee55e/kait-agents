"""Shared internal dependency execution seam for public-owner preserving compositions."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import Any

from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value
from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
from kait_os_main.tools.tool_executor_parts.core.preflight.file_recovery import reject_indirect_file_effect
from kait_os_main.tools.tool_executor_parts.core.preflight.native_effects import NativeRoute
from kait_os_main.tools.tool_executor_parts.core.preflight.native_spend import reject_indirect_spend
from kait_os_main.tools.tool_executor_parts.core.preflight.outbound_data import enforce_outbound_data
from kait_os_main.tools.tool_policy import decide_tool_allowed


@asynccontextmanager
async def _noop_async_context():
    yield


async def _execute_internal_dependency_with_db_scope(
    *,
    executor: Any,
    permission_owner_manual: dict[str, Any],
    dependency_manual: dict[str, Any],
    args: dict[str, Any],
    context: dict[str, Any],
) -> Any:
    """Open the dependency DB scope without re-entering public approval."""

    unit_of_work = getattr(executor, "unit_of_work", None)
    if unit_of_work is not None:
        session_scope = unit_of_work.open("tool.operation")
    else:
        from kait_os_main.db_models.database import AsyncSessionLocal

        try:
            session_scope = AsyncSessionLocal(purpose="tool.operation")
        except TypeError as exc:
            if "purpose" not in str(exc):
                raise
            session_scope = AsyncSessionLocal()

    async with session_scope as operation_db:
        operation_executor = executor._clone_for_db_operation_scope(operation_db)
        execution_context = operation_executor._resolve_execution_context_for_lock(context)
        execution_context.update(
            {
                "db": operation_db,
                "isolated_db_session": True,
                "db_operation_scope_active": True,
            }
        )
        operation_executor._update_context_preserving_trusted_authorization(
            **execution_context
        )
        if operation_executor._requires_tool_policy_hydration(dependency_manual, args):
            await operation_executor._hydrate_tool_policy_snapshot(
                manual=dependency_manual,
                execution_context=execution_context,
                db=operation_db,
                args=args,
            )
            operation_executor._update_context_preserving_trusted_authorization(
                **execution_context
            )
            execution_context = operation_executor._resolve_execution_context_for_lock(
                execution_context
            )

        try:
            result = await execute_internal_dependency(
                executor=operation_executor,
                permission_owner_manual=permission_owner_manual,
                dependency_manual=dependency_manual,
                args=args,
                context=execution_context,
            )
            inspection = operation_executor.inspect_result_contract(result)
            if inspection.get("failed"):
                await executor._rollback_db_operation_scope(operation_db)
                return result
            await executor._commit_db_operation_scope(operation_db)
            return result
        except BaseException:
            await executor._rollback_db_operation_scope(operation_db)
            raise


async def execute_internal_dependency(
    *,
    executor: Any,
    permission_owner_manual: dict[str, Any],
    dependency_manual: dict[str, Any],
    args: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> Any:
    """Execute a backend dependency without reclassifying it as a second public tool owner.

    Public allowlist/approval ownership remains with ``permission_owner_manual``.
    Dependency viability still follows the dependency manual for runtime/profile/env/handler truth.
    """
    if not isinstance(permission_owner_manual, dict) or not permission_owner_manual.get("name"):
        raise ValueError("permission_owner_manual is required for internal dependency execution")
    if not isinstance(dependency_manual, dict) or not dependency_manual.get("name"):
        raise ValueError("dependency_manual is required for internal dependency execution")
    if not hasattr(executor, "_prepare_execution_arguments"):
        raise RuntimeError("executor does not support internal dependency execution")

    dependency_tool_name = str(dependency_manual.get("name") or "").strip()
    if not dependency_tool_name:
        raise ValueError("dependency_manual.name is required")

    profile = get_active_capability_profile()
    policy_decision = decide_tool_allowed(dependency_manual, tool_name=dependency_tool_name, profile=profile)
    if not policy_decision.allowed:
        raise ValueError(f"Internal dependency unavailable: {policy_decision.reason}")

    execution_context = executor._resolve_execution_context_for_lock(context)
    if (
        not bool(execution_context.get("db_operation_scope_active"))
        and executor._requires_db_operation_scope(dependency_manual, args)
    ):
        return await _execute_internal_dependency_with_db_scope(
            executor=executor,
            permission_owner_manual=permission_owner_manual,
            dependency_manual=dependency_manual,
            args=dict(args or {}),
            context=execution_context,
        )

    await executor._rollback_runtime_db_if_needed(
        context=execution_context,
        reason=f"internal_dependency:preflight:{dependency_tool_name}",
    )

    started_at = time.perf_counter()
    declared_route = NativeRoute.capture(dependency_manual)
    enforce_outbound_data(dependency_manual, args)
    resolved_args, resolved_provider = await executor._prepare_execution_arguments(
        dependency_manual,
        dict(args or {}),
    )
    declared_route.check(dependency_manual, resolved_provider)
    enforce_outbound_data(dependency_manual, resolved_args)
    lock_spec = executor._resolve_execution_lock_spec(
        manual=dependency_manual,
        args=resolved_args,
        context=execution_context,
        tool_name=dependency_tool_name,
    )
    lock_context = _noop_async_context()
    if lock_spec is not None:
        from kait_os_main.services.tools.execution_lock import acquire_tool_execution_guard

        lock_context = acquire_tool_execution_guard(
            key=lock_spec.key,
            timeout_ms=lock_spec.timeout_ms,
            db_session=executor._resolve_execution_db_for_lock(execution_context),
            distributed=bool(getattr(lock_spec, "distributed", True)),
        )

    async with lock_context:
        declared_route.check(dependency_manual, resolved_provider)
        enforce_outbound_data(dependency_manual, resolved_args)
        reject_indirect_file_effect(dependency_manual, resolved_args, execution_context)
        reject_indirect_spend(dependency_manual, resolved_args, execution_context,
                              owner=permission_owner_manual, raw=args, provider=resolved_provider)
        execution_result = await executor._delegate_execution(
            dependency_manual,
            resolved_args,
            resolved_provider,
            execution_context,
        )
        execution_result = normalize_tool_result_value(execution_result)
        executor._raise_if_execution_failed(
            execution_result,
            tool_name=dependency_tool_name,
            tool_args=resolved_args,
            manual=dependency_manual,
        )
        processed = await executor.result_processor.process_result(
            execution_result,
            dependency_manual,
            resolved_args,
            dependency_tool_name,
        )
        return executor._attach_execution_timing(
            processed,
            duration_ms=executor._compute_duration_ms(started_at),
        )
