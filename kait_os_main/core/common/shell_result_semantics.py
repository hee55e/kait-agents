from __future__ import annotations

import base64
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kait_os_main.core.common.image_media_type import (
    detect_image_media_type_from_base64,
    normalize_image_data_url,
    parse_base64_data_url,
)
from kait_os_main.core.common.shell_stderr_semantics import stderr_blocks_neutral_exit

_IMAGE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".tif",
    ".tiff",
    ".svg",
}
_GREP_FAMILY = {"grep", "rg", "ag", "ack"}
_POWERSHELL_BOUNDED_PIPELINE_RE = re.compile(
    r"(?is)\|\s*(?:select-object|select)\b[^|;\r\n]*\s-first\b"
)
_POWERSHELL_BROKEN_PIPE_EXIT_CODES = frozenset({-1, 0xFFFFFFFF})
_NEUTRAL_TREAT_AS = "neutral"
_DATA_URL_IMAGE_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/_=-]+")
_ITERM2_INLINE_IMAGE_RE = re.compile(
    r"\x1b\]1337;File=(?P<metadata>[^\x07\x1b]*?):(?P<payload>[A-Za-z0-9+/=\s]+)(?:\x07|\x1b\\)",
    re.DOTALL,
)
_KITTY_GRAPHICS_RE = re.compile(
    r"\x1b_G(?P<control>[^;\x1b]*);(?P<payload>[A-Za-z0-9+/=\s]+)\x1b\\",
    re.DOTALL,
)
_BASE64_IMAGE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9+/_=-])(?P<payload>[A-Za-z0-9+/_-]{64,}={0,2})(?![A-Za-z0-9+/_=-])"
)
SHELL_ACTIVE_STATUS_VALUES = ("pending", "running")
SHELL_FINAL_STATUS_VALUES = ("done", "failed", "timeout", "terminated", "lost", "not_found")
SHELL_TOOL_ERROR_STATUS_VALUES = ("error",)
SHELL_RESULT_STATUS_VALUES = (
    *SHELL_ACTIVE_STATUS_VALUES,
    *SHELL_FINAL_STATUS_VALUES,
    *SHELL_TOOL_ERROR_STATUS_VALUES,
)
SHELL_FINAL_STATUS_SET = frozenset(SHELL_FINAL_STATUS_VALUES)
SHELL_RESULT_STATUS_SET = frozenset(SHELL_RESULT_STATUS_VALUES)
# A parent's explicit declaration that a background command outcome is already
# owned — reported as integrated, or replaced by later work. The declaration
# rides on the observation call that carried it and retires the pending wake
# while the terminal fact stays in the journal for audit and dependent
# continuations.
SHELL_SETTLE_OUTCOME_VALUES = ("integrated", "superseded")
SHELL_SETTLE_OUTCOME_SET = frozenset(SHELL_SETTLE_OUTCOME_VALUES)


@dataclass(frozen=True)
class ShellSemanticExitInfo:
    kind: str
    treat_as: str
    interpretation: str
    use_done_status: bool = True
    command_success: bool = True

    def as_output_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "treat_as": self.treat_as,
            "interpretation": self.interpretation,
        }


@dataclass(frozen=True)
class ShellVisualOutputInfo:
    output_type: str
    final_output: list[dict[str, Any]]
    image_detected: bool
    image_media_type: str
    image_source: str
    stdout_summary: str
    terminal_image: dict[str, Any] | None = None


def _normalized_platform(platform: str | None) -> str:
    return str(platform or "").strip().lower()


