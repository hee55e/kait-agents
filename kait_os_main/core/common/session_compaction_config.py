from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.session_compaction_candidate import (
    PredictiveCompactionMode,
    PredictiveCompactionPolicy,
)

TOKEN_SETTINGS_KEY = "token_settings"
OVERFLOW_RECOVERY_MODE_KEY = "overflow_recovery_mode"
OVERFLOW_RECOVERY_MODE_COMPACTION = "compaction"
OVERFLOW_RECOVERY_MODE_TRIM = "trim"
OVERFLOW_RECOVERY_MODE_HYBRID = "hybrid"
HYBRID_THRESHOLD_TOKENS_KEY = "hybrid_threshold_tokens"

PREDICTIVE_COMPACTION_MODE_KEY = "predictive_compaction_mode"
PREDICTIVE_COMPACTION_SOFT_THRESHOLD_RATIO_KEY = (
    "predictive_compaction_soft_threshold_ratio"
)
PREDICTIVE_COMPACTION_READINESS_HORIZON_RATIO_KEY = (
    "predictive_compaction_readiness_horizon_ratio"
)
PREDICTIVE_COMPACTION_MINIMUM_TRIGGER_PROBABILITY_KEY = (
    "predictive_compaction_minimum_trigger_probability"
)
PREDICTIVE_COMPACTION_MINIMUM_EXPECTED_UTILITY_UNITS_KEY = (
    "predictive_compaction_minimum_expected_utility_units"
)
VALID_PREDICTIVE_COMPACTION_MODES: tuple[str, ...] = tuple(
    mode.value for mode in PredictiveCompactionMode
)

# --- Opt-in compaction strategy surfaces -------------------------------------
# Both keys are absent by default and every resolver below falls back to the
# pre-existing behavior when the key is missing. Absence is the current contract,
# not an unset value waiting for a default.
#
# ``compaction_summary_model_enabled`` binds the summary call to a separate LLM
# processor config. Off => the summary stays a tool-free clone of the main LLM.
# ``compaction_prefix_reuse_enabled`` lets the summary call reuse the main
# request prefix instead of the isolated summary system prompt.
#
# Default ON. Measured 2026-12-21: summary calls read 2,112-2,368 tokens out of
# 140k-235k input (about 1.2%) because the isolated summary prompt is a fresh
# 10,937-char head that only its own earlier calls can warm. With reuse the
# summary prompt opens with the main request's leading system block (66,021
# chars, byte-identical and stable for the whole recursion), which the main
# call has already written to the cache. The toggle shipped off in a bulk
# baseline commit with no recorded rationale; nothing in the code requires it
# to be off, and off is the configuration that leaves the summary call cold.
#
# The two are mutually exclusive by construction: a different summary model has a
# different prompt/cache namespace, so prefix reuse cannot hit across models.
# ``resolve_compaction_strategy`` states that conflict explicitly instead of
# letting both flags look active while one silently does nothing.
COMPACTION_SUMMARY_MODEL_ENABLED_KEY = "compaction_summary_model_enabled"
COMPACTION_SUMMARY_LLM_CONFIG_KEY = "compaction_summary_llm"
COMPACTION_PREFIX_REUSE_ENABLED_KEY = "compaction_prefix_reuse_enabled"

DEFAULT_COMPACTION_SUMMARY_MODEL_ENABLED = False
DEFAULT_COMPACTION_PREFIX_REUSE_ENABLED = True

# Capacity keys that must be declared on a bound summary LLM config. The summary
# capacity gate treats an unknown window as unconditionally admissible, so an
# undeclared binding would silently disable the only real defense.
COMPACTION_SUMMARY_CAPACITY_DECLARATION_KEYS: tuple[str, ...] = (
    "max_input_tokens",
    "input_token_limit",
    "context_window",
    "max_context_tokens",
    "context_length",
)
VALID_OVERFLOW_RECOVERY_MODES: tuple[str, ...] = (
    OVERFLOW_RECOVERY_MODE_COMPACTION,
    OVERFLOW_RECOVERY_MODE_TRIM,
    OVERFLOW_RECOVERY_MODE_HYBRID,
)
DEFAULT_OVERFLOW_RECOVERY_MODE = OVERFLOW_RECOVERY_MODE_COMPACTION
DEFAULT_TOKEN_SETTINGS_ON_TURN_END = False
DEFAULT_TOKEN_SETTINGS_RETENTION_WINDOW = 6
DEFAULT_TOKEN_SETTINGS_EVICTION_WINDOW = 0.2
DEFAULT_COMPACTION_RECOVERY_TARGET_RATIO = 0.9
DEFAULT_PROMPT_TRIM_TARGET_RATIO = 1.0

