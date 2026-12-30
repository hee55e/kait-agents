"""Effective LLM request configuration as always-loaded context.

Emits what will actually be sent to the provider for the running processor,
not merely what the UI stores. The distinction is the whole point: a stored
``reasoning.effort`` can be silently dropped by profile resolution, and a
reasoning toggle can be ON while injecting no provider parameters at all.

Read-only and database-free.
"""

from __future__ import annotations

import json
import logging
import os
from html import escape
from typing import Any

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)

#: Every section is ON unless the processor explicitly disables it.
_SECTION_DEFAULTS: dict[str, bool] = {
    "show_provider": True,
    "show_model": True,
    "show_env": True,
    "show_reasoning": True,
    "show_overflow": True,
    "show_params": True,
    "show_runtime": True,
}

_IMPORT_CACHE: dict[str, Any] = {}


def _truthy(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)


def _compact(value: Any) -> str:
    if value is None:
        return "none"
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except Exception:  # pragma: no cover - defensive
            return str(value)
    return str(value)


def _attr(value: Any) -> str:
    return escape(_compact(value), quote=True)


def _load_reasoning_tools() -> tuple[Any, Any]:
    """Resolve the production reasoning normalizer/mapper once per process."""
    if _IMPORT_CACHE.get("ready"):
        return _IMPORT_CACHE.get("mapper"), _IMPORT_CACHE.get("normalizer")

    mapper = None
    normalizer = None
    try:
        from kait_os_main.core.llm_direct.utils import ReasoningMapper

        mapper = ReasoningMapper
    except Exception:  # pragma: no cover - import guard
        logger.debug("llm_config_filter: ReasoningMapper unavailable", exc_info=True)
    try:
        from kait_os_main.services.llm.llm_factory import _build_reasoning_config

        normalizer = _build_reasoning_config
    except Exception:  # pragma: no cover - import guard
        logger.debug("llm_config_filter: _build_reasoning_config unavailable", exc_info=True)

    _IMPORT_CACHE.update({"ready": True, "mapper": mapper, "normalizer": normalizer})
    return mapper, normalizer


def _reasoning_view(config: dict[str, Any]) -> dict[str, str]:
    """Report stored vs normalized reasoning and the params that actually ship."""
    stored = config.get("reasoning")
    stored_desc = _compact(stored) if stored is not None else "absent"

    mapper, normalizer = _load_reasoning_tools()

    normalized: Any = None
    if callable(normalizer):
        try:
            normalized = normalizer(dict(config))
        except Exception:
            logger.debug("llm_config_filter: reasoning normalization failed", exc_info=True)
    if not isinstance(normalized, dict):
        normalized = stored if isinstance(stored, dict) else {}

    model = str(config.get("model") or "")
    probe = {**config, "reasoning": normalized}

    toggle: bool | None = None
    params: Any = None
    profile = "unknown"
    if mapper is not None:
        try:
            toggle = bool(mapper.is_reasoning_enabled(model, probe))
        except Exception:
            toggle = None
        try:
            params = mapper.get_extra_params(model, probe)
        except Exception:
            params = None
        try:
            profile = str(mapper._resolve_profile(model, probe, normalized))
        except Exception:
            profile = "unknown"

    view: dict[str, str] = {
        "stored": stored_desc,
        "normalized": _compact(normalized) if normalized else "{}",
        "toggle": "on" if toggle else ("off" if toggle is False else "unresolved"),
        "profile": profile,
        "request": _compact(params) if params else "{}",
    }

    if toggle is False:
        view["note"] = "disabled: no reasoning params are sent" if not params else "disabled: off switch is sent"
    elif toggle and not params:
        view["note"] = f"toggle ON but profile '{profile}' injects no params; effort is not sent"
    elif toggle and params:
        view["note"] = ""
    else:
        view["note"] = "reasoning state unresolved"
    return view


