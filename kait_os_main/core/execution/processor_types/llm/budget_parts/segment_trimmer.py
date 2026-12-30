"""Segment-priority history compaction for prompt budget overflow recovery."""

from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import re
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
)
from kait_os_main.core.common.tool_result_summary import summarize_tool_result
from kait_os_main.core.execution.processor_types.llm.budget_parts.fold_state import (
    ReceiptFoldState,
)
from kait_os_main.core.execution.processor_types.llm.budget_parts.ontology_slots import (
    OntologyScoringEngine,
    ScoredTrimCandidate,
    TrimCandidate,
    TrimScoringContext,
)


@dataclass
class TrimPhasePlanItem:
    phase: str
    estimated_gain_tokens: int
    target_gain_tokens: int
    selected: bool
    reason: str


@dataclass
class SegmentTrimResult:
    history_messages: list[Any]
    total_tokens: int
    compacted_steps: int
    overage_tokens: int = 0
    target_gain_tokens: int = 0
    actual_gain_tokens: int = 0
    phase_plan: list[TrimPhasePlanItem] = field(default_factory=list)
    executed_phases: list[str] = field(default_factory=list)
    compacted_by_kind: dict[str, int] = field(default_factory=dict)
    compacted_by_level: dict[str, int] = field(default_factory=dict)
    protected_count: int = 0
    candidate_count: int = 0
    receipt_merge_count: int = 0
    message_count_delta: int = 0
    semantic_receipt_count: int = 0
    hollow_snapshot_count: int = 0
    bare_snapshot_marker_count: int = 0
    restored_folds: int = 0
    stopped_reason: str = "unknown"


@dataclass
class ReceiptMergeResult:
    history_messages: list[Any]
    protected_indexes: set[int]
    merged_count: int


@dataclass(frozen=True)
class TrimObjectiveSignals:
    role: str
    has_tool_calls: bool
    text_len: int
    is_failed_tool_result: bool
    failure_signal: str | None


@dataclass(frozen=True)
class TrimCoreInvariants:
    protect_latest_user_message: bool = True
    protect_compaction_summary_marker: bool = True

    def protected_indexes(self, history_messages: list[Any], role_resolver: Any, metadata_resolver: Any) -> set[int]:
        protected: set[int] = set()

        if self.protect_latest_user_message:
            for idx in range(len(history_messages) - 1, -1, -1):
                if role_resolver(history_messages[idx]) == "user":
                    protected.add(idx)
                    break

        if self.protect_compaction_summary_marker:
            for idx, message in enumerate(history_messages):
                metadata = metadata_resolver(message)
                if has_compaction_summary_boundary(metadata=metadata, content=getattr(message, "content", None)):
                    protected.add(idx)

        protected.update(
            self._recent_assistant_tool_chain_indexes(
                history_messages,
                role_resolver=role_resolver,
            )
        )
        protected.update(
            self._open_tool_pair_indexes(
                history_messages,
                role_resolver=role_resolver,
            )
        )

        return protected

    def _recent_assistant_tool_chain_indexes(self, history_messages: list[Any], role_resolver: Any) -> set[int]:
        """Protect only the bounded live tail after the latest user.

        A single active turn can contain hundreds of assistant/tool/tool_result rows during
        recursion. Protecting that whole turn forces segment trim to skip useful old tool
        receipts and pushes the system into destructive turn-block fallback. This helper
        therefore protects only a bounded tail chain, not every row after the latest user.
        """
        latest_user_index = self._latest_user_index(history_messages, role_resolver=role_resolver)
        if latest_user_index is None or latest_user_index >= len(history_messages) - 1:
            return set()

        protected: set[int] = set()
        protected_tool_ids: set[str] = set()
        limit = max(int(SegmentPriorityTrimmer._RECENT_CHAIN_PROTECTION_MESSAGES), 0)
        for idx in range(len(history_messages) - 1, -1, -1):
            if len(protected) >= limit:
                break
            role = role_resolver(history_messages[idx])
            if role not in {"assistant", "tool"}:
                break
            protected.add(idx)
            if role == "tool":
                tool_call_id = SegmentPriorityTrimmer._static_message_tool_call_id(history_messages[idx])
                if tool_call_id:
                    protected_tool_ids.add(tool_call_id)
            elif role == "assistant":
                for call in SegmentPriorityTrimmer._static_message_tool_calls(history_messages[idx]) or []:
                    call_id = SegmentPriorityTrimmer._tool_call_id_from_call(call)
                    if call_id:
                        protected_tool_ids.add(call_id)

        if protected_tool_ids:
            for idx in range(len(history_messages)):
                if idx in protected:
                    continue
                role = role_resolver(history_messages[idx])
                if role == "tool" and SegmentPriorityTrimmer._static_message_tool_call_id(history_messages[idx]) in protected_tool_ids:
                    protected.add(idx)
                elif role == "assistant":
                    call_ids = {
                        call_id
                        for call_id in (
                            SegmentPriorityTrimmer._tool_call_id_from_call(call)
                            for call in (SegmentPriorityTrimmer._static_message_tool_calls(history_messages[idx]) or [])
                        )
                        if call_id
                    }
                    if call_ids & protected_tool_ids:
                        protected.add(idx)
        return protected

    def _open_tool_pair_indexes(self, history_messages: list[Any], role_resolver: Any) -> set[int]:
        """Protect unresolved assistant tool-call anchors and their tool rows if present."""
        open_tool_ids: set[str] = set()
        for message in history_messages:
            role = role_resolver(message)
            if role == "assistant":
                for call in SegmentPriorityTrimmer._static_message_tool_calls(message) or []:
                    call_id = SegmentPriorityTrimmer._tool_call_id_from_call(call)
                    if call_id:
                        open_tool_ids.add(call_id)
            elif role == "tool":
                tool_call_id = SegmentPriorityTrimmer._static_message_tool_call_id(message)
                if tool_call_id in open_tool_ids:
                    open_tool_ids.discard(tool_call_id)
        if not open_tool_ids:
            return set()

        protected: set[int] = set()
        for idx, message in enumerate(history_messages):
            role = role_resolver(message)
            if role == "assistant":
                call_ids = {
                    call_id
                    for call_id in (
                        SegmentPriorityTrimmer._tool_call_id_from_call(call)
                        for call in (SegmentPriorityTrimmer._static_message_tool_calls(message) or [])
                    )
                    if call_id
                }
                if call_ids & open_tool_ids:
                    protected.add(idx)
            elif role == "tool":
                if SegmentPriorityTrimmer._static_message_tool_call_id(message) in open_tool_ids:
                    protected.add(idx)
        return protected

    @staticmethod
    def _latest_user_index(history_messages: list[Any], role_resolver: Any) -> int | None:
        for idx in range(len(history_messages) - 1, -1, -1):
            if role_resolver(history_messages[idx]) == "user":
                return idx
        return None


