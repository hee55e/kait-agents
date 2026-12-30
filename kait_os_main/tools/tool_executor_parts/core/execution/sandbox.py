"""Sandbox execution mixin for tool executor."""

from __future__ import annotations

import ast
import logging
from typing import Any

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.runtime.service_ports import get_python_sandbox
from kait_os_main.core.sandbox.presets import (
    PRESET_TOOL_EXECUTOR_USER_CODE,
    build_sandbox_config_from_preset,
)

logger = logging.getLogger(__name__)


class ToolExecutorSandboxMixin:
    async def _execute_user_code_sandboxed(
        self,
        python_code: str,
        args: dict[str, Any],
        context: dict[str, Any] | None,
        manual: dict[str, Any],
    ) -> Any:
        """Sandbox provider 계약을 통해 사용자 코드를 실행."""
        config, timeout_seconds = self._build_sandbox_config(manual)
        sandbox = get_python_sandbox(config=config)
        wrapped_code = self._build_wrapped_code(python_code)
        sandbox_context = {"params": args, "ctx": context or {}}
        sandbox_result = await sandbox.execute(wrapped_code, sandbox_context)

        if sandbox_result.status.value == "success":
            return sandbox_result.output

        self._raise_sandbox_failure(
            status=sandbox_result.status.value,
            error_message=sandbox_result.error_message,
            timeout_seconds=timeout_seconds,
            manual=manual,
            args=args,
        )
        return None

    @staticmethod
    def _build_sandbox_config(manual: dict[str, Any]) -> tuple[Any, float]:
        sandbox_config = manual.get("sandbox_config", {})
        if not isinstance(sandbox_config, dict):
            sandbox_config = {}

        config = build_sandbox_config_from_preset(
            PRESET_TOOL_EXECUTOR_USER_CODE,
            timeout_seconds=sandbox_config.get("timeout_seconds"),
            allowed_modules=sandbox_config.get("allowed_modules"),
            max_memory_mb=sandbox_config.get("max_memory_mb"),
        )

        requested_isolation = sandbox_config.get("use_isolation")
        requested_false = requested_isolation is False or (
            isinstance(requested_isolation, str)
            and coerce_bool_value(requested_isolation, default=False) is False
        )
        if requested_false:
            logger.warning(
                "[Sandbox] manual sandbox_config.use_isolation=false is ignored for safety. "
                "Isolated execution is enforced to prevent runtime freeze."
            )
        config.use_isolation = True

        return config, float(config.timeout_seconds)

    def _build_wrapped_code(self, python_code: str) -> str:
        call_str = self._build_execute_call_string(python_code)
        return f"""
{python_code}

# execute 함수 호출
result = execute({call_str})
"""

    @staticmethod
    def _build_execute_call_string(python_code: str) -> str:
        has_params = False
        has_context = False
        try:
            tree = ast.parse(python_code)
            for node in ast.walk(tree):
                is_exec_func = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "execute"
                if not is_exec_func:
                    continue
                arg_names = [arg.arg for arg in node.args.args]
                has_params = "params" in arg_names
                has_context = "context" in arg_names
                break
        except Exception:
            has_params = True

        call_args: list[str] = []
        if has_params:
            call_args.append("params=params")
        if has_context:
            call_args.append("context=ctx")
        if not has_params and not has_context:
            return "**params"
        return ", ".join(call_args)

    @staticmethod
    def _raise_sandbox_failure(
        *,
        status: str,
        error_message: str | None,
        timeout_seconds: float,
        manual: dict[str, Any],
        args: dict[str, Any],
    ) -> None:
        from kait_os_main.core.exceptions import ToolExecutionError

        tool_name = manual.get("name", "unknown_tool")
        if status == "timeout":
            logger.warning("[Sandbox] Timeout after %ss", timeout_seconds)
            raise ToolExecutionError(
                f"[UTCP] Execution timeout ({timeout_seconds}s)",
                tool_name=tool_name,
                tool_args=args,
            )

        if status == "permission_denied":
            logger.warning("[Sandbox] Permission denied: %s", error_message)
            raise ToolExecutionError(
                f"[UTCP] Security violation: {error_message}",
                tool_name=tool_name,
                tool_args=args,
            )

        logger.error("[Sandbox] Execution error: %s", error_message)
        raise ToolExecutionError(
            f"[UTCP] Execution error: {error_message}",
            tool_name=tool_name,
            tool_args=args,
        )