DEFAULT_PREDICTIVE_COMPACTION_POLICY = PredictiveCompactionPolicy()
# Compact summaries are context-replacement handoffs. Configured caps are
# storage safety ceilings, not style requests for brevity. ``0`` means no local
# cap.
# Measured 2026-12-24: at 16_384/30_000 the summary call hit finish_reason=length
# (incomplete_details.reason=max_output_tokens) six times and killed the whole
# turn; reasoning tokens share this ceiling with the capsule body. Nine summary
# calls that ran with 100_000 all completed, and the same model/provider accepted
# 75,375 output tokens, so the old value was a local setting, not a provider limit.
DEFAULT_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS = 100_000

COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT_KEY = "compaction_summary_output_reserve_explicit"
DEFAULT_COMPACTION_SUMMARY_MAX_CHARS = 0
DEFAULT_COMPACTION_TRANSCRIPT_MAX_CHARS = 0
DEFAULT_COMPACTION_SUMMARY_MAX_TOKENS = 0
DEFAULT_COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS = 600.0
DEFAULT_COMPACTION_TRANSCRIPT_MAX_TOKENS = 0
MIN_COMPACTION_SUMMARY_CHARS = 0
MAX_COMPACTION_SUMMARY_CHARS = 500_000
MIN_COMPACTION_SUMMARY_TOKENS = 0
MAX_COMPACTION_SUMMARY_TOKENS = 128_000
MIN_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS = 1
MAX_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS = 128_000
MIN_COMPACTION_TRANSCRIPT_TOKENS = 0
MAX_COMPACTION_TRANSCRIPT_TOKENS = 128_000

# Per-role transcript message budgets. ``0`` means "no local cap" and is the
# default, because the compaction summary prompt already carries exact source
# messages: a per-message ceiling here can only remove evidence from the handoff.
# The Conversation-arc fallback keeps its own line budget
# (``compaction_summary_arc_max_chars``), so these keys exist to let an operator
# deliberately bound cost per role, not to shorten handoffs by default.
COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS_KEYS: dict[str, str] = {
    "user": "compaction_transcript_user_max_chars",
    "assistant": "compaction_transcript_assistant_max_chars",
    "tool": "compaction_transcript_tool_max_chars",
    "system": "compaction_transcript_system_max_chars",
}
DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS: dict[str, int] = {
    "user": 0,
    "assistant": 0,
    "tool": 0,
    "system": 0,
}
MIN_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS = 0
MAX_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS = 500_000

# Per-entry character budget for the deterministic Conversation-arc fallback that
# runs only when the summary model omitted that section. The historical 220-char
# literal discarded ~98% of a long user turn, so the default now matches the
# largest per-role transcript budget and stays operator-tunable.
DEFAULT_COMPACTION_SUMMARY_ARC_MAX_CHARS = 4_000
COMPACTION_SUMMARY_ARC_MAX_CHARS_KEY = "compaction_summary_arc_max_chars"
MIN_COMPACTION_SUMMARY_ARC_MAX_CHARS = 0
MAX_COMPACTION_SUMMARY_ARC_MAX_CHARS = 500_000

COMPACTION_MODE_AUTO = "auto"
COMPACTION_MODE_MANUAL = "manual"

CORE_PROMOTABLE_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    "input_token_limit",
    "max_input_tokens",
    "prompt_token_limit",
    "context_window",
    "output_token_limit",
    "max_output_tokens",
    "max_completion_tokens",
    "max_tokens",
)

CANONICAL_COMPACTION_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    "token_threshold",
    "message_threshold",
    "turn_threshold",
    "on_turn_end",
    "retention_window",
    "eviction_window",
)
CANONICAL_COMPACTION_STRATEGY_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    COMPACTION_SUMMARY_MODEL_ENABLED_KEY,
    COMPACTION_SUMMARY_LLM_CONFIG_KEY,
    COMPACTION_PREFIX_REUSE_ENABLED_KEY,
)
CANONICAL_OVERFLOW_RECOVERY_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    OVERFLOW_RECOVERY_MODE_KEY,
    HYBRID_THRESHOLD_TOKENS_KEY,
    "prompt_trim_target_ratio",
    "generic_prompt_overflow_fallback_limit",
    "generic_overflow_fallback_limit",
    "numericless_prompt_overflow_retry_budget",
    "prompt_overflow_retry_budget",
    PREDICTIVE_COMPACTION_MODE_KEY,
    PREDICTIVE_COMPACTION_SOFT_THRESHOLD_RATIO_KEY,
    PREDICTIVE_COMPACTION_READINESS_HORIZON_RATIO_KEY,
    PREDICTIVE_COMPACTION_MINIMUM_TRIGGER_PROBABILITY_KEY,
    PREDICTIVE_COMPACTION_MINIMUM_EXPECTED_UTILITY_UNITS_KEY,
)

