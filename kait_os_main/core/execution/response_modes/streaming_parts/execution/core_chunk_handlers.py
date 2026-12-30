"""Core native/tool/content/thinking chunk handlers for StreamingHandler."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from kait_os_main.core.common.enums import ContentPartType
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.common.content import extract_text

from kait_os_main.utils.json_utils import clone_json_value

from ..core.constants import (
    _CHUNK_TEXT,
    _SEGMENT_CONTENT,
    _SEGMENT_NATIVE_TOOL_CALL,
    _SEGMENT_THINKING,
    _SEGMENT_TOOL_CALL,
    _SSE_NATIVE_TOOL_CALL,
    _SSE_NATIVE_TOOL_RESULT,
    _SSE_NATIVE_TOOL_UPDATE,
    _SSE_REASONING_START,
    _SSE_THINKING,
    _SSE_TOOL_CALL_PARTIAL,
    _SSE_COGNITIVE_SEGMENTS_UPDATE,
    _SSE_TOOL_CALL_START,
)

logger = logging.getLogger("kait_os_main.core.execution.response_modes.streaming")

# Mirrors StreamingLoopMixin._merge_stream_delta's default min_overlap: below this length, a chunk
# with no detected overlap is still plausibly just the next few streamed characters of the same
# ongoing sentence, so it is left unseparated. At or above it, "no overlap found" is strong evidence
# of an unrelated, independently-generated restatement regardless of script/provider.
_MIN_UNRELATED_CHUNK_LENGTH_FOR_SEPARATOR = 16


class StreamingCoreChunkHandlersMixin:
    @staticmethod
    def _build_tool_use_content_part(tool_call: dict[str, Any]) -> dict[str, Any] | None:
        tool_name = tool_call.get("name")
        tool_args = tool_call.get("args")

        if not tool_name and isinstance(tool_call.get("function"), dict):
            function_payload = tool_call["function"]
            tool_name = function_payload.get("name")
            function_args = function_payload.get("arguments")
            if isinstance(function_args, str):
                try:
                    tool_args = json.loads(function_args)
                except json.JSONDecodeError:
                    tool_args = {}
            elif function_args is not None:
                tool_args = function_args

        if not isinstance(tool_args, dict):
            tool_args = {}

        normalized_name = str(tool_name or "").strip() or "unknown_function"
        tool_call_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")

        part: dict[str, Any] = {
            "type": ContentPartType.TOOL_USE.value,
            "name": normalized_name,
            "input": tool_args,
        }
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            part["id"] = tool_call_id.strip()
        thought_signature = tool_call.get("thought_signature")
        if isinstance(thought_signature, str) and thought_signature:
            part["thought_signature"] = thought_signature
        return part

    @staticmethod
    def _resolve_thinking_chunk_separator(existing_text: str, incoming_text: str) -> str:
        """Return a safe separator when two snapshot-like thinking chunks are directly concatenated."""
        if not existing_text or not incoming_text:
            return ""
        if existing_text[-1].isspace() or incoming_text[0].isspace():
            return ""

        existing_trimmed = existing_text.rstrip()
        incoming_trimmed = incoming_text.lstrip()
        if not existing_trimmed or not incoming_trimmed:
            return ""

        # Markdown phase markers must not collapse into `****`.
        if existing_trimmed.endswith("**") and incoming_trimmed.startswith("**"):
            return "\n"

        # English phrase boundaries (common in reasoning summaries) should not glue together.
        has_tail_word = re.search(r"[A-Za-z0-9](?:\*+)?$", existing_trimmed) is not None
        has_head_upper_word = re.match(r"^(?:\*+)?[A-Z0-9]", incoming_trimmed) is not None
        if has_tail_word and has_head_upper_word:
            return "\n"

        # This is only reached after the caller already confirmed the merge found zero literal
        # overlap between the running buffer and the incoming chunk (a straight blind concat).
        # The check above only recognizes a new sentence/phase starting with a bare Latin letter
        # or digit, so any provider whose reasoning/thinking stream is non-Latin (Korean, Japanese,
        # Chinese, a leading quote mark, etc.) never gets a separator here -- the two independently
        # generated chunks read as one glued, duplicate-looking run-on regardless of which provider
        # produced them. A substantial incoming chunk (not a single-token delta) with no detectable
        # overlap at all is itself strong, language-agnostic evidence this is an unrelated restatement,
        # not a same-sentence continuation -- so always separate defensively once it is long enough
        # that "it's just the next few streamed characters" stops being a plausible explanation.
        if len(incoming_trimmed) >= _MIN_UNRELATED_CHUNK_LENGTH_FOR_SEPARATOR:
            return "\n"
        return ""

    @staticmethod
    def _is_thinking_content_part(part: Any) -> bool:
        return isinstance(part, dict) and str(part.get("type") or "").strip().lower() == _SEGMENT_THINKING

    @staticmethod
    def _extract_thinking_part_text(part: dict[str, Any]) -> str:
        for key in ("text", "thinking", "content"):
            value = part.get(key)
            if isinstance(value, str) and value:
                return value
        return ""

    @staticmethod
    def _normalize_thinking_text_for_compare(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _thinking_part_identity_key(cls, part: Any) -> str | None:
        if not isinstance(part, dict):
            return None
        for key in ("id", "item_id", "reasoning_id", "openai_item_id"):
            value = part.get(key)
            if isinstance(value, str) and value.strip():
                provider = str(part.get("provider") or "").strip().lower()
                response_id = str(part.get("openai_response_id") or "").strip()
                return ":".join(token for token in (provider, response_id, key, value.strip()) if token)
        return None

    @classmethod
    def _same_thinking_item(cls, existing: Any, candidate: Any) -> bool:
        existing_key = cls._thinking_part_identity_key(existing)
        candidate_key = cls._thinking_part_identity_key(candidate)
        if existing_key or candidate_key:
            return bool(existing_key and candidate_key and existing_key == candidate_key)
        return True

    @classmethod
    def _thinking_parts_should_reconcile(cls, existing: Any, candidate: Any) -> bool:
        if not (cls._is_thinking_content_part(existing) and cls._is_thinking_content_part(candidate)):
            return False
        existing_key = cls._thinking_part_identity_key(existing)
        candidate_key = cls._thinking_part_identity_key(candidate)
        same_identity = bool(existing_key and candidate_key and existing_key == candidate_key)

        existing_text = cls._normalize_thinking_text_for_compare(cls._extract_thinking_part_text(existing))
        candidate_text = cls._normalize_thinking_text_for_compare(cls._extract_thinking_part_text(candidate))
        if not existing_text or not candidate_text:
            return same_identity
        if existing_text == candidate_text:
            return True
        candidate_has_terminal_payload = any(
            candidate.get(key) not in (None, "", [])
            for key in ("status", "encrypted_content", "summary", "signature", "thought_signature")
        )
        if same_identity and candidate_has_terminal_payload:
            return True
        if not same_identity:
            return False
        # Provider snapshots often replay the same reasoning item as prefix -> expanded
        # text. Only apply prefix reconciliation when identity proves this is the same
        # provider reasoning item; independently worded thought phases are preserved.
        return candidate_text.startswith(existing_text) or existing_text.startswith(candidate_text)

    @classmethod
    def _select_preferred_thinking_part(cls, existing: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
        existing_text = cls._extract_thinking_part_text(existing)
        candidate_text = cls._extract_thinking_part_text(candidate)
        candidate_has_terminal_payload = any(
            candidate.get(key) not in (None, "", [])
            for key in ("status", "encrypted_content", "summary", "signature", "thought_signature")
        )
        prefer_candidate = candidate_has_terminal_payload or len(candidate_text) >= len(existing_text)
        preferred = dict(candidate if prefer_candidate else existing)
        fallback = existing if prefer_candidate else candidate
        for key, value in fallback.items():
            if preferred.get(key) in (None, "", []) and value not in (None, "", []):
                preferred[key] = value
        return preferred

    @classmethod
    def _normalize_thinking_content_part(cls, part: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(part)
        text = cls._extract_thinking_part_text(normalized)
        if text and not isinstance(normalized.get("text"), str):
            normalized["text"] = text
        return normalized

    @staticmethod
    def _is_tool_interleaving_content_part(part: Any) -> bool:
        return (
            isinstance(part, dict)
            and str(part.get("type") or "").strip().lower()
            in {
                ContentPartType.TOOL_USE.value,
                "function_call",
                "function_response",
                "executable_code",
                "code_execution_result",
            }
        )

    @staticmethod
    def _is_tool_interleaving_segment(segment: Any) -> bool:
        return (
            isinstance(segment, dict)
            and str(segment.get("type") or "").strip().lower()
            in {
                _SEGMENT_TOOL_CALL,
                _SEGMENT_NATIVE_TOOL_CALL,
                "tool_output",
                "native_tool_result",
            }
        )

    def _append_thinking_part_in_logical_order(self, gathered: dict[str, Any], thinking_part: dict[str, Any]) -> bool:
        """Attach late text-only thinking before final text without crossing tool boundaries.

        Returns True when an existing thinking part was reconciled/replaced instead of
        appending a new visible part. Provider final snapshots may replay the same
        reasoning item with terminal metadata; those are updates to the existing
        reasoning part, not new thinking cards.
        """
        content_parts = gathered.setdefault("content", [])
        if not isinstance(content_parts, list):
            gathered["content"] = []
            content_parts = gathered["content"]

        for index, existing_part in enumerate(content_parts):
            if self._thinking_parts_should_reconcile(existing_part, thinking_part):
                content_parts[index] = self._select_preferred_thinking_part(existing_part, thinking_part)
                return True

        if any(self._is_tool_interleaving_content_part(part) for part in content_parts):
            content_parts.append(thinking_part)
            return False

        insert_at = 0
        while insert_at < len(content_parts) and self._is_thinking_content_part(content_parts[insert_at]):
            insert_at += 1

        if insert_at >= len(content_parts):
            content_parts.append(thinking_part)
            return False

        content_parts.insert(insert_at, thinking_part)
        return False

    def _handle_native_tool_call_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        recursion_iteration: int | None,
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[list[Any] | dict[str, Any] | str | None, Any]:
        """native_tool_call 청크를 처리하고 SSE 이벤트 + content 세그먼트 상태를 반환."""
        from .native_tools import (
            build_native_tool_call_payload,
            resolve_native_tool_call_id,
        )

        self._close_active_content_segment(current_content_segment)
        tool_name = chunk.get("tool_name")
        provider_name = chunk.get("provider")
        native_call_id = resolve_native_tool_call_id(
            chunk,
            tool_name=tool_name,
            provider_name=provider_name,
            step=step,
        )

        data = chunk.get("data")
        data_dict = data if isinstance(data, dict) else {}
        tool_payload = build_native_tool_call_payload(
            tool_name=tool_name,
            provider_name=provider_name,
            data=data_dict,
            step=step,
            tool_call_id=native_call_id,
        )

        self._record_tool_call_segment(
            tool_call_id=native_call_id,
            tool_name=tool_name,
            tool_args=data_dict,
            provider=provider_name,
            step=step,
            processor_name=processor_name,
            metadata={"native": True},
            segment_type=_SEGMENT_NATIVE_TOOL_CALL,
            iteration=recursion_iteration,
        )

        event = self.sse.create_event(_SSE_NATIVE_TOOL_CALL, self._attach_parallel_context(tool_payload))
        events = [event]
        snapshot_event = self._build_cognitive_segments_update_event()
        if snapshot_event:
            events.append(snapshot_event)
        return events, None

    def _handle_native_tool_result_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        recursion_iteration: int | None,
    ) -> list[Any] | dict[str, Any] | str | None:
        """native_tool_result 청크를 처리하고 SSE 이벤트를 반환."""
        from .native_tools import (
            build_native_tool_result_payload,
            resolve_native_tool_result_call_id,
        )

        tool_name = chunk.get("tool_name")
        provider_name = chunk.get("provider")
        native_tool_call_id = resolve_native_tool_result_call_id(chunk)

        if not native_tool_call_id:
            native_tool_call_id = self._find_open_native_tool_call_id(tool_name)
            if native_tool_call_id:
                logger.info("[StreamingHandler] Matched native_tool_result to call: %s", native_tool_call_id)

        data = chunk.get("data")
        data_dict = data if isinstance(data, dict) else {}
        result_payload = build_native_tool_result_payload(
            tool_name=tool_name,
            provider_name=provider_name,
            data=data_dict,
            step=step,
            tool_call_id=native_tool_call_id,
        )

        if native_tool_call_id:
            self._update_tool_segment(
                tool_call_id=native_tool_call_id,
                result=result_payload.get("data"),
                raw_event=result_payload,
                iteration=recursion_iteration,
            )

        events = [self.sse.create_event(_SSE_NATIVE_TOOL_RESULT, self._attach_parallel_context(result_payload))]
        snapshot_event = self._build_cognitive_segments_update_event()
        if snapshot_event:
            events.append(snapshot_event)
        return events

    def _handle_native_tool_update_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
    ) -> list[Any] | dict[str, Any] | str | None:
        """native_tool_update 청크를 처리하고 SSE 이벤트를 반환."""
        from .native_tools import (
            build_native_tool_update_payload,
            resolve_native_tool_update_call_id,
        )

        tool_name = chunk.get("tool_name")
        data = chunk.get("data")
        data_dict = data if isinstance(data, dict) else {}
        native_tool_call_id = resolve_native_tool_update_call_id(chunk)
        if not native_tool_call_id:
            native_tool_call_id = self._find_open_native_tool_call_id(tool_name)

        update_payload = build_native_tool_update_payload(
            tool_name=tool_name,
            provider_name=chunk.get("provider"),
            data=data_dict,
            step=step,
            processor_name=processor_name,
            tool_call_id=native_tool_call_id,
        )

        if native_tool_call_id:
            self._update_native_tool_segment_from_update(
                tool_call_id=native_tool_call_id,
                data=data_dict,
                raw_event=update_payload,
            )

        # typed native_tool_update가 진행 상태를 나른다 — progress-only 지점이라
        # 스냅샷 생략 (사유는 _handle_tool_call_start_chunk 참조).
        return [self.sse.create_event(_SSE_NATIVE_TOOL_UPDATE, self._attach_parallel_context(update_payload))]

    def _handle_thinking_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        gathered: dict[str, Any],
        is_in_reasoning: bool,
        reasoning_buffer: str,
        reasoning_boundary_count: int,
    ) -> tuple[list[dict[str, Any] | str], bool, str, int]:
        """thinking 청크를 처리하고 reasoning 상태를 갱신."""
        events: list[dict[str, Any] | str] = []
        raw_thinking = chunk.get("content", "")
        raw_thinking_text = raw_thinking if isinstance(raw_thinking, str) else extract_text(raw_thinking)
        if not raw_thinking_text:
            return events, is_in_reasoning, reasoning_buffer, reasoning_boundary_count

        tool_boundary_count = sum(1 for part in gathered.get("content", []) if self._is_tool_interleaving_content_part(part))
        reset_at_tool_boundary = tool_boundary_count > reasoning_boundary_count
        effective_reasoning_buffer = "" if reset_at_tool_boundary else reasoning_buffer
        snapshot_like_thinking = bool(
            chunk.get("content_snapshot") is True
            or chunk.get("status") in {"completed", "complete", "done"}
            or chunk.get("summary") not in (None, "", [])
            or chunk.get("encrypted_content") not in (None, "", [])
        )
        if snapshot_like_thinking:
            # Snapshot owners report the full accumulated reasoning item. Emit only
            # the new suffix into the live thinking SSE lane so repeated snapshots do
            # not double-render/cardify the same phase in Studio, while preserving the
            # full snapshot text for durable assistant content reconciliation below.
            thinking_text, next_reasoning_buffer = self._merge_stream_delta(
                effective_reasoning_buffer,
                raw_thinking_text,
            )
            thinking_part_text = raw_thinking_text
        else:
            # Raw reasoning deltas remain append-only; repeated words/punctuation are
            # valid model output and must not be semantically deduped.
            thinking_text = raw_thinking_text
            next_reasoning_buffer = f"{effective_reasoning_buffer}{raw_thinking_text}"
            thinking_part_text = thinking_text
        if reset_at_tool_boundary:
            reasoning_boundary_count = tool_boundary_count
        if not thinking_text and not snapshot_like_thinking:
            return events, is_in_reasoning, next_reasoning_buffer, reasoning_boundary_count

        if thinking_text and not is_in_reasoning:
            is_in_reasoning = True
            logger.info("[REASONING] Reasoning detected from %s", processor_name)
            events.append(
                self.sse.create_event(
                    _SSE_REASONING_START,
                    self._attach_parallel_context({"step": step}),
                )
            )
        reasoning_buffer = next_reasoning_buffer

        signature = chunk.get("signature")
        thought_signature = chunk.get("thought_signature")
        provider = chunk.get("provider")
        provider_fields = {
            key: chunk.get(key)
            for key in (
                "provider",
                "openai_input_item_type",
                "id",
                "openai_response_id",
                "status",
                "encrypted_content",
                "summary",
            )
            if chunk.get(key) not in (None, "", [])
        }
        # Delta assembly is not semantic dedupe: consecutive thinking chunks from
        # the same open stream item are raw-appended into one visible thinking
        # segment so Studio does not render one row per token/delta.  Explicit
        # provider item boundaries still start a new thinking segment.
        content_parts = gathered.setdefault("content", [])
        if not isinstance(content_parts, list):
            gathered["content"] = []
            content_parts = gathered["content"]
        should_start_new_thinking_item = bool(
            reset_at_tool_boundary
            or chunk.get("new_thinking_item")
            or chunk.get("content_snapshot") is True
            or chunk.get("status") in {"completed", "complete", "done"}
            or chunk.get("summary") not in (None, "", [])
            or chunk.get("encrypted_content") not in (None, "", [])
        )
        last_part = content_parts[-1] if content_parts else None
        if (
            not should_start_new_thinking_item
            and isinstance(last_part, dict)
            and self._is_thinking_content_part(last_part)
            and self._same_thinking_item(last_part, provider_fields)
        ):
            if thinking_text:
                last_part["text"] = f"{last_part.get('text', '')}{thinking_text}"
            for key, value in provider_fields.items():
                if last_part.get(key) in (None, "", []):
                    last_part[key] = value
            if isinstance(signature, str) and signature and not last_part.get("signature"):
                last_part["signature"] = signature
            if isinstance(thought_signature, str) and thought_signature and not last_part.get("thought_signature"):
                last_part["thought_signature"] = thought_signature
        else:
            thinking_part: dict[str, Any] = {"type": "thinking", "text": thinking_part_text}
            if chunk.get("new_thinking_item") is True:
                thinking_part["new_thinking_item"] = True
            if isinstance(provider, str) and provider.strip():
                thinking_part["provider"] = provider.strip()
            for key, value in provider_fields.items():
                if key not in thinking_part:
                    thinking_part[key] = value
            if isinstance(signature, str) and signature:
                thinking_part["signature"] = signature
            if isinstance(thought_signature, str) and thought_signature:
                thinking_part["thought_signature"] = thought_signature
            self._append_thinking_part_in_logical_order(gathered, thinking_part)

        if thinking_text:
            thinking_event_data = {"content": thinking_text, "step": step, "processor_name": processor_name}
            if isinstance(provider, str) and provider.strip():
                thinking_event_data["provider"] = provider.strip()
            if chunk.get("thinking_delta") is True:
                # Provider-owned raw delta provenance must survive the backend/UI
                # boundary. Without it Studio cannot distinguish a legitimate
                # repeated token from an identical snapshot replay.
                thinking_event_data["thinking_delta"] = True
            if chunk.get("new_thinking_item") is True or reset_at_tool_boundary:
                # A reasoning item boundary owns visible placement. Providers may
                # declare it, and a tool boundary implies it: recursion starts a
                # new reasoning round after every tool call. Dropping this marker
                # makes later rounds accumulate into the first thinking row in
                # Studio even though durable content keeps them split, which is
                # exactly the "recursive reasoning renders tangled" symptom.
                thinking_event_data["new_thinking_item"] = True
            events.append(self.sse.create_event(_SSE_THINKING, self._attach_parallel_context(thinking_event_data)))
        return events, is_in_reasoning, reasoning_buffer, reasoning_boundary_count

    def _handle_content_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        gathered: dict[str, Any],
        ai_text: str,
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[list[dict[str, Any] | str], str, dict[str, Any] | None]:
        """content 청크를 처리하여 delta 이벤트와 세그먼트를 갱신."""
        events: list[dict[str, Any] | str] = []
        raw_content = chunk.get("content", "")
        raw_content_text = raw_content if isinstance(raw_content, str) else extract_text(raw_content)
        thought_signature = chunk.get("thought_signature")
        is_string_delta = isinstance(raw_content, str) and chunk.get("content_snapshot") is not True
        if self._is_content_delta_chunk(chunk) or is_string_delta:
            content_text = raw_content_text
            next_ai_text = ai_text + content_text
        else:
            content_text, next_ai_text = self._merge_stream_delta(ai_text, raw_content_text)

        if raw_content_text and content_text != raw_content_text:
            logger.debug(
                "[StreamingHandler] Trimmed snapshot-like content chunk (raw=%d, delta=%d)",
                len(raw_content_text),
                len(content_text),
            )

        # 텍스트 외 파트가 content 리스트로 전달된 경우 손실 없이 보존한다.
        # OpenAI Responses final snapshots may also include text annotations
        # (url_citation ranges). When the snapshot text matches already-streamed text,
        # replace the plain text projection with the annotated UCF parts instead of
        # keeping annotations in detached metadata.
        raw_content_applied = False
        if isinstance(raw_content, list):
            annotated_text_parts = [
                part
                for part in raw_content
                if (
                    isinstance(part, dict)
                    and str(part.get("type") or "").strip().lower() == _CHUNK_TEXT
                    and isinstance(part.get("annotations"), list)
                    and part.get("annotations")
                )
            ]
            if annotated_text_parts:
                has_only_plain_stream_text = (
                    len(gathered["content"]) == 0
                    or (
                        len(gathered["content"]) == 1
                        and isinstance(gathered["content"][-1], dict)
                        and str(gathered["content"][-1].get("type") or "").strip().lower() == _CHUNK_TEXT
                    )
                )
                if has_only_plain_stream_text:
                    gathered["content"] = [
                        dict(part) if isinstance(part, dict) else part
                        for part in raw_content
                        if part is not None
                    ]
                    raw_content_applied = True
            if not raw_content_applied:
                for part in raw_content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == _CHUNK_TEXT and annotated_text_parts:
                        # A preceding reasoning/native phase does not make the
                        # following cited text disposable. Preserve a new cited
                        # piece, or enrich its exact already-streamed text owner.
                        if content_text == raw_content_text:
                            gathered["content"].append(clone_json_value(part))
                            raw_content_applied = True
                        else:
                            matches = [
                                index for index, existing in enumerate(gathered["content"])
                                if isinstance(existing, dict)
                                and existing.get("type") == _CHUNK_TEXT
                                and existing.get("text") == part.get("text")
                            ]
                            if len(matches) == 1:
                                gathered["content"][matches[0]] = clone_json_value(part)
                            elif len(annotated_text_parts) == 1:
                                # A final cited snapshot may complete the current
                                # text piece. Require exact prefix+delta ownership;
                                # never attach a whole-answer citation to a suffix.
                                text_indices = [
                                    index for index, existing in enumerate(gathered["content"])
                                    if isinstance(existing, dict) and existing.get("type") == _CHUNK_TEXT
                                ]
                                if text_indices:
                                    index = text_indices[-1]
                                    existing = gathered["content"][index]
                                    if existing.get("text", "") + content_text == part.get("text"):
                                        gathered["content"][index] = clone_json_value(part)
                                        raw_content_applied = True
                        continue
                    if part.get("type") not in (_CHUNK_TEXT, None):
                        if self._is_thinking_content_part(part):
                            thinking_part = self._normalize_thinking_content_part(part)
                            self._append_thinking_part_in_logical_order(gathered, thinking_part)
                        else:
                            gathered["content"].append(part)

        if raw_content_applied:
            pass
        elif gathered["content"] and gathered["content"][-1]["type"] == _CHUNK_TEXT:
            if content_text:
                gathered["content"][-1]["text"] += content_text
            if thought_signature and not gathered["content"][-1].get("thought_signature"):
                gathered["content"][-1]["thought_signature"] = thought_signature
        elif content_text or thought_signature:
            part = {"type": _CHUNK_TEXT, "text": content_text}
            if thought_signature:
                part["thought_signature"] = thought_signature
            gathered["content"].append(part)

        if not raw_content_applied and isinstance(raw_content, list):
            # Responses replay metadata (message phase/id/status) reaches us only in the
            # terminal snapshot, after the visible text already streamed token by token,
            # so it arrives on a text part whose text is empty (exact re-statement) or a
            # bare suffix. Text assembly above deliberately refuses to create a second
            # text part for it, which used to drop the metadata with it. Merge it onto
            # the part that owns the streamed text instead: durable assistant content
            # without phase replays as an ordinary assistant message, so the model reads
            # its own commentary as a final answer. Text is never appended here.
            replay_metadata: dict[str, Any] = {}
            for part in raw_content:
                if not isinstance(part, dict):
                    continue
                if str(part.get("type") or "").strip().lower() != _CHUNK_TEXT:
                    continue
                for key in (
                    "openai_input_item_type",
                    "openai_message_id",
                    "openai_message_status",
                    "openai_message_phase",
                ):
                    value = part.get(key)
                    if value not in (None, "", []) and key not in replay_metadata:
                        replay_metadata[key] = value
            owner = next(
                (
                    existing
                    for existing in reversed(gathered["content"])
                    if isinstance(existing, dict)
                    and str(existing.get("type") or "").strip().lower() == _CHUNK_TEXT
                ),
                None,
            )
            if replay_metadata and owner is not None:
                for key, value in replay_metadata.items():
                    if owner.get(key) in (None, "", []):
                        owner[key] = value

        if content_text:
            if self._should_capture(_SEGMENT_CONTENT):
                if current_content_segment is None or current_content_segment.get("isClosed"):
                    current_content_segment = {
                        "type": _SEGMENT_CONTENT,
                        "text": content_text,
                        "timestamp": utc_now_iso(),
                        "isClosed": False,
                        "step": step,
                        "processor_name": processor_name,
                    }
                    self._append_cognitive_segment(current_content_segment)
                else:
                    current_content_segment["text"] += content_text

            segment_context = self.segment_context if isinstance(self.segment_context, dict) else {}
            events.append(
                self.sse.create_llm_token_text_delta_event(
                    step=step,
                    text=content_text,
                    processor_name=processor_name,
                    group_id=segment_context.get("group_id"),
                    node_id=segment_context.get("node_id"),
                )
            )

        return events, next_ai_text, current_content_segment

    def _build_cognitive_segments_update_event(self) -> dict[str, Any] | str | None:
        """Emit the current live segment snapshot after structured block mutations.

        `cognitive_segments_update` is the current-turn live block projection SSOT;
        provider tool-call completion mutates `self.cognitive_segments` without a
        direct SSE event, so emit the latest snapshot here instead of inventing a
        second frontend-specific tool lane.
        """
        if not self.cognitive_segments:
            return None
        return self.sse.create_event(
            _SSE_COGNITIVE_SEGMENTS_UPDATE,
            {"segments": clone_json_value(self.cognitive_segments)},
        )

    def _resolve_chunk_provider(self, chunk: dict[str, Any]) -> str | None:
        provider = chunk.get("provider")
        if isinstance(provider, str) and provider.strip():
            return provider.strip()
        active_provider = getattr(self, "_active_provider", None)
        if isinstance(active_provider, str) and active_provider.strip():
            return active_provider.strip()
        return None

    def _stream_folded_tool_names(self) -> set[str]:

        from kait_os_main.core.execution.processor_types.llm.tool_fold import folded_tool_names
        scheduler = getattr(self, "_streaming_tool_scheduler", None)
        processor = getattr(scheduler, "processor", None)
        return folded_tool_names(processor)

    def _is_stream_folded_tool(self, tool_name: Any) -> bool:
        normalized = str(tool_name or "").strip()
        return bool(normalized and normalized in self._stream_folded_tool_names())

    def _handle_tool_call_start_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[list[Any] | dict[str, Any] | str | None, dict[str, Any] | None]:
        """tool_call_start 이벤트 처리."""
        self._close_active_content_segment(current_content_segment)
        tool_name = chunk.get("name") or chunk.get("tool_name")
        tool_id = chunk.get("id") or chunk.get("tool_call_id") or chunk.get("tool_use_id")
        logger.info("[StreamingHandler] 🚀 Tool call starting: %s (id=%s)", tool_name, tool_id)

        event = self.sse.create_event(
            _SSE_TOOL_CALL_START,
            self._attach_parallel_context(
                {
                    "tool_name": tool_name,
                    "tool_call_id": tool_id,
                    "step": step,
                    "processor_name": processor_name,
                }
            ),
        )
        self._record_tool_progress_segment(
            tool_call_id=tool_id,
            tool_name=tool_name,
            provider=self._resolve_chunk_provider(chunk),
            step=step,
            processor_name=processor_name,
        )
        # progress-only 지점은 풀스냅샷을 내보내지 않는다. typed tool_call_start가
        # 라이브 authority이고, 스냅샷은 tool 경계(완성/결과)에서만 나간다 —
        # 진행 이벤트마다 O(전체 세그먼트) 스냅샷이 나가면 툴 수에 이차 비례로
        # 와이어/직렬화 비용이 불어난다 (2026-07-19 실측 7-툴 턴 11× 증폭).
        return [event], None

    def _handle_tool_call_partial_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[list[Any] | dict[str, Any] | str | None, dict[str, Any] | None]:
        """tool_call_partial 이벤트 처리."""
        self._close_active_content_segment(current_content_segment)
        tool_name = chunk.get("name") or chunk.get("tool_name")
        tool_id = chunk.get("id") or chunk.get("tool_call_id") or chunk.get("tool_use_id")
        partial_args = chunk.get("partial_arguments", "")
        is_folded = self._is_stream_folded_tool(tool_name)
        logger.debug("[StreamingHandler] 📝 Tool call partial: %s (%d chars)", tool_name, len(partial_args))

        # Wire carries the delta only. Re-sending the accumulated snapshot on
        # every update made transfer grow with the square of the argument size,
        # which is what the provider-side 8K preview cap was compensating for.
        # The full string still lands in the progress segment below for
        # re-entry/catchup, where it is sent once rather than per update.
        partial_delta = chunk.get("partial_arguments_delta")
        if not isinstance(partial_delta, str):
            partial_delta = partial_args
        if is_folded:
            partial_delta = ""

        event = self.sse.create_event(
            _SSE_TOOL_CALL_PARTIAL,
            self._attach_parallel_context(
                {
                    "tool_name": tool_name,
                    "tool_call_id": tool_id,
                    "partial_arguments_delta": partial_delta,
                    "partial_arguments_length": (
                        0 if is_folded else chunk.get("partial_arguments_length", len(partial_args))
                    ),
                    **({"arguments_redacted": True} if is_folded else {}),
                    "step": step,
                    "processor_name": processor_name,
                }
            ),
        )
        self._record_tool_progress_segment(
            tool_call_id=tool_id,
            tool_name=tool_name,
            partial_arguments=(
                {"__kait_tool_fold": {"redacted": True}}
                if is_folded
                else partial_args
            ),
            provider=self._resolve_chunk_provider(chunk),
            step=step,
            processor_name=processor_name,
        )
        # typed tool_call_partial이 partial_arguments 델타를 나른다 — 스냅샷 생략
        # (사유는 _handle_tool_call_start_chunk 참조).
        return [event], None

    def _handle_tool_call_chunk(
        self,
        *,
        chunk: dict[str, Any],
        step: int,
        processor_name: str | None,
        recursion_iteration: int | None,
        gathered: dict[str, Any],
        current_content_segment: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | str | None, dict[str, Any] | None]:
        """완성된 tool_call 청크 처리."""
        self._close_active_content_segment(current_content_segment)
        gathered["tool_calls"].append(chunk)
        tool_use_part = self._build_tool_use_content_part(chunk)
        if tool_use_part is not None:
            gathered["content"].append(tool_use_part)
        logger.debug("[StreamingHandler] Tool call complete: %s", chunk.get("name"))

        tool_call_id = chunk.get("id") or chunk.get("tool_call_id") or chunk.get("tool_use_id")
        tool_name = chunk.get("name")
        tool_args = chunk.get("args")
        from kait_os_main.core.execution.processor_types.llm.tool_fold import (
            sanitize_tool_fold_value_for_observability,
        )

        observable_tool_args = (
            sanitize_tool_fold_value_for_observability(tool_args)
            if self._is_stream_folded_tool(tool_name)
            else tool_args
        )

        self._record_tool_call_segment(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_args=observable_tool_args,
            provider=self._resolve_chunk_provider(chunk),
            step=step,
            processor_name=processor_name,
            metadata=(
                {"thought_signature": chunk.get("thought_signature")}
                if isinstance(chunk.get("thought_signature"), str) and chunk.get("thought_signature")
                else None
            ),
            iteration=recursion_iteration,
        )
        scheduler = getattr(self, "_streaming_tool_scheduler", None)
        if scheduler is not None and hasattr(scheduler, "observe_tool_call"):
            scheduler.observe_tool_call(chunk)
        return self._build_cognitive_segments_update_event(), None
