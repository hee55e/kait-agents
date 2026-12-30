"""Narrow local lifecycle adapter; official MCP remains the sole tool executor.

Installation opt-in: ~/.kait/runtime/mcp/blender-lifecycle.json (v1) or
KAIT_BLENDER_AUTOSTART=1 plus KAIT_BLENDER_EXECUTABLE. No model launch args.
The local OS-account installation file is read per call, never written by tools.
Never terminates Blender, opens a blend file, saves preferences, or retries tools.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import time

import psutil

OFFICIAL_ARGS = [
    '--from',
    'git+https://projects.blender.org/lab/blender_mcp.git@2cea8d566dde07fbac28a61d698909d69724e853#subdirectory=mcp',
    'blender-mcp', '--transport', 'stdio',
]
# Read-only extension handshake, not LLM-provided code or a second tool engine.
_HEALTH = json.dumps({'type': 'execute', 'strict_json': True,
                      'code': 'import bpy\nresult = {"version": list(bpy.app.version)}\n'}).encode() + b'\0'


class BlenderLifecycleError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code

    def result(self):
        return {'success': False, 'ok': False, 'status': 'error',
                'error': str(self), 'error_message': str(self), 'error_code': self.code,
                'isError': True, 'content': [{'type': 'text', 'text': str(self)}],
                'structuredContent': {'error_code': self.code, 'phase': 'preflight',
                                      'tool_dispatched': False, 'retry_safe': True,
                                      'message': str(self)}}


def is_official_blender(server_name, config):
    if server_name != 'blender':
        return False
    if (config.get('transport') != 'stdio'
            or Path(config.get('command', '')).name.lower() not in {'uvx', 'uvx.exe'}
            or config.get('args') != OFFICIAL_ARGS):
        raise BlenderLifecycleError('blender_config_rejected', 'Restore the pinned official Blender stdio connector; arbitrary launch configurations are not lifecycle-enabled.')
    env = config.get('env', {})
    if env.get('BLENDER_MCP_HOST') != '127.0.0.1' or str(env.get('BLENDER_MCP_PORT')) != '9876':
        raise BlenderLifecycleError('blender_endpoint_rejected', 'Blender lifecycle requires explicit loopback 127.0.0.1:9876; remote hosts and substituted endpoints are not allowed.')
    return True


def _version(path):
    # Read PE resources, never execute an unvalidated executable to ask its version.
    import win32api
    info = win32api.GetFileVersionInfo(str(path), '\\')
    value = info['FileVersionMS']
    return (value >> 16, value & 65535)


def _installation_settings():
    # Local OS-account authority, intentionally not UserEnv, tool args, or DB.
    path = Path.home() / '.kait/runtime/mcp/blender-lifecycle.json'
    if not path.exists():
        return {'enabled': os.environ.get('KAIT_BLENDER_AUTOSTART') == '1',
                'executable': os.environ.get('KAIT_BLENDER_EXECUTABLE', '')}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise BlenderLifecycleError('blender_installation_config_invalid', 'Invalid local Blender lifecycle installation file.')
    value = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(value, dict) or set(value) != {'version', 'enabled', 'executable'}
            or type(value['version']) is not int or value['version'] != 1
            or type(value['enabled']) is not bool or not isinstance(value['executable'], str)):
        raise BlenderLifecycleError('blender_installation_config_invalid', 'Blender lifecycle file requires exactly version:1, enabled:boolean, executable:absolute trusted path.')
    return value


def _trusted_executable():
    if os.name != 'nt':
        raise BlenderLifecycleError('blender_platform_unsupported', 'Automatic Blender launch currently supports trusted Windows installations only.')
    path = Path(_installation_settings()['executable'])
    root = Path(os.environ.get('ProgramFiles', r'C:\Program Files')).resolve()
    if (not path.is_absolute() or not path.is_file() or path.name.lower() != 'blender.exe'
            or not path.resolve().is_relative_to(root)):
        raise BlenderLifecycleError('blender_executable_required', 'Set installation KAIT_BLENDER_EXECUTABLE to the trusted Program Files Blender executable (5.1+); PATH and caller tool arguments are not launch authority.')
    path = path.resolve()
    if _version(path) < (5, 1):
        raise BlenderLifecycleError('blender_version_unsupported', 'Install Blender 5.1 or newer and configure its explicit executable path.')
    return path


def _running_blenders():
    # Fail closed if process enumeration/identity cannot be established.
    return [p for p in psutil.process_iter(['name', 'exe'])
            if str(p.info['name']).lower() == 'blender.exe']


def _probe():
    try:
        sock = socket.create_connection(('127.0.0.1', 9876), timeout=1)
    except (ConnectionRefusedError, TimeoutError):
        return False
    with sock:
        listeners = [c for c in psutil.net_connections(kind='tcp')
                     if c.status == psutil.CONN_LISTEN and c.laddr.port == 9876]
        if (len(listeners) != 1 or not listeners[0].pid
                or listeners[0].laddr.ip != '127.0.0.1'):
            raise BlenderLifecycleError('blender_listener_untrusted', 'Port 9876 is not an exclusive loopback Blender listener; do not send tools to it.')
        exe = Path(psutil.Process(listeners[0].pid).exe())
        root = Path(os.environ.get('ProgramFiles', r'C:\Program Files')).resolve()
        if exe.name.lower() != 'blender.exe' or not exe.resolve().is_relative_to(root) or _version(exe) < (5, 1):
            raise BlenderLifecycleError('blender_listener_untrusted', 'Port 9876 is not owned by trusted installed Blender 5.1+.')
        sock.settimeout(2)
        sock.sendall(_HEALTH)
        data = bytearray()
        while b'\0' not in data and len(data) <= 8192:
            chunk = sock.recv(2048)
            if not chunk:
                break
            data.extend(chunk)
        try:
            result = json.loads(data.split(b'\0')[0])
            if result.get('status') == 'ok' and tuple(result['result']['version']) >= (5, 1, 0):
                return True
        except (ValueError, KeyError, TypeError):
            pass
        raise BlenderLifecycleError('blender_handshake_failed', 'Blender listener did not answer the bounded read-only extension handshake; check the official MCP extension and online access.')


@asynccontextmanager
async def _launch_lock(timeout=40):
    # Machine-account endpoint lock, shared across users AND backend/ARQ processes.
    import msvcrt
    path = Path.home() / '.kait/runtime/mcp/blender-launch.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as lock:
        if path.stat().st_size == 0:
            lock.write(b'0')
            lock.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise BlenderLifecycleError('blender_launch_busy', 'Another Blender startup is in progress; no tool was sent.')
                await asyncio.sleep(.1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _launch(path):
    # Interactive app only: no file, background CLI, Python payload, or prefs edit.
    from kait_os_main.tools.handlers.mcp.user_mcp_handler import _build_stdio_parent_env
    import sys
    return subprocess.Popen([str(path), '--online-mode'], cwd=str(path.parent),
                            env=_build_stdio_parent_env(inherit_env=False, platform=sys.platform),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, shell=False)


async def ensure_blender_ready(user_id, config, *, timeout=35):
    """Before dispatch only. Read-only connect repeats; mutating tools never do."""
    try:
        if await asyncio.to_thread(_probe):
            return
        if os.name != 'nt':
            raise BlenderLifecycleError('blender_platform_unsupported', 'Start Blender with the official extension; automatic launch supports Windows only.')
        async with _launch_lock():
            if await asyncio.to_thread(_probe):
                return
            if await asyncio.to_thread(_running_blenders):
                raise BlenderLifecycleError('blender_running_not_ready', 'Existing Blender is preserved. Enable official MCP extension, online access and loopback autostart; no second Blender or tool execution was attempted.')
            if not _installation_settings()['enabled']:
                raise BlenderLifecycleError('blender_autostart_not_enabled', 'Installation administrator must opt in via ~/.kait/runtime/mcp/blender-lifecycle.json (version:1, enabled:true, executable:trusted Blender path), or deployment environment. No tool was sent.')
            path = await asyncio.to_thread(_trusted_executable)
            from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service
            try:
                await get_local_mcp_approval_service().authorize(user_id, 'blender', config)
            except Exception as exc:
                raise BlenderLifecycleError('blender_local_approval_required', 'Approve the canonical local Blender MCP connector on this installation before app startup.') from exc
            # Close the enumeration/consent wait race before spawning.
            if await asyncio.to_thread(_probe):
                return
            if await asyncio.to_thread(_running_blenders):
                raise BlenderLifecycleError('blender_running_not_ready', 'Blender started while approval was checked; preserving it, no second launch attempted.')
            child = _launch(path)  # synchronous bounded Popen; cancellation cannot orphan a launch thread
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if await asyncio.to_thread(_probe):
                    return
                if child.poll() is not None:
                    raise BlenderLifecycleError('blender_launch_failed', 'Blender exited before its extension became ready; check installation, official extension and online access.')
                await asyncio.sleep(.25)
            raise BlenderLifecycleError('blender_start_timeout', 'Blender startup timed out. App is preserved; check official MCP extension autostart, loopback port and online access. No tool was sent.')
    except BlenderLifecycleError:
        raise
    except Exception as exc:
        raise BlenderLifecycleError('blender_preflight_failed', f'Blender preflight failed ({type(exc).__name__}); inspect local installation/listener permissions. No tool was sent.') from exc