LEGACY_COMPACTION_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    "compaction_recovery_target_ratio",
    "compaction_summary_output_reserve_tokens",
    "compaction_summary_max_chars",
    "compaction_transcript_max_chars",
    *COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS_KEYS.values(),
    "compaction_summary_max_tokens",
    "compaction_summary_stream_timeout_seconds",
    "compaction_transcript_max_tokens",
    COMPACTION_SUMMARY_ARC_MAX_CHARS_KEY,
    "auto_compaction_prompt_summary_max_chars",
)

PROMOTABLE_COMPACTION_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    *CANONICAL_OVERFLOW_RECOVERY_TOKEN_SETTING_KEYS,
    *CANONICAL_COMPACTION_TOKEN_SETTING_KEYS,
    *CANONICAL_COMPACTION_STRATEGY_TOKEN_SETTING_KEYS,
    *LEGACY_COMPACTION_TOKEN_SETTING_KEYS,
)

PROMOTABLE_TOKEN_SETTING_KEYS: tuple[str, ...] = (
    *CORE_PROMOTABLE_TOKEN_SETTING_KEYS,
    *PROMOTABLE_COMPACTION_TOKEN_SETTING_KEYS,
)


@dataclass(frozen=True, slots=True)
class SessionCompactionConfig:
    recovery_mode: str
    hybrid_threshold_tokens: int | None
    token_threshold: int | None
    message_threshold: int | None
    turn_threshold: int | None
    on_turn_end: bool
    retention_window: int
    eviction_window: float | None

    predictive_policy: PredictiveCompactionPolicy = DEFAULT_PREDICTIVE_COMPACTION_POLICY


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return None


def _chars_to_token_budget(value: int, *, minimum: int) -> int:
    return max(int((value + 3) / 4), minimum)


def extract_token_settings(processor_config: dict[str, Any] | None) -> dict[str, Any]:
    config = processor_config if isinstance(processor_config, dict) else {}
    token_settings = config.get(TOKEN_SETTINGS_KEY)
    if isinstance(token_settings, dict):
        return token_settings
    llm_provider = config.get("llm_provider")
    if isinstance(llm_provider, dict):
        nested = llm_provider.get(TOKEN_SETTINGS_KEY)
        if isinstance(nested, dict):
            return nested
    return {}


def merge_runtime_processor_config(
    processor_config: dict[str, Any] | None,
    *,
    llm: Any | None = None,
) -> dict[str, Any]:
    """Merge runtime-normalized LLM config and processor config into one compaction SSOT."""
    merged: dict[str, Any] = {}
    llm_config = getattr(llm, "config", None)
    llm_runtime_config = (
        llm_config.get("config")
        if isinstance(llm_config, dict) and isinstance(llm_config.get("config"), dict)
        else None
    )
    if isinstance(llm_runtime_config, dict):
        merged.update(llm_runtime_config)

    def _deep_merge_skip_none(target: dict[str, Any], incoming: dict[str, Any]) -> None:
        for key, value in incoming.items():
            if value is None:
                continue
            existing = target.get(key)
            if isinstance(existing, dict) and isinstance(value, dict):
                _deep_merge_skip_none(existing, value)
                continue
            target[key] = value

    if isinstance(processor_config, dict):
        _deep_merge_skip_none(merged, processor_config)

        # Executor runtime limits project the default reserve together with an
        # explicitness=false marker. The first processor-owned scope that selects
        # a positive reserve is an explicit operator/user choice when that same
        # scope omits a marker. Promote provenance beside the selected value;
        # never let a lower-precedence marker describe a higher-precedence value.
        for path, scope in _iter_compaction_scope_entries(processor_config):
            processor_reserve = _parse_int(scope.get("compaction_summary_output_reserve_tokens"))
            if processor_reserve is None or processor_reserve <= 0:
                continue
            if COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT_KEY not in scope:
                merged_scope = _scope_at_path(merged, path)
                if merged_scope is not None:
                    merged_scope[COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT_KEY] = True
            break
    return merged


