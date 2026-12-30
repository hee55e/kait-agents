"""
Python Sandbox 구현 (Fast Path & Isolated Path 가변 구조)

보안 계층:
1. AST 정적 분석 — 위험 패턴 차단
2. Builtin 제한 — 허용된 함수만 노출
3. 선택적 프로세스 격리 — 무한 루프 및 시스템 중단 방어 (use_isolation=True 시)
"""

import ast
import asyncio
import inspect
import io
import logging
import time
import traceback
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from .base import BaseSandbox, SandboxConfig, SandboxResult, SandboxStatus

logger = logging.getLogger(__name__)


_FORBIDDEN_DUNDER_ATTRIBUTES = {
    "__base__",
    "__bases__",
    "__class__",
    "__dict__",
    "__getattribute__",
    "__globals__",
    "__mro__",
    "__subclasses__",
    "__traceback__",
}

_FORBIDDEN_SYSTEM_ATTRIBUTES = {
    "tb_frame",
    "f_back",
    "f_globals",
    "f_code",
}


class PythonSandbox(BaseSandbox):
    """
    Python 코드를 안전하게 실행하는 샌드박스.
    isolation 설정에 따라 In-Process(빠름) 또는 Process-Isolated(보안 강화) 경로를 선택.
    """

    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        """코드 안전성 사전 검증 (AST 정적 분석)"""
        try:
            tree = ast.parse(code)
            dangerous_nodes = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    if node.attr in _FORBIDDEN_DUNDER_ATTRIBUTES:
                        dangerous_nodes.append(f"허용되지 않은 특수 속성 접근: {node.attr}")
                    elif node.attr in _FORBIDDEN_SYSTEM_ATTRIBUTES:
                        dangerous_nodes.append(f"허용되지 않은 시스템 프레임 속성 접근: {node.attr}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in ("eval", "exec", "compile", "__import__"):
                        dangerous_nodes.append(f"위험한 함수 호출: {node.func.id}")
                    if node.func.id == "open" and not self.config.allow_filesystem_read:
                        dangerous_nodes.append("파일 I/O 권한 없음: open()")
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name not in (self.config.allowed_modules or []):
                            dangerous_nodes.append(f"허용되지 않은 모듈: {alias.name}")
                if isinstance(node, ast.ImportFrom):
                    if node.module and node.module not in (self.config.allowed_modules or []):
                        dangerous_nodes.append(f"허용되지 않은 모듈: {node.module}")
            if dangerous_nodes:
                return False, "; ".join(dangerous_nodes)
            return True, None
        except SyntaxError as e:
            return False, f"구문 오류: {e}"
        except Exception as e:
            return False, f"검증 오류: {e}"

    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        """Python 코드를 실행"""
        is_safe, error_msg = await self.validate_code(code)
        if not is_safe:
            return SandboxResult(
                status=SandboxStatus.PERMISSION_DENIED,
                output=None,
                error_message=f"코드 검증 실패: {error_msg}",
            )

        # 1. 프로세스 격리 실행이 명시적으로 요청된 경우
        if self.config.use_isolation:
            return await self._execute_isolated(code, context or {})

        # 2. 기본값: In-Process 스레드 실행 (Fast Path)
        return await self._execute_fast(code, context or {})

    async def _execute_fast(self, code: str, context: dict[str, Any]) -> SandboxResult:
        """현재 프로세스 스레드에서 빠르게 실행"""
        start_time = time.perf_counter()
        timeout = self.config.timeout_seconds
        try:
            if timeout and timeout > 0:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._execute_logic, code, context),
                    timeout=timeout
                )
            return await asyncio.to_thread(self._execute_logic, code, context)
        except asyncio.TimeoutError:
            return SandboxResult(
                status=SandboxStatus.TIMEOUT,
                output=None,
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
                error_message=f"Timeout: {timeout}s exceeded (In-process)"
            )
        except Exception as e:
            return SandboxResult(
                status=SandboxStatus.EXECUTION_ERROR,
                output=None,
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
                error_message=f"Internal Error: {str(e)}"
            )

    async def _execute_isolated(self, code: str, context: dict[str, Any]) -> SandboxResult:
        """별도 프로세스에서 실행하여 시스템 중단 방지 (Slow path, safe for loops)"""
        from concurrent.futures import ProcessPoolExecutor

        start_time = time.perf_counter()
        timeout = self.config.timeout_seconds
        executor = ProcessPoolExecutor(max_workers=1)
        timed_out = False

        try:
            loop = asyncio.get_running_loop()
            # _isolated_worker_stub는 모듈 레벨 함수여야 함 (피클링 가능)
            future = loop.run_in_executor(
                executor,
                _isolated_worker_stub,
                code,
                context,
                self.config,
            )
            if timeout and timeout > 0:
                # 프로세스 오버헤드를 감안한 여유 버퍼를 포함한다.
                return await asyncio.wait_for(future, timeout=timeout + 1.0)
            return await future
        except asyncio.TimeoutError:
            timed_out = True
            await asyncio.to_thread(self._terminate_process_pool_workers, executor)
            return SandboxResult(
                status=SandboxStatus.TIMEOUT,
                output=None,
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
                error_message=f"Timeout: {timeout}s exceeded (Isolated process)",
            )
        except Exception as e:
            return SandboxResult(
                status=SandboxStatus.EXECUTION_ERROR,
                output=None,
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
                error_message=f"Isolation Error: {str(e)}",
            )
        finally:
            # wait=True 종료는 별도 스레드로 보내서 이벤트 루프 정체를 방지한다.
            await self._shutdown_process_pool(executor, wait=not timed_out)

    @staticmethod
    def _terminate_process_pool_workers(executor: Any) -> None:
        """타임아웃 발생 시 worker 프로세스를 강제 종료한다."""
        processes = getattr(executor, "_processes", None)
        if not isinstance(processes, dict):
            return

        for proc in list(processes.values()):
            if proc and proc.is_alive():
                proc.terminate()

        for proc in list(processes.values()):
            if not proc:
                continue
            proc.join(timeout=0.2)
            if proc.is_alive():
                kill = getattr(proc, "kill", None)
                if callable(kill):
                    kill()

    async def _shutdown_process_pool(self, executor: Any, *, wait: bool) -> None:
        """Process pool 종료를 이벤트 루프 밖에서 처리한다."""
        try:
            await asyncio.to_thread(executor.shutdown, wait=wait, cancel_futures=True)
        except TypeError:
            await asyncio.to_thread(executor.shutdown, wait=wait)
        except Exception as exc:
            logger.warning("[PythonSandbox] Process pool shutdown failed: %s", exc)

    def _execute_logic(self, code: str, context: dict[str, Any]) -> SandboxResult:
        """실제 코드 실행 로직 (동기)"""
        start_time = time.perf_counter()
        stdout_capture = io.StringIO()
        stderr_capture = io.StringIO()
        try:
            safe_env = self._build_safe_env(context)
            with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                byte_code = compile(code, "<sandbox>", "exec")
                exec(byte_code, safe_env)  # noqa: S102

            result_val = self._extract_result(safe_env, context)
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

    def _build_safe_env(self, context: dict[str, Any]) -> dict[str, Any]:
        """제한된 실행 환경 구성"""
        config = self.config

        def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
            allowed = config.allowed_modules or []
            if name not in allowed:
                raise ImportError(f"Module '{name}' is not allowed in this sandbox.")
            return __import__(name, globals, locals, fromlist, level)

        safe_builtins = {
            "sum": sum, "min": min, "max": max, "len": len, "abs": abs,
            "all": all, "any": any, "round": round, "sorted": sorted,
            "reversed": reversed, "enumerate": enumerate, "zip": zip,
            "map": map, "filter": filter, "range": range, "list": list,
            "dict": dict, "set": set, "tuple": tuple, "str": str,
            "int": int, "float": float, "bool": bool, "type": type,
            "isinstance": isinstance, "print": print, "__import__": safe_import,
            "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
            "KeyError": KeyError, "IndexError": IndexError, "AttributeError": AttributeError,
        }

        safe_env: dict[str, Any] = {"__builtins__": safe_builtins}
        safe_env.update(context)
        return safe_env

    @staticmethod
    def _extract_result(safe_env: dict[str, Any], context: dict[str, Any]) -> Any:
        """실행 결과 추출 로직"""
        result_val = safe_env.get("result")
        if result_val is not None:
            return result_val

        target_func = safe_env.get("execute")
        if target_func and callable(target_func):
            sig = inspect.signature(target_func)
            params_count = len(sig.parameters)
            params_val = context.get("params") if "params" in context else context.get("input_data")
            ctx_val = context.get("ctx") if "ctx" in context else context.get("context", {})
            if params_count >= 2:
                return target_func(params_val, ctx_val)
            return target_func(params_val)
        return None


def _isolated_worker_stub(code: str, context: dict[str, Any], config: Any) -> SandboxResult:
    """별도 프로세스에서 실행될 워커 엔트리 포인트"""
    # 순환 참조 방지를 위해 로컬 임포트
    from kait_os_main.core.sandbox.python_sandbox import PythonSandbox
    sandbox = PythonSandbox(config)
    # 워커 내에서는 In-Process 로직으로 실행
    return sandbox._execute_logic(code, context)
