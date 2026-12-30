from __future__ import annotations
# Contract proof: kait_os_main/tests/test_client_control_fast_path_contract.py guards shared client status/stop fast-path semantics.

import argparse
from contextlib import contextmanager
import json
import secrets
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

from kait_os_main.contracts.api_routes import HEALTH_PATH
from kait_os_main.startup.boot_profile import mark_boot_checkpoint
from kait_os_main.utils.subprocess_text import check_output_text, run_subprocess_text


def _engine_state_path() -> Path:
    # Native server/worker controls are separate from application data/key roots.
    # Opt-in only: ordinary client state location remains unchanged.
    native = os.getenv("KAIT_NATIVE_CONTROL_DIR")
    if os.getenv("KAIT_NATIVE_LAUNCH_CONTROL") == "file-v1" and native:
        directory = Path(native)
        if not directory.is_absolute():
            raise RuntimeError("Native control directory must be absolute")
        return directory / "engine_state.json"
    try:
        from kait_os_main.services.system.app_paths import get_app_data_root

        return get_app_data_root() / "engine_state.json"
    except Exception:
        return Path(os.getcwd()).resolve() / "engine_state.json"


def _read_engine_state() -> dict:
    state_path = _engine_state_path()
    if not state_path.exists():
        return {}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def _write_engine_state(host: str, port: int) -> None:
    state_path = _engine_state_path()
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "started_at": time.time(),
    }
    try:
        import psutil

        payload["process_create_time"] = psutil.Process(os.getpid()).create_time()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _clear_engine_state(expected_pid: int | None = None, expected_create_time: float | None = None) -> None:
    state_path = _engine_state_path()
    if not state_path.exists():
        return
    if expected_pid is not None:
        current = _read_engine_state()
        if current.get("pid") not in (None, expected_pid):
            return
        if expected_create_time is not None and current.get("process_create_time") != expected_create_time:
            return
    try:
        state_path.unlink()
    except Exception:
        pass


def _same_engine_process(state: dict) -> bool:
    """A persisted PID alone cannot authorize signaling a later process."""
    import math

    pid = state.get("pid")
    created = state.get("process_create_time")
    if (type(pid) is not int or pid <= 0 or pid == os.getpid()
            or type(created) not in (int, float) or not math.isfinite(created) or created <= 0):
        return False
    try:
        import psutil
    except ImportError:
        return False
    try:
        return psutil.Process(pid).create_time() == created
    except (OSError, psutil.Error):
        return False


def _is_engine_healthy(host: str, port: int, timeout: float = 0.6) -> bool:
    url = f"http://{host}:{port}{HEALTH_PATH}"
    try:
        with urlopen(url, timeout=timeout) as resp:
            if resp.status < 200 or resp.status >= 400:
                return False
            data = resp.read(1024 * 32).decode("utf-8", errors="ignore")
            return "\"status\"" in data or "healthy" in data
    except Exception:
        return False


def _terminate_process(pid: int, force: bool = False) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        if sys.platform == "win32":
            args = ["taskkill", "/PID", str(pid), "/T", "/F" if force else ""]
            args = [a for a in args if a]
            return subprocess.run(args, capture_output=True).returncode == 0
        else:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        return True
    except Exception:
        return False


def _is_process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    try:
        result = run_subprocess_text(
            ["tasklist", "/FI", f"PID eq {pid}"],
            capture_output=True,
        )
        return str(pid) in (result.stdout or "")
    except Exception:
        return False


def _listening_pids(port: int) -> list[int]:
    pids: set[int] = set()
    try:
        import psutil  # type: ignore

        for conn in psutil.net_connections(kind="tcp"):
            if not conn.laddr or conn.laddr.port != port:
                continue
            if conn.status and conn.status.lower() != "listen":
                continue
            if conn.pid:
                pids.add(int(conn.pid))
        if pids:
            return sorted(pids)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            output = check_output_text(
                ["netstat", "-ano", "-p", "tcp"],
                errors="ignore",
            )
            for line in output.splitlines():
                if "LISTEN" not in line.upper():
                    continue
                parts = line.split()
                if len(parts) < 5:
                    continue
                local_addr = parts[1]
                pid = parts[-1]
                if local_addr.endswith(f":{port}") and pid.isdigit():
                    pids.add(int(pid))
            return sorted(pids)
        except Exception:
            return []

    try:
        output = check_output_text(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            errors="ignore",
        )
        for line in output.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.add(int(line))
        if pids:
            return sorted(pids)
    except Exception:
        pass

    try:
        output = check_output_text(
            ["ss", "-lptn"],
            errors="ignore",
        )
        needle = f":{port} "
        for line in output.splitlines():
            if needle not in line:
                continue
            if "pid=" in line:
                fragment = line.split("pid=")[-1]
                pid_str = "".join(ch for ch in fragment if ch.isdigit())
                if pid_str:
                    pids.add(int(pid_str))
        return sorted(pids)
    except Exception:
        return []


def _shutdown_request_path(state: dict) -> Path | None:
    token = state.get("shutdown_token")
    if (state.get("shutdown_protocol") != "file-v1" or not isinstance(token, str)
            or len(token) != 64 or any(c not in "0123456789abcdef" for c in token)):
        return None
    return _engine_state_path().parent / f"engine-stop-{token}.json"


