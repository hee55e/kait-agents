"""Fixed managed-restart supervisor launch, never a generic command broker.

Explorer may add a BREAKAWAY_OK Job to its child. That child creates the exact
supervisor with permitted breakaway. Existing Jobs/tokens are never modified.
The existing PS request/claim and child-authored acceptance remain authoritative;
this bridge's spawn receipt is only PID/creation-time transport, never acceptance.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
BREAKAWAY_NO_WINDOW = 0x09000000


class BridgeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Context:
    operation_id: str
    claim_id: str
    requester_pid: int
    lock_path: str
    lock_digest: str


def request_path(c: Context) -> Path:
    return ROOT / '.kait-runtime/admin-restart/requests' / f'{c.operation_id}.json'


def bridge_path(c: Context, suffix: str) -> Path:
    return request_path(c).with_name(f'{c.operation_id}.{c.claim_id}.bridge.{suffix}')


def _read(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise BridgeError('object_required')
    return value


def validate_context(c: Context) -> str:
    for value in (c.operation_id, c.claim_id):
        if str(UUID(value)) != value or UUID(value).int == 0:
            raise BridgeError('noncanonical_identity')
    if type(c.requester_pid) is not int or not 0 < c.requester_pid < 2**31:
        raise BridgeError('invalid_requester')
    if not re.fullmatch('[0-9a-f]{64}', c.lock_digest) or not Path(c.lock_path).is_absolute():
        raise BridgeError('invalid_lock_binding')
    request = _read(request_path(c))
    claim = _read(request_path(c).with_suffix('.dispatch.claim'))
    lock = _read(Path(c.lock_path))
    if (request.get('schema_version') != 'kait.managed_restart.supervisor_request.v2'
            or request.get('status') != 'dispatching'
            or request.get('identity', {}).get('operation_id') != c.operation_id
            or request.get('supervisor_claim_id') != c.claim_id
            or claim.get('operation_id') != c.operation_id
            or claim.get('supervisor_claim_id') != c.claim_id
            or lock.get('operation_id') != c.operation_id):
        raise BridgeError('request_claim_lock_mismatch')
    token = lock.get('token')
    if (not isinstance(token, str) or not token
            or hashlib.sha256(token.encode()).hexdigest() != c.lock_digest):
        raise BridgeError('lock_token_mismatch')
    if not (ROOT / 'scripts/Request-KAIT-Restart.ps1').is_file():
        raise BridgeError('fixed_supervisor_missing')
    return token


def claim_broker(c: Context) -> None:
    # Persist the once-only boundary even if later ACK is lost. No automatic retry.
    with bridge_path(c, 'claim').open('x', encoding='utf-8') as stream:
        json.dump({'operation_id': c.operation_id, 'supervisor_claim_id': c.claim_id,
                   'broker_pid': os.getpid()}, stream)


def require_equal_identity(*identities: dict) -> None:
    keys = ('sid', 'integrity', 'session')
    if any(any(v[k] != identities[0][k] for k in keys) for v in identities[1:]):
        raise BridgeError('user_integrity_session_mismatch')


def process_identity(pid: int) -> dict:
    import win32api
    import win32job
    import win32process
    import win32security
    process = win32api.OpenProcess(0x1000, False, pid)
    try:
        token = win32security.OpenProcessToken(process, win32security.TOKEN_QUERY)
        try:
            sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
            integrity = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenIntegrityLevel)[0])
        finally:
            token.Close()
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        kernel.ProcessIdToSessionId.restype = wintypes.BOOL
        session = wintypes.DWORD()
        if not kernel.ProcessIdToSessionId(pid, ctypes.byref(session)):
            raise BridgeError('process_session_query_failed')
        kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(int(process), 0, image, ctypes.byref(size)):
            raise BridgeError('process_image_query_failed')
        return {'sid': sid, 'integrity': integrity,
                'session': session.value,
                'created': win32process.GetProcessTimes(process)['CreationTime'].isoformat(),
                'image': image.value,
                'in_job': bool(win32job.IsProcessInJob(process, None))}
    finally:
        process.Close()


def powershell() -> str:
    import win32api
    path = Path(win32api.GetSystemDirectory()) / 'WindowsPowerShell/v1.0/powershell.exe'
    if not path.is_file():
        raise BridgeError('system_powershell_missing')
    return str(path)


def supervisor_command(c: Context) -> list[str]:
    return [powershell(), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', str(ROOT / 'scripts/Request-KAIT-Restart.ps1'),
            '-Execute', '-AdminRestartSupervisor', '-Root', str(ROOT),
            '-OperationId', c.operation_id, '-SupervisorClaimId', c.claim_id]


def supervisor_environment(c: Context, token: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('KAIT_')}
    env.update(KAIT_ADMIN_RESTART_REQUESTER_PID=str(c.requester_pid),
               KAIT_ADMIN_RESTART_DISPATCH_LOCK_PATH=c.lock_path,
               KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN=token,
               KAIT_ADMIN_RESTART_REQUIRE_JOB_ISOLATION='1')
    return env


def broker_arguments(c: Context, requester_created: str) -> list[str]:
    return ['-I', str(Path(__file__).resolve()), 'broker',
            '--operation', c.operation_id, '--claim', c.claim_id,
            '--requester', str(c.requester_pid), '--requester-created', requester_created,
            '--lock-path', c.lock_path, '--lock-digest', c.lock_digest]


def validate_spawn_receipt(c: Context, value: dict) -> tuple[int, str]:
    pid, created = value.get('supervisor_pid'), value.get('supervisor_created')
    if (value.get('operation_id') != c.operation_id or value.get('supervisor_claim_id') != c.claim_id
            or value.get('stage') != 'spawned' or type(pid) is not int or not 0 < pid < 2**31
            or not isinstance(created, str) or not created):
        raise BridgeError('spawn_receipt_unproven')
    return pid, created


def _write_receipt(c: Context, value: dict) -> None:
    path = bridge_path(c, 'json')
    temp = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(value), encoding='utf-8')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def run_broker(c: Context, requester_created: str) -> None:
    token = validate_context(c)
    mine, requester = process_identity(os.getpid()), process_identity(c.requester_pid)
    require_equal_identity(mine, requester)
    if requester['created'] != requester_created:
        raise BridgeError('requester_generation_changed')
    claim_broker(c)
    # No shell text, alternate script, elevation or new executable is admitted.
    child = subprocess.Popen(supervisor_command(c), cwd=ROOT,
        env=supervisor_environment(c, token), creationflags=BREAKAWAY_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True)
    identity = process_identity(child.pid)
    require_equal_identity(mine, identity)
    if identity['in_job'] or Path(identity['image']).resolve() != Path(powershell()).resolve():
        raise BridgeError('supervisor_isolation_or_image_unproven')
    _write_receipt(c, {'operation_id': c.operation_id, 'supervisor_claim_id': c.claim_id,
        'stage': 'spawned', 'supervisor_pid': child.pid, 'supervisor_created': identity['created']})
    # Supervisor lifetime is independent; it owns exact acceptance and DB settlement.


def dispatch(c: Context) -> int:
    validate_context(c)
    if bridge_path(c, 'claim').exists() or bridge_path(c, 'json').exists():
        raise BridgeError('bridge_already_attempted_no_replay')
    mine, requester = process_identity(os.getpid()), process_identity(c.requester_pid)
    require_equal_identity(mine, requester)
    import pythoncom
    import win32com.client
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetShellWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user.GetShellWindow()
    pid = wintypes.DWORD()
    if not hwnd or not user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        raise BridgeError('desktop_shell_unavailable')
    shell_identity = process_identity(pid.value)
    require_equal_identity(mine, requester, shell_identity)
    if Path(shell_identity['image']).name.lower() != 'explorer.exe' or shell_identity['in_job']:
        raise BridgeError('desktop_shell_identity_unproven')
    base = Path(sys._base_executable).resolve()
    if not base.is_file() or base.name.lower() != 'python.exe':
        raise BridgeError('base_python_unavailable')
    pythoncom.CoInitialize()
    try:
        desktop = win32com.client.Dispatch('Shell.Application').Windows().FindWindowSW(0, 0, 8, 0, 1)
        if int(desktop.HWND) != int(hwnd) or Path(desktop.FullName).resolve() != Path(shell_identity['image']).resolve():
            raise BridgeError('desktop_com_identity_mismatch')
        # Once submitted, any exception or missing receipt is UNKNOWN, never replay.
        desktop.Document.Application.ShellExecute(str(base),
            subprocess.list2cmdline(broker_arguments(c, requester['created'])), str(ROOT), 'open', 0)
    finally:
        pythoncom.CoUninitialize()
    deadline = time.monotonic() + 10
    path = bridge_path(c, 'json')
    while time.monotonic() < deadline:
        if path.exists():
            pid, created = validate_spawn_receipt(c, _read(path))
            child = process_identity(pid)
            require_equal_identity(mine, child)
            if child['created'] != created or child['in_job'] or Path(child['image']).resolve() != Path(powershell()).resolve():
                raise BridgeError('final_supervisor_identity_unproven')
            return pid
        time.sleep(0.05)
    raise BridgeError('broker_dispatch_unknown_no_replay')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('dispatch', 'broker'))
    parser.add_argument('--operation', required=True)
    parser.add_argument('--claim', required=True)
    parser.add_argument('--lock-path', required=True)
    parser.add_argument('--requester', type=int)
    parser.add_argument('--requester-created')
    parser.add_argument('--lock-digest')
    args = parser.parse_args()
    c = None
    try:
        if os.name != 'nt':
            raise BridgeError('windows_required')
        if args.mode == 'dispatch':
            if any(v is not None for v in (args.requester, args.requester_created, args.lock_digest)):
                raise BridgeError('dispatch_context_must_come_from_requester')
            token = os.environ['KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN']
            c = Context(args.operation, args.claim, int(os.environ['KAIT_ADMIN_RESTART_REQUESTER_PID']),
                        str(Path(args.lock_path).resolve()), hashlib.sha256(token.encode()).hexdigest())
            print(json.dumps({'supervisor_pid': dispatch(c)}))
        else:
            c = Context(args.operation, args.claim, args.requester, args.lock_path, args.lock_digest)
            if not args.requester_created:
                raise BridgeError('requester_generation_required')
            run_broker(c, args.requester_created)
        return 0
    except Exception as error:
        # Never print token, environment, request content or arbitrary exception text.
        print(json.dumps({'error': 'managed_restart_launch_unproven', 'error_type': type(error).__name__}), file=sys.stderr)
        return 23


if __name__ == '__main__':
    raise SystemExit(main())
