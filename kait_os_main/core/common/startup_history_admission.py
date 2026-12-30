from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.history_compaction import (
    extract_session_compaction_snapshot_id,
)
from kait_os_main.core.common.session_compaction_runtime import normalize_occurrence_expected_rows
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
)

if TYPE_CHECKING:
    from kait_os_main.core.common.message_token_cache import MessageTokenCache
    from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter
    from kait_os_main.schemas.message import Message


_OCCURRENCE_GROUP_KEY = "recursion_occurrence_group"
_OCCURRENCE_INDEX_KEY = "recursion_occurrence_index"
_OCCURRENCE_EXPECTED_ROWS_KEY = "recursion_occurrence_expected_rows"

logger = logging.getLogger(__name__)


class StartupHistoryAdmissionError(RuntimeError):
    """Startup history cannot be admitted without violating atomicity."""

    def __init__(
        self,
        reason: str,
        *,
        prompt_budget: int,
        required_tokens: int | None = None,
        block_tokens: int | None = None,
        occurrence_group: str | None = None,
    ) -> None:
        self.reason = reason
        self.prompt_budget = prompt_budget
        self.required_tokens = required_tokens
        self.block_tokens = block_tokens
        self.occurrence_group = occurrence_group
        details = [f"prompt_budget={prompt_budget}"]
        if required_tokens is not None:
            details.append(f"required_tokens={required_tokens}")
        if block_tokens is not None:
            details.append(f"block_tokens={block_tokens}")
        if occurrence_group:
            details.append(f"occurrence_group={occurrence_group}")
        super().__init__(f"{reason}: " + ", ".join(details))


@dataclass(frozen=True, slots=True)
class StartupHistoryAdmissionResult:
    messages: list["Message"]
    admitted_tokens: int
    original_tokens: int
    dropped_message_count: int
    dropped_block_count: int

    @property
    def trimmed(self) -> bool:
        return self.dropped_message_count > 0


@dataclass(frozen=True, slots=True)
class _HistoryBlock:
    messages: tuple["Message", ...]
    token_count: int
    occurrence_group: str | None = None
    admissible: bool = True
    rejection_reason: str | None = None