class LlmConfigFilter(BaseContextFilter):
    """Expose the effective LLM request configuration for the running processor.

    Orthogonal to ``processor_unit``: that filter declares *who this module is
    and what it may do*. This one answers *what request will actually leave*.
    """

    filter_type = "llm_config"
    requires_database = False

    def __init__(self, db_connection=None) -> None:
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        config = getattr(processor, "config", None) if processor is not None else None
        if not isinstance(config, dict):
            return []

        filter_cfg = config.get("llm_config_filter")
        filter_cfg = filter_cfg if isinstance(filter_cfg, dict) else {}
        if filter_cfg.get("enabled") is False:
            return []

        sections = {
            name: _truthy(filter_cfg.get(name), default) for name, default in _SECTION_DEFAULTS.items()
        }

        try:
            content = self._render(config, sections)
            metadata: dict[str, Any] = {
                "source_filter": "llm_config_filter",
                "sections": [name for name, enabled in sections.items() if enabled],
            }
        except Exception:
            # A silent disappearance would be worse than an honest marker.
            logger.warning("llm_config_filter: render failed", exc_info=True)
            content = '<llm_config_effective status="unavailable"/>'
            metadata = {"source_filter": "llm_config_filter", "render_failed": True}

        return [ContextPart(type="system_prompt", content=content, metadata=metadata)]

    def _render(self, config: dict[str, Any], sections: dict[str, bool]) -> str:
        lines = ['<llm_config_effective scope="this processor, this turn">']

        if sections["show_provider"]:
            lines.append(
                f'  <provider name="{_attr(config.get("provider"))}"'
                f' auth_mode="{_attr(config.get("auth_mode"))}"'
                f' auth_type="{_attr(config.get("auth_type"))}"'
                f' base_url="{_attr(config.get("base_url"))}"/>'
            )

        if sections["show_model"]:
            lines.append(
                f'  <model id="{_attr(config.get("model"))}"'
                f' multimodal="{_attr(bool(config.get("multimodal")))}"/>'
            )

        if sections["show_env"]:
            key_env = config.get("api_key_env")
            env_present = "unknown"
            if isinstance(key_env, str) and key_env:
                env_present = "true" if os.environ.get(key_env) else "false"
            # An absent env var does NOT mean no credential: managed custom
            # connections resolve the secret from the DB. Reporting only
            # env presence previously invited a false "credentials missing"
            # conclusion, so the source is stated explicitly.
            source = "env" if env_present == "true" else "env_absent; managed DB secret may still apply"
            lines.append(
                f'  <env api_key_env="{_attr(key_env)}"'
                f' env_present="{env_present}"'
                f' credential_source="{_attr(source)}"'
                f' oauth_profile="{_attr(config.get("oauth_profile_id"))}"/>'
            )

        if sections["show_reasoning"]:
            view = _reasoning_view(config)
            attrs = " ".join(f'{key}="{_attr(value)}"' for key, value in view.items() if value != "")
            lines.append(f"  <reasoning {attrs}/>")

        if sections["show_overflow"]:
            lines.append(
                f'  <overflow mode="{_attr(config.get("overflow_recovery_mode"))}"'
                f' input_token_limit="{_attr(config.get("input_token_limit"))}"'
                f' hybrid_threshold_tokens="{_attr(config.get("hybrid_threshold_tokens"))}"'
                f' prompt_trim_target_ratio="{_attr(config.get("prompt_trim_target_ratio"))}"/>'
            )

        if sections["show_params"]:
            lines.append(
                f'  <params temperature="{_attr(config.get("temperature"))}"'
                f' max_tokens="{_attr(config.get("max_tokens"))}"'
                f' streaming_enabled="{_attr(config.get("streaming_enabled"))}"'
                f' explicit_caching="{_attr(config.get("use_explicit_caching"))}"'
                f' tool_choice="{_attr(config.get("tool_choice"))}"/>'
            )

        if sections["show_runtime"]:
            tools = config.get("tools")
            tool_count = len(tools) if isinstance(tools, (list, tuple)) else 0
            skills = config.get("skills") if isinstance(config.get("skills"), dict) else {}
            agents = config.get("agents") if isinstance(config.get("agents"), dict) else {}
            lines.append(
                f'  <runtime max_iterations="{_attr(config.get("max_iterations"))}"'
                f' tool_recursion="{_attr(config.get("enable_tool_recursion"))}"'
                f' tools="{tool_count}"'
                f' skills="{_attr(bool(skills.get("enabled")))}"'
                f' agents="{_attr(bool(agents.get("enabled")))}"/>'
            )

        lines.append("</llm_config_effective>")
        return "\n".join(lines)
