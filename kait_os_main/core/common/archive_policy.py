"""Single owner of archive safety: limits, member-name rules, and bounded reads.

Every KAIT reader of untrusted archives (the Skill installer's ZIP sources, AI
packages) and of directory-form package trees goes through this module. It never
normalizes a name: anything that could be extracted differently on another
operating system, or that hides characters from a reviewer, is rejected with an
``ArchivePolicyError`` carrying a registered machine ``code`` and the offending
member path.

Limits are per archive kind (``ARCHIVE_LIMITS``). ZIP rules come in two tiers.

Container rules cover every central-directory record, whether or not it is ever
read. They bound the cost of processing the archive and keep every name
unambiguous, so a name-based lookup can only ever return the entry that was
validated under that name:

* Limits: compressed size, record count (checked while ``zipfile`` parses the
  central directory, before per-record objects are built), file count, declared
  uncompressed total, and each file's declared size.
* STORED or DEFLATED only; no encryption.
* Path structure: no empty name, backslash, leading ``/``, ``:``, or empty,
  ``.``, ``..`` or dots/spaces-only segment.
* Name agreement: ``zipfile``'s effective name must equal the stored name, and an
  Info-ZIP Unicode Path extra field (0x7075) must spell exactly the stored name.
* No two records with the same name.

Member rules cover the records selected by ``member_filter`` (every record when
no filter is given); only selected file members are yielded, read, and
materialized by callers:

* Names: non-ASCII names need the UTF-8 name flag (0x800); NFC only; no
  ``<>"|?*``, control/bidi/zero-width/format characters; no Windows device names
  (``CON``, ``NUL``, ``COM1``, ``LPT1``, ``COM¹`` ... with any extension); no
  ``~<digit>`` 8.3 short-name patterns; no trailing dot or space in a segment;
  segments at most 255 UTF-8 bytes; relative paths at most 240 characters.
* Entry types: no symlink or special-file mode bits; directory bits only on
  names ending in ``/``.
* Collisions: two selected entries whose ``alias_key`` (Unicode canonical
  caseless form with trailing dots/spaces removed) match, or a name used as both
  file and directory, are rejected.
* Bombs: per-entry compression ratio above 200 for entries over 1 MiB, zero
  compressed size for non-empty entries, stored entries whose sizes disagree;
  ``read_member_streaming`` also enforces the actual streamed size against the
  declared size and the CRC.

Directory-form trees (``iter_directory_files``) get the member rules on every
entry, plus: no symlinks, junctions or reparse points, no hard-linked files, and
real-path containment.
"""

from __future__ import annotations

import io
import os
import re
import stat
import struct
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import BinaryIO

from kait_os_main.core.common.unicode_safety import first_unsafe_character

MIB = 1024 * 1024
GIB = 1024 * MIB

ARCHIVE_POLICY_ERROR_CODES: frozenset[str] = frozenset(
    {
        "archive_bomb_suspected",
        "archive_invalid",
        "archive_member_compression_unsupported",
        "archive_member_corrupt",
        "archive_member_duplicate",
        "archive_member_encrypted",
        "archive_member_name_invalid",
        "archive_member_name_not_utf8",
        "archive_member_not_regular",
        "archive_member_outside_root",
        "archive_member_symlink",
        "archive_too_large",
    }
)

ZIP_FLAG_ENCRYPTED = 0x0001
ZIP_FLAG_COMPRESSED_PATCH = 0x0020
ZIP_FLAG_STRONG_ENCRYPTION = 0x0040
ZIP_FLAG_UTF8_NAME = 0x0800
ZIP_FLAG_CENTRAL_DIRECTORY_ENCRYPTED = 0x2000
_ENCRYPTION_FLAGS = ZIP_FLAG_ENCRYPTED | ZIP_FLAG_STRONG_ENCRYPTION | ZIP_FLAG_CENTRAL_DIRECTORY_ENCRYPTED
ALLOWED_COMPRESSION_METHODS: frozenset[int] = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_MSDOS_DIRECTORY_ATTRIBUTE = 0x10
_UNICODE_PATH_EXTRA_FIELD = 0x7075
_EXTRA_FIELD_HEADER = struct.Struct("<HH")
# Info-ZIP Unicode Path field body: version (1 byte) and CRC-32 of the stored name (4 bytes), then the name.
_UNICODE_PATH_NAME_OFFSET = 5