def _metadata(message: Any) -> dict[str, Any]:
    metadata = getattr(message, "metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def _role(message: Any) -> str:
    return str(getattr(message, "role", "") or "").strip().lower()


def _is_completed_summary(message: Any) -> bool:
    metadata = _metadata(message)
    return bool(
        has_compaction_summary_boundary(
            metadata=metadata,
            content=getattr(message, "content", None),
        )
        and extract_session_compaction_snapshot_id(metadata)
    )


def _normalize_occurrence_group(message: Any) -> str | None:
    group = str(_metadata(message).get(_OCCURRENCE_GROUP_KEY) or "").strip()
    return group or None


def _message_history_identity(message: Any) -> tuple[str, int] | None:
    metadata = _metadata(message)
    message_id = str(metadata.get("history_message_id") or "").strip()
    message_order = metadata.get("history_message_order")
    if (
        not message_id
        or not isinstance(message_order, int)
        or isinstance(message_order, bool)
    ):
        return None
    return message_id, message_order


def _has_occurrence_bookkeeping(message: Any) -> bool:
    """True when a row carries the durable occurrence bookkeeping this check needs."""

    metadata = _metadata(message)
    return (
        normalize_occurrence_expected_rows(metadata.get(_OCCURRENCE_EXPECTED_ROWS_KEY)) is not None
        and _message_history_identity(message) is not None
    )


def _validate_occurrence_block(
    block_messages: list["Message"],
    *,
    occurrence_group: str,
    prompt_budget: int,
) -> None:
    annotated_count = sum(1 for message in block_messages if _has_occurrence_bookkeeping(message))
    if annotated_count == 0:
        raise StartupHistoryAdmissionError(
            "startup_history_occurrence_unverified",
            prompt_budget=prompt_budget,
            occurrence_group=occurrence_group,
        )

    expected_rows: tuple[tuple[str, int], ...] | None = None
    indexed_messages: dict[int, tuple[str, int]] = {}
    for message in block_messages:
        metadata = _metadata(message)
        occurrence_index = metadata.get(_OCCURRENCE_INDEX_KEY)
        candidate_expected_rows = normalize_occurrence_expected_rows(
            metadata.get(_OCCURRENCE_EXPECTED_ROWS_KEY)
        )
        identity = _message_history_identity(message)
        if (
            not isinstance(occurrence_index, int)
            or isinstance(occurrence_index, bool)
            or occurrence_index < 0
            or candidate_expected_rows is None
            or identity is None
        ):
            raise StartupHistoryAdmissionError(
                "startup_history_occurrence_incomplete",
                prompt_budget=prompt_budget,
                occurrence_group=occurrence_group,
            )
        if expected_rows is None:
            expected_rows = candidate_expected_rows
        elif expected_rows != candidate_expected_rows:
            raise StartupHistoryAdmissionError(
                "startup_history_occurrence_incomplete",
                prompt_budget=prompt_budget,
                occurrence_group=occurrence_group,
            )
        if occurrence_index in indexed_messages:
            raise StartupHistoryAdmissionError(
                "startup_history_occurrence_incomplete",
                prompt_budget=prompt_budget,
                occurrence_group=occurrence_group,
            )
        indexed_messages[occurrence_index] = identity

    if expected_rows is None or len(block_messages) != len(expected_rows):
        raise StartupHistoryAdmissionError(
            "startup_history_occurrence_incomplete",
            prompt_budget=prompt_budget,
            occurrence_group=occurrence_group,
        )
    if set(indexed_messages) != set(range(len(expected_rows))):
        raise StartupHistoryAdmissionError(
            "startup_history_occurrence_incomplete",
            prompt_budget=prompt_budget,
            occurrence_group=occurrence_group,
        )
    if any(indexed_messages[index] != expected_rows[index] for index in range(len(expected_rows))):
        raise StartupHistoryAdmissionError(
            "startup_history_occurrence_incomplete",
            prompt_budget=prompt_budget,
            occurrence_group=occurrence_group,
        )


def _build_history_blocks(
    history_messages: list["Message"],
    *,
    prompt_budget: int,
    token_counter: "PromptTokenCounter",
    token_cache: "MessageTokenCache",
) -> list[_HistoryBlock]:
    blocks: list[tuple[list["Message"], str | None]] = []
    occurrence_block_indexes: dict[str, int] = {}

    for message in history_messages:
        occurrence_group = _normalize_occurrence_group(message)
        if occurrence_group:
            block_index = occurrence_block_indexes.get(occurrence_group)
            if block_index is None:
                block_index = len(blocks)
                occurrence_block_indexes[occurrence_group] = block_index
                blocks.append(([], occurrence_group))
            blocks[block_index][0].append(message)
            continue

        if _role(message) == "user" or not blocks or blocks[-1][1] is not None:
            blocks.append(([message], None))
        else:
            blocks[-1][0].append(message)

    result: list[_HistoryBlock] = []
    for block_messages, occurrence_group in blocks:
        rejection_reason: str | None = None
        if occurrence_group:
            try:
                _validate_occurrence_block(
                    block_messages,
                    occurrence_group=occurrence_group,
                    prompt_budget=prompt_budget,
                )
            except StartupHistoryAdmissionError as exc:
                rejection_reason = exc.reason
                logger.warning(
                    "[StartupHistoryAdmission] Dropping optional history from invalid occurrence boundary: "
                    "reason=%s occurrence_group=%s observed_rows=%s prompt_budget=%s",
                    exc.reason,
                    occurrence_group,
                    len(block_messages),
                    prompt_budget,
                )
        block_tokens = token_cache.count_messages_tokens(block_messages, token_counter)
        result.append(
            _HistoryBlock(
                messages=tuple(block_messages),
                token_count=int(block_tokens),
                occurrence_group=occurrence_group,
                admissible=rejection_reason is None,
                rejection_reason=rejection_reason,
            )
        )
    return result


def admit_startup_history_to_prompt_budget(
    messages: list["Message"],
    *,
    prompt_budget: int,
    token_counter: "PromptTokenCounter",
    token_cache: "MessageTokenCache",
) -> StartupHistoryAdmissionResult:
    """Admit startup history newest-first without slicing durable occurrences."""
    if not isinstance(prompt_budget, int) or prompt_budget <= 0:
        raise StartupHistoryAdmissionError(
            "startup_prompt_budget_unresolved",
            prompt_budget=int(prompt_budget or 0),
        )
    if not messages:
        return StartupHistoryAdmissionResult([], 0, 0, 0, 0)

    required_indexes: set[int] = set()
    if _role(messages[0]) == "system":
        required_indexes.add(0)
    summary_indexes = [
        index for index, message in enumerate(messages) if _is_completed_summary(message)
    ]
    latest_summary_index = summary_indexes[-1] if summary_indexes else None
    if latest_summary_index is not None:
        required_indexes.add(latest_summary_index)
    current_user_index = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if _role(messages[index]) == "user" and not _is_completed_summary(messages[index])
        ),
        None,
    )
    if current_user_index is not None:
        required_indexes.add(current_user_index)

    required_messages = [message for index, message in enumerate(messages) if index in required_indexes]
    required_tokens = int(token_cache.count_messages_tokens(required_messages, token_counter))
    original_tokens = int(token_cache.count_messages_tokens(messages, token_counter))
    if required_tokens > prompt_budget:
        raise StartupHistoryAdmissionError(
            "startup_required_messages_exceed_prompt_budget",
            prompt_budget=prompt_budget,
            required_tokens=required_tokens,
        )

    history_messages = [
        message
        for index, message in enumerate(messages)
        if index not in required_indexes
        and (latest_summary_index is None or index > latest_summary_index)
    ]
    blocks = _build_history_blocks(
        history_messages,
        prompt_budget=prompt_budget,
        token_counter=token_counter,
        token_cache=token_cache,
    )

    remaining_budget = prompt_budget - required_tokens
    admitted_block_ids: set[int] = set()
    admitted_block_tokens = 0
    for block_index in range(len(blocks) - 1, -1, -1):
        block = blocks[block_index]
        if not block.admissible:
            # Invalid optional history is a durable-data repair signal, not a reason
            # to abort the current owner turn. Keep the newest already-admitted
            # suffix and drop this block together with every older block.
            break
        if block.token_count <= remaining_budget - admitted_block_tokens:
            admitted_block_ids.add(block_index)
            admitted_block_tokens += block.token_count
            continue
        # Optional startup history is admitted as one contiguous newest suffix.
        # A non-fitting block is dropped atomically together with every older
        # block; required system/summary/current-user messages remain sufficient
        # to continue without slicing a durable turn or recursion occurrence.
        break

    admitted_history_ids = {
        id(message)
        for index, block in enumerate(blocks)
        if index in admitted_block_ids
        for message in block.messages
    }
    admitted_messages = [
        message
        for index, message in enumerate(messages)
        if index in required_indexes or id(message) in admitted_history_ids
    ]
    dropped_message_count = len(messages) - len(admitted_messages)
    dropped_block_count = len(blocks) - len(admitted_block_ids)
    return StartupHistoryAdmissionResult(
        messages=admitted_messages,
        admitted_tokens=required_tokens + admitted_block_tokens,
        original_tokens=original_tokens,
        dropped_message_count=dropped_message_count,
        dropped_block_count=dropped_block_count,
    )


__all__ = [
    "StartupHistoryAdmissionError",
    "StartupHistoryAdmissionResult",
    "admit_startup_history_to_prompt_budget",
]
