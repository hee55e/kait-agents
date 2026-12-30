"""Single owner of KAIT content digest strings.

Every digest that KAIT stores, compares, or publishes for packages and other
content-addressed data uses one textual form: ``<algorithm>:<lowercase hex>``.
The only algorithm registered today is SHA-256, so the canonical form is
``sha256:<64 lowercase hex>`` (the OCI descriptor digest shape).

This module owns the digest grammar, the pydantic field type, and the byte/file
hash helpers. Canonical JSON hashing lives in
``kait_os_main.core.common.canonical_json`` and is built on these helpers.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Annotated, BinaryIO, NamedTuple

from pydantic import StringConstraints

DIGEST_ALGORITHMS: frozenset[str] = frozenset({"sha256"})
SHA256_DIGEST_PREFIX = "sha256:"
SHA256_DIGEST_PATTERN = r"^sha256:[a-f0-9]{64}$"
DEFAULT_FILE_CHUNK_BYTES = 1024 * 1024

_SHA256_DIGEST_RE = re.compile(r"sha256:[a-f0-9]{64}")

Sha256Digest = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_DIGEST_PATTERN),
]
"""Pydantic field type for a ``sha256:<64 lowercase hex>`` digest string."""


class ParsedDigest(NamedTuple):
    algorithm: str
    hex_value: str


def parse_digest(value: str) -> ParsedDigest:
    """Split a digest string, rejecting anything outside the registered grammar."""

    if not isinstance(value, str):
        raise TypeError(f"digest must be a string, not {type(value).__name__}")
    if _SHA256_DIGEST_RE.fullmatch(value) is None:
        raise ValueError("digest must match 'sha256:<64 lowercase hex>'")
    algorithm, hex_value = value.split(":", 1)
    return ParsedDigest(algorithm=algorithm, hex_value=hex_value)


def is_digest(value: object) -> bool:
    """Return whether ``value`` is a digest string in the registered grammar."""

    return isinstance(value, str) and _SHA256_DIGEST_RE.fullmatch(value) is not None


def digest_hex(value: str) -> str:
    """Return the bare hex part of a validated digest (for legacy bare-hex fields)."""

    return parse_digest(value).hex_value


def sha256_digest_of_bytes(data: bytes | bytearray | memoryview) -> str:
    """Return ``sha256:<hex>`` for an in-memory byte string."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"digest input must be bytes-like, not {type(data).__name__}")
    return SHA256_DIGEST_PREFIX + hashlib.sha256(data).hexdigest()


def sha256_digest_of_stream(stream: BinaryIO, *, chunk_size: int = DEFAULT_FILE_CHUNK_BYTES) -> str:
    """Return ``sha256:<hex>`` for a binary stream read to EOF in bounded chunks."""

    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    hasher = hashlib.sha256()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("digest streams must be opened in binary mode")
        hasher.update(chunk)
    return SHA256_DIGEST_PREFIX + hasher.hexdigest()


def sha256_digest_of_file(
    path: str | os.PathLike[str],
    *,
    chunk_size: int = DEFAULT_FILE_CHUNK_BYTES,
) -> str:
    """Return ``sha256:<hex>`` for a file, streamed so memory stays bounded."""

    with open(path, "rb") as handle:
        return sha256_digest_of_stream(handle, chunk_size=chunk_size)


__all__ = [
    "DEFAULT_FILE_CHUNK_BYTES",
    "DIGEST_ALGORITHMS",
    "ParsedDigest",
    "SHA256_DIGEST_PATTERN",
    "SHA256_DIGEST_PREFIX",
    "Sha256Digest",
    "digest_hex",
    "is_digest",
    "parse_digest",
    "sha256_digest_of_bytes",
    "sha256_digest_of_file",
    "sha256_digest_of_stream",
]