MAX_RELATIVE_PATH_CHARS = 240
MAX_SEGMENT_UTF8_BYTES = 255
BOMB_RATIO_THRESHOLD = 200
BOMB_RATIO_MIN_UNCOMPRESSED_BYTES = 1 * MIB
STREAM_CHUNK_BYTES = 64 * 1024

_FORBIDDEN_NAME_CHARACTERS = frozenset('<>"|?*')
_SHORT_NAME_ALIAS_RE = re.compile(r"~[0-9]")
WINDOWS_RESERVED_DEVICE_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{suffix}" for suffix in "0123456789\u00b9\u00b2\u00b3"}
    | {f"LPT{suffix}" for suffix in "0123456789\u00b9\u00b2\u00b3"}
)

_CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
_CENTRAL_DIRECTORY_HEADER_BYTES = 46
_CENTRAL_DIRECTORY_LENGTHS = struct.Struct("<HHH")
_CENTRAL_DIRECTORY_LENGTHS_OFFSET = 28


@dataclass(frozen=True)
class ArchiveLimits:
    """Per-kind archive limits.

    ``max_entries`` counts file (non-directory) members; ``max_records`` counts
    every central-directory record (files and directories) and bounds parser
    memory. ``max_manifest_bytes`` is the cap for the kind's manifest member, or
    ``None`` when the kind has no single manifest member.
    """

    max_compressed_bytes: int
    max_uncompressed_bytes: int
    max_entries: int
    max_member_bytes: int
    max_records: int
    max_manifest_bytes: int | None = None


ARCHIVE_LIMITS: Mapping[str, ArchiveLimits] = MappingProxyType(
    {
        # The Skill installer's historical limits (50 MiB download/member,
        # 200 MiB expanded, 10,000 files); max_records adds a parser-memory
        # bound of two records per file for directory entries.
        "skill_archive": ArchiveLimits(
            max_compressed_bytes=50 * MIB,
            max_uncompressed_bytes=200 * MIB,
            max_entries=10_000,
            max_member_bytes=50 * MIB,
            max_records=20_000,
        ),
        "ai_package": ArchiveLimits(
            max_compressed_bytes=256 * MIB,
            max_uncompressed_bytes=1 * GIB,
            max_entries=20_000,
            max_member_bytes=64 * MIB,
            max_records=40_000,
            max_manifest_bytes=4 * MIB,
        ),
    }
)


def archive_limits(kind: str) -> ArchiveLimits:
    try:
        return ARCHIVE_LIMITS[kind]
    except KeyError:
        raise ValueError(f"unknown archive kind: {kind!r}") from None


