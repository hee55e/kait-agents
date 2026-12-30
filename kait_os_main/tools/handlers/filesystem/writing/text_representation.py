"""Helpers for preserving text file encoding and newline representation."""

from __future__ import annotations

import codecs
import locale
from dataclasses import dataclass

from ..reading.common import normalize_text_newlines

_BOM_ENCODINGS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
    (codecs.BOM_UTF8, "utf-8-sig"),
)


@dataclass(frozen=True)
class TextFileRepresentation:
    encoding: str
    newline: str
    original_text: str
    normalized_text: str


def _candidate_encodings(preferred_encoding: str | None) -> list[str]:
    candidates: list[str] = []
    normalized_preferred = str(preferred_encoding or "").strip()
    if normalized_preferred and normalized_preferred.lower() != "auto":
        candidates.append(normalized_preferred)

    locale_encoding = str(locale.getpreferredencoding(False) or "").strip()
    candidates.extend(["utf-8", locale_encoding, "cp949"])

    unique: list[str] = []
    for candidate in candidates:
        normalized = str(candidate or "").strip()
        if normalized and normalized not in unique:
            unique.append(normalized)
    return unique or ["utf-8"]


def resolve_text_file_encoding(raw: bytes, *, preferred_encoding: str | None = None) -> str:
    normalized_preferred = str(preferred_encoding or "").strip()
    if normalized_preferred and normalized_preferred.lower() != "auto":
        return normalized_preferred

    for bom, encoding in _BOM_ENCODINGS:
        if raw.startswith(bom):
            return encoding

    for candidate in _candidate_encodings(None):
        try:
            raw.decode(candidate, errors="strict")
            return candidate
        except (LookupError, UnicodeDecodeError):
            continue

    return "utf-8"


def detect_newline_style(text: str) -> str:
    crlf_count = text.count("\r\n")
    lf_count = text.count("\n") - crlf_count
    cr_count = text.count("\r") - crlf_count

    counts = {
        "\r\n": crlf_count,
        "\n": lf_count,
        "\r": cr_count,
    }
    max_count = max(counts.values(), default=0)
    if max_count <= 0:
        return "\n"

    top_styles = [style for style, count in counts.items() if count == max_count and count > 0]
    if len(top_styles) == 1:
        return top_styles[0]

    first_positions: dict[str, int] = {}
    for style in ("\r\n", "\n", "\r"):
        position = text.find(style)
        if position != -1:
            first_positions[style] = position
    return min(first_positions, key=first_positions.get) if first_positions else "\n"


def load_text_file_representation(raw: bytes, *, preferred_encoding: str | None = None) -> TextFileRepresentation:
    encoding = resolve_text_file_encoding(raw, preferred_encoding=preferred_encoding)
    try:
        original_text = raw.decode(encoding, errors="strict")
    except LookupError as exc:
        raise ValueError(f"Unknown encoding: {encoding}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"Failed to decode file using encoding '{encoding}'.") from exc

    return TextFileRepresentation(
        encoding=encoding,
        newline=detect_newline_style(original_text),
        original_text=original_text,
        normalized_text=normalize_text_newlines(original_text, True),
    )


def serialize_normalized_text(
    normalized_text: str,
    *,
    newline: str,
    encoding: str,
) -> bytes:
    if newline == "\r\n":
        serialized_text = normalized_text.replace("\n", "\r\n")
    elif newline == "\r":
        serialized_text = normalized_text.replace("\n", "\r")
    else:
        serialized_text = normalized_text
    return serialized_text.encode(encoding)


__all__ = [
    "TextFileRepresentation",
    "detect_newline_style",
    "load_text_file_representation",
    "resolve_text_file_encoding",
    "serialize_normalized_text",
]
