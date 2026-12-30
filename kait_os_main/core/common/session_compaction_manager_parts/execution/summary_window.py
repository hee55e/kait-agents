"""Summary window selection: tool-call id bookkeeping, refresh windows, prompt budgets, and idle-compaction limits."""

# quality-gate: allow-any because=pure relocation from core/common/session_compaction_manager.py (2026-09-03); the compaction payload boundary is untyped upstream

from __future__ import annotations

import logging
from collections import deque
from typing import Any

from kait_os_main.core.common.request_analytics import is_conversation_turn_metadata
from kait_os_main.core.common.session_compaction_context import resolve_canonical_model_history_limit
from kait_os_main.core.common.session_compaction_runtime import (
    extract_history_order_from_prompt_message,
    is_compaction_summary_prompt_message,
    serialize_compaction_role,
)
from kait_os_main.core.common.tool_turn_repair import ToolCallSignature, tool_call_semantic_signature
from kait_os_main.schemas.board import BoardProjectionDescriptor
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)


def _media_kinds(part: dict[str, Any]) -> set[str]:
    kind = str(part.get('type') or '').lower()
    mime = str(part.get('mime_type') or part.get('media_type') or '').lower().partition('/')[0]
    if kind in ('image', 'image_url', 'input_image') or mime == 'image':
        return {'image'}
    if kind in ('audio', 'audio_url', 'input_audio') or mime == 'audio':
        return {'audio'}
    if kind in ('video', 'video_url', 'input_video', 'input_video_reference') or mime == 'video':
        return {'video'}
    return {'file'} if kind in ('file', 'input_file', 'inline_data') else set()


def _unique_call_id(row: dict[str, Any]) -> str | None:
    values = [row[k] for k in ('id', 'tool_call_id', 'tool_use_id') if row.get(k) is not None]
    if not values or any(not isinstance(v, str) or not v or v.strip() != v or v != values[0] for v in values):
        return None
    return values[0]


def _closed_batches(rows: list[dict[str, Any]], seen: set[str]) -> bool:
    """Only exact, independently closed tool batches may become summary material."""
    pending: dict[str, ToolCallSignature] = {}
    for row in rows:
        if not isinstance(row, dict):
            return False
        meta = row.get('metadata') or row.get('message_metadata') or {}
        if not isinstance(meta, dict) or any(meta.get(k) for k in (
            'synthetic_tool_call_repair', 'synthetic_tool_result', 'tool_call_id_repaired',
        )):
            return False
        role = serialize_compaction_role(row.get('role'))
        if role == 'tool':
            key = _unique_call_id(row)
            if key is None or key not in pending or row.get('name') not in (None, '', pending[key][1]):
                return False
            if isinstance(row.get('content'), list) and any(
                isinstance(p, dict) and 'video_window' in p for p in row['content']
            ) and pending[key][1] != 'assets':
                return False
            del pending[key]
            continue
        if pending:
            return False
        if role != 'assistant':
            continue
        calls = row.get('tool_calls') or []
        if not isinstance(calls, list):
            return False
        parts = row.get('content')
        inline = [p for p in parts if isinstance(p, dict) and p.get('type') == 'tool_use'] if isinstance(parts, list) else []
        for carrier in (calls, inline):
            batch: dict[str, ToolCallSignature] = {}
            for call in carrier:
                if not isinstance(call, dict):
                    return False
                key = _unique_call_id(call)
                signature = tool_call_semantic_signature(call)
                if (not key or key in seen or key in batch or not signature or signature[0] != key
                        or call.get('name') not in (None, signature[1])):
                    return False
                for field in ('arguments', 'args', 'input'):
                    if field in call and tool_call_semantic_signature({
                        'id': key, 'name': signature[1], 'arguments': call[field],
                    }) != signature:
                        return False
                batch[key] = signature
            if pending and batch and tuple(pending.values()) != tuple(batch.values()):
                return False
            pending.update(batch)
        seen.update(pending)
    return not pending


