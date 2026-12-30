"""Local Windows undo journal. Never a path-addressable snapshot or a credential vault.

Only the OS account running KAIT can open the directory. Each record has its own
DPAPI-wrapped key; authenticated scope and id are independent of the caller's
snapshot name. Same-account native code is outside this boundary. No key fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
from uuid import uuid4

import pywintypes
import win32api
import win32con
import win32crypt
import win32cryptcon
import win32file as win
import win32security as security
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kait_os_main.core.common.sensitive_file_source import RECOVERY_DIRECTORY
from kait_os_main.core.filesystem.recovery import RecoveryDeniedError
from kait_os_main.core.system.path_provider import peek_app_data_root

from .local_filesystem import _managed_files_root

MAX_RECORDS = 128
MAX_TOTAL = 64 << 20
MAX_RECORD = 6 << 20
KEEP_SECONDS = 7 * 86400
_RECORD = re.compile(r'([a-f0-9]{64})-([a-f0-9]{32})\.undo')
_FORMAT = b'KAIT.undo.1\x00'
_NO_UI = win32cryptcon.CRYPTPROTECT_UI_FORBIDDEN


def _seal(data: dict, name: str) -> bytes:
    aad = _FORMAT + name.encode('ascii')
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
    key = AESGCM.generate_key(bit_length=256)
    wrapped = win32crypt.CryptProtectData(key, None, aad, None, None, _NO_UI)
    nonce = os.urandom(12)
    blob = len(wrapped).to_bytes(2, 'big') + wrapped + nonce + AESGCM(key).encrypt(nonce, raw, aad)
    if len(blob) > MAX_RECORD:
        raise RecoveryDeniedError('record_limit')
    return blob


def _open(blob: bytes, name: str) -> dict:
    aad = _FORMAT + name.encode('ascii')
    end = 2 + int.from_bytes(blob[:2], 'big')
    if not 2 < end <= len(blob) - 28 or len(blob) > MAX_RECORD:
        raise RecoveryDeniedError('integrity')
    _, key = win32crypt.CryptUnprotectData(blob[2:end], aad, None, None, _NO_UI)
    raw = AESGCM(key).decrypt(blob[end:end + 12], blob[end + 12:], aad)
    return json.loads(raw)


def _user_sid():
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return security.GetTokenInformation(token, security.TokenUser)[0]
    finally:
        token.Close()


def _assert_private(path: Path, sid, *, directory: bool = False) -> None:
    st = path.lstat()
    if (st.st_file_attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT
            or bool(st.st_file_attributes & win32con.FILE_ATTRIBUTE_DIRECTORY) != directory
            or (not directory and st.st_nlink != 1)):
        raise RecoveryDeniedError('store_location')
    sd = security.GetNamedSecurityInfo(
        str(path), security.SE_FILE_OBJECT, security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
    )
    acl = sd.GetSecurityDescriptorDacl()
    if sd.GetSecurityDescriptorOwner() != sid or acl is None or acl.GetAceCount() != 1:
        raise RecoveryDeniedError('private_acl')
    (kind, flags), mask, trustee = acl.GetAce(0)
    if kind != security.ACCESS_ALLOWED_ACE_TYPE or trustee != sid or mask != 0x1F01FF:
        raise RecoveryDeniedError('private_acl')
    if directory and (not sd.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED or flags != 3):
        raise RecoveryDeniedError('private_acl')


def _root(*, create: bool, sid) -> Path | None:
    parent = peek_app_data_root()
    if parent is None:
        raise RecoveryDeniedError('store_location')
    root = parent / RECOVERY_DIRECTORY
    if not create and not parent.exists():
        return None
    public = _managed_files_root()
    if (not parent.is_absolute() or parent.drive.startswith('\\') or parent.resolve() != parent
            or win.GetDriveType(parent.anchor) != win.DRIVE_FIXED
            or win32api.GetVolumeInformation(parent.anchor)[-1] != 'NTFS'
            or public is None or root.is_relative_to(public)):
        raise RecoveryDeniedError('store_location')
    if create:
        parent.mkdir(parents=True, exist_ok=True)
        owner = security.ConvertSidToStringSid(sid)
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f'O:{owner}D:P(A;OICI;FA;;;{owner})', 1,
        )
        try:
            win.CreateDirectory(str(root), attributes)
        except pywintypes.error as exc:
            if exc.winerror != 183:  # ERROR_ALREADY_EXISTS
                raise
    try:
        _assert_private(root, sid, directory=True)
    except FileNotFoundError:
        if not create:
            return None
        raise
    return root


class Journal:
    def __init__(self, root: Path, subject: str, sid) -> None:
        self.root, self.sid = root, sid
        self.scope = hashlib.sha256(subject.encode()).hexdigest()

    def _path(self, receipt: str) -> Path:
        if not re.fullmatch('[a-f0-9]{32}', receipt):
            raise RecoveryDeniedError('id')
        return self.root / f'{self.scope}-{receipt}.undo'

    def _records(self) -> Iterator[Path]:
        # Bound even a damaged or unexpectedly populated directory.
        for i, path in enumerate(islice(self.root.iterdir(), MAX_RECORDS + 5)):
            if i >= MAX_RECORDS + 3:
                raise RecoveryDeniedError('capacity')
            if _RECORD.fullmatch(path.name):
                _assert_private(path, self.sid)
                yield path

    def _read(self, path: Path) -> dict:
        _assert_private(path, self.sid)
        with path.open('rb') as stream:
            return _open(stream.read(MAX_RECORD + 1), path.name)

    def get(self, receipt: str) -> dict:
        data = self._read(self._path(receipt))
        if data['id'] != receipt or _expired(data):
            raise RecoveryDeniedError('expired_or_unknown')
        return data

    def matching(self, paths: tuple[Path, ...]) -> list[dict]:
        rows = []
        for path in self._records():
            if not path.name.startswith(self.scope + '-'):
                continue
            data = self._read(path)
            if not _expired(data) and matches(data, paths):
                rows.append({
                    'recovery_id': data['id'], 'state': data['state'], 'created_at_unix': data['created'],
                    'action': data['undo'], 'files_count': len(data['files']),
                })
        return sorted(rows, key=lambda row: row['created_at_unix'], reverse=True)

    def put(self, data: dict, *, first: bool = False) -> None:
        path = self._path(data['id'])
        blob = _seal(data, path.name)
        if first:
            count = total = 0
            for previous in self._records():
                if previous.stat().st_mtime < time.time() - KEEP_SECONDS and _expired(self._read(previous)):
                    previous.unlink()
                    continue
                count += 1
                total += previous.stat().st_size
            if count >= MAX_RECORDS or total + len(blob) + 65536 > MAX_TOTAL:
                raise RecoveryDeniedError('capacity')
        else:
            _assert_private(path, self.sid)
        temp = self.root / (uuid4().hex + '.pending')
        with temp.open('xb') as stream:
            try:
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            _assert_private(temp, self.sid)
            flags = win.MOVEFILE_WRITE_THROUGH | (0 if first else win.MOVEFILE_REPLACE_EXISTING)
            win.MoveFileEx(str(temp), str(path), flags)
        finally:
            temp.unlink(missing_ok=True)
        if self._read(path) != data:
            raise RecoveryDeniedError('store_verification')

    def consume(self, receipt: str) -> None:
        path = self._path(receipt)
        _assert_private(path, self.sid)
        path.unlink()


def _expired(data: dict) -> bool:
    # Never age out a journal whose apply/undo was interrupted.
    return data['state'] == 'applied' and data['created'] + KEEP_SECONDS < time.time()


def matches(data: dict, paths: tuple[Path, ...]) -> bool:
    return sorted(Path(entry['path']) for entry in data['files']) == sorted(paths)


@contextmanager
def journal(subject: str, *, create: bool) -> Iterator[Journal | None]:
    sid = _user_sid()
    root = _root(create=create, sid=sid)
    if root is None:
        yield None
        return
    # Kernel sharing is released on process death. Never wait indefinitely or
    # use a best-effort lock; other processes get a retryable busy denial.
    directory = win.CreateFile(str(root), 0, 3, None, win.OPEN_EXISTING,
                               win.FILE_FLAG_BACKUP_SEMANTICS | win.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        try:
            lock = win.CreateFile(str(root / 'gate'), win32con.GENERIC_READ, 0, None,
                                  win.OPEN_ALWAYS if create else win.OPEN_EXISTING, win.FILE_FLAG_OPEN_REPARSE_POINT, None)
        except pywintypes.error as exc:
            if not create and exc.winerror == 2 and not any(root.iterdir()):
                yield None
                return
            raise RecoveryDeniedError('busy_or_unavailable') from None
        try:
            _assert_private(root, sid, directory=True)
            if win.GetFileInformationByHandle(lock)[0] & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RecoveryDeniedError('store_location')
            yield Journal(root, subject, sid)
        finally:
            lock.Close()
    finally:
        directory.Close()
