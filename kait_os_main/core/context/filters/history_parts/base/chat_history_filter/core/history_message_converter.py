"""
HistoryMessageConverter - 히스토리 엔트리를 LLM 메시지 포맷으로 변환하는 전담 클래스.

책임:
1. 메시지 포맷 변환 (Dict[str, Any] -> LLM Message)
2. Tool Call/Result 매칭 및 병합 (Tool Logic)
3. persisted row / canonical transcript 기준의 history shaping
"""

from __future__ import annotations

import base64
import logging
import re
import time
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
)
from kait_os_main.core.common.content import has_visible_content, to_content_parts
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.fallback_ladder_observability import record_fallback_ladder_hit
from kait_os_main.core.common.history_compaction import extract_session_compaction_snapshot_id
from kait_os_main.core.common.image_media_type import parse_base64_data_url, resolve_image_media_type
from kait_os_main.core.common.message_actor import (
    derive_sender_name_from_actor,
    get_actor_metadata,
    get_ingress_payload_metadata,
)
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
    normalize_compaction_summary_payload_metadata,
)
from kait_os_main.core.common.session_history_read_model import (
    is_synthetic_schedule_trigger_wake_history_row,
)
from kait_os_main.core.common.tool_turn_repair import normalize_tool_turn_id
from kait_os_main.core.context.filters.history_parts.base.history_policy import (
    extract_entry_metadata,
    has_model_visible_generated_media_segment,
    has_non_media_empty_assistant_preservation_reason,
    should_allow_empty_assistant_entry,
)
from kait_os_main.core.context.continuation_envelope import (
    is_live_notification,
    is_queued_notification,
    synthetic_turn_start_source,
)
from kait_os_main.core.context.message_timestamps import TIMESTAMPED_MODEL_HISTORY, is_raw_owner_input, stored_runtime_suffix
from kait_os_main.core.runtime.service_ports import (
    collect_unresolved_tool_turn_ids,
    normalize_canonical_turn_transcript,
)
from kait_os_main.utils.json_utils import clone_json_value

from ..execution.history_image_processor import HistoryImageProcessor
from ..flows.history_converter_tooling import (
    collect_tool_call_ids,
    collect_tool_result_ids,
    normalize_tool_calls,
    normalize_tool_result,
)
from ..flows.history_converter_user_content import (
    extract_user_content_parts_from_segments,
    inject_user_actor_identity,
    inject_user_attachment_parse_results,
    strip_current_input_envelope_from_history_parts,
)

logger = logging.getLogger(__name__)
observability_logger = logging.getLogger("kait_os_main.history.converter.observability")

_HISTORY_CONVERTER_WARN_MS = 300.0
_HISTORY_CONVERTER_SLOW_ENTRY_WARN_MS = 25.0

_CANONICAL_TOOL_HISTORY_PART_TYPES = frozenset({"tool_use", "tool_result"})
_RUNTIME_IMAGE_ASSET_URL_PATTERN = re.compile(r"/api/v1/image-search/assets/([A-Za-z0-9_-]+)")


