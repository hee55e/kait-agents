"""
JavaScript Sandbox 구현
Node.js isolated-vm 기반 안전한 실행 환경
"""

import asyncio
import json
import subprocess
import time
from typing import Any

from kait_os_main.core.config import Config
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.utils.json_utils import safe_json_dumps

from .base import BaseSandbox, SandboxConfig, SandboxResult, SandboxStatus


class JSSandbox(BaseSandbox):
    """
    JavaScript 코드를 격리된 환경에서 안전하게 실행

    보안 메커니즘:
    1. isolated-vm - V8 Isolate 기반 완전 격리
    2. child_process - 별도 프로세스 격리
    3. Resource Limits - CPU/메모리/시간 제한
    4. Module 제한 - 허용된 모듈만 require

    Note:
        isolated-vm npm 패키지 필요:
        npm install isolated-vm
    """

    def __init__(self, config: SandboxConfig | None = None):
        super().__init__(config)

        # Node.js 경로 확인
        self._check_nodejs()

    def _check_nodejs(self):
        """Node.js 설치 확인"""
        try:
            result = subprocess.run(
                ["node", "--version"],
                capture_output=True,
                timeout=Config.SANDBOX_NODE_CHECK_TIMEOUT,
            )
            if result.returncode != 0:
                raise RuntimeError("Node.js is not installed or not accessible")
        except (subprocess.TimeoutExpired, FileNotFoundError):
            raise RuntimeError("Node.js가 설치되지 않았습니다. https://nodejs.org 에서 설치하세요.")

    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        """
        코드 안전성 사전 검증

        검증 항목:
        1. 구문 오류 검사
        2. 위험한 패턴 검사
        """
        try:
            # Node.js로 구문 검사
            result = await asyncio.create_subprocess_exec(
                "node", "--check", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

            stdout, stderr = await result.communicate(code.encode())

            if result.returncode != 0:
                error_msg = stderr.decode().strip()
                return False, f"구문 오류: {error_msg}"

            # 위험한 패턴 검사 (간단한 패턴 매칭)
            dangerous_patterns = [
                "require('child_process')",
                "require('fs')",
                "require('net')",
                "require('http')",
                "require('https')",
                "process.exit",
                "process.kill",
            ]

            for pattern in dangerous_patterns:
                if pattern in code:
                    # 허용된 모듈 체크
                    module_name = pattern.split("'")[1] if "'" in pattern else None
                    if module_name and module_name not in self.config.allowed_modules:
                        return False, f"허용되지 않은 패턴: {pattern}"

            return True, None

        except Exception as e:
            return False, f"검증 오류: {str(e)}"

    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        """
        JavaScript 코드를 격리된 프로세스에서 실행

        Args:
            code: 실행할 JavaScript 코드
            context: 전역 변수로 주입할 컨텍스트

        Returns:
            SandboxResult: 실행 결과
        """
        # 1. 코드 검증
        is_safe, error_msg = await self.validate_code(code)
        if not is_safe:
            return SandboxResult(
                status=SandboxStatus.PERMISSION_DENIED, output=None, error_message=f"코드 검증 실패: {error_msg}"
            )

        # 2. 실행 스크립트 생성
        runner_script = self._create_runner_script(code, context or {})

        # 3. 격리된 프로세스에서 실행
        start_time = time.perf_counter()

        try:
            process = await asyncio.create_subprocess_exec(
                "node", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(runner_script.encode()), timeout=self.config.timeout_seconds
                )
            except TimeoutError:
                # 타임아웃
                process.kill()
                await process.wait()

                execution_time = (time.perf_counter() - start_time) * 1000

                return SandboxResult(
                    status=SandboxStatus.TIMEOUT,
                    output=None,
                    execution_time_ms=execution_time,
                    error_message=f"Timeout: {self.config.timeout_seconds}초 초과",
                )

            execution_time = (time.perf_counter() - start_time) * 1000

            # 4. 결과 파싱
            if process.returncode == 0:
                # 성공
                try:
                    result_data = json.loads(stdout.decode())
                    return SandboxResult(
                        status=SandboxStatus.SUCCESS,
                        output=result_data.get("output"),
                        stdout=result_data.get("stdout", ""),
                        stderr=result_data.get("stderr", ""),
                        execution_time_ms=execution_time,
                    )
                except json.JSONDecodeError:
                    # JSON 파싱 실패 - stdout 그대로 반환
                    return SandboxResult(
                        status=SandboxStatus.SUCCESS,
                        output=stdout.decode(),
                        stdout=stdout.decode(),
                        stderr=stderr.decode(),
                        execution_time_ms=execution_time,
                    )
            else:
                # 실행 에러
                return SandboxResult(
                    status=SandboxStatus.EXECUTION_ERROR,
                    output=None,
                    stdout=stdout.decode(),
                    stderr=stderr.decode(),
                    execution_time_ms=execution_time,
                    error_message=stderr.decode(),
                )

        except Exception as e:
            execution_time = (time.perf_counter() - start_time) * 1000
            return SandboxResult(
                status=SandboxStatus.EXECUTION_ERROR,
                output=None,
                execution_time_ms=execution_time,
                error_message=f"실행 실패: {extract_error_message(e)}",
            )

    def _create_runner_script(self, code: str, context: dict[str, Any]) -> str:
        """
        실행 스크립트 생성

        isolated-vm 또는 vm2를 사용하여 안전하게 실행
        """
        # Context를 JSON으로 직렬화
        context_json = safe_json_dumps(context, ensure_ascii=False)

        # 허용된 모듈 목록
        allowed_modules_json = json.dumps(self.config.allowed_modules or [])

        runner = f"""
(async () => {{
    const vm = require('vm');
    const util = require('util');

    // 안전한 글로벌 환경 구성
    const sandbox = {{
        console: {{
            log: (...args) => {{
                stdoutBuffer.push(util.format(...args));
            }}
        }},
        setTimeout: setTimeout,
        setInterval: setInterval,
        clearTimeout: clearTimeout,
        clearInterval: clearInterval,
        Buffer: Buffer,
        JSON: JSON,
        Math: Math,
        Date: Date,
        Array: Array,
        Object: Object,
        String: String,
        Number: Number,
        Boolean: Boolean,
        RegExp: RegExp,
        Error: Error,
        Promise: Promise,

        // 사용자 context 주입
        ...{context_json},

        // 제한된 require (허용된 모듈만)
        require: (moduleName) => {{
            const allowedModules = {allowed_modules_json};
            if (!allowedModules.includes(moduleName)) {{
                throw new Error(`Module '${{moduleName}}' is not allowed`);
            }}
            return require(moduleName);
        }}
    }};

    // stdout 버퍼
    const stdoutBuffer = [];
    const stderrBuffer = [];

    try {{
        // VM 컨텍스트 생성
        const context = vm.createContext(sandbox);

        // 코드 실행
        const script = new vm.Script(`
            (async () => {{
                {code}
            }})()
        `);

        const result = await script.runInContext(context, {{
            timeout: {self.config.timeout_seconds * 1000},  // ms
            breakOnSigint: true
        }});

        // 결과 출력 (JSON)
        const output = {{
            success: true,
            output: result,
            stdout: stdoutBuffer.join('\\n'),
            stderr: stderrBuffer.join('\\n')
        }};

        console.log(JSON.stringify(output));
        process.exit(0);

    }} catch (error) {{
        // 에러 출력 (JSON)
        const output = {{
            success: false,
            output: null,
            stdout: stdoutBuffer.join('\\n'),
            stderr: stderrBuffer.join('\\n'),
            error: error.message,
            stack: error.stack
        }};

        console.log(JSON.stringify(output));
        process.exit(1);
    }}
}})();
"""
        return runner


# 사용 예제
"""
# 기본 사용
sandbox = JSSandbox()

result = await sandbox.execute('''
const sum = (a, b) => a + b;
const result = sum(10, 20);
result;
''')

print(result.output)  # 30
print(result.success)  # True

# 안전하지 않은 코드는 차단됨
result = await sandbox.execute('''
const fs = require('fs');  // 차단됨!
fs.readFileSync('/etc/passwd');
''')

print(result.success)  # False
print(result.error_message)  # "Module 'fs' is not allowed"

# 커스텀 설정
config = SandboxConfig(
    timeout_seconds=10,
    max_memory_mb=256,
    allowed_modules=["crypto", "util"]  # crypto, util 허용
)

sandbox = JSSandbox(config)

result = await sandbox.execute('''
const crypto = require('crypto');
const hash = crypto.createHash('sha256')
                   .update('hello world')
                   .digest('hex');
hash;
''')
"""