def promote_token_settings_to_root(
    processor_config: dict[str, Any] | None,
    *,
    token_setting_keys: tuple[str, ...] = PROMOTABLE_TOKEN_SETTING_KEYS,
    overwrite_existing: bool = False,
) -> tuple[str, ...]:
    config = processor_config if isinstance(processor_config, dict) else None
    if config is None:
        return ()

    token_settings = config.get(TOKEN_SETTINGS_KEY)
    if not isinstance(token_settings, dict):
        llm_provider = config.get("llm_provider")
        nested = llm_provider.get(TOKEN_SETTINGS_KEY) if isinstance(llm_provider, dict) else None
        if isinstance(nested, dict):
            token_settings = dict(nested)
            config[TOKEN_SETTINGS_KEY] = token_settings
    if not isinstance(token_settings, dict):
        return ()

    promoted: list[str] = []
    for key in token_setting_keys:
        value = token_settings.get(key)
        if value is None:
            continue
        if overwrite_existing:
            if key not in config or config.get(key) != value:
                config[key] = value
                promoted.append(key)
            continue
        if key not in config or config.get(key) is None:
            config[key] = value
            promoted.append(key)
    return tuple(promoted)


def _iter_compaction_scope_entries(
    processor_config: dict[str, Any] | None,
) -> tuple[tuple[tuple[str, ...], dict[str, Any]], ...]:
    config = processor_config if isinstance(processor_config, dict) else {}
    llm_provider = config.get("llm_provider")
    llm_provider = llm_provider if isinstance(llm_provider, dict) else {}
    root_token_settings = config.get(TOKEN_SETTINGS_KEY)
    nested_token_settings = llm_provider.get(TOKEN_SETTINGS_KEY)
    if isinstance(root_token_settings, dict):
        token_settings_path = (TOKEN_SETTINGS_KEY,)
        token_settings = root_token_settings
    elif isinstance(nested_token_settings, dict):
        token_settings_path = ("llm_provider", TOKEN_SETTINGS_KEY)
        token_settings = nested_token_settings
    else:
        token_settings_path = ()
        token_settings = {}
    return (
        (token_settings_path, token_settings),
        ((), config),
        (("llm_provider",), llm_provider),
    )


def _scope_at_path(config: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    scope: Any = config
    for key in path:
        if not isinstance(scope, dict):
            return None
        scope = scope.get(key)
    return scope if isinstance(scope, dict) else None


def _resolve_compaction_summary_output_reserve_selection(
    processor_config: dict[str, Any] | None,
) -> tuple[int | None, bool]:
    for path, scope in _iter_compaction_scope_entries(processor_config):
        parsed = _parse_int(scope.get("compaction_summary_output_reserve_tokens"))
        if parsed is None or parsed <= 0:
            continue
        provenance = _parse_bool(scope.get(COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT_KEY))
        if provenance is not None:
            return parsed, provenance
        # A direct root setting is already the processor-owned override surface.
        # Nested token/provider scopes require merge-time provenance promotion so
        # an unmerged inherited/default carrier is not guessed explicit.
        return parsed, path == ()
    return None, False


def iter_compaction_scopes(processor_config: dict[str, Any] | None) -> tuple[dict[str, Any], ...]:
    return tuple(scope for _path, scope in _iter_compaction_scope_entries(processor_config))


def _resolve_threshold(
    processor_config: dict[str, Any] | None,
    *,
    key: str,
) -> int | None:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get(key))
        if parsed is not None:
            return parsed if parsed > 0 else None
    return None


def _resolve_on_turn_end(processor_config: dict[str, Any] | None) -> bool:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_bool(scope.get("on_turn_end"))
        if parsed is not None:
            return parsed
    return DEFAULT_TOKEN_SETTINGS_ON_TURN_END


def resolve_overflow_recovery_mode(processor_config: dict[str, Any] | None) -> str:
    for scope in iter_compaction_scopes(processor_config):
        raw_mode = scope.get(OVERFLOW_RECOVERY_MODE_KEY)
        if not isinstance(raw_mode, str):
            continue
        normalized = raw_mode.strip().lower()
        if normalized in VALID_OVERFLOW_RECOVERY_MODES:
            return normalized
    return DEFAULT_OVERFLOW_RECOVERY_MODE



def _resolve_predictive_mode(
    processor_config: dict[str, Any] | None,
) -> PredictiveCompactionMode:
    for scope in iter_compaction_scopes(processor_config):
        if PREDICTIVE_COMPACTION_MODE_KEY not in scope:
            continue
        raw_mode = scope.get(PREDICTIVE_COMPACTION_MODE_KEY)
        normalized = (
            raw_mode.value
            if isinstance(raw_mode, PredictiveCompactionMode)
            else str(raw_mode or "").strip().lower()
        )
        try:
            return PredictiveCompactionMode(normalized)
        except ValueError:
            return PredictiveCompactionMode.OFF
    return PredictiveCompactionMode.OFF


