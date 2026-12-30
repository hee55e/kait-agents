"""
Unrestricted Sandbox (Client Local Only)

WARNING:
- This sandbox executes Python code without any security restrictions.
- Intended ONLY for trusted, local client usage.
- Do NOT enable this in cloud or multi-tenant environments.
"""

from __future__ import annotations

import asyncio
import builtins
import io
import time
import traceback
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from kait_os_main.core.interfaces.sandbox import SandboxInterface
from kait_os_main.core.sandbox.base import SandboxConfig, SandboxResult, SandboxStatus


class UnrestrictedSandbox(SandboxInterface):
    """
    Fully unrestricted sandbox for local, trusted environments.

    - No module allowlist
    - Executes in-process (no isolation)
    """

    def __init__(self, config: SandboxConfig | None = None):
        self.config = config or SandboxConfig()

    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        # In unrestricted mode, we do not block any code.
        return True, None

    def _execute_sync(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        start_time = time.perf_counter()
        stdout_capture, stderr_capture = io.StringIO(), io.StringIO()
        env: dict[str, Any] = {"__builtins__": builtins.__dict__}
        if context:
            env.update(context)

        try:
            with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                exec(code, env)

            result_val = env.get("result")
            if result_val is None:
                target_func = env.get("execute")
                if callable(target_func):
                    import inspect

                    sig = inspect.signature(target_func)
                    params_count = len(sig.parameters)
                    params_val = None
                    ctx_val = {}
                    if context:
                        if "params" in context:
                            params_val = context.get("params")
                        else:
                            params_val = context.get("input_data")
                        ctx_val = context.get("ctx") or context.get("context") or {}

                    if params_count >= 2:
                        result_val = target_func(params_val, ctx_val)
                    else:
                        result_val = target_func(params_val)

            return SandboxResult(
                status=SandboxStatus.SUCCESS,
                output=result_val,
                stdout=stdout_capture.getvalue(),
                stderr=stderr_capture.getvalue(),
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
            )
        except Exception:
            return SandboxResult(
                status=SandboxStatus.EXECUTION_ERROR,
                output=None,
                stdout=stdout_capture.getvalue(),
                stderr=stderr_capture.getvalue(),
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
                error_message=traceback.format_exc(),
            )

    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        timeout_seconds = float(getattr(self.config, "timeout_seconds", 0) or 0)
        started = time.perf_counter()

        try:
            if timeout_seconds > 0:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._execute_sync, code, context),
                    timeout=timeout_seconds,
                )
            return await asyncio.to_thread(self._execute_sync, code, context)
        except TimeoutError:
            return SandboxResult(
                status=SandboxStatus.TIMEOUT,
                output=None,
                stdout="",
                stderr="",
                execution_time_ms=(time.perf_counter() - started) * 1000,
                error_message=f"Timeout: {timeout_seconds:.1f}s exceeded",
            )
