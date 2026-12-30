"""Filesystem reading 공통 유틸."""

from __future__ import annotations

import base64
import codecs
import fnmatch
import inspect
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from kait_os_main.utils.text_truncation import (
    format_omitted_bytes_marker,
    join_text_head_tail_by_bytes,
    truncate_text_middle_by_bytes,
)

DEFAULT_BINARY_PREVIEW_BYTES = 512


async def read_limited_bytes(fs_obj: Any, path: Path, max_bytes: int) -> tuple[bytes, bool]:
    """Read up to max_bytes (+1 probe) without loading very large files entirely."""
    limit = max(1, int(max_bytes))
    if hasattr(fs_obj, "open_stream"):
        try:
            async with fs_obj.open_stream(path, mode="rb") as stream:
                chunk = await stream.read(limit + 1)
            return chunk[:limit], len(chunk) > limit
        except Exception:
            pass

    content = await fs_obj.read_bytes(path)
    return content[:limit], len(content) > limit


async def read_limited_head_tail_bytes(
    fs_obj: Any,
    path: Path,
    *,
    max_bytes: int,
    total_bytes: int,
    chunk_size: int = 65536,
) -> tuple[bytes, bytes, int]:
    """Read bounded head/tail byte windows without a head-only large-file cut."""

    limit = max(1, int(max_bytes))
    if total_bytes <= limit:
        raw = await fs_obj.read_bytes(path)
        return raw, b"", 0

    head_limit = max(1, limit // 2)
    tail_limit = max(1, limit - head_limit)
    omitted_bytes = max(0, int(total_bytes) - head_limit - tail_limit)

    if not hasattr(fs_obj, "open_stream"):
        raw = await fs_obj.read_bytes(path)
        return raw[:head_limit], raw[-tail_limit:] if tail_limit > 0 else b"", omitted_bytes

    async with fs_obj.open_stream(path, mode="rb") as stream:
        head = await stream.read(head_limit)
        if isinstance(head, str):
            head = head.encode()

        if hasattr(stream, "seek"):
            seek_result = stream.seek(max(0, int(total_bytes) - tail_limit))
            if inspect.isawaitable(seek_result):
                await seek_result
            tail = await stream.read(tail_limit)
            if isinstance(tail, str):
                tail = tail.encode()
            return bytes(head), bytes(tail), omitted_bytes

        tail_buffer = bytearray()
        while True:
            chunk = await stream.read(max(1024, int(chunk_size)))
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode()
            tail_buffer.extend(chunk)
            if len(tail_buffer) > tail_limit:
                del tail_buffer[: len(tail_buffer) - tail_limit]
        return bytes(head), bytes(tail_buffer), omitted_bytes


def normalize_text_newlines(text: str, normalize_newlines: bool) -> str:
    if not normalize_newlines:
        return text
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_text_prefix_with_boundary_trim(
    raw: bytes,
    *,
    encoding: str,
    max_trim: int = 8,
) -> tuple[str, int] | None:
    if not raw:
        return "", 0

    try:
        return raw.decode(encoding=encoding), len(raw)
    except UnicodeDecodeError as error:
        if error.reason not in {"unexpected end of data", "truncated data"}:
            return None

    upper = min(max_trim, len(raw) - 1)
    for trim in range(1, upper + 1):
        candidate = raw[:-trim]
        try:
            return candidate.decode(encoding=encoding), len(candidate)
        except UnicodeDecodeError as error:
            if error.reason not in {"unexpected end of data", "truncated data"}:
                return None
    return None


def decode_text_suffix_with_boundary_trim(
    raw: bytes,
    *,
    encoding: str,
    max_trim: int = 8,
) -> tuple[str, int] | None:
    if not raw:
        return "", 0

    try:
        return raw.decode(encoding=encoding), len(raw)
    except UnicodeDecodeError:
        pass

    upper = min(max_trim, len(raw) - 1)
    for trim in range(1, upper + 1):
        candidate = raw[trim:]
        try:
            return candidate.decode(encoding=encoding), len(candidate)
        except UnicodeDecodeError:
            continue
    return None


def trim_text_to_max_bytes(
    text: str,
    *,
    encoding: str,
    max_bytes: int,
) -> tuple[str, int, bool]:
    encoded = text.encode(encoding, errors="ignore")
    if len(encoded) <= max_bytes:
        return text, len(encoded), False

    return truncate_text_middle_by_bytes(text, max_bytes=max_bytes, encoding=encoding)


def build_text_preview_from_byte_windows(
    *,
    head_raw: bytes,
    tail_raw: bytes,
    omitted_bytes: int,
    encoding: str,
    max_bytes: int,
    normalize_newlines: bool,
) -> tuple[str, int] | None:
    head_decoded = decode_text_prefix_with_boundary_trim(head_raw, encoding=encoding)
    tail_decoded = decode_text_suffix_with_boundary_trim(tail_raw, encoding=encoding)
    if head_decoded is None or tail_decoded is None:
        return None

    head_text, _head_used = head_decoded
    tail_text, _tail_used = tail_decoded
    head_text = normalize_text_newlines(head_text, normalize_newlines)
    tail_text = normalize_text_newlines(tail_text, normalize_newlines)
    marker = f"\n{format_omitted_bytes_marker(omitted_bytes)}\n" if omitted_bytes > 0 else ""
    content, used_bytes = join_text_head_tail_by_bytes(
        head=head_text,
        tail=tail_text,
        marker=marker,
        max_bytes=max_bytes,
        encoding=encoding,
    )
    return content, used_bytes


def _extract_complete_lines(buffer: str) -> tuple[list[str], str]:
    lines: list[str] = []
    start = 0
    idx = 0
    length = len(buffer)

    while idx < length:
        char = buffer[idx]
        if char == "\n":
            lines.append(buffer[start : idx + 1])
            start = idx + 1
        elif char == "\r":
            if idx + 1 >= length:
                break
            if buffer[idx + 1] == "\n":
                lines.append(buffer[start : idx + 2])
                start = idx + 2
                idx += 1
            else:
                lines.append(buffer[start : idx + 1])
                start = idx + 1
        idx += 1

    return lines, buffer[start:]


async def iter_decoded_lines(
    fs_obj: Any,
    path: Path,
    *,
    encoding: str,
    normalize_newlines: bool,
    chunk_size: int = 65536,
) -> AsyncIterator[str]:
    if not hasattr(fs_obj, "open_stream"):
        content = await fs_obj.read_bytes(path)
        decoded = content.decode(encoding=encoding)
        for line in normalize_text_newlines(decoded, normalize_newlines).splitlines(True):
            yield line
        return

    decoder = codecs.getincrementaldecoder(encoding)()
    buffer = ""
    async with fs_obj.open_stream(path, mode="rb") as stream:
        while True:
            chunk = await stream.read(max(1024, int(chunk_size)))
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode(encoding)
            buffer += decoder.decode(chunk)
            lines, buffer = _extract_complete_lines(buffer)
            for line in lines:
                yield normalize_text_newlines(line, normalize_newlines)

        buffer += decoder.decode(b"", final=True)

    lines, buffer = _extract_complete_lines(buffer)
    for line in lines:
        yield normalize_text_newlines(line, normalize_newlines)
    if buffer:
        yield normalize_text_newlines(buffer, normalize_newlines)


def build_binary_preview_payload(
    raw: bytes,
    *,
    encoding: str = "hex",
    preview_bytes: int = DEFAULT_BINARY_PREVIEW_BYTES,
) -> dict[str, Any]:
    limit = max(1, int(preview_bytes))
    preview_raw = raw[:limit]
    omitted = len(raw) > len(preview_raw)

    if encoding == "base64":
        preview_content = base64.b64encode(preview_raw).decode("ascii")
    else:
        preview_content = preview_raw.hex()

    return {
        "content": preview_content,
        "preview_bytes": len(preview_raw),
        "total_bytes": len(raw),
        "content_omitted": omitted,
    }


def normalize_exclude_patterns(raw_patterns: Any) -> list[str]:
    if isinstance(raw_patterns, str):
        return [raw_patterns]
    if isinstance(raw_patterns, list):
        return [str(item) for item in raw_patterns if item is not None]
    return []


__all__ = [
    "build_binary_preview_payload",
    "build_text_preview_from_byte_windows",
    "DEFAULT_BINARY_PREVIEW_BYTES",
    "decode_text_prefix_with_boundary_trim",
    "decode_text_suffix_with_boundary_trim",
    "iter_decoded_lines",
    "normalize_exclude_patterns",
    "normalize_text_newlines",
    "read_limited_head_tail_bytes",
    "read_limited_bytes",
    "trim_text_to_max_bytes",
]
