"""Contract: a fresh checkout must reach local mode even when a database variable is set.

2027-01-02 cold start on a clean clone: an inherited DB_HOST/DB_NAME (process scope,
no server listening on 5432) made Start-KAIT.ps1 skip local mode and then throw
"Database port 5432 is free. Refusing to create a Docker PostgreSQL fallback." after
the full dependency install. The README promises that running with no arguments picks
local mode on a fresh checkout.

The decision block between KAIT_LOCAL_MODE_DECISION_BEGIN/END is executed here with
stubbed host/port/listener lookups so the branch logic is verified without a real
PostgreSQL, Redis or Docker.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


SOURCE = (Path(__file__).resolve().parents[3] / "Start-KAIT.ps1").read_text(encoding="utf-8")


def _decision_block() -> str:
    match = re.search(
        r"# KAIT_LOCAL_MODE_DECISION_BEGIN\n(.*?)\n# KAIT_LOCAL_MODE_DECISION_END",
        SOURCE,
        re.S,
    )
    assert match is not None, "local mode decision markers are missing from Start-KAIT.ps1"
    return match.group(1)


def _run(tmp_path: Path, *, env: dict[str, str], db_host: str, db_port: str, listeners: int, lock: bool) -> str:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("Windows PowerShell is required for the Start-KAIT contract")

    script = tmp_path / "local_mode_contract.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$localModeEnabled = $false\n"
        "$managedRestartEnabled = $false\n"
        "$productionProfileEnabled = $false\n"
        "$LocalOnly = $false\n"
        f"$recoveryPostgresLockFile = Join-Path $env:KAIT_TEST_TMP '{'lock.json' if lock else 'absent.json'}'\n"
        f"$stubDbHost = '{db_host}'\n"
        f"$stubDbPort = '{db_port}'\n"
        f"$stubListenerCount = {listeners}\n"
        "function Get-KaitRuntimeDbHost { return $stubDbHost }\n"
        "function Get-KaitRuntimeDbPort { return $stubDbPort }\n"
        "function Get-ListeningPids { param([int]$Port) if ($stubListenerCount -le 0) { return @() } return @(1..$stubListenerCount) }\n"
        "function Read-KaitEnvValue { param([string]$Key) return $null }\n"
        + _decision_block()
        + "\nWrite-Output ('localModeEnabled=' + $localModeEnabled)\n",
        encoding="utf-8-sig",
    )
    if lock:
        (tmp_path / "lock.json").write_text("{}", encoding="utf-8")

    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        env={**os.environ, "KAIT_TEST_TMP": str(tmp_path), **env},
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {key: "" for key in ("DATABASE_URL", "DB_HOST", "DB_NAME")}
    env.update(overrides)
    return env


@pytest.mark.parametrize(
    ("env", "db_host", "listeners", "lock", "expected"),
    [
        # No database configuration at all: local mode (existing behaviour).
        (_clean_env(), "127.0.0.1", 0, False, "localModeEnabled=True"),
        # Inherited loopback DB variables with nothing listening: local mode, not a refusal.
        (_clean_env(DB_HOST="127.0.0.1", DB_NAME="kait_os_db"), "127.0.0.1", 0, False, "localModeEnabled=True"),
        (_clean_env(DATABASE_URL="postgresql://127.0.0.1:5432/kait"), "localhost", 0, False, "localModeEnabled=True"),
        # A real local PostgreSQL listener is honoured: server mode stays.
        (_clean_env(DB_HOST="127.0.0.1", DB_NAME="kait_os_db"), "127.0.0.1", 1, False, "localModeEnabled=False"),
        # A recovery lock keeps the refusal path.
        (_clean_env(DB_HOST="127.0.0.1"), "127.0.0.1", 0, True, "localModeEnabled=False"),
        # A remote database host is never replaced by SQLite.
        (_clean_env(DB_HOST="db.internal.example"), "db.internal.example", 0, False, "localModeEnabled=False"),
    ],
)
def test_local_mode_decision(tmp_path, env, db_host, listeners, lock, expected):
    output = _run(tmp_path, env=env, db_host=db_host, db_port="5432", listeners=listeners, lock=lock)
    assert expected in output, output