class SummaryWindowMixin:
    @classmethod
    def _request_byte_summary_window(cls, history: list[Message]) -> list[Message]:
        """Bound a byte-only cut on the complete logical projection, not DB position.

        Keep the latest real input, latest observation of each kind, originals
        and entire call/occurrence groups. Only already ordered history may be
        folded; live inputs must not move when adoption stamps their identities.
        """
        from kait_os_main.core.common.handlers.multimodal_parts.execution.video import (
            MAX_REPLAY_VIDEO_SELECTIONS, video_window_modalities,
        )

        rows = [{'role': m.role, 'content': m.content, 'tool_calls': m.tool_calls, 'metadata': m.metadata,
                 'name': m.name, 'tool_call_id': m.tool_call_id} for m in history]
        seen: set[str] = set()
        selections: deque[int] = deque(maxlen=MAX_REPLAY_VIDEO_SELECTIONS)
        if len({id(m) for m in history}) != len(history) or not _closed_batches(rows, seen):
            return []
        end = len(history) - 1
        first_in_group: dict[str, int] = {}
        latest: dict[tuple[str, str], int] = {}
        owner = first_owner = None
        last_order = -1
        for i, message in enumerate(history):
            meta = message.metadata or {}
            if is_compaction_summary_prompt_message(message):
                if i:
                    return []
                last_order = cls._resolve_compaction_actual_order_from_boundary(message)
                continue
            if message.role == 'system' or (message.role == 'user' and meta.get('source')
                    and meta.get('request_source') and cls._resolve_canonical_request_source(meta) is None):
                return []
            group = str(meta.get('recursion_occurrence_group') or '').strip()
            if group:
                first_in_group.setdefault(group, i)
            order = extract_history_order_from_prompt_message(message)
            if order is None:
                end = min(end, i)
            elif order <= last_order:
                return []
            else:
                last_order = order
            if (message.role == 'user' and not meta.get('runtime_internal')
                    and cls._resolve_canonical_request_source(meta) not in {'worker_fact', 'trigger'}
                    and not cls._is_runtime_internal_message(message)
                    and (is_conversation_turn_metadata(meta) or cls._is_owner_steering_prompt_metadata(meta))):
                if first_owner is None:
                    first_owner = i
                owner = i
            transcript = meta.get('canonical_turn_transcript') or []
            if not isinstance(transcript, list) or not _closed_batches(transcript, seen):
                return []
            for row in (rows[i], *transcript):
                role = serialize_compaction_role(row.get('role'))
                if row is not rows[i] and (role not in ('assistant', 'tool')
                        or (row.get('metadata') or {}).get('canonical_turn_transcript')):
                    # An embedded input is not an independently ordered boundary.
                    end = min(end, i)
                selected = False
                content = row.get('content')
                for part in content if isinstance(content, list) else ():
                    if not isinstance(part, dict):
                        continue
                    if 'video_window' in part:
                        window = part['video_window']
                        modes = video_window_modalities(window.get('request')) if isinstance(window, dict) else ()
                        if not modes or role != 'tool' or window.get('detail') == 'original':
                            end = min(end, i)
                        # A clip cannot supersede a separate image or audio file.
                        for mode in modes:
                            latest[role, 'window:' + mode] = i
                        selected = True
                        continue
                    kinds = _media_kinds(part)
                    image = part.get('image_url')
                    if (part.get('detail') == 'original' or isinstance(image, dict) and image.get('detail') == 'original'
                            or i == first_owner and 'image' in kinds):
                        end = min(end, i)
                    for kind in kinds:
                        latest[role, kind] = i
                if selected:
                    selections.append(i)  # The decoder counts tool rows, not URLs or individual parts.
        if selections:
            end = min(end, selections[0])
        if owner is not None:
            end = min(end, owner)
        if latest:
            end = min(end, *latest.values())
        # The selector checks every shorter endpoint against the *unsliced*
        # history too. A tool result can never be first in the protected tail.
        i = len(history)
        while i > max(end, 0):
            i -= 1
            group = str((history[i].metadata or {}).get('recursion_occurrence_group') or '').strip()
            end = min(end, first_in_group.get(group, i))
            if history[i].role == 'tool':
                end = min(end, i - 1)
        return history[:max(end, 0)]

    @staticmethod
    def _resolve_compaction_actual_order_from_boundary(message: Message) -> int:
        cutoff = (message.metadata or {}).get('session_compaction_cutoff_order')
        if type(cutoff) is not int or cutoff < 0:
            raise ValueError('Active summary lacks a logical cutoff')
        return cutoff

    @staticmethod
    def _extract_board_projection_descriptors(
        candidate_items: list[dict[str, Any]],
    ) -> tuple[BoardProjectionDescriptor, ...]:
        """Validate and digest-dedupe send-time Board descriptor segments.

        Board descriptors remain transient compaction output. They are never
        copied into summary text or preserved_state.
        """

        descriptors: list[BoardProjectionDescriptor] = []
        seen_digests: set[str] = set()
        for item in candidate_items:
            metadata = item.get("metadata")
            if not isinstance(metadata, dict):
                continue
            segments = metadata.get("user_input_segments")
            if not isinstance(segments, list):
                continue
            for segment in segments:
                if not isinstance(segment, dict):
                    continue
                if str(segment.get("type") or "").strip() != "board_projection_descriptor":
                    continue
                content = segment.get("content")
                if not isinstance(content, dict):
                    continue
                try:
                    descriptor = BoardProjectionDescriptor.model_validate(content)
                except Exception as exc:
                    logger.warning(
                        "[SessionCompaction] Ignoring invalid Board projection descriptor: %s",
                        exc,
                    )
                    continue
                digest = descriptor.descriptor_digest
                if digest in seen_digests:
                    continue
                seen_digests.add(digest)
                descriptors.append(descriptor)
        return tuple(descriptors)

    @staticmethod
    def _latest_active_summary_index(history_window: list[Message]) -> int:
        latest_index = -1
        for idx, message in enumerate(history_window):
            if is_compaction_summary_prompt_message(message):
                latest_index = idx
        return latest_index

    @staticmethod
    def _resolve_compaction_actual_order(
        message: Message,
        fallback_cutoff_order: int | None = None,
    ) -> int | None:
        actual_order = extract_history_order_from_prompt_message(message)
        if isinstance(actual_order, int):
            return actual_order
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return fallback_cutoff_order
        cutoff_order = metadata.get("session_compaction_cutoff_order")
        if isinstance(cutoff_order, bool):
            return fallback_cutoff_order
        if isinstance(cutoff_order, int):
            return cutoff_order
        try:
            return int(cutoff_order)
        except (TypeError, ValueError):
            return fallback_cutoff_order

    @staticmethod
    def _normalize_tool_call_id(value: Any) -> str:
        return str(value or "").strip()

    @classmethod
    def _extract_prompt_tool_call_ids(cls, message: Message) -> set[str]:
        tool_call_ids: set[str] = set()
        metadata = getattr(message, "metadata", None)
        if isinstance(metadata, dict):
            canonical_turn_transcript = metadata.get("canonical_turn_transcript")
            if isinstance(canonical_turn_transcript, list):
                pending_ids: set[str] = set()
                for item in canonical_turn_transcript:
                    if not isinstance(item, dict):
                        continue
                    role = serialize_compaction_role(item.get("role"))
                    if role == "assistant":
                        for tool_call_id in cls._extract_canonical_assistant_tool_call_ids(item):
                            pending_ids.add(tool_call_id)
                        continue
                    if role != "tool":
                        continue
                    tool_call_id = cls._normalize_tool_call_id(
                        item.get("tool_call_id")
                        or item.get("tool_use_id")
                        or item.get("id")
                    )
                    pending_ids.discard(tool_call_id)
                tool_call_ids.update(pending_ids)

        raw_tool_calls = getattr(message, "tool_calls", None)
        if isinstance(raw_tool_calls, list):
            for tool_call in raw_tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                tool_call_id = cls._normalize_tool_call_id(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                )
                if tool_call_id:
                    tool_call_ids.add(tool_call_id)

        content = getattr(message, "content", None)
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if str(part.get("type") or "").strip().lower() != "tool_use":
                    continue
                tool_call_id = cls._normalize_tool_call_id(
                    part.get("id")
                    or part.get("tool_call_id")
                    or part.get("tool_use_id")
                )
                if tool_call_id:
                    tool_call_ids.add(tool_call_id)
        return tool_call_ids

    @classmethod
    def _extract_canonical_assistant_tool_call_ids(cls, item: dict[str, Any]) -> set[str]:
        tool_call_ids: set[str] = set()
        raw_tool_calls = item.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            for tool_call in raw_tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                tool_call_id = cls._normalize_tool_call_id(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                )
                if tool_call_id:
                    tool_call_ids.add(tool_call_id)

        content = item.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if str(part.get("type") or "").strip().lower() != "tool_use":
                    continue
                tool_call_id = cls._normalize_tool_call_id(
                    part.get("id")
                    or part.get("tool_call_id")
                    or part.get("tool_use_id")
                )
                if tool_call_id:
                    tool_call_ids.add(tool_call_id)
        return tool_call_ids

    @classmethod
    def _resolve_closed_active_summary_refresh_window(
        cls,
        refresh_window: list[Message],
    ) -> tuple[list[Message], list[str]]:
        safe_count = 0
        pending_tool_call_ids: set[str] = set()
        pending_start_index: int | None = None

        for idx, message in enumerate(refresh_window):
            role = serialize_compaction_role(getattr(message, "role", None))
            if pending_tool_call_ids and role != "tool":
                return list(refresh_window[: pending_start_index or 0]), sorted(pending_tool_call_ids)

            if role == "assistant":
                tool_call_ids = cls._extract_prompt_tool_call_ids(message)
                if tool_call_ids:
                    pending_tool_call_ids.update(tool_call_ids)
                    pending_start_index = idx
                    continue
                safe_count = idx + 1
                continue

            if role == "tool":
                tool_call_id = cls._normalize_tool_call_id(getattr(message, "tool_call_id", None))
                if pending_tool_call_ids:
                    pending_tool_call_ids.discard(tool_call_id)
                    if not pending_tool_call_ids:
                        pending_start_index = None
                        safe_count = idx + 1
                else:
                    safe_count = idx + 1
                continue

            safe_count = idx + 1

        if pending_tool_call_ids:
            return list(refresh_window[: pending_start_index or 0]), sorted(pending_tool_call_ids)
        return list(refresh_window[:safe_count]), []

    @staticmethod
    def _message_from_compaction_candidate(item: dict[str, Any]) -> Message:
        source_message = item.get("message")
        if isinstance(source_message, Message):
            return source_message
        return Message(
            role=serialize_compaction_role(item.get("role")),
            content=item.get("content"),
            tool_calls=item.get("tool_calls"),
            tool_call_id=item.get("tool_call_id"),
            name=item.get("name"),
            metadata=dict(item.get("metadata") or {}),
            is_error=bool(item.get("is_error", False)),
        )

    @classmethod
    def _compute_target_prompt_budget(
        cls,
        *,
        ratio: float,
        provider_limit: int | None,
        prompt_budget: int | None,
    ) -> int | None:
        target_prompt_budget: int | None = None
        if isinstance(provider_limit, int) and provider_limit > 0:
            target_prompt_budget = max(int(provider_limit * ratio), 1)
        elif isinstance(prompt_budget, int) and prompt_budget > 0:
            target_prompt_budget = prompt_budget
        if (
            isinstance(target_prompt_budget, int)
            and isinstance(prompt_budget, int)
            and prompt_budget > 0
        ):
            target_prompt_budget = min(target_prompt_budget, prompt_budget)
        return target_prompt_budget

    @staticmethod
    def _resolve_idle_compaction_model_name(processor_config: dict[str, Any] | None) -> str:
        config = processor_config if isinstance(processor_config, dict) else {}
        llm_provider = config.get("llm_provider") if isinstance(config.get("llm_provider"), dict) else {}
        for candidate in (
            config.get("model"),
            config.get("model_name"),
            llm_provider.get("model"),
            llm_provider.get("model_name"),
        ):
            text = str(candidate or "").strip()
            if text:
                return text
        return "unknown"

    @staticmethod
    def _resolve_idle_history_limit(processor: Any) -> int:
        return resolve_canonical_model_history_limit(processor)

    @staticmethod
    def _collect_preloaded_unchecked_delegated_workers_for_footer(
        *,
        candidate_items: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """Return already-carried unchecked worker metadata without I/O.

        Compaction may preserve worker obligations that are already present in
        message metadata, but it must not perform late discovery against
        ExecutionState. Worker discovery/result delivery belongs to delegation
        wake/fetch flows; compaction is a projection/summary path only.
        """

        if not candidate_items:
            return []
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in candidate_items:
            metadata = item.get("metadata") if isinstance(item, dict) else None
            if not isinstance(metadata, dict):
                continue
            raw_workers = metadata.get("unchecked_delegated_workers")
            if not isinstance(raw_workers, list):
                continue
            for worker in raw_workers:
                if not isinstance(worker, dict):
                    continue
                ticket_id = str(worker.get("ticket_id") or "").strip()
                identity = ticket_id or repr(sorted(worker.items()))
                if identity in seen:
                    continue
                seen.add(identity)
                collected.append(dict(worker))
        return collected