def _request_cooperative_stop(state: dict) -> bool:
    request = _shutdown_request_path(state)
    if request is None or _read_engine_state() != state:
        return False
    try:
        # Exclusive create does not follow an existing symlink. The data directory
        # has the same local-account trust boundary as engine_state and DB keys.
        with request.open("x", encoding="utf-8") as stream:
            json.dump(state, stream)
        return True
    except FileExistsError:
        try:
            return (not request.is_symlink() and request.stat().st_size <= 4096
                    and json.loads(request.read_text("utf-8")) == state)
        except (OSError, ValueError):
            return False
    except OSError:
        return False


@contextmanager
def client_shutdown_control(server):
    """Own one local server's cooperative shutdown; no network control surface.

    The request is consumed on Uvicorn's loop, not by a signal/daemon thread.
    A random per-generation filename plus exact state comparison rejects stale
    requests; it is not protection against the same OS account owning this DB.
    """
    import psutil

    state = _read_engine_state()
    if (state.get("pid") != os.getpid()
            or state.get("process_create_time") != psutil.Process(os.getpid()).create_time()):
        raise RuntimeError("Cannot bind client shutdown to an unowned engine state")
    state.update(shutdown_protocol="file-v1", shutdown_token=secrets.token_hex(32))
    request = _shutdown_request_path(state)
    temporary = _engine_state_path().with_suffix("." + state["shutdown_token"] + ".tmp")
    original_tick = server.on_tick

    async def controlled_tick(counter):
        try:
            if (request is not None and not request.is_symlink() and request.is_file()
                    and request.stat().st_size <= 4096
                    and json.loads(request.read_text("utf-8")) == state
                    and _read_engine_state() == state):
                server.should_exit = True
        except (OSError, ValueError):
            pass
        return await original_tick(counter)

    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(state, stream)
        os.replace(temporary, _engine_state_path())
        server.on_tick = controlled_tick
        yield
    finally:
        server.on_tick = original_tick
        for path in (request, temporary):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        _clear_engine_state(expected_pid=state["pid"], expected_create_time=state["process_create_time"])


def _stop_running_engine(host: str, port: int, timeout: float = 60.0) -> bool:
    state = _read_engine_state()
    pid = state.get("pid")
    if (state.get("host") != host or state.get("port") != port
            or not _same_engine_process(state) or pid not in _listening_pids(port)):
        print("Refusing stop: engine state does not match the endpoint and process generation.", flush=True)
        return False

    if not _same_engine_process(state):
        return False
    cooperative = _request_cooperative_stop(state)
    if not cooperative:
        _terminate_process(pid, force=False)
    deadline = time.monotonic() + (timeout if cooperative else min(timeout, 8.0))
    while time.monotonic() < deadline:
        listening = _listening_pids(port)
        if not listening and not _is_process_alive(pid) and not _is_engine_healthy(host, port, timeout=0.4):
            _clear_engine_state(expected_pid=pid, expected_create_time=state["process_create_time"])
            return True
        if pid and not _is_process_alive(pid) and listening and pid not in listening:
            break
        time.sleep(0.3)
    if _is_process_alive(pid):
        if not _same_engine_process(state):
            return False
        if cooperative:
            print("Cooperative shutdown timed out; forcing the bound engine process.", flush=True)
        _terminate_process(pid, force=True)
        time.sleep(0.3)
    if _is_process_alive(pid):
        return False
    _clear_engine_state(expected_pid=pid, expected_create_time=state["process_create_time"])
    still_listening = _listening_pids(port)
    if still_listening:
        print(f"Port {port} is still in use by PID(s): {', '.join(str(p) for p in still_listening)}", flush=True)
        return False
    return not _is_engine_healthy(host, port, timeout=0.4)


def handle_client_status_stop_fast_path(argv: list[str] | tuple[str, ...]) -> bool:
    """Handle client-local status/stop before importing the full client platform.

    This is the single control-path owner used by both `run.py` and
    `platforms/client/main.py`; keep engine-state probing here to avoid split
    status/stop semantics.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "17801")))
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--stop", action="store_true")
    args, _ = parser.parse_known_args(list(argv))

    if not args.status and not args.stop:
        return False

    if args.port == 8000 and os.getenv("KAIT_ALLOW_PORT_8000", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        args.port = 17801

    already_running = _is_engine_healthy(args.host, args.port)
    if args.status:
        mark_boot_checkpoint("client_control.fast_path.status", once=True)
        status = "running" if already_running else "stopped"
        print(f"KAIT Engine status: {status} (host={args.host}, port={args.port})", flush=True)
        return True

    mark_boot_checkpoint("client_control.fast_path.stop", once=True)
    if not already_running:
        state = _read_engine_state()
        if state.get("host") == args.host and state.get("port") == args.port:
            pid = state.get("pid")
            if type(pid) is not int or pid <= 0 or _is_process_alive(pid):
                print("Engine process exists but is not healthy; refusing an unverified stop.", flush=True)
                raise SystemExit(1)
            _clear_engine_state(expected_pid=state.get("pid"), expected_create_time=state.get("process_create_time"))
        elif not state:
            _clear_engine_state()
        print("KAIT Engine is not running.", flush=True)
        return True
    ok = _stop_running_engine(args.host, args.port)
    print("KAIT Engine stopped." if ok else "Failed to stop KAIT Engine.", flush=True)
    if not ok:
        raise SystemExit(1)
    return True
