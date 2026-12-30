"""Cross-call receipt fold state for prompt-budget trimming.

The prompt projection rebuilds message objects for every LLM call, so the
in-message ``budget_segment_trim`` level metadata never survives from one
iteration to the next. Without cross-call state, the segment trimmer re-derives
every fold from scratch each call, which has two costs:

- instability: the same historical segment can be assigned a *different*
  compression level (or a differently-worded receipt) on successive
  iterations, so the model's view of the same past mutates between calls;
- waste: every unchanged prefix segment is re-summarized and re-counted on
  every iteration of a recursion.

This registry pins the fold decision per durable message identity. The
contract it provides is **monotonic decay**: once a segment is folded at level
N with receipt text T, later iterations re-apply exactly (N, T) first and may
only fold *deeper*, never shallower and never with reshaped text — for as long
as the segment stays in the trim regime (over-budget prompts). Protected
segments (latest user intent, live tool chains, compaction markers) outrank
fold stability by design and are never restored from the registry.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ReceiptFoldEntry:
    kind: str
    level_index: int
    text: str


class ReceiptFoldState:
    """Bounded FIFO registry of fold decisions keyed by durable message identity."""

    _DEFAULT_MAX_ENTRIES = 4096
    _TEXT_IDENTITY_PREFIX_CHARS = 2048

    def __init__(self, *, max_entries: int = _DEFAULT_MAX_ENTRIES) -> None:
        self._max_entries = max(16, int(max_entries))
        self._entries: OrderedDict[str, ReceiptFoldEntry] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    @classmethod
    def identity_for(
        cls,
        *,
        kind: str,
        tool_call_id: str | None,
        original_text: str,
    ) -> str | None:
        """Durable identity for one history message.

        Tool rows and assistant tool-call anchors use their provider-unique
        call id. Plain text rows fall back to a content fingerprint of the
        ORIGINAL (unfolded) text — a fresh projection of the same source
        message reproduces the same fingerprint, while any content change
        (steering edit, different message) produces a new identity and is
        treated as new content. Identical texts sharing one identity is
        intended: identical content folding identically IS the stability
        contract.
        """
        normalized_kind = str(kind or "").strip()
        if not normalized_kind:
            return None
        normalized_call_id = str(tool_call_id or "").strip()
        if normalized_call_id:
            return f"{normalized_kind}:call:{normalized_call_id}"
        text = original_text or ""
        if not text.strip():
            return None
        fingerprint = hashlib.sha1(
            text[: cls._TEXT_IDENTITY_PREFIX_CHARS].encode("utf-8", errors="replace"),
            usedforsecurity=False,
        ).hexdigest()[:16]
        return f"{normalized_kind}:text:{fingerprint}:{len(text)}"

    def get(self, identity: str | None) -> ReceiptFoldEntry | None:
        if not identity:
            return None
        return self._entries.get(identity)

    def record(self, identity: str | None, *, kind: str, level_index: int, text: str) -> None:
        if not identity:
            return
        existing = self._entries.get(identity)
        if existing is not None and existing.level_index >= int(level_index):
            # Monotonic decay: never record a shallower fold over a deeper one.
            return
        if existing is None and len(self._entries) >= self._max_entries:
            self._entries.popitem(last=False)
        self._entries[identity] = ReceiptFoldEntry(
            kind=str(kind),
            level_index=int(level_index),
            text=str(text),
        )
        self._entries.move_to_end(identity)


__all__ = ["ReceiptFoldEntry", "ReceiptFoldState"]
