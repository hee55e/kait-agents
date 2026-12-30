"""
Code Execution Tools Handler

⚠️  WARNING: Code execution requires sandboxing for security!
This implementation uses subprocess isolation with timeout protection.
Suitable for internal automation pipelines. For untrusted code, use proper sandboxing (Docker/VM).
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from typing import Any

from kait_os_main.core.system import path_provider as app_paths

import logging
logger = logging.getLogger(__name__)


async def code_python(params: dict[str, Any]) -> dict[str, Any]:
    """
    Execute Python code in isolated subprocess

    ⚠️  SECURITY: Uses subprocess isolation with timeout.
    For internal automation pipelines only. Not for untrusted user code.

    Args:
        code: Python code to execute
        timeout: Execution timeout in seconds (default: 30)

    Returns:
        Dict with stdout, stderr, return_code, and parsed output if available
    """
    code = params.get("code", "")
    timeout = params.get("timeout", 30)

    if not code or not code.strip():
        return {"error": "No code provided", "stdout": "", "stderr": "", "return_code": 1}

    # Create temporary file for code execution
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
        temp_file = f.name
        f.write(code)

    try:
        # ✅ FIX: Use asyncio.create_subprocess_exec for non-blocking parallel execution
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            temp_file,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=app_paths.get_temp_root(),
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=timeout)
            stdout = stdout_bytes.decode("utf-8")
            stderr = stderr_bytes.decode("utf-8")
            return_code = process.returncode
        except TimeoutError:
            process.kill()
            await process.wait()
            raise subprocess.TimeoutExpired(temp_file, timeout)

        # Try to parse output as JSON if possible
        output_data = None
        if stdout.strip():
            try:
                output_data = json.loads(stdout.strip())
            except json.JSONDecodeError:
                # Not JSON, keep as string
                output_data = stdout.strip()

        response = {"stdout": stdout, "stderr": stderr, "return_code": return_code, "success": return_code == 0}

        # If output was parsed as JSON, merge it into response
        if output_data is not None:
            if isinstance(output_data, dict):
                response["output"] = output_data
            else:
                response["output"] = output_data

        return response

    except subprocess.TimeoutExpired:
        return {
            "error": f"Code execution timeout ({timeout}s)",
            "stdout": "",
            "stderr": f"Execution exceeded {timeout} second timeout",
            "return_code": -1,
            "success": False,
        }
    except Exception as e:
        return {
            "error": str(e),
            "stdout": "",
            "stderr": f"Execution error: {str(e)}",
            "return_code": -1,
            "success": False,
        }
    finally:
        # Clean up temp file
        try:
            if os.path.exists(temp_file):
                os.unlink(temp_file)
        except (OSError, PermissionError) as e:
            logger.debug(f"Failed to clean up temp file {temp_file}: {e}")


async def code_javascript(params: dict[str, Any]) -> dict[str, Any]:
    """
    Execute JavaScript code

    ⚠️  SECURITY: This should be sandboxed!

    Args:
        code: JavaScript code to execute
        timeout: Execution timeout in seconds
    """
    # PLACEHOLDER - DO NOT EXECUTE ARBITRARY CODE WITHOUT SANDBOX
    return {
        "error": "Code execution not implemented for security reasons",
        "note": "Requires secure sandbox environment (Node.js/Deno)",
    }