class HistoryMessageConverter:
    """복잡한 히스토리 변환 로직을 캡슐화합니다."""

    def __init__(self, image_processor: HistoryImageProcessor):
        self.image_processor = image_processor
        self._known_tool_call_ids: set[str] = set()
        self._existing_tool_result_ids: set[str] = set()
        self._emitted_tool_result_ids: set[str] = set()
        self._suppressed_post_boundary_tool_call_ids: set[str] = set()
        self._include_owner_actor_prefix: bool = False
        self._persisted_canonical_turn_transcripts: dict[tuple[tuple[str, str], ...], list[dict[str, Any]]] = {}
        self._consumed_turn_selectors: set[tuple[tuple[str, str], ...]] = set()
        self._emitted_history_message_identities: set[tuple[str, int]] = set()
        self._emitted_recursion_occurrence_identities: set[tuple[str, int]] = set()
        self._completed_compaction_boundary_seen: bool = False
        self._current_history: list[dict[str, Any]] = []

    async def convert(
        self,
        history: list[dict[str, Any]],
        *,
        include_owner_actor_prefix: bool = False,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        logger.info("[HistoryMessageConverter] Converting %s entries", len(history))
        total_started_at = time.perf_counter()
        processed_entries = 0
        failed_entries = 0
        max_entry_ms = 0.0
        slowest_entry_idx = -1
        slowest_entry_role = ""
        self._include_owner_actor_prefix = bool(include_owner_actor_prefix)

        self._known_tool_call_ids = self._collect_tool_call_ids(history)
        self._existing_tool_result_ids = self._collect_tool_result_ids(history)
        self._emitted_tool_result_ids = set()
        self._suppressed_post_boundary_tool_call_ids = set()
        self._persisted_canonical_turn_transcripts = self._collect_persisted_canonical_turn_transcripts(history)
        self._consumed_turn_selectors = set()
        self._emitted_history_message_identities = set()
        self._emitted_recursion_occurrence_identities = set()
        self._completed_compaction_boundary_seen = False
        self._current_history = list(history)

        for idx, entry in enumerate(history):
            role_key = str(entry.get("role") or entry.get("sender_type") or "assistant").lower()
            role = self._map_sender_to_role(role_key)
            entry_started_at = time.perf_counter()

            try:
                await self._process_entry(entry, role, messages, idx)
            except Exception as exc:
                logger.error("[HistoryMessageConverter] Error processing entry %s: %s", idx, exc, exc_info=True)
                failed_entries += 1
                # Same philosophy as sanitize_message_history: close the gap with an
                # explicit synthetic row the model can reason over, never a silent hole.
                self._append_conversion_failure_placeholder(
                    entry=entry,
                    role=role,
                    messages=messages,
                    idx=idx,
                    exc=exc,
                )
            finally:
                entry_ms = (time.perf_counter() - entry_started_at) * 1000
                processed_entries += 1
                if entry_ms >= max_entry_ms:
                    max_entry_ms = entry_ms
                    slowest_entry_idx = idx
                    slowest_entry_role = role

        total_ms = (time.perf_counter() - total_started_at) * 1000
        if failed_entries or total_ms >= _HISTORY_CONVERTER_WARN_MS or max_entry_ms >= _HISTORY_CONVERTER_SLOW_ENTRY_WARN_MS:
            observability_logger.warning(
                "[HistoryMessageConverter][Perf] entries=%s emitted_messages=%s failed_entries=%s total_ms=%.2f avg_entry_ms=%.2f max_entry_ms=%.2f slowest_entry_idx=%s slowest_entry_role=%s owner_prefix=%s",
                len(history),
                len(messages),
                failed_entries,
                total_ms,
                (total_ms / processed_entries) if processed_entries else 0.0,
                max_entry_ms,
                slowest_entry_idx,
                slowest_entry_role,
                include_owner_actor_prefix,
            )
        elif observability_logger.isEnabledFor(logging.DEBUG):
            observability_logger.debug(
                "[HistoryMessageConverter][Perf] entries=%s emitted_messages=%s failed_entries=%s total_ms=%.2f avg_entry_ms=%.2f max_entry_ms=%.2f slowest_entry_idx=%s slowest_entry_role=%s owner_prefix=%s",
                len(history),
                len(messages),
                failed_entries,
                total_ms,
                (total_ms / processed_entries) if processed_entries else 0.0,
                max_entry_ms,
                slowest_entry_idx,
                slowest_entry_role,
                include_owner_actor_prefix,
            )

        self._known_tool_call_ids = set()
        self._existing_tool_result_ids = set()
        self._emitted_tool_result_ids = set()
        self._suppressed_post_boundary_tool_call_ids = set()
        self._include_owner_actor_prefix = False
        self._persisted_canonical_turn_transcripts = {}
        self._consumed_turn_selectors = set()
        self._emitted_history_message_identities = set()
        self._emitted_recursion_occurrence_identities = set()
        self._completed_compaction_boundary_seen = False
        self._current_history = []
        return messages

    def _append_conversion_failure_placeholder(
        self,
        *,
        entry: dict[str, Any],
        role: str,
        messages: list[dict[str, Any]],
        idx: int,
        exc: Exception,
    ) -> None:
        """Emit an explicit synthetic row for an entry that failed conversion.

        Silent holes hide lost turns from the model and, for tool entries, leave
        dangling assistant tool_calls for the downstream sanitizer to guess at.
        The placeholder must never raise: it is the last line of defense.
        """
        try:
            reason = type(exc).__name__
            normalized_role = role if role in {"user", "assistant", "tool", "system"} else "assistant"
            placeholder: dict[str, Any] = {
                "role": normalized_role,
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"[KAIT history repair] history entry {idx} ({normalized_role}) could not be fully "
                            f"converted into model context ({reason}); its original content may be missing here. "
                            "The failure is recorded in backend logs."
                        ),
                    }
                ],
                "metadata": {
                    "synthetic_history_conversion_failure": True,
                    "conversion_error_class": reason,
                    "history_entry_index": idx,
                },
            }
            for key in ("message_id", "timestamp", "message_order"):
                value = entry.get(key)
                if value is not None:
                    placeholder[key] = value
            if normalized_role == "tool":
                tool_call_id = str(entry.get("tool_call_id") or "").strip()
                if tool_call_id:
                    placeholder["tool_call_id"] = tool_call_id
                    self._emitted_tool_result_ids.add(tool_call_id)
                tool_name = entry.get("tool_name") or entry.get("name")
                if tool_name:
                    placeholder["name"] = tool_name
            messages.append(placeholder)
        except Exception:
            logger.error(
                "[HistoryMessageConverter] Failed to append conversion-failure placeholder for entry %s",
                idx,
                exc_info=True,
            )

    async def _process_entry(self, entry: dict[str, Any], role: str, messages: list[dict[str, Any]], idx: int) -> None:
        metadata = self._extract_metadata(entry)
        direct_canonical_turn_transcript = (
            normalize_canonical_turn_transcript(metadata.get("canonical_turn_transcript"))
            if role == "assistant"
            else None
        )
        turn_selector = self._build_turn_selector_key(metadata) if role in {"assistant", "tool"} else None
        if turn_selector and turn_selector in self._consumed_turn_selectors:
            # A turn selector (turn_id/execution_id) spans every row of that turn,
            # while a canonical transcript attached to one row covers only the
            # prefix up to that row. Skipping the whole selector dropped rows the
            # transcript never emitted (2026-12-17: 72 of 186 rows, prefix break).
            # Skip only a row whose own durable identity was already emitted.
            entry_identity = self._history_message_identity(entry)
            if entry_identity is None or entry_identity in self._emitted_history_message_identities:
                return
        compaction_summary_entry = has_compaction_summary_boundary(metadata=metadata, content=entry.get("content"))
        if compaction_summary_entry and extract_session_compaction_snapshot_id(metadata):
            self._completed_compaction_boundary_seen = True
        if compaction_summary_entry:
            metadata = normalize_compaction_summary_payload_metadata(metadata)
            role = "user"

        if role == "user" and is_synthetic_schedule_trigger_wake_history_row(
            {"role": role, "metadata": metadata}
        ):
            # Defensive compatibility for direct converter callers. The canonical
            # projection owner removes these rows before limiting.
            return
        if role == "assistant":
            actor = get_actor_metadata(metadata)
            if isinstance(actor, dict) and str(actor.get("kind") or "").strip().lower() == "worker_fact":
                metadata = dict(metadata)
                metadata.pop("actor", None)

        sender_name = None if compaction_summary_entry else str(entry.get("sender_name") or "").strip() or None
        if not sender_name:
            sender_name = derive_sender_name_from_actor(
                metadata=metadata,
                sender_type=str(entry.get("sender_type") or ""),
                role=role,
            )
        content_parts = self._prepare_entry_content_parts(entry=entry, role=role, metadata=metadata)
        allow_empty = self._should_allow_empty_assistant(
            role=role,
            entry=entry,
            metadata=metadata,
        )
        if role == "tool" and str(entry.get("tool_call_id") or "").strip():
            allow_empty = True
        assistant_tool_call_ids = (
            self._collect_entry_tool_call_ids(entry=entry, content_parts=content_parts)
            if role == "assistant"
            else set()
        )
        if (
            role == "assistant"
            and not content_parts
            and not allow_empty
            and assistant_tool_call_ids
            and self._assistant_entry_has_complete_persisted_tool_results(
                tool_call_ids=assistant_tool_call_ids,
                entry_index=idx,
            )
        ):
            allow_empty = True
        if not content_parts and not allow_empty:
            return

        if (
            role == "assistant"
            and direct_canonical_turn_transcript
            and not self._completed_compaction_boundary_seen
            and self._append_persisted_canonical_turn_messages(
                entry=entry,
                sender_name=sender_name,
                metadata=metadata,
                messages=messages,
                idx=idx,
                turn_selector=turn_selector,
            )
        ):
            record_fallback_ladder_hit(
                "history_message_converter.rebuild",
                "canonical_transcript",
                detail="direct_persisted_reuse",
            )
            record_path_usage(
                "transcript_repair_synthesis_invocation",
                "history_message_converter.rebuild",
                detail="direct_persisted_reuse",
            )
            return

        suppress_raw_tool_calls = False
        if (
            role == "assistant"
            and assistant_tool_call_ids
            and not self._assistant_entry_has_complete_persisted_tool_results(
                tool_call_ids=assistant_tool_call_ids,
                entry_index=idx,
            )
        ):
            if not self._completed_compaction_boundary_seen:
                if self._append_persisted_canonical_turn_messages(
                    entry=entry,
                    sender_name=sender_name,
                    metadata=metadata,
                    messages=messages,
                    idx=idx,
                    turn_selector=turn_selector,
                ):
                    record_fallback_ladder_hit(
                        "history_message_converter.rebuild",
                        "canonical_transcript",
                        detail="persisted_reuse",
                    )
                    record_path_usage(
                        "transcript_repair_synthesis_invocation",
                        "history_message_converter.rebuild",
                        detail="persisted_reuse",
                    )
                    return
                if direct_canonical_turn_transcript:
                    logger.warning(
                        "[HistoryMessageConverter] Direct canonical transcript exists but was rejected; dropping duplicate rebuild path for entry %s (message_id=%s)",
                        idx,
                        entry.get("message_id"),
                    )
                else:
                    logger.warning(
                        "[HistoryMessageConverter] Missing persisted canonical transcript for assistant tool history; refusing metadata/cognitive fallback rebuild for entry %s (message_id=%s)",
                        idx,
                        entry.get("message_id"),
                    )
                stripped_content_parts = self._strip_tool_history_content_parts(content_parts)
                if len(stripped_content_parts) != len(content_parts):
                    logger.warning(
                        "[HistoryMessageConverter] Dropping unresolved embedded assistant tool history for entry %s (message_id=%s)",
                        idx,
                        entry.get("message_id"),
                )
                suppress_raw_tool_calls = True
                if not stripped_content_parts and not allow_empty:
                    return
                content_parts = stripped_content_parts
            else:
                logger.info(
                    "[HistoryMessageConverter] Completed compaction boundary active; skipping canonical transcript reconstruction for entry %s (message_id=%s)",
                    idx,
                    entry.get("message_id"),
                )
            if self._completed_compaction_boundary_seen:
                suppressed_tool_call_ids = self._collect_entry_tool_call_ids(
                    entry=entry,
                    content_parts=content_parts,
                )
                has_following_tool_result = self._assistant_entry_has_any_persisted_tool_result(
                    tool_call_ids=suppressed_tool_call_ids,
                    entry_index=idx,
                )
                if suppressed_tool_call_ids:
                    self._suppressed_post_boundary_tool_call_ids.update(suppressed_tool_call_ids)
                stripped_content_parts = self._strip_tool_history_content_parts(content_parts)
                if len(stripped_content_parts) != len(content_parts):
                    logger.warning(
                        "[HistoryMessageConverter] Dropping unresolved embedded assistant tool history after completed compaction boundary for entry %s (message_id=%s)",
                        idx,
                        entry.get("message_id"),
                    )
                logger.warning(
                    "[HistoryMessageConverter] Dropping unresolved raw assistant tool_calls after completed compaction boundary for entry %s (message_id=%s)",
                    idx,
                    entry.get("message_id"),
                )
                record_fallback_ladder_hit(
                    "history_message_converter.rebuild",
                    "synthetic_fallback",
                    detail="compaction_boundary_drop",
                )
                if not has_following_tool_result:
                    return
                if not stripped_content_parts and not allow_empty:
                    return
                content_parts = stripped_content_parts
                suppress_raw_tool_calls = True

        if role == "assistant":
            has_visible_generated_media = has_model_visible_generated_media_segment(metadata.get("cognitiveSegments"))
            content_parts = await self._inject_generated_media_content(content_parts, metadata)
            if (
                not content_parts
                and has_visible_generated_media
                and not has_non_media_empty_assistant_preservation_reason(entry=entry, metadata=metadata)
            ):
                logger.warning(
                    "[HistoryMessageConverter] Dropping assistant entry after generated media materialization/provenance failed (entry=%s, message_id=%s)",
                    idx,
                    entry.get("message_id"),
                )
                return
        elif role == "tool":
            tool_call_id = normalize_tool_turn_id(entry.get("tool_call_id"))
            if tool_call_id and tool_call_id in self._suppressed_post_boundary_tool_call_ids:
                logger.warning(
                    "[HistoryMessageConverter] Dropping orphan tool result after completed compaction boundary for entry %s (message_id=%s, tool_call_id=%s)",
                    idx,
                    entry.get("message_id"),
                    tool_call_id,
                )
                return

        message = propagate_runtime_owned_session_compaction_summary_provenance(
            entry,
            self._build_message_base(
                entry=entry,
                role=role,
                sender_name=sender_name,
                content_parts=content_parts,
                metadata=metadata,
            ),
        )
        if role == "tool" and not content_parts:
            message["content"] = ""
        if role == "assistant" and entry.get("tool_calls") and not suppress_raw_tool_calls:
            normalized_tool_calls = self._normalize_tool_calls(entry["tool_calls"])
            if normalized_tool_calls and self._assistant_entry_has_complete_persisted_tool_results(
                tool_call_ids={
                    str(call.get("id") or "").strip()
                    for call in normalized_tool_calls
                    if isinstance(call, dict) and str(call.get("id") or "").strip()
                },
                entry_index=idx,
            ):
                message["tool_calls"] = normalized_tool_calls

        messages.append(message)
        self._remember_emitted_history_identity(message)
        if role == "tool":
            tool_call_id = str(message.get("tool_call_id") or "").strip()
            if tool_call_id:
                self._emitted_tool_result_ids.add(tool_call_id)

    @staticmethod
    def _content_parts_encode_tool_history(content_parts: list[dict[str, Any]]) -> bool:
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in _CANONICAL_TOOL_HISTORY_PART_TYPES:
                return True
        return False

    @staticmethod
    def _strip_tool_history_content_parts(content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        stripped: list[dict[str, Any]] = []
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in _CANONICAL_TOOL_HISTORY_PART_TYPES:
                continue
            stripped.append(clone_json_value(part))
        return stripped

    @staticmethod
    def _normalize_trace_value(value: Any) -> str | None:
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None

    def _build_turn_selector_key(self, metadata: dict[str, Any] | None) -> tuple[tuple[str, str], ...] | None:
        if not isinstance(metadata, dict):
            return None
        selector: list[tuple[str, str]] = []
        for key in ("trace_key", "turn_id", "execution_id"):
            normalized = self._normalize_trace_value(metadata.get(key))
            if normalized:
                selector.append((key, normalized))
        return tuple(selector) if selector else None

    def _collect_entry_tool_call_ids(
        self,
        *,
        entry: dict[str, Any],
        content_parts: list[dict[str, Any]],
    ) -> set[str]:
        collected: set[str] = set()
        for tool_call in self._normalize_tool_calls(entry.get("tool_calls")):
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = normalize_tool_turn_id(
                tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
            )
            if tool_call_id:
                collected.add(tool_call_id)
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue
            tool_call_id = normalize_tool_turn_id(
                part.get("id") or part.get("tool_call_id") or part.get("tool_use_id")
            )
            if tool_call_id:
                collected.add(tool_call_id)
        return collected

    def _collect_persisted_canonical_turn_transcripts(
        self,
        history: list[dict[str, Any]],
    ) -> dict[tuple[tuple[str, str], ...], list[dict[str, Any]]]:
        transcripts: dict[tuple[tuple[str, str], ...], list[dict[str, Any]]] = {}
        for entry in history:
            metadata = self._extract_metadata(entry)
            selector = self._build_turn_selector_key(metadata)
            if selector is None:
                continue
            canonical_turn_transcript = normalize_canonical_turn_transcript(metadata.get("canonical_turn_transcript"))
            if not canonical_turn_transcript:
                continue
            if self._collect_unresolved_tool_turn_ids_from_transcript(canonical_turn_transcript):
                continue
            existing = transcripts.get(selector)
            if existing and len(existing) >= len(canonical_turn_transcript):
                continue
            transcripts[selector] = clone_json_value(canonical_turn_transcript)
        return transcripts

    def _extract_metadata(self, entry: dict[str, Any]) -> dict[str, Any]:
        return extract_entry_metadata(entry)

    def _prepare_entry_content_parts(
        self,
        *,
        entry: dict[str, Any],
        role: str,
        metadata: dict[str, Any],
    ) -> list[dict[str, Any]]:
        raw_content = entry.get("content")
        if role == "tool":
            raw_content = self._normalize_tool_result(raw_content)
        content_parts = self._prune_empty_text_parts(to_content_parts(raw_content))
        if role == "assistant":
            content_parts = self._prune_duplicate_resolved_tool_history_parts(
                entry=entry,
                content_parts=content_parts,
            )
        if role != "user" or not isinstance(metadata, dict):
            return content_parts

        if (
            has_runtime_owned_session_compaction_summary_provenance(entry)
            and has_compaction_summary_boundary(metadata=metadata, content=content_parts)
        ):
            # Canonical checkpoint content owns its typed wrapper and origin.
            # Generic ingress segments are a lossy/stale presentation carrier;
            # neither they nor actor/attachment decoration may rewrite it.
            return content_parts

        # Segments own the body. Recognize self-describing notifications BEFORE
        # legacy input cleanup: markup inside the result is literal output.
        # Only scheduler-opened turns also require a row-bound frozen suffix.
        segment_content_parts = self._extract_user_content_parts_from_segments(metadata)
        if segment_content_parts:
            content_parts = segment_content_parts
        if is_live_notification(metadata, content_parts) or (
            stored_runtime_suffix(metadata, entry.get("message_id")) is not None
            and (is_queued_notification(metadata, content_parts) or synthetic_turn_start_source(metadata))
        ):
            return self._inject_user_attachment_parse_results(content_parts=content_parts, metadata=metadata)
        if not is_raw_owner_input(metadata, entry.get("message_id")) and (
            segment_content_parts or not has_compaction_summary_boundary(metadata=metadata, content=content_parts)
        ):
            content_parts = strip_current_input_envelope_from_history_parts(content_parts)

        content_parts = self._inject_user_attachment_parse_results(content_parts=content_parts, metadata=metadata)
        return self._prune_empty_text_parts(
            self._inject_user_actor_identity(content_parts=content_parts, metadata=metadata)
        )

    @staticmethod
    def _prune_empty_text_parts(content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            part
            for part in content_parts
            if not (
                isinstance(part, dict)
                and str(part.get("type") or "").strip().lower() == "text"
                and not str(part.get("text") or "").strip()
                and not part.get("thought_signature")
                and not part.get("signature")
            )
        ]

    @staticmethod
    def _extract_content_part_tool_call_id(part: dict[str, Any]) -> str:
        part_type = str(part.get("type") or "").strip().lower()
        if part_type == "tool_use":
            return str(part.get("id") or part.get("tool_call_id") or part.get("tool_use_id") or "").strip()
        if part_type == "tool_result":
            return str(part.get("tool_use_id") or part.get("tool_call_id") or part.get("id") or "").strip()
        return ""

    def _prune_duplicate_resolved_tool_history_parts(
        self,
        *,
        entry: dict[str, Any],
        content_parts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        emitted_tool_result_ids = {
            normalized
            for normalized in (
                normalize_tool_turn_id(tool_call_id) for tool_call_id in self._emitted_tool_result_ids
            )
            if normalized
        }
        if not emitted_tool_result_ids:
            return content_parts

        pruned_parts: list[dict[str, Any]] = []
        removed_ids: list[str] = []
        for part in content_parts:
            if not isinstance(part, dict):
                pruned_parts.append(part)
                continue
            tool_call_id = normalize_tool_turn_id(self._extract_content_part_tool_call_id(part))
            if tool_call_id and tool_call_id in emitted_tool_result_ids:
                removed_ids.append(tool_call_id)
                continue
            pruned_parts.append(part)

        if removed_ids:
            logger.info(
                "[HistoryMessageConverter] Dropping duplicate embedded tool history from assistant entry (message_id=%s): %s",
                entry.get("message_id"),
                removed_ids,
            )
        return pruned_parts

    @staticmethod
    def _runtime_image_asset_id(url: str | None) -> str | None:
        if not isinstance(url, str) or not url.strip():
            return None
        match = _RUNTIME_IMAGE_ASSET_URL_PATTERN.search(url.strip())
        return match.group(1) if match else None

    @staticmethod
    def _data_proves_runtime_image_asset(data: dict[str, Any], asset_id: str) -> bool:
        for key in ("image_id", "asset_id", "id"):
            value = data.get(key)
            if isinstance(value, str) and value.strip() == asset_id:
                return True
        return False

    async def _inject_generated_media_content(
        self,
        content_parts: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> list[dict[str, Any]]:
        segments = materialize_cognitive_segments_from_metadata(metadata)
        if not segments:
            return content_parts
        has_image_parts = any(isinstance(part, dict) and part.get("type") == "image_url" for part in content_parts)
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            segment_type = str(segment.get("type") or "").strip()
            if segment_type == SegmentType.IMAGE_GENERATION.value:
                if has_image_parts:
                    continue
                added = await self._append_generated_media_part(
                    parts=content_parts,
                    data=segment.get("image") if isinstance(segment.get("image"), dict) else {},
                    media_type="image",
                )
                has_image_parts = has_image_parts or added
                continue
            if segment_type == SegmentType.AUDIO_GENERATION.value:
                await self._append_generated_media_part(
                    parts=content_parts,
                    data=segment.get("audio") if isinstance(segment.get("audio"), dict) else {},
                    media_type="audio",
                )
                continue
            if segment_type == SegmentType.VIDEO_GENERATION.value:
                await self._append_generated_media_part(
                    parts=content_parts,
                    data=segment.get("video") if isinstance(segment.get("video"), dict) else {},
                    media_type="video",
                )
        return content_parts

    async def _append_generated_media_part(
        self,
        *,
        parts: list[dict[str, Any]],
        data: dict[str, Any],
        media_type: str,
    ) -> bool:
        filepath_str = data.get("filepath")
        if isinstance(filepath_str, str) and filepath_str.strip():
            file_bytes = await self.image_processor.read_media_file_with_healing(filepath_str)
            if file_bytes is None:
                return False
            self._append_base64_generated_media_part(
                parts=parts,
                data=data,
                media_type=media_type,
                file_bytes=file_bytes,
            )
            return True

        url = data.get("url") or data.get("reference")
        if isinstance(url, str) and url.strip():
            return self._append_url_generated_media_part(parts=parts, data=data, media_type=media_type, url=url.strip())

        inline_b64 = self._extract_inline_generated_media_base64(data=data, media_type=media_type)
        if not inline_b64:
            return False
        self._append_inline_base64_generated_media_part(
            parts=parts,
            data=data,
            media_type=media_type,
            b64_data=inline_b64,
        )
        return True

    def _append_url_generated_media_part(
        self,
        *,
        parts: list[dict[str, Any]],
        data: dict[str, Any],
        media_type: str,
        url: str,
    ) -> bool:
        if media_type == "image":
            asset_id = self._runtime_image_asset_id(url)
            if asset_id and not self._data_proves_runtime_image_asset(data, asset_id):
                logger.warning("[HistoryMessageConverter] Skipped unverified runtime image asset URL: %s", url)
                return False
            image_part: dict[str, Any] = {"type": "image_url", "image_url": {"url": url, "detail": "auto"}}
            if data.get("mime_type"):
                image_part["mime_type"] = data.get("mime_type")
            if data.get("filename"):
                image_part["filename"] = data.get("filename")
            if data.get("thought_signature"):
                image_part["thought_signature"] = data.get("thought_signature")
            parts.append(image_part)
            return True

        part: dict[str, Any] = {
            "type": media_type,
            f"{media_type}_url": url,
        }
        if data.get("mime_type"):
            part["mime_type"] = data.get("mime_type")
        if data.get("filename"):
            part["filename"] = data.get("filename")
        parts.append(part)
        return True

    @staticmethod
    def _extract_inline_generated_media_base64(
        *,
        data: dict[str, Any],
        media_type: str,
    ) -> str | None:
        keys = ("content_base64", "b64_json", "image_base64", "data") if media_type == "image" else ("content_base64", "data")
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _normalize_inline_base64_payload(
        *,
        b64_data: str,
        declared_mime: Any,
        default_mime: str,
    ) -> tuple[str, str]:
        data_url_mime, data_url_payload = parse_base64_data_url(b64_data)
        payload = data_url_payload if data_url_payload else b64_data
        normalized_payload = "".join(str(payload or "").split())
        mime_type = str(declared_mime or data_url_mime or default_mime).strip() or default_mime
        return normalized_payload, mime_type

    @staticmethod
    def _append_inline_base64_generated_media_part(
        *,
        parts: list[dict[str, Any]],
        data: dict[str, Any],
        media_type: str,
        b64_data: str,
    ) -> None:
        default_mime = "image/jpeg" if media_type == "image" else ("audio/mpeg" if media_type == "audio" else "video/mp4")
        payload, declared_mime = HistoryMessageConverter._normalize_inline_base64_payload(
            b64_data=b64_data,
            declared_mime=data.get("mime_type") or data.get("media_type"),
            default_mime=default_mime,
        )
        if media_type == "image":
            mime_type, corrected = resolve_image_media_type(
                declared_media_type=declared_mime,
                base64_data=payload,
                default_media_type="image/jpeg",
            )
            if corrected:
                logger.warning(
                    "[HistoryMessageConverter] Corrected inline image mime mismatch in cognitive segment: declared=%s detected=%s",
                    declared_mime,
                    mime_type,
                )
            image_part: dict[str, Any] = {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{payload}", "detail": "auto"},
            }
            if data.get("filename"):
                image_part["filename"] = data.get("filename")
            if data.get("thought_signature"):
                image_part["thought_signature"] = data.get("thought_signature")
            parts.append(image_part)
            return

        parts.append(
            {
                "type": "inline_data",
                "mime_type": declared_mime,
                "data": payload,
                **({"filename": data.get("filename")} if data.get("filename") else {}),
            }
        )

    @staticmethod
    def _append_base64_generated_media_part(
        *,
        parts: list[dict[str, Any]],
        data: dict[str, Any],
        media_type: str,
        file_bytes: bytes,
    ) -> None:
        b64_data = base64.b64encode(file_bytes).decode("utf-8")
        if media_type == "image":
            declared_mime = data.get("mime_type", "image/jpeg")
            mime_type, corrected = resolve_image_media_type(
                declared_media_type=declared_mime,
                base64_data=b64_data,
                default_media_type="image/jpeg",
            )
            if corrected:
                logger.warning(
                    "[HistoryMessageConverter] Corrected image mime mismatch in cognitive segment: declared=%s detected=%s",
                    declared_mime,
                    mime_type,
                )
            image_part: dict[str, Any] = {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{b64_data}", "detail": "auto"},
            }
            if data.get("filename"):
                image_part["filename"] = data.get("filename")
            parts.append(image_part)
            return

        mime_type = data.get("mime_type") or ("audio/mpeg" if media_type == "audio" else "video/mp4")
        parts.append(
            {
                "type": "inline_data",
                "mime_type": mime_type,
                "data": b64_data,
                **({"filename": data.get("filename")} if data.get("filename") else {}),
            }
        )

    def _should_allow_empty_assistant(
        self,
        *,
        role: str,
        entry: dict[str, Any],
        metadata: dict[str, Any],
    ) -> bool:
        if role != "assistant":
            return False

        return should_allow_empty_assistant_entry(
            entry=entry,
            metadata=metadata,
        )

    def _collect_following_persisted_tool_result_ids(
        self,
        *,
        entry_index: int,
    ) -> set[str]:
        following_result_ids: set[str] = set()
        for next_entry in self._current_history[entry_index + 1 :]:
            entry_result_ids = self._collect_tool_result_ids_from_entry(next_entry)
            if not entry_result_ids:
                break
            following_result_ids.update(entry_result_ids)
        return following_result_ids

    def _assistant_entry_has_any_persisted_tool_result(
        self,
        *,
        tool_call_ids: set[str],
        entry_index: int,
    ) -> bool:
        normalized_tool_call_ids = {
            normalize_tool_turn_id(tool_call_id)
            for tool_call_id in tool_call_ids
            if normalize_tool_turn_id(tool_call_id)
        }
        if not normalized_tool_call_ids:
            return False
        following_result_ids = self._collect_following_persisted_tool_result_ids(entry_index=entry_index)
        return bool(normalized_tool_call_ids & following_result_ids)

    def _assistant_entry_has_complete_persisted_tool_results(
        self,
        *,
        tool_call_ids: set[str],
        entry_index: int,
    ) -> bool:
        """Return true only when this assistant row is followed by its tool results.

        A global "some row has the same tool_call_id" check is not sufficient:
        cumulative assistant snapshots can replay old tool_calls after their tool
        result rows already closed the turn.  Passing those replayed calls into
        provider history creates an unresolved assistant tool turn before the next
        user boundary.  Provider-visible tool calls are therefore preserved only
        when the matching result carriers appear after this exact assistant row.
        """
        normalized_tool_call_ids = {
            normalize_tool_turn_id(tool_call_id)
            for tool_call_id in tool_call_ids
            if normalize_tool_turn_id(tool_call_id)
        }
        if not normalized_tool_call_ids:
            return False

        following_result_ids = self._collect_following_persisted_tool_result_ids(entry_index=entry_index)
        return normalized_tool_call_ids.issubset(following_result_ids)

    def _collect_tool_result_ids_from_entry(self, entry: dict[str, Any]) -> set[str]:
        sender_type = str(entry.get("sender_type") or "").strip().lower()
        role = str(entry.get("role") or "").strip().lower()
        result_ids: set[str] = set()

        if sender_type in {"tool", "function"} or role == "tool":
            tool_call_id = normalize_tool_turn_id(entry.get("tool_call_id"))
            if tool_call_id:
                result_ids.add(tool_call_id)
            return result_ids

        if sender_type != "user" and role != "user":
            return result_ids

        raw_content = entry.get("content")
        if isinstance(raw_content, list):
            content_parts = raw_content
        elif isinstance(raw_content, dict):
            nested_content = raw_content.get("content")
            content_parts = nested_content if isinstance(nested_content, list) else [raw_content]
        else:
            content_parts = []

        for part in content_parts:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type == "tool_result":
                tool_call_id = normalize_tool_turn_id(
                    part.get("tool_use_id") or part.get("tool_call_id") or part.get("id")
                )
                if tool_call_id:
                    result_ids.add(tool_call_id)
            function_response = part.get("function_response") or part.get("functionResponse")
            if isinstance(function_response, dict):
                tool_call_id = normalize_tool_turn_id(function_response.get("id"))
                if tool_call_id:
                    result_ids.add(tool_call_id)
        return result_ids

    def _append_persisted_canonical_turn_messages(
        self,
        *,
        entry: dict[str, Any],
        sender_name: str | None,
        metadata: dict[str, Any],
        messages: list[dict[str, Any]],
        idx: int,
        turn_selector: tuple[tuple[str, str], ...] | None,
    ) -> bool:
        candidates: list[list[dict[str, Any]]] = []
        direct = normalize_canonical_turn_transcript(metadata.get("canonical_turn_transcript"))
        if direct:
            candidates.append(direct)
        if turn_selector is not None:
            mapped = self._persisted_canonical_turn_transcripts.get(turn_selector)
            if mapped and all(mapped is not existing for existing in candidates):
                candidates.append(mapped)

        for canonical_turn_transcript in candidates:
            if self._append_reused_canonical_turn_transcript(
                entry=entry,
                sender_name=sender_name,
                metadata=metadata,
                messages=messages,
                idx=idx,
                canonical_turn_transcript=canonical_turn_transcript,
                log_label="persisted",
                turn_selector=turn_selector,
            ):
                return True
        return False

    def _append_reused_canonical_turn_transcript(
        self,
        *,
        entry: dict[str, Any],
        sender_name: str | None,
        metadata: dict[str, Any],
        messages: list[dict[str, Any]],
        idx: int,
        canonical_turn_transcript: list[dict[str, Any]],
        log_label: str,
        turn_selector: tuple[tuple[str, str], ...] | None,
    ) -> bool:
        raw_tool_calls_by_id = {
            str(tool_call.get("id") or tool_call.get("tool_call_id") or "").strip(): clone_json_value(tool_call)
            for tool_call in self._normalize_tool_calls(entry.get("tool_calls"))
            if isinstance(tool_call, dict) and str(tool_call.get("id") or tool_call.get("tool_call_id") or "").strip()
        }
        if not canonical_turn_transcript:
            return False

        unresolved_tool_turn_ids = self._collect_unresolved_tool_turn_ids_from_transcript(canonical_turn_transcript)
        if unresolved_tool_turn_ids:
            logger.warning(
                "[HistoryMessageConverter] Rejecting %s canonical transcript with unresolved tool turns for entry %s (message_id=%s): %s",
                log_label,
                idx,
                entry.get("message_id"),
                unresolved_tool_turn_ids,
            )
            return False

        has_interleaved_structure = len(canonical_turn_transcript) > 1 or self._content_parts_encode_tool_history(
            canonical_turn_transcript[0].get("content") if isinstance(canonical_turn_transcript[0], dict) else []
        )
        has_reusable_assistant_content = any(
            isinstance(item, dict)
            and str(item.get("role") or "").strip().lower() == "assistant"
            and has_visible_content(item.get("content"))
            for item in canonical_turn_transcript
        )
        if not has_interleaved_structure and not has_reusable_assistant_content:
            return False

        for item_idx, item in enumerate(canonical_turn_transcript):
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role not in {"assistant", "tool"}:
                continue

            message: dict[str, Any] = {
                "role": role,
                "content": clone_json_value(item.get("content", [])),
            }
            if role == "tool":
                message["content"] = self._normalize_tool_result(message.get("content"))

            if role == "assistant":
                if sender_name:
                    message["name"] = sender_name
                tool_calls = item.get("tool_calls")
                if isinstance(tool_calls, list) and tool_calls:
                    merged_tool_calls: list[dict[str, Any]] = []
                    for tool_call in tool_calls:
                        if not isinstance(tool_call, dict):
                            continue
                        tool_call_id = str(tool_call.get("id") or tool_call.get("tool_call_id") or "").strip()
                        raw_tool_call = raw_tool_calls_by_id.get(tool_call_id)
                        if isinstance(raw_tool_call, dict):
                            merged_tool_call = clone_json_value(raw_tool_call)
                            merged_tool_call.update(clone_json_value(tool_call))
                            if isinstance(raw_tool_call.get("function"), dict) or isinstance(tool_call.get("function"), dict):
                                merged_function = {}
                                if isinstance(raw_tool_call.get("function"), dict):
                                    merged_function.update(clone_json_value(raw_tool_call["function"]))
                                if isinstance(tool_call.get("function"), dict):
                                    merged_function.update(clone_json_value(tool_call["function"]))
                                merged_tool_call["function"] = merged_function
                            merged_tool_calls.append(merged_tool_call)
                            continue
                        merged_tool_calls.append(clone_json_value(tool_call))
                    if merged_tool_calls:
                        message["tool_calls"] = merged_tool_calls
                if item_idx == 0:
                    if entry.get("timestamp") is not None:
                        message["timestamp"] = entry["timestamp"]
                    item_message_id = str(item.get("message_id") or "").strip()
                    item_message_order = item.get("message_order")
                    if not item_message_id or not isinstance(item_message_order, int):
                        for key in ("message_id", "message_order"):
                            if entry.get(key) is not None:
                                message[key] = entry[key]
                    self._inject_actor_metadata(message, metadata)
            # Occurrence provenance belongs to each exploded transcript item.
            # Falling back to the container metadata falsely assigns the terminal
            # row's occurrence index to every older item that has no metadata;
            # that older item then consumes the occurrence-dedup slot before the
            # real terminal item is reached.
            item_metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            self._inject_recursion_occurrence_metadata(message, item_metadata)
            self._restore_canonical_history_identity(
                message=message,
                item=item,
            )
            if role != "assistant":
                tool_call_id = str(item.get("tool_call_id") or "").strip()
                if tool_call_id:
                    message["tool_call_id"] = tool_call_id
                tool_name = str(item.get("name") or "").strip()
                if tool_name:
                    message["name"] = tool_name

            if self._history_identity_was_emitted(message):
                logger.info(
                    "[HistoryMessageConverter] Skipping already-emitted canonical history occurrence for entry %s (message_id=%s, message_order=%s)",
                    idx,
                    message.get("message_id"),
                    message.get("message_order"),
                )
                continue

            messages.append(message)
            self._remember_emitted_history_identity(message)
            if role == "tool":
                tool_call_id = str(message.get("tool_call_id") or "").strip()
                if tool_call_id:
                    self._emitted_tool_result_ids.add(tool_call_id)

        if turn_selector is not None:
            self._consumed_turn_selectors.add(turn_selector)
        logger.info("[HistoryMessageConverter] Reused %s canonical turn transcript ordering for entry %s", log_label, idx)
        return True

    def _collect_unresolved_tool_turn_ids_from_transcript(
        self,
        canonical_turn_transcript: list[dict[str, Any]],
    ) -> list[str]:
        return collect_unresolved_tool_turn_ids(canonical_turn_transcript)

    def _build_message_base(
        self,
        *,
        entry: dict[str, Any],
        role: str,
        sender_name: str | None,
        content_parts: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        message: dict[str, Any] = {
            "role": role,
            "content": content_parts,
        }

        if sender_name:
            message["name"] = sender_name
        elif role == "tool":
            tool_name = entry.get("tool_name") or entry.get("name")
            if tool_name:
                message["name"] = tool_name

        for key in ("message_id", "timestamp", "message_order"):
            value = entry.get(key)
            if value is not None:
                message[key] = value

        if role == "tool":
            tool_call_id = entry.get("tool_call_id")
            if tool_call_id:
                message["tool_call_id"] = tool_call_id
        self._inject_compaction_metadata(message, metadata)
        self._inject_skill_input_injection_metadata(message, metadata)
        self._inject_recursion_occurrence_metadata(message, metadata)
        if role == "tool":
            self._inject_tool_error_metadata(message, metadata)
        if role == "user":
            # Runtime user-role ingress must not become human authority merely
            # because this model-history conversion omitted its classifier keys.
            ingress_metadata = {
                key: clone_json_value(metadata[key])
                for key in (
                    "source", "request_source", "is_meta", "synthetic",
                    "visibility", "user_visible_projection",
                    "exclude_from_compaction_original_user_prompt",
                    "canonical_turn_transcript_hint", "input_injection_owner",
                    "durable_owner_input_boundary", "durable_actor_input_boundary",
                    "projection_kind", "ingress_actor", "steer_intent",
                ) if key in metadata
            }
            if ingress_metadata:
                message.setdefault("metadata", {}).update(ingress_metadata)
        self._inject_actor_metadata(message, metadata)
        return message

    def _inject_compaction_metadata(self, message: dict[str, Any], metadata: dict[str, Any]) -> None:
        compaction_meta: dict[str, Any] = {}
        for key in self._SESSION_COMPACTION_METADATA_KEYS:
            if key in metadata:
                compaction_meta[key] = metadata[key]
        if not compaction_meta:
            return
        existing_meta = message.get("metadata")
        if not isinstance(existing_meta, dict):
            existing_meta = {}
        existing_meta.update(compaction_meta)
        message["metadata"] = existing_meta

    def _inject_skill_input_injection_metadata(self, message: dict[str, Any], metadata: dict[str, Any]) -> None:
        if not isinstance(metadata, dict):
            return
        has_skill_marker = (
            isinstance(metadata.get("skill_invocation"), dict)
            or metadata.get("input_injection_owner") == "skill"
            or metadata.get("canonical_turn_transcript_hint") == "skill_input_injection"
        )
        if not has_skill_marker:
            return

        skill_meta: dict[str, Any] = {}
        for key in self._SKILL_INPUT_INJECTION_METADATA_KEYS:
            if key in metadata:
                skill_meta[key] = clone_json_value(metadata[key])
        if not skill_meta:
            return
        existing_meta = message.get("metadata")
        if not isinstance(existing_meta, dict):
            existing_meta = {}
        existing_meta.update(skill_meta)
        message["metadata"] = existing_meta

    @staticmethod
    def _inject_recursion_occurrence_metadata(
        message: dict[str, Any],
        metadata: dict[str, Any],
    ) -> None:
        """Project canonical occurrence provenance into model-history metadata."""
        if not isinstance(metadata, dict):
            return
        occurrence_metadata = {
            key: clone_json_value(metadata.get(key))
            for key in (
                "recursion_occurrence_group",
                "recursion_occurrence_index",
                "recursion_occurrence_expected_rows",
                "recursion_tool_batch",
            )
            if metadata.get(key) is not None
        }
        if not occurrence_metadata:
            return
        existing_meta = message.get("metadata")
        if not isinstance(existing_meta, dict):
            existing_meta = {}
        existing_meta.update(occurrence_metadata)
        message["metadata"] = existing_meta

    @staticmethod
    def _restore_canonical_history_identity(
        *,
        message: dict[str, Any],
        item: dict[str, Any],
    ) -> None:
        """Restore direct or indexed durable identity, failing closed on conflict."""
        if not isinstance(item, dict):
            return

        direct_message_id = str(item.get("message_id") or "").strip()
        direct_message_order = item.get("message_order")
        direct_identity: tuple[str, int] | None = None
        if (
            direct_message_id
            and isinstance(direct_message_order, int)
            and not isinstance(direct_message_order, bool)
        ):
            direct_identity = (direct_message_id, direct_message_order)

        metadata = message.get("metadata")
        occurrence_keys_present = False
        expected_identity: tuple[str, int] | None = None
        if isinstance(metadata, dict):
            occurrence_keys_present = any(
                key in metadata
                for key in (
                    "recursion_occurrence_group",
                    "recursion_occurrence_index",
                    "recursion_occurrence_expected_rows",
                )
            )
            occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            occurrence_index = metadata.get("recursion_occurrence_index")
            expected_rows = metadata.get("recursion_occurrence_expected_rows")
            if (
                occurrence_group
                and isinstance(occurrence_index, int)
                and not isinstance(occurrence_index, bool)
                and occurrence_index >= 0
                and isinstance(expected_rows, list)
                and expected_rows
            ):
                normalized_expected_rows: list[tuple[str, int]] = []
                expected_identities: set[tuple[str, int]] = set()
                for row in expected_rows:
                    if not isinstance(row, dict):
                        normalized_expected_rows = []
                        break
                    message_id = str(row.get("message_id") or "").strip()
                    message_order = row.get("message_order")
                    if (
                        not message_id
                        or not isinstance(message_order, int)
                        or isinstance(message_order, bool)
                    ):
                        normalized_expected_rows = []
                        break
                    identity = (message_id, message_order)
                    if identity in expected_identities:
                        normalized_expected_rows = []
                        break
                    expected_identities.add(identity)
                    normalized_expected_rows.append(identity)
                if occurrence_index < len(normalized_expected_rows):
                    expected_identity = normalized_expected_rows[occurrence_index]

        if (
            direct_identity is not None
            and expected_identity is not None
            and direct_identity != expected_identity
        ):
            message.pop("message_id", None)
            message.pop("message_order", None)
            return

        durable_identity = direct_identity or expected_identity
        if durable_identity is not None:
            message["message_id"], message["message_order"] = durable_identity
            return

        if occurrence_keys_present:
            message.pop("message_id", None)
            message.pop("message_order", None)

    @staticmethod
    def _history_message_identity(message: dict[str, Any]) -> tuple[str, int] | None:
        message_id = str(message.get("message_id") or "").strip()
        message_order = message.get("message_order")
        if (
            not message_id
            or not isinstance(message_order, int)
            or isinstance(message_order, bool)
        ):
            return None
        return message_id, message_order

    @staticmethod
    def _recursion_occurrence_identity(message: dict[str, Any]) -> tuple[str, int] | None:
        metadata = message.get("metadata")
        if not isinstance(metadata, dict):
            return None
        occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
        occurrence_index = metadata.get("recursion_occurrence_index")
        if (
            not occurrence_group
            or not isinstance(occurrence_index, int)
            or isinstance(occurrence_index, bool)
            or occurrence_index < 0
        ):
            return None
        return occurrence_group, occurrence_index

    def _history_identity_was_emitted(self, message: dict[str, Any]) -> bool:
        message_identity = self._history_message_identity(message)
        if (
            message_identity is not None
            and message_identity in self._emitted_history_message_identities
        ):
            return True
        occurrence_identity = self._recursion_occurrence_identity(message)
        return bool(
            occurrence_identity is not None
            and occurrence_identity in self._emitted_recursion_occurrence_identities
        )

    def _remember_emitted_history_identity(self, message: dict[str, Any]) -> None:
        message_identity = self._history_message_identity(message)
        if message_identity is not None:
            self._emitted_history_message_identities.add(message_identity)
        occurrence_identity = self._recursion_occurrence_identity(message)
        if occurrence_identity is not None:
            self._emitted_recursion_occurrence_identities.add(occurrence_identity)

    @staticmethod
    def _inject_tool_error_metadata(message: dict[str, Any], metadata: dict[str, Any]) -> None:
        tool_error_meta = {
            key: clone_json_value(metadata.get(key))
            for key in ("error", "error_code", "invalid_tool_arguments", "is_error_fallback")
            if metadata.get(key) is not None
        }
        if not tool_error_meta:
            return
        existing_meta = message.get("metadata")
        if not isinstance(existing_meta, dict):
            existing_meta = {}
        existing_meta.update(tool_error_meta)
        message["metadata"] = existing_meta

    def _map_sender_to_role(self, sender_type: str) -> str:
        if sender_type == "system":
            return "system"
        if sender_type == "user":
            return "user"
        if sender_type in ("tool", "function"):
            return "tool"
        return "assistant"

    def _normalize_tool_result(self, tool_result: Any) -> Any:
        return normalize_tool_result(tool_result)

    def _inject_actor_metadata(self, message: dict[str, Any], metadata: dict[str, Any]) -> None:
        existing_meta = message.get("metadata")
        actor = get_actor_metadata(metadata)
        payload = get_ingress_payload_metadata(metadata)
        if not isinstance(actor, dict) and not isinstance(payload, dict):
            return
        if not isinstance(actor, dict):
            actor = None
        if not isinstance(existing_meta, dict):
            existing_meta = {}
        if actor is not None:
            existing_meta["actor"] = actor
        if isinstance(payload, dict):
            existing_meta.update(payload)
        message["metadata"] = existing_meta

    def _collect_tool_call_ids(self, history: list[dict[str, Any]]) -> set[str]:
        return collect_tool_call_ids(history)

    def _collect_tool_result_ids(self, history: list[dict[str, Any]]) -> set[str]:
        return collect_tool_result_ids(history)

    def _normalize_tool_calls(self, tool_calls: Any) -> list[dict[str, Any]]:
        return normalize_tool_calls(tool_calls)

    @staticmethod
    def _extract_user_content_parts_from_segments(metadata: dict[str, Any]) -> list[dict[str, Any]]:
        return extract_user_content_parts_from_segments(metadata)

    def _inject_user_attachment_parse_results(
        self,
        *,
        content_parts: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> list[dict[str, Any]]:
        return inject_user_attachment_parse_results(content_parts=content_parts, metadata=metadata)

    def _inject_user_actor_identity(
        self,
        *,
        content_parts: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> list[dict[str, Any]]:
        return inject_user_actor_identity(
            content_parts=content_parts,
            metadata=metadata,
            include_owner=self._include_owner_actor_prefix,
        )

    def latest_assistant_used_timestamped_history(self, history: list[dict[str, Any]]) -> bool:
        for entry in reversed(history):
            role = str(entry.get("role") or entry.get("sender_type") or "").lower()
            if role in {"assistant", "ai"}:
                return self._extract_metadata(entry).get(TIMESTAMPED_MODEL_HISTORY) is True
        return False

    def extract_last_openai_response_id(self, history: list[dict[str, Any]]) -> str | None:
        for entry in reversed(history):
            sender_type = (entry.get("sender_type") or "").lower()
            role = (entry.get("role") or "").lower()
            if sender_type in {"assistant", "ai"} or role == "assistant":
                metadata = entry.get("message_metadata", {}) or entry.get("metadata", {})
                if metadata:
                    top_level_response_id = metadata.get("openai_response_id")
                    if top_level_response_id:
                        return top_level_response_id
                return None
        return None
    _SESSION_COMPACTION_METADATA_KEYS = (
        "session_compaction_mode",
        "session_compaction_cutoff_order",
        "session_compaction_snapshot_id",
        "session_compaction_active_prompt_count",
    )
    _SKILL_INPUT_INJECTION_METADATA_KEYS = (
        "skill_invocation",
        "canonical_turn_transcript_hint",
        "input_injection_owner",
        "is_meta",
        "visibility",
        "user_visible_projection",
        "exclude_from_compaction_original_user_prompt",
        "runtime_mounts",
        "mount_aliases",
    )
