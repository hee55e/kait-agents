"""Ontology-driven scoring slots for history trimming."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from kait_os_main.core.common.env_flags import coerce_bool_value
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TrimCandidate:
    index: int
    kind: str
    level_index: int
    message: Any
    role: str
    has_tool_calls: bool
    text_len: int
    already_snapshotted: bool
    base_priority: int
    is_failed_tool_result: bool = False
    failure_signal: str | None = None


@dataclass(frozen=True)
class ScoredTrimCandidate:
    candidate: TrimCandidate
    score: float
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class TrimScoringContext:
    remaining_budget: int
    current_tokens: int
    latest_user_text: str
    processor_name: str | None
    processor_config: dict[str, Any]


class EmbeddingRelevanceProvider(Protocol):
    """Optional semantic signal provider backed by embedding-direct."""

    def score_relevance(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> float | None:
        """Return 0.0~1.0 relevance. Higher means more valuable to keep."""


class LLMCriticalityProvider(Protocol):
    """Optional criticality provider backed by llm-direct."""

    def score_criticality(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> float | None:
        """Return 0.0~1.0 criticality. Higher means more valuable to keep."""


class TrimOntologySlotRegistry:
    """
    Slot registry for optional semantic layers.

    Default path is deterministic rule-only. Integrations can register providers
    without touching trimming core logic.
    """

    _embedding_provider: EmbeddingRelevanceProvider | None = None
    _llm_provider: LLMCriticalityProvider | None = None

    @classmethod
    def register_embedding_provider(cls, provider: EmbeddingRelevanceProvider | None) -> None:
        cls._embedding_provider = provider

    @classmethod
    def register_llm_provider(cls, provider: LLMCriticalityProvider | None) -> None:
        cls._llm_provider = provider

    @classmethod
    def get_embedding_provider(cls) -> EmbeddingRelevanceProvider | None:
        return cls._embedding_provider

    @classmethod
    def get_llm_provider(cls) -> LLMCriticalityProvider | None:
        return cls._llm_provider


def resolve_ontology_slot_flags(processor_config: dict[str, Any] | None) -> dict[str, bool]:
    cfg = processor_config if isinstance(processor_config, dict) else {}
    llm_provider = cfg.get("llm_provider")
    llm_provider = llm_provider if isinstance(llm_provider, dict) else {}
    token_settings = cfg.get("token_settings")
    if not isinstance(token_settings, dict):
        nested = llm_provider.get("token_settings")
        token_settings = nested if isinstance(nested, dict) else {}

    ontology = token_settings.get("trim_ontology")
    ontology = ontology if isinstance(ontology, dict) else {}

    embedding_raw = _first_non_none(
        ontology.get("embedding_enabled"),
        _get_nested_enabled(ontology, "embedding"),
        token_settings.get("trim_embedding_slot_enabled"),
        cfg.get("trim_embedding_slot_enabled"),
        llm_provider.get("trim_embedding_slot_enabled"),
    )
    llm_raw = _first_non_none(
        ontology.get("llm_enabled"),
        _get_nested_enabled(ontology, "llm"),
        token_settings.get("trim_llm_slot_enabled"),
        cfg.get("trim_llm_slot_enabled"),
        llm_provider.get("trim_llm_slot_enabled"),
    )

    return {
        "embedding_enabled": coerce_bool_value(embedding_raw, default=False),
        "llm_enabled": coerce_bool_value(llm_raw, default=False),
    }


class OntologyScoringEngine:
    """Rule-first ontology scoring with optional embedding/llm slot augmentations."""

    def __init__(
        self,
        *,
        embedding_enabled: bool,
        llm_enabled: bool,
        embedding_provider: EmbeddingRelevanceProvider | None = None,
        llm_provider: LLMCriticalityProvider | None = None,
    ):
        self._embedding_enabled = bool(embedding_enabled)
        self._llm_enabled = bool(llm_enabled)
        self._embedding_provider = embedding_provider
        self._llm_provider = llm_provider

    @classmethod
    def from_processor_config(cls, *, processor_config: dict[str, Any] | None) -> "OntologyScoringEngine":
        flags = resolve_ontology_slot_flags(processor_config)
        return cls(
            embedding_enabled=flags["embedding_enabled"],
            llm_enabled=flags["llm_enabled"],
            embedding_provider=TrimOntologySlotRegistry.get_embedding_provider(),
            llm_provider=TrimOntologySlotRegistry.get_llm_provider(),
        )

    def sort_candidates(self, *, candidates: list[TrimCandidate], context: TrimScoringContext) -> list[TrimCandidate]:
        return [item.candidate for item in self.rank_candidates(candidates=candidates, context=context)]

    def rank_candidates(
        self,
        *,
        candidates: list[TrimCandidate],
        context: TrimScoringContext,
    ) -> list[ScoredTrimCandidate]:
        ranked = [self.score_candidate_with_reasons(candidate=candidate, context=context) for candidate in candidates]
        ranked.sort(key=lambda item: item.score)
        return ranked

    def score_candidate(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> float:
        return self.score_candidate_with_reasons(candidate=candidate, context=context).score

    def score_candidate_with_reasons(
        self,
        *,
        candidate: TrimCandidate,
        context: TrimScoringContext,
    ) -> ScoredTrimCandidate:
        score = 0.0
        reason_codes: list[str] = []

        rule_delta, rule_reasons = self._rule_score(candidate=candidate, context=context)
        score += rule_delta
        reason_codes.extend(rule_reasons)

        embedding_delta, embedding_reason = self._embedding_adjustment(candidate=candidate, context=context)
        score += embedding_delta
        if embedding_reason:
            reason_codes.append(embedding_reason)

        llm_delta, llm_reason = self._llm_adjustment(candidate=candidate, context=context)
        score += llm_delta
        if llm_reason:
            reason_codes.append(llm_reason)

        return ScoredTrimCandidate(
            candidate=candidate,
            score=score,
            reason_codes=tuple(reason_codes),
        )

    def _rule_score(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> tuple[float, list[str]]:
        # 낮은 score일수록 먼저 trim 대상이 된다.
        score = 0.0
        profile = _resolve_trim_profile(context.processor_config)
        weights = _resolve_profile_weights(profile)
        reasons: list[str] = []
        reasons.append(f"profile:{profile}")
        score += float(candidate.base_priority * 100.0)
        score += float(candidate.index * 1.0)  # 오래된 메시지 우선 trim
        score += float(min(candidate.text_len, 3000) / 600.0)  # 너무 큰 본문은 trim 후보로 더 유리

        # 사용자/툴호출 anchor 성격은 보존 우선
        if candidate.kind == "user_history":
            score += float(weights["user_anchor"])
            reasons.append("anchor:user_history")
        if candidate.has_tool_calls:
            score += float(weights["tool_call_anchor"])
            reasons.append("anchor:assistant_tool_call")

        # 실패한 도구 결과는 인지적 노이즈이므로 우선 trim.
        if candidate.is_failed_tool_result:
            score -= float(weights["failed_tool_penalty"])
            reasons.append("noise:failed_tool_result")
            if candidate.failure_signal:
                score -= float(weights["failure_signal_bonus"])
                reasons.append(f"signal:{candidate.failure_signal}")

        # 이미 snapshot 상태면 더 trim하기 쉬움(추가 압축 허용)
        if candidate.already_snapshotted:
            score -= float(weights["snapshotted_bonus"])
            reasons.append("state:already_snapshotted")

        # 예산 압박이 극단적일수록 더 공격적으로 오래된 큰 세그먼트 trim
        if context.current_tokens > 0 and context.remaining_budget > 0:
            pressure = max((context.current_tokens - context.remaining_budget) / context.current_tokens, 0.0)
            score -= pressure * min(candidate.text_len / 50.0, 25.0) * float(weights["pressure_gain"])
            if pressure >= 0.5:
                reasons.append("pressure:high")
        return score, reasons

    def _embedding_adjustment(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> tuple[float, str | None]:
        if not self._embedding_enabled:
            return 0.0, None
        if self._embedding_provider is None:
            return 0.0, None
        try:
            relevance = self._embedding_provider.score_relevance(candidate=candidate, context=context)
        except Exception as exc:
            logger.debug("[OntologyScoringEngine] embedding slot failed: %s", exc)
            return 0.0, None
        if relevance is None:
            return 0.0, None
        clamped = _clamp_unit_interval(relevance)
        # relevance 높을수록 보존 우선(= trim score 증가)
        return clamped * 180.0, "slot:embedding_keep_bias"

    def _llm_adjustment(self, *, candidate: TrimCandidate, context: TrimScoringContext) -> tuple[float, str | None]:
        if not self._llm_enabled:
            return 0.0, None
        if self._llm_provider is None:
            return 0.0, None
        try:
            criticality = self._llm_provider.score_criticality(candidate=candidate, context=context)
        except Exception as exc:
            logger.debug("[OntologyScoringEngine] llm slot failed: %s", exc)
            return 0.0, None
        if criticality is None:
            return 0.0, None
        clamped = _clamp_unit_interval(criticality)
        # criticality 높을수록 보존 우선(= trim score 증가)
        return clamped * 260.0, "slot:llm_keep_bias"


def _first_non_none(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _get_nested_enabled(payload: dict[str, Any], key: str) -> Any:
    raw = payload.get(key)
    if isinstance(raw, dict):
        return raw.get("enabled")
    return None


def _clamp_unit_interval(value: Any) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return 0.0
    if numeric < 0.0:
        return 0.0
    if numeric > 1.0:
        return 1.0
    return numeric


def _resolve_trim_profile(processor_config: dict[str, Any] | None) -> str:
    cfg = processor_config if isinstance(processor_config, dict) else {}
    token_settings = cfg.get("token_settings")
    token_settings = token_settings if isinstance(token_settings, dict) else {}
    for key in ("trim_profile", "history_trim_profile"):
        raw = token_settings.get(key)
        if isinstance(raw, str) and raw.strip():
            profile = raw.strip().lower()
            if profile in {"conservative", "balanced", "aggressive"}:
                return profile
    for key in ("trim_profile", "history_trim_profile"):
        raw = cfg.get(key)
        if isinstance(raw, str) and raw.strip():
            profile = raw.strip().lower()
            if profile in {"conservative", "balanced", "aggressive"}:
                return profile
    return "balanced"


def _resolve_profile_weights(profile: str) -> dict[str, float]:
    if profile == "conservative":
        return {
            "user_anchor": 180.0,
            "tool_call_anchor": 110.0,
            "failed_tool_penalty": 170.0,
            "failure_signal_bonus": 10.0,
            "snapshotted_bonus": 8.0,
            "pressure_gain": 0.65,
        }
    if profile == "aggressive":
        return {
            "user_anchor": 85.0,
            "tool_call_anchor": 45.0,
            "failed_tool_penalty": 300.0,
            "failure_signal_bonus": 35.0,
            "snapshotted_bonus": 18.0,
            "pressure_gain": 1.35,
        }
    return {
        "user_anchor": 120.0,
        "tool_call_anchor": 80.0,
        "failed_tool_penalty": 220.0,
        "failure_signal_bonus": 20.0,
        "snapshotted_bonus": 12.0,
        "pressure_gain": 1.0,
    }
