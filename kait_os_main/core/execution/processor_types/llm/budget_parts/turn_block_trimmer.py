"""Turn-block history trimming strategy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class TurnBlockTrimResult:
    history_messages: list[Any]
    total_tokens: int
    dropped_blocks: int
    overdrop_tokens: int = 0
    stopped_reason: str = "unknown"


class TurnBlockHistoryTrimmer:
    """
    Trim history by dropping oldest turn blocks until budget fits.

    This preserves the existing deterministic fallback behavior and is intentionally
    simple so it can be composed with richer pre-trimmers.
    """

    def __init__(self, *, token_cache: Any, token_counter: Any):
        self._token_cache = token_cache
        self._token_counter = token_counter

    def trim(
        self,
        *,
        history_messages: list[Any],
        remaining_budget: int,
        max_overdrop_ratio: float = 0.35,
        max_overdrop_tokens: int = 32_000,
        allow_overdrop_when_no_alternative: bool = True,
    ) -> TurnBlockTrimResult:
        blocks = self._split_history_into_turn_blocks(history_messages)
        if not blocks:
            return TurnBlockTrimResult(history_messages=[], total_tokens=0, dropped_blocks=0, stopped_reason="no_blocks")

        block_tokens = [self._count_tokens(block) for block in blocks]
        kept = [True] * len(blocks)
        current_tokens = sum(block_tokens)
        dropped_blocks = 0

        if current_tokens <= remaining_budget:
            final_history = [message for block in blocks for message in block]
            return TurnBlockTrimResult(
                history_messages=final_history,
                total_tokens=current_tokens,
                dropped_blocks=0,
                stopped_reason="already_within_budget",
            )

        original_tokens = current_tokens
        target_drop = max(current_tokens - remaining_budget, 0)
        overdrop_limit = max(int(target_drop * max_overdrop_ratio), max_overdrop_tokens)
        preserve_latest_block = self._latest_block_starts_with_user(blocks)
        stopped_reason = "no_more_blocks"

        while current_tokens > remaining_budget:
            drop_idx = self._select_drop_block_index(
                kept=kept,
                block_tokens=block_tokens,
                current_tokens=current_tokens,
                remaining_budget=remaining_budget,
                overdrop_limit=overdrop_limit,
                preserve_latest_block=preserve_latest_block,
            )
            if drop_idx is None:
                if not allow_overdrop_when_no_alternative:
                    stopped_reason = "overdrop_guard_hold"
                    break
                drop_idx = self._oldest_kept_index(kept)
                if drop_idx is None:
                    break
                stopped_reason = "forced_oldest_drop_no_guarded_fit"
            else:
                stopped_reason = "within_budget"

            kept[drop_idx] = False
            dropped_blocks += 1
            current_tokens = max(current_tokens - block_tokens[drop_idx], 0)

        final_history: list[Any] = []
        for idx, block in enumerate(blocks):
            if kept[idx]:
                final_history.extend(block)

        final_tokens = self._count_tokens(final_history)
        overdrop_tokens = max(remaining_budget - final_tokens, 0) if dropped_blocks else 0
        if final_tokens > remaining_budget and stopped_reason == "within_budget":
            stopped_reason = "no_more_blocks"
        return TurnBlockTrimResult(
            history_messages=final_history,
            total_tokens=final_tokens,
            dropped_blocks=dropped_blocks,
            overdrop_tokens=overdrop_tokens,
            stopped_reason=stopped_reason,
        )

    def _select_drop_block_index(
        self,
        *,
        kept: list[bool],
        block_tokens: list[int],
        current_tokens: int,
        remaining_budget: int,
        overdrop_limit: int,
        preserve_latest_block: bool,
    ) -> int | None:
        """Select the oldest kept block unless that final drop would overdrop too far.

        The contract of this trimmer is chronological: stale turn blocks are
        discarded from the front until the history fits.  The overdrop guard is
        only a final-crossing guard; it must not skip old small blocks merely
        because one of them alone cannot make the total fit, otherwise a newer
        large block can be removed while stale context survives.
        """

        if not preserve_latest_block:
            for idx, is_kept in enumerate(kept):
                if not is_kept:
                    continue
                after_tokens = max(current_tokens - block_tokens[idx], 0)
                if after_tokens > remaining_budget:
                    continue
                overdrop = remaining_budget - after_tokens
                if overdrop <= overdrop_limit:
                    return idx
            return None

        idx = self._oldest_kept_index(kept)
        if idx is None:
            return None

        after_tokens = max(current_tokens - block_tokens[idx], 0)
        if after_tokens > remaining_budget:
            if self._is_only_latest_kept(kept, idx):
                return None
            return idx

        overdrop = remaining_budget - after_tokens
        if overdrop <= overdrop_limit:
            return idx
        return None

    @staticmethod
    def _oldest_kept_index(kept: list[bool]) -> int | None:
        for idx, is_kept in enumerate(kept):
            if is_kept:
                return idx
        return None

    def _is_only_latest_kept(self, kept: list[bool], idx: int) -> bool:
        return idx == len(kept) - 1 and sum(1 for is_kept in kept if is_kept) == 1

    def _latest_block_starts_with_user(self, blocks: list[list[Any]]) -> bool:
        return bool(blocks and blocks[-1] and self._message_role(blocks[-1][0]) == "user")

    def _split_history_into_turn_blocks(self, history_messages: list[Any]) -> list[list[Any]]:
        blocks: list[list[Any]] = []
        current_block: list[Any] = []
        seen_user = False

        for message in history_messages:
            role = self._message_role(message)
            if role == "user":
                if current_block:
                    blocks.append(current_block)
                current_block = [message]
                seen_user = True
                continue

            if not seen_user:
                blocks.append([message])
                continue

            if not current_block:
                current_block = [message]
            else:
                current_block.append(message)

        if current_block:
            blocks.append(current_block)
        return blocks

    def _count_tokens(self, messages: list[Any]) -> int:
        return int(self._token_cache.count_messages_tokens(messages, self._token_counter))

    @staticmethod
    def _message_role(message: Any) -> str:
        if hasattr(message, "role"):
            return str(getattr(message, "role") or "")
        if isinstance(message, dict):
            return str(message.get("role") or "")
        return ""
