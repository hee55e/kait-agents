"""Bounded undo for single-stream local NTFS files, not a host sandbox.

Pin directories, hold the same process locks as LocalFileSystem, and deny
concurrent data writes while staging. Windows replacement requires delete
sharing: recheck the name-to-handle binding immediately before publication.
This is not a CAS against an adversarial native process renaming paths. Each
publication is atomic; a batch is recoverable, not an atomic filesystem txn.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import time
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pywintypes
import win32api
import win32con as con
import win32file as win
import win32security as security

from kait_os_main.core.common.sensitive_file_source import RECOVERY_DIRECTORY, is_sensitive_upload_source
from kait_os_main.core.filesystem.recovery import MAX_BATCH_BYTES, MAX_FILE_BYTES, RecoveryDeniedError, RecoveryRequest

from .local_filesystem import _is_managed_files_root, _write_lock_for
from .recovery_store import Journal, journal, matches

_ACCESS = con.GENERIC_READ | con.GENERIC_WRITE | con.DELETE
_OPEN = win.FILE_FLAG_OPEN_REPARSE_POINT
_ACL = security.DACL_SECURITY_INFORMATION | security.OWNER_SECURITY_INFORMATION | security.GROUP_SECURITY_INFORMATION


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _identity(handle) -> list[int]:
    info = win.GetFileInformationByHandle(handle)
    return [info[4], info[8], info[9]]


def _acl(handle) -> str:
    acl = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT, _ACL)
    return _digest(security.ConvertSecurityDescriptorToStringSecurityDescriptor(acl, 1, _ACL).encode())


def _checked_path(handle, path: Path) -> None:
    name = win.GetFinalPathNameByHandle(handle, 0)
    if not name.startswith('\\\\?\\') or Path(name[4:]) != path:
        raise RecoveryDeniedError('redirect')


def _pin(stack: ExitStack, paths: tuple[Path, ...]) -> None:
    for path in paths:
        if (not path.is_absolute() or len(path.drive) != 2 or win.GetDriveType(path.anchor) != win.DRIVE_FIXED
                or win32api.GetVolumeInformation(path.anchor)[-1] != 'NTFS' or is_sensitive_upload_source(path)):
            raise RecoveryDeniedError('location')
    for parent in sorted({p for path in paths for p in path.parents if p.name}, key=lambda p: len(p.parts)):
        handle = win.CreateFile(str(parent), 0, con.FILE_SHARE_READ | con.FILE_SHARE_WRITE, None,
                                win.OPEN_EXISTING, _OPEN | win.FILE_FLAG_BACKUP_SEMANTICS, None)
        stack.callback(handle.Close)
        attrs = win.GetFileInformationByHandle(handle)[0]
        if attrs & con.FILE_ATTRIBUTE_REPARSE_POINT or not attrs & con.FILE_ATTRIBUTE_DIRECTORY:
            raise RecoveryDeniedError('directory')
        _checked_path(handle, parent)
    for path in paths:
        try:
            attrs = path.lstat().st_file_attributes
        except FileNotFoundError:
            attrs = 0
        if attrs & ~(con.FILE_ATTRIBUTE_NORMAL | con.FILE_ATTRIBUTE_ARCHIVE) or _is_managed_files_root(path):
            raise RecoveryDeniedError('special_file')


def check_locations(paths: tuple[Path, ...]) -> None:
    with ExitStack() as stack:
        _pin(stack, paths)


def _verify_name(path: Path, handle) -> None:
    # Attribute-only open also works while the staging handle is exclusive.
    current = win.CreateFile(str(path), 0, 7, None, win.OPEN_EXISTING, _OPEN, None)
    try:
        if _identity(handle) != _identity(current):
            raise RecoveryDeniedError('replaced')
        _checked_path(current, path)
    finally:
        current.Close()


def _opened(stack: ExitStack, path: Path, *, write: bool, discard: bool = False):
    share = con.FILE_SHARE_READ | (0 if discard else win.FILE_SHARE_DELETE)
    try:
        handle = win.CreateFile(str(path), _ACCESS if write else con.GENERIC_READ, share, None,
                                win.OPEN_EXISTING, _OPEN, None)
    except pywintypes.error as exc:
        if exc.winerror == 2:
            return None, None, None
        raise
    stack.callback(handle.Close)
    _checked_path(handle, path)
    info = win.GetFileInformationByHandle(handle)
    length = (info[5] << 32) | info[6]
    if (length > MAX_FILE_BYTES or info[7] != 1 or info[0] & ~(con.FILE_ATTRIBUTE_NORMAL | con.FILE_ATTRIBUTE_ARCHIVE)
            or [s['StreamName'] for s in win.GetFileInformationByHandleEx(handle, win.FileStreamInfo)] != ['::$DATA']):
        raise RecoveryDeniedError('special_file_or_size')
    raw = win.ReadFile(handle, length)[1] if length else b''
    if len(raw) != length:
        raise RecoveryDeniedError('short_read')
    return handle, raw, _signature(handle, raw)


def _signature(handle, raw: bytes) -> dict:
    return {'id': _identity(handle), 'hash': _digest(raw), 'acl': _acl(handle),
            'mtime': win.GetFileInformationByHandle(handle)[3].isoformat()}


def _inspect(stack: ExitStack, request: RecoveryRequest, *, write: bool) -> dict:
    _pin(stack, request.paths)
    for path in sorted(request.paths):
        stack.enter_context(_write_lock_for(path))
    rows = {}
    size = 0
    for index, path in enumerate(request.paths):
        handle, raw, signature = _opened(stack, path, write=write, discard=request.action == 'recovery_discard')
        size += len(raw or b'')
        if size > MAX_BATCH_BYTES:
            raise RecoveryDeniedError('size')
        if request.versions and (signature and signature['hash']) != request.versions[index]:
            raise RecoveryDeniedError('changed')
        rows[path] = (handle, raw, signature)
    return rows


def read_originals(request: RecoveryRequest) -> dict[Path, bytes | None]:
    with ExitStack() as stack:
        return {p: v[1] for p, v in _inspect(stack, request, write=False).items()}


@contextmanager
def _stage(path: Path, raw: bytes, current: dict | None):
    # Delete-pending until the final rename. Never place plaintext into a
    # sibling with a broader ACL, even transiently. No scripting or formatting.
    temp = path.with_name(f'{RECOVERY_DIRECTORY}-{uuid4().hex}')
    handle = win.CreateFile(str(temp), _ACCESS, 0, None, win.CREATE_NEW, _OPEN, None)
    try:
        win.SetFileInformationByHandle(handle, win.FileDispositionInfo, True)
        if current is not None and _acl(handle) != current['acl']:
            raise RecoveryDeniedError('acl_change')
        if raw and win.WriteFile(handle, raw)[1] != len(raw):
            raise RecoveryDeniedError('short_write')
        win.SetFileTime(handle, None, None, datetime.now(UTC))
        win.FlushFileBuffers(handle)
        win.SetFilePointer(handle, 0, 0)
        if raw and win.ReadFile(handle, len(raw))[1] != raw:
            raise RecoveryDeniedError('stage_verification')
        yield handle, _signature(handle, raw)
    finally:
        handle.Close()


class _Rename(ctypes.Structure):
    _fields_ = [('flags', wintypes.DWORD), ('root', wintypes.HANDLE), ('length', wintypes.DWORD),
                ('name', wintypes.WCHAR * 1025)]


_set_file_info = ctypes.WinDLL('kernel32', use_last_error=True).SetFileInformationByHandle
_set_file_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_set_file_info.restype = wintypes.BOOL


class _NotPublishedError(RecoveryDeniedError):
    """The kernel explicitly refused this single name transition."""


def _publish(path: Path, old, staged) -> None:
    handle, expected = staged
    if old is not None:
        _verify_name(path, old)
        if win.GetFileInformationByHandle(old)[7] != 1 or _acl(old) != expected['acl']:
            raise RecoveryDeniedError('changed')
    name = str(path)
    # FileRenameInfoEx (22), REPLACE_IF_EXISTS | POSIX_SEMANTICS. Zero
    # flags for creation: a concurrent creator wins even after preflight.
    buf = _Rename(3 if old is not None else 0, None, len(name.encode('utf-16-le')), name)
    win.SetFileInformationByHandle(handle, win.FileDispositionInfo, False)
    if not _set_file_info(int(handle), 22, ctypes.byref(buf), ctypes.sizeof(buf)):
        win.SetFileInformationByHandle(handle, win.FileDispositionInfo, True)
        raise _NotPublishedError('publish_conflict')
    win.FlushFileBuffers(handle)
    _verify_name(path, handle)
    if _acl(handle) != expected['acl']:
        raise RecoveryDeniedError('acl_change')


def _apply(store: Journal, request: RecoveryRequest, changes: dict[Path, bytes]) -> dict:
    receipt = uuid4().hex
    data = {'id': receipt, 'created': int(time.time()), 'state': 'prepared', 'files': [],
            'undo': 'recovery_discard' if request.versions == (None,) else 'recovery_restore'}
    try:
        return _commit(store, request, changes, data)
    except Exception as cause:
        # Close the handles before compensation. A raised call may have published:
        # reload the durable record first, then match all the actual images.
        try:
            recorded = store.get(receipt)
        except FileNotFoundError:
            raise cause from None
        except Exception:
            raise RecoveryDeniedError('journal_unavailable') from None
        try:
            if isinstance(cause, _NotPublishedError) and recorded['undo'] == 'recovery_discard':
                store.consume(receipt)  # single CREATE failed the kernel no-replace check
            else:
                undo = RecoveryRequest(request.subject, recorded['undo'], request.paths, receipt=receipt)
                _undo(store, undo, recorded)
        except Exception:
            raise RecoveryDeniedError('recovery_required') from None
        raise


def _commit(store: Journal, request: RecoveryRequest, changes: dict[Path, bytes], data: dict) -> dict:
    with ExitStack() as stack:
        rows = _inspect(stack, request, write=True)
        staged = {}
        for path, (_, raw, before) in rows.items():
            after = before
            if changes[path] != raw:
                staged[path] = stack.enter_context(_stage(path, changes[path], before))
                after = staged[path][1]
            data['files'].append({'path': str(path), 'before': before, 'after': after,
                                  'original': base64.b64encode(raw).decode('ascii') if raw is not None else None})
        if not staged:
            return {'recovery_required': False}
        store.put(data, first=True)
        for path, image in staged.items():
            _publish(path, rows[path][0], image)
    with ExitStack() as stack:
        _pin(stack, request.paths)
        for entry in data['files']:
            if _opened(stack, Path(entry['path']), write=False)[2] != entry['after']:
                raise RecoveryDeniedError('postcondition')
        data['state'] = 'applied'
        store.put(data)
    return {'recovery_id': data['id'], 'recovery_action': data['undo']}


def _undo(store: Journal, request: RecoveryRequest, data: dict) -> dict:
    if data['undo'] != request.action or not matches(data, request.paths):
        raise RecoveryDeniedError('scope')
    with ExitStack() as stack:
        rows = _inspect(stack, request, write=True)
        remaining = []
        # Check *all* targets before staging, including unchanged batch members.
        for entry in data['files']:
            path = Path(entry['path'])
            actual = rows[path][2]
            if actual == entry['after']:
                if actual != entry['before']:
                    remaining.append(entry)
            elif data['state'] == 'prepared' and actual == entry['before']:
                continue
            elif data['state'] == 'restoring' and actual == entry['restored']:
                continue
            else:
                raise RecoveryDeniedError('changed')
        staged = {}
        for entry in data['files']:
            entry['restored'] = rows[Path(entry['path'])][2]
        for entry in remaining:
            path = Path(entry['path'])
            if entry['before'] is None:
                if len(rows) != 1 or request.action != 'recovery_discard':
                    raise RecoveryDeniedError('scope')
                entry['restored'] = None
            else:
                raw = base64.b64decode(entry['original'], validate=True)
                if _digest(raw) != entry['before']['hash']:
                    raise RecoveryDeniedError('integrity')
                staged[path] = stack.enter_context(_stage(path, raw, entry['after']))
                entry['restored'] = staged[path][1]
        data['state'] = 'restoring'
        store.put(data)
        for entry in remaining:
            path = Path(entry['path'])
            handle = rows[path][0]
            if entry['before'] is None:
                _verify_name(path, handle)
                win.SetFileInformationByHandle(handle, win.FileDispositionInfo, True)
            else:
                _publish(path, handle, staged[path])
    with ExitStack() as stack:
        _pin(stack, request.paths)
        for entry in data['files']:
            if _opened(stack, Path(entry['path']), write=False)[2] != entry['restored']:
                raise RecoveryDeniedError('postcondition')
        store.consume(data['id'])
    return {'recovered': True, 'changed_files': len(remaining)}


def perform(request: RecoveryRequest, changes: dict[Path, bytes] | None) -> dict:
    with journal(request.subject, create=changes is not None) as store:
        if request.action == 'recovery_list':
            return {'receipts': store.matching(request.paths) if store else []}
        if store is None:
            raise RecoveryDeniedError('unknown')
        if changes is not None:
            return _apply(store, request, changes)
        return _undo(store, request, store.get(request.receipt))
