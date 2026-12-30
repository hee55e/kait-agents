from __future__ import annotations

import subprocess
from pathlib import Path

from .contracts import VideoEditingError


def run_command(cmd: list[str], *, timeout: int = 1800, cwd: str | Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=timeout, cwd=cwd)
    except FileNotFoundError as exc:
        raise VideoEditingError("Required executable not found", error_code="missing_executable", detail={"executable": cmd[0]}) from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoEditingError("Command timed out", error_code="command_timeout", detail={"executable": cmd[0], "timeout_seconds": timeout}) from exc


def require_success(result: subprocess.CompletedProcess[str], *, name: str) -> None:
    if result.returncode != 0:
        raise VideoEditingError(
            f"{name} failed",
            error_code="command_failed",
            detail={
                "command": result.args,
                "returncode": result.returncode,
                "stdout_tail": (result.stdout or "")[-2000:],
                "stderr_tail": (result.stderr or "")[-4000:],
            },
        )
