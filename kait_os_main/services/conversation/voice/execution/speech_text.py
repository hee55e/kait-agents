"""Speech-oriented text normalization for higher quality TTS output."""

from __future__ import annotations

import re

import regex as unicode_re

_MARKDOWN_LINK_RE = re.compile(r"(!)?\[([^\]]*)\]\(([^)]+)\)")
_FENCED_CODE_RE = re.compile(r"```(?:[\w.+-]+)?\s*(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_TABLE_DIVIDER_RE = re.compile(r"(?m)^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*$")
_LINE_PREFIX_RE = re.compile(r"(?m)^\s*(?:>+\s*|#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_EMPHASIS_RE = re.compile(r"(\*\*|__|~~|\*|_)")

_KEYCAP_EMOJI_RE = unicode_re.compile(r"[0-9#*]\ufe0f?\u20e3")
_EMOJI_CODEPOINT_RE = unicode_re.compile(
    r"[\p{Extended_Pictographic}\p{Regional_Indicator}\p{Emoji_Modifier}"
    r"\u200d\ufe0e\ufe0f\u20e3\U000E0020-\U000E007F]"
)


def _replace_markdown_link(match: re.Match[str]) -> str:
    is_image = bool(match.group(1))
    label = str(match.group(2) or "").strip()
    target = str(match.group(3) or "").strip()
    if is_image:
        return label or ""
    return label or target


def normalize_tts_spoken_text(text: str) -> str:
    """Normalize markdown-heavy assistant text into more speakable text.

    The transform is intentionally mild to improve spoken quality without drifting
    too far from the persisted assistant text used for playback/interruption UX.
    """

    raw = str(text or "")
    if not raw.strip():
        return ""

    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _FENCED_CODE_RE.sub(lambda m: f" {m.group(1).strip()} ", normalized)
    normalized = _INLINE_CODE_RE.sub(lambda m: m.group(1).strip(), normalized)
    normalized = _MARKDOWN_LINK_RE.sub(_replace_markdown_link, normalized)
    normalized = _TABLE_DIVIDER_RE.sub(" ", normalized)
    normalized = _LINE_PREFIX_RE.sub("", normalized)
    normalized = _HTML_TAG_RE.sub(" ", normalized)
    normalized = _EMPHASIS_RE.sub("", normalized)
    normalized = _KEYCAP_EMOJI_RE.sub(" ", normalized)
    normalized = _EMOJI_CODEPOINT_RE.sub(" ", normalized)
    normalized = normalized.replace("|", ", ")
    normalized = re.sub(r"\n{2,}", "\n", normalized)
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r" ?\n ?", " ", normalized)
    normalized = re.sub(r"\s+([,.;:!?])", r"\1", normalized)
    normalized = re.sub(r"\s{2,}", " ", normalized).strip()

    return normalized


__all__ = ["normalize_tts_spoken_text"]