def _estimate_base64_decoded_size(payload: str) -> int:
    compact = "".join(str(payload or "").split())
    if not compact:
        return 0
    padding = compact.count("=")
    return max(0, (len(compact) * 3) // 4 - padding)


def _detect_image_media_type_from_bytes(data: bytes) -> str | None:
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if data.startswith(b"II*\x00") or data.startswith(b"MM\x00*"):
        return "image/tiff"
    try:
        text = data.decode("utf-8", errors="ignore").lstrip()
    except Exception:
        return None
    if text.startswith("<svg") or (text.startswith("<?xml") and "<svg" in text):
        return "image/svg+xml"
    return None


def _build_data_url(media_type: str, data: bytes) -> str:
    return f"data:{media_type};base64,{base64.b64encode(data).decode('utf-8')}"


def _decode_base64_payload(payload: str | None) -> bytes | None:
    compact = "".join(str(payload or "").split())
    if not compact:
        return None
    padded = compact + ("=" * ((4 - len(compact) % 4) % 4))
    try:
        return base64.b64decode(padded, validate=False)
    except Exception:
        try:
            return base64.urlsafe_b64decode(padded)
        except Exception:
            return None


def _parse_svg_dimension(value: str | None) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", value)
    if not match:
        return None
    try:
        parsed = float(match.group(1))
    except ValueError:
        return None
    if parsed <= 0:
        return None
    return int(round(parsed))


def _image_dimensions_from_svg_text(text: str) -> tuple[int, int] | None:
    width_match = re.search(r"\bwidth\s*=\s*['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
    height_match = re.search(r"\bheight\s*=\s*['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
    width = _parse_svg_dimension(width_match.group(1) if width_match else None)
    height = _parse_svg_dimension(height_match.group(1) if height_match else None)
    if width and height:
        return width, height
    viewbox_match = re.search(r"\bviewBox\s*=\s*['\"]\s*[-0-9.]+\s+[-0-9.]+\s+([0-9.]+)\s+([0-9.]+)", text, re.IGNORECASE)
    if viewbox_match:
        width = _parse_svg_dimension(viewbox_match.group(1))
        height = _parse_svg_dimension(viewbox_match.group(2))
        if width and height:
            return width, height
    return None


def _image_dimensions_from_bytes(data: bytes | None, media_type: str | None = None) -> tuple[int, int] | None:
    if not data:
        return None
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return (width, height) if width > 0 and height > 0 else None
    if len(data) >= 10 and (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        width = int.from_bytes(data[6:8], "little")
        height = int.from_bytes(data[8:10], "little")
        return (width, height) if width > 0 and height > 0 else None
    if len(data) >= 26 and data.startswith(b"BM"):
        width = abs(int.from_bytes(data[18:22], "little", signed=True))
        height = abs(int.from_bytes(data[22:26], "little", signed=True))
        return (width, height) if width > 0 and height > 0 else None
    if len(data) >= 30 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            width = int.from_bytes(data[24:27] + b"\x00", "little") + 1
            height = int.from_bytes(data[27:30] + b"\x00", "little") + 1
            return (width, height) if width > 0 and height > 0 else None
        if len(data) >= 30 and data[12:16] == b"VP8 ":
            width = int.from_bytes(data[26:28], "little") & 0x3FFF
            height = int.from_bytes(data[28:30], "little") & 0x3FFF
            return (width, height) if width > 0 and height > 0 else None
        if len(data) >= 25 and data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return (width, height) if width > 0 and height > 0 else None
    if data.startswith(b"\xff\xd8\xff"):
        index = 2
        sof_markers = {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            while index < len(data) and data[index] == 0xFF:
                index += 1
            if index >= len(data):
                break
            marker = data[index]
            index += 1
            if marker in {0xD8, 0xD9}:
                continue
            if marker == 0xDA or index + 2 > len(data):
                break
            length = int.from_bytes(data[index : index + 2], "big")
            if length < 2 or index + length > len(data):
                break
            if marker in sof_markers and length >= 7:
                height = int.from_bytes(data[index + 3 : index + 5], "big")
                width = int.from_bytes(data[index + 5 : index + 7], "big")
                return (width, height) if width > 0 and height > 0 else None
            index += length
    if media_type == "image/svg+xml" or data.lstrip().startswith((b"<svg", b"<?xml")):
        try:
            return _image_dimensions_from_svg_text(data.decode("utf-8", errors="ignore"))
        except Exception:
            return None
    return None


def _terminal_protocols_for_image_source(source: str) -> list[dict[str, Any]]:
    protocols: list[dict[str, Any]] = []
    normalized = str(source or "").strip().lower()
    if normalized == "stdout_kitty_graphics":
        protocols.append({"name": "kitty", "transport": "terminal_image_protocol"})
    if normalized == "stdout_iterm2_inline_image":
        protocols.append({"name": "iterm2", "transport": "terminal_image_protocol"})
    protocols.append({"name": "html_img", "transport": "browser_viewport"})
    return protocols


def _build_terminal_image_payload(
    *,
    data_url: str,
    media_type: str,
    source: str,
    data: bytes | None = None,
) -> dict[str, Any]:
    dimensions = _image_dimensions_from_bytes(data, media_type=media_type)
    payload: dict[str, Any] = {
        "type": "shell_image",
        "image_url": {"url": data_url, "detail": "auto"},
        "media_type": media_type,
        "source": source,
        "protocols": _terminal_protocols_for_image_source(source),
        "resize_operation": "resizeShellImageOutput",
        "viewport_resize": {
            "operation": "resizeShellImageOutput",
            "unit": "px",
            "preserve_aspect_ratio": True,
        },
    }
    if dimensions:
        payload["intrinsic_width_px"] = dimensions[0]
        payload["intrinsic_height_px"] = dimensions[1]
    return payload


def _build_visual_image_info(
    *,
    data_url: str,
    media_type: str,
    source: str,
    stdout_summary: str,
    data: bytes | None = None,
) -> ShellVisualOutputInfo:
    return ShellVisualOutputInfo(
        output_type="image",
        final_output=_build_image_parts(data_url=data_url, media_type=media_type),
        image_detected=True,
        image_media_type=media_type,
        image_source=source,
        stdout_summary=stdout_summary,
        terminal_image=_build_terminal_image_payload(
            data_url=data_url,
            media_type=media_type,
            source=source,
            data=data,
        ),
    )


def _last_command_segment(command_text: str, *, posix: bool) -> str:
    """Return the last simple command of a compound command line.

    Both POSIX shells and PowerShell report the exit status of the *last*
    command in a ``;`` / ``&&`` / ``||`` / ``|`` / newline sequence, so the
    exit code has to be interpreted against that command, not the first one.
    Separators inside single or double quotes are literal and never split.
    """
    segments: list[str] = []
    buffer: list[str] = []
    quote: str | None = None
    index = 0
    length = len(command_text)
    while index < length:
        char = command_text[index]
        if quote is not None:
            buffer.append(char)
            if posix and quote == '"' and char == "\\" and index + 1 < length:
                buffer.append(command_text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            buffer.append(char)
            index += 1
            continue
        if posix and char == "\\" and index + 1 < length:
            buffer.append(char)
            buffer.append(command_text[index + 1])
            index += 2
            continue
        if command_text.startswith(("&&", "||"), index):
            segments.append("".join(buffer))
            buffer = []
            index += 2
            continue
        if char in ("|", ";", "\n"):
            segments.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    segments.append("".join(buffer))
    for segment in reversed(segments):
        if segment.strip():
            return segment.strip()
    return command_text.strip()


def _tokenize_command(command_text: str | None, *, platform: str | None) -> list[str] | None:
    text = str(command_text or "").strip()
    if not text:
        return None
    posix = _normalized_platform(platform) != "win32"
    try:
        return shlex.split(_last_command_segment(text, posix=posix), posix=posix)
    except Exception:
        return None


def _command_basename(token: str | None) -> str:
    if not isinstance(token, str) or not token.strip():
        return ""
    cleaned = token.strip().strip('"').strip("'")
    return os.path.basename(cleaned).lower()


def interpret_shell_exit(
    *,
    command_text: str | None,
    exit_code: int | None,
    platform: str | None = None,
    stderr_text: str | bytes | None = None,
) -> ShellSemanticExitInfo | None:
    if not isinstance(exit_code, int) or isinstance(exit_code, bool) or exit_code == 0:
        return None
    if stderr_blocks_neutral_exit(stderr_text):
        return None

    argv = _tokenize_command(command_text, platform=platform)
    if not argv:
        return None

    base = _command_basename(argv[0])
    normalized_platform = _normalized_platform(platform)

    if (
        normalized_platform == "win32"
        and exit_code in _POWERSHELL_BROKEN_PIPE_EXIT_CODES
        and _POWERSHELL_BOUNDED_PIPELINE_RE.search(str(command_text or ""))
    ):
        return ShellSemanticExitInfo(
            kind="bounded_pipeline_complete",
            treat_as=_NEUTRAL_TREAT_AS,
            interpretation=(
                "PowerShell Select-Object -First completed the requested bounded output; "
                "the upstream native broken-pipe exit is treated as successful."
            ),
        )

    if exit_code == 1 and base in _GREP_FAMILY:
        return ShellSemanticExitInfo(
            kind="no_matches",
            treat_as=_NEUTRAL_TREAT_AS,
            interpretation=f"{base} returned exit code 1, which means no matches were found.",
        )

    if exit_code == 1 and base == "findstr":
        return ShellSemanticExitInfo(
            kind="no_matches",
            treat_as=_NEUTRAL_TREAT_AS,
            interpretation="findstr returned exit code 1, which means no matches were found.",
        )

    if exit_code == 1 and normalized_platform == "win32" and base == "find":
        return ShellSemanticExitInfo(
            kind="no_matches",
            treat_as=_NEUTRAL_TREAT_AS,
            interpretation="find returned exit code 1, which means no matches were found.",
        )

    if exit_code == 1 and base in {"diff", "cmp"}:
        return ShellSemanticExitInfo(
            kind="files_differ",
            treat_as=_NEUTRAL_TREAT_AS,
            interpretation=f"{base} returned exit code 1, which means differences were found.",
        )

    if exit_code == 1 and base == "git" and len(argv) >= 2:
        subcommand = argv[1].lower()
        if subcommand == "diff":
            return ShellSemanticExitInfo(
                kind="files_differ",
                treat_as=_NEUTRAL_TREAT_AS,
                interpretation="git diff returned exit code 1, which means differences were found.",
            )
        if subcommand == "grep":
            # A prior command may have failed silently. Only standalone grep proves a miss.
            text = str(command_text or "").strip()
            if _last_command_segment(text, posix=normalized_platform != "win32") != text:
                return None
            return ShellSemanticExitInfo(
                kind="no_matches",
                treat_as=_NEUTRAL_TREAT_AS,
                interpretation="git grep returned exit code 1, which means no matches were found.",
            )

    return None


def derive_shell_terminal_status(
    *,
    exit_code: int | None,
    command_text: str | None,
    platform: str | None = None,
    stderr_text: str | bytes | None = None,
    terminated_by_user: bool = False,
    timed_out: bool = False,
) -> str:
    if timed_out:
        return "timeout"
    if terminated_by_user:
        return "terminated"
    semantic_exit = interpret_shell_exit(
        command_text=command_text,
        exit_code=exit_code,
        platform=platform,
        stderr_text=stderr_text,
    )
    if semantic_exit is not None and semantic_exit.use_done_status:
        return "done"
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        return "failed"
    return "done"


def resolve_shell_command_success(
    *,
    status: str,
    exit_code: int | None,
    command_text: str | None,
    platform: str | None = None,
    stderr_text: str | bytes | None = None,
    terminated_by_user: bool = False,
) -> bool:
    normalized = str(status or "").strip().lower()
    if normalized in {"error", "not_found", "timeout", "lost"}:
        return False
    if normalized in {"running", "pending"}:
        return False
    if normalized == "terminated":
        return False

    semantic_exit = interpret_shell_exit(
        command_text=command_text,
        exit_code=exit_code,
        platform=platform,
        stderr_text=stderr_text,
    )
    if semantic_exit is not None and semantic_exit.command_success:
        return True

    if normalized in {"failed", "done", "completed", "ok", "success"}:
        if terminated_by_user:
            return False
        if isinstance(exit_code, int) and not isinstance(exit_code, bool):
            return exit_code == 0
        return True
    return True


def _single_line_candidate(stdout_text: str | None) -> str | None:
    if not isinstance(stdout_text, str):
        return None
    stripped = stdout_text.strip()
    if not stripped:
        return None
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    return lines[0]


def _extract_first_image_data_url(stdout_text: str | None) -> str | None:
    if not isinstance(stdout_text, str) or "data:image/" not in stdout_text:
        return None
    candidate = _single_line_candidate(stdout_text)
    if candidate is None:
        return None
    match = _DATA_URL_IMAGE_RE.search(candidate)
    if not match:
        return None
    return match.group(0)


def _visual_info_from_terminal_base64_payload(
    *,
    payload: str | None,
    source: str,
    stdout_summary: str,
    max_bytes: int,
) -> ShellVisualOutputInfo | None:
    if not isinstance(payload, str) or not payload.strip():
        return None
    if _estimate_base64_decoded_size(payload) > max_bytes:
        return None
    data = _decode_base64_payload(payload)
    if not data or len(data) > max_bytes:
        return None
    media_type = _detect_image_media_type_from_bytes(data)
    if not media_type:
        return None
    return _build_visual_image_info(
        data_url=_build_data_url(media_type, data),
        media_type=media_type,
        source=source,
        stdout_summary=stdout_summary,
        data=data,
    )


def _extract_first_iterm2_inline_image(stdout_text: str | None, *, max_bytes: int) -> ShellVisualOutputInfo | None:
    if not isinstance(stdout_text, str) or "\x1b]1337;File=" not in stdout_text:
        return None
    for match in _ITERM2_INLINE_IMAGE_RE.finditer(stdout_text):
        visual_info = _visual_info_from_terminal_base64_payload(
            payload=match.group("payload"),
            source="stdout_iterm2_inline_image",
            stdout_summary="[Image output detected in stdout via iTerm2 inline image protocol]",
            max_bytes=max_bytes,
        )
        if visual_info is not None:
            return visual_info
    return None


def _extract_first_kitty_graphics_image(stdout_text: str | None, *, max_bytes: int) -> ShellVisualOutputInfo | None:
    if not isinstance(stdout_text, str) or "\x1b_G" not in stdout_text:
        return None
    for match in _KITTY_GRAPHICS_RE.finditer(stdout_text):
        control = str(match.group("control") or "")
        # Kitty supports chunked transfers with m=1; a single partial chunk is
        # intentionally not rendered as a complete image.  Complete one-frame
        # payloads and final chunks (or payloads with no m flag) are safe to lift.
        if re.search(r"(?:^|,)m=1(?:,|$)", control):
            continue
        visual_info = _visual_info_from_terminal_base64_payload(
            payload=match.group("payload"),
            source="stdout_kitty_graphics",
            stdout_summary="[Image output detected in stdout via Kitty graphics protocol]",
            max_bytes=max_bytes,
        )
        if visual_info is not None:
            return visual_info
    return None


def _extract_first_image_base64_token(stdout_text: str | None, *, max_bytes: int) -> tuple[str, str] | None:
    if not isinstance(stdout_text, str):
        return None
    candidate = _single_line_candidate(stdout_text)
    if candidate is None:
        return None
    match = _BASE64_IMAGE_TOKEN_RE.fullmatch(candidate)
    if not match:
        return None
    payload = match.group("payload")
    if _estimate_base64_decoded_size(payload) > max_bytes:
        return None
    media_type = detect_image_media_type_from_base64(payload)
    if media_type:
        return payload, media_type
    return None


def _resolve_image_path(candidate: str, *, effective_cwd: str | None) -> Path | None:
    text = str(candidate or "").strip().strip('"').strip("'")
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute() and effective_cwd:
        path = Path(effective_cwd) / path
    try:
        resolved = path.expanduser().resolve()
    except Exception:
        return None
    if not resolved.exists() or not resolved.is_file():
        return None
    return resolved


# Vector documents are displayable but never provider pixels. Advertising one as
# an image_url makes the compaction resolver raise summary_image_resolution_failed,
# which kills the whole turn with zero output instead of showing the file.
_VECTOR_IMAGE_MEDIA_TYPES = frozenset({"image/svg+xml"})


def _build_image_parts(*, data_url: str, media_type: str) -> list[dict[str, Any]]:
    normalized_media_type = str(media_type or "").strip().lower()
    if normalized_media_type in _VECTOR_IMAGE_MEDIA_TYPES:
        location = "inline vector payload" if data_url.startswith("data:") else data_url
        return [
            {
                "type": "text",
                "text": (
                    f"[Vector image output ({normalized_media_type}) is not a raster "
                    f"vision input and was not sent to the model. Source: {location}]"
                ),
            }
        ]
    return [
        {
            "type": "image_url",
            "image_url": {"url": data_url, "detail": "auto"},
            "mime_type": media_type,
        }
    ]


def _visual_info_from_image_path(image_path: Path, *, max_bytes: int) -> ShellVisualOutputInfo | None:
    if image_path.suffix.lower() not in _IMAGE_SUFFIXES:
        return None
    try:
        file_size = image_path.stat().st_size
    except OSError:
        return None
    if file_size <= 0 or file_size > max_bytes:
        return None
    try:
        data = image_path.read_bytes()
    except OSError:
        return None
    media_type = _detect_image_media_type_from_bytes(data)
    if media_type is None:
        return None
    return ShellVisualOutputInfo(
        output_type="image",
        final_output=_build_image_parts(data_url=_build_data_url(media_type, data), media_type=media_type),
        image_detected=True,
        image_media_type=media_type,
        image_source="stdout_path",
        stdout_summary=f"[Image file output detected: {image_path}]",
    )


def detect_shell_visual_output(
    *,
    stdout_bytes: bytes | None,
    stdout_text: str | None,
    effective_cwd: str | None = None,
    max_bytes: int = 5 * 1024 * 1024,
) -> ShellVisualOutputInfo | None:
    raw_bytes = stdout_bytes or b""
    if raw_bytes and len(raw_bytes) <= max_bytes:
        media_type = _detect_image_media_type_from_bytes(raw_bytes)
        if media_type:
            return ShellVisualOutputInfo(
                output_type="image",
                final_output=_build_image_parts(data_url=_build_data_url(media_type, raw_bytes), media_type=media_type),
                image_detected=True,
                image_media_type=media_type,
                image_source="stdout_binary",
                stdout_summary=f"[Image output detected in stdout as {media_type}]",
            )

    terminal_protocol_info = _extract_first_iterm2_inline_image(stdout_text, max_bytes=max_bytes)
    if terminal_protocol_info is not None:
        return terminal_protocol_info

    terminal_protocol_info = _extract_first_kitty_graphics_image(stdout_text, max_bytes=max_bytes)
    if terminal_protocol_info is not None:
        return terminal_protocol_info

    embedded_data_url = _extract_first_image_data_url(stdout_text)
    if embedded_data_url:
        declared_mime, payload = parse_base64_data_url(embedded_data_url)
        _ = declared_mime
        if payload and _estimate_base64_decoded_size(payload) <= max_bytes:
            normalized_url, media_type, data = normalize_image_data_url(embedded_data_url)
            if media_type:
                return _build_visual_image_info(
                    data_url=normalized_url,
                    media_type=media_type,
                    source="stdout_data_url",
                    stdout_summary=f"[Image output detected in stdout as {media_type} data URL]",
                    data=data,
                )

    embedded_base64 = _extract_first_image_base64_token(stdout_text, max_bytes=max_bytes)
    if embedded_base64:
        base64_payload, media_type = embedded_base64
        data_url = f"data:{media_type};base64,{''.join(base64_payload.split())}"
        normalized_url, normalized_media_type, _ = normalize_image_data_url(data_url)
        return ShellVisualOutputInfo(
            output_type="image",
            final_output=_build_image_parts(data_url=normalized_url, media_type=normalized_media_type or media_type),
            image_detected=True,
            image_media_type=normalized_media_type or media_type,
            image_source="stdout_base64",
            stdout_summary=f"[Image output detected in stdout as {normalized_media_type or media_type} base64]",
        )

    single_line = _single_line_candidate(stdout_text)
    if single_line:
        image_path = _resolve_image_path(single_line, effective_cwd=effective_cwd)
        if image_path is not None:
            visual_info = _visual_info_from_image_path(image_path, max_bytes=max_bytes)
            if visual_info is not None:
                return visual_info

    # Avoid interpreting arbitrary command output (for example `git status`) as an
    # image merely because one token happens to be an existing image path.  Image
    # path lifting is only safe when stdout itself is a single path-like value.
    return None