class ArchivePolicyError(ValueError):
    """An archive or directory tree violated the archive policy."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        member: str = "",
        reason: str = "",
        limit: str = "",
    ) -> None:
        if code not in ARCHIVE_POLICY_ERROR_CODES:
            raise ValueError(f"unregistered archive policy error code: {code}")
        self.code = code
        self.message = message
        self.member = member
        self.reason = reason
        self.limit = limit
        context = [
            part
            for part in (
                f"member {member!r}" if member else "",
                f"reason {reason}" if reason else "",
                f"limit {limit}" if limit else "",
            )
            if part
        ]
        suffix = f" ({', '.join(context)})" if context else ""
        super().__init__(f"{code}: {message}{suffix}")

    @property
    def details(self) -> dict[str, str]:
        details = {"member": self.member}
        if self.reason:
            details["reason"] = self.reason
        if self.limit:
            details["limit"] = self.limit
        return details


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def _name_error(name: str, reason: str, message: str) -> ArchivePolicyError:
    return ArchivePolicyError("archive_member_name_invalid", message, member=name, reason=reason)


def _validate_segment(name: str, segment: str) -> None:
    if segment == "":
        raise _name_error(name, "empty_segment", "path contains an empty segment")
    if segment in {".", ".."}:
        raise _name_error(name, "dot_segment", "path contains a '.' or '..' segment")
    if segment[-1] in {".", " "}:
        raise _name_error(name, "trailing_dot_or_space", "path segment ends with a dot or space")
    if len(segment.encode("utf-8")) > MAX_SEGMENT_UTF8_BYTES:
        raise _name_error(
            name,
            "segment_too_long",
            f"path segment exceeds {MAX_SEGMENT_UTF8_BYTES} UTF-8 bytes",
        )
    stem = segment.split(".", 1)[0].rstrip(" ").upper()
    if stem in WINDOWS_RESERVED_DEVICE_NAMES:
        raise _name_error(name, "reserved_device_name", "path segment is a Windows device name")
    if _SHORT_NAME_ALIAS_RE.search(segment):
        raise _name_error(name, "short_name_alias", "path segment looks like an 8.3 short name (~digit)")


def validate_member_name(name: str, *, utf8_flag: bool) -> str:
    """Validate a relative POSIX member path and return it unchanged.

    ``utf8_flag`` says whether the name's bytes were declared UTF-8 (ZIP general
    purpose flag 0x800; always true for directory-form names).
    """

    if not isinstance(name, str):
        raise TypeError("member name must be a string")
    if name == "":
        raise _name_error(name, "empty_segment", "member name is empty")
    if not utf8_flag and not name.isascii():
        raise ArchivePolicyError(
            "archive_member_name_not_utf8",
            "non-ASCII member name without the UTF-8 name flag",
            member=name,
        )
    unsafe = first_unsafe_character(name)
    if unsafe is not None:
        _index, character, kind = unsafe
        raise _name_error(name, kind, f"member name contains U+{ord(character):04X}")
    if not unicodedata.is_normalized("NFC", name):
        raise _name_error(name, "not_nfc", "member name is not in Unicode NFC form")
    if "\\" in name:
        raise _name_error(name, "backslash", "member name contains a backslash")
    if name.startswith("/"):
        raise _name_error(name, "absolute", "member name is an absolute path")
    if ":" in name:
        raise _name_error(name, "colon", "member name contains ':' (drive letter or stream)")
    forbidden = sorted(set(name) & _FORBIDDEN_NAME_CHARACTERS)
    if forbidden:
        raise _name_error(name, "forbidden_character", f"member name contains {''.join(forbidden)!r}")
    if len(name) > MAX_RELATIVE_PATH_CHARS:
        raise _name_error(
            name,
            "path_too_long",
            f"member path exceeds {MAX_RELATIVE_PATH_CHARS} characters",
        )
    for segment in name.split("/"):
        _validate_segment(name, segment)
    return name


def _validate_member_structure(name: str) -> None:
    """Container rule for every record: a relative path with no traversal or drive syntax."""

    if name == "":
        raise _name_error(name, "empty_segment", "member name is empty")
    if "\\" in name:
        raise _name_error(name, "backslash", "member name contains a backslash")
    if name.startswith("/"):
        raise _name_error(name, "absolute", "member name is an absolute path")
    if ":" in name:
        raise _name_error(name, "colon", "member name contains ':' (drive letter or stream)")
    for segment in name.split("/"):
        if segment == "":
            raise _name_error(name, "empty_segment", "path contains an empty segment")
        if segment in {".", ".."}:
            raise _name_error(name, "dot_segment", "path contains a '.' or '..' segment")
        if segment.strip(". ") == "":
            raise _name_error(name, "trailing_dot_or_space", "path segment consists only of dots and spaces")


def alias_key(path: str) -> str:
    """Collision key: canonical caseless form per segment, trailing dots/spaces removed.

    Uses Unicode canonical caseless matching (NFD, casefold, then NFC) so names
    that any common file system could treat as the same entry share one key.
    """

    segments = []
    for segment in path.split("/"):
        folded = unicodedata.normalize("NFC", unicodedata.normalize("NFD", segment).casefold())
        segments.append(folded.rstrip(" ."))
    return "/".join(segments)


class _CollisionIndex:
    """Tracks file and directory alias keys (Go module zip collision semantics)."""

    def __init__(self) -> None:
        self._files: dict[str, str] = {}
        self._directories: dict[str, str] = {}
        self._explicit_directories: set[str] = set()

    def _add_directory(self, path: str) -> None:
        key = alias_key(path)
        if key in self._files:
            raise ArchivePolicyError(
                "archive_member_duplicate",
                f"entry is both a file and a directory ({self._files[key]!r})",
                member=path,
            )
        previous = self._directories.setdefault(key, path)
        if previous != path:
            raise ArchivePolicyError(
                "archive_member_duplicate",
                f"directory collides with {previous!r}",
                member=path,
            )

    def _add_parents(self, path: str) -> None:
        segments = path.split("/")
        for end in range(1, len(segments)):
            self._add_directory("/".join(segments[:end]))

    def add_file(self, path: str) -> None:
        self._add_parents(path)
        key = alias_key(path)
        if key in self._directories:
            raise ArchivePolicyError(
                "archive_member_duplicate",
                f"entry is both a file and a directory ({self._directories[key]!r})",
                member=path,
            )
        previous = self._files.get(key)
        if previous is not None:
            raise ArchivePolicyError("archive_member_duplicate", f"file collides with {previous!r}", member=path)
        self._files[key] = path

    def add_explicit_directory(self, path: str) -> None:
        self._add_parents(path)
        if path in self._explicit_directories:
            raise ArchivePolicyError("archive_member_duplicate", "directory entry is repeated", member=path)
        self._add_directory(path)
        self._explicit_directories.add(path)


# ---------------------------------------------------------------------------
# ZIP containers
# ---------------------------------------------------------------------------


def _count_central_directory_records(data: bytes, *, stop_after: int) -> int:
    count = 0
    offset = 0
    size = len(data)
    while (
        offset + _CENTRAL_DIRECTORY_HEADER_BYTES <= size and data[offset : offset + 4] == _CENTRAL_DIRECTORY_SIGNATURE
    ):
        name_length, extra_length, comment_length = _CENTRAL_DIRECTORY_LENGTHS.unpack_from(
            data, offset + _CENTRAL_DIRECTORY_LENGTHS_OFFSET
        )
        offset += _CENTRAL_DIRECTORY_HEADER_BYTES + name_length + extra_length + comment_length
        count += 1
        if count > stop_after:
            break
    return count


class _RecordCountGuard:
    """Seekable file proxy that counts central-directory records as zipfile reads them.

    ``zipfile.ZipFile`` reads the whole central directory with one ``read`` call
    before building a ``ZipInfo`` per record; counting in that call rejects an
    archive with too many records before the per-record objects exist.

    The guard is also the proof that an open ``ZipFile`` came from
    ``open_zip_archive`` (it is the archive's ``fp``): it records the archive
    kind, and caches the file paths once the container rules have passed.
    """

    def __init__(self, raw: BinaryIO, *, kind: str, max_records: int) -> None:
        self._raw = raw
        self._max_records = max_records
        self.kind = kind
        self.armed = True
        self.container_file_paths: tuple[str, ...] | None = None

    def read(self, size: int = -1) -> bytes:
        data = self._raw.read(size)
        if self.armed and data[:4] == _CENTRAL_DIRECTORY_SIGNATURE:
            count = _count_central_directory_records(data, stop_after=self._max_records)
            if count > self._max_records:
                raise ArchivePolicyError(
                    "archive_too_large",
                    f"archive has more than {self._max_records} central directory records",
                    limit="max_records",
                )
        return data

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._raw.seek(offset, whence)

    def tell(self) -> int:
        return self._raw.tell()

    def seekable(self) -> bool:
        return True


@contextmanager
def open_zip_archive(
    source: bytes | bytearray | memoryview | str | os.PathLike[str] | BinaryIO,
    *,
    kind: str,
) -> Iterator[zipfile.ZipFile]:
    """Open a ZIP container under the kind's container limits.

    ``source`` is raw bytes, a filesystem path, or a seekable binary file object
    (left open for the caller). Records are validated by ``list_zip_file_paths``
    and ``iter_zip_members``, which accept only archives opened here.
    """

    limits = archive_limits(kind)
    owned: BinaryIO | None = None
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw: BinaryIO = io.BytesIO(bytes(source))
    elif isinstance(source, (str, os.PathLike)):
        owned = open(source, "rb")
        raw = owned
    else:
        raw = source
    try:
        try:
            raw.seek(0, os.SEEK_END)
            size = raw.tell()
            raw.seek(0, os.SEEK_SET)
        except (OSError, ValueError) as exc:
            raise ArchivePolicyError(
                "archive_invalid", "archive source is not seekable", reason="not_seekable"
            ) from exc
        if size > limits.max_compressed_bytes:
            raise ArchivePolicyError(
                "archive_too_large",
                f"archive is {size} bytes; limit is {limits.max_compressed_bytes}",
                limit="max_compressed_bytes",
            )
        guard = _RecordCountGuard(raw, kind=kind, max_records=limits.max_records)
        try:
            archive = zipfile.ZipFile(guard)  # type: ignore[arg-type]
        except ArchivePolicyError:
            raise
        except UnicodeDecodeError as exc:
            raise ArchivePolicyError(
                "archive_invalid",
                "a member name flagged as UTF-8 is not valid UTF-8",
                reason="undecodable_member_name",
            ) from exc
        except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, ValueError, struct.error) as exc:
            raise ArchivePolicyError("archive_invalid", f"not a readable ZIP archive: {exc}") from exc
        guard.armed = False
        try:
            yield archive
        finally:
            archive.close()
    finally:
        if owned is not None:
            owned.close()


def _file_type_bits(info: zipfile.ZipInfo) -> int:
    return stat.S_IFMT(info.external_attr >> 16)


def _require_policy_archive(archive: zipfile.ZipFile, kind: str) -> _RecordCountGuard:
    """Refuse a ``ZipFile`` that did not come from ``open_zip_archive`` for this kind.

    The compressed-size cap and the parse-time record count live in
    ``open_zip_archive``; an archive opened any other way skipped them.
    """

    guard = getattr(archive, "fp", None)
    if not isinstance(guard, _RecordCountGuard):
        raise TypeError("ZIP archives must be opened with archive_policy.open_zip_archive")
    if guard.kind != kind:
        raise ValueError(f"archive was opened as kind {guard.kind!r}, not {kind!r}")
    return guard


def _unicode_path_extra_names(extra: bytes) -> list[bytes]:
    """Raw names of every Info-ZIP Unicode Path (0x7075) field in an extra block."""

    names: list[bytes] = []
    offset = 0
    while offset + _EXTRA_FIELD_HEADER.size <= len(extra):
        field_id, length = _EXTRA_FIELD_HEADER.unpack_from(extra, offset)
        body_start = offset + _EXTRA_FIELD_HEADER.size
        if field_id == _UNICODE_PATH_EXTRA_FIELD:
            names.append(extra[body_start + _UNICODE_PATH_NAME_OFFSET : body_start + length])
        offset = body_start + length
    return names


def _validate_name_agreement(info: zipfile.ZipInfo, raw_name: str, member: str) -> None:
    """Container rule: every reader must see this record under its stored name.

    ``zipfile`` replaces ``filename`` with the Unicode Path extra field's name when
    that field's CRC matches, and other tools may use the field without checking
    the CRC; either way the entry would be looked up under a name that was never
    validated.
    """

    for encoded in _unicode_path_extra_names(info.extra):
        try:
            declared = encoded.decode("utf-8")
        except UnicodeDecodeError:
            declared = None
        if declared != raw_name:
            raise _name_error(
                member,
                "unicode_path_extra",
                "a Unicode Path extra field (0x7075) names the entry differently",
            )
    if info.filename != raw_name:
        raise _name_error(member, "name_differential", "zipfile resolves the entry under a different name")


def _validate_zip_container_flags(info: zipfile.ZipInfo, member: str) -> None:
    if info.flag_bits & _ENCRYPTION_FLAGS:
        raise ArchivePolicyError("archive_member_encrypted", "encrypted members are not supported", member=member)
    if info.flag_bits & ZIP_FLAG_COMPRESSED_PATCH or info.compress_type not in ALLOWED_COMPRESSION_METHODS:
        raise ArchivePolicyError(
            "archive_member_compression_unsupported",
            f"compression method {info.compress_type} is not STORED or DEFLATED",
            member=member,
        )


def _validate_zip_entry_type(info: zipfile.ZipInfo, member: str, *, is_directory_entry: bool) -> None:
    file_type = _file_type_bits(info)
    if file_type == stat.S_IFLNK:
        raise ArchivePolicyError("archive_member_symlink", "symbolic link members are not allowed", member=member)
    if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise ArchivePolicyError("archive_member_not_regular", "special file members are not allowed", member=member)
    if not is_directory_entry and (file_type == stat.S_IFDIR or info.external_attr & _MSDOS_DIRECTORY_ATTRIBUTE):
        raise ArchivePolicyError(
            "archive_member_not_regular",
            "member is marked as a directory but its name has no trailing '/'",
            member=member,
        )


def _validate_declared_member_size(info: zipfile.ZipInfo, member: str, limits: ArchiveLimits) -> None:
    if info.file_size > limits.max_member_bytes:
        raise ArchivePolicyError(
            "archive_too_large",
            f"member is {info.file_size} bytes; limit is {limits.max_member_bytes}",
            member=member,
            limit="max_member_bytes",
        )


def _validate_zip_read_sizes(info: zipfile.ZipInfo, member: str) -> None:
    if info.file_size > 0 and info.compress_size == 0:
        raise ArchivePolicyError(
            "archive_bomb_suspected",
            "non-empty member declares zero compressed bytes",
            member=member,
        )
    if info.compress_type == zipfile.ZIP_STORED and info.compress_size != info.file_size:
        raise ArchivePolicyError(
            "archive_member_corrupt",
            "stored member declares different compressed and uncompressed sizes",
            member=member,
        )
    if (
        info.file_size > BOMB_RATIO_MIN_UNCOMPRESSED_BYTES
        and info.file_size > info.compress_size * BOMB_RATIO_THRESHOLD
    ):
        raise ArchivePolicyError(
            "archive_bomb_suspected",
            f"compression ratio exceeds {BOMB_RATIO_THRESHOLD}:1",
            member=member,
        )


def _split_record_name(info: zipfile.ZipInfo) -> tuple[str, bool]:
    # orig_filename is the name as stored; zipfile's own ``filename`` has already
    # cut NUL bytes, rewritten os.sep and applied the 0x7075 field, which would
    # hide all three.
    raw_name = info.orig_filename
    if raw_name.endswith("/"):
        return raw_name[:-1], True
    return raw_name, False


def _validate_container(archive: zipfile.ZipFile, kind: str) -> tuple[str, ...]:
    """Apply the container rules to every record once per open archive; return file paths."""

    guard = _require_policy_archive(archive, kind)
    if guard.container_file_paths is not None:
        return guard.container_file_paths
    limits = archive_limits(kind)
    infos = archive.infolist()
    if len(infos) > limits.max_records:
        raise ArchivePolicyError(
            "archive_too_large",
            f"archive has more than {limits.max_records} central directory records",
            limit="max_records",
        )
    file_infos = [info for info in infos if not info.orig_filename.endswith("/")]
    if len(file_infos) > limits.max_entries:
        raise ArchivePolicyError(
            "archive_too_large",
            f"archive has more than {limits.max_entries} file members",
            limit="max_entries",
        )
    declared_total = sum(info.file_size for info in file_infos)
    if declared_total > limits.max_uncompressed_bytes:
        raise ArchivePolicyError(
            "archive_too_large",
            f"declared uncompressed total is {declared_total} bytes; limit is {limits.max_uncompressed_bytes}",
            limit="max_uncompressed_bytes",
        )

    seen: set[str] = set()
    file_paths: list[str] = []
    for info in infos:
        name, is_directory_entry = _split_record_name(info)
        _validate_member_structure(name)
        _validate_zip_container_flags(info, name)
        if not is_directory_entry:
            _validate_declared_member_size(info, name, limits)
        _validate_name_agreement(info, info.orig_filename, name)
        if info.orig_filename in seen:
            raise ArchivePolicyError("archive_member_duplicate", "entry name is repeated", member=name)
        seen.add(info.orig_filename)
        if not is_directory_entry:
            file_paths.append(name)
    guard.container_file_paths = tuple(file_paths)
    return guard.container_file_paths


def list_zip_file_paths(archive: zipfile.ZipFile, *, kind: str) -> tuple[str, ...]:
    """Apply the container rules to every record; return the file members' paths.

    The paths are in central-directory order and are not yet held to the member
    rules; use them to decide which members to select (``member_filter``).
    """

    return _validate_container(archive, kind)


def iter_zip_members(
    archive: zipfile.ZipFile,
    *,
    kind: str,
    member_filter: Callable[[str], bool] | None = None,
) -> Iterator[tuple[zipfile.ZipInfo, str]]:
    """Validate the archive, then yield ``(ZipInfo, validated_path)`` for selected file members.

    Every record gets the container rules. Records whose path (directory entries
    without the trailing ``/``) passes ``member_filter`` -- every record when it is
    ``None`` -- also get the member rules, and their file members are yielded.
    Unselected records are never yielded, so a caller never reads them. All
    validation happens before the first member is yielded, so a violation rejects
    the archive before any content is processed. ``archive`` must come from
    ``open_zip_archive`` with the same ``kind``.
    """

    _validate_container(archive, kind)
    collisions = _CollisionIndex()
    validated: list[tuple[zipfile.ZipInfo, str]] = []
    for info in archive.infolist():
        name, is_directory_entry = _split_record_name(info)
        if member_filter is not None and not member_filter(name):
            continue
        path = validate_member_name(name, utf8_flag=bool(info.flag_bits & ZIP_FLAG_UTF8_NAME))
        _validate_zip_entry_type(info, path, is_directory_entry=is_directory_entry)
        if is_directory_entry:
            collisions.add_explicit_directory(path)
            continue
        _validate_zip_read_sizes(info, path)
        collisions.add_file(path)
        validated.append((info, path))
    yield from validated


def read_member_streaming(archive: zipfile.ZipFile, info: zipfile.ZipInfo, *, max_bytes: int) -> bytes:
    """Read one member in chunks, never past ``max_bytes`` or its declared size.

    The declared size is checked against ``max_bytes`` before reading; while
    streaming, output beyond the declared size stops the read
    (``archive_bomb_suspected``), and a short stream or CRC mismatch is
    ``archive_member_corrupt``.
    """

    member = info.orig_filename
    if info.orig_filename.endswith("/"):
        raise ValueError("directory entries have no content")
    if max_bytes < 0:
        raise ValueError("max_bytes must not be negative")
    if info.file_size > max_bytes:
        raise ArchivePolicyError(
            "archive_too_large",
            f"member is {info.file_size} bytes; limit is {max_bytes}",
            member=member,
            limit="max_bytes",
        )
    buffer = bytearray()
    try:
        with archive.open(info) as handle:
            while True:
                chunk = handle.read(STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                buffer.extend(chunk)
                if len(buffer) > info.file_size:
                    raise ArchivePolicyError(
                        "archive_bomb_suspected",
                        "member expands beyond its declared size",
                        member=member,
                    )
    except ArchivePolicyError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, RuntimeError, NotImplementedError) as exc:
        raise ArchivePolicyError("archive_member_corrupt", f"member could not be read: {exc}", member=member) from exc
    if len(buffer) != info.file_size:
        raise ArchivePolicyError(
            "archive_member_corrupt",
            f"member is {len(buffer)} bytes but declares {info.file_size}",
            member=member,
        )
    return bytes(buffer)


# ---------------------------------------------------------------------------
# Directory form
# ---------------------------------------------------------------------------


def is_link_or_reparse_point(path_stat: os.stat_result) -> bool:
    """Return whether an ``lstat`` result is a symlink, junction or other reparse point."""

    if stat.S_ISLNK(path_stat.st_mode):
        return True
    file_attributes = getattr(path_stat, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(file_attributes & reparse_attribute)


def iter_directory_files(root: str | os.PathLike[str], *, kind: str) -> Iterator[tuple[Path, str]]:
    """Validate a directory tree, then yield ``(path, relative_posix_path)`` per file.

    Symlinks, junctions and reparse points are rejected (never followed), and so
    are regular files with more than one hard link (their content is shared with
    a path the containment check cannot see); every entry's real path must stay
    inside the root's real path; names follow the member rules; the kind's entry,
    member-size and total-size limits apply. Files are yielded in UTF-8 byte
    order of their relative paths.
    """

    limits = archive_limits(kind)
    root_path = Path(root)
    try:
        root_stat = os.lstat(root_path)
    except OSError as exc:
        raise ArchivePolicyError(
            "archive_invalid", f"package root cannot be read: {exc}", reason="root_unreadable"
        ) from exc
    if is_link_or_reparse_point(root_stat):
        raise ArchivePolicyError(
            "archive_invalid",
            "package root is a symlink, junction or reparse point",
            reason="root_is_link",
        )
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ArchivePolicyError("archive_invalid", "package root is not a directory", reason="root_not_directory")
    root_real = Path(os.path.realpath(root_path))

    collisions = _CollisionIndex()
    files: list[tuple[Path, str]] = []
    records = 0
    total_bytes = 0
    pending: list[tuple[Path, tuple[str, ...]]] = [(root_path, ())]
    while pending:
        directory, parts = pending.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            relative = "/".join(parts)
            raise ArchivePolicyError(
                "archive_invalid",
                f"directory cannot be listed: {exc}",
                reason="directory_unreadable",
                member=relative,
            ) from exc
        subdirectories: list[tuple[Path, tuple[str, ...]]] = []
        for entry in entries:
            entry_parts = (*parts, entry.name)
            relative = "/".join(entry_parts)
            try:
                # os.lstat, not DirEntry.stat: on Windows the latter reports st_nlink as 0.
                entry_stat = os.lstat(entry.path)
            except OSError as exc:
                raise ArchivePolicyError(
                    "archive_invalid",
                    f"entry cannot be read: {exc}",
                    reason="entry_unreadable",
                    member=relative,
                ) from exc
            if is_link_or_reparse_point(entry_stat):
                raise ArchivePolicyError(
                    "archive_member_symlink",
                    "symlinks, junctions and reparse points are not allowed",
                    member=relative,
                )
            validate_member_name(relative, utf8_flag=True)
            records += 1
            if records > limits.max_records:
                raise ArchivePolicyError(
                    "archive_too_large",
                    f"tree has more than {limits.max_records} entries",
                    limit="max_records",
                )
            entry_path = Path(entry.path)
            if not Path(os.path.realpath(entry_path)).is_relative_to(root_real):
                raise ArchivePolicyError(
                    "archive_member_outside_root",
                    "entry resolves outside the package root",
                    member=relative,
                )
            if stat.S_ISDIR(entry_stat.st_mode):
                collisions.add_explicit_directory(relative)
                subdirectories.append((entry_path, entry_parts))
                continue
            if not stat.S_ISREG(entry_stat.st_mode):
                raise ArchivePolicyError(
                    "archive_member_not_regular",
                    "special files are not allowed",
                    member=relative,
                )
            if entry_stat.st_nlink > 1:
                # A hard link shares content with a path that realpath containment
                # cannot see, possibly outside the root.
                raise ArchivePolicyError(
                    "archive_member_not_regular",
                    "hard-linked files are not allowed",
                    member=relative,
                    reason="hard_link",
                )
            if entry_stat.st_size > limits.max_member_bytes:
                raise ArchivePolicyError(
                    "archive_too_large",
                    f"file is {entry_stat.st_size} bytes; limit is {limits.max_member_bytes}",
                    member=relative,
                    limit="max_member_bytes",
                )
            total_bytes += entry_stat.st_size
            if total_bytes > limits.max_uncompressed_bytes:
                raise ArchivePolicyError(
                    "archive_too_large",
                    f"tree exceeds {limits.max_uncompressed_bytes} bytes",
                    limit="max_uncompressed_bytes",
                )
            collisions.add_file(relative)
            files.append((entry_path, relative))
            if len(files) > limits.max_entries:
                raise ArchivePolicyError(
                    "archive_too_large",
                    f"tree has more than {limits.max_entries} files",
                    limit="max_entries",
                )
        pending.extend(reversed(subdirectories))
    files.sort(key=lambda item: item[1].encode("utf-8"))
    yield from files


__all__ = [
    "ALLOWED_COMPRESSION_METHODS",
    "ARCHIVE_LIMITS",
    "ARCHIVE_POLICY_ERROR_CODES",
    "ArchiveLimits",
    "ArchivePolicyError",
    "BOMB_RATIO_MIN_UNCOMPRESSED_BYTES",
    "BOMB_RATIO_THRESHOLD",
    "MAX_RELATIVE_PATH_CHARS",
    "MAX_SEGMENT_UTF8_BYTES",
    "WINDOWS_RESERVED_DEVICE_NAMES",
    "ZIP_FLAG_UTF8_NAME",
    "alias_key",
    "archive_limits",
    "is_link_or_reparse_point",
    "iter_directory_files",
    "iter_zip_members",
    "list_zip_file_paths",
    "open_zip_archive",
    "read_member_streaming",
    "validate_member_name",
]
