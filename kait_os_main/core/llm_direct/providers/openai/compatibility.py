"""
OpenAI API Compatibility Layer
모델별 API 차이를 흡수하는 호환성 처리

2026년 주요 변경사항:
- GPT-5: max_tokens → max_completion_tokens
- GPT-5: reasoning/text payload 사용
- GPT-6 Astra: low/medium/high/xhigh/max 지원 (none/minimal은 low로 migration)
- GPT-5.6 (sol/terra/luna): medium 기본값 + none/low/medium/high/xhigh/max 지원,
  reasoning.mode=pro, reasoning.context(auto/all_turns/current_turn),
  prompt_cache_options 기반 explicit prompt caching
- GPT-5.5: medium 기본값 + none/low/medium/high/xhigh 지원
- GPT-5.4: none 기본값 + 1M context + xhigh 지원
- GPT-5.3 Codex: xhigh 추론 강도 지원 (none 미지원)
- o1/o3: reasoning 모델 특별 처리
"""

import logging
from typing import Any

from .persistent_reasoning import (
    build_persistent_reasoning_payload,
    resolve_persistent_reasoning_settings,
    supports_persistent_reasoning,
)

logger = logging.getLogger(__name__)


class OpenAICompatibility:
    """OpenAI 모델별 호환성 관리"""

    _PROMPT_CACHE_RETENTION_ALIASES = {
        "in_memory": "in-memory",
        "in-memory": "in-memory",
        "24h": "24h",
    }

    _PROMPT_CACHE_MODE_VALUES = frozenset({"implicit", "explicit"})
    # Legacy prompt_cache_retention drop is a static config condition; warn once
    # per (model, value) per process instead of on every request/probe call.
    _deprecated_retention_warned: set[tuple[str, str]] = set()
    _REASONING_CONTEXT_VALUES = frozenset({"auto", "all_turns", "current_turn"})

    @staticmethod
    def is_gpt5_model(model_name: str) -> bool:
        """GPT-5 계열 모델인지 확인 (GPT-5.1 포함)"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return (
            model_lower.startswith("gpt-5")
            or model_lower.startswith("gpt5")
            or "gpt-5.1" in model_lower
            or "gpt5.1" in model_lower
        )

    @staticmethod
    def is_gpt51_model(model_name: str) -> bool:
        """GPT-5.1 특정 모델인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.1" in model_lower or "gpt5.1" in model_lower

    @staticmethod
    def is_gpt52_model(model_name: str) -> bool:
        """GPT-5.2 특정 모델인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.2" in model_lower or "gpt5.2" in model_lower

    @staticmethod
    def is_gpt54_model(model_name: str) -> bool:
        """GPT-5.4 특정 모델인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.4" in model_lower or "gpt5.4" in model_lower

    @staticmethod
    def is_gpt55_model(model_name: str) -> bool:
        """GPT-5.5 특정 모델인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.5" in model_lower or "gpt5.5" in model_lower

    @staticmethod
    def is_gpt56_model(model_name: str) -> bool:
        """GPT-5.6 계열(gpt-5.6 alias, gpt-5.6-sol/terra/luna)인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.6" in model_lower or "gpt5.6" in model_lower

    @staticmethod
    def is_gpt6_astra_model(model_name: str) -> bool:
        """공개 API GPT-6 Astra 모델인지 확인."""
        if not model_name:
            return False
        return model_name.strip().lower() == "gpt-6-astra"

    @staticmethod
    def is_gpt63_astra_model(model_name: str) -> bool:
        """공개 API GPT-6.3 Astra인지 확인."""
        return (model_name or "").strip().lower() == "gpt-6.3-astra"

    @staticmethod
    def is_gpt6_model(model_name: str) -> bool:
        """Explicitly admitted GPT-6 models; do not infer future model support."""
        return (model_name or "").strip().lower() in {
            "gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna", "gpt-6.1-terra",
            "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra",
        }

    @staticmethod
    def is_responses_reasoning_family(model_name: str) -> bool:
        """KAIT가 Responses reasoning payload로 정규화하는 OpenAI 모델군."""
        return (
            OpenAICompatibility.is_gpt5_model(model_name)
            or OpenAICompatibility.is_reasoning_model(model_name)
            or OpenAICompatibility.is_gpt6_model(model_name)
        )

    @staticmethod
    def supports_gpt56_api_capabilities(model_name: str) -> bool:
        """GPT-5.6에서 구현된 frontier Responses capability를 공유하는 모델군."""
        return OpenAICompatibility.is_gpt56_model(model_name) or OpenAICompatibility.is_gpt6_model(
            model_name
        )

    @staticmethod
    def is_gpt5_chat_latest_model(model_name: str) -> bool:
        """GPT-5 Chat latest alias인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return model_lower == "gpt-5-chat-latest" or model_lower == "gpt5-chat-latest"

    @staticmethod
    def is_gpt53_codex_model(model_name: str) -> bool:
        """GPT-5.3 Codex 특정 모델인지 확인"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return "gpt-5.3-codex" in model_lower or "gpt5.3-codex" in model_lower

    @staticmethod
    def is_codex_model(model_name: str) -> bool:
        if not model_name:
            return False
        return "codex" in model_name.lower()

    @staticmethod
    def is_gpt51_base_model(model_name: str) -> bool:
        return OpenAICompatibility.is_gpt51_model(model_name) and not OpenAICompatibility.is_codex_model(model_name)

    @staticmethod
    def is_gpt52_base_model(model_name: str) -> bool:
        return OpenAICompatibility.is_gpt52_model(model_name) and not OpenAICompatibility.is_codex_model(model_name)

    @staticmethod
    def is_gpt51_codex_max_model(model_name: str) -> bool:
        if not model_name:
            return False
        model_lower = model_name.lower()
        return "gpt-5.1-codex-max" in model_lower or "gpt5.1-codex-max" in model_lower

    @staticmethod
    def supports_none_effort(model_name: str) -> bool:
        return (
            OpenAICompatibility.is_gpt51_base_model(model_name)
            or OpenAICompatibility.is_gpt52_base_model(model_name)
            or OpenAICompatibility.is_gpt54_model(model_name)
            or OpenAICompatibility.is_gpt55_model(model_name)
            or OpenAICompatibility.is_gpt56_model(model_name)
            or OpenAICompatibility.is_gpt5_chat_latest_model(model_name)
            or (model_name or "").strip().lower() in {"gpt-6-luna", "gpt-6.1-terra"}
        )

    @staticmethod
    def defaults_to_none_effort(model_name: str) -> bool:
        return (
            OpenAICompatibility.is_gpt51_base_model(model_name)
            or OpenAICompatibility.is_gpt52_base_model(model_name)
            or OpenAICompatibility.is_gpt54_model(model_name)
            or OpenAICompatibility.is_gpt5_chat_latest_model(model_name)
        )

    @staticmethod
    def supports_xhigh_effort(model_name: str) -> bool:
        return (
            OpenAICompatibility.is_gpt51_codex_max_model(model_name)
            or OpenAICompatibility.is_gpt52_model(model_name)
            or OpenAICompatibility.is_gpt53_codex_model(model_name)
            or OpenAICompatibility.is_gpt54_model(model_name)
            or OpenAICompatibility.is_gpt55_model(model_name)
            or OpenAICompatibility.is_gpt56_model(model_name)
            or OpenAICompatibility.is_gpt6_model(model_name)
            or OpenAICompatibility.is_gpt5_chat_latest_model(model_name)
        )

    @staticmethod
    def supports_max_effort(model_name: str) -> bool:
        """reasoning.effort=max는 GPT-5.6 및 GPT-6 Astra 공식 계약이다."""
        return OpenAICompatibility.supports_gpt56_api_capabilities(model_name)

    @staticmethod
    def supports_ultrafast_tier(model_name: str) -> bool:
        """Ultrafast service tier는 access-gated이며 모델별로 다르다.

        GPT-6.2 Astra/Sol은 Ultrafast를 지원하지만, GPT-6.3 Astra는 공식
        migration guide가 미지원을 명시한다(ultrafast → fast 또는 생략).
        """
        return not OpenAICompatibility.is_gpt63_astra_model(model_name)

    @staticmethod
    def supports_reasoning_mode_pro(model_name: str) -> bool:
        """reasoning.mode=pro는 GPT-5.6 및 GPT-6 Astra 공식 계약이다.

        GPT-6.3 Astra는 공식 migration guide가 pro mode 미지원을 명시하므로
        GPT-6 계열 소속만으로 승계하지 않는다.
        """
        if OpenAICompatibility.is_gpt63_astra_model(model_name):
            return False
        return OpenAICompatibility.supports_gpt56_api_capabilities(model_name)

    @staticmethod
    def supports_reasoning_mode_ultra(model_name: str) -> bool:
        """Ultra는 KAIT의 멀티 에이전트 오케스트레이션 모드다.

        공식 Multi-agent beta 가용 모델(GPT-6.3/6.2 Astra, GPT-6.2/6.1 Sol,
        GPT-5.6 계열)에서만 켜진다. reasoning.mode 와이어 값이 아니라
        `multi_agent.enabled` 요청으로 나간다.
        """
        return OpenAICompatibility.supports_gpt56_api_capabilities(model_name)

    @staticmethod
    def supports_reasoning_context(model_name: str) -> bool:
        """reasoning.context(persisted reasoning)는 frontier Responses 계약이다.

        공식 reasoning guide는 `all_turns` 지원 모델을 GPT-5.6 계열과 GPT-6.1 Sol로
        열거하고 GPT-6.3 Astra를 포함하지 않는다. 근거 없는 승계 대신 drop+warn한다.
        """
        if OpenAICompatibility.is_gpt63_astra_model(model_name):
            return False
        return OpenAICompatibility.supports_gpt56_api_capabilities(model_name)

    @staticmethod
    def is_gpt5_minimal_model(model_name: str) -> bool:
        if not model_name:
            return False
        model_lower = model_name.lower()
        return (
            OpenAICompatibility.is_gpt5_model(model_name)
            and "gpt-5.1" not in model_lower
            and "gpt5.1" not in model_lower
            and "gpt-5.2" not in model_lower
            and "gpt5.2" not in model_lower
            and "gpt-5.3" not in model_lower
            and "gpt5.3" not in model_lower
            and "gpt-5.4" not in model_lower
            and "gpt5.4" not in model_lower
            and "gpt-5.5" not in model_lower
            and "gpt5.5" not in model_lower
            and "gpt-5.6" not in model_lower
            and "gpt5.6" not in model_lower
            and "gpt-5-chat-latest" not in model_lower
            and "gpt5-chat-latest" not in model_lower
            and "codex" not in model_lower
        )

    @staticmethod
    def is_reasoning_model(model_name: str) -> bool:
        """Reasoning 모델인지 확인 (o1, o3, o4 등)"""
        if not model_name:
            return False

        model_lower = model_name.lower()
        return (
            model_lower.startswith("o1")
            or model_lower.startswith("o3")
            or model_lower.startswith("o4")
            or "-preview" in model_lower
            and "o" in model_lower
        )

    @staticmethod
    def is_deep_research_model(model_name: str) -> bool:
        """Deep Research 전용 Responses 모델인지 확인."""
        if not model_name:
            return False

        model_lower = model_name.lower().strip()
        return model_lower.startswith("o3-deep-research") or model_lower.startswith("o4-mini-deep-research")

    @staticmethod
    def _responses_style_config(config: Any) -> dict[str, Any]:
        if not isinstance(config, dict):
            return {}

        responses_cfg = config.get("responses")
        if isinstance(responses_cfg, dict):
            return responses_cfg

        nested_config = config.get("config")
        if isinstance(nested_config, dict):
            nested_responses_cfg = nested_config.get("responses")
            if isinstance(nested_responses_cfg, dict):
                return nested_responses_cfg

        return {}

    @staticmethod
    def _resolve_prompt_cache_key(config: Any) -> str | None:
        if not isinstance(config, dict):
            return None

        nested_config = config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            OpenAICompatibility._responses_style_config(config).get("prompt_cache_key"),
            config.get("prompt_cache_key"),
            nested_config.get("prompt_cache_key"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()

        return None

    @classmethod
    def _normalize_prompt_cache_retention(cls, raw_value: Any) -> str | None:
        if not isinstance(raw_value, str):
            return None

        normalized = raw_value.strip().lower()
        if not normalized:
            return None

        return cls._PROMPT_CACHE_RETENTION_ALIASES.get(normalized)

    @classmethod
    def _resolve_prompt_cache_retention(cls, config: Any) -> str | None:
        if not isinstance(config, dict):
            return None

        nested_config = config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        for candidate in (
            cls._responses_style_config(config).get("prompt_cache_retention"),
            config.get("prompt_cache_retention"),
            nested_config.get("prompt_cache_retention"),
        ):
            normalized = cls._normalize_prompt_cache_retention(candidate)
            if normalized:
                return normalized
            if isinstance(candidate, str) and candidate.strip():
                logger.warning(
                    "[OpenAI Compat] Ignoring unsupported prompt_cache_retention=%s (expected in-memory or 24h)",
                    candidate,
                )

        return None

    @classmethod
    def _resolve_prompt_cache_options(cls, config: Any) -> dict[str, Any] | None:
        """GPT-5.6/GPT-6 Astra explicit prompt caching 옵션을 정규화한다."""
        if not isinstance(config, dict):
            return None

        nested_config = config.get("config")
        nested_config = nested_config if isinstance(nested_config, dict) else {}

        raw_options = None
        for candidate in (
            cls._responses_style_config(config).get("prompt_cache_options"),
            config.get("prompt_cache_options"),
            nested_config.get("prompt_cache_options"),
        ):
            if isinstance(candidate, dict) and candidate:
                raw_options = candidate
                break

        if raw_options is None:
            return None

        normalized: dict[str, Any] = {}

        raw_mode = raw_options.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            mode = raw_mode.strip().lower()
            if mode in cls._PROMPT_CACHE_MODE_VALUES:
                normalized["mode"] = mode
            else:
                logger.warning(
                    "[OpenAI Compat] Ignoring unsupported prompt_cache_options.mode=%s (expected implicit or explicit)",
                    raw_mode,
                )

        raw_ttl = raw_options.get("ttl")
        if isinstance(raw_ttl, str) and raw_ttl.strip():
            normalized["ttl"] = raw_ttl.strip()
        elif isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool):
            normalized["ttl"] = raw_ttl

        return normalized or None

    @staticmethod
    def fixed_reasoning_efforts(model_name: str) -> set[str]:
        model = model_name.lower()
        if OpenAICompatibility.is_gpt52_base_model(model):
            return {"none", "low", "medium", "high", "xhigh"}
        levels = {"low", "medium", "high"}
        if OpenAICompatibility.supports_none_effort(model):
            levels.add("none")
        if OpenAICompatibility.supports_xhigh_effort(model):
            levels.add("xhigh")
        if OpenAICompatibility.supports_max_effort(model):
            levels.add("max")
        if OpenAICompatibility.is_gpt5_minimal_model(model):
            levels.add("minimal")
        return levels

    @staticmethod
    def reasoning_choices(model_name: str | None, options: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The composer and processor editor must offer the same wire-capable choices."""
        model = (model_name or "").strip().lower()
        supported = OpenAICompatibility.fixed_reasoning_efforts(model) if model else None
        if supported is not None and supports_persistent_reasoning(model):
            supported.add("persistent")
        return [option for option in options if (
            option.get("value") in supported if supported is not None else option.get("value") != "persistent"
        )]

    @staticmethod
    def prepare_api_params(model_name: str, base_kwargs: dict[str, Any]) -> dict[str, Any]:
        """
        모델에 맞게 API 파라미터 준비
        """
        kwargs = base_kwargs.copy()
        config = kwargs.get("config", {}) or {}
        model_lower = model_name.lower()

        # GPT-5, GPT-6 Astra 또는 o-series 추론 모델인지 확인
        use_responses_api = OpenAICompatibility.is_responses_reasoning_family(model_lower)

        if use_responses_api:
            # 1) reasoning payload (Responses API)
            reasoning_config = config.get("reasoning", {}) if isinstance(config, dict) else {}
            if not isinstance(reasoning_config, dict):
                reasoning_config = {}

            persistent_settings = resolve_persistent_reasoning_settings(config)
            persistent_enabled = bool(persistent_settings.get("enabled"))
            use_persistent_reasoning = persistent_enabled and supports_persistent_reasoning(model_lower)
            if persistent_enabled and not use_persistent_reasoning:
                logger.warning(
                    "[OpenAI Compat] reasoning.persistent is only supported on gpt-6.3-astra; "
                    "ignoring it for model=%s",
                    model_name,
                )

            if use_persistent_reasoning:
                # Persistent reasoning: reasoning.experimental.persistent.deadline='24h'
                # with reasoning.effort unset (a fixed effort cannot be combined).
                reasoning_payload: dict[str, Any] = build_persistent_reasoning_payload(
                    persistent_settings["deadline"]
                )
                effort: str | None = None
                logger.info(
                    "[OpenAI Compat] Persistent reasoning enabled for model=%s (deadline=%s, effort unset)",
                    model_name,
                    persistent_settings["deadline"],
                )
            else:
                reasoning_toggle: bool | None = None
                if isinstance(reasoning_config.get("enabled"), bool):
                    reasoning_toggle = reasoning_config.get("enabled")
                elif isinstance(reasoning_config.get("show_reasoning"), bool):
                    reasoning_toggle = reasoning_config.get("show_reasoning")
                elif isinstance(config, dict) and isinstance(config.get("show_reasoning"), bool):
                    reasoning_toggle = config.get("show_reasoning")

                if reasoning_toggle is None:
                    reasoning_toggle = True

                raw_effort = reasoning_config.get("effort")
                if reasoning_toggle is False:
                    if OpenAICompatibility.supports_none_effort(model_lower):
                        raw_effort = "none"
                    elif OpenAICompatibility.is_gpt5_minimal_model(model_lower):
                        raw_effort = "minimal"
                    else:
                        raw_effort = "low"
                    logger.info(
                        "[OpenAI Compat] Reasoning toggle OFF for model=%s; forcing lowest supported effort=%s",
                        model_name,
                        raw_effort,
                    )
                elif raw_effort is None:
                    # GPT-5.5 supports none but officially defaults to medium.
                    # GPT-5.4 계열 + gpt-5.1/gpt-5.2 base 모델은 none을 기본 허용
                    raw_effort = "none" if OpenAICompatibility.defaults_to_none_effort(model_lower) else "medium"

                # Backward compat: minimal 지원 범위를 모델별로 정규화
                effort = str(raw_effort).lower()
                # Astra는 none/minimal을 지원하지 않는다. Migration guide에 따라 low로 올린다.
                if OpenAICompatibility.is_gpt6_model(model_lower) and (
                    effort == "minimal" or (effort == "none" and not OpenAICompatibility.supports_none_effort(model_lower))
                ):
                    effort = "low"
                if effort == "minimal":
                    if OpenAICompatibility.is_gpt5_minimal_model(model_lower):
                        effort = "minimal"
                    elif OpenAICompatibility.supports_none_effort(model_lower):
                        effort = "none"
                    else:
                        effort = "low"

                valid_efforts = OpenAICompatibility.fixed_reasoning_efforts(model_lower)

                if effort not in valid_efforts:
                    logger.warning(
                        "[OpenAI Compat] Invalid effort='%s', converting to 'medium' (valid: %s)",
                        effort,
                        sorted(valid_efforts),
                    )
                    effort = "medium"

                reasoning_payload = {"effort": effort}
                # effort=none은 reasoning 비활성이므로 summary를 요청하지 않는다.
                if reasoning_toggle is True and effort != "none":
                    reasoning_payload["summary"] = "auto"

                # Frontier pro mode: reasoning.mode=pro (Pro 전용 모델 slug 없음).
                raw_reasoning_mode = reasoning_config.get("mode")
                if isinstance(raw_reasoning_mode, str) and raw_reasoning_mode.strip():
                    reasoning_mode = raw_reasoning_mode.strip().lower()
                    if reasoning_mode == "pro":
                        if OpenAICompatibility.supports_reasoning_mode_pro(model_lower):
                            reasoning_payload["mode"] = "pro"
                        else:
                            logger.warning(
                                "[OpenAI Compat] reasoning.mode=pro is only supported on GPT-5.6/GPT-6 Astra; "
                                "dropping it for model=%s",
                                model_name,
                            )
                    elif reasoning_mode == "ultra":
                        # Ultra는 reasoning.mode 와이어 값이 아니다. 같은 설정에서
                        # multi_agent 요청을 켜는 오케스트레이션 모드이며, 그 계약은
                        # responses._resolve_multi_agent_config가 소유한다.
                        pass
                    elif reasoning_mode not in {"default", "standard"}:
                        logger.warning(
                            "[OpenAI Compat] Ignoring unsupported reasoning.mode=%s (expected pro, ultra or default)",
                            raw_reasoning_mode,
                        )

                # Frontier persisted reasoning: reasoning.context=auto|all_turns|current_turn.
                raw_reasoning_context = reasoning_config.get("context")
                if isinstance(raw_reasoning_context, str) and raw_reasoning_context.strip():
                    reasoning_context = raw_reasoning_context.strip().lower()
                    if reasoning_context not in OpenAICompatibility._REASONING_CONTEXT_VALUES:
                        logger.warning(
                            "[OpenAI Compat] Ignoring unsupported reasoning.context=%s "
                            "(expected auto, all_turns, or current_turn)",
                            raw_reasoning_context,
                        )
                    elif not OpenAICompatibility.supports_reasoning_context(model_lower):
                        logger.warning(
                            "[OpenAI Compat] reasoning.context is only supported on GPT-5.6/GPT-6 Astra; "
                            "dropping it for model=%s",
                            model_name,
                        )
                    elif reasoning_context != "auto":
                        # auto는 모델 기본값이므로 request에 명시하지 않는다.
                        reasoning_payload["context"] = reasoning_context

            kwargs["reasoning"] = reasoning_payload

            # 2) text payload (verbosity) for GPT-5 and GPT-6 Astra
            if OpenAICompatibility.is_gpt5_model(model_lower) or OpenAICompatibility.is_gpt6_model(
                model_lower
            ):
                text_payload = kwargs.get("text")
                if not isinstance(text_payload, dict):
                    text_payload = {}
                text_payload["verbosity"] = config.get("verbosity", "medium")
                kwargs["text"] = text_payload

            # 3) remove unsupported params for Responses API
            # Sampling params:
            # - gpt-5.5 / gpt-5.4 / gpt-5.2 / gpt-5.1: temperature/top_p/logprobs only allowed when effort == "none"
            # - gpt-5.3-codex: low/medium/high/xhigh only (sampling params 비허용)
            # - older gpt-5 family models: remove these fields entirely
            allow_sampling_params = False
            if effort is not None and OpenAICompatibility.supports_none_effort(model_lower):
                allow_sampling_params = effort == "none"

            unsupported_params = ["presence_penalty", "frequency_penalty", "reasoning_effort", "verbosity"]
            if not allow_sampling_params:
                unsupported_params.extend(["temperature", "top_p", "logprobs"])
            if OpenAICompatibility.is_gpt6_model(model_lower) and not allow_sampling_params:
                # GPT-6 rejects sampling/logprob controls while reasoning is enabled.
                unsupported_params.extend(["temperature", "top_p", "top_logprobs", "logprobs"])

            for param in unsupported_params:
                if param in kwargs:
                    removed_value = kwargs.pop(param)
                    logger.debug("[OpenAI Compat] Removed %s=%s (unsupported)", param, removed_value)

            # 4) Responses API token budget param
            # Prefer max_output_tokens; translate deprecated names when present.
            if "max_output_tokens" not in kwargs:
                if "max_completion_tokens" in kwargs:
                    kwargs["max_output_tokens"] = kwargs.pop("max_completion_tokens")
                elif "max_tokens" in kwargs:
                    kwargs["max_output_tokens"] = kwargs.pop("max_tokens")

        # Prompt Caching applies to both Responses and Chat Completions surfaces.
        semantic_cache_disabled = bool(
            isinstance(config, dict)
            and config.get("__semantic_stable_prefix_cache_disabled") is True
        )
        prompt_cache_key = None
        if not semantic_cache_disabled:
            prompt_cache_key = OpenAICompatibility._resolve_prompt_cache_key(config)
        if prompt_cache_key:
            kwargs["prompt_cache_key"] = prompt_cache_key
            logger.debug("[OpenAI Compat] Set prompt_cache_key=%s", prompt_cache_key)

        prompt_cache_retention = OpenAICompatibility._resolve_prompt_cache_retention(config)
        if prompt_cache_retention:
            kwargs["prompt_cache_retention"] = prompt_cache_retention
            logger.debug("[OpenAI Compat] Set prompt_cache_retention=%s", prompt_cache_retention)

        prompt_cache_options = OpenAICompatibility._resolve_prompt_cache_options(config)
        if prompt_cache_options:
            kwargs["prompt_cache_options"] = prompt_cache_options
            logger.debug("[OpenAI Compat] Set prompt_cache_options=%s", prompt_cache_options)

        # GPT-5.6/GPT-6 Astra: prompt_cache_retention은 deprecated다. retention 값
        # (in-memory/24h)은 유효한 prompt_cache_options.ttl 값이 아니므로
        # 30m/12h와 같은 새 TTL로 임의 변환하지 않고 drop한다.
        if OpenAICompatibility.supports_gpt56_api_capabilities(model_lower) and "prompt_cache_retention" in kwargs:
            legacy_retention = kwargs.pop("prompt_cache_retention")
            cache_options = kwargs.get("prompt_cache_options")
            if isinstance(cache_options, dict) and cache_options.get("ttl") is not None:
                # The supported replacement is already in effect, so the legacy
                # key is dropped without any operator action left to take.
                logger.debug(
                    "[OpenAI Compat] Dropping deprecated prompt_cache_retention=%s on GPT-5.6/GPT-6 Astra; "
                    "prompt_cache_options.ttl is already set.",
                    legacy_retention,
                )
            else:
                warn_key = (model_lower, str(legacy_retention))
                if warn_key not in OpenAICompatibility._deprecated_retention_warned:
                    OpenAICompatibility._deprecated_retention_warned.add(warn_key)
                    logger.warning(
                        "[OpenAI Compat] prompt_cache_retention=%s is deprecated on GPT-5.6/GPT-6 Astra; "
                        "dropping it. Use the model-supported prompt_cache_options.ttl instead.",
                        legacy_retention,
                    )

        # GPT-5.6/GPT-6 Astra: 신뢰성 높은 캐시 매칭(implicit/explicit 공통)은
        # prompt_cache_key가 있어야 활성화된다. 강제하지는 않되 advisory를 남긴다.
        if (
            OpenAICompatibility.supports_gpt56_api_capabilities(model_lower)
            and kwargs.get("prompt_cache_options")
            and not kwargs.get("prompt_cache_key")
        ):
            logger.info(
                "[OpenAI Compat] prompt_cache_options set without prompt_cache_key on GPT-5.6/GPT-6 Astra; "
                "set prompt_cache_key to enable the more reliable cache matching."
            )

        # API 호출에 불필요한 config 객체 제거
        kwargs.pop("config", None)

        return kwargs

    @staticmethod
    def get_model_capabilities(model_name: str) -> dict[str, Any]:
        """
        모델의 능력/제한 반환
        """
        if not model_name:
            return {"max_context": 128000, "supports_vision": True, "supports_tools": True, "supports_streaming": True}

        model_lower = model_name.lower()

        # GPT-6 Astra public API model card.
        if OpenAICompatibility.is_gpt6_model(model_lower):
            # GPT-6.3 Astra는 pro mode와 reasoning.context를 공식 문서가
            # 지원 대상으로 열거하지 않는다(6.2 Astra와 다른 지점).
            is_gpt63 = OpenAICompatibility.is_gpt63_astra_model(model_lower)
            return {
                "max_context": 1050000,
                **({"max_input": 922000} if model_lower in {
                    "gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra",
                } else {}),
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_apply_patch": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "supports_reasoning_mode_pro": not is_gpt63,
                "supports_reasoning_mode_ultra": True,
                "supports_reasoning_context": not is_gpt63,
                "supports_programmatic_tool_calling": True,
                "default_reasoning_effort": "medium",
                "temperature_conditional": OpenAICompatibility.supports_none_effort(model_lower),
                "param_name": "max_output_tokens",
            }

        # GPT-5.6 (sol/terra/luna). 공개 스펙에 별도 한도가 없어 GPT-5.5 플랫폼 한도를 승계한다.
        if OpenAICompatibility.is_gpt56_model(model_lower):
            return {
                "max_context": 1000000,
                "max_input": 1000000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_apply_patch": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "supports_reasoning_mode_pro": True,
                "supports_reasoning_mode_ultra": True,
                "supports_reasoning_context": True,
                "supports_programmatic_tool_calling": True,
                "default_reasoning_effort": "medium",
                "temperature_conditional": True,
                "param_name": "max_output_tokens",
            }

        # GPT-5.5
        if OpenAICompatibility.is_gpt55_model(model_lower):
            return {
                "max_context": 1000000,
                "max_input": 1000000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_apply_patch": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "default_reasoning_effort": "medium",
                "temperature_conditional": True,
                "param_name": "max_output_tokens",
            }

        # GPT-5.4 계열
        if OpenAICompatibility.is_gpt54_model(model_lower) or OpenAICompatibility.is_gpt5_chat_latest_model(model_lower):
            return {
                "max_context": 1000000,
                "max_input": 1000000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "default_reasoning_effort": "none",
                "temperature_conditional": True,
                "param_name": "max_output_tokens",
            }

        # GPT-5.2 (base)
        if OpenAICompatibility.is_gpt52_base_model(model_lower):
            return {
                "max_context": 400000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "default_reasoning_effort": "none",
                "temperature_conditional": True,
                # Responses API token budget param
                "param_name": "max_output_tokens",
            }

        # GPT-5.2 Codex 계열
        if OpenAICompatibility.is_gpt52_model(model_lower):
            return {
                "max_context": 400000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "default_reasoning_effort": "medium",
                "param_name": "max_output_tokens",
            }

        # GPT-5.3 Codex
        if OpenAICompatibility.is_gpt53_codex_model(model_lower):
            return {
                "max_context": 400000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "default_reasoning_effort": "medium",
                # Responses API token budget param
                "param_name": "max_output_tokens",
            }

        # GPT-5.1 base
        if OpenAICompatibility.is_gpt51_base_model(model_lower):
            return {
                "max_context": 400000,
                "max_input": 272000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_apply_patch": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "default_reasoning_effort": "none",
                "temperature_conditional": True,
                "param_name": "max_output_tokens",
            }

        # GPT-5.1 Codex 계열
        if OpenAICompatibility.is_gpt51_model(model_lower):
            return {
                "max_context": 400000,
                "max_input": 272000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "supports_apply_patch": True,
                "supports_shell": True,
                "supports_custom_tools": True,
                "default_reasoning_effort": "medium",
                "temperature_conditional": False,
                "param_name": "max_output_tokens",
            }

        # GPT-5 시리즈 (이전 세대)
        elif OpenAICompatibility.is_gpt5_model(model_lower):
            return {
                "max_context": 400000,
                "max_output": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_verbosity": True,
                "default_reasoning_effort": "medium",
                # Responses API token budget param
                "param_name": "max_output_tokens",
            }

        # Deep Research 모델
        elif OpenAICompatibility.is_deep_research_model(model_lower):
            return {
                "max_context": 128000,
                "supports_vision": False,
                "supports_tools": True,
                "supports_streaming": True,
                "supports_reasoning": True,
                "supports_citations": True,
                "param_name": "max_output_tokens",
            }

        # Reasoning 모델
        elif OpenAICompatibility.is_reasoning_model(model_lower):
            return {
                "max_context": 128000,
                "supports_vision": False,
                "supports_tools": False,  # 제한적
                "supports_streaming": True,
                "supports_reasoning": True,
                # Responses API token budget param
                "param_name": "max_output_tokens",
            }

        # GPT-4o 시리즈
        elif "gpt-4o" in model_lower or "gpt-4-turbo" in model_lower:
            return {
                "max_context": 128000,
                "supports_vision": True,
                "supports_tools": True,
                "supports_streaming": True,
                "param_name": "max_tokens",  # 기존 방식
            }

        # GPT-4 시리즈
        elif model_lower.startswith("gpt-4"):
            return {
                "max_context": 32768 if "32k" in model_lower else 8192,
                "supports_vision": "vision" in model_lower,
                "supports_tools": True,
                "supports_streaming": True,
                "param_name": "max_tokens",
            }

        # 기본값 (GPT-3.5 등)
        return {
            "max_context": 16385,
            "supports_vision": False,
            "supports_tools": True,
            "supports_streaming": True,
            "param_name": "max_tokens",
        }
