"""
ANSIParser - Parse ANSI escape sequences for different output modes.

Supports 4 modes:
- RAW: Pass through unchanged (client handles rendering)
- INTERPRETED: Parse into structured tokens (colors, cursor, etc.)
- PLAIN_TEXT: VT100 emulation + human-readable text projection
- SEMANTIC: Advanced mode for syntax highlighting
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import threading
from typing import Any

import pyte


class ANSIMode(str, Enum):
    """Terminal output rendering modes."""

    RAW = "raw"
    INTERPRETED = "interpreted"
    PLAIN_TEXT = "plain_text"
    SEMANTIC = "semantic"


@dataclass
class ANSIToken:
    """Parsed ANSI token for interpreted mode."""

    type: str  # "text", "sgr", "cursor", "clear", "other"
    content: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)


SGR_RESET = 0
SGR_BOLD = 1
SGR_DIM = 2
SGR_ITALIC = 3
SGR_UNDERLINE = 4
SGR_BLINK = 5
SGR_REVERSE = 7
SGR_HIDDEN = 8
SGR_STRIKETHROUGH = 9

SGR_FG_START = 30
SGR_FG_END = 37
SGR_BG_START = 40
SGR_BG_END = 47
SGR_FG_BRIGHT_START = 90
SGR_FG_BRIGHT_END = 97
SGR_BG_BRIGHT_START = 100
SGR_BG_BRIGHT_END = 107

COLOR_NAMES = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"]


@dataclass
class PlainTextRenderContext:
    """Stateful VT100 render context per terminal stream."""

    columns: int
    rows: int
    screen: pyte.Screen
    stream: pyte.ByteStream
    last_offset: int = 0
    last_snapshot: str = ""
    last_byte_was_cr: bool = False


class ANSIParser:
    """
    Parse ANSI output by combining VT100 emulation and lightweight tokenization.
    """

    def __init__(self):
        self._plain_columns = 240
        self._plain_rows = 200
        self._plain_contexts: dict[str, PlainTextRenderContext] = {}
        self._plain_contexts_lock = threading.Lock()

    def parse(
        self,
        data: bytes,
        mode: ANSIMode,
        *,
        context_key: str | None = None,
        columns: int | None = None,
        rows: int | None = None,
        offset: int | None = None,
    ) -> bytes | str | list[ANSIToken]:
        if mode == ANSIMode.RAW:
            return data

        if mode == ANSIMode.PLAIN_TEXT:
            if context_key:
                return self._to_plain_text_vt100_stateful_bytes(
                    data=data,
                    context_key=context_key,
                    columns=columns,
                    rows=rows,
                    offset=offset,
                )
            return self._to_plain_text_vt100_bytes(data)

        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            text = data.decode("latin-1", errors="replace")

        if mode == ANSIMode.INTERPRETED:
            return self._parse_to_tokens(text)
        if mode == ANSIMode.SEMANTIC:
            return self._parse_semantic(text)
        return data

    @classmethod
    def _is_csi_final_byte(cls, char: str) -> bool:
        code = ord(char)
        return 0x40 <= code <= 0x7E

    @classmethod
    def _consume_escape_sequence(cls, text: str, start: int) -> tuple[str, int]:
        if start + 1 >= len(text):
            return text[start], start + 1

        introducer = text[start + 1]

        if introducer == "[":
            idx = start + 2
            while idx < len(text):
                if cls._is_csi_final_byte(text[idx]):
                    idx += 1
                    break
                idx += 1
            return text[start:idx], idx

        if introducer == "]":
            idx = start + 2
            while idx < len(text):
                if text[idx] == "\x07":
                    idx += 1
                    break
                if text[idx] == "\x1b" and idx + 1 < len(text) and text[idx + 1] == "\\":
                    idx += 2
                    break
                idx += 1
            return text[start:idx], idx

        if introducer in "P^_X":
            idx = start + 2
            while idx < len(text):
                if text[idx] == "\x1b" and idx + 1 < len(text) and text[idx + 1] == "\\":
                    idx += 2
                    break
                idx += 1
            return text[start:idx], idx

        end = min(start + 2, len(text))
        return text[start:end], end

    @classmethod
    def _tokenize_vt100(cls, text: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        buffer: list[str] = []
        idx = 0

        while idx < len(text):
            char = text[idx]
            if char != "\x1b":
                buffer.append(char)
                idx += 1
                continue

            if buffer:
                tokens.append(("text", "".join(buffer)))
                buffer = []

            seq, next_idx = cls._consume_escape_sequence(text, idx)
            if next_idx <= idx:
                next_idx = idx + 1
            tokens.append(("escape", seq))
            idx = next_idx

        if buffer:
            tokens.append(("text", "".join(buffer)))

        return tokens

    @staticmethod
    def _trim_display_lines(lines: list[str]) -> list[str]:
        if not lines:
            return []
        normalized = [str(line).rstrip() for line in lines]

        start = 0
        while start < len(normalized) and not normalized[start].strip():
            start += 1

        end = len(normalized)
        while end > start and not normalized[end - 1].strip():
            end -= 1

        if start >= end:
            return []

        compact: list[str] = []
        blank_run = 0
        for line in normalized[start:end]:
            if line.strip():
                blank_run = 0
                compact.append(line)
                continue
            blank_run += 1
            if blank_run == 1:
                compact.append("")

        return compact

    @staticmethod
    def _normalize_geometry(value: int | None, default: int, minimum: int, maximum: int) -> int:
        if isinstance(value, bool):
            return default
        if not isinstance(value, int):
            return default
        if value < minimum:
            return minimum
        if value > maximum:
            return maximum
        return value

    def _new_plain_text_context(self, columns: int, rows: int) -> PlainTextRenderContext:
        screen = pyte.Screen(columns, rows)
        stream = pyte.ByteStream(screen)
        return PlainTextRenderContext(columns=columns, rows=rows, screen=screen, stream=stream)

    @staticmethod
    def _normalize_plain_text_line_feeds(data: bytes, *, previous_was_cr: bool = False) -> bytes:
        """Normalize lone LF into CRLF for plain-text projection consistency."""
        if b"\n" not in data:
            return data

        out = bytearray()
        prev_is_cr = previous_was_cr
        for byte in data:
            if byte == 0x0A and not prev_is_cr:
                out.append(0x0D)
            out.append(byte)
            prev_is_cr = byte == 0x0D
        return bytes(out)

    def clear_plain_text_state(self, context_key: str) -> None:
        key = str(context_key or "").strip()
        if not key:
            return
        with self._plain_contexts_lock:
            self._plain_contexts.pop(key, None)

    def clear_plain_text_state_by_prefix(self, prefix: str) -> None:
        base = str(prefix or "").strip()
        if not base:
            return
        with self._plain_contexts_lock:
            delete_keys = [key for key in self._plain_contexts.keys() if key.startswith(base)]
            for key in delete_keys:
                self._plain_contexts.pop(key, None)

    @staticmethod
    def _diff_plain_text(previous: str, current: str) -> str:
        if not current:
            return ""
        if not previous:
            return current
        if current == previous:
            return ""
        if current.startswith(previous):
            return current[len(previous) :]

        prev_lines = previous.splitlines()
        curr_lines = current.splitlines()
        limit = min(len(prev_lines), len(curr_lines))
        common = 0
        while common < limit and prev_lines[common] == curr_lines[common]:
            common += 1

        if common >= len(curr_lines):
            return ""

        tail = "\n".join(curr_lines[common:])
        if common > 0 and tail:
            return f"\n{tail}"
        return tail

    @staticmethod
    def _reflow_soft_wrapped_lines(lines: list[str], columns: int) -> list[str]:
        if not lines:
            return []
        reflowed: list[str] = []
        join_next = False
        safe_columns = max(1, int(columns or 0))

        for raw_line in lines:
            text = str(raw_line)
            visible = text.rstrip()
            if join_next and visible:
                if reflowed:
                    reflowed[-1] = f"{reflowed[-1]}{visible.lstrip()}"
                else:
                    reflowed.append(visible.lstrip())
            else:
                reflowed.append(visible)

            join_next = len(text) >= safe_columns and text[safe_columns - 1 : safe_columns].strip() != ""

        return reflowed

    def _screen_snapshot_text(self, screen: pyte.Screen) -> str:
        lines = self._trim_display_lines(
            self._reflow_soft_wrapped_lines(list(screen.display), int(getattr(screen, "columns", 0) or 0))
        )
        if not lines:
            return ""
        return "\n".join(lines)

    def _to_plain_text_vt100_bytes(self, data: bytes) -> str:
        """
        Render output through a VT100 emulator, then project visible buffer to text.
        """
        screen = pyte.Screen(self._plain_columns, self._plain_rows)
        stream = pyte.ByteStream(screen)
        stream.feed(self._normalize_plain_text_line_feeds(data))
        return self._screen_snapshot_text(screen)

    def _to_plain_text_vt100_stateful_bytes(
        self,
        *,
        data: bytes,
        context_key: str,
        columns: int | None,
        rows: int | None,
        offset: int | None,
    ) -> str:
        key = str(context_key).strip()
        if not key:
            return self._to_plain_text_vt100_bytes(data)

        cols = self._normalize_geometry(columns, self._plain_columns, 10, 500)
        rws = self._normalize_geometry(rows, self._plain_rows, 5, 300)

        with self._plain_contexts_lock:
            context = self._plain_contexts.get(key)
            geometry_changed = bool(context and (context.columns != cols or context.rows != rws))

            contiguous = True
            if context is not None and offset is not None:
                contiguous = offset == context.last_offset

            reset = context is None or geometry_changed or not contiguous
            if reset:
                context = self._new_plain_text_context(cols, rws)
                self._plain_contexts[key] = context

            previous_snapshot = context.last_snapshot
            if reset:
                previous_snapshot = ""

            normalized_data = self._normalize_plain_text_line_feeds(
                data,
                previous_was_cr=context.last_byte_was_cr,
            )
            context.stream.feed(normalized_data)
            current_snapshot = self._screen_snapshot_text(context.screen)
            context.last_byte_was_cr = bool(data and data[-1] == 0x0D)

            next_offset = context.last_offset + len(data)
            if offset is not None:
                next_offset = max(0, int(offset) + len(data))
            context.last_offset = next_offset
            context.last_snapshot = current_snapshot

        if reset:
            return current_snapshot
        return self._diff_plain_text(previous_snapshot, current_snapshot)

    @staticmethod
    def _extract_csi_parts(sequence: str) -> tuple[str, str]:
        if not sequence.startswith("\x1b[") or len(sequence) < 3:
            return "", ""
        return sequence[2:-1], sequence[-1]

    @staticmethod
    def _parse_sgr_codes(codes_str: str, style: dict[str, Any]) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        if not codes_str:
            style.clear()
            attrs["reset"] = True
            return attrs

        codes = [int(code) if code else 0 for code in codes_str.split(";")]
        idx = 0
        while idx < len(codes):
            code = codes[idx]

            if code == SGR_RESET:
                style.clear()
                attrs["reset"] = True
            elif code == SGR_BOLD:
                style["bold"] = True
                attrs["bold"] = True
            elif code == SGR_DIM:
                style["dim"] = True
                attrs["dim"] = True
            elif code == SGR_ITALIC:
                style["italic"] = True
                attrs["italic"] = True
            elif code == SGR_UNDERLINE:
                style["underline"] = True
                attrs["underline"] = True
            elif code == SGR_BLINK:
                style["blink"] = True
                attrs["blink"] = True
            elif code == SGR_REVERSE:
                style["reverse"] = True
                attrs["reverse"] = True
            elif code == SGR_HIDDEN:
                style["hidden"] = True
                attrs["hidden"] = True
            elif code == SGR_STRIKETHROUGH:
                style["strikethrough"] = True
                attrs["strikethrough"] = True
            elif SGR_FG_START <= code <= SGR_FG_END:
                color = COLOR_NAMES[code - SGR_FG_START]
                style["fg"] = color
                attrs["fg"] = color
            elif SGR_BG_START <= code <= SGR_BG_END:
                color = COLOR_NAMES[code - SGR_BG_START]
                style["bg"] = color
                attrs["bg"] = color
            elif SGR_FG_BRIGHT_START <= code <= SGR_FG_BRIGHT_END:
                color = f"bright_{COLOR_NAMES[code - SGR_FG_BRIGHT_START]}"
                style["fg"] = color
                attrs["fg"] = color
            elif SGR_BG_BRIGHT_START <= code <= SGR_BG_BRIGHT_END:
                color = f"bright_{COLOR_NAMES[code - SGR_BG_BRIGHT_START]}"
                style["bg"] = color
                attrs["bg"] = color
            elif code == 38 and idx + 2 < len(codes) and codes[idx + 1] == 5:
                value = codes[idx + 2]
                style["fg_256"] = value
                attrs["fg_256"] = value
                idx += 2
            elif code == 48 and idx + 2 < len(codes) and codes[idx + 1] == 5:
                value = codes[idx + 2]
                style["bg_256"] = value
                attrs["bg_256"] = value
                idx += 2
            elif code == 38 and idx + 4 < len(codes) and codes[idx + 1] == 2:
                rgb = (codes[idx + 2], codes[idx + 3], codes[idx + 4])
                style["fg_rgb"] = rgb
                attrs["fg_rgb"] = rgb
                idx += 4
            elif code == 48 and idx + 4 < len(codes) and codes[idx + 1] == 2:
                rgb = (codes[idx + 2], codes[idx + 3], codes[idx + 4])
                style["bg_rgb"] = rgb
                attrs["bg_rgb"] = rgb
                idx += 4

            idx += 1

        return attrs

    def _parse_to_tokens(self, text: str) -> list[ANSIToken]:
        style: dict[str, Any] = {}
        tokens: list[ANSIToken] = []

        for token_type, token_value in self._tokenize_vt100(text):
            if token_type == "text":
                if token_value:
                    tokens.append(ANSIToken(type="text", content=token_value, attributes=dict(style)))
                continue

            seq = token_value
            if seq.startswith("\x1b["):
                params, command = self._extract_csi_parts(seq)
                if command == "m":
                    attrs = self._parse_sgr_codes(params, style)
                    tokens.append(ANSIToken(type="sgr", content=seq, attributes=attrs))
                elif command in {"A", "B", "C", "D", "E", "F", "G", "H", "f"}:
                    tokens.append(ANSIToken(type="cursor", content=seq, attributes={"command": command, "params": params}))
                elif command in {"J", "K"}:
                    tokens.append(ANSIToken(type="clear", content=seq, attributes={"command": command, "params": params}))
                else:
                    tokens.append(ANSIToken(type="other", content=seq, attributes={"command": command, "params": params}))
            else:
                tokens.append(ANSIToken(type="other", content=seq))

        return tokens

    def _parse_semantic(self, text: str) -> list[ANSIToken]:
        tokens = self._parse_to_tokens(text)
        for token in tokens:
            if token.type != "text":
                continue
            content_lower = token.content.lower()
            if any(keyword in content_lower for keyword in ["error", "fail", "exception", "traceback"]):
                token.attributes["semantic"] = "error"
            elif any(keyword in content_lower for keyword in ["warn", "warning"]):
                token.attributes["semantic"] = "warning"
            elif any(keyword in content_lower for keyword in ["success", "ok", "passed", "done"]):
                token.attributes["semantic"] = "success"
            elif token.content.strip().startswith(("$", ">", "#", "%")):
                token.attributes["semantic"] = "prompt"
        return tokens

    def reset(self) -> None:
        return None

    def tokens_to_html(self, tokens: list[ANSIToken]) -> str:
        html_parts: list[str] = []

        for token in tokens:
            if token.type != "text":
                continue

            style_parts: list[str] = []
            classes: list[str] = []
            attrs = token.attributes

            if attrs.get("bold"):
                style_parts.append("font-weight:bold")
            if attrs.get("italic"):
                style_parts.append("font-style:italic")
            if attrs.get("underline"):
                style_parts.append("text-decoration:underline")
            if attrs.get("strikethrough"):
                style_parts.append("text-decoration:line-through")
            if attrs.get("dim"):
                style_parts.append("opacity:0.5")

            if "fg" in attrs:
                classes.append(f"ansi-{attrs['fg']}")
            if "bg" in attrs:
                classes.append(f"ansi-bg-{attrs['bg']}")
            if "fg_rgb" in attrs:
                red, green, blue = attrs["fg_rgb"]
                style_parts.append(f"color:rgb({red},{green},{blue})")
            if "bg_rgb" in attrs:
                red, green, blue = attrs["bg_rgb"]
                style_parts.append(f"background-color:rgb({red},{green},{blue})")

            if "semantic" in attrs:
                classes.append(f"semantic-{attrs['semantic']}")

            content = token.content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

            if style_parts or classes:
                class_attr = f' class="{" ".join(classes)}"' if classes else ""
                style_attr = f' style="{";".join(style_parts)}"' if style_parts else ""
                html_parts.append(f"<span{class_attr}{style_attr}>{content}</span>")
            else:
                html_parts.append(content)

        return "".join(html_parts)
