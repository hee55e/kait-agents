"""Synchronize live transcript text with actual emitted audio progression."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TranscriptSyncUpdate:
    appended_text: str
    full_text: str
    changed: bool
    is_final: bool = False


class TranscriptSynchronizer:
    def __init__(self) -> None:
        self._full_text = ""

    def apply_text(self, text: str, *, is_final: bool = False) -> TranscriptSyncUpdate:
        normalized = str(text or "")
        if normalized == self._full_text:
            return TranscriptSyncUpdate("", self._full_text, False, is_final=is_final)

        appended = normalized
        if normalized.startswith(self._full_text):
            appended = normalized[len(self._full_text) :]

        self._full_text = normalized
        return TranscriptSyncUpdate(appended, self._full_text, True, is_final=is_final)

    def reset(self) -> None:
        """Start a fresh response.

        A long-lived realtime session carries many responses over one socket.
        Each response has its own transcript, so the previous response's text
        must not become the prefix of the next one - otherwise the second
        reply would be projected as the first reply plus the new words.
        """

        self._full_text = ""

    @property
    def full_text(self) -> str:
        return self._full_text


__all__ = ["TranscriptSynchronizer", "TranscriptSyncUpdate"]