def _resolve_predictive_float(
    processor_config: dict[str, Any] | None,
    *,
    key: str,
    default: float,
    minimum: float,
    maximum: float | None = None,
    minimum_inclusive: bool = True,
    maximum_inclusive: bool = True,
) -> tuple[float, bool]:
    for scope in iter_compaction_scopes(processor_config):
        if key not in scope:
            continue
        parsed = _parse_float(scope.get(key))
        if parsed is None or not math.isfinite(parsed):
            return default, False
        below_minimum = parsed < minimum if minimum_inclusive else parsed <= minimum
        above_maximum = False
        if maximum is not None:
            above_maximum = parsed > maximum if maximum_inclusive else parsed >= maximum
        if below_minimum or above_maximum:
            return default, False
        return float(parsed), True
    return default, True


def resolve_predictive_compaction_policy(
    processor_config: dict[str, Any] | None,
) -> PredictiveCompactionPolicy:
    """Resolve opt-in speculative policy; malformed explicit values disable it."""

    default = DEFAULT_PREDICTIVE_COMPACTION_POLICY
    mode = _resolve_predictive_mode(processor_config)
    soft_threshold_ratio, soft_valid = _resolve_predictive_float(
        processor_config,
        key=PREDICTIVE_COMPACTION_SOFT_THRESHOLD_RATIO_KEY,
        default=default.soft_threshold_ratio,
        minimum=0.0,
        maximum=1.0,
        minimum_inclusive=False,
        maximum_inclusive=False,
    )
    readiness_horizon_ratio, readiness_valid = _resolve_predictive_float(
        processor_config,
        key=PREDICTIVE_COMPACTION_READINESS_HORIZON_RATIO_KEY,
        default=default.readiness_horizon_ratio,
        minimum=0.0,
        minimum_inclusive=False,
    )
    minimum_trigger_probability, probability_valid = _resolve_predictive_float(
        processor_config,
        key=PREDICTIVE_COMPACTION_MINIMUM_TRIGGER_PROBABILITY_KEY,
        default=default.minimum_trigger_probability,
        minimum=0.0,
        maximum=1.0,
    )
    minimum_expected_utility_units, utility_valid = _resolve_predictive_float(
        processor_config,
        key=PREDICTIVE_COMPACTION_MINIMUM_EXPECTED_UTILITY_UNITS_KEY,
        default=default.minimum_expected_utility_units,
        minimum=0.0,
    )
    if mode != PredictiveCompactionMode.OFF and not all(
        (soft_valid, readiness_valid, probability_valid, utility_valid)
    ):
        mode = PredictiveCompactionMode.OFF
    return PredictiveCompactionPolicy(
        mode=mode,
        soft_threshold_ratio=soft_threshold_ratio,
        readiness_horizon_ratio=readiness_horizon_ratio,
        minimum_trigger_probability=minimum_trigger_probability,
        minimum_expected_utility_units=minimum_expected_utility_units,
    )


def resolve_compaction_summary_model_enabled(
    processor_config: dict[str, Any] | None,
) -> bool:
    """Resolve the opt-in separate-summary-model toggle. Absence means off."""

    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_bool(scope.get(COMPACTION_SUMMARY_MODEL_ENABLED_KEY))
        if parsed is not None:
            return parsed
    return DEFAULT_COMPACTION_SUMMARY_MODEL_ENABLED