class SegmentPriorityTrimmer:
    """
    Compact verbose history payloads before dropping whole turn blocks.

    Layer contract:
    - Core invariants: latest user intent / compaction summary marker are protected.
    - Objective signals: role/tool/failure/text-size are measured without policy coupling.
    - Subjective tuning: OntologyScoringEngine applies profile-aware priority weights.
    - Decision trace: applied trim reason codes are recorded in message metadata.
    """

    _METADATA_KEY = "budget_segment_trim"
    _LEVELS: dict[str, tuple[int, ...]] = {
        "tool_result": (1200, 600, 280, 120),
        "assistant_text": (900, 420, 180),
        "assistant_with_tool_call": (600, 260, 120),
        "user_history": (700, 320, 140),
    }
    _PRIORITIES: dict[str, int] = {
        "tool_result": 0,
        "receipt_merge": 1,
        "assistant_text": 2,
        "assistant_with_tool_call": 3,
        "user_history": 4,
    }
    _RECENT_TURN_PROTECTION_WINDOW = 1  # legacy name; broad whole-turn protection is intentionally disabled.
    _RECENT_CHAIN_PROTECTION_MESSAGES = 12
    _TRIM_TRACE_KEY = "budget_trim_trace"
    _INTERNAL_SNAPSHOT_MARKER_RE = re.compile(
        r"\[(?:tool_result|assistant_text|assistant_with_tool_call|user_history|content)\s+snapshot\]",
        re.IGNORECASE,
    )
    _SEMANTIC_RECEIPT_PREFIXES = (
        "Tool receipt:",
        "Tool activity summary:",
        "Assistant history summary:",
        "Older user request summary:",
    )
    _FAILURE_STATUS_VALUES = frozenset(
        {
            "error",
            "failed",
            "failure",
            "timeout",
            "timed_out",
            "cancelled",
            "permission_denied",
            "approval_required",
            "invalid_schema",
        }
    )
    _FAILURE_TEXT_MARKERS = (
        "permission_denied",
        "approval_required",
        "schema validation failed",
        "invalid schema",
        "tool execution failed",
        "traceback",
        "exception",
    )

    def __init__(
        self,
        *,
        token_cache: Any,
        token_counter: Any,
        processor_name: str | None = None,
        processor_config: dict[str, Any] | None = None,
        fold_registry: ReceiptFoldState | None = None,
    ):
        self._token_cache = token_cache
        self._token_counter = token_counter
        self._processor_name = processor_name
        self._processor_config = processor_config if isinstance(processor_config, dict) else {}
        self._ontology_engine = OntologyScoringEngine.from_processor_config(processor_config=self._processor_config)
        self._core_invariants = TrimCoreInvariants()
        self._tuning_profile = self._resolve_tuning_profile_name()
        self._fold_registry = fold_registry

    def compact(self, *, history_messages: list[Any], remaining_budget: int) -> SegmentTrimResult:
        if not history_messages:
            return SegmentTrimResult(
                history_messages=[],
                total_tokens=0,
                compacted_steps=0,
                message_count_delta=0,
                stopped_reason="no_history",
            )

        working_history = list(history_messages)
        message_tokens = [self._count_tokens([message]) for message in working_history]
        original_tokens = sum(message_tokens)
        current_tokens = original_tokens
        if current_tokens <= remaining_budget:
            return SegmentTrimResult(
                history_messages=working_history,
                total_tokens=current_tokens,
                compacted_steps=0,
                overage_tokens=0,
                target_gain_tokens=0,
                actual_gain_tokens=0,
                message_count_delta=0,
                semantic_receipt_count=self._count_semantic_receipts(working_history),
                hollow_snapshot_count=self._count_hollow_snapshots(working_history),
                bare_snapshot_marker_count=self._count_internal_snapshot_markers(working_history),
                stopped_reason="already_within_budget",
            )

        compacted_steps = 0
        compacted_by_kind: dict[str, int] = {}
        compacted_by_level: dict[str, int] = {}
        overage_tokens = max(current_tokens - remaining_budget, 0)
        phase_plan = self._build_phase_plan(
            history_messages=working_history,
            message_tokens=message_tokens,
            remaining_budget=remaining_budget,
            current_tokens=current_tokens,
        )
        executed_phases: list[str] = []
        latest_user_text = self._latest_user_text(working_history)
        protected_indexes = self._core_invariants.protected_indexes(
            working_history,
            role_resolver=self._message_role,
            metadata_resolver=self._message_metadata,
        )
        merge_result = self._merge_old_tool_receipts(
            history_messages=working_history,
            protected_indexes=protected_indexes,
        )
        if merge_result is not None:
            working_history = merge_result.history_messages
            protected_indexes = merge_result.protected_indexes
            message_tokens = [self._count_tokens([message]) for message in working_history]
            current_tokens = sum(message_tokens)
            compacted_steps += merge_result.merged_count
            compacted_by_kind["receipt_merge"] = merge_result.merged_count
            compacted_by_level["receipt_merge:0"] = merge_result.merged_count
            executed_phases.append("receipt_merge")
        # Monotonic-decay restore pass: re-apply last iteration's folds before
        # any new trimming, so the same past always folds to the same receipt —
        # never shallower, never reshaped. Runs only in the trim regime (a
        # prompt that fits entirely keeps full fidelity by contract) and is
        # deliberately placed AFTER the receipt-merge pass so restored receipts
        # cannot activate the dormant merge path (merging collapses per-call
        # tool rows, which risks provider tool_call pairing violations).
        restored_folds, current_tokens = self._restore_registry_folds(
            working_history=working_history,
            message_tokens=message_tokens,
            protected_indexes=protected_indexes,
            current_tokens=current_tokens,
        )
        candidates = self._collect_candidates(
            history_messages=working_history,
            message_tokens=message_tokens,
            protected_indexes=protected_indexes,
        )
        scored_candidates = self._score_candidates(
            candidates=candidates,
            remaining_budget=remaining_budget,
            current_tokens=current_tokens,
            latest_user_text=latest_user_text,
        )
        ranked_heap: list[tuple[float, int, ScoredTrimCandidate]] = [
            (scored.score, order, scored) for order, scored in enumerate(scored_candidates)
        ]
        heapq.heapify(ranked_heap)
        next_order = len(ranked_heap)
        candidate_count = len(candidates)

        while current_tokens > remaining_budget and ranked_heap:
            _, _, ranked = heapq.heappop(ranked_heap)
            candidate = ranked.candidate
            idx = candidate.index
            if idx < 0 or idx >= len(working_history) or idx in protected_indexes:
                continue

            message = working_history[idx]
            role = self._message_role(message)
            has_tool_calls = bool(self._message_tool_calls(message))
            kind = self._infer_kind(message, role=role, has_tool_calls=has_tool_calls)
            if kind != candidate.kind:
                continue

            current_level = self._resolve_next_level_index(message, kind)
            while current_level is not None:
                applied_step, updated_tokens = self._apply_trim_step(
                    message=message,
                    kind=kind,
                    level_index=current_level,
                    before_tokens=message_tokens[idx],
                    reason_codes=ranked.reason_codes,
                )
                if applied_step:
                    token_delta = updated_tokens - message_tokens[idx]
                    message_tokens[idx] = updated_tokens
                    current_tokens = max(current_tokens + token_delta, 0)
                    compacted_steps += 1
                    compacted_by_kind[kind] = compacted_by_kind.get(kind, 0) + 1
                    if kind not in executed_phases:
                        executed_phases.append(kind)
                    level_key = f"{kind}:{current_level}"
                    compacted_by_level[level_key] = compacted_by_level.get(level_key, 0) + 1

                    next_candidate = self._build_candidate(
                        history_messages=working_history,
                        message_tokens=message_tokens,
                        protected_indexes=protected_indexes,
                        index=idx,
                    )
                    if next_candidate is not None:
                        next_scored = self._score_candidate(
                            candidate=next_candidate,
                            remaining_budget=remaining_budget,
                            current_tokens=current_tokens,
                            latest_user_text=latest_user_text,
                        )
                        heapq.heappush(ranked_heap, (next_scored.score, next_order, next_scored))
                        next_order += 1
                    break
                current_level = self._next_level_index_for_kind(kind, current_level)

        semantic_receipt_count = self._count_semantic_receipts(working_history)
        hollow_snapshot_count = self._count_hollow_snapshots(working_history)
        bare_snapshot_marker_count = self._count_internal_snapshot_markers(working_history)
        message_count_delta = len(history_messages) - len(working_history)
        if current_tokens <= remaining_budget:
            stopped_reason = "within_budget_with_receipts" if semantic_receipt_count else "within_budget"
        else:
            stopped_reason = "no_more_segment_candidates"
        return SegmentTrimResult(
            history_messages=working_history,
            total_tokens=current_tokens,
            compacted_steps=compacted_steps,
            overage_tokens=overage_tokens,
            target_gain_tokens=overage_tokens,
            actual_gain_tokens=max(original_tokens - current_tokens, 0),
            phase_plan=phase_plan,
            executed_phases=executed_phases,
            compacted_by_kind=compacted_by_kind,
            compacted_by_level=compacted_by_level,
            protected_count=len(protected_indexes),
            candidate_count=candidate_count,
            receipt_merge_count=compacted_by_kind.get("receipt_merge", 0),
            message_count_delta=message_count_delta,
            semantic_receipt_count=semantic_receipt_count,
            hollow_snapshot_count=hollow_snapshot_count,
            bare_snapshot_marker_count=bare_snapshot_marker_count,
            restored_folds=restored_folds,
            stopped_reason=stopped_reason,
        )

    def _fold_identity_for_message(self, message: Any, *, kind: str) -> str | None:
        if self._fold_registry is None:
            return None
        tool_call_id: str | None = None
        if kind == "tool_result":
            tool_call_id = self._message_tool_call_id(message)
        elif kind == "assistant_with_tool_call":
            for call in self._message_tool_calls(message) or []:
                tool_call_id = self._tool_call_id_from_call(call)
                if tool_call_id:
                    break
        return ReceiptFoldState.identity_for(
            kind=kind,
            tool_call_id=tool_call_id,
            original_text=self._audit_text(self._message_content(message)),
        )

    def _record_fold(self, *, message: Any, kind: str, level_index: int, text: str, identity: str | None = None) -> None:
        if self._fold_registry is None:
            return
        resolved_identity = identity
        if resolved_identity is None:
            resolved_identity = self._fold_identity_for_message(message, kind=kind)
        self._fold_registry.record(resolved_identity, kind=kind, level_index=level_index, text=text)

    def _restore_registry_folds(
        self,
        *,
        working_history: list[Any],
        message_tokens: list[int],
        protected_indexes: set[int],
        current_tokens: int,
    ) -> tuple[int, int]:
        """Re-apply previously decided folds to a freshly projected history.

        Identity is computed from the ORIGINAL (unfolded) content, so a fresh
        projection of the same source message reaches the same registry entry.
        Protected segments are skipped: protection semantics (full fidelity for
        the live tail / user intent) outrank fold stability.
        """
        if self._fold_registry is None or len(self._fold_registry) == 0:
            return 0, current_tokens

        restored = 0
        for idx, message in enumerate(working_history):
            if idx in protected_indexes:
                continue
            role = self._message_role(message)
            kind = self._infer_kind(message, role=role)
            if kind is None:
                continue
            if self._has_snapshot_metadata(message, kind=kind):
                # Already folded within this projection (should not normally
                # happen before trimming, but never regress an applied fold).
                continue
            identity = self._fold_identity_for_message(message, kind=kind)
            entry = self._fold_registry.get(identity)
            if entry is None or entry.kind != kind:
                continue
            before_tokens = message_tokens[idx] if idx < len(message_tokens) else self._count_tokens([message])
            self._set_message_content(message, [{"type": "text", "text": entry.text}])
            metadata = self._message_metadata(message)
            levels = self._LEVELS.get(kind) or ()
            metadata[self._METADATA_KEY] = {
                "kind": kind,
                "level_index": entry.level_index,
                "max_chars": levels[entry.level_index] if entry.level_index < len(levels) else 0,
                "profile": self._tuning_profile,
                "restored_from_registry": True,
                "fold_identity": identity,
            }
            metadata[self._TRIM_TRACE_KEY] = {
                "kind": kind,
                "level_index": entry.level_index,
                "profile": self._tuning_profile,
                "reason_codes": ["registry_restore"],
            }
            self._set_message_metadata(message, metadata)
            after_tokens = self._count_tokens([message])
            message_tokens[idx] = after_tokens
            current_tokens = max(current_tokens + (after_tokens - before_tokens), 0)
            restored += 1
        return restored, current_tokens

    def _build_phase_plan(
        self,
        *,
        history_messages: list[Any],
        message_tokens: list[int],
        remaining_budget: int,
        current_tokens: int,
    ) -> list[TrimPhasePlanItem]:
        overage_tokens = max(current_tokens - remaining_budget, 0)
        if overage_tokens <= 0:
            return []

        protected_indexes = self._core_invariants.protected_indexes(
            history_messages,
            role_resolver=self._message_role,
            metadata_resolver=self._message_metadata,
        )
        candidates = [
            candidate
            for idx in range(len(history_messages))
            if (
                candidate := self._build_candidate(
                    history_messages=history_messages,
                    message_tokens=message_tokens,
                    protected_indexes=protected_indexes,
                    index=idx,
                )
            )
            is not None
        ]
        estimate_by_kind: dict[str, int] = {
            "receipt_merge": self._estimate_receipt_merge_gain(
                history_messages=history_messages,
                protected_indexes=protected_indexes,
            ),
            "tool_result": 0,
            "assistant_text": 0,
            "assistant_with_tool_call": 0,
            "user_history": 0,
        }
        for candidate in candidates:
            estimate_by_kind[candidate.kind] = estimate_by_kind.get(candidate.kind, 0) + self._estimate_candidate_gain(
                candidate=candidate,
                message_tokens=message_tokens,
            )

        phase_order = [
            "receipt_merge",
            "tool_result",
            "assistant_text",
            "assistant_with_tool_call",
            "user_history",
        ]
        remaining_target = overage_tokens
        plan: list[TrimPhasePlanItem] = []
        for phase in phase_order:
            estimated = max(int(estimate_by_kind.get(phase, 0)), 0)
            selected = remaining_target > 0 and estimated > 0
            target = min(estimated, remaining_target) if selected else 0
            if selected:
                remaining_target = max(remaining_target - target, 0)
            if phase == "receipt_merge":
                reason = "reduce_message_count_before_token_trimming" if selected else "no_mergeable_old_receipts"
            elif selected:
                reason = "minimal_loss_phase_selected"
            else:
                reason = "not_needed_or_no_gain"
            plan.append(
                TrimPhasePlanItem(
                    phase=phase,
                    estimated_gain_tokens=estimated,
                    target_gain_tokens=target,
                    selected=selected,
                    reason=reason,
                )
            )
        if remaining_target > 0:
            plan.append(
                TrimPhasePlanItem(
                    phase="turn_block_fallback",
                    estimated_gain_tokens=remaining_target,
                    target_gain_tokens=remaining_target,
                    selected=True,
                    reason="segment_phases_estimated_insufficient",
                )
            )
        return plan

    def _estimate_candidate_gain(self, *, candidate: TrimCandidate, message_tokens: list[int]) -> int:
        before = message_tokens[candidate.index] if 0 <= candidate.index < len(message_tokens) else 0
        levels = self._LEVELS.get(candidate.kind) or ()
        if candidate.level_index >= len(levels):
            return 0
        target_chars = levels[candidate.level_index]
        rough_after = min(before, max(target_chars // 4, 16) + 48)
        return max(before - rough_after, 0)

    def _estimate_receipt_merge_gain(self, *, history_messages: list[Any], protected_indexes: set[int]) -> int:
        gain = 0
        idx = 0
        while idx < len(history_messages):
            if idx in protected_indexes or self._message_role(history_messages[idx]) != "tool":
                idx += 1
                continue
            group_tokens = 0
            group_count = 0
            while idx < len(history_messages):
                if idx in protected_indexes or self._message_role(history_messages[idx]) != "tool":
                    break
                if not self._is_semantic_receipt_message(history_messages[idx]):
                    break
                group_tokens += self._count_tokens([history_messages[idx]])
                group_count += 1
                idx += 1
            if group_count >= 2:
                estimated_after = max(80, group_count * 32)
                gain += max(group_tokens - estimated_after, 0)
            elif group_count == 0:
                idx += 1
        return gain

    def _merge_old_tool_receipts(
        self,
        *,
        history_messages: list[Any],
        protected_indexes: set[int],
    ) -> ReceiptMergeResult | None:
        if len(history_messages) < 2:
            return None

        new_history: list[Any] = []
        new_protected: set[int] = set()
        idx_map: dict[int, int] = {}
        merged_count = 0
        idx = 0
        while idx < len(history_messages):
            if idx in protected_indexes or self._message_role(history_messages[idx]) != "tool":
                idx_map[idx] = len(new_history)
                new_history.append(history_messages[idx])
                idx += 1
                continue

            group_start = idx
            group: list[Any] = []
            while idx < len(history_messages):
                if idx in protected_indexes or self._message_role(history_messages[idx]) != "tool":
                    break
                if not self._is_semantic_receipt_message(history_messages[idx]):
                    break
                group.append(history_messages[idx])
                idx += 1

            if len(group) < 2:
                idx = group_start
                idx_map[idx] = len(new_history)
                new_history.append(history_messages[idx])
                idx += 1
                continue

            merged_message = self._make_merged_tool_receipt(group)
            merged_index = len(new_history)
            for old_idx in range(group_start, group_start + len(group)):
                idx_map[old_idx] = merged_index
            new_history.append(merged_message)
            merged_count += len(group) - 1

        if merged_count <= 0:
            return None

        for old_idx in protected_indexes:
            mapped = idx_map.get(old_idx)
            if mapped is not None:
                new_protected.add(mapped)
        return ReceiptMergeResult(
            history_messages=new_history,
            protected_indexes=new_protected,
            merged_count=merged_count,
        )

    def _make_merged_tool_receipt(self, messages: list[Any]) -> Any:
        lines = ["Tool activity summary:"]
        tool_names: list[str] = []
        issues: list[str] = []
        summaries: list[str] = []
        tool_call_ids: list[str] = []
        for message in messages:
            tool_name = self._message_tool_name(message)
            if tool_name and tool_name not in tool_names:
                tool_names.append(tool_name)
            tool_call_id = self._message_tool_call_id(message)
            if tool_call_id:
                tool_call_ids.append(tool_call_id)
            text = self._audit_text(self._message_content(message))
            summary = self._semantic_summary_source(text) or text.strip()
            if summary:
                summaries.append(summary)
            failed, failure_signal = self._detect_tool_failure_signal(message)
            if failed and failure_signal and failure_signal not in issues:
                issues.append(failure_signal)
        if tool_names:
            lines.append(f"- tools: {', '.join(tool_names[:6])}")
        if tool_call_ids:
            lines.append(f"- merged_tool_calls: {len(tool_call_ids)}")
        if issues:
            lines.append(f"- known_issues: {', '.join(issues[:4])}")
        for order, summary in enumerate(summaries[:6], start=1):
            compact = summarize_tool_result(summary, max_len=220)
            lines.append(f"- receipt_{order}: {self._sanitize_model_visible_summary(compact)}")
        merged_metadata = {
            "budget_tool_receipt_merge": {
                "source_count": len(messages),
                "tool_call_ids": tool_call_ids[:20],
            }
        }
        prototype = messages[0]
        if hasattr(prototype, "__class__") and hasattr(prototype.__class__, "tool"):
            return prototype.__class__.tool(
                "\n".join(lines),
                tool_call_id=self._message_tool_call_id(prototype) or "merged_tool_receipts",
                name="tool_receipt_merge",
                metadata=merged_metadata,
            )
        return {
            "role": "tool",
            "content": "\n".join(lines),
            "tool_call_id": self._message_tool_call_id(prototype) or "merged_tool_receipts",
            "name": "tool_receipt_merge",
            "metadata": merged_metadata,
        }

    def _is_semantic_receipt_message(self, message: Any) -> bool:
        text = self._audit_text(self._message_content(message)).strip()
        return text.startswith("Tool receipt:") or text.startswith("Tool activity summary:")

    def _next_level_index_for_kind(self, kind: str, current_level: int) -> int | None:
        levels = self._LEVELS.get(kind)
        if not levels:
            return None
        next_level = current_level + 1
        if next_level >= len(levels):
            return None
        return next_level

    def _collect_candidates(
        self,
        *,
        history_messages: list[Any],
        message_tokens: list[int],
        protected_indexes: set[int],
    ) -> list[TrimCandidate]:
        candidates: list[TrimCandidate] = []
        for idx, _message in enumerate(history_messages):
            candidate = self._build_candidate(
                history_messages=history_messages,
                message_tokens=message_tokens,
                protected_indexes=protected_indexes,
                index=idx,
            )
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    def _build_candidate(
        self,
        *,
        history_messages: list[Any],
        message_tokens: list[int],
        protected_indexes: set[int],
        index: int,
    ) -> TrimCandidate | None:
        if index in protected_indexes or index < 0 or index >= len(history_messages):
            return None

        message = history_messages[index]
        role = self._message_role(message)
        has_tool_calls = bool(self._message_tool_calls(message))
        kind = self._infer_kind(message, role=role, has_tool_calls=has_tool_calls)
        if kind is None:
            return None
        level_index = self._resolve_next_level_index(message, kind)
        if level_index is None:
            return None
        priority = self._PRIORITIES.get(kind, 99)
        signals = self._build_objective_signals(
            message=message,
            kind=kind,
            role=role,
            has_tool_calls=has_tool_calls,
            token_hint=message_tokens[index] if index < len(message_tokens) else None,
        )
        return TrimCandidate(
            index=index,
            kind=kind,
            level_index=level_index,
            message=message,
            role=signals.role,
            has_tool_calls=signals.has_tool_calls,
            text_len=signals.text_len,
            already_snapshotted=self._has_snapshot_metadata(message, kind=kind),
            base_priority=priority,
            is_failed_tool_result=signals.is_failed_tool_result,
            failure_signal=signals.failure_signal,
        )

    def _score_candidates(
        self,
        *,
        candidates: list[TrimCandidate],
        remaining_budget: int,
        current_tokens: int,
        latest_user_text: str,
    ) -> list[ScoredTrimCandidate]:
        return [
            self._score_candidate(
                candidate=candidate,
                remaining_budget=remaining_budget,
                current_tokens=current_tokens,
                latest_user_text=latest_user_text,
            )
            for candidate in candidates
        ]

    def _score_candidate(
        self,
        *,
        candidate: TrimCandidate,
        remaining_budget: int,
        current_tokens: int,
        latest_user_text: str,
    ) -> ScoredTrimCandidate:
        context = TrimScoringContext(
            remaining_budget=remaining_budget,
            current_tokens=current_tokens,
            latest_user_text=latest_user_text,
            processor_name=self._processor_name,
            processor_config=self._processor_config,
        )
        return self._ontology_engine.score_candidate_with_reasons(candidate=candidate, context=context)

    def _build_objective_signals(
        self,
        *,
        message: Any,
        kind: str,
        role: str,
        has_tool_calls: bool,
        token_hint: int | None,
    ) -> TrimObjectiveSignals:
        is_failed_tool_result = False
        failure_signal: str | None = None
        if kind == "tool_result":
            is_failed_tool_result, failure_signal = self._detect_tool_failure_signal(message)
        return TrimObjectiveSignals(
            role=role,
            has_tool_calls=has_tool_calls,
            text_len=self._estimate_candidate_text_len(message=message, kind=kind, token_hint=token_hint),
            is_failed_tool_result=is_failed_tool_result,
            failure_signal=failure_signal,
        )

    def _apply_trim_step(
        self,
        *,
        message: Any,
        kind: str,
        level_index: int,
        before_tokens: int | None = None,
        reason_codes: tuple[str, ...] | None = None,
    ) -> tuple[bool, int]:
        original_tokens = (
            before_tokens
            if isinstance(before_tokens, int) and before_tokens >= 0
            else self._count_tokens([message])
        )
        old_content = self._message_content(message)
        metadata_present, old_metadata = self._message_metadata_state(message)

        # Fold identity must come from the ORIGINAL content; when deepening an
        # already-folded message the original is gone, so reuse the identity
        # captured at the first fold (stored in the trim metadata).
        prior_snapshot = self._message_metadata(message).get(self._METADATA_KEY)
        if isinstance(prior_snapshot, dict) and prior_snapshot.get("fold_identity"):
            fold_identity = str(prior_snapshot["fold_identity"])
        else:
            fold_identity = self._fold_identity_for_message(message, kind=kind)

        new_text = self._build_snapshot_text(message=message, kind=kind, level_index=level_index)
        self._set_message_content(message, [{"type": "text", "text": new_text}])
        new_metadata = self._message_metadata(message)
        new_metadata[self._METADATA_KEY] = {
            "kind": kind,
            "level_index": level_index,
            "max_chars": self._LEVELS.get(kind, (0,))[level_index],
            "profile": self._tuning_profile,
        }
        if fold_identity:
            new_metadata[self._METADATA_KEY]["fold_identity"] = fold_identity
        if reason_codes:
            new_metadata[self._METADATA_KEY]["reason_codes"] = list(reason_codes)
        new_metadata[self._TRIM_TRACE_KEY] = {
            "kind": kind,
            "level_index": level_index,
            "profile": self._tuning_profile,
            "reason_codes": list(reason_codes or ()),
        }
        self._set_message_metadata(message, new_metadata)

        after_tokens = self._count_tokens([message])
        if after_tokens < original_tokens:
            self._record_fold(
                message=message, kind=kind, level_index=level_index, text=new_text, identity=fold_identity
            )
            return True, after_tokens
        if kind == "assistant_with_tool_call" and after_tokens == original_tokens:
            # Metadata-only receipt is still a successful hygiene step: it removes
            # model-visible synthetic prose while preserving the tool-call anchor.
            self._record_fold(
                message=message, kind=kind, level_index=level_index, text=new_text, identity=fold_identity
            )
            return True, after_tokens

        # Revert when this step did not reduce tokens.
        self._set_message_content(message, old_content if old_content is not None else [])
        self._restore_message_metadata(message, present=metadata_present, value=old_metadata)
        return False, original_tokens

    def _build_snapshot_text(self, *, message: Any, kind: str, level_index: int) -> str:
        level_values = self._LEVELS.get(kind)
        if not level_values:
            return "[content snapshot]\n[content omitted]"

        max_chars = level_values[level_index]
        raw_content = self._message_content(message)

        if kind == "tool_result":
            return self._build_tool_receipt_text(message=message, raw_content=raw_content, max_chars=max_chars)

        existing_summary_source = self._semantic_summary_source(raw_content)
        if existing_summary_source is not None:
            source = existing_summary_source
        else:
            raw_text = extract_text(raw_content)
            source = raw_text if raw_text.strip() else raw_content
        summary = summarize_tool_result(source, max_len=max_chars)
        summary_text = self._sanitize_model_visible_summary(summary)

        if kind == "assistant_with_tool_call":
            return self._build_assistant_tool_activity_metadata_receipt(message=message, summary_text=summary_text)
        if kind == "assistant_text":
            return f"Assistant history summary:\n- summary: {summary_text}"
        if kind == "user_history":
            return f"Older user request summary:\n- summary: {summary_text}"
        return f"History summary:\n- summary: {summary_text}"

    def _build_tool_receipt_text(self, *, message: Any, raw_content: Any, max_chars: int) -> str:
        existing_summary_source = self._semantic_summary_source(raw_content)
        source = existing_summary_source if existing_summary_source is not None else raw_content
        if existing_summary_source is None and not isinstance(raw_content, str):
            lifted_text = self._audit_text(raw_content).strip()
            if lifted_text:
                source = lifted_text
        summary = summarize_tool_result(source, max_len=max_chars)
        summary_text = self._sanitize_model_visible_summary(summary)
        lines = ["Tool receipt:"]
        tool_name = self._message_tool_name(message)
        if tool_name:
            lines.append(f"- tool: {tool_name}")
        tool_call_id = self._message_tool_call_id(message)
        if tool_call_id:
            lines.append(f"- tool_call_id: {tool_call_id}")
        failed, failure_signal = self._detect_tool_failure_signal(message)
        lines.append(f"- result: {'failed' if failed else 'summarized'}")
        if failure_signal:
            lines.append(f"- known issue: {failure_signal}")
        lines.append(f"- summary: {summary_text}")
        return "\n".join(lines)

    def _build_assistant_tool_activity_metadata_receipt(self, *, message: Any, summary_text: str) -> str:
        """
        Preserve assistant tool-call ordering without adding synthetic visible prose.

        Assistant messages with tool_calls are structural anchors for provider replay. A visible
        "Assistant tool activity summary" message becomes noisy conversation content and can
        recursively dominate the prompt. Keep a tiny placeholder instead and store the human
        receipt in metadata only.
        """
        metadata = self._message_metadata(message)
        tool_calls = self._message_tool_calls(message) or []
        tool_names: list[str] = []
        for call in tool_calls[:4]:
            if not isinstance(call, dict):
                continue
            name = call.get("name")
            if not name and isinstance(call.get("function"), dict):
                name = call["function"].get("name")
            if name:
                tool_names.append(str(name))
        requested_tools = tool_names or ([f"{len(tool_calls)} call(s)"] if tool_calls else [])
        metadata["budget_assistant_tool_activity_receipt"] = {
            "requested_tools": requested_tools,
            "summary": summary_text,
            "model_visible": False,
        }
        self._set_message_metadata(message, metadata)
        return ""

    def _sanitize_model_visible_summary(self, summary: Any) -> str:
        summary_text = str(summary or "").strip() or "content omitted"
        summary_text = self._INTERNAL_SNAPSHOT_MARKER_RE.sub("", summary_text).strip()
        nested_summary = self._semantic_summary_source(summary_text)
        if nested_summary is not None:
            summary_text = nested_summary.strip()
        return summary_text or "content omitted"

    def _semantic_summary_source(self, value: Any) -> str | None:
        text = self._audit_text(value).strip()
        if not text or not any(text.startswith(prefix) for prefix in self._SEMANTIC_RECEIPT_PREFIXES):
            return None
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("- summary:"):
                first = stripped.removeprefix("- summary:").strip()
                rest = [item.strip() for item in lines[idx + 1 :] if item.strip()]
                joined = "\n".join(([first] if first else []) + rest).strip()
                return joined or "content omitted"
        body = [line.strip() for line in lines[1:] if line.strip()]
        return "\n".join(body).strip() or "content omitted"

    def _count_semantic_receipts(self, history_messages: list[Any]) -> int:
        count = 0
        for message in history_messages:
            text = self._audit_text(self._message_content(message)).strip()
            if any(text.startswith(prefix) for prefix in self._SEMANTIC_RECEIPT_PREFIXES):
                count += 1
        return count

    def _count_hollow_snapshots(self, history_messages: list[Any]) -> int:
        count = 0
        for message in history_messages:
            text = self._audit_text(self._message_content(message)).strip()
            if not text:
                continue
            if self._INTERNAL_SNAPSHOT_MARKER_RE.fullmatch(text):
                count += 1
                continue
            if self._INTERNAL_SNAPSHOT_MARKER_RE.search(text) and len(text.splitlines()) <= 2:
                count += 1
        return count

    def _count_internal_snapshot_markers(self, history_messages: list[Any]) -> int:
        count = 0
        for message in history_messages:
            text = self._audit_text(self._message_content(message))
            if self._INTERNAL_SNAPSHOT_MARKER_RE.search(text):
                count += 1
        return count

    def _audit_text(self, value: Any) -> str:
        """Cheap text lift for trim-quality audits without full multimodal extraction."""
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts: list[str] = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                    continue
                if isinstance(item, dict):
                    text = item.get("text")
                    if isinstance(text, str):
                        parts.append(text)
            return "\n".join(parts)
        if isinstance(value, dict):
            text = value.get("text")
            if isinstance(text, str):
                return text
        return ""

    def _resolve_next_level_index(self, message: Any, kind: str) -> int | None:
        levels = self._LEVELS.get(kind)
        if not levels:
            return None

        snapshot = self._message_metadata(message).get(self._METADATA_KEY)
        if isinstance(snapshot, dict) and str(snapshot.get("kind")) == kind:
            current_idx = self._parse_int(snapshot.get("level_index"))
            if current_idx is None:
                return 0
            next_idx = current_idx + 1
            return next_idx if 0 <= next_idx < len(levels) else None
        return 0

    def _has_snapshot_metadata(self, message: Any, *, kind: str) -> bool:
        snapshot = self._message_metadata(message).get(self._METADATA_KEY)
        return isinstance(snapshot, dict) and str(snapshot.get("kind")) == kind

    def _infer_kind(
        self,
        message: Any,
        *,
        role: str | None = None,
        has_tool_calls: bool | None = None,
    ) -> str | None:
        role = role if isinstance(role, str) else self._message_role(message)
        if role == "tool":
            return "tool_result"
        if role == "assistant":
            tool_call_flag = has_tool_calls if isinstance(has_tool_calls, bool) else bool(self._message_tool_calls(message))
            return "assistant_with_tool_call" if tool_call_flag else "assistant_text"
        if role == "user":
            return "user_history"
        return None

    def _estimate_candidate_text_len(self, *, message: Any, kind: str, token_hint: int | None) -> int:
        if isinstance(token_hint, int) and token_hint > 0:
            return token_hint * 4
        if kind == "tool_result":
            content = self._message_content(message)
            return len(str(content)) if content is not None else 0
        return len(extract_text(self._message_content(message)))

    def _detect_tool_failure_signal(self, message: Any) -> tuple[bool, str | None]:
        metadata_signal = self._failure_signal_from_value(self._message_metadata(message))
        if metadata_signal:
            return True, metadata_signal
        content_signal = self._failure_signal_from_value(self._message_content(message))
        if content_signal:
            return True, content_signal
        return False, None

    def _failure_signal_from_value(self, value: Any, *, depth: int = 0) -> str | None:
        if value is None or depth > 2:
            return None

        if isinstance(value, dict):
            for key in ("error", "errors", "exception", "traceback", "tool_error"):
                payload = value.get(key)
                if payload not in (None, "", [], {}):
                    return key

            status = value.get("status")
            if self._status_is_failure(status):
                return f"status:{str(status).strip().lower()}"

            for key in ("success", "ok"):
                if key in value and value.get(key) is False:
                    return key

            for key in ("result", "output", "content", "message", "detail", "text"):
                if key in value:
                    nested_signal = self._failure_signal_from_value(value.get(key), depth=depth + 1)
                    if nested_signal:
                        return nested_signal
            return None

        if isinstance(value, list):
            for item in value[:3]:
                nested_signal = self._failure_signal_from_value(item, depth=depth + 1)
                if nested_signal:
                    return nested_signal
            return None

        if isinstance(value, str):
            lowered = value[:240].strip().lower()
            for marker in self._FAILURE_TEXT_MARKERS:
                if marker in lowered:
                    return marker
            return None

        return None

    @classmethod
    def _status_is_failure(cls, status: Any) -> bool:
        if not isinstance(status, str):
            return False
        return status.strip().lower() in cls._FAILURE_STATUS_VALUES

    def _resolve_tuning_profile_name(self) -> str:
        token_settings = self._processor_config.get("token_settings")
        if isinstance(token_settings, dict):
            for key in ("trim_profile", "history_trim_profile"):
                raw = token_settings.get(key)
                if isinstance(raw, str) and raw.strip():
                    return raw.strip().lower()
        for key in ("trim_profile", "history_trim_profile"):
            raw = self._processor_config.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip().lower()
        return "balanced"

    def _latest_user_text(self, history_messages: list[Any]) -> str:
        for message in reversed(history_messages):
            if self._message_role(message) == "user":
                return extract_text(self._message_content(message))
        return ""

    def _count_tokens(self, messages: list[Any]) -> int:
        return int(self._token_cache.count_messages_tokens(messages, self._token_counter))

    @staticmethod
    def _parse_int(value: Any) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            try:
                return int(float(stripped))
            except ValueError:
                return None
        return None

    @staticmethod
    def _message_role(message: Any) -> str:
        if hasattr(message, "role"):
            return str(getattr(message, "role") or "")
        if isinstance(message, dict):
            return str(message.get("role") or "")
        return ""

    @staticmethod
    def _message_content(message: Any) -> Any:
        if hasattr(message, "content"):
            return getattr(message, "content")
        if isinstance(message, dict):
            return message.get("content")
        return None

    @staticmethod
    def _set_message_content(message: Any, content: list[dict[str, Any]]) -> None:
        if hasattr(message, "content"):
            setattr(message, "content", content)
            return
        if isinstance(message, dict):
            message["content"] = content

    @staticmethod
    def _message_tool_name(message: Any) -> str | None:
        if hasattr(message, "name"):
            name = getattr(message, "name")
        elif isinstance(message, dict):
            name = message.get("name")
        else:
            name = None
        if isinstance(name, str) and name.strip():
            return name.strip()
        return None

    @staticmethod
    def _message_tool_call_id(message: Any) -> str | None:
        if hasattr(message, "tool_call_id"):
            tool_call_id = getattr(message, "tool_call_id")
        elif isinstance(message, dict):
            tool_call_id = message.get("tool_call_id")
        else:
            tool_call_id = None
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            return tool_call_id.strip()
        return None

    @staticmethod
    def _static_message_text(message: Any) -> str:
        if hasattr(message, "content"):
            content = getattr(message, "content")
        elif isinstance(message, dict):
            content = message.get("content")
        else:
            content = None
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            return "\n".join(parts)
        if isinstance(content, dict) and isinstance(content.get("text"), str):
            return content["text"]
        return ""

    @staticmethod
    def _static_message_tool_call_id(message: Any) -> str | None:
        if hasattr(message, "tool_call_id"):
            tool_call_id = getattr(message, "tool_call_id")
        elif isinstance(message, dict):
            tool_call_id = message.get("tool_call_id")
        else:
            tool_call_id = None
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            return tool_call_id.strip()
        return None

    @staticmethod
    def _static_message_tool_calls(message: Any) -> list[dict[str, Any]] | None:
        if hasattr(message, "tool_calls"):
            tool_calls = getattr(message, "tool_calls")
        elif isinstance(message, dict):
            tool_calls = message.get("tool_calls")
        else:
            tool_calls = None
        return tool_calls if isinstance(tool_calls, list) else None

    @staticmethod
    def _tool_call_id_from_call(call: Any) -> str | None:
        if not isinstance(call, dict):
            return None
        for key in ("id", "tool_call_id"):
            value = call.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _message_tool_calls(message: Any) -> list[dict[str, Any]] | None:
        if hasattr(message, "tool_calls"):
            tool_calls = getattr(message, "tool_calls")
        elif isinstance(message, dict):
            tool_calls = message.get("tool_calls")
        else:
            tool_calls = None
        return tool_calls if isinstance(tool_calls, list) else None

    @staticmethod
    def _message_metadata(message: Any) -> dict[str, Any]:
        metadata = None
        if hasattr(message, "metadata"):
            metadata = getattr(message, "metadata")
        elif isinstance(message, dict):
            metadata = message.get("metadata")
        return dict(metadata) if isinstance(metadata, dict) else {}

    @staticmethod
    def _message_metadata_state(message: Any) -> tuple[bool, Any]:
        if hasattr(message, "metadata"):
            return True, getattr(message, "metadata")
        if isinstance(message, dict) and "metadata" in message:
            return True, message.get("metadata")
        return False, None

    @staticmethod
    def _set_message_metadata(message: Any, metadata: dict[str, Any]) -> None:
        if hasattr(message, "metadata"):
            setattr(message, "metadata", metadata)
            return
        if isinstance(message, dict):
            message["metadata"] = metadata

    @staticmethod
    def _restore_message_metadata(message: Any, *, present: bool, value: Any) -> None:
        if hasattr(message, "metadata"):
            setattr(message, "metadata", value if present else None)
            return
        if isinstance(message, dict):
            if present:
                message["metadata"] = value
            else:
                message.pop("metadata", None)
