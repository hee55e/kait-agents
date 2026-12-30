"""
Input normalization helpers for terminal Enter/newline behavior and raw input payloads.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import sys
from typing import Any, Literal


_RAW_KEY_SEQUENCE_BY_NAME: dict[str, str] = {
    "enter": "\r",
    "return": "\r",
    "tab": "\t",
    "escape": "\x1b",
    "esc": "\x1b",
    "backspace": "\x7f",
    "bs": "\x7f",
    "delete": "\x1b[3~",
    "del": "\x1b[3~",
    "insert": "\x1b[2~",
    "ins": "\x1b[2~",
    "home": "\x1b[H",
    "end": "\x1b[F",
    "pageup": "\x1b[5~",
    "pgup": "\x1b[5~",
    "pagedown": "\x1b[6~",
    "pgdn": "\x1b[6~",
    "up": "\x1b[A",
    "down": "\x1b[B",
    "right": "\x1b[C",
    "left": "\x1b[D",
    "f1": "\x1bOP",
    "f2": "\x1bOQ",
    "f3": "\x1bOR",
    "f4": "\x1bOS",
    "f5": "\x1b[15~",
    "f6": "\x1b[17~",
    "f7": "\x1b[18~",
    "f8": "\x1b[19~",
    "f9": "\x1b[20~",
    "f10": "\x1b[21~",
    "f11": "\x1b[23~",
    "f12": "\x1b[24~",
}
_CTRL_KEY_SEQUENCE_BY_NAME: dict[str, str] = {
    "space": "\x00",
    "2": "\x00",
    "@": "\x00",
    "leftbracket": "\x1b",
    "[": "\x1b",
    "3": "\x1b",
    "backslash": "\x1c",
    "\\": "\x1c",
    "4": "\x1c",
    "rightbracket": "\x1d",
    "]": "\x1d",
    "5": "\x1d",
    "caret": "\x1e",
    "^": "\x1e",
    "6": "\x1e",
    "underscore": "\x1f",
    "_": "\x1f",
    "slash": "\x1f",
    "/": "\x1f",
    "questionmark": "\x1f",
    "?": "\x1f",
}
_HEX_PREFIX_RE = re.compile(r"(?i)\b0x")
_HEX_DIGITS_RE = re.compile(r"^[0-9a-fA-F]+$")


@dataclass(frozen=True)
class TerminalSendRequest:
    mode: Literal["text", "raw", "bytes"]
    text_payload: str | None = None
    bytes_payload: bytes | None = None
    input_echo_hint: str | None = None


def terminal_enter_sequence() -> str:
    """
    Return platform-appropriate Enter sequence for line-oriented terminal send.

    - Windows PTY line send: CR
    - Non-Windows PTY line send: LF is the canonical line terminator.
    """
    return "\r" if sys.platform == "win32" else "\n"


def append_terminal_enter(text: str, *, add_newline: bool) -> str:
    """
    Append Enter sequence when requested, avoiding duplicate trailing newlines.
    """
    if not add_newline:
        return text
    if text.endswith(("\r\n", "\n", "\r")):
        return text
    return f"{text}{terminal_enter_sequence()}"


def decode_terminal_hex_input(hex_input: str) -> bytes:
    """Decode a terminal hex payload, allowing optional whitespace and 0x prefixes."""
    text = str(hex_input or "").strip()
    if not text:
        raise ValueError("hex_input must be a non-empty string")

    compact = _HEX_PREFIX_RE.sub("", text)
    compact = re.sub(r"\s+", "", compact)
    if not compact:
        raise ValueError("hex_input must contain hexadecimal bytes")
    if not _HEX_DIGITS_RE.fullmatch(compact):
        raise ValueError("hex_input must contain only hexadecimal byte values")
    if len(compact) % 2 != 0:
        raise ValueError("hex_input must contain an even number of hexadecimal digits")
    return bytes.fromhex(compact)


def coerce_windows_terminal_text_from_bytes(payload: bytes) -> str:
    """
    Convert bytes to the safe subset supported by the Windows pywinpty string write path.

    The current backend accepts only str writes, so fail closed on bytes outside ASCII/control range.
    """
    if not isinstance(payload, (bytes, bytearray)):
        raise ValueError("payload must be bytes")
    raw = bytes(payload)
    unsupported = [f"0x{value:02x}" for value in raw if value > 0x7F]
    if unsupported:
        preview = ", ".join(unsupported[:8])
        if len(unsupported) > 8:
            preview += ", ..."
        raise ValueError(
            "Windows terminal hex_input currently supports only ASCII/control bytes representable via pywinpty str writes; "
            f"unsupported bytes: {preview}"
        )
    return raw.decode("ascii")


def normalize_terminal_send_request(
    *,
    has_input: bool,
    input_value: Any,
    has_hex_input: bool,
    hex_input_value: Any,
    raw_mode_value: Any = False,
    add_newline_value: Any = None,
) -> TerminalSendRequest:
    """Validate and normalize terminal send arguments for text/raw/hex modes."""
    if has_input and has_hex_input:
        if isinstance(hex_input_value, str) and not hex_input_value.strip():
            has_hex_input = False
            hex_input_value = None
        elif isinstance(input_value, str) and not input_value.strip():
            has_input = False
            input_value = None

    provided_count = int(has_input) + int(has_hex_input)
    if provided_count != 1:
        raise ValueError("send action requires exactly one of input or hex_input")
    if not isinstance(raw_mode_value, bool):
        raise ValueError("raw_mode must be a boolean")

    if has_input:
        if not isinstance(input_value, str):
            raise ValueError("input must be a string")
        if raw_mode_value:
            if add_newline_value is not None:
                raise ValueError("add_newline is only supported for text mode (input with raw_mode=false)")
            return TerminalSendRequest(mode="raw", text_payload=input_value)

        if add_newline_value is None:
            add_newline = True
        elif isinstance(add_newline_value, bool):
            add_newline = add_newline_value
        else:
            raise ValueError("add_newline must be a boolean")

        payload = append_terminal_enter(input_value, add_newline=add_newline)
        return TerminalSendRequest(
            mode="text",
            text_payload=payload,
            input_echo_hint=payload,
        )

    if raw_mode_value:
        raise ValueError("raw_mode applies only to input")
    if add_newline_value is not None:
        raise ValueError("add_newline is only supported for text mode (input with raw_mode=false)")
    if not isinstance(hex_input_value, str) or not hex_input_value.strip():
        raise ValueError("hex_input must be a non-empty string")
    return TerminalSendRequest(
        mode="bytes",
        bytes_payload=decode_terminal_hex_input(hex_input_value),
    )


def _normalize_terminal_key_name(key: str) -> str:
    normalized = str(key or "").strip().lower()
    if not normalized:
        return ""
    return normalized.replace("_", "").replace("-", "").replace(" ", "")


def resolve_terminal_key_input(key: str, *, repeat: int = 1) -> str:
    """
    Resolve a named keyboard key/chord into the raw PTY sequence.

    Supported examples:
    - enter, tab, esc, backspace
    - up, down, left, right, home, end, pageup, pagedown
    - f1..f12
    - ctrl+c, ctrl+d, ctrl+z, ctrl+l, ctrl+space, ctrl+[ , ctrl+]
    """
    if isinstance(repeat, bool) or not isinstance(repeat, int):
        raise ValueError("repeat must be an integer")
    if repeat < 1 or repeat > 1000:
        raise ValueError("repeat must be between 1 and 1000")

    normalized = _normalize_terminal_key_name(key)
    if not normalized:
        raise ValueError("key must be a non-empty string")

    sequence = _RAW_KEY_SEQUENCE_BY_NAME.get(normalized)
    if sequence is None and (normalized.startswith("ctrl+") or normalized.startswith("ctrl")):
        suffix = normalized[5:] if normalized.startswith("ctrl+") else normalized[4:]
        if len(suffix) == 1 and "a" <= suffix <= "z":
            sequence = chr(ord(suffix.upper()) - 64)
        else:
            sequence = _CTRL_KEY_SEQUENCE_BY_NAME.get(suffix)

    if sequence is None:
        supported = sorted({*(_RAW_KEY_SEQUENCE_BY_NAME.keys()), "ctrl+<letter>", "ctrl+space", "ctrl+[", "ctrl+]"})
        raise ValueError(
            "Unsupported key. Supported named keys include: " + ", ".join(supported)
        )

    return sequence * repeat