def resolve_compaction_summary_llm_config(
    processor_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the bound summary LLM processor config, or None when unbound."""

    for scope in iter_compaction_scopes(processor_config):
        raw = scope.get(COMPACTION_SUMMARY_LLM_CONFIG_KEY)
        if isinstance(raw, dict) and raw:
            return dict(raw)
    return None


def resolve_compaction_summary_capacity_declaration(
    processor_config: dict[str, Any] | None,
) -> tuple[int | None, str | None]:
    """Return the declared summary-model input capacity and its source key.

    A bound summary model must declare its window. Without a declaration the
    summary capacity gate reports ``summary_provider_capacity_unknown`` and treats
    every prompt as admissible, which is indistinguishable from having no gate.
    """

    bound = resolve_compaction_summary_llm_config(processor_config)
    if bound is None:
        return None, None
    scopes: list[tuple[str, dict[str, Any]]] = [
        (COMPACTION_SUMMARY_LLM_CONFIG_KEY, bound),
    ]
    nested = bound.get("config")
    if isinstance(nested, dict):
        scopes.append((f"{COMPACTION_SUMMARY_LLM_CONFIG_KEY}.config", nested))
    token_settings = bound.get(TOKEN_SETTINGS_KEY)
    if isinstance(token_settings, dict):
        scopes.append((f"{COMPACTION_SUMMARY_LLM_CONFIG_KEY}.{TOKEN_SETTINGS_KEY}", token_settings))
    for label, scope in scopes:
        for key in COMPACTION_SUMMARY_CAPACITY_DECLARATION_KEYS:
            parsed = _parse_int(scope.get(key))
            if parsed is not None and parsed > 0:
                return parsed, f"{label}.{key}"
    return None, None


def resolve_compaction_prefix_reuse_enabled(
    processor_config: dict[str, Any] | None,
) -> bool:
    """Resolve the main-prefix-reuse toggle. Absence uses the default (ON)."""

    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_bool(scope.get(COMPACTION_PREFIX_REUSE_ENABLED_KEY))
        if parsed is not None:
            return parsed
    return DEFAULT_COMPACTION_PREFIX_REUSE_ENABLED


def resolve_compaction_strategy(
    processor_config: dict[str, Any] | None,
) -> tuple[bool, bool, str]:
    """Resolve both opt-in strategy toggles into one non-contradictory pair.

    Returns ``(summary_model_enabled, prefix_reuse_enabled, reason)``. A separate
    summary model owns a different prompt and cache namespace, so prefix reuse
    cannot hit across models. When both are requested, prefix reuse is reported
    inactive with an explicit reason instead of appearing enabled while having no
    effect.
    """

    summary_model_enabled = resolve_compaction_summary_model_enabled(processor_config)
    prefix_reuse_requested = resolve_compaction_prefix_reuse_enabled(processor_config)
    if not prefix_reuse_requested:
        reason = "prefix_reuse_disabled"
        return summary_model_enabled, False, reason
    if summary_model_enabled:
        return summary_model_enabled, False, "prefix_reuse_preempted_by_summary_model"
    return summary_model_enabled, True, "prefix_reuse_enabled"


def _resolve_retention_window(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get("retention_window"))
        if parsed is not None and parsed >= 0:
            return parsed
    return DEFAULT_TOKEN_SETTINGS_RETENTION_WINDOW


def _resolve_eviction_window(processor_config: dict[str, Any] | None) -> float | None:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_float(scope.get("eviction_window"))
        if parsed is None:
            continue
        if parsed <= 0:
            return None
        if parsed <= 1.0:
            return float(parsed)
    return DEFAULT_TOKEN_SETTINGS_EVICTION_WINDOW


def resolve_compaction_recovery_target_ratio(processor_config: dict[str, Any] | None) -> float:
    config = processor_config if isinstance(processor_config, dict) else {}
    token_settings = extract_token_settings(config)
    llm_provider = config.get("llm_provider") if isinstance(config.get("llm_provider"), dict) else {}
    for key in ("compaction_recovery_target_ratio", "auto_compaction_target_ratio"):
        for scope in (config, token_settings, llm_provider):
            if not isinstance(scope, dict):
                continue
            parsed = _parse_float(scope.get(key))
            if parsed is not None and 0.3 <= parsed <= 1.0:
                return float(parsed)
    runtime_default = _parse_float(getattr(RuntimeExecutorConfig, "COMPACTION_RECOVERY_TARGET_RATIO", None))
    if runtime_default is not None and 0.3 <= runtime_default <= 1.0:
        return float(runtime_default)
    return DEFAULT_COMPACTION_RECOVERY_TARGET_RATIO


def compaction_summary_output_reserve_is_explicit(
    processor_config: dict[str, Any] | None,
) -> bool:
    _value, explicit = _resolve_compaction_summary_output_reserve_selection(processor_config)
    return explicit


def resolve_compaction_summary_output_reserve_tokens(processor_config: dict[str, Any] | None) -> int:
    parsed, _explicit = _resolve_compaction_summary_output_reserve_selection(processor_config)
    if parsed is not None:
        return min(
            MAX_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS,
            max(MIN_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS, parsed),
        )
    runtime_default = _parse_int(
        getattr(RuntimeExecutorConfig, "COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS", None)
    )
    if runtime_default is not None and runtime_default > 0:
        return min(
            MAX_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS,
            max(MIN_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS, runtime_default),
        )
    return DEFAULT_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS


def resolve_compaction_summary_stream_timeout_seconds(
    processor_config: dict[str, Any] | None,
) -> float | None:
    """Resolve the isolated per-item summary stream timeout.

    This setting is intentionally independent from the interrupted main-provider
    request/first-chunk/idle timeout family. A configured zero disables the
    summary-only timeout.
    """

    for scope in iter_compaction_scopes(processor_config):
        if "compaction_summary_stream_timeout_seconds" not in scope:
            continue
        parsed = _parse_float(scope.get("compaction_summary_stream_timeout_seconds"))
        if parsed is None:
            break
        return float(parsed) if parsed > 0 else None
    runtime_default = _parse_float(
        getattr(RuntimeExecutorConfig, "COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS", None)
    )
    if runtime_default is not None:
        return float(runtime_default) if runtime_default > 0 else None
    return DEFAULT_COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS


def resolve_compaction_summary_max_chars(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get("compaction_summary_max_chars"))
        if parsed is not None and parsed >= 0:
            return min(MAX_COMPACTION_SUMMARY_CHARS, max(MIN_COMPACTION_SUMMARY_CHARS, parsed))
    return DEFAULT_COMPACTION_SUMMARY_MAX_CHARS


def resolve_compaction_transcript_max_chars(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get("compaction_transcript_max_chars"))
        if parsed is not None and parsed >= 0:
            return parsed
    return DEFAULT_COMPACTION_TRANSCRIPT_MAX_CHARS


def resolve_compaction_transcript_role_max_chars(
    processor_config: dict[str, Any] | None,
    role: str,
) -> int:
    """Resolve the per-message character budget for one transcript role.

    Precedence: the role-specific key, then the single global
    ``compaction_transcript_max_chars`` override, then the role default. ``0``
    means "no local cap" at every level, which is the shipped default.
    """
    normalized_role = str(role or "").strip().lower()
    if normalized_role not in COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS_KEYS:
        normalized_role = "system"
    role_key = COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS_KEYS[normalized_role]
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get(role_key))
        if parsed is not None and parsed >= 0:
            return min(
                MAX_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS,
                max(MIN_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS, parsed),
            )
    global_cap = resolve_compaction_transcript_max_chars(processor_config)
    if global_cap > 0:
        return min(MAX_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS, global_cap)
    return DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS[normalized_role]


def resolve_compaction_summary_arc_max_chars(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get(COMPACTION_SUMMARY_ARC_MAX_CHARS_KEY))
        if parsed is not None and parsed >= 0:
            return min(
                MAX_COMPACTION_SUMMARY_ARC_MAX_CHARS,
                max(MIN_COMPACTION_SUMMARY_ARC_MAX_CHARS, parsed),
            )
    return DEFAULT_COMPACTION_SUMMARY_ARC_MAX_CHARS


def resolve_compaction_summary_max_tokens(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get("compaction_summary_max_tokens"))
        if parsed is not None and parsed >= 0:
            return min(MAX_COMPACTION_SUMMARY_TOKENS, max(MIN_COMPACTION_SUMMARY_TOKENS, parsed))
    return DEFAULT_COMPACTION_SUMMARY_MAX_TOKENS


def resolve_compaction_transcript_max_tokens(processor_config: dict[str, Any] | None) -> int:
    for scope in iter_compaction_scopes(processor_config):
        parsed = _parse_int(scope.get("compaction_transcript_max_tokens"))
        if parsed is not None and parsed >= 0:
            return min(MAX_COMPACTION_TRANSCRIPT_TOKENS, max(MIN_COMPACTION_TRANSCRIPT_TOKENS, parsed))
    return DEFAULT_COMPACTION_TRANSCRIPT_MAX_TOKENS


def resolve_session_compaction_config(processor_config: dict[str, Any] | None) -> SessionCompactionConfig:
    return SessionCompactionConfig(
        recovery_mode=resolve_overflow_recovery_mode(processor_config),
        hybrid_threshold_tokens=_resolve_threshold(processor_config, key=HYBRID_THRESHOLD_TOKENS_KEY),
        token_threshold=_resolve_threshold(processor_config, key="token_threshold"),
        message_threshold=_resolve_threshold(processor_config, key="message_threshold"),
        turn_threshold=_resolve_threshold(processor_config, key="turn_threshold"),
        on_turn_end=_resolve_on_turn_end(processor_config),
        retention_window=_resolve_retention_window(processor_config),
        eviction_window=_resolve_eviction_window(processor_config),

        predictive_policy=resolve_predictive_compaction_policy(processor_config),
    )


__all__ = [
    "COMPACTION_MODE_AUTO",
    "COMPACTION_MODE_MANUAL",
    "COMPACTION_PREFIX_REUSE_ENABLED_KEY",
    "COMPACTION_SUMMARY_CAPACITY_DECLARATION_KEYS",
    "COMPACTION_SUMMARY_LLM_CONFIG_KEY",
    "COMPACTION_SUMMARY_MODEL_ENABLED_KEY",
    "CANONICAL_COMPACTION_STRATEGY_TOKEN_SETTING_KEYS",
    "DEFAULT_COMPACTION_PREFIX_REUSE_ENABLED",
    "DEFAULT_COMPACTION_SUMMARY_MODEL_ENABLED",
    "resolve_compaction_prefix_reuse_enabled",
    "resolve_compaction_strategy",
    "resolve_compaction_summary_capacity_declaration",
    "resolve_compaction_summary_llm_config",
    "resolve_compaction_summary_model_enabled",

    "COMPACTION_SUMMARY_OUTPUT_RESERVE_EXPLICIT_KEY",
    "CORE_PROMOTABLE_TOKEN_SETTING_KEYS",
    "DEFAULT_COMPACTION_RECOVERY_TARGET_RATIO",
    "DEFAULT_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS",
    "DEFAULT_COMPACTION_SUMMARY_MAX_CHARS",
    "DEFAULT_COMPACTION_SUMMARY_MAX_TOKENS",
    "DEFAULT_COMPACTION_SUMMARY_STREAM_TIMEOUT_SECONDS",
    "DEFAULT_COMPACTION_TRANSCRIPT_MAX_CHARS",
    "DEFAULT_COMPACTION_TRANSCRIPT_MAX_TOKENS",
    "DEFAULT_OVERFLOW_RECOVERY_MODE",
    "DEFAULT_PROMPT_TRIM_TARGET_RATIO",

    "DEFAULT_PREDICTIVE_COMPACTION_POLICY",
    "CANONICAL_COMPACTION_TOKEN_SETTING_KEYS",
    "DEFAULT_TOKEN_SETTINGS_EVICTION_WINDOW",
    "DEFAULT_TOKEN_SETTINGS_ON_TURN_END",
    "DEFAULT_TOKEN_SETTINGS_RETENTION_WINDOW",
    "HYBRID_THRESHOLD_TOKENS_KEY",
    "LEGACY_COMPACTION_TOKEN_SETTING_KEYS",
    "MAX_COMPACTION_SUMMARY_CHARS",
    "MAX_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS",
    "MAX_COMPACTION_SUMMARY_TOKENS",
    "MIN_COMPACTION_SUMMARY_CHARS",
    "MIN_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS",
    "MIN_COMPACTION_SUMMARY_TOKENS",
    "MIN_COMPACTION_TRANSCRIPT_TOKENS",
    "OVERFLOW_RECOVERY_MODE_COMPACTION",
    "OVERFLOW_RECOVERY_MODE_HYBRID",
    "OVERFLOW_RECOVERY_MODE_TRIM",

    "PREDICTIVE_COMPACTION_MINIMUM_EXPECTED_UTILITY_UNITS_KEY",
    "PREDICTIVE_COMPACTION_MINIMUM_TRIGGER_PROBABILITY_KEY",
    "PREDICTIVE_COMPACTION_MODE_KEY",
    "PREDICTIVE_COMPACTION_READINESS_HORIZON_RATIO_KEY",
    "PREDICTIVE_COMPACTION_SOFT_THRESHOLD_RATIO_KEY",
    "PROMOTABLE_COMPACTION_TOKEN_SETTING_KEYS",
    "PROMOTABLE_TOKEN_SETTING_KEYS",
    "SessionCompactionConfig",
    "compaction_summary_output_reserve_is_explicit",
    "extract_token_settings",
    "iter_compaction_scopes",
    "merge_runtime_processor_config",
    "promote_token_settings_to_root",
    "resolve_compaction_recovery_target_ratio",
    "resolve_compaction_summary_output_reserve_tokens",
    "resolve_compaction_summary_max_chars",
    "resolve_compaction_summary_max_tokens",
    "resolve_compaction_summary_stream_timeout_seconds",
    "resolve_compaction_transcript_max_chars",
    "resolve_compaction_transcript_role_max_chars",
    "resolve_compaction_transcript_max_tokens",
    "resolve_predictive_compaction_policy",
    "resolve_session_compaction_config",
    "VALID_PREDICTIVE_COMPACTION_MODES",
    "TOKEN_SETTINGS_KEY",
]
