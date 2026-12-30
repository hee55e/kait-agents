"""History actor metadata predicates: synthetic actors, runtime-internal prompts, owner steering signals."""

# quality-gate: allow-any because=pure relocation from core/common/session_compaction_manager.py (2026-09-03); the compaction payload boundary is untyped upstream

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.message_actor import (
    DIRECT_CALLING_AI_DELEGATE_SOURCE,
    DIRECT_CALLING_AI_STEERING_SOURCE,
    NON_FINAL_BOUNDARY_SOURCES,
    is_non_final_actor_boundary_metadata,
    is_synthetic_history_actor_prompt,
    resolve_trusted_direct_calling_ai_actor,
)
from kait_os_main.schemas.message import Message

_HISTORY_ACTOR_PREFIX = "[history_actor "


_SYNTHETIC_HISTORY_ACTOR_KINDS = frozenset({"resident_ai", "worker_fact", "tool_result"})


# owner steering을 활성 프롬프트 후보로 되살릴 때 제거해도 되는 steering 고유
# 신호. 이 외의 non-final boundary 신호는 계속 배제 사유로 남는다.
_OWNER_STEERING_SIGNAL_SOURCES = frozenset({"execution_runner_input_injection_consumed"})


_OWNER_STEERING_SIGNAL_TRANSITIONS = frozenset({"input_injection_reignition", "pending_input_wake"})


class HistoryActorMetadataMixin:
    @staticmethod
    def _has_synthetic_actor_metadata(metadata: Any) -> bool:
        if not isinstance(metadata, dict):
            return False
        for actor_key in ("actor", "ingress_actor"):
            actor = metadata.get(actor_key)
            if not isinstance(actor, dict):
                continue
            actor_kind = str(actor.get("kind") or actor.get("type") or "").strip().lower()
            if actor_kind in _SYNTHETIC_HISTORY_ACTOR_KINDS or actor.get("synthetic") is True:
                return True
        return False

    @staticmethod
    def _normalize_request_source(value: Any) -> str:
        return str(value or "").strip().lower().replace("-", "_")

    @classmethod
    def _resolve_canonical_request_source(cls, metadata: dict[str, Any]) -> str | None:
        transient = cls._normalize_request_source(metadata.get("source"))
        persisted = cls._normalize_request_source(metadata.get("request_source"))
        if transient and persisted and transient != persisted:
            return None
        return persisted or transient or None

    @staticmethod
    def _trusted_calling_ai_actor(metadata: Any) -> dict[str, Any] | None:
        return resolve_trusted_direct_calling_ai_actor(metadata)

    @classmethod
    def _is_runtime_internal_metadata(cls, metadata: Any) -> bool:
        if not isinstance(metadata, dict):
            return False
        # Only canonical direct caller contracts are admitted as calling-AI
        # origin requests. Their generic recursion projection may carry the same
        # exclude/non-final signals as runtime continuation input, so this narrow
        # provenance exception must run before broad actor/runtime rejection.
        if cls._trusted_calling_ai_actor(metadata) is not None:
            return False
        source = cls._resolve_canonical_request_source(metadata)
        if source in {DIRECT_CALLING_AI_DELEGATE_SOURCE, DIRECT_CALLING_AI_STEERING_SOURCE} and (
            "actor" in metadata or "ingress_actor" in metadata
        ):
            # Direct-caller provenance was explicitly supplied but failed strict
            # identity/synthetic/intent validation. Never relabel it as human.
            return True
        # Runtime synthetic user-role injections (skill bodies, worker_fact
        # continuations/recovery, and goal continuation wakes) are model-context
        # inputs, not human/owner ingress.
        if metadata.get("exclude_from_compaction_original_user_prompt"):
            return True
        # Compaction owns a defense-in-depth actor guard. Untrusted resident/worker
        # projections remain runtime continuations rather than active requests.
        if cls._has_synthetic_actor_metadata(metadata):
            return True
        # Persisted history may retain request_source without transient source.
        # Normalize both through the same classifier; steering retains its narrow
        # exception below. Background terminal facts are never new owner input.
        if source in {
            "shell_background_task_terminal_continuation",
            "tool_background_task_terminal_continuation",
        }:
            return True
        if source in NON_FINAL_BOUNDARY_SOURCES:
            metadata = {**metadata, "source": source}
        # 사람(owner) steering 입력은 턴-경계 관점에서는 non-final boundary가
        # 맞지만(같은 actor-turn 유지), "현재 활성 사용자 프롬프트" 선택에서는
        # 가장 최신의 진짜 owner 지시다. 턴-경계 분류기를 그대로 재사용해
        # steering을 제외하면 컴팩션 요약이 과거 프롬프트를 보존하는
        # stale-objective 버그가 된다 (2026-07-11 보고). steering 고유 신호만
        # 제거한 사본으로 재판정해, steering 자체는 배제 사유에서 빼되 그 외
        # 내부 신호(is_meta/synthetic actor/recovery projection 등)는 유지한다.
        if cls._is_owner_steering_prompt_metadata(metadata):
            return is_non_final_actor_boundary_metadata(
                cls._strip_owner_steering_boundary_signals(metadata)
            )
        return is_non_final_actor_boundary_metadata(metadata)

    @classmethod
    def _is_owner_steering_prompt_metadata(cls, metadata: dict[str, Any]) -> bool:
        hint = str(metadata.get("canonical_turn_transcript_hint") or "").strip().lower()
        if hint != "steering_input":
            return False
        if cls._has_synthetic_actor_metadata(metadata):
            return False
        # skill 본문 주입은 steering hint를 덮어쓰므로 여기 도달하지 않지만,
        # 방어적으로 skill_invocation은 owner ingress로 취급하지 않는다.
        if isinstance(metadata.get("skill_invocation"), dict):
            return False
        return True

    @staticmethod
    def _strip_owner_steering_boundary_signals(metadata: dict[str, Any]) -> dict[str, Any]:
        sanitized = dict(metadata)
        sanitized.pop("canonical_turn_transcript_hint", None)
        sanitized.pop("input_injection_owner", None)
        if str(sanitized.get("source") or "").strip().lower() in _OWNER_STEERING_SIGNAL_SOURCES:
            sanitized.pop("source", None)
        if str(sanitized.get("transition_reason") or "").strip().lower() in _OWNER_STEERING_SIGNAL_TRANSITIONS:
            sanitized.pop("transition_reason", None)
        processor_termination = sanitized.get("processor_termination")
        if isinstance(processor_termination, dict):
            termination_class = str(processor_termination.get("termination_class") or "").strip().lower()
            termination_transition = str(processor_termination.get("transition_reason") or "").strip().lower()
            if termination_class == "steering_reentry" or termination_transition in _OWNER_STEERING_SIGNAL_TRANSITIONS:
                sanitized.pop("processor_termination", None)
        runtime_wake = sanitized.get("runtime_wake")
        if isinstance(runtime_wake, dict) and str(runtime_wake.get("source") or "").strip().lower() == "pending_input":
            sanitized.pop("runtime_wake", None)
        for wake_key in ("runtime_wake_source", "wake_source"):
            if str(sanitized.get(wake_key) or "").strip().lower() == "pending_input":
                sanitized.pop(wake_key, None)
        return sanitized

    @classmethod
    def _is_runtime_internal_message(cls, message: Message) -> bool:
        return cls._is_runtime_internal_metadata(getattr(message, "metadata", None))

    @staticmethod
    def _is_synthetic_history_actor_prompt(content: Any) -> bool:
        return is_synthetic_history_actor_prompt(content)
