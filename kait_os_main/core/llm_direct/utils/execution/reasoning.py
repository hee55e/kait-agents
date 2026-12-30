"""
Reasoning (Thinking) Handler
Centralized logic for extracting and enabling reasoning content across different providers,
especially useful for the Custom (OpenAI-compatible) provider.
"""

import logging
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.enums import SegmentType

from ..contracts import (
    KNOWN_THINKING_EFFORTS,
    level_to_budget,
    normalize_thinking_effort,
)

logger = logging.getLogger(__name__)

class ReasoningMapper:
    """
    Handles extraction of reasoning/thinking content from streaming chunks
    and provides configuration help for enabling reasoning on various models.
    """
    _PROFILE_ALIASES: dict[str, str] = {
        "auto": "auto",
        "none": "none",
        "off": "none",
        "disabled": "none",
        "openai": "openai",
        "gpt": "openai",
        "o_series": "openai",
        "qwen": "qwen",
        "qwq": "qwen",
        "dashscope": "qwen",
        "claude": "claude_proxy",
        "anthropic_proxy": "claude_proxy",
        "claude_proxy": "claude_proxy",
        "gemini": "gemini_proxy",
        "google_proxy": "gemini_proxy",
        "gemini_proxy": "gemini_proxy",
        "deepseek": "deepseek",
    }

    # DeepSeek's own API documents none/low/high/max (minimal->low, medium/xhigh->high).
    # The AIEEV gateway rejects medium and minimal with HTTP 400, so the shared profile
    # clamps to the intersection that both endpoints accept.
    _DEEPSEEK_EFFORT_MAP: dict[str, str] = {
        "none": "none",
        "auto": "high",
        "minimal": "low",
        "low": "low",
        "medium": "high",
        "high": "high",
        "xhigh": "xhigh",
    }

    @staticmethod
    def _normalize_reasoning_value(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value if value != "" else None
        if isinstance(value, dict):
            for key in ("text", "content", "reasoning", "thinking", "summary"):
                nested = value.get(key)
                normalized = ReasoningMapper._normalize_reasoning_value(nested)
                if normalized is not None:
                    return normalized
            extracted = extract_text(value)
            return extracted if extracted != "" else None
        if isinstance(value, list):
            extracted = extract_text(value)
            return extracted if extracted != "" else None
        text = str(value)
        return text if text != "" else None

    @staticmethod
    def extract_reasoning(delta: Any) -> str | None:
        """
        Extract reasoning/thinking snippet from an OpenAI-compatible delta.
        
        Supports:
        - reasoning_content (DeepSeek, Ollama, Qwen, OpenRouter)
        - reasoning (OpenAI GPT-5.1+)
        - thinking (Common proxy pattern)
        - Anthropic-style 'thinking' type in content list (if mapped by proxy)
        """
        if not delta:
            return None

        # 1. Standard/Common reasoning fields
        for field in [
            "reasoning_content",
            "reasoning",
            "thinking",
            "thinking_content",
            "reasoningContent",
            "thinkingContent",
        ]:
            val = getattr(delta, field, None)
            normalized = ReasoningMapper._normalize_reasoning_value(val)
            if normalized:
                return normalized

        # 2. Check for dictionary-style access
        if isinstance(delta, dict):
            # 2.1 Direct fields
            for field in [
                "reasoning_content",
                "reasoning",
                "thinking",
                "thinking_content",
                "reasoningContent",
                "thinkingContent",
            ]:
                if field in delta:
                    normalized = ReasoningMapper._normalize_reasoning_value(delta[field])
                    if normalized:
                        return normalized
            
            # 2.2 Content list pattern (Anthropic style via proxies)
            content = delta.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == SegmentType.THINKING:
                        return part.get("thinking") or part.get("content")

        return None

    @staticmethod
    def _resolve_reasoning_toggle(config: dict[str, Any]) -> bool | None:
        """Resolve the explicit request-side reasoning toggle."""
        if not isinstance(config, dict):
            return None

        reasoning_cfg = config.get("reasoning")
        if not isinstance(reasoning_cfg, dict):
            return None
        enabled_flag = reasoning_cfg.get("enabled")
        return enabled_flag if isinstance(enabled_flag, bool) else None

    @staticmethod
    def _normalize_profile(raw_profile: Any) -> str | None:
        if raw_profile is None:
            return None
        key = str(raw_profile).strip().lower()
        if not key:
            return None
        return ReasoningMapper._PROFILE_ALIASES.get(key)

    @staticmethod
    def _resolve_profile(model_name: str, config_dict: dict[str, Any], reasoning_cfg: dict[str, Any]) -> str:
        raw_profile = (
            reasoning_cfg.get("profile")
            or config_dict.get("reasoning_profile")
            or config_dict.get("thinking_profile")
            or "auto"
        )
        explicit = ReasoningMapper._normalize_profile(raw_profile)
        if explicit and explicit != "auto":
            return explicit

        model_lower = (model_name or "").lower()
        if any(kw in model_lower for kw in ("qwen", "qwq")):
            return "qwen"
        if "deepseek" in model_lower:
            return "deepseek"
        if "claude" in model_lower:
            return "claude_proxy"
        if any(kw in model_lower for kw in ("o1", "o3", "o4", "gpt-5", "gpt5")):
            return "openai"
        if "gemini" in model_lower:
            return "gemini_proxy"
        return "none"

    @staticmethod
    def _resolve_effort(config_dict: dict[str, Any], reasoning_cfg: dict[str, Any], default: str = "medium") -> str:
        raw_effort = reasoning_cfg.get("effort")
        if raw_effort is None:
            raw_effort = config_dict.get("reasoning_effort")
        if raw_effort is None:
            raw_effort = config_dict.get("effort")

        effort = normalize_thinking_effort(raw_effort, default=default)
        if effort not in KNOWN_THINKING_EFFORTS:
            logger.warning("[ReasoningMapper] Unknown effort=%s, fallback=%s", effort, default)
            return default
        return effort

    @staticmethod
    def _resolve_budget_tokens(config_dict: dict[str, Any], reasoning_cfg: dict[str, Any]) -> int | None:
        candidates = (
            reasoning_cfg.get("thinking_budget_tokens"),
            reasoning_cfg.get("budget_tokens"),
            config_dict.get("thinking_budget_tokens"),
            config_dict.get("max_thinking_tokens"),
        )
        for value in candidates:
            if value is None:
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                logger.warning("[ReasoningMapper] Invalid thinking budget value ignored: %s", value)

        effort = ReasoningMapper._resolve_effort(config_dict, reasoning_cfg, default="medium")
        return level_to_budget(effort)

    @staticmethod
    def get_extra_params(model_name: str, config: dict[str, Any]) -> dict[str, Any]:
        """
        Get extra parameters required to enable reasoning for specific models or providers
        when used through an OpenAI-compatible endpoint.
        """
        config_dict = config if isinstance(config, dict) else {}
        reasoning_toggle = ReasoningMapper._resolve_reasoning_toggle(config)
        reasoning_cfg = config_dict.get("reasoning", {})
        if not isinstance(reasoning_cfg, dict):
            reasoning_cfg = {}

        profile = ReasoningMapper._resolve_profile(model_name, config_dict, reasoning_cfg)

        if reasoning_toggle is not True:
            # An explicit OFF must reach a provider whose default is thinking ON.
            # Only the deepseek profile owns an off switch that is safe to send.
            if reasoning_toggle is False and profile == "deepseek":
                return {"reasoning_effort": "none"}
            return {}

        extra_body: dict[str, Any] = {}
        if profile == "none":
            return extra_body

        if profile == "deepseek":
            effort = ReasoningMapper._resolve_effort(config_dict, reasoning_cfg, default="high")
            extra_body["reasoning_effort"] = ReasoningMapper._DEEPSEEK_EFFORT_MAP.get(effort, "high")
            return extra_body

        if profile == "qwen":
            extra_body["enable_thinking"] = True
            return extra_body

        if profile == "openai":
            effort = ReasoningMapper._resolve_effort(config_dict, reasoning_cfg, default="medium")
            if effort == "auto":
                effort = "medium"
            extra_body["reasoning_effort"] = effort
            return extra_body

        if profile == "claude_proxy":
            budget = ReasoningMapper._resolve_budget_tokens(config_dict, reasoning_cfg)
            if budget is None:
                return extra_body
            if budget == 0:
                extra_body["thinking"] = {"type": "disabled"}
            elif budget < 0:
                extra_body["thinking"] = {"type": "adaptive"}
            else:
                extra_body["thinking"] = {"type": "enabled", "budget_tokens": budget}
            return extra_body

        if profile == "gemini_proxy":
            extra_body["include_reasoning"] = True
            budget = ReasoningMapper._resolve_budget_tokens(config_dict, reasoning_cfg)
            if isinstance(budget, int) and budget > 0:
                extra_body["thinking_budget_tokens"] = budget

        return extra_body

    @staticmethod
    def is_reasoning_enabled(model_name: str, config: dict[str, Any]) -> bool:
        """Return whether ``reasoning.enabled`` explicitly enables the request.

        Capability flags, display-side ``show_reasoning``, non-empty reasoning
        objects, and model-name heuristics never enable a request.
        """
        del model_name  # Retained in the public signature for compatibility.
        return ReasoningMapper._resolve_reasoning_toggle(config) is True
